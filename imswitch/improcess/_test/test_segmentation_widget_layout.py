"""The Segmentation panel's layout and its small conveniences, on the real widget.

It has to fit a narrow dock, show only the settings of the selected method,
and give the preview the controls a person tuning a threshold reaches for:
Live, overlay opacity, Clear, and how many objects came out.
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.view.SegmentationWidget import (  # noqa: E402
    LIVE_PREVIEW_DELAY_MS,
    METHODS,
    SegmentationWidget,
)

NARROW_DOCK_PX = 320
LABELS_PREVIEW = SegmentationWidget._preview_layer_name
SPOT_VALUE = 100.0


def _two_spots(shape=(64, 64)):
    image = np.zeros(shape, dtype=np.float32)
    image[..., 8:20, 8:20] = SPOT_VALUE
    image[..., 36:56, 30:50] = SPOT_VALUE
    return image


@pytest.fixture
def panel(qtbot):
    viewer = ViewerModel()
    viewer.add_image(_two_spots(), name="spots")
    widget = SegmentationWidget(viewer)
    qtbot.addWidget(widget)
    return viewer, widget


def _select_method(widget, method):
    widget.methodCombo.setCurrentIndex([m[0] for m in METHODS].index(method))


def _shown(widget, field):
    return not field.isHidden() and not widget._rowLabels[field].isHidden()


def test_the_panel_fits_a_narrow_dock(panel):
    _viewer, widget = panel
    widget.cleanupSection.setExpanded(True)
    for method, _label, _tip in METHODS:
        _select_method(widget, method)
        assert widget.minimumSizeHint().width() <= NARROW_DOCK_PX, method


@pytest.mark.parametrize("method, fields", [
    ("otsu", ()),
    ("manual", ("thresholdSpin",)),
    ("local", ("localBlockSpin", "localOffsetSpin")),
    ("watershed", ("watershedDistanceSpin",)),
])
def test_only_the_selected_methods_settings_are_shown(panel, method, fields):
    _viewer, widget = panel
    _select_method(widget, method)
    for name in ("thresholdSpin", "localBlockSpin", "localOffsetSpin", "watershedDistanceSpin"):
        assert _shown(widget, getattr(widget, name)) == (name in fields), name
    assert widget.parameterValues()["threshold_method"] == method


def test_outside_is_shown_only_once_a_region_is_chosen(panel):
    _viewer, widget = panel
    assert not _shown(widget, widget.roiModeCombo)


def test_cleanup_header_counts_the_steps_that_are_on(panel):
    _viewer, widget = panel
    assert widget.cleanupSection.toggle.text() == "Clean-up"
    widget.fillHolesCheck.setChecked(True)
    widget.smoothSpin.setValue(1.0)
    assert widget.cleanupSection.toggle.text() == "Clean-up (2 on)"


def test_opacity_applies_to_the_preview_on_screen(panel):
    viewer, widget = panel
    widget.opacitySpin.setValue(80)
    widget.previewButton.click()
    assert viewer.layers[LABELS_PREVIEW].opacity == pytest.approx(0.8)
    widget.opacitySpin.setValue(30)
    assert viewer.layers[LABELS_PREVIEW].opacity == pytest.approx(0.3)


def test_clear_removes_the_preview_and_the_histogram(panel):
    viewer, widget = panel
    widget.previewButton.click()
    assert not widget.histogramPlot.isHidden()
    widget.previewClearButton.click()
    assert LABELS_PREVIEW not in [layer.name for layer in viewer.layers]
    assert widget.histogramPlot.isHidden()


def test_live_preview_follows_a_change_after_a_pause(qtbot, panel):
    viewer, widget = panel
    widget.liveCheck.setChecked(True)                      # previews at once
    assert int(viewer.layers[LABELS_PREVIEW].data.max()) == 2
    widget.minAreaSpin.setValue(300)                       # drops the small spot
    assert int(viewer.layers[LABELS_PREVIEW].data.max()) == 2  # not yet: it waits
    qtbot.waitUntil(
        lambda: int(viewer.layers[LABELS_PREVIEW].data.max()) == 1,
        timeout=LIVE_PREVIEW_DELAY_MS * 10,
    )
    assert "Preview: 1 region(s)" in widget.summaryLabel.text()


def test_without_live_a_change_does_not_recompute(qtbot, panel):
    viewer, widget = panel
    widget.previewButton.click()
    widget.minAreaSpin.setValue(300)
    qtbot.wait(LIVE_PREVIEW_DELAY_MS * 2)
    assert int(viewer.layers[LABELS_PREVIEW].data.max()) == 2


def test_add_rois_says_how_many_objects_the_last_segmentation_has(panel):
    _viewer, widget = panel
    assert not widget.addRoisButton.isEnabled() and not widget.exportButton.isEnabled()
    result = widget.processor.apply(
        ArrayProcessingResult("spots", _two_spots(), ["Y", "X"]), widget.parameterValues()
    )
    widget.setCurrentResult(result)
    assert widget.addRoisButton.text() == "Add 2 ROIs"
    assert widget.addRoisButton.isEnabled() and widget.exportButton.isEnabled()
    widget.setCurrentResult(ArrayProcessingResult("spots", _two_spots(), ["Y", "X"]))
    assert widget.addRoisButton.text() == "Add ROIs"
    assert not widget.addRoisButton.isEnabled()
