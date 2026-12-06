"""Failure reporting and Reconnect of the IC4 TIS manager, with fake cameras.

The IC4 library is not needed: ``IC4Camera`` is replaced in the driver module by
a fake that behaves like the mock but can be told to fail, so the manager's
status, fallback and reconnect logic run exactly as on a rig.
"""

from contextlib import contextmanager

import pytest

import imswitch_device_tis._ic4_driver as driver
from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch.imcontrol.model.devices import (
    DeviceConnectionState, DeviceLifecycleService, DeviceRuntimeMode,
    HardwareDeviceId,
)
from imswitch_device_tis.detectors import TISCameraIC4Manager


class _World:
    """What the 'USB bus' currently offers; one entry per serial."""

    def __init__(self):
        self.available = {}      # serial -> sensor (w, h)
        self.message = 'No IC4 devices found. Check the USB connection.'
        self.opened = []         # every FakeCamera constructed
        self.openCalls = 0


class _FakeCamera(driver.MockIC4Camera):
    world = None

    def __init__(self, serial=None, max_queued_frames=256, pixel_format=None,
                 reset_to_default=True):
        w = self.world
        w.openCalls += 1
        if not w.available:
            raise RuntimeError(w.message)
        if serial is not None and str(serial) not in w.available:
            raise ValueError(f"IC4 camera with serial '{serial}' not found.")
        super().__init__(serial=serial, max_queued_frames=max_queued_frames,
                         pixel_format=pixel_format)
        self._serial = serial or next(iter(w.available))
        self._model = f'Fake IC4 {self._serial}'
        self._sensor_width, self._sensor_height = w.available[self._serial]
        self._roi = (0, 0, self._sensor_width, self._sensor_height)
        self.disposeCalls = 0
        w.opened.append(self)

    def dispose(self):
        self.disposeCalls += 1
        super().dispose()


@pytest.fixture
def world(monkeypatch):
    w = _World()
    cls = type('Fake', (_FakeCamera,), {'world': w})
    monkeypatch.setattr(driver, 'IC4Camera', cls)
    return w


class _Host:
    def __init__(self):
        self.leased = False
        self.stopCalls = []
        self.cleared = []
        self.managers = {}

    @contextmanager
    def detectorLifecycleMaintenance(self, name):
        # What DetectorsManager does: acquisition is stopped before the swap.
        self.managers[name].stopAcquisition()
        self.stopCalls.append(name)
        yield

    def clearFaultAfterHardwareReplacement(self, name):
        self.cleared.append(name)


def _make(name='Cam', serial='SN1', host=None, **props):
    p = {'cameraSerial': serial, 'pixelFormat': 'Mono16',
         'cameraPixelSizeUm': 0.15}
    p.update(props)
    info = DetectorInfo(analogChannel=None, digitalLine=None,
                        managerName='tis.camera-ic4', managerProperties=p,
                        forAcquisition=True)
    mgr = TISCameraIC4Manager(info, name)
    host = host or _Host()
    host.managers[name] = mgr
    mgr._bindDetectorLifecycleHost(host, name)
    return mgr, host


def test_missing_camera_is_reported_with_the_driver_message(world):
    mgr, _ = _make(serial='SN1')

    assert 'Mock' in mgr._camera.model
    assert mgr.runtimeMode is DeviceRuntimeMode.MOCK
    assert mgr.connectionState is DeviceConnectionState.ERROR
    assert mgr.connectionStatusSummary == (
        'IC4 TIS camera initialization failed; mock fallback active')
    assert 'serial SN1' in mgr.connectionStatusDetails
    assert 'No IC4 devices found' in mgr.connectionStatusDetails
    mgr.finalize()


def test_first_available_camera_failure_names_the_request(world):
    mgr, _ = _make(serial=None)
    assert 'first available camera' in mgr.connectionStatusDetails
    mgr.finalize()


def test_missing_sdk_is_a_missing_dependency(world, monkeypatch):
    def boom(**_kw):
        raise ImportError('imagingcontrol4 not found')
    monkeypatch.setattr(driver, 'IC4Camera', boom)
    mgr, _ = _make()
    from imswitch.imcontrol.model.devices import DeviceFailureKind
    assert mgr.connectionFailureKind is DeviceFailureKind.MISSING_DEPENDENCY
    assert 'imagingcontrol4 not found' in mgr.connectionStatusDetails
    mgr.finalize()


def test_real_camera_is_connected(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    assert mgr.runtimeMode is DeviceRuntimeMode.REAL
    assert mgr.connectionState is DeviceConnectionState.CONNECTED
    assert mgr.fullShape == (640, 480)
    mgr.finalize()


def test_configured_mock_is_mock_without_error(world):
    mgr, _ = _make(serial='MOCK_X')
    assert mgr.runtimeMode is DeviceRuntimeMode.MOCK
    assert mgr.connectionState is not DeviceConnectionState.ERROR
    assert mgr.connectionStatusSummary == 'Mock camera configured'
    assert world.openCalls == 0
    mgr.finalize()


def test_lifecycle_advertises_reconnect(world):
    mgr, _ = _make()
    lifecycle = mgr.getDeviceLifecycle()
    assert lifecycle.capabilities.reconnect is True
    assert lifecycle.hardware_id == HardwareDeviceId('detector', 'detector:Cam')
    mgr.finalize()


def test_reconnect_when_camera_is_back(world):
    mgr, host = _make()
    assert mgr.connectionState is DeviceConnectionState.ERROR
    world.available = {'SN1': (640, 480)}
    mgr.setParameter('Exposure', 7000)
    mgr.setParameter('Gain', 3)
    mgr.setParameter('Trigger Mode', 'Hardware')
    mock = mgr._camera

    result = mgr.getDeviceLifecycle().reconnect()

    assert result.success is True
    assert result.summary == (
        'IC4 TIS camera reconnected; acquisition remains stopped')
    assert host.stopCalls == ['Cam'] and host.cleared == ['Cam']
    new = mgr._camera
    assert new is world.opened[-1] and new is not mock
    assert mock.is_streaming is False
    assert new.is_streaming is False
    assert new.get_exposure_us() == 7000 and new.get_gain() == 3
    assert new.is_trigger_enabled() is True
    assert mgr.parameters['Trigger Mode'].value == 'Hardware'
    assert mgr.fullShape == (640, 480) and mgr.shape == (640, 480)
    assert mgr.frameStart == (0, 0)
    assert mgr.model == 'Fake IC4 SN1'
    assert mgr.runtimeMode is DeviceRuntimeMode.REAL
    assert mgr.connectionState is DeviceConnectionState.CONNECTED
    assert mgr.getLatestFrame().shape == (480, 640)
    mgr.finalize()


def test_reconnect_keeps_a_cropped_roi_clamped_to_the_new_sensor(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    mgr.crop(96, 48, 200, 96)
    world.available = {'SN1': (320, 240)}

    assert mgr.getDeviceLifecycle().reconnect().success
    assert mgr.fullShape == (320, 240)
    assert mgr.frameStart == (96, 48) and mgr.shape == (200, 96)
    assert mgr._camera.image_width_pixels == 200
    mgr.finalize()


def test_reconnect_adopts_pixel_format_dtype(world):
    world.available = {'SN1': (64, 48)}
    mgr, _ = _make(pixelFormat='Mono8')
    assert mgr.dtype.itemsize == 1
    assert mgr.getDeviceLifecycle().reconnect().success
    assert mgr.dtype.itemsize == 1
    mgr.finalize()


def test_reconnect_while_still_absent_keeps_error_and_mock(world):
    mgr, host = _make()
    mock = mgr._camera

    result = mgr.getDeviceLifecycle().reconnect()

    assert result.success is False
    assert result.summary == (
        'IC4 TIS hardware reconnect failed; mock fallback active')
    assert 'No IC4 devices found' in result.details
    assert mgr._camera is not mock
    assert 'Mock' in mgr._camera.model
    assert mgr.runtimeMode is DeviceRuntimeMode.MOCK
    assert mgr.connectionState is DeviceConnectionState.ERROR
    assert mgr.getLatestFrame().shape == (2048, 2448)
    mgr.finalize()


def test_reconnect_real_to_mock_fallback_is_an_error(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    world.available = {}
    result = mgr.getDeviceLifecycle().reconnect()
    assert result.success is False
    assert mgr.runtimeMode is DeviceRuntimeMode.MOCK
    assert mgr.connectionState is DeviceConnectionState.ERROR
    mgr.finalize()


def test_reconnect_of_a_configured_mock(world):
    mgr, host = _make(serial='MOCK_X')
    old = mgr._camera
    result = mgr.getDeviceLifecycle().reconnect()
    assert result.success is True
    assert result.summary == (
        'Mock IC4 TIS camera reinitialized; acquisition remains stopped')
    assert mgr._camera is not old
    assert mgr.runtimeMode is DeviceRuntimeMode.MOCK
    assert mgr.connectionState is not DeviceConnectionState.ERROR
    mgr.finalize()


def test_reconnect_stops_acquisition_first(world):
    world.available = {'SN1': (640, 480)}
    mgr, host = _make()
    mgr.startAcquisition()
    old = mgr._camera
    assert old.is_streaming
    assert mgr.getDeviceLifecycle().reconnect().success
    assert old.is_streaming is False and old.disposeCalls == 1
    assert mgr._camera.is_streaming is False


def test_old_backend_is_closed_exactly_once(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    old = mgr._camera
    mgr.getDeviceLifecycle().reconnect()
    mgr.finalize()
    assert old.disposeCalls == 1


def test_replay_failure_falls_back_to_mock_with_error(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()

    def broken(self, *_a, **_k):
        raise RuntimeError('device busy')
    world.available = {'SN1': (640, 480)}
    cls = driver.IC4Camera
    orig = cls.set_gain
    cls.set_gain = broken
    try:
        result = mgr.getDeviceLifecycle().reconnect()
    finally:
        cls.set_gain = orig
    assert result.success is False
    assert 'Mock' in mgr._camera.model
    assert world.opened[-1].disposeCalls == 1
    assert mgr.connectionState is DeviceConnectionState.ERROR
    assert 'device busy' in mgr.connectionStatusDetails
    mgr.finalize()


def test_device_lost_while_running_is_reported_once_without_mock_swap(
        world, caplog):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    mgr.startAcquisition()
    camera = mgr._camera
    camera.simulate_hardware_trigger(1)
    assert mgr.getChunk().shape == (1, 480, 640)

    camera.simulate_device_lost()
    camera.image_width_pixels  # the mock still answers; real SDK would raise
    with caplog.at_level('DEBUG'):
        for _ in range(5):
            assert mgr.getChunk().shape == (0, 480, 640)
            assert mgr.getLatestFrame().shape == (480, 640)

    assert mgr._camera is camera                      # no silent mock swap
    assert mgr.runtimeMode is DeviceRuntimeMode.REAL
    assert mgr.connectionState is DeviceConnectionState.ERROR
    assert mgr.connectionStatusSummary == 'IC4 TIS camera lost'
    assert 'SN1' in mgr.connectionStatusDetails
    lostLogs = [r for r in caplog.records if 'was lost' in r.getMessage()]
    assert len(lostLogs) == 1
    assert not mgr.isUsable

    mgr.stopAcquisition()                              # must not raise
    with pytest.raises(RuntimeError, match='Reconnect'):
        mgr.startAcquisition()

    result = mgr.getDeviceLifecycle().reconnect()
    assert result.success is True
    assert mgr._camera is not camera and not mgr._camera.device_lost
    assert mgr.connectionState is DeviceConnectionState.CONNECTED
    assert mgr.isUsable
    # a second loss is reported again
    mgr._camera.simulate_device_lost()
    mgr.getChunk()
    assert mgr.connectionState is DeviceConnectionState.ERROR
    mgr.finalize()


def test_lost_camera_whose_sdk_raises_does_not_crash_the_frame_path(world):
    world.available = {'SN1': (640, 480)}
    mgr, _ = _make()
    camera = mgr._camera
    camera.simulate_device_lost()

    def raising(self):
        raise RuntimeError('device lost')
    type(camera).image_height_pixels = property(raising)
    try:
        assert mgr.getChunk().shape == (0, 480, 640)
        assert mgr.getLatestFrame().shape == (480, 640)
    finally:
        del type(camera).image_height_pixels
    assert mgr.connectionState is DeviceConnectionState.ERROR
    mgr.finalize()


def test_two_cameras_reconnect_independently(world):
    world.available = {'SN1': (640, 480), 'SN2': (320, 240)}
    host = _Host()
    a, _ = _make('A', 'SN1', host)
    b, _ = _make('B', 'SN2', host)
    b.startAcquisition()
    cameraB = b._camera

    assert a.getDeviceLifecycle().reconnect().success

    assert b._camera is cameraB and cameraB.disposeCalls == 0
    assert cameraB.is_streaming
    assert host.stopCalls == ['A']
    a.finalize()
    b.finalize()


def test_hardware_status_service_can_invoke_the_reconnect(world):
    """The real lifecycle service accepts the plugin lifecycle as-is."""
    from types import SimpleNamespace
    from imswitch.imcontrol.model.devices import (
        DeviceDescriptor, DeviceGraph, DeviceId, DeviceRole, DeviceSection,
    )
    mgr, _ = _make()
    world.available = {'SN1': (640, 480)}
    lifecycle = mgr.getDeviceLifecycle()
    graph = DeviceGraph((DeviceDescriptor(
        DeviceId('detector', 'Cam'), lifecycle.hardware_id, 'Cam', 'detector',
        DeviceRole.PRIMARY, DeviceSection.DEVICES, 'tis.camera-ic4'),), ())
    supervisor = SimpleNamespace(getDeviceGraph=lambda: graph,
                                 getManager=lambda d: mgr)
    service = DeviceLifecycleService(SimpleNamespace(), supervisor)

    assert service.canReconnect(lifecycle.hardware_id)
    result = service.reconnect(lifecycle.hardware_id)

    assert result.success is True
    assert mgr.connectionState is DeviceConnectionState.CONNECTED
    mgr.finalize()


# -- driver level: opening and device loss against a fake SDK ---------------

class _FakeGrabber:
    instances = []

    def __init__(self, info):
        self.closed = False
        self.is_device_lost = False
        self.handlers = []
        self.device_property_map = self
        _FakeGrabber.instances.append(self)

    def device_close(self):
        self.closed = True

    def event_add_device_lost(self, handler):
        self.handlers.append(handler)

    def event_remove_device_lost(self, handler):
        self.handlers.remove(handler)

    # property map: only what open touches
    def try_set_value(self, *a):
        return True

    def set_value(self, prop, value):
        if prop == 'PIXEL_FORMAT' and value == 'Bogus':
            raise RuntimeError('format not supported')

    def find_enumeration(self, *a):
        raise RuntimeError('no selector')

    def get_value_float(self, *a):
        return 0.0

    def get_value_str(self, *a):
        return 'Mono16'


def _fake_ic4(monkeypatch):
    import sys
    import types
    from types import SimpleNamespace as NS
    _FakeGrabber.instances = []
    devices = [NS(serial='SN1', model_name='Fake')]
    ic4 = types.ModuleType('imagingcontrol4')
    ic4.Library = NS(init=lambda: None)
    ic4.DeviceEnum = NS(devices=lambda: list(devices))
    ic4.Grabber = _FakeGrabber
    ic4.PropId = NS(**{n: n for n in (
        'USER_SET_SELECTOR', 'USER_SET_LOAD', 'EXPOSURE_AUTO', 'GAIN_AUTO',
        'PIXEL_FORMAT', 'TRIGGER_MODE', 'TRIGGER_SELECTOR', 'EXPOSURE_TIME', 'GAIN')})
    monkeypatch.setitem(sys.modules, 'imagingcontrol4', ic4)
    return devices


def test_failed_open_does_not_leave_the_device_held(monkeypatch):
    """A constructor failure after the device was opened used to leak the
    grabber, so every later attempt (Reconnect) hit 'permission denied'."""
    _fake_ic4(monkeypatch)
    with pytest.raises(RuntimeError, match='format not supported'):
        driver.IC4Camera(serial='SN1', pixel_format='Bogus')
    assert len(_FakeGrabber.instances) == 1
    assert _FakeGrabber.instances[0].closed is True


def test_every_open_enumerates_the_devices_afresh(monkeypatch):
    devices = _fake_ic4(monkeypatch)
    with pytest.raises(ValueError, match='not found'):
        driver.IC4Camera(serial='SN2')
    from types import SimpleNamespace as NS
    devices.append(NS(serial='SN2', model_name='Fake2'))   # plugged back in
    camera = driver.IC4Camera(serial='SN2')
    assert camera.serial == 'SN2'
    camera.dispose()


def test_device_lost_event_and_property_set_the_flag(monkeypatch):
    _fake_ic4(monkeypatch)
    camera = driver.IC4Camera(serial='SN1')
    grabber = _FakeGrabber.instances[0]
    assert camera.device_lost is False
    grabber.handlers[0](grabber)
    assert camera.device_lost is True

    other = driver.IC4Camera(serial='SN1')
    _FakeGrabber.instances[1].is_device_lost = True     # no event delivered
    assert other.device_lost is True
    camera.dispose()
    other.dispose()
    assert grabber.closed and grabber.handlers == []
