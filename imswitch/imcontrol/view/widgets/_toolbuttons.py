"""Shared small native Qt tool buttons used by instrument panels."""
from qtpy import QtWidgets


TRANSPARENT_TOOL_BUTTON_STYLE = """
        QToolButton {
            border: none;
            background: transparent;
        }
        QToolButton:hover {
            background: transparent;
        }
        QToolButton:pressed {
            background: transparent;
        }
    """


def makeReloadToolButton(parent, tooltip):
    """Match the Setup Mode reload button, without depending on its widget."""
    button = QtWidgets.QToolButton(parent)
    button.setIcon(parent.style().standardIcon(
        getattr(QtWidgets.QStyle, "SP_BrowserReload", QtWidgets.QStyle.SP_ArrowRight)))
    button.setAutoRaise(True)
    button.setFixedSize(22, 22)
    button.setToolTip(tooltip)
    button.setStyleSheet(TRANSPARENT_TOOL_BUTTON_STYLE)
    return button
