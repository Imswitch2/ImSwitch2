"""The file watcher only reacts to the end of the script it started, and only
removes the file when that script completed."""
import logging
from unittest import mock

from imswitch.imcontrol.controller.controllers.WatcherController import WatcherController


class _Widget:
    def __init__(self, path):
        self.path = path

    def updateFileList(self):
        pass


class _Channel:
    def __init__(self):
        self.ran = []

    def runScript(self, text):
        self.ran.append(text)


def _watcher(tmp_path):
    w = WatcherController.__new__(WatcherController)
    w._widget = _Widget(str(tmp_path))
    w._commChannel = _Channel()
    w._logger = logging.getLogger('test')
    w.execution = False
    w.toExecute = []
    w.current = []
    w.t0 = None
    w.watcher = mock.Mock()
    return w


def test_script_end_from_the_editor_is_ignored_after_the_watched_file_finished(tmp_path):
    w = _watcher(tmp_path)
    (tmp_path / 'exp1.py').write_text('x = 1')
    w.toExecute = ['exp1.py']
    w.runNextFile()
    w.executionFinished(True)
    assert not (tmp_path / 'exp1.py').exists()

    w.executionFinished(True)  # an editor run ends: nothing to do, nothing raised

    assert w.watcher.addToLog.call_count == 1


def test_script_end_on_a_watcher_that_never_ran_anything_is_ignored(tmp_path):
    w = _watcher(tmp_path)
    w.executionFinished(True)
    w.watcher.addToLog.assert_not_called()


def test_cancelled_watched_experiment_stays_in_the_folder_and_is_not_logged(tmp_path):
    w = _watcher(tmp_path)
    (tmp_path / 'expA.py').write_text('long experiment')
    (tmp_path / 'expB.py').write_text('next experiment')
    w.toExecute = ['expB.py', 'expA.py']
    w.runNextFile()
    assert w._commChannel.ran == ['long experiment']

    w.executionFinished(False)

    assert (tmp_path / 'expA.py').exists()
    w.watcher.addToLog.assert_not_called()
    assert w._commChannel.ran == ['long experiment']  # the next one did not start
