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
* The bytes are moved in chunks of 8 MiB, and the stop flag is looked at
  between chunks and between the blocks of the sha256 reads, so closing
  ImSwitch2 interrupts even a single file of many gigabytes; the scratch
  folder is removed when a copy is stopped.
* The copy is given its name with a hard link (a file; the original name is
  claimed atomically, so nothing is replaced even by a race) or by claiming the
  name with a new folder first (a Zarr store). Where hard links are not
  supported (some network shares) a rename is used after checking again that
  the name is free.
* An interrupted copy (power loss, the process killed) can leave its scratch
  folder, ``.imswitch-copy-XXXXXXXX``, in the destination. Each copy to a
  destination first removes the scratch folders of this feature that nothing
  has written to for an hour, and says which.
* While a copy is verified the scratch folder's modification time is renewed
  every ``SCRATCH_TOUCH_S``, so that no other computer's clean-up takes it.
* Closing never waits for a hung share: a scratch folder that cannot be removed
  within a second is named in the report ("remove by hand").
* The destination is probed here, on the worker, never on the window's thread:
  a share that does not answer must not freeze the window.
"""
from __future__ import annotations

import errno
import hashlib
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from .recording_actions import callWithTimeout, destinationProblems

logger = logging.getLogger(__name__)

_CHUNK = 8 * 1024 * 1024

#: The scratch folder's name: this prefix and the 8 random characters mkdtemp adds.
SCRATCH_PREFIX = '.imswitch-copy-'
_SCRATCH_NAME = re.compile(r'^\.imswitch-copy-[A-Za-z0-9_]{8}$')
#: A scratch folder untouched for this long (seconds) is taken to be left by an interrupted copy.
STALE_SCRATCH_S = 3600.0
#: While a copy verifies, the scratch folder's own time is touched this often
#: (seconds), so that another computer's stale-scratch cleanup never takes a
#: folder whose copy is still being verified (a verify of many GB can take longer than STALE_SCRATCH_S).
SCRATCH_TOUCH_S = 600.0
#: Closing waits at most this long (seconds) for the removal of a scratch
#: folder on a share that does not answer.
SCRATCH_REMOVE_WAIT_S = 1.0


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
    #: Stale scratch folders of an interrupted copy removed from the destination.
    staleRemoved: Tuple[str, ...] = ()

    def message(self) -> str:
        name = os.path.basename(self.job.source.rstrip('/\\')) or self.job.source
        if self.ok:
            text = (f'Copied {name} to {self.destination} and verified it '
                    f'({_describeBytes(self.nbytes)}, sha256 matches).')
        else:
            text = f'Did not copy {name} to {self.job.destinationFolder}: {self.reason}'
        if self.staleRemoved:
            text += (f' Removed {len(self.staleRemoved)} scratch folder(s) left in the destination '
                     f'by an earlier interrupted copy: {", ".join(self.staleRemoved)}.')
        return text


class CopyStopped(Exception):
    """The queue was told to stop while a copy ran."""


def _describeBytes(n: int) -> str:
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1000 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1000.0
    return f'{n} B'


def _checkStop(shouldStop) -> None:
    if shouldStop is not None and shouldStop():
        raise CopyStopped()


def sha256Of(path: str, shouldStop: Optional[Callable[[], bool]] = None) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        while True:
            _checkStop(shouldStop)
            block = file.read(_CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def chunkedCopy(source: str, target: str, shouldStop: Optional[Callable[[], bool]] = None) -> None:
    """Copy the bytes of ``source`` to a new file ``target`` in chunks, looking
    at ``shouldStop`` between them (raises :class:`CopyStopped`)."""
    with open(source, 'rb') as reader, open(target, 'xb') as writer:
        while True:
            _checkStop(shouldStop)
            block = reader.read(_CHUNK)
            if not block:
                break
            writer.write(block)


def _manifest(root: str, shouldStop=None) -> Dict[str, Tuple[int, str]]:
    """``{relative path: (size, sha256)}`` of a file, or of every file below
    a directory. Empty directories are listed with size -1."""
    if os.path.isfile(root):
        return {'': (os.path.getsize(root), sha256Of(root, shouldStop))}
    found: Dict[str, Tuple[int, str]] = {}
    for folder, dirs, files in os.walk(root):
        _checkStop(shouldStop)
        relFolder = os.path.relpath(folder, root)
        if not dirs and not files and relFolder != '.':
            found[relFolder.replace(os.sep, '/') + '/'] = (-1, '')
        for name in files:
            full = os.path.join(folder, name)
            rel = os.path.relpath(full, root).replace(os.sep, '/')
            found[rel] = (os.path.getsize(full), sha256Of(full, shouldStop))
    return found


def _copyTree(source: str, target: str, copyFile, shouldStop) -> None:
    mover = copyFile or (lambda a, b: chunkedCopy(a, b, shouldStop))
    if os.path.isfile(source):
        mover(source, target)
        return
    os.makedirs(target)
    for folder, dirs, files in os.walk(source):
        _checkStop(shouldStop)
        relFolder = os.path.relpath(folder, source)
        targetFolder = target if relFolder == '.' else os.path.join(target, relFolder)
        os.makedirs(targetFolder, exist_ok=True)
        for name in files:
            _checkStop(shouldStop)
            mover(os.path.join(folder, name), os.path.join(targetFolder, name))


def _newestWrite(path: str, cutoff: float) -> bool:
    """Whether anything in the folder ``path`` was written after ``cutoff``
    (stops at the first that was)."""
    try:
        if os.path.getmtime(path) > cutoff:
            return True
        for folder, dirs, files in os.walk(path):
            for name in dirs + files:
                if os.path.getmtime(os.path.join(folder, name)) > cutoff:
                    return True
    except OSError:
        return True  # cannot tell: leave it alone
    return False


def removeStaleScratch(folder: str, *, now: Optional[float] = None,
                       olderThan: float = STALE_SCRATCH_S) -> List[str]:
    """Remove the scratch folders an interrupted copy left in ``folder``:
    directories named exactly like this feature's scratch folders
    (``.imswitch-copy-`` and 8 characters) in which nothing was written for
    ``olderThan`` seconds. Nothing else is touched. Returns their names."""
    cutoff = (time.time() if now is None else now) - olderThan
    removed: List[str] = []
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    for name in sorted(names):
        full = os.path.join(folder, name)
        if (not _SCRATCH_NAME.match(name) or os.path.islink(full) or not os.path.isdir(full)
                or _newestWrite(full, cutoff)):
            continue
        shutil.rmtree(full, ignore_errors=True)
        if not os.path.lexists(full):
            removed.append(name)
    return removed


def _publish(partial: str, target: str) -> None:
    """Give the verified copy its name without ever replacing something.
    Raises FileExistsError when the name is taken."""
    if os.path.isdir(partial):
        if os.name == 'nt':
            os.rename(partial, target)  # Windows does not replace an existing folder
            return
        os.mkdir(target)  # claims the name atomically
        try:
            os.rename(partial, target)  # replaces only our own empty folder
        except BaseException:
            try:
                os.rmdir(target)
            except OSError:
                pass
            raise
        return
    try:
        os.link(partial, target)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS,
                               errno.EMLINK, errno.EXDEV, errno.EACCES, errno.EINVAL):
            raise
        # no hard links here (some network shares): a rename, once more checked
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, 'File exists', target) from None
        os.rename(partial, target)
        return
    os.unlink(partial)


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


def _scratchKeeper(scratch: str, shouldStop, every: float, clock) -> Callable[[], bool]:
    """A ``shouldStop`` that also renews the scratch folder's modification time
    every ``every`` seconds (it is called between blocks)."""
    last = [clock()]

    def keep() -> bool:
        now = clock()
        if now - last[0] >= every:
            last[0] = now
            try:
                os.utime(scratch)
            except OSError:
                pass  # the copy fails by itself if the destination is gone
        return bool(shouldStop is not None and shouldStop())

    return keep


def copyVerified(job: CopyJob, *, copyFile: Optional[Callable[[str, str], object]] = None,
                 shouldStop: Callable[[], bool] = lambda: False,
                 onScratch: Callable[[Optional[str]], None] = lambda path: None,
                 touchEvery: float = SCRATCH_TOUCH_S,
                 clock: Callable[[], float] = time.monotonic) -> CopyOutcome:
    """Copy ``job.source`` (file or directory) into ``job.destinationFolder``,
    verified, never overwriting. Never raises: a failure is an outcome with a
    reason. ``copyFile(src, dst)`` is the byte mover (replaceable in tests;
    the default copies in chunks and looks at ``shouldStop`` between them).
    ``onScratch(path)`` is told where the scratch folder is, and ``None`` when
    it is gone."""
    source = job.source.rstrip('/\\') or job.source
    name = os.path.basename(source)
    if not os.path.lexists(source):
        return CopyOutcome(job, False, reason=f'the original {source} does not exist (any more)')
    target = os.path.join(job.destinationFolder, name)
    if os.path.lexists(target):
        return CopyOutcome(job, False, reason=f'{target} already exists; it was not overwritten')
    problems = destinationProblems(job.destinationFolder)
    if problems:
        return CopyOutcome(job, False, reason=' '.join(problems))
    try:
        os.makedirs(job.destinationFolder, exist_ok=True)
    except OSError as error:
        return CopyOutcome(job, False, reason=f'the destination folder cannot be made ({error})')
    stale = tuple(removeStaleScratch(job.destinationFolder))
    try:
        scratch = tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=job.destinationFolder)
    except OSError as error:
        return CopyOutcome(job, False, staleRemoved=stale,
                           reason=f'the destination folder cannot be written ({error})')
    onScratch(scratch)
    try:
        partial = os.path.join(scratch, name)
        _copyTree(source, partial, copyFile, shouldStop)
        _checkStop(shouldStop)
        # the verify reads every byte again (minutes to hours for a big store):
        # renew the scratch folder's time so that nobody takes it for abandoned
        keepFresh = _scratchKeeper(scratch, shouldStop, touchEvery, clock)
        partialManifest = _manifest(partial, keepFresh)
        difference = _firstDifference(_manifest(source, keepFresh), partialManifest)
        if difference is not None:
            if not os.path.isdir(job.destinationFolder):
                raise OSError(errno.ENOENT, 'the destination folder is gone')
            return CopyOutcome(job, False, staleRemoved=stale,
                               reason=f'verification failed, the copy was removed: {difference}')
        nbytes = sum(max(size, 0) for size, _ in partialManifest.values())
        _checkStop(shouldStop)
        try:
            _publish(partial, target)
        except FileExistsError:  # appeared while copying
            return CopyOutcome(job, False, staleRemoved=stale,
                               reason=f'{target} appeared meanwhile; it was not overwritten')
        return CopyOutcome(job, True, destination=target, nbytes=nbytes, staleRemoved=stale)
    except CopyStopped:
        return CopyOutcome(job, False, stopped=True, staleRemoved=stale,
                           reason='ImSwitch was closing; the copy was stopped and removed')
    except Exception as error:  # noqa: BLE001 -- a failure is an outcome
        logger.warning('Copy of %s failed', source, exc_info=True)
        if not os.path.isdir(job.destinationFolder):
            return CopyOutcome(
                job, False, staleRemoved=stale,
                reason=f'the destination went away while copying ({type(error).__name__}: {error}); '
                       f'the unfinished copy was in {scratch} and is gone with it, or, if the '
                       f'destination comes back, is still there: delete that folder')
        return CopyOutcome(job, False, staleRemoved=stale,
                           reason=f'{type(error).__name__}: {error}')
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        onScratch(None)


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
        self._scratch: Optional[str] = None  # the running copy's scratch folder
        self._scratchLeft: List[str] = []  # scratch folders a close could not remove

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
            if thread.is_alive():
                # One long write that does not look at the stop flag (a custom
                # mover, a share that hangs): do not leave its scratch folder
                # behind when the process ends.
                # The removal runs on a daemon thread that the close waits for
                # only briefly: on a dead share it would hang as the worker does.
                scratch = self._scratch
                if scratch:
                    finished, _ = callWithTimeout(
                        lambda: shutil.rmtree(scratch, ignore_errors=True),
                        SCRATCH_REMOVE_WAIT_S, 'AfterRecordingScratchRemoval')
                    if not finished:
                        self._scratchLeft.append(scratch)
        return self.pending()

    def scratchLeft(self) -> List[str]:
        """Scratch folders the last :meth:`shutdown` could not remove in time
        (the share did not answer); they are to be removed by hand."""
        return list(self._scratchLeft)

    def _noteScratch(self, path: Optional[str]) -> None:
        self._scratch = path

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            if self._stop.is_set():
                continue
            try:
                outcome = self._copy(job, shouldStop=self._stop.is_set,
                                     onScratch=self._noteScratch, **self._copyKwargs)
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
