"""Small icon-only buttons for narrow ImProcess panels.

A row of text buttons sets a panel's minimum width to the sum of its labels.
An icon-only button is one square, so a row of them fits a docked panel of
340 px. The words move into the tooltip and the accessible name, so the action
stays findable by hover and by a screen reader.
"""

from __future__ import annotations

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.icons import improcessIcon, namedIcon

#: Side of the square an icon-only button occupies, in pixels.
ICON_BUTTON_SIZE = 28
#: Side of the icon drawn inside that square, in pixels.
ICON_SIZE = 18


def _icon(name: str, owner=None):
    """The icon called ``name``: a Midnight Porcelain symbol when the
    application ships one under that name (``"play"``, ``"overlay-curves"``),
    else a qtawesome name (``"mdi6.content-copy"``)."""
    if "." not in name:
        for candidate in (f"improcess/{name}", name):
            symbol = instrumentIcon(candidate)
            if not symbol.isNull():
                return symbol
        return improcessIcon(name, owner)
    return namedIcon(name, owner=owner)


def iconButton(
    icon_name: str | QtGui.QIcon,
    text: str,
    tooltip: str | None = None,
    *,
    checkable: bool = False,
    owner: QtWidgets.QWidget | None = None,
) -> QtWidgets.QToolButton:
    """An icon-only tool button.

    ``icon_name`` is a symbol name (``"overlay-curves"``), a qtawesome name
    (``"mdi6.content-copy"``) or a ready icon (``instrumentIcon("refresh")``,
    ``improcessIcon(...)``). ``text`` is
    what the button does, in words: it stays the button's ``text()`` and its
    accessible name though only the icon is drawn. ``tooltip`` defaults to it.
    """
    button = QtWidgets.QToolButton(owner)
    if isinstance(icon_name, QtGui.QIcon):
        button.setIcon(icon_name)
    else:
        button.setIcon(_icon(icon_name, owner))
    button.setIconSize(QtCore.QSize(ICON_SIZE, ICON_SIZE))
    button.setText(text)
    button.setToolTip(tooltip or text)
    button.setAccessibleName(text)
    button.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
    button.setFixedSize(ICON_BUTTON_SIZE, ICON_BUTTON_SIZE)
    button.setCheckable(checkable)
    return button


def textToolButton(
    text: str, tooltip: str | None = None, *, checkable: bool = False
) -> QtWidgets.QToolButton:
    """A small text tool button, for an action no icon says well."""
    button = QtWidgets.QToolButton()
    button.setText(text)
    button.setToolTip(tooltip or text)
    button.setAccessibleName(text)
    button.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
    button.setFixedHeight(ICON_BUTTON_SIZE)
    button.setCheckable(checkable)
    return button


__all__ = ["ICON_BUTTON_SIZE", "ICON_SIZE", "iconButton", "textToolButton"]
