"""Storage profiles (``imswitch/imcontrol/model/storage_profiles.py``), Qt-free.

The contract: a profile says how image data is compressed and chunked; the
built-in ``Default`` maps to *exactly* the arguments the storers used before
profiles existed (pinned below as literals, so changing today's defaults is a
visible decision); a codec that a format or an installation cannot write is
refused with the reason, never replaced; a broken user file never crashes.
"""
import json
import os
import sys

import numpy as np
import pytest

from imswitch.imcontrol.model import storage_profiles as sp
from imswitch.imcontrol.model.storage_profiles import (
    BUILTIN_PROFILES, StorageProfile, StorageProfileError,
)

DEFAULT = sp.builtin_profile("Default")


def _no_module(monkeypatch, name):
    """Make ``import name`` fail, as on an installation without it."""
    monkeypatch.setitem(sys.modules, name, None)


# -- built-ins ---------------------------------------------------------------

def test_builtin_profiles_are_the_five_named_ones_default_first():
    assert [p.name for p in BUILTIN_PROFILES] == [
        "Default", "Uncompressed", "Fast (lz4)", "Small (zstd)", "Compatible (gzip)"]
    assert BUILTIN_PROFILES[0] is sp.DEFAULT_PROFILE
    assert DEFAULT.codec == "default"
    assert all(p.description for p in BUILTIN_PROFILES)


def test_builtin_lookup_ignores_case_and_unknown_is_none():
    assert sp.builtin_profile("compatible (GZIP)").name == "Compatible (gzip)"
    assert sp.builtin_profile("nope") is None


# -- validation --------------------------------------------------------------

@pytest.mark.parametrize("kwargs, fragment", [
    (dict(codec="brotli"), "codec 'brotli' is not one of"),
    (dict(codec="gzip", level=10), "outside 0..9"),
    (dict(codec="zstd", level=0), "outside 1..22"),
    (dict(codec="lzf", level=1), "has no level"),
    (dict(codec="gzip", level=True), "whole number"),
    (dict(codec="gzip", level="4"), "whole number"),
    (dict(codec="none", shuffle=True), "shuffle needs a codec"),
    (dict(shuffle="yes"), "shuffle must be true, false or empty"),
    (dict(chunk_frames=0), "chunk_frames must be a whole number"),
    (dict(chunk_bytes=-5), "chunk_bytes must be a whole number"),
    (dict(chunk_frames=2.5), "chunk_frames must be a whole number"),
    (dict(dtype="uint8"), "not supported yet"),
    (dict(dtype="float32"), "not supported yet"),
])
def test_invalid_profile_is_refused_with_the_reason(kwargs, fragment):
    with pytest.raises(StorageProfileError, match=fragment):
        StorageProfile(name="x", **kwargs)


@pytest.mark.parametrize("name", ["", "   ", " padded ", "a" * 65, "tab\there"])
def test_invalid_names_are_refused(name):
    with pytest.raises(StorageProfileError):
        StorageProfile(name=name)


def test_profile_is_frozen():
    with pytest.raises(Exception):
        DEFAULT.codec = "gzip"


def test_from_dict_refuses_unknown_fields_instead_of_dropping_them():
    with pytest.raises(StorageProfileError, match="unknown field.*levle"):
        StorageProfile.from_dict({"name": "x", "codec": "gzip", "levle": 3})
    with pytest.raises(StorageProfileError, match="no .*name"):
        StorageProfile.from_dict({"codec": "gzip"})
    with pytest.raises(StorageProfileError, match="JSON object"):
        StorageProfile.from_dict(["gzip"])


def test_to_json_round_trips_through_from_dict():
    profile = StorageProfile("mine", "zstd", level=5, shuffle=True, chunk_frames=4,
                             description="d")
    assert StorageProfile.from_dict(json.loads(profile.to_json())) == profile
    assert set(json.loads(profile.to_json())) == {
        "name", "codec", "level", "shuffle", "chunk_frames", "chunk_bytes", "dtype",
        "description"}


# -- chunk rule --------------------------------------------------------------

def test_default_chunk_frames_is_todays_rule():
    assert sp.TARGET_CHUNK_BYTES == 4 * 1024 * 1024
    assert sp.MAX_CHUNK_FRAMES == 32
    assert sp.default_chunk_frames(np.uint16, (64, 64)) == 32
    assert sp.default_chunk_frames(np.uint16, (1024, 1024)) == 2
    assert sp.default_chunk_frames(np.uint16, (2048, 2048)) == 1
    assert sp.default_chunk_frames(np.float32, (4, 128, 512, 512)) == 1
    assert sp.default_chunk_frames(np.uint16, ()) == 32
    assert sp.default_chunk_frames(np.uint16, (0, 4)) == 1


# -- Default == today, as literals -------------------------------------------

def test_default_hdf5_stream_is_gzip_shuffle_and_computed_chunks():
    assert sp.hdf5_dataset_kwargs(DEFAULT, np.uint16, (64, 64)) == {
        "compression": "gzip", "shuffle": True, "chunks": (32, 64, 64)}
    assert sp.hdf5_dataset_kwargs(DEFAULT, np.uint16, (2048, 2048)) == {
        "compression": "gzip", "shuffle": True, "chunks": (1, 2048, 2048)}


def test_default_hdf5_snapshot_is_one_frame_per_chunk():
    assert sp.hdf5_dataset_kwargs(DEFAULT, np.uint16, (64, 64), n_frames=1) == {
        "compression": "gzip", "shuffle": True, "chunks": (1, 64, 64)}
    assert sp.hdf5_dataset_kwargs(DEFAULT, np.uint16, (64, 64), n_frames=9)["chunks"] == (1, 64, 64)


def test_default_hdf5_in_ram_mode_is_uncompressed():
    assert sp.hdf5_dataset_kwargs(DEFAULT, np.uint16, (64, 64), ram=True) == {
        "compression": None, "shuffle": False, "chunks": (32, 64, 64)}


def test_default_zarr_passes_no_compressor_at_all():
    assert sp.zarr_array_kwargs(DEFAULT, np.uint16, (64, 64)) == {"chunks": (32, 64, 64)}
    assert sp.zarr_array_kwargs(DEFAULT, np.uint16, (64, 64), n_frames=1) == {
        "chunks": (1, 64, 64)}


def test_default_tiff_is_uncompressed():
    assert sp.tiff_write_kwargs(DEFAULT) == {}


# -- mapping per format ------------------------------------------------------

def test_uncompressed_maps_to_no_compression_everywhere():
    profile = sp.builtin_profile("Uncompressed")
    assert sp.hdf5_dataset_kwargs(profile, np.uint16, (8, 8)) == {
        "compression": None, "shuffle": False, "chunks": (32, 8, 8)}
    assert sp.tiff_write_kwargs(profile) == {}
    zkw = sp.zarr_array_kwargs(profile, np.uint16, (8, 8))
    key = "compressors" if sp._zarr_major() >= 3 else "compressor"
    assert zkw == {"chunks": (32, 8, 8), key: None}


def test_gzip_family_hdf5_and_tiff():
    compatible = sp.builtin_profile("Compatible (gzip)")
    assert sp.hdf5_dataset_kwargs(compatible, np.uint16, (8, 8)) == {
        "compression": "gzip", "shuffle": True, "chunks": (32, 8, 8)}
    assert sp.tiff_write_kwargs(compatible) == {"compression": "zlib"}
    leveled = StorageProfile("g", "deflate", level=7, shuffle=False)
    assert sp.hdf5_dataset_kwargs(leveled, np.uint16, (8, 8)) == {
        "compression": "gzip", "compression_opts": 7, "shuffle": False,
        "chunks": (32, 8, 8)}
    assert sp.tiff_write_kwargs(leveled) == {
        "compression": "zlib", "compressionargs": {"level": 7}}


def test_lzf_hdf5():
    assert sp.hdf5_dataset_kwargs(StorageProfile("l", "lzf"), np.uint16, (8, 8)) == {
        "compression": "lzf", "shuffle": True, "chunks": (32, 8, 8)}


@pytest.mark.skipif(sp._zarr_major() >= 3, reason="numcodecs objects are the zarr 2 spelling")
def test_zarr2_codecs():
    import numcodecs
    gz = sp.zarr_array_kwargs(sp.builtin_profile("Compatible (gzip)"), np.uint16, (8, 8))
    assert gz["compressor"] == numcodecs.GZip()
    zl = sp.zarr_array_kwargs(StorageProfile("z", "zlib", level=3), np.uint16, (8, 8))
    assert zl["compressor"] == numcodecs.Zlib(level=3)
    lz4 = sp.zarr_array_kwargs(sp.builtin_profile("Fast (lz4)"), np.uint16, (8, 8))["compressor"]
    assert (lz4.cname, lz4.clevel) == ("lz4", 5)
    zstd = sp.zarr_array_kwargs(sp.builtin_profile("Small (zstd)"), np.uint16, (8, 8))["compressor"]
    assert (zstd.cname, zstd.clevel) == ("zstd", 9)
    noshuf = sp.zarr_array_kwargs(
        StorageProfile("s", "lz4", shuffle=False), np.uint16, (8, 8))["compressor"]
    assert noshuf.shuffle == numcodecs.Blosc.NOSHUFFLE


def test_chunk_overrides():
    by_frames = StorageProfile("c", "none", chunk_frames=5)
    assert sp.hdf5_dataset_kwargs(by_frames, np.uint16, (64, 64))["chunks"] == (5, 64, 64)
    # a snapshot cannot have chunks deeper than its data
    assert sp.hdf5_dataset_kwargs(by_frames, np.uint16, (64, 64), n_frames=3)["chunks"] == (3, 64, 64)
    by_bytes = StorageProfile("b", "none", chunk_bytes=2 * 64 * 64 * 2)
    assert sp.hdf5_dataset_kwargs(by_bytes, np.uint16, (64, 64))["chunks"] == (2, 64, 64)
    assert sp.zarr_array_kwargs(by_bytes, np.uint16, (64, 64))["chunks"] == (2, 64, 64)
    assert sp.hdf5_dataset_kwargs(by_bytes, np.uint16, (64, 64), n_frames=1)["chunks"] == (1, 64, 64)


# -- availability: refuse, never fall back -----------------------------------

@pytest.mark.parametrize("name, fmt", [
    ("Fast (lz4)", "HDF5"), ("Small (zstd)", "HDF5")])
def test_hdf5_plugin_codec_is_refused_without_hdf5plugin(monkeypatch, name, fmt):
    _no_module(monkeypatch, "hdf5plugin")
    profile = sp.builtin_profile(name)
    ok, why = sp.availability(profile, fmt)
    assert not ok
    assert "hdf5plugin" in why and "pip install hdf5plugin" in why
    assert name in why
    with pytest.raises(StorageProfileError, match="hdf5plugin"):
        sp.hdf5_dataset_kwargs(profile, np.uint16, (8, 8))


def test_hdf5_gzip_needs_no_plugin(monkeypatch):
    _no_module(monkeypatch, "hdf5plugin")
    assert sp.availability(sp.builtin_profile("Compatible (gzip)"), "HDF5") == (True, "")
    assert sp.availability(DEFAULT, "HDF5") == (True, "")


def test_hdf5_in_ram_mode_needs_no_codec(monkeypatch):
    _no_module(monkeypatch, "hdf5plugin")
    assert sp.availability(sp.builtin_profile("Small (zstd)"), "HDF5", ram=True) == (True, "")


@pytest.mark.parametrize("codec", ["zstd", "lzw"])
def test_tiff_codec_is_refused_without_imagecodecs(monkeypatch, codec):
    _no_module(monkeypatch, "imagecodecs")
    profile = StorageProfile("t", codec)
    ok, why = sp.availability(profile, "TIFF")
    assert not ok and "imagecodecs" in why and "pip install imagecodecs" in why
    with pytest.raises(StorageProfileError, match="imagecodecs"):
        sp.tiff_write_kwargs(profile)


def test_tiff_deflate_needs_no_imagecodecs(monkeypatch):
    _no_module(monkeypatch, "imagecodecs")
    assert sp.availability(sp.builtin_profile("Compatible (gzip)"), "TIFF") == (True, "")


@pytest.mark.parametrize("codec, fmt, fragment", [
    ("lz4", "TIFF", "no LZ4"),
    ("lzf", "TIFF", "no LZF"),
    ("lzw", "HDF5", "no LZW"),
    ("lzf", "ZARR", "no LZF"),
    ("lzw", "ZARR", "no LZW"),
])
def test_codec_a_format_cannot_hold_is_refused(codec, fmt, fragment):
    ok, why = sp.availability(StorageProfile("x", codec), fmt)
    assert not ok and fragment in why


def test_level_a_codec_cannot_take_in_a_format_is_refused():
    ok, why = sp.availability(StorageProfile("x", "zstd", level=15), "ZARR")
    assert not ok and "Blosc" in why
    ok, why = sp.availability(StorageProfile("x", "lz4", level=3), "HDF5")
    assert not ok and "no compression level" in why


def test_unknown_format_is_refused_not_raised():
    ok, why = sp.availability(DEFAULT, "NETCDF")
    assert not ok and "unknown file format" in why


def test_availability_accepts_the_save_format_enum_by_name():
    class SaveFormat:              # the shape of RecordingManager.SaveFormat
        name = "ZARR"
    assert sp.availability(DEFAULT, SaveFormat()) == (True, "")


def test_zarr_blosc_missing_is_refused(monkeypatch):
    import numcodecs.blosc
    monkeypatch.setattr(numcodecs.blosc, "list_compressors", lambda: ("zlib",))
    ok, why = sp.availability(sp.builtin_profile("Fast (lz4)"), "ZARR")
    assert not ok and "Blosc" in why


# -- optional codecs really mapped (only where installed) --------------------

def test_hdf5_zstd_and_lz4_filters_when_hdf5plugin_is_installed():
    hdf5plugin = pytest.importorskip("hdf5plugin")
    zstd = sp.hdf5_dataset_kwargs(sp.builtin_profile("Small (zstd)"), np.uint16, (8, 8))
    assert zstd["compression"] == hdf5plugin.Zstd.filter_id
    assert zstd["compression_opts"] == (9,) and zstd["shuffle"] is True
    lz4 = sp.hdf5_dataset_kwargs(sp.builtin_profile("Fast (lz4)"), np.uint16, (8, 8))
    assert lz4["compression"] == hdf5plugin.LZ4.filter_id


def test_tiff_zstd_and_lzw_when_imagecodecs_is_installed():
    pytest.importorskip("imagecodecs")
    assert sp.tiff_write_kwargs(sp.builtin_profile("Small (zstd)")) == {
        "compression": "zstd", "compressionargs": {"level": 9}}
    assert sp.tiff_write_kwargs(StorageProfile("l", "lzw")) == {"compression": "lzw"}


# -- describe_for: what is actually written ----------------------------------

@pytest.mark.parametrize("profile", BUILTIN_PROFILES, ids=lambda p: p.name)
@pytest.mark.parametrize("fmt", sp.FORMATS)
def test_describe_for_is_json_and_names_format_profile_and_libraries(profile, fmt):
    record = profile.describe_for(fmt, dtype=np.uint16, frame_shape=(64, 64))
    json.dumps(record)
    assert record["profile"] == profile.name and record["format"] == fmt
    assert record["codec"]
    assert record["libraries"][{"HDF5": "h5py", "ZARR": "zarr", "TIFF": "tifffile"}[fmt]]


def test_describe_default_says_what_the_default_is_per_format():
    hdf5 = DEFAULT.describe_for("HDF5", dtype=np.uint16, frame_shape=(64, 64))
    assert (hdf5["codec"], hdf5["shuffle"]) == ("gzip", True)
    assert hdf5["chunking"]["chunk_frames"] == 32
    assert DEFAULT.describe_for("TIFF")["codec"] == "none"
    assert DEFAULT.describe_for("ZARR")["codec"].startswith("library default")


def test_describe_ram_mode_says_uncompressed_and_why():
    record = sp.builtin_profile("Compatible (gzip)").describe_for("HDF5", ram=True)
    assert record["codec"] == "none (RAM mode)"
    assert "uncompressed" in record["notes"][0] and "gzip" in record["notes"][0]


def test_describe_snapshot_chunking_and_ignored_settings():
    profile = StorageProfile("p", "gzip", shuffle=True, chunk_frames=8)
    snap = profile.describe_for("HDF5", dtype=np.uint16, frame_shape=(64, 64), n_frames=2)
    assert snap["chunking"]["chunk_frames"] == 2
    tiff = profile.describe_for("TIFF")
    assert tiff["codec"] == "deflate"
    assert any("shuffle" in item for item in tiff["ignored"])
    assert any("chunk_frames" in item for item in tiff["ignored"])
    assert "chunking" not in tiff


# -- user profiles -----------------------------------------------------------

def test_missing_user_file_is_no_profiles_and_no_problem(tmp_path):
    assert sp.load_user_profiles(str(tmp_path / "none.json")) == ([], [])


def test_user_profiles_round_trip(tmp_path):
    path = str(tmp_path / "config" / "storage_profiles.json")
    mine = [StorageProfile("Lab zstd", "zstd", level=3, shuffle=True, description="ours"),
            StorageProfile("Big chunks", "gzip", level=1, chunk_frames=16)]
    sp.save_user_profiles(path, mine)
    loaded, problems = sp.load_user_profiles(path)
    assert loaded == mine and problems == []
    assert json.load(open(path))["version"] == 1


def test_broken_entries_are_reported_and_skipped_never_fatal(tmp_path):
    path = tmp_path / "storage_profiles.json"
    path.write_text(json.dumps({"version": 1, "profiles": [
        {"name": "good", "codec": "gzip"},
        {"name": "bad codec", "codec": "brotli"},
        {"name": "typo", "codec": "gzip", "levle": 2},
        {"codec": "gzip"},
        "not an object",
        {"name": "Default", "codec": "gzip"},          # shadows a built-in
        {"name": "good", "codec": "none"},             # duplicate
        {"name": "uint8", "dtype": "uint8"},
        {"name": "fine too", "codec": "none"},
    ]}))
    loaded, problems = sp.load_user_profiles(str(path))
    assert [p.name for p in loaded] == ["good", "fine too"]
    assert len(problems) == 7
    joined = "\n".join(problems)
    for fragment in ("brotli", "levle", "no \"name\"", "JSON object", "built-in",
                     "appears twice", "not supported yet"):
        assert fragment in joined


@pytest.mark.parametrize("text", ["", "{", "[]", '{"version": 1}', '{"version": 2, "profiles": []}',
                                  '{"profiles": "x"}', "null"])
def test_unusable_user_file_is_one_problem_not_a_crash(tmp_path, text):
    path = tmp_path / "storage_profiles.json"
    path.write_text(text)
    loaded, problems = sp.load_user_profiles(str(path))
    assert loaded == [] and len(problems) == 1 and str(path) in problems[0]


def test_user_names_may_not_shadow_builtins_on_save(tmp_path):
    path = str(tmp_path / "p.json")
    with pytest.raises(StorageProfileError, match="built-in"):
        sp.save_user_profiles(path, [StorageProfile("DEFAULT", "gzip")])
    with pytest.raises(StorageProfileError, match="twice"):
        sp.save_user_profiles(path, [StorageProfile("a"), StorageProfile("A")])
    assert not os.path.exists(path)


def test_failed_save_leaves_the_old_file_alone(tmp_path):
    path = str(tmp_path / "p.json")
    sp.save_user_profiles(path, [StorageProfile("keep", "none")])
    before = open(path).read()
    with pytest.raises(StorageProfileError):
        sp.save_user_profiles(path, [StorageProfile("ok"), StorageProfile("Uncompressed")])
    assert open(path).read() == before
    assert [f for f in os.listdir(tmp_path)] == ["p.json"]


def test_default_user_profiles_path_is_in_the_config_dir():
    from imswitch.imcommon.model import dirtools
    assert sp.default_user_profiles_path() == os.path.join(
        dirtools.UserFileDirs.Config, "storage_profiles.json")


# -- resolve ------------------------------------------------------------------

def test_resolve_builtin_user_and_empty(tmp_path):
    path = str(tmp_path / "p.json")
    sp.save_user_profiles(path, [StorageProfile("Lab", "lzf")])
    assert sp.resolve_profile("uncompressed", path).codec == "none"
    assert sp.resolve_profile("Lab", path).codec == "lzf"
    assert sp.resolve_profile("", path) is sp.DEFAULT_PROFILE
    assert sp.resolve_profile(None, path) is sp.DEFAULT_PROFILE


def test_resolve_unknown_lists_known_names_and_file_problems(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"version": 1, "profiles": [{"name": "Lost", "codec": "brotli"}]}))
    with pytest.raises(StorageProfileError) as info:
        sp.resolve_profile("Lost", str(path))
    message = str(info.value)
    assert "no storage profile called 'Lost'" in message
    assert "Compatible (gzip)" in message and "brotli" in message


def test_all_profiles_are_builtins_then_user(tmp_path):
    path = str(tmp_path / "p.json")
    sp.save_user_profiles(path, [StorageProfile("Lab", "lzf")])
    profiles, problems = sp.all_profiles(path)
    assert [p.name for p in profiles] == [*(b.name for b in BUILTIN_PROFILES), "Lab"]
    assert problems == []
