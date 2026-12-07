"""ESP32, GRBL and SQUID stages take relative moves only. An absolute move
(setPosition: the Positioner panel, tiling, autofocus, scripts) must really
move the stage, by the difference to the tracked position, and the tracked
position must stay what the relative move records."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from imswitch.imcontrol.model.SetupInfo import PositionerInfo
from imswitch.imcontrol.model.devices.status import DeviceNotConnectedError
from imswitch.imcontrol.model.managers.positioners.ESP32StageManager import ESP32StageManager
from imswitch.imcontrol.model.managers.positioners.GRBLStageManager import GRBLStageManager
from imswitch.imcontrol.model.managers.positioners.SQUIDStageManager import SQUIDStageManager


def _info(manager, **props):
    return PositionerInfo(managerName=manager, axes=['X', 'Y', 'Z'],
                          managerProperties={'rs232device': 'board', **props},
                          forPositioning=True)


class _GrblBoard:
    def __init__(self):
        self.moves = []

    def move_rel(self, steps, blocking=False):
        self.moves.append((steps, blocking))


def _grbl():
    board = _GrblBoard()
    stage = GRBLStageManager(_info('GRBLStageManager', PHYS_TO_GRBL_FAC=0.1),
                             'grbl', rs232sManager={'board': SimpleNamespace(_board=board)})
    stage._requireConnected = lambda action: None
    return stage, board


def test_an_esp32_absolute_move_sends_the_difference_as_a_relative_move():
    board = MagicMock()
    stage = ESP32StageManager(_info('ESP32StageManager', PHYS_FACTOR=2),
                              'esp32', rs232sManager={'board': board})
    stage.move(300, 'X')
    board.reset_mock()

    stage.setPosition(1000, 'X')

    board.move_x.assert_called_once_with(1400, stage.SPEED, is_blocking=False)
    assert stage.position['X'] == 1000


def test_an_esp32_absolute_move_the_board_refused_keeps_the_tracked_position():
    board = MagicMock()
    board.move_y.return_value = False
    stage = ESP32StageManager(_info('ESP32StageManager'), 'esp32', rs232sManager={'board': board})

    stage.setPosition(50, 'Y')

    board.move_y.assert_called_once()
    assert stage.position['Y'] == 0


def test_a_grbl_absolute_move_sends_the_difference_as_a_relative_move():
    stage, board = _grbl()
    stage.move(100, 'Y')
    board.moves.clear()

    stage.setPosition(400, 'Y')

    assert board.moves == [((0, pytest.approx(30.0), 0), False)]
    assert stage.position['Y'] == 400


def test_a_grbl_absolute_move_is_refused_while_the_position_is_unknown():
    stage, board = _grbl()
    stage._positionLost = True

    with pytest.raises(DeviceNotConnectedError):
        stage.setPosition(400, 'Y')
    assert board.moves == []
    assert stage.position['Y'] == 0


def test_a_squid_absolute_move_sends_whole_microsteps_and_tracks_them():
    transport = MagicMock()
    stage = SQUIDStageManager(_info('SQUIDStageManager'), 'squid', rs232sManager={'board': transport})
    stage.move(10, 'Z')
    transport.reset_mock()

    stage.setPosition(25.4, 'Z')

    transport._squid.move_z_usteps.assert_called_once_with(15)
    assert stage.position['Z'] == 25


@pytest.mark.parametrize('make', ['esp32', 'grbl', 'squid'])
def test_an_absolute_move_to_where_the_stage_is_sends_nothing(make):
    if make == 'esp32':
        board = MagicMock()
        stage = ESP32StageManager(_info('ESP32StageManager'), 'esp32', rs232sManager={'board': board})
        sent = lambda: board.mock_calls  # noqa: E731
    elif make == 'grbl':
        stage, grblBoard = _grbl()
        sent = lambda: grblBoard.moves  # noqa: E731
    else:
        transport = MagicMock()
        stage = SQUIDStageManager(_info('SQUIDStageManager'), 'squid',
                                  rs232sManager={'board': transport})
        sent = lambda: transport._squid.mock_calls  # noqa: E731

    stage.setPosition(0, 'X')

    assert sent() == []
    assert stage.position['X'] == 0
