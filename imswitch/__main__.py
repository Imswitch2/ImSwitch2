import argparse
import importlib
import os
import sys
import traceback

import imswitch
from imswitch.imcommon.model import dirtools

try:
    from imswitch.imcommon import prepareApp, launchApp
    from imswitch.imcommon.controller import ModuleCommunicationChannel, MultiModuleWindowController
    from imswitch.imcommon.model import (
        launchmodes, modulesconfigtools, pythontools, initLogger, userfolder,
    )
    from imswitch.imcommon.model.gui_diagnostics import (
        startGuiStallWatchdog, stallThresholdFromEnvironment,
    )
    from imswitch.imcommon.model.logging import attachLogFile, setLogLevel
    from imswitch.imcommon.view import MultiModuleWindow, ModuleLoadErrorView
except dirtools.UserFolderError as _error:
    # The user folder is read at import. One readable line, not a traceback.
    sys.exit(str(_error))

# --setup value that asks for the setup in a dialog instead of naming it.
_CHOOSE_SETUP = 'choose'


def main():
    # No abbreviations: a restart that drops --setup looks for it spelled out.
    parser = argparse.ArgumentParser(prog='imswitch', description='ImSwitch launcher',
                                     allow_abbrev=False)
    parser.add_argument('--debug', action='store_true',
                        help='Enable DEBUG-level log output from all managers.')
    parser.add_argument('--scale', type=float, default=None, metavar='FACTOR',
                        help='Scale the entire UI by this factor (e.g. 0.8 for 80%%). '
                             'Overrides the IMSWITCH_UI_SCALE environment variable.')
    parser.add_argument('--setup', default=None, metavar='SETUP',
                        help='Start with this hardware setup for this run only; the setup '
                             'ImSwitch normally starts with is left as it is. '
                             'SETUP is a file in the setup folder, with or without '
                             '.json: "name", "subfolder/name", or a bare name that '
                             'exactly one subfolder holds. Anything outside the '
                             'setup folder is refused. '
                             f'"{_CHOOSE_SETUP}" asks for it in the setup dialog.')
    parser.add_argument('--demo', default=None, metavar='NAME',
                        help='Start on a simulated microscope that ships with ImSwitch, '
                             'for this run only. "python -m imswitch.demo" lists them.')
    parser.add_argument(modulesconfigtools.MODULES_ARGUMENT, default=None, metavar='MODULES',
                        help='Start with these modules for this run only; the modules '
                             'ImSwitch normally starts with are left as they are. '
                             'MODULES is a comma-separated list of module ids, e.g. '
                             '"improcess" (image processing alone: no hardware setup is '
                             'asked for or loaded) or "imcontrol,improcess".')
    parser.add_argument('--gui-stall-seconds', type=float, default=None, metavar='N',
                        help='Diagnostics: when the window has not handled events for N '
                             'seconds, write the stacks of all threads to '
                             'logs/gui_stall.log in the ImSwitch user folder (again every N '
                             'seconds while it lasts). On 64-bit Windows a stall of 2 s or '
                             'more also captures the native stacks of all threads to '
                             'logs/native_stalls (IMSWITCH_GUI_STALL_NATIVE_SECONDS sets '
                             'the 2 s; 0 turns it off). Off by default. Overrides the '
                             'IMSWITCH_GUI_STALL_SECONDS environment variable.')
    args, _unused = parser.parse_known_args()
    if args.demo is not None and args.setup is not None:
        parser.error('--demo brings its own setup; leave --setup out.')
    if args.modules is not None:
        try:
            runModuleIds = modulesconfigtools.resolveModulesArgument(args.modules)
        except ValueError as e:
            parser.error(f'{modulesconfigtools.MODULES_ARGUMENT}: {e}')
        if 'imcontrol' not in runModuleIds and (args.setup is not None
                                                or args.demo is not None):
            parser.error('--setup and --demo choose a hardware setup, which only '
                         f'imcontrol loads; add it to {modulesconfigtools.MODULES_ARGUMENT}.')
        modulesconfigtools.useModulesForThisRun(runModuleIds)
    if args.debug:
        setLogLevel('DEBUG')

    logger = initLogger('main')

    # Before the modules load, so a crash while loading one is still on disk.
    # Records emitted even earlier than this (during imports) are in the
    # in-memory buffer and get written into the file as its first lines.
    attachLogFile(os.path.join(dirtools.UserFileDirs.Root, 'logs', 'imswitch.log'))

    logger.info(f'Starting ImSwitch {imswitch.__version__}')
    try:
        import pyqtgraph
        from qtpy import QtCore
        from importlib import metadata
        try:
            napariVersion = metadata.version('napari')      # without importing it
        except Exception:
            napariVersion = 'not installed'
        logger.info(f'Python {sys.version.split()[0]}, Qt {QtCore.qVersion()}, '
                    f'pyqtgraph {pyqtgraph.__version__}, napari {napariVersion}')
    except Exception:
        pass

    enabledModuleIds = modulesconfigtools.getEnabledModuleIds()
    identity = launchmodes.identityForModules(enabledModuleIds)
    app = prepareApp(scale=args.scale, identity=identity)
    _guardSecondInstance(logger)

    if args.demo is not None:
        # After prepareApp, like --setup below: the shipped setup, copied
        # afresh, for this run only (a restart places it again).
        from imswitch import demo
        try:
            demo.useForThisRun(args.demo)
        except (ValueError, OSError) as e:
            logger.error(f'--demo: {e}')
            parser.error(f'--demo: {e}')
    stallSeconds = (args.gui_stall_seconds if args.gui_stall_seconds is not None
                    else stallThresholdFromEnvironment())
    if stallSeconds:
        # Kept referenced for the life of the process: the heartbeat timer and
        # the watching thread stop when it is collected.
        stallWatchdog = startGuiStallWatchdog(
            stallSeconds, os.path.join(dirtools.UserFileDirs.Root, 'logs'))

    if args.setup is not None:
        # After prepareApp: importing imcontrol pulls in the Qt bindings it picks.
        from imswitch.imcontrol.model import configfiletools
        if args.setup == _CHOOSE_SETUP:
            setupFileName = _chooseSetup(configfiletools, logger)
        else:
            try:
                setupFileName = configfiletools.resolveSetupArgument(args.setup)
            except ValueError as e:
                logger.error(f'--setup: {e}')
                parser.error(f'--setup: {e}')
        configfiletools.useSetupForThisRun(setupFileName)

    if 'imscripting' in enabledModuleIds:
        # Ensure that imscripting is added last: its script scope snapshots
        # the controllers loaded before it, so a module after it has no `api`
        enabledModuleIds.append(enabledModuleIds.pop(enabledModuleIds.index('imscripting')))

    modulePkgs = [importlib.import_module(pythontools.joinModulePath('imswitch', moduleId))
                  for moduleId in enabledModuleIds]

    moduleCommChannel = ModuleCommunicationChannel()

    multiModuleWindow = MultiModuleWindow(identity.windowTitle)
    multiModuleWindowController = MultiModuleWindowController.create(
        multiModuleWindow, moduleCommChannel
    )
    multiModuleWindow.show(showLoadingScreen=True)
    app.processEvents()  # Draw window before continuing

    # Register modules
    for modulePkg in modulePkgs:
        moduleCommChannel.register(modulePkg)

    # Load modules
    moduleMainControllers = dict()

    for i, modulePkg in enumerate(modulePkgs):
        moduleId = modulePkg.__name__
        moduleId = moduleId[moduleId.rindex('.') + 1:]  # E.g. "imswitch.imcontrol" -> "imcontrol"

        # The displayed module name will be the module's __title__, or alternatively its ID if
        # __title__ is not set
        moduleName = modulePkg.__title__ if hasattr(modulePkg, '__title__') else moduleId

        try:
            view, controller = modulePkg.getMainViewAndController(
                moduleCommChannel=moduleCommChannel,
                multiModuleWindowController=multiModuleWindowController,
                moduleMainControllers=moduleMainControllers
            )
        except Exception as e:
            logger.error(f'Failed to initialize module {moduleId}')
            logger.error(traceback.format_exc())
            moduleCommChannel.unregister(modulePkg)
            if moduleId == 'imcontrol':
                # ImControl can fail because the selected hardware setup is not
                # usable on this machine. Keep setup selection/config editing
                # reachable even though its normal controller never finished.
                try:
                    from imswitch.imcontrol.view.ImControlLoadErrorView import (
                        ImControlLoadErrorView,
                    )
                    errorView = ImControlLoadErrorView(e)
                except Exception:
                    logger.error('Failed to initialize ImControl recovery view')
                    logger.error(traceback.format_exc())
                    errorView = ModuleLoadErrorView(e)
            else:
                errorView = ModuleLoadErrorView(e)
            multiModuleWindow.addModule(moduleId, moduleName, errorView)
        else:
            # Add module to window
            multiModuleWindow.addModule(moduleId, moduleName, view)
            moduleMainControllers[moduleId] = controller

            # Update loading progress
            multiModuleWindow.updateLoadingProgress(i / len(modulePkgs))
            app.processEvents()  # Draw window before continuing

    launchApp(app, multiModuleWindow, moduleMainControllers.values())


def _guardSecondInstance(logger):
    """ One ImSwitch per user folder: two would share the log file, options
    and saved state, and compete for the hardware. A second one is told so
    and quits unless the person chooses to go on (or, unattended, the
    environment says so). Failing to take the lock never stops a start. """
    result = userfolder.lockUserFolder()
    if result.status == 'unavailable':
        logger.warning(f'Could not check for another ImSwitch on the user folder: {result.error}')
        return
    if result.status != 'held':
        return
    folder = dirtools.UserFileDirs.Root
    message = userfolder.secondInstanceMessage(result.pid, folder)
    if userfolder.allowSecondInstanceFromEnvironment():
        logger.warning(f'Another ImSwitch holds the user folder {folder} (pid {result.pid}); '
                       f'starting anyway ({userfolder.ALLOW_SECOND_INSTANCE_ENV} is set).')
        return
    logger.error(message.replace('\n\n', ' '))
    from qtpy import QtWidgets
    from imswitch.imcommon.view.guitools.dialogtools import TimedMessageBox
    box = TimedMessageBox(
        QtWidgets.QMessageBox.Warning, 'ImSwitch2 is already running', message,
        QtWidgets.QMessageBox.Close | QtWidgets.QMessageBox.Ignore,
        defaultButton=QtWidgets.QMessageBox.Close,
        unattendedButton=QtWidgets.QMessageBox.Close, unattendedAfterS=60)
    box.button(QtWidgets.QMessageBox.Ignore).setText('Start anyway')
    box.exec_()
    if box.clickedStandardButton() == QtWidgets.QMessageBox.Ignore:
        logger.warning('Starting although another ImSwitch holds the user folder.')
        return
    sys.exit(1)


def _chooseSetup(configfiletools, logger):
    """ The setup picked in the setup dialog for ``--setup choose``, with the
    setup ImSwitch normally starts with preselected. The command line then
    names it, so a restart comes back with it rather than asking again. """
    from imswitch.imcontrol.view.PickSetupDialog import askForSetup

    setupFileName = askForSetup(
        configfiletools.getSetupList(),
        configfiletools.loadOptions()[0].setupFileName,
        information='Select the hardware setup for this run (the setup ImSwitch '
                    'normally starts with stays as it is):',
    )
    if not setupFileName:
        logger.critical('User did not pick a setup to use')
        sys.exit()
    sys.argv[1:] = configfiletools.restartArgumentsForSetupChoice() + [
        configfiletools.SETUP_ARGUMENT, setupFileName]
    return setupFileName


def mainImProcess():
    """ ``imswitch-improcess``: ImProcess alone, as ``imswitch --modules
    improcess`` -- no hardware control, no hardware setup. A ``--modules``
    given on the command line wins. The other options of ``imswitch`` apply. """
    if not any(argument == modulesconfigtools.MODULES_ARGUMENT
               or argument.startswith(modulesconfigtools.MODULES_ARGUMENT + '=')
               for argument in sys.argv[1:]):
        # On the command line rather than only in this process, so that a
        # restart comes back as ImProcess too.
        sys.argv[1:1] = [modulesconfigtools.MODULES_ARGUMENT,
                         ','.join(launchmodes.IMPROCESS_MODULES)]
    main()


def mainConfigStudio():
    """ ``imswitch-config-studio [FOLDER]``: the Config Studio alone, opened on
    FOLDER, or on the setup folder in use when none is given. """
    from imswitch.imcontrol.view.configeditor.editor import main as configStudioMain
    configStudioMain()


if __name__ == '__main__':
    main()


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
