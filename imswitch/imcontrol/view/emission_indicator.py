"""The main window's laser emission indicator.

Sits in the top-right corner of the menu bar, so it is visible whatever
panels are open or scrolled. Passive: :class:`EmissionIndicatorBridge` in the
controller feeds it. What each state means is in
``imswitch/imcontrol/model/emission_state.py``.
"""

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.guitools import theme_tokens as tokens

_TOOLTIP = (
    'Lasers the software has switched on from the Laser panel, a preset or a '
    'script. While a scan runs it says so instead: a scan switches its own '
    'lasers. "Unknown" means a laser has not reported a state (for instance '
    'its switch-off at start-up failed). This is the commanded state, not a '
    'reading from the hardware.'
)

_FRAME = {
    'off': (None, tokens.BORDER, tokens.MUTED),
    'on': (tokens.NEUTRAL_FILL, tokens.WARN, tokens.TEXT_STRONG),
    'scan': (tokens.WARN_FILL, tokens.WARN, tokens.TEXT_STRONG),
    'unknown': (tokens.NEUTRAL_FILL, tokens.WARN, tokens.TEXT_STRONG),
}


class EmissionIndicator(QtWidgets.QFrame):
    """A line of text plus, for the lasers that are on, a swatch in each
    line colour (with a light ring, so a dark line such as 405 nm shows)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('emissionIndicator')
        self.setToolTip(_TOOLTIP)
        self.setAccessibleName('Laser emission')
        self._layout = QtWidgets.QHBoxLayout(self)
        self._layout.setContentsMargins(6, 1, 6, 1)
        self._layout.setSpacing(4)
        self._label = QtWidgets.QLabel()
        self._label.setTextFormat(QtCore.Qt.PlainText)
        self._layout.addWidget(self._label)
        self._swatches = []
        self._kind = None
        self._lasers = []
        self.setState('off', [], 'Lasers off')

    def setState(self, kind, onLasers, summary, details=''):
        """``kind``: off / on / scan / unknown; ``onLasers``: ``[(name,
        colourHex or None), ...]``; ``summary``: the short line shown;
        ``details``: the full sentence, put first in the tooltip."""
        self._kind = kind
        self._lasers = list(onLasers)
        for swatch in self._swatches:
            self._layout.removeWidget(swatch)
            swatch.deleteLater()
        self._swatches = []
        for name, colour in self._lasers:
            swatch = QtWidgets.QLabel()
            swatch.setObjectName('emissionSwatch')
            swatch.setFixedSize(10, 10)
            swatch.setToolTip(name)
            swatch.setStyleSheet(
                f'QLabel#emissionSwatch {{ background-color: {colour or tokens.TEXT};'
                f' border: 1px solid {tokens.TEXT}; border-radius: 5px; }}')
            self._layout.insertWidget(len(self._swatches), swatch)
            swatch.show()  # counted in the size hint now, not an event later
            self._swatches.append(swatch)
        self._label.setText(summary)
        fill, border, text = _FRAME.get(kind, _FRAME['unknown'])
        background = f' background-color: {fill};' if fill else ''
        self.setStyleSheet(
            f'QFrame#emissionIndicator {{{background} border: 2px solid {border};'
            ' border-radius: 3px; }'
            f' QLabel {{ color: {text}; font-size: 12px; font-weight: bold; }}')
        self.setToolTip(f'{details}\n\n{_TOOLTIP}' if details else _TOOLTIP)
        self.setAccessibleDescription(details or summary)
        self._fitInMenuBar()

    def _fitInMenuBar(self):
        """A menu bar sizes its corner widget when the bar itself is resized,
        not when the widget's text grows: without this the indicator keeps the
        width of 'Lasers off' and 'Laser on: 640' is cut to 'Laser o'."""
        menuBar = self.parentWidget()
        if not isinstance(menuBar, QtWidgets.QMenuBar):
            return
        # The new style sheet (bold text) must be in the size hint first.
        for widget in (self, self._label):
            widget.style().unpolish(widget)
            widget.ensurePolished()
        self.updateGeometry()
        QtWidgets.QApplication.sendEvent(
            menuBar, QtGui.QResizeEvent(menuBar.size(), menuBar.size()))

    def kind(self):
        return self._kind

    def lasers(self):
        return list(self._lasers)

    def text(self):
        return self._label.text()


__all__ = ['EmissionIndicator']
