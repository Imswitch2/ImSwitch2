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
from imswitch.imcontrol.controller.controllers.SLMsController import (
    SLMsController, section_pattern_record,
)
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


# --- SLM ---------------------------------------------------------------------

_SECTION = {
    'patterns': {'enabled': True, 'active': True, 'items': {
        'lens_phase': {'params': {'active': False, 'focal_mm': 225.0}},
        'vortex': {'params': {'active': True, 'charge': 1}},
    }},
    'cgh': {'enabled': True, 'active': False, 'selected_target': None, 'items': {
        'multi_foci': {'params': {'period_x_px': 6.0}}}},
    'aberrations': {'enabled': True, 'active': True, 'items': {
        'zernike': {'params': {'defocus': 0.2}}}},
    'corrections': {'active': False, 'apply_correction_pattern': True},
}


def _turnEventLoop(qapp, done, timeout=1.0):
    import time
    deadline = time.monotonic() + timeout
    while not done() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    assert done()


def _slmController(channel, *, focal=None):
    slmcoreQt = pytest.importorskip('slmcore.qt')
    mode = slmcoreQt.SLMControlMode.EDITOR
    session = Mock()
    session.control_mode = mode
    session.current_config_path = '/slm/configs/donut.h5'
    session.editor_writes_allowed = True
    session.runtime.get_section_state_copy.return_value.to_dict.return_value = _SECTION
    address = SimpleNamespace(slm_key='left', section_key='sec_0')
    controller = SLMsController.__new__(SLMsController)
    SignalInterface.__init__(controller)       # the QObject, not the hardware
    controller._commChannel = channel
    controller._slm_display_names = {'left': 'Left'}
    controller._slm_qt_sessions = {'left': session}
    controller.slm_host_bridge = SimpleNamespace(
        control_mode=mode, section_addresses=lambda: (address,),
        focal_is_available=lambda address, writable=False: focal is not None,
        get_focal_length=lambda address: focal,
        measurement_planes=lambda: ('Sample',), get_measurement_plane=lambda: 'Sample')
    return controller, session


def test_an_slm_panel_publishes_its_control_mode_and_configuration():
    channel = _channel()
    controller, _ = _slmController(channel, focal=225.0)
    controller._publishRecordingState()
    assert _published(channel, 'SLM') == {
        ('left', 'ControlMode'): 'editor',
        ('left', 'ConfigName'): 'donut.h5',
        ('left', 'ConfigPath'): '/slm/configs/donut.h5',
        ('left', 'FocalLengths'): {'sec_0': 225.0},
        ('left', 'ObservationPlane'): 'Sample',
        ('left', 'Patterns'): {'sec_0': {
            'patterns': {'active': True, 'items': {'vortex': {'charge': 1}}},
            'cgh': {'active': False, 'target': None},
            'aberrations': {'active': True, 'items': {'zernike': {'defocus': 0.2}}},
            'corrections': {'active': False, 'apply_correction_pattern': True},
        }},
    }


def test_an_slm_panel_republishes_only_what_changed():
    channel = _channel()
    controller, session = _slmController(channel)
    controller._publishRecordingState()
    writes = []
    channel.sharedAttrs.sigAttributeSet.connect(lambda key, value: writes.append(key))
    controller._onSlmStateChangedForRecording(SimpleNamespace(kind='frame'))
    assert writes == []
    session.current_config_path = '/slm/configs/tophat.h5'
    controller._onSlmStateChangedForRecording(SimpleNamespace(kind='configuration'))
    assert sorted(key[-1] for key in writes) == ['ConfigName', 'ConfigPath']
    assert channel.sharedAttrs[('SLM', 'left', 'ConfigName')] == 'tophat.h5'


def test_an_slm_panel_whose_changes_cannot_be_followed_publishes_nothing_and_says_so_once():
    """A startup state that is never updated would go stale without a sign."""
    channel = _channel()
    controller, session = _slmController(channel)
    controller._SLMsController__logger = logger = Mock()
    controller.slm_host_bridge.sigStateChanged = SimpleNamespace(
        connect=Mock(side_effect=TypeError('no such signal')))

    controller._followSlmStateForRecording()
    controller._publishRecordingState()                 # what the constructor does next
    session.current_config_path = '/slm/configs/tophat.h5'
    controller._publishRecordingState()

    assert _published(channel, 'SLM') == {}
    assert logger.warning.call_count == 1
    assert 'SLM' in logger.warning.call_args.args[0]


def _followedSlmController(channel):
    controller, session = _slmController(channel)
    controller._widget = None
    controller.slm_host_bridge.sigStateChanged = SimpleNamespace(connect=Mock())
    controller._followSlmStateForRecording()
    controller.slm_host_bridge.sigStateChanged.connect.assert_called_once_with(
        controller._onSlmStateChangedForRecording)
    return controller, session


def test_an_slm_change_is_in_the_record_on_the_next_turn_of_the_event_loop(qapp):
    channel = _channel()
    controller, session = _followedSlmController(channel)
    controller._recordingStatePublishedAt = None        # no publish yet in this burst
    controller._publishedRecordingState = {}

    session.current_config_path = '/slm/configs/tophat.h5'
    controller._onSlmStateChangedForRecording(SimpleNamespace(kind='configuration'))
    assert controller._recordingStateTimer.interval() == 0
    assert _published(channel, 'SLM') == {}             # not inside the change itself
    _turnEventLoop(qapp, lambda: bool(_published(channel, 'SLM')))

    assert channel.sharedAttrs[('SLM', 'left', 'ConfigName')] == 'tophat.h5'


def test_a_burst_of_slm_changes_updates_the_record_once_per_interval(qapp):
    from imswitch.imcontrol.controller.controllers import SLMsController as module

    channel = _channel()
    controller, session = _followedSlmController(channel)
    controller._publishRecordingState()                 # a publish just happened
    calls = []
    channel.sharedAttrs.sigAttributeSet.connect(lambda key, value: calls.append(value))

    for name in ('a.h5', 'b.h5', 'c.h5'):
        session.current_config_path = f'/slm/configs/{name}'
        controller._onSlmStateChangedForRecording(SimpleNamespace(kind='configuration'))
    timer = controller._recordingStateTimer
    assert 0 < timer.interval() <= module._RECORDING_STATE_DELAY_MS
    qapp.processEvents()
    assert calls == []                                  # held back, not dropped
    _turnEventLoop(qapp, lambda: bool(calls), timeout=2.0)

    assert channel.sharedAttrs[('SLM', 'left', 'ConfigName')] == 'c.h5'
    assert len(calls) == 2                              # ConfigName, ConfigPath: once


def test_an_slm_in_fast_config_claims_no_patterns():
    """The compiled frame is displayed; the editable state does not describe it."""
    channel = _channel()
    controller, session = _slmController(channel)
    session.editor_writes_allowed = False
    controller._publishRecordingState()
    assert channel.sharedAttrs[('SLM', 'left', 'Patterns')] is None
    assert channel.sharedAttrs[('SLM', 'left', 'ConfigName')] == 'donut.h5'


def test_an_slm_whose_patterns_cannot_be_read_still_publishes_the_rest():
    channel = _channel()
    controller, session = _slmController(channel)
    session.runtime.get_section_state_copy.side_effect = RuntimeError('session closed')
    controller._publishRecordingState()
    assert channel.sharedAttrs[('SLM', 'left', 'Patterns')] is None
    assert channel.sharedAttrs[('SLM', 'left', 'ControlMode')] == 'editor'


def test_the_selected_hologram_target_is_recorded_with_its_parameters():
    section = json.loads(json.dumps(_SECTION))
    section['cgh'].update(active=True, selected_target='multi_foci')
    assert section_pattern_record(section)['cgh'] == {
        'active': True, 'target': 'multi_foci', 'params': {'period_x_px': 6.0}}


def test_an_slm_without_slmcore_publishes_nothing_and_does_not_raise(monkeypatch):
    channel = _channel()
    controller = SLMsController.__new__(SLMsController)
    SignalInterface.__init__(controller)
    controller._commChannel = channel
    controller._slm_display_names = {'left': 'Left'}
    controller._slm_qt_sessions = {'left': Mock()}
    controller.slm_host_bridge = SimpleNamespace()
    for name in [n for n in sys.modules if n == 'slmcore' or n.startswith('slmcore.')]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, 'slmcore', None)       # import slmcore -> ImportError
    monkeypatch.setitem(sys.modules, 'slmcore.qt', None)

    controller._publishRecordingState()
    controller._onSlmStateChangedForRecording(SimpleNamespace(kind='frame'))
    assert _published(channel, 'SLM') == {}

    del controller.slm_host_bridge                 # a panel that never came up
    controller._publishRecordingState()
    assert _published(channel, 'SLM') == {}


def test_the_real_slmcore_panel_publishes_each_section_at_startup(qapp, tmp_path, monkeypatch):
    pytest.importorskip('slmcore.qt')
    from imswitch import imcontrol
    from imswitch.imcommon.controller import ModuleCommunicationChannel
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
    from imswitch.imcontrol.controller.MasterController import MasterController
    from imswitch.imcontrol.model import setupfolder
    from imswitch.imcontrol.view import ViewSetupInfo
    from imswitch.imcontrol.view.widgets.SLMsWidget import SLMsWidget

    module = importlib.import_module(SLMsController.__module__)
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    monkeypatch.setattr(module, 'getWidgetStatePersistence', lambda: Mock())
    data = json.loads(Path(setupfolder.shippedSetupPath('sted_slm_mock_setup.json'))
                      .read_text(encoding='utf-8'))
    setup = ViewSetupInfo.from_dict(data, infer_missing=True)
    main = SimpleNamespace(controllers={}, _moduleCommChannel=ModuleCommunicationChannel())
    main._moduleCommChannel.register(imcontrol)
    channel = CommunicationChannel(main, setup)
    master = MasterController(setup, channel, main._moduleCommChannel)
    manager = dict(iter(master.slmsManager))['STED SLM']
    monkeypatch.setattr(manager, 'upload_pattern', Mock())
    widget = SLMsWidget(SimpleNamespace())
    controller = None
    try:
        controller = SLMsController(setup, channel, master, widget=widget,
                                    factory=None, moduleCommChannel=None)
        attrs = _published(channel, 'SLM')
        assert attrs[('STED SLM', 'ControlMode')] == 'editor'
        assert attrs[('STED SLM', 'ConfigName')] is None
        assert attrs[('STED SLM', 'FocalLengths')] == {}
        patterns = attrs[('STED SLM', 'Patterns')]
        assert sorted(patterns) == ['sec_0', 'sec_1']
        assert patterns['sec_0'] == {
            'patterns': {'active': False, 'items': {}},
            'cgh': {'active': False, 'target': None},
            'aberrations': {'active': False, 'items': {}},
            'corrections': {'active': False, 'apply_correction_pattern': True,
                            'apply_twopi_value': True}}
        json.dumps(patterns)                        # plain values only
        manager.upload_pattern.assert_not_called()
    finally:
        if controller is not None:
            controller.closeEvent()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()
        master.closeEvent()


# --- the values survive every recording format --------------------------------

_RECORDED = {
    'SLM:left:ControlMode': 'editor',
    'SLM:left:ConfigName': None,
    'SLM:left:FocalLengths': {'sec_0': 225.0},
    'SLM:left:Patterns': {'sec_0': {
        'patterns': {'active': True, 'items': {'vortex': {'charge': 1}}},
        'cgh': {'active': False, 'target': None}}},
    'FocusLock:State': 'locked',
    'FocusLock:Locked': True,
    'FocusLock:SetPoint': 150.25,
    'FocusLock:SetPointUnit': 'px',
    'SetupMode:LastApplied': {'general': 'Confocal'},
}


class _Detectors:
    def __getitem__(self, name):
        return SimpleNamespace(dtype=np.dtype(np.uint16), pixelSizeUm=[1.0, 0.2, 0.1])


def _assertRecorded(loaded):
    assert loaded == {tuple(key.split(':')): value for key, value in _RECORDED.items()}


def test_the_published_state_survives_an_hdf5_file(tmp_path):
    from imswitch.imcontrol.model.managers.RecordingManager import HDF5Storer
    HDF5Storer(str(tmp_path / 'snap'), _Detectors()).snap(
        {'Cam': np.ones((8, 6), np.uint16)}, {'Cam': dict(_RECORDED)})
    with h5py.File(str(tmp_path / 'snap_Cam.h5'), 'r') as file:
        loaded = dict(SharedAttributes.fromHDF5File(file, 'Cam'))
    _assertRecorded({key: value for key, value in loaded.items()
                     if key[0] in ('SLM', 'FocusLock', 'SetupMode')})


def test_the_published_state_survives_a_zarr_store(tmp_path):
    from imswitch.imcontrol.model.managers.RecordingManager import ZarrStorer
    ZarrStorer(str(tmp_path / 'snap'), _Detectors()).snap(
        {'Cam': np.ones((8, 6), np.uint16)}, {'Cam': dict(_RECORDED)})
    root = zarr.open(str(tmp_path / 'snap.zarr'), mode='r')
    loaded = dict(SharedAttributes.fromZarrStore(root, 'Cam'))
    _assertRecorded({key: value for key, value in loaded.items()
                     if key[0] in ('SLM', 'FocusLock', 'SetupMode')})


def test_the_published_state_survives_an_ome_tiff(tmp_path):
    """OME-TIFF holds them as text in its map annotation: mappings as JSON,
    and a value that is None is left out."""
    import tifffile
    from imswitch.imcontrol.model.managers.RecordingManager import TiffStorer
    TiffStorer(str(tmp_path / 'snap'), _Detectors()).snap(
        {'Cam': np.ones((8, 6), np.uint16)}, {'Cam': dict(_RECORDED)})
    with tifffile.TiffFile(str(tmp_path / 'snap_Cam.ome.tiff')) as file:
        xml = file.ome_metadata
    pairs = dict(_mapPairs(xml))
    assert json.loads(pairs['SLM:left:Patterns']) == _RECORDED['SLM:left:Patterns']
    assert json.loads(pairs['SetupMode:LastApplied']) == {'general': 'Confocal'}
    assert pairs['FocusLock:State'] == 'locked'
    assert float(pairs['FocusLock:SetPoint']) == 150.25
    assert 'SLM:left:ConfigName' not in pairs


def _mapPairs(xml):
    import xml.etree.ElementTree as ET
    for element in ET.fromstring(xml).iter():
        if element.tag.endswith('}M') and element.get('K'):
            yield element.get('K'), element.text or ''
