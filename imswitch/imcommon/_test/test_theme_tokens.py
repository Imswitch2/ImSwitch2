"""The theme's colour tokens: every placeholder resolves, the skin names no
raw colours, and the status colours stay readable on the dark background."""

import re
from pathlib import Path

import pytest

from imswitch.imcommon.view.guitools import theme_tokens as tokens

_SKIN = Path(__file__).resolve().parents[2] / '_data' / 'midnight.qss'
_HEX = re.compile(r'#[0-9A-Fa-f]{6}\b')


def test_every_token_is_a_hex_colour():
    for name, value in tokens.PALETTE.items():
        assert re.fullmatch(r'#[0-9A-F]{6}', value), (name, value)


def test_skin_names_colours_only_through_tokens():
    template = _SKIN.read_text(encoding='utf-8')
    assert not _HEX.findall(template)
    assert tokens.placeholders(template) <= set(tokens.PALETTE)


def test_rendered_skin_has_no_placeholder_left():
    rendered = tokens.render(_SKIN.read_text(encoding='utf-8'))
    assert '@{' not in rendered


def test_unknown_token_raises():
    with pytest.raises(KeyError):
        tokens.render('color: @{no-such-token};')


@pytest.mark.parametrize('name', ['TEXT', 'MUTED', 'OK', 'WARN', 'DANGER'])
@pytest.mark.parametrize('background', ['BACKGROUND', 'SURFACE', 'RAISED'])
def test_foregrounds_keep_aa_contrast(name, background):
    ratio = tokens.contrastRatio(getattr(tokens, name), getattr(tokens, background))
    assert ratio >= 4.5, f'{name} on {background}: {ratio:.2f}'


@pytest.mark.parametrize('text, fill', [
    ('TEXT_STRONG', 'DANGER_FILL'), ('TEXT_STRONG', 'WARN_FILL'),
    ('TEXT_STRONG', 'NEUTRAL_FILL'), ('BACKGROUND', 'OK_FILL'),
])
def test_text_on_fills_keeps_aa_contrast(text, fill):
    assert tokens.contrastRatio(getattr(tokens, text), getattr(tokens, fill)) >= 4.5


def test_status_style():
    assert tokens.statusStyle(None) == ''
    assert tokens.statusStyle('error') == f'color: {tokens.DANGER};'
    assert tokens.statusStyle('warning', bold=True) == f'color: {tokens.WARN}; font-weight: bold;'
    with pytest.raises(ValueError):
        tokens.statusStyle('purple')
