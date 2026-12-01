from imswitch.imcontrol.model.devices.camera_identity import CameraIdentity
from imswitch.imcontrol.model.managers.detectors._hamamatsu_recovery import resolve_group


def test_configured_identity_beats_index_even_if_index_declared_first():
    selections, errors = resolve_group({'A': ('', '', 0, None), 'B': ('', '002', 1, None)},
                                      [(0, 'm', 'S/N: 002')])
    assert selections['B'][1] == 0
    assert 'A' in errors


def test_conflicting_configured_serials_are_not_assigned_arbitrarily():
    selections, errors = resolve_group({'A': ('', '002', 0, None), 'B': ('', '002', 1, None)},
                                      [(0, 'm', 'S/N: 002'), (1, 'm', 'S/N: 001')])
    assert not selections
    assert set(errors) == {'A', 'B'}


def test_last_serial_prevents_model_only_substitution():
    last = CameraIdentity.from_dcam(0, 'm', 'S/N: 001')
    selections, errors = resolve_group({'A': ('m', '', 0, last), 'B': ('', '002', 1, None)},
                                      [(0, 'm', 'S/N: 002')])
    assert set(selections) == {'B'}
    assert 'Last known serial' in errors['A']


def test_missing_config_identity_uses_last_serial_before_index():
    last = CameraIdentity.from_dcam(0, 'm', 'S/N: 001')
    selections, errors = resolve_group({'A': ('wrong', '', 0, last)},
                                      [(0, 'm', 'S/N: 002'), (1, 'm', 'S/N: 001')])
    assert selections['A'][:2] == ('Last known serial number', 1)
    assert not errors


def test_unlabelled_bus_id_is_not_used_as_last_serial():
    last = CameraIdentity.from_dcam(0, 'm', 'USB: 0001')
    selections, errors = resolve_group({'A': ('', '', 0, last)}, [(0, 'm', 'USB: 0002')])
    assert selections['A'][1] == 0
    assert not errors


def test_a_configured_serial_that_is_missing_gets_neither_the_index_nor_a_remembered_camera():
    last = CameraIdentity.from_dcam(0, 'm', 'S/N: 001')
    selections, errors = resolve_group(
        {'A': ('', '009', 0, None), 'B': ('', '009', 1, last)},
        [(0, 'm', 'S/N: 001'), (1, 'm', 'S/N: 002')])
    assert not selections
    assert all('no index fallback' in errors[name] for name in ('A', 'B'))


def test_a_model_that_is_missing_still_falls_back_to_the_index():
    selections, errors = resolve_group({'A': ('wrong', '', 1, None)},
                                      [(0, 'm', 'S/N: 001'), (1, 'm', 'S/N: 002')])
    assert selections['A'][:2] == ('Camera list index (fallback)', 1)
    assert not errors

