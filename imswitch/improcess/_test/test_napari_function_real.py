"""``napari-function`` with the real napari-skimage plugin (skipped where it is not installed).

Run it in an environment that has napari-skimage; the numbers are checked against
scikit-image called directly on the same array, with the arguments the plugin's own
function passes (read from napari_skimage/skimage_filter_widget.py and
skimage_threshold_widget.py).
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("napari_skimage")
filters = pytest.importorskip("skimage.filters")

from imswitch.improcess.model import napari_functions as nf  # noqa: E402
from imswitch.improcess.model import provenance as prov  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.labels_result import LabelsResult  # noqa: E402
from imswitch.improcess.processors.base import normalize_processor_output  # noqa: E402
from imswitch.improcess.processors.napari_function import NapariFunctionProcessor  # noqa: E402
from imswitch.improcess.processors.napari_function import processor as module  # noqa: E402

GAUSSIAN = "napari-skimage.make_gaussian_widget"
THRESHOLD = "napari-skimage.make_threshold_widget"


@pytest.fixture(autouse=True)
def _fresh():
    module.clear_function_cache()
    yield
    module.clear_function_cache()


def _image():
    data = np.random.default_rng(7).random((40, 50)).astype(np.float32)
    data[10:25, 15:35] += 1.5
    return ArrayProcessingResult("cells", data, ["Y", "X"], axis_scales=[0.2, 0.2], scale_unit="um")


def _run(source, params):
    processor = NapariFunctionProcessor()
    params = dict(processor.default_params(), **params)
    (out,) = normalize_processor_output(processor.apply(source, params), source, processor, params, ())
    return out


def test_the_plugins_gaussian_widget_is_a_function_with_its_choices():
    fn = nf.find_function(GAUSSIAN)
    assert fn.available and fn.distribution == "napari-skimage"
    by_key = {p.key: p for p in fn.params}
    assert list(by_key) == ["sigma", "preserve_range", "mode"]
    assert by_key["mode"].options == ("reflect", "constant", "nearest", "mirror", "wrap")


def test_the_interactive_widgets_of_the_plugin_are_refused():
    refused = {f.python_name.rsplit(":", 1)[-1]: f.reason for f in nf.discover_functions()
               if f.plugin == "napari-skimage" and not f.available}
    assert "interactive widget" in refused["ManualThresholdWidget"]
    assert "napari viewer" in refused["maths_crop_widget"] or "interactive widget" in refused["maths_crop_widget"]


def test_gaussian_through_the_step_equals_skimage_on_the_same_array():
    source = _image()
    out = _run(source, {"command": GAUSSIAN, "kwargs": {"sigma": 2.0, "mode": "nearest"}})
    expected = filters.gaussian(source.data, sigma=2.0, preserve_range=False, mode="nearest")
    assert out.data.dtype == expected.dtype
    assert np.array_equal(out.data, expected)
    assert out.coordinate_space_uid == source.coordinate_space_uid and out.scale_unit == "um"
    node = prov.output_node(out)
    assert node["params"]["kwargs"] == {"sigma": 2.0, "preserve_range": False, "mode": "nearest"}
    extra = node["environment"]["extra"]
    assert extra["napari_plugin.distribution"] == "napari-skimage"
    assert extra["napari_plugin.command"] == GAUSSIAN
    assert extra["napari_plugin.dep.scikit-image"] == nf.plugin_dependencies("napari-skimage")["scikit-image"]
    print("gaussian: max |step - skimage| =", float(np.max(np.abs(out.data - expected))),
          "| plugin", extra["napari_plugin.version"], "| scikit-image", extra["napari_plugin.dep.scikit-image"])


def test_automated_threshold_otsu_equals_skimage_threshold_otsu():
    source = _image()
    out = _run(source, {"command": THRESHOLD, "kwargs": {"method": "otsu"}})
    expected = source.data > filters.threshold_otsu(source.data)
    assert isinstance(out, LabelsResult)
    assert np.array_equal(out.data.astype(bool), expected) and int(expected.sum()) > 0
    assert out.coordinate_space_uid == source.coordinate_space_uid
    print("otsu: mask pixels", int(out.data.sum()), "of", out.data.size, "| differing pixels",
          int(np.count_nonzero(out.data.astype(bool) != expected)))


def test_laplace_with_its_float_default_for_an_int_runs_and_equals_skimage():
    # ``ksize: int = 3.0``: magicgui gives the function an int; the step used to pass 3.0 and fail.
    source = _image()
    fn = nf.find_function("napari-skimage.make_laplace_widget")
    assert fn.available and [(p.key, p.type, p.default) for p in fn.params] == [("ksize", "int", 3)] and fn.fixed == ()
    out = _run(source, {"command": "napari-skimage.make_laplace_widget"})
    assert np.array_equal(out.data, filters.laplace(source.data, ksize=3))
    assert prov.output_node(out)["params"]["kwargs"] == {"ksize": 3}


def test_median_mode_with_a_set_of_choices_is_a_field_not_refused():
    fn = nf.find_function("napari-skimage.make_median_widget")
    by_key = {p.key: p for p in fn.params}
    assert fn.available and by_key["mode"].options == ("constant", "mirror", "nearest", "reflect", "wrap")
    assert by_key["mode"].default == "nearest" and fn.fixed == ()


def test_the_classification_of_the_whole_plugin():
    found = [f for f in nf.discover_functions() if f.plugin == "napari-skimage"]
    available = sorted(f.command.split(".")[-1] for f in found if f.available)
    refused = {f.command.split(".")[-1]: f.reason for f in found if not f.available}
    print(f"napari-skimage: {len(found)} widgets, {len(available)} available, {len(refused)} refused")
    for name, reason in sorted(refused.items()):
        print("   refused", name, "-", reason[:100])
    assert len(found) == 28 and len(available) + len(refused) == 28
    assert not any("computed at run time" in r and name == "make_median_widget" for name, r in refused.items())
    assert all(not f.fixed for f in found if f.available)     # nothing of this plugin is silently kept
