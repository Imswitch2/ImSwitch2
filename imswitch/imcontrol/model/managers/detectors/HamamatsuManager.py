from contextlib import contextmanager
from functools import wraps
import threading
from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices import (
    DeviceId, DeviceLifecycleAction, DeviceLifecycleCapabilities,
    DeviceLifecycleNotSupportedError, DeviceLifecycleResult, DeviceLifecycleBlockedError,
    DeviceConnectionState, DeviceRuntimeMode, HardwareDeviceId,
)
from imswitch.imcontrol.model.devices.camera_identity import CameraIdentity
from imswitch.imcontrol.model.devices.status import DeviceNotConnectedError
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_OFF, SIMULATE_ON_FAILURE, simulationOf,
)
from .DetectorManager import (
    DetectorManager, DetectorNumberParameter, DetectorListParameter
)
from ._mock_lattice import MockLattice, MockLatticeFrames, trigger_conditions
from imswitch.imcontrol.model.virtual_microscope.camera import (
    CAMERA_MODALITIES, CameraFrames, CameraOptics, VirtualCamera,
)
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from ._mock_optics import LaserStates, unlit_message
import copy


_HAMAMATSU_RECONNECT_HINT = (
    'If the camera was unplugged, keep USB connected, restart the camera, '
    'wait until it is ready, then press Reconnect again.'
)


class _HamamatsuLifecycle:
    """Reconnect one Hamamatsu camera without replacing its detector manager."""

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
            f'Hamamatsu lifecycle does not yet support {action.value}.'
        )

    def connect(self):
        return self._unsupported(DeviceLifecycleAction.CONNECT)

    def disconnect(self):
        return self._unsupported(DeviceLifecycleAction.DISCONNECT)

    def probe(self):
        return self._unsupported(DeviceLifecycleAction.PROBE)

    def shutdown(self):
        return self._unsupported(DeviceLifecycleAction.SHUTDOWN)

    def sharedReconnectDeviceIds(self):
        host = self._detectorsManager
        if self._manager._configuredForMock or not hasattr(host, 'getAllDeviceNames'):
            return ()
        names = host.getAllDeviceNames(condition=lambda m: isinstance(m, HamamatsuManager)
                                       and not m._configuredForMock)
        if len(names) < 2:
            return ()
        return tuple(DeviceId('detector', name) for name in sorted(names))

    def reconnect(self, *, confirmed_shared_recovery=False):
        group = self.sharedReconnectDeviceIds()
        if group:
            if not confirmed_shared_recovery:
                raise DeviceLifecycleBlockedError('Shared DCAM recovery requires confirmation.')
            from ._hamamatsu_recovery import recover_group
            return recover_group(self, group)
        device_id = DeviceId('detector', self._detectorName)
        with self._detectorsManager.detectorLifecycleMaintenance(
            self._detectorName
        ):
            try:
                hardware_connected = self._manager._reconnectCameraBackend()
            except Exception as exc:
                self._manager._setConnectionError(
                    exc, summary='Hamamatsu camera reconnect failed'
                )
                return DeviceLifecycleResult(
                    hardware_id=self.hardware_id,
                    action=DeviceLifecycleAction.RECONNECT,
                    success=False,
                    summary='Hamamatsu camera reconnect failed',
                    details=f'{exc} {_HAMAMATSU_RECONNECT_HINT}',
                    affected_device_ids=(device_id,),
                )

            self._detectorsManager.clearFaultAfterHardwareReplacement(
                self._detectorName
            )

        if hardware_connected:
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.RECONNECT,
                success=True,
                summary='Hamamatsu camera reconnected; acquisition remains stopped',
                affected_device_ids=(device_id,),
            )

        if self._manager._configuredForMock:
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.RECONNECT,
                success=True,
                summary='Mock Hamamatsu camera reinitialized; acquisition remains stopped',
                affected_device_ids=(device_id,),
            )

        return DeviceLifecycleResult(
            hardware_id=self.hardware_id,
            action=DeviceLifecycleAction.RECONNECT,
            success=False,
            summary=(
                'Hamamatsu hardware reconnect failed; mock fallback active. '
                + (self._manager._reconnectAdvice
                   or 'Try restarting the camera with USB plugged in.')
            ),
            details=(
                f'{self._manager.connectionStatusDetails} '
                + ('' if self._manager._reconnectAdvice else _HAMAMATSU_RECONNECT_HINT)
            ).strip(),
            affected_device_ids=(device_id,),
        )


def _serialKey(value):
    """A camera ID as the setup spells a serial: ``S/N: 001`` equals ``001``."""
    value = (value or '').strip()
    if value[:4].casefold() == 's/n:':
        value = value[4:].strip()
    return value.casefold()


class DcamResetUnsafeError(RuntimeError):
    """An automatic DCAM session reset is not safe in this configuration."""


class HamamatsuReconnectingError(RuntimeError):
    """The camera backend is being replaced; settings wait for it."""


def _camera_access(method):
    """Admit SDK calls atomically against shared recovery without serializing
    normal frame waits against stopAcquisition()."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._cameraAccessLock:
            self._refuseWhileReplacing()
            self._cameraAccessCount += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            with self._cameraAccessLock:
                self._cameraAccessCount -= 1
    return wrapped


class HamamatsuManager(DetectorManager):
    """ DetectorManager that deals with the Hamamatsu parameters and frame
    extraction for a Hamamatsu camera.

    Manager properties:

    - ``index`` -- the camera's index in the Hamamatsu camera list
      (list indexing starts at 0). Also used as a fallback if identity
      selection fails. It is only an index: format 1 files that wrote
      ``"mock"`` / ``"mock-512"`` here to simulate are upgraded on load (see
      ``mockSensorSizePx``).
    - ``mockSensorSizePx`` -- simulation only: ``[width, height]`` of the mock
      camera's sensor in pixels. When absent the mock sensor is sized from
      the ``cameraSettings`` properties (``image_width`` / ``image_height`` or
      the ``subarray_*`` extent), else 2048 x 2048.
    - ``simulate`` (device setting, beside ``managerName``) -- default
      ``"onFailure"``: a camera that cannot be opened is replaced by a mock
      camera (reported as a fallback) until a reconnect finds it. ``"always"``
      uses the mock without touching hardware; ``"off"`` raises a
      device-named error instead of mocking.
    - ``cameraModel`` -- optional DCAM model string (empty disables matching).
    - ``serial`` -- optional DCAM camera ID/serial string (empty
      disables matching). Both supplied criteria must match a unique camera;
      otherwise log a warning and use index if supplied. At least
      one nonempty selector is required; without a fallback index a failed
      identity match follows ``simulate`` like any failure to open. When a configured
      serial number is not found and the index camera is opened instead, the
      detector runs with a prominent warning (log, Hardware status) and the
      opened camera's model and serial are recorded in the metadata
      (``Detector:<name>:Camera serial``, ``Configured serial``,
      ``Serial mismatch``).
    - ``cameraSettings`` -- dictionary of DCAM API properties to pass to the driver
    - ``cameraPixelSizeUm`` -- optically effective (sample-plane) pixel size in
      micrometers, i.e. physical sensor pitch divided by total optical
      magnification. Exposed at runtime as the 'Camera pixel size' detector
      parameter. Default: 0.15 µm.
    - ``mockSample`` -- simulation only (mock camera on a simulated NI-DAQ):
      frames show the synthetic sample under a MoNaLISA foci lattice, placed
      from the scan waveforms. ``{"axes": {"<x device>": <µm per V>,
      "<y device>": <µm per V>}}`` plus optional ``latticePeriodUm``,
      ``latticeAngleDeg``, ``spotSigmaUm``, ``excitationFwhmUm``,
      ``peakCounts``, ``offsetCounts``, ``readNoiseCounts``,
      ``electronsPerCount``, ``excitation``, ``switching``, ``fatigueCycles``,
      ``fatigueOnDose``, ``zAxis``, ``bleachHalfLifeS``, ``preset`` and ``seed``;
      see ``_mock_lattice.py``.
    - ``mockRandomSeed`` -- simulation only: seed of the ``mockSample``
      frames' camera noise, for reproducible mock recordings.
    """

    def __init__(self, detectorInfo, name, **_lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        self.__name = name

        self._cameraId = detectorInfo.managerProperties.get('index', '')
        self._simulate = simulationOf(detectorInfo, SIMULATE_ON_FAILURE)
        self._cameraSelection = None
        self._inventoryHasIds = False
        self._serialMismatch = False
        self._currentCameraIdentity = None
        self._lastCameraIdentity = None
        self._retiredCameraBackends = []
        self._cameraAccessLock = threading.RLock()
        self._cameraAccessCount = 0
        self._startupRealCamera = False
        self._cameraModelSelector = detectorInfo.managerProperties.get('cameraModel', '')
        self._cameraSerialSelector = detectorInfo.managerProperties.get('serial', '')
        # Iterated with .items() so config-editor extraction sees the vendor
        # dict as an object (a plain dict(...) copy hides that).
        self._startupCameraProperties = dict(
            detectorInfo.managerProperties['cameraSettings'].items()
        )
        self._mockSensorShape = self._configuredMockSensorShape(
            self._startupCameraProperties,
            detectorInfo.managerProperties.get('mockSensorSizePx'),
        )
        self._detectorLifecycle = None
        self._advancedPropertyOverrides = {}
        # A failed reconnect with DCAM NOCONNECTION marks the legacy
        # process-global session stale. A later explicit reconnect may rebuild
        # that session (currently only for a single Hamamatsu camera).
        self._dcamSessionStale = False
        self._lastCloseError = None
        self._reconnectAdvice = None
        #: Thread replacing the backend; settings from other threads wait.
        self._replacingThread = None
        self._detectorsManagerForLifecycle = None
        self._camera = self._getCameraObj(self._cameraId)
        self._binning = 1

        # A simulated scan signal may outlive backend replacement. Connect the
        # manager callback once and let mockTrigger() decide whether the current
        # backend supports simulated frame triggers.
        nidaqManager = _lowLevelManagers.get('nidaqManager')
        if nidaqManager is not None and getattr(nidaqManager, 'isSimulated', False):
            nidaqManager.sigSimScanFrameTrigger.connect(self.__onSimScanFrameTrigger)

        self._applyCameraProperties(self._camera, self._startupCameraProperties)

        fullShape = self._cameraSensorShape(self._camera)
        model = self._cameraModel(self._camera)

        # Prepare parameters
        parameters = {
            'Set exposure time': DetectorNumberParameter(group='Timings', value=0,
                                                         valueUnits='s', editable=True),
            'Real exposure time': DetectorNumberParameter(group='Timings', value=0,
                                                          valueUnits='s', editable=False),
            'Internal frame interval': DetectorNumberParameter(group='Timings', value=0,
                                                               valueUnits='s', editable=False),
            'Readout time': DetectorNumberParameter(group='Timings', value=0,
                                                    valueUnits='s', editable=False),
            'Internal frame rate': DetectorNumberParameter(group='Timings', value=0,
                                                           valueUnits='fps', editable=False),
            'Trigger source': DetectorListParameter(group='Acquisition mode',
                                                    value='Internal trigger',
                                                    options=['Internal trigger',
                                                             'External "start-trigger"',
                                                             'External "frame-trigger"'],
                                                    editable=True),
            'Camera pixel size': DetectorManager.makeCameraPixelSizeParameter(detectorInfo)
        }

        super().__init__(detectorInfo, name, fullShape=fullShape, supportedBinnings=[1, 2, 4],
                         model=model, parameters=parameters, croppable=True)
        self._updatePropertiesFromCamera()
        super().setParameter('Set exposure time', self.parameters['Real exposure time'].value)

        # Simulation only: draw the mock camera's frames from a synthetic
        # sample -- under a foci lattice, placed by the scan's own waveforms,
        # or, with a camera "modality" (widefield, ...), as a camera images
        # it (the virtual microscope's VirtualCamera).
        self._mockFrames = None
        mockBlock = detectorInfo.managerProperties.get('mockSample')
        simulated = (nidaqManager is not None and getattr(nidaqManager, 'isSimulated', False)
                     and hasattr(self._camera, 'mock_frame_source'))
        cameraModality = (isinstance(mockBlock, dict) and str(
            mockBlock.get('modality', '')).lower() in CAMERA_MODALITIES)
        mockLattice = None if cameraModality else MockLattice.from_property(mockBlock)
        if cameraModality and simulated:
            sample = MockSample.from_property(mockBlock, require_axes=False)
            seed = detectorInfo.managerProperties.get('mockRandomSeed')
            camera = VirtualCamera(sample, CameraOptics.from_property(mockBlock, seed=seed),
                                   self.pixelSizeUm[-1], seed=seed, lasers=LaserStates())
            self._mockFrames = CameraFrames(camera)
            self._camera.mock_frame_source = self._mockFrames
            threading.Thread(target=lambda: sample.specimen, daemon=True,
                             name='mock-sample').start()
        if (mockLattice is not None and simulated):
            # The lasers' set state, for the live view and the scans:
            # unknown (lit) until the master controller attaches it.
            self._mockFrames = MockLatticeFrames(
                mockLattice, self.pixelSizeUm[-1],
                seed=detectorInfo.managerProperties.get('mockRandomSeed'),
                states=LaserStates(),
            )
            self._camera.mock_frame_source = self._mockFrames
            nidaqManager.sigScanBuilt.connect(self.__onSimScanBuilt)
            # Built once per process (about a second); not on the first frame.
            threading.Thread(target=mockLattice.sample.view,
                             args=(mockLattice.excitation_sigma_um,), daemon=True,
                             name='mock-sample').start()

        if self._startupRealCamera:
            self._setCameraConnected(self._camera, 'Hamamatsu camera initialized')

    _ADVANCED_RECONNECT_EXCLUDED = frozenset({
        'exposure_time', 'trigger_source', 'trigger_mode', 'binning',
        'image_width', 'image_height', 'image_framebytes',
        'subarray_hpos', 'subarray_vpos', 'subarray_hsize',
        'subarray_vsize', 'subarray_mode',
    })

    @staticmethod
    def _cameraModel(camera):
        model = getattr(camera, 'camera_model', 'unknown')
        if isinstance(model, bytes):
            return model.decode('utf-8', errors='replace')
        return str(model)

    @staticmethod
    def _configuredMockSensorShape(properties, explicitSize=None):
        """Best available configured sensor size for hardware-free startup:
        the explicit ``mockSensorSizePx`` ``[width, height]``, else derived
        from the camera settings."""
        if explicitSize is not None:
            try:
                width, height = (int(v) for v in explicitSize)
            except (TypeError, ValueError):
                raise ValueError(
                    f'mockSensorSizePx must be [width, height] in pixels, not {explicitSize!r}'
                ) from None
            if width > 0 and height > 0:
                return width, height
        def positive(name, fallback=None):
            try:
                value = int(properties.get(name, fallback))
            except (TypeError, ValueError):
                return None
            return value if value > 0 else None

        width = positive('image_width')
        height = positive('image_height')
        if width is None:
            hpos = positive('subarray_hpos', 0) or 0
            hsize = positive('subarray_hsize')
            width = hpos + hsize if hsize is not None else 2048
        if height is None:
            vpos = positive('subarray_vpos', 0) or 0
            vsize = positive('subarray_vsize')
            height = vpos + vsize if vsize is not None else 2048
        return int(width), int(height)

    @staticmethod
    def _cameraSensorShape(camera):
        """Return authoritative un-cropped sensor dimensions where available."""
        try:
            width = int(getattr(camera, 'max_width'))
            height = int(getattr(camera, 'max_height'))
            if width > 0 and height > 0:
                return width, height
        except (TypeError, ValueError, AttributeError):
            pass
        return (int(camera.getPropertyValue('image_width')[0]),
                int(camera.getPropertyValue('image_height')[0]))

    def _applyCameraProperties(self, camera, properties):
        for propertyName, propertyValue in properties.items():
            camera.setPropertyValue(propertyName, propertyValue)

    @_camera_access
    def wait_and_get_NewFrame(self, properFrame=False):
        self.__logger.info("start wait_and_get_NewFrame")

        # Obtenir le compteur de frames actuel
        last_frame_count = self._camera.getAq_Info()[1]

        # Attendre la frame suivante (i.e., un nouveau f_count)
        self._camera.wait_next_frame(last_frame_count)

        if properFrame:
            # Forcer l'attente d'une frame de plus (ex. pour éviter une frame trop rapide juste après démarrage)
            new_last_frame_count = self._camera.getAq_Info()[1]
            self._camera.wait_next_frame(new_last_frame_count)

        img = self.getLatestFrame()
        new_frame = copy.deepcopy(img)

        self.__logger.info("end wait_and_get_NewFrame")
        return new_frame



    @_camera_access
    def getLatestFrame(self, is_save=True):
        #CHECK: is_save=False was default in old etsted-improvements, was there a reason?
        return self._camera.getLast()

    @_camera_access
    def getChunk(self):
        return self._camera.getFrames()[0]

    def memoryHeld(self):
        held = super().memoryHeld()
        # The driver's frame ring: allocated once per frame size and kept for
        # the life of the camera (see HamamatsuCameraMR.startAcquisition).
        # Reserved, and counted by the operating system as frames arrive in
        # it. Read without the camera lock: no SDK call.
        camera = self.__dict__.get('_camera')
        try:
            ring = len(camera.hcam_data) * int(camera.frame_bytes)
        except Exception:
            ring = 0
        if ring > 0:
            held['driver frame ring (reserved)'] = ring
        return held

    @_camera_access
    def flushBuffers(self):
        self._camera.updateIndices()

    @_camera_access
    def mockTrigger(self, n=1):
        if hasattr(self._camera, 'mockTrigger'):
            self._camera.mockTrigger(n)

    def attachMockLaserStates(self, states):
        """Simulation only: where the mock frames read the lasers' set state
        (a read-only ``_mock_optics.LaserStates``; see MasterController)."""
        if self._mockFrames is not None:
            self._mockFrames.states = states

    def mockStartScan(self, scanInfoDict, signalDict):
        self.flushBuffers()

    def mockStopScan(self):
        self.flushBuffers()

    def mockScanDone(self):
        return True

    def __onSimScanBuilt(self, scanInfoDict, signalDict, _devices):
        """Simulation only: where the sample is, and what the lasers did to
        it, at each camera trigger."""
        conditions = trigger_conditions(
            signalDict, self.__name, self._mockFrames.lattice,
            (scanInfoDict or {}).get('scan_time_step'),
            states=self._mockFrames.states,
        )
        lattice = self._mockFrames.lattice
        if conditions and lattice.excitation and not any(c.readout > 0 for c in conditions):
            self.__logger.warning(unlit_message(lattice.excitation))
        elif conditions and lattice.switching is not None:
            description = lattice.describe_switching(self._mockFrames.states)
            if description:
                self.__logger.info(description)
        self._mockFrames.setScan([], pixel_um=self.pixelSizeUm[-1],
                                 conditions=conditions or [])

    def __onSimScanFrameTrigger(self, detectorName, nFrames):
        """Simulation only: forward a simulated NIDAQ scan's frame triggers to
        this detector's mock camera."""
        if detectorName == self.__name:
            self.mockTrigger(nFrames)


    def _refuseWhileReplacing(self):
        """Settings from the GUI while the backend is being replaced would hit
        ``_camera = None`` or a half-configured camera: refuse them."""
        replacing = self.__dict__.get('_replacingThread')
        if replacing is not None and replacing != threading.get_ident():
            raise HamamatsuReconnectingError(
                f'Hamamatsu camera {self.__name} is being reconnected; try again '
                f'when the reconnect has finished.'
            )

    @_camera_access
    def crop(self, hpos, vpos, hsize, vsize):
        """Crop the camera readout and keep the manager in sync with DCAM.

        Hamamatsu cameras collapse the writable subarray ranges to the full
        sensor while ``subarray_mode`` is off.  State restore runs before the
        first acquisition, so it cannot rely on ``captureSetup()`` to enable
        that mode: it must be enabled before writing a custom ROI.  Conversely,
        returning to the full chip explicitly disables subarray mode.
        """
        self._refuseWhileReplacing()

        # DCAM's dcam_setgetpropertyvalue (called by CameraTIS/HamamatsuCamera's
        # setPropertyValue) sets AND reads back the value in one call, returning
        # whatever the driver actually applied. The subarray_* properties have a
        # hardware-defined step granularity (DCAM_PARAM_PROPERTYATTR.valuestep,
        # e.g. multiples of 4) -- a requested hpos/vpos/hsize/vsize that isn't
        # aligned to that step gets silently snapped by the driver to the nearest
        # valid value. Previously this method ignored the returned value and
        # trusted the *requested* numbers for self._frameStart/self._shape,
        # which then disagreed with the actual hardware ROI whenever the
        # requested value needed snapping -- causing position/size drift between
        # what was asked for and what frames actually look like (intermittent:
        # only shows up for off-step ROIs, not every crop). Now the
        # driver-applied values are used instead.
        requested = (int(hpos), int(vpos), int(hsize), int(vsize))
        fullFrame = (0, 0, int(self.fullShape[0]), int(self.fullShape[1]))
        isFullFrame = requested == fullFrame

        def cropAction():
            # DCAM must see ON before any custom subarray write.  Inferring the
            # mode from the current hsize/vsize (HamamatsuCamera.setSubArrayMode)
            # is a chicken-and-egg problem on a cold start: with mode OFF those
            # sizes can only read back as the full sensor.
            if not isFullFrame:
                self._camera.setPropertyValue('subarray_mode', b'ON')

            self._camera.setPropertyValue('subarray_vpos', 0)
            self._camera.setPropertyValue('subarray_hpos', 0)
            self._camera.setPropertyValue('subarray_vsize', self.fullShape[1])
            self._camera.setPropertyValue('subarray_hsize', self.fullShape[0])

            if not isFullFrame:
                self._camera.setPropertyValue('subarray_vsize', requested[3])
                self._camera.setPropertyValue('subarray_hsize', requested[2])
                self._camera.setPropertyValue('subarray_vpos', requested[1])
                self._camera.setPropertyValue('subarray_hpos', requested[0])
            else:
                # Switch OFF only after positions and sizes are back at their
                # full-frame values, while those values are still writable.
                self._camera.setPropertyValue('subarray_mode', b'OFF')

        self._performSafeCameraAction(cropAction)

        # Read the final hardware state rather than trusting either the request
        # or an individual set call.  This catches both normal DCAM step snapping
        # and writes that were accepted by the API but rejected/clamped by the
        # camera.
        applied = self._readSubarrayGeometry()
        modeIsOn = self._readSubarrayMode()

        # Keep the internal geometry truthful even when the restore is rejected;
        # SettingsController will refresh the widget from these values after it
        # records the raised exception as a restore warning.
        self._frameStart = applied[:2]
        self._shape = applied[2:]

        # ROI changes affect camera timing (most importantly
        # ``timing_readout_time``).  Keep the detector parameter cache in sync
        # immediately instead of waiting for an unrelated exposure edit to
        # trigger a full camera-property refresh.
        self._updateTimingPropertiesFromCamera()

        expectedModeIsOn = not isFullFrame

        if expectedModeIsOn and applied == fullFrame:
            raise RuntimeError(
                f'Hamamatsu camera rejected requested ROI '
                f'(hpos={requested[0]}, vpos={requested[1]}, hsize={requested[2]}, '
                f'vsize={requested[3]}); the camera remained at full frame '
                f'(hpos=0, vpos=0, hsize={fullFrame[2]}, vsize={fullFrame[3]}).'
            )

        # modeIsOn is None on a camera that reports no subarray mode at all;
        # there is then nothing to cross-check, and the geometry read above is
        # the only evidence of what the ROI actually is.
        if modeIsOn is not None and modeIsOn != expectedModeIsOn:
            expectedMode = 'ON' if expectedModeIsOn else 'OFF'
            raise RuntimeError(
                f'Hamamatsu camera did not set subarray_mode={expectedMode} for requested ROI '
                f'(hpos={requested[0]}, vpos={requested[1]}, hsize={requested[2]}, '
                f'vsize={requested[3]}); hardware reports '
                f'subarray_mode={"ON" if modeIsOn else "OFF"}.'
            )

        if applied != requested:
            self.__logger.warning(
                f'Hamamatsu camera snapped the requested ROI '
                f'(hpos={requested[0]}, vpos={requested[1]}, hsize={requested[2]}, '
                f'vsize={requested[3]}) to '
                f'(hpos={applied[0]}, vpos={applied[1]}, hsize={applied[2]}, '
                f'vsize={applied[3]}) due to hardware step constraints; '
                f'using the actually-applied values.'
            )

    def _readSubarrayGeometry(self):
        """The ROI as ``(hpos, vpos, hsize, vsize)``, as the camera reports it.

        ``HamamatsuCamera.getPropertyValue`` returns a bare ``False`` -- not a
        ``(value, type)`` pair -- for a property the camera does not expose, and
        some cameras omit ``subarray_hpos``/``subarray_vpos`` entirely while
        subarray mode is off. Subscripting that result would make every crop
        raise ``TypeError`` on those cameras, including the full-chip crop
        SettingsController performs while starting up, which would leave
        ImSwitch unable to start at all. A missing position therefore reads as
        0 and a missing size as the full chip -- which is what a camera that
        does not report them is actually doing.
        """

        def read(propertyName, fallback):
            try:
                return int(self._camera.getPropertyValue(propertyName)[0])
            except Exception:
                return fallback

        return (read('subarray_hpos', 0),
                read('subarray_vpos', 0),
                read('subarray_hsize', self.fullShape[0]),
                read('subarray_vsize', self.fullShape[1]))

    def _readSubarrayMode(self):
        """``True``/``False`` for a reported subarray mode, ``None`` when the
        camera exposes none (DCAM text form is ``ON``/``OFF``, numeric form is
        ``DCAMPROP_MODE__ON == 2``). ``None`` means "nothing to verify", not
        "off": treating an unreported mode as off would fail every custom ROI
        on such a camera. """
        try:
            value = self._camera.getPropertyValue('subarray_mode')[0]
        except Exception:
            return None

        if isinstance(value, bytes):
            value = value.decode(errors='replace')
        if isinstance(value, str):
            text = value.strip().upper()
            return text == 'ON' if text in ('ON', 'OFF') else None

        try:
            return int(value) == 2
        except (TypeError, ValueError):
            return None

    @_camera_access
    def setBinning(self, binning):
        self._refuseWhileReplacing()
        super().setBinning(binning)

        binstring = f'{binning}x{binning}'
        coded = binstring.encode('ascii')

        self._performSafeCameraAction(
            lambda: self._camera.setPropertyValue('binning', coded)
        )

    @_camera_access
    def setParameter(self, name, value):
        self._refuseWhileReplacing()
        if name == 'Set exposure time':
            self._setExposure(value)
            self._updatePropertiesFromCamera()
            # Exposure can be quantized by the camera.  Cache the read-back,
            # never a value that was merely requested.
            super().setParameter(name, self.parameters['Real exposure time'].value)
        elif name == 'Trigger source':
            try:
                self._setTriggerSource(value)
            except Exception:
                # A multi-property trigger write can fail part-way through.
                # Best-effort read-back keeps the cache truthful before the
                # exception is surfaced to SettingsController.
                try:
                    self._updateTriggerSourceFromCamera()
                except Exception as readbackError:
                    self.__logger.warning(
                        f'Could not read trigger state after a failed write: {readbackError}'
                    )
                raise

            actual = self._updateTriggerSourceFromCamera()
            if actual != value:
                raise RuntimeError(
                    f'Hamamatsu camera rejected trigger source {value!r}; '
                    f'hardware remains at {actual!r}.'
                )
        else:
            super().setParameter(name, value)

        return self.parameters

    @_camera_access
    def getParameter(self, name):
        """Gets a parameter value and returns the value.
        If the parameter doesn't exist, return 0."""
        try:
            value, _ = self._camera.getPropertyValue(name)
        except Exception as e:
            value = 0
            self.__logger.error(f'Camera parameter {name} not available: {e}. Returning default value 0.')
        return value

    @_camera_access
    def getAdvancedPropertyInfo(self):
        """
        Get detailed metadata for all camera properties.
        
        This manager-level method wraps the camera interface's property introspection,
        providing a UI-safe way to query all available DCAM properties without
        directly depending on DCAM internals.
        
        Returns:
            list: List of dictionaries containing property metadata:
                - name: Property name (str)
                - id: DCAM property ID (int)
                - value: Current value (int, float, or None)
                - type: Property type - 'MODE', 'LONG', 'REAL', or 'NONE' (str)
                - readable: Whether property is readable (bool)
                - writable: Whether property is writable (bool)
                - range: (min, max) tuple or None
                - text_options: Dict of text options or None
                - error: Error message or None
        
        Example:
            >>> props = manager.getAdvancedPropertyInfo()
            >>> for prop in props:
            ...     if prop['writable']:
            ...         print(f"{prop['name']}: {prop['value']}")
        """
        try:
            return self._camera.getAdvancedPropertyInfo()
        except Exception as e:
            self.__logger.error(f'Failed to get advanced property info: {e}')
            return []
    
    @_camera_access
    def setAdvancedProperty(self, propertyName, value):
        """
        Set an advanced camera property value safely.

        This manager-level method wraps the camera interface's setPropertyValue,
        providing safe property changes by stopping/restarting acquisition if needed.
        The method validates the property exists and logs all changes.

        When any ``subarray_*`` property is changed, the internal frame-start and
        shape state (``_frameStart`` / ``_shape``) are re-synchronised from the
        camera so that the non-advanced ROI code path always sees a consistent view.

        Args:
            propertyName: Name of the property to set (str)
            value: New value for the property (int, float, bytes, or str)
                  For text/MODE properties, can be text key (bytes/str) or numeric value

        Returns:
            dict: Result dictionary containing:
                - success: Whether the operation succeeded (bool)
                - value: The actual value set by camera (float) or None if failed
                - error: Error message if failed, None otherwise (str or None)

        Example:
            >>> result = manager.setAdvancedProperty('exposure_time', 0.05)
            >>> if result['success']:
            ...     print(f"Exposure set to {result['value']}")
            ... else:
            ...     print(f"Failed: {result['error']}")
        """
        self._refuseWhileReplacing()
        try:
            # Log the change request
            self.__logger.info(f'Setting advanced property {propertyName} to {value}')

            # Convert string to bytes for text properties if needed
            if isinstance(value, str) and not isinstance(value, bytes):
                value = value.encode('utf-8')

            # Use safe camera action to handle acquisition stop/restart if needed
            result_value = None
            def set_property():
                nonlocal result_value
                result_value = self._camera.setPropertyValue(propertyName, value)

            self._performSafeCameraAction(set_property)
            if result_value is False:
                raise RuntimeError(
                    f'Hamamatsu camera rejected property {propertyName!r}'
                )

            # Keep the manager's canonical state synchronized for properties
            # that also have dedicated ImSwitch controls. Other successful
            # advanced-property writes are remembered explicitly and replayed
            # after a backend replacement.
            if propertyName.startswith('subarray_'):
                self._syncSubarrayState()
            elif propertyName == 'exposure_time':
                self._updatePropertiesFromCamera()
                super().setParameter(
                    'Set exposure time', self.parameters['Real exposure time'].value
                )
            elif propertyName in ('trigger_source', 'trigger_mode'):
                try:
                    self._updateTriggerSourceFromCamera()
                except RuntimeError:
                    pass
            elif propertyName == 'binning':
                self._syncBinningFromCamera(result_value)
            elif propertyName not in self._ADVANCED_RECONNECT_EXCLUDED:
                self._advancedPropertyOverrides[propertyName] = result_value

            # Log success
            self.__logger.info(f'Successfully set {propertyName} to {result_value}')

            return {
                'success': True,
                'value': result_value,
                'error': None
            }

        except Exception as e:
            # Log failure
            error_msg = str(e)
            self.__logger.error(f'Failed to set {propertyName} to {value}: {error_msg}')

            return {
                'success': False,
                'value': None,
                'error': error_msg
            }

    def _syncSubarrayState(self):
        """Read the four subarray properties back from the camera and update
        ``_frameStart`` / ``_shape`` so that ImSwitch's internal state matches
        the hardware after any out-of-band subarray change (e.g. via the
        Advanced Properties tab).

        Missing properties (some cameras omit ``subarray_hpos`` / ``subarray_vpos``
        when subarray mode is off) are treated as 0 / full-chip size.
        """
        geometry = self._readSubarrayGeometry()
        self._frameStart = geometry[:2]
        self._shape = geometry[2:]
        self.__logger.debug(
            f'Synced subarray state: frameStart={self._frameStart}, shape={self._shape}'
        )

    def _syncBinningFromCamera(self, value=None):
        if value is None:
            try:
                value = self._camera.getPropertyValue('binning')[0]
            except Exception:
                return
        if isinstance(value, bytes):
            value = value.decode(errors='replace')
        if isinstance(value, str):
            value = value.lower().split('x', 1)[0]
        try:
            binning = int(round(float(value)))
        except (TypeError, ValueError):
            return
        if binning in self.supportedBinnings:
            super().setBinning(binning)

    @_camera_access
    def startAcquisition(self):
        self._camera.startAcquisition()

    @_camera_access
    def stopAcquisition(self):
        self._camera.stopAcquisition()

    def _setExposure(self, time):
        self._camera.setPropertyValue('exposure_time', time)

    @staticmethod
    def _setTriggerSourceOnCamera(camera, source):
        if source == 'Internal trigger':
            camera.setPropertyValue('trigger_source', 1)
        elif source == 'External "start-trigger"':
            camera.setPropertyValue('trigger_source', 2)
            camera.setPropertyValue('trigger_mode', 6)
        elif source == 'External "frame-trigger"':
            camera.setPropertyValue('trigger_source', 2)
            camera.setPropertyValue('trigger_mode', 1)
        else:
            raise ValueError(f'Invalid trigger source "{source}"')

    def _setTriggerSource(self, source):
        self._performSafeCameraAction(
            lambda: self._setTriggerSourceOnCamera(self._camera, source)
        )

    def _performSafeCameraAction(self, function):
        """Change a property that may require an idle camera.

        Acquisition ownership is authoritative: if the first write fails,
        retry after a stop and restart only when a lease says the camera was
        actually in use. This is also safe during lifecycle maintenance, where
        the detector necessarily has zero leases and must remain stopped.
        """
        wasLeased = self.acquisitionLeased
        try:
            function()
        except Exception:
            self.stopAcquisition()
            function()
            if wasLeased:
                self.startAcquisition()

    def _updateTimingPropertiesFromCamera(self):
        """Refresh camera-reported timing values without touching trigger state.

        Exposure edits use :meth:`_updatePropertiesFromCamera`, but ROI changes
        also alter derived timings such as ``timing_readout_time``.  Keeping
        this readback separate lets ``crop()`` refresh those values without
        needlessly re-reading or remapping the trigger configuration.
        """
        super().setParameter(
            'Real exposure time', self._camera.getPropertyValue('exposure_time')[0]
        )
        super().setParameter(
            'Internal frame interval',
            self._camera.getPropertyValue('internal_frame_interval')[0],
        )
        super().setParameter(
            'Readout time', self._camera.getPropertyValue('timing_readout_time')[0]
        )
        super().setParameter(
            'Internal frame rate', self._camera.getPropertyValue('internal_frame_rate')[0]
        )

    def _updatePropertiesFromCamera(self):
        self._updateTimingPropertiesFromCamera()

        try:
            self._updateTriggerSourceFromCamera()
        except RuntimeError as error:
            # Some camera/setup combinations expose trigger states that are not
            # represented by the three UI choices.  Do not make an unrelated
            # timing refresh or manager construction fail because of that.
            self.__logger.warning(f'Could not map camera trigger state to the UI: {error}')

    def _updateTriggerSourceFromCamera(self):
        """Read the trigger configuration and make the cache authoritative."""
        triggerSource = self._camera.getPropertyValue('trigger_source')[0]
        if triggerSource == 1:
            actual = 'Internal trigger'
        else:
            triggerMode = self._camera.getPropertyValue('trigger_mode')[0]
            if triggerSource == 2 and triggerMode == 6:
                actual = 'External "start-trigger"'
            elif triggerSource == 2 and triggerMode == 1:
                actual = 'External "frame-trigger"'
            else:
                raise RuntimeError(
                    f'Unsupported Hamamatsu trigger state '
                    f'(trigger_source={triggerSource}, trigger_mode={triggerMode}).'
                )

        # super(), not self: this is a read-back and must not write the hardware.
        super().setParameter('Trigger source', actual)
        return actual

    @property
    def _configuredForMock(self):
        return self._simulate == SIMULATE_ALWAYS

    def _bindDetectorLifecycleHost(self, detectorsManager, detectorName):
        """Bind the acquisition owner after DetectorsManager construction."""
        self._detectorsManagerForLifecycle = detectorsManager
        self._detectorLifecycle = _HamamatsuLifecycle(
            self, detectorsManager, detectorName
        )

    def getDeviceLifecycle(self):
        """Return the already-bound lifecycle without touching hardware."""
        return self._detectorLifecycle

    @staticmethod
    def _isDcamNoConnectionError(exc):
        """Recognize the legacy DCAM NOCONNECTION failure narrowly."""
        current = exc
        while current is not None:
            text = str(current).lower()
            if '0x80000f07' in text or 'no camera connection' in text:
                return True
            current = current.__cause__ or current.__context__
        return False

    def _closeCameraBackend(self, camera):
        if camera is None:
            return True
        try:
            shutdown = getattr(camera, 'shutdown', None)
            if callable(shutdown):
                shutdown()
            return True
        except Exception as exc:
            self._lastCloseError = exc
            self.__logger.warning(
                f'Error while closing Hamamatsu camera '
                f'{self._cameraModel(camera)}: {exc}'
            )
            return False

    def _configuredHamamatsuManagerNames(self):
        """Return configured Hamamatsu detector names, or ``None`` if unknown."""
        host = self._detectorsManagerForLifecycle
        get_names = getattr(host, 'getAllDeviceNames', None)
        if not callable(get_names):
            return None
        return get_names(
            condition=lambda manager: isinstance(manager, HamamatsuManager) and not manager._configuredForMock
        )

    def _resetStaleDcamSessionSingleCamera(self):
        """Rebuild a stale process-global DCAM session for one camera only."""
        names = self._configuredHamamatsuManagerNames()
        if names is None:
            raise DcamResetUnsafeError(
                'Cannot verify single-camera DCAM reset safety: detector host '
                'inventory is unavailable.'
            )
        if len(names) != 1 or names[0] != self.__name:
            raise DcamResetUnsafeError(
                'Automatic DCAM session reset is currently supported only when '
                f'exactly one Hamamatsu camera is configured; found {names!r}.'
            )

        from imswitch.imcontrol.model.interfaces.hamamatsu import (
            resetDcamSessionSingleCamera,
        )
        discovered = resetDcamSessionSingleCamera()
        if discovered < 1:
            raise RuntimeError(
                'DCAM session reset completed but no Hamamatsu camera was discovered.'
            )

        self._dcamSessionStale = False
        return discovered

    def _makeRealCamera(self):
        from imswitch.imcontrol.model.interfaces.hamamatsu import (
            HamamatsuCameraMR, enumerateCameraIdentities, resolveCameraIndex,
        )
        self._cameraSelection = None
        # Whether the driver's camera list carried IDs to look a serial up in.
        self._inventoryHasIds = False
        index = self._cameraId
        has_index = index is not None and bool(str(index).strip())
        model = self._cameraModelSelector or ''
        serial = self._cameraSerialSelector or ''
        if isinstance(model, str):
            model = model.strip()
        if isinstance(serial, str):
            serial = serial.strip()
        method = 'Camera list index'
        warning = None
        if model or serial:
            try:
                identities = enumerateCameraIdentities()
                self.__logger.info(f'DCAM camera inventory (index, model, ID): {identities!r}')
                self._inventoryHasIds = any(row[2] for row in identities)
                index = resolveCameraIndex(identities, model=model, serial=serial)
            except Exception as exc:
                if not has_index:
                    raise RuntimeError(
                        f'Hamamatsu identity selection failed: {exc}; '
                        'no fallback index configured.'
                    ) from exc
                method = 'Camera list index (fallback)'
                warning = f'Identity selection failed: {exc}'
                if not serial:
                    # A configured serial gets its own, fuller warning once the
                    # camera is open and its real identity is known.
                    self.__logger.warning(
                        f'{warning}; falling back to configured index={index!r}. '
                        'Verify the physical camera assignment before acquisition.'
                    )
            else:
                method = ('Model + serial number' if model and serial else
                          'Model' if model else 'Serial number')
                self.__logger.info(
                    f'Hamamatsu identity matched DCAM index {index} '
                    f'(configured index={self._cameraId!r})'
                )
        elif not has_index:
            raise ValueError('Configure at least one of index, cameraModel or serial.')
        # A union text field may save a newly typed index as a numeric string.
        # Keep the configuration untouched; only normalize the value for DCAM.
        if isinstance(index, str) and index.strip().lstrip('+-').isdigit():
            index = int(index)
        camera = HamamatsuCameraMR(index)
        self._cameraSelection = (method, index, warning)
        return camera

    @property
    def currentCameraIdentity(self):
        """Current successfully configured real camera; cached, no SDK access."""
        if (self._replacingThread is not None or self._camera is None
                or self.runtimeMode is not DeviceRuntimeMode.REAL
                or self.connectionState is not DeviceConnectionState.CONNECTED):
            return None
        return self._currentCameraIdentity

    def _setCameraConnected(self, camera, summary):
        """Publish actual hardware identity and selection method, cached only."""
        selection = self._cameraSelection
        method, index, warning = selection or ('Camera list index',
                                               getattr(camera, 'camera_id', self._cameraId), None)
        camera_id = getattr(camera, 'camera_identifier', None)
        identity = CameraIdentity.from_dcam(index, getattr(camera, 'camera_model', None), camera_id)
        self._currentCameraIdentity = identity
        self._lastCameraIdentity = identity
        details = [f'Connection method: {method}',
                   f'DCAM list index: {index}',
                   f'Model: {self._cameraModel(camera)}',
                   f'Serial number / camera ID: {camera_id or "Unavailable"}']
        if warning:
            details.extend((warning, 'Verify the physical camera assignment before acquisition.'))
        if identity.config_updates(self._cameraModelSelector, self._cameraSerialSelector):
            details.append('The detected camera identity can be imported into your configuration using Config Studio.')
        serialWarning = self._serialFallbackWarning(identity, self._cameraModel(camera), selection)
        self._serialMismatch = serialWarning is not None
        if serialWarning:
            self.__logger.warning(serialWarning)
        self._setConnected(summary, details='\n'.join(details), warning=serialWarning)

    def _serialFallbackWarning(self, identity, model, selection):
        """The warning for a camera opened although the configured serial
        number is not the one it reports (or could not be checked), else None.
        Judged on what the driver says the opened camera is, whichever way it
        was chosen (start-up, reconnect, shared recovery)."""
        configured = (self._cameraSerialSelector or '')
        configured = configured.strip() if isinstance(configured, str) else ''
        if not configured:
            return None
        opened = identity.camera_id
        if opened and _serialKey(opened) == _serialKey(configured):
            return None
        fellBack = bool(selection and (selection[2] or selection[0] == 'Camera list index (fallback)'))
        if not opened and not fellBack:
            return None
        wanted = f'serial {configured!r}'
        if isinstance(self._cameraModelSelector, str) and self._cameraModelSelector.strip():
            wanted += f' (model {self._cameraModelSelector.strip()!r})'
        if self._inventoryHasIds:
            problem = 'no connected camera has that serial, so it was not found'
        else:
            problem = 'the driver reports no camera IDs, so the serial could not be checked'
        return (
            f'Hamamatsu detector {self.__name!r}: the setup asks for {wanted}, but {problem}. '
            f'Opened instead: DCAM list index {identity.index}, '
            f'model {model or "not reported by the driver"}, '
            f'serial {opened or "not reported by the driver"} (as the driver reports them). '
            f'Frames from this camera are recorded under the name {self.__name!r}, '
            'although it may not be the physical camera the setup describes. '
            'Check the camera power and cable, or correct serial in the setup '
            '(scripts/diagnostics/hamamatsu_cam_order.py lists the connected cameras).'
        )

    @property
    def recordingAttributes(self):
        """What was actually opened, for the recording metadata: the opened
        camera's list index and ID as the driver reports them, and, when the
        setup names a serial number, that serial and whether it differed."""
        identity = self._currentCameraIdentity
        if (self.runtimeMode is not DeviceRuntimeMode.REAL or identity is None
                or self.connectionState is not DeviceConnectionState.CONNECTED):
            return {'Camera serial': 'mock' if self.runtimeMode is DeviceRuntimeMode.MOCK else ''}
        attrs = {'Camera list index': identity.index,
                 'Camera serial': identity.camera_id or ''}
        configured = self._cameraSerialSelector
        if isinstance(configured, str) and configured.strip():
            attrs['Configured serial'] = configured.strip()
            attrs['Serial mismatch'] = bool(self._serialMismatch)
        return attrs

    def _makeMockCamera(self):
        from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu
        return MockHamamatsu(*self._mockSensorShape)

    def _configureReplacementCamera(
        self, camera, *, runtimeExposure, runtimeTrigger, runtimeBinning,
        runtimeAdvanced, oldFrameStart, oldShape, oldFullShape, wasFullFrame
    ):
        """Replay ImSwitch-owned state onto one candidate replacement backend."""
        self._applyCameraProperties(camera, self._startupCameraProperties)
        newFullShape = self._cameraSensorShape(camera)
        self._camera = camera
        # A replacement mock keeps imaging the synthetic sample: the lattice
        # frame source was bound to the camera this one replaces.
        if self._mockFrames is not None and hasattr(camera, 'mock_frame_source'):
            camera.mock_frame_source = self._mockFrames
        self._setFullShape(newFullShape)

        try:
            # Dedicated manager state is authoritative for properties that have
            # normal ImSwitch controls. Advanced-property overrides follow.
            camera.setPropertyValue(
                'binning', f'{runtimeBinning}x{runtimeBinning}'.encode('ascii')
            )
            camera.setPropertyValue('exposure_time', runtimeExposure)
            self._setTriggerSourceOnCamera(camera, runtimeTrigger)
            self._applyCameraProperties(camera, runtimeAdvanced)

            if wasFullFrame:
                self.crop(0, 0, newFullShape[0], newFullShape[1])
            else:
                self.crop(
                    oldFrameStart[0], oldFrameStart[1],
                    oldShape[0], oldShape[1]
                )

            self._setModel(self._cameraModel(camera))
            self._updatePropertiesFromCamera()
            super().setParameter(
                'Set exposure time', self.parameters['Real exposure time'].value
            )
        except Exception:
            if self._camera is camera:
                self._camera = None
            self._setFullShape(oldFullShape)
            self._frameStart = oldFrameStart
            self._shape = oldShape
            raise

    @contextmanager
    def _sharedRecoveryMaintenance(self):
        with self._cameraAccessLock:
            if self._cameraAccessCount or self._replacingThread is not None:
                raise DeviceLifecycleBlockedError(
                    f'Hamamatsu camera {self.name} has a hardware operation in progress; retry when idle.')
            self._replacingThread = threading.get_ident()
        try:
            yield
        finally:
            with self._cameraAccessLock:
                self._replacingThread = None

    def _snapshotCameraRuntime(self):
        runtimeExposure = self.parameters['Set exposure time'].value
        runtimeTrigger = self.parameters['Trigger source'].value
        runtimeBinning = self.binning
        runtimeAdvanced = dict(self._advancedPropertyOverrides)
        oldFrameStart = tuple(self.frameStart)
        oldShape = tuple(self.shape)
        oldFullShape = tuple(self.fullShape)
        wasFullFrame = oldFrameStart == (0, 0) and oldShape == oldFullShape
        return dict(
            runtimeExposure=runtimeExposure,
            runtimeTrigger=runtimeTrigger,
            runtimeBinning=runtimeBinning,
            runtimeAdvanced=runtimeAdvanced,
            oldFrameStart=oldFrameStart,
            oldShape=oldShape,
            oldFullShape=oldFullShape,
            wasFullFrame=wasFullFrame,
        )

    def _reconnectCameraBackend(self):
        """Existing single-camera backend replacement."""
        replay = self._snapshotCameraRuntime()
        self._reconnectAdvice = None
        self._replacingThread = threading.get_ident()
        try:
            return self._reconnectCameraBackendReplacing(replay)
        finally:
            self._replacingThread = None

    def _retireForSharedRecovery(self):
        """Detach the active backend. Retain any failed closes until reset or retry."""
        self._currentCameraIdentity = None
        self._cameraSelection = None
        old, self._camera = self._camera, None
        candidates = self._retiredCameraBackends + ([old] if old is not None else [])
        self._retiredCameraBackends = []
        errors = []
        for camera in candidates:
            if not self._closeCameraBackend(camera):
                self._retiredCameraBackends.append(camera)
                if not self._isDcamNoConnectionError(self._lastCloseError):
                    errors.append(str(self._lastCloseError))
        return errors

    def _installSharedRecoveryMock(self, replay, error):
        self._currentCameraIdentity = None
        self._cameraSelection = None
        if self._simulate == SIMULATE_OFF:
            # No mock stands in for a camera that cannot be reached.
            self._closeCameraBackend(self._camera)
            self._camera = None
            self._deviceRuntimeMode = DeviceRuntimeMode.ABSENT
            self._setConnectionError(
                f'{error}; simulate is "off", so no mock camera replaces it')
            return False
        camera = None
        try:
            camera = self._makeMockCamera()
            self._configureReplacementCamera(camera, **replay)
        except Exception as exc:
            self._camera = None
            self._closeCameraBackend(camera)
            self._deviceRuntimeMode = DeviceRuntimeMode.ABSENT
            self._setConnectionError(f'{error}; mock initialization failed: {exc}')
            return False
        self._setConnectionError(error, summary='Hamamatsu shared recovery failed; mock fallback active',
                                 mock_active=True)
        return True

    def _openSharedRecoveryCamera(self, selection, replay, inventoryHasIds=True):
        from imswitch.imcontrol.model.interfaces.hamamatsu import HamamatsuCameraMR
        method, index, warning = selection
        camera = None
        try:
            camera = HamamatsuCameraMR(index)
            self._cameraSelection = selection
            self._inventoryHasIds = inventoryHasIds
            self._configureReplacementCamera(camera, **replay)
        except Exception:
            self._camera = None
            if camera is not None and not self._closeCameraBackend(camera):
                self._retiredCameraBackends.append(camera)
            raise
        self._dcamSessionStale = False
        self._setCameraConnected(camera, 'Hamamatsu camera reconnected (shared DCAM recovery)')

    def _reconnectCameraBackendReplacing(self, replay):
        self._currentCameraIdentity = None
        oldCamera, self._camera = self._camera, None

        if self._configuredForMock:
            self._closeCameraBackend(oldCamera)
            camera = self._makeMockCamera()
            self._configureReplacementCamera(camera, **replay)
            self._setMockActive('Mock camera configured')
            return False

        camera = None
        try:
            self._lastCloseError = None
            if not self._closeCameraBackend(oldCamera):
                # An unplugged camera often cannot be closed. That must not end
                # this attempt; a NOCONNECTION there means the session is stale.
                if self._isDcamNoConnectionError(self._lastCloseError):
                    self._dcamSessionStale = True

            if self._dcamSessionStale:
                try:
                    self._resetStaleDcamSessionSingleCamera()
                except DcamResetUnsafeError as unsafe:
                    # Still try to open: a plain dcam_open may work now.
                    self.__logger.warning(f'{unsafe} Trying to open the camera without a reset.')
                    self._reconnectAdvice = (
                        'The DCAM session may be stale and cannot be reset automatically '
                        'with several Hamamatsu cameras configured; restart ImSwitch '
                        'if the camera does not come back.'
                    )

            camera = self._makeRealCamera()
            self._configureReplacementCamera(camera, **replay)
        except Exception as exc:
            if self._isDcamNoConnectionError(exc):
                self._dcamSessionStale = True

            self._cameraSelection = None
            self.__logger.warning(f'Hamamatsu hardware reconnect failed: {exc}')
            self._closeCameraBackend(camera)

            if self._simulate == SIMULATE_OFF:
                raise self._notStartedError(self._cameraId, exc) from exc
            camera = self._makeMockCamera()
            try:
                self._configureReplacementCamera(camera, **replay)
            except Exception:
                self._closeCameraBackend(camera)
                raise

            detail = f'{exc} {_HAMAMATSU_RECONNECT_HINT}'
            self._setConnectionError(
                RuntimeError(detail),
                summary=(
                    'Hamamatsu camera reconnect failed; mock fallback active. '
                    'Try restarting the camera with USB plugged in.'
                ),
                mock_active=True,
            )
            self.__logger.info(
                f'Initialized camera, model: {self._cameraModel(camera)}'
            )
            return False

        self._dcamSessionStale = False
        self._setCameraConnected(camera, 'Hamamatsu camera reconnected')
        self.__logger.info(
            f'Initialized camera, model: {self._cameraModel(camera)}'
        )
        return True

    @staticmethod
    def _notStartedError(cameraId, error):
        return DeviceNotConnectedError(
            f'Hamamatsu camera {cameraId} could not be started: {error}. '
            f'Connect the device, or set its simulate setting to "onFailure" '
            f'to run on a mock instead.')

    def _getCameraObj(self, cameraId):
        if self._simulate == SIMULATE_ALWAYS:
            # Asked for (simulate "always"): no real camera to try, and nothing
            # to warn about.
            camera = self._makeMockCamera()
            self._setMockActive("Mock camera configured")
            self.__logger.info(f'Initialized camera, model: {self._cameraModel(camera)}')
            return camera
        try:
            camera = self._makeRealCamera()
            self._startupRealCamera = True
        except Exception as e:
            if self._simulate == SIMULATE_OFF:
                raise self._notStartedError(cameraId, e) from e
            self.__logger.warning(
                f'Failed to initialize Hamamatsu camera {cameraId}, loading mocker: {e}',
                exc_info=True
            )
            camera = self._makeMockCamera()
            self._setConnectionError(
                e,
                summary="Hamamatsu camera initialization failed; mock fallback active",
                mock_active=True,
            )

        self.__logger.info(f'Initialized camera, model: {self._cameraModel(camera)}')
        return camera

    def finalize(self):
        self.close()

    @_camera_access
    def close(self):
        self._currentCameraIdentity = None
        camera, self._camera = self._camera, None
        for backend in self._retiredCameraBackends + ([camera] if camera is not None else []):
            self._closeCameraBackend(backend)
        self._retiredCameraBackends = []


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
