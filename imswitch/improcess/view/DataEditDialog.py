import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from .guitools import BetterPushButton

#: Size a data view asks for, and the smallest it may shrink to, in pixels.
#: pyqtgraph's own hint is 640 x 480 per view, which made the dialog 1464 px
#: wide before anything was loaded.
_VIEW_HINT = QtCore.QSize(420, 320)
_VIEW_MIN = QtCore.QSize(160, 120)

#: The dark-frame view is a side panel: it asks for less than the main view.
_SIDE_VIEW_HINT = QtCore.QSize(240, 320)

#: Width of the frame-number box, in digits it can show.
_FRAME_BOX_DIGITS = 6

#: Share of the extra width the main view gets against the dark-frame view.
_MAIN_VIEW_STRETCH = 2
_SIDE_VIEW_STRETCH = 1

#: Size the dialog opens at, in pixels; the content then resizes freely.
_DEFAULT_SIZE = QtCore.QSize(760, 440)


class _DataView(pg.GraphicsLayoutWidget):
    """An image view whose size hint is ours rather than pyqtgraph's."""

    def __init__(self, hint=_VIEW_HINT, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._hint = QtCore.QSize(hint)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def sizeHint(self):
        return QtCore.QSize(self._hint)

    def minimumSizeHint(self):
        return QtCore.QSize(_VIEW_MIN)


class _ElidedLabel(QtWidgets.QLabel):
    """A one-line label that shortens long text instead of widening its row."""

    def __init__(self, text="", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._full = ""
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text):
        self._full = str(text)
        self.setToolTip(self._full)
        self._elide()

    def sizeHint(self):
        return QtCore.QSize(0, self.fontMetrics().height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def fullText(self):
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        shown = self.fontMetrics().elidedText(
            self._full, QtCore.Qt.ElideMiddle, max(self.width(), 0)
        )
        super().setText(shown)


class DataEditDialog(QtWidgets.QDialog):
    """For future data editing window, for example to remove rearrange frames
    or devide into seperate datasets"""

    sigImageSliceChanged = QtCore.Signal(int)
    sigShowMeanClicked = QtCore.Signal()
    sigSetDarkFrameClicked = QtCore.Signal()

    def __init__(self, parent, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)

        self.setWindowTitle('Data Edit/Complement')

        # Data view Widget
        imageWidget = _DataView(_VIEW_HINT)
        self.imgVb = imageWidget.addViewBox(row=0, col=0)
        self.imgVb.setMouseMode(pg.ViewBox.PanMode)
        self.img = pg.ImageItem(axisOrder='row-major')
        self.img.setTransform(self.img.transform().translate(-0.5, -0.5))
        self.imgVb.addItem(self.img)
        self.imgVb.setAspectLocked(True)
        self.imgHist = pg.HistogramLUTItem(image=self.img)
        imageWidget.addItem(self.imgHist, row=0, col=1)

        self.showMeanBtn = BetterPushButton('Show mean image', icon=instrumentIcon('image'))
        self.showMeanBtn.pressed.connect(self.sigShowMeanClicked)

        frameLabel = QtWidgets.QLabel('Frame # ')
        self.frameNum = QtWidgets.QLineEdit('0')
        self.frameNum.textChanged.connect(self.frameNumberChanged)
        self.frameNum.setFixedWidth(
            self.frameNum.fontMetrics().averageCharWidth() * _FRAME_BOX_DIGITS
        )

        self.dataName = _ElidedLabel('File:')
        self.datasetName = _ElidedLabel('Dataset:')
        numFramesLabel = QtWidgets.QLabel('No. frames:')
        self.numFrames = QtWidgets.QLabel('')

        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal, self)
        self.slider.setMinimum(0)
        self.slider.setMaximum(0)
        self.slider.setTickInterval(5)
        self.slider.setSingleStep(1)
        self.slider.valueChanged[int].connect(self.sliderMoved)

        self.actionBtns = DataEditActions()
        self.actionBtns.sigSetDarkFrame.connect(self.sigSetDarkFrameClicked)

        # Dark frame view widget
        dfWidget = _DataView(_SIDE_VIEW_HINT)
        self.dfVb = dfWidget.addViewBox(row=0, col=0)
        self.dfVb.setMouseMode(pg.ViewBox.PanMode)
        self.df = pg.ImageItem(axisOrder='row-major')
        self.df.setTransform(self.df.transform().translate(-0.5, -0.5))
        self.dfVb.addItem(self.df)
        self.dfVb.setAspectLocked(True)
        self.dfHist = pg.HistogramLUTItem(image=self.df)
        dfWidget.addItem(self.dfHist, row=0, col=1)

        # Top to bottom: what is open, how to move through it, then the data
        # view with the dark-frame view and its action beside it.
        layout = QtWidgets.QGridLayout()
        self.setLayout(layout)

        layout.addWidget(self.dataName, 0, 0, 1, 2)
        layout.addWidget(self.datasetName, 0, 2, 1, 3)
        layout.addWidget(self.showMeanBtn, 1, 0)
        layout.addWidget(self.slider, 1, 1)
        layout.addWidget(frameLabel, 1, 2)
        layout.addWidget(self.frameNum, 1, 3)
        layout.addWidget(numFramesLabel, 1, 4)
        layout.addWidget(self.numFrames, 1, 5)
        layout.addWidget(imageWidget, 2, 0, 1, 6)
        layout.setColumnStretch(1, _MAIN_VIEW_STRETCH)
        layout.setRowStretch(2, 1)

        side = QtWidgets.QVBoxLayout()
        side.addWidget(self.actionBtns)
        side.addWidget(dfWidget, 1)
        layout.addLayout(side, 0, 6, -1, 1)
        layout.setColumnStretch(6, _SIDE_VIEW_STRETCH)
        layout.setColumnMinimumWidth(6, _VIEW_MIN.width())

        self.resize(_DEFAULT_SIZE)

    def sliderMoved(self):
        frameNumber = self.slider.value()
        self.frameNum.setText(str(frameNumber))
        self.sigImageSliceChanged.emit(frameNumber)

    def frameNumberChanged(self):
        try:
            frameNumber = int(self.frameNum.text())
        except TypeError:
            return

        self.slider.setValue(frameNumber)
        self.sigImageSliceChanged.emit(frameNumber)

    def setImage(self, image, autoLevels):
        self.img.setImage(image, autoLevels=autoLevels)

    def updateDataProperties(self, dataName, datasetName, numFrames):
        self.dataName.setText(f'File: {dataName}')
        self.datasetName.setText(f'Dataset: {datasetName}')
        self.numFrames.setText(str(numFrames))
        # Silently, as in DataFrameWidget.setNumFrames: a clamp is not a
        # request for a plane.
        with QtCore.QSignalBlocker(self.slider), QtCore.QSignalBlocker(self.frameNum):
            self.slider.setMaximum(numFrames - 1 if numFrames else 0)
            self.frameNum.setText(str(self.slider.value()))


class DataEditActions(QtWidgets.QFrame):
    sigSetDarkFrame = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        setDarkFrameBtn = BetterPushButton('Set Dark/Offset frame', icon=instrumentIcon('contrast-range'))
        setDarkFrameBtn.clicked.connect(self.sigSetDarkFrame)

        layout = QtWidgets.QGridLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

        layout.addWidget(setDarkFrameBtn, 0, 0)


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
