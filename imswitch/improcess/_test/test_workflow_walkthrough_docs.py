"""The walkthrough in docs/improcess-workflows.rst is true: every block of it runs.

The guide's section "A walkthrough: from a recording to a saved result" is
parsed here. Each code block carries a marker comment above it, and the
marker says what the test does with it:

``.. walkthrough: file=NAME``    a YAML (or text) file: written to NAME in the
                                 working folder, YAML also loaded and validated
``.. walkthrough: illustration`` YAML shown but not runnable on the synthetic
                                 data: loaded and validated, nothing more
``.. walkthrough: command``      shell lines; each ``python -m
                                 imswitch.improcess.workflows`` line is run
                                 through the command-line entry point
``.. walkthrough: python``       run, in the working folder
``.. walkthrough: output``       what the preceding command printed (every line
                                 must appear in it, folder prefix removed)
``.. walkthrough: python-output`` the same for the preceding Python block

A block without a marker fails the test, so nothing in the section is
untested. The blocks run in the order of the guide, in one working folder,
as a reader would.
"""

import contextlib
import io
import os
import re
import shlex
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.provenance import source_metadata  # noqa: E402
from imswitch.improcess.model.provenance_io import read_provenance  # noqa: E402
from imswitch.improcess.workflows import Workflow, bootstrap_registry, validate  # noqa: E402
from imswitch.improcess.workflows.__main__ import main as cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs" / "improcess-workflows.rst"
EXAMPLES = ROOT / "examples" / "improcess_workflows"
COMMAND = "python -m imswitch.improcess.workflows "
MARKERS = {"command", "python", "output", "python-output", "illustration"}


def _section():
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index(".. _workflows-walkthrough:")
    return text[start:text.index(".. _workflows-anatomy:")]


def _blocks():
    """``(marker, language, body)`` for every code block of the walkthrough, in order."""
    section = _section()
    found = []
    for match in re.finditer(r"(?:^\.\. walkthrough: (?P<marker>.+)\n\n)?^\.\. code-block:: (?P<lang>\w+)\n\n"
                             r"(?P<body>(?:(?:   .*)?\n)+)", section, re.MULTILINE):
        body = "\n".join(line[3:] for line in match["body"].rstrip("\n").splitlines()) + "\n"
        found.append((match["marker"], match["lang"], body))
    return found


@pytest.fixture(scope="module")
def registry():
    return bootstrap_registry(user_plugins=False)


def test_every_block_of_the_walkthrough_is_marked_and_the_markers_are_known():
    blocks = _blocks()
    assert len(blocks) == 16
    for marker, lang, body in blocks:
        assert marker is not None, f"a {lang} block of the walkthrough has no marker:\n{body}"
        kind = marker.split("=")[0].strip()
        assert kind in MARKERS | {"file"}, marker
    assert len(re.findall(r"^\.\. walkthrough: ", _section(), re.MULTILINE)) == len(blocks)


def test_the_guide_has_one_section_per_step_in_order():
    headings = re.findall(r"^(Step \d: .*)\n-{10,}$", _section(), re.MULTILINE)
    assert [h.split(":")[0] for h in headings] == [f"Step {n}" for n in range(1, 7)]


class Walked:
    """What running the guide's blocks, in order, in one folder, produced."""

    def __init__(self, folder):
        self.folder = folder
        self.outputs = []          # (marker, text printed) of every command and Python block
        self.commands = []         # every command line, as written


def _in_order(pieces, text):
    start = 0
    for piece in pieces:
        found = text.find(piece.strip(), start)
        if found < 0:
            return False
        start = found + len(piece.strip())
    return True


def _normalised(text, folder):
    return text.replace(str(folder) + os.sep, "")


@pytest.fixture(scope="module")
def walked(tmp_path_factory, registry):
    sys.path.insert(0, str(EXAMPLES))
    from _synthetic import RECORDING_ATTRS, write_snouty_stack, write_synthetic_recording

    folder = tmp_path_factory.mktemp("walkthrough")
    # The recordings the guide's file names stand for.
    write_synthetic_recording(folder / "cell.h5", attrs=RECORDING_ATTRS)
    write_synthetic_recording(folder / "cell_b.h5", seed=1, attrs=RECORDING_ATTRS)
    write_snouty_stack(folder / "lapse.h5", attrs=RECORDING_ATTRS)
    write_snouty_stack(folder / "lapse_t.h5", timepoints=2, attrs=RECORDING_ATTRS)

    result = Walked(folder)
    here = Path.cwd()
    os.chdir(folder)
    last_output = None
    try:
        for marker, lang, body in _blocks():
            kind = marker.split("=")[0].strip()
            if kind == "file":
                (folder / marker.split("=", 1)[1].strip()).write_text(body, encoding="utf-8")
            elif kind == "command":
                printed = io.StringIO()
                for line in body.splitlines():
                    assert line.startswith(COMMAND), f"the walkthrough only shows this program's commands: {line!r}"
                    result.commands.append(line)
                    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
                        status = cli(["--no-user-plugins", *shlex.split(line)[3:]])
                    assert status == 0, f"{line}\n{printed.getvalue()}"
                last_output = _normalised(printed.getvalue(), folder)
            elif kind == "python":
                printed = io.StringIO()
                with contextlib.redirect_stdout(printed):
                    exec(compile(body, "<walkthrough>", "exec"), {"__name__": "walkthrough"})
                last_output = _normalised(printed.getvalue(), folder)
            elif kind in ("output", "python-output"):
                for line in body.splitlines():
                    # ``…`` stands for text that differs from run to run (ids):
                    # the pieces must appear, in order, on one printed line.
                    pieces = [piece for piece in line.split("…") if piece.strip()]
                    assert any(_in_order(pieces, printed_line) for printed_line in last_output.splitlines()) \
                        or line in last_output, f"the guide shows {line!r}, the run printed:\n{last_output}"
    finally:
        os.chdir(here)
        sys.path.remove(str(EXAMPLES))
    return result


def test_the_files_the_guide_shows_validate(registry):
    seen = 0
    for marker, lang, body in _blocks():
        if lang == "yaml":
            workflow = Workflow.from_dict(yaml.safe_load(body))
            assert validate(workflow, registry) == [], marker
            seen += 1
    assert seen == 4          # blur, the chain as illustration, the chain that runs, blur with a control


def test_the_example_files_are_the_files_of_the_guide():
    by_name = {marker.split("=", 1)[1]: yaml.safe_load(body) for marker, lang, body in _blocks()
               if marker and marker.startswith("file=") and lang == "yaml"}
    blur = yaml.safe_load((EXAMPLES / "walkthrough_blur.yaml").read_text(encoding="utf-8"))
    assert blur == by_name["blur.yaml"]
    assert yaml.safe_load((EXAMPLES / "walkthrough_chain.yaml").read_text(encoding="utf-8")) == by_name["chain.yaml"]
    # Step 4's file is step 1's with a control (examples/ holds schema 1 files only; the script adds it).
    assert by_name["blur_controls.yaml"] == {**blur, "schema": 2, "controls": [{"name": "radius", "targets": ["blur.radius"]}]}


def test_the_illustration_is_the_runnable_chain_with_the_recording_specific_values_left_out(registry):
    illustration = next(yaml.safe_load(body) for marker, lang, body in _blocks() if marker == "illustration")
    runnable = next(yaml.safe_load(body) for marker, lang, body in _blocks() if marker == "file=chain.yaml")
    plugins = lambda doc: [step.get("reconstructor") for step in doc["steps"]]   # noqa: E731
    assert plugins(illustration) == plugins(runnable) == [None, "snouty", "monalisa", None]
    assert [step["inputs"] for step in illustration["steps"][1:3]] == [["raw"], ["deskew"]]


def test_step_1_saves_the_blurred_recording(walked):
    path = walked.folder / "results" / "cell_out.ome.tif"
    nodes = read_provenance(path).graph["nodes"]
    assert [node["plugin_id"] for node in nodes.values() if "plugin_id" in node] == ["view-only", "filter"]


def test_step_2_chains_a_second_reconstruction_onto_the_first(walked):
    nodes = read_provenance(walked.folder / "results" / "lapse_out.ome.tif").graph["nodes"]
    assert [node["plugin_id"] for node in nodes.values() if "plugin_id" in node] == ["snouty", "monalisa"]


def test_step_3_runs_the_same_file_on_every_timepoint(walked):
    path = walked.folder / "results-t" / "lapse_t_out.ome.tif"
    nodes = read_provenance(path).graph["nodes"]
    looped = {node["plugin_id"]: node["iterated_over"] for node in nodes.values() if "iterated_over" in node}
    assert looped == {"snouty": {"T": 2}, "monalisa": {"T": 2}}
    import tifffile

    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].shape[0] == 2          # T in front


def _filter_radius(path):
    nodes = read_provenance(path).graph["nodes"]
    node = next(node for node in nodes.values() if node.get("plugin_id") == "filter")
    return node["params"]["radius"]


def test_step_4_sets_a_value_for_one_run_and_per_file(walked):
    assert _filter_radius(walked.folder / "results" / "cell_out.ome.tif") == 1.5
    assert _filter_radius(walked.folder / "results-r3" / "cell_out.ome.tif") == 3.0
    assert _filter_radius(walked.folder / "results-runs" / "cell_out.ome.tif") == 2.5
    assert _filter_radius(walked.folder / "results-runs" / "cell_b_out.ome.tif") == 1.5


def test_step_5_the_recording_settings_are_in_the_file_and_survive_the_recording(walked):
    # What the guide's snippet printed was checked against its text while walking.
    (walked.folder / "lapse.h5").rename(walked.folder / "lapse_moved.h5")
    try:
        entry, = source_metadata(read_provenance(walked.folder / "results" / "lapse_out.ome.tif")).values()
    finally:
        (walked.folder / "lapse_moved.h5").rename(walked.folder / "lapse.h5")
    assert entry["attrs"]["Laser:488:Value"] == 12.5
    np.testing.assert_allclose(entry["attrs"]["ScanStage:axis_step_size"], [0.05, 0.05, 0.5])


def test_step_5_the_original_is_the_entry_with_the_longest_via(walked, registry):
    """Process a saved result again: two entries, and the guide's line picks the recording."""
    out = walked.folder / "results-again"
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli(["--no-user-plugins", "run", str(walked.folder / "blur.yaml"), "--input", str(walked.folder / "results" / "cell_out.ome.tif"),
                    "--out", str(out)]) == 0
    entries = list(source_metadata(read_provenance(next(out.glob("*.ome.tif")))).values())
    assert len(entries) == 2
    original = max(entries, key=lambda entry: len(entry.get("via", [])))
    assert original["path"].endswith("cell.h5") and "Laser:488:Value" in original["attrs"]
    middle = next(entry for entry in entries if entry is not original)
    assert "via" not in middle and middle["path"].endswith("cell_out.ome.tif")


def test_step_6_the_workflow_comes_back_from_the_result(walked, registry):
    again = Workflow.load(walked.folder / "lapse_again.yaml")
    assert validate(again, registry) == []
    assert [getattr(step, "reconstructor", None) for step in again.steps if hasattr(step, "reconstructor")] == [
        "snouty", "monalisa"]
    assert list((walked.folder / "replayed").glob("*.ome.tif"))
