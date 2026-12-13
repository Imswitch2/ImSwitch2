"""modules.json is never left truncated: it is read at import by every
ImSwitch (and every test worker) that starts."""
import json
import os

from imswitch.imcommon.model import modulesconfigtools as tools


def test_the_file_is_replaced_in_one_step_and_only_when_it_changes(tmp_path, monkeypatch):
    path = tmp_path / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    monkeypatch.setattr(tools, '_modules', tools._Modules(enabled=['imcontrol']))

    seen = []
    realReplace = os.replace

    def replace(source, target):
        # at the moment of the swap the new file is complete and the old one untouched
        seen.append((json.loads(open(source).read()), os.path.exists(target)))
        realReplace(source, target)

    monkeypatch.setattr(tools.os, 'replace', replace)
    tools._writeModulesFile()
    assert json.loads(path.read_text()) == {'enabled': ['imcontrol']}
    assert seen == [({'enabled': ['imcontrol']}, False)]
    assert os.listdir(tmp_path) == ['modules.json']            # no temporary file left

    tools._writeModulesFile()                                    # same content: not rewritten
    assert len(seen) == 1

    tools.setEnabledModuleIds(['imcontrol', 'improcess'])
    assert json.loads(path.read_text()) == {'enabled': ['imcontrol', 'improcess'],
                                            'chosen': True}
    assert len(seen) == 2 and seen[1][1] is True


def test_an_unchanged_shipped_modules_file_is_not_taken_for_a_user_edit(tmp_path, monkeypatch):
    from imswitch.imcommon.model import dirtools

    userRoot = tmp_path / 'ImSwitchConfig'
    history = dirtools.loadDefaultsHistory()
    dirtools.syncUserDefaults(dirtools.DataFileDirs.UserDefaults, userRoot, history,
                              trash=lambda p: None)
    path = userRoot / 'config' / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    monkeypatch.setattr(tools, '_modules', tools._readModulesFile())
    tools._writeModulesFile()                                    # what every start does

    report = dirtools.syncUserDefaults(dirtools.DataFileDirs.UserDefaults, userRoot,
                                       history, trash=lambda p: None)
    assert 'config/modules.json' not in report.keptEdited

    tools.setEnabledModuleIds(['imcontrol'])
    assert path.read_text(encoding='utf-8').endswith('}\n')


def test_a_modules_file_rewritten_by_an_older_imswitch_still_gets_updates(tmp_path):
    from imswitch.imcommon.model import dirtools

    userRoot = tmp_path / 'ImSwitchConfig'
    (userRoot / 'config').mkdir(parents=True)
    # What an older ImSwitch left of the first shipped default (imcontrol only).
    (userRoot / 'config' / 'modules.json').write_text(
        json.dumps({'enabled': ['imcontrol']}, indent=4), encoding='utf-8')

    dirtools.syncUserDefaults(dirtools.DataFileDirs.UserDefaults, userRoot,
                              dirtools.loadDefaultsHistory(), trash=lambda p: None)

    enabled = json.loads((userRoot / 'config' / 'modules.json').read_text())['enabled']
    assert enabled == ['imcontrol', 'improcess', 'imscripting']


def test_an_unreadable_modules_file_counts_as_none_and_is_kept_aside(tmp_path, monkeypatch):
    path = tmp_path / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    for broken in ('{"enabled": ["imcontrol", ', '', '{"enabled": "imcontrol"}', '[]'):
        path.write_text(broken, encoding='utf-8')
        assert tools._readModulesFile() is None
        assert (tmp_path / 'modules.json.bad').read_text(encoding='utf-8') == broken

    path.write_text('{"enabled": ["imcontrol"]}', encoding='utf-8')
    assert tools._readModulesFile().enabled == ['imcontrol']


def test_names_that_are_no_module_of_this_imswitch_are_left_out(tmp_path, monkeypatch):
    # Every enabled id is imported at startup. A modules.json from upstream
    # ImSwitch (same user folder) names imreconstruct, which ended the start
    # with ModuleNotFoundError before any window existed.
    path = tmp_path / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    path.write_text(json.dumps({'enabled': [
        'imcontrol', 'imreconstruct', 'im-control', 'demo', 'imcontrol', 'imscripting',
    ]}), encoding='utf-8')

    assert tools._readModulesFile().enabled == ['imcontrol', 'imscripting']
    assert not (tmp_path / 'modules.json.bad').exists()


def test_a_modules_file_that_names_no_module_at_all_counts_as_none(tmp_path, monkeypatch):
    path = tmp_path / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    path.write_text('{"enabled": ["imreconstruct"]}', encoding='utf-8')

    assert tools._readModulesFile() is None
    assert (tmp_path / 'modules.json.bad').exists()


def test_modules_picked_in_imswitch_survive_the_next_defaults_sync(tmp_path, monkeypatch):
    # "Hardware Control only" wrote a file identical to the first shipped
    # default, so the next start's sync replaced it with all three modules.
    from imswitch.imcommon.model import dirtools

    userRoot = tmp_path / 'ImSwitchConfig'
    history = dirtools.loadDefaultsHistory()
    dirtools.syncUserDefaults(dirtools.DataFileDirs.UserDefaults, userRoot, history,
                              trash=lambda p: None)
    path = userRoot / 'config' / 'modules.json'
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    monkeypatch.setattr(tools, '_modules', tools._readModulesFile())

    tools.setEnabledModuleIds(['imcontrol'])
    report = dirtools.syncUserDefaults(dirtools.DataFileDirs.UserDefaults, userRoot,
                                       history, trash=lambda p: None)

    assert 'config/modules.json' not in report.updated
    assert tools._readModulesFile().enabled == ['imcontrol']
