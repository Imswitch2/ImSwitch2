__imswitch_module__ = True
__title__ = 'Hardware Control'


def getMainViewAndController(moduleCommChannel, *_args,
                             overrideSetupInfo=None, overrideOptions=None, **_kwargs):
    from imswitch.imcommon.model import initLogger, memory_limits
    from .controller.ImConMainController import ImConMainController
    from .model import configfiletools
    from .view import ViewSetupInfo, ImConMainView

    logger = initLogger('imcontrol init')

    def pickSetup(options, information=None, selected=None):
        import dataclasses
        import sys
        from imswitch.imcontrol.view.PickSetupDialog import askForSetup

        # Let user pick the setup to use. A setup folder that holds no setup
        # (a share that is not mounted, a mistyped path) must not leave the
        # operator with an empty list and no way out: offer the default
        # folder's setups instead.
        folder = configfiletools.getSetupFilesDir(options)
        setups = configfiletools.getSetupList(folder)
        if not setups and getattr(options, 'setupFolder', ''):
            logger.warning(f'No setup files in the setup folder {folder}; '
                           f'offering the default setup folder instead')
            options = dataclasses.replace(options, setupFolder='')
            folder = configfiletools.getSetupFilesDir(options)
            setups = configfiletools.getSetupList(folder)
        setupFileName = askForSetup(setups, selected or options.setupFileName,
                                    information=information, folder=folder)
        if not setupFileName:
            logger.critical('User did not pick a setup to use')
            sys.exit()
        return dataclasses.replace(options, setupFileName=setupFileName)

    if overrideOptions is None:
        options, optionsDidNotExist = configfiletools.loadOptions()
        # A setup given with --setup is for this run only: no first-run pick,
        # and an options file that did not exist still does not.
        if configfiletools.setupForThisRun() is None:
            if optionsDidNotExist:
                options = pickSetup(options)  # Setup to use not set, let user pick

            configfiletools.saveOptions(options)
    else:
        options = overrideOptions

    if overrideSetupInfo is None:
        try:
            setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
        except FileNotFoundError:
            # Have user pick setup anyway. A file of the same name elsewhere
            # in the setup folder (a backup, an archived copy) is only
            # suggested: the options name it once the user confirms it.
            candidate = configfiletools.movedSetupCandidate(options)
            information = None
            if candidate is not None:
                information = (
                    f'The setup "{options.setupFileName}" was not found; a file of '
                    f'the same name was found at "{candidate}".\n'
                    f'Select the configuration file for your hardware setup:'
                )
            options = pickSetup(options, information=information, selected=candidate)
            configfiletools.saveOptions(options)
            setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    else:
        setupInfo = overrideSetupInfo

    if configfiletools.setupForThisRun() is not None:
        logger.info(f'Setup used: {options.setupFileName} (--setup, for this run only)')
    else:
        logger.info(f'Setup used: {options.setupFileName}')

    # The queue and working-set limits are per machine and read from these
    # options by every manager that bounds a buffer; adopt them before any
    # manager exists. A value that cannot be honoured is reported by name and
    # the built-in literal stands.
    memory_limits.configure(getattr(options, 'memory', None), logger=logger)

    view = ImConMainView(options, setupInfo)
    try:
        controller = ImConMainController(options, setupInfo, view, moduleCommChannel)
    except Exception as e:
        # TODO: To broad exception
        view.close()
        raise e

    return view, controller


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
