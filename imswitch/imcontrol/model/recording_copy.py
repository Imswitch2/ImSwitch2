"""Verified copying of written files, on a worker thread. Qt-free.

The rules, all pinned by ``test_recording_copy.py``:

* The original is only read: never moved, changed or deleted.
* Nothing is overwritten. A destination that already exists refuses the copy
  with that reason (no numbered names: two files with one name is a question
  for a person).
* The copy is made under a temporary name inside the destination folder and
  given its real name only after it has been verified, so a half-copied file
  never looks complete. A failed copy removes its own temporary files, nothing
  else.
* Verified means: the same files (a Zarr directory is compared file by file),
  the same size, the same sha256, the original read again after the copy.
* Jobs run one at a time in the order they were submitted, off the GUI thread
  and off the recording writer thread.
"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_CHUNK = 4 * 1024 * 1024


@dataclass(frozen=True)
class CopyJob:
    source: str
    #: The folder to copy into (already expanded from its template).
    destinationFolder: str
    #: Where the job comes from, for messages ("copy to /nas/...").
    label: str = ''


@dataclass(frozen=True)
class CopyOutcome:
    job: CopyJob
    ok: bool
    #: The copy's final path; empty when refused.
    destination: str = ''
    #: Why it was refused or failed; empty when ok.
    reason: str = ''
    nbytes: int = 0
    #: Stopped because the queue was shut down, not because it failed.
    stopped: bool = False

    def message(self) -> str:
        name = os.path.basename(self.job.source.rstrip('/\\')) or self.job.source
        if self.ok:
            return (f'Copied {name} to {self.destination} and verified it '
                    f'({_describeBytes(self.nbytes)}, sha256 matches).')
        return f'Did not copy {name} to {self.job.destinationFolder}: {self.reason}'


class CopyStopped(Exception):
    """The queue was told to stop while a copy ran."""


def _describeBytes(n: int) -> str:
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1000 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1000.0
    return f'{n} B'


def sha256Of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        for block in iter(lambda: file.read(_CHUNK), b''):
            digest.update(block)
    return digest.hexdigest()


def _manifest(root: str) -> Dict[str, Tuple[int, str]]:
    """``{relative path: (size, sha256)}`` of a file, or of every file below
    a directory. Empty directories are listed with size -1."""
    if os.path.isfile(root):
        return {'': (os.path.getsize(root), sha256Of(root))}
    found: Dict[str, Tuple[int, str]] = {}
    for folder, dirs, files in os.walk(root):
        relFolder = os.path.relpath(folder, root)
        if not dirs and not files and relFolder != '.':
            found[relFolder.replace(os.sep, '/') + '/'] = (-1, '')
        for name in files:
            full = os.path.join(folder, name)
            rel = os.path.relpath(full, root).replace(os.sep, '/')
            found[rel] = (os.path.getsize(full), sha256Of(full))
    return found


def _copyTree(source: str, target: str, copyFile, shouldStop) -> None:
    if os.path.isfile(source):
        copyFile(source, target)
        return
    os.makedirs(target)
    for folder, dirs, files in os.walk(source):
        if shouldStop():
            raise CopyStopped()
        relFolder = os.path.relpath(folder, source)
        targetFolder = target if relFolder == '.' else os.path.join(target, relFolder)
        os.makedirs(targetFolder, exist_ok=True)
        for name in files:
            if shouldStop():
                raise CopyStopped()
            copyFile(os.path.join(folder, name), os.path.join(targetFolder, name))


def _firstDifference(original: Dict[str, Tuple[int, str]],
                     copy: Dict[str, Tuple[int, str]]) -> Optional[str]:
    for rel in sorted(set(original) | set(copy)):
        label = rel or 'the file'
        if rel not in copy:
            return f'{label} is missing from the copy'
        if rel not in original:
            return f'{label} is in the copy but not in the original'
        (size, sha), (copySize, copySha) = original[rel], copy[rel]
        if size != copySize:
            return f'the size of {label} differs (original {size} bytes, copy {copySize})'
        if sha != copySha:
            return f'the sha256 of {label} differs (original {sha[:12]}..., copy {copySha[:12]}...)'
    return None


def copyVerified(job: CopyJob, *, copyFile: Callable[[str, str], object] = shutil.copyfile,
                 shouldStop: Callable[[], bool] = lambda: False) -> CopyOutcome:
    """Copy ``job.source`` (file or directory) into ``job.destinationFolder``,
    verified, never overwriting. Never raises: a failure is an outcome with a
    reason. ``copyFile(src, dst)`` is the byte mover (replaceable in tests)."""
    source = job.source.rstrip('/\\') or job.source
    name = os.path.basename(source)
    if not os.path.lexists(source):
        return CopyOutcome(job, False, reason=f'the original {source} does not exist (any more)')
    target = os.path.join(job.destinationFolder, name)
    if os.path.lexists(target):
        return CopyOutcome(job, False, reason=f'{target} already exists; it was not overwritten')
    try:
        os.makedirs(job.destinationFolder, exist_ok=True)
    except OSError as error:
        return CopyOutcome(job, False, reason=f'the destination folder cannot be made ({error})')
    try:
        scratch = tempfile.mkdtemp(prefix='.imswitch-copy-', dir=job.destinationFolder)
    except OSError as error:
        return CopyOutcome(job, False, reason=f'the destination folder cannot be written ({error})')
    try:
        partial = os.path.join(scratch, name)
        _copyTree(source, partial, copyFile, shouldStop)
        if shouldStop():
            raise CopyStopped()
        difference = _firstDifference(_manifest(source), _manifest(partial))
        if difference is not None:
            return CopyOutcome(job, False, reason=f'verification failed, the copy was removed: {difference}')
        nbytes = sum(max(size, 0) for size, _ in _manifest(partial).values())
        if os.path.lexists(target):  # appeared while copying
            return CopyOutcome(job, False, reason=f'{target} appeared meanwhile; it was not overwritten')
        os.rename(partial, target)
        return CopyOutcome(job, True, destination=target, nbytes=nbytes)
    except CopyStopped:
        return CopyOutcome(job, False, stopped=True,
                           reason='ImSwitch was closing; the copy was stopped and removed')
    except Exception as error:  # noqa: BLE001 -- a failure is an outcome
        logger.warning('Copy of %s failed', source, exc_info=True)
        return CopyOutcome(job, False, reason=f'{type(error).__name__}: {error}')
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


class CopyQueue:
    """Runs copy jobs one at a time, in submission order, on one worker thread.

    ``onOutcome(CopyOutcome)`` is called on the worker thread for every job;
    a caller that touches a GUI hands it over by signal.
    """

    def __init__(self, onOutcome: Callable[[CopyOutcome], None], *,
                 copy: Callable[..., CopyOutcome] = copyVerified, **copyKwargs):
        self._onOutcome = onOutcome
        self._copy = copy
        self._copyKwargs = copyKwargs
        self._queue: 'queue.Queue[Optional[CopyJob]]' = queue.Queue()
        self._lock = threading.Lock()
        self._open: List[CopyJob] = []  # submitted, not finished; in order
        self._idle = threading.Condition(self._lock)
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._stop = threading.Event()

    def submit(self, job: CopyJob) -> bool:
        """Queue a job. False when the queue has been shut down."""
        with self._lock:
            if self._closed:
                return False
            self._open.append(job)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, daemon=True, name='AfterRecordingCopy')
                self._thread.start()
        self._queue.put(job)
        return True

    def pending(self) -> List[CopyJob]:
        """Jobs submitted and not finished (the running one first)."""
        with self._lock:
            return list(self._open)

    def waitUntilIdle(self, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._idle:
            while self._open:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True

    def close(self) -> None:
        """Take no more jobs; the queued ones still run."""
        with self._lock:
            self._closed = True

    def shutdown(self, timeout: float = 10.0) -> List[CopyJob]:
        """Stop taking jobs and wait up to ``timeout`` seconds for the queued
        ones. Returns the jobs that were not copied (a running one is stopped
        between files and counts as not copied)."""
        with self._lock:
            self._closed = True
        self.waitUntilIdle(timeout)
        self._stop.set()
        self._queue.put(None)
        thread = self._thread
        if thread is not None:
            thread.join(2.0)
        return self.pending()

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            if self._stop.is_set():
                continue
            try:
                outcome = self._copy(job, shouldStop=self._stop.is_set, **self._copyKwargs)
            except Exception as error:  # noqa: BLE001 -- never lose a job silently
                outcome = CopyOutcome(job, False, reason=f'{type(error).__name__}: {error}')
            with self._idle:
                if not outcome.stopped:
                    self._open.remove(job)
                self._idle.notify_all()
            try:
                self._onOutcome(outcome)
            except Exception:  # noqa: BLE001
                logger.error('An after-recording copy callback failed', exc_info=True)
