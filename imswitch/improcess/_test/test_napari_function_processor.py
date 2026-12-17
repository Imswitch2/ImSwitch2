"""``napari-function``: a plugin function as a step with a recorded environment, and a replay.

The plugin is a stand-in module (napari_fn_fake_plugin) behind a fake npe2 manager;
the real napari-skimage is exercised in test_napari_function_real.py.
"""

import os
import sys
from pathlib import Path

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("napari")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from napari_fn_fake_plugin import scaled as _scaled  # noqa: E402,F401 - must import
from test_napari_functions import ENTRIES, fake_manager  # noqa: E402

from imswitch.imcommon.model.tool_environment import array_digest  # noqa: E402
from imswitch.improcess.model import napari_functions as nf  # noqa: E402
from imswitch.improcess.model import provenance as prov  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.labels_result import LabelsResult  # noqa: E402
from imswitch.improcess.model.save_protocol import ProvenanceDocument  # noqa: E402
from imswitch.improcess.processors.base import Processor, normalize_processor_output  # noqa: E402
from imswitch.improcess.processors.napari_function import NapariFunctionProcessor  # noqa: E402
from imswitch.improcess.processors.napari_function import processor as module  # noqa: E402
from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow  # noqa: E402
from imswitch.improcess.workflows import bootstrap_registry, run  # noqa: E402
from imswitch.improcess.workflows.replay import _decode, workflow_from_provenance  # noqa: E402


@pytest.fixture(autouse=True)
def plugin(monkeypatch):
    """The fake plugin is "installed" (version 1.2.3); ``plugin.version(v)`` reinstalls another one."""

    def install(version="1.2.3"):
        manager = fake_manager(*ENTRIES, version=version)
        monkeypatch.setattr(module, "plugin_manager", lambda: manager)
        module.clear_function_cache()

    install()
    yield SimpleInstaller(install)
    module.clear_function_cache()


class SimpleInstaller:
    def __init__(self, install):
        self.version = install


def _image(shape=(6, 8)):
    data = np.random.default_rng(1).random(shape).astype(np.float32)
    return ArrayProcessingResult("img", data, ["Y", "X"], axis_scales=[0.25, 0.25], scale_unit="um")


def _run(source, params, processor=None):
    processor = processor or NapariFunctionProcessor()
    params = dict(processor.default_params(), **params)
    outputs = normalize_processor_output(processor.apply(source, params), source, processor, params, ())
    return outputs


def test_it_is_a_processor_with_the_documented_shape():
    cls = NapariFunctionProcessor
    assert issubclass(cls, Processor) and cls.id == "napari-function" and cls.category == "Scripting"
    assert (cls.min_inputs, cls.max_inputs, cls.preserves_grid) == (1, None, None)
    assert cls.tool_packages == ("napari", "npe2", "magicgui") and cls.citations == ("napari",)
    assert cls.default_params() == {"command": "", "kwargs": {}}
    assert cls.param_keys() == {"command", "kwargs", "fixed"}   # fixed is recorded, never entered


def test_the_node_records_the_exact_parameters_the_plugin_and_the_digests():
    source = _image()
    (out,) = _run(source, {"command": "fake.scaled", "kwargs": {"gain": 3.0, "mode": "times"}})
    node = prov.output_node(out)
    assert node["plugin_id"] == "napari-function" and node["replayable"] is True
    # complete: every exposed parameter with the value used, the defaults included
    # (``note`` is a dict parameter no form shows: kept at the plugin's default, recorded as ``fixed``)
    assert node["params"] == {"command": "fake.scaled",
                              "kwargs": {"gain": 3.0, "mode": "times", "repeat": 1, "speed": "fast"},
                              "fixed": {"note": "None"}}
    env = node["environment"]
    assert set(env["packages"]) == {"napari", "npe2", "magicgui"}
    assert env["extra"]["napari_plugin.distribution"] == "fake-dist"
    assert env["extra"]["napari_plugin.version"] == "1.2.3"
    assert env["extra"]["napari_plugin.command"] == "fake.scaled"
    assert env["extra"]["napari_plugin.python_name"].endswith("napari_fn_fake_plugin:scaled")
    assert node["digests"]["inputs"] == [array_digest(source.data)]
    assert node["digests"]["outputs"] == {"out": array_digest(out.data)}
    assert np.allclose(out.data, source.data * 3.0)


def test_a_replay_refuses_when_a_default_the_step_kept_has_changed(monkeypatch):
    import dataclasses

    (out,) = _run(_image(), {"command": "fake.scaled"})
    recorded = prov.output_node(out)["params"]
    assert recorded["fixed"] == {"note": "None"}
    assert len(_run(_image(), recorded)) == 1                       # same default: replays
    fn = module.function_for("fake.scaled")
    monkeypatch.setattr(module, "function_for", lambda command: dataclasses.replace(fn, fixed=(("note", "{'a': 1}"),)))
    with pytest.raises(ValueError, match=r"'note' was kept at None, the installed plugin's default is now \{'a': 1\}"):
        _run(_image(), recorded)
    without = {key: value for key, value in recorded.items() if key != "fixed"}
    assert len(_run(_image(), without)) == 1                        # an old recording is not compared


def test_a_function_with_nothing_kept_at_a_default_records_no_fixed():
    (out,) = _run(_image(), {"command": "fake.binarize"})
    assert "fixed" not in prov.output_node(out)["params"]


def test_a_run_with_no_kwargs_records_the_defaults_it_used():
    (out,) = _run(_image(), {"command": "fake.binarize"})
    assert prov.output_node(out)["params"]["kwargs"] == {"threshold": 0.5, "invert": False}


def test_an_output_on_the_inputs_grid_shares_it_and_a_translated_one_does_not():
    source = _image()
    (same,) = _run(source, {"command": "fake.binarize"})
    assert isinstance(same, LabelsResult) and same.coordinate_space_uid == source.coordinate_space_uid
    assert same.metadata["napari_function"]["grid"]["preserved"] is True
    (moved,) = _run(source, {"command": "fake.shifted"})
    assert moved.coordinate_space_uid != source.coordinate_space_uid
    info = moved.metadata["napari_function"]["grid"]
    assert info["preserved"] is False and "translated" in info["reason"]


def test_several_outputs_are_ports_out0_and_out1():
    first, second = _run(_image(), {"command": "fake.two_outputs"})
    node = prov.output_node(first)
    assert node["outputs"] == ["out0", "out1"]
    assert isinstance(second, LabelsResult)
    spec = NapariFunctionProcessor().output_spec({})
    assert spec.matches("out") and spec.matches("out1") and not spec.matches("labels")


def test_a_replay_names_what_changed_in_the_plugin(plugin):
    (out,) = _run(_image(), {"command": "fake.binarize"})
    node = prov.output_node(out)
    assert prov.environment_drift_of(node, NapariFunctionProcessor()) == []
    plugin.version("1.3.0")
    warnings: list = []
    decoded = _decode(node, NapariFunctionProcessor(), warnings, "step 1")
    assert decoded["command"] == "fake.binarize"
    assert warnings == ["step 1: the software it uses changed: napari_plugin.version: '1.2.3' then, '1.3.0' now"]


def test_a_missing_plugin_is_refused_with_what_to_install():
    ok, why = NapariFunctionProcessor().check_run({"command": "other-plugin.thing"}, [_image()])
    assert not ok and "install the plugin 'other-plugin'" in why
    with pytest.raises(ValueError, match="other-plugin"):
        _run(_image(), {"command": "other-plugin.thing"})


@pytest.mark.parametrize("command, words", [
    ("fake.panel", "cannot run as a step: an interactive widget"),
    ("fake.broken", "cannot be imported"),
    ("fake.needs_viewer", "napari viewer"),
    ("", "choose the plugin function"),
])
def test_a_function_that_cannot_run_is_refused_with_its_reason(command, words):
    ok, why = NapariFunctionProcessor().check_run({"command": command}, [_image()])
    assert not ok and words in why


def test_inputs_are_checked_against_the_functions_layer_parameters():
    processor = NapariFunctionProcessor()
    labels = LabelsResult("l", np.ones((4, 4), np.uint8), ["Y", "X"])
    ok, why = processor.check_run({"command": "fake.binarize"}, [labels])
    assert not ok and "wants a image result" in why
    ok, why = processor.check_run({"command": "fake.binarize"}, [_image(), _image()])
    assert not ok and "1 input(s)" in why
    assert processor.check_run({"command": "fake.binarize"}, [_image()]) == (True, "")


def test_a_bad_value_is_refused_before_the_function_runs():
    with pytest.raises(ValueError, match="above the maximum"):
        _run(_image(), {"command": "fake.scaled", "kwargs": {"gain": 99.0}})


# -- the panel ----------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def qapp():
    from qtpy import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _items(widget):
    model = widget._combo.model()
    return [model.item(row) for row in range(model.rowCount())]


def _panel(processor=None):
    processor = processor or NapariFunctionProcessor()
    widget = processor.make_param_widget(None)
    assert widget.wait_until_idle(30), "the panel never finished listing the plugins"
    return processor, widget


def test_the_panel_lists_functions_by_plugin_and_starts_empty(qapp):
    processor, widget = _panel()
    assert widget.get_values() == {"command": "", "kwargs": {}}
    texts = [item.text().strip() for item in _items(widget)]
    assert texts[1] == "fake-plugin" and "binarize" in texts and "scaled" in texts
    assert processor.check_inputs([_image()])[0] is False       # nothing chosen yet


def test_choosing_a_function_shows_its_form_and_round_trips_its_values(qapp):
    processor, widget = _panel()
    widget.set_values({"command": "fake.scaled", "kwargs": {"gain": 4.5, "mode": "times"}})
    assert widget.wait_until_idle(30)
    values = widget.get_values()
    assert values == {"command": "fake.scaled",
                      "kwargs": {"gain": 4.5, "mode": "times", "repeat": 1, "speed": "fast"}}
    assert set(widget._form.keys()) == {"gain", "mode", "repeat", "speed"}
    assert processor.check_inputs([_image()]) == (True, "")
    widget._form.set_value("gain", 1.5)
    assert widget.get_values()["kwargs"]["gain"] == 1.5
    # and what the panel hands over runs
    (out,) = _run(_image(), widget.get_values())
    assert prov.output_node(out)["params"]["kwargs"]["gain"] == 1.5


def test_values_set_before_the_plugins_are_listed_are_kept_and_applied(qapp):
    widget = NapariFunctionProcessor().make_param_widget(None)
    widget.set_values({"command": "fake.scaled", "kwargs": {"gain": 4.5}})     # the worker has not delivered yet
    assert widget.get_values() == {"command": "fake.scaled", "kwargs": {"gain": 4.5}}
    assert widget.wait_until_idle(30)
    assert widget.get_values()["kwargs"]["gain"] == 4.5 and widget._combo.currentData() == "fake.scaled"


def test_refused_functions_are_greyed_out_with_their_reason_after_a_check(qapp):
    from qtpy import QtCore

    _, widget = _panel()
    widget._check_all()
    assert widget.wait_until_idle(60)
    by_command = {item.data(QtCore.Qt.UserRole): item for item in _items(widget) if item.data(QtCore.Qt.UserRole)}
    assert not (by_command["fake.panel"].flags() & QtCore.Qt.ItemIsEnabled)
    assert "interactive widget" in by_command["fake.panel"].toolTip()
    assert "cannot be imported" in by_command["fake.broken"].toolTip()
    assert by_command["fake.binarize"].flags() & QtCore.Qt.ItemIsEnabled


def test_a_recorded_command_that_is_not_installed_is_shown_and_kept(qapp):
    processor, widget = _panel()
    widget.set_values({"command": "gone.thing", "kwargs": {"a": 1}})
    assert widget.wait_until_idle(30)
    assert widget.get_values() == {"command": "gone.thing", "kwargs": {"a": 1}}
    ok, why = processor.check_inputs([_image()])
    assert not ok and "install the plugin 'gone'" in why


# -- nothing is imported on the GUI thread, nothing hangs it ------------------------------------

def test_the_panel_imports_no_plugin_on_the_gui_thread(qapp, monkeypatch):
    import threading

    gui = threading.get_ident()
    seen = []
    real = nf.resolve_python_name
    monkeypatch.setattr(nf, "resolve_python_name", lambda name: (seen.append(threading.get_ident()), real(name))[1])
    processor, widget = _panel()
    assert seen == []                                  # listing reads manifests only
    widget.set_values({"command": "fake.scaled", "kwargs": {}})
    ok, why = processor.check_inputs([_image()])       # the gate on the GUI thread: no import either
    assert gui not in seen and (ok or "loading" in why)
    assert widget.wait_until_idle(30)
    assert seen and gui not in seen                    # the import ran, on a worker
    assert processor.check_inputs([_image()]) == (True, "")


def test_a_plugin_that_hangs_on_import_is_a_refused_entry_and_the_panel_stays_usable(qapp, monkeypatch):
    import threading

    release = threading.Event()
    real = nf.resolve_python_name

    def slow(name):
        if name.endswith(":binarize"):
            release.wait(30)
        return real(name)

    monkeypatch.setattr(nf, "resolve_python_name", slow)
    monkeypatch.setattr(nf, "IMPORT_TIMEOUT", 0.3)
    processor, widget = _panel()
    try:
        widget.set_values({"command": "fake.binarize", "kwargs": {}})
        import time

        started = time.monotonic()
        assert widget.wait_until_idle(10)
        assert time.monotonic() - started < 5
        assert "took longer than 0.3 s" in widget._status.text()
        ok, why = processor.check_inputs([_image()])
        assert not ok and "took longer" in why
        # the other functions still load
        widget.set_values({"command": "fake.scaled", "kwargs": {}})
        assert widget.wait_until_idle(10) and processor.check_inputs([_image()]) == (True, "")
    finally:
        release.set()


def test_a_plugin_that_exits_on_import_is_a_refused_entry(monkeypatch):
    def exits(name):
        raise SystemExit(3)

    monkeypatch.setattr(nf, "resolve_python_name", exits)
    fn = nf.find_function("fake.binarize", fake_manager(*ENTRIES), timeout=5)
    assert not fn.available and "SystemExit" in fn.reason
    fn = nf.find_function("fake.binarize", fake_manager(*ENTRIES))
    assert not fn.available and "SystemExit" in fn.reason


def test_run_bounded_returns_at_the_timeout_and_reports_errors():
    import threading
    import time

    gate = threading.Event()
    started = time.monotonic()
    assert nf.run_bounded(gate.wait, 0.2) == (False, None, None)
    assert time.monotonic() - started < 2
    gate.set()
    finished, value, error = nf.run_bounded(lambda: 1 / 0, 5)
    assert finished and value is None and isinstance(error, ZeroDivisionError)


def test_tool_environment_reads_manifest_data_and_imports_no_plugin(monkeypatch):
    calls = []
    monkeypatch.setattr(nf, "resolve_python_name", lambda name: calls.append(name))
    module.clear_function_cache()
    env = NapariFunctionProcessor().tool_environment({"command": "fake.binarize"})
    assert calls == [] and env["napari_plugin.version"] == "1.2.3" and env["napari_plugin.distribution"] == "fake-dist"
    assert NapariFunctionProcessor().tool_environment({"command": "nope.x"}) == {
        "napari_plugin.command": "nope.x", "napari_plugin.state": "not installed"}


def test_the_installed_plugins_are_read_once_per_process_until_refreshed(monkeypatch):
    from imswitch.improcess.model import napari_endpoints as ne

    reads = []

    class Manager:
        def discover(self, include_npe1=False):
            reads.append(include_npe1)

        def index_npe1_adapters(self):
            reads.append("index")

        def iter_manifests(self):
            return iter(())

    import npe2

    monkeypatch.setattr(npe2.PluginManager, "instance", staticmethod(lambda: Manager()))
    ne.clear_installed_cache()
    try:
        for _ in range(5):
            nf.candidate_widgets()
        assert reads == [True, "index"]                      # one reading for five lookups
        nf.candidate_widgets(include_npe1=False)             # served by the full reading
        assert reads == [True, "index"]
        nf.candidate_widgets(refresh=True)
        assert reads == [True, "index", True, "index"]
    finally:
        ne.clear_installed_cache()


# -- replay -------------------------------------------------------------------------------------

def _recording(path):
    data = np.random.default_rng(3).random((4, 6, 8)).astype(np.float32)
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=data)
        dataset.attrs["element_size_um"] = [1.0, 0.25, 0.25]
        dataset.attrs["axes"] = "CYX"
    return path


def test_a_saved_result_replays_to_the_same_pixels(tmp_path):
    registry = bootstrap_registry(user_plugins=False)
    workflow = Workflow("napari-fn", [
        Source("raw", path=str(_recording(tmp_path / "scan.h5"))),
        Reconstruct("rec", "view-only", inputs=["raw"]),
        Process("fn", "napari-function", {"command": "fake.scaled", "kwargs": {"gain": 2.5, "mode": "times"}},
                inputs=["rec"]),
        Save("out", input="fn", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "first") as report:
        result = report.result("fn")
        original = np.array(result.data)
        graph = prov.graph_of(result)
    node = graph["nodes"][graph["output"]["node"]]
    assert node["params"]["kwargs"]["gain"] == 2.5 and node["replayable"] is True
    replay = workflow_from_provenance(ProvenanceDocument(graph=graph), registry=registry)
    assert replay.warnings == []
    steps = [s for s in replay.workflow.steps if isinstance(s, Process) and s.processor == "napari-function"]
    assert len(steps) == 1 and steps[0].params["command"] == "fake.scaled"
    with run(replay.workflow, registry=registry, out_dir=tmp_path / "second") as again:
        key = [k for k in again.results if k.startswith(steps[0].id)][-1]
        replayed = again.result(key)
        assert np.array_equal(replayed.data, original)
        assert prov.output_node(replayed)["digests"]["outputs"] == node["digests"]["outputs"]
