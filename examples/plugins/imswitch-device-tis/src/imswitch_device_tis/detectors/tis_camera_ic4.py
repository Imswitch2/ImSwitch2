"""DetectorManager for The Imaging Source cameras via IC Imaging Control 4."""

from __future__ import annotations

import numpy as np

from imswitch.imcontrol.model.devices import (
    DeviceId, DeviceLifecycleAction, DeviceLifecycleCapabilities,
    DeviceLifecycleNotSupportedError, DeviceLifecycleResult,
    DeviceRuntimeMode, HardwareDeviceId,
)
from imswitch.pluginapi import (
    DetectorManager, DetectorListParameter, DetectorNumberParameter,
)

try:
    from imswitch.imcommon.model import initLogger
except Exception:  # pragma: no cover - only when run outside ImSwitch
    import logging

    def initLogger(owner, instanceName=None):
        name = type(owner).__name__
        if instanceName:
            name = f"{name}.{instanceName}"
        return logging.getLogger(name)


class _IC4Lifecycle:
    """Reconnect one IC4 TIS camera without replacing its detector manager.

    Mirrors the lifecycle of the in-tree ``TISManager``: the detectors manager
    keeps acquisition away from the camera for the duration, the manager swaps
    its backend, and the camera is left idle.
    """

    def __init__(self, manager, detectorsManager, detectorName):
        self._manager = manager
        self._detectorsManager = detectorsManager
        self._detectorName = detectorName
        self.hardware_id = HardwareDeviceId(
            category='detector', key=f'detector:{detectorName}'
        )
        self.capabilities = DeviceLifecycleCapabilities(reconnect=True)

    def _unsupported(self, action):
        raise DeviceLifecycleNotSupportedError(
            f'IC4 TIS lifecycle does not yet support {action.value}.'
        )

    def connect(self):
        return self._unsupported(DeviceLifecycleAction.CONNECT)

    def disconnect(self):
        return self._unsupported(DeviceLifecycleAction.DISCONNECT)

    def probe(self):
        return self._unsupported(DeviceLifecycleAction.PROBE)

    def shutdown(self):
        return self._unsupported(DeviceLifecycleAction.SHUTDOWN)

    def reconnect(self):
        device_id = DeviceId('detector', self._detectorName)
        with self._detectorsManager.detectorLifecycleMaintenance(
            self._detectorName
        ):
            try:
                hardware_connected = self._manager._reconnectCameraBackend()
            except Exception as exc:
                self._manager._setConnectionError(
                    exc, summary='IC4 TIS camera reconnect failed'
                )
                return DeviceLifecycleResult(
                    hardware_id=self.hardware_id,
                    action=DeviceLifecycleAction.RECONNECT,
                    success=False,
                    summary='IC4 TIS camera reconnect failed',
                    details=str(exc),
                    affected_device_ids=(device_id,),
                )

            # A completed backend replacement makes any stop failure from the
            # retired backend obsolete, including real -> mock fallback.
            self._detectorsManager.clearFaultAfterHardwareReplacement(
                self._detectorName
            )

        if hardware_connected:
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.RECONNECT,
                success=True,
                summary='IC4 TIS camera reconnected; acquisition remains stopped',
                affected_device_ids=(device_id,),
            )

        if self._manager._configuredForMock:
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.RECONNECT,
                success=True,
                summary=(
                    'Mock IC4 TIS camera reinitialized; acquisition remains '
                    'stopped'
                ),
                affected_device_ids=(device_id,),
            )

        return DeviceLifecycleResult(
            hardware_id=self.hardware_id,
            action=DeviceLifecycleAction.RECONNECT,
            success=False,
            summary='IC4 TIS hardware reconnect failed; mock fallback active',
            details=self._manager.connectionStatusDetails,
            affected_device_ids=(device_id,),
        )


class TISCameraIC4Manager(DetectorManager):
    """DetectorManager for TIS cameras on the IC4 SDK.

    Replaces the in-tree ``TISManager``, which drives the same hardware through
    the legacy ``pyicic``/IC3 wrapper and cannot capture one distinct frame per
    hardware trigger. The retired migration plan is in git history (``tis-camera-ic4-migration.md``).

    This manager deliberately does **not** claim the ``TISManager`` name. The
    registry resolves plugin contributions ahead of in-tree managers, so an alias
    would silently swap every existing TIS setup onto this driver on ``pip
    install`` — a hardware-affecting change with nothing but a log warning.
    Migration is opt-in per setup file until the rig signs off.

    Manager properties:

    - ``cameraSerial`` -- camera serial number (str or null). null opens the
      first available camera; a value starting with ``"MOCK_"`` loads the mock
      camera for headless testing. Serial rather than list index on purpose: an
      index is positional and silently rebinds when USB enumeration order
      changes.
    - ``cameraPixelSizeUm`` -- optically effective (sample-plane) pixel size in
      micrometers. Exposed as the ``'Camera pixel size'`` parameter. Default 0.15.
    - ``maxQueuedFrames`` -- bound on retained undrained frames. Default 256.
    - ``pixelFormat`` -- GenICam PixelFormat, e.g. ``"Mono8"`` / ``"Mono16"``.
      null leaves the device default.
    - ``defaults`` -- dict of initial values:
        - ``exposure_us`` (default 5000), ``gain`` (default 0)
        - ``trigger_mode``: ``'Off'`` | ``'Hardware'`` (default ``'Off'``)
        - ``trigger_source``: e.g. ``'Line1'`` (default null = device default)

    **Camera not found, and reconnecting.** A camera that cannot be opened at
    start-up (unplugged, held by another program, IC4 / GenTL producer missing)
    does not stop the microscope: the detector starts on the mock camera, and
    says so -- the start-up report, the hardware notice and Hardware status list
    it as failed, with the driver's message. Once the camera is available,
    *Reconnect* in Hardware status opens it in place. A camera that disappears
    while running (USB unplugged) is reported as lost the same way; it is *not*
    replaced by the mock until Reconnect is pressed.
    """

    _TRIGGER_MODES = ('Off', 'Hardware')
    _DEFAULT_KEYS = (
        'exposure_us', 'gain', 'trigger_mode', 'trigger_source',
        'trigger_activation',
    )

    def _readDefaults(self, props, name):
        """The ``defaults`` property, checked: a dict whose keys are known.

        A value that is not an object (the config editor once saved
        ``{exposure: 25000}`` as text) would die later in ``defaults.get``
        with an error that names neither the detector nor the field.
        """
        defaults = props.get('defaults', {})
        if defaults is None:
            return {}
        if not isinstance(defaults, dict):
            raise ValueError(
                f"Detector '{name}': managerProperties.defaults must be an "
                f"object such as {{\"exposure_us\": 25000, \"gain\": 0}}, "
                f"not {type(defaults).__name__} {defaults!r}."
            )
        unknown = sorted(set(defaults) - set(self._DEFAULT_KEYS))
        if unknown:
            self.__logger.warning(
                f"Detector '{name}': ignoring unknown key(s) in "
                f"managerProperties.defaults: {', '.join(map(str, unknown))}. "
                f"Known keys: {', '.join(self._DEFAULT_KEYS)}."
            )
        return defaults

    def __init__(self, detectorInfo, name, **_lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)

        props = detectorInfo.managerProperties
        # An empty string means the user cleared the field: the config editor
        # saves a blank text box as "", not null. Read that as "first available
        # camera" rather than hunting for a camera whose serial is empty.
        serial = props.get('cameraSerial') or None
        self._cameraSerial = serial
        self._maxQueued = int(props.get('maxQueuedFrames', 256))
        self._pixelFormat = props.get('pixelFormat', None)
        defaults = self._readDefaults(props, name)

        self._detectorLifecycle = None
        # True while a reconnect swaps the backend; frame polls then answer
        # from the manager's own geometry instead of touching a closing camera.
        self._swapping = False
        self._lossReported = False

        self._camera = self._initCamera(
            serial, self._maxQueued, self._pixelFormat
        )
        # No chunk consumer exists yet: keep only the newest frame until one
        # registers (see _syncFrameRetention).
        self._camera.set_retaining(False)
        self._triggerSource = defaults.get('trigger_source', None)
        self._triggerActivation = defaults.get('trigger_activation', None)

        fullShape = (
            self._camera.sensor_width_pixels,
            self._camera.sensor_height_pixels,
        )

        parameters = {
            'Exposure': DetectorNumberParameter(
                group='Acquisition', value=defaults.get('exposure_us', 5000),
                valueUnits='µs', editable=True,
            ),
            'Gain': DetectorNumberParameter(
                group='Acquisition', value=defaults.get('gain', 0),
                valueUnits='dB', editable=True,
            ),
            'Trigger Mode': DetectorListParameter(
                group='Trigger', value=defaults.get('trigger_mode', 'Off'),
                options=list(self._TRIGGER_MODES), editable=True,
            ),
            'Camera pixel size': DetectorManager.makeCameraPixelSizeParameter(
                detectorInfo
            ),
        }

        super().__init__(
            detectorInfo, name, fullShape=fullShape, supportedBinnings=[1],
            model=self._camera.model, parameters=parameters, croppable=True,
        )

        for paramName in ('Exposure', 'Gain', 'Trigger Mode'):
            self.setParameter(paramName, self.parameters[paramName].value)

        self.__logger.info(
            f'Initialized {self._camera.model}, serial: {self._camera.serial}'
        )

    @property
    def _configuredForMock(self):
        serial = self._cameraSerial
        return serial is not None and str(serial).startswith('MOCK_')

    def _initCamera(self, serial, maxQueued, pixelFormat):
        """Open the camera, falling back to the mock on any failure.

        The fallback is reported, not silent: status is set to connected, to
        mock-active ("configured"), or to an error with the mock active and the
        driver's own message, which is what the user needs to fix the cause.
        """
        from .._ic4_driver import IC4Camera, MockIC4Camera

        if self._configuredForMock:
            self._setMockActive('Mock camera configured')
        else:
            try:
                camera = IC4Camera(
                    serial=serial,
                    max_queued_frames=maxQueued,
                    pixel_format=pixelFormat,
                )
                self._setConnected('IC4 TIS camera initialized')
                return camera
            except Exception as e:
                # Deliberately broad. The SDK signals *every* device-level
                # failure as ``IC4Exception``, which derives straight from
                # Exception — including 'permission denied', raised whenever
                # another process (a second ImSwitch, IC Capture) holds the
                # camera. Enumerating exception types here previously let that
                # case escape the constructor and take the detector down at
                # startup, which is precisely what the mock fallback exists to
                # prevent. exc_info because the message alone rarely says which
                # of those it was.
                self.__logger.warning(
                    f'Failed to initialize IC4 TIS camera: {e}. Loading mock '
                    f'camera — frames will be synthetic.', exc_info=True
                )
                asked = (
                    f'serial {serial}' if serial is not None
                    else 'the first available camera'
                )
                detail = f'Requested IC4 camera {asked}: {e}'
                self._setConnectionError(
                    ImportError(detail) if isinstance(e, ImportError) else detail,
                    summary='IC4 TIS camera initialization failed; mock '
                            'fallback active',
                    mock_active=True,
                )

        return MockIC4Camera(
            serial=serial, max_queued_frames=maxQueued, pixel_format=pixelFormat
        )

    # -- lifecycle --------------------------------------------------------

    def _bindDetectorLifecycleHost(self, detectorsManager, detectorName):
        """Bind the acquisition owner after DetectorsManager construction."""
        self._detectorLifecycle = _IC4Lifecycle(
            self, detectorsManager, detectorName
        )

    def getDeviceLifecycle(self):
        """Return the already-bound lifecycle without touching hardware."""
        return self._detectorLifecycle

    def _closeCameraBackend(self, camera):
        if camera is None:
            return
        model = getattr(camera, 'model', 'unknown')
        try:
            camera.dispose()
        except Exception as exc:
            # Reconnect must still get a chance to open a fresh backend when
            # the lost device refuses to close cleanly.
            self.__logger.warning(
                f'Error while retiring IC4 TIS camera {model}: {exc}'
            )

    def _replayCameraState(self, camera, state):
        """Write the manager-held state to a freshly opened camera."""
        self._storeApplied('Exposure', camera.set_exposure_us(state['exposure']))
        self._storeApplied('Gain', camera.set_gain(state['gain']))
        camera.set_trigger_enabled(
            state['trigger'] == 'Hardware',
            source=self._triggerSource,
            activation=self._triggerActivation,
        )
        self.parameters['Trigger Mode'].value = state['trigger']

    def _reconnectCameraBackend(self):
        """Replace the IC4 backend and replay ImSwitch-owned runtime state.

        Called only inside ``DetectorsManager.detectorLifecycleMaintenance``, so
        no acquisition lease is held. The old camera is closed *first*: a device
        still open in this process refuses a second open ('permission denied').
        The device list is enumerated afresh by the new ``IC4Camera``, so a
        camera unplugged and plugged back is found. The replacement always
        stays idle. Returns whether it is real hardware (rather than mock).
        """
        state = {
            'exposure': self.parameters['Exposure'].value,
            'gain': self.parameters['Gain'].value,
            'trigger': self.parameters['Trigger Mode'].value,
        }
        hpos, vpos = self.frameStart
        hsize, vsize = self.shape
        oldFullShape = tuple(self.fullShape)
        wasFullFrame = (hpos, vpos) == (0, 0) and (hsize, vsize) == oldFullShape

        old, self._camera = self._camera, None
        self._swapping = True
        try:
            self._closeCameraBackend(old)
            camera = self._initCamera(
                self._cameraSerial, self._maxQueued, self._pixelFormat
            )
            try:
                self._replayCameraState(camera, state)
                newFullShape = (
                    int(camera.sensor_width_pixels),
                    int(camera.sensor_height_pixels),
                )
                if wasFullFrame:
                    hpos, vpos, hsize, vsize = (0, 0, *newFullShape)
                else:
                    # Keep the old ROI where it fits; clamp it onto the sensor.
                    hpos = min(hpos, max(0, newFullShape[0] - 1))
                    vpos = min(vpos, max(0, newFullShape[1] - 1))
                    hsize = max(1, min(hsize, newFullShape[0] - hpos))
                    vsize = max(1, min(vsize, newFullShape[1] - vpos))
                    hpos, vpos, hsize, vsize = self._resolveAppliedRoi(
                        camera.set_roi(hpos, vpos, hsize, vsize),
                        (hpos, vpos, hsize, vsize),
                    )
            except Exception as exc:
                # The camera opened but would not take the saved state: do not
                # keep a half-configured device. Fall back like start-up does.
                self.__logger.warning(
                    f'Could not restore the settings on the reopened IC4 TIS '
                    f'camera: {exc}', exc_info=True
                )
                self._closeCameraBackend(camera)
                self._setConnectionError(
                    exc,
                    summary='IC4 TIS camera initialization failed; mock '
                            'fallback active',
                    mock_active=True,
                )
                from .._ic4_driver import MockIC4Camera
                camera = MockIC4Camera(
                    serial=self._cameraSerial, max_queued_frames=self._maxQueued,
                    pixel_format=self._pixelFormat,
                )
                newFullShape = (
                    camera.sensor_width_pixels, camera.sensor_height_pixels
                )
                hpos, vpos, hsize, vsize = (0, 0, *newFullShape)
        except Exception:
            self._swapping = False
            raise

        # Replacement ready: publish its geometry before polling resumes.
        self._setFullShape(newFullShape)
        self._frameStart = (hpos, vpos)
        self._shape = (hsize, vsize)
        self._setModel(camera.model)
        self._camera = camera
        self._syncFrameRetention()
        self._lossReported = False
        self._swapping = False
        if self.runtimeMode is DeviceRuntimeMode.REAL:
            self._setConnected('IC4 TIS camera reconnected')
        return self.runtimeMode is DeviceRuntimeMode.REAL

    def _reportDeviceLost(self):
        """Turn the status to an error, once per loss.

        The real camera stays in place -- no mid-session swap to a mock, which
        would let a recording carry synthetic frames. Reconnect recovers it.
        """
        if self._lossReported:
            return
        self._lossReported = True
        camera = self._camera
        serial = getattr(camera, 'serial', self._cameraSerial)
        self.__logger.error(
            f'IC4 TIS camera {serial} was lost (unplugged or powered off); '
            f'press Reconnect in Hardware status once it is back.'
        )
        self._setConnectionError(
            f'IC4 camera {serial} stopped responding (device lost). Check the '
            f'USB cable and power, then press Reconnect.',
            summary='IC4 TIS camera lost',
        )

    def _cameraLost(self, camera):
        """Whether ``camera`` has been lost; reports it the first time."""
        if camera is None or self._swapping:
            return False
        if self._lossReported:
            return True
        if getattr(camera, 'device_lost', False):
            self._reportDeviceLost()
            return True
        return False

    def _frameShape(self, camera):
        """(H, W) of the frames the camera delivers, without trusting a lost
        or closing device to answer."""
        if camera is not None and not self._lossReported and not self._swapping:
            try:
                return camera.image_height_pixels, camera.image_width_pixels
            except Exception:
                if not self._cameraLost(camera):
                    raise
        width, height = self.shape
        return height, width

    # -- frames -----------------------------------------------------------

    @property
    def dtype(self):
        """Authoritative frame dtype, taken from the camera's PixelFormat.

        Overrides the base implementation, which infers from the last live-view
        frame and reports uint16 until one exists. That default is wrong for a
        Mono8 camera at exactly the wrong moment: ``dtype`` is the storer's
        single source of truth for the recording dataset, and a recording can be
        started before live view has ever run.
        """
        if self._camera is None:
            return super().dtype
        return self._camera.dtype

    def getChunk(self):
        """Drain every frame retained since the last call, as ``(N, H, W)``.

        Frames are only retained while a chunk consumer is registered (see
        ``_syncFrameRetention``); with none, at most the newest frame is
        pending.

        Two invariants, both learned the hard way on the sibling ThorCam TSI
        manager (see ``docs/advanced_scan_triggered_recording_audit.md`` (retired; see git history)):

        1. **Never fabricate.** An empty ``(0, H, W)`` is returned when no
           trigger has fired. ``getLatestFrame`` may synthesize a frame for live
           view; doing that here would write fabricated data into a recording.
        2. **Never return 2-D.** ``DetectorManager.readChunk`` does
           ``list.extend(...)``, which iterates axis 0 — a 2-D return silently
           decomposes one image into H row vectors, and the recording completes
           early with one mangled frame.
        """
        camera = self._camera
        frames = [] if camera is None or self._cameraLost(camera) \
            else camera.pop_frames()
        if not frames:
            # A loss that happened since the last poll shows up here.
            self._cameraLost(camera)
            height, width = self._frameShape(camera)
            return np.empty((0, height, width), dtype=self.dtype)
        return np.stack(frames, axis=0)

    def getLatestFrame(self, is_save=False):
        """Newest retained frame for live view, without draining.

        Non-destructive on purpose: live view runs on a timer and must not steal
        frames from a concurrent recording or BeadRec scan, both of which pull
        through ``readChunk``.
        """
        camera = self._camera
        self._cameraLost(camera)
        frame = None if camera is None or self._swapping \
            else camera.latest_frame()
        if frame is None:
            height, width = self._frameShape(camera)
            return np.zeros((height, width), dtype=self.dtype)
        return frame

    # -- frame retention --------------------------------------------------
    #
    # The base class already says who needs every frame: the consumers
    # registered with startChunkConsumer / readChunk, released with
    # releaseChunkConsumer. Only they (RecordingManager, BeadRec, live
    # reconstruction, the workflow facade, the fresh-frame handshake) ever
    # drain the camera, through getChunk. Live view, the focus lock and tiling
    # read getLatestFrame / getLatestFrameShared, which never drain. So the
    # driver queue is lossless while a consumer is registered and keeps just the
    # newest frame while none is; without this a free-running camera filled and
    # churned a 256-frame queue (a full-frame copy per delivered frame) that
    # nobody read.

    def _hasChunkConsumers(self) -> bool:
        # Via __dict__ like the base class: SignalInterface raises on a missing
        # attribute instead of returning a default.
        return bool(self.__dict__.get('_chunkConsumers'))

    def _syncFrameRetention(self):
        camera = self._camera
        if camera is not None:
            camera.set_retaining(self._hasChunkConsumers())

    def startChunkConsumer(self, consumerKey, *args, **kwargs):
        # Retain before the base class drains its "frames after now" boundary,
        # so what it drains is only what arrived after the switch and a fresh
        # consumer never sees a backlog from the idle period.
        if self._camera is not None:
            self._camera.set_retaining(True)
        super().startChunkConsumer(consumerKey, *args, **kwargs)

    def readChunk(self, consumerKey):
        # readChunk registers an unknown consumer itself; start retaining first.
        if self._camera is not None:
            self._camera.set_retaining(True)
        return super().readChunk(consumerKey)

    def releaseChunkConsumer(self, consumerKey):
        super().releaseChunkConsumer(consumerKey)
        self._syncFrameRetention()

    def flushBuffers(self):
        if self._camera is not None:
            self._camera.flush()

    # -- parameters -------------------------------------------------------

    def setParameter(self, name, value):
        super().setParameter(name, value)

        if self._camera is None:
            # Mid-reconnect: the value is kept and replayed onto the new camera.
            return self.parameters

        # Store back what the device took, not what was asked for. Exposure is
        # clamped to the sensor's range (and to the frame period, which the
        # trigger state moves), and gain to its own range. Leaving the request
        # in the parameter makes the settings tree, the saved snapshot and the
        # recording metadata all report a value the camera never ran with.
        if name == 'Exposure':
            self._storeApplied(name, self._camera.set_exposure_us(value))
        elif name == 'Gain':
            self._storeApplied(name, self._camera.set_gain(value))
        elif name == 'Trigger Mode':
            self.setTriggerEnabled(value == 'Hardware')

        return self.parameters

    def _storeApplied(self, name, applied):
        """Record the device-reported value, ignoring drivers that report none."""
        if applied is None:
            return
        try:
            self.parameters[name].value = float(applied)
        except (TypeError, ValueError):
            self.__logger.debug(
                f'Camera reported a non-numeric {name} ({applied!r}); keeping '
                f'the requested value.'
            )

    def getParameter(self, name):
        if name not in self.parameters:
            raise AttributeError(f'Non-existent parameter "{name}" specified')
        return self.parameters[name].value

    def setTriggerEnabled(self, enabled: bool):
        """Arm or disarm the hardware trigger in software.

        Exposed as a method as well as a parameter so a scan can arm before a
        bead scan and disarm afterwards, replacing the manual step in the
        vendor's properties dialog that the legacy IC3 path required.
        """
        self._camera.set_trigger_enabled(
            enabled,
            source=self._triggerSource,
            activation=self._triggerActivation,
        )
        self.parameters['Trigger Mode'].value = 'Hardware' if enabled else 'Off'

    # -- acquisition ------------------------------------------------------

    def startAcquisition(self):
        if self._cameraLost(self._camera):
            raise RuntimeError(
                'The IC4 TIS camera is lost; press Reconnect in Hardware '
                'status.'
            )
        self._camera.start_stream()

    def stopAcquisition(self):
        camera = self._camera
        if camera is None:
            return
        try:
            camera.stop_stream()
        except Exception:
            # Stopping a stream on a device that is gone fails inside the SDK.
            # That is the loss itself, already reported; propagating it would
            # also quarantine the detector as having a stuck stop.
            if not self._cameraLost(camera):
                raise
            self.__logger.debug('stop_stream ignored: camera is lost')

    def stopAcquisitionForROIChange(self):
        self.stopAcquisition()

    def crop(self, hpos, vpos, hsize, vsize):
        wasStreaming = self._camera.is_streaming
        self._camera.stop_stream()
        # The sensor constrains Width/Height/Offset to an increment, so the
        # applied region is routinely not the requested one. Record what the
        # camera took: frameStart/shape feed the settings display, the viewer
        # scale, the recording shape and the OME metadata, and storing the
        # request there makes every one of them describe frames that do not
        # exist. (HamamatsuManager.crop reads back for the same reason.)
        applied = self._camera.set_roi(hpos, vpos, hsize, vsize)
        # Stale frames in the queue still carry the old geometry; stacking those
        # with post-crop frames in getChunk would raise on mismatched shapes.
        self._camera.flush()
        appliedHpos, appliedVpos, appliedHsize, appliedVsize = (
            self._resolveAppliedRoi(applied, (hpos, vpos, hsize, vsize))
        )
        if (appliedHpos, appliedVpos, appliedHsize, appliedVsize) != (
                hpos, vpos, hsize, vsize):
            self.__logger.warning(
                f'Camera snapped the requested ROI (x0={hpos}, y0={vpos}, '
                f'width={hsize}, height={vsize}) to (x0={appliedHpos}, '
                f'y0={appliedVpos}, width={appliedHsize}, '
                f'height={appliedVsize}) due to sensor step/range constraints; '
                f'using the actually-applied values.'
            )
        self._frameStart = (appliedHpos, appliedVpos)
        self._shape = (appliedHsize, appliedVsize)
        if wasStreaming:
            self._camera.start_stream()

    def _resolveAppliedRoi(self, applied, requested):
        """The ROI the camera reports, or the request when it reports nothing.

        A driver that returns ``None`` (an older stub, or a mock written before
        ``set_roi`` had a return value) must degrade to the previous behaviour
        rather than corrupting frameStart/shape with a ``TypeError``.
        """
        try:
            x0, y0, width, height = applied
            return int(x0), int(y0), int(width), int(height)
        except (TypeError, ValueError):
            self.__logger.debug(
                'Camera driver did not report the applied ROI; assuming the '
                'requested one was taken.'
            )
            return requested

    def setBinning(self, binning):
        super().setBinning(binning)

    def finalize(self):
        super().finalize()
        if self._camera is not None:
            self._camera.dispose()
            self._camera = None
