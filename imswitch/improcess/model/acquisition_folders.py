"""Lightweight filesystem boundaries for Session discovery (no image IO)."""
from pathlib import Path
import json
import re
import stat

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


def walk_sources(entry: Path, root: Path, results: Path, folders: set[Path], *,
                 known=None, auxiliary_suffixes=(), strict=False, checkpoint=None):
    """Yield source paths; descend only into ordinary organizational folders."""
    if checkpoint is not None:
        checkpoint()
    try:
        # Do not resolve a symlink/junction loop before rejecting it.
        if entry.is_symlink() or getattr(entry, 'is_junction', lambda: False)():
            return
        resolved = entry.resolve()
        if not resolved.is_relative_to(root) or resolved.is_relative_to(results):
            return
        mode = entry.stat(follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            if entry.name.lower().endswith('.zarr'):
                yield entry
                return
            # A previously identified run remains atomic even while its
            # manifest is temporarily missing. Avoid parsing known series
            # manifests on every filesystem poll.
            remembered = (known or {}).get(entry)
            boundary = None if strict and remembered is not None else acquisition_manifest(entry)
            if boundary or entry in (known or {}):
                yield boundary[1] if boundary else known[entry]
                return
            folders.add(entry)
            for child in sorted(entry.iterdir(), key=lambda p: p.name.lower()):
                yield from walk_sources(child, root, results, folders, known=known,
                                        auxiliary_suffixes=auxiliary_suffixes, strict=strict,
                                        checkpoint=checkpoint)
        elif stat.S_ISREG(mode) and entry.name.lower().endswith(_RAW_SUFFIXES + tuple(auxiliary_suffixes)):
            yield entry
    except FileNotFoundError:
        if strict and entry == root:
            raise
    except (OSError, RuntimeError):
        if strict:
            raise


def auto_source_supported(dataset, reconstructor) -> bool:
    """Only source compatibility, independent of discovery/readiness/scope."""
    kind = getattr(dataset, 'kind', '')
    accepted = getattr(reconstructor, 'accepted_source_kinds', ('image',))
    if kind == 'tiling-timelapse':
        return False
    if kind == 'tiling':
        return 'tiling-manifest' in accepted
    if getattr(reconstructor, 'consumes_logical_lapse', False):
        return kind == 'time-lapse'
    # Tiling mosaic accepts image inputs for legacy tile-file Quick Load;
    # an independent Session scan is not a mosaic acquisition.
    if getattr(reconstructor, 'id', '') == 'tiling-mosaic':
        return False
    return 'image' in accepted or (kind == 'time-lapse' and 'time-lapse' in accepted)
