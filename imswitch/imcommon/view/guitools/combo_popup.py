"""Combo-box lists as wide as their longest entry, application-wide.

Under the app's stylesheet Qt opens a combo box's list exactly as wide as the
closed box, so a box laid out narrow (a small screen, ``--scale``, a crowded
panel) shows its entries cut off -- the Line Profile panel's *Fit* choices,
for one. :func:`installComboPopupWidening` installs one event filter on the
application: whenever a combo box's list is shown it is widened to its longest
entry (never narrowed) and moved back onto the screen if that pushed it off.
The closed box keeps the size its layout gives it. Where Qt animates the
opening (Windows), the list is widened once it is shown, after the animation.
"""
from __future__ import annotations

from qtpy import QtCore, QtGui, QtWidgets

#: Qt's private class of the frame that holds a combo box's list.
_CONTAINER_CLASS = 'QComboBoxPrivateContainer'


def popupWidthNeeded(combo: QtWidgets.QComboBox) -> int:
    """The width the list needs to show every entry whole: the widest entry,
    the frame and, when the list scrolls, the scroll bar."""
    view = combo.view()
    width = view.sizeHintForColumn(0)
    if width <= 0:
        metrics = view.fontMetrics()
        width = max((metrics.horizontalAdvance(combo.itemText(i)) for i in range(combo.count())), default=0)
    width += 2 * view.frameWidth() + 8
    if combo.count() > combo.maxVisibleItems():
        width += view.verticalScrollBar().sizeHint().width()
    return width


def widenPopup(combo: QtWidgets.QComboBox, container: QtWidgets.QWidget) -> int:
    """Widen ``container`` (the shown list of ``combo``) to the width its
    entries need, keeping it on the screen; returns its width."""
    needed = popupWidthNeeded(combo)
    geometry = container.geometry()
    if geometry.width() >= needed:
        return geometry.width()
    geometry.setWidth(needed)
    # the screen the combo is on (a window can span two), not the window's
    screen = (QtGui.QGuiApplication.screenAt(combo.mapToGlobal(combo.rect().center()))
              or (combo.screen() if hasattr(combo, 'screen') else None)
              or QtWidgets.QApplication.primaryScreen())
    if screen is not None:
        available = screen.availableGeometry()
        if geometry.right() > available.right():
            geometry.moveRight(available.right())
        if geometry.left() < available.left():
            geometry.moveLeft(available.left())
            geometry.setWidth(min(needed, available.width()))
    container.setGeometry(geometry)
    return geometry.width()


class _ComboPopupWidener(QtCore.QObject):
    def eventFilter(self, obj, event):  # noqa: N802 - Qt's name
        try:
            if event.type() == QtCore.QEvent.Show and obj.metaObject().className() == _CONTAINER_CLASS:
                combo = obj.parentWidget()
                if isinstance(combo, QtWidgets.QComboBox):
                    widenPopup(combo, obj)
        except Exception:  # noqa: BLE001 - it sees every event: never let one fail
            pass
        return False


def installComboPopupWidening(app: QtWidgets.QApplication | None = None):
    """Install the widening on ``app`` (the running application by default),
    once; returns the filter (kept alive by the application)."""
    app = app or QtWidgets.QApplication.instance()
    if app is None:
        return None
    existing = getattr(app, '_imswitchComboPopupWidener', None)
    if existing is not None:
        return existing
    widener = _ComboPopupWidener(app)
    app.installEventFilter(widener)
    app._imswitchComboPopupWidener = widener
    return widener
