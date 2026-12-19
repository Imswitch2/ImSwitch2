from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
from qtpy import QtWidgets

from imswitch.imcommon.algorithms.transforms import AcquisitionContext
from imswitch.imcommon.model import dirtools, initLogger
from imswitch.imcommon.view import guitools
from imswitch.imcontrol.controller.display_transform import (
    display_transform_from_properties,
)
from imswitch.imcontrol.model import configfiletools, transform_store
from imswitch.imcontrol.model.SetupInfo import (
    CalibrationsInfo,
    TransformCalibrationSetupInfo,
)
from imswitch.imcontrol.model.transform_correspondence import (
    ulenses_grid_strategy_spec,
)
from ..basecontrollers import ImConWidgetController


class TransformCalibrationController(ImConWidgetController):
    """ImControl host adapter for the shared TransformCalibrationWidget.

    Calibration/fitting remains in imcommon. This controller supplies live
    displayed images, ImControl's uLens localizer, napari registration targets,
    setup persistence and detector-context validation -- and, for
    calibrations from recordings (the camera -> scan bead calibration that
    used to have its own Hardware-menu window): reading ImSwitch HDF5/Zarr
    recordings with what they hold and the warnings about them
    (``model/bead_calibration``), the warnings that need the running setup,
    and the calibrations folder to save under an id
    (``model/transform_store``: ``transforms/<id>.json`` plus the smart
    pipeline's ``<id>.json``). No hardware is touched by any of it.
    """

    calibrationKey = "image_registration"

    #: The scan's fast-axis choices offered for a scan recording.
    FAST_AXIS_CHOICES = (("Fast axis: auto (as this setup scans it)", None), ("Fast axis: swept (galvo)", True),
                         ("Fast axis: stepped (stage, piezo)", False))

    def __init__(self, *args, imageWidget=None, ulensesWidget=None, recordingWidget=None,
                 calibrationsFolder=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)
        self._imageWidget = imageWidget
        self._ulensesWidget = ulensesWidget
        self._recordingWidget = recordingWidget
        self._appliedTarget = None
        self._calibrationsFolder = calibrationsFolder   # None: <ImSwitchConfig>/calibrations

        self.calibrationDir = os.path.join(
            dirtools.UserFileDirs.Root,
            "calibrations",
            "transforms",
        )
        os.makedirs(self.calibrationDir, exist_ok=True)

        self._widget.registerCorrespondenceStrategy(
            ulenses_grid_strategy_spec(self._ulensesGuessProvider),
            select=True,
        )
        self._widget.setHostIntegrationEnabled(True)

        self._widget.sigSnapSourceRequested.connect(self.snapMoving)
        self._widget.sigSnapTargetRequested.connect(self.snapReference)
        self._widget.sigTransformChanged.connect(self._transformChanged)
        self._widget.sigApplyToggled.connect(self.setApplyEnabled)
        self._widget.sigApplyTargetChanged.connect(self._applyTargetChanged)
        self._widget.sigSetStartupRequested.connect(self.setAsStartupCalibration)

        # Calibrations from recordings, saved under an id for the smart pipeline.
        self._widget.setRecordingReader(self.readRecording)
        self._widget.setPairWarningProvider(self.pairWarnings)
        self._widget.setCalibrationStore(transform_store.TransformStore(self._calibrationsFolder))
        self._widget.setBackgroundExecution(True)
        self._widget.setDefaultFolder(self._recordingFolder())

        if self._imageWidget is None:
            self._widget.setStatus(
                "No Image panel: live Snap and Apply are off; calibrations from files work."
            )
            self._widget.setHostIntegrationEnabled(False)
            return

        targets_changed = getattr(
            self._imageWidget, "sigTransformRegistrationTargetsChanged", None
        )
        if targets_changed is not None:
            targets_changed.connect(self._refreshTargets)

        self._refreshTargets()
        self._loadStartupCalibrationIfConfigured()

    def snapMoving(self):
        self._snap("source")

    def snapReference(self):
        self._snap("target")

    def _snap(self, role):
        try:
            detector_name = self._master.detectorsManager.getCurrentDetectorName()
            image, scale = self._imageWidget.getLiveLayerSnapshot(detector_name)
            context = self._snapContext(detector_name, image, scale)
        except Exception as error:
            self.__logger.warning("Could not snap transform-calibration image: %s", error)
            self._widget.setStatus(f"Could not snap image: {error}")
            return

        try:
            source = self._scanSnapSource(detector_name, image, context)
        except Exception as error:  # noqa: BLE001 - a snap without a usable scan stays in pixels
            self.__logger.warning("The snap of %s is calibrated in pixels: %s", detector_name, error)
            source = None
        if source is not None:
            self._widget.setSource(role, source)
        elif role == "source":
            self._widget.setSourceImage(image, detector_name, context=context)
        else:
            self._widget.setTargetImage(image, detector_name, context=context)

    def _scanSnapSource(self, detector_name, image, context):
        """A point detector's live snap as the same calibration source a scan
        recording of it gives: its pixels, back in the scan's own order, with
        the scan positions of the frame on screen (µm), so a calibration
        against it maps into scan coordinates whether it was made from snaps
        or from files. ``None`` for a camera, or a frame shown without its
        scan geometry (it is then calibrated in pixels, as before)."""
        from imswitch.imcommon.algorithms.transforms.bead_registration import scan_axes, scan_geometry_affine
        from imswitch.imcommon.view.widgets.TransformCalibrationWidget import CalibrationSource

        shown = (context.extra or {}).get("scan_geometry")
        displayed = self._imageWidget.getScanGeometry(detector_name)
        if shown is None or displayed is None:
            return None
        raw = _undoDisplayTransform(np.asarray(image), displayed.display_transform)
        axes = scan_axes(shown)[:2]
        if tuple(raw.shape[-2:]) != (int(axes[1]["count"]), int(axes[0]["count"])):
            return None          # what is on screen is not this scan's frame
        geometry = {"axes": axes}
        pixel_to_world, order = scan_geometry_affine(geometry, self._physicalScanOrder(axes))
        extra = {**dict(context.extra), "axes": list(order), "units": "um",
                 "scan_geometry": {"axes": axes}}
        snapContext = AcquisitionContext(
            detector=detector_name, image_shape=tuple(raw.shape),
            pixel_size_um=(float(axes[1]["step_um"]), float(axes[0]["step_um"])), extra=extra)
        source = CalibrationSource(
            image=raw, name=f"{detector_name} (live snap)", context=snapContext,
            detector=detector_name, kind="scan snap",
            lines=[("Scan", " x ".join(f"{a['device']} {float(a['count']) * float(a['step_um']):g} µm"
                                        for a in reversed(axes)))])
        source.pixel_to_world = pixel_to_world
        source.world_axes = tuple(order)
        source.world_units = "um"
        source.world_frame = "scanner:galvo"
        return source

    def _physicalScanOrder(self, axes):
        """``(Y device, X device)`` of the two scanned devices when the setup
        says which is which (``PositionerInfo.axes``), else ``None`` (slow,
        fast) -- the order a recording of the same scan is read in."""
        names = [str(axes[1]["device"]), str(axes[0]["device"])]
        physical = {}
        for name in names:
            info = self._setupInfo.positioners.get(name)
            for axis in list(getattr(info, "axes", None) or ()):
                if str(axis).upper() in ("X", "Y"):
                    physical[str(axis).upper()] = name
        if set(physical) == {"X", "Y"} and sorted(physical.values()) == sorted(names):
            return physical["Y"], physical["X"]
        return None

    def _snapContext(self, detector_name, image, scale):
        """What a snapped image was: its shape and pixel size as shown, the
        display transform, and where its pixels are -- a camera's ROI
        ``[x0, y0, w, h]`` (as ``Detector:<name>:ROI``), binning and full
        chip; a point detector's scan geometry. With these a calibration can
        be placed at any later ROI, binning or scan
        (:mod:`imswitch.imcommon.algorithms.transforms.placement`); a detector
        that cannot say is recorded without them, as before."""
        extra = {"display_transform": self._displayTransformDict(detector_name)}
        roi = binning = None
        try:
            manager = self._master.detectorsManager[detector_name]
        except Exception:
            manager = None
        if manager is not None and bool(getattr(manager, "isScanDriven", False)):
            shown = self._imageWidget.getScanGeometry(detector_name)
            geometry = getattr(shown, "geometry", None)
            if geometry is not None:
                extra["scan_geometry"] = geometry.to_dict()
        elif manager is not None:
            try:
                start = tuple(int(v) for v in manager.frameStart)
                shape = tuple(int(v) for v in manager.shape)
                roi = (start[0], start[1], shape[0], shape[1])
                binning = int(manager.binning)
                full = tuple(int(v) for v in manager.fullShape)
                extra["full_shape"] = [full[1], full[0]]   # (rows, cols); fullShape is (width, height)
            except (AttributeError, TypeError, ValueError, IndexError):
                roi = binning = None
        return AcquisitionContext(
            detector=detector_name,
            image_shape=tuple(image.shape),
            roi=roi,
            binning=binning,
            pixel_size_um=tuple(float(v) for v in scale[-2:]),
            extra=extra,
        )

    def _ulensesGuessProvider(self):
        if self._ulensesWidget is None:
            return None
        try:
            _x, _y, pixel_size, period_x, period_y = self._ulensesWidget.getParameters()
            if pixel_size <= 0:
                return None
            return float(period_x / pixel_size), float(period_y / pixel_size)
        except Exception:
            return None

    def _transformChanged(self, transform):
        preferred = None
        if transform is not None and transform.source_context.detector:
            preferred = {
                "kind": "live_source",
                "name": transform.source_context.detector,
            }
        self._refreshTargets(preferred=preferred)

        if transform is None:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            return
        if self._widget.applyCheck.isChecked():
            self._applyCurrentTarget()

    def _refreshTargets(self, preferred=None):
        if self._imageWidget is None:
            return
        targets = self._imageWidget.getTransformRegistrationTargets()
        descriptors = [target for _label, target in targets]
        current = preferred if preferred is not None else self._widget.selectedApplyTarget()
        if self._appliedTarget is not None and self._appliedTarget not in descriptors:
            moved = self._rebuiltTarget(descriptors)
            if moved is not None:
                # The layer was rebuilt (padded or unpadded for 3D/2D) under a
                # new id and still carries the registration: follow it.
                if current == self._appliedTarget:
                    current = moved
                self._appliedTarget = dict(moved)
            else:
                self._clearAppliedTarget()
                self._widget.setApplyChecked(False)
        self._widget.setApplyTargets(targets, preferred=current)

    def _rebuiltTarget(self, descriptors):
        """The descriptor of the layer that replaced the applied one, if the
        image panel says it still holds the registration; else None."""
        applied = self._appliedTarget
        if applied.get("kind") != "layer":
            return None
        check = getattr(self._imageWidget, "hasTransformRegistration", None)
        if check is None:
            return None
        for descriptor in descriptors:
            if (descriptor.get("kind") == "layer"
                    and descriptor.get("name") == applied.get("name")
                    and check(descriptor)):
                return descriptor
        return None

    def setApplyEnabled(self, enabled):
        if not enabled:
            self._clearAppliedTarget()
            return
        if self._widget.transform is None:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            self._widget.setStatus("No transform loaded")
            return
        self._applyCurrentTarget()

    def _applyTargetChanged(self, _target):
        if self._widget.applyCheck.isChecked():
            self._applyCurrentTarget()

    def _applyCurrentTarget(self):
        transform = self._widget.transform
        target = self._widget.selectedApplyTarget()
        if transform is None or target is None:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            return

        matrix = transform.as_matrix()
        if matrix is None:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            self._widget.setStatus(
                f"{transform.kind} cannot be applied as a non-resampling display affine"
            )
            return

        problem = self._validateDisplayContext(transform, target)
        if problem is not None:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            self._widget.setStatus(f"Calibration context mismatch: {problem}")
            QtWidgets.QMessageBox.warning(
                self._widget,
                "Transform calibration",
                f"Calibration was not applied because {problem}.",
            )
            return

        target_scale = transform.target_context.pixel_size_um
        try:
            onScan = self._scanFrameToDisplayedPixels(transform.target_frame, transform.target_context)
            fromScan = self._scanFrameToDisplayedPixels(transform.source_frame, transform.source_context)
        except ValueError as error:
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            self._widget.setStatus(f"Not applied: {error}")
            return
        if onScan is not None:
            toPixels, target_scale = onScan
            matrix = toPixels @ np.asarray(matrix, dtype=float)
        if fromScan is not None:
            # the moving image is a scan too (two point detectors): its layer's
            # pixels are µm only through the scan it shows now
            matrix = np.asarray(matrix, dtype=float) @ np.linalg.inv(fromScan[0])

        try:
            if self._appliedTarget is not None and self._appliedTarget != target:
                self._clearAppliedTarget()
            self._imageWidget.applyTransformRegistration(
                target,
                matrix,
                target_scale=target_scale,
            )
        except Exception as error:
            self.__logger.warning("Could not apply transform calibration: %s", error)
            self._clearAppliedTarget()
            self._widget.setApplyChecked(False)
            self._widget.setStatus(f"Apply failed: {error}")
            return

        self._appliedTarget = dict(target)
        self._widget.setStatus(
            f"Applied {transform.source_frame} -> {transform.target_frame} to "
            f"{target['kind'].replace('_', ' ')} {target['name']}"
        )

    def _scanFrameToDisplayedPixels(self, frame, context):
        """For one side of a calibration in scan µm (made from a scan
        recording or a live snap of a point detector): the 3x3 affine from
        those µm to the pixels of that detector's frame on screen now, and
        that layer's pixel scale -- so applying it puts the moving image over
        the scan the viewer shows. ``None`` for a side in pixels. Raises
        ``ValueError`` when the scan detector shows no frame with a scan
        geometry."""
        from imswitch.imcommon.algorithms.transforms.bead_registration import scan_axes, scan_geometry_affine
        from imswitch.imcontrol.controller.display_transform import raw_to_display_point

        if not str(frame or "").startswith("scanner:"):
            return None
        detector = context.detector
        displayed = self._imageWidget.getScanGeometry(detector) if detector else None
        scale = self._imageWidget.liveLayerScale(detector) if detector else None
        if displayed is None or scale is None:
            raise ValueError(f"the calibration is in scan µm; apply it once {detector or 'the scan detector'} "
                             "shows a scan in the viewer")
        axes = scan_axes(displayed.geometry)[:2]
        order = tuple((context.extra or {}).get("axes") or ()) or None
        pixelToScan, _ = scan_geometry_affine({"axes": axes}, order)
        scanToRaw = np.linalg.inv(np.asarray(pixelToScan.as_matrix(), dtype=float))
        rawShape = (int(axes[1]["count"]), int(axes[0]["count"]))
        corners = [(0.0, 0.0), (0.0, 1.0), (1.0, 0.0)]
        shown = [raw_to_display_point(r, c, rawShape, displayed.display_transform) for r, c in corners]
        source = np.array([[r, c, 1.0] for r, c in corners])
        rawToDisplay = np.eye(3)
        rawToDisplay[:2] = np.linalg.solve(source, np.array(shown)).T
        return rawToDisplay @ scanToRaw, tuple(scale)

    def _clearAppliedTarget(self):
        if self._appliedTarget is None or self._imageWidget is None:
            self._appliedTarget = None
            return
        target = self._appliedTarget
        self._appliedTarget = None
        try:
            self._imageWidget.clearTransformRegistration(target)
        except Exception as error:
            self.__logger.warning(
                "Could not clear transform registration from %s: %s", target, error
            )

    def _validateDisplayContext(self, transform, apply_target):
        for label, context in (
            ("moving", transform.source_context),
            ("reference", transform.target_context),
        ):
            detector = context.detector
            expected = context.extra.get("display_transform") if context.extra else None
            if detector and expected is not None:
                current = self._displayTransformDict(detector)
                if dict(expected) != current:
                    return (
                        f"the {label} detector {detector!r} displayTransform changed "
                        f"from {dict(expected)} to {current}"
                    )

        if apply_target.get("kind") == "live_source":
            detector = apply_target.get("name")
            if detector == transform.source_context.detector:
                try:
                    image, scale = self._imageWidget.getLiveLayerSnapshot(detector)
                except Exception as error:
                    return f"the moving live source is unavailable ({error})"
                if transform.source_context.image_shape is not None:
                    if tuple(image.shape) != tuple(transform.source_context.image_shape):
                        return (
                            f"the moving detector shape changed from "
                            f"{tuple(transform.source_context.image_shape)} to {tuple(image.shape)}"
                        )
                expected_scale = transform.source_context.pixel_size_um
                if expected_scale is not None and not np.allclose(
                    np.asarray(scale[-2:], dtype=float),
                    np.asarray(expected_scale[-2:], dtype=float),
                    rtol=1e-6,
                    atol=1e-12,
                ):
                    return (
                        f"the moving detector pixel scale changed from "
                        f"{tuple(expected_scale[-2:])} to {tuple(scale[-2:])}"
                    )
        return None

    def _displayTransformDict(self, detector_name):
        info = self._setupInfo.detectors.get(detector_name)
        transform = display_transform_from_properties(
            None if info is None else info.managerProperties
        )
        return {
            "rotation": int(transform.rotation),
            "flip_x": bool(transform.flip_x),
            "flip_y": bool(transform.flip_y),
        }

    def _loadStartupCalibrationIfConfigured(self):
        info = self._startupInfo(create=False)
        if info is None or not info.auto_load or not info.calibration_file:
            return
        path = self._resolveCalibrationPath(info.calibration_file)
        if not os.path.isfile(path):
            self.__logger.warning("Startup transform calibration not found: %s", path)
            self._widget.setStatus(f"Startup calibration not found: {os.path.basename(path)}")
            return
        self._widget.loadTransformFromPath(path, prefix=f"Loaded startup {Path(path).name}")

    def setAsStartupCalibration(self):
        transform = self._widget.transform
        if transform is None:
            return
        path = self._widget.currentTransformPath
        if path is None or not path.is_file():
            default_name = datetime.now().strftime(
                "%Y-%m-%d_%H%M%S_image_registration.json"
            )
            suggested = os.path.join(self.calibrationDir, default_name)
            chosen = guitools.askForFilePath(
                self._widget,
                "Save startup transform calibration",
                defaultFolder=suggested,
                nameFilter="Transforms (*.json *.h5 *.hdf5);;All files (*)",
                isSaving=True,
            )
            if not chosen:
                return
            saved = self._widget.saveTransformToPath(chosen)
            if saved is None:
                return
            path = saved

        try:
            self._startupInfo(create=True)
            self._setupInfo.calibrations.transforms[self.calibrationKey] = (
                TransformCalibrationSetupInfo(
                    auto_load=True,
                    calibration_file=self._storedCalibrationPath(path),
                )
            )
            configfiletools.saveSetupInfo(
                configfiletools.loadOptions()[0], self._setupInfo,
                sections=[('calibrations', 'transforms', self.calibrationKey)])
        except Exception as error:
            self.__logger.warning("Failed to save transform startup setting: %s", error)
            self._widget.setStatus(f"Could not set startup calibration: {error}")
            return
        self._widget.setStatus(f"Startup calibration: {Path(path).name}")

    def _startupInfo(self, create):
        calibrations = getattr(self._setupInfo, "calibrations", None)
        if calibrations is None:
            if not create:
                return None
            calibrations = CalibrationsInfo()
            setattr(self._setupInfo, "calibrations", calibrations)
        elif isinstance(calibrations, dict):
            transforms = {}
            for key, value in calibrations.get("transforms", {}).items():
                transforms[str(key)] = self._coerceStartupInfo(value)
            calibrations = CalibrationsInfo(transforms=transforms)
            setattr(self._setupInfo, "calibrations", calibrations)

        transforms = getattr(calibrations, "transforms", None)
        if transforms is None:
            if not create:
                return None
            transforms = {}
            object.__setattr__(calibrations, "transforms", transforms)

        info = transforms.get(self.calibrationKey)
        if info is None:
            if not create:
                return None
            info = TransformCalibrationSetupInfo()
            transforms[self.calibrationKey] = info
        elif isinstance(info, dict):
            info = self._coerceStartupInfo(info)
            transforms[self.calibrationKey] = info
        return info

    @staticmethod
    def _coerceStartupInfo(value):
        if isinstance(value, TransformCalibrationSetupInfo):
            return value
        if not isinstance(value, dict):
            value = {}
        return TransformCalibrationSetupInfo(
            auto_load=bool(value.get("auto_load", False)),
            calibration_file=value.get("calibration_file"),
        )

    def _storedCalibrationPath(self, value):
        path = Path(value).expanduser().resolve()
        calibration_dir = Path(self.calibrationDir).expanduser().resolve()
        try:
            return str(path.relative_to(calibration_dir))
        except ValueError:
            return str(path)

    def _resolveCalibrationPath(self, value):
        path = os.path.expanduser(str(value))
        if not os.path.isabs(path):
            path = os.path.join(self.calibrationDir, path)
        return os.path.abspath(path)

    # -- recordings ------------------------------------------------------------

    def _recordingFolder(self):
        try:
            return self._recordingWidget.folderEdit.text() or None
        except Exception:  # noqa: BLE001 - a start folder is a convenience
            return None

    def readRecording(self, path, role, detector=None, fast_axis=None):
        """An ImSwitch recording (HDF5 file or Zarr folder) as a calibration
        source: the detector's frames averaged, what the file holds and the
        warnings about it; a point-scan detector's image comes with its scan
        geometry (pixel -> scan position, µm), so a calibration against it
        maps into scan coordinates."""
        from imswitch.imcommon.algorithms.transforms.bead_registration import scan_axes, scan_geometry_affine
        from imswitch.imcommon.view.widgets.TransformCalibrationWidget import CalibrationSource
        from imswitch.imcontrol.model import bead_calibration as bc

        path = Path(path)
        detectors, preferred = bc.preferred_detector(path, "camera" if role == "source" else "scan")
        chosen = detector if detector in detectors else preferred
        probe = bc.read_recording(path, chosen)
        kind = "scan" if bc.is_scan_detector(probe) else "camera"
        swept = None
        if kind == "scan":
            swept = fast_axis if fast_axis is not None else self._fastAxisSwept(probe)
        summary = bc.summarize_recording(path, kind, chosen, fast_axis_swept=swept)
        warnings = list(summary.warnings)
        # A scan in either slot is fine: as Moving it is the same calibration fitted the other way round.
        source = CalibrationSource(
            image=summary.recording.image, name=f"{path.name} ({summary.detector})", path=path,
            lines=list(summary.lines), warnings=warnings, detectors=list(summary.detectors),
            detector=summary.detector, kind=f"{kind} recording", payload=summary)
        if kind == "camera":
            source.context = summary.context
        elif summary.geometry is not None:
            geometry = summary.geometry
            axes = bc._physical_order(summary.recording, geometry)
            pixel_to_world, axes = scan_geometry_affine(geometry, axes)
            context = bc.scan_context_from_recording(summary.recording, geometry)
            extra = {**dict(context.extra), "axes": list(axes), "units": "um",
                     "scan_geometry": {"axes": scan_axes(geometry)}}
            source.context = replace(context, extra=extra)
            source.pixel_to_world = pixel_to_world
            source.world_axes = tuple(axes)
            source.world_units = "um"
            source.world_frame = "scanner:galvo"
        else:
            source.context = AcquisitionContext(detector=summary.detector, image_shape=summary.recording.image.shape)
        if kind == "scan":
            source.choices = {"fast_axis": (list(self.FAST_AXIS_CHOICES), fast_axis)}
        return source

    def _fastAxisSwept(self, recording):
        """How the fast axis of a scan recording moved, when the panel does
        not say: what this setup does with that device, else ``None`` (the
        model's default: the recording's own record, else swept unless a mock)."""
        try:
            from imswitch.imcontrol.model import bead_calibration as bc
            from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import is_smooth_scan_axis

            names = [str(d) for d in bc._seq(recording.attrs.get("ScanStage:scan_axis_devices")) if str(d) != "None"]
            info = self._setupInfo.positioners[names[0]]
            return bool(is_smooth_scan_axis(names[0], info.managerProperties))
        except Exception:  # noqa: BLE001 - a device this setup lacks
            return None

    def _runningSetupHash(self):
        """The setup hash this session writes into its recordings. The
        published one is used, not a fresh hash of the setup info: panels and
        settings changed while running alter the setup info, and a file
        recorded minutes ago would then look like another setup's."""
        from imswitch.imcontrol.model import replay

        try:
            published = self._commChannel.sharedAttrs[replay.SETUP_HASH_KEY]
            if published:
                return str(published)
        except Exception:  # noqa: BLE001 - not published: hash the setup info
            pass
        try:
            return replay.computeSetupHash(self._setupInfo.to_dict())
        except Exception:  # noqa: BLE001 - the comparison is best effort
            return None

    def _currentCameraIdentity(self, detector):
        try:
            from imswitch.imcontrol.model.smartpipeline.live_source import frame_identity_of

            manager = self._master.detectorsManager[detector]
        except Exception:  # noqa: BLE001 - a detector this setup lacks: nothing to compare
            return None
        return frame_identity_of(manager)

    def pairWarnings(self, moving, reference):
        """Warnings that need both recordings, the running setup or the
        camera's current grid (different setups, another setup than the
        running one, a camera grid that changed since the recording)."""
        from imswitch.imcontrol.model import bead_calibration as bc

        def summary(source):
            payload = getattr(source, "payload", None)
            return payload if isinstance(payload, bc.RecordingSummary) else None

        first, second = summary(moving), summary(reference)
        if first is None and second is None:
            return []
        # Which file is the camera and which the scan, whichever slot each is in.
        camera, scan = first, second
        if (first is not None and first.role == "scan") or (second is not None and second.role == "camera"
                                                              and (first is None or first.role != "camera")):
            camera, scan = second, first
        identity = self._currentCameraIdentity(camera.detector) if camera is not None and camera.context else None
        warnings = bc.compare_summaries(camera, scan, running_setup_hash=self._runningSetupHash(),
                                        current_camera_identity=identity)
        if first is not None and second is not None and first.role == second.role == "camera":
            warnings.append("both are camera recordings: the result maps pixels to pixels. For a camera <-> "
                            "scan calibration load the APD scan recording in one of the two slots")
        return warnings

    def closeEvent(self):
        self._clearAppliedTarget()
        return super().closeEvent()


def _undoDisplayTransform(image, transform):
    """The frame as the detector delivered it, from what the viewer shows
    (the inverse of :func:`~imswitch.imcontrol.controller.display_transform.apply_display_transform`:
    rotate, then flip X, then flip Y)."""
    if transform is None or getattr(transform, "is_identity", True):
        return np.array(image, copy=True)
    raw = np.asarray(image)
    if transform.flip_y:
        raw = np.flip(raw, axis=-2)
    if transform.flip_x:
        raw = np.flip(raw, axis=-1)
    if transform.rotation:
        raw = np.rot90(raw, k=-(transform.rotation // 90), axes=(-2, -1))
    return np.ascontiguousarray(raw)
