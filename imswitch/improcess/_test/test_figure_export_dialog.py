"""The Export figure dialog, against a real napari ViewerModel."""

import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.model.annotations import TEXT, Annotation, annotations_of  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.view.FigureExportDialog import (  # noqa: E402
    DIALOG_WIDTH_PX,
    FigureExportDialog,
)

SVG = "{http://www.w3.org/2000/svg}"


@pytest.fixture
def dialog(qtbot):
    viewer = ViewerModel()
    data = np.arange(64 * 80, dtype=float).reshape(64, 80)
    viewer.add_image(data, name="cells", scale=(0.1, 0.1), metadata={"scale_unit": "um"})
    result = ArrayProcessingResult("cells", data, ["Y", "X"], axis_scales=[0.1, 0.1], scale_unit="um")
    annotations_of(result).items.append(Annotation(TEXT, [(1.0, 1.0)], text="hello"))
    widget = FigureExportDialog(viewer, resultProvider=lambda: result)
    qtbot.addWidget(widget)
    return widget


def test_dialog_fits_a_narrow_column(dialog):
    assert dialog.minimumSizeHint().width() <= DIALOG_WIDTH_PX


def test_preview_and_summary(dialog):
    dialog.updatePreview()
    assert not dialog.previewLabel.pixmap().isNull()
    assert "mm" in dialog.summaryLabel.text()
    assert dialog.exportButton.isEnabled()


def test_export_svg_with_annotations_and_scale_bar(dialog, tmp_path):
    path = dialog.exportTo(tmp_path / "figure")
    assert path.suffix == ".svg"
    root = ET.parse(path).getroot()
    assert [t.text for t in root.findall(f".//{SVG}g[@id='annotations']/{SVG}text")] == ["hello"]
    assert root.find(f".//{SVG}g[@id='scale-bar']") is not None


def test_unchecking_annotations_leaves_them_out(dialog, tmp_path):
    dialog.annotationsCheck.setChecked(False)
    dialog.scaleBarCheck.setChecked(False)
    root = ET.parse(dialog.exportTo(tmp_path / "plain.svg")).getroot()
    assert root.find(f".//{SVG}g[@id='annotations']") is None
    assert root.find(f".//{SVG}g[@id='scale-bar']") is None


def test_png_export_uses_pixel_scale(dialog, tmp_path):
    from PIL import Image

    dialog.setFormat("png")
    dialog.sizeModeCombo.setCurrentIndex(dialog.sizeModeCombo.findData("pixel_scale"))
    dialog.pixelScaleSpin.setValue(2)
    path = dialog.exportTo(tmp_path / "figure.png")
    with Image.open(path) as image:
        assert image.size == (160, 128)


def test_no_image_disables_export(qtbot):
    widget = FigureExportDialog(ViewerModel())
    qtbot.addWidget(widget)
    widget.updatePreview()
    assert not widget.exportButton.isEnabled()
    assert "no visible image" in widget.previewLabel.text()
