"""A corrupt raw file stays visible in the Session list with the reason."""

import os
import time

import h5py
import numpy as np
import pytest

from imswitch.improcess.model.processing_session import ProcessingSession


def _age(path, seconds=60):
    old = time.time() - seconds
    os.utime(path, (old, old))


@pytest.fixture
def session(tmp_path):
    raw, results = tmp_path / "raw", tmp_path / "results"
    raw.mkdir()
    results.mkdir()
    with h5py.File(raw / "good.h5", "w") as f:
        f["data"] = np.zeros((3, 8, 8), np.uint16)
    with h5py.File(raw / "bad.h5", "w") as f:
        f["data"] = np.zeros((50, 64, 64), np.uint16)
    data = (raw / "bad.h5").read_bytes()
    (raw / "bad.h5").write_bytes(data[:100])
    (raw / "junk.tif").write_bytes(b"not a tiff")
    for name in ("bad.h5", "junk.tif"):
        _age(raw / name)
    s = ProcessingSession(raw, results)
    s.refresh()
    return s


def _by_label(s):
    return {d.label: d for d in s.datasets}


def test_corrupt_files_are_listed_with_a_one_line_reason(session):
    by = _by_label(session)
    assert set(by) == {"good.h5", "bad.h5", "junk.tif"}
    for name in ("bad.h5", "junk.tif"):
        d = by[name]
        assert d.acquisition_state == "unreadable"
        assert d.acquisition_detail.startswith("Could not be read: ")
        assert "\n" not in d.acquisition_detail
        assert not d.manual_available
    assert by["good.h5"].acquisition_state == "" and by["good.h5"].manual_available


def test_unreadable_entry_can_be_favourited_excluded_and_saved(session):
    bad = _by_label(session)["bad.h5"]
    session.set_favorite([bad.id], True)
    session.set_auto_process_ignored([bad.id], True)
    session.save_manifest()
    again = ProcessingSession(session.raw_root, session.results_root)
    again.refresh()
    bad2 = _by_label(again)["bad.h5"]
    assert bad2.favorite and bad2.auto_process_ignored and bad2.id == bad.id


def test_incremental_catch_up_lists_a_newly_corrupt_file_and_recovers(session):
    session.reconcile_since_refresh()
    (session.raw_root / "later.h5").write_bytes(b"\x89HDF\r\n\x1a\n" + b"\0" * 20)
    session.reconcile_since_refresh()
    assert "later.h5" not in _by_label(session)  # just written: maybe still being written
    _age(session.raw_root / "later.h5")
    assert session.reconcile_since_refresh()
    later = _by_label(session)["later.h5"]
    assert later.acquisition_state == "unreadable"
    (session.raw_root / "later.h5").unlink()
    with h5py.File(session.raw_root / "later.h5", "w") as f:
        f["data"] = np.zeros((2, 4, 4), np.uint16)
    session.reconcile_since_refresh()
    assert _by_label(session)["later.h5"].acquisition_state == ""
    assert [d.label for d in session.datasets].count("later.h5") == 1


def test_empty_or_fresh_files_are_not_flagged_while_they_may_still_be_written(session):
    (session.raw_root / "new.h5").touch()
    (session.raw_root / "fresh.tif").write_bytes(b"not a tiff")
    session.refresh()
    assert {"new.h5", "fresh.tif"}.isdisjoint(_by_label(session))


def test_a_readable_dataset_is_not_replaced_by_a_transient_failure(session):
    from pathlib import Path

    good = _by_label(session)["good.h5"]
    _age(good.primary_path)
    found = []
    session._add_unreadable(found, set(), Path(good.primary_path), OSError("busy"))
    assert found and found[0].acquisition_state == "unreadable"
    assert session._without_shadowing_unreadable(found, session.datasets) == []


def test_session_row_shows_status_and_reason():
    from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController as C
    from imswitch.improcess.model.processing_session import SessionDataset

    d = SessionDataset(id="x", label="bad.h5", kind="scan", primary_path="/r/bad.h5",
                       primary_dataset=None, acquisition_state="unreadable",
                       acquisition_detail="Could not be read: OSError: truncated file")
    info, tip = C._dataset_info(d)
    assert "unreadable" in info
    assert "Could not be read: OSError: truncated file" in tip
