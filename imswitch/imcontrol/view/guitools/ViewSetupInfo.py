from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

from imswitch.imcontrol.model import SetupInfo


@dataclass(frozen=True)
class ROIInfo:
    x: int
    """ Starting X position of ROI, in pixels. """

    y: int
    """ Starting Y position of ROI, in pixels. """

    w: int
    """ Width of ROI, in pixels. """

    h: int
    """ Height of ROI, in pixels. """


@dataclass(frozen=True)
class LaserPresetInfo:
    value: float
    """ Laser value. """

    calibration: Optional[Dict[str, Any]] = None
    """ ``{id, contentHash, driveValue}`` of the power calibration the value
    was saved under; None on raw units. """

    calibrationRecorded: bool = False
    """ Whether ``calibration`` was recorded at all (False for presets saved
    before calibration provenance existed). """

    valueUnits: Optional[str] = None
    """Units at capture, absent for historical presets."""


@dataclass
class WidgetLayoutInfo:
    """Optional dock layout override stored in the hardware config JSON.

    Each inner list is a *tab group* (widgets share one dock row and appear as
    tabs).  Successive inner lists are stacked vertically.  When this field is
    absent from the JSON the application falls back to its built-in default
    layout, so all legacy configs continue to work without change.

    Example::

        "widgetLayout": {
            "right": [
                ["Positioner", "Laser"],
                ["Scan"],
                ["Tiling", "BeadRec"]
            ],
            "left": [
                ["Settings"],
                ["View"],
                ["Recording"]
            ]
        }
    """

    right: List[List[str]] = field(default_factory=list)
    """ Tab-grouped widget keys for the right panel. """

    left: List[List[str]] = field(default_factory=list)
    """ Tab-grouped widget keys for the left panel. """


@dataclass
class ViewSetupInfo(SetupInfo):
    """ This is the object represented by the hardware configuration JSON file.
    All fields are optional, unless explicitly otherwise specified. """

    # Quotes around type hints seem to be required for proper linking in the hardware control docs

    rois: Dict[str, 'ROIInfo'] = field(default_factory=dict)
    """ Additional ROIs available to select in detector settings. """

    deviceCategorySettings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    """Optional settings that apply to a whole device category rather than to
    one device. For lasers, ``deviceCategorySettings["lasers"]["powerMode"]``
    controls whether acquisition power is coupled to Live power or kept in an
    independent Scan context.
    """

    laserPresets: Dict[str, Any] = field(default_factory=dict)
    """Laser presets in one global namespace. Historical entries remain
    unchanged as ``{laser: {"value": ...}}`` and are context-unspecified.
    New contextual entries may use
    ``{"context": "live"|"scan", "powers": {...}}``.
    """

    widgetLayout: Optional['WidgetLayoutInfo'] = field(default_factory=lambda: None)
    """ Optional dock layout override.  When ``null`` or absent, the built-in
    default layout is used (matches current hard-coded behaviour).  See
    :class:`WidgetLayoutInfo` for the schema. """

    availableWidgets: Union[List[str], bool] = field(default_factory=list)
    """ Which widgets to load. The following values are possible to include
    (case sensitive):

    - ``Settings`` (detector settings widget)
    - ``View`` (image controls widget)
    - ``Recording`` (recording widget)
    - ``Image`` (image display widget)
    - ``FocusLock`` (focus lock widget; requires ``focusLock`` field to be
      defined)
    - ``Autofocus`` (autofocus widget; requires ``focusLock`` field to be
      defined)      
    - ``SLM`` (SLM widget; requires ``slm`` field to be defined)
    - ``SmartPipeline`` (arms and runs a smart-microscopy pipeline file
      against the live detector and the positioners; processing steps
      need the ImProcess module)
    - ``Laser`` (laser control widget)
    - ``Positioner`` (positioners widget)
    - ``Scan`` (scan widget; requires ``scan`` field to be defined)
    - ``BeadRec`` (bead reconstruction widget)
    - ``LiveRecon`` (live reconstruction widget: runs an ImProcess
      reconstructor on the acquisition stream; the reconstructors offered
      come from the ``processing`` block)
    - ``AlignAverage`` (axial alignment tool widget)
    - ``AlignXY`` (rotation alignment tool widget)
    - ``AlignmentLine`` (line alignment tool widget)
    - ``ULenses`` (uLenses tool widget; requires ``Image`` widget)
    - ``TransformCalibration`` (transform calibration between two images or
      recordings: beads -- including the camera -> scan calibration from two
      bead recordings --, foci grids or clicked point pairs; ``Image`` adds
      live snap/apply. Also addable while running: View > Add panel…)
    - ``FFT`` (FFT tool widget)
    - ``Lifetime`` (the Lifetime widget: FLIM, tau-STED and the Time
      Tagger's signals; requires a time-resolved detector such as the
      Swabian TimeTagger detector)
      (``FLIMHist``, the panel's old key, is renamed to ``Lifetime`` when
      the setup loads, with a log line)
    - ``Console`` (Python console widget; its namespace starts empty, without the
      scripting ``api``)
    - ``EtSTED`` (etSTED widget)
    - ``Rotator`` (Rotator widget; requires "Rotator" field to be defined)
    - ``RotationScan`` (Rotation scan widget; requires "Rotator" field to be defined;
      experimental: a new calibration cannot be recorded)
    - ``FlipMirror`` (motorized flip mirror widget; requires ``flipMirrors`` field to be defined)
    - ``MotCorr`` (Leica motorized correction collar widget; requires rs232 stand device to be defined;
      experimental: the panel fails to build and is left out)
    - ``BFTimelapse`` (BFTimelapse widget; experimental: it takes no images)
    - ``Tiling`` (spiral tiling scan widget; requires ``tiling`` field to be defined)
    - ``Timelapse`` (timelapse of camera frames, scans or tilings, with lasers on
      only for each timepoint; optional ``timelapse`` field for its defaults)
    - ``SetupModes`` (general setup modes widget)
    - ``ScriptRunner`` (runs one script with a field for each of its
      ``scriptInput`` values; requires the Scripting module)

    You can also set this to ``true`` to enable all widgets, or ``false`` to
    disable all widgets.

    This field is required.
    """

    def setROI(self, name, x, y, width, height):
        """ :meta private: """
        self.rois[name] = ROIInfo(x=x, y=y, w=width, h=height)

    def removeROI(self, name):
        """ :meta private: """
        try:
            del self.rois[name]
        except KeyError:
            pass

    def setLaserPreset(self, name, laserPresetInfo):
        """ :meta private: """
        self.laserPresets[name] = laserPresetInfo

    def removeLaserPreset(self, name):
        """ :meta private: """
        try:
            del self.laserPresets[name]
        except KeyError:
            pass

    def hasWidget(self, widget):
        """ :meta private: """
        return self.availableWidgets is True or (
            isinstance(self.availableWidgets, list) and widget in self.availableWidgets
        )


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
