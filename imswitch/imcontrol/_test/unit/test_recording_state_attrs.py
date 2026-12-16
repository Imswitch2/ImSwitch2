"""The focus lock, the Setup Modes panel and the SLM panel publish their state
into the shared attribute table, so every recording says whether the lock was
on, which presets were applied and what the SLM displayed. Hardware-free.
"""
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import h5py
import numpy as np
import pytest
import zarr

from imswitch.imcommon.framework import SignalInterface
from imswitch.imcommon.model import SharedAttributes
from imswitch.imcontrol.controller.controllers.FocusLockController import FocusLockController
from imswitch.imcontrol.controller.controllers.SetupModesController import SetupModesController
from imswitch.imcontrol.model import focus_lock_quality as flq

from .focus_lock_sim import Rig

pytestmark = pytest.mark.nohardware


def _channel():
    return SimpleNamespace(sharedAttrs=SharedAttributes())


def _published(channel, category):
    return {key[1:]: value for key, value in channel.sharedAttrs if key[0] == category}


class _BrokenTable:
    def __setitem__(self, key, value):
        raise RuntimeError('table gone')


# --- focus lock --------------------------------------------------------------

@pytest.fixture
def lockRig(tmp_path, monkeypatch):
    monkeypatch.setattr(flq, 'lock_state_path', lambda: tmp_path / 'focus_lock_state.json')
    rig = Rig(monkeypatch)
    rig.ctrl._commChannel = _channel()
    return rig


def test_the_focus_lock_publishes_locked_and_set_point(lockRig):
    lockRig.lock()
    assert _published(lockRig.ctrl._commChannel, 'FocusLock') == {
        ('State',): 'locked',
        ('Locked',): True,
        ('SetPoint',): pytest.approx(float(lockRig.ctrl.pi.setPoint)),
        ('SetPointUnit',): 'px',
    }
    assert lockRig.ctrl.pi.setPoint == pytest.approx(lockRig.row0, abs=2.0)


def test_a_new_lock_is_published_before_the_next_frame(lockRig):
    lockRig.frame()
    lockRig.ctrl._widget.lockButton.checked = True
    FocusLockController.lockFocus(lockRig.ctrl, lockRig.z)
    assert lockRig.ctrl._commChannel.sharedAttrs[('FocusLock', 'Locked')] is True


def test_unlocking_updates_the_published_state(lockRig):
    lockRig.lock()
    FocusLockController.unlockFocus(lockRig.ctrl)
    assert _published(lockRig.ctrl._commChannel, 'FocusLock') == {
        ('State',): 'unlocked', ('Locked',): False,
        ('SetPoint',): None, ('SetPointUnit',): 'px',
    }


def test_a_held_lock_is_not_published_as_locked_but_keeps_its_set_point(lockRig):
    engine = lockRig.lock()
    setPoint = float(lockRig.ctrl.pi.setPoint)
    engine.setHoldSettings(5, 5.0, holdOnImageChange=True)
    assert lockRig.frames(6, amp=300)[-1] == 'holding'
    attrs = lockRig.ctrl._commChannel.sharedAttrs
    assert attrs[('FocusLock', 'State')] == 'holding'
    assert attrs[('FocusLock', 'Locked')] is False
    assert attrs[('FocusLock', 'SetPoint')] == pytest.approx(setPoint)


def test_the_focus_lock_writes_only_when_its_state_changes(lockRig):
    lockRig.lock()
    writes = []
    lockRig.ctrl._commChannel.sharedAttrs.sigAttributeSet.connect(
        lambda key, value: writes.append(key))
    assert set(lockRig.frames(30)) == {'locked'}
    assert writes == [], 'no per-frame metadata writes'


def test_the_focus_lock_publishes_from_its_own_thread_only(lockRig):
    lockRig.lock()
    lockRig.ctrl._onControllerThread = lambda: False        # as a worker sees it
    lockRig.ctrl.locked = False
    FocusLockController._publishRecordingState(lockRig.ctrl)
    attrs = lockRig.ctrl._commChannel.sharedAttrs
    assert attrs[('FocusLock', 'State')] == 'locked', 'not written off-thread'
    lockRig.ctrl._onControllerThread = lambda: True
    lockRig.pump()                                          # the queued call runs
    assert attrs[('FocusLock', 'State')] == 'unlocked'


def test_a_focus_lock_that_cannot_publish_still_locks_and_unlocks(lockRig):
    lockRig.ctrl._commChannel = SimpleNamespace(sharedAttrs=_BrokenTable())
    lockRig.lock()
    assert lockRig.state() == 'locked'
    FocusLockController.unlockFocus(lockRig.ctrl)
    assert lockRig.state() == 'unlocked'


# --- setup modes -------------------------------------------------------------

def _modesController(channel):
    controller = SetupModesController.__new__(SetupModesController)
    controller._commChannel = channel
    controller._logger = Mock()
    controller._activeModeNames = {}
    controller._selectedModeNames = {}
    controller._activeModeName = None
    return controller


def test_the_active_setup_mode_is_recorded():
    channel = _channel()
    controller = _modesController(channel)
    controller._setActiveMode('Confocal', {'groupId': 'general'})
    controller._setActiveMode('STED 775', {'groupId': 'depletion'})
    assert _published(channel, 'SetupMode') == {
        ('LastApplied',): {'general': 'Confocal', 'depletion': 'STED 775'}}


def test_clearing_the_mode_clears_the_record():
    channel = _channel()
    controller = _modesController(channel)
    controller._setActiveMode('Confocal', {'groupId': 'general'})
    controller._clearActiveMode('Confocal')
    assert channel.sharedAttrs[('SetupMode', 'LastApplied')] == {}


def test_renaming_the_applied_mode_renames_the_record():
    channel = _channel()
    controller = _modesController(channel)
    controller._setActiveMode('Confocal', {'groupId': 'general'})
    controller._renameActiveMode('Confocal', 'Confocal 488')
    assert channel.sharedAttrs[('SetupMode', 'LastApplied')] == {'general': 'Confocal 488'}


def test_a_refresh_of_the_panel_records_what_the_backend_applied():
    """Applying, deleting a group and moving a mode set the map directly and
    then refresh the panel."""
    channel = _channel()
    controller = _modesController(channel)
    controller._setupModeController = None
    controller._widget = Mock()
    controller._activeModeNames = {'general': 'Widefield'}
    controller.refreshModes()
    assert channel.sharedAttrs[('SetupMode', 'LastApplied')] == {'general': 'Widefield'}


def test_the_record_is_a_copy_the_panel_does_not_change_later():
    channel = _channel()
    controller = _modesController(channel)
    controller._setActiveMode('Confocal', {'groupId': 'general'})
    recorded = channel.sharedAttrs[('SetupMode', 'LastApplied')]
    controller._activeModeNames['general'] = 'Other'
    assert recorded == {'general': 'Confocal'}


def test_a_setup_modes_panel_that_cannot_publish_still_marks_the_mode():
    controller = _modesController(SimpleNamespace(sharedAttrs=_BrokenTable()))
    controller._setActiveMode('Confocal', {'groupId': 'general'})
    assert controller._activeModeMapping() == {'general': 'Confocal'}
    del controller._commChannel                 # a test double without a channel
    controller._clearActiveMode('Confocal')
    assert controller._activeModeMapping() == {}
