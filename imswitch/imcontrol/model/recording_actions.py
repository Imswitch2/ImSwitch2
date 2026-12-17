"""What ImControl does with the files a recording or snap has written.

Qt-free. Preferences > After recording... edits a list of
:class:`AfterRecordingAction`; they describe the computer and its user (which
NAS the group copies to, which script this person runs on a file), so they
live in ``after_recording_actions.json`` in the user config folder, like the
other per-computer settings, and not in a setup file.

Three kinds of action exist:

``copy``
    Copy each written file (a Zarr directory as a whole) into a destination
    folder, verified; see :mod:`imswitch.imcontrol.model.recording_copy`.
``open_in_improcess``
    Open the files in ImProcess as File > Open does.
``script``
    Run a script file with ``paths`` and ``kind`` as inputs. A script can move
    hardware, so it is held while anything acquires; see
    :mod:`imswitch.imcontrol.model.recording_action_runner`.

An action that cannot work (unknown kind, missing script, a destination that
cannot be written) is never dropped silently: it stays in the list, is kept
when the file is saved, and every :func:`validate` problem is shown to the
user and logged when the action would have run.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import string
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from imswitch.imcommon.model import dirtools

ACTIONS_FILENAME = 'after_recording_actions.json'

KIND_COPY = 'copy'
KIND_OPEN_IN_IMPROCESS = 'open_in_improcess'
KIND_SCRIPT = 'script'
KINDS = (KIND_COPY, KIND_OPEN_IN_IMPROCESS, KIND_SCRIPT)

#: What a record of written files is about.
FILES_RECORDING = 'recording'
FILES_SNAP = 'snap'

APPLIES_RECORDINGS = 'recordings'
APPLIES_SNAPS = 'snaps'
APPLIES_BOTH = 'both'
APPLIES_TO = (APPLIES_RECORDINGS, APPLIES_SNAPS, APPLIES_BOTH)

#: Placeholders a copy destination may contain.
PLACEHOLDERS = ('date', 'setup')


@dataclass(frozen=True)
class FilesWritten:
    """Files a successful recording or a snap has written and closed.

    ``paths`` are files or Zarr directories on disk (a RAM-only recording
    writes none and produces no record); ``kind`` is ``'recording'`` or
    ``'snap'``; ``detectors`` the detectors whose data they hold;
    ``saveFormat`` ``'hdf5'``, ``'tiff'`` or ``'zarr'`` (``''`` unknown).
    """
    paths: Tuple[str, ...]
    kind: str = FILES_RECORDING
    detectors: Tuple[str, ...] = ()
    saveFormat: str = ''
    #: The recording ended before its planned end and kept what it recorded
    #: (marked ``stopped_early`` in the file). Copies still apply; scripts and
    #: "open in ImProcess" skip it unless the action has ``includeStoppedEarly``.
    stoppedEarly: bool = False


def saveFormatOfPath(path: str) -> str:
    """The save format a written path belongs to, from its name."""
    lowered = str(path).lower().rstrip('/\\')
    if lowered.endswith('.zarr'):
        return 'zarr'
    if lowered.endswith(('.h5', '.hdf5')):
        return 'hdf5'
    if lowered.endswith(('.tif', '.tiff')):
        return 'tiff'
    return ''


@dataclass
class AfterRecordingAction:
    kind: str
    enabled: bool = True
    #: ``copy``: destination folder; may contain ``{date}`` and ``{setup}``.
    destination: str = ''
    #: ``script``: path of the script file.
    script: str = ''
    appliesTo: str = APPLIES_BOTH
    #: ``copy``: also copy while anything acquires (default: wait until it has
    #: ended, so the copy does not compete with the next recording for the disk).
    copyWhileAcquiring: bool = False
    #: ``script`` and ``open_in_improcess``: also act on a recording that
    #: stopped early (default: skip it, and say so).
    includeStoppedEarly: bool = False
    #: Keys of the file entry this version does not know, written back as read.
    extra: Dict[str, Any] = field(default_factory=dict)

    def appliesToKind(self, filesKind: str) -> bool:
        if self.appliesTo == APPLIES_BOTH:
            return True
        return self.appliesTo == (APPLIES_RECORDINGS if filesKind == FILES_RECORDING
                                  else APPLIES_SNAPS)

    def describe(self) -> str:
        """One line naming the action, for messages."""
        if self.kind == KIND_COPY:
            return f'copy to {self.destination or "(no folder)"}'
        if self.kind == KIND_SCRIPT:
            return f'run script {self.script or "(no script)"}'
        if self.kind == KIND_OPEN_IN_IMPROCESS:
            return 'open in ImProcess'
        return f'action of unknown kind {self.kind!r}'

    def toDict(self) -> Dict[str, Any]:
        if '_raw' in self.extra:  # an entry that was not an object at all
            return self.extra['_raw']
        content = dict(self.extra)
        content.update({'kind': self.kind, 'enabled': bool(self.enabled),
                        'appliesTo': self.appliesTo})
        if self.kind == KIND_COPY or self.destination:
            content['destination'] = self.destination
        if self.kind == KIND_SCRIPT or self.script:
            content['script'] = self.script
        if self.includeStoppedEarly:
            content['includeStoppedEarly'] = True
        if self.copyWhileAcquiring:
            content['copyWhileAcquiring'] = True
        return content

    @classmethod
    def fromDict(cls, content: Any) -> 'AfterRecordingAction':
        if not isinstance(content, dict):
            return cls(kind='', enabled=False, extra={'_raw': content})
        known = {'kind', 'enabled', 'destination', 'script', 'appliesTo', 'includeStoppedEarly',
                 'copyWhileAcquiring'}
        return cls(
            kind=str(content.get('kind', '')),
            enabled=bool(content.get('enabled', True)),
            destination=str(content.get('destination') or ''),
            script=str(content.get('script') or ''),
            appliesTo=str(content.get('appliesTo', APPLIES_BOTH)),
            includeStoppedEarly=content.get('includeStoppedEarly') is True,
            copyWhileAcquiring=content.get('copyWhileAcquiring') is True,
            extra={key: value for key, value in content.items() if key not in known},
        )


@dataclass
class LoadResult:
    actions: List[AfterRecordingAction]
    #: Readable problems with the file itself (unreadable, wrong shape).
    problems: List[str] = field(default_factory=list)


def actionsFilePath() -> str:
    return os.path.join(dirtools.UserFileDirs.Config, ACTIONS_FILENAME)


def loadActions(path: Optional[str] = None) -> LoadResult:
    """The saved actions; none when the file is missing. Never raises: a file
    that cannot be read is reported in ``problems`` and no action runs from it."""
    path = path or actionsFilePath()
    try:
        with open(path, encoding='utf-8') as file:
            content = json.load(file)
    except FileNotFoundError:
        return LoadResult([])
    except (OSError, ValueError) as error:
        return LoadResult([], [f'Could not read {path} ({error}); no action runs '
                               f'until it is fixed or saved again.'])
    entries = content.get('actions') if isinstance(content, dict) else None
    if not isinstance(entries, list):
        return LoadResult([], [f'{path} has no "actions" list; no action runs from it.'])
    return LoadResult([AfterRecordingAction.fromDict(entry) for entry in entries])


def saveActions(actions: List[AfterRecordingAction], path: Optional[str] = None) -> None:
    """Write the actions, keeping any other top-level key of the file.
    Raises OSError when it cannot be written."""
    path = path or actionsFilePath()
    try:
        with open(path, encoding='utf-8') as file:
            previous = json.load(file)
        content = dict(previous) if isinstance(previous, dict) else {}
    except (OSError, ValueError):
        content = {}
    content['version'] = 1
    content['actions'] = [action.toDict() for action in actions]
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    temporary = f'{path}.{os.getpid()}.tmp'
    with open(temporary, 'w', encoding='utf-8') as file:
        json.dump(content, file, indent=4, sort_keys=True)
    os.replace(temporary, path)


def setupLabel(setupFileName: Optional[str]) -> str:
    """The setup's name for a folder name: the file stem, without anything
    a folder name cannot hold."""
    stem = os.path.splitext(os.path.basename(str(setupFileName or '')))[0]
    return re.sub(r'[^\w.\-]+', '_', stem).strip('._') or 'setup'


def expandDestination(template: str, *, setup: Optional[str] = None,
                      today: Optional[_dt.date] = None) -> str:
    """Fill ``{date}`` (YYYY-MM-DD) and ``{setup}`` into a destination
    template. Raises ValueError naming a placeholder or brace it cannot use."""
    today = today or _dt.date.today()
    values = {'date': today.isoformat(), 'setup': setupLabel(setup)}
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as error:
        raise ValueError(f'The destination {template!r} has a stray brace ({error}); '
                         f'use {{date}} and {{setup}} only.') from None
    for _literal, name, spec, conversion in parsed:
        if name is None:
            continue
        if name not in values or spec or conversion:
            raise ValueError(
                f'The destination has the placeholder {{{name}}}, which is not '
                f'known; use {{date}} and {{setup}}.')
    return os.path.expanduser(template.format(**values))


def destinationProblems(folder: str) -> List[str]:
    """Why files cannot be copied into ``folder`` now, as sentences; empty
    when they can. Touches the file system, and a share can be slow or hang:
    call it on a worker thread, never on the window's thread."""
    anchor = os.path.abspath(folder)
    while anchor and not os.path.exists(anchor):
        parent = os.path.dirname(anchor)
        if parent == anchor:
            break
        anchor = parent
    if not os.path.isdir(anchor):
        return [f'The destination {folder!r} would be inside {anchor!r}, which is not a folder.']
    if not os.access(anchor, os.W_OK | os.X_OK):
        return [f'The destination {folder!r} cannot be written: {anchor!r} is not writable by this user.']
    return []


def scriptProblems(script: str) -> List[str]:
    """Why the script file cannot be run, as sentences; empty when it can.
    Touches the file system (a share can hang): worker thread only."""
    if not os.path.isfile(os.path.expanduser(script)):
        return [f'The script file {script!r} does not exist.']
    return []


def callWithTimeout(function, timeout: float, name: str = 'AfterRecordingProbe'):
    """Run ``function()`` on a daemon thread and wait at most ``timeout``
    seconds. Returns ``(finished, result)``; an exception of ``function``
    becomes its ``result``. A call that does not finish is left behind (a
    thread stuck on a dead share cannot be stopped) and never blocks the caller
    for longer than ``timeout``."""
    box: List[Any] = []

    def run():
        try:
            box.append(function())
        except Exception as error:  # noqa: BLE001
            box.append(error)

    thread = threading.Thread(target=run, daemon=True, name=name)
    thread.start()
    thread.join(timeout)
    return (True, box[0]) if box else (False, None)


def validate(action: AfterRecordingAction, *, setup: Optional[str] = None,
             probe: bool = True) -> List[str]:
    """Why ``action`` cannot work now, as readable sentences; empty when it can.

    Looks at the file system (script present, destination writable), so the
    answer is for this moment; the runner asks again each time it would run.
    ``probe=False`` leaves the destination's file system alone (it may be a
    network share that hangs) and checks only what the text says; the copy
    worker and the dialog's background check do the probing.
    """
    problems: List[str] = []
    if action.kind not in KINDS:
        problems.append(f'Unknown action kind {action.kind!r} (expected one of '
                        f'{", ".join(KINDS)}); it is not run.')
        return problems
    if action.appliesTo not in APPLIES_TO:
        problems.append(f'Unknown "applies to" {action.appliesTo!r} (expected one of '
                        f'{", ".join(APPLIES_TO)}).')
    if action.kind == KIND_COPY:
        if not action.destination.strip():
            problems.append('The copy action has no destination folder.')
            return problems
        try:
            folder = expandDestination(action.destination, setup=setup)
        except ValueError as error:
            problems.append(str(error))
            return problems
        if not os.path.isabs(folder):
            problems.append(f'The destination {folder!r} is not an absolute path.')
            return problems
        if probe:
            problems.extend(destinationProblems(folder))
    elif action.kind == KIND_SCRIPT:
        if not action.script.strip():
            problems.append('The script action has no script file.')
        elif not os.path.isfile(os.path.expanduser(action.script)):
            problems.append(f'The script file {action.script!r} does not exist.')
    return problems
