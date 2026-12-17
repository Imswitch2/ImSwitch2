""" The user folder (``ImSwitchConfig``) as a shared, possibly unwritable place.

Two things can go wrong with it that ImSwitch used to meet with a traceback or
with silence:

* A second ImSwitch starts on the same folder. Both write the same log file,
  options and saved state, and the hardware is contended.
  :func:`lockUserFolder` takes an operating-system lock on a file in the
  folder for the life of the process. The system drops it when the process
  ends, however it ends, so a crash leaves nothing stale behind.
* The folder cannot be written (permissions, read-only mount, full disk).
  :func:`reportUnwritable` says so once, in one sentence, and the caller goes
  on without saving.

Everything here degrades to a logged warning: nothing in it may stop a start.
"""
import errno
import os
import tempfile
from dataclasses import dataclass

from .logging import initLogger

LOCK_FILE_NAME = '.lock'

#: Set to anything but '' or '0' to start although another ImSwitch holds the
#: user folder, without asking. For unattended runs (the ``imswitch.testing``
#: runner sets it); a person starting ImSwitch is asked instead.
ALLOW_SECOND_INSTANCE_ENV = 'IMSWITCH_ALLOW_SECOND_INSTANCE'

# The lock is on the first byte; the pid is written after it, because on
# Windows a locked byte cannot be read by the other process asking who holds it.
_PID_OFFSET = 16

_WRITE_ERRNOS = {errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC,
                 errno.ENOTDIR, errno.EISDIR, getattr(errno, 'EDQUOT', errno.ENOSPC)}

_heldLock = None        # (file descriptor, path) while this process holds it
_reported = set()


@dataclass
class LockResult:
    #: 'acquired', 'held' (another live process holds it) or 'unavailable'
    #: (the lock could not be taken for another reason; start anyway).
    status: str
    pid: int = None
    error: str = ''


def allowSecondInstanceFromEnvironment():
    return os.environ.get(ALLOW_SECOND_INSTANCE_ENV, '').strip() not in ('', '0')


def lockUserFolder(folder=None):
    """ Takes the user folder's lock for this process. Never raises. """
    global _heldLock
    from . import dirtools
    path = os.path.join(folder or dirtools.UserFileDirs.Root, LOCK_FILE_NAME)
    if _heldLock is not None and _heldLock[1] == path:
        return LockResult('acquired', os.getpid())
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as error:
        return LockResult('unavailable', error=_reason(error))
    try:
        try:
            _lockByte(descriptor)
        except OSError as error:
            if _isContention(error):
                os.close(descriptor)
                return LockResult('held', _readPid(path))
            raise
        text = f'{"locked":<{_PID_OFFSET}}{os.getpid()}\n'.encode()
        try:
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(descriptor, text)
        except OSError:
            pass    # held all the same; only the pid for the other side is missing
    except OSError as error:
        os.close(descriptor)
        return LockResult('unavailable', error=_reason(error))
    _heldLock = (descriptor, path)
    return LockResult('acquired', os.getpid())


def releaseUserFolderLock():
    """ Gives the lock up (the system does it at exit anyway; tests call this). """
    global _heldLock
    if _heldLock is None:
        return
    descriptor, _path = _heldLock
    _heldLock = None
    try:
        os.close(descriptor)
    except OSError:
        pass


def _lockByte(descriptor):
    if os.name == 'nt':
        import msvcrt
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _isContention(error):
    if os.name == 'nt':
        return error.errno in (errno.EACCES, errno.EDEADLK, 36)
    return isinstance(error, BlockingIOError) or error.errno in (errno.EAGAIN, errno.EACCES)


def _readPid(path):
    try:
        with open(path, 'rb') as file:
            file.seek(_PID_OFFSET)
            return int(file.read(32).decode(errors='replace').strip())
    except (OSError, ValueError):
        return None


def secondInstanceMessage(pid, folder):
    who = f' (pid {pid})' if pid else ''
    return (f'ImSwitch2 is already running with this user folder{who}.\n\n{folder}\n\n'
            f'Close it first, or start with another user folder. Two instances share '
            f'the log file, options and saved state, and compete for the hardware.')


def _reason(error):
    return error.strerror or str(error) or type(error).__name__


def isWriteError(error):
    """ Whether ``error`` says a file or folder cannot be written. """
    return isinstance(error, PermissionError) or (
        isinstance(error, OSError) and error.errno in _WRITE_ERRNOS)


def checkWritable(folder):
    """ None when a file can be created in ``folder``, else the OSError. """
    try:
        handle, temporary = tempfile.mkstemp(prefix='.write-test-', dir=folder)
    except OSError as error:
        return error
    os.close(handle)
    try:
        os.unlink(temporary)
    except OSError:
        pass
    return None


def reportUnwritable(error, what=None, folder=None):
    """ One readable warning that the user folder cannot be written. The first
    one says what it means; later ones, which name what was not saved, are
    short. Returns the message. """
    from . import dirtools
    folder = folder or dirtools.UserFileDirs.Root
    reason = _reason(error)
    if (folder, reason) not in _reported:
        _reported.add((folder, reason))
        message = (f'The user folder {folder} cannot be written ({reason}); settings, '
                   f'logs and recordings defaults will not be saved.')
        if what:
            message += f' Not saved: {what}.'
    else:
        message = f'Not saved, the user folder cannot be written ({reason}): {what or "a file"}.'
    initLogger('user folder').warning(message)
    return message
