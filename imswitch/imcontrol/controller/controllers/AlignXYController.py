import numpy as np

from ..basecontrollers import LiveUpdatedController
from ..display_transform import crop_displayed_roi, display_transform_from_properties


class AlignXYController(LiveUpdatedController):
    """ Linked to AlignXYWidget. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.axis = 0
        self.roiAdded = False

        # Connect CommunicationChannel signals
        self._commChannel.sigUpdateImage.connect(self.update)

        # Connect AlignXYWidget signals
        self._widget.sigShowROIToggled.connect(self.toggleROI)
        self._widget.sigAxisChanged.connect(self.setAxis)

    def update(self, detectorName, im, init, scale, isCurrentDetector):
        """ Update with new detector frame. """
        if isCurrentDetector and self.active:
            cropped = self.getCroppedImage(im, self._widget.getROIGraphicsItem(), detectorName)
            if cropped.size == 0:
                return                  # the ROI is off the image
            # X: the profile along x (the mean over the rows); Y: along y
            self._widget.updateGraph(np.mean(cropped, self.axis))

    def addROI(self):
        """ Adds the ROI to ImageWidget viewbox through the CommunicationChannel. """
        if not self.roiAdded:
            self._commChannel.sigAddItemToVb.emit(self._widget.getROIGraphicsItem())
            self.roiAdded = True

    def toggleROI(self, show):
        """ Show or hide ROI."""
        if show:
            self.addROI()

            ROIsize = (64, 64)
            ROIcenter = self._commChannel.getCenterViewbox()

            ROIpos = (ROIcenter[0] - 0.5 * ROIsize[0],
                      ROIcenter[1] - 0.5 * ROIsize[1])

            self._widget.showROI(ROIpos, ROIsize)
        else:
            self._widget.hideROI()

        self.active = show

    def setAxis(self, axis):
        """ Setter for the axis (X or Y). """
        self.axis = axis

    def getCroppedImage(self, image, roiItem, detectorName=None):
        """ Returns the part of the frame inside the ROI: bounds are (x0, y0,
        x1, y1) on the displayed image, x a column and y a row. """
        return crop_displayed_roi(image, roiItem.bounds, self._displayTransform(detectorName))

    def _displayTransform(self, detectorName):
        info = (getattr(self._setupInfo, 'detectors', None) or {}).get(detectorName)
        return display_transform_from_properties(
            getattr(info, 'managerProperties', None) if info is not None else None)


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
