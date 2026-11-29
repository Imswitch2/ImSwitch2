import pytest
from contextlib import contextmanager

from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch.imcontrol.model.devices import (
    DeviceConnectionState, DeviceRuntimeMode, HardwareDeviceId,
)
from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu
from imswitch.imcontrol.model.managers.detectors.HamamatsuManager import (
    HamamatsuManager,
)


class _FakeCamera:
    def __init__(self, model, width=2048, height=2048):
        self.camera_model = model.encode()
        self.max_width = width
        self.max_height = height
        self.properties = {
            'image_width': width,
            'image_height': height,
            'image_framebytes': width * height * 2,
            'subarray_hpos': 0,
            'subarray_vpos': 0,
            'subarray_hsize': width,
            'subarray_vsize': height,
            'subarray_mode': b'OFF',
            'exposure_time': 0.01,
            'internal_frame_interval': 0.01,
            'timing_readout_time': 0.001,
            'internal_frame_rate': 100.0,
            'trigger_source': 1,
            'trigger_mode': 1,
            'binning': 1,
            'readout_speed': 1,
        }
        self.shutdownCalled = False
        self.started = False

    def getPropertyValue(self, name):
        return self.properties[name], 'REAL'

    def setPropertyValue(self, name, value):
        if name == 'subarray_mode':
            self.properties[name] = value
            return value
        if name == 'binning':
            if isinstance(value, bytes):
                value = int(value.decode().split('x', 1)[0])
            self.properties[name] = value
            return value
        self.properties[name] = value
        return value

    def startAcquisition(self):
        self.started = True

    def stopAcquisition(self):
        self.started = False

    def shutdown(self):
        self.shutdownCalled = True

    def updateIndices(self):
        pass

    def getLast(self):
        return None

    def getFrames(self):
        return [], (self.properties['subarray_hsize'], self.properties['subarray_vsize'])


class _LifecycleHost:
    def __init__(self):
        self.maintenanceCalls = 0
        self.clearedFaults = []

    @contextmanager
    def detectorLifecycleMaintenance(self, detectorName):
        self.maintenanceCalls += 1
        yield

    def clearFaultAfterHardwareReplacement(self, detectorName):
        self.clearedFaults.append(detectorName)


def _info(camera_id=0, *, width=2048, height=2048):
    return DetectorInfo(
        analogChannel=None,
        digitalLine=None,
        managerName='HamamatsuManager',
        managerProperties={
            'cameraListIndex': camera_id,
            'hamamatsu': {
                'subarray_hsize': width,
                'subarray_vsize': height,
            },
            'cameraPixelSizeUm': 0.15,
        },
        forAcquisition=True,
        forFocusLock=False,
    )


def test_hamamatsu_mock_accepts_configured_sensor_size():
    camera = MockHamamatsu(width=2304, height=2304)

    assert camera.max_width == 2304
    assert camera.max_height == 2304
    assert camera.getPropertyValue('image_width')[0] == 2304
    assert camera.getPropertyValue('image_height')[0] == 2304
    assert camera.getPropertyValue('subarray_hsize')[0] == 2304
    assert camera.getPropertyValue('subarray_vsize')[0] == 2304


def test_hamamatsu_reconnect_replays_runtime_state_and_updates_sensor(monkeypatch):
    startup = _FakeCamera('startup', 2048, 2048)
    replacement = _FakeCamera('replacement', 2304, 2304)
    cameras = [startup, replacement]

    def get_camera(manager, _camera_id):
        camera = cameras.pop(0)
        manager._setConnected(f'{manager._cameraModel(camera)} connected')
        return camera

    monkeypatch.setattr(HamamatsuManager, '_getCameraObj', get_camera)
    manager = HamamatsuManager(_info(), 'Orca')
    # Reconnect builds its camera through _makeRealCamera, never _getCameraObj.
    monkeypatch.setattr(manager, '_makeRealCamera', lambda: cameras.pop(0))
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    manager.setParameter('Set exposure time', 0.05)
    manager.setParameter('Trigger source', 'External "frame-trigger"')
    manager.setBinning(2)
    manager.crop(100, 120, 400, 304)
    result = manager.setAdvancedProperty('readout_speed', 7)
    assert result['success'] is True

    reconnect = manager.getDeviceLifecycle().reconnect()

    assert reconnect.success is True
    assert reconnect.hardware_id == HardwareDeviceId('detector', 'detector:Orca')
    assert startup.shutdownCalled is True
    assert manager._camera is replacement
    assert manager.model == 'replacement'
    assert manager.fullShape == (2304, 2304)
    assert manager.frameStart == (100, 120)
    assert manager.shape == (400, 304)
    assert replacement.properties['exposure_time'] == 0.05
    assert replacement.properties['trigger_source'] == 2
    assert replacement.properties['trigger_mode'] == 1
    assert replacement.properties['binning'] == 2
    assert replacement.properties['readout_speed'] == 7
    assert replacement.started is False
    assert host.clearedFaults == ['Orca']


def test_hamamatsu_full_frame_maps_to_new_real_sensor_size(monkeypatch):
    startup = _FakeCamera('startup', 2048, 2048)
    replacement = _FakeCamera('replacement', 2304, 2304)
    cameras = [startup, replacement]

    def get_camera(manager, _camera_id):
        camera = cameras.pop(0)
        manager._setConnected('connected')
        return camera

    monkeypatch.setattr(HamamatsuManager, '_getCameraObj', get_camera)
    manager = HamamatsuManager(_info(), 'Orca')
    # Reconnect builds its camera through _makeRealCamera, never _getCameraObj.
    monkeypatch.setattr(manager, '_makeRealCamera', lambda: cameras.pop(0))
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    reconnect = manager.getDeviceLifecycle().reconnect()

    assert reconnect.success is True
    assert manager.fullShape == (2304, 2304)
    assert manager.frameStart == (0, 0)
    assert manager.shape == (2304, 2304)


def test_hamamatsu_reconnect_keeps_real_to_mock_fallback_semantics(monkeypatch):
    startup = _FakeCamera('startup')
    fallback = _FakeCamera('mock')

    def get_camera(manager, _camera_id):
        manager._setConnected('camera connected')
        return startup

    def no_camera():
        raise RuntimeError('camera not found')

    monkeypatch.setattr(HamamatsuManager, '_getCameraObj', get_camera)
    manager = HamamatsuManager(_info(), 'Orca')
    monkeypatch.setattr(manager, '_makeRealCamera', no_camera)
    monkeypatch.setattr(manager, '_makeMockCamera', lambda: fallback)
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    result = manager.getDeviceLifecycle().reconnect()

    assert result.success is False
    assert 'mock fallback active' in result.summary
    assert manager._camera is fallback
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert host.clearedFaults == ['Orca']

def test_hamamatsu_reconnect_can_recover_real_after_mock_fallback(monkeypatch):
    startup = _FakeCamera('startup')
    disconnected = _FakeCamera('disconnected')
    replacement = _FakeCamera('replacement')

    def get_camera(manager, _camera_id):
        manager._setConnected('startup connected')
        return startup

    monkeypatch.setattr(HamamatsuManager, '_getCameraObj', get_camera)
    manager = HamamatsuManager(_info(width=2304, height=2304), 'Orca')
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    cameras = [disconnected, replacement]
    monkeypatch.setattr(manager, '_makeRealCamera', lambda: cameras.pop(0))

    original_configure = manager._configureReplacementCamera

    def configure(camera, **kwargs):
        if camera is disconnected:
            raise RuntimeError('property replay failed')
        return original_configure(camera, **kwargs)

    monkeypatch.setattr(manager, '_configureReplacementCamera', configure)

    first = manager.getDeviceLifecycle().reconnect()

    assert first.success is False
    assert isinstance(manager._camera, MockHamamatsu)
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert disconnected.shutdownCalled is True

    second = manager.getDeviceLifecycle().reconnect()

    assert second.success is True
    assert manager._camera is replacement
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.connectionState is DeviceConnectionState.CONNECTED


def test_hamamatsu_reconnect_configuration_failure_installs_mock(monkeypatch):
    startup = _FakeCamera('startup')
    stale = _FakeCamera('stale')

    def get_camera(manager, _camera_id):
        manager._setConnected('startup connected')
        return startup

    monkeypatch.setattr(HamamatsuManager, '_getCameraObj', get_camera)
    manager = HamamatsuManager(_info(width=2304, height=2304), 'Orca')
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    monkeypatch.setattr(manager, '_makeRealCamera', lambda: stale)
    original_configure = manager._configureReplacementCamera
    def configure(camera, **kwargs):
        if camera is stale:
            raise RuntimeError('property replay failed')
        return original_configure(camera, **kwargs)
    monkeypatch.setattr(manager, '_configureReplacementCamera', configure)


    result = manager.getDeviceLifecycle().reconnect()

    assert result.success is False
    assert isinstance(manager._camera, MockHamamatsu)
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert manager.fullShape == (2304, 2304)
    assert host.clearedFaults == ['Orca']

    # Regression: a failed physical reconnect must still leave a usable backend.
    manager.startAcquisition()
    manager.stopAcquisition()


def test_hamamatsu_noconnection_marks_session_stale_and_resets_next_reconnect(monkeypatch):
    startup = _FakeCamera('startup')
    disconnected = _FakeCamera('disconnected')
    replacement = _FakeCamera('replacement')

    monkeypatch.setattr(
        HamamatsuManager,
        '_getCameraObj',
        lambda manager, _camera_id: startup,
    )
    manager = HamamatsuManager(_info(), 'Orca')
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')

    cameras = [disconnected, replacement]
    monkeypatch.setattr(manager, '_makeRealCamera', lambda: cameras.pop(0))
    original_configure = manager._configureReplacementCamera

    def configure(camera, **kwargs):
        if camera is disconnected:
            raise RuntimeError(
                'dcam error 0x80000F07: No camera connection!'
            )
        return original_configure(camera, **kwargs)

    monkeypatch.setattr(manager, '_configureReplacementCamera', configure)

    first = manager.getDeviceLifecycle().reconnect()

    assert first.success is False
    assert isinstance(manager._camera, MockHamamatsu)
    assert manager._dcamSessionStale is True
    assert startup.shutdownCalled is True
    assert disconnected.shutdownCalled is True
    assert 'restart' in first.summary.lower()

    resetCalls = []

    def reset_stale_session():
        resetCalls.append(True)
        manager._dcamSessionStale = False
        return 1

    monkeypatch.setattr(
        manager, '_resetStaleDcamSessionSingleCamera', reset_stale_session
    )

    second = manager.getDeviceLifecycle().reconnect()

    assert second.success is True
    assert resetCalls == [True]
    assert manager._dcamSessionStale is False
    assert manager._camera is replacement


def test_hamamatsu_single_camera_reset_refuses_multiple_hamamatsu_managers(monkeypatch):
    startup = _FakeCamera('startup')
    monkeypatch.setattr(
        HamamatsuManager,
        '_getCameraObj',
        lambda manager, _camera_id: startup,
    )
    manager = HamamatsuManager(_info(), 'Orca')
    manager._dcamSessionStale = True
    monkeypatch.setattr(
        manager, '_configuredHamamatsuManagerNames',
        lambda: ['Orca', 'Orca2'],
    )

    import pytest
    with pytest.raises(RuntimeError, match='exactly one Hamamatsu camera'):
        manager._resetStaleDcamSessionSingleCamera()

    assert manager._dcamSessionStale is True


class _TwoCameraHost(_LifecycleHost):
    def getAllDeviceNames(self, condition=None):
        return ['Orca', 'Orca2']


def test_multi_camera_stale_session_still_tries_to_open(monkeypatch):
    """Review: with two Hamamatsu cameras the refused reset blocked every later
    reconnect for good. It now skips the reset, tries to open, clears the flag
    on success -- and advises a restart only when that fails."""
    startup = _FakeCamera('startup')
    replacement = _FakeCamera('replacement')
    monkeypatch.setattr(HamamatsuManager, '_getCameraObj',
                        lambda manager, _camera_id: startup)
    manager = HamamatsuManager(_info(), 'Orca')
    manager._bindDetectorLifecycleHost(_TwoCameraHost(), 'Orca')
    manager._detectorsManagerForLifecycle = _TwoCameraHost()
    manager._dcamSessionStale = True

    monkeypatch.setattr(manager, '_makeRealCamera',
                        lambda: (_ for _ in ()).throw(RuntimeError('camera busy')))
    failed = manager.getDeviceLifecycle().reconnect()
    assert failed.success is False
    assert 'restart ImSwitch' in failed.summary

    monkeypatch.setattr(manager, '_makeRealCamera', lambda: replacement)
    result = manager.getDeviceLifecycle().reconnect()
    assert result.success is True
    assert manager._camera is replacement
    assert manager._dcamSessionStale is False


def test_failed_close_of_the_dead_camera_does_not_end_the_attempt(monkeypatch):
    startup = _FakeCamera('startup')
    replacement = _FakeCamera('replacement')

    def dead_shutdown():
        raise RuntimeError('dcam error 0x80000F07: No camera connection!')

    startup.shutdown = dead_shutdown
    monkeypatch.setattr(HamamatsuManager, '_getCameraObj',
                        lambda manager, _camera_id: startup)
    manager = HamamatsuManager(_info(), 'Orca')
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')
    resets = []
    monkeypatch.setattr(manager, '_resetStaleDcamSessionSingleCamera',
                        lambda: resets.append(True) or 1)
    monkeypatch.setattr(manager, '_makeRealCamera', lambda: replacement)

    result = manager.getDeviceLifecycle().reconnect()
    assert result.success is True                 # one press, not three
    assert resets == [True]                       # the NOCONNECTION on close was seen
    assert manager._camera is replacement


def test_settings_from_another_thread_are_refused_while_replacing(monkeypatch):
    import threading
    from imswitch.imcontrol.model.managers.detectors.HamamatsuManager import (
        HamamatsuReconnectingError,
    )

    startup = _FakeCamera('startup')
    monkeypatch.setattr(HamamatsuManager, '_getCameraObj',
                        lambda manager, _camera_id: startup)
    manager = HamamatsuManager(_info(), 'Orca')
    manager._replacingThread = threading.get_ident() + 1    # someone else replaces
    with pytest.raises(HamamatsuReconnectingError):
        manager.setParameter('Set exposure time', 0.02)
    with pytest.raises(HamamatsuReconnectingError):
        manager.crop(0, 0, 100, 100)
    manager._replacingThread = None
    manager.setParameter('Set exposure time', 0.02)


@pytest.mark.parametrize('selectors, expected, enumerate_calls', [
    ({}, 0, 0),
    ({'cameraModel': '', 'cameraSerialNumber': '  '}, 0, 0),
    ({'cameraModel': 'Model-A'}, 1, 1),
    ({'cameraSerialNumber': '00123'}, 1, 1),
    ({'cameraModel': 'Model-A', 'cameraSerialNumber': '00123'}, 1, 1),
    ({'cameraModel': 'wrong'}, 0, 1),
    ({'cameraSerialNumber': 'wrong'}, 0, 1),
    ({'cameraModel': 'Model-B', 'cameraSerialNumber': '00123'}, 0, 1),
])
def test_hamamatsu_startup_identity_selection(monkeypatch, selectors, expected, enumerate_calls):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    opened, enumerated = [], []

    def enumerate_cameras():
        enumerated.append(True)
        return [(0, 'Model-B', 'S/N: 456'), (1, 'Model-A', 'S/N: 00123')]

    def open_camera(index):
        opened.append(index)
        return _FakeCamera('test')

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', enumerate_cameras)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    info = _info()
    info.managerProperties.update(selectors)
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert opened == [expected]
        assert len(enumerated) == enumerate_calls
        assert manager._cameraId == 0
        assert manager.runtimeMode is DeviceRuntimeMode.REAL
    finally:
        manager.close()


def test_hamamatsu_reconnect_resolves_identity_again(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    inventory = [(0, 'A', '001'), (1, 'B', '002')]
    opened = []

    def open_camera(index):
        opened.append(index)
        return _FakeCamera('test')

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: inventory)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    info = _info()
    info.managerProperties['cameraSerialNumber'] = '001'
    manager = HamamatsuManager(info, 'Orca')
    host = _LifecycleHost()
    manager._bindDetectorLifecycleHost(host, 'Orca')
    try:
        inventory[:] = [(0, 'B', '002'), (1, 'A', '001')]
        assert manager.getDeviceLifecycle().reconnect().success
        assert opened == [0, 1]
        assert manager._cameraId == 0
    finally:
        manager.close()


def test_hamamatsu_identity_query_error_falls_back_then_mock_if_open_fails(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    opened = []

    def fail_enumeration():
        raise RuntimeError('identity query unavailable')

    def fail_open(index):
        opened.append(index)
        raise RuntimeError('camera unavailable')

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', fail_enumeration)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', fail_open)
    info = _info(camera_id=1)
    info.managerProperties['cameraSerialNumber'] = '001'
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert opened == [1]
        assert isinstance(manager._camera, MockHamamatsu)
        assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    finally:
        manager.close()


def test_hamamatsu_explicit_mock_bypasses_identity_selection(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu

    def unexpected(*args):
        pytest.fail('Explicit mock must not touch DCAM')

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', unexpected)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', unexpected)
    info = _info(camera_id='mock')
    info.managerProperties.update(cameraModel='A', cameraSerialNumber='001')
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert isinstance(manager._camera, MockHamamatsu)
    finally:
        manager.close()


@pytest.mark.parametrize('selectors, expected_index, method', [
    ({'cameraModel': 'B'}, 1, 'Model'),
    ({'cameraSerialNumber': '002'}, 1, 'Serial number'),
    ({'cameraModel': 'B', 'cameraSerialNumber': '002'}, 1, 'Model + serial number'),
    ({'cameraListIndex': 0}, 0, 'Camera list index'),
    ({'cameraListIndex': '1'}, 1, 'Camera list index'),
    ({'cameraListIndex': '', 'cameraModel': 'B'}, 1, 'Model'),
    ({'cameraListIndex': None, 'cameraSerialNumber': '002'}, 1, 'Serial number'),
    ({'cameraListIndex': 0, 'cameraSerialNumber': 'wrong'}, 0, 'Camera list index (fallback)'),
])
def test_hamamatsu_selection_and_cached_hardware_details(monkeypatch, selectors, expected_index, method):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    from imswitch.imcontrol.model.devices.supervisor import resolveDeviceStatus
    from imswitch.imcontrol.model.devices import DeviceId

    inventory = [(0, 'A', 'S/N: 001'), (1, 'B', 'S/N: 002')]
    opened = []

    def open_camera(index):
        opened.append(index)
        _, model, identifier = inventory[index]
        camera = _FakeCamera(model)
        camera.camera_identifier = identifier
        return camera

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: inventory)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    info = _info()
    del info.managerProperties['cameraListIndex']
    info.managerProperties.update(selectors)
    manager = HamamatsuManager(info, 'Orca')
    try:
        def unexpected():
            pytest.fail('Status must not query DCAM')
        monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', unexpected)
        status = resolveDeviceStatus(DeviceId('detector', 'Orca'), manager)
        assert opened == [expected_index]
        assert status.connection is DeviceConnectionState.CONNECTED
        assert f'Connection method: {method}\n' in status.details
        assert f'DCAM list index: {expected_index}' in status.details
        assert f'Model: {inventory[expected_index][1]}' in status.details
        assert f'Serial number / camera ID: {inventory[expected_index][2]}' in status.details
        assert ('Identity selection failed:' in status.details) == ('fallback' in method)
        identity = manager.currentCameraIdentity
        assert identity.index == expected_index
        assert identity.model == inventory[expected_index][1]
        assert identity.camera_id == inventory[expected_index][2]
        assert identity.serial_number == inventory[expected_index][2][5:]
        assert ('using Config Studio' in status.details) == bool(
            identity.config_updates(selectors.get('cameraModel'), selectors.get('cameraSerialNumber'))
        )
    finally:
        manager.close()
        assert manager.currentCameraIdentity is None


@pytest.mark.parametrize('selectors', [
    {}, {'cameraListIndex': '   '}, {'cameraModel': 'wrong'},
    {'cameraSerialNumber': 'wrong'}, {'cameraListIndex': None, 'cameraModel': 'wrong'},
    {'cameraModel': 'A'},  # ambiguous
])
def test_hamamatsu_no_index_does_not_guess(monkeypatch, selectors):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: [(0, 'A', '001'), (1, 'A', '002')])
    opened = []
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', lambda index: opened.append(index))
    info = _info()
    del info.managerProperties['cameraListIndex']
    info.managerProperties.update(selectors)
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert not opened
        assert manager.runtimeMode is DeviceRuntimeMode.MOCK
        assert manager.connectionState is DeviceConnectionState.ERROR
        assert 'Connection method:' not in manager.connectionStatusDetails
    finally:
        manager.close()


def test_hamamatsu_reconnect_updates_status_and_clears_identity_on_failure(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    inventory = [(0, 'A', 'S/N: 001'), (1, 'B', 'S/N: 002')]

    def open_camera(index):
        _, model, identifier = inventory[index]
        camera = _FakeCamera(model)
        camera.camera_identifier = identifier
        return camera

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: inventory)
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    info = _info()
    del info.managerProperties['cameraListIndex']
    info.managerProperties['cameraSerialNumber'] = '001'
    manager = HamamatsuManager(info, 'Orca')
    manager._bindDetectorLifecycleHost(_LifecycleHost(), 'Orca')
    try:
        assert 'DCAM list index: 0' in manager.connectionStatusDetails
        assert manager.currentCameraIdentity.index == 0
        assert manager.currentCameraIdentity.serial_number == '001'
        inventory[:] = [(0, 'B', 'S/N: 002'), (1, 'A', 'S/N: 001')]
        assert manager.getDeviceLifecycle().reconnect().success
        assert 'DCAM list index: 1' in manager.connectionStatusDetails
        assert manager.currentCameraIdentity.index == 1
        assert manager.currentCameraIdentity.serial_number == '001'
        inventory[:] = [(0, 'B', 'S/N: 002')]
        assert not manager.getDeviceLifecycle().reconnect().success
        assert manager.runtimeMode is DeviceRuntimeMode.MOCK
        assert 'DCAM list index:' not in manager.connectionStatusDetails
        assert 'no fallback cameraListIndex configured' in manager.connectionStatusDetails
        assert manager.currentCameraIdentity is None
    finally:
        manager.close()


def test_hamamatsu_identity_not_published_before_startup_configuration(monkeypatch):
    camera = _FakeCamera('A')
    camera.camera_identifier = 'S/N: 001'
    monkeypatch.setattr(HamamatsuManager, '_makeRealCamera', lambda self: camera)
    apply_properties = HamamatsuManager._applyCameraProperties

    def observe(manager, backend, properties):
        assert manager.currentCameraIdentity is None
        return apply_properties(manager, backend, properties)

    monkeypatch.setattr(HamamatsuManager, '_applyCameraProperties', observe)
    manager = HamamatsuManager(_info(), 'Orca')
    try:
        assert manager.currentCameraIdentity.serial_number == '001'
    finally:
        manager.close()


def test_explicit_mock_has_no_importable_identity():
    manager = HamamatsuManager(_info('mock'), 'Orca')
    try:
        assert manager.currentCameraIdentity is None
    finally:
        manager.close()
