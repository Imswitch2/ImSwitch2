"""Command-line paths are relative to where you are; show-provenance names the loop.

``--input``, ``--bind`` and ``--out`` are relative to the current directory,
the paths in a ``--manifest`` CSV to the CSV's folder, and a ``path:`` written
inside the workflow file to the workflow file's folder. ``show-provenance``'s
text form ends a node with what it looped over.
"""

import os
from pathlib import Path

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess._test.test_explicit_params_win import Probe  # noqa: E402
from imswitch.improcess.model.provenance_io import read_provenance  # noqa: E402
from imswitch.improcess.workflows import (  # noqa: E402
    Fold,
    Map,
    Reconstruct,
    Save,
    Source,
    Workflow,
    bootstrap_registry,
    run,
)
from imswitch.improcess.workflows.__main__ import main  # noqa: E402
from imswitch.improcess.workflows.batch import run_over  # noqa: E402


def _h5(path, frames=2, axes="TYX"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=np.ones((frames, 6, 6), np.float32))
        dataset.attrs["axes"] = axes
    return path


def _viewer(path=None):
    steps = [Source("raw", path=path) if path else Source("raw"),
             Reconstruct("view", "view-only", inputs=["raw"]), Save("out", input="view", fmt="tiff")]
    return Workflow("view", steps)


def _source_path(out_dir):
    """The path the saved result says its recording had."""
    saved = next(Path(out_dir).glob("*.ome.tif"))
    nodes = read_provenance(saved).graph["nodes"].values()
    return next(Path(n["source"]["path"]) for n in nodes if n["op"] == "source")


@pytest.fixture
def places(tmp_path, monkeypatch):
    """A workflow folder and a different working folder, each with its own ``cell.h5``."""
    flow, here = tmp_path / "flow", tmp_path / "here"
    flow.mkdir()
    here.mkdir()
    monkeypatch.chdir(here)
    return flow, here


def _cli(*argv):
    return main(["--no-user-plugins", *map(str, argv)])


# -- the command line: relative to the current directory ------------------------------------------

def test_input_is_relative_to_the_current_directory(places, capsys):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    _h5(here / "cell.h5")                                  # only here, not beside the workflow
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0, capsys.readouterr()
    assert _source_path("res") == here / "cell.h5"


def test_a_file_in_both_places_is_the_one_in_the_current_directory(places):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    _h5(flow / "cell.h5", frames=3)
    _h5(here / "cell.h5", frames=2)
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0
    assert _source_path("res") == here / "cell.h5"


def test_bind_is_relative_to_the_current_directory(places):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    _h5(flow / "cell.h5", frames=3)
    _h5(here / "cell.h5")
    assert _cli("run", wf, "--bind", "raw=cell.h5", "--out", "res") == 0
    assert _source_path("res") == here / "cell.h5"


def test_a_dataset_suffix_survives(places):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    _h5(here / "cell.h5")
    assert _cli("run", wf, "--input", "cell.h5::data", "--out", "res") == 0


def test_out_is_relative_to_the_current_directory(places):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    _h5(here / "cell.h5")
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0
    assert list((here / "res").glob("*.ome.tif")) and not (flow / "res").exists()


def test_an_absolute_input_is_left_alone(places, tmp_path):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    elsewhere = _h5(tmp_path / "else" / "cell.h5")
    assert _cli("run", wf, "--input", elsewhere, "--out", "res") == 0
    assert _source_path("res") == elsewhere


def test_manifest_paths_are_relative_to_the_manifest(places, tmp_path):
    flow, here = places
    wf = _viewer().save(flow / "wf.yaml")
    data = tmp_path / "data"
    _h5(data / "cell.h5")
    _h5(flow / "cell.h5", frames=3)                         # decoys: workflow folder ...
    _h5(here / "cell.h5", frames=4)                         # ... and current directory
    (data / "inputs.csv").write_text("raw\ncell.h5\n", encoding="utf-8")
    assert _cli("run", wf, "--manifest", data / "inputs.csv", "--out", "res") == 0
    assert _source_path("res") == data / "cell.h5"


def test_a_path_written_in_the_workflow_file_stays_relative_to_the_file(places):
    flow, here = places
    wf = _viewer("data.h5").save(flow / "wf.yaml")
    _h5(flow / "data.h5", frames=3)
    _h5(here / "data.h5", frames=2)                         # a decoy in the current directory
    assert _cli("run", wf, "--out", "res") == 0
    assert _source_path("res") == flow / "data.h5"


@pytest.fixture
def folders(places, tmp_path, monkeypatch):
    """The two configured data folders, pointed at temporary places."""
    from imswitch.imcommon.model import dirtools

    config, root = tmp_path / "config", tmp_path / "userfiles"
    config.mkdir()
    monkeypatch.setattr(dirtools.UserFileDirs, "Config", str(config))
    monkeypatch.setattr(dirtools.UserFileDirs, "Root", str(root))
    return config, root


def _set(config, **options):
    import json

    for name, content in options.items():
        (config / f"{name}_options.json").write_text(json.dumps(content), encoding="utf-8")


def test_a_missing_input_lists_every_place_it_looked(places, folders, capsys):
    flow, here = places
    config, root = folders
    _set(config, improcess={"dataFolder": str(config / "mydata")})
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--input", "nope.h5", "--out", "res") == 2
    err = capsys.readouterr().err
    for place in (here / "nope.h5", config / "mydata" / "nope.h5", root / "recordings" / "nope.h5"):
        assert str(place) in err
    assert not (here / "res").exists()


def test_an_input_not_in_the_current_directory_is_found_in_the_imcontrol_recordings_folder(places, folders, capsys):
    flow, here = places
    config, root = folders
    _set(config, imcontrol={"recording": {"outputFolder": str(root / "rec")}})
    _h5(root / "rec" / "cell.h5")
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0
    out = capsys.readouterr().out
    assert _source_path("res") == root / "rec" / "cell.h5"
    assert out.count("found in the ImControl recordings folder") == 1


def test_the_default_recordings_folder_is_used_when_nothing_is_configured(places, folders):
    flow, here = places
    config, root = folders
    _h5(root / "recordings" / "cell.h5")
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--bind", "raw=cell.h5", "--out", "res") == 0
    assert _source_path("res") == root / "recordings" / "cell.h5"


def test_the_improcess_data_folder_comes_before_the_recordings_folder(places, folders, capsys):
    flow, here = places
    config, root = folders
    _set(config, improcess={"dataFolder": str(config / "mydata")},
         imcontrol={"recording": {"outputFolder": str(root / "rec")}})
    _h5(config / "mydata" / "cell.h5")
    _h5(root / "rec" / "cell.h5", frames=3)
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0
    assert _source_path("res") == config / "mydata" / "cell.h5"
    assert "found in the ImProcess default data folder" in capsys.readouterr().out


def test_the_current_directory_wins_and_nothing_is_said(places, folders, capsys):
    flow, here = places
    config, root = folders
    _h5(root / "recordings" / "cell.h5", frames=3)
    _h5(here / "cell.h5")
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--input", "cell.h5", "--out", "res") == 0
    assert _source_path("res") == here / "cell.h5"
    assert "found in" not in capsys.readouterr().out


def test_a_manifest_cell_not_beside_the_manifest_is_looked_for_like_an_input(places, folders, tmp_path, capsys):
    flow, here = places
    config, root = folders
    _h5(root / "recordings" / "cell.h5")
    wf = _viewer().save(flow / "wf.yaml")
    (tmp_path / "inputs.csv").write_text("raw\ncell.h5\n", encoding="utf-8")
    assert _cli("run", wf, "--manifest", tmp_path / "inputs.csv", "--out", "res") == 0
    assert _source_path("res") == root / "recordings" / "cell.h5"


def test_a_relative_manifest_is_looked_for_in_the_data_folders_too(places, folders, tmp_path):
    flow, here = places
    config, root = folders
    _h5(root / "recordings" / "cell.h5")
    (root / "recordings" / "inputs.csv").write_text(f"raw\n{root / 'recordings' / 'cell.h5'}\n", encoding="utf-8")
    wf = _viewer().save(flow / "wf.yaml")
    assert _cli("run", wf, "--manifest", "inputs.csv", "--out", "res") == 0


# -- the Python API keeps its meaning --------------------------------------------------------------

def test_python_bindings_are_relative_to_source_root_or_else_the_current_directory(places):
    flow, here = places
    registry = bootstrap_registry(user_plugins=False)
    _h5(flow / "cell.h5", frames=3)
    _h5(here / "cell.h5", frames=2)
    with run(_viewer(), registry=registry, bindings={"raw": "cell.h5"}, out_dir=here / "a",
             source_root=flow) as report:
        assert report.result("view").data.shape[0] == 3
    with run(_viewer(), registry=registry, bindings={"raw": "cell.h5"}, out_dir=here / "b") as report:
        assert report.result("view").data.shape[0] == 2
    batch = run_over(_viewer(), [{"raw": "cell.h5"}], registry=registry, out_dir=here / "c", source_root=flow)
    assert batch.ok and _source_path(here / "c") == flow / "cell.h5"


# -- show-provenance ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def registry():
    registry = bootstrap_registry(user_plugins=False)
    registry.register_reconstructor(Probe())
    return registry


def _saved(workflow, registry, folder):
    with run(workflow, registry=registry, out_dir=folder) as report:
        return report.receipts[0].primary


def _lines(saved, capsys):
    capsys.readouterr()
    assert _cli("show-provenance", saved) == 0
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("  ") and "params:" not in line]


def _body(code="out = make_result(data, axes=axes)\n"):
    return [{"step": "process", "id": "acc", "processor": "python", "params": {"code": code},
             "inputs": ["$item"]}]


def test_text_provenance_names_what_an_auto_indexed_step_looped_over(registry, tmp_path, capsys):
    raw = _h5(tmp_path / "raw.h5", frames=3)
    workflow = Workflow("w", [Source("raw", path=str(raw)), Reconstruct("p", "probe", {}, inputs=["raw"]),
                              Save("out", input="p", fmt="tiff")])
    lines = _lines(_saved(workflow, registry, tmp_path / "o"), capsys)
    probe = next(line for line in lines if "probe" in line)
    assert probe.endswith("[looped over T=3]")
    assert not any("looped" in line for line in lines if "probe" not in line)      # the source ran once


def test_text_provenance_names_a_maps_axis(registry, tmp_path, capsys):
    raw = _h5(tmp_path / "raw.h5", frames=4)
    workflow = Workflow("w", [Source("raw", path=str(raw)), Reconstruct("view", "view-only", inputs=["raw"]),
                              Map("per_t", "view", "T", body=_body(), output="acc"),
                              Save("out", input="per_t", fmt="tiff")])
    lines = _lines(_saved(workflow, registry, tmp_path / "o"), capsys)
    assert next(line for line in lines if line.split()[1:2] == ["map"]).endswith("[map over T=4]")


def test_text_provenance_names_a_folds_axis_and_carry(registry, tmp_path, capsys):
    raw = _h5(tmp_path / "raw.h5", frames=4)
    body = [{"step": "process", "id": "acc", "processor": "python",
             "params": {"code": "out = make_result(data + inputs[1], axes=axes)\n"},
             "inputs": ["$item", "$carry"]}]
    workflow = Workflow("w", [Source("raw", path=str(raw)), Reconstruct("view", "view-only", inputs=["raw"]),
                              Fold("run", "view", "T", body=body, output="acc",
                                   carry={"init": "$item", "next": "acc"}),
                              Save("out", input="run", fmt="tiff")])
    lines = _lines(_saved(workflow, registry, tmp_path / "o"), capsys)
    fold = next(line for line in lines if line.split()[1:2] == ["fold"])
    assert fold.endswith("[fold over T=4, carry init=$item next=acc]")


def test_json_output_is_unchanged_and_still_has_the_loop(registry, tmp_path, capsys):
    import json

    raw = _h5(tmp_path / "raw.h5", frames=3)
    workflow = Workflow("w", [Source("raw", path=str(raw)), Reconstruct("p", "probe", {}, inputs=["raw"]),
                              Save("out", input="p", fmt="tiff")])
    saved = _saved(workflow, registry, tmp_path / "o")
    capsys.readouterr()
    assert _cli("show-provenance", saved, "--json") == 0
    nodes = json.loads(capsys.readouterr().out)["graph"]["nodes"].values()
    assert [n["iterated_over"] for n in nodes if n.get("plugin_id") == "probe"] == [{"T": 3}]
