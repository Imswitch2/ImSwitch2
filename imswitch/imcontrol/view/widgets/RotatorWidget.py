import math

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities
from imswitch.imcontrol.view import guitools
from .basewidgets import Widget


class RotatorControlRow(QtWidgets.QWidget):
    """One device, with independent controls and explicitly supported operations."""

    def __init__(self, name, capabilities, panel):
        super().__init__(panel)
        self.capabilities = capabilities
        self.controls = {}
        self._usable = True
        self._moving = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QtWidgets.QHBoxLayout()
        label = self._add('Label', QtWidgets.QLabel(name), header)
        label.setTextFormat(QtCore.Qt.PlainText)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        header.addStretch(1)
        self._add('Position', QtWidgets.QLabel('—°'), header)
        layout.addLayout(header)

        manual = QtWidgets.QHBoxLayout()
        self._add('BackButton', guitools.BetterPushButton('−'), manual)
        self._add('ForwButton', guitools.BetterPushButton('+'), manual)
        manual.addWidget(QtWidgets.QLabel('Step'))
        self._angle('RelStepEdit', manual, nonnegative=True)
        manual.addWidget(QtWidgets.QLabel('°'))
        manual.addWidget(QtWidgets.QLabel('Abs.'))
        self._angle('AbsPosEdit', manual)
        manual.addWidget(QtWidgets.QLabel('°'))
        self._add('AbsButton', guitools.BetterPushButton('Move'), manual)
        layout.addLayout(manual)
        self.controls['BackButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, -1))
        self.controls['ForwButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, 1))
        self.controls['AbsButton'].clicked.connect(lambda: panel.sigMoveAbsClicked.emit(name))

        if capabilities.setSpeed or capabilities.setZero or capabilities.continuousRotation:
            advanced = QtWidgets.QHBoxLayout()
            if capabilities.setSpeed:
                advanced.addWidget(QtWidgets.QLabel('Speed'))
                speed = self._add('SpeedEdit', QtWidgets.QLineEdit('100'), advanced)
                validator = QtGui.QIntValidator(0, 2147483647, speed)
                validator.setLocale(self._numberLocale())
                speed.setValidator(validator)
                speed.setMaximumWidth(85)
                advanced.addWidget(QtWidgets.QLabel('mrpm'))
                self._add('SetSpeedButton', guitools.BetterPushButton('Set'), advanced)
                self.controls['SetSpeedButton'].clicked.connect(lambda: panel.sigSetSpeedClicked.emit(name))
            if capabilities.setZero:
                self._add('SetZeroButton', guitools.BetterPushButton('Zero'), advanced)
                self.controls['SetZeroButton'].clicked.connect(lambda: panel.sigSetZeroClicked.emit(name))
            if capabilities.continuousRotation:
                self._add('StartMoveButton', guitools.BetterPushButton('Start'), advanced)
                self._add('StopMoveButton', guitools.BetterPushButton('Stop'), advanced)
                self.controls['StartMoveButton'].clicked.connect(lambda: panel.sigStartContMovClicked.emit(name))
                self.controls['StopMoveButton'].clicked.connect(lambda: panel.sigStopContMovClicked.emit(name))
            advanced.addStretch(1)
            layout.addLayout(advanced)

        for key in ('RelStepEdit', 'AbsPosEdit', 'SpeedEdit'):
            if key in self.controls:
                self.controls[key].textChanged.connect(self.refreshEnabled)
        self.refreshEnabled()

    def _add(self, key, widget, layout):
        self.controls[key] = widget
        layout.addWidget(widget)
        return widget

    @staticmethod
    def _numberLocale():
        locale = QtCore.QLocale.c()
        locale.setNumberOptions(QtCore.QLocale.RejectGroupSeparator)
        return locale

    def _angle(self, key, layout, *, nonnegative=False):
        edit = self._add(key, QtWidgets.QLineEdit('0'), layout)
        validator = QtGui.QDoubleValidator(edit)
        validator.setLocale(self._numberLocale())
        if nonnegative:
            validator.setBottom(0)
        edit.setValidator(validator)
        edit.setMaximumWidth(95)
        return edit

    def refreshEnabled(self, *_):
        for key, control in self.controls.items():
            if key in ('Label', 'Position'):
                control.setEnabled(self._usable)
            elif key == 'StopMoveButton':
                control.setEnabled(self._usable)
            else:
                control.setEnabled(self._usable and not self._moving)
        for button, entry in (('BackButton', 'RelStepEdit'), ('ForwButton', 'RelStepEdit'),
                              ('AbsButton', 'AbsPosEdit'), ('SetSpeedButton', 'SpeedEdit')):
            if button in self.controls:
                self.controls[button].setEnabled(
                    self._usable and not self._moving and self.controls[entry].hasAcceptableInput())

    def setUsable(self, usable, reason):
        self._usable = bool(usable)
        for key in ('Label', 'Position'):
            self.controls[key].setToolTip('' if usable else reason)
        self.refreshEnabled()

    def updatePosition(self, position, *, verified=True, simulated=False, moving=False):
        self._moving = moving
        label = 'Moving' if moving else ('—°' if position is None else f'{position:.2f}°')
        if simulated:
            label += ' (MOCK)'
        elif position is not None and not verified and not moving:
            label += ' (cached)'
        self.controls['Position'].setText(label)
        self.refreshEnabled()


class RotatorWidget(Widget):
    """Capability-driven controls for the configured rotation mounts."""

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
        self._rowsLayout.addStretch(1)

    def addRotator(self, name, capabilities=None):
        row = RotatorControlRow(name, capabilities or RotatorCapabilities(), self)
        self.rows[name] = row
        self.pars.update({key + name: control for key, control in row.controls.items()})
        self._rowsLayout.insertWidget(self._rowsLayout.count() - 1, row)

    def setRotatorUsable(self, name, usable, reason=''):
        self.rows[name].setUsable(usable, reason)

    def _entry(self, name, key):
        return self.rows[name].controls[key]

    def _number(self, name, key, convert):
        entry = self._entry(name, key)
        if not entry.hasAcceptableInput():
            raise ValueError(f'Invalid {key} for rotator {name}')
        value = convert(entry.text())
        if not math.isfinite(value):
            raise ValueError(f'Non-finite {key} for rotator {name}')
        return value

    def _setNumber(self, name, key, value, convert):
        entry = self._entry(name, key)
        text = str(value)
        state, _, _ = entry.validator().validate(text, len(text))
        if state != QtGui.QValidator.Acceptable or not math.isfinite(convert(text)):
            raise ValueError(f'Invalid {key} for rotator {name}: {value}')
        entry.setText(text)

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
