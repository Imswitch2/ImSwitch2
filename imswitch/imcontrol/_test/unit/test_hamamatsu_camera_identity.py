"""The passive identity can be used without consulting a camera or DCAM."""
import pytest

from imswitch.imcontrol.model.devices.camera_identity import CameraIdentity


@pytest.mark.parametrize('camera_id,serial', [
    ('S/N: 001234', '001234'), ('s/n: ABC-123', 'ABC-123'),
    (b'S/N: 00042', '00042'), ('USB: port 2', None),
    ('001234', None), ('S/N: ', None), (None, None),
])
def test_dcam_identity_preserves_raw_id_but_imports_only_confirmed_serial(camera_id, serial):
    identity = CameraIdentity.from_dcam(1, b'C13440-20CU', camera_id)
    assert identity.index == 1
    assert identity.model == 'C13440-20CU'
    assert identity.serial_number == serial
    expected = {'cameraModel': 'C13440-20CU'}
    if serial is not None:
        expected['cameraSerialNumber'] = serial
    assert identity.config_updates('', '') == expected


def test_matching_values_do_not_need_import_and_missing_values_are_not_erased():
    identity = CameraIdentity.from_dcam(0, 'Model A', 'S/N: 00123')
    assert identity.config_updates(' model a ', 's/n: 00123') == {}
    assert identity.config_updates('Model A', '123') == {'cameraSerialNumber': '00123'}
    assert identity.config_updates('Model A', 123) == {'cameraSerialNumber': '00123'}
    assert CameraIdentity.from_dcam(0, None, 'USB: 1').config_updates('A', '123') == {}
