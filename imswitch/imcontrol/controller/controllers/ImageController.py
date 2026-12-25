from imswitch.imcontrol.view import guitools
from imswitch.imcontrol.model import getWidgetStatePersistence
from ..basecontrollers import (
    ComponentStateApplyMode,
    LiveUpdatedController,
    StatefulComponentMixin,
    SetupModeStateItemSpec,
)
from ..display_transform import (
    TransformedVolume, display_transform_from_properties,
    sum_axes_for_display,
)
from imswitch.imcontrol.model.scan_frame import (
    DisplayedScanGeometry, LINE_STEPS_AXIS, frame_geometry_of, live_plane_of,
)
from imswitch.imcontrol.model.live_axes import drop_axes, live_axes
from imswitch.imcontrol.model.live_layers import DEFAULT_SNAPSHOT_WARN_MB, LiveLayerModel
from imswitch.imcommon.model import APIExport
from imswitch.imcontrol.model.managers._scan_execution import (
    EXCLUDED_KEY, PARTICIPANTS_KEY, ScanExecutionCoordinator,
)
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.contrast import filled_auto_levels
from imswitch.imcommon.view.guitools.napari_camera import Preset3D
import numpy as np
import re
from typing import Optional
from qtpy import QtCore

class ImageController(LiveUpdatedController, StatefulComponentMixin):
    """ Linked to ImageWidget."""

    componentName = 'Image'
    stateSchemaVersion = 1
    setupModeDisplayName = 'Image viewer'
    setupModeCategory = 'viewer'
    setupModeHardwareCritical = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__logger = initLogger(self, tryInheritParent=True)
        self.__pendingResultLayers = {}
        self.__resultRenderScheduled = False
        getWidgetStatePersistence().register('Image', self)
        self._shownScanGeometry = {}   # detector -> DisplayedScanGeometry or None
        # The view's sum over the frames' extra dimensions (line steps, z,
        # t): which, by name, for every detector whose frames have them; the
        # last such frame per detector, to redraw on a change; what the
        # widget was told, to tell it only on a change.
        self._summedDims = set()       # dimension names
        self._lastFrames = {}          # detector -> (im, scale, isCurrentDetector)
        self._toldAxes = {}            # detector -> (labels, summed)
        if hasattr(self._widget, 'sigSumAxesChanged'):
            self._widget.sigSumAxesChanged.connect(self._onSumAxesChanged)

        if hasattr(self._commChannel, 'sigSetVisibleLayers'):
            self._commChannel.sigSetVisibleLayers.connect(self.setVisibleLayers)

        if not self._master.detectorsManager.hasDevices():
            return

        self._lastShape = self._master.detectorsManager.execOnCurrent(lambda c: c.shape)
        self._shouldResetView = False

        # Which detectors have a live layer: none until they deliver a frame
        # (or, with the setup's viewer.layerPerDetector, all from the start).
        self._liveLayers = self._makeLiveLayerModel()
        if hasattr(self._widget, 'setKnownDetectors'):
            self._widget.setKnownDetectors(list(self._liveLayers.records))
        # The colormap each detector's live layer starts with (``colormap`` in
        # the setup file); layers are made later, so the widget is told now.
        if hasattr(self._widget, 'setDefaultColormaps'):
            self._widget.setDefaultColormaps({
                name: getattr(self._master.detectorsManager[name], 'colormap', None)
                for name in self._master.detectorsManager.getAllDeviceNames()})
        self._widget.setLiveViewLayers(self._liveLayers.initialLayers())
        liveLayers = getattr(self._widget, 'liveLayers', None)
        if liveLayers is not None:
            liveLayers.partialOf = self._liveLayers.isPartial
        for signalName, slot in (('sigFollowToggled', self._onFollowToggled),
                                 ('sigUserMovedSlider', self._onUserMovedSlider),
                                 ('sigLockRequested', self._onLockRequested),
                                 ('sigRemoveStaleRequested', self.removeStaleLayers),
                                 ('sigSnapshotAdded', self._onSnapshotAdded),
                                 ('sigSnapshotRemoved', self._onSnapshotRemoved)):
            signal = getattr(self._widget, signalName, None)
            if signal is not None and hasattr(signal, 'connect'):
                signal.connect(slot)

        # Connect CommunicationChannel signals
        self._commChannel.sigUpdateImage.connect(self.update)
        self._commChannel.sigAdjustFrame.connect(self.adjustFrame)
        self._commChannel.sigAddItemToVb.connect(self.addItemToVb)
        self._commChannel.sigRemoveItemFromVb.connect(self.removeItemFromVb)
        self._commChannel.sigMemorySnapAvailable.connect(self.memorySnapAvailable)
        self._commChannel.sigUpsertStaticLayer.connect(self.upsertStaticLayer)
        self._commChannel.sigRemoveStaticLayer.connect(self.removeStaticLayer)
        if hasattr(self._commChannel, 'sigResultLayersUpdated'):
            self._commChannel.sigResultLayersUpdated.connect(self.resultLayersUpdated)
            self._commChannel.sigResultLayersRemoved.connect(self.resultLayersRemoved)

        # The scan lifecycle: which detectors a scan uses (a detector left out
        # must not keep a stale stack and its slider), when a run starts (its
        # scan-driven detectors are levelled on their first real frame, and
        # the view follows the planes being written again), when it ends.
        self._levelPending = set()
        nidaqBuilt = getattr(getattr(self._master, 'nidaqManager', None), 'sigScanBuilt', None)
        if nidaqBuilt is not None:
            nidaqBuilt.connect(self._onNidaqScanBuilt)
        # Every engine arms its iterations through the scan coordinator: its
        # participants are known there, before the backend starts. The call
        # comes on the arming thread; the viewer is touched on ours.
        coordinator = getattr(self._master, 'scanExecutionCoordinator', None)
        if isinstance(coordinator, ScanExecutionCoordinator):
            coordinator.addArmListener(self._onIterationArmed)
        for signalName, slot in (('sigScanStarting', self._onScanRunStarting),
                                 ('sigScanStarted', self._onScanIterationStarted),
                                 ('sigScanEnded', self._onScanRunEnded)):
            signal = getattr(self._commChannel, signalName, None)
            if signal is not None:
                signal.connect(slot)

        # Connect ModuleCommunicationChannel signals if available
        if self._moduleCommChannel is not None:
            self._moduleCommChannel.sigLiveReconResult.connect(self.liveReconResultAvailable)
            self._moduleCommChannel.sigShowImage.connect(self.showImage)

    def autoLevels(self, detectorNames=None, im=None):
        """ Set histogram levels automatically with current detector image."""
        if detectorNames is None:
            detectorNames = self._master.detectorsManager.getAllDeviceNames(
                lambda c: c.forAcquisition
            )

        for detectorName in detectorNames:
            image = im if im is not None else self._widget.getImage(detectorName)
            if image is None:
                continue                      # no live layer (yet)

            # self._widget.setImageDisplayLevels(detectorName, *guitools.bestLevels(im))
            self._widget.setImageDisplayLevels(detectorName, *guitools.minmaxLevels(image))

    def addItemToVb(self, item):
        """ Add item from communication channel to viewbox."""
        item.hide()
        self._widget.addItem(item)

    def removeItemFromVb(self, item):
        """ Remove item from communication channel to viewbox."""
        self._widget.removeItem(item)

    def update(self, detectorName, im, init, scale, isCurrentDetector):
        """ Update new image in the viewbox. """
        if np.prod(im.shape)>1:
            # Read before the display transform: a transformed view carries no
            # geometry (scan_frame.ScanFrame), and the geometry describes the
            # untransformed pixels anyway.
            geometry = frame_geometry_of(im)
            published = im
            published_shape = tuple(np.shape(im))
            # What the axes are called (z, y, x ...) and the z step where the
            # frame's geometry gives one; the labels travel with the frame to
            # the viewer, which needs them to find z, y and x in 3D.
            axisLabels, scale = live_axes(
                np.ndim(im), self._detectorAxisNames(detectorName, im), scale, geometry)
            # The view's sum over extra dimensions, before the transform (the
            # transform acts on the image axes) and before the levels, so
            # they are those of what is shown.
            summedAxes = self._summedAxesOf(detectorName, im, scale, isCurrentDetector)
            im, scale = sum_axes_for_display(im, scale, summedAxes)
            axisLabels = drop_axes(axisLabels, summedAxes)
            transform = self._getDisplayTransform(detectorName)
            plane, fastAxes = self._livePlaneOf(detectorName, published, published_shape, im)
            # A stack being filled transforms only the planes written since
            # the last frame (TransformedVolume); anything else as before.
            volumes = self.__dict__.setdefault('_transformedVolumes', {})
            volume = volumes.get(detectorName)
            if volume is None:
                volume = volumes[detectorName] = TransformedVolume()
            display_im, display_scale = volume.apply(im, scale, transform, plane)

            # A detector has no layer until its first frame is set below; the
            # levels of that frame are then set after it (levelAfterShow).
            shownOnce = self.__dict__.setdefault('_shownOnce', set())
            levelAfterShow = not init and detectorName not in shownOnce
            shownOnce.add(detectorName)
            if not init:
                self.autoLevels([detectorName], display_im)

            shown = (
                DisplayedScanGeometry(geometry, transform, published_shape)
                if geometry is not None else None
            )
            model = self.__dict__.get('_liveLayers')
            if model is not None:
                actions = model.frame(detectorName, shape=np.shape(display_im),
                                      scale=display_scale, plane=plane, fast=fastAxes, geometry=shown)
                self._applyLayerActions(actions)
            labelKwargs = {}
            if isCurrentDetector and len(axisLabels) == np.ndim(display_im):
                labelKwargs['axisLabels'] = axisLabels   # the viewer has one set of labels
            setTrajectory = getattr(self._widget, 'setTrajectoryImage', None)
            if setTrajectory is not None:
                # Only a gridded trajectory image shows unscanned pixels gray.
                # Through __dict__: a controller built without QObject.__init__
                # (tests) raises RuntimeError on a missing attribute.
                master = self.__dict__.get('_master')
                try:
                    manager = master.detectorsManager[detectorName]
                except Exception:
                    manager = None
                setTrajectory(detectorName, bool(getattr(manager, '_trajectoryMode', False)))
            self._widget.setImage(
                detectorName, display_im, display_scale, scanGeometry=shown,
                **labelKwargs,
            )
            if levelAfterShow:
                # The first live view of a session showed the image against
                # napari's default limits of 0 to 1: every pixel saturated,
                # until Auto levels was pressed or live view restarted.
                self.autoLevels([detectorName], display_im)
            placement = getattr(self._commChannel, 'placement', None)
            if placement is not None:
                try:
                    placement.frameShown(detectorName, published_shape[-2:], shown)
                except Exception as e:  # noqa: BLE001 - placement must never stop the live view
                    self.__dict__.setdefault('_placementWarned', set())
                    if detectorName not in self._placementWarned:
                        self._placementWarned.add(detectorName)
                        self.__logger.warning(f'Placement of {detectorName} not updated: {e}')
            # Told once per change, after the layer shows it: a panel that maps
            # viewer points to scanner positions re-projects on this.
            if shown != self._shownScanGeometry.get(detectorName):
                self._shownScanGeometry[detectorName] = shown
                self._commChannel.sigScanGeometryShown.emit(detectorName, shown)

            # Keep overlay ROIs aligned to the current detector's pixel scale
            # (and orientation, already baked into display_scale by the swap in
            # apply_display_transform). Without this an ROI drawn in pixel units
            # is mis-sized/shifted on cameras whose pixel size isn't 1 µm.
            if isCurrentDetector:
                self._widget.setOverlayPixelScale(display_scale, detectorName)

            if not init or self._shouldResetView:
                self.adjustFrame(shape=display_im.shape, instantResetView=True)

            if hasattr(self._widget, 'followLivePlane'):
                follow = plane if model is None else model.followPlane(detectorName)
                self._widget.followLivePlane(detectorName, follow)
            if detectorName in self.__dict__.get('_levelPending', ()):
                self._levelFirstRealFrame(detectorName, display_im, plane, geometry)
            elif detectorName in self.__dict__.get('_levelFilling', ()):
                self._levelWhileFilling(detectorName, display_im, plane, geometry)

    # -- scans: the plane being written, the first frame's levels --------------

    def _livePlaneOf(self, detectorName, published, publishedShape, shownImage):
        """``(plane, fast)``: where the scan writes in the shown image's
        leading axes (the index the frame was published with,
        ``scan_frame.live_plane_of``), with the summed axes taken out, and per
        axis whether it advances faster than an image is completed (line
        steps: every line); ``(None, ())`` when there is nothing to follow."""
        plane = live_plane_of(published)
        if plane is None:
            return None, ()
        try:
            plane = tuple(int(v) for v in plane)
        except (TypeError, ValueError):
            return None, ()
        if len(plane) != max(0, len(publishedShape) - 2):
            return None, ()
        told = self.__dict__.get('_toldAxes', {}).get(detectorName)
        labels, summed = told if told is not None else ([], ())
        if summed:
            kept = [(i, label) for i, label in zip(plane, labels) if label not in summed]
            plane = tuple(i for i, _label in kept)
            labels = [label for _i, label in kept]
        if len(plane) != max(0, np.ndim(shownImage) - 2):
            return None, ()
        fast = tuple(label == LINE_STEPS_AXIS for label in labels)
        if len(fast) != len(plane):
            fast = (False,) * len(plane)
        return plane, fast

    def _levelFirstRealFrame(self, detectorName, image, plane, geometry=None):
        """Level a scan-driven detector on the first frame of a run with
        pixels in it (the empty frame published at build has none), from the
        filled pixels of the plane being written -- not from the unfilled
        zeros. The first lines of an image are rarely what the image holds
        (background above the cells: every cell then showed saturated), so
        the levels follow the image until it is complete
        (:meth:`_levelWhileFilling`); after that they are the user's (Auto
        levels, the levels box)."""
        levels = self._filledLevels(image, plane)
        if levels is None:
            return
        self._levelPending.discard(detectorName)
        self._widget.setImageDisplayLevels(detectorName, *levels)
        key = self._fillKey(geometry)
        if key is not None:
            self.__dict__.setdefault('_levelFilling', {})[detectorName] = (
                key, self._shownLevels(detectorName))

    @staticmethod
    def _filledLevels(image, plane):
        sample = image
        if plane:
            try:
                sample = np.asarray(image)[tuple(plane)]
            except IndexError:
                sample = image
        levels = filled_auto_levels(sample)
        if levels is None and sample is not image:
            levels = filled_auto_levels(image)      # the plane is still empty
        return levels

    @staticmethod
    def _fillKey(geometry):
        """``(run, iteration)`` of a frame whose scan says which image of
        which run it is; None for a scan that does not (its levels are set
        once, as before: nothing tells when its first image is complete)."""
        run = getattr(geometry, 'run', None)
        iteration = getattr(geometry, 'iteration', None)
        if run is None or iteration is None:
            return None
        return run, iteration

    def _shownLevels(self, detectorName):
        get = getattr(self._widget, 'getImageDisplayLevels', None)
        try:
            levels = get(detectorName) if get is not None else None
            return None if levels is None else tuple(float(v) for v in levels)
        except Exception:  # noqa: BLE001 - no layer: nothing to compare with
            return None

    def _levelWhileFilling(self, detectorName, image, plane, geometry, *, last=False):
        """Fit the levels again while the first image of a run is written.
        Ends with the first frame of the next image (the storage is
        overwritten in place, so that frame still shows the whole first
        image), with the run, or as soon as the levels are not the ones set
        here: then the user has chosen them."""
        filling = self.__dict__.get('_levelFilling', {})
        entry = filling.get(detectorName)
        if entry is None:
            return
        key, applied = entry
        if applied is None or self._shownLevels(detectorName) != applied:
            del filling[detectorName]
            return
        last = last or self._fillKey(geometry) != key
        levels = self._filledLevels(image, None if last else plane)
        if levels is not None:
            self._widget.setImageDisplayLevels(detectorName, *levels)
        if last:
            del filling[detectorName]
        else:
            filling[detectorName] = (key, self._shownLevels(detectorName))

    def _scanDrivenDetectorNames(self):
        """The acquisition detectors a scan drives (APD, PMT, Time Tagger)."""
        model = self.__dict__.get('_liveLayers')
        if model is not None:
            return {name for name, record in model.records.items() if record.scanDriven}
        return set()

    def _onScanRunStarting(self):
        self._levelPending = self._scanDrivenDetectorNames()
        self.__dict__['_levelFilling'] = {}
        model = self.__dict__.get('_liveLayers')
        if model is not None:
            model.runStarting()
            if hasattr(self._widget, 'setFollowChecked'):
                self._widget.setFollowChecked(model.follow.on)

    def _onScanRunEnded(self):
        self._levelPending = set()
        # A run of one image (Acquire) has no next image to end the fit on.
        for detectorName in list(self.__dict__.get('_levelFilling', {})):
            image = self._widget.getImage(detectorName)
            if image is None:
                self._levelFilling.pop(detectorName, None)
            else:
                self._levelWhileFilling(detectorName, image, None, None, last=True)
        model = self.__dict__.get('_liveLayers')
        if model is not None:
            model.runEnded()

    def _onNidaqScanBuilt(self, scanInfoDict, *_args):
        """An NI-DAQ scan is built: its ``scanInfoDict`` names the detectors
        taking part (or, failing that, the scan-driven ones left out)."""
        if not isinstance(scanInfoDict, dict):
            return
        participants = scanInfoDict.get(PARTICIPANTS_KEY)
        if participants is not None:
            self._iterationParticipants(set(map(str, participants)))
            return
        excluded = scanInfoDict.get(EXCLUDED_KEY)
        if excluded:
            model = self.__dict__.get('_liveLayers')
            known = set(model.records) if model is not None else set()
            self._iterationParticipants(known - set(map(str, excluded)))

    def closeEvent(self):
        coordinator = getattr(self._master, 'scanExecutionCoordinator', None)
        if isinstance(coordinator, ScanExecutionCoordinator):
            coordinator.removeArmListener(self._onIterationArmed)
        super().closeEvent()

    def _onIterationArmed(self, participants):
        participants = set(map(str, participants))
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._iterationParticipants(participants))

    def _onScanIterationStarted(self):
        """Any scan backend: the coordinator's active iteration knows its
        participants by now. A fallback: the coordinator reports them at arm
        already (_onIterationArmed), which for TriggerScope is the first
        moment they are known -- it publishes ``sigScanBuilt`` before it arms,
        without a scanInfoDict. The same set again changes nothing."""
        coordinator = getattr(self._master, 'scanExecutionCoordinator', None)
        if not isinstance(coordinator, ScanExecutionCoordinator):
            return
        token = coordinator.activeToken
        participants = getattr(token, 'participants', None)
        if participants is None:
            return
        self._iterationParticipants(set(map(str, participants)))

    def _iterationParticipants(self, participants):
        """The one input for a scan iteration's participants, whatever
        reported them: participants get their layer, a detector left out is
        made stale (reduced to the plane it shows, dimmed)."""
        model = self.__dict__.get('_liveLayers')
        if model is None:
            return
        self._applyLayerActions(model.iterationParticipants(participants))

    def _applyLayerActions(self, actions):
        if not actions or not hasattr(self._widget, 'applyLayerActions'):
            return
        for action, result in self._widget.applyLayerActions(actions):
            if result is not None:
                self._collapsed(action.detector, *result)
        for action in actions:
            if action.kind == 'remove':
                self.__logger.info(
                    f'{action.detector} is not in this scan: its live layer was removed')
                self._forgetFrames(action.detector)
        model = self.__dict__.get('_liveLayers')
        if model is not None and hasattr(self._widget, 'setStaleCount'):
            self._widget.setStaleCount(len(model.stale()))

    def _collapsed(self, detectorName, oldShape, index):
        self.__logger.info(
            f'{detectorName} is not in this scan: its live layer {tuple(oldShape)} '
            f'now shows only the plane it was showing, index {tuple(index)}, as 2-D '
            f'(the rest of that stack is no longer in the viewer)'
        )
        self._forgetFrames(detectorName)

    def _forgetFrames(self, detectorName):
        """A detector's last stack must not come back through a Sum box, and
        the pixels shown no longer carry that scan's geometry."""
        self.__dict__.get('_lastFrames', {}).pop(detectorName, None)
        self.__dict__.get('_toldAxes', {}).pop(detectorName, None)
        self.__dict__.get('_shownOnce', set()).discard(detectorName)   # its layer goes
        if hasattr(self._widget, 'setSummableAxes'):
            self._widget.setSummableAxes(detectorName, [], None)
        if self._shownScanGeometry.get(detectorName) is not None:
            self._shownScanGeometry[detectorName] = None
            self._commChannel.sigScanGeometryShown.emit(detectorName, None)

    # -- live layers: settings, follow, stale, locks -------------------------------

    def _makeLiveLayerModel(self):
        detectors = {}
        for name in self._master.detectorsManager.getAllDeviceNames(
                lambda c: c.forAcquisition):
            try:
                scanDriven = getattr(self._master.detectorsManager[name],
                                     'isScanDriven', False) is True
            except Exception:
                scanDriven = False
            detectors[name] = scanDriven
        viewer = getattr(getattr(self, '_setupInfo', None), 'viewer', None)

        def setting(key, default):
            value = getattr(viewer, key, default)
            return value if isinstance(value, type(default)) else default

        return LiveLayerModel(
            detectors,
            layerPerDetector=setting('layerPerDetector', False),
            removeStaleLayers=setting('removeStaleLayers', False),
            snapshotWarnMB=setting('snapshotWarnMB', DEFAULT_SNAPSHOT_WARN_MB),
            # Whether a camera is acquiring now: live view on and the camera
            # ticked under "Acquire with", or a recording using it.
            isAcquiring=getattr(self._master.detectorsManager, 'isDetectorLeased', None),
        )

    def _onFollowToggled(self, on):
        model = self.__dict__.get('_liveLayers')
        if model is not None:
            model.userToggledFollow(on)

    def _onUserMovedSlider(self):
        model = self.__dict__.get('_liveLayers')
        if model is not None and model.userMovedSlider():
            self._widget.setFollowChecked(False)

    def _onLockRequested(self):
        selected = None
        if hasattr(self._widget, 'selectedLiveDetector'):
            selected = self._widget.selectedLiveDetector()
        self.lockImage(selected)

    def _onSnapshotAdded(self, info):
        model = self.__dict__.get('_liveLayers')
        if model is None:
            return
        warning = model.addSnapshot(info['name'], info['detector'], info['shape'],
                                    info['nbytes'], info['partial'])
        if warning:
            self.__logger.warning(warning)

    def _onSnapshotRemoved(self, name):
        model = self.__dict__.get('_liveLayers')
        if model is not None:
            model.removeSnapshot(name)

    @APIExport(runOnUIThread=True)
    def lockImage(self, detectorName: Optional[str] = None) -> list:
        """ Keep a copy of a live image as a layer of its own (Lock image).

        ``detectorName`` names the detector; without it, every detector of the
        running scan, or else every detector with a live image. Each lock is a
        hidden, unprotected layer named ``<detector> (locked HH:MM:SS)`` under
        the live layer, with the live layer's scale, scan geometry, colormap and
        levels; one taken while a scan fills the image is marked partial in
        its metadata. Returns the names of the locked layers. """
        model = self.__dict__.get('_liveLayers')
        if model is None:
            return []
        names = []
        for name in model.lockCandidates(detectorName):
            locked = self._widget.lockImage(name, partial=model.isPartial(name))
            if locked is not None:
                names.append(locked)
        return names

    @APIExport(runOnUIThread=True)
    def getLockedImages(self) -> list:
        """ The locked images in the viewer: one dict each (``name``,
        ``detector``, ``taken``, ``partial``, ``shape``), oldest first. """
        if not hasattr(self._widget, 'lockedImages'):
            return []
        return self._widget.lockedImages()

    @APIExport(runOnUIThread=True)
    def removeLockedImage(self, name: str) -> bool:
        """ Delete the locked image layer ``name``; False when there is none. """
        if not hasattr(self._widget, 'removeLockedImage'):
            return False
        return bool(self._widget.removeLockedImage(name))

    @APIExport(runOnUIThread=True)
    def removeStaleLayers(self) -> list:
        """ Delete the dimmed live layers of detectors the last scan left out;
        returns their detector names. They come back with their next frame. """
        model = self.__dict__.get('_liveLayers')
        if model is None:
            return []
        actions = model.removeStale()
        self._applyLayerActions(actions)
        return [action.detector for action in actions]

    def _detectorAxisNames(self, detectorName, im):
        """The detector's own name for every axis of ``im``, or None."""
        try:
            names = getattr(self._master.detectorsManager[detectorName], 'displayAxisNames', None)
        except Exception:
            return None
        return tuple(names) if names and len(names) == np.ndim(im) else None

    def _axisLabels(self, detectorName, im):
        """What to call each dimension of a frame beyond its image, outermost
        first: the detector's own names when it gives them (an APD or PMT
        scan: line steps, z), else their positions."""
        extra = max(0, np.ndim(im) - 2)
        if not extra:
            return []
        names = None
        try:
            names = getattr(self._master.detectorsManager[detectorName], 'displayAxisNames', None)
        except Exception:
            names = None
        if names and len(names) == np.ndim(im):
            return [str(n) for n in names[:extra]]
        return [f'dimension {i}' for i in range(extra)]

    def _summedAxesOf(self, detectorName, im, scale, isCurrentDetector):
        """Which axes of this frame the view sums: those whose dimension the
        Sum checkboxes name. Tells the widget the frame's dimensions on a
        change, and keeps a frame that has any, to redraw on a toggle.
        (``__dict__``: a controller built without __init__ in a test has none
        of these, and a QObject raises on a missing attribute.)"""
        labels = self._axisLabels(detectorName, im)
        frames = self.__dict__.setdefault('_lastFrames', {})
        if labels:
            frames[detectorName] = (im, scale, isCurrentDetector)
        else:
            frames.pop(detectorName, None)
        summed = self.__dict__.setdefault('_summedDims', set())
        told = self.__dict__.setdefault('_toldAxes', {})
        news = (labels, tuple(sorted(summed)))
        if told.get(detectorName) != news and hasattr(self._widget, 'setSummableAxes'):
            told[detectorName] = news
            self._widget.setSummableAxes(detectorName, labels, news[1])
        return tuple(i for i, label in enumerate(labels) if label in summed)

    def _onSumAxesChanged(self, dimensions):
        """The view's checkboxes: remember which dimensions are summed, and
        redraw the last frame of every detector that has one that changed,
        levelled anew -- a sum is brighter than one slice."""
        before = set(self.__dict__.get('_summedDims', set()))
        now = {str(name) for name in dimensions}
        self.__dict__['_summedDims'] = now
        for detectorName, (im, scale, isCurrent) in list(
                self.__dict__.get('_lastFrames', {}).items()):
            if (before ^ now) & set(self._axisLabels(detectorName, im)):
                self.update(detectorName, im, True, scale, isCurrent)
                self.autoLevels([detectorName])

    def _getDisplayTransform(self, detectorName):
        detector_info = self._setupInfo.detectors.get(detectorName)
        if detector_info is None:
            return display_transform_from_properties(None)
        return display_transform_from_properties(detector_info.managerProperties)

    def adjustFrame(self, shape=None, instantResetView=False):
        """ Adjusts the viewbox to a new width and height. """

        if shape is None:
            shape = self._lastShape

        if instantResetView:
            self._widget.resetView()
            self._shouldResetView = False
        else:
            self._shouldResetView = True

        self._lastShape = shape

    def getCenterViewbox(self):
        """ Returns center of viewbox to center a ROI. """
        return self._widget.getCenterViewbox()

    def memorySnapAvailable(self, name, image, _, __):
        """ Adds captured image to widget. """
        self._widget.addStaticLayer(name, image)
        if self._shouldResetView:
            self.adjustFrame(image.shape, instantResetView=True)

    def upsertStaticLayer(self, name, image, scale=None, options=None):
        """Create or update a named product layer (Lifetime widget)."""
        options = dict(options or {})
        self._widget.upsertStaticLayer(
            name, image, scale=scale, colormap=options.get('colormap'),
            rgb=bool(options.get('rgb', False)),
            contrast_limits=options.get('contrast_limits'),
        )

    def removeStaticLayer(self, name):
        self._widget.removeStaticLayer(name)

    def liveReconResultAvailable(self, name, image, scale):
        """A live result from ImProcess (module channel): one layer per name.

        Routed through the result-layer path, so a stream of updates keeps
        replacing the same layer instead of adding one per update.
        """
        kwargs = {'name': str(name)}
        if scale is not None:
            kwargs['scale'] = tuple(float(v) for v in scale)
        self.resultLayersUpdated(f'ImProcess: {name}', [(np.asarray(image), kwargs, 'image')])

    def resultLayersUpdated(self, jobName, layerData):
        """Keep the newest layer data per job and draw once the event loop is free.

        A producer that publishes faster than the viewer redraws must not
        queue up redraws: only the latest data of each job is drawn.
        """
        self.__pendingResultLayers[jobName] = list(layerData or [])
        if not self.__resultRenderScheduled:
            self.__resultRenderScheduled = True
            QtCore.QTimer.singleShot(0, self._renderPendingResultLayers)

    def resultLayersRemoved(self, jobName):
        self.__pendingResultLayers.pop(jobName, None)
        self._widget.removeResultLayers(jobName)

    def _renderPendingResultLayers(self):
        self.__resultRenderScheduled = False
        pending, self.__pendingResultLayers = self.__pendingResultLayers, {}
        for jobName, layerData in pending.items():
            try:
                created = self._widget.setResultLayers(jobName, layerData)
            except Exception:
                self.__logger.error(
                    f'Could not draw the result layers of {jobName!r}', exc_info=True
                )
                continue
            # An empty viewer fits itself to the first thing shown in it, as
            # it does for a snap; a viewer already showing a live view keeps
            # the user's zoom.
            if created and self.__dict__.get('_shouldResetView', False) and layerData:
                shape = getattr(layerData[0][0], 'shape', None)
                if shape is not None:
                    self.adjustFrame(shape, instantResetView=True)

    def showImage(self, name, image, scale):
        """ A script's show(): the array in the layer called ``name``,
        replacing that layer's data when it exists. """
        try:
            isNew = self._widget.setStaticLayer(name, image, scale)
        except Exception:
            self.__logger.error(f'Could not show {name!r}', exc_info=True)
            return
        if isNew and self._shouldResetView:
            self.adjustFrame(image.shape, instantResetView=True)

    def setVisibleLayers(self, detectorNames):
        self._widget.setVisibleLayers(detectorNames)

    def getComponentState(self) -> dict:
        """Snapshot passive napari layer visibility only.

        Layer image data, static layer creation, camera acquisition state, and
        viewer camera pose are intentionally excluded.
        """
        state = dict(self._widget.getLayerVisibilityState())
        summed = sorted(self.__dict__.get('_summedDims', set()))
        if summed:
            state['summedDimensions'] = summed
        preset = self._viewPreset()
        if preset != Preset3D():
            state['view3d'] = preset.to_dict()      # only when not the default
        return state

    def _viewPreset(self):
        getter = getattr(self._widget, 'getViewPreset', None)
        preset = getter() if callable(getter) else None
        return preset if isinstance(preset, Preset3D) else Preset3D()

    def getSetupModeStateItems(self):
        """Viewer state is independently addressable; never save image pixels."""
        state = self._widget.getLayerVisibilityState()
        items = [SetupModeStateItemSpec(
            id='active_layer', label='Selected Napari layer',
            section='Layer selection',
            description='Select a layer; this does not change its visibility.',
            editor={'kind': 'enum', 'choices': [
                {'label': name, 'value': name}
                for name in self._availableLayerNames(state)
            ]},
        )]
        live = state.get('liveLayers') or {}
        for detectorName in live:
            items.append(SetupModeStateItemSpec(
                id=f'live/{detectorName}/visible',
                label=f'{detectorName} visible', section='Live cameras',
                description='Show or hide only this camera layer.',
                editor={'kind': 'bool'},
            ))
        legacyLive = self._legacyLiveLayerNames(state)
        for layerName in (state.get('layers') or {}):
            if layerName in legacyLive:
                continue  # pre-canonical snapshots duplicated these live layers
            items.append(SetupModeStateItemSpec(
                id=f'layer/{layerName}/visible',
                label=f'{layerName} visible', section='Other layers',
                description='Show/hide this existing named Napari layer.',
                editor={'kind': 'bool'},
            ))
        return items

    def _availableLayerNames(self, state=None):
        """Provide active-layer choices even though live visibility is separate."""
        getter = getattr(self._widget, 'getSelectableLayerNames', None)
        if callable(getter):
            return list(dict.fromkeys(str(name) for name in getter()))
        # Support viewers that have not yet implemented the dedicated getter.
        source = state or self._widget.getLayerVisibilityState()
        return list(dict.fromkeys([
            *(source.get('layers') or {}),
            *(f'Live: {name}' for name in (source.get('liveLayers') or {})),
        ]))

    @staticmethod
    def _legacyLiveLayerNames(state):
        """Names of live layers duplicated in pre-canonical viewer snapshots."""
        return {f'Live: {name}' for name in ((state or {}).get('liveLayers') or {})}

    @staticmethod
    def _viewerItemValues(state):
        source = state or {}
        values = {}
        if source.get('activeLayer'):
            values['active_layer'] = source['activeLayer']
        for name, value in (source.get('liveLayers') or {}).items():
            values[f'live/{name}/visible'] = bool(value)
        legacyLive = ImageController._legacyLiveLayerNames(source)
        for name, value in (source.get('layers') or {}).items():
            if name not in legacyLive:
                values[f'layer/{name}/visible'] = bool(value)
        return values

    def getSetupModeStateItemValues(self, state):
        return self._viewerItemValues(state)

    def selectSetupModeStateItems(self, state, *, selectedItems, previousState=None):
        source = state or {}
        selected = set(selectedItems)
        result = {'layers': {}, 'liveLayers': {}}
        if 'active_layer' in selected and source.get('activeLayer'):
            result['activeLayer'] = source['activeLayer']
        for name, visible in (source.get('liveLayers') or {}).items():
            if f'live/{name}/visible' in selected:
                result['liveLayers'][name] = bool(visible)
        legacyLive = self._legacyLiveLayerNames(source)
        for name, visible in (source.get('layers') or {}).items():
            if name not in legacyLive and f'layer/{name}/visible' in selected:
                result['layers'][name] = bool(visible)
        return result

    def mergeSetupModeState(self, oldState, candidateState, *, selectedParts=None):
        import copy
        if selectedParts is None:
            return copy.deepcopy(candidateState)
        result = copy.deepcopy(oldState or {'layers': {}, 'liveLayers': {}})
        new = self.selectSetupModeStateItems(
            candidateState, selectedItems=list(selectedParts or []))
        if 'active_layer' in (selectedParts or []) and 'activeLayer' in new:
            result['activeLayer'] = new['activeLayer']
        for field in ('layers', 'liveLayers'):
            result.setdefault(field, {}).update(new[field])
        return result

    def patchSetupModeStateItemValues(self, state, values):
        import copy
        result = copy.deepcopy(state or {'layers': {}, 'liveLayers': {}})
        available = {spec.id for spec in self.getSetupModeStateItems()}
        for itemId, value in values.items():
            if itemId not in available:
                raise ValueError(f'Unknown viewer item {itemId!r}')
            if itemId == 'active_layer':
                if value not in self._availableLayerNames():
                    raise ValueError(f'Napari layer {value!r} is not available')
                result['activeLayer'] = value
            elif itemId.startswith('live/') and itemId.endswith('/visible'):
                if not isinstance(value, bool):
                    raise ValueError('Layer visibility must be a boolean')
                result.setdefault('liveLayers', {})[itemId[5:-8]] = value
            elif itemId.startswith('layer/') and itemId.endswith('/visible'):
                if not isinstance(value, bool):
                    raise ValueError('Layer visibility must be a boolean')
                result.setdefault('layers', {})[itemId[6:-8]] = value
        return result

    def applySetupModeState(self, state, *, applyMode, selectedItems=None):
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        selected = self.selectSetupModeStateItems(state, selectedItems=selectedItems)
        warnings = self._widget.applyLayerVisibilityState(selected)
        if 'active_layer' in selectedItems and 'activeLayer' in selected:
            warnings.extend(self._widget.selectActiveLayer(selected['activeLayer']))
        return warnings

    def applyComponentState(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
    ) -> list[str]:
        """Restore visibility for layers that already exist in the viewer,
        and which dimensions the view sums over."""
        if isinstance(state, dict):
            # Absent is nothing summed: a state saved with no sum clears one
            # left on by another setup mode (review 2026-10-16).
            summed = state.get('summedDimensions') or []
            if isinstance(summed, (list, tuple)):
                self._onSumAxesChanged(tuple(summed))
                self._toldAxes = {}            # the next frame tells the boxes
            # The 3D presets are saved only when they differ from the default,
            # so absent is the default (as with the sum above).
            setter = getattr(self._widget, 'setViewPreset', None)
            if callable(setter):
                setter(Preset3D.from_dict(state.get('view3d')))
        warnings = self._widget.applyLayerVisibilityState(state)
        if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY and isinstance(state, dict):
            if state.get('activeLayer'):
                warnings.extend(self._widget.selectActiveLayer(state['activeLayer']))
        return warnings

    def describeComponentState(self, state: dict) -> list[str]:
        layers = state.get('layers', {}) if isinstance(state, dict) else {}
        liveLayers = state.get('liveLayers', {}) if isinstance(state, dict) else {}

        summed = state.get('summedDimensions', []) if isinstance(state, dict) else []
        view3d = state.get('view3d') if isinstance(state, dict) else None
        if (not layers and not liveLayers and not summed and not view3d
                and not (state or {}).get('activeLayer')):
            return ['  no napari layer visibility saved']

        summaries = []
        if isinstance(state, dict) and state.get('view3d'):
            preset = Preset3D.from_dict(state['view3d'])
            summaries.append(f'  3D view: {preset.rendering}'
                             + (', slice plane' if preset.slice_plane else '')
                             + (', perspective' if preset.perspective else '')
                             + (', focus mode' if preset.focus else ''))
        if summed:
            summaries.append('  summed in the view: ' + ', '.join(sorted(map(str, summed))))
        if isinstance(state, dict) and state.get('activeLayer'):
            summaries.append(f"  selected layer: {state['activeLayer']}")
        if liveLayers:
            visibleLive = sorted(name for name, visible in liveLayers.items() if visible)
            hiddenLive = sorted(name for name, visible in liveLayers.items() if not visible)
            summaries.append(
                f'  live layers: visible={visibleLive or "none"}, hidden={hiddenLive or "none"}'
            )
        if layers:
            visibleLayers = sorted(name for name, visible in layers.items() if visible)
            hiddenLayers = sorted(name for name, visible in layers.items() if not visible)
            summaries.append(
                f'  napari layers: visible={visibleLayers or "none"}, hidden={hiddenLayers or "none"}'
            )
        return summaries

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None,
    ) -> list[dict]:
        return []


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
