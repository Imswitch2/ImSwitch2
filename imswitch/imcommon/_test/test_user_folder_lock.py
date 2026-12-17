"""One ImSwitch per user folder: the lock is the operating system's, so it is
gone when the holder is, and a failure to take it never stops a start."""
import os
import subprocess
import sys

import pytest

from imswitch.imcommon.model import userfolder


@pytest.fixture(autouse=True)
def _release():
    userfolder.releaseUserFolderLock()
    yield
    userfolder.releaseUserFolderLock()


_HOLDER = ('import sys,time\nfrom imswitch.imcommon.model import userfolder\n'
           'r=userfolder.lockUserFolder(sys.argv[1]);print(r.status,flush=True)\n'
           'time.sleep(60)\n')


def _holder(folder):
    process = subprocess.Popen([sys.executable, '-c', _HOLDER, str(folder)],
                               stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == 'acquired'
    return process


def test_a_second_process_is_told_who_holds_the_folder(tmp_path):
    holder = _holder(tmp_path)
    try:
        result = userfolder.lockUserFolder(str(tmp_path))
        assert result.status == 'held'
        assert result.pid == holder.pid
        assert str(holder.pid) in userfolder.secondInstanceMessage(result.pid, str(tmp_path))
    finally:
        holder.kill()
        holder.wait()


def test_a_killed_holder_leaves_no_stale_lock(tmp_path):
    holder = _holder(tmp_path)
    holder.kill()
    holder.wait()
    assert os.path.exists(tmp_path / userfolder.LOCK_FILE_NAME)
    assert userfolder.lockUserFolder(str(tmp_path)).status == 'acquired'


def test_taking_the_lock_twice_in_one_process_is_fine(tmp_path):
    assert userfolder.lockUserFolder(str(tmp_path)).status == 'acquired'
    assert userfolder.lockUserFolder(str(tmp_path)).status == 'acquired'


def test_a_folder_that_cannot_hold_a_lock_degrades_to_unavailable(tmp_path):
    notAFolder = tmp_path / 'file'
    notAFolder.write_text('x')
    result = userfolder.lockUserFolder(str(notAFolder))
    assert result.status == 'unavailable' and result.error


def test_the_environment_allows_a_second_instance(monkeypatch):
    monkeypatch.delenv(userfolder.ALLOW_SECOND_INSTANCE_ENV, raising=False)
    assert not userfolder.allowSecondInstanceFromEnvironment()
    monkeypatch.setenv(userfolder.ALLOW_SECOND_INSTANCE_ENV, '1')
    assert userfolder.allowSecondInstanceFromEnvironment()


def _guard(monkeypatch, buttonPressed, environment):
    from qtpy import QtWidgets
    from imswitch import __main__ as launcher
    from imswitch.imcommon.view.guitools import dialogtools
    import logging

    monkeypatch.setattr(userfolder, 'lockUserFolder',
                        lambda folder=None: userfolder.LockResult('held', 4242))
    if environment:
        monkeypatch.setenv(userfolder.ALLOW_SECOND_INSTANCE_ENV, '1')
    else:
        monkeypatch.delenv(userfolder.ALLOW_SECOND_INSTANCE_ENV, raising=False)
    asked = []

    class Box:
        def __init__(self, icon, title, text, *args, **kwargs):
            asked.append(text)

        def button(self, which):
            return QtWidgets.QPushButton()

        def exec_(self):
            pass

        def clickedStandardButton(self):
            return buttonPressed

    monkeypatch.setattr(dialogtools, 'TimedMessageBox', Box)
    launcher._guardSecondInstance(logging.getLogger('test'))
    return asked


def test_a_second_instance_is_asked_and_quits_by_default(monkeypatch):
    from qtpy import QtWidgets
    with pytest.raises(SystemExit):
        _guard(monkeypatch, QtWidgets.QMessageBox.Close, environment=False)


def test_a_person_can_start_anyway(monkeypatch):
    from qtpy import QtWidgets
    asked = _guard(monkeypatch, QtWidgets.QMessageBox.Ignore, environment=False)
    assert 'pid 4242' in asked[0] and 'already running' in asked[0]


def test_unattended_runs_start_without_a_dialog(monkeypatch):
    from qtpy import QtWidgets
    assert _guard(monkeypatch, QtWidgets.QMessageBox.Close, environment=True) == []
