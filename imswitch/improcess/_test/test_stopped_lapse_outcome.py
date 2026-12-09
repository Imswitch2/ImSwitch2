"""A time lapse stopped gracefully by the user is valid, only shorter.

The common Stop's first stage finishes the timepoint in progress and starts no
further one; the lapse's items then say so (``recording:lapse_completion_outcome
= stopped_early``, ``recording:actual_timepoints``, ``recording:stop_kind =
graceful``; a timelapse of tilings in its ``timelapse.json``). Readers take the
M timepoints it has as the whole series -- not N with N - M missing -- while a
lapse stopped now still shows its incomplete last point, as before.

The items are written by the production storers (``_lapse_recordings``) and
marked by the production annotator, as ``RecordingController`` marks them.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from imswitch.imcommon.algorithms import tile_timelapse as ttl
from imswitch.imcommon.model.acquisition_metadata import (
    LAPSE_ACTUAL_KEY,
    LAPSE_OUTCOME_KEY,
    LAPSE_STOP_KIND_KEY,
    normalize_lapse_outcome,
)
from imswitch.imcontrol.model.managers.recording_annotation import annotate_recorded_item
from imswitch.improcess._test import _tiling_timelapse_fixtures as fx
from imswitch.improcess._test._lapse_recordings import record_lapse, record_point
from imswitch.improcess.model import series as sm
from imswitch.improcess.model.lapse_source import (
    TIME_LAPSE_SOURCE_KIND,
    TIMEPOINT_COMPLETE,
    TIMEPOINT_INCOMPLETE,
    discover_time_lapse,
    plan_time_lapse,
    read_lapse_headers,
)
from imswitch.improcess.reconstructors.time_lapse import TimeLapseReconstructor
from imswitch.improcess.reconstructors.time_lapse.reconstructor import (
    describe_time_lapse_result,
)

GRACEFUL = {LAPSE_OUTCOME_KEY: "stopped_early", LAPSE_ACTUAL_KEY: 3,
            LAPSE_STOP_KIND_KEY: "graceful"}


def _lapse_source(path):
    index = discover_time_lapse(path)
    return SimpleNamespace(
        dataPath=str(index.anchor.path), name=index.name,
        sourceKind=TIME_LAPSE_SOURCE_KIND, sourceMetadata=index,
    )


def _record_stopped(tmp_path, fmt, single_file):
    """Three of five points, then marked as RecordingController marks them."""
    paths = record_lapse(tmp_path, 5, points=[0, 1, 2], fmt=fmt,
                         single_file=single_file)
    for index, path in enumerate(paths):
        group = f"scan{index}/Camera" if single_file else (
            None if fmt == "ome.tiff" else "Camera")
        assert annotate_recorded_item(str(path), group, GRACEFUL) >= 1
    return paths


FORMATS = [("hdf5", False), ("zarr", False), ("ome.tiff", False),
           ("hdf5", True), ("zarr", True)]


@pytest.mark.parametrize("fmt, single_file", FORMATS)
def test_a_gracefully_stopped_lapse_loads_and_reconstructs_over_its_timepoints(
        tmp_path, fmt, single_file):
    paths = _record_stopped(tmp_path, fmt, single_file)

    index = discover_time_lapse(paths[0])
    outcome = index.lapse_outcome
    assert (outcome.outcome, outcome.planned_timepoints, outcome.actual_timepoints,
            outcome.stop_kind) == ("stopped_early", 5, 3, "graceful")
    assert outcome.issues == () and outcome.stopped_gracefully
    assert index.planned_count == 5 and index.stopped_after == 3
    assert "stopped by the user after 3 of 5" in index.describe()

    plan = plan_time_lapse(index, read_lapse_headers(index))
    assert [slot.state for slot in plan.slots] == [TIMEPOINT_COMPLETE] * 3

    inspection = TimeLapseReconstructor().inspect_source(_lapse_source(paths[0]))
    assert inspection.warning is None             # not "3 of 5 ... missing"
    assert inspection.metadata["stopped_after"] == 3

    result = TimeLapseReconstructor().process(_lapse_source(paths[0]), {})
    assert result.data.shape[0] == 3
    assert [float(result.data[t].max()) for t in range(3)] == [1.0, 2.0, 3.0]
    assert result.metadata["time_lapse"]["stopped_after"] == 3
    assert any("stopped by the user after 3 of 5" in line
               for line in describe_time_lapse_result(result))

    info = sm.discover_series(str(paths[0]))
    assert info.stopped_after == 3 and len(info.members) == 3
    assert all(member.usable for member in info.members)


def test_a_lapse_stopped_now_is_still_reported_as_such(tmp_path):
    paths = record_lapse(tmp_path, 5, points=[0, 1], camera=False, frames=4)
    record_point(tmp_path, index=2, total=5, camera=False, frames=4, written=1)

    index = discover_time_lapse(paths[0])
    assert index.stopped_after is None and index.lapse_outcome.outcome is None
    plan = plan_time_lapse(index, read_lapse_headers(index))
    assert [slot.state for slot in plan.slots] == [
        TIMEPOINT_COMPLETE, TIMEPOINT_COMPLETE, TIMEPOINT_INCOMPLETE]
    assert plan.slots[-1].reason == "stopped early: 1 of 4 frames"
    inspection = TimeLapseReconstructor().inspect_source(_lapse_source(paths[0]))
    assert "3 of 5 planned points were recorded" in inspection.warning
    assert sm.discover_series(str(paths[0])).stopped_after is None


def test_the_lapse_outcome_is_validated_like_a_recording_outcome():
    ok = normalize_lapse_outcome({"recording:num_timepoints": 5, **GRACEFUL})
    assert ok.stopped_gracefully and ok.issues == ()
    not_short = normalize_lapse_outcome(
        {"recording:num_timepoints": 3, **GRACEFUL})
    assert not not_short.stopped_gracefully
    assert [issue.code for issue in not_short.issues] == ["EARLY_STOP_COUNT_MISMATCH"]
    complete = normalize_lapse_outcome({
        "recording:num_timepoints": 5, LAPSE_OUTCOME_KEY: "complete",
        LAPSE_ACTUAL_KEY: 4})
    assert [issue.code for issue in complete.issues] == ["COMPLETE_COUNT_MISMATCH"]
    unknown = normalize_lapse_outcome({
        "recording:num_timepoints": 5, LAPSE_OUTCOME_KEY: "stopped_early",
        LAPSE_ACTUAL_KEY: 2, LAPSE_STOP_KIND_KEY: "sideways"})
    assert [issue.code for issue in unknown.issues] == ["INVALID_STOP_KIND"]
    assert normalize_lapse_outcome({"recording:num_timepoints": 5}).outcome is None


# ---------------------------------------------------------------------------
# A timelapse of tilings: timelapse.json
# ---------------------------------------------------------------------------

def _stopped_tiling_timelapse(root, *, stop_kind, incomplete=()):
    manifest = fx.write_timelapse(root, fx.smooth_scene((200, 200), seed=2), 4,
                                  nx=2, ny=2, tile=(64, 64), step_px=(48, 48),
                                  missing={2, 3}, incomplete=incomplete)
    raw = json.loads(manifest.read_text())
    raw.update(completion_outcome="stopped_early", actual_timepoints=2,
               stop_kind=stop_kind)
    manifest.write_text(json.dumps(raw))
    return manifest


def test_a_gracefully_stopped_tiling_timelapse_is_its_timepoints(tmp_path):
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.reconstructors.tiling import TilingReconstructor
    from imswitch.improcess.workflows.sources import SourceSpec, open_source

    manifest = _stopped_tiling_timelapse(tmp_path / "tl", stop_kind="graceful")
    series = ttl.read_timelapse(manifest)
    assert series.planned == 4 and series.stopped_after == 2
    assert [point.state for point in series.points] == [ttl.STATE_COMPLETE] * 2
    assert "stopped by the user after 2" in series.describe()
    info = sm.discover_series(str(manifest))
    assert info.stopped_after == 2 and len(info.members) == 2

    result = run_reconstruction(
        TilingReconstructor(), open_source(SourceSpec(path=str(manifest))),
        {"refine": False, "time_alignment": "stage"}).result
    assert result.data.shape[0] == 2


def test_a_tiling_timelapse_stopped_now_keeps_its_incomplete_point(tmp_path):
    manifest = _stopped_tiling_timelapse(tmp_path / "tl", stop_kind="now",
                                         incomplete={1})
    series = ttl.read_timelapse(manifest)
    assert series.stopped_after is None
    assert [point.state for point in series.points] == [
        ttl.STATE_COMPLETE, ttl.STATE_INCOMPLETE]


def test_without_an_outcome_the_planned_points_never_run_are_missing(tmp_path):
    manifest = fx.write_timelapse(tmp_path / "tl", fx.smooth_scene((200, 200), seed=2), 4,
                                  nx=2, ny=2, tile=(64, 64), step_px=(48, 48),
                                  missing={2, 3})
    series = ttl.read_timelapse(manifest)
    assert [point.state for point in series.points] == [
        ttl.STATE_COMPLETE, ttl.STATE_COMPLETE, ttl.STATE_MISSING, ttl.STATE_MISSING]


def test_the_timelapse_panel_writes_how_it_ended(tmp_path):
    from datetime import datetime, timezone

    from imswitch.imcontrol.controller.controllers.TimelapseController import TimelapseController
    from imswitch.imcontrol.model.workflows.timelapse import (
        IntervalMode,
        TimelapseKind,
        TimelapsePlan,
    )

    run = SimpleNamespace(
        plan=TimelapsePlan(kind=TimelapseKind.TILING, timepoints=4, interval_s=15.0,
                           interval_mode=IntervalMode.START_TO_START),
        kind="tiling", runStartUtc=datetime(2026, 9, 23, tzinfo=timezone.utc),
        tilingSettings=None, points=[{"index": 0}, {"index": 1}], folder=tmp_path,
        outcome="stopped_early", stopKind="graceful")
    TimelapseController._writeManifest(SimpleNamespace(_logger=None), run)
    raw = json.loads((tmp_path / "timelapse.json").read_text())
    assert (raw["completion_outcome"], raw["actual_timepoints"], raw["stop_kind"]) == (
        "stopped_early", 2, "graceful")
