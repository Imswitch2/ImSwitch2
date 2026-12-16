"""Setup format 2: old files are read as they always were, and stay settled.

The upgrade (``setup_migration``) renames format 1 settings into format 2 on
every load and for every device entry made in code. These tests pin what each
old spelling means, that the file and the entry paths agree, and that the
managers and the rule table cannot drift apart again.
"""

import inspect
import importlib
import json
import logging
from pathlib import Path

import pytest

from imswitch.imcontrol.model import configfiletools, setup_migration as sm, setupfolder
from imswitch.imcontrol.model.SetupInfo import DeviceInfo, LaserInfo, SetupInfo

pytestmark = pytest.mark.nohardware

SCHEMAS = Path(sm.__file__).parent / 'configeditor' / 'schemas' / 'managers'
FORMAT_1_SWITCHES = {'useMockOnFailure', 'simulation', 'simulation_mode', 'mockermode', 'useMock'}


def _entry(manager, **props):
    return {'managerName': manager, 'managerProperties': dict(props)}


# --------------------------------------------------------------- one device
@pytest.mark.parametrize('manager, props, expected, left', [
    ('PiezoconceptZManager', {'rs232device': 'p', 'useMockOnFailure': True}, 'onFailure', {'rs232device': 'p'}),
    ('PiezoconceptZManager', {'rs232device': 'p', 'useMockOnFailure': False}, 'off', {'rs232device': 'p'}),
    ('PiezoconceptZManager', {'rs232device': 'p', 'useMockOnFailure': 'false'}, 'off', {'rs232device': 'p'}),
    ('Cobolt0601NewLaserManager', {'digitalPorts': ['COM4'], 'simulation': True}, 'always', {'ports': ['COM4']}),
    ('Cobolt0601NewLaserManager', {'simulation': True, 'useMockOnFailure': False}, 'always', {}),
    ('APDManager', {'simulation_mode': True}, 'always', {}),
    ('HamamatsuSLMdviManager', {'mockermode': True}, 'always', {}),
    ('KDC101PositionerManager', {'port': 'MOCK_COM15'}, 'always', {'port': 'COM15'}),
    ('KinesisStageManager', {'snr': 'MOCK_MLS203'}, 'always', {'serial': 'MLS203'}),
    ('AVManager', {'cameraListIndex': 'mock', 'avcam': {}}, 'always', {'cameraSettings': {}}),
    ('PiCamManager', {'cameraHost': 'mock-host', 'picam': {}}, 'always', {'cameraSettings': {}}),
    ('StepProtocolScanEngine', {'port': 'simulated', 'simulatedBoard': {}}, 'always', {'simulatedBoard': {}}),
])
def test_each_format_1_switch_means_one_simulate_value(manager, props, expected, left):
    upgraded, changes = sm.upgradeDeviceEntry(_entry(manager, **props))
    assert upgraded['simulate'] == expected
    assert upgraded['managerProperties'] == left
    assert changes


def test_a_device_without_a_switch_keeps_the_manager_default():
    upgraded, changes = sm.upgradeDeviceEntry(_entry('AVManager', cameraListIndex=0, avcam={}))
    assert 'simulate' not in upgraded  # the key renames are changes; no simulate is derived
    assert sm.ruleFor('AVManager').defaultSimulate == 'onFailure'
    assert sm.ruleFor('PiezoconceptZManager').defaultSimulate == 'off'


def test_an_explicit_simulate_wins_over_an_old_switch():
    entry = dict(_entry('PiezoconceptZManager', useMockOnFailure=True), simulate='off')
    upgraded, _ = sm.upgradeDeviceEntry(entry)
    assert upgraded['simulate'] == 'off'
    assert 'useMockOnFailure' not in upgraded['managerProperties']


def test_the_upgrade_is_idempotent():
    once, _ = sm.upgradeDeviceEntry(_entry('KDC101PositionerManager', port='MOCK_COM15'))
    twice, changes = sm.upgradeDeviceEntry(once)
    assert twice == once and changes == []


def test_an_unknown_manager_and_unreadable_properties_pass_through():
    entry = _entry('vendor.plugin-device', useMock=True)
    assert sm.upgradeDeviceEntry(entry) == (entry, [])
    odd = {'managerName': 'PiezoconceptZManager', 'managerProperties': 'no'}
    assert sm.upgradeDeviceEntry(odd) == (odd, [])


def test_an_alias_name_finds_its_rule():
    assert sm.ruleFor('builtin.teensy-pulse') is sm.ruleFor('TeensyPulseManager')


@pytest.mark.parametrize('raw, value', [
    ('always', 'always'), ('Always', 'always'), ('on_failure', 'onFailure'),
    ('on-failure', 'onFailure'), ('OFF', 'off'), ('sometimes', None), (True, None), (None, None),
])
def test_simulate_values_are_read_leniently(raw, value):
    assert sm.normalizeSimulate(raw) == value


def test_a_device_entry_made_in_code_is_upgraded_too():
    info = DeviceInfo(managerName='PiezoconceptZManager',
                      managerProperties={'rs232device': 'p', 'useMockOnFailure': True})
    assert info.simulate == 'onFailure'
    assert info.managerProperties == {'rs232device': 'p'}
    assert sm.simulationOf(info) == 'onFailure'
    assert sm.simulationOf(DeviceInfo(managerName='X'), 'onFailure') == 'onFailure'


# --------------------------------------------------------------- whole files
def test_a_format_1_file_becomes_format_2_and_the_input_is_left_alone():
    data = {'lasers': {'488': dict(_entry('LantzLaserManager', useMockOnFailure=True),
                                   wavelength=488, valueRangeMin=0, valueRangeMax=1)}}
    before = json.dumps(data)
    upgraded, changes = sm.upgradeSetupData(data)
    assert json.dumps(data) == before
    assert upgraded['setupFormat'] == 2
    assert upgraded['lasers']['488']['simulate'] == 'onFailure'
    assert [c.path for c in changes] == [('lasers', '488')]
    assert 'useMockOnFailure' in str(changes[0]) and 'onFailure' in str(changes[0])


def test_a_format_2_or_newer_file_is_not_touched():
    for fmt in (2, 3):
        data = {'setupFormat': fmt, 'lasers': {'a': _entry('LantzLaserManager', useMockOnFailure=True)}}
        upgraded, changes = sm.upgradeSetupData(data)
        assert upgraded == data and changes == []


def test_the_loader_upgrades_logs_and_leaves_the_file(tmp_path, caplog):
    data = {'lasers': {'488': dict(_entry('LantzLaserManager', useMockOnFailure=True),
                                   wavelength=488, valueRangeMin=0, valueRangeMax=1)}}
    path = tmp_path / 'old.json'
    path.write_text(json.dumps(data), encoding='utf-8')

    class _Options:
        setupFileName = str(path)
        setupFolder = str(tmp_path)

    with caplog.at_level(logging.INFO):
        info = configfiletools.loadSetupInfo(_Options(), SetupInfo)
    assert info.setupFormat == 2
    assert info.lasers['488'].simulate == 'onFailure'
    assert json.loads(path.read_text(encoding='utf-8')) == data
    assert 'setup format 1' in caplog.text


def _shippedSetups():
    root = Path(setupfolder.shippedSetupFolder())
    return sorted(root.rglob('*.json'))


@pytest.mark.parametrize('path', _shippedSetups(), ids=lambda p: p.name)
def test_every_shipped_setup_reads_the_same_by_both_paths(path):
    """The file upgrade and the per-entry upgrade give the same devices."""
    data = json.loads(path.read_text(encoding='utf-8'))
    direct = SetupInfo.from_dict(data, infer_missing=True)
    upgraded = SetupInfo.from_dict(sm.upgradeSetupData(data)[0], infer_missing=True)
    for section in sm.DEVICE_SECTIONS:
        assert getattr(direct, section, None) == getattr(upgraded, section, None), section


# --------------------------------------------------------------- staying settled
def _schemaProperties():
    for path in sorted(SCHEMAS.glob('*.json')):
        yield path.stem, set(json.loads(path.read_text(encoding='utf-8')).get('properties', {}))


def test_no_manager_reads_a_format_1_simulation_switch():
    readers = {name: sorted(props & FORMAT_1_SWITCHES)
               for name, props in _schemaProperties() if props & FORMAT_1_SWITCHES}
    assert readers == {}, (
        'Read the device\'s simulate setting with setup_migration.simulationOf() '
        'instead, and add a rule for the old key to setup_migration.DEVICE_RULES.')


def _managerModule(name):
    for family in ('detectors', 'lasers', 'positioners', 'rotators', 'slms', 'pulsegen',
                   'scan_engines', 'stands'):
        try:
            return importlib.import_module(f'imswitch.imcontrol.model.managers.{family}.{name}')
        except ImportError:
            continue
    return None


@pytest.mark.parametrize('name', sorted(
    n for n, rule in sm.DEVICE_RULES.items()
    if rule.simulation and (SCHEMAS / f'{n}.json').exists()))
def test_every_manager_with_a_rule_reads_simulate(name):
    module = _managerModule(name)
    if module is None:
        pytest.skip(f'{name} cannot be imported here')
    source = inspect.getsource(module)
    bases = [inspect.getsource(importlib.import_module(c.__module__))
             for c in getattr(module, name).__mro__[1:] if c.__module__.startswith('imswitch.')]
    assert any('simulationOf' in text for text in [source, *bases]), (
        f'{name} has a format 1 rule but does not read simulationOf()')


def test_every_rule_names_a_known_manager():
    known = {p.stem for p in SCHEMAS.glob('*.json')} | {'LeicaDMIStandManager'}
    assert set(sm.DEVICE_RULES) - known == set()


def test_the_format_page_lists_every_rename():
    page = (Path(__file__).resolve().parents[4] / 'docs' / 'setup-format.rst').read_text(encoding='utf-8')
    for name, rule in sm.DEVICE_RULES.items():
        for old, new in rule.renames.items():
            assert f'``{old}`` → ``{new}``' in page, (name, old, new)


def test_the_editor_offers_exactly_the_simulate_values():
    from imswitch.imcontrol.model.configeditor import kinds
    assert kinds.FIELD_CHOICES['simulate'] == sm.SIMULATE_VALUES
