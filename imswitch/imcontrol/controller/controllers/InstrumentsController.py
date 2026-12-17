"""Measurement instruments for scripts: list, connect, read, laser power LUT.

API-only (no widget). Instruments are the setup's ``instruments`` section
(power meters, polarimeters); connecting and disconnecting go through the
device lifecycle service, exactly like the Hardware status window, and are
refused while a run or a script holds the instrument::

    api.imcontrol.connectInstrument('pm1')
    print(api.imcontrol.readInstrument('pm1', n=5))

For several reads, settings and actions that must not be interleaved with
anybody else's, reserve the instrument::

    with api.imcontrol.reserve(instruments=['pm1']) as r:
        r.instrument('pm1').set('wavelength_nm', 775)
        window = r.instrument('pm1').read(10, allow_unverified=True)

Design: ``docs/design/plans/transient-instruments-step-scans.md`` §5-7, §10.
"""
from __future__ import annotations

import math
import os
import threading
from pathlib import Path
from typing import Callable, List, Optional, Sequence

import numpy as np
from qtpy import QtCore

from imswitch.imcommon.model import APIExport, dirtools, initLogger
from imswitch.imcommon.model.cancellation import checkpoint, currentCancelToken
from imswitch.imcommon.algorithms.polarisation import (
    aggregate_polarisation, angular_distance_deg, direction_from_angles)
from imswitch.imcontrol.model.calibrations.polarisation import (
    PolarisationCalibration, PolarisationCalibrationStore)
from imswitch.imcontrol.model.devices import HardwareDeviceId
from imswitch.imcontrol.model.measurement.adapters import (
    LaserRawDriveControl,
    ManagerLaserState,
    RotatorManagerControl,
)
from imswitch.imcontrol.model.measurement.generators import SNAKE, grid
from imswitch.imcontrol.model.measurement.runner import (
    MeasurementRunner,
    RunReport,
    RunSettings,
)
from imswitch.imcontrol.model.measurement.laser_lut import (
    LaserLutReport,
    LaserLutSettings,
    run_laser_lut,
)
from imswitch.imcontrol.model.resources import get_resource_registry
from imswitch.imcontrol.view.widgets.PoincareView import stokes_from_angles
from ..basecontrollers import ImConWidgetController

#: Shared attributes the Laser panel keeps for each laser (LaserController).
_LASER_ATTR_CATEGORY, _LASER_VALUE, _LASER_ENABLED = 'Laser', 'Value', 'Enabled'


def default_runs_folder() -> Path:
    """Where measurement runs go unless a folder is given."""
    return Path(dirtools.UserFileDirs.Root) / 'measurement_runs'


_QUANTITY_LABELS = {'power': 'Power', 'azimuth': 'Azimuth', 'ellipticity': 'Ellipticity',
                    'dop': 'DOP'}


def format_quantity(spec, value) -> str:
    """A live value as a person reads it: power with an SI prefix, angles in
    degrees, ratios with three decimals."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return '—'
    if not math.isfinite(value):
        return '—'
    if spec.unit == 'W':
        for factor, prefix in ((1.0, ''), (1e-3, 'm'), (1e-6, 'µ'), (1e-9, 'n')):
            if abs(value) >= factor or factor == 1e-9:
                return f'{value / factor:.4g} {prefix}W'
    if spec.unit == 'rad':
        return f'{math.degrees(value):+.2f}°'
    if not spec.unit:
        return f'{value:.3f}'
    return f'{value:.4g} {spec.unit}'


def stokes_text(values) -> Optional[str]:
    """Normalised Stokes s1 / s2 / s3 of an azimuth / ellipticity reading."""
    try:
        azimuth, ellipticity = float(values['azimuth']), float(values['ellipticity'])
    except (KeyError, TypeError, ValueError):
        return None
    c = math.cos(2 * ellipticity)
    return (f'{c * math.cos(2 * azimuth):+.3f} / {c * math.sin(2 * azimuth):+.3f} / '
            f'{math.sin(2 * ellipticity):+.3f}')


class InstrumentsController(ImConWidgetController):
    """The setup's instruments: the Instruments panel (live readings) when
    the setup shows it, and the scripting API either way."""

    #: Pause between live reads of one instrument.
    POLL_INTERVAL_S = 0.2

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)
        self._live = {}
        self._pollStop = threading.Event()
        self._pollThread = None
        self._sampleListeners = {}
        if self._widget is not None:
            self._setUpPanel()

    # ----------------------------------------------------------- the panel
    def _setUpPanel(self):
        for name, manager in sorted(self._instruments().items()):
            session = manager.session
            quantities = [(q.name, f'{_QUANTITY_LABELS.get(q.name, q.name)}'
                           + (f' ({q.unit})' if q.unit and q.unit not in ('W', 'rad') else ''))
                          for q in session.quantities]
            names = {q.name for q in session.quantities}
            if {'azimuth', 'ellipticity'} <= names:
                quantities.append(('stokes', 's1 / s2 / s3'))
            # Settings with a unit (a wavelength); modes stay with the driver.
            settings = [spec for spec in session.driver.settings_spec if spec.unit]
            self._widget.addInstrument(name, quantities, settings,
                                       list(session.driver.actions_spec))
            self._live[name] = True

            def onSample(instrument, sample, name=name):
                if sample.valid:
                    self._invokeOnControllerThreadIfNeeded(
                        lambda: self._showSample(name, sample.values))
            session.add_sample_listener(onSample)
            self._sampleListeners[name] = onSample

        self._widget.sigConnectRequested.connect(self._connectRequested)
        self._widget.sigLiveToggled.connect(self._liveToggled)
        self._widget.sigSettingRequested.connect(self._settingRequested)
        self._widget.sigActionRequested.connect(self._actionRequested)

        self._stateTimer = QtCore.QTimer()
        self._stateTimer.timeout.connect(self._refreshStates)
        self._stateTimer.start(500)
        self._refreshStates()
        if self._instruments():
            self._pollThread = threading.Thread(target=self._pollLoop,
                                                name='instrument-live-poll', daemon=True)
            self._pollThread.start()

    def _showSample(self, name, values):
        manager = self._instruments().get(name)
        if manager is None:
            return
        specs = {q.name: q for q in manager.session.quantities}
        texts = {key: format_quantity(specs[key], value)
                 for key, value in values.items() if key in specs}
        stokes = stokes_text(values)
        if stokes is not None:
            texts['stokes'] = stokes
            s1, s2, s3 = stokes_from_angles(float(values['azimuth']),
                                            float(values['ellipticity']))
            dop = values.get('dop', 1.0)
            self._widget.setPolarisationState(
                name, s1, s2, s3, dop if isinstance(dop, (int, float)) else 1.0)
        self._widget.setValues(name, texts)

    def _refreshStates(self):
        registry = get_resource_registry()
        for name, manager in self._instruments().items():
            session = manager.session
            holder = registry.holder(session.resource)
            if manager.connected:
                identity = session.identity
                text = (f'{identity.model} {identity.serial}'.strip()
                        if identity is not None else 'Connected')
                if holder is not None:
                    text += f' — in use by {holder.owner}'
                elif session.verification.value != 'verified':
                    text += ' — timing not verified'
            elif manager.connectionState.value == 'error':
                text = f'Error: {manager.connectionStatusSummary or "connection failed"}'
                details = getattr(manager, 'connectionStatusDetails', None)
                if details:
                    text += f' ({details})'
            else:
                text = 'Not connected'
            self._widget.setState(name, text, connected=manager.connected or
                                  manager.runtimeMode.value != 'absent',
                                  usable=manager.connected and holder is None)
            settings = session.settings() if manager.connected else {}
            for setting, value in settings.items():
                if isinstance(value, (int, float)):
                    self._widget.setSettingValue(name, setting, value)

    def _pollLoop(self):
        """Live reads, one at a time, of connected instruments with Live on
        that nobody holds. Samples reach the panel through the sample
        listener -- like the samples of runs and scripts."""
        registry = get_resource_registry()
        while not self._pollStop.wait(self.POLL_INTERVAL_S):
            for name, manager in list(self._instruments().items()):
                if self._pollStop.is_set():
                    return
                session = manager.session
                if (not self._live.get(name) or not manager.connected or session.reading()
                        or registry.holder(session.resource) is not None):
                    continue
                try:
                    session.sample_window(session.open_window(allow_unverified=True), 1, 2.0)
                except Exception as exc:     # reserved meanwhile, disconnected, ...
                    self.__logger.debug(f'live read of {name} skipped: {exc}')

    def _liveToggled(self, name, on):
        self._live[name] = bool(on)

    def _inBackground(self, name, label, work):
        """Run ``work()`` off the GUI thread; report the outcome in the panel."""
        self._widget.setBusy(name, True)
        self._widget.setMessage(name, f'{label}…')

        def run():
            try:
                message = work() or f'{label}: done'
            except Exception as exc:
                message = f'{label} failed: {exc}'
            self._invokeOnControllerThreadIfNeeded(lambda: self._finished(name, message))
        threading.Thread(target=run, name=f'instrument-{label}', daemon=True).start()

    def _finished(self, name, message):
        self._widget.setBusy(name, False)
        self._widget.setMessage(name, message)
        self._refreshStates()

    def _connectRequested(self, name, connect):
        if connect:
            self._inBackground(name, 'Connect', lambda: self._lifecycle(name, 'connect')['summary'])
        else:
            self._inBackground(name, 'Disconnect',
                               lambda: self._lifecycle(name, 'disconnect')['summary'])

    def _settingRequested(self, name, setting, value):
        session = self._instrument(name).session
        self._inBackground(
            name, f'Set {setting}',
            lambda: f'{setting} = {session.set_setting(setting, value):g}')

    def _actionRequested(self, name, action):
        session = self._instrument(name).session
        spec = next(a for a in session.driver.actions_spec if a.name == action)
        # The panel asked for the dark confirmation before emitting.
        self._inBackground(name, spec.label,
                           lambda: session.run_action(action, confirm_dark=True))

    def closeEvent(self):
        self._pollStop.set()
        timer = self.__dict__.get('_stateTimer')
        if timer is not None:
            timer.stop()
        for name, listener in self.__dict__.get('_sampleListeners', {}).items():
            manager = self._instruments().get(name)
            if manager is not None:
                manager.session.remove_sample_listener(listener)
        thread = self.__dict__.get('_pollThread')
        if thread is not None:
            thread.join(3.0)
        super().closeEvent()

    # ------------------------------------------------------------- helpers
    def _instruments(self):
        manager = getattr(self._master, 'instrumentsManager', None)
        return dict(manager) if manager is not None else {}

    def _instrument(self, name: str):
        instruments = self._instruments()
        if name not in instruments:
            known = ', '.join(sorted(instruments)) or 'none in this setup'
            raise KeyError(f'no instrument {name!r} (instruments: {known})')
        return instruments[name]

    def _lifecycle(self, name: str, action: str) -> dict:
        self._instrument(name)
        service = getattr(self._master, 'deviceLifecycleService', None)
        if service is None:
            raise RuntimeError('the device lifecycle service is not available')
        result = getattr(service, action)(HardwareDeviceId('instrument', f'instrument:{name}'))
        if not result.success:
            raise RuntimeError(f'{name}: {result.summary}'
                               + (f': {result.details}' if result.details else ''))
        return {'name': name, 'action': action, 'summary': result.summary}

    # ----------------------------------------------------------------- API
    @APIExport()
    def getInstruments(self) -> List[dict]:
        """ Instruments of this setup: name, whether connected, identity,
        quantities (name and unit), settings and whether their timing is
        verified on hardware. """
        rows = []
        for name, manager in sorted(self._instruments().items()):
            session = manager.session
            identity = session.identity
            rows.append({
                'name': name,
                'manager': type(manager).__name__,
                'connected': manager.connected,
                'state': manager.connectionState.value,
                'summary': manager.connectionStatusSummary,
                'identity': identity.as_dict() if identity is not None and manager.connected else None,
                'quantities': [{'name': q.name, 'unit': q.unit, 'quantity': q.quantity}
                               for q in session.quantities],
                'settings': session.settings() if manager.connected else {},
                'timing': session.verification.value if manager.connected else None,
            })
        return rows

    @APIExport()
    def connectInstrument(self, name: str) -> dict:
        """ Connect an instrument (raises if it does not connect, or if a run
        or script holds it). """
        return self._lifecycle(name, 'connect')

    @APIExport()
    def disconnectInstrument(self, name: str) -> dict:
        """ Disconnect an instrument so it can be unplugged. """
        return self._lifecycle(name, 'disconnect')

    @APIExport()
    def readInstrument(self, name: str, n: int = 1, deadline_s: float = 10.0) -> List[dict]:
        """ ``n`` fresh readings of a connected instrument, as dicts of
        quantity values -- a quick look, not a measurement: timing need not
        be verified, and invalid readings are skipped. Refused while a run or
        a script holds the instrument (read through its reservation then). """
        session = self._instrument(name).session
        window = session.sample_window(session.open_window(allow_unverified=True),
                                       int(n), float(deadline_s))
        if not window.samples and window.cause is not None:
            raise RuntimeError(f'{name}: no reading ({window.cause.value}: {window.detail})')
        return [dict(sample.values) for sample in window.samples]

    @APIExport()
    def getInstrumentDiagnostics(self, name: str) -> dict:
        """ What the driver knows beyond the quantities -- for checking an
        instrument on the rig: the PAX1000's last raw packet (``last_fields``:
        fields 0-8 carry its revolution counter, timestamp and misalignment),
        settings the firmware did not read back (``unconfirmed_settings``),
        the timing profile in force and whether it is verified. """
        manager = self._instrument(name)
        session = manager.session
        driver = session.driver
        fields = getattr(driver, 'last_fields', None)
        return {
            'name': name,
            'connected': manager.connected,
            'identity': session.identity.as_dict() if session.identity else None,
            'settings': session.settings() if manager.connected else {},
            'unconfirmed_settings': sorted(getattr(driver, 'unconfirmed_settings', ()) or ()),
            'timing_profile': session.profile.id if session.profile else None,
            'timing_verified': session.verification.value,
            'last_fields': list(fields) if fields else None,
        }

    @APIExport()
    def measureRotatorGrid(
        self,
        axes: Sequence[Sequence],
        instruments: Sequence[str],
        samples_per_point: int = 5,
        settle_s: float = 0.2,
        traversal: str = SNAKE,
        folder: Optional[str] = None,
        allow_unverified_timing: bool = False,
        allow_simulated: bool = False,
        return_to_start: bool = True,
        plane_label: str = '',
        notes: str = '',
        laser: Optional[str] = None,
        progress: Optional[Callable] = None,
    ) -> RunReport:
        """ Measure instruments on a grid of rotator positions.

        ``axes`` lists ``(rotator, [angles in degrees])`` pairs, outermost
        first; ``traversal`` is ``'snake'`` (default: the inner axis reverses
        on every other line, so it never travels back) or ``'raster'``. At
        every point the rotators move, settle (their own settle time plus
        ``settle_s``), and each instrument takes ``samples_per_point``
        samples acquired after the move.

        The rotators, the instruments and the waveform outputs are reserved
        for the whole run; the rotators return to where they started.
        ``progress(event)`` is called after each point (``event.index``,
        ``event.total``, ``event.status``). Stop in ImScripting ends the run
        after the current point; the data so far is kept.

        Returns the run report: ``run_file`` (open it in ImProcess),
        ``acquisition`` / ``cleanup`` outcomes and point counts. Runs go to
        ``folder`` (default ``ImSwitchConfig/measurement_runs``).
        ``allow_unverified_timing``: needed until the instrument's timing is
        checked on hardware. ``allow_simulated``: accept simulated rotators
        (mock setups); recorded in the run file. ``laser`` names the laser
        that lit the instruments; its wavelength is recorded with the run
        (the polarisation map compares it with the polarimeter's). """
        runner = self._buildGridRunner(
            axes, instruments, samples_per_point=samples_per_point, settle_s=settle_s,
            traversal=traversal, folder=folder,
            allow_unverified_timing=allow_unverified_timing,
            allow_simulated=allow_simulated, return_to_start=return_to_start,
            plane_label=plane_label, notes=notes, laser=laser, progress=progress)
        return self._runStoppable(runner)

    def _buildGridRunner(self, axes, instruments, *, samples_per_point=5, settle_s=0.2,
                         traversal=SNAKE, folder=None, allow_unverified_timing=False,
                         allow_simulated=False, return_to_start=True, plane_label='',
                         notes='', laser=None, progress=None) -> MeasurementRunner:
        """The runner behind :meth:`measureRotatorGrid`, not yet started (the
        calibration window starts it on its own thread and can stop it)."""
        controls, values = [], []
        for name, angles in axes:
            controls.append(RotatorManagerControl(self._master.rotatorsManager[name],
                                                  allow_simulated=allow_simulated))
            values.append((name, [float(a) for a in angles]))
        sessions = {name: self._instrument(name).session for name in instruments}
        if not sessions:
            raise ValueError('measureRotatorGrid needs at least one instrument')
        illumination = None
        if laser:
            laserManager = self._master.lasersManager[laser]
            illumination = {'source': laser,
                            'wavelength_nm': float(getattr(laserManager, 'wavelength', 0) or 0)}
        runFolder = Path(folder) if folder else default_runs_folder()
        os.makedirs(runFolder, exist_ok=True)
        runner = MeasurementRunner(
            sequence=grid(values, traversal=traversal),
            controls=controls,
            instruments=sessions,
            folder=runFolder,
            settings=RunSettings(
                samples_per_point=int(samples_per_point),
                settle_s=float(settle_s),
                allow_unverified_timing=bool(allow_unverified_timing),
                return_to_start=bool(return_to_start),
                plane_label=plane_label,
                illumination=illumination,
                notes=notes,
            ),
            owner='rotator grid (script)',
            progress=progress,
        )
        return runner

    def _runStoppable(self, runner) -> RunReport:
        """Run on the calling thread; ImScripting's Stop ends the run after
        the current point, and is delivered to the script once the run's
        data and devices are in order."""
        token = currentCancelToken()
        finished = threading.Event()

        def watch():
            while not finished.wait(0.1):
                if token is not None and token.isStopRequested():
                    runner.stop('stopped from ImScripting')
                    return
        watcher = threading.Thread(target=watch, name='measurement-run-stop-watch', daemon=True)
        watcher.start()
        try:
            report = runner.run()
        finally:
            finished.set()
        self.__logger.info(
            f'Measurement run {report.run_id}: {report.acquisition.value}, '
            f'{report.points_committed}/{report.points_total} points, cleanup '
            f'{report.cleanup.value}' + (f' -> {report.run_file}' if report.run_file else ''))
        checkpoint()        # deliver a pending Stop to the script now
        return report

    # ------------------------------------------------ polarisation calibration
    def _polarisationStore(self) -> PolarisationCalibrationStore:
        return PolarisationCalibrationStore()

    def _buildPolarisationRunner(self, rotators, polarimeter, *, angle_step_deg=10.0,
                                 samples_per_point=3, settle_s=0.2, laser=None,
                                 allow_unverified_timing=False, allow_simulated=False,
                                 notes='', progress=None) -> MeasurementRunner:
        """A grid run of two rotators (first in the beam first) over 0-180°
        in ``angle_step_deg`` steps (a waveplate repeats every 180°), read by
        ``polarimeter``."""
        if len(rotators) != 2 or rotators[0] == rotators[1]:
            raise ValueError('a polarisation calibration needs two different rotators')
        step = float(angle_step_deg)
        if not 1.0 <= step <= 45.0:
            raise ValueError('angle_step_deg must be between 1 and 45')
        angles = [float(a) for a in np.arange(0.0, 180.0, step)]
        runner = self._buildGridRunner(
            [(rotators[0], angles), (rotators[1], angles)], [polarimeter],
            samples_per_point=samples_per_point, settle_s=settle_s,
            allow_unverified_timing=allow_unverified_timing,
            allow_simulated=allow_simulated, plane_label='polarisation calibration',
            notes=notes, laser=laser, progress=progress)
        return runner

    def _finishPolarisationCalibration(self, report, polarimeter, comment='') -> dict:
        if report.run_file is None or report.points_committed < 8:
            raise RuntimeError(
                f'the run ended {report.acquisition.value} with {report.points_committed} '
                f'points{": " + report.detail if report.detail else ""}; no calibration made')
        cal = PolarisationCalibration.from_run_file(report.run_file, instrument=polarimeter,
                                                    comment=comment)
        path = self._polarisationStore().add(cal)
        self.__logger.info(f'Polarisation calibration {cal.id}: {cal.describe()} -> {path}')
        return {'id': cal.id, 'file': str(path), 'run_file': str(report.run_file),
                'description': cal.describe(), 'fit_rms_deg': cal.fit_rms_deg,
                'fit_max_deg': cal.fit_max_deg, 'points': len(cal.points),
                'complete': report.acquisition.value == 'complete'}

    @APIExport()
    def measurePolarisationCalibration(
        self,
        rotators: Sequence[str],
        polarimeter: str,
        angle_step_deg: float = 10.0,
        samples_per_point: int = 3,
        settle_s: float = 0.2,
        laser: Optional[str] = None,
        allow_unverified_timing: bool = False,
        allow_simulated: bool = False,
        comment: str = '',
        progress: Optional[Callable] = None,
    ) -> dict:
        """ Calibrate two waveplates so a polarisation state can be asked for.

        Steps the two ``rotators`` (the one first in the beam first) over
        0-180° in ``angle_step_deg`` steps, reads ``polarimeter`` at every
        pair, fits a two-waveplate model to the measured states and saves the
        calibration next to the laser power calibrations. ``laser`` names the
        laser that lights the polarimeter (its wavelength is recorded).
        Returns ``{'id', 'fit_rms_deg', 'file', 'run_file', ...}``; use
        ``setPolarisation(id, azimuth_deg, ellipticity_deg)`` afterwards. """
        runner = self._buildPolarisationRunner(
            rotators, polarimeter, angle_step_deg=angle_step_deg,
            samples_per_point=samples_per_point, settle_s=settle_s, laser=laser,
            allow_unverified_timing=allow_unverified_timing,
            allow_simulated=allow_simulated, progress=progress)
        return self._finishPolarisationCalibration(self._runStoppable(runner), polarimeter,
                                                   comment)

    @APIExport()
    def getPolarisationCalibrations(self) -> List[dict]:
        """ Saved polarisation calibrations: id, the two rotators, wavelength,
        fit quality, whether simulated or with unverified timing. """
        return [{'id': c.id, 'controls': c.controls, 'wavelength_nm': c.wavelength_nm,
                 'polarimeter': c.instrument, 'fit_rms_deg': c.fit_rms_deg,
                 'simulated': c.simulated, 'verified': c.verified, 'created': c.created,
                 'description': c.describe(), 'comment': c.comment}
                for c in self._polarisationStore().list()]

    @APIExport()
    def setPolarisation(
        self,
        calibration_id: str,
        azimuth_deg: float,
        ellipticity_deg: float,
        polarimeter: Optional[str] = None,
        tolerance_deg: float = 5.0,
        allow_simulated: Optional[bool] = None,
    ) -> dict:
        """ Turn the calibrated waveplates to make a polarisation state:
        azimuth ψ in [-90°, 90°] (0 = horizontal), ellipticity χ in [-45°, 45°]
        (0 linear, +45 right circular by the default convention).

        Refused, with nothing moved, if the calibration says these plates
        cannot reach the state within ``tolerance_deg`` on the Poincaré
        sphere. With ``polarimeter`` (connected) the result also carries the
        state read afterwards and its distance from the request. """
        cal = self._polarisationStore().get(calibration_id)
        req = cal.angles_for(float(azimuth_deg), float(ellipticity_deg),
                             tolerance_deg=float(tolerance_deg))
        simulated = cal.simulated if allow_simulated is None else bool(allow_simulated)
        controls = [RotatorManagerControl(self._master.rotatorsManager[name],
                                          allow_simulated=simulated) for name in cal.controls]
        for control in controls:
            control.apply(req.angles[control.name])
        result = {'angles': dict(req.angles), 'predicted_error_deg': req.predicted_error_deg,
                  'nearest_measured_deg': req.nearest_measured_deg, 'measured': None}
        if polarimeter:
            result['measured'] = self._readPolarisationState(
                polarimeter, float(azimuth_deg), float(ellipticity_deg))
        return result

    def _readPolarisationState(self, polarimeter, azimuth_deg, ellipticity_deg, n=3) -> dict:
        session = self._instrument(polarimeter).session
        window = session.sample_window(session.open_window(allow_unverified=True), n, 10.0)
        if not window.samples:
            raise RuntimeError(f'{polarimeter}: no reading after the move')
        by_quantity = {q.quantity: q for q in session.quantities}
        factors = {'rad': 1.0, 'deg': math.pi / 180.0, '°': math.pi / 180.0}

        def column(quantity, table):
            spec = by_quantity[quantity]
            return np.array([sample.values[spec.name] for sample in window.samples]) \
                * table[(spec.unit or '').strip()]
        agg = aggregate_polarisation(column('polarisation.azimuth', factors),
                                     column('polarisation.ellipticity', factors))
        want = direction_from_angles(math.radians(azimuth_deg), math.radians(ellipticity_deg))
        return {'azimuth_deg': math.degrees(agg.azimuth), 'ellipticity_deg': math.degrees(agg.ellipticity),
                'distance_deg': float(angular_distance_deg(agg.direction, want)),
                'samples': int(agg.n)}

    @APIExport()
    def measureLaserPowerLut(
        self,
        laser: str,
        meter: str,
        drive_values: Sequence[float],
        confirm_dark: Optional[Callable[[], bool]] = None,
        folder: Optional[str] = None,
        samples_per_point: int = 5,
        settle_s: float = 0.2,
        allow_unverified_timing: bool = False,
        notes: str = '',
        progress: Optional[Callable] = None,
    ) -> LaserLutReport:
        """ Measure a laser's power against its raw drive and write the
        ``calibCsvPath`` LUT if the measurement passes acceptance.

        Reserves the laser, the meter and the waveform outputs for the whole
        run: records the laser's value and emission, sets the meter to the
        laser's wavelength, switches emission off and calls ``confirm_dark()``
        -- return True only once the beam is really blocked at the sensor --,
        zeroes the meter, sweeps ``drive_values`` (raw volts / AOTF amplitude,
        bypassing any loaded LUT) and restores the laser on every exit path.

        Returns a report: ``lut_file`` (None if refused, with the reasons in
        ``refused``), ``run`` (the run file and its outcomes) and ``result``.
        Runs go to ``folder`` (default ``ImSwitchConfig/measurement_runs``).
        With ``allow_unverified_timing`` (until the meter's timing is checked
        on hardware) the run is kept but no LUT is written.
        ``importLaserCalibration(report.lut_file)`` adds the LUT to the global
        calibration store, where Hardware → Calibrations… can activate it. """
        if confirm_dark is None:
            raise ValueError(
                'confirm_dark is required: a function that returns True once the beam '
                'is blocked at the sensor (it is called with emission off)')
        laserManager = self._master.lasersManager[laser]
        meterSession = self._instrument(meter).session
        sharedAttrs = self._commChannel.sharedAttrs

        def sharedLaserAttr(attr):
            def get(name):
                key = (_LASER_ATTR_CATEGORY, name, attr)
                if key not in sharedAttrs:
                    raise RuntimeError(
                        f'the state of laser {name!r} is unknown: the setup has no Laser '
                        f'panel, so it cannot be restored after the run')
                return sharedAttrs[key]
            return get

        state = ManagerLaserState(laserManager, get_value=sharedLaserAttr(_LASER_VALUE),
                                  get_enabled=sharedLaserAttr(_LASER_ENABLED))
        state.read_state()          # refuse now, before reserving anything
        runFolder = Path(folder) if folder else default_runs_folder()
        os.makedirs(runFolder, exist_ok=True)
        report = run_laser_lut(
            laser_control=LaserRawDriveControl(laserManager),
            laser=state,
            meter=meterSession,
            folder=runFolder,
            settings=LaserLutSettings(
                drive_values=list(drive_values),
                samples_per_point=int(samples_per_point),
                settle_s=float(settle_s),
                allow_unverified_timing=bool(allow_unverified_timing),
                notes=notes,
            ),
            confirm_dark=confirm_dark,
            progress=progress,
        )
        if report.lut_file is not None:
            self.__logger.info(f'Laser power LUT for {laser}: {report.lut_file}')
        else:
            self.__logger.warning(f'No laser power LUT for {laser}: {"; ".join(report.refused)}')
        return report
