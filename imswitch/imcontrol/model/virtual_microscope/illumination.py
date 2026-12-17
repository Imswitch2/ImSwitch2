"""The light and the motion the instrument applies to the specimen.

* :class:`Laser` -- a laser as a ``mockSample`` block names it (``excitation``,
  ``depletion``, ``activation``, ``switching``), with its efficiency, the
  voltage of its analog power line that means full power, and optionally its
  wavelength (else the laser manager's ``wavelength``).
* :class:`LaserStates` -- a read-only view of what the laser controller
  publishes for every laser as shared attributes (``("Laser", name,
  "Enabled")``, ``"Value"``), plus each laser's configured range and
  wavelength from its manager, and the drive it last sent where the manager
  records one (``appliedDrive``: the Scan setpoint while a scan runs with
  separated Live/Scan powers). No laser driver is touched.
* :func:`laser_light` -- a laser's intensity at every sample of a scan: its
  TTL in the scan or, without one, its set state; times its power, from the
  scan's analog power waveform or the set power.
* :class:`PositionerStates` -- the same for positioners
  (``("Positioner", name, axis, "Position")``): where a stage is, so a
  camera's field follows it.
* :func:`axis_um` -- a scanner waveform of the scan in µm.
* :class:`LaserCalibration` -- a laser's power calibration (drive to power
  at the sample), from the laser manager when it applies one, else the
  record its ``calibrationId`` names in the calibration store
  (``ImSwitchConfig/calibrations``); with one, a laser's setting is read as
  the power it gives, and a physical model (STED) takes its power from it.

Power is a fraction of the laser's configured range (``valueRangeMin`` to
``valueRangeMax``) times its ``efficiency``. :meth:`Laser.intensity` is the
one place a setting becomes excitation intensity: relative, 1 at the top of
the range of a laser of efficiency 1.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Sequence, Tuple

import math
import numpy as np


@dataclass(frozen=True)
class Laser:
    """A laser that acts on the sample, as the ``mockSample`` block names it."""

    name: str
    efficiency: float = 1.0
    #: Volts of the laser's analog power waveform that mean full power; None
    #: reads a waveform against the range the laser was last set with, and
    #: ignores it when that is not known either.
    full_scale_v: Optional[float] = None
    #: Wavelength, nm; None takes the laser manager's ``wavelength``.
    wavelength_nm: Optional[float] = None

    def intensity(self, fraction):
        """Excitation intensity of this laser at ``fraction`` of its range.

        Relative: 1 is a laser of efficiency 1 at the top of its range. This
        is the seam for a power calibration: a laser whose power is known in
        physical units would return it here, and ``saturationPower`` would
        be given in the same units.
        """
        return self.efficiency * fraction


def parse_lasers(value, key) -> Tuple[Laser, ...]:
    """``["488"]`` or ``{"488": 1.0}`` or
    ``{"488": {"efficiency": 1, "fullScaleV": 5, "wavelengthNm": 488}}``."""
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if isinstance(value, Mapping):
        lasers = []
        for name, spec in value.items():
            if isinstance(spec, Mapping):
                full = spec.get('fullScaleV')
                wavelength = spec.get('wavelengthNm')
                lasers.append(Laser(str(name), float(spec.get('efficiency', 1.0)),
                                    None if full is None else float(full),
                                    None if wavelength is None else float(wavelength)))
            else:
                lasers.append(Laser(str(name), float(1.0 if spec is None else spec)))
        return tuple(lasers)
    if isinstance(value, (list, tuple)):
        return tuple(Laser(str(name)) for name in value)
    raise ValueError(f'mockSample "{key}" is a list of laser names or {{"<laser>": <efficiency>}}')


#: Power units a calibration may give, in watts.
_POWER_UNITS = {'W': 1.0, 'mW': 1e-3, 'uW': 1e-6, 'µW': 1e-6, 'nW': 1e-9}


@dataclass(frozen=True)
class LaserCalibration:
    """A laser's power calibration: its drive (raw units) to power at the
    sample, in watts. ``applied``: the laser manager runs on it, so the
    laser's value is a percentage of the calibrated power range rather than
    its drive."""

    id: str
    drive: np.ndarray
    power_w: np.ndarray
    measured_at: str = ''
    applied: bool = False

    @classmethod
    def from_record(cls, record: Mapping, applied: bool = False) -> Optional['LaserCalibration']:
        """From a calibration record (``imswitch.calibration`` JSON); None
        when it gives no absolute power."""
        try:
            unit = str((record.get('output') or {}).get('unit') or '')
            scale = _POWER_UNITS.get(unit)
            table = np.asarray((record.get('data') or {}).get('table'), dtype=float)
            if scale is None or table.ndim != 2 or table.shape[0] < 2 or table.shape[1] < 2:
                return None
        except (TypeError, ValueError, AttributeError):
            return None
        order = np.argsort(table[:, 0])
        return cls(id=str(record.get('id', '')), drive=table[order, 0],
                   power_w=table[order, 1] * scale,
                   measured_at=str(record.get('measuredAt', '') or ''), applied=applied)

    @property
    def max_power_w(self) -> float:
        return float(self.power_w.max())

    @property
    def drive_range(self) -> Tuple[float, float]:
        return float(self.drive[0]), float(self.drive[-1])

    def power_at_drive(self, drive):
        return np.interp(np.asarray(drive, dtype=float), self.drive, self.power_w)

    def power_at_percent(self, percent):
        """Power at a percentage of the calibrated range (what a laser
        running on its calibration is set in)."""
        low, high = float(self.power_w.min()), float(self.power_w.max())
        return low + np.asarray(percent, dtype=float) / 100.0 * (high - low)


_calibrationFiles: dict = {}


def calibration_folders():
    """Where calibration records are looked up: the user's store, then the
    ones ImSwitch ships for its simulated lasers."""
    from pathlib import Path
    folders = []
    try:
        from imswitch.imcommon.model import dirtools
        folders.append(Path(dirtools.UserFileDirs.Root) / 'calibrations')
        folders.append(Path(dirtools.DataFileDirs.UserDefaults) / 'calibrations')
    except Exception:  # pragma: no cover - dirtools always imports in ImSwitch
        pass
    return folders


def find_calibration(calibration_id: str) -> Optional[LaserCalibration]:
    """The record with this id in the calibration store; None when none is."""
    import json
    key = str(calibration_id)
    if key in _calibrationFiles:
        return _calibrationFiles[key]
    found = None
    for folder in calibration_folders():
        if not folder.is_dir():
            continue
        # The store's own records, then its simulated ones (``sim``).
        for path in sorted(folder.glob('*.calib.json')) + sorted(folder.glob('sim/*.calib.json')):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if isinstance(record, Mapping) and str(record.get('id')) == key:
                found = LaserCalibration.from_record(record)
                break
        if found is not None:
            break
    _calibrationFiles[key] = found
    return found


@dataclass(frozen=True)
class LaserState:
    """A laser's set state, as far as it is known (None: not known)."""

    enabled: Optional[bool] = None
    #: Set power as a fraction of the laser's range, 0 to 1.
    fraction: Optional[float] = None
    #: Its configured range, (low, high), in its own units.
    range: Optional[Tuple[float, float]] = None
    #: Its wavelength, nm, from its manager.
    wavelength_nm: Optional[float] = None


class LaserStates:
    """Read-only view of the lasers' set state: on/off and power.

    The laser controller publishes every laser's state as shared attributes
    (``("Laser", <name>, "Enabled")`` and ``("Laser", <name>, "Value")``)
    whenever the Laser widget or a script changes it; this reads them, and
    the laser's configured range from its manager (``valueRangeMin`` /
    ``valueRangeMax``, or 0-100 % for one with a calibration lookup) and its
    ``wavelength``, as any laser manager declares them. Nothing is written
    and no laser driver is touched. Reading a key of a dict another thread
    writes is atomic, so the detector worker threads read it as they go. A
    laser with no published state (no laser controller, or a power on a
    binary laser) is unknown: on, at full power, where that matters.
    """

    CATEGORY = 'Laser'

    def __init__(self, attributes=None, lasers=None):
        self._attributes = attributes
        self._lasers = lasers

    def _attribute(self, name, key):
        if self._attributes is None:
            return None
        try:
            return self._attributes[(self.CATEGORY, name, key)]
        except (KeyError, TypeError, ValueError):
            return None

    def _manager(self, name):
        try:
            return self._lasers[name]
        except (KeyError, TypeError, IndexError):
            return None

    def _range(self, name):
        manager = self._manager(name)
        if manager is None or getattr(manager, 'isBinary', False):
            return None
        lookup = getattr(manager, 'usesCalibrationLookup', None)
        try:
            if callable(lookup) and lookup():
                return 0.0, 100.0
            return float(manager.valueRangeMin), float(manager.valueRangeMax)
        except (AttributeError, TypeError, ValueError):
            return None

    def wavelength(self, name) -> Optional[float]:
        """The laser manager's wavelength, nm; None when not known."""
        manager = self._manager(name)
        try:
            value = getattr(manager, 'wavelength', None)
            return None if value in (None, 0) else float(value)
        except (TypeError, ValueError):
            return None

    def calibration(self, name) -> Optional[LaserCalibration]:
        """The laser's power calibration: the one its manager runs on, else
        the record its ``calibrationId`` names; None without one."""
        manager = self._manager(name)
        if manager is None:
            return None
        record = getattr(getattr(manager, 'powerCalibration', None), 'record', None)
        toDict = getattr(record, 'to_dict', None)
        if callable(toDict):
            try:
                return LaserCalibration.from_record(toDict(), applied=True)
            except Exception:
                return None
        getter = getattr(manager, 'getProperty', None)
        try:
            calibrationId = getter('calibrationId') if callable(getter) else None
        except Exception:
            calibrationId = None
        if not calibrationId or str(calibrationId).strip() in ('', 'raw'):
            return None
        return find_calibration(str(calibrationId).strip())

    def _applied_value(self, name):
        """The value the laser runs at, from the drive its manager last sent
        (``appliedDrive``), in the units of its range: a percentage of the
        calibrated power for one that runs on its calibration, else the
        drive. None when the manager records no drive."""
        manager = self._manager(name)
        getter = getattr(manager, 'appliedDrive', None)
        try:
            drive = getter() if callable(getter) else None
            if drive is None:
                return None
            drive = float(drive)
        except (TypeError, ValueError):
            return None
        lookup = getattr(manager, 'usesCalibrationLookup', None)
        if callable(lookup) and lookup():
            # The exact inverse of the percent-to-drive lookup it ran.
            toPercent = getattr(getattr(manager, 'powerCalibration', None),
                                'percent_for_drive', None)
            try:
                return toPercent(drive) if callable(toPercent) else None
            except (TypeError, ValueError):
                return None
        return drive

    def get(self, name) -> LaserState:
        enabled = self._attribute(name, 'Enabled')
        # What the laser was last driven at, where its manager records it:
        # with separated Live/Scan powers the published value is the Live
        # setpoint while a scan runs at its Scan setpoint.
        value = self._applied_value(name)
        if value is None:
            value = self._attribute(name, 'Value')
        span = self._range(name)
        fraction = None
        if value is not None and span is not None and span[1] > span[0]:
            try:
                fraction = min(max((float(value) - span[0]) / (span[1] - span[0]), 0.0), 1.0)
            except (TypeError, ValueError):
                fraction = None
        return LaserState(None if enabled is None else bool(enabled), fraction, span,
                          self.wavelength(name))


def _resample(signal, n):
    """A scan signal on ``n`` samples (TTL and analog share the scan clock)."""
    signal = np.asarray(signal).ravel()
    if signal.size == n or signal.size == 0:
        return signal
    return signal[np.minimum((np.arange(n) * signal.size) // n, signal.size - 1)]


def laser_light(signalDict, lasers, n, unswitched_on=True,
                states: Optional[LaserStates] = None) -> Optional[np.ndarray]:
    """Excitation intensity of ``lasers`` at each of ``n`` scan samples.

    The sum over the lasers of :meth:`Laser.intensity` while each is on. On
    is its TTL in the scan; without one, its set state (``states``); not
    known either, on (left on by hand) or, with ``unswitched_on=False``, off
    (a pulse the scan did not fire). Its power is the scan's analog power
    waveform where there is one and its scale is known (``fullScaleV``, or
    the range the laser was set with), else its set power, else full. None
    when no lasers are named (the caller's "always lit").
    """
    if not lasers:
        return None
    n = int(n)
    light = np.zeros(n, dtype=np.float32)
    for laser in lasers:
        light += laser_part(signalDict, laser, n, unswitched_on, states)
    return light


def laser_part(signalDict, laser: Laser, n, unswitched_on=True,
               states: Optional[LaserStates] = None) -> np.ndarray:
    """One laser's intensity at each of ``n`` scan samples (see
    :func:`laser_light`)."""
    ttls = (signalDict or {}).get('TTLCycleSignalsDict') or {}
    analog = (signalDict or {}).get('scanSignalsDict') or {}
    states = states or LaserStates()
    n = int(n)
    state = states.get(laser.name)
    ttl = ttls.get(laser.name)
    if ttl is None:
        if not (state.enabled if state.enabled is not None else unswitched_on):
            return np.zeros(n, dtype=np.float32)
        part = np.ones(n, dtype=np.float32)
    else:
        part = _resample(ttl, n).astype(np.float32)
    power = analog.get(laser.name)
    calibrate = getattr(states, 'calibration', None)
    calibration = calibrate(laser.name) if callable(calibrate) else None
    low, high = ((0.0, laser.full_scale_v) if laser.full_scale_v
                 else (state.range or (0.0, 0.0)))
    if power is not None and calibration is not None and not laser.full_scale_v:
        # A scan's power waveform is the drive: the power it gives, of the
        # most the laser gives.
        drive = _resample(np.asarray(power, dtype=float), n)
        fraction = calibration.power_at_drive(drive) / calibration.max_power_w
        part = part * np.clip(fraction, 0.0, 1.0).astype(np.float32)
    elif power is not None and high > low:
        fraction = (_resample(np.asarray(power, dtype=float), n) - low) / (high - low)
        part = part * np.clip(fraction, 0.0, 1.0).astype(np.float32)
    elif state.fraction is not None:
        fraction = state.fraction
        if calibration is not None and state.range is not None:
            # As set: a percentage of the calibrated power where the manager
            # runs on the calibration, else the drive itself.
            value = state.range[0] + fraction * (state.range[1] - state.range[0])
            power_w = (calibration.power_at_percent(value) if calibration.applied
                       else calibration.power_at_drive(value))
            fraction = float(np.clip(power_w / calibration.max_power_w, 0.0, 1.0))
        part = part * np.float32(fraction)
    return np.asarray(laser.intensity(part), dtype=np.float32)


def laser_wavelength(laser: Laser, states: Optional[LaserStates]) -> Optional[float]:
    """The laser's wavelength: the block's, else its manager's, else None."""
    if laser.wavelength_nm:
        return laser.wavelength_nm
    if states is None:
        return None
    getter = getattr(states, 'wavelength', None)
    return getter(laser.name) if callable(getter) else None


def axis_um(signalDict, axis, n=None) -> Optional[np.ndarray]:
    """A scanner waveform in µm; None when the scan does not drive it."""
    if axis is None:
        return None
    device, umPerVolt = axis
    signal = ((signalDict or {}).get('scanSignalsDict') or {}).get(device)
    if signal is None:
        return None
    signal = np.asarray(signal, dtype=float).ravel()
    if signal.size == 0:
        return None
    if n is not None:
        signal = _resample(signal, n)
    return signal * umPerVolt


@dataclass(frozen=True)
class StageAxis:
    """One axis of a positioner that moves the specimen: ``(positioner, axis)``
    and µm per positioner unit."""

    positioner: str
    axis: str
    um_per_unit: float = 1.0


@dataclass(frozen=True)
class Stage:
    """The positioner axes that move the specimen under a camera (``"stage"``).

    ``{"x": ["<positioner>", "<axis>"], "y": [...], "z": [...]}``, an axis
    optionally with a third element, µm per unit (default 1); or just
    ``"<positioner>"`` for its X, Y (and Z) axes.
    """

    x: Optional[StageAxis] = None
    y: Optional[StageAxis] = None
    z: Optional[StageAxis] = None

    @classmethod
    def from_property(cls, value) -> Optional['Stage']:
        if value is None:
            return None
        if isinstance(value, str):
            return cls(StageAxis(value, 'X'), StageAxis(value, 'Y'), StageAxis(value, 'Z'))
        if not isinstance(value, Mapping):
            raise ValueError('mockSample "stage" is a positioner name or '
                             '{"x": ["<positioner>", "<axis>"], "y": [...], "z": [...]}')
        axes = {}
        for key in ('x', 'y', 'z'):
            spec = value.get(key)
            if spec is None:
                continue
            if isinstance(spec, str):
                spec = [spec, key.upper()]
            if not isinstance(spec, Sequence) or not 2 <= len(spec) <= 3:
                raise ValueError(f'mockSample "stage" "{key}" is ["<positioner>", "<axis>"'
                                 f'(, <µm per unit>)]')
            scale = float(spec[2]) if len(spec) == 3 else 1.0
            if scale == 0:
                raise ValueError(f'mockSample "stage" "{key}" needs a non-zero µm per unit')
            axes[key] = StageAxis(str(spec[0]), str(spec[1]), scale)
        return cls(**axes)


class PositionerStates:
    """Read-only view of where the positioners are.

    Given ``positionersManager`` (a callable that returns the positioners
    manager, or None while there is none yet), the position is the manager's own: where
    the axis was last sent, at once. Otherwise it is the shared attribute
    (``("Positioner", <name>, <axis>, "Position")``) the positioner
    controller publishes at start-up and from a GUI timer after moves, which
    trails a move made off the GUI thread (an autofocus or tiling search)
    by up to that timer's period, so a frame taken right after such a move
    would show the previous plane. Nothing is written. An axis with no
    known position reads 0.
    """

    CATEGORY = 'Positioner'

    def __init__(self, attributes=None, positionersManager=None):
        self._attributes = attributes
        self._managers = positionersManager

    def _managerPosition(self, positioner: str, axis: str) -> Optional[float]:
        if self._managers is None:
            return None
        try:
            value = self._managers()[positioner].position[axis]
        except Exception:
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def position(self, positioner: str, axis: str) -> Optional[float]:
        value = self._managerPosition(positioner, axis)
        if value is not None:
            return value
        if self._attributes is None:
            return None
        try:
            value = self._attributes[(self.CATEGORY, positioner, axis, 'Position')]
        except (KeyError, TypeError, ValueError):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def stage_um(self, stage: Optional[Stage]) -> Tuple[float, float, float]:
        """The stage's (x, y, z) in µm (0 for an axis not named or not known)."""
        out = []
        for axis in ((stage.x, stage.y, stage.z) if stage is not None else (None,) * 3):
            value = None if axis is None else self.position(axis.positioner, axis.axis)
            out.append(0.0 if value is None else value * axis.um_per_unit)
        return tuple(out)


__all__ = ['Laser', 'LaserCalibration', 'LaserState', 'LaserStates', 'PositionerStates', 'Stage',
           'StageAxis', 'axis_um', 'calibration_folders', 'find_calibration', 'laser_light',
           'laser_part', 'laser_wavelength', 'parse_lasers']


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
