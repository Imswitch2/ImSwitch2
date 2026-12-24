"""The three applications of one installation: ImSwitch2, ImSwitch2 ImProcess
(``imswitch --modules improcess``) and ImSwitch2 Config Studio.

``--modules`` chooses the modules for one run, the way ``--setup`` chooses the
setup: modules.json keeps naming what ImSwitch normally starts with. ImProcess
started alone reads no hardware setup, and nothing on that path imports
imcontrol's device managers.
"""

import configparser
import importlib
import json
import os
import subprocess
import sys
import textwrap

import pytest

import imswitch
from imswitch.imcommon.model import launchmodes, modulesconfigtools as tools

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(imswitch.__file__)))
AVAILABLE = ['imcontrol', 'improcess', 'imscripting']


@pytest.fixture(autouse=True)
def _no_modules_for_this_run():
    tools.useModulesForThisRun(None)
    yield
    tools.useModulesForThisRun(None)


@pytest.fixture
def modulesFile(tmp_path, monkeypatch):
    """ modules.json in a temporary folder, naming all three modules; any
    attempt to replace it fails the test. """
    path = tmp_path / 'modules.json'
    text = tools._Modules(enabled=list(AVAILABLE)).to_json(indent=4)
    path.write_text(text)
    monkeypatch.setattr(tools, '_modulesFilePath', str(path))
    monkeypatch.setattr(tools, '_modules', tools._Modules(enabled=list(AVAILABLE)))
    return path, text


# ── Which modules --modules names ─────────────────────────────────────────
@pytest.mark.parametrize('value, expected', [
    ('improcess', ['improcess']),
    (' ImProcess ', ['improcess']),
    ('imcontrol,improcess', ['imcontrol', 'improcess']),
    ('improcess, imcontrol', ['improcess', 'imcontrol']),
    ('improcess,improcess,', ['improcess']),
])
def test_modules_are_a_comma_separated_list_of_ids(value, expected):
    assert tools.resolveModulesArgument(value, AVAILABLE) == expected


@pytest.mark.parametrize('value', ['nope', 'improcess,nope', '', ' , '])
def test_an_unknown_or_empty_module_list_is_refused_naming_the_modules(value):
    with pytest.raises(ValueError, match='imcontrol, improcess, imscripting'):
        tools.resolveModulesArgument(value, AVAILABLE)


def test_the_real_modules_are_what_it_checks_against():
    assert tools.resolveModulesArgument('improcess') == ['improcess']
    with pytest.raises(ValueError):
        tools.resolveModulesArgument('imswitch')


# ── For this run only ─────────────────────────────────────────────────────
def test_modules_for_this_run_leave_modules_json_as_it_is(modulesFile, monkeypatch):
    path, text = modulesFile
    monkeypatch.setattr(tools.os, 'replace',
                        lambda *a: pytest.fail('modules.json was rewritten'))

    tools.useModulesForThisRun(['improcess'])

    assert tools.getEnabledModuleIds() == ['improcess']
    assert tools.modulesForThisRun() == ['improcess']
    assert tools.getSavedModuleIds() == AVAILABLE
    tools._writeModulesFile()                       # what an import does: a no-op
    assert path.read_text() == text


def test_a_module_choice_is_saved_and_the_restart_drops_modules(modulesFile, monkeypatch):
    path, _ = modulesFile
    tools.useModulesForThisRun(['improcess'])
    tools.setEnabledModuleIds(['imcontrol', 'improcess'])
    assert json.loads(path.read_text()) == {'enabled': ['imcontrol', 'improcess'],
                                            'chosen': True}
    assert tools.getEnabledModuleIds() == ['improcess']     # until this run ends

    monkeypatch.setattr(sys, 'argv', ['imswitch', '--debug', '--modules', 'improcess',
                                      '--scale', '0.8', '--modules=improcess'])
    assert tools.restartArgumentsForModuleChoice() == ['--debug', '--scale', '0.8']


# ── imswitch's command line ───────────────────────────────────────────────
class _Started(Exception):
    pass


@pytest.fixture
def launcher(modulesFile, monkeypatch):
    """ imswitch.__main__.main() up to the point it makes the application;
    returns (identity, modules) it would start with. """
    import imswitch.__main__ as launcher

    seen = {}

    def prepareApp(scale=None, identity=None):
        seen['identity'] = identity
        seen['modules'] = tools.getEnabledModuleIds()
        raise _Started

    monkeypatch.setattr(launcher, 'prepareApp', prepareApp)
    monkeypatch.setattr(launcher, 'attachLogFile', lambda *a, **k: None)
    monkeypatch.setattr(tools.os, 'replace',
                        lambda *a: pytest.fail('modules.json was rewritten'))

    def run(*arguments):
        monkeypatch.setattr(sys, 'argv', ['imswitch', *arguments])
        with pytest.raises(_Started):
            launcher.main()
        return seen['identity'], seen['modules']

    return run


def test_improcess_alone_starts_as_the_improcess_application(launcher, modulesFile):
    path, text = modulesFile
    identity, modules = launcher('--modules', 'improcess')
    assert modules == ['improcess']
    assert identity == launchmodes.IMPROCESS
    assert identity.appUserModelId == 'ImSwitch2.ImProcess'
    assert identity.iconName == 'improcess_icon'
    assert path.read_text() == text


def test_without_modules_the_saved_modules_start_as_imswitch(launcher):
    identity, modules = launcher()
    assert modules == AVAILABLE
    assert identity == launchmodes.IMSWITCH


def test_several_modules_start_as_imswitch(launcher):
    identity, modules = launcher('--modules=improcess,imscripting')
    assert modules == ['improcess', 'imscripting']
    assert identity == launchmodes.IMSWITCH


@pytest.mark.parametrize('arguments', [
    ['--modules', 'nope'],
    ['--modules', 'improcess', '--setup', 'x'],
    ['--modules', 'improcess', '--demo', 'sted'],
])
def test_bad_module_choices_stop_before_anything_starts(launcher, monkeypatch, arguments):
    import imswitch.__main__ as launcherModule
    monkeypatch.setattr(sys, 'argv', ['imswitch', *arguments])
    with pytest.raises(SystemExit) as stop:
        launcherModule.main()
    assert stop.value.code == 2


def test_imswitch_improcess_adds_modules_unless_given(monkeypatch):
    import imswitch.__main__ as launcher

    seen = []
    monkeypatch.setattr(launcher, 'main', lambda: seen.append(list(sys.argv[1:])))
    monkeypatch.setattr(sys, 'argv', ['imswitch-improcess', '--debug'])
    launcher.mainImProcess()
    monkeypatch.setattr(sys, 'argv', ['imswitch-improcess', '--modules=improcess,imscripting'])
    launcher.mainImProcess()
    assert seen == [['--modules', 'improcess', '--debug'],
                    ['--modules=improcess,imscripting']]


# ── The executables and console scripts ───────────────────────────────────
@pytest.mark.parametrize('path, mode', [
    (r'C:\Program Files\ImSwitch2\ImSwitch2.exe', launchmodes.MODE_IMSWITCH),
    (r'C:\Program Files\ImSwitch2\ImSwitch2-ImProcess.exe', launchmodes.MODE_IMPROCESS),
    (r'C:\Program Files\ImSwitch2\imswitch2-configstudio.EXE', launchmodes.MODE_CONFIG_STUDIO),
    ('/Applications/ImSwitch2.app/Contents/MacOS/ImSwitch2', launchmodes.MODE_IMSWITCH),
    ('/usr/bin/python3', launchmodes.MODE_IMSWITCH),
])
def test_the_bundle_executable_name_picks_the_application(path, mode):
    assert launchmodes.launchModeForExecutable(path.replace('\\', os.sep)) == mode


def test_the_console_scripts_resolve():
    config = configparser.ConfigParser()
    config.read(os.path.join(REPO_ROOT, 'setup.cfg'))
    scripts = dict(
        line.split('=', 1) for line in
        config['options.entry_points']['console_scripts'].strip().splitlines()
    )
    scripts = {name.strip(): target.strip() for name, target in scripts.items()}
    assert set(scripts) == {'imswitch', 'imswitch-demo', 'imswitch-improcess',
                            'imswitch-config-studio', 'imswitch-monalisa-dlls'}
    for name, target in scripts.items():
        moduleName, attribute = target.split(':')
        assert callable(getattr(importlib.import_module(moduleName), attribute)), name


def test_the_config_studio_script_is_the_editor_with_its_folder_argument(monkeypatch):
    import imswitch.__main__ as launcher
    from imswitch.imcontrol.view.configeditor import editor

    seen = []
    monkeypatch.setattr(editor, 'main', lambda: seen.append(list(sys.argv)))
    monkeypatch.setattr(sys, 'argv', ['imswitch-config-studio', '/some/folder'])
    launcher.mainConfigStudio()
    assert seen == [['imswitch-config-studio', '/some/folder']]


def test_python_m_imswitch_config_is_the_config_studio_too(monkeypatch):
    import runpy

    from imswitch.imcontrol.view.configeditor import editor

    seen = []
    monkeypatch.setattr(editor, 'main', lambda: seen.append(list(sys.argv)))
    monkeypatch.setattr(sys, 'argv', ['config.py', '/some/folder'])
    runpy.run_module('imswitch.config', run_name='__main__')
    assert seen == [['config.py', '/some/folder']]


def test_each_application_has_its_own_icon(qapp):
    from imswitch.imcommon.view.guitools import stylesheet

    def key(icon):
        return icon.pixmap(64, 64).toImage()

    for identity in (launchmodes.IMSWITCH, launchmodes.IMPROCESS, launchmodes.CONFIG_STUDIO):
        assert not stylesheet._dataIcon(identity.iconName).isNull(), identity
    assert len({launchmodes.IMSWITCH.appUserModelId, launchmodes.IMPROCESS.appUserModelId,
                launchmodes.CONFIG_STUDIO.appUserModelId}) == 3
    assert key(stylesheet.improcessAppIcon()) != key(stylesheet.applicationIcon())

    before = qapp.windowIcon()
    try:
        stylesheet.applyApplicationIcon(qapp, launchmodes.IMPROCESS.iconName)
        assert key(qapp.windowIcon()) == key(stylesheet.improcessAppIcon())
        qapp.setWindowIcon(stylesheet.configEditorIcon())   # as napari would
        assert key(qapp.windowIcon()) == key(stylesheet.improcessAppIcon())
    finally:
        stylesheet._applicationIconName = 'icon'
        try:
            del qapp.setWindowIcon
            del qapp._imswitchIconPinned
        except AttributeError:
            pass
        qapp.setWindowIcon(before)


# ── ImProcess alone reads no hardware setup ───────────────────────────────
def test_improcess_alone_does_not_touch_imcontrol(tmp_path):
    """ In a fresh interpreter, since other tests import imcontrol: the setup
    reading of ImProcess and the ImProcess package, controller and view load
    without importing imswitch.imcontrol at all. """
    script = textwrap.dedent('''
        import sys
        from imswitch.imcommon.model import modulesconfigtools
        modulesconfigtools.useModulesForThisRun(['improcess'])
        from imswitch.improcess.model import processing_config as pc
        assert pc.hardware_setup_excluded()
        assert pc.load_processing_setup() == ({}, None)
        assert pc.selected_setup_path() is None
        import imswitch.improcess
        import imswitch.improcess.controller
        import imswitch.improcess.view
        leaked = sorted(m for m in sys.modules if m.startswith('imswitch.imcontrol'))
        assert not leaked, leaked
        print('ok')
    ''')
    environment = dict(os.environ, PYTHONPATH=REPO_ROOT + os.pathsep
                       + os.environ.get('PYTHONPATH', ''))
    result = subprocess.run([sys.executable, '-c', script], capture_output=True,
                            text=True, timeout=240, env=environment, cwd=str(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'ok' in result.stdout


def test_improcess_alone_still_takes_the_memory_limits(tmp_path, monkeypatch):
    from imswitch.imcommon.model import dirtools, memory_limits
    from imswitch.improcess.model import processing_config as pc

    (tmp_path / 'imcontrol_options.json').write_text(
        json.dumps({'setupFileName': 'x.json', 'memory': {'processingWorkingSetMB': 64}}))
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(tmp_path))
    tools.useModulesForThisRun(['improcess'])
    try:
        assert pc.load_processing_setup() == ({}, None)
        limits = {name: memory_limits.configuredBytes(name)
                  for name in memory_limits.SETTING_FIELDS}
        assert 64 * 1024 * 1024 in limits.values()
    finally:
        memory_limits.configure(None)


def test_a_run_with_imcontrol_still_reads_the_setup():
    from imswitch.improcess.model import processing_config as pc

    tools.useModulesForThisRun(['imcontrol', 'improcess'])
    assert not pc.hardware_setup_excluded()
    tools.useModulesForThisRun(None)
    assert not pc.hardware_setup_excluded()


def test_module_discovery_does_not_import_plain_files_next_to_the_modules(monkeypatch):
    """A packaged application has no pytest; the test files that sit next to
    the module packages must not be imported to list the modules."""
    import builtins
    import sys

    from imswitch.imcommon.model import modulesconfigtools

    for name in ('imswitch.test_no_hardware_profile', 'imswitch.test_no_hardware_ui_smoke'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    realImport = builtins.__import__

    def importWithoutPytest(name, *args, **kwargs):
        if name == 'pytest' and sys._getframe(1).f_globals.get('__name__', '').startswith(
                'imswitch.test_'):
            raise ModuleNotFoundError("No module named 'pytest'")
        return realImport(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', importWithoutPytest)

    modules = modulesconfigtools.getAvailableModules()

    assert {'imcontrol', 'improcess', 'imscripting'} <= set(modules)
    assert 'imswitch.test_no_hardware_profile' not in sys.modules
