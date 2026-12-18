"""Make h5py able to read HDF5 files written with the optional zstd/lz4 filters.

Storage profiles (``imcontrol/model/storage_profiles.py``) can write HDF5 image
data with Zstandard or LZ4, filters that ship in the optional ``hdf5plugin``
package. h5py only knows them once that package has been imported, so every
place that reads recordings imports it through :func:`register_hdf5_filters`
first. Without ``hdf5plugin`` this does nothing: gzip and uncompressed files,
which is everything older versions wrote, need no plugin.
"""
from __future__ import annotations

__all__ = ["register_hdf5_filters"]

_attempted = False
_available = False


def register_hdf5_filters() -> bool:
    """Import ``hdf5plugin`` (registering its filters with HDF5) once per
    process. True when the filters are registered; False, silently, when the
    package is not installed or does not import."""
    global _attempted, _available
    if not _attempted:
        _attempted = True
        try:
            import hdf5plugin  # noqa: F401 - the import registers the filters
            _available = True
        except Exception:  # noqa: BLE001 - a broken optional install is "missing"
            _available = False
    return _available
