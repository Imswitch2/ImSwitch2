"""The applications ImSwitch2 starts as, and how each one presents itself.

One installation offers three applications:

* **ImSwitch2** -- the modules modules.json names (normally all of them);
* **ImSwitch2 ImProcess** -- ImProcess alone, without hardware control
  (``imswitch --modules improcess``, the ``imswitch-improcess`` console
  script, ``ImSwitch2-ImProcess.exe`` in the Windows bundle);
* **ImSwitch2 Config Studio** -- the setup editor alone
  (``imswitch-config-studio``, ``ImSwitch2-ConfigStudio.exe``).

Each has its own Windows taskbar identity (AppUserModelID), so Windows groups
and pins them separately, and its own icon. No Qt here: the bundle entry point
and the tests read this before any window exists.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class LaunchIdentity:
    #: Windows groups taskbar buttons and pinned shortcuts by this; the
    #: installer's Start Menu shortcuts carry the same id.
    appUserModelId: str
    #: Icon file name in ``imswitch/_data`` without extension (``.ico``, with
    #: ``.png`` beside it as the fallback Qt reads where it cannot read .ico).
    iconName: str
    windowTitle: str


IMSWITCH = LaunchIdentity('ImSwitch2.ImSwitch2', 'icon', 'ImSwitch²')
#: Its icon: imswitch/_data/improcess_icon.ico and .png, and for the macOS
#: launcher release/macos/ImSwitch2-ImProcess.icns.
IMPROCESS = LaunchIdentity('ImSwitch2.ImProcess', 'improcess_icon', 'ImSwitch² ImProcess')
CONFIG_STUDIO = LaunchIdentity('ImSwitch2.ConfigStudio', 'config_editor_icon',
                               'ImSwitch Config Studio')

#: The modules of the ImProcess application.
IMPROCESS_MODULES = ('improcess',)

#: Launch modes of the bundle, by the name of the executable started.
MODE_IMSWITCH = 'imswitch'
MODE_IMPROCESS = 'improcess'
MODE_CONFIG_STUDIO = 'config-studio'

#: Executable name (without ``.exe``) -> launch mode.  The Windows bundle has
#: one executable per application, all built from the same entry script, which
#: starts the mode its own file name names.
BUNDLE_EXECUTABLES = {
    'ImSwitch2': MODE_IMSWITCH,
    'ImSwitch2-ImProcess': MODE_IMPROCESS,
    'ImSwitch2-ConfigStudio': MODE_CONFIG_STUDIO,
}


def identityForModules(moduleIds):
    """ The identity of a run that loads ``moduleIds``: the ImProcess
    application's when it is ImProcess alone, ImSwitch2's otherwise. """
    if tuple(moduleIds) == IMPROCESS_MODULES:
        return IMPROCESS
    return IMSWITCH


def launchModeForExecutable(path):
    """ The launch mode an executable of the bundle starts in, by its file
    name; the full application for any name it does not know (a renamed copy,
    ``python``). """
    stem = os.path.splitext(os.path.basename(str(path)))[0].lower()
    for name, mode in BUNDLE_EXECUTABLES.items():
        if stem == name.lower():
            return mode
    return MODE_IMSWITCH


# Copyright (C) 2020-2026 ImSwitch developers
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
