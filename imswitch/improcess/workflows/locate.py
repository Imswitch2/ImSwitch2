"""Where a relative path typed on the command line is looked for.

A path written at the prompt is relative to where you are. When nothing
is there, the folders the person has set as "where my data is" are tried, so
``--input cell.h5`` finds a fresh recording without a long path:

1. the current directory (always first, and the only place for ``--out``);
2. ImProcess's *Default folders* data folder (``dataFolder`` in
   ``improcess_options.json``, Preferences > Default folders...);
3. ImControl's Recordings folder (``recording.outputFolder`` in
   ``imcontrol_options.json``, Preferences > Recordings folder..., default
   ``<user files>/recordings``). The settings file is read as JSON here;
   ImControl is not imported. The per-day subfolder the Recording widget adds
   is not searched: name it in the path (``2026-12-02/cell.h5``).

Nothing here is used for a ``path:`` written inside a workflow file, which
stays relative to that file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from imswitch.imcommon.model import dirtools

IMCONTROL_OPTIONS = "imcontrol_options.json"


def _imcontrol_recordings_folder() -> str:
    default = os.path.join(dirtools.UserFileDirs.Root, "recordings")
    try:
        with open(os.path.join(dirtools.UserFileDirs.Config, IMCONTROL_OPTIONS), encoding="utf-8") as file:
            folder = (json.load(file).get("recording") or {}).get("outputFolder")
    except Exception:  # noqa: BLE001 -- missing or unreadable: the default
        return default
    return folder if isinstance(folder, str) and folder.strip() else default


def default_folders() -> list[tuple[str, str]]:
    """``(what it is, folder)`` for each configured data folder, in lookup order."""
    from imswitch.improcess.model.folder_preferences import load_folder_preferences

    found = []
    data = load_folder_preferences().dataFolder
    if data.strip():
        found.append(("the ImProcess default data folder", os.path.expanduser(data.strip())))
    found.append(("the ImControl recordings folder", os.path.expanduser(_imcontrol_recordings_folder())))
    return found


def candidates(text: str, first: tuple[str, str] | None = None) -> list[tuple[str, Path]]:
    """``(where, path)`` for every place a relative ``text`` is tried, in order.
    ``first`` names a folder that goes before the current directory."""
    bases = ([first] if first else []) + [("the current directory", os.getcwd())] + default_folders()
    return [(label, Path(os.path.abspath(os.path.join(base, text)))) for label, base in bases]


def locate(text: str, first: tuple[str, str] | None = None):
    """``(path, where, tried)``: the first existing candidate for a relative
    ``text`` (``path`` is ``None`` when none exists); ``where`` names its
    folder, and ``tried`` lists every path looked at."""
    tried = candidates(text, first)
    for label, path in tried:
        if path.exists():
            return path, label, tried
    return None, "", tried
