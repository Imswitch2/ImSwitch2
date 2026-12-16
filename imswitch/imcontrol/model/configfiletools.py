import dataclasses
import json
import os
import shutil
import sys

import numpy as np

<<<<<<< HEAD
from imswitch.imcommon.model import dirtools, initLogger
from . import setup_migration, setup_patch, setupfolder
=======
from imswitch.imcommon.model import dirtools, initLogger, userfolder
from . import setup_patch, setupfolder
>>>>>>> origin/claude/project-thread-merskz
from .Options import Options
from .setup_file_values import sanitizeSetupData


# Keys of removed SetupInfo fields: still accepted when a file is loaded (they land
# in ``_catchAll``), dropped when a file is written back. ``slm`` configured the
# single-SLM panel, replaced by the ``slms`` section.
_LEGACY_SETUP_INFO_KEYS = {'defaultLaserPresetForScan', 'slm'}

_logger = initLogger('configfiletools')


def getSetupList(folder=None):
    """ The setup files in ``folder`` -- by default this computer's setup
    folder -- and its subfolders, named relative to it ('/' separators):
    those at the top first, then each subfolder in turn. """
    return setupfolder.listSetupFiles(getSetupFilesDir() if folder is None else folder)


def _defaultSetupFileName(setupList):
    """Choose the safest first-run setup deterministically."""
    if 'example_no_hardware.json' in setupList:
        return 'example_no_hardware.json'
    if setupList:
        return setupList[0]
    return ''


def getSetupFilesDir(options=None):
    """ The folder this computer keeps its hardware setup files in: the
    ``setupFolder`` of ``options`` (by default the options in use), or
    ``<ImSwitchConfig>/imcontrol_setups`` when that is not set. """
    if options is None:
        options, _ = loadOptions()
    return setupfolder.setupFolderOf(getattr(options, 'setupFolder', ''))


def getSetupFilePath(setupFileName, options=None):
    """ Where a setup file of this name lives, whether or not it exists yet:
    ``setupFileName`` is relative to the setup folder of ``options`` (by
    default the options in use), or absolute. """
    return setupfolder.setupFilePath(getSetupFilesDir(options), setupFileName)


def loadSetupInfo(options, setupInfoType):
    """Decode the active setup file into ``setupInfoType``.

    A blank or unreadable value in a typed field (``"lineClockTriggerV": ""``,
    ``"simulation": "false"``) does not stop Hardware Control: it is logged
    with its JSON path and the field's default is used instead (see
    :mod:`setup_file_values`). The file on disk is left as written.
    """
    # UTF-8 whatever the locale: the Config Studio writes setups as UTF-8.
    path = getSetupFilePath(options.setupFileName, options)
    with open(path, encoding='utf-8') as setupFile:
        try:
            data = json.loads(setupFile.read())
        except json.JSONDecodeError as error:
            # The start-up error page shows this text: it must name the file.
            raise ValueError(
                f'The setup file {path} is not valid JSON ({error.msg} at line '
                f'{error.lineno}, column {error.colno}). Fix it in the Config '
                f'Studio or a text editor, or pick another setup.') from error
    if not isinstance(data, dict):
        raise ValueError(
            f'The setup file {path} does not hold a setup: it must be a JSON '
            f'object ({{...}}), not {type(data).__name__}. Pick another setup.')
    data = upgradeLoadedSetup(data, options.setupFileName)
    fixes = []
    data = _tolerateUnreadableValues(data, setupInfoType, options.setupFileName, fixes)
    setupInfo = setupInfoType.from_dict(data, infer_missing=True)
    # Kept for the start-up messages (not a field: never written back).
    try:
        setupInfo.setupFileFixes = tuple(fixes)
    except Exception:  # noqa: BLE001 - a setup type that refuses attributes
        pass
    return setupInfo


def upgradeLoadedSetup(data, setupFileName=''):
    """``data`` (a parsed setup file) in the current setup format. An older
    file is upgraded in memory with one log line per change; the file on disk
    is not touched (the Config Studio offers to save it upgraded). A file
    from a newer ImSwitch2 is read as it is, with a warning."""
    if not isinstance(data, dict):
        return data
    fromFormat = setup_migration.setupFormatOf(data)
    if fromFormat > setup_migration.CURRENT_SETUP_FORMAT:
        _logger.warning(
            f'Setup file {setupFileName} is written in setup format {fromFormat}; '
            f'this ImSwitch2 reads format {setup_migration.CURRENT_SETUP_FORMAT}. '
            f'Settings it does not know are ignored.')
        return data
    upgraded, changes = setup_migration.upgradeSetupData(data)
    if changes:
        _logger.info(
            f'Setup file {setupFileName} is in setup format {fromFormat}; read as '
            f'format {setup_migration.CURRENT_SETUP_FORMAT} ({len(changes)} '
            f'change(s); the file is unchanged, the Config Studio can save it upgraded):')
        for change in changes:
            _logger.info(f'  {change}')
    return upgraded


def _tolerateUnreadableValues(data, setupInfoType, setupFileName, fixesOut=None):
    try:
        cleaned, fixes = sanitizeSetupData(data, setupInfoType)
    except Exception:
        # The tolerance pass must never make loading worse than decoding the
        # file as written.
        _logger.exception(
            f'Could not check setup file {setupFileName} for unreadable '
            f'values; decoding it as written'
        )
        return data
    for fix in fixes:
        _logger.warning(f'Setup file {setupFileName}: {fix}')
    if fixesOut is not None:
        fixesOut.extend(fixes)
    return cleaned


def pruneDefaultSetupInfoFields(setupInfo) -> dict:
    """Serialize a SetupInfo to a dict, omitting top-level fields whose value
    equals the field default (e.g. ``rotators: null``, an all-default
    ``nidaq`` section).

    loadSetupInfo() parses with ``infer_missing=True``, so a missing key and
    an explicit default/null value load identically — the round-trip is
    lossless. Without this, every full-file rewrite (laser preset save,
    camera ROI save) pollutes hand-maintained setup files with machine-added
    default sections for hardware the setup does not have.
    """
    data = setupInfo.to_dict()
    for key in _LEGACY_SETUP_INFO_KEYS:
        data.pop(key, None)
    catchAll = data.get('_catchAll')
    if isinstance(catchAll, dict):
        for key in _LEGACY_SETUP_INFO_KEYS:
            catchAll.pop(key, None)
        if not catchAll:
            data.pop('_catchAll', None)
    for fieldInfo in dataclasses.fields(type(setupInfo)):
        name = fieldInfo.name
        if name not in data:
            continue
        if fieldInfo.default is not dataclasses.MISSING:
            default = fieldInfo.default
        elif fieldInfo.default_factory is not dataclasses.MISSING:
            default = fieldInfo.default_factory()
        else:
            continue
        if getattr(setupInfo, name) == default:
            del data[name]
    return data


def saveSetupInfo(options, setupInfo, *, sections=None):
    """Write ``setupInfo`` to the setup file of ``options``.

    With ``sections`` -- top-level keys, or tuples of keys naming a part of a
    section, e.g. ``('focusLock', 'frameCropx')`` -- only those parts are
    written, into the file as it is on disk now. Everything else in it stays
    as it is: changes the Config Studio saved since this setup was loaded,
    keys the typed setup does not know, their order. A save of one thing
    (a laser preset, a ROI) must not write the whole stale in-memory setup.
    Without ``sections`` the whole setup is written.

    The text is produced before the file is touched, and replaces it in one
    step: a value that cannot be written leaves the file as it was.
    """
    path = getSetupFilePath(options.setupFileName, options)
    data = _plainJson(pruneDefaultSetupInfoFields(setupInfo))
    try:
        _saveSetupInfoTo(path, data, sections)
    except OSError as error:
        if not userfolder.isWriteError(error):
            raise
        userfolder.reportUnwritable(error, f'the setup {options.setupFileName}',
                                    folder=os.path.dirname(path))


def _saveSetupInfoTo(path, data, sections):
    if sections is None or not os.path.isfile(path):
        setup_patch.writeTextAtomically(path, json.dumps(data, indent=4, ensure_ascii=False))
        return
    with open(path, encoding='utf-8') as setupFile:
        text = setupFile.read()
    onDisk = json.loads(text)
    if not isinstance(onDisk, dict):
        raise ValueError(f'{path} does not hold a setup (a JSON object)')
    before = json.dumps(onDisk)
    for section in sections:
        _copyPart(data, onDisk, (section,) if isinstance(section, str) else tuple(section))
    if json.dumps(onDisk) != before:
        setup_patch.writeTextAtomically(
            path,
            json.dumps(onDisk, indent=setup_patch._indentOf(text), ensure_ascii=False)
            + ('\n' if text.endswith('\n') else ''),
        )


def _plainJson(data):
    """``data`` as JSON reads it back; numpy numbers (a laser value a
    script set as ``np.int64``) become plain numbers. Raises before any
    file is opened when something cannot be written."""
    def plain(value):
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, np.ndarray):
            return value.tolist()
        raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')
    return json.loads(json.dumps(data, default=plain))


_MISSING = object()


def _copyPart(source, target, keys):
    """Set the part ``keys`` of ``target`` (the file) to that of ``source``
    (the typed setup); a part ``source`` does not have is removed. A section
    the file does not have as an object is taken whole from ``source``."""
    for depth, key in enumerate(keys):
        value = source.get(key, _MISSING) if isinstance(source, dict) else _MISSING
        last = depth == len(keys) - 1
        if not last and not isinstance(target.get(key), dict):
            if value is not _MISSING:
                target[key] = value
            return
        if last:
            if value is _MISSING:
                target.pop(key, None)
            else:
                target[key] = value
            return
        source, target = value, target[key]


def loadOptions():
    """ The options, naming the setup this run uses: the one given with
    ``--setup`` (see useSetupForThisRun), otherwise the options file's. """
    global _options

    optionsDidNotExist = False
    if _options is None:
        _options = _readOptionsFile()
        if _options is None:
            _options = Options(
                setupFileName=_defaultSetupFileName(
                    getSetupList(setupfolder.defaultSetupFolder())
                )
            )
            optionsDidNotExist = True
        else:
            _options = _followMovedSetup(_options)

    if _setupForThisRun is not None:
        return dataclasses.replace(_options, setupFileName=_setupForThisRun), optionsDidNotExist
    return _options, optionsDidNotExist


def _readOptionsFile():
    """ The options the options file holds, or None when there is none. A
    file that cannot be read (empty, cut short, not options) counts as
    none, so that the setup picker comes up instead of ImSwitch failing to
    start; it is kept beside as ``.bad`` for the operator to look at. """
    if not os.path.isfile(_optionsFilePath):
        return None
    try:
        with open(_optionsFilePath, encoding='utf-8') as optionsFile:
            return Options.from_json(optionsFile.read(), infer_missing=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        badPath = _optionsFilePath + '.bad'
        _logger.warning(f'Could not read the options file {_optionsFilePath} ({error}); '
                        f'starting as if there were none. The file is kept as {badPath}')
        try:
            shutil.copyfile(_optionsFilePath, badPath)
        except OSError as copyError:
            _logger.warning(f'Could not keep a copy of the options file: {copyError}')
        return None


def _followMovedSetup(options):
    """ Options naming a shipped example setup that the defaults sync has
    since sorted into a subfolder of the default setup folder name its new
    place instead, written back so that the Config Studio and the next start
    agree. Any other setup that is not where the options say is left as it
    is: a same-named file elsewhere (a backup, an archived version) is only
    a suggestion, offered in the setup picker (movedSetupCandidate). """
    name = options.setupFileName
    found = movedSetupCandidate(options)
    if found is None or not _isMovedShippedSetup(options, name, found):
        return options
    moved = dataclasses.replace(options, setupFileName=found)
    from imswitch.imcommon.model import initLogger
    logger = initLogger('setup files')
    logger.info(f'Setup "{name}" is now "{found}" in the setup folder; using it')
    try:
        _writeOptionsFile(moved)
    except OSError as error:
        logger.warning(f'Could not record the new place of the setup in the options: {error}')
    return moved


def movedSetupCandidate(options):
    """ When the setup ``options`` name is not in the setup folder: the one
    setup of that file name in a subfolder, named relative to the folder
    ('subfolder/name.json'), as the setup list names it. None otherwise. """
    name = options.setupFileName
    found = setupfolder.findSetupFile(getSetupFilesDir(options), name)
    return None if found is None or found == name else found


def _isMovedShippedSetup(options, name, found):
    """ Whether ``name`` is a setup ImSwitch once shipped at the top of the
    default setup folder, and ``found`` is where it ships it now -- the
    move the defaults sync makes (dirtools.syncUserDefaults). """
    if setupfolder.setupFolderSetting(getSetupFilesDir(options)) != '':
        return False  # the sync only ever touches the default folder
    root = setupfolder.DEFAULT_FOLDER_NAME
    oldPath = f'{root}/{name}'
    if oldPath not in dirtools.loadDefaultsHistory():
        return False
    shipped = [f'{root}/{setup}'
               for setup in setupfolder.listSetupFiles(setupfolder.shippedSetupFolder())]
    return dirtools.movedDefaultPath(oldPath, shipped) == f'{root}/{found}'


def saveOptions(options):
    """ Write the options file. While a ``--setup`` setup is in force the file
    keeps naming the setup it named; only saveSetupChoice() changes that. """
    if _setupForThisRun is not None:
        loadOptions()
        options = dataclasses.replace(options, setupFileName=_options.setupFileName)
    _writeOptions(options)


def saveSetupChoice(setupFileName):
    """ Make ``setupFileName`` the setup ImSwitch starts with, as picking a
    setup does. A setup given with ``--setup`` stays in force until this run
    ends, so restart with restartArgumentsForSetupChoice() to come up with the
    choice. """
    loadOptions()
    _writeOptions(dataclasses.replace(_options, setupFileName=setupFileName))


def _writeOptions(options):
    global _options

    _options = options
    _writeOptionsFile(options)


def _writeOptionsFile(options):
    """ Write the options file, unless it already says the same -- it is
    written at every start, and read by a second ImSwitch or the Config
    Studio at any time, so it is replaced in one step, never emptied. """
    text = options.to_json(indent=4)
    try:
        with open(_optionsFilePath, encoding='utf-8') as optionsFile:
            if optionsFile.read() == text:
                return
    except (OSError, ValueError):
        pass
    try:
        setup_patch.writeTextAtomically(_optionsFilePath, text)
    except OSError as error:
        if not userfolder.isWriteError(error):
            raise
        userfolder.reportUnwritable(error, 'the options')


def resolveSetupArgument(value):
    """ The setup file ``imswitch --setup <value>`` asks for, as the name the
    options file would hold. ``value`` is, with or without ``.json``:

    - a path relative to the setup folder, ``name`` or ``subfolder/name``
      (looked up there first, whatever the current directory holds);
    - a bare file name that exactly one subfolder holds -- several are
      ambiguous and refused, listing the candidates;
    - a path, absolute or relative to the current directory, of a file in
      the setup folder.

    Anything that resolves to a place outside the setup folder (``..``,
    symlinks, an absolute path) is refused. Raises ValueError, saying what
    there is to choose from, otherwise. """
    folder = getSetupFilesDir()
    root = os.path.realpath(folder)
    name = value.strip()
    if not name.lower().endswith('.json'):
        name += '.json'
    notInFolder = ValueError(f'"{value}" is not in the setups folder {folder}; '
                             f'copy it there first.')

    outsideFile = None
    if os.path.isabs(name):
        if not setupfolder.isInside(name, root):
            raise notInFolder
        candidates = [setupfolder.setupNameFor(os.path.realpath(name), root)]
    else:
        inFolder = os.path.realpath(os.path.join(folder, name))
        candidates = []
        if setupfolder.isInside(inFolder, root):
            candidates.append(setupfolder.setupNameFor(inFolder, root))
        # Then a path from the current directory that lands in the folder.
        fromCwd = os.path.realpath(name)
        if setupfolder.isInside(fromCwd, root):
            candidates.append(setupfolder.setupNameFor(fromCwd, root))
        elif not candidates:
            raise notInFolder
        elif os.path.dirname(name) and os.path.isfile(fromCwd):
            outsideFile = notInFolder  # raised below unless the folder has it

    setups = getSetupList(folder)
    for candidate in candidates:
        for setup in setups:
            if os.path.normcase(setup) == os.path.normcase(candidate):
                return setup
    if outsideFile:
        raise outsideFile

    if not os.path.isabs(name) and '/' not in name and os.sep not in name:
        matches = [setup for setup in setups
                   if os.path.normcase(setup.rsplit('/', 1)[-1]) == os.path.normcase(name)]
        if len(matches) > 1:
            options = ', '.join(match[:-len('.json')] for match in matches)
            raise ValueError(f'The setup name "{value}" is ambiguous in {folder}: '
                             f'it could be {options}. Name the subfolder, e.g. '
                             f'"{matches[0][:-len(".json")]}".')
        if matches:
            return matches[0]
    raise ValueError(f'There is no setup "{name}" in {folder}. '
                     f'Available: {", ".join(setups) or "none"}.')


def useSetupForThisRun(setupFileName):
    """ Run with ``setupFileName`` (``imswitch --setup``) while the options
    file keeps naming the setup ImSwitch normally starts with.

    loadOptions() names it from now on, so a change saved to the running
    setup lands in its file, and saveOptions() leaves the options file's
    setup as it is. """
    global _setupForThisRun
    _setupForThisRun = setupFileName


def setupForThisRun():
    """ The setup given with ``--setup``, or None. """
    return _setupForThisRun


def restartArgumentsForSetupChoice():
    """ This run's command-line arguments without ``--setup`` or ``--demo``,
    which would otherwise override the setup just chosen when ImSwitch comes
    back up. """
    arguments = []
    skipValue = False
    for argument in sys.argv[1:]:
        if skipValue:
            skipValue = False
        elif argument in (SETUP_ARGUMENT, DEMO_ARGUMENT):
            skipValue = True
        elif not argument.startswith((SETUP_ARGUMENT + '=', DEMO_ARGUMENT + '=')):
            arguments.append(argument)
    return arguments


SETUP_ARGUMENT = '--setup'
DEMO_ARGUMENT = '--demo'

dirtools.initUserFilesIfNeeded()
os.makedirs(setupfolder.defaultSetupFolder(), exist_ok=True)
_optionsFilePath = os.path.join(dirtools.UserFileDirs.Config, 'imcontrol_options.json')

_options = None  # as the options file holds them
_setupForThisRun = None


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
