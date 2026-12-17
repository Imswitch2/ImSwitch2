"""Lightweight persistent processing-session catalog for ImProcess.

The session is deliberately *not* a raw-data loader and not another result
provider.  It records which acquisition sources exist on disk and which saved
reconstruction artifacts belong to each source.  Pixel arrays are only opened
when the user explicitly asks the normal FileIO path to load raw data or asks
the Session controller to add a saved reconstruction to the existing
Reconstruction list.

Discovery scans HDF5, Zarr, and TIFF acquisitions (plus TIFF/HDF5/Zarr
saved reconstruction artifacts) and understands the existing ImProcess
single-file and multi-file time-lapse metadata through ``discover_time_lapse``.
"""

from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import time
from typing import Iterable

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.tags import tags_from_attrs
from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.model.acquisition_folders import FOLDER_KINDS, walk_sources, acquisition_manifest
from imswitch.improcess.model.image_sources import dataset_names
from imswitch.improcess.model.lapse_source import (
    NotATimeLapse, discover_time_lapse, open_source_container,
)
from imswitch.improcess.model.provenance_io import ProvenanceReadError, read_provenance
from imswitch.improcess.model.session_discovery_snapshot import (
    acquisition_family, source_stamp, zarr_details,
)


SESSION_FILENAME = "session.improcess.json"
_RESULT_SUFFIXES = (
    ".h5", ".hdf5", ".hdf", ".zarr", ".ome.zarr",
    ".tif", ".tiff", ".ome.tif", ".ome.tiff",
)


# A file younger than this that cannot be opened is probably still being written.
UNREADABLE_SETTLE_SECONDS = 5.0


def _norm_path(path: str | Path) -> str:
    """Stable comparison form without requiring the path to exist."""
    text = os.path.abspath(os.path.expanduser(str(path)))
    return os.path.normcase(os.path.normpath(text))


def _stable_id(*parts: str) -> str:
    text = "\x1f".join(str(part) for part in parts)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


_SPATIAL_DISPLAY_ALIASES = {
    "XY": "2D",
    "XYZ": "3D",
}


def _canonical_spatial_tag(value: str | None) -> str:
    """Normalize legacy Session scan labels to compact axis tags."""
    text = str(value or "").strip().upper()
    return {"2D": "XY", "3D": "XYZ"}.get(text, text)


def _spatial_display_label(value: str | None) -> str:
    """Human-facing spatial label while keeping axis tags canonical internally."""
    spatial = _canonical_spatial_tag(value)
    return _SPATIAL_DISPLAY_ALIASES.get(spatial, spatial)


def _dimension_filter_label(tag: str | None) -> str:
    """Compact filter text with familiar aliases shown only as annotations."""
    canonical = str(tag or "").strip().upper()
    timed = canonical.endswith("T")
    spatial = canonical[:-1] if timed else canonical
    alias = _SPATIAL_DISPLAY_ALIASES.get(spatial)
    return f"{canonical} ({alias})" if canonical and alias else canonical


def _tiff_member_of_lapse(path: str | Path, lapse: "SessionDataset") -> bool:
    """Match a TIFF time/scan file to an already identified logical lapse.

    The known lapse must have valid ImControl metadata; the candidate itself
    may still be a plain, unfinished BigTIFF without its final OME annotations.
    Never treat filename similarity *alone* as proof of a new time lapse.
    """
    if getattr(lapse, "kind", None) != "time-lapse":
        return False
    candidate = Path(path)
    if candidate.suffix.lower() not in {".tif", ".tiff"}:
        return False

    def family(name: str) -> str | None:
        match = re.search(r"(?i)_(time|scan)\d+(?=_)", name)
        if match is None:
            return None
        return (name[:match.start()] + "_" + match.group(1).lower()
                + name[match.end():]).lower()

    candidate_family = family(candidate.name)
    if not candidate_family:
        return False
    return any(
        Path(ref.path).parent == candidate.parent
        and family(Path(ref.path).name) == candidate_family
        for ref in getattr(lapse, "source_refs", ())
    )


def _is_supported_result(path: Path) -> bool:
    name = path.name.lower()
    return any(name.endswith(suffix) for suffix in _RESULT_SUFFIXES)


def _result_role_from_graph(graph: dict | None) -> str:
    """Semantic result role recorded in provenance, with migration fallback.

    New provenance records ``result_role`` on the producing plugin node.  Old
    View-only / Time-lapse artifacts predate that field, so recognize those two
    historical inspection plugin ids explicitly when reopening old Sessions.
    """
    if not isinstance(graph, dict):
        return "derived"
    output = graph.get("output") or {}
    node = (graph.get("nodes") or {}).get(output.get("node")) or {}
    role = str(node.get("result_role") or "").strip().lower()
    if role:
        return role
    if str(node.get("plugin_id") or "") in {"view-only", "time-lapse"}:
        return "inspection"
    return "derived"


def result_role_for_result(result) -> str:
    """Return the Session semantic role of an in-memory result."""
    from imswitch.improcess.model.provenance import graph_of

    role = str(getattr(result, "_improcess_result_role", "") or "").strip().lower()
    if role:
        return role
    return _result_role_from_graph(graph_of(result))


@dataclass(frozen=True)
class SourceRef:
    path: str
    dataset: str | None = None
    relative_path: str | None = None
    # Zero-based logical timepoint when this ref belongs to a lapse. ``None``
    # keeps ordinary/legacy Session manifests backward compatible.
    timepoint_index: int | None = None

    @property
    def normalized_path(self) -> str:
        return _norm_path(self.path)


@dataclass
class SavedReconstruction:
    path: str
    # Compact Session-facing description (for example ``MoNaLISA - Fast``).
    name: str
    # Reconstruction-object display name to restore on the right-hand list.
    display_name: str = ""
    # Rich but lightweight provenance summary for the Session tooltip.
    tooltip: str = ""
    # Reconstruction recipe fingerprints discovered from provenance. Kept
    # metadata-only in this pass; future Auto UX may explicitly compare these
    # against the current recipe without reopening result pixels.
    recipe_ids: tuple[str, ...] = ()
    # Input extent for logical timelapse results. ``None`` is legacy metadata
    # and is treated as a whole-lapse result for backward compatibility.
    timepoint_scope: dict | None = None


@dataclass
class SessionDataset:
    id: str
    label: str
    kind: str  # "scan" | "time-lapse" | "tiling" | "tiling-timelapse"
    primary_path: str
    primary_dataset: str | None
    # Stable Session-relative logical identity, separate from the legacy ``id``.
    # This is intentionally introduced before the tree/subtree UX so later
    # watcher/queue code does not need to use absolute paths as identity.
    source_key: str = ""
    source_refs: list[SourceRef] = field(default_factory=list)
    planned_timepoints: int | None = None
    # Physical scan-group offset for a logical lapse stored alongside earlier
    # lapses in one HDF5/Zarr container. Logical scope indices remain zero-based.
    timepoint_origin: int = 0
    # Lightweight source metadata used by the Session list.  These are derived
    # from array headers/layout metadata and never require materialising pixels.
    scan_label: str = ""
    decoded_bytes: int | None = None
    # ``#tag`` words the operator wrote in the session notes of the recording
    # (lower-case, without the ``#``); the Session list filters on them.
    tags: tuple[str, ...] = ()
    # A raw source may deliberately be removed while kept reconstructions stay
    # in the Session.  Such entries are restored from the manifest on refresh.
    raw_deleted: bool = False
    # User curation state: this acquisition is worth keeping/revisiting.
    favorite: bool = False
    # Explicit Session policy override. Manual processing remains available;
    # only automatic submission skips this logical dataset.
    auto_process_ignored: bool = False
    saved_reconstructions: list[SavedReconstruction] = field(default_factory=list)
    # Derived on discovery, never used as proof of queue readiness.
    acquisition_state: str = ""  # pending, ready, incomplete, unverified, unsupported
    acquisition_detail: str = ""
    tile_count: int | None = None

    @property
    def acquisition_root(self) -> Path | None:
        return Path(self.primary_path).parent if self.kind in FOLDER_KINDS else None

    @property
    def folder_path(self) -> Path:
        if self.source_key == "folder|.":
            return self.acquisition_root
        return (self.acquisition_root.parent if self.acquisition_root is not None
                else Path(self.primary_path).parent)

    @property
    def manual_available(self) -> bool:
        if (self.raw_deleted or self.kind == "tiling-timelapse"
                or self.acquisition_state == "unreadable"):
            return False
        if self.kind != "tiling":
            return True
        # A parsed manifest with delayed files still supports explicit manual
        # reconstruction subject to the existing mosaic preflight.
        return (self.tile_count != 0 and self.acquisition_state in
                {"ready", "incomplete", "unverified"}) or (
                    self.acquisition_state == "pending" and bool(self.tile_count))

    @property
    def status(self) -> str:
        """Compact compatibility state: reconstructed or raw only."""
        return "reconstructed" if self.saved_reconstructions else "raw"

    @property
    def spatial_display_label(self) -> str:
        """Concise human-facing spatial label (for example XY -> 2D)."""
        return _spatial_display_label(self.scan_label)

    @property
    def dimension_tag(self) -> str:
        """Canonical dimensional tag for the acquisition.

        The persisted ``scan_label`` remains purely spatial.  A temporal ``T``
        suffix is added only when the acquisition actually contains more than
        one planned timepoint.
        """
        spatial = _canonical_spatial_tag(self.scan_label)
        try:
            timed = int(self.planned_timepoints or 0) > 1
        except (TypeError, ValueError):
            timed = False
        if timed:
            return f"{spatial}T" if spatial else "T"
        return spatial

    @property
    def dimension_filter_label(self) -> str:
        """Human-facing filter text while preserving ``dimension_tag`` as data."""
        return _dimension_filter_label(self.dimension_tag)

    @property
    def acquisition_filter_tag(self) -> str:
        """Classify a catalog entry without opening its acquisition sources."""
        if self.kind in FOLDER_KINDS:
            return self.kind
        tag = self.dimension_tag
        spatial_tags = {"X", "Y", "Z", "XY", "XZ", "YZ", "XYZ"}
        if tag in spatial_tags or tag == "T" or (
            tag.endswith("T") and tag[:-1] in spatial_tags
        ):
            return tag
        return "other"

    @property
    def acquisition_filter_label(self) -> str:
        tag = self.acquisition_filter_tag
        return {
            "tiling": "Tiling",
            "tiling-timelapse": "Tiled timelapse",
            "other": "Other",
        }.get(tag, _dimension_filter_label(tag))

    def matches_source(self, path: str | None, dataset: str | None = None) -> bool:
        if not path:
            return False
        wanted_path = _norm_path(path)
        wanted_dataset = str(dataset) if dataset not in (None, "") else None
        for ref in self.source_refs:
            if ref.normalized_path != wanted_path:
                continue
            # A whole-lapse DataObj deliberately uses the synthetic dataset
            # name ``time-lapse``.  In that one case the anchor path identifies
            # the logical Session dataset.  Ordinary MultiData members keep
            # their real dataset identity and must match it as well; otherwise
            # two lapses stored in one HDF5 container can be confused.
            if self.kind == "time-lapse" and wanted_dataset == "time-lapse":
                return True
            if wanted_dataset is None or ref.dataset is None:
                return True
            if str(ref.dataset) == wanted_dataset:
                return True
        return False


class ProcessingSession:
    """Persistent catalog of raw acquisitions and saved reconstructions."""

    schema = 6

    def __init__(self, raw_root: str | Path, results_root: str | Path):
        self.raw_root = Path(raw_root).expanduser().resolve()
        self.results_root = Path(results_root).expanduser().resolve()
        if self.raw_root.is_relative_to(self.results_root):
            raise ValueError("Results directory must not contain the raw Session root")
        self.datasets: list[SessionDataset] = []
        self.organizational_folders: set[Path] = set()
        self._remembered_folder_manifests: dict[Path, Path] = {}
        # Runtime-only baseline, never persisted in the Session manifest.
        self._raw_snapshot: dict[Path, tuple] | None = None
        self._result_documents: dict[Path, tuple[tuple, object]] = {}
        self._tiling_payload_paths: dict[Path, set[Path]] = {}
        self._result_associations_dirty = False
        self._transient_raw_families: set[tuple] = set()
        self._catalog_revision = 0
        # Set once this object has written the manifest itself, or has found
        # the one on disk to be its own kind; until then a write first looks
        # at what it is about to replace.
        self._manifest_vetted = False
        #: Said to the user once the Session opens: set when the manifest on
        #: disk was set aside rather than used (the log has the details).
        self.manifest_notice: str | None = None

    @property
    def manifest_path(self) -> Path:
        return self.results_root / SESSION_FILENAME

    # ------------------------------------------------------------------
    # discovery
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Compatibility wrapper for :meth:`reconcile_all`."""
        self.reconcile_all()

    def reconcile_all(self, *, save_manifest: bool = True, on_progress=None) -> None:
        """Reconcile the complete lightweight catalog with disk.

        This remains the correctness fallback used on Session open/manual refresh.
        Incremental watcher updates use :meth:`reconcile_path`, but both paths feed
        the same discovery and result-association logic.

        Detached background candidates use ``save_manifest=False``. The
        optional callback receives (stage, completed, total); total=None
        indicates indeterminate work. It may raise to cancel discovery.
        """
        if on_progress is not None:
            on_progress("Enumerating recordings", 0, None)
        payload = self._read_manifest_payload()
        remembered_favorites = self._favorite_ids_from_payload(payload)
        remembered_favorite_keys = self._favorite_source_keys_from_payload(payload)
        remembered_auto_ignored = self._auto_ignored_ids_from_payload(payload)
        remembered_auto_ignored_keys = self._auto_ignored_source_keys_from_payload(payload)
        remembered_deleted = self._deleted_datasets_from_payload(payload)
        # Remember a previously recognized renamed acquisition even when its
        # manifest is temporarily missing on reopening. Only Session-relative
        # folder identities are accepted; never follow external paths.
        self._remembered_folder_manifests = {}
        for entry in payload.get("datasets", ()) or ():
            if not isinstance(entry, dict) or entry.get("kind") not in FOLDER_KINDS:
                continue
            key = str(entry.get("source_key", ""))
            if not key.startswith("folder|"):
                continue
            root = self.raw_root / key.split("|", 1)[1]
            try:
                if not root.resolve().is_relative_to(self.raw_root):
                    continue
            except (OSError, RuntimeError):
                continue
            name = "tiles.json" if entry["kind"] == "tiling" else "timelapse.json"
            self._remembered_folder_manifests[root] = root / name
        checkpoint = None if on_progress is None else partial(on_progress, "Enumerating recordings", 0, None)
        candidates = list(self._candidate_raw_sources(checkpoint=checkpoint))
        self._raw_snapshot = None
        snapshot = self._try_capture_raw_snapshot(candidates, checkpoint=checkpoint)
        self.datasets = self._discover_raw_datasets(candidates, on_progress=on_progress)
        candidate_set = set(candidates)
        self._tiling_payload_paths = {path: paths for path, paths in self._tiling_payload_paths.items()
                                      if path in candidate_set}
        for dataset in self.datasets:
            dataset.favorite = (
                dataset.id in remembered_favorites
                or bool(dataset.source_key and dataset.source_key in remembered_favorite_keys)
            )
            dataset.auto_process_ignored = (
                dataset.id in remembered_auto_ignored
                or bool(
                    dataset.source_key
                    and dataset.source_key in remembered_auto_ignored_keys
                )
            )
        discovered_ids = {dataset.id for dataset in self.datasets}
        self.datasets.extend(
            dataset for dataset in remembered_deleted if dataset.id not in discovered_ids
        )
        if on_progress is not None:
            on_progress("Enumerating saved results", 0, None)
        self._discover_saved_reconstructions(on_progress=on_progress)
        if save_manifest:
            self.save_manifest()
        self._transient_raw_families.clear()
        if on_progress is not None:
            on_progress("Finalizing catalog", 0, None)
        checkpoint = None if on_progress is None else partial(on_progress, "Finalizing catalog", 0, None)
        self._raw_snapshot = self._try_complete_raw_snapshot(snapshot, checkpoint=checkpoint)
        if on_progress is not None:
            on_progress("Finalizing catalog", 1, 1)

    @property
    def catalog_revision(self) -> int:
        """Runtime revision of persisted catalog edits, for exclusive refresh."""
        return self._catalog_revision

    def detached_copy(self) -> "ProcessingSession":
        """Copy catalog metadata and runtime caches, never raw image handles."""
        return deepcopy(self)

    def adopt_reconciled(self, candidate: "ProcessingSession", *, save_manifest=True) -> None:
        """Commit a detached full reconcile without changing Session identity.

        Called only by the GUI owner after checking that the live catalog has
        not changed. Persist first, so a failed manifest write cannot replace
        the active in-memory catalog.
        """
        if (self.raw_root, self.results_root) != (candidate.raw_root, candidate.results_root):
            raise ValueError("Cannot adopt a different Session's catalog")
        if save_manifest:
            candidate.save_manifest()
        for name in (
            "datasets", "organizational_folders", "_remembered_folder_manifests",
            "_raw_snapshot", "_result_documents", "_tiling_payload_paths",
            "_result_associations_dirty", "_transient_raw_families",
        ):
            setattr(self, name, getattr(candidate, name))
        self._catalog_revision += 1

    def _zarr_details_by_source(self, candidates) -> dict[Path, set[Path]]:
        details: dict[Path, set[Path]] = {}
        wanted = {path for path in candidates if path.suffix.lower() == ".zarr"}
        if not wanted:
            return details
        for dataset in self.datasets:
            for ref in dataset.source_refs:
                path = Path(ref.path)
                if path in wanted:
                    details.setdefault(path, set()).update(zarr_details(path, ref.dataset))
        return details

    def _capture_raw_snapshot(self, candidates, *, checkpoint=None) -> dict[Path, tuple]:
        details = self._zarr_details_by_source(candidates)
        snapshot = {}
        for path in candidates:
            if checkpoint is not None:
                checkpoint()
            snapshot[path] = source_stamp(path, details.get(path, ()),
                                          presence=self._tiling_payload_paths.get(path, ()))
        return snapshot

    def _try_capture_raw_snapshot(self, candidates, *, checkpoint=None) -> dict[Path, tuple] | None:
        try:
            return self._capture_raw_snapshot(candidates, checkpoint=checkpoint)
        except OSError:
            # Keep full/manual discovery's existing tolerance for an unreadable
            # individual recording. Do not retain an incomplete baseline.
            return None

    def _complete_raw_snapshot(self, snapshot: dict[Path, tuple], *, checkpoint=None) -> dict[Path, tuple]:
        # Learn detail paths for newly discovered Zarr datasets. Never replace
        # an already observed stamp with a later one: a write concurrent with
        # discovery must still be visible on the next catch-up.
        details = self._zarr_details_by_source(snapshot)
        completed = {}
        for path, stamp in snapshot.items():
            if checkpoint is not None:
                checkpoint()
            if path.suffix.lower() == ".zarr" or path.name in {"tiles.json", "timelapse.json"}:
                stamp = source_stamp(path, details.get(path, ()),
                                     presence=self._tiling_payload_paths.get(path, ()), previous=stamp)
            completed[path] = stamp
        return completed

    def _try_complete_raw_snapshot(self, snapshot, *, checkpoint=None) -> dict[Path, tuple] | None:
        if snapshot is None:
            return None
        try:
            return self._complete_raw_snapshot(snapshot, checkpoint=checkpoint)
        except OSError:
            return None

    def reconcile_since_refresh(self, *, save_manifest=True, on_progress=None) -> bool:
        """Catch up after Review, reusing unchanged acquisition metadata.

        Only changed physical acquisition families are rediscovered. A lapse
        can depend on sibling names, so its entire family is the smallest safe
        unit, including a removed member or a previously provisional TIFF.
        Unresolved acquisitions are always eligible for another discovery.
        Returns whether the catalog or its organizational folders changed.
        """
        if self._raw_snapshot is None:
            self.reconcile_all(save_manifest=save_manifest, on_progress=on_progress)
            return True

        checkpoint = None if on_progress is None else partial(on_progress, "Checking recordings", 0, None)
        if checkpoint is not None:
            checkpoint()
        previous_folders = self.organizational_folders
        folders: set[Path] = set()
        candidates = list(walk_sources(self.raw_root, self.raw_root, self.results_root,
                                       folders, known=self._known_folder_boundaries(),
                                       strict=True, checkpoint=checkpoint))
        current = self._capture_raw_snapshot(candidates, checkpoint=checkpoint)
        previous = self._raw_snapshot
        changed_paths = {path for path in current.keys() | previous.keys()
                         if current.get(path) != previous.get(path)}
        dirty = {acquisition_family(path) for path in changed_paths}
        current_families = {acquisition_family(path) for path in current}
        self._transient_raw_families &= current_families
        dirty.update(self._transient_raw_families)
        known_paths = {Path(ref.path) for ds in self.datasets if not ds.raw_deleted
                       for ref in ds.source_refs}
        dirty.update(acquisition_family(path) for path in current if path not in known_paths)
        # A manifest may be published before its payloads; a failed metadata
        # read or an incomplete payload can recover without a manifest write.
        dirty.update(acquisition_family(Path(ds.primary_path)) for ds in self.datasets
                     if not ds.raw_deleted and ds.kind in FOLDER_KINDS
                     and ds.acquisition_state not in {"ready", "unsupported"})

        result_checkpoint = None if on_progress is None else partial(on_progress, "Checking saved results", 0, None)
        if result_checkpoint is not None:
            result_checkpoint()
        result_stamps = self._result_snapshot(strict=True, checkpoint=result_checkpoint)
        results_changed = (self._result_associations_dirty
                           or result_stamps.keys() != self._result_documents.keys()
                           or any(self._result_documents[path][0] != stamp
                                  for path, stamp in result_stamps.items()))
        # Failed result reads are not cached, and are retried on the next catch-up.
        if not dirty and not results_changed:
            self.organizational_folders = folders
            return folders != previous_folders

        before = self.datasets
        previous_documents = self._result_documents
        associations_dirty = self._result_associations_dirty
        retained = [ds for ds in before
                    if acquisition_family(Path(ds.primary_path)) not in dirty or ds.raw_deleted]
        if dirty:
            dirty_candidates = [path for path in candidates if acquisition_family(path) in dirty]
            discovered, failed_families = self._discover_raw_datasets(
                dirty_candidates, include_failures=True, on_progress=on_progress
            )
            failed_families &= current_families
            self._transient_raw_families.difference_update(dirty)
            self._transient_raw_families.update(failed_families)
            previous_by_key = {ds.source_key: ds for ds in before}
            previous_by_id = {ds.id: ds for ds in before}
            for dataset in discovered:
                old = previous_by_key.get(dataset.source_key) if dataset.source_key else None
                if old is None:
                    old = previous_by_id.get(dataset.id)
                if old is not None:
                    dataset.favorite = old.favorite
                    dataset.auto_process_ignored = old.auto_process_ignored
            if failed_families:
                discovered = [ds for ds in discovered
                              if ds.acquisition_state == "unreadable"
                              or acquisition_family(Path(ds.primary_path)) not in failed_families]
                discovered = self._without_shadowing_unreadable(discovered, before)
                retained = [ds for ds in before if ds.raw_deleted
                            or acquisition_family(Path(ds.primary_path)) not in dirty
                            or acquisition_family(Path(ds.primary_path)) in failed_families]
            discovered_ids = {ds.id for ds in discovered}
            retained = [ds for ds in retained if ds.id not in discovered_ids]
            retained.extend(discovered)
        # Re-associate even unchanged results when raw membership changed.
        # Work on copies so the before/after comparison includes result changes.
        self.datasets = [replace(ds, saved_reconstructions=[]) for ds in retained]
        self.datasets.sort(key=lambda ds: (ds.label.lower(), ds.id))
        try:
            self._discover_saved_reconstructions(result_stamps, reuse=True, on_progress=on_progress)
            # Full discovery and incremental discovery may enumerate in a
            # different order; ordering alone is not a catalog change.
            changed = ({ds.id: ds for ds in before} != {ds.id: ds for ds in self.datasets})
            if changed:
                if save_manifest:
                    self.save_manifest()
            else:
                self.datasets = before
        except Exception:
            self.datasets = before
            self._result_documents = previous_documents
            self._result_associations_dirty = associations_dirty
            raise
        self.organizational_folders = folders
        checkpoint = None if on_progress is None else partial(on_progress, "Finalizing catalog", 0, None)
        self._raw_snapshot = self._try_complete_raw_snapshot(current, checkpoint=checkpoint)
        # Drop deleted manifests' payload lists; never retain an unbounded
        # runtime cache of acquisitions removed from the Session.
        self._tiling_payload_paths = {path: paths for path, paths in self._tiling_payload_paths.items()
                                      if path in current}
        # File timestamps are displayed in Session rows even if headers match.
        return changed or bool(changed_paths) or folders != previous_folders

    def _relative_source_path(self, path: str | Path) -> str:
        """Session-relative path when possible, otherwise a normalized absolute one."""
        candidate = Path(path).expanduser()
        try:
            relative = candidate.resolve().relative_to(self.raw_root)
        except (ValueError, OSError):
            return _norm_path(candidate)
        text = relative.as_posix()
        return text or "."

    def _source_ref(
        self, path: str | Path, dataset: str | None, *, timepoint_index: int | None = None
    ) -> SourceRef:
        return SourceRef(
            str(path),
            dataset,
            relative_path=self._relative_source_path(path),
            timepoint_index=(None if timepoint_index is None else int(timepoint_index)),
        )

    def _entry_is_results(self, path: str | Path) -> bool:
        try:
            Path(path).resolve().relative_to(self.results_root)
            return True
        except (ValueError, OSError):
            return False

    def _source_boundary_for_path(self, entry: Path) -> Path:
        """Normalize a detail-path event to its outermost acquisition boundary."""
        known = self._known_folder_boundaries()
        for parent in (entry, *entry.parents):
            if not parent.is_relative_to(self.raw_root):
                break
            if parent.is_dir() and (parent.name.lower().endswith('.zarr')
                                    or parent in known or acquisition_manifest(parent)):
                entry = parent
        return entry

    def _candidate_raw_sources_for_entry(self, entry: Path) -> list[Path]:
        """Classify before descending, including an event inside a known run."""
        entry = self._source_boundary_for_path(entry)
        folders: set[Path] = set()
        candidates = list(walk_sources(entry, self.raw_root, self.results_root, folders,
                                       known=self._known_folder_boundaries()))
        self.organizational_folders = {
            folder for folder in self.organizational_folders
            if not folder.is_relative_to(entry)
        } | folders
        return candidates

    def _known_folder_boundaries(self) -> dict[Path, Path]:
        return {**self._remembered_folder_manifests,
                **{ds.acquisition_root: Path(ds.primary_path) for ds in self.datasets
                   if ds.acquisition_root is not None}}

    def _candidate_raw_sources(self, *, checkpoint=None) -> Iterable[Path]:
        folders: set[Path] = set()
        candidates = list(walk_sources(self.raw_root, self.raw_root, self.results_root,
                                       folders, known=self._known_folder_boundaries(), checkpoint=checkpoint))
        self.organizational_folders = folders
        return candidates

    def _folder_dataset(self, manifest: Path) -> SessionDataset:
        self._tiling_payload_paths.pop(manifest, None)
        root = manifest.parent
        kind = "tiling" if manifest.name == "tiles.json" else "tiling-timelapse"
        # The directory exists before its manifest. Keep identity stable even
        # if a provisional boundary is subsequently confirmed by metadata.
        key = f"folder|{self._relative_source_path(root)}"
        dataset = SessionDataset(
            id=_stable_id("folder", _norm_path(root)),
            label=root.name, kind=kind, primary_path=str(manifest), primary_dataset=None,
            source_key=key, source_refs=[self._source_ref(manifest, None)],
            acquisition_state="pending", acquisition_detail="Awaiting manifest",
        )
        if not manifest.is_file():
            return dataset
        if manifest.is_symlink() or not manifest.resolve().is_relative_to(self.raw_root):
            dataset.acquisition_detail = "Manifest must be inside the Session directory"
            return dataset
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Manifest must be an object")
            if kind == "tiling-timelapse":
                if payload.get("kind") != "tiling":
                    raise ValueError("Not a tiled timelapse manifest")
                planned = payload.get("timepoints")
                if type(planned) is int and planned > 0:
                    dataset.planned_timepoints = planned
                dataset.acquisition_state = "unsupported"
                dataset.acquisition_detail = "Tiled timelapse reconstruction is not yet supported"
                return dataset
            from imswitch.imcommon.algorithms.tile_mosaic import inspect_dataset, manifest_fingerprint
            from imswitch.improcess.model.tiling_source import tiling_completion_state
            fingerprint = manifest_fingerprint(manifest)
            index, summary = inspect_dataset(manifest)
            state, detail = tiling_completion_state(manifest, index, summary)
            if manifest_fingerprint(manifest) != fingerprint:
                raise ValueError("Manifest changed during inspection")
        except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as exc:
            dataset.acquisition_detail = f"Awaiting valid manifest: {exc}"
            return dataset
        self._tiling_payload_paths[manifest] = {
            path for tile in index.tiles
            for path in (tile.alignment.path, *(ref.path for ref in tile.payloads.values()))
        }
        dataset.tile_count = len(index.tiles)
        dataset.acquisition_state = state
        dataset.acquisition_detail = detail
        return dataset

    @staticmethod
    def _scan_label_from_layout(resolved) -> str:
        try:
            loops = tuple(resolved.layout.event_loops)
        except Exception:
            return ""
        kinds = {str(loop.kind) for loop in loops if int(getattr(loop, "count", 1) or 1) > 1}
        axes = {axis for axis in ("x", "y", "z") if f"scan_{axis}" in kinds}
        if axes == {"x", "y", "z"}:
            return "XYZ"
        if axes == {"x", "y"}:
            return "XY"
        if axes == {"y", "z"}:
            return "YZ"
        if axes == {"x", "z"}:
            return "XZ"
        if axes == {"z"}:
            return "Z"
        if axes == {"y"}:
            return "Y"
        if axes == {"x"}:
            return "X"
        return ""

    @classmethod
    def _source_metadata(
        cls, path: Path, dataset_name: str | None, *, timepoints: int | None = None,
        container=None,
    ) -> tuple[str, int | None]:
        """Compact scan semantics and decoded size; see :meth:`_source_info`."""
        scan_label, decoded, _tags = cls._source_info(
            path, dataset_name, timepoints=timepoints, container=container)
        return scan_label, decoded

    @classmethod
    def _source_info(
        cls, path: Path, dataset_name: str | None, *, timepoints: int | None = None,
        container=None,
    ) -> tuple[str, int | None, tuple[str, ...]]:
        """Read scan semantics, decoded size and note tags without loading pixels.

        A discovery-owned container is borrowed; standalone callers still
        open and close their own DataObj backing source.
        """
        data_obj = DataObj(path.name, dataset_name, path=str(path), file=container)
        try:
            data_obj.checkAndOpenData()
            decoded = data_obj.decodedBytes()
            if decoded is not None and timepoints and timepoints > 1:
                decoded *= int(timepoints)
            try:
                scan_label = cls._scan_label_from_layout(data_obj.acquisition_layout)
            except Exception:
                scan_label = ""
            try:
                tags = tags_from_attrs(data_obj.attrs)
            except Exception:
                tags = ()
            return scan_label, decoded, tags
        except Exception:
            return "", None, ()
        finally:
            try:
                data_obj.checkAndUnloadData()
            except Exception:
                pass

    def _add_unreadable(
        self, datasets: list[SessionDataset], seen_logical: set[str], path: Path, exc: Exception,
    ) -> bool:
        """List a raw file that could not be opened, with the reason.

        An empty or just-modified file is most likely still being written: it
        stays unresolved (retried on the next catch-up) and is not listed.
        Returns whether the file is now settled (listed as unreadable).
        """
        try:
            stat = path.stat()
            if (stat.st_size == 0 and path.is_file()) or time.time() - stat.st_mtime < UNREADABLE_SETTLE_SECONDS:
                return False
        except OSError:
            return False
        logical = f"unreadable|{_norm_path(path)}"
        if logical in seen_logical:
            return True
        seen_logical.add(logical)
        reason = " ".join(f"{type(exc).__name__}: {exc}".split())
        if len(reason) > 200:
            reason = reason[:197] + "..."
        datasets.append(SessionDataset(
            id=_stable_id(logical), label=path.name, kind="scan",
            primary_path=str(path), primary_dataset=None,
            source_key=f"scan|{self._relative_source_path(path)}|unreadable",
            source_refs=[self._source_ref(path, None)],
            acquisition_state="unreadable", acquisition_detail=f"Could not be read: {reason}",
        ))
        return True

    @staticmethod
    def _without_shadowing_unreadable(discovered, existing):
        """Drop unreadable entries for families that still have a readable dataset.

        A file being written can fail to open for a moment; the catalog keeps
        the dataset it already knew instead of flickering to "unreadable".
        """
        known = {acquisition_family(Path(ds.primary_path)) for ds in existing
                 if ds.acquisition_state != "unreadable" and not ds.raw_deleted}
        return [ds for ds in discovered if ds.acquisition_state != "unreadable"
                or acquisition_family(Path(ds.primary_path)) not in known]

    def _discover_raw_datasets(
        self, candidates: Iterable[Path] | None = None, *, include_failures: bool = False,
        on_progress=None,
    ) -> list[SessionDataset] | tuple[list[SessionDataset], set[tuple]]:
        datasets: list[SessionDataset] = []
        seen_logical: set[str] = set()
        failed_families: set[tuple] = set()
        candidates = list(self._candidate_raw_sources() if candidates is None else candidates)

        for index, path in enumerate(candidates):
            if on_progress is not None:
                on_progress("Inspecting recordings", index, len(candidates))
            family = acquisition_family(path)
            if path.name in {"tiles.json", "timelapse.json"}:
                dataset = self._folder_dataset(path)
                if dataset.id not in seen_logical:
                    seen_logical.add(dataset.id)
                    datasets.append(dataset)
                continue
            # Keep one container open for this physical source only.
            # ExitStack also closes it if enumeration or later inspection fails.
            with ExitStack() as stack:
                try:
                    container = stack.enter_context(open_source_container(path))
                    names = list(dataset_names(container))
                    if not names:
                        raise RuntimeError("File does not contain any datasets")
                except (OSError, RuntimeError) as exc:
                    failed_families.add(family)
                    self._add_unreadable(datasets, seen_logical, path, exc)
                    continue
                except Exception as exc:
                    if not self._add_unreadable(datasets, seen_logical, path, exc):
                        failed_families.add(family)
                    continue
                for dataset_name in names:
                    # Prefer the existing time-lapse resolver.  It reads headers
                    # and sibling names, not image pixels.
                    try:
                        lapse = discover_time_lapse(path, dataset_name, container=container)
                    except (NotATimeLapse, ValueError):
                        lapse = None
                    except (RuntimeError, OSError):
                        failed_families.add(family)
                        lapse = None
                    except Exception:
                        lapse = None

                    if lapse is not None:
                        channel = lapse.channel(lapse.anchor_detector)
                        relative_root = self._relative_source_path(lapse.root)
                        source_key = "|".join((
                            "lapse",
                            relative_root,
                            str(lapse.name),
                            str(lapse.anchor_detector),
                        ))
                        logical = "|".join((
                            "lapse",
                            _norm_path(lapse.root),
                            str(lapse.name),
                            str(lapse.anchor_detector),
                        ))
                        if logical in seen_logical:
                            continue
                        seen_logical.add(logical)
                        refs = [
                            self._source_ref(
                                item.path,
                                item.dataset,
                                timepoint_index=(
                                    int(item.ordinal) - int(lapse.anchor.ordinal)
                                    + int(lapse.anchor_index)
                                ),
                            )
                            for item in channel.candidates
                        ]
                        label = str(lapse.name)
                        if lapse.anchor_detector and lapse.anchor_detector not in label:
                            label = f"{label} · {lapse.anchor_detector}"
                        scan_label, decoded_bytes, tags = self._source_info(
                            Path(lapse.anchor.path),
                            lapse.anchor.dataset,
                            timepoints=int(lapse.planned_count),
                            container=container,
                        )
                        datasets.append(SessionDataset(
                            id=_stable_id(logical),
                            label=label,
                            kind="time-lapse",
                            primary_path=str(lapse.anchor.path),
                            primary_dataset=lapse.anchor.dataset,
                            source_key=source_key,
                            source_refs=refs,
                            planned_timepoints=int(lapse.planned_count),
                            timepoint_origin=max(0, int(lapse.anchor.ordinal) - int(lapse.anchor_index)),
                            scan_label=scan_label,
                            decoded_bytes=decoded_bytes,
                            tags=tags,
                        ))
                        continue

                    relative_path = self._relative_source_path(path)
                    # An ImControl streamed TIFF starts with generic series names
                    # and receives its detector/OME name only on finalization.
                    # A single-series TIFF is identified by its *file*, so its
                    # Session ID (and an already-waiting Auto job) stays stable.
                    identity = (
                        "single-tiff" if path.suffix.lower() in {".tif", ".tiff"}
                        and len(names) == 1 else str(dataset_name)
                    )
                    source_key = f"scan|{relative_path}|{identity}"
                    logical = f"scan|{_norm_path(path)}|{identity}"
                    if logical in seen_logical:
                        continue
                    seen_logical.add(logical)
                    label = path.name if len(names) == 1 else f"{path.name}::{dataset_name}"
                    scan_label, decoded_bytes, tags = self._source_info(
                        path, str(dataset_name), container=container,
                    )
                    datasets.append(SessionDataset(
                        id=_stable_id(logical),
                        label=label,
                        kind="scan",
                        primary_path=str(path),
                        primary_dataset=str(dataset_name),
                        source_key=source_key,
                        source_refs=[self._source_ref(path, str(dataset_name))],
                        scan_label=scan_label,
                        decoded_bytes=decoded_bytes,
                        tags=tags,
                    ))

        if on_progress is not None:
            on_progress("Inspecting recordings", len(candidates), len(candidates))

        # An ImControl multi-file TIFF can appear as an otherwise readable
        # generic single-series scan before its final OME lapse annotations.
        # If a completed sibling already identifies the logical lapse, do
        # not display the provisional member as a second Session dataset.
        lapses = [item for item in datasets if item.kind == "time-lapse"]
        result = [
            item for item in datasets
            if item.kind != "scan"
            or not any(_tiff_member_of_lapse(item.primary_path, lapse) for lapse in lapses)
        ]
        if include_failures:
            return result, failed_families
        return result

    @staticmethod
    def _path_contains(parent: Path, child: str | Path) -> bool:
        try:
            Path(child).resolve().relative_to(parent.resolve())
            return True
        except (ValueError, OSError):
            return False

    def _dataset_touches_entry(self, dataset: SessionDataset, entry: Path) -> bool:
        if self._path_contains(entry, dataset.primary_path):
            return True
        return any(self._path_contains(entry, ref.path) for ref in dataset.source_refs)

    def reconcile_path(
        self, path: str | Path, *, reconcile_saved_results: bool = True
    ) -> bool:
        """Incrementally reconcile one immediate Session-root entry.

        The watcher deals in physical root entries; this method resolves that hint
        back into logical datasets (including a whole time lapse).  If an entry is
        temporarily unreadable while being written, the existing catalog is left
        untouched; a watcher change, Session retry, or manual refresh can safely
        retry discovery later.

        Returns ``True`` when the catalog was updated.
        """
        entry = Path(path).expanduser().absolute()
        try:
            entry.resolve().relative_to(self.raw_root)
        except (ValueError, OSError):
            return False
        if self._entry_is_results(entry):
            return False
        if not entry.exists():
            # Removal can affect a logical time lapse spanning sibling stores;
            # use the complete correctness path rather than guessing locally.
            self.reconcile_all()
            return True

        entry = self._source_boundary_for_path(entry)
        candidates = self._candidate_raw_sources_for_entry(entry)
        snapshot = (self._try_capture_raw_snapshot(candidates)
                    if self._raw_snapshot is not None else None)
        discovered = self._without_shadowing_unreadable(
            self._discover_raw_datasets(candidates), self.datasets)
        # A file finalized later as T1 may initially look like an ordinary
        # single-series TIFF. Keep its already-known T0 logical lapse intact
        # rather than replacing that lapse with a premature scan entry.
        previous_lapses = [ds for ds in self.datasets if ds.kind == "time-lapse"]
        discovered = [
            ds for ds in discovered
            if ds.kind != "scan" or not any(
                _tiff_member_of_lapse(ds.primary_path, lapse)
                for lapse in previous_lapses
            )
        ]
        if not discovered:
            return False

        existing_by_key = {
            dataset.source_key: dataset
            for dataset in self.datasets
            if dataset.source_key
        }
        discovered_keys = {dataset.source_key for dataset in discovered if dataset.source_key}
        for dataset in discovered:
            previous = existing_by_key.get(dataset.source_key)
            if previous is not None:
                dataset.favorite = previous.favorite
                dataset.auto_process_ignored = previous.auto_process_ignored
                if not reconcile_saved_results:
                    dataset.saved_reconstructions = list(previous.saved_reconstructions)

        retained = [
            dataset
            for dataset in self.datasets
            if dataset.source_key not in discovered_keys
            and not self._dataset_touches_entry(dataset, entry)
        ]
        self.datasets = retained + discovered
        self.datasets.sort(key=lambda item: (item.label.lower(), item.id))

        if reconcile_saved_results:
            self.reconcile_results(save_manifest=True)
        else:
            # Hot watcher path: a newly discovered raw dataset normally has no
            # pre-existing result to attach. Avoid rereading every historical
            # result merely because one new acquisition appeared. Explicit
            # refresh/open still performs the complete correctness reconciliation.
            self._result_associations_dirty = True
            self.save_manifest()
        if self._raw_snapshot is not None:
            completed = self._try_complete_raw_snapshot(snapshot)
            if completed is None:
                self._raw_snapshot = None
            else:
                for source, stamp in completed.items():
                    if acquisition_family(source) == (source,):
                        self._raw_snapshot[source] = stamp
                    else:
                        # One physical member was inspected, not its complete
                        # sibling family. Let catch-up settle the whole family.
                        self._raw_snapshot.pop(source, None)
        return True

    def _result_candidates(self, *, strict=False) -> Iterable[Path]:
        out: list[Path] = []
        try:
            entries = sorted(self.results_root.iterdir(), key=lambda p: p.name.lower())
        except FileNotFoundError:
            return []
        except OSError:
            if strict:
                raise
            return []
        for entry in entries:
            if entry.name == SESSION_FILENAME:
                continue
            if _is_supported_result(entry):
                out.append(entry)
        return out

    @staticmethod
    def _source_descriptions(document) -> list[dict]:
        graph = getattr(document, "graph", None)
        if not isinstance(graph, dict):
            return []
        descriptions = []
        for node in (graph.get("nodes") or {}).values():
            if not isinstance(node, dict) or node.get("op") != "source":
                continue
            source = node.get("source")
            if isinstance(source, dict):
                descriptions.append(source)
        return descriptions

    def _result_snapshot(self, *, strict=False, checkpoint=None) -> dict[Path, tuple]:
        stamps = {}
        for path in self._result_candidates(strict=strict):
            if checkpoint is not None:
                checkpoint()
            try:
                stamps[path] = source_stamp(path)
            except OSError:
                if strict:
                    raise
        return stamps

    def _discover_saved_reconstructions(self, stamps=None, *, reuse=False, on_progress=None) -> None:
        checkpoint = None if on_progress is None else partial(on_progress, "Enumerating saved results", 0, None)
        stamps = self._result_snapshot(checkpoint=checkpoint) if stamps is None else stamps
        documents = {}
        by_source: dict[str, list[SessionDataset]] = {}
        for dataset in self.datasets:
            for path in {ref.normalized_path for ref in dataset.source_refs}:
                by_source.setdefault(path, []).append(dataset)
        for index, (path, stamp) in enumerate(stamps.items()):
            if on_progress is not None:
                on_progress("Inspecting saved results", index, len(stamps))
            cached = self._result_documents.get(path) if reuse else None
            if cached is not None and cached[0] == stamp:
                document = cached[1]
            else:
                try:
                    document = read_provenance(path)
                except (ProvenanceReadError, OSError, ValueError):
                    continue
            documents[path] = (stamp, document)
            if _result_role_from_graph(getattr(document, "graph", None)) == "inspection":
                continue
            sources = self._source_descriptions(document)
            dataset = self._dataset_for_sources(sources, by_source=by_source)
            if dataset is None:
                continue
            session_name, display_name, tooltip = self._result_presentation(path, document)
            from imswitch.improcess.model.provenance import recipe_ids_from_graph

            from imswitch.improcess.model.timepoint_scope import scope_payload_from_graph
            graph = getattr(document, "graph", None)
            dataset.saved_reconstructions.append(SavedReconstruction(
                path=str(path.resolve()),
                name=session_name,
                display_name=display_name,
                tooltip=tooltip,
                recipe_ids=recipe_ids_from_graph(graph),
                timepoint_scope=scope_payload_from_graph(graph),
            ))
        if on_progress is not None:
            on_progress("Inspecting saved results", len(stamps), len(stamps))
        self._result_documents = documents
        self._result_associations_dirty = False

    def reconcile_results(self, *, save_manifest: bool = True) -> None:
        """Rebuild only saved-result associations, leaving raw discovery alone."""
        for dataset in self.datasets:
            dataset.saved_reconstructions = []
        self._discover_saved_reconstructions()
        if save_manifest:
            self.save_manifest()

    def register_saved_result(
        self,
        dataset_id: str,
        result_path: str | Path,
        *,
        result=None,
        display_name: str = "",
        save_manifest: bool = True,
    ) -> SavedReconstruction | None:
        """Register one known saved result without rescanning ``results_root``.

        Session-owned saves already know both the logical dataset and the result
        that was written. Re-reading every previous result's provenance after
        each save made a long Auto run progressively slower. Full
        :meth:`reconcile_results` remains the explicit/open-session correctness
        path for externally-created files.
        """
        dataset = self.dataset_by_id(str(dataset_id))
        if dataset is None:
            return None
        path = Path(result_path).resolve()
        wanted = _norm_path(path)
        existing = next(
            (item for item in dataset.saved_reconstructions if _norm_path(item.path) == wanted),
            None,
        )
        if existing is not None:
            return existing

        from imswitch.improcess.model.provenance import graph_of

        graph = graph_of(result) if result is not None else None
        if isinstance(graph, dict):
            from imswitch.improcess.model.provenance import recipe_ids_from_graph
            from imswitch.improcess.model.session_result_presentation import (
                filename_display_name,
                reconstruction_presentation,
            )

            fallback = str(display_name or getattr(result, "name", "") or filename_display_name(path))
            metadata = getattr(result, "metadata", None) or {}
            assembly = metadata.get("result_assembly") if isinstance(metadata, dict) else None
            session_name, object_name, tooltip = reconstruction_presentation(
                graph, artifact={"result_assembly": assembly}, fallback_name=fallback
            )
            recipe_ids = recipe_ids_from_graph(graph)
        else:
            try:
                document = read_provenance(path)
            except (ProvenanceReadError, OSError, ValueError):
                return None
            if _result_role_from_graph(getattr(document, "graph", None)) == "inspection":
                return None
            session_name, object_name, tooltip = self._result_presentation(path, document)
            from imswitch.improcess.model.provenance import recipe_ids_from_graph

            graph = getattr(document, "graph", None)
            recipe_ids = recipe_ids_from_graph(graph)

        from imswitch.improcess.model.timepoint_scope import scope_payload_from_graph
        saved = SavedReconstruction(
            path=str(path),
            name=session_name,
            display_name=object_name,
            tooltip=tooltip,
            recipe_ids=recipe_ids,
            timepoint_scope=scope_payload_from_graph(graph),
        )
        dataset.saved_reconstructions.append(saved)
        if save_manifest:
            self.save_manifest()
        return saved

    def _dataset_for_sources(self, sources: Iterable[dict], *, by_source=None) -> SessionDataset | None:
        """Resolve provenance sources to one logical Session dataset.

        A consolidated reconstruction is Session-manageable only when *every*
        provenance source resolves unambiguously to the same Session dataset.
        This is what makes a logical time lapse safe: all of its physical
        timepoint sources collapse to one ``SessionDataset``.  An arbitrary
        MultiData consolidation spanning unrelated raw datasets deliberately
        returns ``None`` instead of attaching the result to whichever source
        happens to be visited first.
        """
        owner: SessionDataset | None = None
        saw_source = False
        for source in sources:
            if not isinstance(source, dict):
                return None
            saw_source = True
            path = source.get("path")
            dataset_name = source.get("dataset")
            candidates = self.datasets if by_source is None else ()
            if by_source is not None and path:
                candidates = by_source.get(_norm_path(path), ())
            matches = [dataset for dataset in candidates
                       if dataset.matches_source(path, dataset_name)]
            # Missing sources and ambiguous sources both fail closed.
            if len(matches) != 1:
                return None
            match = matches[0]
            if owner is None:
                owner = match
            elif owner.id != match.id:
                return None
        return owner if saw_source else None

    @classmethod
    def reconstruction_presentation(
        cls, graph: dict | None, *, artifact: dict | None = None, fallback_name: str = ""
    ) -> tuple[str, str, str]:
        """Compatibility wrapper; presentation lives outside the Session catalog."""
        from imswitch.improcess.model.session_result_presentation import (
            reconstruction_presentation,
        )

        return reconstruction_presentation(
            graph, artifact=artifact, fallback_name=fallback_name
        )

    @staticmethod
    def _result_presentation(path: Path, document) -> tuple[str, str, str]:
        from imswitch.improcess.model.session_result_presentation import result_presentation

        return result_presentation(path, document)

    # ------------------------------------------------------------------
    # lookup / mutation
    # ------------------------------------------------------------------

    def dataset_by_id(self, dataset_id: str | None) -> SessionDataset | None:
        return next((item for item in self.datasets if item.id == dataset_id), None)

    def dataset_by_source_key(self, source_key: str | None) -> SessionDataset | None:
        if not source_key:
            return None
        return next((item for item in self.datasets if item.source_key == source_key), None)

    def dataset_for_result(self, result) -> SessionDataset | None:
        """Return the logical Session dataset that owns ``result``.

        Queue-driven processing already knows ownership before reconstruction
        starts, so prefer that explicit transient claim. Provenance remains the
        durable fallback used for restored/external results after reopening a
        Session. Keeping these two paths separate avoids reverse-engineering a
        runtime relationship that the queue already knows exactly.
        """
        explicit_id = getattr(result, "_session_dataset_id", None)
        if explicit_id not in (None, ""):
            explicit_origin = getattr(result, "_session_origin", None)
            if explicit_origin not in (None, ""):
                try:
                    own_origin = str(self.manifest_path.resolve())
                except Exception:
                    own_origin = str(self.manifest_path)
                if str(explicit_origin) != own_origin:
                    return None
            dataset = self.dataset_by_id(str(explicit_id))
            if dataset is not None:
                return dataset

        from imswitch.improcess.model.provenance import graph_of

        graph = graph_of(result)
        if not isinstance(graph, dict):
            return None
        document = type("_Doc", (), {"graph": graph})()
        return self._dataset_for_sources(self._source_descriptions(document))

    def trash_reconstruction(
        self, dataset_id: str, result_path: str | Path
    ) -> Path | None:
        """Move one saved result into Session trash and remove it from catalog.

        Trash is deliberately inside ``results_root`` but hidden from normal
        result discovery.  This makes the curation action noticeable/reversible
        without permanently deleting data while the feature is still evolving.
        """
        dataset = self.dataset_by_id(dataset_id)
        if dataset is None:
            return None
        wanted = _norm_path(result_path)
        saved = next(
            (item for item in dataset.saved_reconstructions if _norm_path(item.path) == wanted),
            None,
        )
        if saved is None:
            return None

        source = Path(saved.path)
        trash_dir = self.results_root / ".trash" / dataset.id
        trash_dir.mkdir(parents=True, exist_ok=True)
        target = trash_dir / source.name
        index = 1
        while target.exists():
            target = trash_dir / f"{source.stem}_{index}{source.suffix}"
            index += 1
        if source.exists():
            shutil.move(str(source), str(target))
        dataset.saved_reconstructions = [
            item for item in dataset.saved_reconstructions if item is not saved
        ]
        self.save_manifest()
        return target

    # ------------------------------------------------------------------
    # manifest
    # ------------------------------------------------------------------

    def _read_manifest_payload(self) -> dict:
        if not self.manifest_path.exists():
            return {}
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _favorite_ids_from_payload(payload: dict) -> set[str]:
        if not isinstance(payload, dict):
            return set()
        return {
            str(entry.get("id"))
            for entry in payload.get("datasets", [])
            if isinstance(entry, dict)
            and entry.get("id")
            and bool(entry.get("favorite", False))
        }

    @staticmethod
    def _favorite_source_keys_from_payload(payload: dict) -> set[str]:
        if not isinstance(payload, dict):
            return set()
        return {
            str(entry.get("source_key"))
            for entry in payload.get("datasets", [])
            if isinstance(entry, dict)
            and entry.get("source_key")
            and bool(entry.get("favorite", False))
        }

    @staticmethod
    def _auto_ignored_ids_from_payload(payload: dict) -> set[str]:
        if not isinstance(payload, dict):
            return set()
        return {
            str(entry.get("id"))
            for entry in payload.get("datasets", [])
            if isinstance(entry, dict)
            and entry.get("id")
            and bool(entry.get("auto_process_ignored", False))
        }

    @staticmethod
    def _auto_ignored_source_keys_from_payload(payload: dict) -> set[str]:
        if not isinstance(payload, dict):
            return set()
        return {
            str(entry.get("source_key"))
            for entry in payload.get("datasets", [])
            if isinstance(entry, dict)
            and entry.get("source_key")
            and bool(entry.get("auto_process_ignored", False))
        }

    def _deleted_datasets_from_payload(self, payload: dict) -> list[SessionDataset]:
        out: list[SessionDataset] = []
        for entry in payload.get("datasets", []) if isinstance(payload, dict) else []:
            if not isinstance(entry, dict) or not entry.get("raw_deleted"):
                continue
            try:
                refs = [
                    SourceRef(
                        str(ref.get("path", "")),
                        ref.get("dataset"),
                        relative_path=(
                            str(ref.get("relative_path"))
                            if ref.get("relative_path") not in (None, "")
                            else self._relative_source_path(str(ref.get("path", "")))
                        ),
                        timepoint_index=(
                            int(ref.get("timepoint_index"))
                            if ref.get("timepoint_index") is not None
                            else None
                        ),
                    )
                    for ref in entry.get("source_refs", [])
                    if isinstance(ref, dict) and ref.get("path")
                ]
                source_key = str(entry.get("source_key") or "")
                if not source_key and refs:
                    if str(entry.get("kind") or "scan") == "scan":
                        source_key = (
                            f"scan|{refs[0].relative_path or self._relative_source_path(refs[0].path)}|"
                            f"{entry.get('primary_dataset') or refs[0].dataset or ''}"
                        )
                out.append(SessionDataset(
                    id=str(entry["id"]),
                    label=str(entry.get("label") or "deleted raw data"),
                    kind=str(entry.get("kind") or "scan"),
                    primary_path=str(entry.get("primary_path") or (refs[0].path if refs else "")),
                    primary_dataset=entry.get("primary_dataset"),
                    source_key=source_key,
                    source_refs=refs,
                    planned_timepoints=entry.get("planned_timepoints"),
                    timepoint_origin=max(0, int(entry.get("timepoint_origin", 0) or 0)),
                    scan_label=_canonical_spatial_tag(entry.get("scan_label")),
                    decoded_bytes=entry.get("decoded_bytes"),
                    tags=tuple(str(t) for t in (entry.get("tags") or ()) if str(t)),
                    raw_deleted=True,
                    favorite=bool(entry.get("favorite", False)),
                    auto_process_ignored=bool(entry.get("auto_process_ignored", False)),
                ))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def raw_cleanup_plan(
        self, dataset_ids: Iterable[str]
    ) -> tuple[list[SessionDataset], list[str], list[SessionDataset]]:
        """Plan raw deletion without ever splitting a shared physical container.

        A logical dataset is deletable only when every physical path it uses is
        referenced exclusively by datasets in the requested deletion set. This
        makes favorites safe when several acquisitions share one HDF5/Zarr path.
        """
        wanted = {str(item) for item in dataset_ids}
        candidates = [dataset for dataset in self.datasets if dataset.id in wanted]
        owners: dict[str, set[str]] = {}
        original_paths: dict[str, str] = {}
        for dataset in self.datasets:
            if dataset.raw_deleted:
                continue
            for ref in dataset.source_refs:
                if not ref.path:
                    continue
                normalized = _norm_path(ref.path)
                owners.setdefault(normalized, set()).add(dataset.id)
                original_paths.setdefault(normalized, str(ref.path))

        deletable: list[SessionDataset] = []
        skipped: list[SessionDataset] = []
        raw_paths: set[str] = set()
        for dataset in candidates:
            if dataset.kind in FOLDER_KINDS:
                skipped.append(dataset)
                continue
            if dataset.raw_deleted:
                deletable.append(dataset)
                continue
            paths = {_norm_path(ref.path) for ref in dataset.source_refs if ref.path}
            safe = bool(paths) and all(owners.get(path, set()) <= wanted for path in paths)
            if not safe:
                skipped.append(dataset)
                continue
            deletable.append(dataset)
            raw_paths.update(paths)
        return (
            deletable,
            [original_paths[path] for path in sorted(raw_paths)],
            skipped,
        )

    def set_favorite(self, dataset_ids: Iterable[str], favorite: bool) -> None:
        wanted = {str(item) for item in dataset_ids}
        changed = False
        for dataset in self.datasets:
            if dataset.id in wanted and dataset.favorite != bool(favorite):
                dataset.favorite = bool(favorite)
                changed = True
        if changed:
            self.save_manifest()

    def set_auto_process_ignored(
        self, dataset_ids: Iterable[str], ignored: bool
    ) -> None:
        wanted = {str(item) for item in dataset_ids}
        changed = False
        for dataset in self.datasets:
            if (
                dataset.id in wanted
                and dataset.auto_process_ignored != bool(ignored)
            ):
                dataset.auto_process_ignored = bool(ignored)
                changed = True
        if changed:
            self.save_manifest()

    def favorite_datasets(self) -> list[SessionDataset]:
        return [dataset for dataset in self.datasets if dataset.favorite]

    def nonfavorite_datasets(self) -> list[SessionDataset]:
        return [dataset for dataset in self.datasets if not dataset.favorite]

    def mark_raw_deleted(self, dataset_ids: Iterable[str]) -> None:
        wanted = {str(item) for item in dataset_ids}
        for dataset in self.datasets:
            if dataset.id in wanted:
                dataset.raw_deleted = True
        self.save_manifest()

    def forget_datasets(self, dataset_ids: Iterable[str]) -> None:
        wanted = {str(item) for item in dataset_ids}
        self.datasets = [dataset for dataset in self.datasets if dataset.id not in wanted]
        self.save_manifest()

    @property
    def trash_root(self) -> Path:
        return self.results_root / ".trash"

    def empty_trash(self) -> None:
        if self.trash_root.exists():
            shutil.rmtree(self.trash_root)

    def _foreign_manifest_reason(self) -> str | None:
        """Why the manifest on disk is not one this version may replace, or None.

        A manifest that cannot be read, is not a manifest object, or declares
        a schema this version does not know (missing, not a number, or newer)
        holds curation (favorites, exclusions, deleted-raw records) this
        version cannot carry over, so writing over it would lose it.
        """
        path = self.manifest_path
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            return f"it could not be read ({exc})"
        except (ValueError, TypeError) as exc:
            return f"it is not valid JSON ({exc})"
        if not isinstance(payload, dict):
            return "it is not a Session manifest object"
        schema = payload.get("schema")
        if isinstance(schema, bool) or not isinstance(schema, int):
            return f"its schema {schema!r} is unknown"
        if schema > self.schema:
            return f"its schema {schema} is newer than this version's {self.schema}"
        return None

    def _preserve_foreign_manifest(self) -> bool:
        """Set aside a manifest this version must not replace; True when writing may go on.

        The file is renamed next to itself to
        ``session.improcess.json.<timestamp>.unreadable`` and a warning names
        both. If it cannot be renamed, nothing is written over it.
        """
        if self._manifest_vetted:
            return True
        reason = self._foreign_manifest_reason()
        if reason is None:
            self._manifest_vetted = True
            return True
        path = self.manifest_path
        stamp = time.strftime("%Y%m%dT%H%M%S")
        kept = path.with_name(f"{path.name}.{stamp}.unreadable")
        index = 1
        while kept.exists():
            kept = path.with_name(f"{path.name}.{stamp}-{index}.unreadable")
            index += 1
        logger = initLogger("ProcessingSession")
        try:
            os.replace(path, kept)
        except OSError as exc:
            logger.error(
                f"Session manifest {path} is left untouched and this Session's "
                f"state is not saved: {reason}, and it could not be set aside "
                f"as {kept.name} ({exc})"
            )
            return False
        logger.warning(
            f"Session manifest {path} was not used because {reason}. It is kept "
            f"unchanged as {kept}; favorites, exclusions and deleted-data "
            f"records it held are not in the new manifest"
        )
        self.manifest_notice = (
            f"the saved Session state was not used because {reason}; kept as {kept.name}. "
            "Favorites and exclusions start empty"
        )
        self._manifest_vetted = True
        return True

    def save_manifest(self) -> None:
        # Mutations generally precede persistence. Invalidate detached refresh
        # candidates even if this save subsequently fails.
        self._catalog_revision += 1
        self.results_root.mkdir(parents=True, exist_ok=True)
        if not self._preserve_foreign_manifest():
            return
        payload = {
            "schema": self.schema,
            "raw_root": str(self.raw_root),
            "results_root": str(self.results_root),
            "datasets": [],
        }
        for dataset in self.datasets:
            entry = asdict(dataset)
            # Keep the manifest movable with the result directory when possible.
            for result in entry["saved_reconstructions"]:
                try:
                    result["path"] = str(Path(result["path"]).resolve().relative_to(self.results_root))
                except ValueError:
                    pass
            payload["datasets"].append(entry)
        tmp = self.manifest_path.with_suffix(self.manifest_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.manifest_path)
        self._manifest_vetted = True


__all__ = [
    "ProcessingSession",
    "SavedReconstruction",
    "SessionDataset",
    "SourceRef",
    "SESSION_FILENAME",
    "result_role_for_result",
]
