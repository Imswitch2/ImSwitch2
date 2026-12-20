"""Named dock layouts, kept per setup in the user folder. Qt-free.

View > Layouts in ImControl and in ImProcess saves the panel arrangement under
a name and switches between saved ones. On a shared rig the person aligning
and the person imaging each keep their own. A layout is what the main view's
``getLayoutState()`` returns (the same state persisted between sessions),
stored in the user config folder -- ImControl's in ``gui_layouts.json``,
ImProcess's in ``improcess_layouts.json`` -- under the setup file it was saved
for: the same panel names mean different things on different microscopes.

Restoring is the view's ``setLayoutState``: a panel the layout does not
mention (added to the setup since) goes where a fresh layout would put it, and
a layout that names a panel the setup no longer has restores without it.
Layouts are passive; nothing here touches hardware.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Dict, List, Optional

from imswitch.imcommon.model import dirtools

LAYOUTS_FILENAME = 'gui_layouts.json'
#: ImProcess's layouts: its own panels, so its own file.
IMPROCESS_LAYOUTS_FILENAME = 'improcess_layouts.json'

#: The entry that puts the setup's own arrangement back; not a stored name.
DEFAULT_LAYOUT_LABEL = 'Default layout'


def layoutsFilePath(fileName: str = LAYOUTS_FILENAME) -> str:
    return os.path.join(dirtools.UserFileDirs.Config, fileName)


def checkedName(name: Any) -> str:
    """The name as it is stored: trimmed. Raises ValueError for one that
    cannot be (empty, a control character, the reserved default's name).
    Everything else is allowed: quotes, slashes, accents, emoji."""
    text = str(name or '').strip()
    if not text:
        raise ValueError('Enter a name for the layout.')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError('The name cannot contain control characters or line breaks.')
    if text.casefold() == DEFAULT_LAYOUT_LABEL.casefold():
        raise ValueError(f'“{DEFAULT_LAYOUT_LABEL}” is the setup’s own arrangement; '
                         f'choose another name.')
    if len(text) > 100:
        raise ValueError('The name is longer than 100 characters.')
    return text


def setupKey(setupFileName: Optional[str]) -> str:
    """The key a setup's layouts are stored under: its file name, as
    ImControl's options name it (the folder part is kept, so two setups with
    one file name in different folders stay apart)."""
    return str(setupFileName or '').replace('\\', '/') or '(no setup)'


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding='utf-8') as file:
            content = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(content, dict):
        raise ValueError(f'expected a JSON object, found {type(content).__name__}')
    return content


def _layoutsOf(content: Dict[str, Any], setup: str) -> Dict[str, Any]:
    setups = content.get('setups')
    entry = setups.get(setup) if isinstance(setups, dict) else None
    layouts = entry.get('layouts') if isinstance(entry, dict) else None
    return layouts if isinstance(layouts, dict) else {}


def listLayouts(setup: Optional[str], path: Optional[str] = None) -> List[str]:
    """The saved names for ``setup``, alphabetically. Never raises: a file
    that cannot be read has none (and is left alone until the next save)."""
    try:
        content = _read(path or layoutsFilePath())
    except (OSError, ValueError):
        return []
    return sorted(_layoutsOf(content, setupKey(setup)), key=lambda n: (n.casefold(), n))


def loadLayout(setup: Optional[str], name: str, path: Optional[str] = None) -> Optional[dict]:
    """The state saved under ``name``, or None when there is none."""
    try:
        state = _layoutsOf(_read(path or layoutsFilePath()), setupKey(setup)).get(name)
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def keepUnreadable(path: str) -> str:
    """Rename the file at ``path`` to ``<name>.bad-<timestamp>`` (never over an
    existing file) and return that path. Raises OSError when it cannot."""
    stamp = time.strftime('%Y%m%d-%H%M%S')
    kept, n = f'{path}.bad-{stamp}', 1
    while os.path.lexists(kept):
        n += 1
        kept = f'{path}.bad-{stamp}-{n}'
    os.rename(path, kept)
    return kept


def saveLayout(setup: Optional[str], name: str, state: dict, path: Optional[str] = None,
               onKeptUnreadable: Optional[Callable[[str], None]] = None) -> str:
    """Store ``state`` under ``name`` (replacing a layout of that name);
    returns the stored name. Raises ValueError for a name that cannot be used
    and OSError when the file cannot be written. The other setups' layouts and
    any key this version does not know are kept. A layouts file that cannot be
    read is not overwritten: it is kept as ``<name>.bad-<timestamp>`` first and
    ``onKeptUnreadable(path of the kept copy)`` is called, so that the user
    can be told (when it cannot be kept either, OSError, and nothing is written)."""
    name = checkedName(name)
    path = path or layoutsFilePath()
    key = setupKey(setup)
    try:
        content = _read(path)
    except (OSError, ValueError):
        kept = keepUnreadable(path)  # unreadable: a new file is started, the old one is kept
        content = {}
        if onKeptUnreadable is not None:
            onKeptUnreadable(kept)
    setups = content.setdefault('setups', {})
    entry = setups.setdefault(key, {})
    entry.setdefault('layouts', {})[name] = json.loads(json.dumps(state))  # JSON-safe, or it raises
    _write(path, content)
    return name


def deleteLayout(setup: Optional[str], name: str, path: Optional[str] = None) -> bool:
    """Remove the layout; False when there was none."""
    path = path or layoutsFilePath()
    key = setupKey(setup)
    try:
        content = _read(path)
    except (OSError, ValueError):
        return False
    layouts = _layoutsOf(content, key)
    if name not in layouts:
        return False
    del layouts[name]
    _write(path, content)
    return True


def _write(path: str, content: Dict[str, Any]) -> None:
    content['version'] = 1
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    temporary = f'{path}.{os.getpid()}.tmp'
    with open(temporary, 'w', encoding='utf-8') as file:
        json.dump(content, file, indent=2, sort_keys=True, ensure_ascii=False)
    os.replace(temporary, path)
