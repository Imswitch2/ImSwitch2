"""The provenance helpers (``_provenance``) on the real core and on files; the recording end to end is in
``test_role_model_demo.py``."""
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from imswitch_device_micromanager import _provenance
from imswitch_device_micromanager._core import MMCoreHost
from mm_helpers import DEMO_CONFIG, start


def test_find_adapter_library_takes_exact_names_only_in_search_order(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir(), second.mkdir()
    (first / "libmmgr_dal_DemoCameraExtra.so.0").write_bytes(b"x")          # a longer name is not DemoCamera
    for decoy in ("libmmgr_dal_DemoCamera.old", "libmmgr_dal_DemoCamera.so", "libmmgr_dal_DemoCamera.so.0.bak",
                  "libmmgr_dal_DemoCamera"):
        (first / decoy).write_bytes(b"decoy")                               # the reviewer's neighbours: none is the library
    (second / "libmmgr_dal_DemoCamera.so.0").write_bytes(b"y")
    (second / "mmgr_dal_Win.dll").write_bytes(b"z")
    (second / "libmmgr_dal_Mac").write_bytes(b"m")
    assert _provenance.find_adapter_library([first, second], "DemoCamera", "linux") == second / "libmmgr_dal_DemoCamera.so.0"
    assert _provenance.find_adapter_library([first, second], "Win", "win32") == second / "mmgr_dal_Win.dll"
    assert _provenance.find_adapter_library([first, second], "Win", "linux") is None      # not a Linux name
    assert _provenance.find_adapter_library([first, second], "Mac", "darwin") == second / "libmmgr_dal_Mac"
    assert _provenance.find_adapter_library([first, second], "DemoCamera", "darwin") == first / "libmmgr_dal_DemoCamera"
    assert _provenance.find_adapter_library([first, second], "Nope", "linux") is None
    assert _provenance.find_adapter_library([tmp_path / "missing"], "DemoCamera", "linux") is None


def test_sha256_of_file_is_the_hash_of_the_bytes_read_now_and_unknown_when_unreadable(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"abc")
    assert _provenance.sha256_of_file(path) == hashlib.sha256(b"abc").hexdigest()
    path.write_bytes(b"abcd")                                                 # no cache: it is read again
    assert _provenance.sha256_of_file(path) == hashlib.sha256(b"abcd").hexdigest()
    assert _provenance.sha256_of_file(tmp_path / "gone") == _provenance.UNKNOWN


def test_identify_says_unknown_with_the_reason_instead_of_guessing(tmp_path):
    lib = tmp_path / "libmmgr_dal_Foo.so.0"
    lib.write_bytes(b"lib")
    ok = _provenance.identify_adapter_file([tmp_path], "Foo", platform="linux", mapped=[str(lib)])
    assert ok["path"] == str(lib) and ok["sha256"] == hashlib.sha256(b"lib").hexdigest()
    assert "confirmed in /proc/self/maps" in ok["identified by"]
    other = _provenance.identify_adapter_file([tmp_path], "Foo", platform="linux", mapped=["/elsewhere/libmmgr_dal_Foo.so.0"])
    assert other["path"] == other["sha256"] == _provenance.UNKNOWN and "is not what is mapped" in other["identified by"]
    unmapped = _provenance.identify_adapter_file([tmp_path], "Foo", platform="linux", mapped=[])
    assert unmapped["sha256"] == _provenance.UNKNOWN and "no mmgr_dal_Foo file is mapped" in unmapped["identified by"]
    missing = _provenance.identify_adapter_file([tmp_path], "Bar", platform="linux", mapped=[])
    assert missing["path"] == _provenance.UNKNOWN and "no file named libmmgr_dal_Bar.so.0" in missing["identified by"]
    unchecked = _provenance.identify_adapter_file([tmp_path], "Foo", platform="darwin", mapped=None)     # no maps off Linux
    assert unchecked["path"] == _provenance.UNKNOWN                              # darwin names: this folder has the .so.0 only
    off_linux = tmp_path / "libmmgr_dal_Foo"
    off_linux.write_bytes(b"mac")
    assert _provenance.identify_adapter_file([tmp_path], "Foo", platform="darwin")["identified by"] == "adapter search path order"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc/self/maps")
def test_the_file_reported_is_the_one_mmcore_loaded_not_a_neighbour_that_sorts_first(adapter_dir, tmp_path):
    """The reviewer's cex_prov: ``libmmgr_dal_DemoCamera.old`` sorts before ``.so.0`` and was reported and hashed."""
    real = Path(adapter_dir, "libmmgr_dal_DemoCamera.so.0")
    folder = tmp_path / "ad"
    folder.mkdir()
    shutil.copy(real, folder / real.name)
    (folder / "libmmgr_dal_DemoCamera.old").write_bytes(b"old")
    (folder / "libmmgr_dal_DemoCamera.so").write_bytes(b"so")
    h = MMCoreHost("which", adapter_paths=(str(folder),))
    h.connect()
    try:
        h.load_device("Cam", "DemoCamera", "DCam")
        attrs = _provenance.provenance(h, "Cam")
        assert attrs["MM adapter library path"] == str(folder / real.name)
        assert attrs["MM adapter library sha256"] == hashlib.sha256(real.read_bytes()).hexdigest()
        assert "confirmed in /proc/self/maps" in attrs["MM adapter library identified by"]
        assert str(folder / real.name) in [line.split()[-1] for line in open("/proc/self/maps") if "mmgr_dal_DemoCamera" in line]
    finally:
        h.shutdown()


def test_the_adapter_file_is_hashed_once_at_load_and_never_again(adapter_dir, tmp_path):
    real = Path(adapter_dir, "libmmgr_dal_DemoCamera.so.0")
    folder = tmp_path / "ad"
    folder.mkdir()
    shutil.copy(real, folder / real.name)
    expected = hashlib.sha256(real.read_bytes()).hexdigest()
    h = MMCoreHost("once", adapter_paths=(str(folder),))
    h.connect()
    try:
        h.load_device("Cam", "DemoCamera", "DCam")
        (folder / real.name).unlink()                                           # replaced after load ...
        (folder / real.name).write_bytes(b"a different file")
        attrs = _provenance.provenance(h, "Cam")
        assert attrs["MM adapter library sha256"] == expected                  # ... the record is the load-time one
        assert attrs["MM adapter library path"] == str(folder / real.name)
    finally:
        h.shutdown()


def test_a_library_that_was_not_recorded_is_unknown_with_the_reason(adapter_dir):
    h = MMCoreHost("norecord", adapter_paths=(adapter_dir,))
    h.connect()
    try:
        h.load_device("Cam", "DemoCamera", "DCam")
        h.adapter_files.clear()
        attrs = _provenance.provenance(h, "Cam")
        assert attrs["MM adapter library sha256"] == _provenance.UNKNOWN
        assert "was not recorded when it was loaded" in attrs["MM adapter library identified by"]
    finally:
        h.shutdown()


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


def test_the_system_state_is_the_core_cache_and_no_device_is_asked_even_while_streaming(host):
    from mm_helpers import RecordingCore, make_demo_cameras

    make_demo_cameras(host)
    recording = RecordingCore(host.core, names=("getSystemState", "getSystemStateCache", "updateSystemStateCache"))
    host._core = recording
    try:
        attrs = _provenance.provenance(host, "Camera", system_state=True)
        state = json.loads(attrs["MM system state"])
        assert state["Camera"]["PixelType"] == "16bit"
        assert attrs["MM system state"] == json.dumps(state, sort_keys=True, separators=(",", ":"))      # compact
        assert attrs["MM system state source"] == "cache" and attrs["MM system state captured"].endswith("Z")
        assert "Stage and XYStage Position entries are cached values" in attrs["MM system state note"]
        assert start(host, "Camera")
        try:
            during = _provenance.provenance(host, "Camera", system_state=True)
            assert json.loads(during["MM system state"])["Camera"]["PixelType"] == "16bit"
        finally:
            host.stop_stream("Camera")
        names = [name for name, _ in recording.sent]
        assert names and set(names) == {"getSystemStateCache"}                    # never getSystemState / an update
    finally:
        host._core = recording._real


def test_cached_stage_positions_are_labelled_as_cached_not_presented_as_live(host):
    host.core.setPosition("Z", 12.0)
    attrs = _provenance.provenance(host, "Camera", system_state=True)
    assert json.loads(attrs["MM system state"])["Z"]["Position"] != "12.0000"       # MMCore's cache keeps the old value
    assert "cached values, not the position now" in attrs["MM system state note"]


def test_a_mapped_file_that_was_deleted_or_replaced_is_not_a_confirmation(tmp_path):
    """/proc/self/maps names an unlinked or replaced file ``<path> (deleted)``: what runs is not what is on disk."""
    lib = tmp_path / "libmmgr_dal_Foo.so.0"
    lib.write_bytes(b"new bytes")
    gone = _provenance.identify_adapter_file([tmp_path], "Foo", platform="linux", mapped=[f"{lib} (deleted)"])
    assert gone["path"] == gone["sha256"] == _provenance.UNKNOWN
    assert "deleted or replaced on disk after it was loaded" in gone["identified by"]
    both = _provenance.identify_adapter_file([tmp_path], "Foo", platform="linux", mapped=[f"{lib} (deleted)", str(lib)])
    assert both["sha256"] == hashlib.sha256(b"new bytes").hexdigest()          # a live mapping of the same file is fine


def test_pre_init_properties_are_read_from_the_cache_without_asking_the_device(host):
    class NoLiveReads:
        """The real core, but a live ``getProperty`` is an error."""

        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            if name == "getProperty":
                raise AssertionError("a live property read")
            return getattr(self._real, name)

    real = host._core
    host._core = NoLiveReads(real)
    try:
        attrs = _provenance.provenance(host, "LED")
    finally:
        host._core = real
    assert json.loads(attrs["MM pre-init properties"]) == {"Number of positions": "10"}


def test_the_maps_reader_keeps_the_deleted_marker(monkeypatch, tmp_path):
    import io
    text = ("7f00-7f01 r-xp 00000000 08:01 1 /x/libmmgr_dal_Foo.so.0 (deleted)\n"
            "7f02-7f03 r-xp 00000000 08:01 2 /y/libmmgr_dal_Foo.so.0\n")
    monkeypatch.setattr(_provenance, "open", lambda *a, **k: io.StringIO(text), raising=False)
    assert _provenance.mapped_adapter_files("Foo") == ["/x/libmmgr_dal_Foo.so.0 (deleted)", "/y/libmmgr_dal_Foo.so.0"]
