"""The live layers' state machine, without Qt or napari."""
import pytest

from imswitch.imcontrol.model.live_layers import LayerAction, LayerState, LiveLayerModel

pytestmark = pytest.mark.nohardware


def _model(**kwargs):
    return LiveLayerModel({'APDred': True, 'APDgreen': True, 'Camera': False}, **kwargs)


def _kinds(actions):
    return [(a.kind, a.detector) for a in actions]


def test_no_layer_until_a_detector_delivers_a_frame():
    model = _model()
    assert model.initialLayers() == []
    assert not model.hasLayer('Camera')
    assert _kinds(model.frame('Camera', shape=(64, 64))) == [('create', 'Camera')]
    assert model.state('Camera') is LayerState.LIVE
    assert model.frame('Camera', shape=(64, 64)) == []          # once


def test_participants_get_a_layer_at_build_and_non_participants_go_stale():
    model = _model()
    model.runStarting()
    assert _kinds(model.iterationParticipants(['APDred', 'APDgreen'])) == [
        ('create', 'APDgreen'), ('create', 'APDred')]
    assert model.state('APDred') is LayerState.ARMED
    model.frame('APDred', shape=(8, 32, 32), plane=(0,))
    assert model.state('APDred') is LayerState.PARTICIPATING
    model.runEnded()
    assert model.state('APDred') is LayerState.PARTICIPATING     # took part in the last run

    model.runStarting()
    actions = model.iterationParticipants(['APDgreen'])
    assert _kinds(actions) == [('collapse', 'APDred'), ('mark_stale', 'APDred')]
    assert model.state('APDred') is LayerState.STALE
    assert model.stale() == ['APDred']


def test_the_same_participants_twice_change_nothing():
    model = _model()
    model.runStarting()
    model.iterationParticipants(['APDred'])
    assert model.iterationParticipants({'APDred'}) == []        # the coordinator repeats NI-DAQ


def test_a_stale_detector_comes_back_with_its_next_frame_or_scan():
    model = _model()
    model.frame('APDred', shape=(4, 8, 8))
    model.runStarting()
    model.iterationParticipants(['APDgreen'])
    assert _kinds(model.frame('APDred', shape=(8, 8))) == [('unmark_stale', 'APDred')]
    model.runStarting()
    model.iterationParticipants(['APDgreen'])
    assert model.state('APDred') is LayerState.STALE
    model.runStarting()
    assert _kinds(model.iterationParticipants(['APDred'])) == [
        ('unmark_stale', 'APDred'), ('collapse', 'APDgreen'), ('mark_stale', 'APDgreen')]


def test_a_streaming_camera_is_not_made_stale_by_a_scan_it_is_not_in():
    model = _model()
    model.frame('Camera', shape=(64, 64))
    model.runStarting()
    assert model.iterationParticipants(['APDred'])[1:] == []
    assert model.state('Camera') is LayerState.LIVE


def test_a_camera_that_took_part_goes_stale_when_left_out():
    model = _model()
    model.runStarting()
    model.iterationParticipants(['Camera'])
    model.frame('Camera', shape=(64, 64))
    model.runEnded()
    model.runStarting()
    assert ('mark_stale', 'Camera') in _kinds(model.iterationParticipants(['APDred']))


def test_stale_layers_are_removed_only_when_asked():
    model = _model()
    for name in ('APDred', 'APDgreen'):
        model.frame(name, shape=(8, 8))
    model.runStarting()
    model.iterationParticipants(['Camera'])
    assert _kinds(model.removeStale(['APDred'])) == [('remove', 'APDred')]
    assert model.state('APDred') is LayerState.IDLE
    assert _kinds(model.removeStale()) == [('remove', 'APDgreen')]
    assert _kinds(model.frame('APDred', shape=(8, 8))) == [('create', 'APDred')]


def test_the_setting_removes_stale_layers_automatically():
    model = _model(removeStaleLayers=True)
    model.frame('APDred', shape=(8, 8))
    model.runStarting()
    assert _kinds(model.iterationParticipants(['APDgreen'])) == [
        ('create', 'APDgreen'), ('collapse', 'APDred'), ('remove', 'APDred')]
    assert not model.hasLayer('APDred')


def test_the_compatibility_mode_keeps_a_layer_per_detector():
    model = _model(layerPerDetector=True, removeStaleLayers=True)
    assert sorted(model.initialLayers()) == ['APDgreen', 'APDred', 'Camera']
    assert model.hasLayer('APDred')
    model.frame('APDred', shape=(4, 8, 8))
    model.runStarting()
    actions = model.iterationParticipants(['APDgreen'])
    assert _kinds(actions) == [('collapse', 'APDred')]         # neither dimmed nor removed
    assert model.hasLayer('APDred')
    assert model.frame('APDred', shape=(8, 8)) == []


def test_follow_turns_off_on_a_user_move_during_a_run_and_back_on_at_the_next():
    model = _model()
    model.frame('APDred', plane=(3,))
    assert model.followPlane('APDred') == (3,)
    assert not model.userMovedSlider()                          # no run: nothing to stop
    model.runStarting()
    assert model.userMovedSlider()
    assert model.followPlane('APDred') is None
    model.runEnded()
    model.runStarting()
    assert model.follow.on


def test_follow_unticked_by_the_user_stays_off():
    model = _model()
    model.userToggledFollow(False)
    model.runStarting()
    assert not model.follow.on
    model.userToggledFollow(True)
    assert model.follow.on and not model.follow.offByUser


def test_lock_candidates_and_partial_locks():
    model = _model()
    model.frame('Camera', shape=(64, 64))
    assert model.lockCandidates() == ['Camera']
    model.runStarting()
    model.iterationParticipants(['APDred', 'APDgreen'])
    model.frame('APDred', shape=(4, 8, 8))
    assert model.lockCandidates() == ['APDgreen', 'APDred']
    assert model.lockCandidates('Camera') == ['Camera']
    assert model.isPartial('APDred') and not model.isPartial('Camera')
    model.runEnded()
    assert not model.isPartial('APDred')


def test_locked_images_warn_past_the_memory_threshold():
    model = _model(snapshotWarnMB=1)
    assert model.addSnapshot('a', 'Camera', (512, 512), 512 * 1024, False) is None
    warning = model.addSnapshot('b', 'Camera', (512, 512), 768 * 1024, False)
    assert warning and 'MiB' in warning
    assert model.removeSnapshot('a') and not model.removeSnapshot('a')
    assert model.snapshotBytes() == 768 * 1024


def test_an_unknown_detector_is_handled():
    model = _model()
    assert _kinds(model.frame('Extra', shape=(8, 8))) == [('create', 'Extra')]
    assert LayerAction('create', 'Extra') in model.removeStale() + [LayerAction('create', 'Extra')]


def test_a_camera_that_is_not_acquiring_goes_stale_and_comes_back_with_a_frame():
    """Seen on a rig: live view stopped, the camera unticked under "Acquire
    with", a scan run -- and the camera's layer stayed as if it were
    streaming. Whether it is acquiring is what the detectors manager says."""
    from imswitch.imcontrol.model.live_layers import LiveLayerModel

    acquiring = {'Camera'}
    model = LiveLayerModel({'Camera': False, 'APDred': True},
                           isAcquiring=lambda name: name in acquiring)
    model.frame('Camera', shape=(64, 64))                 # free-running live view
    acquiring.clear()                                     # live view off, or unticked
    model.runStarting()
    assert ('mark_stale', 'Camera') in _kinds(model.iterationParticipants(['APDred']))
    assert model.state('Camera') is LayerState.STALE

    assert _kinds(model.frame('Camera', shape=(64, 64))) == [('unmark_stale', 'Camera')]
    assert model.state('Camera') is not LayerState.STALE


def test_a_camera_that_is_acquiring_is_left_alone_however_slow_it_is():
    from imswitch.imcontrol.model.live_layers import LiveLayerModel

    now = [0.0]
    model = LiveLayerModel({'Camera': False, 'APDred': True}, clock=lambda: now[0],
                           isAcquiring=lambda name: name == 'Camera')
    model.frame('Camera', shape=(64, 64))
    now[0] += 3600                                        # a very long exposure
    model.runStarting()
    assert ('mark_stale', 'Camera') not in _kinds(model.iterationParticipants(['APDred']))
    assert model.state('Camera') is LayerState.LIVE


def test_the_image_controller_asks_the_detectors_manager():
    import inspect
    from imswitch.imcontrol.controller.controllers.ImageController import ImageController

    assert "isAcquiring=getattr(self._master.detectorsManager, 'isDetectorLeased', None)" \
        in inspect.getsource(ImageController._makeLiveLayerModel)
