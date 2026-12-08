"""Adaptive controls and passive state restoration (rotator roadmap patch 1)."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities
from imswitch.imcontrol.model.managers.rotators.ElliptecRotatorManager import ElliptecRotatorManager
from imswitch.imcontrol.model.managers.rotators.KinesisRotatorManager import KinesisRotatorManager
from imswitch.imcontrol.model.managers.rotators.StandaRotatorManager import StandaRotatorManager


def test_manager_capabilities_are_explicit():
    basic = RotatorCapabilities(positionReadback=True)
    assert ElliptecRotatorManager.capabilities == KinesisRotatorManager.capabilities == basic
    assert StandaRotatorManager.capabilities == RotatorCapabilities(True, True, True, True, True)
    assert not RotatorCapabilities().positionReadback


def test_mixed_rotator_rows_and_exact_names(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('HWP', ElliptecRotatorManager.capabilities)
    widget.addRotator('OFF_HWP', StandaRotatorManager.capabilities)
    basic = widget.rows['HWP'].controls
    advanced = widget.rows['OFF_HWP'].controls
    assert 'SpeedEdit' not in basic and 'SetZeroButton' not in basic
    assert 'StartMoveButton' not in basic
    assert {'SpeedEdit', 'SetZeroButton', 'StartMoveButton', 'StopMoveButton'} <= advanced.keys()
    widget.setRotatorUsable('HWP', False, 'disconnected')
    assert not basic['ForwButton'].isEnabled()
    assert advanced['ForwButton'].isEnabled()
    assert 'disconnected' in basic['Label'].toolTip()
    widget.setRotatorUsable('HWP', True)
    assert basic['ForwButton'].isEnabled()
    assert basic['Label'].toolTip() == ''


def test_input_validation_and_readback_do_not_change_absolute_entry(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', StandaRotatorManager.capabilities)
    row = widget.rows['R'].controls
    widget.setAbsPos('R', -721.5)
    widget.updatePosition('R', 20.0)
    assert widget.getAbsPos('R') == -721.5
    assert row['Position'].text() == '20.00°'
    row['AbsPosEdit'].lineEdit().setText('')
    assert not row['AbsButton'].isEnabled()
    with pytest.raises(ValueError):
        widget.getAbsPos('R')
    with pytest.raises(ValueError):
        widget.setRelStepSize('R', float('nan'))
    assert widget.getRelStepSize('R') == 0
    widget.updatePosition('R', None)
    assert row['Position'].text() == '—°'
    widget.updatePosition('R', 7.0, simulated=True)
    assert 'MOCK' in row['Position'].text()
    widget.updatePosition('R', None, moving=True)
    assert row['StopMoveButton'].isEnabled()
    assert not row['ForwButton'].isEnabled()
    assert not row['SetZeroButton'].isEnabled()
    widget.updatePosition('R', 8.0)
    assert row['ForwButton'].isEnabled()


def test_legacy_speed_on_basic_manager_is_ignored_and_restore_is_passive():
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController
    from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode

    class Group(dict):
        def __iter__(self):
            return iter(self.items())

    basic = Mock(capabilities=ElliptecRotatorManager.capabilities)
    advanced = Mock(capabilities=StandaRotatorManager.capabilities)
    basic.readVerifiedAngle.return_value = 10.0
    advanced.readVerifiedAngle.return_value = 20.0
    ctrl = RotatorController.__new__(RotatorController)
    ctrl._master = SimpleNamespace(rotatorsManager=Group(Basic=basic, Advanced=advanced))
    ctrl._widget = Mock()
    ctrl._widget.getRelStepSize.return_value = 0.5
    ctrl._widget.getSpeed.return_value = 100
    ctrl._RotatorController__logger = Mock()
    state = ctrl.getComponentState()
    assert state['rotators'] == {
        'Basic': {'step': 0.5, 'angleDeg': 10.0},
        'Advanced': {'step': 0.5, 'speed': 100, 'angleDeg': 20.0},
    }
    basic.readVerifiedAngle.assert_called_once_with()
    advanced.readVerifiedAngle.assert_called_once_with()
    basic.reset_mock()
    advanced.reset_mock()
    state['rotators']['Basic']['speed'] = 200  # old v1 state
    for mode in (ComponentStateApplyMode.STARTUP_RESTORE, ComponentStateApplyMode.SETUP_MODE_APPLY):
        ctrl._widget.reset_mock()
        assert ctrl.applyComponentState(state, applyMode=mode) == []
        ctrl._widget.setSpeed.assert_called_once_with('Advanced', 100)
    assert not basic.mock_calls and not advanced.mock_calls
