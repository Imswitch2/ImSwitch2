"""What external software produced a result, and whether it is still installed.

A provenance node names the ImSwitch plugin that ran and its parameters. When
the plugin hands the work to another package -- a napari plugin such as
ultrack, Fiji, COMET, Micro-Manager's MMCore -- the plugin's own version says
little: the same parameters through another ultrack or another ILP solver
give another result. This module writes down that outer environment and
compares it later:

* :func:`environment_manifest` -- the versions of the named distributions
  (``None`` for one that is not installed), Python, the platform and
  ImSwitch, plus anything tool-specific the caller adds (a solver, the jars a
  Fiji step used, a configuration file's digest);
* :func:`environment_drift` -- readable lines for what differs between a
  recorded manifest and the current one (a replay warns with them);
* :func:`array_digest` -- the sha256 of an array's dtype, shape and bytes, so
  "the same input" and "the same output" can be checked, not assumed.

Qt-free and dependency-free (numpy only).
"""

from __future__ import annotations

import hashlib
import platform
import sys
from typing import Any, Iterable, Mapping, Optional

import numpy as np

__all__ = [
    "MANIFEST_FORMAT",
    "array_digest",
    "distribution_version",
    "environment_drift",
    "environment_manifest",
]

MANIFEST_FORMAT = "imswitch.environment/1"

#: Bytes hashed per step: bounds the temporary copy of a non-contiguous array.
_DIGEST_BLOCK_BYTES = 64 * 1024 * 1024


def distribution_version(name: str) -> Optional[str]:
    """The installed version of distribution ``name``, or ``None``."""
    try:
        from importlib.metadata import PackageNotFoundError, version
    except ImportError:  # pragma: no cover - Python >= 3.8 has it
        return None
    try:
        return str(version(str(name)))
    except PackageNotFoundError:
        return None
    except Exception:  # noqa: BLE001 - a broken install is "not known"
        return None


def _imswitch_version() -> str:
    try:
        from imswitch import __distname__

        return distribution_version(__distname__) or _module_version()
    except Exception:  # noqa: BLE001
        return _module_version()


def _module_version() -> str:
    try:
        from imswitch import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def environment_manifest(packages: Iterable[str] = (), extra: Optional[Mapping[str, Any]] = None) -> dict:
    """The software a step ran with: ``packages`` (distribution names) with
    their installed versions, Python, the platform, ImSwitch, and ``extra``
    (JSON-able, tool-specific: a solver, jar digests, a config digest)."""
    manifest = {
        "format": MANIFEST_FORMAT,
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}".strip(),
        "imswitch": _imswitch_version(),
        "packages": {str(name): distribution_version(name) for name in sorted({str(p) for p in packages})},
    }
    if extra:
        manifest["extra"] = {str(key): value for key, value in extra.items()}
    return manifest


def environment_drift(recorded: Optional[Mapping[str, Any]], current: Optional[Mapping[str, Any]]) -> list:
    """Lines saying what differs between two manifests, for the packages the
    recorded one names, Python's minor version and the tool-specific extras;
    empty when nothing that matters changed. ImSwitch's own version and the
    patch level of Python are left out: replay already reports the plugin
    version, and a Python patch release does not change results."""
    if not isinstance(recorded, Mapping) or not isinstance(current, Mapping):
        return []
    lines = []
    then = dict(recorded.get("packages") or {})
    now = dict(current.get("packages") or {})
    for name in sorted(then):
        old, new = then.get(name), now.get(name)
        if name not in now:
            continue   # the caller did not ask about it this time
        if old != new:
            lines.append(f"{name}: {old or 'not installed'} then, {new or 'not installed'} now")
    old_py, new_py = str(recorded.get("python") or ""), str(current.get("python") or "")
    if old_py and new_py and old_py.split(".")[:2] != new_py.split(".")[:2]:
        lines.append(f"Python: {old_py} then, {new_py} now")
    old_extra, new_extra = dict(recorded.get("extra") or {}), dict(current.get("extra") or {})
    for key in sorted(set(old_extra) & set(new_extra)):
        if old_extra[key] != new_extra[key]:
            lines.append(f"{key}: {old_extra[key]!r} then, {new_extra[key]!r} now")
    return lines


def array_digest(array: Any) -> Optional[str]:
    """``"sha256:<hex>"`` of an array's dtype, shape and bytes (C order), or
    ``None`` for something that is not an array. Equal digests mean equal
    data of equal type and shape (byte order included: ``>u2`` and ``<u2``
    holding the same numbers differ); a lazily loaded array is read once."""
    try:
        data = np.asarray(array)
    except Exception:  # noqa: BLE001
        return None
    if data.dtype == object:
        return None
    digest = hashlib.sha256()
    digest.update(f"{data.dtype.str}|{','.join(str(n) for n in data.shape)}|".encode())
    if data.size:
        flat = data.reshape(-1) if data.flags.c_contiguous else None
        if flat is not None:
            try:
                digest.update(memoryview(flat).cast("B"))
            except (TypeError, ValueError):     # datetime64 and friends have no buffer format
                digest.update(flat.view(np.uint8).tobytes())
        else:
            per_row = max(1, int(data[0].nbytes) if data.ndim else 1)
            rows = max(1, _DIGEST_BLOCK_BYTES // per_row)
            for start in range(0, data.shape[0], rows):
                digest.update(np.ascontiguousarray(data[start:start + rows]).tobytes())
    return "sha256:" + digest.hexdigest()
