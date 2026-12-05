"""Physical source adaptation for committed-frame Session streams.

This module contains no queue ownership, readiness heuristics or UI policy.
"""

from __future__ import annotations

from pathlib import Path

from imswitch.improcess.execution.disk_sources import make_incremental_disk_source
from imswitch.improcess.live.source_type import (
    LAYOUT_SINGLE, LAYOUT_MULTIFILE_LAPSE, LAYOUT_SINGLE_LAPSE_FILE,
    RawSourceType, raw_source_type_from_evidence,
)
from imswitch.improcess.live.discovery import DiscoveredJob
from imswitch.improcess.live.job import LiveJobResolution, LiveJobState, prepare_probed_job
from imswitch.improcess.execution.readiness import references_for_scope, inspect_physical_reference
from imswitch.improcess.model.acquisition_progress import PhysicalReference
from imswitch.improcess.model.hdf5_access import RawHdf5AccessConflict
from imswitch.improcess.model.lapse_naming import _split_multi_file_name
from imswitch.improcess.model.timepoint_scope import coerce_timepoint_scope


def detector_from_logical_source(source) -> str | None:
    """Respect the Session/Loaded-data detector, never select a sibling by name.

    SourceRef.dataset can be 'CAM', 'scan0/CAM' or '/scan0/CAM/data'.
    For a Loaded lapse, prefer its physical anchor dataset to a channel label.
    """
    index = getattr(source, "sourceMetadata", None)
    anchor = getattr(index, "anchor", None)
    refs = getattr(source, "source_refs", ()) or ()
    dataset = (getattr(anchor, "dataset", None)
               or (getattr(refs[0], "dataset", None) if refs else None)
               or getattr(source, "primary_dataset", None)
               or getattr(source, "datasetName", None))
    if not dataset and index is not None and getattr(index, "anchor_detector", None):
        dataset = index.anchor_detector
    return _detector_from_dataset(dataset)


def _detector_from_dataset(dataset):
    if dataset in (None, "", "time-lapse"):
        return None
    parts = [part for part in str(dataset).replace("\\", "/").strip("/").split("/") if part]
    if parts and parts[-1] == "data":
        parts.pop()
    if parts and parts[0].startswith("scan") and parts[0][4:].isdigit():
        parts.pop(0)
    return parts[0] if len(parts) == 1 else None


def prepare_logical_live_job(source, reconstructor, *, is_lapse, scope=None,
                             total=None, origin=0):
    """Resolve from the same physical references as finite Auto readiness.

    Never pass a containing directory to JobQueue, and never let a neighbour's
    filename or a different detector/group override the Session's identity.
    Only the explicitly selected partition is inspected (no pixels).
    """
    def pending(reason):
        return LiveJobResolution(LiveJobState.PENDING, reason=reason)

    def unsupported(reason):
        return LiveJobResolution(LiveJobState.UNSUPPORTED, reason=reason)

    scope = coerce_timepoint_scope(scope)
    try:
        start, _ = scope.bounds(total)
        refs, _ = references_for_scope(source, None, total, is_lapse=is_lapse,
                                       include_expected=False)
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        return unsupported(str(exc))
    by_t = {}
    for ref in refs:
        if ref.logical_t in by_t and ref != by_t[ref.logical_t]:
            return unsupported("Ambiguous physical references for one timepoint")
        by_t[ref.logical_t] = ref
    selected = by_t.get(start if is_lapse else 0)
    if selected is None:
        return pending("Selected timepoint is not available yet")
    detector = _detector_from_dataset(selected.dataset) or detector_from_logical_source(source)
    dataset = selected.dataset or detector
    parts = str(dataset or "").strip("/").split("/")
    grouped = len(parts) > 1 and parts[0].startswith("scan") and parts[0][4:].isdigit()
    seed = selected
    layout = LAYOUT_SINGLE
    if is_lapse:
        if not total:
            return pending("Unknown planned lapse extent")
        if grouped:
            if int(parts[0][4:]) != int(origin) + start:
                return unsupported("Selected scan group does not match the logical lapse origin")
            layout = LAYOUT_SINGLE_LAPSE_FILE
            for t, ref in by_t.items():
                group = str(ref.dataset or "").strip("/").split("/")[0]
                if (Path(ref.path) != Path(seed.path)
                        or group != f"scan{int(origin) + t}"
                        or _detector_from_dataset(ref.dataset) != detector):
                    return unsupported("Physical members do not match the logical scan groups")
        else:
            seed = by_t.get(0)
            if seed is None:
                return pending("Logical T0 is not available yet")
            parts = _split_multi_file_name(Path(seed.path).name, 0, total)
            if parts is None:
                return unsupported("Logical T0 has no recognized ImSwitch lapse filename")
            if not Path(seed.path).exists():
                return pending("Logical T0 is not available yet")
            # Both the selected member and the reader's T0 template must agree.
            prefix, token, suffix = parts
            for t, ref in by_t.items():
                expected = Path(seed.path).parent / f"{prefix}_{token}{t:0{len(str(total))}d}{suffix}"
                if (Path(ref.path) != expected
                        or (ref.dataset and _detector_from_dataset(ref.dataset) != detector)):
                    return unsupported("Physical members do not match the logical lapse filename family")
            layout = LAYOUT_MULTIFILE_LAPSE
    elif grouped:
        return unsupported("An individual scan group requires finite processing")

    if Path(seed.path).suffix.lower() not in {".zarr", ".hdf5", ".h5"}:
        return unsupported("No committed-frame reader for this source format")
    try:
        evidence = inspect_physical_reference(PhysicalReference(selected.path, dataset, selected.logical_t))
    except RawHdf5AccessConflict as exc:
        return LiveJobResolution(LiveJobState.FAILED, reason=str(exc))
    except Exception:
        return pending("Selected physical source is not readable yet")
    if evidence is None:
        return pending("Selected detector is not readable yet")
    if is_lapse:
        try:
            membership = (int(evidence.attrs["recording:lapse_index"]),
                          int(evidence.attrs["recording:num_timepoints"]))
        except (KeyError, TypeError, ValueError):
            return pending("Waiting for explicit lapse membership")
        if membership != (start, int(total)):
            return unsupported("Selected timepoint metadata contradicts the logical lapse")
    if (evidence.format_id == "zarr" and evidence.markers.writing is True
            and evidence.markers.frames_committed is None):
        return pending("Waiting for committed frames on the selected detector")
    inferred = raw_source_type_from_evidence(evidence.attrs, evidence.format_id,
                                             frames_in_seed=evidence.allocated_frames)
    source_type = RawSourceType(evidence.format_id, layout, inferred.frames_per_stack,
                                int(total) if is_lapse else 1)
    return prepare_probed_job(DiscoveredJob(str(seed.path), str(seed.path)),
                              source_type, reconstructor, detector_name=detector,
                              logical_lapse_total=int(total) if is_lapse else None)


def make_finite_source(prepared, logical_source, scope, total, *, origin=0):
    """Adapt a probed logical lapse to the physical reader, scoped once.

    Readers use local zero-based T. Only one-file scanN layouts have physical
    scan indices that can start after zero for a later lapse in the same file.
    """
    start, stop = coerce_timepoint_scope(scope).bounds(total)
    if prepared.source_type.layout == LAYOUT_SINGLE_LAPSE_FILE:
        start += max(0, int(origin or 0))
        if stop is not None:
            stop += max(0, int(origin or 0))
    strict_total = getattr(prepared, "logical_lapse_total", None)
    options = ({"logical_lapse_total": strict_total, "logical_origin": origin}
               if strict_total is not None else {})
    return make_incremental_disk_source(
        prepared.seed_path, source_type=prepared.source_type,
        detector_name=(getattr(prepared, "detector_name", None)
                       or detector_from_logical_source(logical_source)),
        timepoint_start=start, timepoint_stop=stop, **options,
    )
