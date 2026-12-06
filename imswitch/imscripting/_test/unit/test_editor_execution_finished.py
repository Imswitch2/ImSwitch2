"""EditorController forwards a finished run to the module-level signal, which
carries no payload (rig regression: 'signal has 0 argument(s) but 1
provided' on every script end)."""
from types import SimpleNamespace

from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imscripting.controller.EditorController import EditorController
from imswitch.imscripting.model import ScriptRunResult


def test_execution_finished_is_forwarded_without_arguments(qtbot):
    channel = ModuleCommunicationChannel()
    received = []
    channel.sigExecutionFinished.connect(lambda *args: received.append(args))
    ctrl = EditorController.__new__(EditorController)
    ctrl._moduleCommChannel = channel
    stopping, running = [], []
    ctrl._widget = SimpleNamespace(setStopping=stopping.append, setRunning=running.append)
    ctrl.scriptExecutor = SimpleNamespace(isBusy=lambda: False)

    ctrl._onExecutionFinished(ScriptRunResult())

    assert received == [()]
    assert stopping == [False]
    assert running == [False]      # Reset session is available again


def test_execution_finished_reports_whether_the_run_succeeded(qtbot):
    channel = ModuleCommunicationChannel()
    ended = []
    channel.sigScriptRunEnded.connect(ended.append)
    ctrl = EditorController.__new__(EditorController)
    ctrl._moduleCommChannel = channel
    ctrl._widget = SimpleNamespace(setStopping=lambda _: None, setRunning=lambda _: None)
    ctrl.scriptExecutor = SimpleNamespace(isBusy=lambda: False)
    ok, cancelled = ScriptRunResult(), ScriptRunResult()
    ok.mark_started()
    ok.mark_succeeded()
    cancelled.mark_started()
    cancelled.mark_cancelled()

    ctrl._onExecutionFinished(ok)
    ctrl._onExecutionFinished(cancelled)

    assert ended == [True, False]
