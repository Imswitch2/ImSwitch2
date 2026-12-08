"""Discovery layer for live reconstruction: root watcher + job queue.

``DirectoryWatcher`` polls a chosen root folder (``QTimer`` on the owning /
GUI thread) and reports immediate dataset/container entries that are new,
changed or removed. The scan is a cheap ``os.scandir`` + stat diff and opens
no store.  Session uses the richer change stream; the legacy live-processing
path continues to consume only ``sigEntryFound``.

``JobQueue`` collects those folders and, on demand, resolves the first one that
now holds a ``.zarr`` timepoint store into a :class:`DiscoveredJob` (seed =
the timepoint-0 store). It is pure and synchronous -- no Qt, no store opening.

Neither unit decides whether a store is *safe to open* -- that is the stream
worker's bounded-retry-open problem. Neither follows the later timepoint files
inside a folder -- that is ``LiveSource.poll()``.

Design choices (override if the pipeline needs otherwise):

  * **one level deep only** -- ``root/<timelapse>/<timepoint>.zarr``;
  * the first :meth:`DirectoryWatcher.start` after construction emits every
    sub-directory already present (the seen-set is empty); a later
    ``stop`` / ``start`` keeps the seen-set, so nothing is re-emitted --
    only :meth:`DirectoryWatcher.reset` (the future hard-reset button) forces
    a full re-emit;
  * ``JobQueue`` picks the seed store from the name alone -- the timepoint
    index is read from the substring starting at ``"scan"`` (see
    :func:`_seed_key`);
  * output / cache dirs in :data:.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from imswitch.improcess.model.acquisition_folders import walk_sources

from qtpy import QtCore

from imswitch.imcommon.model.logging import initLogger


#: Suffixes that name a dataset. Used to tell a store from a container: a
#: directory carrying one of these *is* the data, rather than a folder of it.
_STORE_SUFFIX = (
    ".zarr",
    ".h5",
    ".hdf5",
)

#: Of those, the ones stored as a directory. A plain *file* carrying such a
#: suffix is malformed rather than a dataset, so the watcher passes it over.
_DIR_STORE_SUFFIX = (
    ".zarr",
)
# Session monitors finalized TIFFs as finite raw sources. The older Live
# stream discovery must not treat them as streamable datasets.
_SESSION_TIFF_SUFFIX = (".tif", ".tiff")
# These are *notifications only*. They are not raw stores and must never be
# opened as raw data by Session discovery or a live reader.
_SESSION_ACQUISITION_AUX_SUFFIX = (
    ".hdf5.partial", ".h5.partial",
    ".hdf5.lapse-stopped.json", ".h5.lapse-stopped.json",
    ".zarr.lapse-stopped.json",
)


class DirectoryWatcher(QtCore.QObject):
    """Observe immediate dataset/container entries of one root folder."""

    sigEntryFound = QtCore.Signal(str)  # absolute path of a newly-seen entry
    sigEntryChanged = QtCore.Signal(str)  # already-seen entry whose stat changed
    sigFoldersChanged = QtCore.Signal(object)  # Session organizational paths
    sigEntryRemoved = QtCore.Signal(str)  # previously-seen entry no longer present

    def __init__(
        self,
        root_path: str,
        *,
        poll_interval_ms: int = 1000,
        include_tiff_files: bool = False,
        session_results_root: str | Path | None = None,
        known_acquisition_folders=None,
        parent=None,
    ) -> None:
        """
        Args:
            root_path: Folder to watch for new entries.
            poll_interval_ms: Delay between scans once started.
            include_tiff_files: Include finite TIFF raw files for Session only.
            parent: Optional Qt parent (keeps the watcher on its thread).
        """
        super().__init__(parent)
        self._root_path = root_path
        self._include_tiff_files = bool(include_tiff_files)
        self._session_results_root = (Path(session_results_root).resolve()
                                      if session_results_root is not None else None)
        self._known_acquisition_folders = known_acquisition_folders
        self._acquisition_manifests: dict[Path, Path] = {}
        self._snapshot_folders: set[Path] = set()
        self._published_folders: set[Path] = set()
        self._logger = initLogger(self, tryInheritParent=False)
        self._seen_entries: set[str] = set()
        self._entry_signatures: dict[str, tuple] = {}
        # Optional metadata paths let Session observe a growing Zarr store
        # without recursively scanning every historical store.  The normal
        # watcher remains a cheap immediate-entry stat diff.
        self._detail_paths: dict[str, tuple[str, ...]] = {}
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(poll_interval_ms)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        """Begin polling: one scan now, then every ``poll_interval_ms``.

        Does not clear the seen-set, so only the first start after construction
        emits pre-existing folders.
        """
        self._tick()
        self._timer.start()

    def stop(self) -> None:
        """Stop polling. The seen-set is kept, so a later :meth:`start` does not
        re-emit folders already seen this session.
        """
        self._timer.stop()

    def reset(self) -> None:
        """Forget every seen sub-directory; the next scan re-emits all of them.

        Wired to the future hard-reset button.
        """
        self._seen_entries.clear()
        self._entry_signatures.clear()
        self._published_folders.clear()
        self._snapshot_folders.clear()
        self._acquisition_manifests.clear()

    def set_detail_paths(self, detail_paths: dict[str, list[str] | tuple[str, ...]]) -> None:
        """Track selected metadata files beneath watched entries.

        This is intentionally opt-in.  Session supplies metadata paths only
        for currently relevant Zarr acquisitions; completed historical stores
        therefore remain on the original O(1)-per-entry stat path.
        """
        normalized = {}
        for entry, paths in (detail_paths or {}).items():
            key = os.path.abspath(os.path.expanduser(str(entry)))
            normalized[key] = tuple(sorted({
                os.path.abspath(os.path.expanduser(str(path)))
                for path in (paths or ())
            }))
        previous = self._detail_paths
        self._detail_paths = normalized
        if self._session_results_root is not None:
            # Preserve the last observed base stat and previously tracked
            # detail stats. Adding a detail must not swallow a real change
            # that occurred between poll and asynchronous catalog refresh.
            for path, signature in tuple(self._entry_signatures.items()):
                if previous.get(path, ()) == normalized.get(path, ()):
                    continue
                if Path(path) in self._acquisition_manifests:
                    continue  # manifest signature is independent of details
                old_details = dict(signature[3:])
                self._entry_signatures[path] = signature[:3] + tuple(
                    (detail, old_details[detail] if detail in old_details
                     else self._detail_signature(detail))
                    for detail in normalized.get(path, ())
                )
            return
        # The caller normally establishes this immediately after the initial
        # baseline.  Refresh signatures here so enabling detail tracking does
        # not manufacture a change event for an already-known entry.
        for path in tuple(self._seen_entries):
            try:
                stat = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            self._entry_signatures[path] = self._signature_from_stat(
                stat, os.path.isdir(path), self._detail_paths.get(path, ())
            )

    @property
    def running(self) -> bool:
        """Whether the poll timer is active."""
        return self._timer.isActive()

    def scan_once(self) -> list[str]:
        """Return newly-seen entry paths since the last scan, sorted.

        Immediate entries only. Every sub-directory is reported -- whether
        it is a container or a ``.zarr`` store is :class:`JobQueue`'s call,
        not this one's. Files are reported only when their suffix names a
        single-*file* dataset, so a stray ``.txt`` and a ``.zarr`` that is
        somehow a plain file are both passed over.

        No name is excluded by convention. A folder holding no dataset --
        an output directory, a cache -- simply never resolves into a job,
        and one that does is checked against the selected reconstructor
        before anything starts. A name list could never be exhaustive, so
        the real filter is the one that reads what is actually there.

        Updates the seen-set; emits nothing. Called by the timer slot and
        directly by tests. Returns ``[]`` (and logs a warning) if the root
        is unreadable.
        """
        new_entries, _changed, _removed = self.scan_updates()
        return new_entries

    @staticmethod
    def _detail_signature(path: str):
        try:
            stat = os.stat(path, follow_symlinks=False)
        except OSError:
            return None
        return (int(stat.st_mtime_ns), int(stat.st_size), bool(os.path.isdir(path)))

    @classmethod
    def _signature_from_stat(cls, stat, is_dir: bool, detail_paths=()) -> tuple:
        signature = (int(stat.st_mtime_ns), int(stat.st_size), bool(is_dir))
        if not detail_paths:
            return signature
        return signature + tuple(
            (path, cls._detail_signature(path)) for path in detail_paths
        )

    @classmethod
    def _signature(cls, entry, detail_paths=()) -> tuple:
        """Cheap signature used only to notice that a root entry changed.

        Directory mtimes change when children are created/removed, which lets a
        Session refresh a logical time lapse while later timepoint stores appear
        inside the already-seen root entry.  Files use size + mtime so a growing
        single-file recording is noticed as well.  Nothing is opened here.
        """
        stat = entry.stat(follow_symlinks=False)
        return cls._signature_from_stat(stat, entry.is_dir(), detail_paths)

    def _snapshot(self) -> dict[str, tuple[int, int, bool]] | None:
        """Current immediate watchable entries and their cheap signatures.

        ``None`` means the root could not be read.  Keep that distinct from an
        empty-but-readable directory so a transient filesystem error cannot be
        mistaken for removal of every previously seen Session entry.
        """
        if self._session_results_root is not None:
            return self._session_snapshot()
        try:
            with os.scandir(self._root_path) as root_dir:
                current: dict[str, tuple] = {}
                for entry in root_dir:
                    try:
                        name = entry.name.lower()
                        is_dataset_file = (
                            (name.endswith(_STORE_SUFFIX) or
                             name.endswith(_SESSION_ACQUISITION_AUX_SUFFIX) or
                             (self._include_tiff_files and
                              name.endswith(_SESSION_TIFF_SUFFIX)))
                            and not name.endswith(_DIR_STORE_SUFFIX)
                        )
                        if entry.is_dir() or is_dataset_file:
                            path = os.path.abspath(entry.path)
                            current[path] = self._signature(
                                entry, self._detail_paths.get(path, ())
                            )
                    except OSError:
                        continue
                return current
        except OSError as e:
            self._logger.warning(f"Cannot scan {self._root_path}: {e}")
            return None

    def _session_snapshot(self) -> dict | None:
        """Enumerate organizational folders, never tile or Zarr contents.

        Fail closed on a directory read error: a partial snapshot is not a
        deletion or a safe new Auto baseline. Retry on the next poll.
        """
        root = Path(self._root_path).resolve()
        folders: set[Path] = set()
        known = dict(self._acquisition_manifests)
        if self._known_acquisition_folders is not None:
            known.update(self._known_acquisition_folders())
        manifests = {}
        current = {}
        try:
            for source in walk_sources(root, root, self._session_results_root, folders,
                                       known=known, strict=True,
                                       auxiliary_suffixes=_SESSION_ACQUISITION_AUX_SUFFIX):
                if source.name in {'tiles.json', 'timelapse.json'}:
                    # Observe the acquisition directory's identity, but only
                    # the manifest's stat. Tile writes do not trigger probes.
                    entry = source.parent
                    manifests[entry] = source
                    current[str(entry)] = ('manifest', str(source),
                                           self._detail_signature(str(source)))
                else:
                    stat = source.stat(follow_symlinks=False)
                    current[str(source)] = self._signature_from_stat(
                        stat, source.is_dir(), self._detail_paths.get(str(source), ()))
        except (OSError, RuntimeError) as exc:
            self._logger.warning(f"Cannot scan Session {root}: {exc}")
            return None
        self._snapshot_folders = folders
        self._acquisition_manifests = manifests
        return current

    @property
    def observed_entries(self) -> frozenset[str]:
        return frozenset(self._seen_entries)

    @property
    def organizational_folders(self) -> set[Path]:
        return set(self._snapshot_folders)

    def snapshot_entries(self) -> list[str]:
        """Return all currently watchable immediate entries, without mutating state.

        This is used when another consumer attaches to a Session-owned watcher
        after it has already been running.  In particular the legacy Live UI can
        seed its own queue without resetting the Session watcher's seen-set.
        """
        snapshot = self._snapshot()
        return sorted(snapshot or {})

    def scan_updates(self) -> tuple[list[str], list[str], list[str]]:
        """Return ``(new, changed, removed)`` since the previous scan.

        ``scan_once`` remains the compatibility API and returns only ``new``.
        The richer update stream lets Session incrementally reconcile its catalog
        while the existing live queue can continue listening only for new entries.
        """
        current = self._snapshot()
        if current is None:
            # Preserve the previous discovery state on a transient read error,
            # matching the old ``scan_once`` behavior.
            return [], [], []
        return self._diff_snapshot(current)

    def _diff_snapshot(self, current: dict) -> tuple[list[str], list[str], list[str]]:
        current_paths = set(current)
        previous_paths = set(self._seen_entries)

        new_entries = sorted(current_paths - previous_paths)
        changed_entries = sorted(
            path
            for path in current_paths & previous_paths
            if self._entry_signatures.get(path) != current.get(path)
        )
        removed_entries = sorted(previous_paths - current_paths)

        self._seen_entries = current_paths
        self._entry_signatures = current
        return new_entries, changed_entries, removed_entries

    @QtCore.Slot()
    def _tick(self) -> None:
        """Timer slot: publish the same snapshot used for an explicit drain."""
        self.poll_now()

    def poll_now(self) -> bool:
        """Publish pending changes, returning False if a baseline is unreadable.

        Session drains while Auto is still off (or using its previous target),
        so already-present entries are observed without losing catalog updates.
        """
        current = self._snapshot()
        if current is None:
            return False
        new_entries, changed_entries, removed_entries = self._diff_snapshot(current)
        if self._session_results_root is not None and self._published_folders != self._snapshot_folders:
            self._published_folders = set(self._snapshot_folders)
            self.sigFoldersChanged.emit(set(self._snapshot_folders))
        for path in new_entries:
            self.sigEntryFound.emit(path)
        for path in changed_entries:
            self.sigEntryChanged.emit(path)
        for path in removed_entries:
            self.sigEntryRemoved.emit(path)
        return True


@dataclass(frozen=True)
class DiscoveredJob:
    """A root entry resolved to a startable job.

    Attributes:
        seed_path: The dataset to open first. For a container that is its
            timepoint-0 store; for a single dataset it is the entry itself.
        job_path: The root entry this was resolved from. Names the job, and
            is what goes back into the queue if it cannot start yet.
    """

    seed_path: str
    job_path: str


def _seed_key(name: str) -> str:
    """Sort key that puts a timelapse's timepoint-0 store first.

    Returns the store name from the ``"scan"`` marker onward
    (``"exp_scan__00__CAM.zarr"`` -> ``"scan__00__CAM.zarr"``). Sorting sibling
    names by this key is enough to pick the seed: ``scan0`` / ``scan_00`` /
    ``scan__00__`` is always the lexical minimum of a ``scanN`` family, padded
    or not, because the character right after ``"scan"`` is ``'0'`` for
    timepoint 0 and ``'1'``-``'9'`` for every other timepoint. The key is *not*
    a correct total order for unpadded names (``scan10`` sorts before
    ``scan2``) -- only ``sorted(...)[0]`` is meaningful.

    Raises:
        ValueError: ``name`` contains no ``"scan"`` marker.
    """
    i = name.find("scan")
    if i < 0:
        raise ValueError(f"timepoint store name has no 'scan' marker: {name!r}")
    return name[i:]


def _pick_seed(names: list[str]) -> str:
    """The timepoint-0 store among sibling per-timepoint stores.

    Prefers the ``"scan"``-marker ordering (:func:`_seed_key`), falling back to
    a plain lexical minimum when no sibling carries the marker. The fallback is
    not cosmetic: ``_seed_key`` *raises* on an unmarked name, so one oddly-named
    store would otherwise take down the controller's whole heartbeat rather than
    just its own folder.
    """
    marked = [n for n in names if "scan" in n]
    if marked:
        return sorted(marked, key=_seed_key)[0]
    return sorted(names)[0]


class JobQueue:
    """Pending root entries, resolved to jobs on demand.

    Fed by ``DirectoryWatcher.sigEntryFound``. Pure and synchronous: no Qt
    and no store opening -- only ``os.listdir`` on pending containers, so
    a half-written store is never touched here. *What* a resolved job turns
    out to be is settled later, by probing it. The controller calls
    :meth:`next_ready` on its heartbeat and starts one job at a time.
    """

    def __init__(self) -> None:
        self._pending_jobs: list[str] = []

    def add(self, entry: str) -> None:
        """Register a root entry as pending.

        Idempotent -- an entry already pending is ignored.
        """
        if entry not in self._pending_jobs:
            self._pending_jobs.append(entry)

    @classmethod
    def resolve_entry(cls, job_path: str) -> DiscoveredJob | None:
        """Resolve one watched root entry exactly as :meth:`next_ready` does.

        This is the legacy standalone DirectoryWatcher start boundary.
        Session already has resolved logical source references.
        """
        seed_path = cls._resolve_seed(job_path)
        if seed_path is None:
            return None
        return DiscoveredJob(seed_path, job_path)

    def next_ready(self) -> DiscoveredJob | None:
        """Return the first pending entry that is now startable, or ``None``.

        An entry resolves in one of two ways:

        * a **container** -- a directory whose own name carries no store suffix
          -- resolves once it holds at least one store, seeded by the
          timepoint-0 one (see :func:`_pick_seed`);
        * anything else is itself the dataset: a single file, or a directory
          that *is* a store because its name says so (``measurement.zarr``).

        Entries are walked in insertion order and the first that resolves is
        removed from the queue. One that does not -- a folder a recording has
        created but not yet written into, or one that cannot be listed -- stays
        pending for a later call, because that is the ordinary state of a
        recording that has only just started.
        """
        for job_path in list(self._pending_jobs):
            discovered = self.resolve_entry(job_path)
            if discovered is None:
                continue
            self._pending_jobs.remove(job_path)
            return discovered

        return None

    @staticmethod
    def _resolve_seed(job_path: str) -> str | None:
        """The dataset to open first for ``job_path``, or ``None`` if not yet.

        ``None`` is the "still waiting" answer and never an error, so the
        caller leaves such an entry pending rather than dropping it.
        """
        if not os.path.exists(job_path):
            # Reported by the watcher but not there when asked. Without this
            # the else-branch below would hand it out as a single dataset,
            # since 'not a directory' and 'not there at all' look alike.
            return None

        is_container = (
            os.path.isdir(job_path)
            and not job_path.lower().endswith(_STORE_SUFFIX)
        )
        if not is_container:
            return job_path

        try:
            names = os.listdir(job_path)
        except OSError:
            return None

        stores = [n for n in names if n.lower().endswith(_STORE_SUFFIX)]
        if not stores:
            # Created but not yet written into. Ordinary, not a failure.
            return None
        return os.path.join(job_path, _pick_seed(stores))


    def reset(self) -> None:
        """Drop all pending entries (the hard-reset button).

        Checks if the list of pending jobs is empty or not. If the list
        is not empty, then the pending jobs will be cleared.
        """
        if self._pending_jobs:
            self._pending_jobs.clear()

    def __len__(self) -> int:
        """Number of pending entries."""
        return len(self._pending_jobs)


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
