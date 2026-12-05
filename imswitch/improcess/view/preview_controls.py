"""The preview row the Segmentation and processor panels share.

**Preview** / **Clear** / *Live*, with the same words, tooltips and timing in
both panels, so they read as one tool:

* **Preview** computes once with the current settings; nothing recomputes until
  it is pressed again, unless *Live* is on.
* *Live* (off by default) previews again after each change of a setting or of
  the plane on screen, once changes have paused for :data:`LIVE_PREVIEW_DELAY_MS`.
* **Clear** removes the preview and turns *Live* off.

The computation itself runs off the GUI thread (``sigPreviewRequested`` ->
``ResultProcessorController.previewProcessor`` -> ``previewFinished``); while
it does, the panel's status line says so (:data:`COMPUTING_PREVIEW_TEXT`).
"""

from __future__ import annotations

from qtpy import QtCore, QtWidgets

#: Live preview waits this long after the last change before recomputing, so
#: typing a value or dragging a slider does not queue a computation per step.
LIVE_PREVIEW_DELAY_MS = 300

PREVIEW_BUTTON_TEXT = "Preview"
CLEAR_BUTTON_TEXT = "Clear"
LIVE_CHECK_TEXT = "Live"
CLEAR_TOOLTIP = "Remove the preview from the viewer and turn Live off."
LIVE_TOOLTIP = "Preview again after each change of a setting or of the plane on screen."
COMPUTING_PREVIEW_TEXT = "Computing preview…"
PREVIEW_CLEARED_TEXT = "Preview cleared."
VIEW_CHANGED_TEXT = "Preview cleared: the view changed. Press Preview to run it here."

#: Space a compact button keeps around its text.
BUTTON_PADDING_PX = 6


def compact_button(button: QtWidgets.QAbstractButton) -> QtWidgets.QAbstractButton:
    """A button that may get narrower than the style's minimum push-button
    width (80 px) in a narrow dock, down to what its text and icon need. It
    keeps its natural width when there is room."""
    needed = button.fontMetrics().horizontalAdvance(button.text()) + 2 * BUTTON_PADDING_PX
    if not button.icon().isNull():
        needed += button.iconSize().width() + BUTTON_PADDING_PX
    button.setMinimumWidth(needed)
    button.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
    return button


class PreviewControls(QtCore.QObject):
    """**Preview**, **Clear** and *Live*, and the *Live* debounce timer.

    The owner lays the three widgets out (``previewButton``, ``clearButton``,
    ``liveCheck``) and connects :attr:`sigPreview` (a click, *Live* switched on,
    or a scheduled live preview coming due) and :attr:`sigClear`.
    """

    sigPreview = QtCore.Signal()
    sigClear = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget, *, preview_tooltip: str):
        super().__init__(parent)
        self.previewButton = compact_button(QtWidgets.QPushButton(PREVIEW_BUTTON_TEXT, parent))
        self.previewButton.setToolTip(preview_tooltip)
        self.clearButton = compact_button(QtWidgets.QPushButton(CLEAR_BUTTON_TEXT, parent))
        self.clearButton.setToolTip(CLEAR_TOOLTIP)
        self.liveCheck = QtWidgets.QCheckBox(LIVE_CHECK_TEXT, parent)
        self.liveCheck.setToolTip(LIVE_TOOLTIP)
        self.liveTimer = QtCore.QTimer(self)
        self.liveTimer.setSingleShot(True)
        self.liveTimer.setInterval(LIVE_PREVIEW_DELAY_MS)
        self.liveTimer.timeout.connect(self.sigPreview)
        self.previewButton.clicked.connect(self.sigPreview)
        self.clearButton.clicked.connect(self._clear)
        self.liveCheck.toggled.connect(self._liveToggled)

    def row(self) -> QtWidgets.QHBoxLayout:
        """The three in one row, left-aligned (the owner may add to its end)."""
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.previewButton)
        row.addWidget(self.clearButton)
        row.addWidget(self.liveCheck)
        row.addStretch()
        return row

    def liveEnabled(self) -> bool:
        return self.liveCheck.isChecked()

    def scheduleLive(self) -> None:
        """Preview again soon, if *Live* is on."""
        if self.liveEnabled():
            self.liveTimer.start()

    def stopLive(self) -> None:
        """Turn *Live* off and forget a scheduled live preview."""
        self.liveTimer.stop()
        self.liveCheck.setChecked(False)

    def _liveToggled(self, on: bool) -> None:
        if on:
            self.sigPreview.emit()
        else:
            self.liveTimer.stop()

    def _clear(self) -> None:
        self.stopLive()
        self.sigClear.emit()


__all__ = [
    "CLEAR_BUTTON_TEXT",
    "COMPUTING_PREVIEW_TEXT",
    "LIVE_CHECK_TEXT",
    "LIVE_PREVIEW_DELAY_MS",
    "PREVIEW_BUTTON_TEXT",
    "PREVIEW_CLEARED_TEXT",
    "PreviewControls",
    "VIEW_CHANGED_TEXT",
    "compact_button",
]
