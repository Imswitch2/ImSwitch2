"""ImControl's after-recording action "open in ImProcess" reaches ImProcess.

The path travels on the module channel (``sigOpenInImProcess``);
``ImProcessMainController`` opens it with the same method File > Quick load
data uses once its dialog has chosen the files (``FileIOController.quickLoadPaths``),
and says in the status bar what happened. The ImProcess side is a stub here:
building the real window needs a display, and the Quick Load routing has its own tests.
"""
from types import SimpleNamespace
from unittest.mock import Mock

from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.improcess.controller.FileIOController import FileIOController
from imswitch.improcess.controller.ImProcessMainController import ImProcessMainController


def _stub():
    stub = SimpleNamespace()
    stub._ImProcessMainController__commChannel = Mock()
    stub._ImProcessMainController__logger = Mock()
    stub.mainViewController = SimpleNamespace(fileIOController=Mock())
    return stub, ImProcessMainController._onOpenInImProcess.__get__(stub)


def test_the_module_channel_carries_the_paths():
    channel = ModuleCommunicationChannel()
    seen = []
    channel.sigOpenInImProcess.connect(seen.append)
    channel.sigOpenInImProcess.emit(['/data/a.h5'])
    assert seen == [['/data/a.h5']]


def test_the_files_are_opened_the_way_quick_load_opens_them():
    stub, handler = _stub()
    handler(['/data/a.h5', '/data/b.zarr'])
    stub.mainViewController.fileIOController.quickLoadPaths.assert_called_once_with(
        ['/data/a.h5', '/data/b.zarr'])
    message = stub._ImProcessMainController__commChannel.sigStatusMessage.emit.call_args.args[0]
    assert 'Opened 2' in message


def test_quick_load_data_is_quick_load_paths_after_the_dialog():
    file_io = Mock(spec=FileIOController)
    file_io._requestQuickLoadPaths.return_value = ['/picked/x.h5']
    FileIOController.quickLoadData(file_io)
    file_io.quickLoadPaths.assert_called_once_with(['/picked/x.h5'])


def test_a_failed_open_is_said_in_the_status_bar_not_raised():
    stub, handler = _stub()
    stub.mainViewController.fileIOController.quickLoadPaths.side_effect = OSError('gone')
    handler(['/data/a.h5'])
    message = stub._ImProcessMainController__commChannel.sigStatusMessage.emit.call_args.args[0]
    assert 'Could not open 1' in message and 'gone' in message
    stub._ImProcessMainController__logger.error.assert_called_once()


def test_nothing_happens_for_no_paths():
    stub, handler = _stub()
    handler([])
    assert not stub.mainViewController.fileIOController.quickLoadPaths.called
