"""The software a step ran with, and whether its data are the same."""

import numpy as np

from imswitch.imcommon.model import tool_environment as env


def test_a_manifest_names_the_installed_version_and_says_when_one_is_missing():
    manifest = env.environment_manifest(["numpy", "no-such-distribution-xyz"], extra={"solver": "CBC"})
    assert manifest["packages"]["numpy"] == np.__version__
    assert manifest["packages"]["no-such-distribution-xyz"] is None
    assert manifest["extra"] == {"solver": "CBC"}
    assert manifest["python"] and manifest["format"] == env.MANIFEST_FORMAT


def test_drift_names_changed_packages_python_minor_and_extras_only():
    then = {"python": "3.12.1", "packages": {"ultrack": "0.8.0", "numpy": "2.1.0"}, "extra": {"solver": "CBC"},
            "imswitch": "0.4.0"}
    now = {"python": "3.12.7", "packages": {"ultrack": "0.9.0", "numpy": "2.1.0"}, "extra": {"solver": "Gurobi"},
           "imswitch": "0.5.0"}
    lines = env.environment_drift(then, now)
    assert lines == ["ultrack: 0.8.0 then, 0.9.0 now", "solver: 'CBC' then, 'Gurobi' now"]
    assert "Python: 3.12.1 then, 3.13.0 now" in env.environment_drift(then, {**now, "python": "3.13.0"})
    assert env.environment_drift(None, now) == []


def test_drift_says_when_a_package_is_gone():
    lines = env.environment_drift({"packages": {"ultrack": "0.8.0"}}, {"packages": {"ultrack": None}})
    assert lines == ["ultrack: 0.8.0 then, not installed now"]


def test_equal_data_have_equal_digests_and_type_or_shape_tell_them_apart():
    a = np.arange(24, dtype=np.uint16).reshape(2, 3, 4)
    assert env.array_digest(a) == env.array_digest(a.copy())
    assert env.array_digest(a) != env.array_digest(a.astype(np.int32))
    assert env.array_digest(a) != env.array_digest(a.reshape(4, 3, 2))
    b = a.copy()
    b[1, 2, 3] += 1
    assert env.array_digest(a) != env.array_digest(b)


def test_a_view_hashes_like_its_contiguous_copy(monkeypatch):
    monkeypatch.setattr(env, "_DIGEST_BLOCK_BYTES", 8)       # force several blocks
    a = np.arange(60, dtype=np.float32).reshape(6, 10)[:, ::2]
    assert not a.flags.c_contiguous
    assert env.array_digest(a) == env.array_digest(np.ascontiguousarray(a))


def test_something_that_is_not_an_array_has_no_digest():
    assert env.array_digest(np.array([object(), 1], dtype=object)) is None


def test_datetimes_have_a_digest_too():
    stamps = np.array(["2026-12-17T12:00", "2026-12-17T12:01"], dtype="datetime64[s]")
    assert env.array_digest(stamps).startswith("sha256:")
    assert env.array_digest(stamps) != env.array_digest(stamps.astype("datetime64[ms]"))
