"""Qt-free Session watcher baseline, shared by startup and periodic polling."""
from dataclasses import dataclass
import os
from pathlib import Path

from imswitch.improcess.model.acquisition_folders import FOLDER_KINDS, walk_sources

# Notifications only, never raw stores.
_SESSION_ACQUISITION_AUX_SUFFIX = (
    ".hdf5.partial", ".h5.partial",
    ".hdf5.lapse-stopped.json", ".h5.lapse-stopped.json",
    ".zarr.lapse-stopped.json",
)


def detail_signature(path: str):
    try:
        stat = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return (int(stat.st_mtime_ns), int(stat.st_size), bool(os.path.isdir(path)))


def signature_from_stat(stat, is_dir: bool, detail_paths=()) -> tuple:
    return (int(stat.st_mtime_ns), int(stat.st_size), bool(is_dir)) + tuple(
        (path, detail_signature(path)) for path in detail_paths
    )


@dataclass(frozen=True)
class SessionWatchSnapshot:
    entries: dict[str, tuple]
    folders: set[Path]
    manifests: dict[Path, Path]


def capture_session_watch_snapshot(root, results, *, known=None, detail_paths=None,
                                   checkpoint=None) -> SessionWatchSnapshot:
    """Strict filesystem observation without opening raw stores or Qt objects."""
    root = Path(root).resolve()
    folders: set[Path] = set()
    manifests = {}
    current = {}
    for source in walk_sources(root, root, results, folders, known=known, strict=True,
                               auxiliary_suffixes=_SESSION_ACQUISITION_AUX_SUFFIX,
                               checkpoint=checkpoint):
        if source.name in {'tiles.json', 'timelapse.json'}:
            entry = source.parent
            manifests[entry] = source
            current[str(entry)] = ('manifest', str(source), detail_signature(str(source)))
        else:
            stat = source.stat(follow_symlinks=False)
            current[str(source)] = signature_from_stat(
                stat, source.is_dir(), (detail_paths or {}).get(str(source), ()))
    return SessionWatchSnapshot(current, folders, manifests)


def watch_reconcile_index(session, *, checkpoint=None) -> tuple[set[Path], set[Path]]:
    """Index canonical sources and unresolved manifests in a detached catalog."""
    root = Path(session.raw_root)
    known: set[Path] = set()
    pending: set[Path] = set()
    sources: set[str] = set()
    for dataset in session.datasets:
        if checkpoint is not None:
            checkpoint()
        paths = [getattr(dataset, "primary_path", None)]
        paths.extend(getattr(ref, "path", None) for ref in getattr(dataset, "source_refs", ()))
        sources.update(str(path) for path in paths if path)
        if (getattr(dataset, "kind", "") in FOLDER_KINDS
                and getattr(dataset, "acquisition_state", "") == "pending"):
            manifest = Path(dataset.primary_path)
            if manifest.is_file():
                pending.add(manifest.parent.resolve())
    for source in sources:
        if checkpoint is not None:
            checkpoint()
        try:
            path = Path(source).resolve()
        except (OSError, RuntimeError):
            continue
        if path.is_relative_to(root):
            known.add(path)
            known.update(parent for parent in path.parents if parent.is_relative_to(root))
    return known, pending
