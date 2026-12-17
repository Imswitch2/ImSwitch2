"""``setPositionerStepSize`` of the script API sets the step of every axis."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.controller.controllers.PositionerController import PositionerController
from imswitch.imcontrol.view.widgets import PositionerWidget

pytestmark = pytest.mark.nohardware


def test_the_api_sets_the_step_size_of_every_axis_of_the_positioner(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X', 'Y'], speed=False, joystick=False)
    widget.addPositioner('Focus', ['Z'], speed=False, joystick=False)
    shell = PositionerController.__new__(PositionerController)
    shell._widget = widget
    shell._master = SimpleNamespace(positionersManager={
        'Stage': SimpleNamespace(axes=['X', 'Y']), 'Focus': SimpleNamespace(axes=['Z'])})

    shell.setPositionerStepSize('Stage', 0.5)

    assert widget.getStepSize('Stage', 'X') == 0.5
    assert widget.getStepSize('Stage', 'Y') == 0.5
    assert widget.getStepSize('Focus', 'Z') != 0.5
