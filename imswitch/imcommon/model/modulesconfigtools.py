import dataclasses
import importlib
import importlib.util
import os
import pkgutil
import sys
from dataclasses import dataclass
from typing import List

from dataclasses_json import dataclass_json

import imswitch
from imswitch.imcommon.model import dirtools


@dataclass_json
@dataclass(frozen=True)
class _Modules:
    enabled: List[str]


def getEnabledModuleIds():
    """ The modules this run loads: those given with ``--modules`` (see
    useModulesForThisRun), otherwise those modules.json names. """
    if _modulesForThisRun is not None:
        return list(_modulesForThisRun)
    return _modules.enabled.copy()


def getSavedModuleIds():
    """ The modules modules.json names -- what ImSwitch normally starts with,
    whatever ``--modules`` says for this run. """
    return _modules.enabled.copy()


def setEnabledModuleIds(moduleIds):
    """ Make ``moduleIds`` the modules ImSwitch starts with (modules.json).
    Modules given with ``--modules`` stay in force until this run ends, so
    restart with restartArgumentsForModuleChoice() to come up with them. """
    global _modules
    _modules = dataclasses.replace(_modules, enabled=list(moduleIds))
    _writeModulesFile()


def useModulesForThisRun(moduleIds):
    """ Load ``moduleIds`` in this run (``imswitch --modules``) while
    modules.json keeps naming the modules ImSwitch normally starts with.
    ``None`` goes back to modules.json. """
    global _modulesForThisRun
    _modulesForThisRun = None if moduleIds is None else list(moduleIds)


def modulesForThisRun():
    """ The modules given with ``--modules``, or None. """
    return None if _modulesForThisRun is None else list(_modulesForThisRun)


def resolveModulesArgument(value, availableModuleIds=None):
    """ The module ids ``imswitch --modules <value>`` asks for, in the order
    given: a comma-separated list of module ids (``improcess``,
    ``imcontrol,improcess``), case and spaces ignored, repeats dropped.
    Raises ValueError, naming the modules there are, for an unknown id or an
    empty list. """
    if availableModuleIds is None:
        availableModuleIds = getAvailableModules().keys()
    available = sorted(availableModuleIds)
    moduleIds = []
    for part in str(value).split(','):
        moduleId = part.strip().lower()
        if not moduleId or moduleId in moduleIds:
            continue
        if moduleId not in available:
            raise ValueError(f'there is no module "{part.strip()}"; there are: '
                             f'{", ".join(available)}.')
        moduleIds.append(moduleId)
    if not moduleIds:
        raise ValueError(f'name at least one module: {", ".join(available)}.')
    return moduleIds


def restartArgumentsForModuleChoice():
    """ This run's command-line arguments without ``--modules``, which would
    otherwise override the modules just chosen when ImSwitch comes back up. """
    arguments = []
    skipValue = False
    for argument in sys.argv[1:]:
        if skipValue:
            skipValue = False
        elif argument == MODULES_ARGUMENT:
            skipValue = True
        elif not argument.startswith(MODULES_ARGUMENT + '='):
            arguments.append(argument)
    return arguments


MODULES_ARGUMENT = '--modules'


def _writeModulesFile():
    """ Writes modules.json, unless it already says the same.

    The file is replaced in one step (a temporary file beside it, then
    os.replace): it is read at import, and a second ImSwitch -- or a second
    test worker -- starting at that moment used to find it truncated and
    fail with a JSONDecodeError. """
    text = _modules.to_json(indent=4)
    try:
        with open(_modulesFilePath, 'r') as modulesFile:
            if modulesFile.read() == text:
                return
    except OSError:
        pass
    temporary = f'{_modulesFilePath}.{os.getpid()}.tmp'
    with open(temporary, 'w') as modulesFile:
        modulesFile.write(text)
    os.replace(temporary, _modulesFilePath)


def getAvailableModules():
    """ Returns the available modules as an { id: name } dict. """

    def iter_namespace(ns_pkg):
        # PyInstaller-compatible alternative to pkgutil.iter_modules
        # Source: https://github.com/pyinstaller/pyinstaller/issues/1905#issuecomment-525221546

        prefix = ns_pkg.__name__ + '.'
        for p in pkgutil.iter_modules(ns_pkg.__path__, prefix):
            yield p[1]

        # special handling when the package is bundled with PyInstaller 3.5
        # See https://github.com/pyinstaller/pyinstaller/issues/1905#issuecomment-445787510
        toc = set()
        for importer in pkgutil.iter_importers(ns_pkg.__name__.partition('.')[0]):
            if hasattr(importer, 'toc'):
                toc |= importer.toc
        for name in toc:
            if name.startswith(prefix):
                yield name

    moduleIdsAndNamesDict = {}
    for modulePkgPath in sorted(iter_namespace(imswitch)):
        if not modulePkgPath.startswith('imswitch.') or modulePkgPath.count('.') != 1:
            continue

        # E.g. "imswitch.imcontrol" -> "imcontrol"
        moduleId = modulePkgPath[modulePkgPath.rindex('.') + 1:]

        # A module is a package. Plain files next to them (demo.py, the
        # test_*.py files) are not imported: a packaged application has no
        # pytest for the tests to import.
        spec = importlib.util.find_spec(modulePkgPath)
        if spec is None or spec.submodule_search_locations is None:
            continue

        modulePkg = importlib.import_module(modulePkgPath)

        if (not hasattr(modulePkg, '__imswitch_module__') or
                modulePkg.__imswitch_module__ is not True):
            # ImSwitch modules must have __imswitch_module__ == True
            continue

        moduleName = modulePkg.__title__ if hasattr(modulePkg, '__title__') else moduleId
        moduleIdsAndNamesDict[moduleId] = moduleName

    return moduleIdsAndNamesDict


dirtools.initUserFilesIfNeeded()
_modulesFilePath = os.path.join(dirtools.UserFileDirs.Config, 'modules.json')

if not os.path.isfile(_modulesFilePath):
    # Modules file doesn't exist, create it. Normally the copy of
    # _data/user_defaults/config/modules.json above has already created it;
    # keep this list in step with that file.
    _modules = _Modules(enabled=['imcontrol', 'improcess', 'imscripting'])
else:
    with open(_modulesFilePath, 'r') as modulesFile:
        _modules = _Modules.from_json(modulesFile.read(), infer_missing=True)

_writeModulesFile()

_modulesForThisRun = None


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
