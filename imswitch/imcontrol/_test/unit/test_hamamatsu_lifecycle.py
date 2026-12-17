import pytest
from contextlib import contextmanager

from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch.imcontrol.model.setup_migration import upgradeDeviceEntry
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


def _info(camera_id=0, *, width=2048, height=2048, simulate=None, legacy=False):
    """``legacy`` spells the properties with their format 1 names, which
    ``DetectorInfo`` upgrades (``cameraListIndex: "mock"`` also sets ``simulate``)."""
    return DetectorInfo(
        analogChannel=None,
        digitalLine=None,
        managerName='HamamatsuManager',
        managerProperties={
            'cameraListIndex' if legacy else 'index': camera_id,
            'hamamatsu' if legacy else 'cameraSettings': {
                'subarray_hsize': width,
                'subarray_vsize': height,
            },
            'cameraPixelSizeUm': 0.15,
        },
        forAcquisition=True,
        forFocusLock=False,
        simulate=simulate,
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
    def __init__(self, managers):
        super().__init__()
        self.managers = managers
        self.blocked = None

    def getAllDeviceNames(self, condition=None):
        return [name for name, manager in self.managers.items()
                if condition is None or condition(manager)]

    def __getitem__(self, name):
        return self.managers[name]

    @contextmanager
    def detectorLifecycleMaintenance(self, name):
        from imswitch.imcontrol.model.devices import DeviceLifecycleBlockedError
        if name == self.blocked:
            raise DeviceLifecycleBlockedError('camera leased')
        with super().detectorLifecycleMaintenance(name):
            yield


def _shared_setup(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    from imswitch.imcontrol.model.devices import DeviceLifecycleBlockedError
    inventory = [(0, 'same', 'S/N: 001'), (1, 'same', 'S/N: 002')]
    events = []
    def open_camera(index):
        row = next(row for row in inventory if row[0] == index)
        cam = _FakeCamera(row[1], width=64, height=64)
        cam.camera_id, cam.camera_identifier = row[0], row[2]
        events.append(('open', index))
        cam.shutdown = lambda: events.append(('close', row[2]))
        return cam
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: list(inventory))
    monkeypatch.setattr(hamamatsu, 'resetDcamSession', lambda: events.append(('reset',)))
    managers = {name: HamamatsuManager(_info(i, width=64, height=64), name)
                for i, name in enumerate(('A', 'B'))}
    host = _TwoCameraHost(managers)
    for name, manager in managers.items():
        manager._bindDetectorLifecycleHost(host, name)
    events.clear()
    return managers, host, inventory, events


def test_shared_reconnect_requires_confirmation_and_idle_group(monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceLifecycleBlockedError
    managers, host, inventory, events = _shared_setup(monkeypatch)
    lifecycle = managers['B'].getDeviceLifecycle()
    with pytest.raises(DeviceLifecycleBlockedError, match='confirmation'):
        lifecycle.reconnect()
    host.blocked = 'A'
    with pytest.raises(DeviceLifecycleBlockedError, match='leased'):
        lifecycle.reconnect(confirmed_shared_recovery=True)
    assert events == []


def test_shared_reconnect_swapped_indices_preserves_settings(monkeypatch):
    managers, host, inventory, events = _shared_setup(monkeypatch)
    managers['A'].setParameter('Set exposure time', 0.023)
    inventory[:] = [(0, 'same', 'S/N: 002'), (1, 'same', 'S/N: 001')]
    result = managers['B'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
    assert result.success
    assert [d.name for d in result.affected_device_ids] == ['A', 'B']
    assert events == [('close', 'S/N: 001'), ('close', 'S/N: 002'), ('reset',), ('open', 1), ('open', 0)]
    assert managers['A'].currentCameraIdentity.serial_number == '001'
    assert managers['A'].parameters['Set exposure time'].value == pytest.approx(0.023)
    assert managers['B'].currentCameraIdentity.index == 0
    assert host.clearedFaults == ['A', 'B']


def test_shared_reconnect_missing_camera_preserves_survivor_and_remembers_serial(monkeypatch):
    managers, host, inventory, events = _shared_setup(monkeypatch)
    inventory[:] = [(0, 'same', 'S/N: 002')]
    lifecycle = managers['A'].getDeviceLifecycle()
    result = lifecycle.reconnect(confirmed_shared_recovery=True)
    assert not result.success
    assert managers['A'].runtimeMode is DeviceRuntimeMode.MOCK
    assert managers['A'].currentCameraIdentity is None
    assert managers['A']._lastCameraIdentity.serial_number == '001'
    assert managers['B'].currentCameraIdentity.serial_number == '002'
    assert events.count(('reset',)) == 1
    inventory[:] = [(0, 'same', 'S/N: 002'), (1, 'same', 'S/N: 001')]
    assert lifecycle.reconnect(confirmed_shared_recovery=True).success
    assert managers['A'].currentCameraIdentity.index == 1


def test_shared_reconnect_aborts_unexpected_close_failure(monkeypatch):
    managers, host, inventory, events = _shared_setup(monkeypatch)
    old = managers['A']._camera
    old.shutdown = lambda: (_ for _ in ()).throw(RuntimeError('unexpected close failure'))
    result = managers['B'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
    assert not result.success
    assert ('reset',) not in events
    assert managers['A']._retiredCameraBackends == [old]
    assert managers['A'].runtimeMode is DeviceRuntimeMode.MOCK
    assert managers['B'].currentCameraIdentity.serial_number == '002'
    assert host.clearedFaults == []


def test_shared_reconnect_allows_noconnection_close_but_reset_failure_falls_back(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    managers, host, inventory, events = _shared_setup(monkeypatch)
    old = managers['A']._camera
    old.shutdown = lambda: (_ for _ in ()).throw(RuntimeError('No camera connection'))
    monkeypatch.setattr(hamamatsu, 'resetDcamSession', lambda: (_ for _ in ()).throw(RuntimeError('reset failed')))
    result = managers['A'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
    assert not result.success
    assert managers['A']._retiredCameraBackends == [old]
    assert all(m.runtimeMode is DeviceRuntimeMode.MOCK for m in managers.values())
    assert all(m.currentCameraIdentity is None for m in managers.values())
    assert host.clearedFaults == []


def test_shared_recovery_refuses_inflight_sdk_access(monkeypatch):
    import threading
    from imswitch.imcontrol.model.devices import DeviceLifecycleBlockedError
    managers, host, inventory, events = _shared_setup(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    def read():
        entered.set()
        release.wait(3)
        return []
    managers['A']._camera.getAdvancedPropertyInfo = read
    thread = threading.Thread(target=managers['A'].getAdvancedPropertyInfo)
    thread.start()
    try:
        assert entered.wait(1)
        with pytest.raises(DeviceLifecycleBlockedError, match='operation in progress'):
            managers['B'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
        assert events == []
    finally:
        release.set()
        thread.join(4)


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
    ({'cameraModel': '', 'serial': '  '}, 0, 0),
    ({'cameraModel': 'Model-A'}, 1, 1),
    ({'serial': '00123'}, 1, 1),
    ({'cameraModel': 'Model-A', 'serial': '00123'}, 1, 1),
    ({'cameraModel': 'wrong'}, 0, 1),
    ({'serial': 'wrong'}, 0, 1),
    ({'cameraModel': 'Model-B', 'serial': '00123'}, 0, 1),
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
    info.managerProperties['serial'] = '001'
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
    info.managerProperties['serial'] = '001'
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
    info = _info(camera_id='mock', legacy=True)
    info.managerProperties.update(cameraModel='A', serial='001')
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert isinstance(manager._camera, MockHamamatsu)
    finally:
        manager.close()


@pytest.mark.parametrize('selectors, expected_index, method', [
    ({'cameraModel': 'B'}, 1, 'Model'),
    ({'serial': '002'}, 1, 'Serial number'),
    ({'cameraModel': 'B', 'serial': '002'}, 1, 'Model + serial number'),
    ({'index': 0}, 0, 'Camera list index'),
    ({'index': '1'}, 1, 'Camera list index'),
    ({'index': '', 'cameraModel': 'B'}, 1, 'Model'),
    ({'index': None, 'serial': '002'}, 1, 'Serial number'),
    ({'index': 0, 'serial': 'wrong'}, 0, 'Camera list index (fallback)'),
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
    del info.managerProperties['index']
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
            identity.config_updates(selectors.get('cameraModel'), selectors.get('serial'))
        )
    finally:
        manager.close()
        assert manager.currentCameraIdentity is None


@pytest.mark.parametrize('selectors', [
    {}, {'index': '   '}, {'cameraModel': 'wrong'},
    {'serial': 'wrong'}, {'index': None, 'cameraModel': 'wrong'},
    {'cameraModel': 'A'},  # ambiguous
])
def test_hamamatsu_no_index_does_not_guess(monkeypatch, selectors):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: [(0, 'A', '001'), (1, 'A', '002')])
    opened = []
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', lambda index: opened.append(index))
    info = _info()
    del info.managerProperties['index']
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
    del info.managerProperties['index']
    info.managerProperties['serial'] = '001'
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
        assert 'no fallback index configured' in manager.connectionStatusDetails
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


def test_shared_recovery_reinit_failure_does_not_keep_invalid_handles(monkeypatch):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    managers, host, inventory, events = _shared_setup(monkeypatch)
    old = managers['A']._camera
    old.shutdown = lambda: (_ for _ in ()).throw(RuntimeError('No camera connection'))
    monkeypatch.setattr(hamamatsu, '_dcam_session_generation', 0)
    def reset():
        hamamatsu._dcam_session_generation += 1
        raise RuntimeError('init failed after uninit')
    monkeypatch.setattr(hamamatsu, 'resetDcamSession', reset)
    result = managers['B'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
    assert not result.success
    assert managers['A']._retiredCameraBackends == []
    assert all(m.runtimeMode is DeviceRuntimeMode.MOCK for m in managers.values())


def test_shared_service_requires_confirmation_and_publishes_group(monkeypatch):
    from types import SimpleNamespace
    from imswitch.imcontrol.model.devices import (
        DeviceLifecycleService, DeviceLifecycleBlockedError, DeviceId, DeviceDescriptor,
        DeviceGraph, DeviceRole, DeviceSection,
    )
    managers, host, inventory, events = _shared_setup(monkeypatch)
    graph = DeviceGraph(tuple(DeviceDescriptor(
        DeviceId('detector', name), m.getDeviceLifecycle().hardware_id, name,
        'detector', DeviceRole.PRIMARY, DeviceSection.DEVICES, 'HamamatsuManager')
        for name, m in managers.items()), ())
    supervisor = SimpleNamespace(getDeviceGraph=lambda: graph,
                                 getManager=lambda d: managers[d.name])
    service = DeviceLifecycleService(SimpleNamespace(), supervisor)
    hid = managers['B'].getDeviceLifecycle().hardware_id
    assert tuple(d.name for d in service.sharedReconnectDeviceIds(hid)) == ('A', 'B')
    with pytest.raises(DeviceLifecycleBlockedError, match='confirmation'):
        service.reconnect(hid)
    assert events == []
    results = []
    service.addListener(results.append)
    result = service.reconnect(hid, confirmed_shared_recovery=True)
    assert result.success and results == [result]
    assert tuple(d.name for d in result.affected_device_ids) == ('A', 'B')


# ---- a configured serial that is not found: the index fallback and its warning
def _id_camera(model, camera_id, index=0):
    cam = _FakeCamera(model)
    cam.camera_id, cam.camera_identifier = index, camera_id
    return cam


def _serial_world(monkeypatch, inventory):
    from imswitch.imcontrol.model.interfaces import hamamatsu
    opened = []

    def open_camera(index):
        opened.append(index)
        row = next(r for r in inventory if r[0] == index)
        return _id_camera(row[1], row[2] or None, index)

    monkeypatch.setattr(hamamatsu, 'enumerateCameraIdentities', lambda: list(inventory))
    monkeypatch.setattr(hamamatsu, 'HamamatsuCameraMR', open_camera)
    return opened


def _serial_manager(serial, *, index=1, model=None, name='Orca'):
    info = _info(camera_id=index)
    info.managerProperties['serial'] = serial
    if model:
        info.managerProperties['cameraModel'] = model
    return HamamatsuManager(info, name)


_INVENTORY = [(0, 'Model-A', 'S/N: 001'), (1, 'Model-B', 'S/N: 002')]


def _warnings(caplog):
    import logging
    # The logger prefixes "[HamamatsuManager -> <name>] "; the text is what follows.
    return [r.getMessage().split('] ', 1)[-1] for r in caplog.records
            if r.levelno == logging.WARNING and 'serial' in r.getMessage()]


@pytest.fixture
def imswitch_log(caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    yield caplog


def test_startup_falls_back_to_the_index_and_warns_in_plain_words(monkeypatch, imswitch_log):
    opened = _serial_world(monkeypatch, _INVENTORY)
    manager = _serial_manager('009', index=1, model='Model-B')
    try:
        assert opened == [1]                      # #107's fallback is back
        assert manager.runtimeMode is DeviceRuntimeMode.REAL
        warnings = _warnings(imswitch_log)
        assert len(warnings) == 1
        text = warnings[0]
        for part in ("'Orca'", "serial '009'", "model 'Model-B'", 'was not found',
                     'DCAM list index 1', 'model Model-B', 'serial S/N: 002',
                     "recorded under the name 'Orca'", 'serial',
                     'hamamatsu_cam_order.py', 'power and cable'):
            assert part in text, part
        assert manager.connectionStatusWarning == text
    finally:
        manager.close()


def test_the_warning_is_part_of_the_status_and_the_detector_stays_usable(monkeypatch):
    from types import SimpleNamespace
    from imswitch.imcontrol.model.devices import (
        DeviceSupervisor, device_usable, formatStartupReport, startupIssues,
        startupNoticeText,
    )
    from imswitch.imcontrol.model.managers.MultiManager import MultiManager
    _serial_world(monkeypatch, _INVENTORY)
    manager = _serial_manager('009')

    class _Multi(MultiManager):
        def __init__(self):
            super().__init__({}, 'detectors')

    multi = _Multi()
    multi._subManagers['Orca'] = manager
    try:
        assert device_usable(manager)
        assert manager.connectionState is DeviceConnectionState.CONNECTED
        assert manager.runtimeMode is DeviceRuntimeMode.REAL
        statuses = DeviceSupervisor(SimpleNamespace(detectorsManager=multi)).getHardwareStatuses()
        assert [s.warning for s in statuses] == [manager.connectionStatusWarning]
        issues = startupIssues(statuses)
        assert [(i.name, i.state) for i in issues] == [('Orca', 'warning')]
        line = formatStartupReport(issues)
        assert 'Orca (detector): warning' in line and "serial '009'" in line
        notice = startupNoticeText(issues)
        assert '1 running with a WARNING (Orca)' in notice
        assert 'MOCK' not in notice and 'not connected' not in notice
        from imswitch.imcontrol.view.widgets.HardwareStatusWidget import _health, _StatusRow
        assert _health(_StatusRow.forHardware(statuses[0])) == 'warning'
    finally:
        manager.close()


def test_no_warning_when_the_serial_is_found(monkeypatch, imswitch_log):
    _serial_world(monkeypatch, _INVENTORY)
    manager = _serial_manager('S/N: 002', index=0)
    try:
        assert manager.currentCameraIdentity.index == 1
        assert _warnings(imswitch_log) == []
        assert manager.connectionStatusWarning is None
        assert manager.recordingAttributes == {
            'Camera list index': 1, 'Camera serial': 'S/N: 002',
            'Configured serial': 'S/N: 002', 'Serial mismatch': False}
    finally:
        manager.close()


def test_driver_without_camera_ids_says_the_serial_could_not_be_checked(monkeypatch, imswitch_log):
    _serial_world(monkeypatch, [(0, 'Model-A', ''), (1, 'Model-B', '')])
    manager = _serial_manager('009')
    try:
        text, = _warnings(imswitch_log)
        assert 'reports no camera IDs, so the serial could not be checked' in text
        assert 'serial not reported by the driver' in text
        assert 'was not found' not in text
        assert manager.connectionStatusWarning == text
        assert manager.recordingAttributes['Camera serial'] == ''
        assert manager.recordingAttributes['Serial mismatch'] is True
    finally:
        manager.close()


def test_recording_metadata_names_the_camera_that_was_opened(monkeypatch):
    _serial_world(monkeypatch, _INVENTORY)
    manager = _serial_manager('009', index=1)
    try:
        assert manager.recordingAttributes == {
            'Camera list index': 1, 'Camera serial': 'S/N: 002',
            'Configured serial': '009', 'Serial mismatch': True}
    finally:
        manager.close()
    # Without a configured serial the opened camera is still recorded.
    info = _info(camera_id=0)
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert manager.recordingAttributes == {
            'Camera list index': 0, 'Camera serial': 'S/N: 001'}
    finally:
        manager.close()
    mock = HamamatsuManager(_info(camera_id='mock'), 'Orca')
    try:
        assert mock.recordingAttributes == {'Camera serial': 'mock'}
    finally:
        mock.close()


def test_every_reconnect_that_falls_back_warns_again_and_a_match_clears_it(monkeypatch, imswitch_log):
    inventory = list(_INVENTORY)
    opened = _serial_world(monkeypatch, inventory)
    manager = _serial_manager('S/N: 001', index=1)
    manager._bindDetectorLifecycleHost(_LifecycleHost(), 'Orca')
    try:
        assert _warnings(imswitch_log) == [] and manager.connectionStatusWarning is None
        inventory[:] = [(0, 'Model-B', 'S/N: 002'), (1, 'Model-C', 'S/N: 003')]   # 001 is gone
        result = manager.getDeviceLifecycle().reconnect()
        assert result.success and opened[-1] == 1
        text, = _warnings(imswitch_log)
        assert "serial 'S/N: 001'" in text and 'DCAM list index 1' in text and 'serial S/N: 003' in text
        assert manager.connectionStatusWarning == text
        assert manager.recordingAttributes['Serial mismatch'] is True
        inventory[:] = list(_INVENTORY)                                           # plugged in again
        assert manager.getDeviceLifecycle().reconnect().success
        assert manager.connectionStatusWarning is None
        assert manager.recordingAttributes['Serial mismatch'] is False
        assert len(_warnings(imswitch_log)) == 1
    finally:
        manager.close()


def test_shared_reconnect_falls_back_to_the_index_and_warns(monkeypatch, imswitch_log):
    managers, host, inventory, events = _shared_setup(monkeypatch)
    managers['A']._cameraSerialSelector = '009'      # not connected; A sits at index 0
    managers['B']._cameraSerialSelector = 'S/N: 002'
    result = managers['B'].getDeviceLifecycle().reconnect(confirmed_shared_recovery=True)
    assert result.success
    text, = _warnings(imswitch_log)
    assert "'A'" in text and "serial '009'" in text and 'DCAM list index 0' in text
    assert 'serial S/N: 001' in text
    assert managers['A'].connectionStatusWarning == text
    assert managers['A'].isUsable and managers['A'].runtimeMode is DeviceRuntimeMode.REAL
    assert managers['B'].connectionStatusWarning is None
    assert managers['A'].recordingAttributes['Serial mismatch'] is True
    assert managers['B'].recordingAttributes['Serial mismatch'] is False


def test_a_model_only_selection_keeps_its_own_fallback_and_wording(monkeypatch, imswitch_log):
    import logging
    opened = _serial_world(monkeypatch, _INVENTORY)
    info = _info(camera_id=1)
    info.managerProperties['cameraModel'] = 'wrong'
    manager = HamamatsuManager(info, 'Orca')
    try:
        assert opened == [1]
        assert manager.connectionStatusWarning is None
        assert 'Camera list index (fallback)' in manager.connectionStatusDetails
        records = [r.getMessage() for r in imswitch_log.records if r.levelno == logging.WARNING]
        assert any('Identity selection failed' in r and 'falling back to configured index' in r
                   for r in records)
        assert not any('recorded under the name' in r for r in records)
        assert 'Serial mismatch' not in manager.recordingAttributes
    finally:
        manager.close()


def test_hamamatsu_simulate_always_chooses_the_mock_sensor_by_the_upgraded_index(monkeypatch):
    """The old index "mock" becomes an explicit full-size mock sensor,
    "mock-512" the one sized by the properties; the index sentinel is gone and
    neither touches the real driver."""
    def _fail(self):
        raise AssertionError('the real camera must not be opened')

    monkeypatch.setattr(HamamatsuManager, '_makeRealCamera', _fail)
    full = HamamatsuManager(_info('mock', width=512, height=512, legacy=True), 'ham')
    sized = HamamatsuManager(_info('mock-512', width=512, height=512, legacy=True), 'ham')
    assert tuple(full.fullShape) == (2048, 2048)
    assert tuple(sized.fullShape) == (512, 512)
    for manager in (full, sized):
        assert manager._cameraId == ''
        assert manager.runtimeMode.name == 'MOCK'
        assert manager._configuredForMock

    explicit = _info(0, width=640, height=480, simulate='always')
    assert tuple(HamamatsuManager(explicit, 'ham').fullShape) == (640, 480)


def test_hamamatsu_simulate_off_does_not_become_a_mock(monkeypatch):
    import pytest
    from imswitch.imcontrol.model.devices import DeviceNotConnectedError

    def _fail(self):
        raise RuntimeError('no camera')

    monkeypatch.setattr(HamamatsuManager, '_makeRealCamera', _fail)
    info = _info(0, simulate='off')
    with pytest.raises(DeviceNotConnectedError, match='Hamamatsu camera 0 could not be started'):
        HamamatsuManager(info, 'ham')


def _old_mock_sensor_shape(index, cameraSettings):
    """The mock sensor of a format 1 ``index: "mock..."`` as the code before
    the sentinel was removed chose it: exactly "mock" (any case) the default
    2048 x 2048, any other "mock..." value the size of ``cameraSettings``."""
    if str(index).lower() == 'mock':
        return (2048, 2048)
    return HamamatsuManager._configuredMockSensorShape(cameraSettings)


@pytest.mark.parametrize('index', ['mock', 'MOCK', 'Mock', 'mock-512', 'mock_small', 'MOCK-1', 'mocked'])
@pytest.mark.parametrize('settings', [{}, {'subarray_hsize': 640, 'subarray_vsize': 480},
                                      {'image_width': 300, 'image_height': 200}])
def test_hamamatsu_mock_index_values_upgrade_to_the_same_mock(monkeypatch, index, settings):
    monkeypatch.setattr(HamamatsuManager, '_makeRealCamera',
                        lambda self: (_ for _ in ()).throw(AssertionError('real camera')))
    info = DetectorInfo(analogChannel=None, digitalLine=None, managerName='HamamatsuManager',
                        managerProperties={'cameraListIndex': index, 'hamamatsu': dict(settings)},
                        forAcquisition=True, forFocusLock=False)
    assert info.simulate == 'always' and 'index' not in info.managerProperties
    manager = HamamatsuManager(info, 'ham')
    assert tuple(manager.fullShape) == _old_mock_sensor_shape(index, settings)
    # the upgrade is stable: a second pass changes nothing
    again, changes = upgradeDeviceEntry(
        {'managerName': 'HamamatsuManager', 'simulate': 'always',
         'managerProperties': dict(info.managerProperties)}, 'detectors')
    assert again['managerProperties'] == info.managerProperties and not changes


def test_hamamatsu_mock_index_is_kept_when_the_device_is_not_simulated_always():
    entry, _ = upgradeDeviceEntry(
        {'managerName': 'HamamatsuManager', 'simulate': 'off',
         'managerProperties': {'cameraListIndex': 'mock', 'hamamatsu': {}}}, 'detectors')
    assert entry['managerProperties']['index'] == 'mock'


def test_hamamatsu_explicit_mock_sensor_size_beats_the_camera_settings(monkeypatch):
    info = _info(0, width=640, height=480, simulate='always')
    props = dict(info.managerProperties, mockSensorSizePx=[1024, 768])
    info = DetectorInfo(analogChannel=None, digitalLine=None, managerName='HamamatsuManager',
                        managerProperties=props, forAcquisition=True, forFocusLock=False,
                        simulate='always')
    assert tuple(HamamatsuManager(info, 'ham').fullShape) == (1024, 768)


def test_shipped_hamamatsu_mock_setups_keep_their_mock_sensor_shape(monkeypatch):
    """Every shipped setup whose Hamamatsu camera always simulates: the file
    was converted from ``index: "mock..."`` (format 1), and the sensor is the
    one the old sentinel gave -- ``mockSensorSizePx`` where the old value was
    exactly "mock" (2048 x 2048), else sized from ``cameraSettings``."""
    import json
    from pathlib import Path
    monkeypatch.setattr(HamamatsuManager, '_makeRealCamera',
                        lambda self: (_ for _ in ()).throw(AssertionError('real camera')))
    root = Path(__file__).resolve().parents[3] / '_data' / 'user_defaults' / 'imcontrol_setups'
    checked = 0
    for path in sorted(root.rglob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        for name, entry in (data.get('detectors') or {}).items():
            if entry.get('managerName') != 'HamamatsuManager' or entry.get('simulate') != 'always':
                continue
            props = entry.get('managerProperties') or {}
            assert 'index' not in props and 'cameraListIndex' not in props, path.name
            expected = (tuple(props['mockSensorSizePx']) if 'mockSensorSizePx' in props
                        else HamamatsuManager._configuredMockSensorShape(props.get('cameraSettings', {})))
            info = DetectorInfo(**{k: v for k, v in entry.items()})
            manager = HamamatsuManager(info, name)
            try:
                assert tuple(manager.fullShape) == expected, path.name
            finally:
                manager.close()
            checked += 1
    assert checked >= 5
