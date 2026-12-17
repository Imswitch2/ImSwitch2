"""The after-recording runner: which actions run for which files, and how a
refusal is reported. Qt-free; the copy worker is real, on real files."""
import os
import threading
import time

from imswitch.imcontrol.model import recording_actions as ra
from imswitch.imcontrol.model import recording_copy as rc
from imswitch.imcontrol.model.recording_action_runner import ActionRunner
from imswitch.imcontrol.model.recording_copy import CopyJob, CopyQueue


def _files(tmp_path, *names, kind=ra.FILES_RECORDING):
    paths = []
    for name in names:
        path = tmp_path / 'data' / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(os.urandom(2000))
        paths.append(str(path))
    return ra.FilesWritten(paths=tuple(paths), kind=kind, detectors=('CAM',), saveFormat='hdf5')


class _Rig:
    def __init__(self, tmp_path, actions, problems=()):
        self.reports = []
        self.runner = ActionRunner(
            loadActions=lambda: ra.LoadResult(list(actions), list(problems)),
            setup='My Rig.json', report=lambda level, text: self.reports.append((level, text)))

    def errors(self):
        return [text for level, text in self.reports if level == 'error']


def test_a_copy_action_copies_every_file_in_a_dated_setup_folder_and_reports(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY,
                                     destination=str(tmp_path / 'nas' / '{setup}' / '{date}'))
    rig = _Rig(tmp_path, [action])
    record = _files(tmp_path, 'a.h5', 'b.h5')
    rig.runner.onFilesWritten(record)
    assert rig.runner._copy.waitUntilIdle(20)
    folder = tmp_path / 'nas' / 'My_Rig' / ra.expandDestination('{date}')
    assert sorted(os.listdir(folder)) == ['a.h5', 'b.h5']
    assert [level for level, _ in rig.reports] == ['info', 'info']
    assert 'verified' in rig.reports[0][1]
    assert all(os.path.exists(p) for p in record.paths)


def test_disabled_actions_and_other_kinds_of_files_are_skipped(tmp_path):
    off = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'off'), enabled=False)
    snapsOnly = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'snaps'),
                                        appliesTo=ra.APPLIES_SNAPS)
    rig = _Rig(tmp_path, [off, snapsOnly])
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner._copy.waitUntilIdle(5)
    assert not (tmp_path / 'off').exists() and not (tmp_path / 'snaps').exists()
    assert rig.reports == []
    rig.runner.onFilesWritten(_files(tmp_path, 's.h5', kind=ra.FILES_SNAP))
    rig.runner._copy.waitUntilIdle(20)
    assert os.listdir(tmp_path / 'snaps') == ['s.h5']


def test_an_action_that_cannot_run_is_reported_once_per_reason_not_dropped(tmp_path):
    bad = [ra.AfterRecordingAction(kind='upload_to_moon'),
           ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(tmp_path / 'missing.py')),
           ra.AfterRecordingAction(kind=ra.KIND_COPY, destination='')]
    rig = _Rig(tmp_path, bad, problems=['The file is odd.'])
    for _ in range(2):
        rig.runner.onFilesWritten(_files(tmp_path, 'x.h5'))
    texts = rig.errors()
    assert len(texts) == 4  # the three actions and the file problem, each once
    assert any('upload_to_moon' in t for t in texts)
    assert any('missing.py' in t and 'does not exist' in t for t in texts)
    assert any('no destination' in t for t in texts)
    assert 'The file is odd.' in texts


def test_a_refused_overwrite_is_an_error_report(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'))
    rig = _Rig(tmp_path, [action])
    (tmp_path / 'nas').mkdir()
    (tmp_path / 'nas' / 'a.h5').write_text('older')
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner._copy.waitUntilIdle(10)
    assert rig.errors() and 'already exists' in rig.errors()[0]
    assert (tmp_path / 'nas' / 'a.h5').read_text() == 'older'


def test_the_files_of_a_lapse_are_copied_in_the_order_they_were_written(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'))
    rig = _Rig(tmp_path, [action])
    names = [f't{i:02d}.h5' for i in range(8)]
    for name in names:  # one timepoint after the other, as a lapse announces them
        rig.runner.onFilesWritten(_files(tmp_path, name))
    assert rig.runner._copy.waitUntilIdle(30)
    copied = [text.split()[1] for _, text in rig.reports]
    assert copied == names


def test_closing_reports_the_copies_that_were_not_made(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'))
    rig = _Rig(tmp_path, [action])
    rig.runner.beginClose()
    rig.runner.onFilesWritten(_files(tmp_path, 'late.h5'))  # after closing: taken by nobody
    assert rig.runner.copyPending() == [] and not (tmp_path / 'nas').exists()


def test_open_in_improcess_hands_the_paths_over_and_reports_once_when_improcess_is_absent(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS)
    opened = []
    loaded = []
    reports = []

    def openInImProcess(paths):
        opened.append(paths)
        return bool(loaded)

    runner = ActionRunner(
        loadActions=lambda: ra.LoadResult([action]), setup=None,
        report=lambda level, text: reports.append((level, text)), openInImProcess=openInImProcess)
    record = _files(tmp_path, 'a.h5', 'b.h5')
    runner.onFilesWritten(record)
    runner.onFilesWritten(record)
    assert len(reports) == 1 and reports[0][0] == 'warning' and 'not loaded' in reports[0][1]
    loaded.append(True)  # ImProcess loaded now
    runner.onFilesWritten(record)
    assert opened[-1] == list(record.paths) and len(reports) == 1


# -- scripts are held while anything acquires -------------------------------------------------


class _ScriptRig:
    """A runner with a script action, a switchable busy state and a log of
    the script runs it asked for."""

    def __init__(self, tmp_path):
        self.script = tmp_path / 'analyse.py'
        self.script.write_text('pass\n')
        self.busy = None
        self.runs = []
        self.reports = []
        self.immediate = None  # (ok, detail) to finish a run before the request returns
        action = ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(self.script))
        self.runner = ActionRunner(
            loadActions=lambda: ra.LoadResult([action]), setup=None,
            report=lambda level, text: self.reports.append((level, text)),
            runScript=self._run, isBusy=lambda: self.busy)

    def _run(self, path, inputs, requestId):
        self.runs.append((path, inputs, requestId))
        if self.immediate is not None:
            self.runner.scriptFinished(requestId, *self.immediate)

    def finishLast(self, ok=True, detail=''):
        self.runner.scriptFinished(self.runs[-1][2], ok, detail)


def test_a_script_is_held_while_busy_and_released_after_with_paths_and_kind(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the running recording'
    record = _files(tmp_path, 'a.h5', 'b.h5')
    rig.runner.onFilesWritten(record)
    rig.runner.releaseHeld()
    assert rig.runs == [] and rig.runner.heldScripts() == 1
    assert [text for _, text in rig.reports if 'held until the running recording' in text]
    rig.busy = None
    rig.runner.releaseHeld()
    (path, inputs, _), = rig.runs
    assert path == str(rig.script)
    assert inputs == {'paths': list(record.paths), 'kind': 'recording'}
    assert rig.runner.heldScripts() == 0


def test_scripts_never_run_between_lapse_timepoints_and_then_run_once_with_every_path_in_order(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the lapse'
    records = [_files(tmp_path, f't{i}.h5') for i in range(3)]
    for record in records:  # the lapse announces one timepoint after the other
        rig.runner.onFilesWritten(record)
        rig.runner.releaseHeld()
        assert rig.runs == []  # not between timepoints
    assert rig.runner.heldScripts() == 1  # merged: one run per (action, kind)
    rig.busy = None  # the lapse has ended
    rig.runner.releaseHeld()
    assert len(rig.runs) == 1
    assert rig.runs[0][1]['paths'] == [p for r in records for p in r.paths]  # may span acquisitions
    rig.runner.releaseHeld()
    assert len(rig.runs) == 1  # not again while it runs
    rig.finishLast()
    assert rig.runner.heldScripts() == 0 and len(rig.runs) == 1


def test_runs_of_different_kinds_of_files_are_not_merged_and_start_one_at_a_time(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the lapse'
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner.onFilesWritten(_files(tmp_path, 's.h5', kind=ra.FILES_SNAP))
    rig.runner.onFilesWritten(_files(tmp_path, 'b.h5'))
    assert rig.runner.heldScripts() == 2
    rig.busy = None
    rig.runner.releaseHeld()
    assert len(rig.runs) == 1 and rig.runs[0][1]['kind'] == 'recording'
    assert [os.path.basename(p) for p in rig.runs[0][1]['paths']] == ['a.h5', 'b.h5']
    rig.finishLast()
    assert len(rig.runs) == 2 and rig.runs[1][1]['kind'] == 'snap'


def test_a_failed_merged_run_names_every_path(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the lapse'
    for name in ('a.h5', 'b.h5', 'c.h5'):
        rig.runner.onFilesWritten(_files(tmp_path, name))
    rig.busy = None
    rig.runner.releaseHeld()
    rig.finishLast(False, 'boom')
    error = [t for level, t in rig.reports if level == 'error'][0]
    assert 'boom' in error and all(n in error for n in ('a.h5', 'b.h5', 'c.h5'))


def test_a_script_started_by_an_acquisition_that_begins_meanwhile_waits_again(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the running recording'
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner.onFilesWritten(_files(tmp_path, 'b.h5', kind=ra.FILES_SNAP))
    rig.busy = None
    rig.runner.releaseHeld()
    assert len(rig.runs) == 1
    rig.busy = 'the running scan'  # the next acquisition starts while script 1 runs
    rig.finishLast()
    assert len(rig.runs) == 1 and rig.runner.heldScripts() == 1


def test_a_refused_or_failed_run_is_reported_and_does_not_block_the_queue(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.immediate = (False, 'Another script is running; stop it first.')
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner.onFilesWritten(_files(tmp_path, 'b.h5'))
    assert len(rig.runs) == 2
    errors = [text for level, text in rig.reports if level == 'error']
    assert len(errors) == 2 and 'Another script is running' in errors[0]


def test_a_script_that_vanished_while_held_is_reported_and_the_next_one_runs(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the running recording'
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.script.unlink()
    rig.busy = None
    rig.runner.releaseHeld()
    assert rig.runs == []
    assert any('does not exist' in text for level, text in rig.reports if level == 'error')


def _copyOpenRunner(tmp_path, busy, **copyFlags):
    reports, opened = [], []
    actions = [ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'), **copyFlags),
               ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS)]
    state = {'busy': busy}
    runner = ActionRunner(
        loadActions=lambda: ra.LoadResult(actions), setup=None,
        report=lambda level, text: reports.append((level, text)),
        openInImProcess=lambda paths: opened.append(paths) or True,
        isBusy=lambda: state['busy'])
    return runner, state, reports, opened


def test_copies_and_opening_are_held_while_busy_and_merged_then_released(tmp_path):
    runner, state, reports, opened = _copyOpenRunner(tmp_path, 'the running lapse')
    for name in ('a.h5', 'b.h5'):
        runner.onFilesWritten(_files(tmp_path, name))
    assert runner._copy.waitUntilIdle(1) and not (tmp_path / 'nas').exists()
    assert opened == [] and runner.heldCount() == 2  # one copy entry, one open entry
    assert any('held until the running lapse' in t and 'copy job' in t for _l, t in reports)
    state['busy'] = None
    runner.releaseHeld()
    assert runner._copy.waitUntilIdle(20)
    assert sorted(os.listdir(tmp_path / 'nas')) == ['a.h5', 'b.h5']
    assert len(opened) == 1 and [os.path.basename(p) for p in opened[0]] == ['a.h5', 'b.h5']
    assert runner.heldCount() == 0


def test_a_copy_that_opts_in_runs_while_acquiring(tmp_path):
    runner, _state, _reports, opened = _copyOpenRunner(tmp_path, 'the running lapse', copyWhileAcquiring=True)
    runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    assert runner._copy.waitUntilIdle(20)
    assert os.listdir(tmp_path / 'nas') == ['a.h5'] and opened == []  # opening still waits


def test_a_merged_open_of_many_files_opens_the_last_twenty_and_says_how_many_were_not(tmp_path):
    runner, state, reports, opened = _copyOpenRunner(tmp_path, 'the running lapse')
    runner._loadActions = lambda: ra.LoadResult([ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS)])
    names = [f't{i:02d}.h5' for i in range(25)]
    for name in names:
        runner.onFilesWritten(_files(tmp_path, name))
    state['busy'] = None
    runner.releaseHeld()
    assert len(opened) == 1 and [os.path.basename(p) for p in opened[0]] == names[-20:]
    assert any('5 earlier file(s) were not opened' in t for _l, t in reports)


def test_held_copies_are_queued_at_close_when_the_instrument_is_idle_and_reported_when_not(tmp_path):
    runner, state, reports, _opened = _copyOpenRunner(tmp_path, 'the running lapse')
    runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    state['busy'] = None
    runner.beginClose()
    assert runner._copy.waitUntilIdle(20) and os.listdir(tmp_path / 'nas') == ['a.h5']
    busy, bstate, breports, _ = _copyOpenRunner(tmp_path / 'b', 'the running lapse')
    (tmp_path / 'b').mkdir()
    busy.onFilesWritten(_files(tmp_path / 'b', 'x.h5'))
    busy.beginClose()
    assert any('closed before 1 copy job' in t and 'x.h5' in t for _l, t in breports)


def test_closing_drops_held_scripts_and_says_so(tmp_path):
    rig = _ScriptRig(tmp_path)
    rig.busy = 'the running recording'
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    rig.runner.beginClose()
    assert rig.runner.heldScripts() == 0
    assert any('closed before 1 script run' in text for _, text in rig.reports)
    rig.busy = None
    rig.runner.releaseHeld()
    assert rig.runs == []


# -- scripts: our own hook's files, the missing module, the repeated hold message -----------------


def _scriptRunner(tmp_path, reports, **kwargs):
    script = tmp_path / 'hook.py'
    script.write_text('pass\n')
    actions = [ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script))]
    return ActionRunner(loadActions=lambda: ra.LoadResult(actions), setup='s.json',
                        report=lambda level, text: reports.append((level, text)), **kwargs)


def test_a_hook_scripts_own_files_do_not_retrigger_it(tmp_path):
    reports, runs = [], []
    runner = None

    def runScript(path, inputs, requestId):
        runs.append(requestId)
        # the script takes a reference snap -> RecordingManager announces it
        runner.onFilesWritten(ra.FilesWritten(paths=(str(tmp_path / f'ref{len(runs)}.h5'),),
                                              kind=ra.FILES_SNAP))

    runner = _scriptRunner(tmp_path, reports, runScript=runScript)
    runner.onFilesWritten(ra.FilesWritten(paths=(str(tmp_path / 'rec.h5'),)))
    for _ in range(5):
        runner.scriptFinished(runs[-1], True)
    assert len(runs) == 1, f'the hook ran {len(runs)} times on its own output (unbounded loop)'
    skipped = [text for _level, text in reports if 'not run' in text and 'script was running' in text]
    assert skipped
    # a recording the USER started meanwhile looks the same: nothing claims who wrote it
    assert not any('written by' in text for _level, text in reports)
    # after it has ended, files are announced as usual
    runner.onFilesWritten(ra.FilesWritten(paths=(str(tmp_path / 'next.h5'),)))
    assert len(runs) == 2


def test_the_hold_is_said_again_every_minute_not_every_poll(tmp_path):
    reports, now = [], [1000.0]
    runner = _scriptRunner(tmp_path, reports, runScript=lambda *a: None,
                           isBusy=lambda: 'the running scan', clock=lambda: now[0])
    runner.onFilesWritten(ra.FilesWritten(paths=('/x/a.h5',)))
    for _ in range(5):
        runner.releaseHeld()
    held = lambda: [t for _l, t in reports if 'held until the running scan' in t]  # noqa: E731
    assert len(held()) == 1
    now[0] += 61
    runner.releaseHeld()
    runner.releaseHeld()
    assert len(held()) == 2


# -- stopped-early recordings -----------------------------------------------------------------------


def _stoppedEarly(tmp_path, name='cut.h5'):
    record = _files(tmp_path, name)
    return ra.FilesWritten(paths=record.paths, kind=record.kind, stoppedEarly=True)


def test_a_stopped_early_recording_is_copied_but_scripts_and_opening_skip_it(tmp_path):
    script = tmp_path / 'hook.py'
    script.write_text('pass\n')
    actions = [ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas')),
               ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script)),
               ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS)]
    reports, runs, opened = [], [], []
    runner = ActionRunner(loadActions=lambda: ra.LoadResult(actions), setup=None,
                          report=lambda level, text: reports.append((level, text)),
                          runScript=lambda *a: runs.append(a), openInImProcess=lambda p: opened.append(p) or True)
    runner.onFilesWritten(_stoppedEarly(tmp_path))
    assert runner._copy.waitUntilIdle(20)
    assert os.listdir(tmp_path / 'nas') == ['cut.h5']
    assert runs == [] and opened == []
    skipped = [text for _l, text in reports if 'stopped early' in text]
    assert len(skipped) == 2 and all('not run' in text for text in skipped)


def test_includeStoppedEarly_lets_scripts_and_opening_act_on_it(tmp_path):
    script = tmp_path / 'hook.py'
    script.write_text('pass\n')
    actions = [ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script), includeStoppedEarly=True),
               ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS, includeStoppedEarly=True)]
    runs, opened = [], []
    runner = ActionRunner(loadActions=lambda: ra.LoadResult(actions), setup=None,
                          report=lambda *a: None, runScript=lambda *a: runs.append(a),
                          openInImProcess=lambda p: opened.append(p) or True)
    runner.onFilesWritten(_stoppedEarly(tmp_path))
    assert len(runs) == 1 and len(opened) == 1


def test_a_destination_is_never_probed_on_the_calling_thread_and_its_problem_comes_from_the_worker(tmp_path, monkeypatch):
    import threading
    from imswitch.imcontrol.model import recording_actions, recording_copy
    seen = []
    real = recording_actions.destinationProblems

    def spy(folder):
        seen.append(threading.current_thread().name)
        return real(folder)

    monkeypatch.setattr(recording_actions, 'destinationProblems', spy)
    monkeypatch.setattr(recording_copy, 'destinationProblems', spy)
    blocker = tmp_path / 'file'
    blocker.write_text('not a folder')
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(blocker / 'sub'))
    rig = _Rig(tmp_path, [action])
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    assert seen == []  # the window's thread touched nothing
    assert rig.runner._copy.waitUntilIdle(20)
    assert seen == ['AfterRecordingCopy']
    assert len(rig.errors()) == 1 and 'not a folder' in rig.errors()[0] and 'a.h5' in rig.errors()[0]


# -- N1: copies are handed to the worker one at a time, asking isBusy() before each -------------------


def test_N1_a_released_batch_is_fed_one_file_at_a_time_and_waits_when_a_recording_starts(tmp_path):
    import threading
    import time
    from imswitch.imcontrol.model import recording_copy as rc
    from imswitch.imcontrol.model.recording_copy import CopyQueue
    record = _files(tmp_path, *[f't{i}.h5' for i in range(4)])
    state = {'busy': 'the running lapse'}
    started, gate = [], threading.Event()

    def slowCopy(job, **kwargs):
        started.append((job.source, state['busy']))
        gate.wait(0.2)
        return rc.copyVerified(job, **kwargs)

    queue = CopyQueue(lambda outcome: None, copy=slowCopy)
    reports = []
    runner = ActionRunner(
        loadActions=lambda: ra.LoadResult([ra.AfterRecordingAction(kind=ra.KIND_COPY,
                                                                   destination=str(tmp_path / 'nas'))]),
        setup='s.json', report=lambda *a: reports.append(a), copyQueue=queue,
        isBusy=lambda: state['busy'])
    runner.onFilesWritten(record)
    assert runner.heldCount() == 1 and started == []
    state['busy'] = None
    runner.releaseHeld()                      # the lapse is over: file 1 goes to the worker
    assert [job.source for job in queue.pending()] == [record.paths[0]], 'only one file is handed over'
    state['busy'] = 'the running recording'   # the next recording starts meanwhile
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (tmp_path / 'nas' / 't0.h5').exists():
        time.sleep(0.01)
    time.sleep(0.4)
    assert [s for s, busy in started] == [record.paths[0]], 'no further copy starts while acquiring'
    assert runner.heldCount() == 3
    state['busy'] = None                      # it ended: the rest follows, one at a time
    runner.releaseHeld()
    assert runner.waitForCopies(20)
    assert sorted(os.listdir(tmp_path / 'nas')) == [f't{i}.h5' for i in range(4)]


def test_N1_a_copy_that_may_run_while_acquiring_is_not_held_back(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'),
                                     copyWhileAcquiring=True)
    runner = ActionRunner(loadActions=lambda: ra.LoadResult([action]), setup=None,
                          report=lambda *a: None, isBusy=lambda: 'the running recording')
    runner.onFilesWritten(_files(tmp_path, 'a.h5', 'b.h5'))
    assert runner.waitForCopies(20)
    assert sorted(os.listdir(tmp_path / 'nas')) == ['a.h5', 'b.h5']


# -- nits: the script file is looked for on a worker, with a bound -------------------------------------


def test_the_script_file_is_looked_for_on_a_worker_and_a_hung_share_is_reported_not_waited_for(
        tmp_path, monkeypatch):
    import threading
    import time
    from imswitch.imcontrol.model import recording_action_runner as rar
    seen, release = [], threading.Event()

    def hung(script):
        seen.append(threading.current_thread().name)
        release.wait(10)
        return []

    monkeypatch.setattr(rar, 'scriptProblems', hung)
    monkeypatch.setattr(rar, 'SCRIPT_CHECK_TIMEOUT_S', 0.2)
    reports, runs = [], []
    runner = _scriptRunner(tmp_path, reports, runScript=lambda *a: runs.append(a))
    start = time.monotonic()
    try:
        runner.onFilesWritten(ra.FilesWritten(paths=('/x/a.h5',)))
        assert time.monotonic() - start < 3
    finally:
        release.set()
    assert runs == [] and seen == ['AfterRecordingScriptCheck']
    assert any('script not reachable' in text and 'not run' in text for _l, text in reports)


def test_validate_does_not_look_at_the_script_file_unless_asked_to(tmp_path, monkeypatch):
    touched = []
    monkeypatch.setattr(ra.os.path, 'isfile', lambda p: touched.append(p) or True)
    action = ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script='/nas/hook.py')
    assert ra.validate(action, probe=False) == [] and touched == []
    ra.validate(action)
    assert touched == ['/nas/hook.py']


# N1 (S7 partly open): released copies are all submitted to the queue at once;
# the queue never asks isBusy() again, so when the next recording starts the
# rest of the batch still competes with it for the disk.
def test_reviewer_N1_queued_copies_wait_when_a_new_acquisition_starts(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    paths = []
    for i in range(4):
        p = data / f't{i}.h5'
        p.write_bytes(os.urandom(1000))
        paths.append(str(p))
    state = {'busy': None}
    copiedWhileBusy = []
    gate = threading.Event()

    def slowCopy(job, **kw):
        if state['busy']:
            copiedWhileBusy.append(job.source)
        gate.wait(0.2)
        return rc.copyVerified(job, **kw)

    q = CopyQueue(lambda o: None, copy=slowCopy)
    runner = ActionRunner(
        loadActions=lambda: ra.LoadResult([ra.AfterRecordingAction(kind=ra.KIND_COPY,
                                                                   destination=str(tmp_path / 'nas'))]),
        setup='s.json', report=lambda *a: None, copyQueue=q, isBusy=lambda: state['busy'])
    state['busy'] = 'the running lapse'
    runner.onFilesWritten(ra.FilesWritten(paths=tuple(paths)))
    state['busy'] = None
    runner.releaseHeld()            # lapse over: 4 copies queued
    time.sleep(0.05)
    state['busy'] = 'the running recording'   # user starts the next recording
    q.waitUntilIdle(10)
    assert copiedWhileBusy == [], f'copies started while acquiring: {copiedWhileBusy}'


def test_identical_actions_run_once_also_when_they_copy_while_acquiring(tmp_path):
    action = ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'),
                                     copyWhileAcquiring=True)
    rig = _Rig(tmp_path, [action, ra.AfterRecordingAction(**{**action.__dict__})])
    rig.runner.onFilesWritten(_files(tmp_path, 'a.h5'))
    assert rig.runner.waitForCopies(20)
    assert os.listdir(tmp_path / 'nas') == ['a.h5'] and rig.errors() == []
