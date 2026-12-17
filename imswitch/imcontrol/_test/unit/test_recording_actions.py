"""After-recording actions: the saved list and the reasons an action cannot run.

Qt-free. The contract: the list round-trips through the user-folder file
(including what this version does not understand), and an action that cannot
work is refused with a readable reason, never dropped.
"""
import datetime
import json
import os

import pytest

from imswitch.imcontrol.model import recording_actions as ra


def _action(**kwargs):
    return ra.AfterRecordingAction(**{'kind': ra.KIND_COPY, **kwargs})


def test_missing_file_is_no_actions_and_no_problem(tmp_path):
    result = ra.loadActions(str(tmp_path / 'none.json'))
    assert result.actions == [] and result.problems == []


def test_actions_round_trip_through_the_file(tmp_path):
    path = str(tmp_path / 'sub' / 'actions.json')
    actions = [
        _action(destination='/nas/{setup}/{date}', appliesTo=ra.APPLIES_RECORDINGS),
        ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script='/s/a.py', enabled=False),
        ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS),
    ]
    ra.saveActions(actions, path)
    assert ra.loadActions(path).actions == actions


def test_unknown_kind_is_kept_refused_and_saved_back(tmp_path):
    path = tmp_path / 'actions.json'
    path.write_text(json.dumps({'actions': [
        {'kind': 'upload_to_moon', 'enabled': True, 'futureKey': 7}, 'not an object']}))
    loaded = ra.loadActions(str(path))
    assert [a.kind for a in loaded.actions] == ['upload_to_moon', '']
    reasons = ra.validate(loaded.actions[0])
    assert reasons and 'upload_to_moon' in reasons[0] and 'not run' in reasons[0]
    assert ra.validate(loaded.actions[1])  # the non-object entry is refused too
    ra.saveActions(loaded.actions, str(path))
    saved = json.loads(path.read_text())['actions']
    assert saved[0]['futureKey'] == 7 and saved[1] == 'not an object'


def test_unreadable_file_is_reported_not_raised(tmp_path):
    path = tmp_path / 'actions.json'
    path.write_text('{ nope')
    result = ra.loadActions(str(path))
    assert result.actions == [] and 'Could not read' in result.problems[0]
    path.write_text('[1, 2]')
    assert 'no "actions" list' in ra.loadActions(str(path)).problems[0]


def test_save_keeps_other_top_level_keys(tmp_path):
    path = tmp_path / 'actions.json'
    path.write_text(json.dumps({'note': 'mine', 'actions': []}))
    ra.saveActions([_action(destination='/x')], str(path))
    assert json.loads(path.read_text())['note'] == 'mine'


def test_destination_placeholders():
    out = ra.expandDestination('/nas/{setup}/{date}', setup='/a/b/My Scope.json',
                               today=datetime.date(2026, 12, 17))
    assert out == '/nas/My_Scope/2026-12-17'
    for bad in ('/nas/{user}', '/nas/{date', '/nas/{date:%Y}'):
        with pytest.raises(ValueError):
            ra.expandDestination(bad)


def test_copy_validation_reasons(tmp_path):
    assert 'no destination' in ra.validate(_action(destination=' '))[0]
    assert 'not known' in ra.validate(_action(destination=str(tmp_path / '{who}')))[0]
    assert 'not an absolute' in ra.validate(_action(destination='relative/dir'))[0]
    assert ra.validate(_action(destination=str(tmp_path / 'new' / 'deep' / '{date}'))) == []
    blocker = tmp_path / 'afile'
    blocker.write_text('x')
    assert 'not a folder' in ra.validate(_action(destination=str(blocker / 'sub')))[0]


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0,
                    reason='root can write anywhere')
def test_unwritable_destination_is_refused(tmp_path):
    locked = tmp_path / 'locked'
    locked.mkdir()
    locked.chmod(0o500)
    try:
        assert 'cannot be written' in ra.validate(_action(destination=str(locked / 'x')))[0]
    finally:
        locked.chmod(0o700)


def test_script_validation_and_applies_to(tmp_path):
    missing = ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(tmp_path / 'no.py'))
    assert 'does not exist' in ra.validate(missing)[0]
    assert 'no script' in ra.validate(ra.AfterRecordingAction(kind=ra.KIND_SCRIPT))[0]
    script = tmp_path / 'a.py'
    script.write_text('pass')
    assert ra.validate(ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script))) == []
    snapsOnly = ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS,
                                        appliesTo=ra.APPLIES_SNAPS)
    assert snapsOnly.appliesToKind(ra.FILES_SNAP) and not snapsOnly.appliesToKind(ra.FILES_RECORDING)
    assert 'applies to' in ra.validate(ra.AfterRecordingAction(
        kind=ra.KIND_OPEN_IN_IMPROCESS, appliesTo='sometimes'))[0]


def test_save_format_from_path():
    assert [ra.saveFormatOfPath(p) for p in ('a.h5', 'a.zarr/', 'a.ome.tiff', 'a.bin')] == \
        ['hdf5', 'zarr', 'tiff', '']


def test_includeStoppedEarly_defaults_to_false_and_is_kept_when_set():
    plain = ra.AfterRecordingAction.fromDict({'kind': 'script', 'script': 'a.py'})
    assert plain.includeStoppedEarly is False and 'includeStoppedEarly' not in plain.toDict()
    on = ra.AfterRecordingAction.fromDict({'kind': 'script', 'script': 'a.py', 'includeStoppedEarly': True})
    assert on.includeStoppedEarly is True and on.toDict()['includeStoppedEarly'] is True
    assert ra.AfterRecordingAction.fromDict({'kind': 'script', 'includeStoppedEarly': 'yes'}).includeStoppedEarly is False


def test_copyWhileAcquiring_defaults_to_false_and_validate_can_skip_the_file_system(tmp_path, monkeypatch):
    plain = ra.AfterRecordingAction.fromDict({'kind': 'copy', 'destination': '/x'})
    assert plain.copyWhileAcquiring is False and 'copyWhileAcquiring' not in plain.toDict()
    assert ra.AfterRecordingAction.fromDict(
        {'kind': 'copy', 'destination': '/x', 'copyWhileAcquiring': True}).toDict()['copyWhileAcquiring'] is True
    touched = []
    monkeypatch.setattr(ra, 'destinationProblems', lambda folder: touched.append(folder) or [])
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'))
    assert ra.validate(action, probe=False) == [] and touched == []
    ra.validate(action)
    assert touched == [str(tmp_path / 'nas')]
    assert ra.validate(ra.AfterRecordingAction(kind=ra.KIND_COPY, destination='relative/x'), probe=False)
