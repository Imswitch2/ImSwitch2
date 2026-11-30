import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets, QtGui
from datetime import datetime
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcommon.view.guitools.JsonEditorDialog import JsonEditorDialog
from imswitch.imcontrol.view import guitools
from .basewidgets import Widget


#: Lower display level: this percentile of the filled pixels, so a few dark
#: outliers do not stretch the range. The upper level is the brightest filled
#: pixel: a reconstruction pixel is an ROI mean, so a lone hot pixel is rare,
#: while a percentile there would clip every bead's peak -- and the greyclip
#: LUT draws clipped pixels red, which reads as detector saturation.
DISPLAY_LOW_PERCENTILE = 0.5
#: Fraction of the range the upper level sits above the brightest pixel.
DISPLAY_HIGH_PAD = 0.01


def displayLevels(image):
    """``(low, high)`` display levels for a BeadRec image, from its filled pixels.

    A running reconstruction is a zero-initialised buffer
    (``create_reconstruction_buffer``) filled pixel by pixel, so exact zeros
    are the pixels no frame has reached yet. They are left out: levelled with
    them, the range starts at 0 and the data (ROI means sitting on the camera
    offset) is squeezed into the top few grey values. A genuine zero in a
    loaded image is then simply drawn black, which it would be anyway.
    Non-finite pixels are ignored; an image with nothing to level from (all
    zero: a scan that has not filled a pixel yet) gets ``(0, 1)``, and a flat
    one a range of 1 around its value.
    """
    data = np.asarray(image, dtype=float)
    values = data[np.isfinite(data)]
    values = values[values != 0]
    if values.size == 0:
        return 0.0, 1.0
    low = float(np.percentile(values, DISPLAY_LOW_PERCENTILE))
    high = float(values.max())
    if high <= low:
        return low - 0.5, low + 0.5
    # A hair above the brightest pixel, which greyclip would otherwise
    # draw red as clipped.
    return low, high + DISPLAY_HIGH_PAD * (high - low)


class _StatusLabel(QtWidgets.QLabel):
    """A word-wrapped label that does not make the panel height-for-width.

    ``QLabel.setWordWrap(True)`` marks the label height-for-width, and one such
    item makes the whole panel layout height-for-width. The scroll area the
    panel lives in (``Widget.makeScrollable``) then sizes its contents at
    their *preferred* height for the width rather than shrinking them to the
    dock, so the image canvas stayed at its ~450 px size hint and the panel
    scrolled instead of the image getting smaller. This label still wraps, and
    asks for the height its text needs at its current width instead.
    """

    def __init__(self, text=''):
        super().__init__(text)
        self.setWordWrap(True)
        policy = self.sizePolicy()
        policy.setHeightForWidth(False)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self):  # noqa: N802 - Qt naming
        return False

    def _wrappedHeight(self):
        width = self.width() if self.width() > 50 else super().sizeHint().width()
        return self.heightForWidth(width)

    def sizeHint(self):  # noqa: N802 - Qt naming
        hint = super().sizeHint()
        return QtCore.QSize(hint.width(), max(self._wrappedHeight(), 0))

    def minimumSizeHint(self):  # noqa: N802 - Qt naming
        hint = super().minimumSizeHint()
        return QtCore.QSize(hint.width(), max(self._wrappedHeight(), 0))

    def setText(self, text):  # noqa: N802 - Qt naming
        super().setText(text)
        self.updateGeometry()

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.updateGeometry()     # the text wraps differently now


class BeadRecWidget(Widget):
    """ Displays the FFT transform of the image. """

    sigROIToggled = QtCore.Signal(bool)  # (enabled)
    sigRunClicked = QtCore.Signal()
    sigScaleClicked = QtCore.Signal()
    sigAddCurrentRun = QtCore.Signal()
    sigSelectionChanged = QtCore.Signal(object,bool,object) #idx, axial boolean, axialName or not
    sigRemoveRecFromList = QtCore.Signal(int)
    sigClearList = QtCore.Signal()
    sigSaveAll = QtCore.Signal()
    sigQueryMousePixelValue = QtCore.Signal(float,float)
    sigFitRequested = QtCore.Signal(str)  # (model_key)
    sigOrientationChanged = QtCore.Signal()  # rotate/flip controls changed

    #: The least height the image canvas is given, in pixels.
    MINIMUM_CANVAS_HEIGHT = 160

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.analysisPrm = {
            "min_area": 50,
            "max_area": 1000,
            "tol_peaks_pos": 10,
            "thresh_coeff": 0.2,
            "erosion_coeff": 0.2
        }

        #Main panel: Viewbox + buttons
        self.cwidget = pg.GraphicsLayoutWidget()
        # Inside the panel's scroll area, so this floor never pins the window:
        # a dock shorter than the controls plus this scrolls, rather than
        # squeezing the image to a sliver.
        self.cwidget.setMinimumSize(0, self.MINIMUM_CANVAS_HEIGHT)
        self.cwidget.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.vb = self.cwidget.addViewBox(row=1, col=1)
        self.vb.setMouseMode(pg.ViewBox.RectMode)
        self.img = pg.ImageItem(axisOrder='row-major')
        self.img.setTransform(self.img.transform().translate(-0.5, -0.5))
        self.vb.addItem(self.img)
        self.vb.setAspectLocked(True)
        
        self.pixelLabel = QtWidgets.QGraphicsTextItem("")
        self.pixelLabel.setDefaultTextColor(QtGui.QColor("white"))
        self.pixelLabel.setPos(0, 0) 
        self.vb.scene().addItem(self.pixelLabel)
        
        self.hist = pg.HistogramLUTItem(image=self.img)
        self.hist.vb.setLimits(yMin=0, yMax=66000)
        self.hist.gradient.loadPreset('greyclip')
        for tick in self.hist.gradient.ticks:
            tick.hide()
        self.cwidget.addItem(self.hist, row=1, col=2)

        self.roiButton = guitools.BetterPushButton('Show ROI', icon=instrumentIcon('roi'))
        self.roiButton.setCheckable(True)
        self.runButton = QtWidgets.QCheckBox('Run')
        self.scaleButton = QtWidgets.QCheckBox('Scale')
        # Every new image is levelled from its filled pixels (displayLevels)
        # unless this is checked: then the levels set in the histogram stay.
        self.holdLevelsCheck = QtWidgets.QCheckBox('Hold levels')
        self.holdLevelsCheck.setToolTip(
            'Keep the display levels set in the histogram instead of '
            'levelling every new image from its filled pixels'
        )
        self._shownShape = None

        # Orientation controls: correct the reconstruction for the physical scan
        # direction (which corner is the origin / which axis is fast). For a
        # unidirectional raster, rotate (90 deg steps) + flip H/V covers every
        # possible orientation. self._rotation is kept in {0, 90, 180, 270}.
        self._rotation = 0
        self.rotateButton = guitools.BetterPushButton('Rotate 0°', icon=instrumentIcon('rotate'))
        self.flipHButton = QtWidgets.QCheckBox('Flip H')
        self.flipVButton = QtWidgets.QCheckBox('Flip V')
        self.saveRecBtn = guitools.BetterPushButton('Save Rec', icon=instrumentIcon('save'))
        self.loadImgBtn = guitools.BetterPushButton('Load', icon=instrumentIcon('open-folder'))
        self.fitModelCombo = QtWidgets.QComboBox()
        self.fitModelCombo.addItem("Gaussian 2D", "gaussian2d")
        self.fitModelCombo.addItem("Donut r²·Gaussian", "donut_r2_gaussian")
        self.fitModelCombo.addItem("Exponential 2D", "exponential2d")
        self.fitModelCombo.addItem("Sine 1D (angled)", "sine1d")
        self.fitModelCombo.addItem("Sine 2D", "sine2d")
        self.fitModelCombo.addItem("Legacy donut", "legacy_donut")
        self.runFitBtn = guitools.BetterPushButton('Run fit', icon=instrumentIcon('play'))
        self.prmBtn = guitools.BetterPushButton("Analysis Parameters", icon=instrumentIcon('settings'))
        self.statusLabel = _StatusLabel("Idle")
        self.progressBar = QtWidgets.QProgressBar()
        self.progressBar.setRange(0, 1)
        self.progressBar.setValue(0)
        self.progressBar.setTextVisible(True)
        self.ROI = naparitools.VispyROIVisual(rect_color='yellow', handle_color='orange')

        mainPanel = QtWidgets.QWidget()
        mainLayout = QtWidgets.QGridLayout()
        mainLayout.setContentsMargins(3, 3, 3, 3)
        mainPanel.setLayout(mainLayout)
        mainPanel.setMinimumSize(0, 0)
        mainPanel.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

        mainLayout.addWidget(self.cwidget, 0, 0, 1, 6)
        mainLayout.addWidget(self.roiButton, 1, 0, 1, 1)
        mainLayout.addWidget(self.runButton, 1, 1, 1, 1)
        mainLayout.addWidget(self.scaleButton, 1, 2, 1, 1)
        mainLayout.addWidget(self.saveRecBtn, 1, 3, 1, 2)
        mainLayout.addWidget(self.loadImgBtn, 1, 5, 1, 1)

        lineSeparator = QtWidgets.QFrame()
        lineSeparator.setFrameShape(QtWidgets.QFrame.HLine)
        lineSeparator.setFrameShadow(QtWidgets.QFrame.Sunken)
        lineSeparator.setStyleSheet("""
            QFrame {
                background-color: rgba(255, 255, 255, 0.3);  /* Semi-transparent white */
                height: 1px;
                border: none;
            }
        """)
        mainLayout.addWidget(lineSeparator, 3, 0, 1, 6)

        mainLayout.addWidget(self.rotateButton, 2, 0, 1, 2)
        mainLayout.addWidget(self.flipHButton, 2, 2, 1, 1)
        mainLayout.addWidget(self.flipVButton, 2, 3, 1, 1)
        mainLayout.addWidget(self.holdLevelsCheck, 2, 4, 1, 2)
        mainLayout.addWidget(self.fitModelCombo, 5, 0, 1, 2)
        mainLayout.addWidget(self.runFitBtn, 5, 2, 1, 1)
        mainLayout.addWidget(self.prmBtn, 5, 3, 1, 3)
        mainLayout.addWidget(self.statusLabel, 6, 0, 1, 6)
        mainLayout.addWidget(self.progressBar, 7, 0, 1, 6)
        mainLayout.setRowStretch(0, 1)

        ### list panels ###
        listPanel = QtWidgets.QWidget()
        listLayout = QtWidgets.QVBoxLayout()
        listLayout.setContentsMargins(3, 3, 3, 3)
        listPanel.setLayout(listLayout)
        listPanel.setMinimumWidth(140)
        listPanel.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)

        self.imageListWidget = QtWidgets.QListWidget()
        self.imageListWidget.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.imageListWidget.setMinimumSize(0, 0)
        self.imageListWidget.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        listLayout.addWidget(self.imageListWidget)

        self.buttonLayout = QtWidgets.QVBoxLayout()
        self.addImageBtn = guitools.BetterPushButton("Add Current", icon=instrumentIcon('add'))
        self.removeImageBtn = guitools.BetterPushButton("Remove", icon=instrumentIcon('trash'))
        self.clearListBtn = guitools.BetterPushButton("Clear All", icon=instrumentIcon('clear'))
        self.saveAllBtn = guitools.BetterPushButton("Save All", icon=instrumentIcon('save'))

        self.buttonLayout.addWidget(self.addImageBtn)
        self.buttonLayout.addWidget(self.removeImageBtn)
        self.buttonLayout.addWidget(self.clearListBtn)
        self.buttonLayout.addWidget(self.saveAllBtn)
        listLayout.addLayout(self.buttonLayout)

        # final panel: combine Main and List
        finalLayout = QtWidgets.QHBoxLayout()
        self.setLayout(finalLayout)
        finalLayout.addWidget(mainPanel, 1)
        finalLayout.addWidget(listPanel, 0)
        finalLayout.setSpacing(15)
        self.setMinimumSize(0, 0)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

        # Connect signals
        self.roiButton.toggled.connect(self.sigROIToggled)
        self.runButton.clicked.connect(self.sigRunClicked)
        self.scaleButton.clicked.connect(self.sigScaleClicked)
        self.rotateButton.clicked.connect(self._onRotateClicked)
        self.flipHButton.toggled.connect(self.sigOrientationChanged)
        self.flipVButton.toggled.connect(self.sigOrientationChanged)
        self.runFitBtn.clicked.connect(self._on_run_fit_clicked)
        self.prmBtn.clicked.connect(self.open_settings_dialog)

        self.imageListWidget.itemSelectionChanged.connect(self.selectionChanged)
        self.addImageBtn.clicked.connect(self.sigAddCurrentRun)
        self.removeImageBtn.clicked.connect(self.removeRecFromList)
        self.clearListBtn.clicked.connect(self.clearList)
        self.clearListBtn.clicked.connect(self.sigClearList)
        self.saveAllBtn.clicked.connect(self.sigSaveAll)

        self.vb.scene().sigMouseMoved.connect(self.mouseMoved)

    def getROIGraphicsItem(self):
        return self.ROI

    def showROI(self, position, size):
        self.ROI.position = position
        self.ROI.size = size
        self.ROI.show()

    def hideROI(self):
        self.ROI.hide()

    def updateImage(self, image, autoLevels=None):
        """Show ``image``.

        ``autoLevels`` None (what the reconstruction, a loaded image and a
        list selection pass) levels it from its filled pixels unless *Hold
        levels* is checked; True always does (the live ROI crop preview, whose
        camera counts share no scale with a reconstruction); False keeps the
        current levels. Levelling used to happen only for the crop preview, so
        a reconstruction was drawn with whatever levels were left over -- the
        histogram's initial (0, 1), which the greyclip LUT shows as all red, or
        the camera counts of the last crop.

        A new shape fits the view again: after a zoom the view box stops
        following its content, and the next image of another size (an XZ
        follow-up, a crop, a loaded file) was shown through the old window.
        """
        if autoLevels is None:
            autoLevels = not self.holdLevelsCheck.isChecked()
        shape = tuple(np.shape(image))
        if autoLevels:
            self.img.setImage(image, autoLevels=False, levels=displayLevels(image))
        else:
            self.img.setImage(image, autoLevels=False)
        if shape != self._shownShape:
            self._shownShape = shape
            self.vb.enableAutoRange()
            self.vb.autoRange()
        # self.removeCenterCoord()

    def _onRotateClicked(self):
        self._rotation = (self._rotation + 90) % 360
        self.rotateButton.setText(f'Rotate {self._rotation}°')
        self.sigOrientationChanged.emit()

    def getOrientation(self):
        """Return the reconstruction orientation as (rotation, flipH, flipV)."""
        return (self._rotation,
                self.flipHButton.isChecked(),
                self.flipVButton.isChecked())

    def setOrientation(self, rotation, flipH, flipV):
        """Restore the orientation controls without emitting change signals."""
        self._rotation = int(rotation) % 360
        if self._rotation not in (0, 90, 180, 270):
            self._rotation = 0
        self.rotateButton.setText(f'Rotate {self._rotation}°')
        for button, value in ((self.flipHButton, flipH), (self.flipVButton, flipV)):
            blocked = button.blockSignals(True)
            button.setChecked(bool(value))
            button.blockSignals(blocked)

    def setStatusText(self, text):
        self.statusLabel.setText(text)

    def updateProgress(self, current, total):
        total = max(int(total), 1)
        current = min(max(int(current), 0), total)
        self.progressBar.setRange(0, total)
        self.progressBar.setValue(current)
    
    def open_settings_dialog(self):
        updated = JsonEditorDialog.edit_params(self, self.analysisPrm)
        if updated is not None:
            self.analysisPrm = updated
    
    def _on_run_fit_clicked(self):
        model_key = self.fitModelCombo.currentData()
        self.sigFitRequested.emit(model_key)
    
    def displayFitResult(self, title, metrics, image, overlay_center, fit_image=None, residual=None):
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        from matplotlib.figure import Figure
        
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(1000, 600)
        
        fig = Figure(figsize=(12, 4))
        canvas = FigureCanvasQTAgg(fig)
        
        num_panels = 1 + (1 if fit_image is not None else 0) + (1 if residual is not None else 0)
        axes = fig.subplots(1, num_panels)
        if num_panels == 1:
            axes = [axes]
        
        ax_idx = 0
        axes[ax_idx].imshow(image, cmap='gray')
        axes[ax_idx].set_title("Original")
        if overlay_center is not None:
            axes[ax_idx].axvline(x=overlay_center[1], color='red', linewidth=1)
            axes[ax_idx].axhline(y=overlay_center[0], color='red', linewidth=1)
        axes[ax_idx].axis('off')
        ax_idx += 1
        
        if fit_image is not None:
            axes[ax_idx].imshow(fit_image, cmap='gray')
            axes[ax_idx].set_title("Fitted Model")
            axes[ax_idx].axis('off')
            ax_idx += 1
        
        if residual is not None:
            axes[ax_idx].imshow(residual, cmap='RdBu_r')
            axes[ax_idx].set_title("Residual")
            axes[ax_idx].axis('off')
            ax_idx += 1
        
        metrics_text = "\n".join([f"{k}: {v:.3f}" if isinstance(v, float) else f"{k}: {v}" for k, v in metrics.items()])
        fig.text(0.02, 0.98, metrics_text, fontsize=9, verticalalignment='top', family='monospace')
        
        fig.tight_layout()
        
        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(canvas)
        dialog.setLayout(layout)
        
        self._fit_result_dialog = dialog
        dialog.show()
    
    def addToList(self,name=None,axialName=None):
        """ Adds a new item to the list, after any current run items. """
        if name is None:
            name = datetime.now().strftime("%Hh%Mm%Ss")
        if axialName is not None:
            name = f"{name}_{axialName}"
        item = QtWidgets.QListWidgetItem(name)
        item.setFlags(item.flags() | QtCore.Qt.ItemIsEditable)
        item.setData(QtCore.Qt.UserRole, {'isCurrent': False, 'axialName': axialName}) # not a current scan
        insertIdx = self.getInsertIndexAfterCurrent()
        self.imageListWidget.insertItem(insertIdx,item)
        return name
    
    
    def addCurrentRunToList(self,axial:bool=False,axialName:str=None):
        """Adds current run items"""
        self.removeCurrentRunItems(axialName)
        if axial and axialName is not None:
            item = QtWidgets.QListWidgetItem(f"Current - {axialName}")
            item.setData(QtCore.Qt.UserRole, {"isCurrent": True, "axialName": axialName})
            item.setForeground(QtGui.QBrush(QtGui.QColor('gray')))
            self.imageListWidget.insertItem(0, item)
        else:
            item = QtWidgets.QListWidgetItem("Current Run")
            item.setData(QtCore.Qt.UserRole, {"isCurrent": True, "axialName": None})
            item.setForeground(QtGui.QBrush(QtGui.QColor('gray')))
            self.imageListWidget.insertItem(0, item)
        self.selectionChanged()

    def removeCurrentRunItems(self,axialName=None):
        """Removes all items marked as current run, or only the current run 
        marked as arg:`axialName` if not None."""
        for i in reversed(range(self.imageListWidget.count())):
            item = self.imageListWidget.item(i)
            data = item.data(QtCore.Qt.UserRole)
            if isinstance(data, dict) and data.get("isCurrent"):
                if axialName is None or data.get("axialName") == axialName:
                    self.imageListWidget.takeItem(i)

            
    # def isFirstItemCurrentRun(self):
    #     """ Returns a boolean corresponding to if the last item on the list
    #     has been flagged as a current run (QtCore.Qt.UserRole=True or False)"""

    #     if self.imageListWidget.count()>0:
    #         item = self.imageListWidget.item(0)
    #         return item.data(QtCore.Qt.UserRole).get("isCurrent")
    #     else:
    #         return False
    
    def isSelectedCurrent(self):
        """ Returns a boolean corresponding to if the current selected item
        has been flagged as a current run"""
        idx = self.imageListWidget.currentRow()        
        if idx ==-1:
            return
        item = self.imageListWidget.item(idx)
        return item.data(QtCore.Qt.UserRole).get("isCurrent")
        

    
    def getInsertIndexAfterCurrent(self):
        """Returns the index after the last current run item."""
        idx = 0
        for i in range(self.imageListWidget.count()):
            data = self.imageListWidget.item(i).data(QtCore.Qt.UserRole)
            if isinstance(data, dict) and data.get("isCurrent"):
                idx += 1
            else:
                break
        return idx


    def removeRecFromList(self):
        idx = self.imageListWidget.currentRow()
        if idx==-1:
            return
        if self.isSelectedCurrent():
            print("Current run not removable")
            return        
        self.imageListWidget.takeItem(idx)
        self.sigRemoveRecFromList.emit(idx-self.getInsertIndexAfterCurrent())

    
    def clearList(self):
        self.imageListWidget.clear()
    
    # def clearCurrentRunItem(self):
    #     if self.isFirstItemCurrentRun():
    #          self.imageListWidget.takeItem(0)
    
    def selectionChanged(self):
        """ Emits signals to trigger change of image display"""
        idx = self.imageListWidget.currentRow()
        if idx ==-1:
            return
        item = self.imageListWidget.item(idx)
        currentRun =  item.data(QtCore.Qt.UserRole).get("isCurrent")
        axialName =  item.data(QtCore.Qt.UserRole).get("axialName")
        if item.data(QtCore.Qt.UserRole).get("isCurrent"): #current run was selected
            axialName = item.data(QtCore.Qt.UserRole).get("axialName")
            self.sigSelectionChanged.emit(None,True,axialName)
        else:
            idx = idx-self.getInsertIndexAfterCurrent()
            self.sigSelectionChanged.emit(idx,False,None)
    
    def mouseMoved(self, pos):
        mouse_point = self.vb.mapSceneToView(pos)
        x = int(mouse_point.x())
        y = int(mouse_point.y())
        self.sigQueryMousePixelValue.emit(x,y)
    
    def updatePixelValue(self,x,y,val):
        # The reconstruction is a float ROI mean, so show the fractional part
        # ('.0f' rounded it to a whole number and made the readout look integer
        # even though the underlying pixel value is float).
        self.pixelLabel.setPlainText(f"x:{round(x)}, y:{round(y)}, val:{val:.2f}")

    def erasePixelValue(self):
        self.pixelLabel.setPlainText("")
    
    def displayCenterCoord(self,y,x):
        self.removeCenterCoord()
        self.vline = pg.InfiniteLine(pos=x, angle=90, pen=pg.mkPen('r'))
        self.hline = pg.InfiniteLine(pos=y, angle=0, pen=pg.mkPen('r'))
        self.vb.addItem(self.vline)
        self.vb.addItem(self.hline)

    def removeCenterCoord(self):
        if hasattr(self, 'vline') and self.vline in self.vb.addedItems:
            self.vb.removeItem(self.vline)
            del self.vline 
        if hasattr(self, 'hline') and self.hline in self.vb.addedItems:
            self.vb.removeItem(self.hline)
            del self.hline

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
