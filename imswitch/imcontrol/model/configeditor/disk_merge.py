"""Keep what ImControl saved into a setup while the Config Studio had it open.

ImControl writes some of its state into the running setup file (laser
presets, the focus-lock crop, rotator positions, panel layout, smart
microscopy modes, ...), patching only those sections. The Studio writes its
whole document. Saved without a look at the disk, the Studio's copy -- read
before ImControl's save -- silently replaced what ImControl had written.

At save, the file is compared with what it was when the Studio read it, a
top-level section at a time:

- changed on disk only: the disk's version is kept (carried into the save);
- changed in the Studio only: the Studio's version is written;
- changed in both, differently: a conflict -- the Studio asks before it
  replaces the disk's version.

Qt-free.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List

_MISSING = object()


@dataclass
class DiskMerge:
    #: What to write: the Studio's document with the disk-only changes in.
    data: Dict[str, Any]
    #: The sections taken from the disk.
    carried: List[str] = field(default_factory=list)
    #: The sections both changed, differently: the Studio's version wins
    #: only if the user says so.
    conflicts: List[str] = field(default_factory=list)


def merge_disk_changes(disk_at_open: Dict, disk_now: Dict, studio_at_open: Dict,
                       studio_now: Dict, to_write: Dict) -> DiskMerge:
    """``to_write`` with the sections that changed on disk since the Studio
    read it (``disk_at_open`` -> ``disk_now``) and that the Studio did not
    change (``studio_at_open`` -> ``studio_now``) taken from the disk."""
    data = copy.deepcopy(to_write)
    out = DiskMerge(data)
    keys = list(dict.fromkeys([*disk_at_open, *disk_now]))
    for key in keys:
        before = disk_at_open.get(key, _MISSING)
        now = disk_now.get(key, _MISSING)
        if before == now:
            continue                                    # not changed on disk
        studioChanged = studio_at_open.get(key, _MISSING) != studio_now.get(key, _MISSING)
        if not studioChanged:
            if now is _MISSING:
                data.pop(key, None)
            else:
                data[key] = copy.deepcopy(now)
            out.carried.append(key)
        elif data.get(key, _MISSING) != now:
            out.conflicts.append(key)
    return out
