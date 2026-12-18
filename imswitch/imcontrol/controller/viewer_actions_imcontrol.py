"""The right-click actions of ImControl's live view.

``ImControlViewerActions`` registers, in the registry of the Image viewer
(``ImageWidget.viewerActions``), the actions whose panel is in the setup:

* Stage: move the stage so the clicked point is centred (only with a known
  pixel size and stage axes), copy the position.
* Camera: set the camera ROI to a dragged rectangle, back to the full frame.
* Scan: set the simple point scan's region to a dragged rectangle, centre it
  on a clicked point, zoom to a rectangle keeping the pixel count, acquire a
  rectangle (idle panel only), use the clicked detector as the scan reference.
* Measure: line profile along a Shift-dragged line, distance of the line.
* Regions: add a smart-pipeline ROI.
* View: reset the view.

Nothing here moves or changes hardware except by a menu choice. Panels are
looked up when the menu is built (``controllers`` is the live dict of the main
controller), so a panel added while running is picked up and a missing one
only greys its actions out, with the reason.

Frames and units, pinned by ``test_viewer_actions_imcontrol.py``:

* Gesture points are napari world ``(row, col)``; ``GestureContext.toData``
  turns them into ``(row, col)`` pixels of the *displayed* live image.
* The displayed image is the camera frame after the detector's display
  transform (rotation, flips). The stage calibration -- the Tiling panel's
  orientation ``(flip_x, flip_y, swap_axes)`` and the camera pixel size --
  relates the frame the camera *delivers* to the stage, so a click is first
  mapped back to the raw frame.
* The stage offset is in micrometres along the first and second axis of the
  tiling positioner (X, Y), the same convention as ``TilingController``
  (``_imageOffsetToStage``) uses to go to a pixel of the overview.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from qtpy import QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.viewer_actions import (
    LINE, POINT, RECT, GestureContext, ViewerAction, ViewerActionRegistry, worldToData,
)
from imswitch.imcontrol.model.simple_scan import AxisRegion, snap_length_um
from .scan_region_mapping import (
    covering_pixels,
    FROZEN_OVERVIEW_OF_KEY, centred_extents, extents_to_rectangle, rectangle_to_extents, world_to_scanner,
    zoomed_step_um,
)
from .display_transform import (
    DisplayTransform, display_rect_to_raw_rect, display_to_raw_point,
    display_transform_of,
)

#: The largest single move a right-click may command, per axis (µm). A click
#: is inside the image, so this only bites at very low magnification or with a
#: wrong pixel size; then the menu entry refuses and says so.
MAX_MOVE_UM = 2000.0
#: Smallest ROI (pixels, each side) the ROI action will ask a camera for.
MIN_ROI_PX = 8
#: Smallest rectangle or line that counts as drawn, in display pixels.
MIN_REGION_PX = 2.0

#: Setup-file ``managerProperties`` names that bound a positioner's axes.
_LIMIT_KEYS = ('positionLimitsUm', 'limitsUm')


class ActionRefused(Exception):
    """The action cannot be done now; the message is the reason."""


# -----------------------------------------------------------------------------
# Pure geometry and checks (no Qt, no hardware)
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class StageCalibration:
    """What a click needs to become a stage move."""
    positioner: str
    axes: Tuple[str, str]               # stage axis of image-x and image-y: (X, Y)
    pixelSizeUm: Tuple[float, float]    # (y, x) micrometres per raw frame pixel
    orientation: Tuple[bool, bool, bool]  # (flip_x, flip_y, swap_axes) as in Tiling
    rawShape: Tuple[int, int]           # (rows, cols) of the frame the camera delivers
    transform: DisplayTransform


def imageOffsetToStage(dxUm: float, dyUm: float, orientation) -> Tuple[float, float]:
    """Image-space micrometre offset (dx along columns, dy along rows) as a
    stage offset along (axis 0, axis 1). Same convention as
    ``TilingController._imageOffsetToStage``."""
    flipX, flipY, swap = orientation
    stageDx = -dxUm if flipX else dxUm
    stageDy = -dyUm if flipY else dyUm
    if swap:
        stageDx, stageDy = stageDy, stageDx
    return stageDx, stageDy


def clickToStageOffset(displayRowCol: Tuple[float, float], cal: StageCalibration) -> Tuple[float, float]:
    """Stage offset (micrometres along ``cal.axes``) that centres the
    displayed-image pixel ``(row, col)`` in the frame.

    The pixel is mapped to the raw frame, its distance from the raw frame's
    centre in pixels becomes micrometres with the raw pixel size, and the
    tiling orientation turns that into the stage's axes."""
    rawRow, rawCol = display_to_raw_point(displayRowCol[0], displayRowCol[1],
                                          cal.rawShape, cal.transform)
    centreRow = (cal.rawShape[0] - 1) / 2.0
    centreCol = (cal.rawShape[1] - 1) / 2.0
    dyUm = (rawRow - centreRow) * cal.pixelSizeUm[0]
    dxUm = (rawCol - centreCol) * cal.pixelSizeUm[1]
    return imageOffsetToStage(dxUm, dyUm, cal.orientation)


def positionerLimits(manager, axis: str) -> Optional[Tuple[float, float]]:
    """The (low, high) bounds of an axis in µm from the positioner's setup
    properties, or None if the setup declares none. Understands
    ``positionLimitsUm`` / ``limitsUm`` (``{axis: [low, high]}``),
    ``posRangeUm`` and ``travelRangeUm`` (``[0, travel]``). The manager's
    own travel range (``rangeUm``, setup format 2) comes first."""
    try:
        managed = getattr(manager, 'rangeUm', None)
    except Exception:
        managed = None
    if isinstance(managed, (list, tuple)) and len(managed) == 2:
        return float(managed[0]), float(managed[1])
    info = getattr(manager, '_positionerInfo', None)
    props = getattr(info, 'managerProperties', None)
    if not isinstance(props, Mapping):
        return None
    for key in _LIMIT_KEYS:
        limits = props.get(key)
        if isinstance(limits, Mapping) and axis in limits:
            low, high = limits[axis]
            return float(low), float(high)
    rng = props.get('posRangeUm')
    if isinstance(rng, (list, tuple)) and len(rng) == 2:
        return float(rng[0]), float(rng[1])
    travel = props.get('travelRangeUm')
    if isinstance(travel, (int, float)) and travel > 0:
        return 0.0, float(travel)
    return None


def checkStageMove(current: Mapping[str, float], deltas: Mapping[str, float],
                   limits: Mapping[str, Optional[Tuple[float, float]]],
                   maxMoveUm: float = MAX_MOVE_UM) -> Optional[str]:
    """Why the relative move ``deltas`` (axis -> µm) must not be done, or
    None. Refuses (never clamps): a non-finite offset, one longer than
    ``maxMoveUm`` on an axis, or a target outside the axis limits."""
    for axis, delta in deltas.items():
        if not math.isfinite(delta):
            return f'the offset on {axis} is not a number'
        if abs(delta) > maxMoveUm:
            return (f'{axis} would move {delta:+.1f} um, more than the {maxMoveUm:.0f} um '
                    f'a right-click may command')
        bounds = limits.get(axis)
        if bounds is not None:
            target = current[axis] + delta
            if not bounds[0] <= target <= bounds[1]:
                return (f'{axis} target {target:.1f} um is outside its limits '
                        f'[{bounds[0]:.1f}, {bounds[1]:.1f}] um')
    return None


def cameraRoiFromDisplayRect(corners: Sequence[Tuple[float, float]],
                             displayShape: Tuple[int, int], rawShape: Tuple[int, int],
                             transform: DisplayTransform, frameStart: Tuple[int, int],
                             minSize: int = MIN_ROI_PX) -> Tuple[int, int, int, int]:
    """Sensor ROI ``(x0, y0, width, height)`` for a rectangle dragged on the
    displayed image.

    ``corners`` are two opposite corners as displayed ``(row, col)`` data
    pixels, ``displayShape`` the displayed image ``(rows, cols)``, ``rawShape``
    the delivered frame ``(rows, cols)``, ``frameStart`` the current frame's
    ``(x, y)`` on the sensor. The rectangle is clamped to the image; a result
    smaller than ``minSize`` on a side is refused (:class:`ActionRefused`)."""
    rows = sorted(float(c[0]) for c in corners)
    cols = sorted(float(c[1]) for c in corners)
    top, bottom = max(0.0, rows[0]), min(float(displayShape[0]), rows[-1])
    left, right = max(0.0, cols[0]), min(float(displayShape[1]), cols[-1])
    x, y = int(math.floor(left + 0.5)), int(math.floor(top + 0.5))
    width = int(math.floor(right + 0.5)) - x
    height = int(math.floor(bottom + 0.5)) - y
    if width < minSize or height < minSize:
        raise ActionRefused(
            f'the rectangle is {max(width, 0)} x {max(height, 0)} px inside the image; '
            f'a camera ROI needs at least {minSize} x {minSize} px')
    rawX, rawY, rawW, rawH = display_rect_to_raw_rect(x, y, width, height, rawShape, transform)
    return int(frameStart[0]) + rawX, int(frameStart[1]) + rawY, rawW, rawH


def lineMeasurement(points, layer, viewer=None) -> Dict[str, float]:
    """Length of a line given in world coordinates: in pixels of ``layer``
    and in world units (micrometres for a live camera layer)."""
    (r0, c0), (r1, c1) = points[0], points[-1]
    d0 = worldToData(layer, (r0, c0), viewer)
    d1 = worldToData(layer, (r1, c1), viewer)
    pr, pc = d1[0] - d0[0], d1[1] - d0[1]
    return {'pixels': math.hypot(pr, pc), 'world': math.hypot(r1 - r0, c1 - c0)}


# -----------------------------------------------------------------------------
# The actions
# -----------------------------------------------------------------------------


class ImControlViewerActions:
    """Registers ImControl's actions on ``imageWidget.viewerActions``.

    ``controllers``: the main controller's live ``{widgetKey: controller}``.
    ``widgets``: the view's ``{widgetKey: widget}``. ``master`` is the
    MasterController, ``setupInfo`` the setup. Call :meth:`close` to remove
    the actions (and detach the gestures).
    """

    def __init__(self, imageWidget, controllers: Mapping[str, Any], widgets: Mapping[str, Any],
                 master, setupInfo, confirm: Optional[Callable[[str], None]] = None):
        self._image = imageWidget
        self._controllers = controllers
        self._widgets = widgets
        self._master = master
        self._setup = setupInfo
        self._logger = initLogger(self, tryInheritParent=True)
        self._notify = confirm or self._notifyInViewer
        self._registry: ViewerActionRegistry = imageWidget.viewerActions
        self._registerAll()

    # -- registration --------------------------------------------------------
    def _guarded(self, run, label):
        def guarded(context):
            try:
                run(context)
            except ActionRefused as refusal:
                # A refusal is an answer, not a failure: say why, move nothing.
                self._logger.warning(f'{label}: refused: {refusal}')
                self._notify(f'{label}: not done, {refusal}')
        return guarded

    def _add(self, actionId, label, gestures, run, enabled, group, tooltip=''):
        self._registry.register(ViewerAction(
            actionId=actionId, label=label, gestures=tuple(gestures),
            run=self._guarded(run, label), enabled=enabled, group=group, owner=self,
            tooltip=tooltip))

    def _registerAll(self):
        self._add('stage.moveHere', 'Move stage here (centre this point)', (POINT,),
                  self._moveStage, self._canMoveStage, 'Stage',
                  'Moves the XY stage so the clicked point ends up in the centre of the image.')
        self._add('stage.copyPosition', 'Copy position', (POINT,),
                  self._copyPosition, None, 'Stage')
        self._add('camera.roiFromRect', 'Set camera ROI to this rectangle', (RECT,),
                  self._setCameraRoi, self._canSetCameraRoi, 'Camera')
        self._add('camera.roiFull', 'Reset camera ROI to full frame', (POINT, RECT),
                  self._resetCameraRoi, self._canResetCameraRoi, 'Camera')
        self._add('scan.regionFromRect', 'Set scan region to this rectangle', (RECT,),
                  self._setScanRegion, self._canSetScanRegion, 'Scan')
        self._add('scan.centreHere', 'Centre scan region here', (POINT,),
                  self._centreScanRegion, self._canCentreScanRegion, 'Scan',
                  'Moves the acquisition region, keeping its size, so the clicked point is its centre.')
        self._add('scan.zoomToRect', 'Zoom scan region to this rectangle', (RECT,),
                  self._zoomScanRegion, self._canZoomScanRegion, 'Scan',
                  'Sets the region to the rectangle and keeps the number of pixels: '
                  'the pixel size follows the rectangle.')
        self._add('scan.acquireRect', 'Acquire this rectangle', (RECT,),
                  self._acquireRect, self._canAcquireRect, 'Scan',
                  'Sets the region to the rectangle and starts the acquisition now '
                  '(lasers and scanners run). Only while the Scan panel is idle.')
        self._useReference = ViewerAction(
            actionId='scan.useReference', label='Use this detector as the scan reference',
            gestures=(POINT, RECT), run=self._guarded(self._useAsReference, 'Use as scan reference'),
            enabled=self._canUseAsReference, group='Scan', owner=self,
            labelFor=self._referenceLabel,
            tooltip='Draw and map scan regions on this detector\'s image.')
        self._registry.register(self._useReference)
        self._add('measure.lineProfile', 'Line profile along this line', (LINE,),
                  self._lineProfile, self._canLineProfile, 'Measure')
        self._add('measure.distance', 'Measure distance', (LINE,),
                  self._measureDistance, None, 'Measure')
        self._add('regions.smartRoi', 'Add smart-pipeline ROI', (RECT,),
                  self._addSmartRoi, self._canAddSmartRoi, 'Regions')
        self._add('view.reset', 'Reset view', (POINT,), self._resetView, None, 'View')

    def close(self):
        self._registry.unregisterOwner(self)
        self._image.detachGestures()

    # -- lookups ---------------------------------------------------------------
    def _controller(self, key):
        return self._controllers.get(key)

    def _liveDetector(self, context: GestureContext) -> str:
        """The detector of the live layer under the pointer, or a refusal."""
        name = self._image.detectorOfLayer(context.layer)
        if name is None:
            raise ActionRefused('this needs a live camera image under the pointer')
        return name

    def _displayTransform(self, detectorName: str) -> DisplayTransform:
        return display_transform_of(self._setup.detectors.get(detectorName))

    def _rawShape(self, detectorName: str) -> Tuple[int, int]:
        shape = self._master.detectorsManager[detectorName].shape
        return int(shape[1]), int(shape[0])

    def _displayShape(self, context) -> Tuple[int, int]:
        data = context.layer.data
        return int(data.shape[-2]), int(data.shape[-1])

    @staticmethod
    def _checked(predicate) -> Callable[[GestureContext], Any]:
        """Predicate wrapper: an ActionRefused becomes (False, reason)."""
        def run(context):
            try:
                predicate(context)
            except ActionRefused as refusal:
                return False, str(refusal)
            return True
        return run

    # -- stage ----------------------------------------------------------------
    def stageCalibration(self, detectorName: str) -> StageCalibration:
        """The calibration relating ``detectorName``'s frame to the stage, or
        :class:`ActionRefused` saying what is missing."""
        tiling = getattr(self._setup, 'tiling', None)
        if tiling is None:
            raise ActionRefused('stage axes not configured (the setup has no tiling section '
                                'naming the XY positioner)')
        reference = getattr(tiling, 'camera', '') or next(
            (n for n, i in self._setup.detectors.items() if i.forAcquisition), '')
        if detectorName != reference:
            raise ActionRefused(f'the stage orientation is known for {reference!r}, '
                                f'not for {detectorName!r}')
        positioners = self._master.positionersManager
        name = tiling.xyPositioner
        if name not in positioners.getAllDeviceNames():
            raise ActionRefused(f'stage axes not configured (positioner {name!r} not found)')
        axes = list(positioners[name].axes)
        if len(axes) < 2:
            raise ActionRefused(f'stage axes not configured ({name!r} has fewer than two axes)')
        detector = self._master.detectorsManager[detectorName]
        if getattr(detector, 'isScanDriven', False):
            raise ActionRefused(f'{detectorName!r} is a scanned detector, not a camera')
        pixelSize = self._pixelSizeUm(detector)
        widget = self._widgets.get('Tiling')
        getter = getattr(widget, 'getTileOrientation', None)
        orientation = tuple(bool(v) for v in getter()) if callable(getter) else (
            bool(getattr(tiling, 'flipTileAxisX', False)),
            bool(getattr(tiling, 'flipTileAxisY', False)),
            bool(getattr(tiling, 'swapTileAxes', False)))
        return StageCalibration(
            positioner=name, axes=(axes[0], axes[1]), pixelSizeUm=pixelSize,
            orientation=orientation, rawShape=self._rawShape(detectorName),
            transform=self._displayTransform(detectorName))

    @staticmethod
    def _pixelSizeUm(detector) -> Tuple[float, float]:
        from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
            CAMERA_PIXEL_SIZE_SOURCE_PARAM, PIXEL_SIZE_SOURCE_DEFAULT,
        )
        source = detector.parameters.get(CAMERA_PIXEL_SIZE_SOURCE_PARAM)
        if source is not None and source.value == PIXEL_SIZE_SOURCE_DEFAULT:
            raise ActionRefused('pixel size unknown (the camera still has the assumed default; '
                                'set it in the Settings panel or the setup file)')
        sizes = [float(v) for v in detector.pixelSizeUm]
        if not sizes:
            raise ActionRefused('pixel size unknown')
        sizeY, sizeX = (sizes[-2], sizes[-1]) if len(sizes) >= 2 else (sizes[0], sizes[0])
        try:
            binning = max(1, int(getattr(detector, 'binning', 1) or 1))
        except (TypeError, ValueError):
            binning = 1
        sizeY, sizeX = sizeY * binning, sizeX * binning
        if not (math.isfinite(sizeY) and math.isfinite(sizeX) and sizeY > 0 and sizeX > 0):
            raise ActionRefused('pixel size unknown')
        return sizeY, sizeX

    def _stageMovePlan(self, context: GestureContext):
        """(calibration, deltas by axis, refusal or None); ActionRefused if the
        calibration or the live image is missing."""
        detector = self._liveDetector(context)
        cal = self.stageCalibration(detector)
        shown = self._displayShape(context)
        expected = (cal.rawShape[1], cal.rawShape[0]) if cal.transform.rotation in (90, 270) \
            else cal.rawShape
        if shown != expected:
            raise ActionRefused('the image shown is not the detector\'s current frame')
        row, col = context.toData(context.points[0])
        if not (-0.5 <= row <= shown[0] - 0.5 and -0.5 <= col <= shown[1] - 0.5):
            raise ActionRefused('the point is outside the image')
        offset = clickToStageOffset((row, col), cal)
        deltas = {cal.axes[0]: offset[0], cal.axes[1]: offset[1]}
        manager = self._master.positionersManager[cal.positioner]
        reason = self._positionerRefusal(manager, cal.axes) or checkStageMove(
            manager.position, deltas, {a: positionerLimits(manager, a) for a in cal.axes})
        return cal, deltas, reason

    @staticmethod
    def _positionerRefusal(manager, axes) -> Optional[str]:
        from imswitch.imcontrol.model.devices.status import device_usable, not_connected_reason
        if not device_usable(manager):
            return f'{manager.name} is not connected ({not_connected_reason(manager)})'
        for axis in axes:
            if not manager.isAxisReferenced(axis):
                return f'{manager.name} axis {axis} is not referenced yet'
        return None

    def _canMoveStage(self, context):
        try:
            _cal, _deltas, reason = self._stageMovePlan(context)
        except ActionRefused as refusal:
            return False, str(refusal)
        return (False, reason) if reason else True

    def _moveStage(self, context):
        cal, deltas, reason = self._stageMovePlan(context)
        if reason:
            raise ActionRefused(reason)
        first, second = cal.axes
        self._logger.info(
            f'Right-click move: {cal.positioner} {first} {deltas[first]:+.2f} um, '
            f'{second} {deltas[second]:+.2f} um (click at display {context.toData(context.points[0])})')
        self._movePositioner(cal.positioner, first, deltas[first])
        try:
            self._movePositioner(cal.positioner, second, deltas[second])
        except Exception as err:
            # Leave the stage where it was rather than half way to the point.
            try:
                self._movePositioner(cal.positioner, first, -deltas[first])
            except Exception as back:
                self._logger.error(f'Could not move {first} back after {second} was refused: {back}')
                raise ActionRefused(f'{second} was refused ({err}) and {first} could not be moved back '
                                    f'({back}); check the stage position')
            raise ActionRefused(f'{second} was refused ({err}); {first} was moved back')
        self._notify(f'Moved {cal.positioner}: {first} {deltas[first]:+.1f} um, '
                     f'{second} {deltas[second]:+.1f} um')

    def _movePositioner(self, name, axis, dist):
        """The path of the Positioner panel and the API (resource admission
        happens in the manager's guarded ``move``)."""
        controller = self._controller('Positioner')
        if controller is not None:
            controller.move(name, axis, dist)
        else:
            self._master.positionersManager[name].move(dist, axis)

    def _copyPosition(self, context):
        row, col = context.toData(context.points[0])
        text = f'row {row:.1f}, col {col:.1f} px'
        detector = self._image.detectorOfLayer(context.layer)
        if detector is not None:
            try:
                cal = self.stageCalibration(detector)
                manager = self._master.positionersManager[cal.positioner]
                dx, dy = clickToStageOffset((row, col), cal)
                position = manager.position
                text += (f'; stage {cal.axes[0]} {position[cal.axes[0]] + dx:.2f}, '
                         f'{cal.axes[1]} {position[cal.axes[1]] + dy:.2f} um')
            except ActionRefused:
                pass  # no calibration: pixels only
        QtWidgets.QApplication.clipboard().setText(text)
        self._notify(f'Copied: {text}')

    # -- camera ROI -------------------------------------------------------------
    def _settings(self):
        controller = self._controller('Settings')
        if controller is None:
            raise ActionRefused('the Settings panel is not in this setup')
        return controller

    def _roiPlan(self, context):
        detector = self._liveDetector(context)
        self._settings()
        manager = self._master.detectorsManager[detector]
        if not manager.croppable:
            raise ActionRefused(f'{detector} cannot be cropped')
        if getattr(manager, 'isScanDriven', False):
            raise ActionRefused(f'{detector} is a scanned detector, not a camera')
        shape = self._displayShape(context)
        corners = [context.toData(p) for p in context.points[:2]]
        roi = cameraRoiFromDisplayRect(corners, shape, self._rawShape(detector),
                                       self._displayTransform(detector), manager.frameStart)
        return detector, roi

    def _canSetCameraRoi(self, context):
        return self._checked(self._roiPlan)(context)

    def _setCameraRoi(self, context):
        detector, (x0, y0, width, height) = self._roiPlan(context)
        settings = self._settings()
        refusal = settings._frameChangeRefusal(detector)
        if refusal:
            raise ActionRefused(refusal)
        self._logger.info(f'Right-click camera ROI for {detector}: x0={x0} y0={y0} '
                          f'w={width} h={height} (sensor pixels)')
        failures = settings.applyDetectorFrame(detector, (x0, y0), (width, height))
        self._reportRoi(detector, failures)

    def _reportRoi(self, detector, failures):
        if failures:
            from imswitch.imcommon.view import guitools
            text = ('The camera did not accept the requested ROI:\n\n'
                    + '\n'.join(f'- {name}: {error}' for name, error in failures)
                    + '\n\nThe settings now show the ROI the camera is actually using.')
            self._logger.warning(text)
            guitools.showWarning(self._widgets.get('Settings') or self._image, 'ROI not applied', text)
            return
        shape = self._master.detectorsManager[detector].shape
        self._notify(f'Camera ROI of {detector}: {shape[0]} x {shape[1]} px')

    def _fullFramePlan(self, context):
        detector = self._liveDetector(context)
        self._settings()
        manager = self._master.detectorsManager[detector]
        if not manager.croppable:
            raise ActionRefused(f'{detector} cannot be cropped')
        if tuple(manager.shape[:2]) == tuple(manager.fullShape[:2]):
            raise ActionRefused('the camera already delivers the full frame')
        return detector, manager

    def _canResetCameraRoi(self, context):
        return self._checked(self._fullFramePlan)(context)

    def _resetCameraRoi(self, context):
        detector, manager = self._fullFramePlan(context)
        settings = self._settings()
        refusal = settings._frameChangeRefusal(detector)
        if refusal:
            raise ActionRefused(refusal)
        full = manager.fullShape
        self._reportRoi(detector, settings.applyDetectorFrame(detector, (0, 0), (full[0], full[1])))

    # -- scan region --------------------------------------------------------------
    def _scanController(self):
        controller = self._controller('Scan')
        if controller is None or not hasattr(controller, '_onRegionDrawn'):
            raise ActionRefused('this setup has no simple point scan panel')
        # An event-triggered run blocks the whole Scan panel while the scan
        # controller is idle, and a recorded timelapse runs without being
        # busy: no scan action may change the region under either.
        panel = controller.__dict__.get('_panel')
        if panel is not None and not panel.isEnabled():
            raise ActionRefused('the Scan panel is blocked by another run')
        if controller.__dict__.get('_recordedSeriesActive', False):
            raise ActionRefused('a recorded timelapse runs: press Stop first')
        return controller

    def _scanDetector(self, context: GestureContext) -> str:
        """The detector whose scan the image under the pointer shows: its live
        layer, or the frozen overview kept from it (placed in the same world)."""
        name = self._image.detectorOfLayer(context.layer)
        if name is None:
            metadata = getattr(context.layer, 'metadata', None)
            name = metadata.get(FROZEN_OVERVIEW_OF_KEY) if isinstance(metadata, Mapping) else None
        if name is None:
            raise ActionRefused('this needs a live camera image under the pointer')
        return name

    def _scanPlan(self, context):
        """The panel, if the live image under the pointer is the one its
        regions are drawn on (the reference detector) and shows a scan."""
        controller = self._scanController()
        detector = self._scanDetector(context)
        reference = controller._simple()['reference']
        if detector != reference:
            raise ActionRefused(
                f'the scan reference is {reference!r}, not {detector!r}; '
                f'choose "Use {detector} as the scan reference" in this menu first')
        if controller._shownReference() is None:
            raise ActionRefused('the live image has no scan geometry: start the overview first')
        return controller

    def _canSetScanRegion(self, context):
        return self._checked(self._rectPlan)(context)

    @staticmethod
    def _rectVertices(context) -> List[List[float]]:
        # World coordinates, as a rectangle drawn on the panel's own shapes
        # layer arrives (sigRegionDrawn): _onRegionDrawn maps world to
        # scanner µm through the layer's scale. Data pixels here scanned a
        # region shifted and scaled by 1 / pixel size.
        (r0, c0), (r1, c1) = ((float(p[0]), float(p[1])) for p in context.points[:2])
        return [[r0, c0], [r0, c1], [r1, c1], [r1, c0]]

    def _rectPlan(self, context):
        """(panel, vertices) of a dragged rectangle on the reference image."""
        controller = self._scanPlan(context)
        first, second = (context.toData(p) for p in context.points[:2])
        sizePx = max(abs(first[0] - second[0]), abs(first[1] - second[1]))
        if sizePx < MIN_REGION_PX:
            raise ActionRefused('the rectangle is too small to be a region')
        return controller, self._rectVertices(context)

    def _setScanRegion(self, context):
        controller, vertices = self._rectPlan(context)
        controller._onRegionDrawn(vertices)

    @staticmethod
    def _reachRefusal(controller, extents) -> Optional[str]:
        """Why a region with these scanner extents must not be used as it is
        (it would be cut at the scanners' reach), or None."""
        limits = controller._simple()['limits']
        for device, (low, high) in extents.items():
            if device not in limits.axis_names:
                continue
            reach = limits.axis(device).range_um
            if reach is not None and (low < reach[0] - 1e-6 or high > reach[1] + 1e-6):
                return (f'{device} would span {low:.1f} to {high:.1f} um, outside the '
                        f'scanners\' reach {reach[0]:.1f} to {reach[1]:.1f} um')
        return None

    # Centre here
    def _centrePlan(self, context):
        controller = self._scanPlan(context)
        shown = controller._shownReference()
        extents = controller._regionExtents(shown)
        if extents is None:
            raise ActionRefused('the region has axes this image does not show')
        moved = centred_extents(extents, world_to_scanner(context.points[0], shown))
        reason = self._reachRefusal(controller, moved)
        if reason:
            raise ActionRefused(reason)
        return controller, extents_to_rectangle(moved, shown)

    def _canCentreScanRegion(self, context):
        return self._checked(self._centrePlan)(context)

    def _centreScanRegion(self, context):
        controller, vertices = self._centrePlan(context)
        controller._onRegionDrawn(vertices)

    # Zoom
    def _zoomPlan(self, context):
        controller, vertices = self._rectPlan(context)
        shown = controller._shownReference()
        state = controller._simple()
        plan, limits = state['acquisition'], state['limits']
        lateral = [d for d in plan.dims if d in limits.overview_axes]
        if not lateral:
            raise ActionRefused('the acquisition scans no lateral axis: there is no pixel size to keep')
        longest = max(lateral, key=lambda d: plan.regions[d].length_um)
        extents = rectangle_to_extents(vertices, shown)
        lengths = {}
        for device in lateral:
            if device in extents:
                low, high = extents[device]
                reach = limits.axis(device).range_um
                if reach is not None:
                    low, high = (min(max(v, reach[0]), reach[1]) for v in (low, high))
                lengths[device] = high - low
        if not lengths or max(lengths.values()) <= 0:
            raise ActionRefused('the rectangle does not cover a lateral axis of the acquisition')
        pixels = plan.regions[longest].pixels
        # No finer than the panel's finest useful pixel (Nyquist): a tiny
        # rectangle would otherwise ask for a pixel the optics cannot resolve.
        finest = controller._pixelRange(plan.channels)[1]
        wanted = zoomed_step_um(list(lengths.values()), pixels)
        step = zoomed_step_um(list(lengths.values()), pixels, finest_um=finest)
        # The step is on the 1 nm grid, so a side is not always a whole number
        # of steps: each axis takes the whole pixels that cover its side, so
        # the region always contains the drawn rectangle (at most one step more).
        lengths = {device: covering_pixels(length, step) * step for device, length in lengths.items()}
        return controller, vertices, lengths, step, step > wanted

    def _canZoomScanRegion(self, context):
        return self._checked(self._zoomPlan)(context)

    def _zoomScanRegion(self, context):
        controller, vertices, lengths, step, limited = self._zoomPlan(context)
        # The region first, through the path every drawn rectangle takes (the
        # mode, the message); then the pixel size, through the panel's own edit.
        controller._onRegionDrawn(vertices)
        plan = controller._simple()['acquisition']
        regions = dict(plan.regions)
        for device, length in lengths.items():
            regions[device] = AxisRegion(
                regions[device].center_um, snap_length_um(length, step), step)
        controller._onAcquisitionEdited(dataclasses.replace(plan, regions=regions))
        text = (f'Scan region set, pixel size {step * 1000:.0f} nm '
                f'({max(r.pixels for d, r in regions.items() if d in lengths)} px)')
        if limited:
            text += '; limited to Nyquist, the finest useful pixel'
        self._notify(text)

    # Acquire
    def _acquirePlan(self, context):
        controller, vertices = self._rectPlan(context)
        state = controller._simple()
        if controller._isBusy():
            raise ActionRefused('stop the overview first' if state['mode'] == 'overview'
                                else 'stop the running scan first')
        if controller.scanPage() != 'simple':
            raise ActionRefused('the Scan panel is on its Advanced page: go back to Simple')
        if not controller.cloakOwnsBackend():
            raise ActionRefused('select a simple profile in the Scan panel first')
        extents = rectangle_to_extents(vertices, controller._shownReference())
        reason = self._reachRefusal(controller, extents)
        if reason:
            raise ActionRefused(reason)
        return controller, vertices

    def _canAcquireRect(self, context):
        return self._checked(self._acquirePlan)(context)

    def _acquireRect(self, context):
        controller, vertices = self._acquirePlan(context)
        controller._onRegionDrawn(vertices)
        if controller._simple()['mode'] != 'acquisition':
            raise ActionRefused('the panel did not switch to Acquisition')
        self._logger.info('Right-click acquire: starting the acquisition of the drawn rectangle')
        controller.runScan()
        # runScan may refuse (a laser not ready, a bad plan): it then says why in
        # the panel's own message line, which this must not overwrite.
        if controller._isBusy():
            self._notify('Acquiring the rectangle (see the Scan panel)')
        else:
            self._logger.info('Right-click acquire: the scan did not start (see the Scan panel)')

    # Reference detector
    def _referenceLabel(self, context):
        try:
            return f'Use {self._scanDetector(context)} as the scan reference'
        except ActionRefused:
            return 'Use this detector as the scan reference'

    def _referenceChoice(self, context):
        controller = self._scanController()
        detector = self._scanDetector(context)
        if detector not in controller._pointDetectorNames():
            raise ActionRefused(f'{detector!r} is not a scanned point detector')
        if controller._simple()['reference'] == detector:
            raise ActionRefused(f'{detector!r} already is the scan reference')
        return controller, detector

    def _canUseAsReference(self, context):
        return self._checked(self._referenceChoice)(context)

    def _useAsReference(self, context):
        controller, detector = self._referenceChoice(context)
        controller.setReferenceDetector(detector)
        self._notify(f'Scan reference: {detector}')

    # -- measure --------------------------------------------------------------------
    def _profileWidget(self):
        profile = getattr(self._widgets.get('LineProfile'), 'profile', None)
        if profile is None or 'line' not in profile.modes():
            raise ActionRefused('the Line Profile panel is not in this setup')
        return profile

    def _canLineProfile(self, context):
        return self._checked(lambda _c: self._profileWidget())(context)

    def _lineProfile(self, context):
        profile = self._profileWidget()
        if context.layer is not None:
            try:
                self._image.napariViewer.layers.selection.active = context.layer
            except Exception:
                pass
        profile.selectMode('line')
        layer = self._image.toolManager.get_layer()
        layer.add_lines([[list(context.points[0]), list(context.points[-1])]],
                        edge_color='yellow', edge_width=2)

    def _measureDistance(self, context):
        result = lineMeasurement(context.points, context.layer, context.viewer)
        text = f'Distance: {result["pixels"]:.1f} px'
        if self._image.detectorOfLayer(context.layer) is not None:
            text += f' = {result["world"]:.2f} um'
        elif context.layer is not None and result['world'] != result['pixels']:
            text += f' ({result["world"]:.3g} in the layer\'s scale units)'
        self._notify(text)

    # -- regions ------------------------------------------------------------------------
    def _smartPlan(self, context):
        controller = self._controller('SmartPipeline')
        if controller is None or not hasattr(controller, 'addDrawnRoi'):
            raise ActionRefused('this setup has no smart pipeline panel')
        detector = self._liveDetector(context)
        camera = controller._camera()
        if camera is None:
            raise ActionRefused('the pipeline has no live camera to put ROIs on')
        if detector != camera:
            raise ActionRefused(f'the pipeline works on {camera!r}')
        return controller

    def _canAddSmartRoi(self, context):
        return self._checked(self._smartPlan)(context)

    def _addSmartRoi(self, context):
        controller = self._smartPlan(context)
        if controller.addDrawnRoi('rectangle', self._rectVertices(context)) is None:
            raise ActionRefused('the pipeline did not take the region (see its panel)')

    # -- view -------------------------------------------------------------------------------
    def _resetView(self, context):
        self._image.napariViewer.reset_view()

    # -- messages ----------------------------------------------------------------------------
    def _notifyInViewer(self, text: str):
        self._logger.info(text)
        try:
            self._image.napariViewer.status = text
        except Exception:
            pass
