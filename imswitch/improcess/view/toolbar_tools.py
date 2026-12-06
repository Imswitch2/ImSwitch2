"""Small building blocks for compact panel toolbars.

A docked panel is often 300-500 px wide, so a fixed row of text buttons
either forces the dock wider or squeezes the labels until they overlap.
These helpers build the alternative: icon buttons with tooltips, drop-down
menu buttons for the rarer actions, and a :class:`FlowLayout` that wraps
groups of them onto a new line instead of demanding width.
"""

from __future__ import annotations

from qtpy import QtCore, QtGui, QtWidgets

#: Space between buttons inside one group.
GROUP_INNER_SPACING = 1
#: Space between groups on one line, and between wrapped lines. Larger than
#: the inner spacing, so a group reads as a group without a separator line
#: (a separator would end up dangling at the start of a wrapped line).
GROUP_GAP = 8
LINE_GAP = 2
#: Icon edge length of a toolbar button, in pixels.
TOOL_ICON_SIZE = 18


class FlowLayout(QtWidgets.QLayout):
    """Lays items out left to right and wraps onto the next line when the
    width runs out (Qt's flow-layout example, with height-for-width).

    Its minimum width is that of its widest item, so a panel holding one can
    be as narrow as its widest group; the height grows with the lines used.
    Hidden widgets take no space.
    """

    def __init__(self, parent=None, *, spacing: int = GROUP_GAP,
                 lineSpacing: int = LINE_GAP):
        super().__init__(parent)
        self._items: list[QtWidgets.QLayoutItem] = []
        self._spacing = spacing
        self._lineSpacing = lineSpacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):  # noqa: N802 - Qt naming
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):  # noqa: N802 - Qt naming
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):  # noqa: N802 - Qt naming
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 - Qt naming
        return QtCore.Qt.Orientations(QtCore.Qt.Orientation(0))

    def hasHeightForWidth(self):  # noqa: N802 - Qt naming
        return True

    def heightForWidth(self, width):  # noqa: N802 - Qt naming
        return self._arrange(QtCore.QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):  # noqa: N802 - Qt naming
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self):  # noqa: N802 - Qt naming
        """Everything on one line: what the layout would like to have."""
        width = height = 0
        for item in self._visibleItems():
            hint = item.sizeHint()
            width += hint.width() + (self._spacing if width else 0)
            height = max(height, hint.height())
        margins = self.contentsMargins()
        return QtCore.QSize(width + margins.left() + margins.right(),
                            height + margins.top() + margins.bottom())

    def minimumSize(self):  # noqa: N802 - Qt naming
        """The widest single item: below that something would be clipped."""
        size = QtCore.QSize()
        for item in self._visibleItems():
            size = size.expandedTo(item.minimumSize())
            size = size.expandedTo(QtCore.QSize(item.sizeHint().width(), 0))
        margins = self.contentsMargins()
        return size + QtCore.QSize(margins.left() + margins.right(),
                                   margins.top() + margins.bottom())

    def _visibleItems(self):
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            yield item

    def _arrange(self, rect: QtCore.QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        x, y, lineHeight = area.x(), area.y(), 0
        line: list[tuple[QtWidgets.QLayoutItem, QtCore.QSize, int]] = []

        def place(entries, top, height):
            # Centre each item on its line, so a combo box and a tool button
            # of different heights share a middle.
            for item, hint, left in entries:
                offset = (height - hint.height()) // 2
                item.setGeometry(QtCore.QRect(QtCore.QPoint(left, top + offset), hint))

        for item in self._visibleItems():
            hint = item.sizeHint()
            # Never wider than the line: a too-wide item is squeezed, not
            # pushed off the edge.
            hint = QtCore.QSize(min(hint.width(), max(area.width(), 0)), hint.height())
            if line and x + hint.width() > area.right() + 1:
                if apply:
                    place(line, y, lineHeight)
                x, y = area.x(), y + lineHeight + self._lineSpacing
                lineHeight, line = 0, []
            line.append((item, hint, x))
            x += hint.width() + self._spacing
            lineHeight = max(lineHeight, hint.height())
        if apply and line:
            place(line, y, lineHeight)
        return y + lineHeight - rect.y() + margins.bottom()


def toolGroup(*widgets: QtWidgets.QWidget, parent=None) -> QtWidgets.QWidget:
    """``widgets`` side by side as one unit, so a :class:`FlowLayout` wraps
    the group as a whole rather than splitting it across lines."""
    host = QtWidgets.QWidget(parent)
    row = QtWidgets.QHBoxLayout(host)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(GROUP_INNER_SPACING)
    for widget in widgets:
        row.addWidget(widget)
    return host


def iconToolButton(icon: QtGui.QIcon, toolTip: str, *, text: str = "",
                   checkable: bool = False, parent=None) -> QtWidgets.QToolButton:
    """An icon-only button. ``text`` is kept as the accessible name and shows
    only if the style cannot draw the icon; the tooltip says what it does."""
    button = QtWidgets.QToolButton(parent)
    button.setIcon(icon)
    button.setIconSize(QtCore.QSize(TOOL_ICON_SIZE, TOOL_ICON_SIZE))
    button.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
    button.setAutoRaise(True)
    button.setCheckable(checkable)
    if text:
        button.setText(text)
        button.setAccessibleName(text)
    button.setToolTip(toolTip)
    return button


def menuToolButton(text: str, toolTip: str, menu: QtWidgets.QMenu | None = None,
                   *, parent=None) -> QtWidgets.QToolButton:
    """A text button that opens ``menu`` (a new one if none is given) on
    click. Menu entries keep their full labels, and their tooltips show."""
    button = QtWidgets.QToolButton(parent)
    button.setText(text)
    button.setToolTip(toolTip)
    button.setAutoRaise(True)
    button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    if menu is None:
        menu = QtWidgets.QMenu(button)
    menu.setToolTipsVisible(True)
    button.setMenu(menu)
    return button


__all__ = [
    "FlowLayout",
    "GROUP_GAP",
    "GROUP_INNER_SPACING",
    "LINE_GAP",
    "TOOL_ICON_SIZE",
    "iconToolButton",
    "menuToolButton",
    "toolGroup",
]
