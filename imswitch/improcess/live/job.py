"""Shared live-job preparation and compatibility checks.

Legacy standalone Live resolves a watched root entry; Session supplies an
already identified physical source. Neither execution path owns discovery
once a seed has been selected.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from imswitch.improcess.model.hdf5_access import RawHdf5AccessConflict
from imswitch.improcess.model.timepoint_scope import coerce_timepoint_scope

from .discovery import DiscoveredJob, JobQueue
from .source_factory import make_live_source
from .source_type import LAYOUT_SINGLE_LAPSE_FILE
from .source_type import RawSourceType, probe_source_type


class LiveJobState(str, Enum):
    READY = "ready"
    PENDING = "pending"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


@dataclass(frozen=True)
class PreparedLiveJob:
    """A selected seed and its probed reader classification."""

    discovered: DiscoveredJob
    source_type: RawSourceType
    detector_name: str | None = None
    logical_lapse_total: int | None = None

    @property
    def job_path(self) -> str:
        return self.discovered.job_path

    @property
    def seed_path(self) -> str:
        return self.discovered.seed_path

    def make_source(
        self, *, detector_name=None, timepoint_scope=None, total_timepoints=None,
        timepoint_origin: int = 0,
    ):
        """Build the reader from the already-probed source type.

        Scope is translated into reader bounds here, keeping reconstructors and
        the generic live controller unaware of UI/job selection semantics.
        """
        scope = coerce_timepoint_scope(timepoint_scope)
        start, stop = scope.bounds(self.logical_lapse_total if total_timepoints is None else total_timepoints)
        if self.source_type.layout == LAYOUT_SINGLE_LAPSE_FILE:
            origin = max(0, int(timepoint_origin or 0))
            start += origin
            if stop is not None:
                stop += origin
        logical_kwargs = ({} if self.logical_lapse_total is None else {
            "logical_lapse_total": self.logical_lapse_total,
            "logical_origin": timepoint_origin,
        })
        return make_live_source(
            self.seed_path,
            self.source_type,
            detector_name=self.detector_name if detector_name is None else detector_name,
            timepoint_start=start,
            timepoint_stop=stop,
            **logical_kwargs,
        )


@dataclass(frozen=True)
class LiveJobResolution:
    state: LiveJobState
    prepared: PreparedLiveJob | None = None
    reason: str = ""


def prepare_discovered_job(discovered: DiscoveredJob, reconstructor) -> LiveJobResolution:
    """Probe/validate a :class:`DiscoveredJob` using the proven live semantics.

    ``PENDING`` means the seed exists conceptually but is not readable enough to
    classify yet, so callers should leave/requeue the logical job. ``FAILED`` is
    a persistent access conflict that cannot resolve while the current process
    keeps its incompatible handle open. ``UNSUPPORTED`` is a readable source
    the selected reconstructor explicitly rejects.
    """
    try:
        source_type = probe_source_type(discovered.seed_path)
    except RawHdf5AccessConflict as exc:
        return LiveJobResolution(
            LiveJobState.FAILED,
            reason=str(exc),
        )
    if source_type is None:
        return LiveJobResolution(
            LiveJobState.PENDING,
            reason=f"{discovered.seed_path} is not readable yet",
        )

    return prepare_probed_job(discovered, source_type, reconstructor)


def prepare_probed_job(discovered, source_type, reconstructor, *,
                       detector_name=None, logical_lapse_total=None):
    """Apply the same plugin gate to a legacy or explicitly probed seed."""
    accepts = getattr(reconstructor, "accepts_raw_source", None)
    if callable(accepts) and not accepts(source_type):
        name = getattr(reconstructor, "name", getattr(reconstructor, "id", "reconstructor"))
        return LiveJobResolution(
            LiveJobState.UNSUPPORTED,
            reason=(
                f"{name} cannot reconstruct a {source_type.format_id} "
                f"{source_type.layout} recording of "
                f"{source_type.frames_per_stack} frame(s) per timepoint"
            ),
        )

    return LiveJobResolution(
        LiveJobState.READY,
        prepared=PreparedLiveJob(discovered, source_type, detector_name, logical_lapse_total),
    )


def prepare_entry_job(job_path: str | Path, reconstructor) -> LiveJobResolution:
    """Resolve a watched root entry then prepare it for live reconstruction."""
    discovered = JobQueue.resolve_entry(str(job_path))
    if discovered is None:
        return LiveJobResolution(
            LiveJobState.PENDING,
            reason=f"{job_path} does not contain a startable dataset yet",
        )
    return prepare_discovered_job(discovered, reconstructor)




def start_prepared_live_job(
    live_controller,
    prepared: PreparedLiveJob,
    reconstructor,
    params: dict,
    *,
    name: str,
    timepoint_scope=None,
    total_timepoints=None,
    timepoint_origin: int = 0,
) -> bool:
    """Construct the source and start the shared live controller.

    Both legacy DirectoryWatcher processing and Session processing call this
    function, so source construction and the seed passed as ``source_arg``
    cannot drift between the two orchestration paths.
    """
    source = prepared.make_source(
        detector_name=None,
        timepoint_scope=timepoint_scope,
        total_timepoints=total_timepoints,
        timepoint_origin=timepoint_origin,
    )
    return bool(
        live_controller.start(
            reconstructor,
            source,
            params,
            source_arg=prepared.seed_path,
            name=name,
            source_dataset_name=(
                "time-lapse" if prepared.source_type.is_timelapse else None
            ),
        )
    )

def watcher_entry_for_source(root_path: str | Path, source_path: str | Path) -> str:
    """Return an immediate watched entry for legacy root-entry callers.

    This is not a logical Session source resolver: an ordinary organizational
    directory may contain multiple independent acquisitions.
    """
    root = Path(root_path).expanduser().resolve()
    source = Path(source_path).expanduser().resolve()
    try:
        relative = source.relative_to(root)
    except (ValueError, OSError):
        return str(source)
    if not relative.parts:
        return str(source)
    return str(root / relative.parts[0])
