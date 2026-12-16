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
from imswitch.imcontrol.controller.controllers.SetupModesController import SetupModesController


pytestmark = pytest.mark.nohardware


def _channel():
    return SimpleNamespace(sharedAttrs=SharedAttributes())


def _published(channel, category):
    return {key[1:]: value for key, value in channel.sharedAttrs if key[0] == category}


class _BrokenTable:
    def __setitem__(self, key, value):
        raise RuntimeError('table gone')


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
