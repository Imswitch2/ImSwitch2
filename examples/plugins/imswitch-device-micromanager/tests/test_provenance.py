"""The provenance helpers (``_provenance``) on the real core and on files; the recording end to end is in
``test_role_model_demo.py``."""
import hashlib
import json

import pytest

from imswitch_device_micromanager import _provenance
from imswitch_device_micromanager._core import MMCoreHost
from mm_helpers import DEMO_CONFIG, start


def test_find_adapter_library_needs_the_dot_and_follows_the_search_order(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir(), second.mkdir()
    (first / "libmmgr_dal_DemoCameraExtra.so.0").write_bytes(b"x")          # a longer name is not DemoCamera
    (second / "libmmgr_dal_DemoCamera.so.0").write_bytes(b"y")
    (second / "mmgr_dal_Win.dll").write_bytes(b"z")
    assert _provenance.find_adapter_library([first, second], "DemoCamera") == second / "libmmgr_dal_DemoCamera.so.0"
    assert _provenance.find_adapter_library([first, second], "Win") == second / "mmgr_dal_Win.dll"
    assert _provenance.find_adapter_library([first, second], "Nope") is None
    assert _provenance.find_adapter_library([tmp_path / "missing"], "DemoCamera") is None


def test_file_sha256_is_the_hash_of_the_bytes_and_unknown_when_unreadable(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"abc")
    assert _provenance.file_sha256(path) == hashlib.sha256(b"abc").hexdigest()
    path.write_bytes(b"abcd")                                                 # the cache follows size and mtime
    assert _provenance.file_sha256(path) == hashlib.sha256(b"abcd").hexdigest()
    assert _provenance.file_sha256(tmp_path / "gone") == _provenance.UNKNOWN


@pytest.fixture
def host(adapter_dir):
    h = MMCoreHost("prov", config_file=DEMO_CONFIG, adapter_paths=(adapter_dir,), allow_startup_motion=True)
    h.connect()
    try:
        yield h
    finally:
        h.shutdown()


def test_the_provenance_of_a_device_names_library_device_description_and_files(host):
    attrs = _provenance.provenance(host, "Z")
    assert (attrs["MM adapter library"], attrs["MM device name"]) == ("DemoCamera", "DStage")
    assert attrs["MM device description"] and attrs["MM adapter library sha256"] != _provenance.UNKNOWN
    assert attrs["MM cfg sha256"] == host.config_sha256 and attrs["MM cfg path"] == host.config_path
    assert "MM system state" not in attrs                                      # only where asked for


def test_pre_init_properties_are_listed_with_their_values(host):
    assert json.loads(_provenance.provenance(host, "LED")["MM pre-init properties"]) == {"Number of positions": "10"}


def test_a_device_without_a_cfg_says_none_and_an_unloaded_label_says_unknown(adapter_dir):
    h = MMCoreHost("inline", adapter_paths=(adapter_dir,))
    h.connect()
    try:
        h.load_device("Cam", "DemoCamera", "DCam")
        attrs = _provenance.provenance(h, "Cam")
        assert attrs["MM cfg path"] == attrs["MM cfg sha256"] == _provenance.NONE
        assert attrs["MM adapter library"] == "DemoCamera"
        ghost = _provenance.provenance(h, "NoSuchLabel")
        assert ghost["MM adapter library"] == ghost["MM adapter library sha256"] == _provenance.UNKNOWN
    finally:
        h.shutdown()


def test_a_hub_that_is_not_connected_gives_one_honest_entry_and_never_raises(adapter_dir):
    h = MMCoreHost("down", adapter_paths=(adapter_dir,))
    assert list(_provenance.provenance(h, "Camera")) == ["MM provenance"]


def test_the_system_state_is_compact_json_of_every_device_and_not_re_read_while_streaming(host):
    from mm_helpers import make_demo_cameras

    make_demo_cameras(host)
    attrs = _provenance.provenance(host, "Camera", system_state=True)
    state = json.loads(attrs["MM system state"])
    assert state["Camera"]["PixelType"] == "16bit"
    assert attrs["MM system state"] == json.dumps(state, sort_keys=True, separators=(",", ":"))      # compact
    assert start(host, "Camera")
    try:
        host.call("setProperty", "Camera", "Gain", 3)                         # changes while a stream runs ...
        during = _provenance.provenance(host, "Camera", system_state=True)
        assert during["MM system state"] == attrs["MM system state"]            # ... the snapshot is not re-read
        assert during["MM system state captured"] == attrs["MM system state captured"]
    finally:
        host.stop_stream("Camera")
    after = json.loads(_provenance.provenance(host, "Camera", system_state=True)["MM system state"])
    assert after["Camera"]["Gain"] == "3"
