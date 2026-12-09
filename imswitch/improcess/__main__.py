from imswitch import improcess
from imswitch.imcommon import prepareApp, launchApp
from imswitch.imcommon.controller import ModuleCommunicationChannel


def main():
    """ ``python -m imswitch.improcess``: the module alone in a bare window.
    ``--scale FACTOR`` scales the interface as it does for ``imswitch``. """
    import argparse
    parser = argparse.ArgumentParser(prog='python -m imswitch.improcess', allow_abbrev=False)
    parser.add_argument('--scale', type=float, default=None, metavar='FACTOR',
                        help='Scale the entire UI by this factor (e.g. 0.8 for 80%%). '
                             'Overrides the IMSWITCH_UI_SCALE environment variable.')
    args, _unused = parser.parse_known_args()
    app = prepareApp(scale=args.scale)
    moduleCommChannel = ModuleCommunicationChannel()
    moduleCommChannel.register(improcess)
    mainView, mainController = improcess.getMainViewAndController(moduleCommChannel)
    launchApp(app, mainView, [mainController])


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
