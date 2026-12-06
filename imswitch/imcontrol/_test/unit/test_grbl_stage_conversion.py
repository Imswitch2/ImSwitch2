"""Each GRBL stage converts with its own PHYS_TO_GRBL_FAC / _Z: a second
stage with different factors must not change how the first one moves, and a
factor that is not set keeps its default even when the other one is set."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.SetupInfo import PositionerInfo
from imswitch.imcontrol.model.managers.positioners import GRBLStageManager as module
from imswitch.imcontrol.model.managers.positioners.GRBLStageManager import GRBLStageManager


class _Board:
    def __init__(self):
        self.moves = []

    def move_rel(self, steps, blocking=False):
        self.moves.append(steps)


def _stage(name, **factors):
    board = _Board()
    transport = SimpleNamespace(_board=board)
    info = PositionerInfo(managerName='GRBLStageManager', axes=['X', 'Y', 'Z'],
                          forPositioning=True,
                          managerProperties={'rs232device': 'board', **factors})
    stage = GRBLStageManager(info, name, rs232sManager={'board': transport})
    stage._requirePosition = lambda: None
    return stage, board


def test_a_second_stage_does_not_change_the_first_stages_factors():
    first, firstBoard = _stage('first', PHYS_TO_GRBL_FAC=0.1, PHYS_TO_GRBL_FAC_Z=0.1)
    _stage('second', PHYS_TO_GRBL_FAC=10, PHYS_TO_GRBL_FAC_Z=10)

    first.move(100, 'Y')
    first.move(100, 'Z')

    assert firstBoard.moves == [(0, pytest.approx(10.0), 0), (0, 0, pytest.approx(10.0))]
    assert (module.PHYS_TO_GRBL_FAC, module.PHYS_TO_GRBL_FAC_Z) == (0.1, 0.1)


def test_each_factor_is_read_on_its_own():
    stage, board = _stage('stage', PHYS_TO_GRBL_FAC=2)   # no _Z: the default 0.1

    stage.move(10, 'Y')
    stage.move(10, 'Z')

    assert board.moves == [(0, pytest.approx(20.0), 0), (0, 0, pytest.approx(1.0))]
