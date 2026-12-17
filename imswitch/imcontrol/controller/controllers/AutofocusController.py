import threading

import numpy as np
from qtpy import QtCore

from imswitch.imcommon.model import APIExport
from imswitch.imcontrol.model.managers import LeasePurpose
from ..basecontrollers import ImConWidgetController, _missingDevices
from .._fresh_frame import FRESH_FRAME_TIMEOUT_S, grab_fresh_frame

_Z_AXIS = 'Z'
_SETTLE_S = 0.15  # default post-move settle; autofocus.settleTimeMs overrides it
_FRESH_FRAME_CONSUMER_KEY = 'autofocus'
_CLOSE_JOIN_TIMEOUT_S = 2.0
# How long a starting scan waits for autofocus to let go of the Z axis. Bounded
# because blocking a scan indefinitely on a wedged positioner call is worse than
# the brief overlap it prevents.
_SCAN_HANDOFF_TIMEOUT_S = 2.0
# The panel's and the API's search when none is given, in the unit of the Z
# positioner (µm): the same numbers as AutofocusWidget.DEFAULT_*.
_DEFAULT_RANGE = 10.0
_DEFAULT_STEP = 0.5
# More frames than this in one search is a typing mistake (a step in nm), and
# would hold the camera and the Z axis for minutes.
_MAX_STEPS = 400


def estimateFocus(zPositions, sharpness):
    """``(z, atEdge)``: where the sharpness curve of a search peaks.

    The sharpest position, refined by the parabola through it and its two
    neighbours (never beyond them). One parabola through the whole sweep, as
    was fitted before, is pulled off a narrow peak by the flat wings on either
    side of it. ``atEdge`` says the sharpest frame was the first or the last
    one: the focus may lie outside the range that was searched.
    """
    z = np.asarray(zPositions, dtype=float)
    values = np.asarray(sharpness, dtype=float)
    best = int(np.argmax(values))
    if best == 0 or best == len(z) - 1:
        return float(z[best]), True
    z0, z1, z2 = z[best - 1:best + 2]
    y0, y1, y2 = values[best - 1:best + 2]
    denominator = (z0 - z1) * (z0 - z2) * (z1 - z2)
    a = (z2 * (y1 - y0) + z1 * (y0 - y2) + z0 * (y2 - y1)) / denominator
    b = (z2 * z2 * (y0 - y1) + z1 * z1 * (y2 - y0) + z0 * z0 * (y1 - y2)) / denominator
    if not np.isfinite(a) or not np.isfinite(b) or a >= 0:
        return float(z1), False
    vertex = -b / (2 * a)
    return float(np.clip(vertex, min(z0, z2), max(z0, z2))), False


class AutofocusController(ImConWidgetController):
    """Linked to AutofocusWidget."""

    sigFocusDone = QtCore.Signal(float)  # optimal z position
    sigFocusStopped = QtCore.Signal()
    sigFocusMessage = QtCore.Signal(str)  # what the search did, for the panel

    def isFocusing(self):
        """Whether an autofocus search is running (read by the after-recording hold)."""
        return bool(self.__dict__.get('_focusing', False))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._focusAcqHandle = None
        self._focusThread = None
        self._focusCancel = threading.Event()
        self._focusLeaseLock = threading.Lock()
        self._closed = False
        self._focusing = False
        # Depth-counted like the focus lock's: workflows publish these signals
        # themselves, so a duplicate start must not be cleared by a single end.
        self._scanDepth = 0
        self._scanActive = False
        self._yieldActuator = False

        if self._setupInfo.autofocus is None:
            return

        missing = _missingDevices(
            self._master, detector=self._setupInfo.autofocus.camera,
            positioner=self._setupInfo.autofocus.positioner)
        if missing:
            # A device autofocus needs did not start: the panel stays inert (as
            # for a setup without autofocus) instead of ending startup.
            self._logger.warning('Autofocus disabled: ' + '; '.join(missing))
            self._widget.setEnabled(False)
            self._widget.setToolTip('Autofocus disabled: ' + '; '.join(missing))
            return

        self.camera = self._setupInfo.autofocus.camera
        self.positioner = self._setupInfo.autofocus.positioner

        # The camera is not started here: building the panel touches no
        # hardware. It runs only while a focus search does -- see
        # _startFocusCameraAcquisition() and _onFocusStopped().

        self._widget.focusButton.clicked.connect(self._onFocusButton)
        self.sigFocusDone.connect(self._onFocusDone)
        self.sigFocusStopped.connect(self._onFocusStopped)
        self.sigFocusMessage.connect(self._showStatus)

        self._commChannel.sigScanStarting.connect(self._onScanStarting)
        self._commChannel.sigScanEnded.connect(self._onScanEnded)

    def _onScanStarting(self):
        """A scan is about to take the hardware; hand the Z axis over.

        This is a handoff, not a request. Setting the cancel event and
        returning let the scan start while the worker was still mid-sweep --
        and its ``finally`` restores the starting Z, so cancelling could itself
        issue a move *after* the waveform was running. The worker is therefore
        told to abandon the axis where it stands, and this waits for it to
        actually leave before the scan proceeds.
        """
        if self.__dict__.get('_closed', False):
            return
        self._scanDepth = self.__dict__.get('_scanDepth', 0) + 1
        self._scanActive = True
        if not self.__dict__.get('_focusing', False):
            return

        self._logger.warning('Autofocus cancelled: a scan took the Z axis.')
        # Suppress the restore-to-start move: the scan owns the axis from here,
        # and its own return-to-center defines the final position.
        self._yieldActuator = True
        cancel = self.__dict__.get('_focusCancel')
        if cancel is not None:
            cancel.set()

        worker = self.__dict__.get('_focusThread')
        if worker is None or worker is threading.current_thread():
            return
        worker.join(_SCAN_HANDOFF_TIMEOUT_S)
        if worker.is_alive():
            # Bounded on purpose: blocking the scan indefinitely on a wedged
            # positioner call would be worse than the overlap it prevents.
            self._logger.error(
                'Autofocus did not release the Z axis within '
                f'{_SCAN_HANDOFF_TIMEOUT_S:g} s; the scan is starting anyway '
                'and the two may briefly drive it together.'
            )

    def _onScanEnded(self):
        if self.__dict__.get('_closed', False):
            return
        depth = self.__dict__.get('_scanDepth', 0)
        if depth <= 0:
            # Never clear on an end we did not see a start for.
            return
        self._scanDepth = depth - 1
        self._scanActive = self._scanDepth > 0

    def closeEvent(self) -> bool:
        self._closed = True

        comm = self.__dict__.get('_commChannel')
        if comm is not None:
            for signalName, slot in (
                ('sigScanStarting', self._onScanStarting),
                ('sigScanEnded', self._onScanEnded),
            ):
                signal = getattr(comm, signalName, None)
                if signal is not None:
                    try:
                        signal.disconnect(slot)
                    except Exception:
                        pass

        cancel = self.__dict__.get('_focusCancel')
        if cancel is not None:
            cancel.set()

        focusThread = self.__dict__.get('_focusThread')
        if focusThread is not None and focusThread is not threading.current_thread():
            focusThread.join(_CLOSE_JOIN_TIMEOUT_S)

        # Never disarm the camera while the worker may still be reading it.
        # If a backend call is blocked beyond the bounded GUI-close wait, the
        # worker releases the handle itself from its finally block.
        if focusThread is None or not focusThread.is_alive():
            self._releaseFocusLease()
        else:
            self._logger.warning(
                'Autofocus is still stopping; its camera lease will be '
                'released by the worker when the active hardware call returns.'
            )
        super().closeEvent()
        return self.shutdownComplete()

    def shutdownComplete(self) -> bool:
        """Return whether the autofocus worker and camera lease are gone."""
        focusThread = self.__dict__.get('_focusThread')
        return (
            (focusThread is None or not focusThread.is_alive())
            and self.__dict__.get('_focusAcqHandle') is None
            and not self.__dict__.get('_focusing', False)
        )

    def _releaseFocusLease(self):
        lock = self.__dict__.get('_focusLeaseLock')
        if lock is None:
            lock = threading.Lock()
            self._focusLeaseLock = lock
        with lock:
            handle = self.__dict__.get('_focusAcqHandle')
            if handle is None:
                return
            try:
                self._master.detectorsManager.release(handle)
            except Exception as e:
                self._logger.error(
                    f'Failed to release autofocus detector lease: {e}',
                    exc_info=True,
                )
            finally:
                self._focusAcqHandle = None

    def _onFocusButton(self):
        values = self._validateFocusInputs(
            self._widget.zStepRangeEdit.text(),
            self._widget.zStepSizeEdit.text(),
        )
        if values is None:
            self._onFocusStopped()
            return
        rangez, resolutionz = values
        self.autoFocus(rangez, resolutionz)

    def _validateFocusInputs(self, rangez, resolutionz):
        try:
            rangez = float(rangez)
            resolutionz = float(resolutionz)
        except (TypeError, ValueError):
            self._refuse('Autofocus range and step size must be finite positive numbers.')
            return None
        if (
            not np.isfinite(rangez)
            or not np.isfinite(resolutionz)
            or rangez <= 0
            or resolutionz <= 0
        ):
            self._refuse('Autofocus range and step size must be finite positive numbers.')
            return None
        if rangez / resolutionz > _MAX_STEPS:
            self._refuse(
                f'Autofocus not started: a range of {rangez:g} in steps of '
                f'{resolutionz:g} is {int(np.ceil(rangez / resolutionz))} frames '
                f'(at most {_MAX_STEPS}). Both are in the unit of the Z positioner.')
            return None
        return rangez, resolutionz

    def _refuse(self, message):
        self._logger.warning(message)
        self._showStatus(message)

    @QtCore.Slot(str)
    def _showStatus(self, message):
        if self.__dict__.get('_closed', False):
            return
        setStatus = getattr(self.__dict__.get('_widget'), 'setStatus', None)
        if callable(setStatus):
            setStatus(message)

    @APIExport(runOnUIThread=True)
    def autoFocus(self, rangez: float = _DEFAULT_RANGE,
                  resolutionz: float = _DEFAULT_STEP) -> None:
        """Start an autofocus search and return at once.

        Moves Z through ``rangez`` (half below and half above where it is now)
        in steps of ``resolutionz``, both in the unit of the Z positioner
        (µm), takes a frame at each, and ends on the sharpest position
        (gradient variance, refined between the frames around the peak). The
        panel's defaults are the defaults here: 10 and 0.5.
        """
        values = self._validateFocusInputs(rangez, resolutionz)
        if values is None:
            if not self.__dict__.get('_closed', False):
                self._onFocusStopped()
            return
        rangez, resolutionz = values
        if self._focusing or self.__dict__.get('_closed', False):
            return
        if self.__dict__.get('_scanActive', False):
            # Autofocus sweeps Z from a worker thread. On a rig where it
            # targets the same actuator a scan is driving, that is the same
            # conflict the focus lock yields for.
            self._refuse(
                'Autofocus cannot start while a scan is running; it would '
                'drive the Z axis against the scan waveform.'
            )
            if not self.__dict__.get('_closed', False):
                self._onFocusStopped()
            return
        self._focusCancel.clear()
        self._yieldActuator = False
        if not self._startFocusCameraAcquisition():
            self._showStatus(f'Autofocus could not start its camera '
                             f'{self.__dict__.get("camera")}; see the log.')
            self._onFocusStopped()
            return
        self._focusing = True
        self._showStatus(f'Searching {rangez:g} µm in steps of {resolutionz:g} µm…')
        self._widget.focusButton.setText('Focusing...')
        self._widget.focusButton.setEnabled(False)

        self._focusThread = threading.Thread(
            target=self._runFocus,
            args=(rangez, resolutionz),
            daemon=True,
        )
        try:
            self._focusThread.start()
        except Exception as e:
            self._focusing = False
            self._logger.error(
                f'Autofocus worker could not start: {e}', exc_info=True
            )
            self._onFocusStopped()

    def _startFocusCameraAcquisition(self) -> bool:
        """Take the FOCUS lease on the autofocus camera for one search.

        A FOCUS lease instead of reaching past the DetectorsManager to the
        sub-manager: the camera is refcounted, so an unrelated global stop
        cannot disarm it underneath the search, and FOCUS leases are excluded
        from the user-visible acquisition signals. Taken when a search starts
        rather than when the panel is built, so that adding the panel --
        at startup or while ImSwitch runs -- starts no camera; released by
        _onFocusStopped() once the search is over (or, on close, by
        closeEvent() / the worker). A camera that is already running for
        another lease is not restarted: the lease only adds a reference.
        Returns whether the camera is leased.
        """
        if self.__dict__.get('_focusAcqHandle') is not None:
            return True
        try:
            self._focusAcqHandle = self._master.detectorsManager.acquire(
                [self.camera], LeasePurpose.FOCUS
            )
        except Exception as e:
            self._logger.error(
                f'Autofocus could not start its camera '
                f'{self.__dict__.get("camera")}: {e}',
                exc_info=True,
            )
            return False
        return True

    def _runFocus(self, rangez: float, resolutionz: float) -> None:
        positioner = None
        current_z = None
        completed = False
        failure = None
        try:
            positioner = self._master.positionersManager[self.positioner]
            detector = self._master.detectorsManager[self.camera]

            settle_s = self._settleSeconds()
            current_z = positioner.position[_Z_AXIS]
            n_intervals = max(2, int(np.ceil(rangez / resolutionz)))
            z_positions = np.linspace(
                current_z - rangez / 2,
                current_z + rangez / 2,
                n_intervals + 1,
            ).tolist()

            focus_vals = []
            for z in z_positions:
                if self._focusCancel.is_set():
                    return
                positioner.setPosition(z, _Z_AXIS)
                if self._focusCancel.wait(settle_s):
                    return
                # A frame that started exposing after the move, not the newest
                # buffered one (which, at an exposure longer than the settle,
                # is the previous Z position's).
                frame, fresh = grab_fresh_frame(
                    detector, _FRESH_FRAME_CONSUMER_KEY,
                    should_stop=self._focusCancel.is_set, logger=self._logger,
                )
                if self._focusCancel.is_set() or frame is None:
                    return
                if not fresh:
                    self._logger.warning(
                        f'Autofocus: no fresh frame within '
                        f'{FRESH_FRAME_TIMEOUT_S:g} s at Z = {z:.2f}; using the '
                        f'newest buffered frame, which may predate the move.'
                    )
                img = np.asarray(frame).astype(np.float64)
                gx = np.diff(img, axis=1)
                gy = np.diff(img, axis=0)
                focus_vals.append(float(np.var(gx) + np.var(gy)))

            if self._focusCancel.is_set():
                return
            z_focus, at_edge = estimateFocus(z_positions, focus_vals)

            if self._focusCancel.is_set():
                return
            positioner.setPosition(z_focus, _Z_AXIS)
            if self._focusCancel.is_set():
                return
            completed = True
            message = f'Focus at Z = {z_focus:.2f} µm (was {current_z:.2f})'
            if at_edge:
                message += (
                    '. The sharpest frame was at the end of the range: the '
                    'focus may lie beyond it. Search again from here, or '
                    'with a larger range.')
                self._logger.warning(f'Autofocus: {message}')
            else:
                self._logger.info(f'Autofocus: {message}')

            if not self._closed:
                QtCore.QMetaObject.invokeMethod(
                    self, '_updatePlot',
                    QtCore.Qt.QueuedConnection,
                    QtCore.Q_ARG('PyQt_PyObject', z_positions + [z_focus]),
                    QtCore.Q_ARG('PyQt_PyObject', focus_vals),
                )
                self._emitMessage(message)
                self.sigFocusDone.emit(z_focus)

        except Exception as e:
            self._logger.error(f'Autofocus failed: {e}', exc_info=True)
            failure = f'Search failed: {e}'
        finally:
            if self.__dict__.get('_yieldActuator', False):
                # A scan took the axis. Restoring our starting Z here would be
                # a move issued into a running waveform.
                self._logger.warning(
                    'Autofocus left the Z axis where the scan found it; its '
                    'starting position was not restored.'
                )
            elif (
                not completed
                and positioner is not None
                and current_z is not None
            ):
                try:
                    positioner.setPosition(current_z, _Z_AXIS)
                    restored = f'Z is back at {current_z:.2f} µm.'
                except Exception as e:
                    self._logger.error(
                        f'Autofocus could not restore the starting Z position: {e}',
                        exc_info=True,
                    )
                    restored = f'Z could not be put back at {current_z:.2f} µm: {e}'
                if not self._closed:
                    self._emitMessage(f'{failure or "Search stopped."} {restored}')
            elif not completed and failure and not self._closed:
                self._emitMessage(failure)
            self._focusing = False
            if self._closed:
                self._releaseFocusLease()
            else:
                try:
                    self.sigFocusStopped.emit()
                except RuntimeError:
                    # Bare controller shells used by tests are not always
                    # initialized as QObjects. Production controllers are.
                    pass

    def _settleSeconds(self):
        """The declared post-move settle, or the module default without one."""
        try:
            declared = getattr(self._setupInfo.autofocus, 'settleTimeMs', None)
        except Exception:
            declared = None
        return _SETTLE_S if declared is None else float(declared) / 1000.0

    def _emitMessage(self, message):
        try:
            self.sigFocusMessage.emit(message)
        except RuntimeError:
            pass                  # a bare controller shell (tests), as below

    @QtCore.Slot(object, object)
    def _updatePlot(self, z_positions, focus_vals):
        # The Z the search ended on rides behind the swept positions.
        z_positions, z_focus = z_positions[:-1], z_positions[-1]
        showSearch = getattr(self._widget, 'showSearch', None)
        if callable(showSearch):
            showSearch(z_positions, focus_vals, z_focus)
        else:
            self._widget.focusPlotCurve.setData(z_positions, focus_vals)

    @QtCore.Slot(float)
    def _onFocusDone(self, z_focus: float):
        if self._closed:
            return
        self._onFocusStopped()

    @QtCore.Slot()
    def _onFocusStopped(self):
        # The search is over: let the camera go, as at close. Never while a
        # search is still running -- an input rejected while one runs also
        # lands here, and the worker is reading the camera.
        if not self.__dict__.get('_focusing', False):
            self._releaseFocusLease()
        if self.__dict__.get('_closed', False):
            return
        self._widget.focusButton.setText('Autofocus')
        self._widget.focusButton.setEnabled(True)
        self._widget.focusButton.setChecked(False)


# Copyright (C) 2020-2021 ImSwitch developers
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
