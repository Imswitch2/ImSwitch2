"""An unwritable user folder is one readable message, never a traceback: at
start-up ImSwitch goes on reading what is there, and at run time a save is
skipped."""
import errno
import logging
import os
import subprocess
import sys

import pytest

from imswitch.imcommon.model import dirtools, modulesconfigtools, userfolder


@pytest.fixture(autouse=True)
def _fresh_reports():
    userfolder._reported.clear()
    yield
    userfolder._reported.clear()


def _readOnly(*_args, **_kwargs):
    raise OSError(errno.EROFS, 'Read-only file system')


def test_the_message_names_the_folder_the_reason_and_the_consequence(caplog):
    with caplog.at_level(logging.WARNING):
        message = userfolder.reportUnwritable(
            PermissionError(errno.EACCES, 'Permission denied'), 'the options', folder='/x/y')
    assert message.startswith('The user folder /x/y cannot be written (Permission denied); '
                              'settings, logs and recordings defaults will not be saved.')
    assert 'Not saved: the options' in message
    assert len([r for r in caplog.records if 'cannot be written' in r.getMessage()]) == 1


def test_a_later_failure_is_short(caplog):
    error = PermissionError(errno.EACCES, 'Permission denied')
    userfolder.reportUnwritable(error, 'a', folder='/x')
    assert userfolder.reportUnwritable(error, 'b', folder='/x').startswith('Not saved')


def test_which_errors_count_as_unwritable():
    assert userfolder.isWriteError(PermissionError())
    assert userfolder.isWriteError(OSError(errno.ENOSPC, 'No space left'))
    assert not userfolder.isWriteError(OSError(errno.EIO, 'I/O error'))
    assert not userfolder.isWriteError(ValueError())


def test_a_user_folder_that_cannot_be_made_stops_with_one_line(tmp_path):
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    done = subprocess.run([sys.executable, '-m', 'imswitch'], capture_output=True, text=True,
                          env=dict(os.environ, HOME=str(blocker), QT_QPA_PLATFORM='offscreen'),
                          timeout=120)
    assert done.returncode == 1
    assert 'Traceback' not in done.stderr
    assert 'ImSwitch cannot create or use its user folder' in done.stderr


def test_an_existing_folder_that_is_not_writable_is_read_not_synced(monkeypatch, tmp_path,
                                                                  caplog):
    monkeypatch.setattr(dirtools, '_baseUserFilesDir', str(tmp_path))
    monkeypatch.setattr(dirtools, '_userDefaultsSynced', False)
    monkeypatch.setattr(userfolder, 'checkWritable',
                        lambda folder: PermissionError(errno.EACCES, 'Permission denied'))
    monkeypatch.setattr(dirtools, 'syncUserDefaults',
                        lambda *a, **k: pytest.fail('nothing can be copied'))
    with caplog.at_level(logging.WARNING):
        dirtools.initUserFilesIfNeeded()
    assert any('cannot be written (Permission denied)' in r.getMessage()
               for r in caplog.records)


def test_modules_choice_that_cannot_be_saved_is_a_warning(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(modulesconfigtools, '_modulesFilePath', str(tmp_path / 'm.json'))
    monkeypatch.setattr(modulesconfigtools, '_modules',
                        modulesconfigtools._Modules(enabled=['imcontrol']))
    monkeypatch.setattr('builtins.open', _openFailingForWrite())
    with caplog.at_level(logging.WARNING):
        modulesconfigtools._writeModulesFile()
    assert any('cannot be written' in r.getMessage() for r in caplog.records)


def _openFailingForWrite():
    real = open

    def fake(path, mode='r', *a, **k):
        if 'w' in mode:
            _readOnly()
        return real(path, mode, *a, **k)
    return fake


def test_options_that_cannot_be_saved_are_a_warning(monkeypatch, tmp_path, caplog):
    from imswitch.imcontrol.model import configfiletools, setup_patch
    from imswitch.imcontrol.model.Options import Options
    monkeypatch.setattr(configfiletools, '_optionsFilePath', str(tmp_path / 'o.json'))
    monkeypatch.setattr(setup_patch, 'writeTextAtomically', _readOnly)
    with caplog.at_level(logging.WARNING):
        configfiletools._writeOptionsFile(Options(setupFileName='a.json'))
    assert any('Not saved: the options' in r.getMessage() for r in caplog.records)


def test_a_setup_that_cannot_be_saved_is_a_warning(monkeypatch, tmp_path, caplog):
    from imswitch.imcontrol.model import configfiletools, setup_patch
    from imswitch.imcontrol.model.Options import Options
    from imswitch.imcontrol.model.SetupInfo import SetupInfo
    monkeypatch.setattr(configfiletools, 'getSetupFilePath',
                        lambda name, options=None: str(tmp_path / name))
    monkeypatch.setattr(setup_patch, 'writeTextAtomically', _readOnly)
    with caplog.at_level(logging.WARNING):
        configfiletools.saveSetupInfo(Options(setupFileName='a.json'), SetupInfo())
    assert any('cannot be written' in r.getMessage() for r in caplog.records)


def test_a_setup_save_failing_for_another_reason_still_raises(monkeypatch, tmp_path):
    from imswitch.imcontrol.model import configfiletools, setup_patch
    from imswitch.imcontrol.model.Options import Options
    from imswitch.imcontrol.model.SetupInfo import SetupInfo
    monkeypatch.setattr(configfiletools, 'getSetupFilePath',
                        lambda name, options=None: str(tmp_path / name))

    def broken(*a, **k):
        raise OSError(errno.EIO, 'I/O error')
    monkeypatch.setattr(setup_patch, 'writeTextAtomically', broken)
    with pytest.raises(OSError):
        configfiletools.saveSetupInfo(Options(setupFileName='a.json'), SetupInfo())


def test_saving_a_widget_state_on_a_read_only_folder_says_so_and_returns_false(tmp_path, monkeypatch, caplog):
    from imswitch.imcommon.model.WidgetStatePersistence import WidgetStatePersistence

    class _Panel:
        def getComponentState(self):
            return {'a': 1}

        def applyComponentState(self, state, *, applyMode=None):
            return []

    persistence = WidgetStatePersistence()
    persistence._WidgetStatePersistence__stateDirOverride = str(tmp_path)
    persistence.register('Demo', _Panel())
    monkeypatch.setattr('builtins.open', _readOnly)
    with caplog.at_level(logging.WARNING):
        assert persistence.saveWidgetState('Demo', 'default') is False
    assert 'cannot be written' in caplog.text and 'Traceback' not in caplog.text
