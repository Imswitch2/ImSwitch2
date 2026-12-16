"""Remember the Profile panel's custom fit formulas between sessions.

One file for both hosts of the shared panel (ImProcess's Profile, imcontrol's
Line Profile): the formula last fitted, and the most recent ones with the
start values each was used with. Only formulas that could be read are
remembered. Losing this file loses a convenience, so nothing here raises: an
unreadable file reads as empty and a failed write is dropped.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from imswitch.imcommon.model import dirtools

#: How many formulas are kept, most recent first.
MAX_RECENT = 10
#: Longest formula or start-value text kept; a guard against a file that
#: grows from pasted nonsense, far above anything typed by hand.
MAX_LENGTH = 500


def preferences_path() -> Path:
    return Path(dirtools.UserFileDirs.Config) / 'profile_fit_formulas.json'


def recent_formulas(path: Path | None = None) -> list[tuple[str, str]]:
    """``(formula, start values)`` pairs, most recent first."""
    try:
        content = json.loads((path or preferences_path()).read_text(encoding='utf-8'))
        entries = content.get('recent', [])
    except (OSError, ValueError, AttributeError):
        return []
    recent: list[tuple[str, str]] = []
    if not isinstance(entries, list):
        return recent
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        formula = entry.get('formula')
        starts = entry.get('start_values', '')
        if not isinstance(formula, str) or not formula.strip() or not isinstance(starts, str):
            continue
        if formula not in [known for known, _ in recent]:
            recent.append((formula, starts))
    return recent[:MAX_RECENT]


def remember_formula(formula: str, start_values: str = '', path: Path | None = None) -> None:
    """Put ``formula`` first in the remembered list, with its start values."""
    formula = str(formula or '').strip()
    start_values = str(start_values or '').strip()
    if not formula or len(formula) > MAX_LENGTH or len(start_values) > MAX_LENGTH:
        return
    target = path or preferences_path()
    recent = [(formula, start_values)] + [
        entry for entry in recent_formulas(target) if entry[0] != formula
    ]
    content = {
        'recent': [
            {'formula': known, 'start_values': starts}
            for known, starts in recent[:MAX_RECENT]
        ]
    }
    temp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            'w', encoding='utf-8', prefix='.profile_fit_', suffix='.tmp',
            dir=target.parent, delete=False,
        ) as handle:
            temp = handle.name
            json.dump(content, handle, indent=2)
            handle.write('\n')
        os.replace(temp, target)
        temp = None
    except OSError:
        pass
    finally:
        if temp is not None and os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass
