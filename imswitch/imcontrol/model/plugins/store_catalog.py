"""What the device store of ImControl offers.

The store (``imswitch/imcontrol/view/DeviceStoreDialog.py``) installs Python
packages into ``ImSwitchConfig/python_packages`` of a standalone bundle, with
:mod:`imswitch.imcommon.model.packagestore`.  This module is its list: the
device plugins and vendor packages a rig is likely to need, where each comes
from, and what the user has to know before installing it.

Three sources:

* ``shipped``: a wheel inside the installer (``imswitch/_data/device_plugins``,
  built by ``imswitch.spec`` from ``examples/plugins``).  It needs no network
  and is the plugin of the ImSwitch2 commit that was installed, so *Update*
  appears after an ImSwitch2 update that changed the plugin.
* ``requirements``: packages fetched from PyPI, with the requirements of
  theirs that ImSwitch2 does not contain.
* neither: a package the vendor hands out as a file (*Install from file…*).

Qt-free.
"""

from __future__ import annotations

import glob
import os
import sys
from dataclasses import dataclass

from imswitch.imcommon.model import dirtools, packagestore

SHIPPED_WHEELS_FOLDER = 'device_plugins'


@dataclass(frozen=True)
class CatalogEntry:
    id: str
    """Stable key of the row."""

    name: str
    """What the row is called."""

    description: str

    shipped: str | None = None
    """Distribution name of a wheel shipped with the installer."""

    requirements: tuple = ()
    """PyPI requirements, installed after the shipped wheel."""

    managers: tuple = ()
    """``managerName`` values a setup file can use once this is installed."""

    notice: str | None = None
    """Shown before installing; the user has to confirm it."""

    also_needed: str | None = None
    """What this package cannot bring (a vendor driver, a runtime)."""

    platforms: tuple = ()
    """``sys.platform`` values it works on; empty for all."""

    @property
    def distributions(self) -> tuple:
        """Distribution names this entry installs by name."""
        from packaging.requirements import Requirement

        names = [self.shipped] if self.shipped else []
        names += [Requirement(text).name for text in self.requirements]
        return tuple(names)

    @property
    def primary(self) -> str | None:
        """The distribution whose state the row shows."""
        names = self.distributions
        return names[0] if names else None

    def supportsThisPlatform(self) -> bool:
        return not self.platforms or sys.platform in self.platforms


CATALOG: tuple = (
    CatalogEntry(
        id='imagingcontrol4',
        name='IC Imaging Control 4 (The Imaging Source)',
        description=(
            'The vendor\'s Python package for The Imaging Source cameras. ImSwitch2 '
            'already contains the camera plugin (tis.camera-ic4); this is what lets '
            'it open a real camera instead of its mock.'),
        requirements=('imagingcontrol4>=1.5',),
        managers=('tis.camera-ic4',),
        notice=(
            'imagingcontrol4 is proprietary software of The Imaging Source Europe '
            'GmbH, downloaded from PyPI. By installing it you accept its end-user '
            'licence agreement (https://pypi.org/project/imagingcontrol4/), which '
            'allows its use to operate The Imaging Source devices.'),
        also_needed=(
            'The IC4 GenTL producer for your camera interface (USB3 Vision or '
            'GigE Vision), from The Imaging Source\'s download page.'),
        platforms=('win32', 'linux'),
    ),
    CatalogEntry(
        id='imswitch-device-thorlabs',
        name='Thorlabs device plugin (TSI cameras, Kinesis MLS203 stage)',
        description=(
            'The plugin versions of the Thorlabs scientific camera and Kinesis XY '
            'stage managers (thorlabs.tsi-camera, thorlabs.kinesis-stage).'),
        shipped='imswitch-device-thorlabs',
        managers=('thorlabs.tsi-camera', 'thorlabs.kinesis-stage'),
        notice=(
            'This plugin also answers to the names ThorCamTSIManager and '
            'KinesisStageManager. Once it is installed, a setup that uses those '
            'names runs the plugin\'s code instead of the managers built into '
            'ImSwitch2, for the camera and for the stage. Check stage moves at low '
            'risk after installing it; uninstalling it brings the built-in managers '
            'back.'),
        also_needed=(
            'Thorlabs Kinesis for the stage. For a TSI camera, ThorCam and the '
            'thorlabs_tsi_sdk Python package from its SDK folder (Install from file…).'),
    ),
    CatalogEntry(
        id='imswitch-zhinst-devices',
        name='Zurich Instruments lock-in plugin',
        description=(
            'A lock-in demodulator of a Zurich Instruments instrument as a detector '
            '(zhinst.lockin-demod), with the vendor\'s zhinst-toolkit from PyPI.'),
        shipped='imswitch-zhinst-devices',
        requirements=('zhinst-toolkit>=0.8',),
        managers=('zhinst.lockin-demod',),
        also_needed='LabOne, running on this computer or reachable on the network.',
    ),
)


def entryById(entryId: str) -> CatalogEntry | None:
    for entry in CATALOG:
        if entry.id == entryId:
            return entry
    return None


def entryForDistribution(name: str) -> CatalogEntry | None:
    key = packagestore.normalizeName(name)
    for entry in CATALOG:
        if key in {packagestore.normalizeName(item) for item in entry.distributions}:
            return entry
    return None


# --- Shipped wheels ----------------------------------------------------------


def shippedWheelsFolder() -> str:
    return os.path.join(dirtools.DataFileDirs.Root, SHIPPED_WHEELS_FOLDER)


def shippedWheel(distribution: str, folder: str | None = None) -> str | None:
    """The path of the shipped wheel of ``distribution``, or None: a pip or
    source install ships none."""
    key = packagestore.normalizeName(distribution)
    best = None
    for path in sorted(glob.glob(os.path.join(folder or shippedWheelsFolder(), '*.whl'))):
        try:
            info = packagestore.parseWheelFilename(path)
        except packagestore.StoreError:
            continue
        if info.key == key:
            best = path
    return best


# --- Status ------------------------------------------------------------------

NOT_INSTALLED = 'not_installed'
INSTALLED = 'installed'
UPDATE_AVAILABLE = 'update_available'
UNAVAILABLE = 'unavailable'      # nothing to install it from here
WRONG_PLATFORM = 'wrong_platform'


@dataclass(frozen=True)
class EntryStatus:
    state: str
    installedVersion: str = ''
    availableVersion: str = ''
    detail: str = ''


def statusOf(entry: CatalogEntry, packagesFolder: str, *, shippedFolder: str | None = None,
             newestVersions: dict | None = None) -> EntryStatus:
    """The state of ``entry`` in ``packagesFolder``.

    ``newestVersions`` maps a distribution name to the newest version PyPI
    has, when someone looked it up; without it a PyPI package that is
    installed shows as installed."""
    if not entry.supportsThisPlatform():
        return EntryStatus(WRONG_PLATFORM, detail=f'Not available on {sys.platform}')
    primary = entry.primary
    installed = packagestore.findInstalled(primary, packagesFolder) if primary else None

    if entry.shipped:
        wheel = shippedWheel(entry.shipped, shippedFolder)
        if wheel is None:
            if installed is not None:
                return EntryStatus(INSTALLED, installed.version)
            return EntryStatus(
                UNAVAILABLE,
                detail='Comes with the standalone installers; this ImSwitch2 has no copy')
        available = packagestore.parseWheelFilename(wheel).version
        if installed is None:
            return EntryStatus(NOT_INSTALLED, availableVersion=available)
        # The plugins keep one version number over many commits, so the wheel
        # itself is compared: installed from another build of it means stale.
        if installed.origin.get('sha256') != packagestore.fileSha256(wheel):
            return EntryStatus(UPDATE_AVAILABLE, installed.version, available,
                               detail='differs from the one this ImSwitch2 came with')
        return EntryStatus(INSTALLED, installed.version, available)

    if installed is None:
        return EntryStatus(NOT_INSTALLED)
    newest = (newestVersions or {}).get(packagestore.normalizeName(primary))
    if newest and _isNewer(newest, installed.version):
        return EntryStatus(UPDATE_AVAILABLE, installed.version, newest)
    return EntryStatus(INSTALLED, installed.version, newest or '')


def _isNewer(candidate: str, installed: str) -> bool:
    from packaging.version import InvalidVersion, Version

    try:
        return Version(candidate) > Version(installed)
    except InvalidVersion:
        return False


def installEntry(entry: CatalogEntry, packagesFolder: str, *, shippedFolder: str | None = None,
                 report=None) -> list:
    """Install or update ``entry``: its shipped wheel, then its PyPI
    requirements.  Returns the distributions installed."""
    report = report or (lambda text: None)
    done = []
    if entry.shipped:
        wheel = shippedWheel(entry.shipped, shippedFolder)
        if wheel is None:
            raise packagestore.StoreError(
                f'{entry.name} comes with the standalone installers; this ImSwitch2 '
                f'has no copy to install.')
        report(f'Installing {entry.shipped}…')
        done.append(packagestore.installWheel(
            wheel, packagesFolder,
            origin={'source': 'shipped', 'sha256': packagestore.fileSha256(wheel)}))
    for requirement in entry.requirements:
        installed, _plan = packagestore.installFromPyPI(
            requirement, packagesFolder, report=report)
        done.extend(installed)
    return done


def uninstallEntry(entry: CatalogEntry, packagesFolder: str) -> list:
    """Remove the distributions ``entry`` installs by name (not the
    requirements PyPI added; those have rows of their own)."""
    removed = []
    for name in entry.distributions:
        if packagestore.findInstalled(name, packagesFolder) is not None:
            removed.append(packagestore.uninstall(name, packagesFolder))
    return removed
