"""The after-recording runner: which actions run for which files, and how a
refusal is reported. Qt-free; the copy worker is real, on real files."""
import os

from imswitch.imcontrol.model import recording_actions as ra
from imswitch.imcontrol.model.recording_action_runner import ActionRunner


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
