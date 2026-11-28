"""Which detectors have a live layer, through the real image controller and
widget (canvas-less napari model): none until a frame, stale when a scan
leaves a detector out, removed only on request or by the setting, and the
compatibility switch that keeps one layer per detector.
"""
import logging

import numpy as np
import pytest

from imswitch.imcontrol._test.unit._napari_model_viewer import (
    imageControllerRig, layerNames, stack,
)
from imswitch.imcontrol.model.SetupInfo import ViewerInfo
from imswitch.imcontrol.view.widgets._napari_live_layers import (
    STALE_METADATA_KEY, STALE_OPACITY_FACTOR,
)

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qapp):
    rig = imageControllerRig()
    yield rig
    rig.widget.close()


def _live(rig):
    return sorted(name for name in layerNames(rig.viewer) if name.startswith('Live: '))


def test_no_live_layer_before_a_detector_delivers_a_frame(rig):
    assert _live(rig) == []
    rig.publish('Camera', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    assert _live(rig) == ['Live: Camera']


def test_participants_get_their_layer_when_the_scan_is_built(rig):
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDred']}, {}, [])
    assert _live(rig) == ['Live: APDred']


def test_a_detector_left_out_is_dimmed_and_reduced_not_deleted(rig, caplog):
    rig.publish('APDred', stack(filled_planes=8), (7,))
    layer = rig.widget.imgLayers['APDred']
    layer.opacity = 0.8
    rig.controller._onScanRunStarting()
    with caplog.at_level(logging.INFO):
        rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    layer = rig.widget.imgLayers['APDred']
    assert layer.name == 'Live: APDred' and layer.data.ndim == 2
    assert layer.opacity == pytest.approx(0.8 * STALE_OPACITY_FACTOR)
    assert 'APDred is not in this scan' in caplog.text
    assert rig.widget.liveLayerControls.removeStaleButton.text() == 'Remove stale (1)'

    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))   # it is back
    layer = rig.widget.imgLayers['APDred']
    assert layer.opacity == pytest.approx(0.8)
    assert STALE_METADATA_KEY not in layer.metadata


def test_a_stale_layer_keeps_its_own_opacity_through_a_rebuild(rig):
    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    rig.viewer.dims.ndisplay = 3                                        # rebuilds it
    rig.publish('APDred', stack(filled_planes=1), (0,))
    assert rig.widget.imgLayers['APDred'].opacity == pytest.approx(1.0)
    rig.viewer.dims.ndisplay = 2


def test_remove_stale_deletes_them_and_a_new_frame_brings_one_back_as_it_was(rig):
    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    rig.widget.imgLayers['APDred'].colormap = 'magma'
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    assert rig.controller.removeStaleLayers() == ['APDred']
    assert 'Live: APDred' not in layerNames(rig.viewer)
    assert rig.widget.liveLayerControls.removeStaleButton.text() == 'Remove stale'

    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    layer = rig.widget.imgLayers['APDred']
    assert layer.colormap.name == 'magma' and layer.opacity == pytest.approx(1.0)


def test_the_button_removes_stale_layers(rig):
    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    rig.widget.liveLayerControls.removeStaleButton.click()
    assert 'Live: APDred' not in layerNames(rig.viewer)


def test_the_setting_removes_stale_layers_at_once(qapp):
    rig = imageControllerRig(viewer=ViewerInfo(removeStaleLayers=True))
    rig.publish('APDred', stack(filled_planes=8), (7,))
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    assert 'Live: APDred' not in layerNames(rig.viewer)
    assert rig.viewer.dims.ndim == 2
    rig.widget.close()


def test_the_compatibility_switch_gives_every_detector_a_layer_from_startup(qapp):
    rig = imageControllerRig(viewer=ViewerInfo(layerPerDetector=True))
    assert _live(rig) == ['Live: APDgreen', 'Live: APDred', 'Live: Camera']
    rig.publish('APDred', stack(filled_planes=8), (7,))
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    layer = rig.widget.imgLayers['APDred']
    assert layer.data.ndim == 2 and layer.opacity == pytest.approx(1.0)   # reduced, not dimmed
    assert rig.controller.removeStaleLayers() == []
    rig.widget.close()


def test_a_free_running_camera_is_not_made_stale_by_a_scan(rig):
    rig.publish('Camera', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDred']}, {}, [])
    assert rig.widget.imgLayers['Camera'].opacity == pytest.approx(1.0)
