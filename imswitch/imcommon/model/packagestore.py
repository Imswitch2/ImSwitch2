""" Installing Python packages into the user packages folder without pip.

A standalone bundle has no pip, and a rig PC often has no Python either.  What
``pip install --target "<ImSwitchConfig>/python_packages"`` does there is small:
find a wheel for the bundle's Python, unpack it, keep its ``.dist-info``.
This module does that, for the device store of ImControl
(``imswitch/imcontrol/view/DeviceStoreDialog.py``):

* :func:`installWheel` unpacks one wheel into the folder and
  :func:`uninstall` removes a distribution by its ``RECORD``, also one that
  ``pip install --target`` put there.
* :func:`planFromPyPI` finds the wheel of a requirement on PyPI, and those of
  the requirements it has that ImSwitch2 does not already contain;
  :func:`download` fetches one and checks its SHA-256.

What it does not do, and says instead of trying: build a source distribution
(no compiler, no build backend), run a wheel's scripts, or replace a package
the bundle itself contains (the folder comes after the bundle on the import
path, see :mod:`.userpackages`).

Files are never deleted or overwritten in place.  Windows refuses both for a
DLL or ``.pyd`` the running ImSwitch2 has loaded, but lets it be renamed, so
whatever has to go is moved into ``.trash`` in the folder and deleted at the
next opportunity (:func:`purgeTrash`).  A change takes effect at the next
start: the running session keeps the modules it imported.

Qt-free; the network goes through :func:`_get`, which tests replace.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field

from . import dirtools

#: Written into the ``INSTALLER`` file of what this module installs.
INSTALLER_NAME = 'imswitch-device-store'
#: Where a wheel came from, kept in its ``.dist-info`` (JSON).
ORIGIN_FILE = 'IMSWITCH_STORE.json'

_TRASH = '.trash'
_STAGING_PREFIX = '.staging-'
_TIMEOUT = 30  # seconds, for every network request
_PYPI = 'https://pypi.org/pypi'
#: Requirements of requirements are followed this deep, then it is an error.
_MAX_DEPTH = 8


class StoreError(Exception):
    """ Something the user can act on; the message is shown as it is. """


# --- Names and paths ---------------------------------------------------------


def normalizeName(name: str) -> str:
    """ A distribution name as PEP 503 compares it. """
    from packaging.utils import canonicalize_name

    return canonicalize_name(name)


def defaultFolder() -> str:
    return dirtools.getUserPackagesDir()


def _inside(folder: str, relative: str) -> str:
    """ The path of ``relative`` in ``folder``; :class:`StoreError` if it would
    leave the folder (``..``, an absolute path, a drive). """
    root = os.path.realpath(folder)
    target = os.path.realpath(os.path.join(root, relative))
    if target != root and not target.startswith(root + os.sep):
        raise StoreError(f'Refusing {relative!r}: it is not inside {folder}')
    return target


def _isInFolder(path: str | None, folder: str) -> bool:
    if not path:
        return False
    root = os.path.realpath(folder)
    return os.path.realpath(path).startswith(root + os.sep)


# --- What is installed -------------------------------------------------------


@dataclass
class InstalledDistribution:
    """ One distribution in the folder. """
    name: str
    version: str
    #: ``pip`` for a manual ``pip install --target``, :data:`INSTALLER_NAME`
    #: for this module, '' when the ``.dist-info`` does not say.
    installer: str = ''
    #: The :data:`ORIGIN_FILE` content, {} for a distribution this module did
    #: not install.
    origin: dict = field(default_factory=dict)
    #: Top-level importable names, as far as the ``.dist-info`` tells.
    topLevel: list = field(default_factory=list)
    summary: str = ''

    @property
    def key(self) -> str:
        return normalizeName(self.name)


def _topLevelOf(distribution) -> list:
    text = distribution.read_text('top_level.txt')
    if text:
        return sorted({line.strip() for line in text.splitlines() if line.strip()})
    names = set()
    for file in distribution.files or []:
        first = file.parts[0] if file.parts else ''
        if first.endswith(('.dist-info', '.data')) or first == '__pycache__':
            continue
        name = first.split('.', 1)[0]
        if name.isidentifier():
            names.add(name)
    return sorted(names)


def installedDistributions(folder: str | None = None) -> list:
    """ The distributions in ``folder``, by name.  A missing folder has none. """
    folder = folder or defaultFolder()
    if not os.path.isdir(folder):
        return []
    found = {}
    for distribution in importlib.metadata.distributions(path=[folder]):
        name = distribution.metadata['Name'] if distribution.metadata else None
        if not name:
            continue
        origin = {}
        try:
            origin = json.loads(distribution.read_text(ORIGIN_FILE) or '{}')
        except ValueError:
            pass
        installed = InstalledDistribution(
            name=name,
            version=distribution.version or '',
            installer=(distribution.read_text('INSTALLER') or '').strip(),
            origin=origin if isinstance(origin, dict) else {},
            topLevel=_topLevelOf(distribution),
            summary=distribution.metadata.get('Summary', '') or '',
        )
        found.setdefault(installed.key, installed)
    return sorted(found.values(), key=lambda item: item.key)


def findInstalled(name: str, folder: str | None = None):
    key = normalizeName(name)
    for installed in installedDistributions(folder):
        if installed.key == key:
            return installed
    return None


def modulesInUse(installed: InstalledDistribution) -> list:
    """ Top-level names of ``installed`` that this process has imported: the
    running session keeps using them until it is restarted. """
    return [name for name in installed.topLevel if name in sys.modules]


def providedOutside(names, folder: str | None = None) -> list:
    """ Those of the importable ``names`` that ImSwitch2 has without the
    folder: in a bundle, the modules it was built with. """
    folder = folder or defaultFolder()
    provided = []
    for name in names:
        module = sys.modules.get(name)
        if module is not None:
            origin = getattr(module, '__file__', None)
            paths = list(getattr(module, '__path__', []) or [])
            if not any(_isInFolder(path, folder) for path in [origin, *paths]):
                provided.append(name)
            continue
        try:
            spec = importlib.util.find_spec(name)
        except Exception:
            spec = None
        if spec is None:
            continue
        locations = list(spec.submodule_search_locations or [])
        if not any(_isInFolder(path, folder) for path in [spec.origin, *locations]):
            provided.append(name)
    return provided


# --- Trash -------------------------------------------------------------------


def _moveToTrash(path: str, folder: str, batch: str) -> None:
    """ Rename ``path`` (a file in ``folder``) into the trash.  A rename works
    for a loaded DLL, where a delete does not. """
    relative = os.path.relpath(path, os.path.realpath(folder))
    target = os.path.join(folder, _TRASH, batch, relative)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.replace(path, target)


def purgeTrash(folder: str | None = None, *, staging: bool = True) -> None:
    """ Delete what earlier changes moved aside, as far as it lets itself be
    deleted; the rest stays for the next call.  With ``staging``, also what an
    interrupted install left half unpacked.  Never raises. """
    folder = folder or defaultFolder()
    try:
        for entry in os.listdir(folder):
            if entry == _TRASH or (staging and entry.startswith(_STAGING_PREFIX)):
                shutil.rmtree(os.path.join(folder, entry), ignore_errors=True)
    except OSError:
        pass


def _removeEmptyFolders(folder: str, start: str) -> None:
    """ Remove ``start`` and its parents while they are empty (compiled files
    of removed modules do not count), up to but not including ``folder``. """
    root = os.path.realpath(folder)
    current = os.path.realpath(start)
    while current != root and current.startswith(root + os.sep):
        try:
            entries = os.listdir(current)
        except OSError:
            return
        if entries == ['__pycache__']:
            shutil.rmtree(os.path.join(current, '__pycache__'), ignore_errors=True)
            entries = []
        if entries:
            return
        try:
            os.rmdir(current)
        except OSError:
            return
        current = os.path.dirname(current)


# --- Uninstall ---------------------------------------------------------------


def uninstall(name: str, folder: str | None = None) -> InstalledDistribution:
    """ Remove the distribution ``name`` from ``folder``: every file its
    ``RECORD`` lists and its ``.dist-info``.  Raises :class:`StoreError` when
    it is not there or has no ``RECORD`` to go by. """
    folder = folder or defaultFolder()
    key = normalizeName(name)
    for distribution in importlib.metadata.distributions(path=[folder]):
        found = distribution.metadata['Name'] if distribution.metadata else None
        if found and normalizeName(found) == key:
            break
    else:
        raise StoreError(f'{name} is not installed in {folder}')

    files = distribution.files
    if files is None:
        raise StoreError(
            f'{name} has no RECORD file in {folder}, so its files are not known. '
            f'Remove it by hand.')
    installed = findInstalled(name, folder)
    batch = uuid.uuid4().hex
    parents = set()
    for file in files:
        try:
            path = _inside(folder, str(file))
        except StoreError:
            continue  # a script outside the folder (pip --target writes none)
        if not os.path.isfile(path):
            continue
        _moveToTrash(path, folder, batch)
        parents.add(os.path.dirname(path))
        if path.endswith('.py'):
            cache = os.path.join(os.path.dirname(path), '__pycache__')
            stem = os.path.basename(path)[:-3] + '.'
            if os.path.isdir(cache):
                for compiled in os.listdir(cache):
                    if compiled.startswith(stem) and compiled.endswith('.pyc'):
                        try:
                            os.remove(os.path.join(cache, compiled))
                        except OSError:
                            pass
    for parent in sorted(parents, key=len, reverse=True):
        _removeEmptyFolders(folder, parent)
    importlib.invalidate_caches()
    purgeTrash(folder, staging=False)  # an install in progress owns its staging
    return installed


# --- Wheels ------------------------------------------------------------------


@dataclass(frozen=True)
class WheelInfo:
    filename: str
    name: str
    version: str
    tags: frozenset

    @property
    def key(self) -> str:
        return normalizeName(self.name)


def parseWheelFilename(filename: str) -> WheelInfo:
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename

    try:
        name, version, _build, tags = parse_wheel_filename(os.path.basename(filename))
    except InvalidWheelFilename as exc:
        raise StoreError(f'{os.path.basename(filename)} is not a wheel file name '
                         f'(<name>-<version>-<python>-<abi>-<platform>.whl)') from exc
    return WheelInfo(os.path.basename(filename), str(name), str(version), frozenset(tags))


def supportedTags() -> list:
    """ The wheel tags this interpreter can load, best first. """
    from packaging.tags import sys_tags

    return list(sys_tags())


def describePython() -> str:
    import platform

    return (f'Python {sys.version_info.major}.{sys.version_info.minor} on '
            f'{platform.system() or sys.platform} {platform.machine()}').strip()


def wheelRank(info: WheelInfo, tags=None):
    """ How well the wheel fits: the position of its best tag in ``tags``
    (lower is better), or None when this interpreter cannot load it. """
    tags = supportedTags() if tags is None else tags
    ranks = [index for index, tag in enumerate(tags) if tag in info.tags]
    return min(ranks) if ranks else None


def _distInfoOf(names, info: WheelInfo) -> str:
    folders = {name.split('/', 1)[0] for name in names
               if name.split('/', 1)[0].endswith('.dist-info')}
    matching = [entry for entry in folders
                if normalizeName(entry[:-len('.dist-info')].rsplit('-', 1)[0]) == info.key]
    if len(matching) != 1:
        raise StoreError(f'{info.filename} has no single .dist-info folder for {info.name}')
    return matching[0]


def _destinationOf(member: str, dataPrefix: str):
    """ Where a wheel member goes, relative to the folder; None for what a
    plain unpack has no place for (scripts, headers, data files). """
    if member.startswith(dataPrefix):
        rest = member[len(dataPrefix):]
        kind, _, tail = rest.partition('/')
        return tail if kind in ('purelib', 'platlib') and tail else None
    return member


def _openWheel(wheelPath: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(wheelPath)
    except (zipfile.BadZipFile, OSError) as exc:
        raise StoreError(f'{os.path.basename(wheelPath)} is not a readable wheel: '
                         f'{exc}') from exc


def wheelTopLevel(wheelPath: str) -> list:
    """ The top-level importable names a wheel installs. """
    info = parseWheelFilename(wheelPath)
    with _openWheel(wheelPath) as archive:
        names = archive.namelist()
        distInfo = _distInfoOf(names, info)
        dataPrefix = distInfo[:-len('.dist-info')] + '.data/'
        found = set()
        for member in names:
            destination = _destinationOf(member, dataPrefix)
            if not destination or destination.endswith('/'):
                continue
            first = destination.split('/', 1)[0]
            if first.endswith('.dist-info'):
                continue
            name = first.split('.', 1)[0]
            if name.isidentifier():
                found.add(name)
    return sorted(found)


def wheelRequirements(wheelPath: str) -> list:
    """ The ``Requires-Dist`` lines of a wheel. """
    from email.parser import Parser

    info = parseWheelFilename(wheelPath)
    with _openWheel(wheelPath) as archive:
        distInfo = _distInfoOf(archive.namelist(), info)
        metadata = Parser().parsestr(archive.read(f'{distInfo}/METADATA').decode('utf-8'))
    return list(metadata.get_all('Requires-Dist') or [])


def installWheel(wheelPath: str, folder: str | None = None, *, origin: dict | None = None,
                 tags=None) -> InstalledDistribution:
    """ Unpack a wheel into ``folder`` (created if missing), replacing an
    installed distribution of the same name.

    Refused, with the reason: a wheel for another Python or platform, a wheel
    whose every module ImSwitch2 already contains (it would never be
    imported), and a wheel that would overwrite a file of another
    distribution.  The wheel is unpacked beside its destination first, so a
    damaged archive installs nothing. """
    folder = folder or defaultFolder()
    info = parseWheelFilename(wheelPath)
    if wheelRank(info, tags) is None:
        raise StoreError(
            f'{info.filename} is not for this ImSwitch2 ({describePython()}). '
            f'Its tags: {", ".join(sorted(str(tag) for tag in info.tags))}')

    os.makedirs(folder, exist_ok=True)
    topLevel = wheelTopLevel(wheelPath)
    provided = providedOutside(topLevel, folder)
    if topLevel and len(provided) == len(topLevel):
        raise StoreError(
            f'{info.name} is already part of this ImSwitch2 ({", ".join(provided)}); '
            f'a copy in the user packages folder would not be used.')

    staging = os.path.join(folder, _STAGING_PREFIX + uuid.uuid4().hex)
    try:
        with _openWheel(wheelPath) as archive:
            names = archive.namelist()
            distInfo = _distInfoOf(names, info)
            dataPrefix = distInfo[:-len('.dist-info')] + '.data/'
            placed = []  # relative paths, '/' separated
            for member in names:
                if member.endswith('/'):
                    continue
                destination = _destinationOf(member, dataPrefix)
                if destination is None:
                    continue
                _inside(folder, destination)  # refuses '..' and absolute names
                target = _inside(staging, destination)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(member) as source, open(target, 'wb') as out:
                    shutil.copyfileobj(source, out)
                placed.append(destination)
        if not placed:
            raise StoreError(f'{info.filename} is empty')

        # Its own bookkeeping: what was placed (uninstall goes by this), who
        # placed it, and where it came from.
        record = io.StringIO()
        writer = csv.writer(record, lineterminator='\n')
        extra = [f'{distInfo}/INSTALLER', f'{distInfo}/{ORIGIN_FILE}']
        for relative in sorted(set(placed) | set(extra) | {f'{distInfo}/RECORD'}):
            writer.writerow([relative, '', ''])
        stagedInfo = os.path.join(staging, distInfo)
        with open(os.path.join(stagedInfo, 'RECORD'), 'w', encoding='utf-8', newline='') as out:
            out.write(record.getvalue())
        with open(os.path.join(stagedInfo, 'INSTALLER'), 'w', encoding='utf-8') as out:
            out.write(INSTALLER_NAME + '\n')
        with open(os.path.join(stagedInfo, ORIGIN_FILE), 'w', encoding='utf-8') as out:
            json.dump(dict(origin or {}, wheel=info.filename), out, indent=2)
        placed = sorted(set(placed) | set(extra) | {f'{distInfo}/RECORD'})

        # Checked before the installed version is taken away, so a refusal
        # leaves the folder as it was.
        own = _recordedFiles(info.name, folder)
        clashes = [relative for relative in placed
                   if os.path.lexists(os.path.join(folder, relative))
                   and os.path.normcase(os.path.normpath(relative)) not in own]
        if clashes:
            raise StoreError(
                f'{info.name} would overwrite {len(clashes)} file(s) of another package '
                f'in {folder} (first: {clashes[0]}). Remove that package first.')
        if findInstalled(info.name, folder) is not None:
            uninstall(info.name, folder)
        for relative in placed:
            target = os.path.join(folder, relative)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(os.path.join(staging, relative), target)
    except zipfile.BadZipFile as exc:
        raise StoreError(f'{info.filename} is not a readable wheel: {exc}') from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    importlib.invalidate_caches()
    installed = findInstalled(info.name, folder)
    if installed is None:
        raise StoreError(f'{info.name} was unpacked but is not found in {folder}')
    return installed


def _recordedFiles(name: str, folder: str) -> set:
    """ The files the installed distribution ``name`` lists, relative to the
    folder and normalised for comparison; empty when it is not installed. """
    key = normalizeName(name)
    for distribution in importlib.metadata.distributions(path=[folder]):
        found = distribution.metadata['Name'] if distribution.metadata else None
        if found and normalizeName(found) == key:
            return {os.path.normcase(os.path.normpath(str(file)))
                    for file in distribution.files or []}
    return set()


def fileSha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


# --- PyPI --------------------------------------------------------------------


def _get(url: str, progress=None) -> bytes:
    """ The content at ``url``.  ``progress(received, total)`` is called as it
    arrives (total 0 when the server does not say). """
    request = urllib.request.Request(url, headers={'User-Agent': 'imswitch2-device-store'})
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        total = int(response.headers.get('Content-Length') or 0)
        chunks, received = [], 0
        while True:
            chunk = response.read(1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            if progress is not None:
                progress(received, total)
    return b''.join(chunks)


@dataclass(frozen=True)
class PlannedWheel:
    """ One wheel to fetch and install. """
    name: str
    version: str
    filename: str
    url: str
    sha256: str
    size: int = 0
    #: The requirement that asked for it, for messages.
    requiredBy: str = ''

    @property
    def key(self) -> str:
        return normalizeName(self.name)


@dataclass
class Plan:
    """ What :func:`planFromPyPI` decided. """
    wheels: list = field(default_factory=list)
    #: (name, why) of requirements left alone.
    skipped: list = field(default_factory=list)


def _releaseFiles(name: str, specifier, tags):
    """ (version, file) of the newest release of ``name`` within ``specifier``
    that has a wheel this interpreter can load. """
    from packaging.version import InvalidVersion, Version

    try:
        data = json.loads(_get(f'{_PYPI}/{urllib.parse.quote(name)}/json').decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise StoreError(f'{name} is not on PyPI') from exc
        raise
    candidates = []
    for text, files in (data.get('releases') or {}).items():
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if not specifier.contains(version, prereleases=bool(specifier.prereleases)):
            continue
        candidates.append((version, files))
    sawWheel = False
    for version, files in sorted(candidates, key=lambda item: item[0], reverse=True):
        best = None
        for file in files:
            if file.get('packagetype') != 'bdist_wheel' or file.get('yanked'):
                continue
            sawWheel = True
            try:
                rank = wheelRank(parseWheelFilename(file['filename']), tags)
            except StoreError:
                continue
            if rank is not None and (best is None or rank < best[0]):
                best = (rank, file)
        if best is not None:
            return str(version), best[1]
    if not candidates:
        raise StoreError(f'PyPI has no release of {name} that satisfies "{specifier}"')
    if sawWheel:
        raise StoreError(f'PyPI has no wheel of {name} for {describePython()}')
    raise StoreError(
        f'{name} is published on PyPI as source only. It has to be built, which '
        f'ImSwitch2 cannot do; install it with pip from a Python {sys.version_info.major}.'
        f'{sys.version_info.minor} (see "Adding Python packages to a bundle" in the documentation).')


def _guessedModules(name: str) -> list:
    key = normalizeName(name)
    return sorted({key.replace('-', '_'), key.replace('-', '')})


def _bundledVersion(name: str, folder: str):
    """ The version of ``name`` that ImSwitch2 has outside the folder ('' when
    it is there without metadata), or None. """
    try:
        distribution = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        distribution = None
    if distribution is not None:
        located = str(distribution.locate_file(''))
        if not _isInFolder(os.path.join(located, 'x'), folder):
            return distribution.version or ''
    # A bundle keeps the metadata of few of its packages; the modules are there.
    if providedOutside(_guessedModules(name), folder):
        return ''
    return None


def planFromPyPI(requirement: str, folder: str | None = None, *, tags=None,
                 upgrade: bool = True) -> Plan:
    """ The wheels to install for ``requirement`` (as pip takes it:
    ``name``, ``name>=1.2``, ``name[extra]``).

    Requirements of requirements are followed.  One that ImSwitch2 already
    contains is left alone, whatever version was asked for: the bundled copy
    is the one that would be imported anyway.  One that is in the folder and
    satisfies its specifier is kept; the package asked for by name is brought
    to the newest release when ``upgrade``. """
    from packaging.markers import default_environment
    from packaging.requirements import InvalidRequirement, Requirement

    folder = folder or defaultFolder()
    tags = supportedTags() if tags is None else tags
    plan = Plan()
    planned = {}

    def visit(text: str, requiredBy: str, depth: int, extrasOfParent=('',)):
        try:
            req = Requirement(text)
        except InvalidRequirement as exc:
            raise StoreError(f'"{text}" is not a package requirement: {exc}') from exc
        if req.url:
            raise StoreError(f'"{text}" names a URL; only PyPI packages can be installed')
        if req.marker is not None:
            environment = default_environment()
            if not any(req.marker.evaluate(dict(environment, extra=extra))
                       for extra in extrasOfParent):
                return
        key = normalizeName(req.name)
        if key in planned:
            return
        if depth > _MAX_DEPTH:
            raise StoreError(f'The requirements of {requirement} nest deeper than {_MAX_DEPTH}')

        top = depth == 0
        bundled = _bundledVersion(req.name, folder)
        if bundled is not None:
            if top:
                raise StoreError(
                    f'{req.name} is already part of this ImSwitch2'
                    f'{" (" + bundled + ")" if bundled else ""}; a copy in the user '
                    f'packages folder would not be used.')
            plan.skipped.append((req.name, 'part of ImSwitch2'
                                 + (f' ({bundled})' if bundled else '')))
            planned[key] = None
            return
        installed = findInstalled(req.name, folder)
        if installed is not None and not (top and upgrade):
            if not req.specifier or req.specifier.contains(installed.version, prereleases=True):
                plan.skipped.append((req.name, f'{installed.version} is installed'))
                planned[key] = None
                return

        version, file = _releaseFiles(req.name, req.specifier, tags)
        if installed is not None and top and installed.version == version:
            plan.skipped.append((req.name, f'{version} is installed and is the newest'))
            planned[key] = None
        else:
            wheel = PlannedWheel(
                name=req.name, version=version, filename=file['filename'], url=file['url'],
                sha256=(file.get('digests') or {}).get('sha256', ''),
                size=int(file.get('size') or 0), requiredBy=requiredBy)
            planned[key] = wheel
            plan.wheels.append(wheel)

        try:
            meta = json.loads(_get(
                f'{_PYPI}/{urllib.parse.quote(req.name)}/{urllib.parse.quote(version)}/json'
            ).decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raise StoreError(f'PyPI did not give the requirements of {req.name} {version}: '
                             f'{exc}') from exc
        extras = tuple(sorted(req.extras)) + ('',)
        for line in (meta.get('info') or {}).get('requires_dist') or []:
            visit(line, req.name, depth + 1, extras)

    visit(requirement, '', 0)
    # Requirements first, so an interrupted run leaves no package without them.
    plan.wheels.reverse()
    return plan


def download(wheel: PlannedWheel, folder: str, progress=None) -> str:
    """ Fetch ``wheel`` into ``folder`` and check it against the SHA-256 PyPI
    lists for it.  Returns the path. """
    if not wheel.sha256:
        raise StoreError(f'PyPI lists no SHA-256 for {wheel.filename}; not installing it')
    parsed = urllib.parse.urlparse(wheel.url)
    if parsed.scheme != 'https':
        raise StoreError(f'{wheel.filename}: not an https download ({wheel.url})')
    content = _get(wheel.url, progress)
    digest = hashlib.sha256(content).hexdigest()
    if digest != wheel.sha256:
        raise StoreError(f'{wheel.filename} does not match its SHA-256 on PyPI '
                         f'(got {digest[:12]}…, expected {wheel.sha256[:12]}…); not installed')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(wheel.filename))
    with open(path, 'wb') as out:
        out.write(content)
    return path


def installFromPyPI(requirement: str, folder: str | None = None, *, tags=None,
                    report=None, origin: dict | None = None) -> tuple:
    """ Plan, download and install ``requirement``.  ``report(text)`` is told
    each step.  Returns ``(installed distributions, plan)``. """
    import tempfile

    folder = folder or defaultFolder()
    report = report or (lambda text: None)
    report(f'Looking up {requirement} on PyPI…')
    plan = planFromPyPI(requirement, folder, tags=tags)
    installed = []
    with tempfile.TemporaryDirectory(prefix='imswitch-store-') as temporary:
        paths = []
        for wheel in plan.wheels:
            megabytes = f' ({wheel.size / 1e6:.1f} MB)' if wheel.size else ''
            report(f'Downloading {wheel.name} {wheel.version}{megabytes}…')
            paths.append((wheel, download(wheel, temporary)))
        for wheel, path in paths:
            # What the name alone could not tell: a requirement whose modules
            # the bundle has under another name than its distribution's.
            topLevel = wheelTopLevel(path)
            if wheel.requiredBy and topLevel and (
                    len(providedOutside(topLevel, folder)) == len(topLevel)):
                plan.skipped.append((wheel.name, 'part of ImSwitch2'))
                continue
            report(f'Installing {wheel.name} {wheel.version}…')
            installed.append(installWheel(
                path, folder, tags=tags,
                origin=dict(origin or {}, source='pypi', sha256=wheel.sha256)))
    return installed, plan


def newestOnPyPI(requirement: str, *, tags=None) -> str:
    """ The newest version of ``requirement`` this interpreter can install. """
    from packaging.requirements import Requirement

    req = Requirement(requirement)
    version, _file = _releaseFiles(req.name, req.specifier,
                                   supportedTags() if tags is None else tags)
    return version
