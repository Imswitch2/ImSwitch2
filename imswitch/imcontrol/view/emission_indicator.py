"""The main window's laser emission indicator.

Sits in the top-right corner of the menu bar, so it is visible whatever
panels are open or scrolled. Passive: :class:`EmissionIndicatorBridge` in the
controller feeds it.
"""

import html

from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.guitools import theme_tokens as tokens

_TOOLTIP = (
    'Lasers the software has switched on: from the Laser panel, a preset, '
    'a script or a scan. This is the commanded state, not a reading from '
    'the hardware.'
)


class EmissionIndicator(QtWidgets.QFrame):
    """Says which lasers are on, each with a dot in its line colour, in an
    amber frame; "Lasers off" in muted text otherwise."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('emissionIndicator')
        self.setToolTip(_TOOLTIP)
        self.setAccessibleName('Laser emission')
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(6, 1, 6, 1)
        layout.setSpacing(4)
        self._label = QtWidgets.QLabel()
        self._label.setTextFormat(QtCore.Qt.RichText)
        layout.addWidget(self._label)
        self._lasers = []
        self.setLasers([])

    def setLasers(self, lasers, summary=None):
        """Show ``[(name, colourHex or None), ...]`` as on."""
        self._lasers = list(lasers)
        if not self._lasers:
            self._label.setText('Lasers off')
            self.setStyleSheet(
                f'QFrame#emissionIndicator {{ border: 2px solid {tokens.BORDER};'
                ' border-radius: 3px; }'
                f' QLabel {{ color: {tokens.MUTED}; font-size: 12px; }}')
            self.setAccessibleDescription('All lasers off')
            return
        if summary is not None and len(self._lasers) > 3:
            self._label.setText(f'<b>{html.escape(summary)}</b>')
        else:
            chips = []
            for name, colour in self._lasers:
                swatch = colour or tokens.TEXT
                chips.append(f'<span style="color:{swatch}; font-size: 14px">&#9679;</span>&nbsp;<b>{html.escape(name)}</b>')
            self._label.setText('Laser on: ' + '&nbsp;&nbsp;'.join(chips))
        # Neutral fill and an amber frame: a red fill would hide a red line's
        # dot (640 nm), and amber is the colour of laser warning signs.
        self.setStyleSheet(
            f'QFrame#emissionIndicator {{ background-color: {tokens.NEUTRAL_FILL};'
            f' border: 2px solid {tokens.WARN}; border-radius: 3px; }}'
            f' QLabel {{ color: {tokens.TEXT_STRONG}; font-size: 12px; }}')
        self.setAccessibleDescription(
            'On: ' + ', '.join(name for name, _ in self._lasers))

    def lasers(self):
        return list(self._lasers)

    def text(self):
        return self._label.text()


__all__ = ['EmissionIndicator']
