"""A jog with an empty or non-numeric step field does nothing (and warns);
a move or absolute position that is NaN/inf is refused before it reaches the
stage, which would otherwise record a NaN position for good."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.controller.controllers.PositionerController import PositionerController
from imswitch.imcontrol.view.widgets import PositionerWidget

pytestmark = pytest.mark.nohardware


class _Manager:
    axes = ['X']

    def __init__(self):
        self.moves = []

    def move(self, dist, axis):
        self.moves.append(dist)

    setPosition = move


@pytest.fixture
def shell(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X'], speed=False, joystick=False)
    manager = _Manager()
    shell = PositionerController.__new__(PositionerController)
    warnings = []
    shell._PositionerController__logger = SimpleNamespace(warning=warnings.append)
    shell.warnings = warnings
    shell.manager = manager
    shell._widget = widget
    shell._master = SimpleNamespace(positionersManager={'Stage': manager})
    shell._getStepModeMultiplier = lambda: 1
    shell._shouldAutoReenableJoystickAfterMove = lambda m: False
    shell._scheduleJoystickAutoReenable = lambda *a: None
    shell._isLiveUpdateEnabled = lambda *a: True
    return shell


@pytest.mark.parametrize('text', ['', 'abc', 'nan', 'inf'])
def test_invalid_step_field_does_not_move(shell, text):
    shell._widget.setStepSize('Stage', 'X', text)
    shell.stepUp('Stage', 'X')
    shell.stepDown('Stage', 'X')
    assert shell.manager.moves == []
    assert len(shell.warnings) == 2


def test_valid_step_still_moves(shell):
    shell._widget.setStepSize('Stage', 'X', 2)
    shell.stepUp('Stage', 'X')
    shell.stepDown('Stage', 'X')
    assert shell.manager.moves == [2.0, -2.0]


@pytest.mark.parametrize('value', [float('nan'), float('inf')])
def test_non_finite_move_and_position_are_refused(shell, value):
    with pytest.raises(ValueError):
        shell.move('Stage', 'X', value)
    with pytest.raises(ValueError):
        shell.setPos('Stage', 'X', value)
    assert shell.manager.moves == []
