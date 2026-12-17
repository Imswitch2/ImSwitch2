"""Macros and the environment manifest over the Fiji link (no Java).

The protocol's two new requests (``run_macro``, ``environment``), the
host's pure helpers behind them, the session's headless mode and request
timeout, and the fake host's macro interpreter that the processor tests rely
on. What only a real Fiji can show is in ``test_fiji_macro_real.py``.
"""

from __future__ import annotations

import gzip
import hashlib
import time

import numpy as np
import pytest
from scipy.ndimage import median_filter

from imswitch.improcess._test.fiji_fake_host import FAKE_IJ1, fake_environment
from imswitch.improcess._test.fiji_fake_macro import FakeMacroRun, imagej_circular_kernel
from imswitch.improcess.fiji import host
from imswitch.improcess.fiji.convert import plan_send
from imswitch.improcess.fiji.protocol import (
    MACRO_ERROR_PREFIX, PROTOCOL_VERSION, REQUEST_TIMEOUTS_S, Environment, FijiLinkError, HostError,
    HostLaunchConfig, MacroError, MacroRun, PingInfo, ProtocolError, Reply, RunMacro, check_ping,
    raise_for_reply, request_from_dict,
)
from imswitch.improcess.fiji.session import FijiDied, FijiRequestTimeout, FijiSession
from imswitch.improcess.model.array_result import ArrayProcessingResult

FAKE = "imswitch.improcess._test.fiji_fake_host"
SHORT_STOP_S = 0.5
#: Bound for the hung-macro test: long enough for a healthy fake to answer, short for a test.
SHORT_REQUEST_S = 1.0


# -- protocol ----------------------------------------------------------------------

def test_run_macro_and_environment_round_trip_through_the_validator():
    request = RunMacro(-3, 'run("Invert");', "a=1")
    assert request_from_dict(request.to_dict()) == request
    assert request_from_dict({"op": "run_macro", "image_id": -3, "macro": "x"}).args == ""
    assert isinstance(request_from_dict(Environment().to_dict()), Environment)
    with pytest.raises(ProtocolError, match="image_id"):
        request_from_dict({"op": "run_macro", "image_id": "a", "macro": "x"})


def test_a_macro_reply_is_validated():
    run = MacroRun(output_id=-1, new_ids=[-2], return_value=None, log="hi\n")
    assert MacroRun.from_dict(run.to_dict()) == run
    with pytest.raises(ProtocolError):
        MacroRun.from_dict({"output_id": -1, "new_ids": ["x"], "log": ""})
    with pytest.raises(ProtocolError):
        MacroRun.from_dict({"output_id": -1, "new_ids": [], "return_value": 3, "log": ""})


def test_a_failed_macro_comes_back_as_a_macro_error_and_any_other_failure_as_a_host_error():
    with pytest.raises(MacroError, match='^Unrecognized command: "Foo"$'):
        raise_for_reply(Reply(False, error=MACRO_ERROR_PREFIX + 'Unrecognized command: "Foo"').to_dict())
    with pytest.raises(HostError) as excinfo:
        raise_for_reply(Reply(False, error="KeyError: no open image").to_dict())
    assert not isinstance(excinfo.value, MacroError)


def test_only_the_macro_request_is_bounded_by_default():
    assert REQUEST_TIMEOUTS_S == {"run_macro": 600.0}


def test_a_headless_host_is_accepted_only_where_asked_for():
    info = PingInfo(protocol=PROTOCOL_VERSION, imagej="2", ij1="1.54", java="21", headless=True, pid=1,
                    max_heap_mb=1)
    with pytest.raises(ProtocolError, match="headless"):
        check_ping(info)
    check_ping(info, allow_headless=True)


# -- host helpers --------------------------------------------------------------------

def _environ(**over):
    base = {"FIJI_DIR": "/f", "JAVA_HOME": "/j", "IMSWITCH_FIJI_JAVA_FETCH": "auto",
            "IMSWITCH_FIJI_CLASSPATH": "/x/a.jar", "IMSWITCH_FIJI_ADDR": "127.0.0.1:5555"}
    base.update(over)
    return base


def test_the_host_mode_defaults_to_gui_and_an_unknown_mode_is_refused():
    assert host.parse_env(_environ()).mode == "gui"
    assert host.parse_env(_environ(IMSWITCH_FIJI_MODE="headless")).mode == "headless"
    with pytest.raises(host.HostConfigError, match="IMSWITCH_FIJI_MODE"):
        host.parse_env(_environ(IMSWITCH_FIJI_MODE="batch"))


DB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<pluginRecords>
 <update-site name="ImageJ" url="https://update.imagej.net/" official="true" timestamp="20240923172003"/>
 <update-site name="Fiji" url="https://update.fiji.sc/" official="true" timestamp="20241001120000"/>
 <disabled-update-site name="BAR" url="https://sites.imagej.net/Tiago/" timestamp="20230101000000"/>
 <plugin filename="jars/ij-1.54f.jar"><version checksum="abc" timestamp="1"/></plugin>
 <update-site name="after-the-plugins" url="https://never.read/"/>
</pluginRecords>
"""


def test_update_sites_are_read_from_the_head_of_db_xml_gz(tmp_path):
    with gzip.open(tmp_path / "db.xml.gz", "wb") as stream:
        stream.write(DB_XML)
    sites = host.read_update_sites(str(tmp_path))
    assert [(s["name"], s["url"], s["timestamp"], s["active"]) for s in sites] == [
        ("ImageJ", "https://update.imagej.net/", "20240923172003", "true"),
        ("Fiji", "https://update.fiji.sc/", "20241001120000", "true"),
        ("BAR", "https://sites.imagej.net/Tiago/", "20230101000000", "false"),
    ]


def test_a_missing_or_broken_db_xml_gz_gives_no_update_sites(tmp_path):
    assert host.read_update_sites(str(tmp_path)) == []
    (tmp_path / "db.xml.gz").write_bytes(b"not gzip")
    assert host.read_update_sites(str(tmp_path)) == []


def test_a_file_digest_is_its_sha256(tmp_path):
    path = tmp_path / "ij-1.54f.jar"
    path.write_bytes(b"jar bytes")
    assert host.sha256_file(str(path)) == "sha256:" + hashlib.sha256(b"jar bytes").hexdigest()
    assert host.sha256_file(str(tmp_path / "missing.jar")) is None


def test_host_package_versions_name_every_bridge_package():
    versions = host.host_package_versions()
    assert set(versions) == {"pyimagej", "scyjava", "jpype1", "imglyb"}
    assert host.host_package_versions(("surely-not-installed-xyz",)) == {"surely-not-installed-xyz": None}


# -- the fake's macro interpreter ----------------------------------------------------------

def test_the_median_kernel_is_imagejs_circular_one():
    assert imagej_circular_kernel(1).all() and imagej_circular_kernel(1).shape == (3, 3)
    radius2 = imagej_circular_kernel(2)
    assert radius2.shape == (5, 5) and radius2.sum() == 21 and not radius2[0, 0]
    assert imagej_circular_kernel(1.5).sum() == imagej_circular_kernel(1.75).sum()


def _tzcyx(plane):
    return np.asarray(plane)[None, None, None]


def test_the_fake_runs_the_whitelist_against_numpy():
    rng = np.random.default_rng(0)
    plane = rng.integers(0, 400, (16, 20)).astype(np.uint16)
    run = FakeMacroRun(_tzcyx(plane))
    run.run('run("Median...", "radius=1");\nsetThreshold(100, 65535);\n'
            'run("Convert to Mask", "background=Dark black");\nprint("done");')
    expected = np.where(median_filter(plane, size=3, mode="nearest") >= 100, 255, 0).astype(np.uint8)
    assert run.data.dtype == np.uint8 and np.array_equal(run.data[0, 0, 0], expected)
    assert run.log == ["done"]


def test_the_fake_inverts_and_adds_with_imagejs_saturation():
    data = _tzcyx(np.array([[0, 10, 250]], np.uint8))
    run = FakeMacroRun(data)
    run.run('run("Invert", "stack"); run("Add...", "value=20 stack");')
    assert run.data[0, 0, 0].tolist() == [[255, 255, 25]]
    assert data[0, 0, 0].tolist() == [[0, 10, 250]]        # the caller's array is not changed


def test_without_stack_only_the_first_plane_changes():
    data = np.zeros((2, 1, 1, 2, 2), np.uint8)
    run = FakeMacroRun(data)
    run.run('run("Add...", "value=5");')
    assert run.data[0].max() == 5 and run.data[1].max() == 0


@pytest.mark.parametrize("macro, message", [
    ('run("Gaussian Blur...", "sigma=2");', 'Unrecognized command: "Gaussian Blur..."'),
    ("x = 1;", "not modelled"),
    ('run("Convert to Mask");', "setThreshold"),
    ('setThreshold(1, 2); run("Convert to Mask");', "black-background"),
])
def test_anything_outside_the_whitelist_is_a_macro_error(macro, message):
    with pytest.raises(MacroError, match=message):
        FakeMacroRun(np.zeros((1, 1, 1, 2, 2), np.uint16)).run(macro)


# -- the session ---------------------------------------------------------------------

@pytest.fixture
def make(tmp_path):
    made = []
    config = HostLaunchConfig(fiji_dir=tmp_path, java_home=tmp_path, max_heap_mb=64, classpath_jars=())

    def build(scenario: str = "", *, headless: bool = True) -> FijiSession:
        session = FijiSession(config, host_module=FAKE, temp_root=tmp_path, headless=headless,
                              extra_env={"IMSWITCH_FIJI_FAKE": scenario}, startup_timeout_s=60.0)
        made.append(session)
        return session

    yield build
    for session in made:
        session.stop(timeout_s=SHORT_STOP_S)
        assert session.process is None or session.process.poll() is not None


def _image(data):
    return ArrayProcessingResult("img", data, ["Y", "X"], axis_scales=[0.5, 0.5], scale_unit="um")


def test_a_headless_session_runs_a_macro_and_returns_its_output_and_log(make):
    session = make()
    session.start()
    assert session.ping_info.headless
    image_id = session.send(plan_send(_image(np.array([[0, 100], [200, 255]], np.uint8))))
    run = session.run_macro(image_id, 'run("Invert"); print("inverted");')
    assert run.output_id == image_id and run.new_ids == [] and run.log == "inverted\n"
    data, _desc = session.fetch(run.output_id)
    assert data[0, 0, 0].tolist() == [[255, 155], [55, 0]]


def test_a_failing_macro_is_a_macro_error_and_the_session_stays_ready(make):
    session = make()
    session.start()
    image_id = session.send(plan_send(_image(np.zeros((2, 2), np.uint8))))
    with pytest.raises(MacroError, match="Unrecognized command"):
        session.run_macro(image_id, 'run("No Such Command");')
    assert session.state == "ready"
    assert session.run_macro(image_id, 'run("Invert");').output_id == image_id


def test_a_hung_macro_is_stopped_at_its_bound_and_the_next_start_is_fresh(make):
    session = make("hang_on_macro")
    session.start()
    image_id = session.send(plan_send(_image(np.zeros((2, 2), np.uint8))))
    started = time.monotonic()
    with pytest.raises(FijiRequestTimeout, match="did not answer 'run_macro' within 1 s") as excinfo:
        session.run_macro(image_id, 'run("Invert");', timeout_s=SHORT_REQUEST_S)
    assert isinstance(excinfo.value, FijiDied)
    assert time.monotonic() - started < SHORT_REQUEST_S + 15.0
    assert session.state == "dead" and session.process.poll() is not None
    session.start()
    assert session.state == "ready" and session.sent == {}


def test_the_environment_is_asked_once_per_host(make, monkeypatch):
    session = make("ij1=1.54g")
    session.start()
    calls = []
    original = session.request
    monkeypatch.setattr(session, "request", lambda message, *a: calls.append(message.op) or original(message, *a))
    first = session.environment()
    assert session.environment() == first and calls == ["environment"]
    assert first["ij1"] == "1.54g" and first["headless"] is True
    assert first == fake_environment("1.54g", fiji_dir=first["fiji_dir"], headless=True)
    assert FAKE_IJ1 != "1.54g"


def test_the_users_gui_fiji_never_runs_a_macro(make):
    session = make(headless=False)
    session.start()
    image_id = session.send(plan_send(_image(np.zeros((2, 2), np.uint8))))
    with pytest.raises(FijiLinkError, match="headless Fiji host only"):
        session.run_macro(image_id, 'run("Invert");')
    with pytest.raises(HostError, match="headless Fiji host only"):
        # and the host refuses it as well, should a caller go round the session
        session.request(RunMacro(image_id, 'run("Invert");'))
