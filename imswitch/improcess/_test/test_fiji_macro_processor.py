"""``fiji-macro``: an ImageJ1 macro as a reproducible ImProcess step, the Fiji bridge's role model.

Every test here runs against the fake host (:mod:`fiji_fake_host`), whose
numpy interpreter knows the role-model macro's statements; the golden test
compares its output with an independent numpy reference. What only a real
Fiji can show (that ImageJ's median and mask give these numbers) is in
``test_fiji_macro_real.py``, marked ``fiji``.
"""

from __future__ import annotations

import os

import numpy as np
import pytest
from scipy.ndimage import median_filter

from imswitch.imcommon.model.tool_environment import array_digest
from imswitch.improcess._test.fiji_fake_host import FAKE_IJ1, FAKE_IJ_JAR_SHA256
from imswitch.improcess.fiji import steps
from imswitch.improcess.fiji.protocol import FijiLinkError, HostLaunchConfig, MacroError
from imswitch.improcess.fiji.session import FijiRequestTimeout, FijiSession
from imswitch.improcess.model import provenance as prov
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.processors import fiji_macro
from imswitch.improcess.processors.base import normalize_processor_output
from imswitch.improcess.processors.fiji_macro import ROLE_MODEL_MACRO, FijiMacroProcessor

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAKE = "imswitch.improcess._test.fiji_fake_host"
#: The role model's threshold (its setThreshold lower bound).
THRESHOLD = 100


@pytest.fixture
def provide(tmp_path):
    """Install a headless Fiji backed by the fake host with the given scenario; restore afterwards."""
    installed = []
    previous = steps.headless_fiji()
    config = HostLaunchConfig(fiji_dir=tmp_path, java_home=tmp_path, max_heap_mb=64, classpath_jars=())

    def install(scenario: str = "") -> steps.HeadlessFiji:
        def factory():
            return FijiSession(config, host_module=FAKE, temp_root=tmp_path, headless=True,
                               extra_env={"IMSWITCH_FIJI_FAKE": scenario}, startup_timeout_s=60.0)

        provider = steps.HeadlessFiji(factory=factory, problem=lambda: "")
        installed.append(provider)
        steps.use_headless_fiji(provider)
        return provider

    yield install
    steps.use_headless_fiji(previous)
    for provider in installed:
        provider.stop()


def _image(shape=(24, 32), seed=1, dtype=np.uint16, labels=("Y", "X"), scales=(0.1, 0.1)):
    rng = np.random.default_rng(seed)
    data = rng.integers(0, 2 * THRESHOLD, shape).astype(dtype)
    return ArrayProcessingResult("cells", data, list(labels), axis_scales=list(scales), scale_unit="um")


def _run(source, params=None):
    processor = FijiMacroProcessor()
    params = dict(processor.default_params(), **(params or {}))
    out = processor.apply(source, params)
    (result,) = normalize_processor_output(out, source, processor, params, ())
    return processor, params, result


def _reference(plane):
    """The role model in numpy: ImageJ's radius-1 median is a 3x3 median with edge pixels repeated."""
    filtered = median_filter(plane, size=3, mode="nearest")
    return np.where(filtered >= THRESHOLD, 255, 0).astype(np.uint8)


# -- the role model, end to end ------------------------------------------------------------

def test_the_role_model_macro_gives_the_numpy_mask_on_the_input_grid(provide):
    provide()
    source = _image()
    _processor, _params, result = _run(source)
    assert result.data.dtype == np.uint8
    assert np.array_equal(result.data, _reference(source.data))
    assert result.axis_labels == ["Y", "X"] and result.axis_scales == [0.1, 0.1] and result.scale_unit == "um"
    assert result.coordinate_space_uid == source.coordinate_space_uid
    grid = result.metadata["fiji_macro"]["grid"]
    assert grid["preserved"] is True and grid["policy"] == steps.MACRO_GRID_POLICY


def test_the_node_records_the_exact_macro_the_software_and_the_digests(provide):
    provide()
    source = _image()
    _processor, params, result = _run(source, {"args": "level=100"})
    node = prov.output_node(result)
    assert node["plugin_id"] == "fiji-macro" and node["replayable"] is True
    assert node["params"]["macro"] == ROLE_MODEL_MACRO and node["params"]["args"] == "level=100"
    environment = node["environment"]
    assert set(environment["packages"]) == {"pyimagej", "scyjava", "jpype1"}
    extra = environment["extra"]
    assert extra["fiji.ij1"] == FAKE_IJ1 and extra["fiji.ij_jar_sha256"] == FAKE_IJ_JAR_SHA256
    assert extra["fiji.java"] == "Fake Corp. 21.0.7"
    assert extra["fiji.host_packages"]["pyimagej"] == "1.8.0"
    assert extra["fiji.update_sites"][0]["url"] == "https://update.imagej.net/"
    assert node["digests"]["inputs"] == [array_digest(source.data)]
    assert node["digests"]["outputs"] == {"out": array_digest(result.data)}
    assert result.metadata["macro_sha256"] == steps.macro_sha256(ROLE_MODEL_MACRO)
    assert result.metadata["macro_sha256"].startswith("sha256:") and len(result.metadata["macro_sha256"]) == 71


def test_a_replay_with_another_imagej_warns_that_the_software_changed(provide):
    provide()
    _processor, _params, result = _run(_image())
    node = prov.output_node(result)
    assert prov.environment_drift_of(node, FijiMacroProcessor()) == []
    other = provide("ij1=1.54g")                 # "the next computer has another ImageJ"
    from imswitch.improcess.workflows.replay import _decode

    warnings: list = []
    _decode(node, FijiMacroProcessor(), warnings, "step 1")
    assert not other.running                     # building a replay never starts a JVM
    assert not any("fiji." in line for line in warnings)
    other.environment()                          # once a host has run (and reported), it is compared

    warnings: list = []
    decoded = _decode(node, FijiMacroProcessor(), warnings, "step 1")
    assert decoded["macro"] == ROLE_MODEL_MACRO
    assert "step 1: the software it uses changed: fiji.ij1: '1.54f' then, '1.54g' now" in warnings
    assert any(line.startswith("step 1: the software it uses changed: fiji.ij_jar: ") for line in warnings)


def test_two_runs_give_the_same_output_digest_and_share_one_host(provide):
    provider = provide()
    _p, _q, first = _run(_image())
    pid = provider.session().process.pid
    _p, _q, second = _run(_image())
    assert provider.session().process.pid == pid
    assert prov.output_node(first)["digests"]["outputs"] == prov.output_node(second)["digests"]["outputs"]
    assert provider.session().list_images() == []          # every image a run opened was closed


def test_a_stack_is_processed_plane_by_plane_and_keeps_its_axes(provide):
    provide()
    source = _image(shape=(3, 8, 10), labels=("T", "Y", "X"), scales=(2.0, 0.5, 0.5), dtype=np.uint8)
    _p, _q, result = _run(source, {"macro": 'run("Invert", "stack");'})
    assert result.axis_labels == ["T", "Y", "X"] and result.axis_scales == [2.0, 0.5, 0.5]
    assert np.array_equal(result.data, 255 - source.data)
    assert result.coordinate_space_uid == source.coordinate_space_uid


# -- failures -------------------------------------------------------------------------------

def test_a_macro_error_reaches_the_user_and_leaves_no_image_behind(provide):
    provider = provide()
    with pytest.raises(MacroError, match='Unrecognized command: "Gaussian Blur..."'):
        _run(_image(), {"macro": 'run("Gaussian Blur...", "sigma=2");'})
    session = provider.session()
    assert session.state == "ready" and session.list_images() == []


def test_a_hung_macro_is_stopped_at_its_time_limit_and_the_next_run_gets_a_new_host(provide):
    provider = provide("hang_on_macro")
    with pytest.raises(FijiRequestTimeout, match="within 1 s"):
        _run(_image(), {"timeout_s": 1})
    dead = provider._session
    assert dead.state == "dead"
    assert provider.session() is not dead and provider.session().state == "ready"


def test_a_cancelled_run_closes_what_it_sent(provide):
    provider = provide()
    session = provider.session()
    calls = []

    def cancel():
        calls.append(1)
        raise KeyboardInterrupt("cancel")

    with pytest.raises(KeyboardInterrupt):
        steps.run_macro_on_result(session, _image(), ROLE_MODEL_MACRO, poll=cancel)
    assert calls and session.list_images() == []


def test_cancel_stops_a_running_macro_without_waiting_for_its_time_limit(provide):
    import time

    provider = provide("hang_on_macro")
    session = provider.session()
    start = time.monotonic()

    def cancel_after_half_a_second():
        if time.monotonic() - start > 0.5:
            raise KeyboardInterrupt("cancel")

    with pytest.raises(KeyboardInterrupt):
        steps.run_macro_on_result(session, _image(), ROLE_MODEL_MACRO, timeout_s=3600,
                                  poll=cancel_after_half_a_second)
    assert time.monotonic() - start < 10
    assert session.state == "dead" and "cancelled" in session.error
    assert provider.session() is not session                  # the next run gets a new host


def test_the_node_records_the_host_that_ran_even_if_another_replaced_it(provide):
    provide()
    processor = FijiMacroProcessor()
    source = _image()
    params = dict(processor.default_params())
    out = processor.apply(source, params)
    provide("ij1=1.54g").session()                             # another run's host is current now
    (result,) = normalize_processor_output(out, source, processor, params, ())
    assert prov.output_node(result)["environment"]["extra"]["fiji.ij1"] == FAKE_IJ1


def test_the_drift_check_waits_on_nothing_while_a_macro_runs(provide):
    import threading
    import time

    provider = provide("hang_on_macro")
    session = provider.session()
    session.environment()                                     # what a finished run leaves cached
    sent = session.send(steps.plan_send(_image()))
    worker = threading.Thread(target=lambda: _swallow(session.run_macro, sent, "x", timeout_s=3), daemon=True)
    worker.start()
    time.sleep(0.3)                                           # the macro holds the session lock now
    start = time.monotonic()
    extra = FijiMacroProcessor().tool_environment()
    assert time.monotonic() - start < 0.5
    assert extra["fiji.ij1"] == FAKE_IJ1
    worker.join(10)


def _swallow(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except Exception:  # noqa: BLE001 - the hung macro times out; that is the point
        pass


def test_stopping_does_not_wait_for_a_host_that_is_still_starting(tmp_path):
    import threading
    import time

    config = HostLaunchConfig(fiji_dir=tmp_path, java_home=tmp_path, max_heap_mb=64, classpath_jars=())
    provider = steps.HeadlessFiji(
        factory=lambda: FijiSession(config, host_module=FAKE, temp_root=tmp_path, headless=True,
                                    extra_env={"IMSWITCH_FIJI_FAKE": "never_connect"}, startup_timeout_s=60.0),
        problem=lambda: "")
    starter = threading.Thread(target=lambda: _swallow(provider.session), daemon=True)
    starter.start()
    time.sleep(1.0)
    start = time.monotonic()
    provider.stop()
    starter.join(15)
    assert time.monotonic() - start < 15 and not starter.is_alive()


def test_an_image_fiji_cannot_hold_is_refused_with_the_reason(provide):
    provide()
    source = ArrayProcessingResult("f64", np.zeros((4, 4)), ["Y", "X"])
    with pytest.raises(ValueError, match="cannot be sent to Fiji: dtype float64"):
        _run(source)


def test_without_fiji_the_step_says_how_to_configure_it():
    provider = steps.HeadlessFiji()           # the user's preferences: none in this throwaway HOME
    previous = steps.use_headless_fiji(provider)
    try:
        ok, why = FijiMacroProcessor().check_inputs([_image()])
        assert not ok and "Fiji location" in why and "fijiPython" in why
        assert FijiMacroProcessor().tool_environment()["fiji"] == "not configured"
        with pytest.raises(FijiLinkError, match="not configured"):
            provider.session()
    finally:
        steps.use_headless_fiji(previous)


# -- the grid rule for macro text -----------------------------------------------------------------

@pytest.mark.parametrize("macro, keeps", [
    (ROLE_MODEL_MACRO, True),
    ('run("Invert", "stack"); run("Add...", "value=3 stack");', True),
    ('/* a block\ncomment */ run("Gaussian Blur...", "sigma=2 stack");', True),
    ('run("Duplicate...", "title=copy");', True),
    ('run("Duplicate...", "duplicate range=1-3");', False),
    ('run("Scale...", "x=0.5 y=0.5 interpolation=Bilinear");', False),
    ('makeRectangle(0, 0, 4, 4); run("Crop");', False),
    ("for (i = 0; i < 3; i++) {}", False),
    ('run("Add...", "value=1"); // run("Crop");', True),
    ('print("a;b"); run("Invert");', True),
    ('print(eval("run(\'Translate...\', \'x=5 y=0 interpolation=None\');"));', False),
    ('setThreshold(lower, 65535); run("Convert to Mask");', False),
    ('setThreshold(1.5e2, 65535); setAutoThreshold("Default dark");', True),
])
def test_only_macros_whose_every_statement_keeps_the_grid_keep_it(macro, keeps):
    assert steps.macro_grid_decision(macro)[0] is keeps


def test_an_output_whose_calibration_changed_gets_a_fresh_grid():
    from imswitch.improcess.processors.fiji_macro.processor import _same_grid

    source = _image()
    out = steps.MacroStepOutput(data=np.zeros((24, 32), np.uint8), axis_labels=["Y", "X"], axis_scales=[0.2, 0.1],
                                scale_unit="um", channel_names=None, in_place=True, return_value=None, log="")
    keeps, why = _same_grid(source, out)
    assert not keeps and "Y scale changed" in why


# -- environment extras and the panel ---------------------------------------------------------------

def test_the_environment_is_flattened_so_a_drift_line_names_one_thing():
    from imswitch.improcess._test.fiji_fake_host import fake_environment

    extra = steps.environment_extra(fake_environment())
    assert extra["fiji.ij1"] == FAKE_IJ1 and extra["fiji.ij_jar"] == f"ij-{FAKE_IJ1}.jar"
    assert all(key.startswith("fiji.") for key in extra)


def test_the_panel_holds_the_role_model_and_hands_over_the_exact_text(qtbot):
    from qtpy import QtWidgets

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    widget = FijiMacroProcessor().make_param_widget(parent)
    assert widget.get_values() == FijiMacroProcessor.default_params()
    widget.set_values({"macro": 'run("Invert");\r\n', "args": "x", "timeout_s": 5})
    assert widget.get_values() == {"macro": 'run("Invert");\n', "args": "x", "timeout_s": 5}
    button = next(b for b in widget.findChildren(QtWidgets.QPushButton) if b.text() == "Example")
    button.click()
    assert widget.get_values()["macro"] == ROLE_MODEL_MACRO


def test_the_package_exports_the_processor():
    assert fiji_macro.FijiMacroProcessor is FijiMacroProcessor
