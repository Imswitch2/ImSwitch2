"""Lightweight filesystem boundaries for Session discovery (no image IO)."""
from pathlib import Path
import json
import re

FOLDER_KINDS = frozenset({'tiling', 'tiling-timelapse'})
_RAW_SUFFIXES = ('.h5', '.hdf5', '.hdf', '.tif', '.tiff')


def acquisition_manifest(folder: Path) -> tuple[str, Path] | None:
    series = folder / 'timelapse.json'
    manifest = folder / 'tiles.json'
    if series.exists():
        try:
            if series.is_symlink():
                raise ValueError("Linked manifest")
            kind = json.loads(series.read_text(encoding='utf-8')).get('kind')
        except (OSError, ValueError, AttributeError):
            kind = None
        if kind == 'tiling' or (kind is None and _series_name(folder)):
            return 'tiling-timelapse', series
    if manifest.exists() or re.fullmatch(r'tiling_(?:\d{8}_)?\d{6}(?:_\d+)?', folder.name, re.I):
        return 'tiling', manifest
    if _series_name(folder) and not series.exists():
        return 'tiling-timelapse', series
    return None


def _series_name(folder: Path) -> bool:
    return bool(re.fullmatch(r'timelapse_\d{8}_\d{6}(?:_\d+)?', folder.name, re.I))


def walk_sources(entry: Path, root: Path, results: Path, folders: set[Path], *, known=None):
    """Yield source paths; descend only into ordinary organizational folders."""
    try:
        resolved = entry.resolve()
        if (entry.is_symlink() or getattr(entry, 'is_junction', lambda: False)()
                or not resolved.is_relative_to(root)
                or resolved.is_relative_to(results)):
            return
        if entry.is_dir():
            if entry.name.lower().endswith('.zarr'):
                yield entry
                return
            boundary = acquisition_manifest(entry)
            if boundary or entry in (known or {}):
                yield boundary[1] if boundary else known[entry]
                return
            folders.add(entry)
            for child in sorted(entry.iterdir(), key=lambda p: p.name.lower()):
                yield from walk_sources(child, root, results, folders, known=known)
        elif entry.is_file() and entry.name.lower().endswith(_RAW_SUFFIXES):
            yield entry
    except (OSError, RuntimeError):
        return


def interim_auto_source(session, dataset) -> bool:
    """P1 safety boundary until recursive Monitor/exact-folder Auto (P3)."""
    if getattr(dataset, 'kind', '') in FOLDER_KINDS:
        return False
    root = getattr(session, 'raw_root', None)
    if root is None:
        return True  # compatibility for non-filesystem adapters
    paths = [getattr(dataset, "primary_path", None),
             *(ref.path for ref in getattr(dataset, "source_refs", ()))]
    try:
        return all(Path(path).resolve().parent == Path(root).resolve() for path in paths)
    except (OSError, RuntimeError, TypeError):
        return False
