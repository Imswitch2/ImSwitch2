"""Where a bridged device and its data came from: the facts a recording carries about it.

A recording from a Micro-Manager device is only as reproducible as what is known about the
software stack and the exact driver behind it. This module collects those facts as flat,
file-safe (string) attributes; :class:`~._bridge.MicroManagerDeviceMixin` publishes them as the
manager's ``recordingAttributes`` (ImSwitch2 writes a detector's as ``Detector:<name>:<key>``).

Keys (all values are text):

======================================  =====================================================
``MM core version``                     ``getVersionInfo()``, e.g. ``MMCore version 12.5.1``
``MM device API version``               the Device API version MMCore reports
``MM module API version``               the Module API version MMCore reports
``pymmcore version``                    installed distribution ``pymmcore``
``pymmcore-plus version``               installed distribution ``pymmcore-plus``
``imswitch-device-micromanager version``  this plugin
``MM adapter library``                  library the device label was loaded from
``MM device name``                      device name inside that library
``MM device description``               what the adapter says the device is
``MM adapter library path``             the library file found on the adapter search path
``MM adapter library sha256``           sha256 of that file
``MM cfg path``, ``MM cfg sha256``      the ``.cfg`` the hub loaded and the hash of the bytes checked
``MM pre-init properties``              JSON ``{property: value}`` of the device's pre-init properties
``MM system state``                     compact JSON of ``core.getSystemState()`` (camera only)
``MM system state captured``            UTC time of that snapshot
======================================  =====================================================

A fact that cannot be found is the text ``unknown`` (or ``none`` for "there is no such thing",
e.g. no ``.cfg`` in inline mode) -- never left out, so a recording says what it does not know.
Nothing here writes to the device or moves it.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

UNKNOWN = 'unknown'
NONE = 'none'

PLUGIN_DISTRIBUTION = 'imswitch-device-micromanager'

_sha_cache: Dict[Tuple[str, int, int], str] = {}
_sha_lock = threading.Lock()


def distribution_version(name: str) -> str:
    """Installed version of distribution ``name``, or ``unknown``."""
    try:
        return metadata.version(name)
    except Exception:                                       # noqa: BLE001 - not installed, or metadata unreadable
        return UNKNOWN


def file_sha256(path: Path) -> str:
    """sha256 of a file, cached by path, size and modification time; ``unknown`` if it cannot be read."""
    try:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        with _sha_lock:
            cached = _sha_cache.get(key)
        if cached is not None:
            return cached
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        with _sha_lock:
            _sha_cache[key] = digest.hexdigest()
        return digest.hexdigest()
    except OSError:
        return UNKNOWN


def find_adapter_library(search_paths, library: str) -> Optional[Path]:
    """The file of adapter ``library`` on the search path, in search order, or ``None``.

    MMCore names the file ``libmmgr_dal_<library>`` with the platform's suffix (``.so.0``, ``.dll``,
    ``.dylib``; Windows has no ``lib`` prefix). The match needs the dot after the name, so
    ``DemoCamera`` does not find ``DemoCameraExtra``.
    """
    for folder in search_paths or ():
        root = Path(str(folder))
        try:
            hits = sorted(p for pattern in (f'*mmgr_dal_{library}.*', f'*mmgr_dal_{library}')
                          for p in root.glob(pattern) if p.is_file())
        except OSError:
            continue
        if hits:
            return hits[0]
    return None


def _versions(core) -> Dict[str, str]:
    try:
        core_version = str(core.getVersionInfo())
    except Exception:                                       # noqa: BLE001
        core_version = UNKNOWN
    device_api = module_api = UNKNOWN
    try:
        for part in str(core.getAPIVersionInfo()).split(','):
            part = part.strip()
            if part.lower().startswith('device api version'):
                device_api = part
            elif part.lower().startswith('module api version'):
                module_api = part
    except Exception:                                       # noqa: BLE001
        pass
    return {
        'MM core version': core_version,
        'MM device API version': device_api,
        'MM module API version': module_api,
        'pymmcore version': distribution_version('pymmcore'),
        'pymmcore-plus version': distribution_version('pymmcore-plus'),
        'imswitch-device-micromanager version': distribution_version(PLUGIN_DISTRIBUTION),
    }


def host_provenance(host) -> Dict[str, str]:
    """Software versions and the ``.cfg`` of a connected :class:`~._core.MMCoreHost`."""
    attrs: Dict[str, str] = {}
    with host.lock:
        attrs.update(_versions(host.core))
    attrs['MM cfg path'] = host.config_path or NONE
    attrs['MM cfg sha256'] = host.config_sha256 or NONE
    return attrs


def device_provenance(host, label: str) -> Dict[str, str]:
    """Adapter library, device identity and pre-init values of one loaded device."""
    attrs: Dict[str, str] = {}
    with host.lock:
        core = host.core
        library = _text(lambda: core.getDeviceLibrary(label))
        attrs['MM adapter library'] = library
        attrs['MM device name'] = _text(lambda: core.getDeviceName(label))
        attrs['MM device description'] = _text(lambda: core.getDeviceDescription(label))
        paths: List[str] = []
        try:
            paths = [str(p) for p in core.getDeviceAdapterSearchPaths()]
        except Exception:                                   # noqa: BLE001
            pass
        pre_init: Dict[str, str] = {}
        try:
            for name in core.getDevicePropertyNames(label):
                if core.isPropertyPreInit(label, name):
                    pre_init[str(name)] = str(core.getProperty(label, name))
        except Exception:                                   # noqa: BLE001 - recorded as unknown below
            pre_init = {'error': UNKNOWN}
    found = None if library == UNKNOWN else find_adapter_library(paths, library)
    attrs['MM adapter library path'] = str(found) if found else UNKNOWN
    attrs['MM adapter library sha256'] = file_sha256(found) if found else UNKNOWN
    attrs['MM pre-init properties'] = json.dumps(pre_init, sort_keys=True, separators=(',', ':'))
    return attrs


def system_state_json(host) -> Tuple[str, str]:
    """``(compact JSON of core.getSystemState(), UTC time it was taken)``.

    The state is read from the devices only while no camera stream runs: ``getSystemState`` asks
    every device for its properties, which is no business of a running acquisition. During a stream
    the last snapshot is returned (with its own time), or an ``unknown`` one when there is none yet.
    A snapshot that cannot be read says so instead of raising.
    """
    if host.running_streams():
        last = getattr(host, 'last_system_state', None)
        if last is not None:
            return last
    taken = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    try:
        with host.lock:
            state = host.core.getSystemState().dict()
    except Exception:                                       # noqa: BLE001 - a snapshot that failed says so
        return json.dumps({'error': UNKNOWN}), taken
    snapshot = (json.dumps(state, sort_keys=True, separators=(',', ':')), taken)
    host.last_system_state = snapshot
    return snapshot


def _text(read) -> str:
    try:
        return str(read())
    except Exception:                                       # noqa: BLE001
        return UNKNOWN


def provenance(host, label: Optional[str] = None, *, system_state: bool = False) -> Dict[str, Any]:
    """Everything above for ``label`` (or just the hub when ``label`` is ``None``).

    Never raises: ``recordingAttributes`` is read by the GUI. A hub that is not connected gives a
    single ``MM provenance`` entry saying so.
    """
    try:
        if not host.is_connected:
            return {'MM provenance': 'unavailable: the Micro-Manager core is not connected'}
        attrs: Dict[str, Any] = host_provenance(host)
        if label is not None:
            attrs.update(device_provenance(host, label))
        if system_state:
            state, taken = system_state_json(host)
            attrs['MM system state'] = state
            attrs['MM system state captured'] = taken
        return attrs
    except Exception as exc:                                # noqa: BLE001
        return {'MM provenance': f'unavailable: {type(exc).__name__}: {exc}'}
