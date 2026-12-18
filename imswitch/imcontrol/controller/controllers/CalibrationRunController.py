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

import time

import numpy as np

from imswitch.imcommon.model import APIExport, dirtools, initLogger
from imswitch.imcontrol.model.calibrations.positioner_scale import (
    PositionerScaleError,
    PositionerScaleResult,
    fit_scale,
    measure_shift,
    save_result,
    write_conversion_to_setup,
)

from ..basecontrollers import ImConWidgetController


class CalibrationRunController(ImConWidgetController):

    def __init__(self, *args, instrumentsController=None, calibrationsController=None,
                 setupModeController=None, confirmDark: Optional[Callable[[], bool]] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)
        self._instruments = instrumentsController
        self._calibrations = calibrationsController
        self._setupModes = setupModeController
        self._confirmDark = confirmDark
        self._runner = None
        self._busy = False
        self._lastScale: Optional[PositionerScaleResult] = None
        if self._widget is not None:
            self._widget.sigScaleStart.connect(self.startPositionerScale)
            self._widget.sigScaleApply.connect(self.applyPositionerScale)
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
            lasers=self._names('lasersManager'),
            positioners=self._names('positionersManager'),
            detectors=self._names('detectorsManager'))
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
        low = getattr(manager, 'valueRangeMin', None)
        high = getattr(manager, 'valueRangeMax', None)
        # A laser without a value range (an on/off source, a Micro-Manager
        # shutter) leaves the drive fields as they are: the user types them.
        if low is not None and high is not None:
            self._widget.setLaserDrive(float(low), float(high),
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

    # ------------------------------------------------- positioner scale
    def _setupFilePath(self):
        from imswitch.imcontrol.model import configfiletools
        options, _ = configfiletools.loadOptions()
        return configfiletools.getSetupFilePath(options.setupFileName)

    def _frame(self, detector, frames: int) -> np.ndarray:
        stack = []
        for _ in range(frames):
            stack.append(np.asarray(detector.getLatestFrameShared(), dtype=float))
            time.sleep(0.05)
        return np.mean(stack, axis=0)

    @staticmethod
    def _scanDriven(detector) -> bool:
        """True for a detector whose pixel size comes from a scan."""
        from imswitch.imcontrol.model.managers.detectors.DetectorManager import DetectorManager
        return (isinstance(detector, DetectorManager)
                and type(detector).pixelSizeUm is not DetectorManager.pixelSizeUm)

    @APIExport()
    def measurePositionerScale(self, positioner: str, detector: str, axis: Optional[str] = None,
                               step_um: Optional[float] = None, settle_s: float = 0.4,
                               frames: int = 3, apply: bool = False,
                               save_to_setup: bool = False) -> dict:
        """ Measure how far a positioner really moves per commanded distance,
        with a camera: step it, take an image after each step, measure how far
        the image moved (phase correlation) and convert with the camera's pixel
        size. The result's ``new_conversion`` is the positioner's conversion
        (µm per volt for NI-DAQ positioners) corrected by the measured factor.

        Needs a camera (area detector) with live images of a sample that has
        structure; refused for a scan-driven detector, whose pixel size comes
        from the positioner itself. ``step_um`` defaults to 5 % of the field
        of view; steps ±1× and ±2× that are made (those the positioner's range
        allows) and the positioner returns to where it was. ``apply`` sets the
        new conversion for this session, for hand moves and scans alike
        (NI-DAQ positioners), ``save_to_setup``
        writes it into the setup file. Returns the numbers and the file with
        the measurement. """
        positioners = dict(self._master.positionersManager)
        detectors = dict(self._master.detectorsManager)
        if positioner not in positioners:
            raise KeyError(f'no positioner {positioner!r} (have: {", ".join(sorted(positioners))})')
        if detector not in detectors:
            raise KeyError(f'no detector {detector!r} (have: {", ".join(sorted(detectors))})')
        manager, cam = positioners[positioner], detectors[detector]
        if self._scanDriven(cam):
            raise PositionerScaleError(
                f'{detector} builds its image by scanning, so its pixel size comes from a '
                f'positioner scale; measure with a camera')
        axis = axis or manager.axes[0]
        if axis not in manager.axes:
            raise KeyError(f'positioner {positioner!r} has no axis {axis!r}')
        if self._acquisitionRunning():
            raise PositionerScaleError(
                'a scan or recording is running; the scale measurement moves the '
                'positioner, so it waits until that has finished')
        # The size of a pixel of the frames the camera delivers: at 2x2
        # binning twice pixelSizeUm, which is the unbinned size.
        from imswitch.imcontrol.model.managers.RecordingManager import framePixelSizeUm
        pixel = float(np.mean(framePixelSizeUm(cam)[-2:]))
        shape = np.asarray(cam.getLatestFrameShared()).shape
        if len(shape) != 2:
            raise PositionerScaleError('the detector does not deliver 2D images')
        step = float(step_um) if step_um else 0.05 * min(shape) * pixel
        start = float(manager.position[axis])
        low, high = (manager.positionRange(axis) if hasattr(manager, 'positionRange')
                     else (-float('inf'), float('inf')))
        steps = [m * step for m in (-2, -1, 1, 2) if low <= start + m * step <= high]
        if len(steps) < 2:
            raise PositionerScaleError(
                f'the positioner range [{low:g}, {high:g}] leaves no room for steps of '
                f'{step:g} µm around {start:g}')
        first, second = self._frame(cam, 1), None
        time.sleep(0.2)
        second = self._frame(cam, 1)
        if np.array_equal(first, second):
            raise RuntimeError(f'{detector} delivers no new images: start its live view')
        reference = self._frame(cam, int(frames))
        shifts, corrs = [], []
        try:
            for dist in steps:
                if manager.setPosition(start + dist, axis) is False:
                    raise RuntimeError(f'{positioner} refused to move to {start + dist:g}')
                time.sleep(float(settle_s))
                dy, dx, corr = measure_shift(reference, self._frame(cam, int(frames)))
                shifts.append((dy, dx))
                corrs.append(corr)
        finally:
            manager.setPosition(start, axis)
        fit = fit_scale(steps, shifts, corrs, pixel)
        old = getattr(manager, 'conversionFactor', None)
        result = PositionerScaleResult(
            positioner=positioner, axis=axis, detector=detector, pixel_um=pixel,
            old_conversion=old, new_conversion=(old * fit.factor if old else None), fit=fit,
            created=time.strftime('%Y-%m-%dT%H:%M:%S'))
        self._lastScale = result
        path = save_result(result, dirtools.getCalibrationsDir())
        info = {'description': result.describe(), 'factor': fit.factor,
                'old_conversion': old, 'new_conversion': result.new_conversion,
                'direction_deg': fit.direction_deg, 'rms_um': fit.rms_um,
                'linearity': fit.linearity, 'file': str(path), 'applied': False, 'saved': False}
        if apply or save_to_setup:
            info.update(self._applyScale(result, apply, save_to_setup))
        return info

    def _acquisitionRunning(self) -> bool:
        """Whether a scan or a recording is under way (False when nobody can say)."""
        # Through __dict__: tests build the controller without QObject.__init__.
        channel = self.__dict__.get('_commChannel')
        try:
            if channel is not None and channel.isScanRunning():
                return True
        except Exception:
            pass
        recording = getattr(self._master, 'recordingManager', None)
        try:
            return bool(getattr(recording, 'record', False))
        except Exception:
            return False

    def _applyScale(self, result, apply: bool, save: bool) -> dict:
        if result.new_conversion is None:
            raise RuntimeError(f'{result.positioner} has no conversion factor to correct')
        done = {}
        if apply:
            manager = dict(self._master.positionersManager)[result.positioner]
            manager.setConversionFactor(result.new_conversion)
            # Scans read the conversion from the setup (GalvoScanDesigner, the
            # NI-DAQ scan engine), not from the manager: without this a hand
            # move would use the new µm per volt and a scan the old one.
            # Through __dict__: a controller built without QObject.__init__
            # raises RuntimeError on a missing attribute.
            setup = self.__dict__.get('_setupInfo')
            info = (getattr(setup, 'positioners', None) or {}).get(result.positioner)
            props = getattr(info, 'managerProperties', None)
            if isinstance(props, dict):
                props['conversionFactor'] = float(result.new_conversion)
            # A scan panel keeps what it built from the old factor (a cached
            # design in volts, the Simple page's reach in µm): tell it.
            channel = self.__dict__.get('_commChannel')
            registry = getattr(channel, 'controllerRegistry', None)
            for controller in list((registry() if callable(registry) else {}).values()):
                changed = getattr(controller, 'positionerScaleChanged', None)
                if callable(changed):
                    try:
                        changed(result.positioner)
                    except Exception:
                        self.__logger.warning(
                            f'{type(controller).__name__} did not take the new scale')
            done['applied'] = True
        if save:
            write_conversion_to_setup(self._setupFilePath(), result.positioner,
                                      result.new_conversion)
            done['saved'] = True
        return done

    def startPositionerScale(self, params: dict) -> bool:
        if not params['positioner'] or not params['detector']:
            self._widget.setStatus('Choose a positioner and a camera.', error=True)
            return False

        def work():
            info = self.measurePositionerScale(
                params['positioner'], params['detector'], step_um=params['step_um'] or None)
            self._ui(lambda: self._widget.setScaleResult(info['description'],
                                                         info['new_conversion'] is not None))
            return info['description']
        return self._start('Measuring positioner scale', work, canStop=False)

    def applyPositionerScale(self, save: bool) -> bool:
        if self._lastScale is None:
            self._widget.setStatus('Measure first.', error=True)
            return False
        try:
            done = self._applyScale(self._lastScale, True, save)
        except Exception as exc:  # noqa: BLE001
            self._widget.setStatus(f'Not applied: {exc}', error=True)
            return False
        self._widget.setStatus('Applied for this session' + (' and saved in the setup file'
                                                             if done.get('saved') else '') + '.')
        return True

    # ----------------------------------- polarisation states as named positions
    #: The states saved when none are given.
    DEFAULT_STATES = {'H': (0.0, 0.0), 'V': (90.0, 0.0), '+45': (45.0, 0.0),
                      '-45': (-45.0, 0.0), 'RCP': (0.0, 45.0), 'LCP': (0.0, -45.0)}

    @APIExport()
    def savePolarisationStates(self, calibration_id: str,
                               states: Optional[dict] = None,
                               save_to_setup: bool = True) -> dict:
        """ Save polarisation states as named positions of the two waveplate
        rotators, so scans, setup modes and scripts select them by name
        (``setRotatorNamedPosition(rotator, id)``) like any rotator position.

        ``states`` maps a name to ``(azimuth_deg, ellipticity_deg)``; default
        H, V, +45, -45, RCP, LCP. Each name becomes the position ``pol-<name>``
        on both rotators (same label), replacing one saved before under that
        name; other named positions are kept. The positions are commands only
        (``matchByAngle=False``): a state needs both rotators, so one rotator's
        angle does not identify it and states may share a plate angle. All
        states are computed from the calibration first, and nothing is saved
        if one is unreachable. ``save_to_setup`` writes them
        into the setup file; otherwise they last for this session. """
        from dataclasses import replace

        from imswitch.imcontrol.model import configfiletools
        from imswitch.imcontrol.model.calibrations.polarisation import (
            PolarisationCalibrationStore)
        from imswitch.imcontrol.model.SetupInfo import RotatorNamedPositionInfo

        cal = PolarisationCalibrationStore().get(calibration_id)
        states = dict(states or self.DEFAULT_STATES)
        ids, angles = {}, {c: {} for c in cal.controls}
        for name, (psi, chi) in states.items():
            slug = self._slug(name)
            if not slug:
                raise ValueError(f'unusable state name {name!r}')
            request = cal.angles_for(float(psi), float(chi))
            ids[name] = f'pol-{slug}'
            for control in cal.controls:
                angles[control][name] = request.angles[control]
        managers = dict(self._master.rotatorsManager)
        candidates = {}
        for control in cal.controls:
            manager = managers[control]
            positions = {k: v for k, v in manager.getNamedPositions().items()
                         if k not in ids.values()}
            for name in states:
                positions[ids[name]] = RotatorNamedPositionInfo(
                    label=str(name), angleDeg=float(angles[control][name]),
                    matchByAngle=False)
            try:
                candidates[control] = (manager, positions, manager.namedPositionInfo(positions))
            except ValueError as exc:
                raise ValueError(
                    f'rotator {control!r} cannot hold these states: {exc}. Two states '
                    f'that need the same angle on one rotator cannot both be named '
                    f'positions of it.') from exc
        if save_to_setup:
            options = configfiletools.loadOptions()[0]
            staged = replace(self._setupInfo, rotators={
                **self._setupInfo.rotators, **{c: v[2] for c, v in candidates.items()}})
            configfiletools.saveSetupInfo(
                options, staged, sections=[('rotators', c, 'namedPositions') for c in candidates])
            for control, (_, _, info) in candidates.items():
                self._setupInfo.rotators[control] = info
        for control, (manager, positions, info) in candidates.items():
            manager._rotatorInfo = info
        return {'positions': {ids[n]: {c: angles[c][n] for c in cal.controls} for n in states},
                'rotators': list(cal.controls), 'saved_to_setup': bool(save_to_setup)}

    @APIExport()
    def savePolarisationModes(self, calibration_id: str, states: Optional[dict] = None,
                              group: str = 'Polarisation', save_to_setup: bool = True) -> dict:
        """ Make each polarisation state a setup mode of its own, in a setup
        mode group for the two waveplate rotators, so choosing a mode turns
        both rotators to the state (shortcuts, scans and the setup modes panel
        work as for any mode).

        First saves the states as named rotator positions
        (:meth:`savePolarisationStates`); each mode then *follows* its named
        position, with the angle as fallback, so recalibrating (saving the
        states again) moves the modes along. The group is created if missing
        and takes only the two rotators' positions: a mode of this group
        changes nothing else. Returns the mode names and the group id. """
        if self._setupModes is None:
            raise RuntimeError('this setup has no setup modes')
        saved = self.savePolarisationStates(calibration_id, states, save_to_setup=save_to_setup)
        rotators = saved['rotators']
        wanted = dict(states or self.DEFAULT_STATES)
        existing = {g['label'].strip().casefold(): g for g in self._setupModes.listSetupModeGroups()}
        grp = existing.get(group.strip().casefold()) or self._setupModes.createSetupModeGroup(group)
        items = [f'rotator/{r}/position' for r in rotators]
        modes = []
        for name in wanted:
            positionId = next(k for k in saved['positions'] if k == f'pol-{self._slug(name)}')
            state = {'rotators': {r: {'position_source': {
                'kind': 'follow', 'reference': positionId,
                'fallback': saved['positions'][positionId][r]}} for r in rotators}}
            modeName = f'{group} {name}'
            self._setupModes.saveSetupModeFromState(
                modeName, {'Rotator': state}, includedComponents=['Rotator'],
                groupId=grp['id'], selectedScopes={'Rotator': {'kind': 'items', 'items': items}},
                description=f'Polarisation state {name} (calibration {calibration_id})')
            modes.append(modeName)
        return {'group': grp['id'], 'modes': modes, 'positions': saved['positions']}

    @staticmethod
    def _slug(name) -> str:
        import re
        return re.sub(r'[^0-9A-Za-z+-]+', '_', str(name).strip()).strip('_')
