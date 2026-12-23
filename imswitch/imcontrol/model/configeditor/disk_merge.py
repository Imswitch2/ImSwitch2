"""Keep what ImControl saved into a setup while the Config Studio had it open.

ImControl writes some of its state into the running setup file (laser
presets, the focus-lock crop, rotator positions, panel layout, smart
microscopy modes, ...), patching only those sections. The Studio writes its
whole document. Saved without a look at the disk, the Studio's copy -- read
before ImControl's save -- silently replaced what ImControl had written.

At save, the file is compared with what it was when the Studio read it, key
by key down nested objects (ImControl patches deep: a rotator's
``namedPositions``, ``focusLock.frameCrop*``, a transform's entry):

- changed on disk only: the disk's version is kept (carried into the save);
- changed in the Studio only: the Studio's version is written;
- changed in both, differently: a conflict -- the Studio asks whether to
  write its version or keep the file's (:func:`resolve`).

Qt-free.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

_MISSING = object()


@dataclass
class DiskMerge:
    #: What to write: the Studio's document with the disk-only changes in.
    data: Dict[str, Any]
    #: Where the disk's version was taken (key paths).
    carried: List[Tuple[str, ...]] = field(default_factory=list)
    #: Where both changed, differently: the Studio's version is in ``data``.
    conflicts: List[Tuple[str, ...]] = field(default_factory=list)
    #: The disk's version at each conflict, for :func:`resolve`.
    disk: Dict[Tuple[str, ...], Any] = field(default_factory=dict)


def label(path: Tuple[str, ...]) -> str:
    return '.'.join(str(part) for part in path)


def _set(document, path, value):
    *parents, last = path
    for part in parents:
        document = document[part]
    if value is _MISSING:
        document.pop(last, None)
    else:
        document[last] = copy.deepcopy(value)


def merge_disk_changes(disk_at_open: Dict, disk_now: Dict, studio_at_open: Dict,
                       studio_now: Dict, to_write: Dict) -> DiskMerge:
    """``to_write`` with what changed on disk since the Studio read it
    (``disk_at_open`` -> ``disk_now``) and the Studio did not change
    (``studio_at_open`` -> ``studio_now``) taken from the disk."""
    out = DiskMerge(copy.deepcopy(to_write))

    def walk(path, before, now, studioBefore, studioNow, written):
        if before == now:
            return                                      # not changed on disk
        if studioBefore == studioNow:
            _set(out.data, path, now)
            out.carried.append(path)
            return
        if all(isinstance(v, dict) for v in (before, now, studioBefore, studioNow, written)):
            for key in dict.fromkeys([*before, *now]):
                walk(path + (key,), before.get(key, _MISSING), now.get(key, _MISSING),
                     studioBefore.get(key, _MISSING), studioNow.get(key, _MISSING),
                     written.get(key, _MISSING))
            return
        if written != now:
            out.conflicts.append(path)
            out.disk[path] = now

    for key in dict.fromkeys([*disk_at_open, *disk_now]):
        walk((key,), disk_at_open.get(key, _MISSING), disk_now.get(key, _MISSING),
             studio_at_open.get(key, _MISSING), studio_now.get(key, _MISSING),
             to_write.get(key, _MISSING))
    return out


def resolve(merge: DiskMerge, keep_disk: bool) -> DiskMerge:
    """At every conflict, the Studio's version (as merged) or the disk's."""
    if keep_disk:
        for path in merge.conflicts:
            _set(merge.data, path, merge.disk[path])
        merge.carried.extend(merge.conflicts)
    merge.conflicts = []
    return merge
