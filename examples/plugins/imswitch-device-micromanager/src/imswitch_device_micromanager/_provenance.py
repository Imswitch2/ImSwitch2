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
``MM adapter library path``             the library file MMCore loaded (see below), or ``unknown``
``MM adapter library sha256``           sha256 of that file, taken ONCE when the library was loaded
``MM adapter library identified by``    how the file was identified, or why it is ``unknown``
``MM cfg path``, ``MM cfg sha256``      the ``.cfg`` the hub loaded and the hash of the bytes checked
``MM pre-init properties``              JSON ``{property: value}`` of the device's pre-init properties
``MM system state``                     compact JSON of ``core.getSystemStateCache()`` (camera only)
``MM system state source``              ``cache``: MMCore's cache, no device was asked
``MM system state captured``            UTC time the cache was read
``MM system state note``                what the cache does and does not hold (stage positions are cached)
======================================  =====================================================

Which library file. MMCore finds ``libmmgr_dal_<Library>`` (platform suffix: ``.so.0`` on Linux, none or
``.dylib`` on macOS, ``mmgr_dal_<Library>.dll`` on Windows) in its adapter search paths, in order; no other
file name counts (no globbing: ``.old`` or ``.so`` neighbours are never picked). On Linux the file found is
cross-checked against ``/proc/self/maps``: a file MMCore did not map is not reported. The hash is computed
once, when the host records the library at load time (``MMCoreHost.adapter_files``); nothing is hashed
later, so a file replaced after load does not change what a recording says.

A fact that cannot be found is the text ``unknown`` (or ``none`` for "there is no such thing",
e.g. no ``.cfg`` in inline mode) -- never left out, so a recording says what it does not know.
Nothing here writes to the device or moves it.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

UNKNOWN = 'unknown'
NONE = 'none'

PLUGIN_DISTRIBUTION = 'imswitch-device-micromanager'

def distribution_version(name: str) -> str:
    """Installed version of distribution ``name``, or ``unknown``."""
    try:
        return metadata.version(name)
    except Exception:                                       # noqa: BLE001 - not installed, or metadata unreadable
        return UNKNOWN


def adapter_file_names(library: str, platform: Optional[str] = None) -> Tuple[str, ...]:
    """The exact file names MMCore looks for ``library`` under, most specific first."""
    platform = platform or sys.platform
    if platform.startswith('win'):
        return (f'mmgr_dal_{library}.dll',)
    if platform == 'darwin':
        return (f'libmmgr_dal_{library}', f'libmmgr_dal_{library}.dylib')
    return (f'libmmgr_dal_{library}.so.0',)


def find_adapter_library(search_paths, library: str, platform: Optional[str] = None) -> Optional[Path]:
    """The file of adapter ``library`` in the first search folder that has it, or ``None``.

    Exact names only (:func:`adapter_file_names`), folders in the core's order.
    """
    for folder in search_paths or ():
        for name in adapter_file_names(library, platform):
            candidate = Path(str(folder), name)
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue
    return None


#: What ``/proc/self/maps`` appends to the name of a mapped file that was unlinked or replaced on disk.
DELETED_SUFFIX = ' (deleted)'


def mapped_adapter_files(library: str) -> Optional[List[str]]:
    """Real paths of the ``mmgr_dal_<library>`` files mapped into this process (Linux), else ``None``."""
    try:
        with open('/proc/self/maps', encoding='utf-8', errors='replace') as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    stem = f'mmgr_dal_{library}'
    found: List[str] = []
    for line in lines:
        parts = line.split(None, 5)
        if len(parts) < 6 or not parts[5].startswith('/'):
            continue
        path = parts[5]                                     # a replaced file keeps its name plus ' (deleted)'
        base = os.path.basename(path.removesuffix(DELETED_SUFFIX))
        if (base.startswith(f'lib{stem}') and base[len(f'lib{stem}'):len(f'lib{stem}') + 1] in ('', '.')) \
                or (base.startswith(stem) and base[len(stem):len(stem) + 1] in ('', '.')):
            if path not in found:
                found.append(path)
    return found


def sha256_of_file(path: Path) -> str:
    """sha256 of a file, read once now (no cache); ``unknown`` if it cannot be read."""
    try:
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return UNKNOWN


def identify_adapter_file(search_paths: Sequence, library: str, *, platform: Optional[str] = None,
                          mapped: Optional[Iterable[str]] = None) -> Dict[str, str]:
    """``{'path', 'sha256', 'identified by'}`` of the file MMCore loaded for ``library``; hashed once, here.

    Every field is ``unknown`` (with the reason in ``identified by``) when the file cannot be pinned down:
    not on the search path, not mapped into the process (Linux), or unreadable. ``mapped`` replaces the
    ``/proc/self/maps`` read (tests).
    """
    def unknown(why: str) -> Dict[str, str]:
        return {'path': UNKNOWN, 'sha256': UNKNOWN, 'identified by': f'{UNKNOWN}: {why}'}

    paths = [str(p) for p in search_paths or ()]
    found = find_adapter_library(paths, library, platform)
    if found is None:
        return unknown(f'no file named {" or ".join(adapter_file_names(library, platform))} in the adapter '
                       f'search paths {paths}')
    source = 'adapter search path order'
    on_linux = (platform or sys.platform).startswith('linux')
    if mapped is None and on_linux:
        mapped = mapped_adapter_files(library)
    if on_linux and mapped is not None:
        mapped = list(mapped)
        real = os.path.realpath(found)
        if not mapped:
            return unknown(f'{found} is on the search path but no mmgr_dal_{library} file is mapped in this process')
        live = [m for m in mapped if not m.endswith(DELETED_SUFFIX)]
        if real not in {os.path.realpath(m) for m in live}:
            gone = [m for m in mapped if m.endswith(DELETED_SUFFIX)
                    and os.path.realpath(m.removesuffix(DELETED_SUFFIX)) == real]
            if gone:
                return unknown(f'the file MMCore loaded for {library} was deleted or replaced on disk after it was '
                               f'loaded ({gone}); the file now at {found} is not what is running')
            return unknown(f'the file found on the search path ({found}) is not what is mapped: {mapped}')
        source += ', confirmed in /proc/self/maps'
        if len(mapped) > 1:
            source += f' (other files of that name are mapped in this process: {[m for m in mapped if os.path.realpath(m) != real]})'
    digest = sha256_of_file(found)
    if digest == UNKNOWN:
        return unknown(f'{found} could not be read')
    return {'path': str(found), 'sha256': digest, 'identified by': source}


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
        pre_init: Dict[str, str] = {}
        try:
            for name in core.getDevicePropertyNames(label):
                if core.isPropertyPreInit(label, name):
                    # from MMCore's cache (filled when the configuration was loaded): no device I/O
                    pre_init[str(name)] = _text(lambda: core.getPropertyFromCache(label, name))
        except Exception:                                   # noqa: BLE001 - recorded as unknown below
            pre_init = {'error': UNKNOWN}
    recorded = (getattr(host, 'adapter_files', None) or {}).get(library) if library != UNKNOWN else None
    if recorded is None:
        recorded = {'path': UNKNOWN, 'sha256': UNKNOWN, 'identified by': (
            f'{UNKNOWN}: the device has no known library' if library == UNKNOWN
            else f'{UNKNOWN}: library {library!r} was not recorded when it was loaded')}
    attrs['MM adapter library path'] = recorded['path']
    attrs['MM adapter library sha256'] = recorded['sha256']
    attrs['MM adapter library identified by'] = recorded['identified by']
    attrs['MM pre-init properties'] = json.dumps(pre_init, sort_keys=True, separators=(',', ':'))
    return attrs


SYSTEM_STATE_NOTE = (
    "MMCore's system state cache, read without asking any device: a value is as fresh as MMCore's last write "
    "or update of it. Stage and XYStage Position entries are cached values, not the position now; devices "
    "loaded after the configuration may be missing.")


def system_state_json(host) -> Tuple[str, str]:
    """``(compact JSON of core.getSystemStateCache(), UTC time the cache was read)``.

    Never asks a device (``getSystemState`` would query every one of them, which is no business of a
    running acquisition or of a recording attribute). A cache that cannot be read says so instead of raising.
    """
    taken = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    try:
        with host.lock:
            state = host.core.getSystemStateCache().dict()
    except Exception:                                       # noqa: BLE001 - a snapshot that failed says so
        return json.dumps({'error': UNKNOWN}), taken
    return json.dumps(state, sort_keys=True, separators=(',', ':')), taken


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
            attrs['MM system state source'] = 'cache'
            attrs['MM system state captured'] = taken
            attrs['MM system state note'] = SYSTEM_STATE_NOTE
        return attrs
    except Exception as exc:                                # noqa: BLE001
        return {'MM provenance': f'unavailable: {type(exc).__name__}: {exc}'}
