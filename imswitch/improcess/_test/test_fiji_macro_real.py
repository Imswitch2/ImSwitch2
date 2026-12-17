"""The ``fiji-macro`` step against a real, headless Fiji (marked ``fiji``).

Skipped unless ``IMSWITCH_FIJI_TEST_DIR`` (a Fiji Latest folder) and
``IMSWITCH_FIJI_TEST_PYTHON`` (an interpreter with pyimagej and numpy; it
needs no ImSwitch install, the child gets ``PYTHONPATH``) are set, as
``test_fiji_real.py``. The host runs headless, so no window opens.

Tolerance of the golden comparison: **none**. The role model is a 3 x 3
median of integers and an integer threshold, so ImageJ and numpy must agree
on every pixel; a failure reports interior and border mismatches apart,
because the border is where an edge rule that differs would show.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from imswitch.improcess.fiji.protocol import MacroError, resolve_launch_config
from imswitch.improcess.fiji.session import FijiSession
from imswitch.improcess.model.array_result import ArrayProcessingResult

FIJI_DIR = os.environ.get("IMSWITCH_FIJI_TEST_DIR")
FIJI_PYTHON = os.environ.get("IMSWITCH_FIJI_TEST_PYTHON")

pytestmark = [
    pytest.mark.fiji,
    pytest.mark.skipif(not (FIJI_DIR and FIJI_PYTHON), reason="set IMSWITCH_FIJI_TEST_DIR and IMSWITCH_FIJI_TEST_PYTHON"),
]

REPO_ROOT = Path(__file__).resolve().parents[3]
JARS_DIR = REPO_ROOT / "imswitch" / "improcess" / "fiji" / "jars"
THRESHOLD = 100


def _config():
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return resolve_launch_config(FIJI_DIR, ram_bytes=ram, bridge_jars=sorted(JARS_DIR.glob("*.jar")))


@pytest.fixture(scope="module")
def session():
    with FijiSession(_config(), python=FIJI_PYTHON, headless=True) as started:
        yield started


def role_model_image(shape=(64, 80), seed=7) -> ArrayProcessingResult:
    rng = np.random.default_rng(seed)
    data = rng.integers(0, 2 * THRESHOLD, shape).astype(np.uint16)
    return ArrayProcessingResult("synthetic", data, ["Y", "X"], axis_scales=[0.1, 0.1], scale_unit="um")


def role_model_reference(plane: np.ndarray) -> np.ndarray:
    from scipy.ndimage import median_filter

    return np.where(median_filter(plane, size=3, mode="nearest") >= THRESHOLD, 255, 0).astype(np.uint8)


def mismatches(got: np.ndarray, expected: np.ndarray) -> tuple[int, int]:
    """(interior, border) pixel mismatches."""
    differ = got != expected
    interior = int(differ[1:-1, 1:-1].sum())
    return interior, int(differ.sum()) - interior


def test_the_headless_host_reports_its_environment(session):
    assert session.ping_info.headless
    env = session.environment()
    assert env["ij1"].startswith("1.") and env["headless"] is True
    assert env["java"]["version"] and env["java"]["vendor"]
    assert env["ij_jar"]["name"].startswith("ij") and env["ij_jar"]["sha256"].startswith("sha256:")
    assert env["host_packages"]["pyimagej"] and env["host_packages"]["scyjava"]
    assert isinstance(env["update_sites"], list)


def test_the_role_model_macro_matches_numpy_on_every_pixel(session):
    from imswitch.improcess.fiji.steps import run_macro_on_result
    from imswitch.improcess.processors.fiji_macro import ROLE_MODEL_MACRO

    source = role_model_image()
    out = run_macro_on_result(session, source, ROLE_MODEL_MACRO)
    expected = role_model_reference(source.data)
    assert out.data.dtype == np.uint8 and out.data.shape == expected.shape
    interior, border = mismatches(out.data, expected)
    assert (interior, border) == (0, 0), f"{interior} interior and {border} border pixels differ"
    assert out.axis_labels == ["Y", "X"] and out.axis_scales == [0.1, 0.1] and out.scale_unit == "um"
    assert session.list_images() == []


def test_a_macro_writes_to_the_log_and_a_bad_one_is_a_macro_error(session):
    from imswitch.improcess.fiji.convert import plan_send

    image_id = session.send(plan_send(role_model_image((8, 8))))
    try:
        run = session.run_macro(image_id, 'print("hello from the macro");')
        assert "hello from the macro" in run.log and run.output_id == image_id
        with pytest.raises(MacroError):
            session.run_macro(image_id, 'run("No Such Command, Surely");')
        assert session.state == "ready"
    finally:
        session.close_image(image_id)


def test_the_processor_records_the_real_environment(session, monkeypatch):
    from imswitch.improcess.fiji import steps
    from imswitch.improcess.model import provenance as prov
    from imswitch.improcess.processors.base import normalize_processor_output
    from imswitch.improcess.processors.fiji_macro import FijiMacroProcessor

    provider = steps.HeadlessFiji(factory=lambda: session, problem=lambda: "")
    monkeypatch.setattr(steps, "_HEADLESS", provider)
    processor = FijiMacroProcessor()
    params = processor.default_params()
    source = role_model_image()
    (result,) = normalize_processor_output(processor.apply(source, params), source, processor, params, ())
    node = prov.output_node(result)
    assert node["replayable"] and node["environment"]["extra"]["fiji.ij1"] == session.environment()["ij1"]
    assert np.array_equal(result.data, role_model_reference(source.data))
    assert result.coordinate_space_uid == source.coordinate_space_uid
