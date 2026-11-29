import math

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities
from imswitch.imcontrol.view import guitools
from .basewidgets import Widget
from ._toolbuttons import makeReloadToolButton


class PositionFlowLayout(QtWidgets.QLayout):
    """Wrap buttons or control groups into equally sized, full-width rows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(4)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QtCore.QRect(0, 0, width, 0), False)

    def minimumSize(self):
        size = QtCore.QSize(0, 0)
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        return self.minimumSize()

    def singleRowWidth(self):
        """Width required by the same equal-width rule used by _arrange()."""
        if not self.items:
            return 0
        widest = max(item.sizeHint().expandedTo(item.minimumSize()).width()
                     for item in self.items)
        return widest * len(self.items) + self.spacing() * (len(self.items) - 1)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        # A row must fit its widest label at equal button widths. Distribute
        # the remaining pixels too, so there is no unused space on the right.
        width = max(0, rect.width())
        spacing = self.spacing()
        rows = []
        row = []
        widest = 0
        for item in self.items:
            size = item.sizeHint().expandedTo(item.minimumSize())
            candidate = max(widest, size.width())
            if row and candidate * (len(row) + 1) + spacing * len(row) > width:
                rows.append(row)
                row, widest = [], 0
            row.append((item, size))
            widest = max(widest, size.width())
        if row:
            rows.append(row)

        y = rect.y()
        for row in rows:
            height = max(size.height() for _, size in row)
            available = max(0, width - spacing * (len(row) - 1))
            button_width, remainder = divmod(available, len(row))
            x = rect.x()
            for index, (item, _) in enumerate(row):
                w = button_width + (index < remainder)
                if apply:
                    item.setGeometry(QtCore.QRect(x, y, w, height))
                x += w + spacing
            y += height + spacing
        return y - rect.y() - spacing if rows else 0


class AngleSpinBox(QtWidgets.QDoubleSpinBox):
    """Native spin box with compact formatting and precision for fine steps."""

    def textFromValue(self, value):
        whole, _, fraction = f'{value:.{self.decimals()}f}'.partition('.')
        return whole + '.' + fraction.rstrip('0').ljust(2, '0')


class RotatorControlRow(QtWidgets.QFrame):
    """One device, with independent controls and explicitly supported operations."""

    def __init__(self, name, capabilities, panel):
        super().__init__(panel)
        self.capabilities = capabilities
        self.controls = {}
        self._usable = True
        self._moving = False
        self._fullView = False
        self._physical = False
        self._positions = {}
        self._buttons = {}
        self._selected = None
        self._reached = None
        self._name = name
        self._panel = panel
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(6)

        # Stable, compact readback column. The rest of the row can wrap as the
        # dock changes width, without reconstructing any of the controls.
        self.readbackPanel = QtWidgets.QWidget(self)
        readback = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.TopToBottom,
                                        self.readbackPanel)
        # Keep the dock shrinkable even when the readback is horizontal.
        readback.setSizeConstraint(QtWidgets.QLayout.SetNoConstraint)
        self._readbackLayout = readback
        self._compactReadback = False
        self._alignedReadbackWidth = 0
        readback.setContentsMargins(0, 0, 0, 0)
        readback.setSpacing(1)
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(2)
        self._readbackHeader = header
        label = self._add('Label', QtWidgets.QLabel(name), header)
        label.setTextFormat(QtCore.Qt.PlainText)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        self.readButton = self._add('ReadButton', makeReloadToolButton(
            self, 'Read current position from hardware'), header)
        self.readButton.clicked.connect(lambda: panel.sigReadPositionClicked.emit(name))
        if not capabilities.positionReadback:
            self.readButton.setToolTip('Position readback is not supported by this rotator')
        header.addStretch(1)
        readback.addLayout(header)
        angle = self._add('Position', QtWidgets.QLabel('—°'), readback)
        font = angle.font()
        font.setBold(True)
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() * 1.4)
        else:
            font.setPixelSize(max(1, round(font.pixelSize() * 1.4)))
        angle.setFont(font)
        angle.setTextFormat(QtCore.Qt.PlainText)
        readback.setAlignment(QtCore.Qt.AlignVCenter)
        layout.addWidget(self.readbackPanel, 0, QtCore.Qt.AlignVCenter)
        separator = QtWidgets.QFrame(self)
        separator.setFrameShape(QtWidgets.QFrame.VLine)
        separator.setFrameShadow(QtWidgets.QFrame.Sunken)
        layout.addWidget(separator)
        self._readbackSeparator = separator

        controlPanel = QtWidgets.QWidget(self)
        controlsLayout = QtWidgets.QVBoxLayout(controlPanel)
        controlsLayout.setContentsMargins(0, 0, 0, 0)
        controlsLayout.setSpacing(4)
        controlsLayout.setAlignment(QtCore.Qt.AlignVCenter)
        layout.addWidget(controlPanel, 1)
        positionBar = QtWidgets.QHBoxLayout()
        positionBar.setSpacing(3)
        self.positionPanel = QtWidgets.QWidget(self)
        self.positionLayout = PositionFlowLayout(self.positionPanel)
        positionBar.addWidget(self.positionPanel, 1)
        self.positionPanel.hide()
        self.menuButton = QtWidgets.QToolButton(self)
        self.menuButton.setText('…')
        self.menuButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.menu = QtWidgets.QMenu(self.menuButton)
        self.menuButton.setMenu(self.menu)
        self.menu.aboutToShow.connect(self._populateMenu)
        positionBar.addWidget(self.menuButton, 0, QtCore.Qt.AlignTop | QtCore.Qt.AlignRight)
        controlsLayout.addLayout(positionBar)

        self.manualPanel = QtWidgets.QWidget(self)
        manualLayout = QtWidgets.QVBoxLayout(self.manualPanel)
        manualLayout.setContentsMargins(0, 0, 0, 0)
        manualLayout.setSpacing(4)
        manualGroups = QtWidgets.QWidget(self.manualPanel)
        self.manualGroupsLayout = PositionFlowLayout(manualGroups)
        step = self._controlGroup(self.manualGroupsLayout, 'Step')
        self._angle('RelStepEdit', step, nonnegative=True)
        self._add('BackButton', guitools.BetterPushButton('−'), step)
        self._add('ForwButton', guitools.BetterPushButton('+'), step)
        target = self._controlGroup(self.manualGroupsLayout, 'Target')
        self._angle('AbsPosEdit', target)
        self._add('AbsButton', guitools.BetterPushButton('Move'), target)
        manualLayout.addWidget(manualGroups)
        self.controls['BackButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, -1))
        self.controls['ForwButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, 1))
        self.controls['AbsButton'].clicked.connect(lambda: panel.sigMoveAbsClicked.emit(name))

        if capabilities.setSpeed or capabilities.setZero or capabilities.continuousRotation:
            advancedPanel = QtWidgets.QWidget(self.manualPanel)
            advanced = PositionFlowLayout(advancedPanel)
            if capabilities.setSpeed:
                speedRow = self._controlGroup(advanced, 'Speed')
                speed = self._add('SpeedEdit', QtWidgets.QSpinBox(), speedRow)
                speed.setLocale(self._numberLocale())
                speed.setRange(0, 2147483647)
                speed.setSuffix(' mrpm')
                speed.setKeyboardTracking(False)
                speed.setValue(100)
                self._add('SetSpeedButton', guitools.BetterPushButton('Set'), speedRow)
                self.controls['SetSpeedButton'].clicked.connect(lambda: panel.sigSetSpeedClicked.emit(name))
            if capabilities.setZero or capabilities.continuousRotation:
                motion = self._controlGroup(advanced, 'Motion')
                if capabilities.setZero:
                    self._add('SetZeroButton', guitools.BetterPushButton('Zero'), motion)
                    self.controls['SetZeroButton'].clicked.connect(lambda: panel.sigSetZeroClicked.emit(name))
                if capabilities.continuousRotation:
                    self._add('StartMoveButton', guitools.BetterPushButton('Start'), motion)
                    self._add('StopMoveButton', guitools.BetterPushButton('Stop'), motion)
                    self.controls['StartMoveButton'].clicked.connect(lambda: panel.sigStartContMovClicked.emit(name))
                    self.controls['StopMoveButton'].clicked.connect(lambda: panel.sigStopContMovClicked.emit(name))
            manualLayout.addWidget(advancedPanel)
        controlsLayout.addWidget(self.manualPanel)

        for key in ('RelStepEdit', 'AbsPosEdit', 'SpeedEdit'):
            if key in self.controls:
                self.controls[key].lineEdit().textChanged.connect(self.refreshEnabled)
        self.refreshEnabled()
        self._refreshView()

    def verticalReadbackWidth(self):
        # Independent of the current layout direction, to avoid feeding a
        # horizontal size hint back into the shared vertical column width.
        return max(self._readbackHeader.sizeHint().width(),
                   self.controls['Position'].sizeHint().width())

    def setAlignedReadbackWidth(self, width):
        self._alignedReadbackWidth = width
        self._updateReadbackLayout()

    def _updateReadbackLayout(self):
        vertical = max(self._alignedReadbackWidth, self.verticalReadbackWidth())
        horizontal = (self._readbackHeader.sizeHint().width() + 2
                      + self.controls['Position'].sizeHint().width())
        layout = self.layout()
        margins = layout.contentsMargins()
        # Compute against the row's available width, not the position panel's
        # current width: switching orientation changes the latter.
        available = (self.contentsRect().width() - margins.left() - margins.right()
                     - 2 * layout.spacing()
                     - self._readbackSeparator.sizeHint().width())
        compact = (not self._fullView and bool(self._positions) and not self._moving
                   and horizontal + self.positionLayout.singleRowWidth() <= available)
        if compact != self._compactReadback:
            self._compactReadback = compact
            self._readbackLayout.setDirection(QtWidgets.QBoxLayout.LeftToRight if compact
                                              else QtWidgets.QBoxLayout.TopToBottom)
            self._readbackLayout.setSpacing(2 if compact else 1)
        # The horizontal arrangement is preferred, not a new minimum width.
        # Otherwise a one-button row could prevent shrinking the entire dock.
        preferred = horizontal if compact else vertical
        minimum = min(vertical, preferred)
        if self.readbackPanel.minimumWidth() != minimum:
            self.readbackPanel.setMinimumWidth(minimum)
        if self.readbackPanel.maximumWidth() != preferred:
            self.readbackPanel.setMaximumWidth(preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._updateReadbackLayout()

    def showEvent(self, event):
        super().showEvent(event)
        self._updateReadbackLayout()

    def setFullView(self, full):
        self._fullView = bool(full)
        self._refreshView()
        self._refreshPositions()

    def _refreshView(self):
        # Unconfigured devices remain fully usable. During continuous motion,
        # never hide Stop even if a configured device is in Focused View.
        show_manual = self._fullView or not self._positions or self._moving
        show_edit = self._fullView or not self._positions
        self.manualPanel.setVisible(show_manual)
        self.menuButton.setVisible(show_edit)
        self.positionPanel.setVisible(bool(self._positions))
        for button in self._buttons.values():
            button.setContextMenuPolicy(QtCore.Qt.CustomContextMenu if show_edit
                                        else QtCore.Qt.NoContextMenu)

    def setNamedPositions(self, positions):
        self._positions = dict(positions)
        if self._selected not in self._positions:
            self._selected = None
        self._reached = None
        while self.positionLayout.count():
            item = self.positionLayout.takeAt(0)
            item.widget().hide()
            item.widget().deleteLater()
        self._buttons.clear()
        for key, pos in self._positions.items():
            button = QtWidgets.QPushButton(pos.label, self.positionPanel)
            button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            button.clicked.connect(lambda checked=False, key=key: self._choose(key))
            button.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda point, key=key: self._positionMenu(key))
            self.positionLayout.addWidget(button)
            self._buttons[key] = button
        self._refreshView()
        self._refreshPositions()

    def _choose(self, key):
        self._selected = key
        self._refreshPositions()
        self._panel.sigNamedPositionClicked.emit(self._name, key)

    def setReachedPosition(self, key, *, physical):
        self._reached = key if physical else None
        self._physical = physical
        self._refreshPositions()

    def _refreshPositions(self):
        for key, button in self._buttons.items():
            selected, reached = key == self._selected, key == self._reached
            # Same reached-state blue as FlipMirrorWidget. An outline denotes
            # selection only in Full View, never a confirmed physical position.
            if reached:
                style = ('background-color: rgba(120,180,255,120); '
                         'border: 1px solid rgba(120,180,255,200);')
            elif selected and self._fullView:
                style = 'font-weight: bold; border: 1px solid #4488cc;'
            else:
                style = ''
            if button.styleSheet() != style:
                button.setStyleSheet(style)
            pos = self._positions[key]
            button.setToolTip(f'{pos.angleDeg:g}°' + (' — selected' if selected else '')
                              + (' — reached' if reached else ''))
            button.setEnabled(self._usable and self._physical and not self._moving)
        self._updateReadbackLayout()

    def _positionMenu(self, key):
        if not self._fullView:
            return
        # Selecting for calibration management must not move hardware.
        self._selected = key
        self._refreshPositions()
        self._populateMenu()
        self.menu.exec_(QtGui.QCursor.pos())

    def _populateMenu(self):
        self.menu.clear()
        key = self._selected
        label = self._positions[key].label if key in self._positions else 'selected position'
        for command, title, enabled in (
                ('save', 'Save current as new position…', self._physical),
                ('update', f'Update {label}…', key is not None and self._physical),
                ('rename', f'Rename {label}…', key is not None),
                ('delete', f'Delete {label}…', key is not None)):
            action = self.menu.addAction(title)
            action.setEnabled(enabled and not self._moving)
            action.triggered.connect(lambda checked=False, cmd=command, key=key:
                                     self._panel.sigNamedPositionEdit.emit(self._name, cmd, key or ''))

    def _add(self, key, widget, layout):
        self.controls[key] = widget
        layout.addWidget(widget)
        return widget

    @staticmethod
    def _numberLocale():
        locale = QtCore.QLocale.c()
        locale.setNumberOptions(QtCore.QLocale.RejectGroupSeparator)
        return locale

    def _controlGroup(self, flow, title):
        group = QtWidgets.QWidget(self.manualPanel)
        group.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        column = QtWidgets.QVBoxLayout(group)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(QtWidgets.QLabel(title))
        line = QtWidgets.QHBoxLayout()
        line.setSpacing(3)
        column.addLayout(line)
        flow.addWidget(group)
        return line

    def _angle(self, key, layout, *, nonnegative=False):
        edit = self._add(key, AngleSpinBox(), layout)
        edit.setLocale(self._numberLocale())
        edit.setDecimals(9)
        # A deliberately broad, signed multi-turn range, not a 0–360° limit.
        edit.setRange(0 if nonnegative else -1e9, 1e9)
        edit.setSuffix('°')
        edit.setSingleStep(0.1)
        edit.setKeyboardTracking(False)
        return edit

    def refreshEnabled(self, *_):
        for key, control in self.controls.items():
            if key in ('Label', 'Position'):
                control.setEnabled(self._usable)
            elif key == 'ReadButton':
                control.setEnabled(self.capabilities.positionReadback and self._usable and not self._moving)
            elif key == 'StopMoveButton':
                control.setEnabled(self._usable)
            else:
                control.setEnabled(self._usable and not self._moving)
        for button, entry in (('BackButton', 'RelStepEdit'), ('ForwButton', 'RelStepEdit'),
                              ('AbsButton', 'AbsPosEdit'), ('SetSpeedButton', 'SpeedEdit')):
            if button in self.controls:
                self.controls[button].setEnabled(
                    self._usable and not self._moving and self.controls[entry].hasAcceptableInput())

        self._refreshPositions()

    def setUsable(self, usable, reason):
        self._usable = bool(usable)
        for key in ('Label', 'Position'):
            self.controls[key].setToolTip('' if usable else reason)
        self.refreshEnabled()

    def updatePosition(self, position, *, verified=True, simulated=False, moving=False):
        self._moving = moving
        self._refreshView()
        label = 'Moving' if moving else ('—°' if position is None else f'{position:.2f}°')
        if simulated:
            label += ' (MOCK)'
        elif position is not None and not verified and not moving:
            label += ' (cached)'
        self.controls['Position'].setText(label)
        self.refreshEnabled()


class RotatorWidget(Widget):
    """Capability-driven controls for the configured rotation mounts."""

    sigReadPositionClicked = QtCore.Signal(str)
    sigNamedPositionClicked = QtCore.Signal(str, str)
    sigNamedPositionEdit = QtCore.Signal(str, str, str)
    sigMoveRelClicked = QtCore.Signal(str, int)
    sigMoveAbsClicked = QtCore.Signal(str)
    sigSetZeroClicked = QtCore.Signal(str)
    sigSetSpeedClicked = QtCore.Signal(str)
    sigStartContMovClicked = QtCore.Signal(str)
    sigStopContMovClicked = QtCore.Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = {}
        # Compatibility for code inspecting individual controls. Operational
        # lookup uses the exact device name, not suffixes in this flat mapping.
        self.pars = {}
        self._rowsLayout = QtWidgets.QVBoxLayout(self)
        # Until initial device discovery finishes there is no meaningful
        # Focused View. The controller chooses the startup view once, after
        # all calibrations have been loaded.
        self._fullView = True
        header = QtWidgets.QHBoxLayout()
        self.viewWarning = QtWidgets.QLabel(
            'Focused View requires at least one named position.', self)
        self.viewWarning.setWordWrap(True)
        self.viewWarning.setStyleSheet('color: #e6a34e;')
        self.viewWarning.hide()
        header.addWidget(self.viewWarning, 1)
        self.viewButton = QtWidgets.QPushButton('Focused View', self)
        self.viewButton.setToolTip('Switch between named-position controls and full manual/calibration controls.')
        self.viewButton.clicked.connect(lambda: self.setFullView(not self._fullView))
        header.addWidget(self.viewButton, 0, QtCore.Qt.AlignRight)
        self._rowsLayout.addLayout(header)
        self._rowsLayout.addStretch(1)

    def _hasNamedPositions(self):
        return any(row._positions for row in self.rows.values())

    def finishInitialization(self):
        """Choose Focused View only after all device calibrations are loaded."""
        self.setFullView(not self._hasNamedPositions())

    def setFullView(self, full):
        if not full and not self._hasNamedPositions():
            self.viewWarning.show()
            full = True
        else:
            self.viewWarning.hide()
        self._fullView = bool(full)
        # Button text describes the destination view, not the current view.
        self.viewButton.setText('Focused View' if self._fullView else 'Full View')
        for row in self.rows.values():
            row.setFullView(self._fullView)

    def _alignReadbackColumns(self):
        # Use actual Qt font/style size hints, including longer names, MOCK
        # and multi-turn readbacks. Layout hints are independent of fixed width.
        if self.rows:
            width = max(row.verticalReadbackWidth() for row in self.rows.values())
            for row in self.rows.values():
                row.setAlignedReadbackWidth(width)

    def addRotator(self, name, capabilities=None):
        row = RotatorControlRow(name, capabilities or RotatorCapabilities(), self)
        row.setFullView(self._fullView)
        self.rows[name] = row
        self.pars.update({key + name: control for key, control in row.controls.items()})
        self._rowsLayout.insertWidget(self._rowsLayout.count() - 1, row)
        self._alignReadbackColumns()

    def setNamedPositions(self, name, positions):
        self.rows[name].setNamedPositions(positions)
        if self._hasNamedPositions():
            self.viewWarning.hide()
        elif not self._fullView:
            self.setFullView(False)  # refuse Focused View after last deletion

    def setReachedPosition(self, name, key, *, physical):
        self.rows[name].setReachedPosition(key, physical=physical)

    def setRotatorUsable(self, name, usable, reason=''):
        self.rows[name].setUsable(usable, reason)

    def _entry(self, name, key):
        return self.rows[name].controls[key]

    def _number(self, name, key, convert):
        entry = self._entry(name, key)
        if not entry.hasAcceptableInput():
            raise ValueError(f'Invalid {key} for rotator {name}')
        entry.interpretText()
        value = convert(entry.value())
        if not math.isfinite(value):
            raise ValueError(f'Non-finite {key} for rotator {name}')
        return value

    def _setNumber(self, name, key, value, convert):
        entry = self._entry(name, key)
        value = convert(str(value))
        if not math.isfinite(value) or not entry.minimum() <= value <= entry.maximum():
            raise ValueError(f'Invalid {key} for rotator {name}: {value}')
        entry.setValue(value)

    def getRelStepSize(self, name):
        return self._number(name, 'RelStepEdit', float)

    def setRelStepSize(self, name, stepSize):
        self._setNumber(name, 'RelStepEdit', stepSize, float)

    def getAbsPos(self, name):
        return self._number(name, 'AbsPosEdit', float)

    def getSpeed(self, name):
        return self._number(name, 'SpeedEdit', int)

    def setSpeed(self, name, speed):
        self._setNumber(name, 'SpeedEdit', speed, int)

    def setAbsPos(self, name, absPos):
        self._setNumber(name, 'AbsPosEdit', absPos, float)

    def updatePosition(self, name, position, **kwargs):
        self.rows[name].updatePosition(position, **kwargs)
        self._alignReadbackColumns()


# Copyright (C) 2020-2022 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
