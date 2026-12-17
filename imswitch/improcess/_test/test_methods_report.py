"""report: a saved result's methods text, software, requirements and citations, from its provenance."""

import json

import h5py
import numpy as np
import pytest

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.methods_report import CITATIONS, methods_report
from imswitch.improcess.model.provenance import graph_of, output_node, record_import
from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, bootstrap_registry, run
from imswitch.improcess.workflows.__main__ import main


@pytest.fixture(scope="module")
def registry():
    return bootstrap_registry(user_plugins=False)


def _saved(registry, tmp_path):
    raw = tmp_path / "scan.h5"
    with h5py.File(str(raw), "w") as handle:
        handle.create_dataset("data", data=np.random.default_rng(0).random((4, 16, 16)).astype(np.float32))
    workflow = Workflow("two", [
        Source("raw", path=str(raw)),
        Reconstruct("rec", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.5}, inputs=["rec"]),
        Process("proj", "projection", {}, inputs=["blur"]),
        Save("out", input="proj", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "out") as report:
        return report.receipts[0].primary, report.result("proj")


def test_the_methods_follow_the_steps_in_order_with_their_parameters(registry, tmp_path):
    _path, result = _saved(registry, tmp_path)
    graph = graph_of(result)
    node_id = next(i for i, n in graph["nodes"].items() if n is output_node(result))
    report = methods_report(graph, node_id)
    text = report.methods
    assert text.index("Data were read from scan.h5") < text.index("radius 1.5") < text.index("Projection")
    assert report.reproducible and report.gaps == []
    assert report.software["ImSwitch"] and [c.key for c in report.citations] == ["imswitch"]


def test_the_cli_prints_text_json_and_pinned_requirements(registry, tmp_path, capsys):
    path, _result = _saved(registry, tmp_path)
    assert main(["--no-user-plugins", "report", str(path)]) == 0
    assert "Methods" in capsys.readouterr().out
    assert main(["--no-user-plugins", "report", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reproducible"] is True
    assert main(["--no-user-plugins", "report", str(path), "--requirements"]) == 0
    assert capsys.readouterr().out.startswith("# Requirements")


def test_a_step_done_by_hand_is_named_cited_and_marked_not_reproducible():
    shown = ArrayProcessingResult("src", np.ones((4, 4), np.float32), ["Y", "X"])
    imported = record_import(ArrayProcessingResult("out", np.ones((4, 4), np.float32), ["Y", "X"]),
                             plugin_name="Fiji", widget_name=None, layer_name="out", layer_type="image",
                             grid="fresh", source_result=shown, tool="fiji")
    graph = graph_of(imported)
    node_id = next(i for i, n in graph["nodes"].items() if n is output_node(imported))
    report = methods_report(graph, node_id)
    assert not report.reproducible and any("done by hand in Fiji" in gap for gap in report.gaps)
    assert any("origin was not recorded" in gap for gap in report.gaps)       # the unrecorded source
    assert "fiji" in [c.key for c in report.citations]


def test_software_with_versions_becomes_pinned_requirements():
    graph = {"imswitch_version": "0.4.1", "nodes": {"n": {
        "op": "process", "plugin_id": "track-ultrack", "label": "Track cells (ultrack)", "params": {"solver": "CBC"},
        "environment": {"python": "3.12.1", "packages": {"ultrack": "0.8.0", "gurobipy": None}}}}}
    report = methods_report(graph, "n", citations_for=lambda pid: ("ultrack",) if pid == "track-ultrack" else ())
    requirements = report.requirements()
    assert "ultrack==0.8.0" in requirements and "gurobipy" not in requirements and "# Python 3.12.1" in requirements
    assert [c.key for c in report.citations] == ["imswitch", "ultrack"]


def test_every_citation_has_a_doi():
    assert all(c.doi.startswith("10.") and c.text for c in CITATIONS.values())


def test_the_dialog_shows_the_report_and_the_rerun_check(registry, tmp_path, qtbot):
    from types import SimpleNamespace

    from imswitch.improcess.controller.WorkflowController import WorkflowController

    _path, result = _saved(registry, tmp_path)
    view = SimpleNamespace(showStatusMessage=lambda m, timeout_ms=6000: None)
    controller = WorkflowController(SimpleNamespace(), view, SimpleNamespace(getActiveResult=lambda: result))
    dialog = controller.showReproducibility()
    qtbot.addWidget(dialog)
    assert "radius 1.5" in dialog.methodsText.toPlainText()
    assert "can be rebuilt" in dialog.statusLabel.text() and dialog.checkButton.isEnabled()
    dialog.startCheck()
    qtbot.waitUntil(lambda: "identical" in dialog.checkLabel.text(), timeout=60000)
    saved = dialog.saveReport(str(tmp_path / "report.json"))
    assert json.loads(open(saved).read())["reproducible"] is True


def test_imswitch_is_pinned_by_its_distribution_name_and_dev_builds_are_not_pinned():
    graph = {"imswitch_version": "0.4.1", "nodes": {"n": {"op": "process", "plugin_id": "filter", "label": "F"}}}
    assert "imswitch2==0.4.1" in methods_report(graph, "n").requirements()
    graph["imswitch_version"] = "0.4.1.dev3+g1234"
    assert "# imswitch2==0.4.1.dev3+g1234 (a development build" in methods_report(graph, "n").requirements()


def test_two_versions_of_one_package_are_reported_not_hidden():
    def step(version, inputs=()):
        return {"op": "process", "plugin_id": "python", "label": "P", "inputs": list(inputs),
                "environment": {"packages": {"numpy": version}}}
    graph = {"nodes": {"a": step("1.26.4"), "b": step("2.2.6", [{"node": "a", "port": "out"}])}}
    report = methods_report(graph, "b")
    assert report.conflicts == {"numpy": ["1.26.4", "2.2.6"]}
    assert "numpy==" not in report.requirements() and "different versions" in report.requirements()


def test_a_long_chain_does_not_meet_the_recursion_limit():
    nodes = {f"n{i}": {"op": "process", "plugin_id": "filter", "label": "F",
                       "inputs": [{"node": f"n{i - 1}", "port": "out"}] if i else []} for i in range(3000)}
    assert len(methods_report({"nodes": nodes}, "n2999").sentences) == 3000
