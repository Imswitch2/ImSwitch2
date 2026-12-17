"""An import from the user's Fiji, reproduced as a fiji-macro step and checked pixel for pixel."""

import numpy as np
import pytest
from scipy.ndimage import median_filter

from imswitch.improcess.fiji import steps
from imswitch.improcess.fiji.protocol import HostLaunchConfig
from imswitch.improcess.fiji.reproduce import macro_from_history
from imswitch.improcess.fiji.session import FijiSession
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.provenance import graph_of, output_node, record_import

FAKE = "imswitch.improcess._test.fiji_fake_host"


def _step(command, options, input_id, output_id=None, in_place=True, completeness="recorded"):
    return {"command": command, "options": options, "input_id": input_id,
            "output_id": input_id if in_place else output_id, "in_place": in_place, "completeness": completeness}


def _history(steps_, image_id=1, **overrides):
    history = {"origin": "sent", "origin_id": 1, "image_id": image_id, "completeness": "recorded",
               "unrecorded": "none observed", "unrecorded_notes": [], "steps": steps_}
    history.update(overrides)
    return history


def test_a_complete_linear_chain_becomes_a_macro():
    macro, why = macro_from_history(_history([
        _step("Median...", "radius=1", 1),
        _step("Duplicate...", "title=copy", 1, output_id=2, in_place=False),
        _step("Add...", "value=3", 2),
    ], image_id=2))
    assert why == "" and macro.splitlines()[1:] == [
        'run("Median...", "radius=1");', 'run("Duplicate...", "title=copy");', 'run("Add...", "value=3");']


@pytest.mark.parametrize("history, reason", [
    (_history([_step("Median...", "radius=1", 1)], completeness="partial"), "not every command was recorded"),
    (_history([_step("Median...", "radius=1", 1)], origin="unknown"), "did not start as one ImSwitch sent"),
    (_history([_step("Median...", "radius=1", 1)], unrecorded="detected", unrecorded_notes=["a paint stroke"]),
     "a paint stroke"),
    (_history([_step("Median...", None, 1)]), "options were not recorded"),
    (_history([_step("Median...", "radius=1", 5)]), "the history branches"),
    (_history([_step("Duplicate...", "", 1, output_id=2, in_place=False)], image_id=3), "not on the imported image"),
    (_history([]), "nothing was done"),
])
def test_what_is_not_a_complete_linear_chain_is_refused_with_the_reason(history, reason):
    macro, why = macro_from_history(history)
    assert macro is None and reason in why


@pytest.fixture
def headless(tmp_path):
    previous = steps.headless_fiji()
    config = HostLaunchConfig(fiji_dir=tmp_path, java_home=tmp_path, max_heap_mb=64, classpath_jars=())
    provider = steps.HeadlessFiji(
        factory=lambda: FijiSession(config, host_module=FAKE, temp_root=tmp_path, headless=True,
                                    extra_env={"IMSWITCH_FIJI_FAKE": ""}, startup_timeout_s=60.0),
        problem=lambda: "")
    steps.use_headless_fiji(provider)
    yield provider
    steps.use_headless_fiji(previous)
    provider.stop()


def _imported(source, data, history):
    imported = record_import(ArrayProcessingResult("from Fiji", data, ["Y", "X"]), plugin_name="Fiji",
                             widget_name=None, layer_name="from Fiji", layer_type="image", grid="fresh",
                             source_result=source, tool="fiji", details={"fiji_history": history})
    imported.adopt_identity_from(source, same_grid=False)
    return imported


@pytest.mark.parametrize("tamper, verdict", [(False, "identical"), (True, "different")])
def test_the_controller_reproduces_an_import_and_says_whether_it_matches(tmp_path, qapp, headless, tamper, verdict,
                                                                          monkeypatch):
    from qtpy import QtWidgets

    from imswitch.improcess._test.test_fiji_controller import Env

    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    env = Env(tmp_path)
    data = np.random.default_rng(3).integers(0, 400, (24, 32)).astype(np.uint16)
    source = ArrayProcessingResult("cells", data, ["Y", "X"], axis_scales=[0.1, 0.1], scale_unit="um")
    expected = (median_filter(data, size=3, mode="nearest").astype(np.int64) + 3).clip(0, 65535).astype(np.uint16)
    if tamper:
        expected = expected.copy()
        expected[0, 0] += 1
    history = _history([_step("Median...", "radius=1", 1), _step("Add...", "value=3", 1)])
    imported = _imported(source, expected, history)
    env.comm.results = [source, imported]
    env.recon.active = imported
    assert env.actions()["Reproduce selected import as a step"].isEnabled()
    macro = env.controller.reproduceCurrent()
    assert 'run("Add...", "value=3");' in macro
    ((step, name),) = env.comm.sigResultProduced.emitted
    assert step.metadata["reproduces"]["verdict"] == verdict
    assert name.endswith("(reproduced)" if verdict == "identical" else "(rerun, differs)")
    assert output_node(step)["op"] == "process" and output_node(step)["replayable"]
    assert output_node(step)["params"]["macro"] == macro
    assert graph_of(step) is not None


def test_an_import_whose_input_is_gone_is_refused(tmp_path, qapp, monkeypatch):
    from qtpy import QtWidgets

    from imswitch.improcess._test.test_fiji_controller import Env

    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    env = Env(tmp_path)
    source = ArrayProcessingResult("cells", np.zeros((4, 4), np.uint16), ["Y", "X"])
    imported = _imported(source, np.zeros((4, 4), np.uint16), _history([_step("Median...", "radius=1", 1)]))
    env.comm.results = [imported]
    assert env.controller.reproduceCurrent(imported) is None
    assert "no longer open" in env.status
