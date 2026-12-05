"""The parameter panels show the pixel size the selected input declares.

Selecting a file or a result updates the panel's pixel size from the input's
metadata unless the user typed one; a typed value stays across selections and
is what the run uses (and what an exported workflow writes). An input that
declares none shows the plugin default and says it is assumed.
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess._test.test_explicit_params_win import Probe  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.provenance import graph_of  # noqa: E402
from imswitch.improcess.model.result_source import data_obj_from_result  # noqa: E402
from imswitch.improcess.model.save_protocol import ProvenanceDocument  # noqa: E402
from imswitch.improcess.reconstructors.input_metadata import pixel_size_from_attrs  # noqa: E402
from imswitch.improcess.reconstructors.monalisa.advanced_settings import AdvancedReconstructionDialog  # noqa: E402
from imswitch.improcess.reconstructors.monalisa.params import default_params  # noqa: E402
from imswitch.improcess.reconstructors.monalisa.params_widget import MonalisaParamsWidget  # noqa: E402
from imswitch.improcess.reconstructors.monalisa_lattice.params_widget import MonalisaLatticeParamsWidget  # noqa: E402
from imswitch.improcess.reconstructors.run import run_reconstruction  # noqa: E402
from imswitch.improcess.workflows import Reconstruct, bootstrap_registry  # noqa: E402
from imswitch.improcess.workflows.replay import workflow_from_provenance  # noqa: E402

DEFAULT = default_params()["pixel_size_nm"]


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def panel(qapp):
    return MonalisaParamsWidget()


def shown(panel):
    return panel.get_values()["pixel_size_nm"]


# -- where the value comes from -------------------------------------------------------------

@pytest.mark.parametrize("attrs, expected, source", [
    ({"pixel_size_nm": 200.0}, 200.0, "pixel_size_nm"),                         # a deskewed result
    ({"pixel_size_nm": 200.0, "element_size_um": [1, .1, .1]}, 200.0, "pixel_size_nm"),
    ({"pixel_size_nm": 200.0, "camera_pixel_nm": 65.0}, 200.0, "pixel_size_nm"),
    ({"camera_pixel_nm": 65.0}, 65.0, "camera_pixel_nm"),
    ({"ome:PhysicalSizeX": 0.108}, 108.0, "ome:PhysicalSizeX"),
    ({"Detector:Cam:Pixel size": np.array([1.0, 0.1, 0.0975])}, 97.5, "Detector:Cam:Pixel size"),
    ({"element_size_um": np.array([1.0, 0.1, 0.12])}, None, ""),        # the scan step on a scan-driven recording
    ({"pixel_size_nm": 0.0, "element_size_um": 0.0}, None, ""),
    ({}, None, ""),
])
def test_the_lookup_reads_the_declared_pixel_size_and_converts_only_um_to_nm(attrs, expected, source):
    value, where = pixel_size_from_attrs(attrs)
    assert (value is None and expected is None) or value == pytest.approx(expected)
    assert where == source


TWO = {"Detector:Cam A:Pixel size": [1.0, 0.1, 0.1], "Detector:Cam B:Pixel size": [1.0, 0.2, 0.2],
       "Detector:Cam A:Param:Pixel size": [1.0, 9.0, 9.0]}


def test_with_several_detectors_the_recorded_one_is_used_never_the_first_found():
    assert pixel_size_from_attrs(TWO, detector="Cam B")[0] == pytest.approx(200.0)
    assert pixel_size_from_attrs(TWO, detector="Cam A")[0] == pytest.approx(100.0)
    assert pixel_size_from_attrs(dict(reversed(list(TWO.items()))), detector="Cam A")[0] == pytest.approx(100.0)
    assert pixel_size_from_attrs(TWO) == (None, "")                            # cannot tell which
    assert pixel_size_from_attrs(TWO, detector="Cam C") == (None, "")
    assert pixel_size_from_attrs({"Detector:Only:Pixel size": [1, .1, .1]}, detector="elsewhere")[0] == pytest.approx(100.0)


def test_the_detector_comes_from_the_dataset_being_reconstructed(panel):
    from imswitch.improcess.reconstructors.input_metadata import pixel_size_for_input

    for name, expected in (("Cam A", 100.0), ("Cam B", 200.0)):
        data = _data({**TWO, "detector_name": name})
        assert pixel_size_for_input(data)[0] == pytest.approx(expected)
        panel.load_from_attrs(dict(data.attrs), data)
        assert shown(panel) == pytest.approx(expected)


def test_result_only_stops_at_what_an_earlier_step_wrote():
    assert pixel_size_from_attrs({"element_size_um": [1, .1, .1]}, result_only=True) == (None, "")
    assert pixel_size_from_attrs({"pixel_size_nm": 200.0}, result_only=True) == (200.0, "pixel_size_nm")


def _data(attrs):
    result = ArrayProcessingResult("rec", np.zeros((4, 8, 8), np.float32), ["Z", "Y", "X"])
    result.attrs = dict(attrs)
    return data_obj_from_result(result)


# -- the MoNaLISA panel ---------------------------------------------------------------------

def test_selecting_a_result_with_a_pixel_size_updates_the_shown_value(panel):
    assert shown(panel) == DEFAULT
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    assert shown(panel) == 200.0
    assert panel.legacyPixelSizeSpin.value() == 200.0
    assert "200 nm" in panel.pixelHint.text() and "from the file" in panel.pixelHint.text()


def test_a_recording_s_own_pixel_size_is_shown_too(panel):
    panel.load_from_attrs({"Detector:Cam:Pixel size": [1.0, 0.1, 0.1], "detector_name": "Cam"})
    assert shown(panel) == pytest.approx(100.0)
    assert "Detector:Cam:Pixel size" in panel.pixelHint.text()


def test_element_size_um_is_not_a_source(panel):
    panel.load_from_attrs({"element_size_um": [1.0, 0.1, 0.1]})
    assert shown(panel) == DEFAULT and "assumed" in panel.pixelHint.text()


def test_an_input_without_a_pixel_size_shows_the_default_and_says_so(panel):
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    panel.load_from_attrs({})                       # the next file gives none: not the last file's value
    assert shown(panel) == DEFAULT
    assert "default" in panel.pixelHint.text() and "assumed" in panel.pixelHint.text()


def test_an_unedited_value_follows_every_selection(panel):
    for pixel in (200.0, 65.0, 130.0):
        panel.load_from_attrs({"pixel_size_nm": pixel})
        assert shown(panel) == pixel and not panel.pixel_size_is_edited()


def test_an_edited_value_stays_when_another_input_is_selected(panel):
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    panel.legacyPixelSizeSpin.setValue(90.0)            # the user types
    assert panel.pixel_size_is_edited() and shown(panel) == 90.0
    panel.load_from_attrs({"pixel_size_nm": 150.0})
    assert shown(panel) == 90.0
    text = panel.pixelHint.text()
    assert "set by you" in text and "150 nm" in text    # says what the file would have given
    panel.load_from_attrs({})
    assert shown(panel) == 90.0 and "the file gives none" in panel.pixelHint.text()


def test_reset_hands_the_value_back_to_the_file(panel):
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    panel.legacyPixelSizeSpin.setValue(90.0)
    panel.reset_pixel_size_to_file()
    assert shown(panel) == 200.0 and not panel.pixel_size_is_edited()
    panel.load_from_attrs({"pixel_size_nm": 150.0})
    assert shown(panel) == 150.0


def test_the_advanced_dialog_shows_the_hint_and_resets(qapp, panel):
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    dialog = AdvancedReconstructionDialog(
        {**panel._advanced_values, "pixel_size_nm": 90.0}, panel,
        pixel_hint="from the file", pixel_reset_nm=200.0,
    )
    assert dialog.pixelHintLabel.text() == "from the file"
    dialog.pixelResetButton.click()
    assert dialog.pixelNm.value() == 200.0 and dialog.pixel_reset_requested
    assert dialog.values()["pixel_size_nm"] == 200.0


def test_the_advanced_dialog_edit_counts_as_written(qapp, panel, monkeypatch):
    from imswitch.improcess.reconstructors.monalisa import params_widget as module

    class Edited(AdvancedReconstructionDialog):
        def exec_(self):
            self.pixelNm.setValue(90.0)
            return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(module, "AdvancedReconstructionDialog", Edited)
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    panel._open_advanced_reconstruction()
    assert shown(panel) == 90.0 and panel.pixel_size_is_edited()
    panel.load_from_attrs({"pixel_size_nm": 150.0})
    assert shown(panel) == 90.0


def test_a_dialog_that_changes_nothing_leaves_the_value_following_the_file(qapp, panel, monkeypatch):
    from imswitch.improcess.reconstructors.monalisa import params_widget as module

    class Untouched(AdvancedReconstructionDialog):
        def exec_(self):
            return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(module, "AdvancedReconstructionDialog", Untouched)
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    panel._open_advanced_reconstruction()
    assert not panel.pixel_size_is_edited()
    panel.load_from_attrs({"pixel_size_nm": 150.0})
    assert shown(panel) == 150.0


# -- the panel and a headless run agree --------------------------------------------------------------

CASES = {
    "pixel_size_nm": {"pixel_size_nm": 200.0},
    "monalisa:camera_pixel_nm": {"monalisa:camera_pixel_nm": 65.0},
    "camera_pixel_nm": {"camera_pixel_nm": 66.0},
    "ome:PhysicalSizeX": {"ome:PhysicalSizeX": 0.108},
    "detector": {"Detector:Cam B:Pixel size": [1.0, 0.2, 0.2], "Detector:Cam A:Pixel size": [1.0, 0.1, 0.1],
                 "detector_name": "Cam B"},
    "element_size_um (not a source)": {"element_size_um": [1.0, 0.1, 0.1]},
    "none recorded": {},
    "ambiguous detectors": {k: v for k, v in TWO.items() if "Param" not in k},
}


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("plugin_id", ["monalisa"])
def test_the_panel_shows_what_a_headless_run_uses(panel, name, plugin_id):
    from imswitch.improcess.reconstructors.base import ExplicitParams
    from imswitch.improcess.reconstructors.monalisa.reconstructor import MonalisaReconstructor

    plugin = MonalisaReconstructor()
    defaults = type(plugin).default_params()
    data = _data(CASES[name])
    panel.load_from_attrs(dict(data.attrs), data)
    used = plugin.prepare_params(data, ExplicitParams(defaults, set()))["pixel_size_nm"]
    assert shown(panel) == used
    if name in ("none recorded", "element_size_um (not a source)", "ambiguous detectors"):
        assert used == DEFAULT


@pytest.mark.parametrize("written", [65.0, DEFAULT])
def test_a_written_value_wins_in_the_panel_and_in_a_headless_run(panel, written):
    from imswitch.improcess.reconstructors.base import ExplicitParams
    from imswitch.improcess.reconstructors.monalisa.reconstructor import MonalisaReconstructor

    plugin = MonalisaReconstructor()
    data = _data({"pixel_size_nm": 200.0})
    panel.load_from_attrs(dict(data.attrs), data)
    panel.legacyPixelSizeSpin.setValue(written)
    params = {**type(plugin).default_params(), "pixel_size_nm": written}
    assert plugin.prepare_params(data, ExplicitParams(params, {"pixel_size_nm"}))["pixel_size_nm"] == written
    assert shown(panel) == written


def test_the_default_is_logged_once_when_the_input_declares_nothing(caplog):
    import logging

    from imswitch.improcess.reconstructors.base import ExplicitParams
    from imswitch.improcess.reconstructors.monalisa.reconstructor import MonalisaReconstructor

    plugin = MonalisaReconstructor()
    seen = []
    plugin._logger = type("L", (), {"info": lambda self, m: seen.append(m), "__getattr__": lambda self, n: print})()
    data = _data({})
    for _ in range(3):
        plugin.prepare_params(data, ExplicitParams(type(plugin).default_params(), set()))
    assert len(seen) == 1 and "assumed" in seen[0]


# -- the value that ran, and the exported workflow -----------------------------------------------------

def _exported_pixel(params, registry, folder):
    from imswitch.improcess._test.test_explicit_params_win import _recording
    from imswitch.improcess.workflows import Source, Workflow, run

    raw = _recording(folder / "raw.h5", frames=1, axes="TYX")
    load = Workflow("load", [Source("raw", path=str(raw)), Reconstruct("view", "view-only", inputs=["raw"])])
    with run(load, registry=registry, out_dir=folder) as report:
        loaded = report.result("view")
        made = run_reconstruction(registry.get_reconstructor("probe"), loaded, params)
        replay = workflow_from_provenance(ProvenanceDocument(graph=graph_of(made.result)), registry=registry)
    step = next(s for s in replay.workflow.steps if isinstance(s, Reconstruct) and s.reconstructor == "probe")
    return made.params["pixel_size_nm"], step.params["pixel_size_nm"]


def test_the_exported_workflow_writes_the_value_that_ran(panel, tmp_path):
    registry = bootstrap_registry(user_plugins=False)
    registry.register_reconstructor(Probe())
    panel.load_from_attrs({"pixel_size_nm": 200.0})            # what the recording file declares
    ran, written = _exported_pixel({"pixel_size_nm": shown(panel), "gain": 1.0}, registry, tmp_path)
    assert ran == written == 200.0                       # followed the file
    panel.legacyPixelSizeSpin.setValue(DEFAULT)         # typed, and equal to the plugin default
    ran, written = _exported_pixel({"pixel_size_nm": shown(panel), "gain": 1.0}, registry, tmp_path)
    assert ran == written == DEFAULT                     # explicit: the export writes it, a replay uses it


# -- the lattice panel ----------------------------------------------------------------------------------------

def test_the_lattice_panel_follows_a_result_s_pixel_size_until_edited(qapp):
    panel = MonalisaLatticeParamsWidget()
    pixel = lambda: panel.get_values()["pixel_size_nm"]       # noqa: E731
    assert pixel() == 0.0
    panel.load_from_attrs({"pixel_size_nm": 200.0})
    assert pixel() == 200.0 and not panel.pixel_size_is_edited()
    panel.load_from_attrs({"element_size_um": [1.0, 0.1, 0.1]})   # a nominal recording pixel is not used: 0 = from the lattice
    assert pixel() == 0.0
    panel.p.param("Scan").param("Camera pixel").setValue(70.0)
    assert panel.pixel_size_is_edited()
    panel.load_from_attrs({"pixel_size_nm": 150.0})
    assert pixel() == 70.0
    assert "150 nm" in panel.p.param("Scan").param("Camera pixel").opts["tip"]
    panel.reset_pixel_size_to_file()
    assert pixel() == 150.0
