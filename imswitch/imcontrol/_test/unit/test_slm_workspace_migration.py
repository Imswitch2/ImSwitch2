"""Offline migration regressions; no Qt, vendor SDK or connected device needed."""
from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np
import pytest
from PIL import Image

from tools import migrate_slmcore as migration


@pytest.fixture
def workspace(tmp_path):
    pytest.importorskip('slmcore')
    root = tmp_path / 'workspace'
    root.mkdir()
    return root


def _legacy_device(**changes):
    result = dict(managerName='HamamatsuSLMdviManager', monitorIdx=2,
                  width=8, height=6, pixelSize=12.5, serial_number='S123',
                  wavelength=488, nSections=1, correctionPatternsDir='',
                  wavelengthTableFile='none', widgetOptions={'cgh': False},
                  managerProperties={'mockermode': True, 'startConfig': 'grating.h5'})
    result.update(changes)
    return result


def _setup(root, device=None, name='legacy.json'):
    path = root / 'imcontrol_setups' / 'nested' / name
    migration.write_json(path, {'slms': {'pupil': device or _legacy_device()},
                                'detectors': {'cam': {'unrelated': True}}})
    return path


def _params():
    return {'sec_0': {'general': {'wavelength_nm': 488, 'pupil_radius_px': 0,
                                  'center_offset_x_px': 0, 'center_offset_y_px': 0},
                      'patterns': {'linear_phase': {'active': True, 'period_x': 4, 'period_y': 0}},
                      'aberrations': {'aberrations_active': True, 'tilt_x': 0.0},
                      'correction_options': {'apply_correction_pattern': False, 'apply_twopi_value': False}},
            'tab_names': {'sec_0': 'Pupil'}}


def _legacy_frame():
    # Actual legacy linear-phase algorithm: analytic field -> angle -> uint16.
    x = np.arange(8)
    phase = np.mod(2 * np.pi * x / 4, 2 * np.pi)
    phase = np.angle(np.exp(1j * phase))
    phase = phase + 2 * np.pi * (np.sign(phase) < 0)
    return np.tile((phase * 255 / (2 * np.pi)).astype(np.uint8), (6, 1))


def _h5(root, params=None, frame=None, filename='grating.h5'):
    path = root / 'imcontrol_slm' / 'configs' / 'S123' / filename
    path.parent.mkdir(parents=True, exist_ok=True)

    def write_group(group, data):
        # Same encoding as pre-SLMCore SLMsController.write_params_to_hdf5.
        for key, value in data.items():
            if isinstance(value, dict):
                write_group(group.create_group(key), value)
            else:
                group.attrs[key] = json.dumps(value)

    with h5py.File(path, 'w') as file:
        file.attrs['schema_version'] = '1.0'
        file.attrs['slm_id'] = 'S123'
        file.attrs['info'] = 'Legacy optical configuration'
        write_group(file.create_group('parameters'), params or _params())
        file.create_dataset('images/final/full_slm', data=_legacy_frame() if frame is None else frame)
    return path


def _tree(root):
    return {p.relative_to(root).as_posix(): migration.digest(p)
            for p in root.rglob('*') if p.is_file()
            and migration.BACKUPS not in p.relative_to(root).parts}


def test_multiple_setups_apply_and_restore_byte_for_byte(workspace, tmp_path):
    from slmcore import DEFAULT_REGISTRIES, SLMConfigStore
    first = _setup(workspace)
    second = _setup(workspace, name='also.json')
    h5 = _h5(workspace)
    mode = workspace / 'imcontrol_setup_modes' / 'mode.json'
    migration.write_json(mode, {'name': 'STED-like mode',
        'state': {'SLMs': {'slms': {'slm_0': {'slmName': 'pupil', 'configPath': str(h5),
                                              'configName': h5.name}}}, 'Laser': {'power': 3}},
        'controlScopes': {'SLMs': {'kind': 'items', 'items': ['slm/slm_0/config']}}})
    before = _tree(workspace)
    stage = tmp_path / 'stage'
    plan = migration.build_plan(workspace, stage)
    assert _tree(workspace) == before
    assert not plan.has_frame_warnings
    backup = migration.apply_plan(plan)
    for path in [first, second]:
        data = migration.read_json(path)
        device = data['slms']['pupil']
        assert device['definition']['geometry']['pixel_size_um'] == 12.5
        assert device['startup_preferences']['startup_config'] == h5.name
        assert device['managerProperties'] == {'mockermode': True}
        assert data['detectors']['cam']['unrelated'] is True
    loaded, warnings = SLMConfigStore(h5.parent, DEFAULT_REGISTRIES).load(h5)
    assert not warnings
    np.testing.assert_array_equal(loaded.final_eightbit, _legacy_frame())
    data = migration.read_json(mode)
    assert list(data['state']['SLMs']['slms']) == ['pupil']
    assert data['controlScopes']['SLMs']['items'] == ['slm/pupil/config']
    assert data['state']['Laser'] == {'power': 3}
    assert not migration.build_plan(workspace, tmp_path / 'stage2').files
    migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before
    migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before


def test_geometry_matches_legacy_remainder_at_last_section(workspace):
    _, definition = migration.convert_device('pupil', _legacy_device(width=11, nSections=3))
    assert [s.width for s in definition.section_geometries.values()] == [3, 3, 5]


def test_correction_resources_and_json_reference_migration(workspace, tmp_path):
    from slmcore import DEFAULT_REGISTRIES, SLMConfigStore
    correction_dir = tmp_path / 'external-manufacturer-files'
    correction_dir.mkdir()
    bmp = correction_dir / 'CAL_S123_488nm.bmp'
    Image.fromarray(np.full((6, 8), 11, dtype=np.uint8)).save(bmp)
    table = correction_dir / 'custom.json'
    migration.write_json(table, {'measurement': {'488nm': 200}})
    device = _legacy_device(correctionPatternsDir=str(correction_dir), wavelengthTableFile=table.name,
                            managerProperties={'startConfig': 'grating.json', 'mockermode': True})
    setup = _setup(workspace, device)
    legacy = workspace / 'imcontrol_slm' / 'configs' / 'S123' / 'grating.json'
    params = _params()
    params['sec_0']['correction_options'] = {'apply_correction_pattern': True, 'apply_twopi_value': True}
    migration.write_json(legacy, params)
    original = _tree(workspace)
    plan = migration.build_plan(workspace, tmp_path / 'stage')
    assert plan.has_frame_warnings  # JSON did not store an optical reference frame.
    backup = migration.apply_plan(plan)
    new = legacy.with_suffix('.h5')
    assert not legacy.exists() and new.exists()
    assert migration.read_json(setup)['slms']['pupil']['startup_preferences']['startup_config'] == new.name
    canonical = workspace / 'imcontrol_slm' / 'corrections' / 'S123'
    assert migration.digest(canonical / bmp.name) == migration.digest(bmp)
    assert migration.digest(canonical / 'wavelength.json') == migration.digest(table)
    loaded, _ = SLMConfigStore(new.parent, DEFAULT_REGISTRIES).load(new)
    snapshot = loaded.sections['sec_0'].correction_snapshot
    assert snapshot.two_pi_value == 200
    np.testing.assert_array_equal(snapshot.correction_pattern, np.full((6, 8), 11))
    assert snapshot.source_directory == str(canonical.resolve())
    migration.restore_backup(workspace, backup)
    assert _tree(workspace) == original
    assert bmp.exists() and table.exists()


@pytest.mark.parametrize('missing_frame', [False, True])
def test_frame_warnings_do_not_block_apply(workspace, capsys, missing_frame):
    _setup(workspace)
    h5 = _h5(workspace, frame=np.zeros((6, 8), dtype=np.uint8))
    if missing_frame:
        with h5py.File(h5, 'a') as file:
            del file['images/final/full_slm']
    expected = 'no saved legacy frame' if missing_frame else 'pixels changed'
    before = _tree(workspace)
    assert migration.main(['--workspace', str(workspace), '--dry-run']) == 0
    output = capsys.readouterr().out
    assert 'WARNING:' in output and expected in output
    assert _tree(workspace) == before
    assert not (workspace / migration.BACKUPS).exists()
    assert migration.main(['--workspace', str(workspace), '--apply']) == 0
    output = capsys.readouterr().out
    assert 'WARNING:' in output and expected in output
    assert _tree(workspace) != before
    manifest_path = next((workspace / migration.BACKUPS).glob('*/manifest.json'))
    manifest = migration.read_json(manifest_path)
    assert manifest['status'] == 'applied'
    assert any('WARNING:' in msg and expected in msg for msg in manifest['report'])
    migration.restore_backup(workspace, manifest_path.parent)
    assert _tree(workspace) == before


def test_invalid_frame_geometry_still_blocks_apply(workspace, capsys):
    _setup(workspace)
    _h5(workspace, frame=np.zeros((2, 8), dtype=np.uint8))
    before = _tree(workspace)
    assert migration.main(['--workspace', str(workspace), '--apply']) == 1
    assert 'invalid legacy frame geometry or dtype' in capsys.readouterr().err
    assert _tree(workspace) == before
    assert not (workspace / migration.BACKUPS).exists()


def test_restore_refuses_post_migration_edits(workspace, tmp_path):
    setup = _setup(workspace)
    _h5(workspace)
    plan = migration.build_plan(workspace, tmp_path / 'stage')
    backup = migration.apply_plan(plan)
    data = migration.read_json(setup)
    data['changed_after_migration'] = True
    migration.write_json(setup, data)
    before = _tree(workspace)
    with pytest.raises(RuntimeError, match='Post-migration modification'):
        migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before


def test_failed_install_rolls_back(workspace, tmp_path, monkeypatch):
    _setup(workspace)
    _h5(workspace)
    before = _tree(workspace)
    plan = migration.build_plan(workspace, tmp_path / 'stage')
    original_copy = migration.replace_file
    calls = 0

    def fail_once(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('injected installation failure')
        original_copy(source, destination)

    monkeypatch.setattr(migration, 'replace_file', fail_once)
    with pytest.raises(OSError, match='injected'):
        migration.apply_plan(plan)
    assert _tree(workspace) == before
    manifest = next((workspace / migration.BACKUPS).glob('*/manifest.json'))
    assert migration.read_json(manifest)['status'] == 'rolled_back'


def test_active_cgh_is_refused_without_writes(workspace, tmp_path):
    _setup(workspace)
    params = _params()
    params['sec_0']['cgh'] = {'cgh_general': {'active': True}}
    _h5(workspace, params=params)
    before = _tree(workspace)
    with pytest.raises(ValueError, match='active CGH'):
        migration.build_plan(workspace, tmp_path / 'stage')
    assert _tree(workspace) == before


def test_conflicting_shared_slm_definitions_refused(workspace, tmp_path):
    _setup(workspace)
    _setup(workspace, _legacy_device(width=10), 'conflicting.json')
    with pytest.raises(ValueError, match='setups disagree'):
        migration.build_plan(workspace, tmp_path / 'stage')


def test_tampered_backup_is_refused(workspace, tmp_path):
    setup = _setup(workspace)
    _h5(workspace)
    backup = migration.apply_plan(migration.build_plan(workspace, tmp_path / 'stage'))
    path = backup / 'original' / setup.relative_to(workspace)
    path.write_text('{}', encoding='utf-8')
    before = _tree(workspace)
    with pytest.raises(RuntimeError, match='Backup verification failed'):
        migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before


def test_external_startup_config_is_not_silently_substituted(workspace, tmp_path):
    _setup(workspace, _legacy_device(managerProperties={
        'startConfig': str(tmp_path / 'external' / 'grating.h5')}))
    _h5(workspace)
    with pytest.raises(ValueError, match='startup config outside managed folder'):
        migration.build_plan(workspace, tmp_path / 'stage')


def _widget_snapshot(root, name, entries):
    path = root / 'imcontrol_widget_states' / 'SLMs' / name
    data = {'_metadata': {'controller_name': 'SLMs', 'canonical_name': 'SLMs',
                          'schema_version': 1}, 'state': {'slms': entries}}
    migration.write_json(path, data)
    return path, data


def test_widget_snapshots_migrate_and_restore(workspace, tmp_path):
    _setup(workspace)
    h5 = _h5(workspace)
    legacy = h5.with_name('older.json')
    migration.write_json(legacy, _params())
    default, original = _widget_snapshot(workspace, 'default.json', {
        'slm_0': {'slmName': 'pupil', 'configPath': str(h5), 'configName': h5.name,
                  'date': '2026-01-01', 'info': 'Preserve this'},
        'slm_other': {'slmName': 'unrelated', 'configPath': 'other.h5'},
    })
    named, named_original = _widget_snapshot(workspace, 'saved.json', {
        'slm_0': {'slmName': 'pupil',
                  'configPath': r'C:\Old\ImSwitchConfig\imcontrol_slm\configs\S123\older.json'},
    })
    empty, empty_original = _widget_snapshot(workspace, 'no-config.json', {
        'slm_0': {'slmName': 'pupil', 'configName': None, 'configPath': None},
    })
    unrelated, _ = _widget_snapshot(workspace, 'unrelated.json', {
        'other': {'slmName': 'unrelated', 'configName': 'unknown.h5'},
    })
    laser = workspace / 'imcontrol_widget_states' / 'Laser' / 'default.json'
    migration.write_json(laser, original)  # Only the SLM directory is scanned.
    before = _tree(workspace)
    plan = migration.build_plan(workspace, tmp_path / 'stage')
    assert _tree(workspace) == before
    for path in (default, named, empty):
        assert path.relative_to(workspace).as_posix() in plan.files
    for path in (unrelated, laser):
        assert path.relative_to(workspace).as_posix() not in plan.files
    backup = migration.apply_plan(plan)
    expected = original['state']['slms'].pop('slm_0')
    original['state']['slms']['pupil'] = expected
    assert migration.read_json(default) == original
    named_original['state']['slms'] = {'pupil': {
        'slmName': 'pupil', 'configName': 'older.h5',
        'configPath': str(legacy.with_suffix('.h5')),
    }}
    assert migration.read_json(named) == named_original
    empty_original['state']['slms'] = {'pupil': {'slmName': 'pupil'}}
    assert migration.read_json(empty) == empty_original
    manifest = migration.read_json(backup / 'manifest.json')
    assert {default.relative_to(workspace).as_posix(), named.relative_to(workspace).as_posix(),
            empty.relative_to(workspace).as_posix()} <= {item['path'] for item in manifest['files']}
    assert not migration.build_plan(workspace, tmp_path / 'stage2').files
    migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before


@pytest.mark.parametrize('case, message', [
    ('missing', 'ambiguous or missing SLM config'),
    ('collision', 'conflicting SLM key'),
    ('external', 'conflicting config reference'),
])
def test_invalid_widget_snapshot_blocks_migration(workspace, tmp_path, case, message):
    _setup(workspace)
    h5 = _h5(workspace)
    entry = {'slmName': 'pupil', 'configName': h5.name, 'configPath': str(h5)}
    entries = {'slm_0': entry}
    if case == 'missing':
        entry.update(configName='missing.h5', configPath=None)
    elif case == 'collision':
        entries['pupil'] = dict(entry)
    else:
        external = tmp_path / h5.name
        external.write_bytes(h5.read_bytes())
        entry['configPath'] = str(external)
    _widget_snapshot(workspace, 'default.json', entries)
    before = _tree(workspace)
    with pytest.raises(ValueError, match=f'SLM widget state default.json: {message}'):
        migration.build_plan(workspace, tmp_path / 'stage')
    assert _tree(workspace) == before
    assert not (workspace / migration.BACKUPS).exists()


def test_widget_state_untouched_without_legacy_slms(workspace, tmp_path):
    _widget_snapshot(workspace, 'default.json', {
        'pupil': {'slmName': 'pupil', 'focalLengths': {'sec_0': {'source': 'config'}}},
    })
    before = _tree(workspace)
    assert not migration.build_plan(workspace, tmp_path / 'stage').files
    assert _tree(workspace) == before


def test_group_ownership_and_empty_preset_references(workspace, tmp_path):
    setup = _setup(workspace)
    h5 = _h5(workspace)
    data = migration.read_json(setup)
    data['slms']['SLM B'] = _legacy_device(serial_number='S124', managerProperties={})
    data['slms']['SLM A'] = data['slms'].pop('pupil')
    migration.write_json(setup, data)
    groups = workspace / 'imcontrol_setup_mode_groups.json'
    original_groups = {'schemaVersion': 1, 'groups': [
        {'id': 'general', 'ownedState': {
            'SLMs': {'kind': 'items', 'items': ['slm/slm_a/config', 'slm/slm_b/config']},
            'Laser': {'kind': 'all'}}},
        {'id': 'unused', 'ownedState': {'SLMs': {'kind': 'items', 'items': ['slm/slm_b/config']}}},
        {'id': 'inferred'},
        {'id': 'whole', 'ownedState': {'SLMs': {'kind': 'all'}}},
    ]}
    migration.write_json(groups, original_groups)
    slms = {'slm_a': {'slmName': 'SLM A', 'configPath': str(h5), 'configName': h5.name},
            'slm_b': {'slmName': 'SLM B', 'configPath': None, 'configName': None,
                      'info': 'Preserve metadata'}}
    mode_dir = workspace / 'imcontrol_setup_modes'
    mode = mode_dir / 'mixed.json'
    migration.write_json(mode, {'schemaVersion': 2, 'name': 'Mixed', 'groupId': 'general',
        'state': {'SLMs': {'slms': slms}, 'Laser': {'power': 3}},
        'controlScopes': {'SLMs': {'kind': 'items', 'items': ['slm/slm_a/config', 'slm/slm_b/config']},
                          'Laser': {'kind': 'all'}}})
    empty = mode_dir / 'empty.json'
    migration.write_json(empty, {'schemaVersion': 2, 'name': 'Empty', 'groupId': 'general',
        'state': {'SLMs': {'slms': {'slm_b': slms['slm_b']}}, 'Laser': {'power': 4}},
        'controlScopes': {'SLMs': {'kind': 'items', 'items': ['slm/slm_b/config']},
                          'Laser': {'kind': 'all'}}})
    whole = mode_dir / 'whole.json'
    migration.write_json(whole, {'name': 'Whole', 'groupId': 'whole',
        'state': {'SLMs': {'slms': slms}}, 'controlScopes': {'SLMs': {'kind': 'all'}}})
    inherited = mode_dir / 'inherited.json'
    migration.write_json(inherited, {'name': 'Inherited', 'groupId': 'general',
        'state': {'SLMs': {'slms': slms}}})
    all_empty = mode_dir / 'all-empty.json'
    migration.write_json(all_empty, {'name': 'All empty', 'groupId': 'general',
        'state': {'SLMs': {'slms': {'slm_b': slms['slm_b']}}}, 'includedComponents': ['SLMs']})
    before = _tree(workspace)
    plan = migration.build_plan(workspace, tmp_path / 'stage')
    assert _tree(workspace) == before
    backup = migration.apply_plan(plan)
    migrated = migration.read_json(groups)['groups']
    assert migrated[0]['ownedState']['SLMs']['items'] == ['slm/SLM A/config', 'slm/SLM B/config']
    assert migrated[0]['ownedState']['Laser'] == {'kind': 'all'}
    assert migrated[1]['ownedState']['SLMs']['items'] == ['slm/SLM B/config']
    assert migrated[2:] == original_groups['groups'][2:]
    result = migration.read_json(mode)
    selected = result['controlScopes']['SLMs']['items']
    assert selected == ['slm/SLM A/config']
    assert set(selected) & set(migrated[0]['ownedState']['SLMs']['items']) == set(selected)
    assert result['state']['SLMs']['slms']['SLM B'] == {'slmName': 'SLM B', 'info': 'Preserve metadata'}
    assert result['state']['Laser'] == {'power': 3}
    result = migration.read_json(empty)
    assert result['includedComponents'] == ['Laser']
    assert result['controlScopes'] == {'Laser': {'kind': 'all'}}
    assert result['state']['Laser'] == {'power': 4}
    result = migration.read_json(whole)
    assert result['controlScopes']['SLMs'] == {'kind': 'items', 'items': ['slm/SLM A/config']}
    assert 'configPath' not in result['state']['SLMs']['slms']['SLM B']
    result = migration.read_json(inherited)
    assert result['controlScopes']['SLMs']['items'] == ['slm/SLM A/config']
    assert migration.read_json(all_empty)['includedComponents'] == []
    assert not migration.build_plan(workspace, tmp_path / 'stage2').files
    assert groups.relative_to(workspace).as_posix() in {
        item['path'] for item in migration.read_json(backup / 'manifest.json')['files']}
    migration.restore_backup(workspace, backup)
    assert _tree(workspace) == before


def test_ambiguous_group_ownership_blocks_migration(workspace, tmp_path):
    setup = _setup(workspace)
    data = migration.read_json(setup)
    data['slms'] = {
        'SLM A': _legacy_device(managerProperties={}),
        'SLM-A': _legacy_device(serial_number='S124', managerProperties={}),
    }
    migration.write_json(setup, data)
    groups = workspace / 'imcontrol_setup_mode_groups.json'
    migration.write_json(groups, {'schemaVersion': 1, 'groups': [
        {'id': 'general', 'ownedState': {'SLMs': {'kind': 'items', 'items': ['slm/slm_a/config']}}},
    ]})
    before = _tree(workspace)
    with pytest.raises(ValueError, match='Setup Mode group general: ambiguous SLM item'):
        migration.build_plan(workspace, tmp_path / 'stage')
    assert _tree(workspace) == before
    assert not (workspace / migration.BACKUPS).exists()


def test_group_ownership_uses_saved_aliases(workspace, tmp_path):
    _setup(workspace)
    h5 = _h5(workspace)
    _widget_snapshot(workspace, 'default.json', {
        'slm_0': {'slmName': 'pupil', 'configPath': str(h5), 'configName': h5.name},
    })
    groups = workspace / 'imcontrol_setup_mode_groups.json'
    migration.write_json(groups, {'groups': [{'id': 'general', 'ownedState': {
        'SLMs': {'kind': 'items', 'items': ['slm/slm_0/config', 'slm/pupil/config', 'slm/unrelated/config']}}}]})
    backup = migration.apply_plan(migration.build_plan(workspace, tmp_path / 'stage'))
    assert migration.read_json(groups)['groups'][0]['ownedState']['SLMs']['items'] == [
        'slm/pupil/config', 'slm/unrelated/config']
    migration.restore_backup(workspace, backup)
