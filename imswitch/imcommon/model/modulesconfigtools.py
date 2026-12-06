import dataclasses
import importlib
import json
import os
import pkgutil
import shutil
from dataclasses import dataclass
from typing import List

from dataclasses_json import dataclass_json

import imswitch
from imswitch.imcommon.model import dirtools, initLogger


@dataclass_json
@dataclass(frozen=True)
class _Modules:
    enabled: List[str]


def getEnabledModuleIds():
    return _modules.enabled.copy()


def setEnabledModuleIds(moduleIds):
    global _modules
    _modules = dataclasses.replace(_modules, enabled=moduleIds)
    _writeModulesFile()


def _writeModulesFile():
    """ Writes modules.json, unless it already says the same.

    The file is replaced in one step (a temporary file beside it, then
    os.replace): it is read at import, and a second ImSwitch -- or a second
    test worker -- starting at that moment used to find it truncated and
    fail with a JSONDecodeError.

    Same content means the same JSON, and the file ends with a newline like
    the shipped one: a rewrite that differs from the shipped file only in
    its layout made syncUserDefaults take it for one the user edited, and
    updates of the default never arrived. """
    text = _modules.to_json(indent=4) + '\n'
    try:
        with open(_modulesFilePath, 'r', encoding='utf-8') as modulesFile:
            if json.loads(modulesFile.read()) == json.loads(text):
                return
    except (OSError, ValueError):
        pass
    temporary = f'{_modulesFilePath}.{os.getpid()}.tmp'
    with open(temporary, 'w', encoding='utf-8') as modulesFile:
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


def _readModulesFile():
    """ The modules modules.json enables, or None when there is no such
    file. It is read at import, before any window or log file exists: a
    file that cannot be read (cut short, edited by hand) must not stop
    ImSwitch from starting, so it counts as none and is kept as ``.bad``. """
    if not os.path.isfile(_modulesFilePath):
        return None
    try:
        with open(_modulesFilePath, 'r', encoding='utf-8') as modulesFile:
            data = json.loads(modulesFile.read())
        enabled = data.get('enabled') if isinstance(data, dict) else None
        if not isinstance(enabled, list) or not all(
                isinstance(moduleId, str) for moduleId in enabled):
            raise ValueError('"enabled" is not a list of module names')
        return _Modules.from_dict(data, infer_missing=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        badPath = _modulesFilePath + '.bad'
        logger = initLogger('modules config')
        logger.warning(f'Could not read {_modulesFilePath} ({error}); enabling the '
                       f'default modules. The file is kept as {badPath}')
        try:
            shutil.copyfile(_modulesFilePath, badPath)
        except OSError as copyError:
            logger.warning(f'Could not keep a copy of {_modulesFilePath}: {copyError}')
        return None


_modules = _readModulesFile()
if _modules is None:
    # No (readable) modules file: create it. Normally the copy of
    # _data/user_defaults/config/modules.json above has already created it;
    # keep this list in step with that file.
    _modules = _Modules(enabled=['imcontrol', 'improcess', 'imscripting'])

_writeModulesFile()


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
