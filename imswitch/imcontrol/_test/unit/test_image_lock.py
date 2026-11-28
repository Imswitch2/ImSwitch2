"""Lock image: a copy of a live image as a layer of its own.

Through the real image controller and widget (canvas-less napari model).
"""
import logging
import re

import numpy as np
import pytest

from imswitch.imcontrol._test.unit._napari_model_viewer import (
    imageControllerRig, layerNames, stack,
)
from imswitch.imcontrol.model.SetupInfo import ViewerInfo
from imswitch.imcontrol.model.scan_frame import SCAN_GEOMETRY_METADATA_KEY

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qapp):
    rig = imageControllerRig()
    yield rig
    rig.widget.close()


def test_lock_copies_the_selected_live_image_with_its_display(rig):
    rig.publish('Camera', np.arange(32 * 32, dtype=np.uint16).reshape(32, 32), None, (0.1, 0.1))
    live = rig.widget.imgLayers['Camera']
    live.colormap, live.contrast_limits = 'magma', (10, 500)
    live.metadata[SCAN_GEOMETRY_METADATA_KEY] = 'geometry'
    rig.viewer.layers.selection.active = live

    (name,) = rig.controller.lockImage()

    assert re.fullmatch(r'Camera \(locked \d\d:\d\d:\d\d\)', name)
    lock = rig.viewer.layers[name]
    np.testing.assert_array_equal(lock.data, live.data)
    assert lock.colormap.name == 'magma' and tuple(lock.contrast_limits) == (10, 500)
    assert tuple(lock.scale) == pytest.approx((0.1, 0.1))
    assert lock.metadata[SCAN_GEOMETRY_METADATA_KEY] == 'geometry'
    assert lock.metadata['imswitch_lock']['partial'] is False
    assert not lock.visible and not getattr(lock, 'protected', False)
    assert rig.viewer.layers.index(lock) < rig.viewer.layers.index(live)
    assert rig.viewer.layers.selection.active is live


def test_a_lock_during_a_scan_is_partial_and_takes_every_participant(rig):
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDred', 'APDgreen']}, {}, [])
    rig.publish('APDred', stack(filled_planes=2), (2,))
    rig.publish('APDgreen', stack(filled_planes=2), (2,))
    rig.viewer.layers.selection.clear()
    rig.widget.liveLayerControls.lockButton.click()
    locks = rig.controller.getLockedImages()
    assert sorted(info['detector'] for info in locks) == ['APDgreen', 'APDred']
    assert all(info['partial'] for info in locks)
    assert all(info['shape'] == (8, 32, 32) for info in locks)


def test_a_lock_survives_the_live_layer_changing_dimensions(rig):
    rig.publish('APDred', stack(filled_planes=8), (7,))
    (name,) = rig.controller.lockImage('APDred')
    rig.publish('APDred', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    rig.controller._onNidaqScanBuilt({'participants': ['APDgreen']}, {}, [])
    assert rig.viewer.layers[name].data.shape == (8, 32, 32)


def test_locks_are_listed_and_removable(rig):
    rig.publish('Camera', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    (name,) = rig.controller.lockImage('Camera')
    assert [info['name'] for info in rig.controller.getLockedImages()] == [name]
    assert rig.controller.removeLockedImage(name)
    assert name not in layerNames(rig.viewer)
    assert rig.controller.getLockedImages() == []
    assert rig.controller._liveLayers.snapshotBytes() == 0
    assert not rig.controller.removeLockedImage(name)


def test_deleting_a_lock_in_napari_forgets_it(rig):
    rig.publish('Camera', np.ones((32, 32), np.uint16), None, (0.1, 0.1))
    (name,) = rig.controller.lockImage('Camera')
    rig.viewer.layers.remove(rig.viewer.layers[name])
    assert rig.controller._liveLayers.snapshots == []


def test_locks_warn_once_they_hold_too_much_memory(qapp, caplog):
    rig = imageControllerRig(viewer=ViewerInfo(snapshotWarnMB=1))
    rig.publish('Camera', np.ones((512, 512), np.uint16), None, (0.1, 0.1))
    with caplog.at_level(logging.WARNING):
        rig.controller.lockImage('Camera')
        assert 'Locked images now hold' not in caplog.text       # 0.5 MiB
        rig.controller.lockImage('Camera')
        rig.controller.lockImage('Camera')
    assert 'Locked images now hold' in caplog.text
    rig.widget.close()


def test_napari_s_duplicate_is_a_lock_too(rig):
    from napari.layers._layer_actions import _duplicate_layer
    rig.controller._onScanRunStarting()
    rig.controller._onNidaqScanBuilt({'participants': ['APDred']}, {}, [])
    rig.publish('APDred', stack(filled_planes=1), (1,))
    rig.viewer.layers.selection.active = rig.widget.imgLayers['APDred']
    _duplicate_layer(rig.viewer.layers)
    (info,) = rig.controller.getLockedImages()
    assert info['detector'] == 'APDred' and info['partial'] is True
    assert rig.controller._liveLayers.snapshots[0].name == info['name']
