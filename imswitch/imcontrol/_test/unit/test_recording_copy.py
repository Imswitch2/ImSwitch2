"""Verified copy of written files: what it refuses, what it proves, in what order.

Qt-free; real files in tmp_path (an HDF5 file, a TIFF and a Zarr directory
as the storers write them).
"""
import hashlib
import os
import shutil
import threading
import time

import h5py
import numpy as np

from imswitch.imcontrol.model import recording_actions as rc_actions
from imswitch.imcontrol.model import recording_copy as rc
from imswitch.imcontrol.model.recording_copy import (
    CopyJob, CopyQueue, chunkedCopy, copyVerified, removeStaleScratch, sha256Of,
)


def _h5(path):
    with h5py.File(path, 'w') as file:
        file.create_dataset('data', data=np.arange(10000, dtype=np.uint16))
    return str(path)


def _zarr_dir(root):
    (root / 'cam' / '0').mkdir(parents=True)
    (root / 'zarr.json').write_text('{"zarr_format": 3}')
    (root / 'cam' / '0' / 'c').write_bytes(os.urandom(5000))
    (root / 'cam' / 'empty').mkdir()
    return str(root)


def test_copies_a_file_and_verifies_size_and_sha256(tmp_path):
    src = _h5(tmp_path / 'rec.h5')
    outcome = copyVerified(CopyJob(src, str(tmp_path / 'nas' / '2026-12-17')))
    assert outcome.ok, outcome.reason
    assert outcome.destination == str(tmp_path / 'nas' / '2026-12-17' / 'rec.h5')
    assert sha256Of(outcome.destination) == hashlib.sha256(open(src, 'rb').read()).hexdigest()
    assert os.path.getsize(src) == outcome.nbytes
    assert os.path.exists(src)  # the original stays
    assert os.listdir(tmp_path / 'nas' / '2026-12-17') == ['rec.h5']  # no scratch left behind
    assert 'verified' in outcome.message()


def test_an_existing_destination_is_refused_and_untouched(tmp_path):
    src = _h5(tmp_path / 'rec.h5')
    dest = tmp_path / 'nas'
    dest.mkdir()
    (dest / 'rec.h5').write_text('someone else\'s data')
    outcome = copyVerified(CopyJob(src, str(dest)))
    assert not outcome.ok and 'already exists' in outcome.reason and 'not overwritten' in outcome.reason
    assert (dest / 'rec.h5').read_text() == 'someone else\'s data'
    assert os.listdir(dest) == ['rec.h5']


def test_a_sha_mismatch_removes_the_copy_and_says_so(tmp_path):
    src = _h5(tmp_path / 'rec.h5')

    def corrupting(a, b):
        shutil.copyfile(a, b)
        with open(b, 'r+b') as file:  # same size, one flipped byte
            file.seek(100)
            byte = file.read(1)
            file.seek(100)
            file.write(bytes([byte[0] ^ 0xFF]))

    outcome = copyVerified(CopyJob(src, str(tmp_path / 'nas')), copyFile=corrupting)
    assert not outcome.ok and 'sha256' in outcome.reason and 'removed' in outcome.reason
    assert os.listdir(tmp_path / 'nas') == []
    assert os.path.exists(src)


def test_a_size_mismatch_is_caught_too(tmp_path):
    src = _h5(tmp_path / 'rec.h5')

    def truncating(a, b):
        data = open(a, 'rb').read()
        open(b, 'wb').write(data[:-10])

    outcome = copyVerified(CopyJob(src, str(tmp_path / 'nas')), copyFile=truncating)
    assert not outcome.ok and 'size' in outcome.reason


def test_a_zarr_directory_is_copied_whole_and_verified(tmp_path):
    src = _zarr_dir(tmp_path / 'rec.zarr')
    outcome = copyVerified(CopyJob(src + os.sep, str(tmp_path / 'nas')))
    assert outcome.ok, outcome.reason
    copy = tmp_path / 'nas' / 'rec.zarr'
    assert (copy / 'cam' / '0' / 'c').read_bytes() == (tmp_path / 'rec.zarr' / 'cam' / '0' / 'c').read_bytes()
    assert (copy / 'cam' / 'empty').is_dir()
    assert os.listdir(tmp_path / 'nas') == ['rec.zarr']
    # one corrupted chunk inside the directory fails the whole copy
    def corrupting(a, b):
        shutil.copyfile(a, b)
        if b.endswith('c'):
            open(b, 'ab').write(b'x')
    second = copyVerified(CopyJob(src, str(tmp_path / 'nas2')), copyFile=corrupting)
    assert not second.ok and 'c' in second.reason and os.listdir(tmp_path / 'nas2') == []


def test_a_missing_original_and_an_unwritable_destination_are_reasons(tmp_path):
    assert 'does not exist' in copyVerified(CopyJob(str(tmp_path / 'gone.h5'), str(tmp_path / 'n'))).reason
    src = _h5(tmp_path / 'rec.h5')
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    outcome = copyVerified(CopyJob(src, str(blocker / 'sub')))
    assert not outcome.ok and 'not a folder' in outcome.reason


def test_queue_copies_in_order_off_the_calling_thread(tmp_path):
    sources = [_h5(tmp_path / f't{i}.h5') for i in range(5)]
    seen, threads = [], set()

    def slowCopy(a, b):
        threads.add(threading.current_thread().name)
        shutil.copyfile(a, b)

    queue = CopyQueue(lambda outcome: seen.append(os.path.basename(outcome.job.source)),
                      copyFile=slowCopy)
    for source in sources:
        assert queue.submit(CopyJob(source, str(tmp_path / 'nas')))
    assert queue.waitUntilIdle(30)
    assert seen == [f't{i}.h5' for i in range(5)]
    assert threads == {'AfterRecordingCopy'}
    assert threading.current_thread().name not in threads
    assert sorted(os.listdir(tmp_path / 'nas')) == sorted(seen)
    assert queue.shutdown(1) == []


def test_shutdown_waits_a_bounded_time_and_reports_what_was_not_copied(tmp_path):
    sources = [_h5(tmp_path / f't{i}.h5') for i in range(3)]
    release = threading.Event()
    started = threading.Event()

    def blocked(a, b):
        started.set()
        release.wait(20)
        shutil.copyfile(a, b)

    outcomes = []
    queue = CopyQueue(outcomes.append, copyFile=blocked)
    for source in sources:
        queue.submit(CopyJob(source, str(tmp_path / 'nas')))
    assert started.wait(5)
    left = queue.shutdown(timeout=0.3)
    release.set()
    queue._thread.join(10)  # the running copy ends and removes its scratch
    assert [os.path.basename(job.source) for job in left] == ['t0.h5', 't1.h5', 't2.h5']
    assert not queue.submit(CopyJob(sources[0], str(tmp_path / 'nas')))  # closed
    assert all(not o.ok for o in outcomes)  # the running one was stopped, not half-kept
    assert os.listdir(tmp_path / 'nas') == []


def test_a_failure_reaches_the_callback(tmp_path):
    seen = []
    queue = CopyQueue(seen.append)
    queue.submit(CopyJob(str(tmp_path / 'gone.h5'), str(tmp_path / 'nas')))
    assert queue.waitUntilIdle(10)
    assert len(seen) == 1 and not seen[0].ok and 'does not exist' in seen[0].message()


# -- stopping, scratch folders, naming ----------------------------------------------------------------


def test_shutdown_during_a_long_copy_leaves_no_scratch(tmp_path):
    src = tmp_path / 'big.h5'
    src.write_bytes(b'x' * 1024)
    dest = tmp_path / 'nas'
    release = threading.Event()

    def slowCopy(a, b):
        with open(b, 'wb') as f:
            f.write(b'x' * 10)
        release.wait(10)  # one big write that never looks at the stop flag

    q = CopyQueue(lambda o: None, copyFile=slowCopy)
    q.submit(CopyJob(str(src), str(dest)))
    time.sleep(0.3)
    left = q.shutdown(0)
    try:
        scratch = [n for n in os.listdir(dest) if n.startswith('.imswitch-copy-')]
        assert left and not scratch, f'scratch left after shutdown returned: {scratch}'
    finally:
        release.set()


def test_the_stop_flag_is_looked_at_between_chunks_and_removes_the_scratch(tmp_path, monkeypatch):
    from imswitch.imcontrol.model import recording_copy
    monkeypatch.setattr(recording_copy, '_CHUNK', 1000)
    src = tmp_path / 'big.bin'
    src.write_bytes(os.urandom(50_000))
    reads = [0]
    original = recording_copy.chunkedCopy

    def stopAfterThree():
        reads[0] += 1
        return reads[0] > 3

    outcome = copyVerified(CopyJob(str(src), str(tmp_path / 'nas')), shouldStop=stopAfterThree)
    assert outcome.stopped and not outcome.ok
    assert reads[0] < 10  # it did not copy the whole file first
    assert os.listdir(tmp_path / 'nas') == []
    assert original is chunkedCopy


def test_the_sha_loop_stops_too(tmp_path, monkeypatch):
    from imswitch.imcontrol.model import recording_copy
    monkeypatch.setattr(recording_copy, '_CHUNK', 1000)
    src = tmp_path / 'big.bin'
    src.write_bytes(os.urandom(50_000))
    calls = [0]

    def stop():
        calls[0] += 1
        return calls[0] > 2

    import pytest
    with pytest.raises(recording_copy.CopyStopped):
        sha256Of(str(src), stop)
    assert calls[0] == 3


def test_stale_scratch_folders_of_this_feature_are_removed_and_reported(tmp_path):
    nas = tmp_path / 'nas'
    stale = nas / '.imswitch-copy-abcd1234'
    (stale / 'rec.h5').parent.mkdir(parents=True)
    (stale / 'rec.h5').write_bytes(b'half')
    fresh = nas / '.imswitch-copy-wxyz5678'
    fresh.mkdir()
    lookalike = nas / '.imswitch-copy-notmine-and-longer'
    lookalike.mkdir()
    plainFile = nas / '.imswitch-copy-file0001'
    plainFile.write_bytes(b'a file, not a folder')
    own = nas / 'results'
    own.mkdir()
    old = time.time() - 7200
    for path in (stale / 'rec.h5', stale, lookalike, plainFile, own):
        os.utime(path, (old, old))
    src = _h5(tmp_path / 'rec.h5')
    outcome = copyVerified(CopyJob(src, str(nas)))
    assert outcome.ok and outcome.staleRemoved == ('.imswitch-copy-abcd1234',)
    assert '.imswitch-copy-abcd1234' in outcome.message() and 'interrupted' in outcome.message()
    assert not stale.exists() and fresh.exists() and lookalike.exists()
    assert plainFile.exists() and own.exists()


def test_a_scratch_folder_still_being_written_is_not_taken_for_stale(tmp_path):
    scratch = tmp_path / '.imswitch-copy-abcd1234'
    scratch.mkdir()
    (scratch / 'big.h5').write_bytes(b'x')  # written just now by another ImSwitch
    old = time.time() - 7200
    os.utime(scratch, (old, old))
    assert removeStaleScratch(str(tmp_path)) == []
    assert scratch.exists()


def test_a_name_taken_in_the_last_moment_is_not_replaced(tmp_path, monkeypatch):
    from imswitch.imcontrol.model import recording_copy
    src = _h5(tmp_path / 'rec.h5')
    nas = tmp_path / 'nas'
    real = recording_copy._manifest

    def late(root, shouldStop=None):
        result = real(root, shouldStop)
        if root.startswith(str(nas)) and not (nas / 'rec.h5').exists():
            (nas / 'rec.h5').write_bytes(b'somebody else')  # appears after the check
        return result

    monkeypatch.setattr(recording_copy, '_manifest', late)
    outcome = copyVerified(CopyJob(src, str(nas)))
    assert not outcome.ok and 'appeared meanwhile' in outcome.reason
    assert (nas / 'rec.h5').read_bytes() == b'somebody else'
    assert [n for n in os.listdir(nas) if n.startswith('.imswitch-copy-')] == []


def test_without_hard_links_a_checked_rename_is_used(tmp_path, monkeypatch):
    import errno
    src = _h5(tmp_path / 'rec.h5')

    def noLinks(a, b):
        raise OSError(errno.EPERM, 'Operation not permitted')

    monkeypatch.setattr(os, 'link', noLinks)
    outcome = copyVerified(CopyJob(src, str(tmp_path / 'nas')))
    assert outcome.ok and os.path.exists(outcome.destination)


def test_a_zarr_name_is_claimed_before_the_rename(tmp_path):
    src = _zarr_dir(tmp_path / 'rec.zarr')
    nas = tmp_path / 'nas'
    outcome = copyVerified(CopyJob(src, str(nas)))
    assert outcome.ok and os.path.isdir(nas / 'rec.zarr')
    again = copyVerified(CopyJob(src, str(nas)))
    assert not again.ok and 'already exists' in again.reason


def test_a_destination_that_vanishes_is_reported_with_the_scratch_path(tmp_path):
    src = _h5(tmp_path / 'rec.h5')
    nas = tmp_path / 'nas'

    def vanishing(a, b):
        shutil.copyfile(a, b)
        shutil.rmtree(nas)  # the share went away mid-copy

    outcome = copyVerified(CopyJob(src, str(nas)), copyFile=vanishing)
    assert not outcome.ok and 'went away' in outcome.reason and '.imswitch-copy-' in outcome.reason


# -- N2: closing is bounded even when the share hangs ------------------------------------------------


def test_N2_shutdown_stays_bounded_when_the_share_hangs_and_names_the_scratch_folder(tmp_path, monkeypatch):
    src = tmp_path / 'big.h5'
    src.write_bytes(b'x' * 1024)
    stuck = threading.Event()

    def hungWrite(a, b):
        open(b, 'wb').close()
        stuck.wait(30)  # a write that never returns (a hard NFS mount that is gone)

    seen = []

    def hungRmtree(path, *a, **k):
        seen.append(threading.current_thread())
        stuck.wait(30)  # the unlink hangs on the same dead share

    monkeypatch.setattr(rc, 'SCRATCH_REMOVE_WAIT_S', 0.3)
    monkeypatch.setattr(rc.shutil, 'rmtree', hungRmtree)
    queue = CopyQueue(lambda outcome: None, copyFile=hungWrite)
    queue.submit(CopyJob(str(src), str(tmp_path / 'nas')))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not queue._scratch:
        time.sleep(0.01)
    scratch = queue._scratch
    assert scratch
    start = time.monotonic()
    try:
        left = queue.shutdown(0)
        elapsed = time.monotonic() - start
    finally:
        stuck.set()
    assert elapsed < 4.0, f'close blocked {elapsed:.1f} s on a hung share'
    assert len(left) == 1
    assert queue.scratchLeft() == [scratch]
    assert seen and all(t is not threading.main_thread() for t in seen), 'removal ran on the calling thread'


def test_N2_the_runner_reports_the_scratch_folder_it_could_not_remove(tmp_path):
    from imswitch.imcontrol.model.recording_action_runner import ActionRunner
    reports = []
    runner = ActionRunner(loadActions=lambda: rc_actions.LoadResult([]), setup=None,
                          report=lambda level, text: reports.append((level, text)))
    runner._copy._scratchLeft.append(str(tmp_path / 'nas' / '.imswitch-copy-abcd1234'))
    runner.finishClose()
    assert any(level == 'error' and 'remove it by hand' in text and str(tmp_path / 'nas') in text
               for level, text in reports)


# -- the scratch folder is touched while the copy is verified ----------------------------------------


def test_the_scratch_folder_is_touched_during_the_verify_phase(tmp_path):
    src = tmp_path / 'a.h5'
    src.write_bytes(b'y' * 4096)
    seen = []
    now = [0.0]

    def clock():
        now[0] += 400.0  # each look at the stop flag is "400 s" later
        return now[0]

    real = os.utime

    def spy(path, *a, **k):
        seen.append(path)
        return real(path, *a, **k)

    import unittest.mock as mock
    with mock.patch.object(rc.os, 'utime', spy):
        outcome = rc.copyVerified(CopyJob(str(src), str(tmp_path / 'nas')), clock=clock, touchEvery=600.0)
    assert outcome.ok
    assert seen and all(os.path.basename(p).startswith(rc.SCRATCH_PREFIX) for p in seen)


# N2 (close not bounded): the copy worker is stuck in a write on a dead share,
# so shutdown() removes the scratch folder from the calling (GUI) thread; that
# rmtree hits the same dead share and blocks the close with no bound.
def test_reviewer_N2_shutdown_stays_bounded_when_the_share_hangs(tmp_path, monkeypatch):
    src = tmp_path / 'big.h5'
    src.write_bytes(b'x' * 1024)
    stuck = threading.Event()

    def hungWrite(a, b):
        open(b, 'wb').close()
        stuck.wait(30)  # a write that never returns (hard NFS mount gone)

    realRmtree = shutil.rmtree

    def hungRmtree(path, *a, **k):
        if threading.current_thread() is threading.main_thread():
            stuck.wait(30)  # unlink on the same dead share
        return realRmtree(path, *a, **k)

    monkeypatch.setattr(rc.shutil, 'rmtree', hungRmtree)
    q = CopyQueue(lambda o: None, copyFile=hungWrite)
    q.submit(CopyJob(str(src), str(tmp_path / 'nas')))
    time.sleep(0.3)
    t0 = time.monotonic()
    done = threading.Event()
    # run shutdown on the main thread as the GUI does; a watchdog releases it
    watchdog = threading.Timer(8.0, stuck.set)
    watchdog.start()
    try:
        q.shutdown(0)
    finally:
        watchdog.cancel()
        stuck.set()
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0, f'shutdown(0) blocked {elapsed:.1f} s on a hung share (unbounded on a rig)'
