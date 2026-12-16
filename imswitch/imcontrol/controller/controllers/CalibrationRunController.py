"""Measure calibrations from ImControl (Hardware → Measure calibration…).

Drives ``InstrumentsController`` (the same code the scripting API uses) from a
window: no calibration exists that only a script can make. The window only
displays and reports clicks; the decisions, the run and its stop are here.
A run goes on a background thread and can be stopped; the finished
calibration is stored where the scripting API and the Calibrations window
find it.
"""
from __future__ import annotations

import threading
from typing import Callable, List, Optional

import numpy as np

from imswitch.imcommon.model import APIExport, initLogger

from ..basecontrollers import ImConWidgetController


class CalibrationRunController(ImConWidgetController):

    def __init__(self, *args, instrumentsController=None, calibrationsController=None,
                 confirmDark: Optional[Callable[[], bool]] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)
        self._instruments = instrumentsController
        self._calibrations = calibrationsController
        self._confirmDark = confirmDark
        self._runner = None
        self._busy = False
        if self._widget is not None:
            self._widget.sigRefreshRequested.connect(self.refresh)
            self._widget.sigPolarisationStart.connect(self.startPolarisation)
            self._widget.sigStopRequested.connect(self.stop)
            self._widget.sigSetPolarisation.connect(self.setPolarisation)
            self._widget.sigLaserStart.connect(self.startLaserPower)
            self._widget.laserCombo.currentIndexChanged.connect(lambda _: self._showLaserDrive())
            self.refresh()

    # ------------------------------------------------------------------ facts
    def _names(self, attr) -> List[str]:
        manager = getattr(self._master, attr, None)
        try:
            return sorted(dict(manager))
        except Exception:  # noqa: BLE001 - no such devices in this setup
            return []

    def _instrumentNames(self, quantity) -> List[str]:
        names = []
        for name, manager in sorted(self._instruments._instruments().items()):
            if any(q.quantity == quantity for q in manager.session.quantities):
                names.append(name)
        return names

    def refresh(self):
        if self._widget is None:
            return
        self._widget.setChoices(
            rotators=self._names('rotatorsManager'),
            polarimeters=self._instrumentNames('polarisation.azimuth'),
            meters=self._instrumentNames('optical.power'),
            lasers=self._names('lasersManager'))
        calibrations = sorted(self._instruments.getPolarisationCalibrations(),
                              key=lambda c: c['created'], reverse=True)
        self._widget.setCalibrations([(f"{c['description']} ({c['created'][:10]})", c['id'])
                                      for c in calibrations])
        self._showLaserDrive()

    def _showLaserDrive(self):
        name = self._widget.laserCombo.currentText()
        try:
            manager = dict(getattr(self._master, 'lasersManager', None) or {}).get(name)
        except Exception:  # noqa: BLE001
            manager = None
        if manager is not None:
            self._widget.setLaserDrive(float(manager.valueRangeMin), float(manager.valueRangeMax),
                                       str(getattr(manager, 'rawValueUnits', '') or ''))

    # ------------------------------------------------------------- background
    def _ui(self, callback):
        self._invokeOnControllerThreadIfNeeded(callback)

    def _start(self, label: str, work: Callable[[], str], canStop: bool) -> bool:
        if self._busy:
            self._widget.setStatus('Another measurement is running.', error=True)
            return False
        self._busy = True
        self._widget.setBusy(True, canStop=canStop)
        self._widget.setStatus(f'{label}…')

        def run():
            try:
                message, error = work(), False
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self.__logger.warning(f'{label} failed: {exc}')
                message, error = f'{label} failed: {exc}', True
            self._ui(lambda: self._finish(message, error))
        threading.Thread(target=run, name=f'calibration-{label}', daemon=True).start()
        return True

    def _finish(self, message, error):
        self._busy = False
        self._runner = None
        self._widget.setBusy(False)
        self._widget.setStatus(message, error=error)
        self.refresh()

    def _progress(self, event):
        self._ui(lambda: self._widget.setProgress(event.point + 1, event.total))

    def stop(self):
        runner = self._runner
        if runner is not None:
            runner.stop('stopped from the Measure calibration window')
            self._widget.setStatus('Stopping after this point…')

    # ----------------------------------------------------------- polarisation
    def startPolarisation(self, params: dict) -> bool:
        """Measure two waveplates; ``params`` as the window sends them."""
        try:
            runner = self._instruments._buildPolarisationRunner(
                params['rotators'], params['polarimeter'],
                angle_step_deg=params['angle_step_deg'],
                samples_per_point=params['samples_per_point'], laser=params.get('laser'),
                allow_unverified_timing=params['allow_unverified_timing'],
                allow_simulated=params['allow_simulated'], progress=self._progress)
        except Exception as exc:  # noqa: BLE001
            self._widget.setStatus(f'Cannot start: {exc}', error=True)
            return False
        self._runner = runner

        def work():
            report = runner.run()
            info = self._instruments._finishPolarisationCalibration(
                report, params['polarimeter'])
            tail = '' if info['complete'] else ' (the run was stopped early)'
            return f"Saved: {info['description']}{tail}"
        return self._start('Measuring polarisation', work, canStop=True)

    def setPolarisation(self, calibrationId: str, azimuth: float, ellipticity: float) -> bool:
        if not calibrationId:
            self._widget.setStatus('Measure a calibration first.', error=True)
            return False
        polarimeter = self._widget.polarimeterCombo.currentText() or None
        manager = self._instruments._instruments().get(polarimeter) if polarimeter else None
        if manager is None or not manager.connected:
            polarimeter = None

        def work():
            result = self._instruments.setPolarisation(
                calibrationId, azimuth, ellipticity, polarimeter=polarimeter)
            angles = ', '.join(f'{k} {v:.1f}°' for k, v in result['angles'].items())
            text = f"Turned to {angles}; expected within {result['predicted_error_deg']:.1f}°."
            if result['measured']:
                m = result['measured']
                text += (f" Polarimeter reads ψ={m['azimuth_deg']:.1f}°, "
                         f"χ={m['ellipticity_deg']:.1f}° ({m['distance_deg']:.1f}° away).")
            return text
        return self._start('Setting polarisation', work, canStop=False)

    # ------------------------------------------------------------- laser power
    def _askDark(self) -> bool:
        if self._confirmDark is not None:
            return bool(self._confirmDark())
        answer, done = [], threading.Event()

        def ask():
            answer.append(self._widget.askBeamBlocked())
            done.set()
        self._ui(ask)
        done.wait()
        return bool(answer and answer[0])

    def startLaserPower(self, params: dict) -> bool:
        if not params['laser'] or not params['meter']:
            self._widget.setStatus('Choose a laser and a power meter.', error=True)
            return False
        drive = [float(v) for v in np.linspace(params['min'], params['max'], params['points'])]

        def work():
            report = self._instruments.measureLaserPowerLut(
                params['laser'], params['meter'], drive, confirm_dark=self._askDark,
                samples_per_point=params['samples_per_point'],
                allow_unverified_timing=params['allow_unverified_timing'],
                progress=self._progress)
            if report.lut_file is None:
                raise RuntimeError('no calibration was made: ' + ('; '.join(report.refused)
                                                                   or 'the run did not pass'))
            ids = []
            done = threading.Event()

            def importIt():
                try:
                    if self._calibrations is not None:
                        ids.append(self._calibrations.importLaserCalibration(
                            str(report.lut_file), params['laser']))
                finally:
                    done.set()
            self._ui(importIt)
            done.wait()
            return (f"Saved the power calibration of {params['laser']} "
                    f"({'stored; activate it in Hardware → Calibrations…' if ids else str(report.lut_file)})")
        return self._start('Measuring laser power', work, canStop=False)
