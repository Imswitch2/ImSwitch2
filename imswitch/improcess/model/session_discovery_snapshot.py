"""Runtime, stat-only fingerprints for Session Review -> Monitor catch-up.

No container opening, pixel reads or persistent cache. The acquisition family
is deliberately broader than the metadata resolver: similar names can cause an
extra read, but are never used to assert a logical acquisition identity.
"""
from pathlib import Path
import re


_LAPSE_MARKER = re.compile(r"_(time|scan)\d+(?=\D)", re.IGNORECASE)
_ZARR_MARKERS = (".zattrs", ".zgroup", ".zarray", ".zmetadata", "zarr.json")


def acquisition_family(path: Path) -> tuple:
    # Use the first possible marker, conservatively including all detector
    # suffixes, index widths and formats. Actual grouping remains the job of
    # discover_time_lapse, which also verifies recording metadata.
    match = _LAPSE_MARKER.search(path.name)
    if match is not None:
        return (path.parent, path.name[:match.start()].casefold(), match.group(1).lower())
    return (path,)


def _stat(path: Path) -> tuple | None:
    try:
        stat = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino)


def zarr_details(root: Path, dataset: str | None) -> set[Path]:
    """Known metadata locations, without enumerating array chunks."""
    bases = {root, root / "0"}
    if dataset:
        node = root
        for part in str(dataset).strip("/").split("/"):
            if part in {"", ".", ".."}:
                return set()
            node = node / part
            bases.add(node)
        bases.update((node / "data", node / "metadata", node / "0"))
    return {base / marker for base in bases for marker in _ZARR_MARKERS}


def source_stamp(path: Path, details=(), *, presence=(), previous=None) -> tuple:
    """Stat a physical source and known metadata markers, never its pixels.

    Preserve the original stamps when learning detail paths after discovery.
    Missing manifests/markers are valid observations; other IO failures are not.
    """
    paths = {path, *details}
    if path.suffix.lower() == ".zarr":
        paths.update(zarr_details(path, None))
    if path.name in {"tiles.json", "timelapse.json"}:
        paths.add(path.parent)
    old = dict(previous or ())
    stamps = [(item, old[item] if item in old else _stat(item))
              for item in sorted(paths)]
    # Tile payload contents are not catalog metadata. Observe only presence,
    # and only at manifest-declared paths, never enumerate the acquisition.
    for item in sorted(set(presence) - paths):
        stamps.append((item, old[item] if item in old else _stat(item) is not None))
    return tuple(stamps)
