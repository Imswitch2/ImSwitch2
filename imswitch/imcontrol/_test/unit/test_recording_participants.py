"""The participants block: what took part in one recorded file.

A recording carries the whole shared attribute table. The block
(``Participants:json``) states, per file, which of it took part: the file's
detector, the lasers that were on or that the scan fires, every positioner's
start position. See ``imswitch.imcontrol.model.recording_participants``.
"""
import json
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import tifffile
import zarr

from imswitch.imcommon.model import SharedAttributes
from imswitch.imcommon.model.SharedAttributes import JSON_ATTR_PREFIX
from imswitch.imcontrol.model import Options
from imswitch.imcontrol.model.recording_participants import (
    PARTICIPANTS_JSON_KEY, PARTICIPANTS_SCHEMA, PARTICIPANTS_SCHEMA_KEY,
    RecordingContext, decode_participants, filter_recording_attrs,
    keeps_legacy_metadata, laser_power_devices, recording_attrs_for,
    scan_fired_devices, select_participants,
)

SCAN = RecordingContext(detector='APD', rec_mode='ScanOnce', scan_took_part=True)
SNAP = RecordingContext(detector='Camera', rec_mode='Snap', scan_took_part=False)


def _laser(name, enabled, value, scanValue=None, control='direct', follows=None):
    attrs = {f'Laser:{name}:Enabled': enabled, f'Laser:{name}:Value': value,
             f'Laser:{name}:Units': 'mW', f'Laser:{name}:RangeMax': 200}
    if scanValue is not None:
        attrs[f'Laser:{name}:ScanValue'] = scanValue
        if control is not None:
            attrs[f'Laser:{name}:ScanPowerControl'] = control
    if follows is not None:
        attrs[f'Laser:{name}:ScanValueFollowsLive'] = follows
    return attrs


def _attrs(**overrides):
    """A rig with three lasers, two detectors and an X/Y/Z scan whose line
    steps gate 488 and 561 (as the Advanced scan publishes them)."""
    attrs = {
        **_laser('405', False, 0.0, scanValue=0.0),
        **_laser('488', False, 0.0, scanValue=12.0),
        **_laser('561', True, 0.0, scanValue=0.0),
        'Detector:APD:Model': 'APD', 'Detector:APD:Binning': 1,
        'Detector:Camera:Model': 'mock', 'Detector:Camera:Param:exposure': 100,
        'Positioner:X:X:Position': 1.5, 'Positioner:Y:Y:Position': -2.0,
        'Positioner:Z:Z:Position': 7.0, 'Positioner:Stage:A:Position': 3.0,
        'Rec:Mode': 'ScanOnce', 'Rec:Frames': 'null', 'Rec:Time': 'null',
        'ScanStage:target_device': ['X', 'Y', 'Z'],
        'ScanStage:scan_axis_devices': ['X', 'Y'],
        'ScanStage:axis_length': [2.0, 2.0, 1.0],
        'ScanTTL:target_device': ['405', '488', '561'],
        'ScanTTL:linestep_enable': {'405': [False], '488': [True], '561': [False]},
        'ScanTTL:pulse_starts_s': {'405': [[]], '488': [[]], '561': [[]]},
        'setup:name': 'rig.json', 'notes:session': 'beads',
    }
    attrs.update(overrides)
    return attrs


def _lasers(block):
    return {entry['name']: entry for entry in block['lasers']}


# -- lasers ------------------------------------------------------------------

def test_a_laser_that_is_off_and_not_fired_is_absent():
    block = select_participants(_attrs(), SCAN)

    assert '405' not in _lasers(block)


def test_an_enabled_laser_at_zero_power_takes_part():
    entry = _lasers(select_participants(_attrs(), SCAN))['561']

    assert entry == {'name': '561', 'enabled': True, 'fired_by_scan': False,
                     'value': 0.0, 'scan_value': 0.0,
                     'scan_power_control': 'direct', 'units': 'mW'}


def test_a_laser_entry_says_how_the_scan_sets_its_power():
    attrs = _attrs(**_laser('488', False, 4.0, scanValue=12.0, follows=False),
                   **_laser('561', True, 2.0, scanValue=2.0, control='ao',
                            follows=np.True_))

    lasers = _lasers(select_participants(attrs, SCAN))

    # Separate Scan power: the scan runs at scan_value in separated power
    # mode and at value in coupled mode; both are in the entry.
    assert lasers['488']['value'] == 4.0 and lasers['488']['scan_value'] == 12.0
    assert lasers['488']['scan_power_control'] == 'direct'
    assert lasers['488']['scan_value_follows_live'] is False
    assert lasers['561']['scan_power_control'] == 'ao'
    assert lasers['561']['scan_value_follows_live'] is True


def test_a_binary_laser_has_no_scan_power_fields():
    attrs = _attrs(**{'Laser:Shutter:Enabled': True, 'Laser:Shutter:Value': 0})

    entry = _lasers(select_participants(attrs, SCAN))['Shutter']

    assert entry == {'name': 'Shutter', 'enabled': True, 'fired_by_scan': False,
                     'value': 0}


def test_a_laser_fired_only_by_the_scan_takes_part_though_disabled():
    entry = _lasers(select_participants(_attrs(), SCAN))['488']

    assert entry['enabled'] is False and entry['fired_by_scan'] is True
    assert entry['scan_value'] == 12.0


# -- a gated laser that emitted nothing -----------------------------------------

_ALL_GATED = {'ScanTTL:linestep_enable':
              {'405': [True], '488': [True], '561': [True]}}


def _gated(**lasers):
    """Every line gated (the default Advanced scan), with ``lasers``
    replacing the fixture's entries."""
    overrides = dict(_ALL_GATED)
    for attrs in lasers.values():
        overrides.update(attrs)
    return _attrs(**overrides)


def test_a_gated_laser_that_is_off_at_zero_live_and_scan_power_is_left_out_and_named():
    block = select_participants(_gated(), SCAN)

    # 405: off, direct, Value 0, ScanValue 0. 561 has the same powers but is on.
    assert sorted(_lasers(block)) == ['488', '561']
    assert block['scan']['gated_without_power'] == ['405']
    # Its gate line was driven, but "fired" means light: it is not counted.
    assert block['scan']['fired_devices'] == ['488', '561']


def test_a_default_scan_with_every_laser_off_at_zero_lists_no_laser():
    attrs = _gated(a=_laser('488', False, 0.0, scanValue=0),
                   b=_laser('561', False, np.float64(0.0), scanValue=np.int64(0)))

    block = select_participants(attrs, SCAN)

    assert block['lasers'] == []
    assert block['scan']['gated_without_power'] == ['405', '488', '561']


def test_a_gated_laser_that_is_enabled_at_zero_power_stays_listed():
    block = select_participants(_gated(a=_laser('405', True, 0.0, scanValue=0.0)), SCAN)

    assert _lasers(block)['405']['fired_by_scan'] is True
    assert '405' not in block['scan']['gated_without_power']


def test_a_gated_laser_with_a_scan_power_stays_listed_though_its_live_power_is_zero():
    block = select_participants(_gated(a=_laser('405', False, 0.0, scanValue=3.0)), SCAN)

    assert '405' in _lasers(block)


def test_a_gated_laser_with_a_live_power_stays_listed_though_its_scan_power_is_zero():
    # Coupled power mode runs the scan at the Live value.
    block = select_participants(_gated(a=_laser('405', False, 3.0, scanValue=0.0)), SCAN)

    assert '405' in _lasers(block)


def test_a_gated_laser_under_analog_power_control_stays_listed_at_zero():
    block = select_participants(
        _gated(a=_laser('405', False, 0.0, scanValue=0.0, control='ao')), SCAN)

    assert '405' in _lasers(block)
    assert block['scan']['gated_without_power'] == []


def test_a_gated_binary_laser_stays_listed():
    # A binary laser publishes no scan power: gating it is all there is.
    attrs = _gated(a={'Laser:405:Enabled': False, 'Laser:405:Value': 0})
    del attrs['Laser:405:ScanValue'], attrs['Laser:405:ScanPowerControl']

    assert '405' in _lasers(select_participants(attrs, SCAN))


def test_a_gated_laser_whose_scan_power_control_was_never_published_stays_listed():
    """Only the Advanced scan publishes ``ScanPowerControl``. Absent means
    unknown (the power could come from an analog waveform), never ``direct``."""
    for dropped in ('ScanPowerControl', 'ScanValue'):
        attrs = _gated(a=_laser('405', False, 0.0, scanValue=0.0))
        del attrs[f'Laser:405:{dropped}']
        block = select_participants(attrs, SCAN)

        assert '405' in _lasers(block), dropped
        assert '405' not in block['scan']['gated_without_power']
    for unknown in (None, '', 'unknown'):
        attrs = _gated(a=_laser('405', False, 0.0, scanValue=0.0))
        attrs['Laser:405:ScanPowerControl'] = unknown
        assert '405' in _lasers(select_participants(attrs, SCAN)), unknown


def test_a_gated_laser_whose_power_or_state_is_not_known_stays_listed():
    for laser in (_laser('405', False, 'n/a', scanValue=0.0),
                  _laser('405', False, 0.0, scanValue='n/a'),
                  _laser('405', False, False, scanValue=0.0),
                  _laser('405', None, 0.0, scanValue=0.0)):
        block = select_participants(_gated(a=laser), SCAN)

        assert '405' in _lasers(block), laser


def test_a_power_device_at_zero_stays_listed_for_the_gate_it_serves():
    ctx = RecordingContext(detector='APD', rec_mode='ScanOnce', scan_took_part=True,
                           power_devices={'488': '405'})

    block = select_participants(_gated(), ctx)

    assert _lasers(block)['405']['power_for'] == ['488']
    assert block['scan']['gated_without_power'] == []


def test_a_laser_left_out_for_lack_of_power_loses_its_keys_only_with_the_switch_off():
    kept = filter_recording_attrs(_gated(), SCAN)
    thinned = filter_recording_attrs(
        _gated(), RecordingContext(detector='APD', rec_mode='ScanOnce',
                                   scan_took_part=True, keep_legacy=False))

    assert kept['Laser:405:Value'] == 0.0
    assert not [key for key in thinned if key.startswith('Laser:405:')]
    assert decode_participants(thinned)['scan']['gated_without_power'] == ['405']


# -- pulse windows the designer plays all-low -----------------------------------

def _windows(starts, ends, advanced=True, enable=(True,)):
    return _attrs(**{
        'ScanTTL:advanced_mode': advanced,
        'ScanTTL:linestep_enable': {'405': [False], '488': list(enable),
                                    '561': [False]},
        'ScanTTL:pulse_starts_s': {'405': [[]], '488': starts, '561': [[]]},
        'ScanTTL:pulse_ends_s': {'405': [[]], '488': ends, '561': [[]]},
    })


def test_a_device_whose_enabled_line_steps_hold_only_empty_windows_is_not_fired():
    attrs = _windows([[None, None]], [[None, 0.001]])

    assert scan_fired_devices(attrs) == ()
    assert '488' not in _lasers(select_participants(attrs, SCAN))


def test_only_the_enabled_line_steps_decide_whether_a_device_is_fired():
    silent = _windows([[None], [0.0]], [[None], [0.001]], enable=(True, False))
    lit = _windows([[None], [0.0]], [[None], [0.001]], enable=(True, True))

    assert scan_fired_devices(silent) == ()
    assert scan_fired_devices(lit) == ('488',)


def test_empty_windows_do_not_silence_a_device_outside_advanced_mode():
    # Without advanced mode the designer ignores the windows: on for the line.
    assert scan_fired_devices(_windows([[None]], [[None]], advanced=False)) == ('488',)
    attrs = _windows([[None]], [[None]])
    del attrs['ScanTTL:advanced_mode']
    assert scan_fired_devices(attrs) == ('488',)


@pytest.mark.parametrize('starts, ends', [
    ([[]], [[]]),                   # no window: on for the whole line
    ([[None]], [[]]),               # cut to the shorter list: no window
    ([[None, 0.0]], [[None, 0.001]]),   # one real window
    ([[None]], [[None], [None]]),   # not the per-step shape
    ([None], [None]),
])
def test_any_other_window_shape_counts_as_fired(starts, ends):
    assert scan_fired_devices(_windows(starts, ends)) == ('488',)


# -- the power device of a gate ------------------------------------------------

_SETUP_WITH_AOTF = SimpleNamespace(lasers={
    '488': SimpleNamespace(powerDevice='AOTF488'),
    'AOTF488': SimpleNamespace(powerDevice=None),
    '561': SimpleNamespace(powerDevice='NotALaser'),
    '405': SimpleNamespace(),
})


def _gatedAttrs():
    """488 is a bare gate line; the AOTF channel holds its power."""
    return _attrs(**_laser('AOTF488', False, 3.5, scanValue=3.5))


def test_the_power_device_of_a_gated_laser_takes_part():
    ctx = RecordingContext(detector='APD', rec_mode='ScanOnce', scan_took_part=True,
                           power_devices={'488': 'AOTF488'})

    block = select_participants(_gatedAttrs(), ctx)
    lasers = _lasers(block)

    assert lasers['AOTF488']['power_for'] == ['488']
    assert lasers['AOTF488']['enabled'] is False
    assert lasers['AOTF488']['fired_by_scan'] is False     # it has no TTL line
    assert lasers['AOTF488']['value'] == 3.5
    assert lasers['488']['power_device'] == 'AOTF488'
    # The scan's line list stays what the scan publishes.
    assert block['scan']['fired_devices'] == ['488']


def test_a_power_device_whose_gate_the_scan_does_not_fire_is_absent():
    ctx = RecordingContext(detector='APD', rec_mode='ScanOnce', scan_took_part=True,
                           power_devices={'405': 'AOTF488'})

    assert 'AOTF488' not in _lasers(select_participants(_gatedAttrs(), ctx))


def test_a_power_device_does_not_take_part_in_a_snap_unless_it_is_on():
    ctx = RecordingContext(detector='Camera', rec_mode='Snap', scan_took_part=False,
                           power_devices={'488': 'AOTF488'})

    assert sorted(_lasers(select_participants(_gatedAttrs(), ctx))) == ['561']


def test_the_power_devices_of_a_setup_are_the_declared_ones_that_are_lasers():
    assert laser_power_devices(_SETUP_WITH_AOTF) == {'488': 'AOTF488'}
    assert laser_power_devices(None) == {}
    assert laser_power_devices(SimpleNamespace(lasers=None)) == {}


def test_the_recording_controller_resolves_power_devices_from_the_setup(tmp_path):
    from imswitch.imcontrol.controller.controllers.RecordingController import (
        RecordingController,
    )
    from imswitch.imcontrol.model import SaveFormat
    controller = _recordingController(tmp_path, SaveFormat.HDF5)
    controller._commChannel.sharedAttrs[('Laser', 'AOTF488', 'Enabled')] = False
    controller._commChannel.sharedAttrs[('Laser', 'AOTF488', 'Value')] = 3.5
    controller._setupInfo = _SETUP_WITH_AOTF

    attrs = RecordingController._recordingAttrsFor(controller, ['APD'])

    lasers = _lasers(decode_participants(attrs['APD']))
    assert lasers['AOTF488']['power_for'] == ['488']
    assert lasers['488']['power_device'] == 'AOTF488'


def test_a_laser_enabled_for_a_line_step_but_not_named_by_the_scan_is_not_fired():
    # Only ``target_device`` is armed; enables of other devices are leftovers.
    attrs = _attrs(**{'ScanTTL:target_device': ['488']})
    attrs['ScanTTL:linestep_enable'] = {'405': [True], '488': [True]}

    assert scan_fired_devices(attrs) == ('488',)
    assert '405' not in _lasers(select_participants(attrs, SCAN))


def test_a_line_step_with_no_pulse_window_still_fires_its_device():
    # The TTL designer plays an enabled line step without a window as "on
    # for the whole line", so empty pulse_starts_s is not "not fired".
    assert scan_fired_devices(_attrs()) == ('488',)


def test_the_scan_settings_of_the_panel_do_not_make_a_laser_take_part_in_a_snap():
    block = select_participants(_attrs(), SNAP)

    assert sorted(_lasers(block)) == ['561']
    assert _lasers(block)['561']['fired_by_scan'] is False


def test_a_base_scan_fires_the_devices_that_have_a_pulse_time():
    attrs = _attrs(**{'ScanTTL:target_device': ['488', '561'],
                      'ScanTTL:TTL_start': [[0.0, 0.002], [None]],
                      'ScanTTL:TTL_end': [[0.001, 0.003], [None]]})
    del attrs['ScanTTL:linestep_enable'], attrs['ScanTTL:pulse_starts_s']

    assert scan_fired_devices(attrs) == ('488',)


def test_an_unknown_pulse_scheme_is_recorded_as_unknown():
    attrs = {key: value for key, value in _attrs().items()
             if not key.startswith('ScanTTL:')}
    attrs['MS-RESOLFT_Scan:timeOn405'] = 1.0

    assert scan_fired_devices(attrs) is None
    block = select_participants(attrs, SCAN)
    # Unknown is not "absent": every laser stays, marked null.
    assert sorted(_lasers(block)) == ['405', '488', '561']
    assert {entry['fired_by_scan'] for entry in block['lasers']} == {None}
    assert block['scan'] == {'took_part': True, 'fired_devices': None,
                             'gated_without_power': [],
                             'scanned_positioners': ['X', 'Y']}


def test_json_prefixed_and_array_valued_attrs_are_understood():
    stored = _attrs(**{
        'ScanTTL:target_device': np.array(['405', '488', '561'], dtype=object),
        'ScanTTL:linestep_enable': JSON_ATTR_PREFIX + json.dumps(
            {'405': [False], '488': [True], '561': [False]}),
        'ScanStage:scan_axis_devices': np.array(['X', 'Y'], dtype=object),
        'Laser:561:Enabled': np.True_, 'Laser:488:Enabled': np.False_,
        'Laser:405:Enabled': np.False_,
        'Laser:488:ScanValue': np.float64(12.0), 'Laser:405:ScanValue': np.int64(0),
        'Positioner:X:X:Position': np.int64(4),
    })

    block = select_participants(stored, SCAN)

    assert scan_fired_devices(stored) == ('488',)
    assert sorted(_lasers(block)) == ['488', '561']
    assert block['positioners'][0] == {
        'name': 'X', 'axis': 'X', 'position': 4, 'scanned': True}
    json.dumps(block)       # nothing numpy is left in it


# -- detector, positioners, scan, state ---------------------------------------

def test_a_snap_of_a_camera_carries_no_scan_block():
    block = select_participants(_attrs(), SNAP)

    assert block['scan'] == {'took_part': False}
    assert block['detector'] == 'Camera' and block['rec_mode'] == 'Snap'
    assert {entry['scanned'] for entry in block['positioners']} == {False}


def test_every_positioner_keeps_its_start_position():
    block = select_participants(
        _attrs(), RecordingContext(detector='APD', scan_took_part=True,
                                   positioner_units={'Stage': 'mm'}))

    assert block['positioners'] == [
        {'name': 'X', 'axis': 'X', 'position': 1.5, 'scanned': True},
        {'name': 'Y', 'axis': 'Y', 'position': -2.0, 'scanned': True},
        {'name': 'Z', 'axis': 'Z', 'position': 7.0, 'scanned': False},
        {'name': 'Stage', 'axis': 'A', 'position': 3.0, 'scanned': False,
         'unit': 'mm'},
    ]


def test_slm_focus_lock_and_setup_mode_keys_are_listed_under_state():
    attrs = _attrs(**{'SLM:slm:Pattern': 'donut', 'FocusLock:Locked': True,
                      'SetupMode:Active': 'STED', 'FlipMirror:fm1:State': 1})

    block = select_participants(attrs, SNAP)

    assert block['state'] == {'SLM:slm:Pattern': 'donut', 'FocusLock:Locked': True,
                              'SetupMode:Active': 'STED'}
    assert filter_recording_attrs(attrs, SNAP)['FlipMirror:fm1:State'] == 1


# -- the attributes a file is written with -------------------------------------

def test_legacy_keys_stay_when_the_switch_is_on():
    attrs = _attrs()

    out = filter_recording_attrs(attrs, SCAN)

    assert {key: out[key] for key in attrs} == attrs
    assert set(out) - set(attrs) == {PARTICIPANTS_JSON_KEY, PARTICIPANTS_SCHEMA_KEY}
    assert out[PARTICIPANTS_SCHEMA_KEY] == PARTICIPANTS_SCHEMA
    assert decode_participants(out) == select_participants(attrs, SCAN)


def test_only_the_files_detector_is_kept_when_legacy_keys_are_off():
    out = filter_recording_attrs(
        _attrs(), RecordingContext(detector='APD', rec_mode='ScanOnce',
                                   scan_took_part=True, keep_legacy=False))

    assert [key for key in out if key.startswith('Detector:')] == [
        'Detector:APD:Model', 'Detector:APD:Binning']
    assert {key.split(':')[1] for key in out if key.startswith('Laser:')} == {'488', '561'}
    assert [key for key in out if key.startswith('Rec:')] == ['Rec:Mode']
    assert out['setup:name'] == 'rig.json' and out['notes:session'] == 'beads'
    assert out['Positioner:Z:Z:Position'] == 7.0


def test_device_lists_in_scanttl_are_never_thinned():
    attrs = _attrs(**{'SLM:slm:Pattern': 'donut', 'MS-RESOLFT_Scan:timeOn405': 1.0})

    out = filter_recording_attrs(
        attrs, RecordingContext(detector='APD', scan_took_part=True,
                                keep_legacy=False))

    for key, value in attrs.items():
        if key.startswith(('ScanTTL:', 'ScanStage:', 'MS-RESOLFT_Scan:', 'SLM:')):
            assert out[key] == value
    assert out['ScanTTL:target_device'] == ['405', '488', '561']


def test_a_block_that_cannot_be_built_costs_the_file_its_block_not_its_attributes(monkeypatch):
    from imswitch.imcontrol.model import recording_participants

    def broken(*_args):
        raise RuntimeError('boom')
    monkeypatch.setattr(recording_participants, 'select_participants', broken)

    assert filter_recording_attrs({'Laser:488:Value': 1.0}, SCAN) == {'Laser:488:Value': 1.0}


def test_the_extra_attributes_of_a_request_win_over_the_shared_table():
    out = recording_attrs_for(_attrs(), 'APD', rec_mode='ScanLapse',
                              extra={'Positioner:Z:Z:Position': 9.0, 'Tile:index': 4})

    assert out['Positioner:Z:Z:Position'] == 9.0 and out['Tile:index'] == 4
    block = decode_participants(out)
    assert block['scan']['took_part'] is True
    assert [p['position'] for p in block['positioners'] if p['name'] == 'Z'] == [9.0]


@pytest.mark.parametrize('recMode, scanDriven, expected', [
    ('Snap', False, False), ('SpecFrames', False, False), ('CameraLapse', False, False),
    ('ScanOnce', False, True), ('ScanLapse', False, True), ('Snap', True, True),
])
def test_a_scan_took_part_in_scan_modes_and_for_scan_driven_detectors(
        recMode, scanDriven, expected):
    out = recording_attrs_for(_attrs(), 'APD', rec_mode=recMode,
                              is_scan_driven=scanDriven)

    assert decode_participants(out)['scan']['took_part'] is expected


# -- the switch ---------------------------------------------------------------

def test_an_options_file_without_the_switch_loads_and_keeps_the_legacy_keys():
    options = Options.from_json(
        '{"setupFileName": "a.json", "recording": {"outputFolder": "/data"}}')

    assert options.recording.writeLegacyMetadata is True
    assert keeps_legacy_metadata(options) is True
    assert keeps_legacy_metadata(None) is True


def test_the_switch_is_read_from_the_recording_section_of_the_options_file():
    options = Options.from_json(
        '{"setupFileName": "a.json", "recording": {"writeLegacyMetadata": false}}')

    assert keeps_legacy_metadata(options) is False
    out = recording_attrs_for(_attrs(), 'APD', rec_mode='ScanOnce', options=options)
    assert 'Detector:Camera:Model' not in out and 'Detector:APD:Model' in out


def test_saving_the_recordings_folder_keeps_the_switch(monkeypatch, tmp_path):
    import dataclasses
    import imswitch.imcontrol.controller.ImConMainController as module
    from imswitch.imcontrol.model.Options import RecordingOptions

    options = Options(setupFileName='a.json',
                      recording=RecordingOptions(writeLegacyMetadata=False))
    saved = []
    monkeypatch.setattr(module.configfiletools, 'loadOptions', lambda: (options, False))
    monkeypatch.setattr(module.configfiletools, 'saveOptions', saved.append)
    stub = SimpleNamespace(controllers={})
    stub._ImConMainController__mainView = SimpleNamespace(
        recordingFolderDialog=SimpleNamespace(setStatus=lambda _t: None,
                                              accept=lambda: None))
    stub._ImConMainController__logger = SimpleNamespace(
        info=lambda *_a, **_k: None, error=lambda *_a, **_k: None)

    module.ImConMainController.saveRecordingFolder(
        stub, {'outputFolder': str(tmp_path), 'includeDateInOutputFolder': False})

    assert saved[0].recording == dataclasses.replace(
        options.recording, outputFolder=str(tmp_path), includeDateInOutputFolder=False)
    assert saved[0].recording.writeLegacyMetadata is False


# -- reading it back -----------------------------------------------------------

def test_a_file_without_the_block_or_of_another_schema_decodes_to_none():
    assert decode_participants({'Laser:488:Value': 1.0}) is None
    assert decode_participants(None) is None
    assert decode_participants({PARTICIPANTS_JSON_KEY: '{"schema": "other/9"}'}) is None
    assert decode_participants({PARTICIPANTS_JSON_KEY: 'not json'}) is None


def test_the_block_decodes_from_every_shape_a_reader_holds():
    block = select_participants(_attrs(), SCAN)
    text = json.dumps(block)
    shared = SharedAttributes()
    shared[('Participants', 'json')] = text

    for held in ({PARTICIPANTS_JSON_KEY: text},
                 {PARTICIPANTS_JSON_KEY: text.encode()},
                 {PARTICIPANTS_JSON_KEY: JSON_ATTR_PREFIX + text},
                 {PARTICIPANTS_JSON_KEY: block},
                 {'Participants': {'json': text}},
                 shared):
        assert decode_participants(held) == block


# -- through the recorder ------------------------------------------------------

class _Detectors:
    """Two detectors; the APD only produces frames from a scan."""

    def __getitem__(self, name):
        return SimpleNamespace(dtype=np.dtype(np.uint16), pixelSizeUm=[1.0, 0.1, 0.1],
                               isScanDriven=(name == 'APD'))


def _recordingController(tmp_path, saveFormat, *, options=None):
    from imswitch.imcontrol.model.managers.RecordingManager import RecordingManager

    shared = SharedAttributes()
    for key, value in _attrs().items():
        shared[tuple(key.split(':'))] = value
    detectors = _Detectors()
    return SimpleNamespace(
        updateRecAttrs=lambda isSnapping: None,
        getFileName=lambda: 'img',
        _commChannel=SimpleNamespace(sharedAttrs=shared),
        _master=SimpleNamespace(
            recordingManager=RecordingManager(detectors),
            detectorsManager=detectors,
            positionersManager=[('Stage', SimpleNamespace(positionUnit='mm')),
                                ('X', SimpleNamespace())],
        ),
        _widget=SimpleNamespace(getRecFolder=lambda: str(tmp_path),
                                getSaveSnapFormat=lambda: saveFormat.value,
                                _options=options),
    )


def _snapThroughTheController(tmp_path, saveFormat, detector, **kwargs):
    from imswitch.imcontrol.controller.controllers.RecordingController import (
        RecordingController,
    )
    controller = _recordingController(tmp_path, saveFormat, **kwargs)
    RecordingController.snapImagePrev(
        controller, detector, np.ones((8, 8), np.uint16), 'a')


def test_a_snap_saved_through_the_recording_controller_carries_the_block_in_hdf5(tmp_path):
    from imswitch.imcontrol.model import SaveFormat

    _snapThroughTheController(tmp_path, SaveFormat.HDF5, 'Camera')

    path = next(tmp_path.glob('*.h5'))
    with h5py.File(path, 'r') as file:
        stored = file['Camera/metadata/Participants'].attrs
        assert stored['schema'] == PARTICIPANTS_SCHEMA
        assert isinstance(stored['json'], str)          # plain text, no prefix
        loaded = SharedAttributes.fromHDF5File(file, 'Camera')
        block = decode_participants(loaded)
        legacy = dict(loaded)

    assert block['detector'] == 'Camera' and block['rec_mode'] == 'Snap'
    assert block['scan'] == {'took_part': False}
    assert [entry['name'] for entry in block['lasers']] == ['561']
    assert {'name': 'Stage', 'axis': 'A', 'position': 3.0, 'scanned': False,
            'unit': 'mm'} in block['positioners']
    # Additive: the whole table is still there.
    assert legacy[('Laser', '405', 'Enabled')] == False     # noqa: E712
    assert legacy[('Detector', 'APD', 'Model')] == 'APD'


def test_a_snap_of_a_scan_driven_detector_names_what_the_scan_fired(tmp_path):
    from imswitch.imcontrol.model import SaveFormat

    _snapThroughTheController(tmp_path, SaveFormat.ZARR, 'APD')

    root = zarr.open(str(next(tmp_path.glob('*.zarr'))), mode='r')
    block = decode_participants(SharedAttributes.fromZarrStore(root, 'APD'))

    assert block['scan'] == {'took_part': True, 'fired_devices': ['488'],
                             'gated_without_power': [],
                             'scanned_positioners': ['X', 'Y']}
    assert [entry['name'] for entry in block['lasers']] == ['488', '561']


def test_an_ome_tiff_carries_the_block_as_a_map_annotation(tmp_path):
    from xml.etree import ElementTree
    from imswitch.imcontrol.model import SaveFormat

    _snapThroughTheController(tmp_path, SaveFormat.TIFF, 'Camera')

    xml = tifffile.TiffFile(next(tmp_path.glob('*.tif*'))).ome_metadata
    pairs = {element.get('K'): element.text for element in ElementTree.fromstring(xml).iter()
             if element.tag.endswith('}M')}
    block = decode_participants(pairs)

    assert pairs[PARTICIPANTS_SCHEMA_KEY] == PARTICIPANTS_SCHEMA
    assert block['detector'] == 'Camera'
    assert [entry['name'] for entry in block['lasers']] == ['561']


def test_with_the_switch_off_the_recorded_file_leaves_out_what_did_not_take_part(tmp_path):
    from imswitch.imcontrol.model import SaveFormat
    from imswitch.imcontrol.model.Options import RecordingOptions

    _snapThroughTheController(
        tmp_path, SaveFormat.HDF5, 'Camera',
        options=Options(setupFileName='a.json',
                        recording=RecordingOptions(writeLegacyMetadata=False)))

    with h5py.File(next(tmp_path.glob('*.h5')), 'r') as file:
        loaded = dict(SharedAttributes.fromHDF5File(file, 'Camera'))

    assert not [key for key in loaded if key[0] == 'Detector' and key[1] != 'Camera']
    assert {key[1] for key in loaded if key[0] == 'Laser'} == {'561'}
    assert list(loaded[('ScanTTL', 'target_device')]) == ['405', '488', '561']


def _expert(events, **laserAttrs):
    attrs = {'ScanStage:scan_program': {'timeline': events}}
    for name, (enabled, value) in laserAttrs.items():
        attrs.update(_laser(name, enabled, value, scanValue=value))
    return attrs


def test_an_expert_scan_program_names_the_lasers_its_timeline_drives():
    attrs = _expert([{'device': '488', 'kind': 'ttl'}, {'device': '561', 'kind': 'level'},
                     {'device': 'APD', 'kind': 'detector'}, {'device': 'x', 'kind': 'marker'}])
    assert scan_fired_devices(attrs) == ('488', '561')


def test_an_expert_scan_lists_a_driven_laser_even_at_zero_power_and_drops_an_idle_one():
    attrs = _expert([{'device': '488', 'kind': 'ttl'}],
                    **{'488': (False, 0.0), '561': (False, 0.0), '405': (True, 0.0)})
    attrs['Laser:488:ScanPowerControl'] = 'direct'
    block = select_participants(attrs, SCAN)

    # The program's own levels are not known from the setpoints, so 488 stays
    # listed; 561 is neither on nor driven; 405 is on.
    assert sorted(_lasers(block)) == ['405', '488']
    assert block['scan']['gated_without_power'] == []
    assert block['scan']['fired_devices'] == ['488']
