"""SetupInfo must preserve legacy inputs and canonical SLM definitions."""
from imswitch.imcontrol.model.SetupInfo import SetupInfo


def test_legacy_slm_fields_are_readable_without_slmcore():
    device = {
        'managerName': 'HamamatsuSLMdviManager',
        'monitorIdx': 2,
        'serial_number': 'S123', 'width': 64, 'height': 48,
        'pixelSize': 12.5, 'wavelength': 488, 'nSections': 2,
        'widgetOptions': {'patterns': ['linear_phase']},
        'managerProperties': {'startConfig': 'original.h5'},
    }
    setup = SetupInfo.from_dict({'slms': {'pupil': device}}, infer_missing=True)
    info = setup.slms['pupil']
    assert not info.definition
    assert info.serial_number == 'S123'
    assert info.pixelSize == 12.5
    assert info.managerProperties['startConfig'] == 'original.h5'
    saved = setup.to_dict()['slms']['pupil']
    for key, value in device.items():
        assert saved[key] == value


def test_canonical_definition_and_startup_preferences_round_trip():
    definition = {
        'identity': {'serial_number': 'S123', 'display_name': 'Pupil'},
        'geometry': {'width': 64, 'height': 48, 'pixel_size_um': 12.5},
        'sections': {'layout': {'n_sections': 2, 'axis': 'x', 'mode': 'even'}},
    }
    preferences = {'startup_config': 'original.h5', 'confirm_unsaved_config_changes': True}
    device = {'managerName': 'HamamatsuSLMdviManager', 'monitorIdx': 2,
              'definition': definition, 'startup_preferences': preferences,
              'managerProperties': {'mockermode': True}}
    setup = SetupInfo.from_dict({'slms': {'pupil': device}}, infer_missing=True)
    info = setup.slms['pupil']
    assert info.definition == definition
    assert info.startup_preferences == preferences
    assert info.width is None and info.serial_number is None
    saved = setup.to_dict()['slms']['pupil']
    for key, value in device.items():
        if key != 'managerProperties':
            assert saved[key] == value
    # The format 1 ``mockermode`` is now the device's ``simulate`` setting.
    assert saved['managerProperties'] == {}
    assert saved['simulate'] == 'always'
