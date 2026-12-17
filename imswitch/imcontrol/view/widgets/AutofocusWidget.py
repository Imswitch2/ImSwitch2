import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.view import guitools as guitools
from .basewidgets import Widget


#: The panel's search: 10 µm around the current Z in 0.5 µm steps (21 frames).
DEFAULT_RANGE_UM = 10.0
DEFAULT_STEP_UM = 0.5


class _CompactGraph(pg.GraphicsLayoutWidget):
    """The sharpness plot at a modest preferred height: pyqtgraph's own size
    hint asks for more than the controls and the neighbouring docks can spare."""

    def sizeHint(self):
        return QtCore.QSize(260, 130)

    def minimumSizeHint(self):
        return QtCore.QSize(120, 80)


class AutofocusWidget(Widget):
    """ One software autofocus search: the button, its range and step, the
    sharpness curve of the last search and what came of it. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.focusButton = guitools.BetterPushButton('Autofocus', icon=instrumentIcon('focus'))
        self.focusButton.setCheckable(True)

        # Both are in the unit of the Z positioner, µm on every stage ImSwitch
        # drives (the labels used to say nm, with defaults that swept 100 µm).
        self.zStepRangeEdit = QtWidgets.QLineEdit(f'{DEFAULT_RANGE_UM:g}')
        self.zStepRangeLabel = QtWidgets.QLabel('Range (µm)')
        self.zStepRangeEdit.setToolTip(
            'The search covers this much Z, half below and half above where Z is now.')
        self.zStepSizeEdit = QtWidgets.QLineEdit(f'{DEFAULT_STEP_UM:g}')
        self.zStepSizeLabel = QtWidgets.QLabel('Step (µm)')
        self.zStepSizeEdit.setToolTip('Z distance between the frames of the search.')
        for edit in (self.zStepRangeEdit, self.zStepSizeEdit):
            edit.setMaximumWidth(70)

        self.statusLabel = QtWidgets.QLabel('No search yet')
        self.statusLabel.setWordWrap(True)

        # Sharpness against Z of the last search, and where it ended.
        self.AutofocusGraph = _CompactGraph()
        self.AutofocusGraph.setAntialiasing(True)
        self.focusPlot = self.AutofocusGraph.addPlot(row=1, col=0)
        self.focusPlot.setLabels(bottom=('Z', 'µm'), left=('Sharpness', 'A.U.'))
        self.focusPlot.showGrid(x=True, y=True)
        self.focusPlotCurve = self.focusPlot.plot(pen='y', symbol='o', symbolSize=4)
        self.focusMarker = pg.InfiniteLine(angle=90, movable=False, pen='g')
        self.focusMarker.hide()
        self.focusPlot.addItem(self.focusMarker)

        grid = QtWidgets.QGridLayout()
        self.setLayout(grid)
        # The controls first: in a short dock they are what must stay in view.
        grid.addWidget(self.focusButton, 0, 0)
        grid.addWidget(self.zStepRangeLabel, 0, 1)
        grid.addWidget(self.zStepRangeEdit, 0, 2)
        grid.addWidget(self.zStepSizeLabel, 0, 3)
        grid.addWidget(self.zStepSizeEdit, 0, 4)
        grid.addWidget(self.statusLabel, 1, 0, 1, 6)
        grid.addWidget(self.AutofocusGraph, 2, 0, 1, 6)
        grid.setColumnStretch(5, 1)
        grid.setRowStretch(2, 1)

    def setStatus(self, text):
        """ What the last search did, under the button. """
        self.statusLabel.setText(text)

    def showSearch(self, zPositions, sharpness, focusZ=None):
        """ The curve of a search and, when it found one, the Z it ended on. """
        self.focusPlotCurve.setData(list(zPositions), list(sharpness))
        if focusZ is None:
            self.focusMarker.hide()
        else:
            self.focusMarker.setValue(float(focusZ))
            self.focusMarker.show()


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
