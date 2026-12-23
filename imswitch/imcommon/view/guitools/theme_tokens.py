"""Colour tokens of the midnight theme (Qt-free).

One home for every colour of the application stylesheet and for the status
colours panels give their own labels. ``midnight.qss`` names colours as
``@{token}``; :func:`render` substitutes them. Panels use :func:`statusStyle`
(or the semantic constants) instead of writing hex values, so an error looks
the same in every panel and stays readable on the dark background.

Plot, image-overlay and figure colours (napari shapes, pyqtgraph pens,
exported figures) are data colours, not theme colours, and stay where they
are drawn.
"""

import re

# --- Semantic tokens ------------------------------------------------------
# Backgrounds, from the window outwards.
BACKGROUND = '#0B1929'      # window and panels
SURFACE = '#11263B'         # inputs, buttons, tabs (base stylesheet)
RAISED = '#182F45'          # buttons of the skin
BORDER = '#38516A'

# Text. MUTED is for secondary text (hints, "no data", disabled-looking
# labels); it keeps 4.5:1 on BACKGROUND and SURFACE.
TEXT = '#EEECE5'
TEXT_STRONG = '#FAF6EF'
MUTED = '#8FA3B3'

ACCENT = '#375B79'          # selection, checked buttons
FOCUS = '#B0CEE0'

# Status. Each foreground keeps at least 4.5:1 on BACKGROUND and SURFACE
# (tested), unlike the dark reds and greens panels used before (#b00020 on
# the navy background is 2.4:1).
OK = '#8ADBB7'              # running, locked, connected (the Run mint)
WARN = '#E8A94F'
DANGER = '#F28B7D'

# Status fills, for chips and primary destructive buttons; text on them is
# TEXT_STRONG (OK_FILL takes BACKGROUND text, like the Run button).
OK_FILL = '#8ADBB7'
WARN_FILL = '#7A5418'
DANGER_FILL = '#742D43'
NEUTRAL_FILL = '#2A4054'

# --- Component palette of midnight.qss -------------------------------------
# Named by where the stylesheet uses them; several share a value with a
# semantic token above and are written as that token.
PALETTE = {
    # semantic
    'background': BACKGROUND,
    'surface': SURFACE,
    'raised': RAISED,
    'border': BORDER,
    'text': TEXT,
    'text-strong': TEXT_STRONG,
    'muted': MUTED,
    'accent': ACCENT,
    'focus': FOCUS,
    'ok': OK,
    'warn': WARN,
    'danger': DANGER,
    'ok-fill': OK_FILL,
    'warn-fill': WARN_FILL,
    'danger-fill': DANGER_FILL,
    'neutral-fill': NEUTRAL_FILL,
    # buttons
    'button-shadow': '#071422',
    'button-hover': '#28465F',
    'button-hover-border': '#68869F',
    'button-pressed': '#102338',
    'button-pressed-border': '#7395AF',
    'button-disabled-text': '#8294A4',
    'button-disabled-border': '#263B50',
    'button-disabled': '#132539',
    # run / live / emission (mint) and stop (wine)
    'ok-border': '#75BDA0',
    'ok-hover': '#A2E3C6',
    'ok-pressed': '#72C5A1',
    'ok-disabled': '#70978A',
    'ok-disabled-border': '#587568',
    'danger-fill-border': '#A85D70',
    'danger-fill-hover': '#89394F',
    'danger-fill-pressed': '#642639',
    # editors
    'input': '#0D2031',
    'input-border': '#3D566B',
    # containers
    'menu-border': '#415D73',
    'menu-separator': '#30475B',
    'group-border': NEUTRAL_FILL,
    'header': '#172E42',
    'header-text': '#D5DFE6',
    'header-border': '#3A5368',
    'tab-rule': '#21384C',
    'tab-rule-selected': '#9CBACD',
    'splitter': '#213749',
    'splitter-hover': '#62859F',
    # sliders, progress, scroll bars, tool tips
    'groove': '#284155',
    'groove-fill': '#7498B4',
    'handle-border': '#A5B8C6',
    'handle-disabled': '#697E8E',
    'progress': '#112438',
    'progress-chunk': '#50799A',
    'scroll-handle': '#415B70',
    'scroll-handle-hover': '#607F97',
    'tooltip': '#20394D',
    'indicator-border': '#7691A5',
    'indicator': '#102335',
    'indicator-hover-border': '#C4DCEB',
    'indicator-disabled-border': '#415669',
}

_PLACEHOLDER = re.compile(r'@\{([a-z0-9-]+)\}')

STATUS_KINDS = ('ok', 'warn', 'error', 'muted', 'neutral')
_STATUS_COLOURS = {
    'ok': OK,
    'warn': WARN,
    'warning': WARN,
    'error': DANGER,
    'danger': DANGER,
    'muted': MUTED,
    'neutral': MUTED,
}


def render(template: str) -> str:
    """Substitute every ``@{token}`` of *template*; unknown tokens raise."""
    def sub(match):
        name = match.group(1)
        try:
            return PALETTE[name]
        except KeyError:
            raise KeyError(f'Unknown theme token @{{{name}}}') from None
    return _PLACEHOLDER.sub(sub, template)


def placeholders(template: str) -> set:
    """The token names *template* uses."""
    return set(_PLACEHOLDER.findall(template))


def statusColour(kind: str) -> str:
    """Foreground colour for a status *kind* (``ok``, ``warn``/``warning``,
    ``error``/``danger``, ``muted``/``neutral``)."""
    try:
        return _STATUS_COLOURS[kind]
    except KeyError:
        raise ValueError(f'Unknown status kind {kind!r}') from None


def statusStyle(kind: str, *, bold: bool = False) -> str:
    """A label style sheet for a status *kind*; ``''`` for ``None``."""
    if kind is None:
        return ''
    style = f'color: {statusColour(kind)};'
    if bold:
        style += ' font-weight: bold;'
    return style


def contrastRatio(foreground: str, background: str) -> float:
    """WCAG 2 contrast ratio of two ``#RRGGBB`` colours."""
    def luminance(colour):
        rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    a, b = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


__all__ = [
    'BACKGROUND', 'SURFACE', 'RAISED', 'BORDER', 'TEXT', 'TEXT_STRONG', 'MUTED',
    'ACCENT', 'FOCUS', 'OK', 'WARN', 'DANGER', 'OK_FILL', 'WARN_FILL',
    'DANGER_FILL', 'NEUTRAL_FILL', 'PALETTE', 'STATUS_KINDS', 'render',
    'placeholders', 'statusColour', 'statusStyle', 'contrastRatio',
]
