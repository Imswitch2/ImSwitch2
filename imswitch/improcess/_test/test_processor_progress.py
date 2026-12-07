"""The worker's structured-progress callback is isolated to its active run."""
from imswitch.imcommon.model import CancelToken, checkpoint
from imswitch.improcess.processors import execution


def test_progress_callback_only_applies_inside_its_run(monkeypatch):
    events = []
    execution.report_progress('not-running')

    def fake_run(processor, inputs, params, logger):
        execution.report_progress({'stage': 'inference', 'completed': 1, 'total': 1})
        return ['prediction'], []

    monkeypatch.setattr(execution, 'run_processor', fake_run)
    outcome = execution.execute_run(
        object(), [], {}, object(), token=CancelToken(), on_progress=events.append,
    )
    assert outcome.results == ['prediction'] and not outcome.cancelled
    assert events == [{'stage': 'inference', 'completed': 1, 'total': 1}]
    execution.report_progress('not-running-either')
    assert len(events) == 1


def test_cooperative_cancellation_discards_all_outputs(monkeypatch):
    token = CancelToken()
    events = []

    def fake_run(processor, inputs, params, logger):
        execution.report_progress('first-step')
        token.requestStop()
        checkpoint()
        return ['must-not-publish'], []

    monkeypatch.setattr(execution, 'run_processor', fake_run)
    outcome = execution.execute_run(
        object(), [], {}, object(), token=token, on_progress=events.append,
    )
    assert outcome.cancelled and not outcome.results
    assert events == ['first-step']



def test_preview_and_structured_progress_coexist(monkeypatch):
    from types import SimpleNamespace
    events = []
    params = {"gain": 1}

    def apply(source, copied):
        copied["gain"] = 2
        execution.report_progress("preview-only")
        return source

    source = object()
    preview = execution.execute_preview(SimpleNamespace(apply=apply), [source], params, None)
    assert preview.results == [source] and params == {"gain": 1}
    assert not events

    def run(*args, **kwargs):
        execution.report_progress("run")
        return [source], []

    monkeypatch.setattr(execution, "run_processor", run)
    outcome = execution.execute_run(object(), [source], {}, None, on_progress=events.append)
    assert outcome.results == [source] and events == ["run"]
