"""Storage profiles: how a recording's image data is compressed and chunked.

Qt-free and free of recording logic: this module only says *what the file
writers should ask the libraries for* and *what ended up in the file*. The
storers in ``managers/RecordingManager.py`` call the per-format mapping
functions; the Recording code resolves a profile by name and refuses one that
cannot be written before a file exists.

A profile is a choice of codec, level, shuffle and chunking for the image
data array of a file. ``codec == "default"`` means "what this format did
before profiles existed" for every format, so the built-in ``Default``
profile writes exactly the layout older versions wrote (HDF5: gzip with the
shuffle filter; Zarr: the library's default compressor; TIFF: uncompressed).

Rules that hold throughout:

* **No silent fallback.** A codec that this format cannot hold, or whose
  optional library is missing, is refused by :func:`availability` with the
  reason and the way out. The writer never substitutes another codec.
* **Lossless only.** Every codec here is lossless. ``dtype`` stays
  ``"native"``: the field exists so files and JSON keep a stable schema, and
  any other value is refused until a conversion is implemented and tested.
* **What was written is recorded** (:meth:`StorageProfile.describe_for`), not
  what was asked for: RAM-mode HDF5 is uncompressed whatever the profile says,
  and the record says so.

Settings that do not exist in a format (shuffle in TIFF, chunking in TIFF)
are ignored for that format and listed under ``ignored`` in the record, so a
profile can be used for every format.

User profiles live in ``<config dir>/storage_profiles.json``
(:func:`default_user_profiles_path`); built-in names cannot be shadowed.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import re
import tempfile
from dataclasses import dataclass, fields
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import numpy as np

__all__ = [
    "BUILTIN_PROFILES", "CODECS", "DEFAULT_PROFILE", "DEFAULT_PROFILE_NAME", "FORMATS",
    "MAX_CHUNK_BYTES", "MAX_CHUNK_FRAMES", "StorageProfile", "StorageProfileError", "StorageRefusedError",
    "TARGET_CHUNK_BYTES", "all_profiles", "availability", "builtin_profile",
    "chunk_size_problem", "default_chunk_frames", "default_user_profiles_path",
    "hdf5_dataset_kwargs",
    "load_user_profiles", "resolve_profile", "save_user_profiles",
    "tiff_write_kwargs", "zarr_array_kwargs",
]

#: Version of the JSON written for a profile and of the user file.
SCHEMA_VERSION = 1

#: Chunk size the default rule aims at; frames per chunk are capped by
#: :data:`MAX_CHUNK_FRAMES` (the writer's batch size). Both mirror the
#: recording writer; ``test_storage_profiles_recording`` pins that they agree.
TARGET_CHUNK_BYTES = 4 * 1024 * 1024
MAX_CHUNK_FRAMES = 32

#: The most bytes one on-disk chunk may hold when a profile sets the chunk
#: size. HDF5 (before library version 2.0) cannot write a chunk of 4 GiB or
#: more and a chunk is read and decompressed whole, so 1 GiB leaves a wide
#: margin. A profile that would exceed it is refused before a recording starts
#: (:func:`chunk_size_problem`); the chunk rule never goes beyond it.
MAX_CHUNK_BYTES = 1 << 30

FORMATS = ("HDF5", "ZARR", "TIFF")

#: ``default`` = what the format does without a profile. ``zlib`` and
#: ``deflate`` are one thing under two names; ``gzip`` is the same deflate
#: family and is written as TIFF's deflate / HDF5's gzip filter.
CODECS = ("default", "none", "gzip", "zlib", "deflate", "lzf", "zstd", "lz4", "lzw")
_DEFLATE_FAMILY = ("gzip", "zlib", "deflate")

DEFAULT_PROFILE_NAME = "Default"
_MAX_NAME_LENGTH = 64
_MAX_CHUNK_FRAMES_SETTABLE = 1_000_000
_MAX_CHUNK_BYTES_SETTABLE = 1 << 40


class StorageProfileError(ValueError):
    """A profile is invalid, unknown or cannot be written here. The message
    names what is wrong and what to do about it."""


class StorageRefusedError(RuntimeError):
    """A recording or snap was refused before it started because the storage
    profile cannot write it or a start check (the metadata template) says no.
    The message is the reason, meant to be shown to the operator."""


# --------------------------------------------------------------------------
# the profile

@dataclass(frozen=True)
class StorageProfile:
    """One named way of writing image data. See the module docstring."""
    name: str
    codec: str = "default"
    #: Compression level; None = the library's default for the codec.
    level: Optional[int] = None
    #: Byte-shuffle filter; None = the format's default (HDF5: on whenever a
    #: codec is used, as before profiles; Zarr: Blosc's own).
    shuffle: Optional[bool] = None
    #: Frames per chunk; None = today's rule (see :func:`default_chunk_frames`).
    chunk_frames: Optional[int] = None
    #: Chunk size the default rule aims at; None = :data:`TARGET_CHUNK_BYTES`.
    chunk_bytes: Optional[int] = None
    #: ``"native"``: write what the detector delivers. Nothing else yet.
    dtype: str = "native"
    description: str = ""

    def __post_init__(self):
        problems = self.problems()
        if problems:
            raise StorageProfileError(
                f'Storage profile {self.name!r}: ' + '; '.join(problems))

    # -- validation ------------------------------------------------------

    def problems(self) -> List[str]:
        """Everything wrong with this profile, independent of the format."""
        found: List[str] = []
        if not isinstance(self.name, str) or not self.name.strip():
            found.append('the name is empty')
        elif (self.name != self.name.strip() or len(self.name) > _MAX_NAME_LENGTH
              or re.search(r'[\x00-\x1f\x7f]', self.name)):
            found.append(f'the name must be at most {_MAX_NAME_LENGTH} characters, '
                         f'without control characters or surrounding spaces')
        if self.codec not in CODECS:
            found.append(f'codec {self.codec!r} is not one of {", ".join(CODECS)}')
        else:
            found.extend(_level_problems(self.codec, self.level))
        if self.shuffle is not None and not isinstance(self.shuffle, bool):
            found.append('shuffle must be true, false or empty')
        if self.shuffle and self.codec in ("none",):
            found.append('shuffle needs a codec; with codec "none" nothing is compressed')
        for label, value, top in (
                ('chunk_frames', self.chunk_frames, _MAX_CHUNK_FRAMES_SETTABLE),
                ('chunk_bytes', self.chunk_bytes, _MAX_CHUNK_BYTES_SETTABLE)):
            if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int)
                    or not 1 <= value <= top):
                found.append(f'{label} must be a whole number from 1 to {top}, or empty')
        if self.dtype != "native":
            found.append(f'dtype {self.dtype!r} is not supported yet; '
                         f'only "native" (what the detector delivers)')
        if not isinstance(self.description, str):
            found.append('description must be text')
        return found

    # -- JSON ------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def to_json(self) -> str:
        """Compact JSON of the profile: what ``Recording:StorageProfile`` holds."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Any) -> "StorageProfile":
        """The profile ``data`` describes. Unknown fields are refused rather
        than dropped: a typo would otherwise silently write a different file."""
        if not isinstance(data, Mapping):
            raise StorageProfileError(
                f'a profile must be a JSON object, not {type(data).__name__}')
        known = {f.name for f in fields(cls)}
        unknown = sorted(str(k) for k in data if k not in known)
        if unknown:
            raise StorageProfileError(
                f'unknown field(s) {", ".join(unknown)}; known: {", ".join(sorted(known))}')
        if 'name' not in data:
            raise StorageProfileError('the profile has no "name"')
        return cls(**{k: data[k] for k in known if k in data})

    # -- per format ------------------------------------------------------

    def describe_for(self, fmt: Any, *, dtype: Any = None, frame_shape: Any = None,
                     n_frames: Optional[int] = None, ram: bool = False) -> Dict[str, Any]:
        """A JSON-able record of what is written to a ``fmt`` file with this
        profile: the codec and filter settings actually requested from the
        library, the chunking rule (and the chunk frames when ``dtype`` and
        ``frame_shape`` are given; ``n_frames`` only for a fixed-size
        snapshot), and the library versions. ``ram`` records HDF5 written
        to memory, which is uncompressed."""
        fmt = _format_name(fmt)
        record: Dict[str, Any] = {
            "schema": SCHEMA_VERSION,
            "profile": self.name,
            "format": fmt,
            "applies_to": "image data array",
        }
        ignored = _ignored_settings(self, fmt)
        if fmt == "HDF5":
            record.update(_describe_hdf5(self, ram))
        elif fmt == "ZARR":
            record.update(_describe_zarr(self))
        else:
            record.update(_describe_tiff(self))
        if fmt != "TIFF":
            record["chunking"] = _describe_chunking(
                self, dtype, frame_shape, n_frames)
        record["libraries"] = _library_versions(fmt, record.get("codec_key", self.codec))
        record.pop("codec_key", None)
        if ignored:
            record["ignored"] = ignored
        return record


def _level_problems(codec: str, level: Any) -> List[str]:
    if level is None:
        return []
    if isinstance(level, bool) or not isinstance(level, int):
        return [f'level must be a whole number or empty, not {level!r}']
    if codec in _DEFLATE_FAMILY:
        low, high = 0, 9
    elif codec == "zstd":
        low, high = 1, 22
    elif codec == "lz4":
        low, high = 0, 9
    else:
        return [f'codec {codec!r} has no level; leave it empty']
    if not low <= level <= high:
        return [f'level {level} is outside {low}..{high} for {codec}']
    return []


# --------------------------------------------------------------------------
# built-ins

BUILTIN_PROFILES: Tuple[StorageProfile, ...] = (
    StorageProfile(
        DEFAULT_PROFILE_NAME, "default",
        description="What ImSwitch has always written: HDF5 gzip with shuffle, "
                    "Zarr with the library's default compressor, uncompressed TIFF."),
    StorageProfile(
        "Uncompressed", "none",
        description="No compression in any format. Biggest files, no CPU cost, "
                    "readable everywhere."),
    StorageProfile(
        "Fast (lz4)", "lz4",
        description="LZ4: very fast, moderate size. HDF5 needs the hdf5plugin "
                    "package, Zarr uses Blosc; not available for TIFF."),
    StorageProfile(
        "Small (zstd)", "zstd", level=9,
        description="Zstandard level 9: files as small as gzip, written faster "
                    "in HDF5 (slow in TIFF). HDF5 needs hdf5plugin, TIFF needs "
                    "imagecodecs; Zarr uses Blosc."),
    StorageProfile(
        "Compatible (gzip)", "gzip",
        description="Deflate/gzip: readable by Fiji and plain h5py without "
                    "plugins (HDF5 gzip, TIFF deflate, Zarr gzip)."),
)

_BUILTIN_BY_NAME = {p.name.casefold(): p for p in BUILTIN_PROFILES}


def builtin_profile(name: str) -> Optional[StorageProfile]:
    """The built-in profile called ``name`` (case-insensitive), or None."""
    return _BUILTIN_BY_NAME.get(str(name).casefold())


# --------------------------------------------------------------------------
# chunking

def default_chunk_frames(dtype: Any, frame_shape: Iterable[int], *,
                         target_bytes: int = TARGET_CHUNK_BYTES) -> int:
    """Frames per on-disk chunk by today's rule: as many frames as fit in
    ``target_bytes``, at least one and at most :data:`MAX_CHUNK_FRAMES`, so a
    small ROI gets a full write batch, a big camera one or two frames."""
    frame_bytes = int(np.dtype(dtype).itemsize) * int(np.prod(tuple(frame_shape), dtype=np.int64))
    if frame_bytes <= 0:
        return 1
    return int(max(1, min(MAX_CHUNK_FRAMES, target_bytes // frame_bytes)))


def _frame_bytes(dtype: Any, frame_shape: Iterable[int]) -> int:
    return int(np.dtype(dtype).itemsize) * int(np.prod(tuple(frame_shape), dtype=np.int64))


def _requested_chunk_frames(profile: StorageProfile, dtype: Any, frame_shape: Iterable[int],
                            n_frames: Optional[int]) -> int:
    """Frames per chunk the profile asks for, before the byte cap."""
    if n_frames is None:
        if profile.chunk_frames is not None:
            return int(profile.chunk_frames)
        return default_chunk_frames(
            dtype, frame_shape, target_bytes=profile.chunk_bytes or TARGET_CHUNK_BYTES)
    if profile.chunk_frames is not None:
        return int(max(1, min(profile.chunk_frames, n_frames)))
    if profile.chunk_bytes is not None:
        return int(max(1, min(
            default_chunk_frames(dtype, frame_shape, target_bytes=profile.chunk_bytes),
            n_frames)))
    return 1


def _chunk_frames(profile: StorageProfile, dtype: Any, frame_shape: Iterable[int],
                  n_frames: Optional[int]) -> int:
    """Frames per chunk for ``profile``, never more than fit in
    :data:`MAX_CHUNK_BYTES` (one frame at least). ``n_frames`` None: a stream
    that grows; a number: a fixed array of that many frames (a snapshot),
    which keeps today's one frame per chunk unless the profile says otherwise."""
    frame_shape = tuple(frame_shape)
    frames = _requested_chunk_frames(profile, dtype, frame_shape, n_frames)
    frame_bytes = _frame_bytes(dtype, frame_shape)
    if frame_bytes > 0:
        frames = min(frames, max(1, MAX_CHUNK_BYTES // frame_bytes))
    return int(frames)


def chunk_size_problem(profile: StorageProfile, dtype: Any, frame_shape: Iterable[int]) -> str:
    """Why ``profile`` cannot chunk a stream of ``frame_shape`` frames of
    ``dtype``, or ``""``. A chunk above :data:`MAX_CHUNK_BYTES` is refused
    with the largest ``chunk_frames`` that fits, so it fails before a
    recording starts and not in the writer after the detectors are armed.
    The default rule (no ``chunk_frames``/``chunk_bytes``) never exceeds the
    cap with more than one frame, so the Default profile is never refused."""
    frame_shape = tuple(frame_shape)
    frames = _requested_chunk_frames(profile, dtype, frame_shape, None)
    frame_bytes = _frame_bytes(dtype, frame_shape)
    if frames <= 1 or frame_bytes <= 0 or frames * frame_bytes <= MAX_CHUNK_BYTES:
        return ""
    fits = max(1, MAX_CHUNK_BYTES // frame_bytes)
    shape = "x".join(str(int(n)) for n in frame_shape)
    return (f'storage profile {profile.name!r} would write chunks of {frames} frames of '
            f'{shape} {np.dtype(dtype).name} ({frames * frame_bytes / 2**30:.1f} GiB); '
            f'a chunk may hold at most {MAX_CHUNK_BYTES // 2**30} GiB, which is '
            f'{fits} frame(s) at this frame size. Lower chunk_frames to {fits} or less')


def _describe_chunking(profile, dtype, frame_shape, n_frames) -> Dict[str, Any]:
    if profile.chunk_frames is not None:
        rule = f"{profile.chunk_frames} frames per chunk"
    elif profile.chunk_bytes is not None:
        rule = (f"as many frames as fit in {profile.chunk_bytes} bytes "
                f"(1 to {MAX_CHUNK_FRAMES})")
    elif n_frames is not None:
        rule = "one frame per chunk (snapshot)"
    else:
        rule = (f"as many frames as fit in {TARGET_CHUNK_BYTES} bytes "
                f"(1 to {MAX_CHUNK_FRAMES})")
    record: Dict[str, Any] = {"rule": rule}
    if dtype is not None and frame_shape is not None:
        record["chunk_frames"] = _chunk_frames(profile, dtype, tuple(frame_shape), n_frames)
    return record


# --------------------------------------------------------------------------
# formats and libraries

def _format_name(fmt: Any) -> str:
    name = str(getattr(fmt, "name", fmt)).upper()
    if name in ("TIF", "OME-TIFF", "OMETIFF"):
        name = "TIFF"
    if name not in FORMATS:
        raise StorageProfileError(
            f'unknown file format {fmt!r}; known: {", ".join(FORMATS)}')
    return name


def _zarr_major() -> int:
    import zarr
    try:
        return int(str(zarr.__version__).split(".")[0])
    except (AttributeError, ValueError):
        return 2


def _version(package: str) -> Optional[str]:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _library_versions(fmt: str, codec: str) -> Dict[str, Optional[str]]:
    if fmt == "HDF5":
        names = ["h5py"] + (["hdf5plugin"] if codec in ("zstd", "lz4") else [])
    elif fmt == "ZARR":
        names = ["zarr", "numcodecs"]
    else:
        names = ["tifffile"] + (["imagecodecs"] if codec in ("zstd", "lzw") else [])
    return {name: _version(name) for name in names}


def _import_optional(module: str):
    """The module, or None when it is not installed or does not import."""
    try:
        return importlib.import_module(module)
    except Exception:  # noqa: BLE001 - a broken optional install is "missing"
        return None


def _ignored_settings(profile: StorageProfile, fmt: str) -> List[str]:
    ignored = []
    if fmt == "TIFF":
        if profile.shuffle is not None:
            ignored.append("shuffle (TIFF has none)")
        for label, value in (("chunk_frames", profile.chunk_frames),
                             ("chunk_bytes", profile.chunk_bytes)):
            if value is not None:
                ignored.append(f"{label} (TIFF pages are single frames)")
    elif fmt == "ZARR":
        uses_blosc = profile.codec in ("zstd", "lz4")
        if profile.shuffle is not None and not uses_blosc:
            ignored.append("shuffle (only the Blosc codecs, zstd and lz4, have one in Zarr)")
    return ignored


# Which codec each format can hold, and the way out when it cannot.
_FORMAT_CODECS = {
    "HDF5": ("default", "none", "gzip", "zlib", "deflate", "lzf", "zstd", "lz4"),
    "ZARR": ("default", "none", "gzip", "zlib", "deflate", "zstd", "lz4"),
    "TIFF": ("default", "none", "gzip", "zlib", "deflate", "lzw", "zstd"),
}

_WHY_NOT_IN_FORMAT = {
    ("HDF5", "lzw"): 'HDF5 has no LZW filter; use gzip, lzf, zstd or lz4',
    ("ZARR", "lzf"): 'Zarr has no LZF codec; use gzip, zstd or lz4',
    ("ZARR", "lzw"): 'Zarr has no LZW codec; use gzip, zstd or lz4',
    ("TIFF", "lzf"): 'TIFF has no LZF compression; use deflate, lzw or zstd',
    ("TIFF", "lz4"): 'TIFF has no LZ4 compression; use deflate (gzip), lzw or zstd',
}


def _level_range_for_format(profile: StorageProfile, fmt: str) -> Optional[str]:
    """A refusal for a level that this codec in this format cannot take."""
    level = profile.level
    if level is None:
        return None
    if fmt == "HDF5" and profile.codec == "lz4":
        return 'LZ4 in HDF5 (hdf5plugin) has no compression level; leave level empty'
    if fmt == "ZARR" and profile.codec in ("zstd", "lz4") and level > 9:
        return (f'zstd and lz4 are written through Blosc in Zarr, whose levels '
                f'run 0..9, not {level}')
    return None


def availability(profile: StorageProfile, fmt: Any, *, ram: bool = False) -> Tuple[bool, str]:
    """``(True, "")`` when ``profile`` can be written to ``fmt`` here, else
    ``(False, reason)`` naming what is missing and how to get it. The caller
    refuses the recording with this reason; nothing is ever substituted.
    ``ram``: HDF5 kept in memory is written uncompressed, so no codec is
    needed."""
    try:
        fmt = _format_name(fmt)
    except StorageProfileError as error:
        return False, str(error)
    problems = profile.problems()
    if problems:
        return False, f'storage profile {profile.name!r}: ' + '; '.join(problems)
    codec = profile.codec
    if fmt == "HDF5" and ram:
        return True, ""
    if codec not in _FORMAT_CODECS[fmt]:
        return False, (f'storage profile {profile.name!r} cannot be written as {fmt}: '
                       + _WHY_NOT_IN_FORMAT.get((fmt, codec), f'{fmt} has no {codec} codec'))
    levelWhy = _level_range_for_format(profile, fmt)
    if levelWhy:
        return False, f'storage profile {profile.name!r} cannot be written as {fmt}: {levelWhy}'
    why = _library_missing(codec, fmt)
    if why:
        return False, f'storage profile {profile.name!r} cannot be written as {fmt}: {why}'
    return True, ""


def _library_missing(codec: str, fmt: str) -> str:
    """Why ``codec`` cannot be written to ``fmt`` with what is installed, or ''."""
    if fmt == "HDF5":
        if codec in ("zstd", "lz4"):
            plugin = _import_optional("hdf5plugin")
            filters = getattr(plugin, "FILTERS", None) if plugin is not None else None
            if plugin is None or (filters is not None and codec not in filters):
                return (f'{codec} in HDF5 needs the hdf5plugin package, which is not '
                        f'installed (pip install hdf5plugin); readers need it too. '
                        f'gzip needs nothing extra')
        return ""
    if fmt == "ZARR":
        numcodecs = _import_optional("numcodecs")
        if numcodecs is None:
            return 'the numcodecs package is not installed (pip install numcodecs)'
        if codec in ("zstd", "lz4"):
            blosc = _import_optional("numcodecs.blosc")
            if blosc is None or codec not in getattr(blosc, "list_compressors", lambda: ())():
                return (f'this numcodecs build has no Blosc {codec}; reinstall numcodecs '
                        f'from a binary wheel (pip install --upgrade numcodecs)')
        if _zarr_major() >= 3 and codec in ("zlib", "deflate"):
            return ('zarr 3 has no zlib codec; use gzip, which every Zarr reader '
                    'supports')
        return ""
    # TIFF
    if codec in ("zstd", "lzw"):
        imagecodecs = _import_optional("imagecodecs")
        probe = f"{codec}_encode"
        try:
            getattr(imagecodecs, probe)(b"probe")
        except Exception:  # noqa: BLE001 - missing module or compiled-out codec
            return (f'{codec} in TIFF needs the imagecodecs package, which is not '
                    f'installed or lacks {codec} (pip install imagecodecs); readers '
                    f'need it too. deflate (gzip) needs nothing extra')
    return ""


# --------------------------------------------------------------------------
# HDF5

def hdf5_dataset_kwargs(profile: StorageProfile, dtype: Any, frame_shape: Iterable[int],
                        *, n_frames: Optional[int] = None, ram: bool = False) -> Dict[str, Any]:
    """Keyword arguments for ``h5py`` ``create_dataset`` of the image array:
    ``compression``, ``shuffle``, ``chunks`` (and ``compression_opts`` when a
    level is set). ``n_frames`` is None for a stream that grows, the frame
    count for a snapshot. ``ram``: written to memory, uncompressed.

    Raises :class:`StorageProfileError` when :func:`availability` says no."""
    ok, why = availability(profile, "HDF5", ram=ram)
    if not ok:
        raise StorageProfileError(why)
    frame_shape = tuple(int(n) for n in frame_shape)
    chunks = (_chunk_frames(profile, dtype, frame_shape, n_frames), *frame_shape)
    kwargs: Dict[str, Any]
    codec = profile.codec
    if ram or codec == "none":
        return {"compression": None, "shuffle": False, "chunks": chunks}
    if codec == "default":
        kwargs = {"compression": "gzip", "shuffle": True}
    elif codec in _DEFLATE_FAMILY:
        kwargs = {"compression": "gzip"}
        if profile.level is not None:
            kwargs["compression_opts"] = int(profile.level)
    elif codec == "lzf":
        kwargs = {"compression": "lzf"}
    else:  # zstd, lz4: availability() has checked hdf5plugin
        import hdf5plugin
        if codec == "zstd":
            filter_ = hdf5plugin.Zstd(clevel=int(profile.level) if profile.level is not None else 3)
        else:
            filter_ = hdf5plugin.LZ4()
        kwargs = dict(filter_)
    kwargs["shuffle"] = True if profile.shuffle is None else bool(profile.shuffle)
    kwargs["chunks"] = chunks
    return kwargs


def _describe_hdf5(profile: StorageProfile, ram: bool) -> Dict[str, Any]:
    codec = profile.codec
    if ram:
        return {"codec": "none (RAM mode)", "codec_key": "none", "level": None,
                "shuffle": False, "notes": [
                    "HDF5 kept in memory is written uncompressed (BytesIO); "
                    f"the profile asked for {codec}."]}
    if codec == "none":
        return {"codec": "none", "level": None, "shuffle": False}
    shuffle = True if profile.shuffle is None else bool(profile.shuffle)
    if codec == "default":
        return {"codec": "gzip", "codec_key": "gzip", "level": "library default (4)",
                "shuffle": shuffle,
                "notes": ["Default: gzip" + (" with shuffle" if shuffle else "")
                          + ", as before storage profiles"]}
    if codec in _DEFLATE_FAMILY:
        return {"codec": "gzip", "codec_key": "gzip",
                "level": profile.level if profile.level is not None else "library default (4)",
                "shuffle": shuffle}
    if codec == "lzf":
        return {"codec": "lzf", "codec_key": "lzf", "level": None, "shuffle": shuffle}
    if codec == "zstd":
        return {"codec": "zstd", "codec_key": "zstd",
                "level": profile.level if profile.level is not None else 3,
                "shuffle": shuffle, "notes": ["HDF5 filter 32015 (hdf5plugin)"]}
    return {"codec": "lz4", "codec_key": "lz4", "level": None, "shuffle": shuffle,
            "notes": ["HDF5 filter 32004 (hdf5plugin)"]}


# --------------------------------------------------------------------------
# Zarr

def zarr_array_kwargs(profile: StorageProfile, dtype: Any, frame_shape: Iterable[int],
                      *, n_frames: Optional[int] = None) -> Dict[str, Any]:
    """Keyword arguments for creating the Zarr image array: ``chunks`` and,
    unless the codec is ``default`` (the library's own choice, nothing
    passed), the compressor under the name this zarr major version uses
    (``compressor`` on zarr 2, ``compressors`` on zarr 3). ``dtype`` is the
    array's, for the chunk rule.

    Raises :class:`StorageProfileError` when :func:`availability` says no."""
    ok, why = availability(profile, "ZARR")
    if not ok:
        raise StorageProfileError(why)
    frame_shape = tuple(int(n) for n in frame_shape)
    kwargs: Dict[str, Any] = {
        "chunks": (_chunk_frames(profile, dtype, frame_shape, n_frames), *frame_shape)}
    codec = profile.codec
    if codec == "default":
        return kwargs
    v3 = _zarr_major() >= 3
    key = "compressors" if v3 else "compressor"
    if codec == "none":
        kwargs[key] = None
        return kwargs
    if v3:
        from zarr import codecs as zc
        if codec in _DEFLATE_FAMILY:
            built = zc.GzipCodec(level=5 if profile.level is None else int(profile.level))
        else:
            built = zc.BloscCodec(
                cname=codec, clevel=5 if profile.level is None else int(profile.level),
                **({} if profile.shuffle is None else {
                    "shuffle": "shuffle" if profile.shuffle else "noshuffle"}))
        kwargs[key] = [built]
        return kwargs
    import numcodecs
    if codec == "gzip":
        built = numcodecs.GZip(**_level_kw(profile))
    elif codec in ("zlib", "deflate"):
        built = numcodecs.Zlib(**_level_kw(profile))
    else:
        blosc_kw: Dict[str, Any] = {"cname": codec}
        if profile.level is not None:
            blosc_kw["clevel"] = int(profile.level)
        if profile.shuffle is not None:
            blosc_kw["shuffle"] = (numcodecs.Blosc.SHUFFLE if profile.shuffle
                                   else numcodecs.Blosc.NOSHUFFLE)
        built = numcodecs.Blosc(**blosc_kw)
    kwargs[key] = built
    return kwargs


def _level_kw(profile: StorageProfile) -> Dict[str, Any]:
    return {} if profile.level is None else {"level": int(profile.level)}


def _describe_zarr(profile: StorageProfile) -> Dict[str, Any]:
    codec = profile.codec
    v3 = _zarr_major() >= 3
    if codec == "default":
        # What the installed zarr does when told nothing.
        if v3:
            return {"codec": "library default (zarr 3: zstd, level 0)", "level": 0,
                    "codec_key": "default", "shuffle": False,
                    "notes": ["Default: the zarr library's default compressor"]}
        return {"codec": "library default (zarr 2: blosc lz4, level 5)",
                "codec_key": "default", "level": 5, "shuffle": "blosc default",
                "notes": ["Default: the zarr library's default compressor"]}
    if codec == "none":
        return {"codec": "none", "codec_key": "none", "level": None, "shuffle": False}
    if codec in _DEFLATE_FAMILY:
        name = "gzip" if (v3 or codec == "gzip") else "zlib"
        return {"codec": name, "codec_key": "gzip",
                "level": profile.level if profile.level is not None
                else ("library default (5)" if v3 else "library default (1)"),
                "shuffle": False}
    return {"codec": f"blosc({codec})", "codec_key": codec,
            "level": profile.level if profile.level is not None else "library default (5)",
            "shuffle": ("blosc default" if profile.shuffle is None else bool(profile.shuffle))}


# --------------------------------------------------------------------------
# TIFF

def tiff_write_kwargs(profile: StorageProfile) -> Dict[str, Any]:
    """Keyword arguments for ``tifffile`` ``imwrite``/``TiffWriter.write``:
    ``compression`` (and ``compressionargs`` with the level). Empty for an
    uncompressed file, which is what ``default`` and ``none`` write.

    Raises :class:`StorageProfileError` when :func:`availability` says no."""
    ok, why = availability(profile, "TIFF")
    if not ok:
        raise StorageProfileError(why)
    codec = profile.codec
    if codec in ("default", "none"):
        return {}
    name = "zlib" if codec in _DEFLATE_FAMILY else codec
    kwargs: Dict[str, Any] = {"compression": name}
    if profile.level is not None:
        kwargs["compressionargs"] = {"level": int(profile.level)}
    return kwargs


def _describe_tiff(profile: StorageProfile) -> Dict[str, Any]:
    codec = profile.codec
    if codec in ("default", "none"):
        return {"codec": "none", "codec_key": "none", "level": None,
                "notes": (["Default: uncompressed, as before storage profiles"]
                          if codec == "default" else [])}
    if codec in _DEFLATE_FAMILY:
        return {"codec": "deflate", "codec_key": "gzip",
                "level": profile.level if profile.level is not None else "library default",
                "notes": ["deflate is TIFF's name for the zlib/gzip algorithm"]}
    return {"codec": codec, "codec_key": codec,
            "level": profile.level if profile.level is not None else "library default"}


# --------------------------------------------------------------------------
# user profiles

def default_user_profiles_path() -> str:
    """``<config dir>/storage_profiles.json`` of the user folder."""
    from imswitch.imcommon.model import dirtools   # importing it syncs the user folder
    return os.path.join(dirtools.UserFileDirs.Config, "storage_profiles.json")


def load_user_profiles(path: Optional[str] = None) -> Tuple[List[StorageProfile], List[str]]:
    """``(profiles, problems)`` from the user's profile file. A missing file is
    no profiles and no problem; an unreadable file or a bad entry is a line in
    ``problems`` (naming the entry) and is skipped. Never raises."""
    path = default_user_profiles_path() if path is None else path
    if not os.path.isfile(path):
        return [], []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        return [], [f'{path}: cannot be read ({type(error).__name__}: {error}); '
                    f'no user storage profiles are available']
    if isinstance(data, dict):
        version = data.get("version", SCHEMA_VERSION)
        entries = data.get("profiles")
        if version != SCHEMA_VERSION:
            return [], [f'{path}: version {version!r} is not supported (expected '
                        f'{SCHEMA_VERSION}); no user storage profiles are available']
    else:
        entries = None
    if not isinstance(entries, list):
        return [], [f'{path}: expected {{"version": {SCHEMA_VERSION}, "profiles": [...]}}']
    profiles: List[StorageProfile] = []
    problems: List[str] = []
    seen = set()
    for index, entry in enumerate(entries):
        label = (entry.get("name") if isinstance(entry, dict) else None) or f'entry {index + 1}'
        try:
            profile = StorageProfile.from_dict(entry)
            _check_user_name(profile.name, seen)
        except (StorageProfileError, TypeError, ValueError) as error:
            problems.append(f'{path}: profile {label!r} skipped: {error}')
            continue
        seen.add(profile.name.casefold())
        profiles.append(profile)
    return profiles, problems


def _check_user_name(name: str, seen: Iterable[str]) -> None:
    if name.casefold() in _BUILTIN_BY_NAME:
        raise StorageProfileError(f'{name!r} is a built-in profile; choose another name')
    if name.casefold() in seen:
        raise StorageProfileError(f'{name!r} appears twice')


def save_user_profiles(path: Optional[str], profiles: Iterable[StorageProfile]) -> None:
    """Write ``profiles`` as the user's profile file, replacing it in one
    step. Raises :class:`StorageProfileError` for a profile that could not be
    loaded back (built-in name, duplicate) and ``OSError`` for a write
    failure; the old file is left untouched in both cases."""
    path = default_user_profiles_path() if path is None else path
    profiles = list(profiles)
    seen: set = set()
    for profile in profiles:
        if not isinstance(profile, StorageProfile):
            raise StorageProfileError(f'not a StorageProfile: {profile!r}')
        _check_user_name(profile.name, seen)
        seen.add(profile.name.casefold())
    text = json.dumps({"version": SCHEMA_VERSION,
                       "profiles": [p.to_dict() for p in profiles]}, indent=2) + "\n"
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".storage_profiles.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def all_profiles(path: Optional[str] = None) -> Tuple[List[StorageProfile], List[str]]:
    """Built-in profiles, then the user's; with the user file's problems."""
    user, problems = load_user_profiles(path)
    return [*BUILTIN_PROFILES, *user], problems


def resolve_profile(name: Any, path: Optional[str] = None) -> StorageProfile:
    """The profile called ``name``: built-in (case-insensitive) or the user's.
    An empty name is the Default profile. Raises :class:`StorageProfileError`
    naming the known profiles, and the file's problems when the name may have
    been lost to one."""
    if name is None or str(name).strip() == "":
        return BUILTIN_PROFILES[0]
    found = builtin_profile(name)
    if found is not None:
        return found
    user, problems = load_user_profiles(path)
    for profile in user:
        if profile.name == name:
            return profile
    known = ", ".join(p.name for p in [*BUILTIN_PROFILES, *user])
    message = f'There is no storage profile called {name!r}. Known profiles: {known}.'
    if problems:
        message += ' Problems in the user profile file: ' + ' | '.join(problems)
    raise StorageProfileError(message)


DEFAULT_PROFILE = BUILTIN_PROFILES[0]
