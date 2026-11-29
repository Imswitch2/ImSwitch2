import ctypes

import pytest

from imswitch.imcontrol.model.interfaces import hamamatsu


class _FakeDcam:
    def __init__(self):
        self.openCalls = 0
        self.closeCalls = 0
        self.initCalls = 0
        self.uninitCalls = 0
        self.discoveredCameras = 1

    def dcam_init(self, _instance, count_ptr, _reserved):
        self.initCalls += 1
        count_ptr._obj.value = self.discoveredCameras
        return hamamatsu.DCAMERR_NOERROR

    def dcam_uninit(self, _instance, _reserved):
        self.uninitCalls += 1
        return hamamatsu.DCAMERR_NOERROR

    def dcam_open(self, handle_ptr, camera_id, _reserved):
        self.openCalls += 1
        handle_ptr._obj.value = 123
        return hamamatsu.DCAMERR_NOERROR

    def dcam_close(self, _handle):
        self.closeCalls += 1
        return hamamatsu.DCAMERR_NOERROR


def test_partial_hamamatsu_construction_closes_open_handle(monkeypatch):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    monkeypatch.setattr(hamamatsu, 'initDcam', lambda: None)
    monkeypatch.setattr(
        hamamatsu.HamamatsuCamera, 'getModelInfo', lambda self, camera_id: b'fake'
    )
    monkeypatch.setattr(
        hamamatsu.HamamatsuCamera, 'checkStatus', lambda self, value, name: value
    )
    monkeypatch.setattr(
        hamamatsu.HamamatsuCamera,
        'getCameraProperties',
        lambda self: (_ for _ in ()).throw(RuntimeError('property discovery failed')),
    )

    with pytest.raises(RuntimeError, match='property discovery failed'):
        hamamatsu.HamamatsuCamera(0)

    assert fake.openCalls == 1
    assert fake.closeCalls == 1


def test_hamamatsu_shutdown_is_idempotent(monkeypatch):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    camera = object.__new__(hamamatsu.HamamatsuCamera)
    camera.camera_handle = ctypes.c_void_p(123)
    camera.checkStatus = lambda value, name: value

    camera.shutdown()
    camera.shutdown()

    assert fake.closeCalls == 1
    assert not camera.camera_handle.value


def test_hamamatsu_shutdown_keeps_handle_when_close_fails(monkeypatch):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    camera = object.__new__(hamamatsu.HamamatsuCamera)
    camera.camera_handle = ctypes.c_void_p(123)

    def check_status(value, name):
        raise hamamatsu.DCAMException('No camera connection')

    camera.checkStatus = check_status

    with pytest.raises(hamamatsu.DCAMException, match='No camera connection'):
        camera.shutdown()

    assert fake.closeCalls == 1
    assert camera.camera_handle.value == 123


def test_reset_dcam_session_single_camera_reenumerates(monkeypatch):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    monkeypatch.setattr(hamamatsu, 'n_cameras', 1)

    discovered = hamamatsu.resetDcamSessionSingleCamera()

    assert discovered == 1
    assert fake.uninitCalls == 1
    assert fake.initCalls == 1
    assert hamamatsu.n_cameras == 1


def test_reset_dcam_session_single_camera_retries_init_after_failed_session(monkeypatch):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    monkeypatch.setattr(hamamatsu, 'n_cameras', -1)

    discovered = hamamatsu.resetDcamSessionSingleCamera()

    assert discovered == 1
    assert fake.uninitCalls == 0
    assert fake.initCalls == 1
    assert hamamatsu.n_cameras == 1



class _IdentityDcam(_FakeDcam):
    def __init__(self, cameras):
        super().__init__()
        self.cameras = cameras
        self.discoveredCameras = len(cameras)
        self.queries = []

    def dcam_getmodelinfo(self, index, field, buf, length):
        self.queries.append((index.value, field.value))
        value = self.cameras[index.value].get(field.value)
        if value is None:
            return hamamatsu.DCAMERR_ERROR
        buf.value = value.encode()
        return hamamatsu.DCAMERR_NOERROR


def test_enumerate_identities_without_opening_or_resetting(monkeypatch):
    fake = _IdentityDcam([
        {hamamatsu.DCAM_IDSTR_MODEL: 'Model-A', hamamatsu.DCAM_IDSTR_CAMERAID: 'S/N: 00123'},
        {hamamatsu.DCAM_IDSTR_MODEL: 'Model-B'},
    ])
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    monkeypatch.setattr(hamamatsu, 'n_cameras', -1)
    expected = [(0, 'Model-A', 'S/N: 00123'), (1, 'Model-B', None)]
    assert hamamatsu.enumerateCameraIdentities() == expected
    assert hamamatsu.enumerateCameraIdentities() == expected
    assert fake.initCalls == 1
    assert fake.openCalls == fake.closeCalls == fake.uninitCalls == 0
    assert len(fake.queries) == 8


@pytest.mark.parametrize('model, serial, expected', [
    ('Model-A', '', 1),
    ('', '00123', 1),
    (' model-a ', 's/n: 00123', 1),
    ('Model-B', '', 0),
    ('Model-B', '00123', None),
    ('', '123', None),  # leading zeros are significant
    ('', 'wrong', None),
    ('wrong', '', None),
    ('', '', None),
])
def test_resolve_camera_identity(model, serial, expected):
    inventory = [(0, 'Model-B', 'S/N: 456'), (1, 'Model-A', 'S/N: 00123')]
    if expected is None:
        with pytest.raises(ValueError):
            hamamatsu.resolveCameraIndex(inventory, model=model, serial=serial)
    else:
        assert hamamatsu.resolveCameraIndex(inventory, model=model, serial=serial) == expected


def test_resolve_camera_identity_refuses_ambiguous_model_or_id():
    inventory = [(0, 'Same', 'S/N: 001'), (1, 'Same', 'S/N: 002')]
    with pytest.raises(ValueError, match='2 matching cameras'):
        hamamatsu.resolveCameraIndex(inventory, model='Same')
    assert hamamatsu.resolveCameraIndex(inventory, model='Same', serial='002') == 1
    with pytest.raises(ValueError, match='2 matching cameras'):
        hamamatsu.resolveCameraIndex([(0, 'A', '001'), (1, 'B', '001')], serial='001')
    with pytest.raises(ValueError, match='0 matching cameras'):
        hamamatsu.resolveCameraIndex([(0, 'A', None)], serial='001')


@pytest.mark.parametrize('identifier', ['S/N: 00123', None, RuntimeError('unsupported')])
def test_camera_identifier_is_cached_and_optional(monkeypatch, identifier):
    fake = _FakeDcam()
    monkeypatch.setattr(hamamatsu, 'dcam', fake)
    monkeypatch.setattr(hamamatsu, 'initDcam', lambda: None)
    monkeypatch.setattr(hamamatsu.HamamatsuCamera, 'getModelInfo', lambda self, index: b'fake')
    monkeypatch.setattr(hamamatsu.HamamatsuCamera, 'getCameraProperties', lambda self: {})
    monkeypatch.setattr(hamamatsu.HamamatsuCamera, 'getPropertyValue', lambda self, name: (2048, 'REAL'))
    calls = []

    def read(index, field):
        calls.append((index, field))
        if isinstance(identifier, Exception):
            raise identifier
        return identifier

    monkeypatch.setattr(hamamatsu, '_readCameraIdentityString', read)
    camera = hamamatsu.HamamatsuCamera(0)
    try:
        assert camera.camera_identifier == (None if isinstance(identifier, Exception) else identifier)
        assert fake.openCalls == 1
        assert calls == [(0, hamamatsu.DCAM_IDSTR_CAMERAID)]
    finally:
        camera.shutdown()


def test_shared_reset_refuses_unretired_partial_constructor_handle(monkeypatch):
    camera = object.__new__(hamamatsu.HamamatsuCamera)
    camera.camera_handle = ctypes.c_void_p(123)
    def fail():
        raise RuntimeError('unexpected close failure')
    camera.shutdown = fail
    monkeypatch.setattr(hamamatsu, '_partial_camera_backends', [])
    hamamatsu._retirePartialCamera(camera)
    assert hamamatsu._partial_camera_backends == [camera]
    with pytest.raises(hamamatsu.DCAMException, match='Cannot retire partially opened camera'):
        hamamatsu.prepareSharedDcamReset(lambda exc: False)
    assert hamamatsu._partial_camera_backends == [camera]
    camera.shutdown = lambda: None
    hamamatsu.prepareSharedDcamReset(lambda exc: False)
    assert hamamatsu._partial_camera_backends == []
