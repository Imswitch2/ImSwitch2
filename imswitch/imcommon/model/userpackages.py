""" Python packages a user adds to a standalone bundle, without rebuilding it.

A frozen ImSwitch2 has no site-packages and no pip: everything it can import
was decided at build time.  Vendor wrappers the bundle may not carry
(``thorlabs_tsi_sdk``, ``imagingcontrol4``), device plugins and modules a
script needs can still be added, by installing them into
``ImSwitchConfig/python_packages`` with any Python of the bundle's version::

    pip install --target "<ImSwitchConfig>/python_packages" \\
        --python-version 3.12 --only-binary=:all: <package>

:func:`addUserPackagesFolder` puts that folder on the import path at start-up
of the frozen application (all three: the bundle entry script calls it before
anything else of ImSwitch2 is loaded).  A source or pip install has its own
site-packages and is left alone.

Design:

* **Appended**, never prepended: a module the bundle contains is always the
  bundle's.  A user copy of numpy or Qt in the folder must not replace the
  one the rest of the bundle was built against.  Packages in the folder that
  duplicate a bundled top-level module are named in one warning.
* Added with :func:`site.addsitedir`, which appends and processes ``.pth``
  files, as a site-packages would: ``pip install --target`` produces them for
  packages that need them (pywin32's DLL folders, legacy namespace
  packages).  ``site`` reports a broken ``.pth`` line on stderr and goes on.
* ``importlib.metadata`` reads every ``sys.path`` entry, so the ``.dist-info``
  folders pip writes there are found: a device plugin installed into the
  folder is discovered through its ``imswitch.manifest`` entry point, because
  discovery happens when a setup is loaded, long after this ran.
* On Windows the folder is also a DLL directory (:func:`os.add_dll_directory`),
  so a wrapper whose DLLs sit at the top of the folder loads them.
* Nothing here may stop ImSwitch2 from starting: every failure is logged.
"""

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass, field

from . import dirtools

#: Folder entries that are not importable top-level names.
_NOT_PACKAGES = ('__pycache__', 'bin', 'Scripts', 'include', 'share')

#: Kept for the life of the process: closing it removes the DLL directory.
_dllDirectoryHandles = []


@dataclass
class UserPackagesReport:
    """ What :func:`addUserPackagesFolder` did. """
    folder: str
    #: False when not frozen, or when the folder is missing or unreadable.
    added: bool = False
    #: Top-level importable names found in the folder.
    packages: list = field(default_factory=list)
    #: Those the bundle already contains; the bundled ones are used.
    shadowed: list = field(default_factory=list)
    #: Why the folder was not added, if it was not.
    reason: str = ''


def topLevelNames(folder):
    """ The top-level importable names in ``folder``: packages (folders), and
    modules (``x.py``, ``x.cpython-312-darwin.so``, ``x.cp312-win_amd64.pyd``).
    Metadata folders, ``.pth`` files and the like are not names. """
    names = set()
    for entry in os.listdir(folder):
        path = os.path.join(folder, entry)
        if os.path.isdir(path):
            if (entry in _NOT_PACKAGES or entry.endswith(('.dist-info', '.egg-info', '.data'))
                    or not entry.isidentifier()):
                continue
            names.add(entry)
        elif entry.endswith(('.py', '.pyd', '.so')):
            name = entry.split('.', 1)[0]
            if name.isidentifier():
                names.add(name)
    return sorted(names)


def _isBundled(name):
    """ Whether ``name`` is importable already, i.e. from the bundle. Asked
    before the folder joins the path, so the folder cannot answer it. """
    if name in sys.modules:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def addUserPackagesFolder(folder=None, *, frozen=None, logger=None):
    """ Append ``folder`` (default ``ImSwitchConfig/python_packages``) to the
    import path, in a frozen application only.

    ``frozen`` defaults to ``sys.frozen``, PyInstaller's own marker, and not to
    :func:`dirtools.isBundle`: its ``IMSWITCH_IS_BUNDLE`` is inherited by any
    Python a bundle starts, which has a site-packages of its own.

    Logs one INFO line naming the folder and what it holds, and a WARNING for
    packages that duplicate bundled modules.  Never raises. """
    if folder is None:
        folder = dirtools.getUserPackagesDir()
    if frozen is None:
        frozen = bool(getattr(sys, 'frozen', False))
    report = UserPackagesReport(folder=folder)
    if logger is None:
        from .logging import initLogger
        logger = initLogger('userpackages')
    if not frozen:
        report.reason = 'not a standalone bundle'
        return report

    pythonTag = f'Python {sys.version_info.major}.{sys.version_info.minor}'
    try:
        if not os.path.isdir(folder):
            report.reason = 'no such folder'
            logger.info(f'User packages folder {folder}: not present (optional; packages '
                        f'for this bundle\'s {pythonTag} can be installed there)')
            return report
        # What the device store moved aside while a session had it loaded
        # (see packagestore): nothing is imported yet, so it can go now.
        from . import packagestore
        packagestore.purgeTrash(folder)
        packages = topLevelNames(folder)
    except Exception as e:  # unreadable folder: say so and start without it
        report.reason = f'cannot be read: {e}'
        logger.warning(f'User packages folder {folder} cannot be read, not used: {e}')
        return report

    report.packages = packages
    report.shadowed = [name for name in packages if _isBundled(name)]
    try:
        try:
            import site
        except ImportError:  # a bundle that left `site` out: no .pth processing
            site = None
        if site is not None:
            site.addsitedir(folder)
        if folder not in sys.path:
            sys.path.append(folder)
        importlib.invalidate_caches()
    except Exception as e:
        report.reason = f'could not be added: {e}'
        logger.warning(f'User packages folder {folder} could not be added: {e}')
        return report
    report.added = True

    if sys.platform == 'win32' and hasattr(os, 'add_dll_directory'):
        try:
            _dllDirectoryHandles.append(os.add_dll_directory(folder))
        except Exception as e:
            logger.warning(f'User packages folder {folder}: not added as a DLL '
                           f'directory: {e}')

    logger.info(f'User packages folder {folder}: {len(packages)} top-level '
                f'package(s) added after the bundled ones ({pythonTag}'
                f'{", " + ", ".join(packages[:10]) if packages else ""}'
                f'{", ..." if len(packages) > 10 else ""})')
    if report.shadowed:
        logger.warning(f'User packages folder {folder} holds {", ".join(report.shadowed)}, '
                       f'which the bundle already contains: the bundled ones are used.')
    return report


# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
