import pytest
from qtpy import QtCore

from . import getApp, prepareUI, setupInfoBasic
from .. import optionsBasic

mainView = None


@pytest.fixture(scope='module')
def qapp():
    global mainView
    app = getApp()
    mainView = prepareUI(optionsBasic, setupInfoBasic)
    yield app


def test_liveview_no_error(qtbot):
    qtbot.mouseClick(mainView.widgets['View'].liveviewButton, QtCore.Qt.LeftButton)
    assert mainView.widgets['View'].liveviewButton.isChecked()

    # Live view must put the camera's frames into a layer of the viewer.
    image = mainView.widgets['Image']
    qtbot.waitUntil(lambda: any(image.hasLiveLayer(name) for name in image.imgLayers),
                    timeout=20000)
    layer = next(l for name, l in image.imgLayers.items() if image.hasLiveLayer(name))
    assert layer.data.size > 0

    qtbot.mouseClick(mainView.widgets['View'].liveviewButton, QtCore.Qt.LeftButton)
    assert not mainView.widgets['View'].liveviewButton.isChecked()


def test_close_no_error(qtbot):
    mainView.close()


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
