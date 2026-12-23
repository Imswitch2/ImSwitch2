"""No new hand-written colours in view code: use theme_tokens.

Status colours (errors, warnings, ok, muted text) come from
``imswitch.imcommon.view.guitools.theme_tokens``. View files that still write
colours (plot pens, napari overlays, exported figures, the Config Studio and
workflow editor palettes) are listed with how many they have; the count may go
down, never up. If a new data colour is right (a plot pen, an overlay), raise
that file's number in ``theme_colour_literals_baseline.json`` in the same
commit and say why in its message.
"""

import json
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_BASELINE = Path(__file__).with_name('theme_colour_literals_baseline.json')
_VIEW_DIRS = ('imcontrol/view', 'imcommon/view', 'improcess/view')
_LITERAL = re.compile(
    r"#[0-9A-Fa-f]{6}\b|#[0-9A-Fa-f]{3}\b(?![0-9A-Za-z])"
    r"|(?:color|background(?:-color)?)\s*:\s*(?:red|gray|grey|green|orange|yellow)\b"
    r"|QColor\(\s*'(?:red|gray|grey|green|orange|yellow)'\s*\)"
)


def countLiterals():
    counts = {}
    for viewDir in _VIEW_DIRS:
        for path in sorted((_ROOT / viewDir).rglob('*.py')):
            if '_test' in path.parts or path.name == 'theme_tokens.py':
                continue
            n = len(_LITERAL.findall(path.read_text(encoding='utf-8')))
            if n:
                counts[path.relative_to(_ROOT).as_posix()] = n
    return counts


def test_no_view_file_gains_colour_literals():
    baseline = json.loads(_BASELINE.read_text(encoding='utf-8'))
    grown = {f: (n, baseline.get(f, 0)) for f, n in countLiterals().items()
             if n > baseline.get(f, 0)}
    assert not grown, (
        'Hand-written colours added (file: now, allowed). Use theme_tokens '
        f'(statusStyle, tokens.DANGER, ...) or see this module docstring: {grown}')
