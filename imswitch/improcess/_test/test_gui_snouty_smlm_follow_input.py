"""The SNOUTY and SMLM panels show what the selected input says.

A panel shows what the selected file says; what the user edits stays and wins;
the hint says which. The panel and a headless run ask the same function, so
for the same input the panel's value is the value that runs.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess.reconstructors.base import ExplicitParams  # noqa: E402
from imswitch.improcess.reconstructors.follow_input import FollowsInput  # noqa: E402
from imswitch.improcess.reconstructors.smlm.localizer import SmlmLocalizer  # noqa: E402
from imswitch.improcess.reconstructors.smlm.params_widget import SmlmParamsWidget  # noqa: E402
from imswitch.improcess.reconstructors.snouty import SnoutyReconstructor  # noqa: E402
from imswitch.improcess.reconstructors.snouty.metadata import (  # noqa: E402
    DEFAULT_PARAMS,
    snouty_file_values,
)
from imswitch.improcess.reconstructors.snouty.params_widget import SnoutyParamsWidget  # noqa: E402
from imswitch.improcess.reconstructors.snouty_projections.reconstructor import (  # noqa: E402
    SnoutyProjectionsReconstructor,
)


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def panel(qapp):
    return SnoutyParamsWidget()


class _Source:
    """A recording as the panel and a run see it: attributes, a dataset name, no resolved layout."""

    def __init__(self, attrs):
        self.name = "rec"
        self.attrs = dict(attrs)
        self.acquisition_layout = None


def _data(attrs):
    return _Source(attrs)


def load(panel, attrs):
    data = _data(attrs)
    panel.load_from_attrs(dict(data.attrs), data)
    return data


FILE_A = {"Detector:Cam:Camera pixel size": 0.12, "MS-RESOLFT_Scan:cycleStepSizeUm": 0.3,
          "MS-RESOLFT_Scan:cycleSteps": 5, "MS-RESOLFT_Scan:roSteps": 4}
FILE_B = {"Detector:Cam:Camera pixel size": 0.065, "MS-RESOLFT_Scan:cycleSteps": 2}


def field(panel, name):
    return panel.p.param("Geometry" if name in ("Camera pixel size", "Scan step") else "Acquisition").param(name)


# -- the shared rule -------------------------------------------------------------------------

def test_the_shared_helper_follows_until_edited_and_resets():
    follow = FollowsInput(100.0, label="Pixel size", unit="nm")
    assert follow.follow(65.0, "k") == 65.0 and follow.state() == "file"
    assert follow.follow(None) == 100.0 and follow.state() == "default"
    follow.mark_edited()
    assert follow.follow(80.0, "k") is None and "set by you; the file says 80 nm (k)" in follow.hint(150.0)
    assert follow.reset() == 80.0 and not follow.edited


# -- SNOUTY panel ----------------------------------------------------------------------------

def test_selecting_a_file_shows_its_values_and_says_where_they_come_from(panel):
    load(panel, FILE_A)
    values = panel.get_values()
    assert (values["c_px"], values["dy"], values["cycles"], values["planes_in_cycle"]) == (120.0, 300.0, 5, 4)
    assert "from the file (Detector:Cam:Camera pixel size)" in panel.hint_text("c_px")
    assert "(from file)" in field(panel, "Camera pixel size").title()
    assert "from the file" in field(panel, "Camera pixel size").opts["tip"]


def test_an_unedited_value_follows_each_file_and_a_value_the_file_lacks_goes_back_to_the_default(panel):
    load(panel, FILE_A)
    load(panel, FILE_B)
    values = panel.get_values()
    assert values["c_px"] == pytest.approx(65.0) and values["cycles"] == 2
    # FILE_B has no scan step or planes: not file A's 300 / 4, the plugin default, and it says so
    assert values["dy"] == DEFAULT_PARAMS["dy"] and values["planes_in_cycle"] == DEFAULT_PARAMS["planes_in_cycle"]
    assert "default (assumed" in panel.hint_text("dy") and "(default)" in field(panel, "Scan step").title()


def test_an_edited_value_stays_across_selections_and_is_what_runs(panel):
    load(panel, FILE_A)
    field(panel, "Camera pixel size").setValue(150.0)               # the user types
    load(panel, FILE_B)
    assert panel.get_values()["c_px"] == 150.0 and panel.value_is_edited("c_px")
    assert "set by you; the file says 65 nm (Detector:Cam:Camera pixel size)" in panel.hint_text("c_px")
    assert "(set by you)" in field(panel, "Camera pixel size").title()
    assert panel.get_values()["cycles"] == 2                         # the others still follow


def test_use_the_files_values_hands_everything_back(panel):
    load(panel, FILE_A)
    field(panel, "Camera pixel size").setValue(150.0)
    field(panel, "Cycles").setValue(9)
    load(panel, FILE_B)
    panel.p.param("Use the file's values").activate()
    values = panel.get_values()
    assert values["c_px"] == pytest.approx(65.0) and values["cycles"] == 2
    assert not panel.value_is_edited("c_px") and not panel.value_is_edited("cycles")


def test_a_value_that_is_not_file_determined_is_never_touched(panel):
    field(panel, "Camera offset").setValue(42.0)
    load(panel, FILE_A)
    load(panel, {})
    assert panel.get_values()["camera_offset"] == 42.0


TWO_CAMS = {"Detector:Cam A:Camera pixel size": 0.1, "Detector:Cam B:Camera pixel size": 0.2}


def test_with_two_detectors_the_recorded_one_is_used_by_panel_and_run(panel):
    for name, expected in (("Cam A", 100.0), ("Cam B", 200.0)):
        data = load(panel, {**TWO_CAMS, "detector_name": name})
        assert panel.get_values()["c_px"] == pytest.approx(expected)
        assert snouty_file_values(data.attrs, data)["c_px"][0] == pytest.approx(expected)
    load(panel, TWO_CAMS)                                            # cannot tell which: none, never the first
    assert panel.get_values()["c_px"] == DEFAULT_PARAMS["c_px"]


CASES = {
    "camera pixel size": FILE_A,
    "pixel size array": {"Detector:Cam:Pixel size": [1.0, 0.1, 0.0975]},
    "partial": FILE_B,
    "none recorded": {},
    "two detectors, one named": {**TWO_CAMS, "detector_name": "Cam B"},
    "two detectors, none named": TWO_CAMS,
}


@pytest.mark.parametrize("plugin", [SnoutyReconstructor, SnoutyProjectionsReconstructor])
@pytest.mark.parametrize("name", list(CASES))
def test_the_panel_shows_what_a_headless_run_uses(panel, plugin, name):
    reconstructor = plugin()
    defaults = plugin.default_params()
    data = load(panel, CASES[name])
    used = reconstructor.prepare_params(data, ExplicitParams(defaults, set()))
    shown = panel.get_values()
    for key in ("c_px", "dy", "cycles", "planes_in_cycle"):
        assert shown[key] == pytest.approx(used[key]), key


@pytest.mark.parametrize("plugin", [SnoutyReconstructor, SnoutyProjectionsReconstructor])
def test_a_written_value_wins_in_the_panel_and_in_a_headless_run(panel, plugin):
    data = load(panel, FILE_A)
    field(panel, "Camera pixel size").setValue(DEFAULT_PARAMS["c_px"])      # typed, equal to the default
    params = {**plugin.default_params(), "c_px": DEFAULT_PARAMS["c_px"]}
    used = plugin().prepare_params(data, ExplicitParams(params, {"c_px"}))
    assert used["c_px"] == panel.get_values()["c_px"] == DEFAULT_PARAMS["c_px"]
    assert used["dy"] == 300.0                                              # what was not written still follows the file


# -- SMLM panel ------------------------------------------------------------------------------

class _Recording:
    def __init__(self, scales_um=None):
        self.name = "rec"
        self.axis_labels = ["T", "Y", "X"]
        self.axis_scales = [1.0, *(scales_um or (1.0, 1.0))]
        self.scale_unit = "um" if scales_um else "px"
        self.attrs = {}


@pytest.fixture
def smlm(qapp):
    return SmlmParamsWidget()


def choose(panel, option):
    panel.p.param("Calibration").param("Pixel size").setValue(option)


@pytest.mark.parametrize("scales, option, typed", [
    ((0.065, 0.065), "From the recording", None),
    (None, "From the recording", None),
    ((0.065, 0.065), "Enter below", 100.0),
    (None, "Enter below", 100.0),
    ((0.065, 0.065), "Enter below", 65.0),
])
def test_the_smlm_panel_says_what_a_run_uses(smlm, scales, option, typed):
    data = _Recording(scales)
    smlm.load_from_attrs({}, data)
    choose(smlm, option)
    if typed is not None:
        smlm.p.param("Calibration").param("Pixel size (nm)").setValue(typed)
    used, how = SmlmLocalizer._pixel_size_nm(data, smlm.get_values())
    assert smlm.pixel_size_text().startswith(f"{used:g} nm")
    assert {"source": "calibration", "assumed": "assumed", "manual": "set by you"}[how["pixel_size_source"]] in smlm.pixel_size_text()


def test_the_smlm_panel_texts(smlm):
    assert "select a recording" in smlm.pixel_size_text()
    smlm.load_from_attrs({}, _Recording((0.065, 0.065)))
    assert smlm.pixel_size_text() == "65 nm (the recording's calibration)"
    smlm.load_from_attrs({}, _Recording())
    assert "assumed; the recording gives none" in smlm.pixel_size_text() and smlm.pixel_size_text().startswith("1 nm")
    smlm.load_from_attrs({}, _Recording((0.065, 0.065)))
    choose(smlm, "Enter below")
    assert smlm.pixel_size_text() == "100 nm (set by you; the recording says 65 nm)"
    smlm.load_from_attrs({}, _Recording((0.065, 0.1)))
    assert "set by you" in smlm.pixel_size_text() and "100 nm" in smlm.pixel_size_text()
    choose(smlm, "From the recording")
    assert smlm.pixel_size_text().startswith("refused: calibrated 65 nm along Y and 100 nm along X")


def test_the_smlm_choice_still_sends_none_unless_entering_below(smlm):
    assert smlm.get_values()["pixel_size_nm"] is None
    choose(smlm, "Enter below")
    assert smlm.get_values()["pixel_size_nm"] == 100.0


def test_the_smlm_preview_pixel_size_is_the_users_setting_not_the_files(smlm):
    smlm.load_from_attrs({}, _Recording((0.065, 0.065)))
    assert smlm.get_values()["preview_pixel_size_nm"] == 10.0
