"""Polarisation calibration: two rotating waveplates → the polarisation they make.

A measurement run (``measureRotatorGrid``: the plates stepped over a grid, a
polarimeter read at every point) is turned into a calibration that can be
*used*: ask for any polarisation state and get the two plate angles that make
it. The calibration keeps

* the measured states (angle pair → state on the Poincaré sphere) and
* a fitted two-retarder model (retardances, zero offsets, input polarisation),

and answers a request from the model refined against the nearest measured
points, with the model's predicted error. A state that no pair of plates can
reach is refused with the closest reachable one named; nothing is
extrapolated silently.

Qt-free and hardware-free. Files live beside the laser power calibrations
(``<ImSwitchConfig>/calibrations``) as ``*.polcal.json``.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from imswitch.imcommon.algorithms.polarisation import (
    TwoPlateModel,
    aggregate_polarisation,
    angular_distance_deg,
    angles_from_direction,
    direction_from_angles,
    fit_two_plate_model,
    model_directions,
    solve_angles,
)

from .record import CalibrationError, new_calibration_id, now_iso, slugify

SCHEMA = 'imswitch.polarisation_calibration'
SCHEMA_VERSION = 1
SUFFIX = '.polcal.json'

#: Points with a lower degree of polarisation say little about the plates.
DEFAULT_DOP_MIN = 0.9
#: A request is refused if the calibration predicts missing it by more.
DEFAULT_TOLERANCE_DEG = 5.0

_ANGLE_FACTORS = {'rad': 1.0, 'deg': math.pi / 180.0, '°': math.pi / 180.0}
_DOP_FACTORS = {'': 1.0, '1': 1.0, 'fraction': 1.0, '%': 0.01}


class PolarisationCalibrationError(CalibrationError):
    """The run cannot become a calibration, or the request cannot be met."""


@dataclass(frozen=True)
class AngleRequest:
    """What :meth:`PolarisationCalibration.angles_for` answers."""

    angles: Dict[str, float]          # control name → degrees, in [0, 180)
    predicted_error_deg: float        # model vs the request at these angles
    nearest_measured_deg: float       # distance of the closest measured state


@dataclass
class PolarisationCalibration:
    id: str
    created: str
    controls: List[str]                      # the two rotators, first in beam first
    wavelength_nm: Optional[float]
    instrument: str
    instrument_identity: Dict[str, Any]
    run_file: str
    simulated: bool
    verified: bool                            # polarimeter timing verified in the run
    convention: str                           # 'rcp = +s3' / 'rcp = -s3'
    model: Dict[str, Any]
    fit_rms_deg: float
    fit_max_deg: float
    points: List[List[float]]                 # [angle1, angle2, sx, sy, sz]
    plane_label: str = ''
    comment: str = ''
    #: True when ``controls[1]`` is the first plate in the beam (the fit tried
    #: both orders and this one matched the measured states better).
    swapped: bool = False

    # ------------------------------------------------------------ building
    @classmethod
    def from_run_file(cls, path, *, instrument: Optional[str] = None,
                      dop_min: float = DEFAULT_DOP_MIN,
                      convention: str = 'rcp = +s3',
                      comment: str = '') -> 'PolarisationCalibration':
        from imswitch.imcommon.model.measurement_run import MeasurementRunFile

        run = MeasurementRunFile.load(path)
        controls = run.control_names()
        if len(controls) != 2:
            raise PolarisationCalibrationError(
                f'a polarisation calibration needs a run of exactly two rotators, '
                f'this one set {controls or "nothing"}')
        for name in controls:
            if run.control_unit(name) not in ('deg', '°'):
                raise PolarisationCalibrationError(
                    f'{name}: angles are in {run.control_unit(name)!r}, expected degrees')
        candidates = run.instruments_with_quantity('polarisation.azimuth')
        if instrument is None:
            if len(candidates) != 1:
                raise PolarisationCalibrationError(
                    f'which polarimeter? candidates: {candidates or "none"}')
            instrument = candidates[0]
        inst = run.instruments[instrument]

        def factor(quantity, table):
            unit = (inst.quantity(quantity).unit or '').strip()
            if unit not in table:
                raise PolarisationCalibrationError(
                    f'{instrument}: {quantity} is in {unit!r}, not understood')
            return table[unit]

        f_az = factor('polarisation.azimuth', _ANGLE_FACTORS)
        f_el = factor('polarisation.ellipticity', _ANGLE_FACTORS)
        f_dop = factor('polarisation.dop', _DOP_FACTORS)
        a1, _ = run.control_values(controls[0])
        a2, _ = run.control_values(controls[1])
        committed = run.committed_mask()
        rows, verified_all = [], True
        for row in range(run.n_points):
            if not committed[row]:
                continue
            block = run.point_samples(instrument, row)
            if len(block) == 0:
                continue
            agg = aggregate_polarisation(
                inst.column(block, 'polarisation.azimuth') * f_az,
                inst.column(block, 'polarisation.ellipticity') * f_el,
                inst.column(block, 'polarisation.dop') * f_dop)
            if not agg.defined or not (agg.dop_instrument >= dop_min
                                       and agg.dop_aggregate >= dop_min):
                continue
            if not (run.window_verified(instrument, row)
                    and bool(np.all(block['verified'] == 1))):
                verified_all = False
            rows.append([float(a1[row]), float(a2[row]), *map(float, agg.direction)])
        if len(rows) < 8:
            raise PolarisationCalibrationError(
                f'only {len(rows)} usable points (committed, polarised above '
                f'{dop_min:g}); a calibration needs at least 8')
        arr = np.array(rows)
        fit = fit_two_plate_model(arr[:, 0], arr[:, 1], arr[:, 2:5])
        swapped = False
        other = fit_two_plate_model(arr[:, 1], arr[:, 0], arr[:, 2:5])
        if other.rms_deg < fit.rms_deg:
            fit, swapped = other, True
        illumination = run.metadata.get('illumination') or {}
        wavelength = illumination.get('wavelength_nm')
        if wavelength is None:
            wavelength = (inst.metadata.get('settings') or {}).get('wavelength_nm')
        simulated = any((entry.get('zero_reference') or {}).get('state') == 'simulated'
                        or entry.get('simulated')
                        for entry in run.metadata.get('controls', ())) \
            or bool(run.metadata.get('simulated'))
        model = fit.model
        return cls(
            id=new_calibration_id(), created=now_iso(), controls=list(controls),
            wavelength_nm=float(wavelength) if wavelength else None,
            instrument=instrument,
            instrument_identity=dict(inst.metadata.get('identity') or {}),
            run_file=str(run.path), simulated=bool(simulated), verified=verified_all,
            convention=convention,
            model={'retardance1': model.retardance1, 'retardance2': model.retardance2,
                   'offset1_deg': model.offset1_deg, 'offset2_deg': model.offset2_deg,
                   'input_stokes': list(model.input_stokes)},
            fit_rms_deg=fit.rms_deg, fit_max_deg=fit.max_deg, points=arr.tolist(),
            swapped=swapped,
            plane_label=str(run.metadata.get('plane_label') or ''), comment=comment)

    # ------------------------------------------------------------ using it
    @property
    def two_plate_model(self) -> TwoPlateModel:
        m = self.model
        return TwoPlateModel(m['retardance1'], m['retardance2'], m['offset1_deg'],
                             m['offset2_deg'], tuple(m['input_stokes']))

    def state_at(self, angle1_deg: float, angle2_deg: float) -> Tuple[float, float]:
        """Predicted (azimuth, ellipticity) in degrees at a pair of angles."""
        first, second = ((angle2_deg, angle1_deg) if self.swapped
                         else (angle1_deg, angle2_deg))
        d = model_directions(self.two_plate_model, first, second)[0]
        psi, chi = angles_from_direction(d)
        return math.degrees(float(psi)), math.degrees(float(chi))

    def angles_for(self, azimuth_deg: float, ellipticity_deg: float, *,
                   tolerance_deg: float = DEFAULT_TOLERANCE_DEG) -> AngleRequest:
        """Plate angles for a state (azimuth ψ in [-90, 90], ellipticity χ in
        [-45, 45], degrees). Raises when the calibration cannot reach it
        within ``tolerance_deg``."""
        if not (-45.0 <= ellipticity_deg <= 45.0):
            raise PolarisationCalibrationError(
                f'ellipticity {ellipticity_deg:g}° is outside -45…45° '
                f'(0 linear, ±45 circular)')
        target = direction_from_angles(math.radians(azimuth_deg),
                                       math.radians(ellipticity_deg))
        pts = np.array(self.points)
        cands = pts[:, [1, 0]] if self.swapped else pts[:, :2]
        sol = solve_angles(self.two_plate_model, target, candidates=cands)
        first, second = sol.angle1_deg, sol.angle2_deg
        if self.swapped:
            first, second = second, first
        nearest = float(np.min(angular_distance_deg(pts[:, 2:5], target[None, :])))
        if sol.predicted_error_deg > tolerance_deg:
            raise PolarisationCalibrationError(
                f'these plates cannot make ψ={azimuth_deg:g}°, χ={ellipticity_deg:g}°: '
                f'the closest state they reach is {sol.predicted_error_deg:.1f}° away '
                f'on the Poincaré sphere (tolerance {tolerance_deg:g}°)')
        return AngleRequest({self.controls[0]: first, self.controls[1]: second},
                            sol.predicted_error_deg, nearest)

    # --------------------------------------------------------------- files
    def to_json(self) -> str:
        body = {'schema': SCHEMA, 'schemaVersion': SCHEMA_VERSION, **self.__dict__}
        return json.dumps(body, indent=1)

    @classmethod
    def from_json(cls, text: str) -> 'PolarisationCalibration':
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise PolarisationCalibrationError(f'not JSON: {exc}') from exc
        if body.get('schema') != SCHEMA or body.get('schemaVersion') != SCHEMA_VERSION:
            raise PolarisationCalibrationError('not a polarisation calibration')
        body = {k: v for k, v in body.items() if k not in ('schema', 'schemaVersion')}
        try:
            return cls(**body)
        except TypeError as exc:
            raise PolarisationCalibrationError(f'unreadable: {exc}') from exc

    def detail_lines(self) -> List[str]:
        m = self.model
        wl = f'{self.wavelength_nm:g} nm' if self.wavelength_nm else 'not recorded'
        ident = ' '.join(str(self.instrument_identity.get(k, ''))
                         for k in ('model', 'serial')).strip()
        order = (f'{self.controls[1]} then {self.controls[0]}' if self.swapped
                 else f'{self.controls[0]} then {self.controls[1]}')
        return [
            f'Polarisation calibration {self.id}',
            f'Waveplates (in beam order): {order}',
            f'Wavelength: {wl}; plane: {self.plane_label or "not recorded"}',
            f'Polarimeter: {self.instrument}' + (f' ({ident})' if ident else ''),
            f'Measured states: {len(self.points)}; fit {self.fit_rms_deg:.2f}° rms, '
            f'worst {self.fit_max_deg:.2f}°',
            f'Model: retardance {math.degrees(m["retardance1"]):.1f}° and '
            f'{math.degrees(m["retardance2"]):.1f}°; zero offsets '
            f'{m["offset1_deg"]:.1f}° and {m["offset2_deg"]:.1f}°',
            f'Convention: {self.convention}',
            'Simulated rotators: ' + ('yes' if self.simulated else 'no')
            + '; polarimeter timing ' + ('verified' if self.verified else 'NOT verified'),
            f'Run file: {self.run_file}',
            f'Created: {self.created}',
            f'Comment: {self.comment or "-"}',
            'Use: api.imcontrol.setPolarisation(id, azimuth_deg, ellipticity_deg) or '
            'Hardware → Measure calibration….',
        ]

    def describe(self) -> str:
        wl = f'{self.wavelength_nm:g} nm' if self.wavelength_nm else 'wavelength unknown'
        flags = ', simulated' if self.simulated else ''
        flags += '' if self.verified else ', timing unverified'
        return (f'{self.controls[0]} + {self.controls[1]}, {wl}, '
                f'fit {self.fit_rms_deg:.1f}° rms{flags}')


class PolarisationCalibrationStore:
    """Polarisation calibrations in the global calibrations folder."""

    def __init__(self, root=None):
        self._root = Path(root) if root is not None else None

    @property
    def root(self) -> Path:
        if self._root is not None:
            return self._root
        from .store import default_store_root
        return default_store_root()

    def add(self, cal: PolarisationCalibration) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        wl = f'{cal.wavelength_nm:g}nm' if cal.wavelength_nm else 'wl-unknown'
        name = slugify(f'{cal.controls[0]}_{cal.controls[1]}_{wl}_{cal.created[:10]}_{cal.id[-6:]}')
        path = self.root / (name + SUFFIX)
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(cal.to_json())
        os.replace(tmp, path)
        return path

    def entries(self) -> List[Tuple[PolarisationCalibration, Path]]:
        out = []
        if self.root.is_dir():
            for path in sorted(self.root.glob('*' + SUFFIX)):
                try:
                    out.append((PolarisationCalibration.from_json(path.read_text('utf-8')),
                                path))
                except (OSError, CalibrationError):
                    continue
        return out

    def list(self) -> List[PolarisationCalibration]:
        return [cal for cal, _ in self.entries()]

    def get(self, calibration_id: str) -> PolarisationCalibration:
        for cal in self.list():
            if cal.id == calibration_id:
                return cal
        raise PolarisationCalibrationError(f'no polarisation calibration {calibration_id!r}')
