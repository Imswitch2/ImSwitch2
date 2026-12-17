"""verify: a saved result rebuilt from its provenance, run here and compared with what it stores."""

import json

import h5py
import numpy as np
import pytest

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.provenance import record_import
from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, bootstrap_registry, run
from imswitch.improcess.workflows.__main__ import main
from imswitch.improcess.workflows.verify import compare_arrays, verify_file


@pytest.fixture(scope="module")
def registry():
    return bootstrap_registry(user_plugins=False)


def _raw(path, shape=(8, 16, 16)):
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=np.random.default_rng(0).random(shape).astype(np.float32))
        dataset.attrs["element_size_um"] = [1.0, 0.1, 0.1]
    return path


def _saved(registry, tmp_path, raw):
    workflow = Workflow("three", [
        Source("raw", path=str(raw)),
        Reconstruct("rec", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.5}, inputs=["rec"]),
        Process("bg", "subtract-background", {}, inputs=["blur"]),
        Process("proj", "projection", {}, inputs=["bg"]),
        Save("out", input="proj", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "first") as report:
        return report.receipts[0].primary


def _data_path(path):
    with h5py.File(str(path), "r") as handle:
        found = []
        handle.visititems(lambda name, obj: found.append(name) if isinstance(obj, h5py.Dataset) and obj.ndim >= 2 else None)
    return found[0]


def test_a_result_made_here_is_reproduced_bit_for_bit(registry, tmp_path):
    saved = _saved(registry, tmp_path, _raw(tmp_path / "scan.h5"))
    report = verify_file(saved, registry=registry)
    assert report.verdict == "identical", report.lines()
    assert report.ok and report.max_abs_diff == 0.0
    assert main(["--no-user-plugins", "verify", str(saved)]) == 0


def test_stored_data_that_no_longer_matches_its_recipe_is_found(registry, tmp_path, capsys):
    saved = _saved(registry, tmp_path, _raw(tmp_path / "scan.h5"))
    with h5py.File(str(saved), "r+") as handle:
        dataset = handle[_data_path(saved)]
        dataset[(0,) * (dataset.ndim - 2) + (3, 3)] += 1.0
    report = verify_file(saved, registry=registry)
    assert report.verdict == "different" and report.max_abs_diff == pytest.approx(1.0, rel=1e-5)
    assert main(["--no-user-plugins", "verify", str(saved), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "different"
    assert verify_file(saved, registry=registry, atol=1.01).verdict == "within-tolerance"


def test_a_changed_source_is_not_mistaken_for_a_reproduction(registry, tmp_path):
    raw = _raw(tmp_path / "scan.h5")
    saved = _saved(registry, tmp_path, raw)
    with h5py.File(str(raw), "r+") as handle:
        handle["data"][0, 0, 0] += 5.0
    report = verify_file(saved, registry=registry)
    assert not report.ok


def test_a_result_with_a_step_done_by_hand_cannot_be_verified_and_says_why(registry, tmp_path):
    shown = ArrayProcessingResult("src", np.ones((4, 4), np.float32), ["Y", "X"])
    imported = record_import(ArrayProcessingResult("out", np.ones((4, 4), np.float32), ["Y", "X"]),
                             plugin_name="Fiji", widget_name=None, layer_name="out", layer_type="image",
                             grid="fresh", source_result=shown, tool="fiji")
    from imswitch.improcess.model.save_protocol import save_result

    path = save_result(imported, tmp_path / "by_hand.h5", "hdf5").primary
    report = verify_file(path, registry=registry)
    assert report.verdict == "unverifiable" and "Fiji" in report.reason
    assert main(["--no-user-plugins", "verify", str(path)]) == 2


def test_a_file_without_provenance_cannot_be_verified(registry, tmp_path):
    report = verify_file(_raw(tmp_path / "plain.h5"), registry=registry)
    assert report.verdict == "unverifiable" and "provenance" in report.reason


def test_a_step_that_recorded_its_digest_is_checked_on_its_own(registry, tmp_path, monkeypatch):
    from imswitch.improcess.processors.filters.processor import FilterProcessor

    # A filter that declared the software it hands work to records its digests, as ultrack does.
    monkeypatch.setattr(FilterProcessor, "tool_packages", ("numpy",), raising=False)
    saved = _saved(registry, tmp_path, _raw(tmp_path / "scan.h5"))
    report = verify_file(saved, registry=registry)
    assert [(step.plugin_id, step.matches) for step in report.steps] == [("filter", True)]
    assert report.first_divergent_step is None


@pytest.mark.parametrize("stored, replayed, verdict", [
    (np.ones(3), np.ones(3), "identical"),
    (np.ones(3), np.ones(4), "different"),
    (np.array([1.0, np.nan]), np.array([1.0, np.nan]), "identical"),
    (np.array([1.0, np.nan]), np.array([np.nan, 1.0]), "different"),
    (np.arange(3, dtype=np.uint8), np.arange(3, dtype=np.uint16), "within-tolerance"),
])
def test_compare_arrays(stored, replayed, verdict):
    assert compare_arrays(stored, replayed)[0] == verdict


def test_a_result_in_memory_is_verified_against_its_own_pixels(registry, tmp_path):
    from imswitch.improcess.workflows.verify import verify_result

    raw = _raw(tmp_path / "scan.h5")
    workflow = Workflow("mem", [
        Source("raw", path=str(raw)),
        Reconstruct("rec", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.5}, inputs=["rec"]),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "mem") as report:
        blurred = report.result("blur")
        assert verify_result(blurred, registry=registry).verdict == "identical"
        blurred.data = np.asarray(blurred.data) * 1.01
        assert verify_result(blurred, registry=registry).verdict == "different"


def _two_ports(registry, tmp_path, code):
    from imswitch.improcess.workflows.verify import verify_result

    raw = _raw(tmp_path / "scan.h5")
    workflow = Workflow("ports", [
        Source("raw", path=str(raw)),
        Reconstruct("rec", "view-only", inputs=["raw"]),
        Process("py", "python", {"ports": "a, b", "code": code}, inputs=["rec"]),
        Save("out", input="py.b", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "p") as report:
        second = report.result("py.b")
        return verify_result(second, registry=registry), verify_file(report.receipts[0].primary, registry=registry)


def test_a_result_from_a_second_port_is_compared_with_that_port(registry, tmp_path):
    in_memory, on_disk = _two_ports(
        registry, tmp_path, "outputs = {'a': data * 1.0, 'b': (data > 0.5).astype(np.uint8)}")
    assert in_memory.verdict == "identical", in_memory.lines()
    assert on_disk.verdict == "identical", on_disk.lines()


def test_user_code_that_differs_on_a_rerun_is_flagged_as_such(registry, tmp_path):
    in_memory, _on_disk = _two_ports(
        registry, tmp_path, "outputs = {'a': data, 'b': data + np.random.default_rng().random(data.shape)}")
    assert in_memory.verdict == "different"
    assert any("runs user code" in caveat for caveat in in_memory.caveats)
    assert "not necessarily a broken record" in in_memory.reason


def test_a_record_that_cannot_be_rerun_is_unverifiable_never_an_exception(registry):
    from imswitch.improcess.model.provenance import set_graph
    from imswitch.improcess.workflows.verify import verify_result

    result = ArrayProcessingResult("x", np.zeros((4, 4), np.float32), ["Y", "X"])
    node = {"op": "process", "plugin_id": "filter", "params": {}, "inputs": [{"node": "gone", "port": "out"}],
            "outputs": ["out"], "replayable": True}
    set_graph(result, {"schema": 1, "output": {"node": "n", "port": "out"}, "nodes": {"n": node}})
    report = verify_result(result, registry=registry)
    assert report.verdict == "unverifiable" and report.reason
