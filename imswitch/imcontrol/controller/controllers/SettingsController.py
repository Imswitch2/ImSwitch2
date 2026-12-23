import contextlib
import math
import copy
from dataclasses import dataclass
from typing import Any, List, Mapping, Tuple, Dict

import numpy as np

from imswitch.imcommon.framework import Timer
from imswitch.imcommon.model import APIExport, RestoreWarning, initLogger
from imswitch.imcontrol.model import configfiletools, getWidgetStatePersistence
from imswitch.imcontrol.model.roi_presets import RESERVED, RoiPresetStore
from imswitch.imcontrol.model.managers.detectors.DetectorManager import DetectorListParameter
from imswitch.imcontrol.model.managers import LeasePurpose
from imswitch.imcontrol.model.devices.status import device_usable
from imswitch.imcontrol.view import guitools as guitools
from ..setup_mode_bindings import (
    BindingItem, BindingSpec, ReferenceUnavailable, captureBinding,
    resolveBinding, unavailableBindingSpec,
    legacyBinding, legacyBindingView, editBinding, comparisonValues,
)
from ..setup_mode_apply_refusal import ComponentStateRefusal

from ..display_transform import (
    DisplayTransform, display_rect_to_raw_rect, display_transform_from_properties,
)
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    StatefulComponentMixin,
)


@dataclass
class SettingsControllerParams:
    model: Any
    binning: Any
    frameMode: Any
    x0: Any
    y0: Any
    width: Any
    height: Any
    applyROI: Any
    newROI: Any
    abortROI: Any
    saveMode: Any
    deleteMode: Any
    allDetectorsFrame: Any


class SettingsController(ImConWidgetController, StatefulComponentMixin):
    """ Linked to SettingsWidget."""
    
    # StatefulComponentMixin attributes
    componentName = 'Settings'
    setupModeDisplayName = 'Detector'
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = 'detector_settings'
    setupModeApplyPriority = SetupModeApplyPriority.DETECTOR_SETTINGS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__logger = initLogger(self, tryInheritParent=True)
        # Frame presets: the register on this computer, and the setup's own
        # (inline) ones under the same names (roi_presets).
        self._roiPresets = RoiPresetStore.load(self._setupInfo, logger=self.__logger)
        self.settingAttr = False
        self.allParams = {}
        self._parametersNotInTree = set()   # (detector, parameter) already reported by _updateParamsFromDetector

        # Set while the widget is being refreshed FROM the detector, so the
        # param handlers below can tell a readback from a user edit. See
        # _writebackSuppressed().
        self._suppressWriteback = False

        if not self._master.detectorsManager.hasDevices():
            return

        # Set up detectors
        for dName, dManager in self._master.detectorsManager:
            if not dManager.forAcquisition:
                continue

            # Check if detector supports advanced property introspection
            supportsAdvancedProperties = hasattr(dManager, 'getAdvancedPropertyInfo')
            
            self._widget.addDetector(
                dName, dManager.model, dManager.parameters, dManager.actions,
                dManager.supportedBinnings, self._roiPresetsFor(dName, dManager),
                supportsAdvancedProperties=supportsAdvancedProperties
            )
            
            # If advanced properties are supported, connect refresh signal and populate
            if supportsAdvancedProperties:
                advancedWidget = self._widget.getAdvancedWidget(dName)
                if advancedWidget:
                    # Connect refresh signal
                    advancedWidget.sigRefreshClicked.connect(
                        lambda checked=False, name=dName: self.refreshAdvancedProperties(name)
                    )
                    # Connect property change signal
                    advancedWidget.sigPropertyChangeRequested.connect(
                        lambda propName, value, name=dName: self.applyAdvancedProperty(name, propName, value)
                    )
                    # Initial population
                    self.refreshAdvancedProperties(dName)

        self.roiAdded = False
        self.initParameters()

        execOnAll = self._master.detectorsManager.execOnAll
        execOnAll(lambda c: (self.updateParamsFromDetector(detector=c)),
                  condition=lambda c: c.forAcquisition)
        execOnAll(lambda c: (self.adjustFrame(detector=c)),
                  condition=lambda c: c.forAcquisition)
        execOnAll(lambda c: (self.updateFrame(detector=c)),
                  condition=lambda c: c.forAcquisition)
        execOnAll(lambda c: (self.updateFrameActionButtons(detector=c)),
                  condition=lambda c: c.forAcquisition)

        self.detectorSwitched(self._master.detectorsManager.getCurrentDetectorName())

        self.updateSharedAttrs()

        # Connect CommunicationChannel signals
        self._commChannel.sigDetectorSwitched.connect(self.detectorSwitched)
        self._commChannel.sharedAttrs.sigAttributeSet.connect(self.attrChanged)

        # A reconnect may replace a detector's backend with a different sensor
        # (mock <-> real, another model): re-read its geometry, limits and
        # parameters, or the next Apply writes the old frame back.
        self._deviceLifecycleListener = None
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

        # A recording holds its detectors' frame shape: lock their ROI and
        # binning controls while it runs (see _refreshRecordingLock).
        self._recordingLockTimer = None
        self._commChannel.sigRecordingStarted.connect(self._refreshRecordingLock)

        # Connect SettingsWidget signals
        self._widget.sigROIChanged.connect(self.ROIchanged)
        self._widget.sigDetectorChanged.connect(self.detectorSwitchClicked)
        self._widget.sigNextDetectorClicked.connect(self.detectorNextClicked)
        
        # Register for unified state persistence (canonical name)
        getWidgetStatePersistence().register('Settings', self)

    def _recordingDetectors(self):
        """ Detectors a running recording holds (its RECORDING lease). """
        leased = getattr(self._master.detectorsManager, 'leasedDetectorNames', None)
        if not callable(leased):
            return set()
        try:
            return set(leased({LeasePurpose.RECORDING}))
        except Exception:
            return set()

    def _frameChangeRefusal(self, detectorName):
        """ Why the ROI/binning of ``detectorName`` cannot change now, or None.

        A recording file holds one frame shape per detector: a new ROI or
        binning under a running recording cannot be written into it. """
        if detectorName in self._recordingDetectors():
            return (f'{detectorName} is being recorded; its ROI and binning '
                    f'cannot change until the recording ends.')
        return None

    def _refreshRecordingLock(self, *_):
        """ Disable the frame controls of the detectors a recording holds, and
        enable them again once it has let go. Polled while anything is locked:
        the lease is released after the recording's end is announced. """
        held = self._recordingDetectors()
        for detectorName, params in self.allParams.items():
            enabled = detectorName not in held
            for param in (params.binning, params.frameMode, params.x0, params.y0,
                          params.width, params.height, params.applyROI,
                          params.newROI, params.abortROI):
                param.setOpts(enabled=enabled)
        if held:
            timer = self.__dict__.get('_recordingLockTimer')
            if timer is None:
                timer = Timer(singleShot=True)
                timer.timeout.connect(self._refreshRecordingLock)
                self._recordingLockTimer = timer
            timer.start(500)

    def addROI(self):
        """ Adds the ROI to ImageWidget viewbox through the CommunicationChannel. """
        if not self.roiAdded:
            self._commChannel.sigAddItemToVb.emit(self._widget.getROIGraphicsItem())
            self.roiAdded = True

    def toggleROI(self, b, position=None, size=None):
        """ Show or hide ROI. """
        if b:
            self.addROI()
            self._widget.showROI(position, size)
        else:
            self._widget.hideROI()

    def initParameters(self):
        """ Take parameters from the detector Tree map. """
        for detectorName in self._master.detectorsManager.getAllDeviceNames():
            if self._master.detectorsManager[detectorName].forAcquisition:
                detectorTree = self._widget.trees[detectorName]
                framePar = detectorTree.p.param('Image frame')
                self.allParams[detectorName] = SettingsControllerParams(
                    model=detectorTree.p.param('Model'),
                    binning=framePar.param('Binning'),
                    frameMode=framePar.param('Mode'),
                    x0=framePar.param('X0'),
                    y0=framePar.param('Y0'),
                    width=framePar.param('Width'),
                    height=framePar.param('Height'),
                    applyROI=framePar.param('Apply'),
                    newROI=framePar.param('New ROI'),
                    abortROI=framePar.param('Abort ROI'),
                    saveMode=framePar.param('Save mode'),
                    deleteMode=framePar.param('Delete mode'),
                    allDetectorsFrame=framePar.param('Update all detectors')
                )

                params = self.allParams[detectorName]
                params.binning.sigValueChanged.connect(self.updateBinning)
                params.frameMode.sigValueChanged.connect(self.updateFrame)
                params.applyROI.sigActivated.connect(self.applyROIClicked)
                params.newROI.sigActivated.connect(self.updateFrame)
                params.abortROI.sigActivated.connect(self.abortROI)
                params.saveMode.sigActivated.connect(self.saveMode)
                params.deleteMode.sigActivated.connect(self.deleteMode)

                def syncFrameParamsWithoutUpdates(): self.syncFrameParams(False, False)
                params.x0.sigValueChanged.connect(syncFrameParamsWithoutUpdates)
                params.y0.sigValueChanged.connect(syncFrameParamsWithoutUpdates)
                params.width.sigValueChanged.connect(syncFrameParamsWithoutUpdates)
                params.height.sigValueChanged.connect(syncFrameParamsWithoutUpdates)
                params.allDetectorsFrame.sigValueChanged.connect(self.syncFrameParams)

        detectorsParameters = self._master.detectorsManager.execOnAll(
            lambda c: c.parameters, condition=lambda c: c.forAcquisition
        )
        for detectorName, detectorParameters in detectorsParameters.items():
            for parameterName, parameter in detectorParameters.items():
                paramInWidget = self._widget.trees[detectorName].p.param(parameter.group).param(
                    parameterName
                )
                paramInWidget.sigValueChanged.connect(
                    lambda _, value, detectorName=detectorName, parameterName=parameterName:
                    self.setDetectorParameter(detectorName, parameterName, value)
                )

        detectorsActions = self._master.detectorsManager.execOnAll(
            lambda c: c.actions, condition=lambda c: c.forAcquisition
        )
        for detectorName, detectorActions in detectorsActions.items():
            for actionName, action in detectorActions.items():
                paramInWidget = self._widget.trees[detectorName].p.param(action.group).param(
                    actionName
                )
                paramInWidget.sigActivated.connect(action.func)

    def adjustFrame(self, *, detector=None):
        """ Crop detector and adjust frame.

        Returns a list of ``(detectorName, error)`` for detectors that refused
        the ROI -- empty when everything applied. A refusal must not propagate:
        this runs from ``__init__``'s execOnAll, so an exception here would
        abort controller construction and take the whole application down with
        it. The frame fields are refreshed from hardware either way, so a
        refused ROI is visible rather than left displayed as if applied. """

        if detector is None:
            results = self.getDetectorManagerFrameExecFunc()(
                lambda c: self.adjustFrame(detector=c)
            )
            # execOnAll returns a dict of per-detector results; execOnCurrent
            # returns the single detector's result.
            if isinstance(results, dict):
                return [failure for result in results.values() for failure in (result or [])]
            return list(results or [])

        # Adjust frame
        params = self.allParams[detector.name]
        binning = int(params.binning.value())
        width = params.width.value()
        height = params.height.value()
        x0 = params.x0.value()
        y0 = params.y0.value()

        # Round to closest "divisable by 4" value.
        hpos = binning * x0
        vpos = binning * y0
        hsize = binning * width
        vsize = binning * height

        hmodulus = 4
        vmodulus = 4
        vpos = int(vmodulus * np.ceil(vpos / vmodulus))
        hpos = int(hmodulus * np.ceil(hpos / hmodulus))
        vsize = int(vmodulus * np.ceil(vsize / vmodulus))
        hsize = int(hmodulus * np.ceil(hsize / hmodulus))

        failures = []
        refusal = self._frameChangeRefusal(detector.name)
        if refusal is not None:
            self._logger.warning(refusal)
            failures.append((detector.name, refusal))
        else:
            try:
                detector.crop(hpos, vpos, hsize, vsize)
            except Exception as e:
                # The detector refused the ROI outright (as opposed to snapping
                # it to a hardware step, which crop() reports by returning
                # normally). Fall through: the refresh below then shows the
                # geometry the detector really has instead of the ROI that was
                # never applied.
                self._logger.error(f'Could not apply ROI to {detector.name}: {e}')
                failures.append((detector.name, str(e)))

        # Final shape values might differ from the user-specified one because of detector limitation
        # x128
        if detector.name == self._master.detectorsManager.getCurrentDetectorName():
            self._commChannel.sigAdjustFrame.emit(detector.shape)
            self._widget.hideROI()

        self.updateParamsFromDetector(detector=detector)
        self.updateSharedAttrs()
        # Cropping can change derived detector parameters (for example a
        # Hamamatsu camera's readout time).  Publish the refreshed detector
        # state just like an explicit parameter edit so all consumers can
        # update immediately, including non-current detectors.
        self._commChannel.sigDetectorParametersChanged.emit(str(detector.name))
        return failures

    def applyROIClicked(self, *_):
        """ Apply button. The user is watching this one, so a camera that
        refuses the ROI has to say so -- otherwise the frame fields just snap
        back to the previous geometry with no explanation. """

        failures = self.adjustFrame()
        if not failures:
            return

        guitools.showWarning(
            self._widget,
            'ROI not applied',
            'The camera did not accept the requested ROI:\n\n'
            + '\n'.join(f'• {name}: {error}' for name, error in failures)
            + '\n\nThe settings now show the ROI the camera is actually using.'
        )

    def ROIchanged(self):
        """ Update parameters according to ROI. """
        frameStart = self._master.detectorsManager.execOnCurrent(lambda c: c.frameStart)
        ROI = self._widget.getROIGraphicsItem()
        # ROI.position/.size are in DATA-PIXEL units: the ROI visual renders
        # aligned to the (pixel-size-scaled) image via setPixelScale, but its
        # own position/size/bounds stay in pixels -- the same contract every
        # other ROI consumer uses directly (BeadRec, AlignXY, AlignAverage).
        # No pixel-size division here anymore; dividing again would scale by
        # 1/pixelSize a second time.
        pos = [round(value) for value in ROI.position]
        size = [round(value) for value in ROI.size]

        # The ROI is drawn on the DISPLAYED image, which is the camera frame
        # rotated/flipped by the detector's display transform; frameStart and
        # the crop are in the frame the camera delivers. Map the rectangle
        # back, or with a flip the crop lands mirrored about the frame centre
        # (and with a quarter turn also with width and height swapped).
        x, y, width, height = display_rect_to_raw_rect(
            pos[0], pos[1], size[0], size[1],
            self._currentRawFrameShape(), self._currentDisplayTransform(),
        )

        currentParams = self.getCurrentParams()
        currentParams.x0.setValue(frameStart[0] + x)
        currentParams.y0.setValue(frameStart[1] + y)
        currentParams.width.setValue(width)
        currentParams.height.setValue(height)

    def _currentDisplayTransform(self) -> DisplayTransform:
        """ The display transform of the displayed detector, as ImageController
        applies it to the live image. """
        try:
            name = self._master.detectorsManager.getCurrentDetectorName()
            info = self._setupInfo.detectors.get(name)
            properties = getattr(info, 'managerProperties', None)
        except Exception:
            return DisplayTransform()
        if not isinstance(properties, Mapping):
            return DisplayTransform()
        return display_transform_from_properties(properties)

    def _currentRawFrameShape(self) -> Tuple[int, int]:
        """ (rows, columns) of the frame the displayed detector delivers. """
        shape = self._master.detectorsManager.execOnCurrent(lambda c: c.shape)
        return int(shape[1]), int(shape[0])

    def updateFrameActionButtons(self, *, detector=None):
        """ Shows the frame-related buttons appropriate for the current frame
        mode, and hides the others. """

        if detector is None:
            self.getDetectorManagerFrameExecFunc()(
                lambda c: self.updateFrameActionButtons(detector=c)
            )
            return

        params = self.allParams[detector.name]

        params.applyROI.hide()
        params.newROI.hide()
        params.abortROI.hide()
        params.saveMode.hide()
        params.deleteMode.hide()

        if params.frameMode.value() == 'Custom':
            params.applyROI.show()
            params.newROI.show()
            params.abortROI.show()
            params.saveMode.show()
        elif params.frameMode.value() != 'Full chip':
            params.deleteMode.show()

    def abortROI(self):
        """ Cancel and reset parameters of the ROI. """
        self.toggleROI(False)
        frameStart = self._master.detectorsManager.execOnCurrent(lambda c: c.frameStart)
        shapes = self._master.detectorsManager.execOnCurrent(lambda c: c.shape)

        currentParams = self.getCurrentParams()
        currentParams.x0.setValue(frameStart[0])
        currentParams.y0.setValue(frameStart[1])
        currentParams.width.setValue(shapes[0])
        currentParams.height.setValue(shapes[1])

    def saveMode(self):
        """ Save the current frame mode parameters to the mode list. """

        currentParams = self.getCurrentParams()
        x0, y0, width, height = (currentParams.x0.value(), currentParams.y0.value(),
                                 currentParams.width.value(), currentParams.height.value())

        name = guitools.askForTextInput(
            self._widget,
            'Add frame mode',
            f'Enter a name for this mode:\n(X0: {x0}; Y0: {y0}; Width: {width}; Height: {height})')

        if not name:  # No name provided
            return
        name = name.strip()
        refusal = RoiPresetStore.refusal(name)
        if refusal:
            self.__logger.warning(refusal)
            self._widget_message('Add frame mode', refusal)
            return

        detectorName = self._master.detectorsManager.getCurrentDetectorName()
        previous = self._roiPresets.get(name)
        if previous is not None and not guitools.askYesNoQuestion(
                self._widget,
                'Frame mode already exists',
                f'A frame mode with the name "{name}" already exists. Do you want to overwrite it?'):
            return

        # The register on this computer, never the setup: a saved frame mode
        # does not change the setup (roi_presets). A new one is for the camera
        # it was saved from; an overwritten one keeps whom it was for (a
        # setup's, or one for any camera, stays for any camera).
        if previous is None:
            detectors = [detectorName]
        elif previous.source == 'setup' or not previous.detectors:
            detectors = []
        else:
            detectors = sorted({*previous.detectors, detectorName})
        try:
            self._roiPresets.save(name, x0, y0, width, height, detectors=detectors)
        except (OSError, ValueError, RuntimeError) as error:
            self.__logger.error(f'Frame mode "{name}" was not saved: {error}')
            self._widget_message('Add frame mode', f'Frame mode "{name}" was not saved: {error}')
            return

        self._refreshFrameModeLists()
        # Update selected ROI in GUI
        with self._writebackSuppressed():
            self.getCurrentParams().frameMode.setValue(name)

    def _refreshFrameModeLists(self):
        """Each camera's frame-mode list as the presets now are. A camera whose
        mode is no longer offered shows Custom: its frame stays as it is."""
        for detectorName, params in self.allParams.items():
            try:
                manager = self._master.detectorsManager[detectorName]
            except Exception:
                manager = None
            names = list(self._roiPresetsFor(detectorName, manager))
            current = params.frameMode.value()
            with self._writebackSuppressed():
                params.frameMode.setLimits(['Full chip', *names, 'Custom'])
                self._showFrameMode(params, current)

    @staticmethod
    def _showFrameMode(params, name):
        """Show ``name`` as the frame mode, or Custom where this camera is not
        offered it (pyqtgraph would silently keep the old mode)."""
        offered = params.frameMode.opts.get('limits') or []
        params.frameMode.setValue(name if name in offered else 'Custom')

    def _roiPresetsFor(self, detectorName, detectorManager):
        """The frame presets offered for a camera: for it, and fitting its chip."""
        fullShape = getattr(detectorManager, 'fullShape', None)
        return {name: self._roiPresets.getFor(name, detectorName, fullShape)
                for name in self._roiPresets.namesFor(detectorName, fullShape)}

    def _widget_message(self, title, text):
        try:
            guitools.showWarning(self._widget, title, text)
        except Exception:
            pass

    def deleteMode(self):
        """ Delete the current frame mode from the mode list (if it's a saved
        custom ROI). """

        currentParams = self.getCurrentParams()
        modeToDelete = currentParams.frameMode.value()
        if modeToDelete in RESERVED:
            return                      # built-in modes are no preset

        inRegister = modeToDelete in self._roiPresets.register
        if inRegister:
            shadows = modeToDelete in self._roiPresets.inline
            question = (f'Delete the frame mode "{modeToDelete}" saved on this computer?' +
                        (' The setup\'s own mode of that name is offered again.' if shadows else ''))
        else:
            question = (f'Delete the frame mode "{modeToDelete}"? It is defined in the setup '
                        f'file, which is changed to remove it.')
        if not guitools.askYesNoQuestion(self._widget, 'Delete frame mode?', question):
            return

        # From the register alone; a mode only the setup holds (saved before
        # the register) is removed from the setup, as before.
        try:
            _fromRegister, fromSetup = self._roiPresets.remove(modeToDelete)
            if fromSetup:
                self._setupInfo.removeROI(modeToDelete)
                configfiletools.saveSetupInfo(configfiletools.loadOptions()[0], self._setupInfo,
                                              sections=['rois'])
        except (OSError, RuntimeError) as error:
            self.__logger.error(f'Frame mode "{modeToDelete}" was not deleted: {error}')
            self._widget_message('Delete frame mode', f'Frame mode "{modeToDelete}" was not '
                                                      f'deleted: {error}')
            return
        self._refreshFrameModeLists()

    def updateBinning(self):
        """ Update a new binning to the detector. """
        if self._suppressWriteback:
            return
        def setBinning(detector):
            refusal = self._frameChangeRefusal(detector.name)
            if refusal is None:
                detector.setBinning(int(self.allParams[detector.name].binning.value()))
                return
            self._logger.warning(refusal)
            # Show the binning the detector really has.
            with self._writebackSuppressed():
                self.allParams[detector.name].binning.setValue(detector.binning)

        self.getDetectorManagerFrameExecFunc()(setBinning)
        self.updateSharedAttrs()

    @contextlib.contextmanager
    def _writebackSuppressed(self):
        """ Write the widget without letting it write back to hardware.

        A pyqtgraph param emits "user intent" regardless of who set it, so a
        plain readback re-enters setDetectorParameter/updateBinning/updateFrame
        and pushes values back at the detector -- often the *displayed* one
        rather than the one being read back.

        The obvious defence, ``param.setValue(v, blockSignal=True)``, is wrong:
        in pyqtgraph >= 0.14 ``blockSignal`` suppresses ``sigValueChanged``, and
        that signal is also what tells the tree item to repaint. Blocking it
        leaves the parameter holding the new value while the spinbox on screen
        still shows the old one -- the widget then misreports the hardware, and
        the next edit pushes the stale number it is displaying back into the
        detector. Suppress our own handlers instead and let the view update. """

        previous = self._suppressWriteback
        self._suppressWriteback = True
        try:
            yield
        finally:
            self._suppressWriteback = previous

    def closeEvent(self):
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        listener = self.__dict__.get('_deviceLifecycleListener')
        if lifecycleService is not None and listener is not None:
            lifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None
        parent = getattr(super(), 'closeEvent', None)
        return parent() if callable(parent) else None

    def _deviceLifecycleChanged(self, result):
        """Lifecycle listener -- runs on the reconnecting thread."""
        names = tuple(
            device_id.name
            for device_id in getattr(result, 'affected_device_ids', ())
            if getattr(device_id, 'kind', None) == 'detector'
        )
        if names:
            self._invokeOnControllerThreadIfNeeded(
                lambda: self._refreshReconnectedDetectors(names)
            )

    def _refreshReconnectedDetectors(self, names):
        current = self._master.detectorsManager.getCurrentDetectorName()
        for name in names:
            if name not in self.allParams:
                continue
            detector = self._master.detectorsManager[name]
            self._widget.updateDetectorLabel(name, detector.model)
            # Pure readback: nothing travels back to the new backend.
            self.updateParamsFromDetector(detector=detector, blockSignals=True)
            if name == current:
                self._commChannel.sigAdjustFrame.emit(detector.shape)
        self.updateSharedAttrs()

    def updateParamsFromDetector(self, *, detector, blockSignals=False):
        """ Update the parameter values from the detector.

        This is a pure readback: the widget is a view of the detector's actual
        state. Pass ``blockSignals=True`` when the caller has already configured
        the detector itself (state restore), so the readback does not travel
        back to hardware -- see _writebackSuppressed(). """

        if blockSignals:
            with self._writebackSuppressed():
                self._updateParamsFromDetector(detector)
        else:
            self._updateParamsFromDetector(detector)

    @staticmethod
    def _findParameterInTree(tree, group, name):
        """The tree's row ``group`` / ``name``, or ``None`` if the tree has no such group or row."""
        try:
            return tree.p.param(group).param(name)
        except KeyError:
            return None

    def _updateParamsFromDetector(self, detector):
        params = self.allParams[detector.name]

        def setValue(param, value):
            param.setValue(value)

        # Detector parameters
        tree = self._widget.trees[detector.name]
        withoutRow = []
        for parameterName, parameter in detector.parameters.items():
            paramInWidget = self._findParameterInTree(tree, parameter.group, parameterName)
            if paramInWidget is None:
                withoutRow.append(parameterName)
                continue
            if isinstance(parameter, DetectorListParameter):
                # A list parameter's options can grow after the tree was built (a recovered
                # camera gains the values of its properties): the combo follows the detector.
                self._refreshListOptions(paramInWidget, parameter.options)
            setValue(paramInWidget, parameter.value)
            if parameter.editable and tree.writable and paramInWidget.readonly():
                # A read-only placeholder the detector declared before it could be edited (the
                # exposure of a camera that was not connected at start-up) is editable now.
                paramInWidget.setReadonly(False)
        if withoutRow:
            # The tree is built once, from the parameters the detector had at start-up. A detector
            # that gained parameters since (a camera whose hub was down at start-up and was adopted
            # later) has some the tree has no row for: they show after the next start-up. Raising
            # here would stop the refresh of everything else.
            new = [name for name in withoutRow if (detector.name, name) not in self._parametersNotInTree]
            if new:
                self._parametersNotInTree.update((detector.name, name) for name in new)
                self.__logger.warning(
                    f'Detector "{detector.name}" has {len(new)} parameter(s) with no row in the Settings panel, '
                    f'which was built before the detector had them (they appear after ImSwitch2 is '
                    f'restarted): {", ".join(new)}')

        # Frame. The binning combo offers the detector's CURRENT supported binnings: a camera
        # that was absent at start-up is built with a placeholder list and gets the real one
        # when it is adopted, and the value shown is the one the detector reports.
        self._refreshListOptions(params.binning, detector.supportedBinnings)
        setValue(params.binning, detector.binning)
        frameStart = detector.frameStart
        shape = detector.shape
        fullShape = detector.fullShape
        setValue(params.x0, frameStart[0])
        setValue(params.y0, frameStart[1])
        setValue(params.width, shape[0])
        params.width.setLimits((1, fullShape[0]))
        setValue(params.height, shape[1])
        params.height.setLimits((1, fullShape[1]))

        # Model
        setValue(params.model, detector.model)

    def _refreshListOptions(self, param, options):
        """Make the combo box of the list parameter ``param`` offer ``options``; nothing happens if it already does.

        The tree is not rebuilt, only the items change. ``setLimits`` moves the current
        value to the first option when the old one is no longer offered, which would be
        written back to the detector as if the user had chosen it, so the write-back is
        suppressed; the caller sets the detector's value right after.
        """
        options = list(options)
        # What the combo was built from is the parameter's own mapping, NOT ``opts['limits']``: the tree
        # was handed the detector's list object itself, which a detector may grow in place (the Micro-Manager
        # camera does when it is adopted), so the limits would always look up to date.
        if list(param.reverse[0]) == options:
            return
        # The stored limits may be the detector's own list, already changed in place: pyqtgraph skips
        # (and does not tell the combo) a limits change that compares equal to what is stored.
        param.opts['limits'] = list(param.reverse[0])
        with self._writebackSuppressed():
            param.setLimits(options)

    def _applyFrameModeFieldState(self, detector):
        """ Make the ROI fields editable only in 'Custom' mode, for the given
        detector's own frame mode. Split out of updateFrame so programmatic
        callers can get the field state right without starting an interactive
        ROI session. """

        params = self.allParams[detector.name]
        customFrame = params.frameMode.value() == 'Custom'

        for field in (params.x0, params.y0, params.width, params.height):
            field.setWritable(customFrame)
            # Call .show() to prevent view alignment issues
            field.show()

    def updateFrame(self, *, detector=None):
        """ Change the image frame size and position in the sensor. """

        if self._suppressWriteback:
            # A readback wrote the frame mode; the caller applies the field
            # state and button visibility itself. Starting an interactive ROI
            # session here would overwrite the geometry just read back.
            return

        if detector is None:
            self.getDetectorManagerFrameExecFunc()(lambda c: self.updateFrame(detector=c))
            return

        params = self.allParams[detector.name]
        # The frame mode of the detector being operated on -- NOT the displayed
        # one. Reading getCurrentParams() here made every programmatic caller
        # (__init__'s execOnAll, setDetectorROI, state restore) apply the
        # current detector's mode to whichever detector was passed in.
        frameMode = params.frameMode.value()
        customFrame = frameMode == 'Custom'

        self._applyFrameModeFieldState(detector)

        if customFrame:
            # The ROI overlay lives on the displayed image and ROIchanged()
            # writes through getCurrentParams(), so starting an interactive ROI
            # session for a detector that isn't displayed would overwrite the
            # *current* detector's frame fields. Leave the existing values be.
            if detector.name == self._master.detectorsManager.getCurrentDetectorName():
                ROIsize = (64, 64)
                ROIcenter = self._commChannel.getCenterViewbox()

                ROIpos = (ROIcenter[0] - 0.5 * ROIsize[0],
                          ROIcenter[1] - 0.5 * ROIsize[1])

                self.toggleROI(True, ROIpos, ROIsize)
                self.ROIchanged()

        else:
            if frameMode == 'Full chip':
                fullChipShape = detector.fullShape
                params.x0.setValue(0)
                params.y0.setValue(0)
                params.width.setValue(fullChipShape[0])
                params.height.setValue(fullChipShape[1])
            else:
                roiInfo = self._roiPresets.getFor(frameMode, detector.name,
                                                  getattr(detector, 'fullShape', None))
                if roiInfo is None:
                    self.__logger.warning(f'Frame mode "{frameMode}" is not offered for '
                                          f'{detector.name}; its frame is left as it is.')
                    return
                params.x0.setValue(roiInfo.x)
                params.y0.setValue(roiInfo.y)
                params.width.setValue(roiInfo.w)
                params.height.setValue(roiInfo.h)

            self.adjustFrame(detector=detector)

        self.syncFrameParams(doAdjustFrame=False)

    def detectorSwitched(self, newDetectorName, _=None):
        """ Called when the user switches to another detector. """
        self._widget.setDisplayedDetector(newDetectorName)
        self._widget.setImageFrameVisible(self._master.detectorsManager[newDetectorName].croppable)
        newDetectorShape = self._master.detectorsManager[newDetectorName].shape
        self._commChannel.sigAdjustFrame.emit(newDetectorShape)

    def detectorSwitchClicked(self, detectorName):
        """ Changes the current detector to the selected detector. """
        self._master.detectorsManager.setCurrentDetector(detectorName)

    def detectorNextClicked(self):
        """ Changes the current detector to the next detector. """
        self._widget.selectNextDetector()

    def syncFrameParams(self, doAdjustFrame=True, doUpdateFrameActionButtons=True):
        if self._suppressWriteback:
            # Readback of one detector's frame; copying it across every
            # detector is the opposite of reading hardware back.
            return
        currentParams = self.getCurrentParams()
        shouldSync = currentParams.allDetectorsFrame.value()

        for params in self.allParams.values():
            params.allDetectorsFrame.setValue(shouldSync)
            if shouldSync:
                self._showFrameMode(params, currentParams.frameMode.value())
                params.x0.setValue(currentParams.x0.value())
                params.y0.setValue(currentParams.y0.value())
                params.width.setValue(currentParams.width.value())
                params.height.setValue(currentParams.height.value())

        if shouldSync and doAdjustFrame:
            self.adjustFrame()

        if doUpdateFrameActionButtons:
            self.updateFrameActionButtons()

    def getCurrentParams(self):
        return self.allParams[self._master.detectorsManager.getCurrentDetectorName()]

    def getDetectorManagerFrameExecFunc(self):
        """ Returns the detector manager exec function that should be used for
        frame-related changes. """
        currentParams = self.getCurrentParams()
        detectorsManager = self._master.detectorsManager
        return (detectorsManager.execOnAll if currentParams.allDetectorsFrame.value()
                else detectorsManager.execOnCurrent)

    def attrChanged(self, key, value):
        if self.settingAttr or len(key) < 3 or key[0] != _attrCategory:
            return

        detectorName = key[1]
        if len(key) == 3 and key[2] in (_binningAttr, _ROIAttr):
            refusal = self._frameChangeRefusal(detectorName)
            if refusal is not None:
                self._logger.warning(f'{key[2]} not applied: {refusal}')
                return
        if len(key) == 3:
            if key[2] == _binningAttr:
                self.setDetectorBinning(detectorName, value)
            elif key[2] == _ROIAttr:
                self.setDetectorROI(detectorName, (value[0], value[1]), (value[2], value[3]))
        if len(key) == 4:
            if key[2] == _detectorParameterSubCategory:
                self.setDetectorParameter(detectorName, key[3], value)

    def setSharedAttr(self, detectorName, attr, value, *, isDetectorParameter=False):
        self.settingAttr = True
        try:
            if not isDetectorParameter:
                key = (_attrCategory, detectorName, attr)
            else:
                key = (_attrCategory, detectorName, _detectorParameterSubCategory, attr)
            self._commChannel.sharedAttrs[key] = value
        finally:
            self.settingAttr = False

    def updateSharedAttrs(self):
        for dName, dManager in self._master.detectorsManager:
            self.setSharedAttr(dName, _modelAttr, dManager.model)
            self.setSharedAttr(dName, _pixelSizeAttr, dManager.pixelSizeUm)
            self.setSharedAttr(dName, _binningAttr, dManager.binning)
            self.setSharedAttr(dName, _ROIAttr, [*dManager.frameStart, *dManager.shape])
            for attr, value in (getattr(dManager, 'recordingAttributes', None) or {}).items():
                self.setSharedAttr(dName, attr, value)

            for parameterName, parameter in dManager.parameters.items():
                self.setSharedAttr(dName, parameterName, parameter.value, isDetectorParameter=True)

    @APIExport()
    def getDetectorNames(self) -> List[str]:
        """ Returns the device names of all detectors. These device names can
        be passed to other detector-related functions. """
        return self._master.detectorsManager.getAllDeviceNames()

    @APIExport(runOnUIThread=True)
    def getDetectorParameter(self, detectorName: str, parameterName: str) -> Any:
        """ Returns the value of the specified detector-specific parameter, in
        the parameter's own units -- the value the Settings widget shows.
        Parameter names and units differ from detector to detector;
        getDetectorParameters lists them. Raises AttributeError for a name
        the detector does not have. """
        return self._getDetectorParameterObj(detectorName, parameterName).value

    @APIExport()
    def getDetectorLatestFrame(self, detectorName: str) -> np.ndarray:
        """ Returns a copy of the latest image the specified detector
        produced -- after a point scan, the scan image (what the live view
        shows for it). A script compares two detectors' images with it
        (tutorial timetagger/09). """
        detector = self._master.detectorsManager[detectorName]
        return np.array(detector.getLatestFrameShared(), copy=True)

    @APIExport(runOnUIThread=True)
    def getDetectorParameters(self, detectorName: str) -> Dict[str, Dict[str, Any]]:
        """ Returns all detector-specific parameters of the specified detector
        as {parameter name: {'value', 'units', 'editable', 'options',
        'configOwned'}}. 'units' is None for a parameter that picks from a list
        of 'options', and 'options' is None for a numerical one. Only an
        editable parameter can be changed with setDetectorParameter.
        'configOwned' is True for a calibration the setup file declares (the
        camera pixel size): the setup file owns it, not an acquisition. """
        detector = self._master.detectorsManager.getDevice(detectorName)
        configOwned = getattr(detector, 'configOwnedParameters', frozenset())
        return {
            name: {
                'value': parameter.value,
                'units': getattr(parameter, 'valueUnits', None),
                'editable': parameter.editable,
                'options': (list(parameter.options) if hasattr(parameter, 'options')
                            else None),
                'configOwned': name in configOwned,
            }
            for name, parameter in detector.parameters.items()
        }

    def _getDetectorParameterObj(self, detectorName, parameterName):
        parameters = self._master.detectorsManager.getDevice(detectorName).parameters
        if parameterName not in parameters:
            raise AttributeError(
                f'Detector "{detectorName}" has no parameter "{parameterName}";'
                f' its parameters are {", ".join(repr(name) for name in parameters)}'
            )
        return parameters[parameterName]

    @APIExport()
    def getDetectorPixelSize(self, detectorName: str) -> List[float]:
        """ Returns the size of the detector's pixels in the sample, in µm,
        as ``[Z, Y, X]``: for a camera its pixel size setting, for a
        scan-driven detector (APD, PMT, ...) the scan's step. ``Z`` is 1
        when nothing steps it. """
        return [float(v) for v in self._master.detectorsManager[detectorName].pixelSizeUm]

    @APIExport(runOnUIThread=True)
    def setDetectorBinning(self, detectorName: str, binning: int) -> None:
        """ Sets binning value for the specified detector. Raises
        RuntimeError while a recording of that detector is running. """
        refusal = self._frameChangeRefusal(detectorName)
        if refusal is not None:
            raise RuntimeError(refusal)
        self.allParams[detectorName].binning.setValue(binning)
        self._master.detectorsManager[detectorName].setBinning(binning)

    @APIExport(runOnUIThread=True)
    def setDetectorROI(self, detectorName: str, frameStart: Tuple[int, int],
                       shape: Tuple[int, int]) -> None:
        """ Sets the ROI for the specified detector. frameStart is a tuple
        (x0, y0) and shape is a tuple (width, height). Raises RuntimeError
        while a recording of that detector is running. """

        refusal = self._frameChangeRefusal(detectorName)
        if refusal is not None:
            raise RuntimeError(refusal)
        self.applyDetectorFrame(detectorName, frameStart, shape)

    def applyDetectorFrame(self, detectorName, frameStart, shape):
        """ The ROI path of :meth:`setDetectorROI` without its refusal for a
        recording, returning what adjustFrame returns: a list of
        ``(detectorName, error)`` for a camera that refused the ROI (empty
        when it applied). For callers that report the refusal themselves, such
        as the right-click ROI action. """
        detector = self._master.detectorsManager[detectorName]
        params = self.allParams[detectorName]

        # Set the mode without going through updateFrame: its 'Custom' branch
        # opens an interactive 64x64 ROI overlay whose geometry is written
        # straight back over the caller-supplied frame -- and, for a detector
        # that isn't the displayed one, over the *current* detector's fields.
        with self._writebackSuppressed():
            params.frameMode.setValue('Custom')
        self._applyFrameModeFieldState(detector)
        self.updateFrameActionButtons(detector=detector)

        params.x0.setValue(frameStart[0])
        params.y0.setValue(frameStart[1])
        params.width.setValue(shape[0])
        params.height.setValue(shape[1])
        return self.adjustFrame(detector=detector)

    @APIExport(runOnUIThread=True)
    def setDetectorParameter(self, detectorName: str, parameterName: str, value: Any) -> None:
        """ Sets the specified detector-specific parameter to the specified
        value. Raises ValueError for an exposure that is not a positive,
        finite number. """

        if parameterName == 'exposure':
            try:
                valid = math.isfinite(float(value)) and float(value) > 0
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise ValueError(f'The exposure must be a positive number, not {value!r}.')

        if self._suppressWriteback:
            return

        if (parameterName in ['Trigger source'] and
                self.getCurrentParams().allDetectorsFrame.value()):
            # Special case for certain parameters that will follow the "update all detectors" option
            execFunc = self._master.detectorsManager.execOnAll
        else:
            def execFunc(f): self._master.detectorsManager.execOn(detectorName, f)

        execFunc(
            lambda c: (c.setParameter(parameterName, value) and
                       self.updateParamsFromDetector(detector=c))
        )
        self.updateSharedAttrs()
        self._commChannel.sigDetectorParametersChanged.emit(str(detectorName))

    def setDetectorParameterExact(
        self, detectorName: str, parameterName: str, value: Any
    ) -> None:
        """Set one detector parameter without the UI's "update all" policy.

        Workflow/orchestration code must target the detector it resolved from
        its own acquisition profile. In particular, changing a camera trigger
        must not unexpectedly fan out because the Settings widget happens to
        have "Update all detectors" checked.
        """
        detector = self._master.detectorsManager[detectorName]
        if parameterName not in detector.parameters:
            raise ValueError(
                f'Detector "{detectorName}" has no parameter "{parameterName}".'
            )
        detector.setParameter(parameterName, value)
        # The hardware manager is authoritative; make the Settings widget show
        # the value it actually accepted without writing it straight back.
        self.updateParamsFromDetector(detector=detector, blockSignals=True)
        self.updateSharedAttrs()
        self._commChannel.sigDetectorParametersChanged.emit(str(detectorName))

    def getDetectorTriggerSetting(self, detectorName: str) -> Tuple[str, Any]:
        """Return the detector's trigger parameter name and exact current value."""
        detector = self._master.detectorsManager[detectorName]
        parameterName, _internal, _external = self._detectorTriggerSpec(detector)
        return parameterName, detector.parameters[parameterName].value

    def setDetectorTriggerMode(self, detectorName: str, mode: str) -> None:
        """Set a semantic camera trigger mode on exactly one detector.

        Supported semantic modes are ``internal`` (free-running/software) and
        ``external_frame`` (one exposure per external frame trigger). The
        mapping intentionally lives next to detector Settings rather than in a
        scan widget, because camera families expose different parameter names.
        """
        detector = self._master.detectorsManager[detectorName]
        parameterName, internalValue, externalFrameValue = self._detectorTriggerSpec(detector)
        mode = str(mode).strip().lower()
        if mode == 'internal':
            value = internalValue
        elif mode == 'external_frame':
            value = externalFrameValue
        else:
            raise ValueError(f'Unknown detector trigger mode {mode!r}.')
        self.setDetectorParameterExact(detectorName, parameterName, value)

    @staticmethod
    def _detectorTriggerSpec(detector):
        """Return ``(parameter, internal, external-frame)`` for one camera."""
        parameters = getattr(detector, 'parameters', {})
        if 'Trigger source' in parameters:
            return (
                'Trigger source',
                'Internal trigger',
                'External "frame-trigger"',
            )
        if 'Operation Mode' in parameters:
            return ('Operation Mode', 'Software', 'Hardware')
        raise ValueError(
            f'Detector "{getattr(detector, "name", "?")}" does not expose a '
            'supported internal/external-frame trigger control.'
        )
    
    def refreshAdvancedProperties(self, detectorName):
        """
        Refresh advanced properties for a detector.
        
        Queries the detector manager for advanced property information and
        updates the advanced properties widget display.
        
        Args:
            detectorName: Name of the detector to refresh
        """
        try:
            # Get the detector manager
            detectorManager = self._master.detectorsManager[detectorName]
            
            # Get the advanced widget
            advancedWidget = self._widget.getAdvancedWidget(detectorName)
            if not advancedWidget:
                return
            
            # Check if manager has the method (should be true if we got here, but be safe)
            if not hasattr(detectorManager, 'getAdvancedPropertyInfo'):
                advancedWidget.showMessage(
                    'Advanced properties not supported for this detector.'
                )
                return
            
            # Get properties from manager
            properties = detectorManager.getAdvancedPropertyInfo()
            
            # Display properties in widget
            if properties:
                advancedWidget.setProperties(properties)
                self._logger.info(
                    f'Refreshed {len(properties)} advanced properties for {detectorName}'
                )
            else:
                advancedWidget.showMessage(
                    'No advanced properties available or failed to query properties.'
                )
                self._logger.warning(
                    f'No advanced properties returned for {detectorName}'
                )
        
        except Exception as e:
            self._logger.error(
                f'Failed to refresh advanced properties for {detectorName}: {e}'
            )
            advancedWidget = self._widget.getAdvancedWidget(detectorName)
            if advancedWidget:
                advancedWidget.showMessage(
                    f'Error querying properties: {str(e)}'
                )
    
    def applyAdvancedProperty(self, detectorName, propertyName, value):
        """
        Apply a change to an advanced camera property.
        
        This method is called when the user clicks Apply on a property in the
        Advanced Properties tab. It calls the detector manager's setAdvancedProperty
        method, logs the result, and refreshes the displayed value.
        
        Args:
            detectorName: Name of the detector
            propertyName: Name of the property to change
            value: New value for the property
        """
        try:
            # Get the detector manager
            detectorManager = self._master.detectorsManager[detectorName]
            
            # Check if manager has the setAdvancedProperty method
            if not hasattr(detectorManager, 'setAdvancedProperty'):
                self._logger.error(
                    f'Detector {detectorName} does not support setting advanced properties'
                )
                return
            
            # Log the change attempt
            self._logger.info(
                f'User requesting to change {propertyName} to {value} for {detectorName}'
            )
            
            # Call the manager's setAdvancedProperty method
            result = detectorManager.setAdvancedProperty(propertyName, value)
            
            # Handle the result
            if result.get('success'):
                actual_value = result.get('value')
                self._logger.info(
                    f'Successfully set {propertyName} to {actual_value} for {detectorName}'
                )
                
                # Refresh properties to show the updated value
                self.refreshAdvancedProperties(detectorName)
                
                # TODO: Could add a status message in the UI here if desired
                
            else:
                error_msg = result.get('error', 'Unknown error')
                self._logger.error(
                    f'Failed to set {propertyName} to {value} for {detectorName}: {error_msg}'
                )
                
                # TODO: Could show error dialog or status message in UI
        
        except Exception as e:
            self._logger.error(
                f'Exception while setting {propertyName} to {value} for {detectorName}: {e}'
            )
            import traceback
            traceback.print_exc()

    # Unified State Persistence Interface (StatefulComponentMixin)
    
    def getComponentState(self) -> dict:
        """Snapshot current detector settings for both startup and setup modes.

        Returns detector ROI/binning/frame-mode/parameters for forAcquisition detectors only.
        Does NOT include acquisition state (running/stopped) for safety.

        Payload shape (canonical):
        {
            'detectors': {
                detectorName: {
                    'binning': int,
                    'frame_mode': str,
                    'x0': int,
                    'y0': int,
                    'width': int,
                    'height': int,
                    'parameters': {paramName: value}
                }
            }
        }

        ROI, binning and parameters are read from the DETECTOR, not from the
        widget: the widget is a view of hardware, and applyComponentState feeds
        these values straight back to ``crop``/``setBinning``/``setParameter``.
        Snapshotting the widget instead would persist ROI edits the user typed
        but never applied, and would mix widget and sensor coordinate
        conventions across the save/restore round trip. ``frame_mode`` has no
        hardware counterpart and necessarily comes from the widget.

        Read-only parameters (e.g. 'Real exposure time', 'Readout time') are
        camera-reported readings, not settings, so they are not persisted --
        they are refreshed from hardware on restore.

        Parameters the setup file owns (``detector.configOwnedParameters``, i.e.
        the camera pixel size when ``cameraPixelSizeUm`` is configured) are not
        persisted either. They are optical calibration declared in the config,
        so the config must win on every boot; snapshotting them makes editing
        the setup file a no-op until the state file is deleted by hand.

        This shape differs from the legacy SetupModesController summarizer
        (which expected roiMode/roi tuple); describeComponentState adapts to this shape.

        Returns:
            JSON-serializable dict per schema above
        """
        state = {'detectors': {}}
        
        try:
            for detectorName in self._master.detectorsManager.getAllDeviceNames():
                detector = self._master.detectorsManager[detectorName]
                if not detector.forAcquisition:
                    continue
                
                try:
                    params = self.allParams.get(detectorName)
                    if not params:
                        continue

                    frameStart = detector.frameStart
                    shape = detector.shape
                    detector_state = {
                        'binning': detector.binning,
                        'frame_mode': params.frameMode.value() if hasattr(params.frameMode, 'value') else None,
                        'x0': frameStart[0],
                        'y0': frameStart[1],
                        'width': shape[0],
                        'height': shape[1],
                        'parameters': {}
                    }

                    # Get editable detector-specific parameters (exposure, gain, etc.)
                    configOwned = getattr(detector, 'configOwnedParameters', frozenset())
                    if hasattr(detector, 'parameters'):
                        for paramName, parameter in detector.parameters.items():
                            if not getattr(parameter, 'editable', True):
                                continue
                            if paramName in configOwned:
                                continue
                            try:
                                detector_state['parameters'][paramName] = parameter.value
                            except Exception as e:
                                self._logger.debug(
                                    f'Could not save parameter {paramName} for {detectorName}: {e}'
                                )

                    state['detectors'][detectorName] = detector_state

                except Exception as e:
                    self._logger.warning(
                        f'Failed to save state for detector {detectorName}: {e}'
                    )
        
        except Exception as e:
            self._logger.error(f'Failed to save detector settings state: {e}')
        
        return state
    
    # A Setup Mode owns one semantic ROI item per camera. Unlike startup state,
    # it never treats the displayed frame-mode label as a separate command.
    _ROI_GEOMETRY_KEYS = ('x0', 'y0', 'width', 'height')

    @classmethod
    def _roiCoordinates(cls, detectorState):
        coordinates = [detectorState.get(key) for key in cls._ROI_GEOMETRY_KEYS]
        return ([int(value) for value in coordinates]
                if all(value is not None for value in coordinates) else None)

    def _roiPresetNames(self, detector=None):
        if detector is None:
            return ['Full chip', *sorted(str(name) for name in self._roiPresets.all())]
        return ['Full chip', *self._roiPresets.namesFor(
            detector.name, getattr(detector, 'fullShape', None))]

    def _roiBindingForCapture(self, detectorName, captured, previous=None, options=None):
        coords = self._roiCoordinates(captured)
        prior = (previous or {}).get('roi_source')
        if prior is not None:
            prior = self._canonicalROI(prior)
        kind = (options or {}).get('kind', prior['kind'] if prior else 'fixed')
        if coords is None and kind != 'follow':
            if options and prior is not None and prior['kind'] == 'follow':
                raise ValueError(f'Current ROI for {detectorName} is unavailable')
            return None
        detector = self._master.detectorsManager[detectorName]
        return captureBinding(coords, self._roiSpec(detector, captured.get('binning')),
                              previousBinding=prior, **(options or {}))

    @staticmethod
    def _canonicalROI(source):
        return legacyBinding(source, valueKey='coordinates', referenceKey='preset')

    def _roiSpec(self, detector, binning=None):
        def reference(name):
            if name == 'Full chip':
                return [0, 0, *detector.fullShape]
            definition = self._roiPresets.getFor(name, detector.name,
                                                 getattr(detector, 'fullShape', None))
            if definition is None:
                raise ReferenceUnavailable(f'ROI preset "{name}" is unavailable')
            factor = int(binning if binning is not None else detector.binning)
            return [int(4 * np.ceil(factor * value / 4)) for value in
                    (definition.x, definition.y, definition.w, definition.h)]

        def normalize(roi):
            if (not isinstance(roi, (list, tuple)) or len(roi) != 4 or
                    any(isinstance(v, bool) or not isinstance(v, (int, float, np.integer))
                        or not np.isfinite(v) or int(v) != v for v in roi)):
                raise ValueError('ROI requires four finite integer coordinates')
            x, y, width, height = [int(value) for value in roi]
            fullWidth, fullHeight = map(int, detector.fullShape)
            if x < 0 or y < 0 or width <= 0 or height <= 0 or \
                    x + width > fullWidth or y + height > fullHeight:
                raise ValueError(f'ROI ({x}, {y}, {width}, {height}) is outside '
                                 f'{detector.name} sensor ({fullWidth} x {fullHeight})')
            return [x, y, width, height]
        return BindingSpec(reference, normalize)

    def _resolveROI(self, detector, roiSource, *, binning=None):
        binding = self._canonicalROI(roiSource)
        effective = resolveBinding(binding, self._roiSpec(detector, binning))
        if not effective.available:
            raise ValueError(effective.reason)
        mode = (binding['reference'] if binding['kind'] == 'follow' and not effective.warnings
                else 'Custom')
        return effective.value, mode, list(effective.warnings)

    def prepareSetupModeState(
        self, fullState: dict, *, captureOptions=None, previousState=None, _selectedItems=None
    ) -> dict:
        """Save a semantic ROI binding; leave startup snapshots unchanged."""
        state = copy.deepcopy(fullState or {})
        previousDetectors = (previousState or {}).get('detectors') or {}
        for name, cameraState in (state.get('detectors') or {}).items():
            if not isinstance(cameraState, dict):
                continue
            detector = self._master.detectorsManager[name]
            source = (self._roiBindingForCapture(
                name, cameraState, previousDetectors.get(name),
                (captureOptions or {}).get("bindings", {}).get(f"detector/{name}/roi"),
            ) if (getattr(detector, 'croppable', False) and
                  (_selectedItems is None or f'detector/{name}/roi' in _selectedItems)) else None)
            for key in (*self._ROI_GEOMETRY_KEYS, 'frame_mode'):
                cameraState.pop(key, None)
            if source is not None:
                cameraState['roi_source'] = source
        try:
            state['currentDetector'] = self._master.detectorsManager.getCurrentDetectorName()
        except Exception:
            pass
        return state

    def prepareScopedSetupModeState(self, fullState, *, captureOptions=None,
                                    previousState=None, selectedItems=None):
        state = self.prepareSetupModeState(fullState, captureOptions=captureOptions,
            previousState=previousState, _selectedItems=selectedItems)
        if selectedItems is not None:
            state = self.selectSetupModeStateItems(state, selectedItems=selectedItems)
        return state, []

    @staticmethod
    def upgradeSetupModeUpdateScope(scope):
        """Retire the old stand-alone frame_mode item on explicit Update.

        This is not an automatic on-load migration. The Manager's Update
        operation rewrites the preset once the group permits the ROI item.
        """
        if (scope or {}).get('kind') != 'items':
            return copy.deepcopy(scope)
        selected = []
        for item in scope.get('items') or []:
            if item.startswith('detector/') and item.endswith('/frame_mode'):
                item = item[:-len('/frame_mode')] + '/roi'
            if item not in selected:
                selected.append(item)
        return {'kind': 'items', 'items': selected}

    def getSetupModeStateItems(self):
        detector_choices = [
            {'label': str(name), 'value': str(name)}
            for name in self._master.detectorsManager.getAllDeviceNames()
        ]
        items = [SetupModeStateItemSpec(
            id='current_detector', label='Current detector',
            section='Detector selection',
            description='Detector selected as the current ImSwitch detector.',
            editor={'kind': 'enum', 'choices': detector_choices},
        )]
        for detectorName in self._master.detectorsManager.getAllDeviceNames():
            detector = self._master.detectorsManager[detectorName]
            if not getattr(detector, 'forAcquisition', False):
                continue
            presetChoices = [{'label': name, 'value': name}
                             for name in self._roiPresetNames(detector)]
            section = str(detectorName)
            if getattr(detector, 'croppable', False):
                items.append(SetupModeStateItemSpec(
                    id=f'detector/{detectorName}/roi',
                    label='ROI', section=section,
                    description=f'Fixed ROI or Follow preset for "{detectorName}".',
                    editor={'kind': 'roi', 'binding': True, 'choices': presetChoices,
                            'fullShape': list(detector.fullShape)},
                ))
            items.append(SetupModeStateItemSpec(
                id=f'detector/{detectorName}/binning',
                label='Binning', section=section,
                description=f'Binning of detector "{detectorName}".',
            ))
            configOwned = getattr(detector, 'configOwnedParameters', frozenset())
            for parameterName, parameter in getattr(detector, 'parameters', {}).items():
                if not getattr(parameter, 'editable', True) or parameterName in configOwned:
                    continue
                items.append(SetupModeStateItemSpec(
                    id=f'detector/{detectorName}/parameter/{parameterName}',
                    label=str(parameterName), section=section,
                    description=f'Detector parameter "{parameterName}".',
                ))
        return items

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        source = state or {}
        values = {}
        if 'currentDetector' in source:
            values['current_detector'] = source.get('currentDetector')
        for detectorName, camera in (source.get('detectors') or {}).items():
            if not isinstance(camera, dict):
                continue
            binding = camera.get('roi_source')
            if isinstance(binding, dict):
                values[f'detector/{detectorName}/roi'] = legacyBindingView(
                    self._canonicalROI(binding), valueKey='coordinates', referenceKey='preset')
            else:
                # Legacy pre-semantic ROI state: available until Update replaces it.
                coordinates = self._roiCoordinates(camera)
                if coordinates is not None:
                    values[f'detector/{detectorName}/roi'] = {
                        'kind': 'fixed', 'coordinates': coordinates,
                    }
            if 'binning' in camera:
                values[f'detector/{detectorName}/binning'] = camera['binning']
            for parameterName, value in (camera.get('parameters') or {}).items():
                values[f'detector/{detectorName}/parameter/{parameterName}'] = copy.deepcopy(value)
        return values

    def getSetupModeBindingItems(self, state):
        items = {}
        for name, camera in ((state or {}).get('detectors') or {}).items():
            source = camera.get('roi_source')
            if source is None:
                coordinates = self._roiCoordinates(camera)
                if coordinates is None:
                    continue
                source = {'kind': 'fixed', 'value': coordinates}
            try:
                detector = self._master.detectorsManager[name]
                spec = self._roiSpec(detector, camera.get('binning'))
            except KeyError:
                spec = unavailableBindingSpec(f'Detector {name} is unavailable')
            items[f'detector/{name}/roi'] = BindingItem(self._canonicalROI(source), spec)
        return items

    def getSetupModeObservedItemValues(self, rawState):
        values = self.getSetupModeStateItemValues(rawState)
        try:
            values['current_detector'] = self._master.detectorsManager.getCurrentDetectorName()
        except Exception:
            values.pop('current_detector', None)
        for name, camera in (rawState.get('detectors') or {}).items():
            key = f'detector/{name}/roi'
            values.pop(key, None)
            coords = self._roiCoordinates(camera)
            if coords is not None:
                values[key] = coords
        return values

    def getSetupModeComparisonValues(self, savedState, liveState):
        return comparisonValues(self.getSetupModeBindingItems(savedState),
                                self.getSetupModeObservedItemValues(liveState),
                                self.getSetupModeStateItemValues(savedState))

    def patchSetupModeStateItemValues(self, state: dict, values: dict[str, object]) -> dict:
        patched = copy.deepcopy(state or {})
        available = set(self._master.detectorsManager.getAllDeviceNames())
        for item_id, value in values.items():
            if item_id == 'current_detector':
                if value not in available:
                    raise ValueError(f'Unknown detector "{value}"')
                patched['currentDetector'] = value
                continue
            parsed = self._parseDetectorSetupItem(item_id)
            if parsed is None or parsed[1] != 'roi':
                raise ValueError(f'Direct editing is not supported for "{item_id}"')
            name, _, _ = parsed
            if name not in available or not self._master.detectorsManager[name].croppable:
                raise ValueError(f'Detector "{name}" cannot accept ROI settings')
            target = patched.setdefault('detectors', {}).setdefault(name, {})
            prior = target.get('roi_source')
            target['roi_source'] = editBinding(self._canonicalROI(value),
                self._roiSpec(self._master.detectorsManager[name], target.get('binning')),
                previousBinding=self._canonicalROI(prior) if prior else None)
            for key in (*self._ROI_GEOMETRY_KEYS, 'frame_mode'):
                target.pop(key, None)
        return patched

    @staticmethod
    def _parseDetectorSetupItem(item_id):
        parts = item_id.split('/')
        if len(parts) < 3 or parts[0] != 'detector':
            return None
        detectorName = parts[1]
        kind = parts[2]
        parameterName = '/'.join(parts[3:]) if kind == 'parameter' and len(parts) > 3 else None
        return detectorName, kind, parameterName

    def selectSetupModeStateItems(
        self, state: dict, *, selectedItems: list[str], previousState: dict | None = None
    ) -> dict:
        projected = {'detectors': {}}
        source = state or {}
        if 'current_detector' in selectedItems and 'currentDetector' in source:
            projected['currentDetector'] = source.get('currentDetector')
        detectors = source.get('detectors') or {}
        for item_id in selectedItems:
            parsed = self._parseDetectorSetupItem(item_id)
            if parsed is None:
                continue
            name, kind, parameterName = parsed
            camera = detectors.get(name)
            if not isinstance(camera, dict):
                continue
            target = projected['detectors'].setdefault(name, {})
            if kind == 'roi':
                if 'roi_source' in camera:
                    target['roi_source'] = copy.deepcopy(camera['roi_source'])
                else:
                    for key in (*self._ROI_GEOMETRY_KEYS, 'frame_mode'):
                        if key in camera:
                            target[key] = copy.deepcopy(camera[key])
            elif kind == 'binning' and 'binning' in camera:
                target['binning'] = copy.deepcopy(camera['binning'])
            elif kind == 'parameter':
                parameters = camera.get('parameters') or {}
                if parameterName in parameters:
                    target.setdefault('parameters', {})[parameterName] = copy.deepcopy(
                        parameters[parameterName]
                    )
        return projected

    def applySetupModeState(
        self, state: dict, *, applyMode: ComponentStateApplyMode, selectedItems=None
    ) -> list[str]:
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        projected = self.selectSetupModeStateItems(state, selectedItems=list(selectedItems))
        return self.applyComponentState(projected, applyMode=applyMode)

    def mergeSetupModeState(
        self, oldState: dict | None, candidateState: dict, *, selectedParts=None
    ) -> dict:
        if selectedParts is None:
            return copy.deepcopy(candidateState)
        merged = copy.deepcopy(oldState or {'detectors': {}})
        merged.setdefault('detectors', {})
        candidate = candidateState or {}
        if 'current_detector' in selectedParts and 'currentDetector' in candidate:
            merged['currentDetector'] = candidate['currentDetector']
        for item_id in selectedParts:
            parsed = self._parseDetectorSetupItem(item_id)
            if parsed is None:
                continue
            name, kind, parameterName = parsed
            camera = (candidate.get('detectors') or {}).get(name)
            if not isinstance(camera, dict):
                continue
            target = merged['detectors'].setdefault(name, {})
            if kind == 'roi':
                # Update replaces old ROI/frame_mode fields, not merely adding
                # the semantic binding beside the obsolete commands.
                for key in (*self._ROI_GEOMETRY_KEYS, 'frame_mode', 'roi_source'):
                    target.pop(key, None)
                for key in ('roi_source', *self._ROI_GEOMETRY_KEYS, 'frame_mode'):
                    if key in camera:
                        target[key] = copy.deepcopy(camera[key])
            elif kind == 'binning' and 'binning' in camera:
                target['binning'] = copy.deepcopy(camera['binning'])
            elif kind == 'parameter':
                parameters = camera.get('parameters') or {}
                if parameterName in parameters:
                    target.setdefault('parameters', {})[parameterName] = copy.deepcopy(
                        parameters[parameterName]
                    )
        return merged

    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        """Restore detector settings from a snapshot.
        
        BEHAVIOR (IDENTICAL for both STARTUP_RESTORE and SETUP_MODE_APPLY):
        - Restore ROI (x0, y0, width, height), binning, frame mode
        - Restore editable detector-specific parameters (exposure, trigger, etc.)
        - NEVER start acquisition or live view in either mode

        Per spec §2.3, detector ROI/binning/trigger mode are allowed in both modes.
        Acquisition control is not part of detector settings state.

        The detector is configured DIRECTLY and the widget is then refreshed from
        the resulting hardware state with signals blocked. Driving the widget
        params and relying on their Qt signals to reach hardware does not work:
        those handlers resolve their target through getCurrentParams() /
        getDetectorManagerFrameExecFunc(), so they act on the *displayed*
        detector rather than the one being restored -- silently dropping the ROI
        entirely, applying one detector's binning to another, and (in 'Custom'
        mode) overwriting an already-restored detector's frame with a fresh
        64x64 overlay.

        ROI values are sensor-pixel values straight from a previous
        ``detector.crop``/``frameStart``/``shape``, so they are passed to
        ``crop`` unconverted -- adjustFrame()'s binning multiply and modulus
        rounding sanitize *human* input and must not be applied a second time to
        values that already came back from hardware.

        Args:
            state: Dict returned by getComponentState()
            applyMode: ComponentStateApplyMode.STARTUP_RESTORE or SETUP_MODE_APPLY

        Returns:
            List of RestoreWarning strings (empty if fully successful). Ones
            that mean hardware did not take a setting are marked critical;
            entries the saved state simply no longer applies to are not, so a
            state file that predates a setup change does not raise an alarm
            the operator learns to click away.
        """
        warnings = []
        restoredDetectors = []

        def skipped(message):
            """The saved state does not apply here; no hardware was left wrong."""
            return RestoreWarning(message, critical=False)

        def refusal(message, *, device='', operation='', code=None, startupSkipped=False):
            if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
                return ComponentStateRefusal(message, device=device, operation=operation, code=code)
            return skipped(message) if startupSkipped else message

        try:
            detectors_state = state.get('detectors', {})
            known_detectors = set(self._master.detectorsManager.getAllDeviceNames())

            for detectorName, detector_state in detectors_state.items():
                if detectorName not in known_detectors:
                    warnings.append(refusal(
                        f'Detector "{detectorName}" not present in current setup; skipped.',
                        device=detectorName, code='device_unavailable', startupSkipped=True))
                    continue

                detector = self._master.detectorsManager[detectorName]
                if not detector.forAcquisition:
                    continue

                if (applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY
                        and not device_usable(detector)):
                    warnings.append(refusal(f'Detector "{detectorName}" is unavailable.',
                                            device=detectorName, code='device_unavailable'))
                    continue

                params = self.allParams.get(detectorName)
                if not params:
                    warnings.append(refusal(
                        f'Detector "{detectorName}" has no widget params; skipped.',
                        device=detectorName, startupSkipped=True))
                    continue

                frameRefusal = self._frameChangeRefusal(detectorName)
                ownsFrame = (detector_state.get('binning') is not None
                             or detector_state.get('roi_source') is not None
                             or all(detector_state.get(key) is not None for key in self._ROI_GEOMETRY_KEYS)
                             or detector_state.get('frame_mode') is not None)
                if frameRefusal is not None and ownsFrame:
                    warnings.append(refusal(f'Binning and ROI not restored: {frameRefusal}',
                                            device=detectorName, operation='frame',
                                            code='acquisition_active'))

                try:
                    # Validate semantic ROI *before* mutating hardware. A
                    # missing reference without a valid fallback leaves the camera unchanged.
                    roiSource = detector_state.get('roi_source')
                    desiredROI = None
                    desiredMode = None
                    if roiSource is not None:
                        try:
                            desiredROI, desiredMode, bindingWarnings = self._resolveROI(
                                detector, roiSource, binning=detector_state.get('binning')
                            )
                            warnings.extend(f'{detectorName}: {w}' for w in bindingWarnings)
                        except Exception as exc:
                            warnings.append(refusal(
                                f'Could not resolve ROI for {detectorName}: {exc}',
                                device=detectorName, operation="roi"
                            ))
                            continue
                    # 1. Binning, on this detector (crop sizes are relative to it)
                    binning = detector_state.get('binning')
                    binningFailed = False
                    if binning is not None and frameRefusal is None:
                        try:
                            detector.setBinning(int(binning))
                            if roiSource is not None and int(detector.binning) != int(binning):
                                raise RuntimeError('binning readback differs from requested value')
                        except Exception as e:
                            binningFailed = True
                            warnings.append(refusal(f'Could not restore binning for {detectorName}: {e}',
                                                    device=detectorName, operation="binning"))

                    # 2. ROI, on this detector. A semantic binding was resolved
                    # for the requested binning, not an unsuccessful readback.
                    roi = (desiredROI if roiSource is not None else
                           self._roiCoordinates(detector_state))
                    if roiSource is not None and binningFailed:
                        warnings.append(f'ROI for {detectorName} skipped because binning was not restored.')
                        roi = None
                    roiSucceeded = False
                    roiWasApplied = False
                    if roi is not None and frameRefusal is None:
                        if detector.croppable:
                            try:
                                detector.crop(*(int(value) for value in roi))
                                roiWasApplied = True
                                actualROI = [*detector.frameStart, *detector.shape]
                                if list(actualROI) != list(roi):
                                    warnings.append(
                                        f'ROI for {detectorName} was adjusted by hardware: '
                                        f'requested {roi}, actual {actualROI}'
                                    )
                                else:
                                    roiSucceeded = True
                            except Exception as e:
                                warnings.append(refusal(f'Could not restore ROI for {detectorName}: {e}',
                                                        device=detectorName, operation="roi"))
                        elif (applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY
                              or roiSource is not None):
                            warnings.append(f'{detectorName} does not support ROI cropping')
                        # Non-croppable detectors (APD/PMT/TimeTagger) derive their
                        # shape from the scan. Ignore obsolete raw geometry in
                        # startup snapshots, but report explicit ROI requests.

                    # 3. Editable parameters only. Read-only ones ('Real exposure
                    # time', 'Readout time', ...) are camera readings, not
                    # settings; writing a saved value would overwrite what the
                    # hardware just reported with a stale number. Legacy state
                    # files still contain them -- ignore those entries. Same for
                    # setup-file-owned parameters (the camera pixel size).
                    parameters_state = detector_state.get('parameters', {})
                    configOwned = getattr(detector, 'configOwnedParameters', frozenset())
                    for paramName, value in parameters_state.items():
                        parameter = getattr(detector, 'parameters', {}).get(paramName)
                        if parameter is None:
                            warnings.append(skipped(
                                f'Parameter "{paramName}" not present on {detectorName}; skipped.'
                            ))
                            continue
                        if not getattr(parameter, 'editable', True):
                            continue
                        if paramName in configOwned:
                            # The setup file owns this one. Snapshots written by
                            # an older build still carry it, and restoring that
                            # value is exactly the bug this guard exists for --
                            # it silently reinstates the previous calibration
                            # and every recording gets the wrong pixel size.
                            if value != parameter.value:
                                self._logger.info(
                                    f'Ignoring saved {paramName}={value} for'
                                    f' {detectorName}: the setup file sets'
                                    f' {parameter.value}, which takes precedence.'
                                )
                            continue
                        try:
                            detector.setParameter(paramName, value)
                        except Exception as e:
                            warnings.append(refusal(
                                f'Could not restore parameter {paramName} for {detectorName}: {e}',
                                device=detectorName, operation=paramName
                            ))

                    # 4. The widget is a view of what the hardware actually took.
                    frameMode = (desiredMode if roiSource is not None and roiSucceeded
                                 else ('Custom' if roiSource is not None and roiWasApplied
                                       else (None if roiSource is not None else
                                             detector_state.get('frame_mode'))))
                    if detector.croppable and frameMode is not None and frameRefusal is None:
                        try:
                            with self._writebackSuppressed():
                                self._showFrameMode(params, frameMode)
                        except Exception as e:
                            warnings.append(f'Could not restore frame mode for {detectorName}: {e}')
                    # The hardware is already configured at this point, so a
                    # failure here does not undo the restore -- it leaves the
                    # widget showing pre-restore values while the detector runs
                    # with the restored ones. That silent divergence is worse
                    # than the original failure: the GUI then misreports what
                    # every recording is actually calibrated with. Report it and
                    # keep going rather than aborting the whole detector.
                    try:
                        self.updateParamsFromDetector(detector=detector, blockSignals=True)
                        self._applyFrameModeFieldState(detector)
                        self.updateFrameActionButtons(detector=detector)
                    except Exception as e:
                        warnings.append(
                            f'Restored {detectorName} but could not refresh its settings'
                            f' display; the shown values may not match the detector: {e}'
                        )

                    restoredDetectors.append(detectorName)

                except Exception as e:
                    warnings.append(refusal(f'Failed to restore state for detector {detectorName}: {e}',
                                            device=detectorName))

            # 5. Named setup modes may also own the authoritative current detector.
            # Startup restore deliberately leaves the user's current selection alone.
            requestedCurrent = state.get('currentDetector')
            if (
                requestedCurrent is not None
                and applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY
            ):
                if requestedCurrent not in known_detectors:
                    warnings.append(refusal(
                        f'Current detector "{requestedCurrent}" not present in current setup; skipped.',
                        device=requestedCurrent, operation="select", code="device_unavailable"
                    ))
                else:
                    try:
                        self._master.detectorsManager.setCurrentDetector(requestedCurrent)
                    except Exception as e:
                        warnings.append(refusal(
                            f'Could not switch current detector to {requestedCurrent}: {e}',
                            device=requestedCurrent, operation="select"
                        ))

            # 6. One shared-attribute sync once detector settings are settled.
            if restoredDetectors:
                self.updateSharedAttrs()

            # The viewer still shows the pre-restore frame geometry. Current-detector
            # switching emits the normal detector signal; this explicit frame update
            # also covers partial ROI-only restores.
            currentDetectorName = self._master.detectorsManager.getCurrentDetectorName()
            if currentDetectorName in restoredDetectors:
                self._widget.hideROI()
                self._commChannel.sigAdjustFrame.emit(
                    self._master.detectorsManager[currentDetectorName].shape
                )

        except Exception as e:
            warnings.append(f'Failed to restore detector settings state: {e}')

        return warnings
    
    def describeComponentState(self, state: dict) -> list[str]:
        """Generate human-readable summary of saved detector settings.
        
        Lifted from SetupModesController._summarizeSavedDetectorState,
        adapted to the canonical payload shape (x0/y0/width/height instead of roi tuple).
        
        Args:
            state: Dict returned by getComponentState()
        
        Returns:
            List of formatted strings suitable for setup-mode inspector
        """
        detectors = (state or {}).get("detectors") or {}
        if not detectors:
            return ["  no detector state"]
        
        summaries = []
        for detectorName, detectorState in sorted(detectors.items(), key=lambda item: str(item[0])):
            frame_mode = detectorState.get("frame_mode")
            roi_source = detectorState.get('roi_source')
            summaries.append(f"  {detectorName}:")
            if isinstance(roi_source, dict):
                binding = self._canonicalROI(roi_source)
                if binding['kind'] == 'follow':
                    summaries.append(f"    ROI: Follow {binding['reference']}")
                else:
                    summaries.append(f"    ROI: Fixed {self._fmt(binding['value'])} (Custom)")
            elif frame_mode is not None:
                summaries.append(f"    mode: {self._fmt(frame_mode)}")
            
            # Reconstruct ROI from x0, y0, width, height
            x0 = detectorState.get("x0")
            y0 = detectorState.get("y0")
            width = detectorState.get("width")
            height = detectorState.get("height")
            if roi_source is None and all(v is not None for v in [x0, y0, width, height]):
                roi = [x0, y0, width, height]
                summaries.append(f"    ROI: {self._fmt(roi)}")
            
            if detectorState.get("binning") is not None:
                summaries.append(f"    binning: {self._fmt(detectorState.get('binning'))}")
            
            parameters = detectorState.get("parameters") or {}
            triggerText = self._findSavedTriggerText(parameters)
            if triggerText:
                summaries.append(f"    {triggerText}")
        
        return summaries
    
    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify potential hazards in saved detector settings.
        
        Detector ROI/binning/parameters carry no activation hazard; they are
        passive configuration. Returns empty list for both apply modes.
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: The mode in which the state would be applied
            context: Optional consumer-provided context (unused here)
        
        Returns:
            Empty list (no hazards)
        """
        return []
    
    # Helper methods (lifted from SetupModesController)
    
    def _findSavedTriggerText(self, parameters):
        """Extract trigger parameter text from detector parameters dict."""
        for parameterName, parameterState in parameters.items():
            if "trigger" not in parameterName.lower():
                continue
            value = parameterState.get("value") if isinstance(parameterState, dict) else parameterState
            return f"{parameterName}: {self._fmt(value)}"
        return None
    
    def _fmt(self, value):
        """Format a value for human-readable display."""
        if value is None:
            return "None"
        if isinstance(value, bool):
            return self._onOff(value)
        if isinstance(value, float):
            return f"{value:.4g}"
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(self._fmt(item) for item in value) + "]"
        return str(value)
    
    def _onOff(self, value):
        """Convert boolean to ON/OFF string."""
        return "ON" if bool(value) else "OFF"


_attrCategory = 'Detector'
_modelAttr = 'Model'
_pixelSizeAttr = 'Pixel size'
_binningAttr = 'Binning'
_ROIAttr = 'ROI'
_detectorParameterSubCategory = 'Param'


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
