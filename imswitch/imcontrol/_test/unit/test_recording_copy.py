"""Verified copy of written files: what it refuses, what it proves, in what order.

Qt-free; real files in tmp_path (an HDF5 file, a TIFF and a Zarr directory
as the storers write them).
"""
import hashlib
import os
import shutil
import threading

import h5py
import numpy as np

from imswitch.imcontrol.model.recording_copy import (
    CopyJob, CopyQueue, copyVerified, sha256Of,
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
    assert not outcome.ok and 'cannot be made' in outcome.reason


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
