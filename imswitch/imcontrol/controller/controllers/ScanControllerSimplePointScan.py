"""SimplePointScan: a beginner's point-scan panel on the Advanced scan backend.

Two modes (docs/simple-point-scan-plan.md):

* **Overview** scans the largest field the scanners reach, live, with big
  pixels at the shortest safe dwell, aiming for about one frame per second
  (plan D6) and showing the measured rate.
* **Acquisition** scans a region (from the rectangle drawn in the viewer, or
  typed), with the pixel size and dwell chosen on two sliders and a live
  estimate of the scan time.

The rectangle lives in scanner coordinates: it is converted with the scan
geometry of the image the reference detector's layer shows (plan D1, §5.5),
and drawn again whenever that image or the region changes.

It is a cloak over the Advanced scan panel (plan §10): the
:class:`~._scan_cloak.ScanCloakController` mixin in front of
``ScanControllerAdvanced`` hands Advanced its own widget, one switch away, and
fills Advanced's two parameter dicts from this panel's plan
(:mod:`imswitch.imcontrol.model.simple_scan`), so the run lifecycle, recording
layouts and refusal handling are Advanced's own. What this panel adds while
its page drives the scan: its own power checks (D5) and the frame geometry
its scans carry (D1). On the Advanced page, Advanced runs as it always does.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Mapping

from qtpy import QtCore

from imswitch.imcontrol.model import ScanDesignRefusedError
from imswitch.imcontrol.model.scan_frame import (
    FRAME_GEOMETRY_KEY,
    frame_geometry_from_scan,
)
from imswitch.imcontrol.model.scan_parameters import pixels_for_length_step
from imswitch.imcontrol.model.stop_coordinator import GRACEFUL as STOP_GRACEFUL
from imswitch.imcontrol.model.stop_coordinator import request_common_stop, stop_coordinator_of
from imswitch.imcontrol.model.simple_scan import (
    AxisRegion,
    PointScanCloak,
    ScanLimits,
    SimpleScanPlan,
    normalize_plan,
    plan_overview,
    plan_to_dicts,
    power_refusal,
    snap_dwell_s,
    quantize_step_um,
    snap_length_um,
)
from ..scan_region_mapping import extents_to_rectangle, rectangle_to_extents
from ._scan_cloak import ScanCloakController
from .ScanControllerAdvanced import ScanControllerAdvanced

OVERVIEW = 'overview'
ACQUISITION = 'acquisition'

_POINT_DETECTOR_KINDS = {
    'APDManager': 'APD',
    'PMTManager': 'PMT',
    'SwabianTimeTaggerManager': 'Time Tagger',
}


def _placement(shown):
    """Where a shown image's pixels are, without which run it came from."""
    if shown is None:
        return None
    return shown.geometry.axes, shown.display_transform, tuple(shown.raw_shape)


#: The first acquisition's dwell, in multiples of the shortest the fast axis
#: allows (one line to change back to 1, today's choice before 2026-12).
DEFAULT_DWELL_FACTOR = 4.0


class ScanControllerSimplePointScan(ScanCloakController, ScanControllerAdvanced):

    # Its separately saved acquisition/overview plans can overwrite merged dicts.
    setupModeGroupedScan = False
    cloakClass = PointScanCloak

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        state = self._simple()
        self._view.configureSimpleScan(
            axes=[(a.name, a.label, a.smooth) for a in state['limits'].axes],
            gates=[(g.name, g.wavelength_nm, g.power_capable)
                   for g in state['limits'].gates],
            overviewAxes=state['limits'].overview_axes,
            detectorNote=self._detectorNote(),
            detectors=self._pointDetectorNames(),
            laserNote='' if state['limits'].gates else self.ANALOG_ONLY_NOTE,
        )
        if state['reference'] is not None:
            self._view.setReferenceDetector(state['reference'])
        self._view.sigModeRequested.connect(self.setSimpleScanMode)
        self._view.sigAcquisitionEdited.connect(self._onAcquisitionEdited)
        self._view.sigOverviewChannelChanged.connect(self._onOverviewChannelChanged)
        self._view.sigOverviewFieldChanged.connect(self.setOverviewField)
        self._view.sigRegionDrawn.connect(self._onRegionDrawn)
        if hasattr(self._view, 'setPositionsProvider'):
            self._view.setPositionsProvider(self._currentPositions)
        self._view.sigDrawRegionClicked.connect(self._onDrawClicked)
        self._view.sigRegionAccepted.connect(self._onRegionAccepted)
        self._view.sigReferenceDetectorChanged.connect(self.setReferenceDetector)
        self._commChannel.sigScanGeometryShown.connect(self._onScanGeometryShown)
        self._connectSaveAndTimepoints()

        self._estimateTimer = QtCore.QTimer()
        self._estimateTimer.setSingleShot(True)
        self._estimateTimer.setInterval(100)
        self._estimateTimer.timeout.connect(self._refreshEstimate)
        # Planning an overview builds trial scans: wait for the slider to settle.
        self._overviewTimer = QtCore.QTimer()
        self._overviewTimer.setSingleShot(True)
        self._overviewTimer.setInterval(150)
        self._overviewTimer.timeout.connect(self._replanOverview)

        self._view.setLive(state['mode'] == OVERVIEW)
        self._pushToView()
        self._refreshEstimate()
        # The Advanced page shows the acquisition from the start.
        self._mirrorToBackend(force=True)
        self._panel.showPage(self.scanPage())
        self._syncScanSeriesSettings()
        self._syncRecordingAcquisitionOwnership()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _simple(self) -> dict:
        """The panel's model, created on first use.

        Advanced's constructor already reads the parameters (and so this
        controller's plan) before this class's own constructor body runs.
        """
        state = self.__dict__.get('_simpleState')
        if state is None:
            limits = ScanLimits.from_setup(self._setupInfo,
                                           drivable=self._engineForScans().owns)
            state = self.__dict__['_simpleState'] = {
                'limits': limits,
                'mode': OVERVIEW,
                'overviewChannel': 0,
                # The overview's size: the panel's slider, the setup's
                # default (60 µm) until it moves.
                'overviewFieldUm': limits.overview_default_field_um(),
                'overview': None,
                'acquisition': None,
                # The layer the rectangle is drawn on, and the scan geometry
                # each detector's layer shows (plan D1 point 6).
                'reference': next(iter(self._pointDetectorNames()), None),
                'shown': {},
                # The rectangle shows from Draw until Accept (or back to
                # Overview): left up, it covers the image it was drawn on.
                'regionRequested': False,
            }
            state['overview'] = self._planOverview()
            state['acquisition'] = self._defaultAcquisition()
        return state

    def positionerScaleChanged(self, positioner):
        """A calibration changed a positioner's µm per volt: the reach in µm
        (the overview's size range, the region's clamp) was built from the old
        factor. Rebuilt here; the plans stay in µm and are checked anew."""
        designAnew = getattr(super(), 'positionerScaleChanged', None)
        if callable(designAnew):
            designAnew(positioner)
        state = self.__dict__.get('_simpleState')
        if state is None:
            return
        state['limits'] = ScanLimits.from_setup(self._setupInfo,
                                                drivable=self._engineForScans().owns)
        low, high = state['limits'].overview_size_range_um()
        state['overviewFieldUm'] = min(max(float(state['overviewFieldUm']), low), high)
        state['overview'] = self._planOverview()
        self._pushToView()
        self._scheduleEstimate()

    def _scanLimits(self) -> ScanLimits:
        # A method, not a property: generateAPI reads every attribute of a
        # controller, and this builds the panel's model on first use.
        return self._simple()['limits']

    def _pointDetectorNames(self) -> list:
        return [
            name for name, info in self._setupInfo.detectors.items()
            if getattr(info, 'managerName', '') in _POINT_DETECTOR_KINDS
        ]

    def _defaultAcquisition(self) -> SimpleScanPlan:
        state = self._simple()
        limits = state['limits']
        overview = state['overview']
        coarse, fine = self._pixelRange(channels=None)
        step = quantize_step_um((coarse * fine) ** 0.5)
        regions = {
            axis: AxisRegion(centre, snap_length_um(overview.field_um / 4.0, step), step)
            for axis, centre in zip(overview.axes, overview.centres_um)
        }
        dims = tuple(overview.axes)
        # The first acquisition dwells four times the shortest the fast axis
        # allows: the shortest gives a dim, noisy first image. Still snapped
        # to the clock and within the longest dwell.
        shortest = limits.min_dwell_s(dims[0], step)
        dwell = snap_dwell_s(min(DEFAULT_DWELL_FACTOR * shortest, limits.max_dwell_s),
                             limits.sample_rate, minimum=shortest)
        return normalize_plan(SimpleScanPlan(
            dims=dims,
            regions=regions,
            dwell_s=dwell,
            channels=((limits.gates[0].name,),) if limits.gates else (),
            phase_delay_us=float(self._designerParam('phase_delay', 0.0)),
        ))

    def _designerParam(self, key, default):
        params = getattr(self._setupInfo.scan, 'scanDesignerParams', None) or {}
        return params.get(key, default)

    def _pixelRange(self, channels):
        """(overview pixel, finest useful pixel) for the pixel slider."""
        state = self._simple()
        limits = state['limits']
        coarse = state['overview'].step_um
        lasers = [laser for lane in (channels or ()) for laser in lane]
        wavelengths = [
            limits.gate(name).wavelength_nm for name in lasers
            if name in {g.name for g in limits.gates}
        ] or [g.wavelength_nm for g in limits.gates if g.wavelength_nm]
        fine, _ = limits.nyquist_um(wavelengths)
        if fine is None or fine >= coarse:
            fine = coarse / 4.0
        return coarse, fine

    def _currentPositions(self) -> dict:
        positions = {}
        for name in self._scanLimits().axis_names:
            try:
                position = self._master.positionersManager[name].position
                positions[name] = float(next(iter(position.values())))
            except Exception:
                positions[name] = self._scanLimits().axis(name).centre_um
        return positions

    def _withCurrentPark(self, plan: SimpleScanPlan) -> SimpleScanPlan:
        """Unscanned positioners stay where they are, unless the plan parks
        them somewhere on purpose (e.g. Y at the rectangle for an XZ scan)."""
        park = {
            name: value for name, value in self._currentPositions().items()
            if name not in plan.dims
        }
        park.update({k: v for k, v in plan.park.items() if k not in plan.dims})
        return normalize_plan(dataclasses.replace(plan, park=park))

    def _overviewScanPlan(self) -> SimpleScanPlan:
        state = self._simple()
        overview = state['overview']
        acquisition = state['acquisition']
        channels = acquisition.channels
        index = min(state['overviewChannel'], max(0, len(channels) - 1))
        lane = channels[index] if channels else ()
        regions = {
            axis: AxisRegion(centre, overview.pixels * overview.step_um, overview.step_um)
            for axis, centre in zip(overview.axes, overview.centres_um)
        }
        power = {
            name: (values[index],) if index < len(values) else (100.0,)
            for name, values in acquisition.channel_power.items()
        }
        return SimpleScanPlan(
            dims=tuple(overview.axes),
            regions=regions,
            dwell_s=overview.dwell_s,
            channels=(lane,) if lane else (),
            channel_power_on=acquisition.channel_power_on,
            channel_power=power,
            channel_power_enabled=dict(acquisition.channel_power_enabled),
            phase_delay_us=acquisition.phase_delay_us,
        )

    def currentPlan(self) -> SimpleScanPlan:
        """The plan the next scan runs: the overview or the acquisition."""
        state = self._simple()
        plan = (self._overviewScanPlan() if state['mode'] == OVERVIEW
                else state['acquisition'])
        return self._withCurrentPark(plan)

    # ------------------------------------------------------------------
    # The cloak's hooks (plan §10)
    # ------------------------------------------------------------------

    def cloakLimits(self) -> ScanLimits:
        return self._scanLimits()

    def acquisitionPlan(self) -> SimpleScanPlan:
        return self._withCurrentPark(self._simple()['acquisition'])

    def runPlan(self) -> SimpleScanPlan:
        return self.currentPlan()

    def adoptPlan(self, plan: SimpleScanPlan):
        """A plan read back from the Advanced widget becomes the acquisition.

        The widget holds every unscanned positioner's centre; only those the
        acquisition parked on purpose, or that were changed there, stay
        parked -- the rest keep following the stage.
        """
        state = self._simple()
        mirrored = self.lastMirroredPlan()
        mirroredPark = dict(mirrored.park) if mirrored is not None else {}
        intentional = state['acquisition'].park
        park = {
            name: value for name, value in plan.park.items()
            if name in intentional or name not in mirroredPark
            or abs(value - mirroredPark[name]) > 1e-9
        }
        plan = normalize_plan(dataclasses.replace(plan, park=park))
        channelsChanged = plan.channels != state['acquisition'].channels
        state['acquisition'] = plan
        if channelsChanged:
            state['overview'] = self._planOverview()
        self._pushToView()
        self._scheduleEstimate()

    def cloakWantsLive(self) -> bool:
        return self._simple()['mode'] == OVERVIEW or self._view.liveEnabled()

    def cloakStateExtras(self) -> dict:
        simple = self._simple()
        return {
            'mode': simple['mode'],
            'overviewChannel': simple['overviewChannel'],
            'overviewFieldUm': simple['overviewFieldUm'],
            'reference': simple['reference'],
            'plan': self._cloak.plan_to_dict(simple['acquisition']),
        }

    def cloakExtrasFromState(self, state):
        # 'simplePlan' is what the panel saved before it was a cloak.
        extras = super().cloakExtrasFromState(state)
        if extras is None and isinstance(state, dict) and isinstance(state.get('simplePlan'), dict):
            extras = state['simplePlan']
        return extras

    def applyCloakStateExtras(self, extras):
        stored = self._simple()
        planDict = extras.get('plan', extras.get('acquisition'))
        if planDict:
            stored['acquisition'] = self._cloak.plan_from_dict(planDict)
        stored['overviewChannel'] = int(extras.get('overviewChannel', 0))
        if extras.get('overviewFieldUm'):
            low, high = self._scanLimits().overview_size_range_um()
            stored['overviewFieldUm'] = min(max(float(extras['overviewFieldUm']), low), high)
        if extras.get('mode') in (OVERVIEW, ACQUISITION):
            stored['mode'] = extras['mode']
            self._view.setLive(stored['mode'] == OVERVIEW)
        if extras.get('reference') in self._pointDetectorNames():
            stored['reference'] = extras['reference']
            self._view.setReferenceDetector(stored['reference'])
        stored['overview'] = self._planOverview()
        self._pushToView()
        self._syncRecordingAcquisitionOwnership()
        self._scheduleEstimate()
        self._scheduleMirror()

    # ------------------------------------------------------------------
    # Building: channel power (D5) and frame geometry (D1)
    # ------------------------------------------------------------------

    def _buildScanSignals(self):
        """A run's signals, refused first if the panel's channel power cannot
        be built (plan D5). The check reads the plan, not the dicts: the dicts
        cannot even express power for a laser without an analog channel."""
        if self._onSimplePage():
            plan = self.currentPlan()
            limits = self._scanLimits()
            if not plan.channels and limits.gates:
                # Only where a laser can be chosen: on a scanner whose lasers
                # the scan engine cannot switch (analog only), the panel shows
                # none, and its scan runs with them as the Laser panel set them.
                raise ScanDesignRefusedError('Choose at least one laser.')
            refusal = power_refusal(plan, limits)
            if refusal:
                raise ScanDesignRefusedError(refusal)
        return super()._buildScanSignals()

    def buildTriggeredScanSignals(self, analogParameterDict, digitalParameterDict):
        """The same power refusal as a panel start, then the Advanced chain."""
        if self._onSimplePage():
            plan = self.currentPlan()
            if not plan.channels:
                raise ScanDesignRefusedError('Choose at least one laser.')
            refusal = power_refusal(plan, self._scanLimits())
            if refusal:
                raise ScanDesignRefusedError(refusal)
        return super().buildTriggeredScanSignals(analogParameterDict, digitalParameterDict)

    def _make_full_scan(self, scanParameters, TTLParameters):
        signalDict, scanInfoDict = super()._make_full_scan(scanParameters, TTLParameters)
        if not self._onSimplePage():
            return signalDict, scanInfoDict     # the Advanced page: Advanced as it is

        # Advanced swallows a failed power injection and scans without it;
        # this panel refuses instead (plan D5, review 3).
        if TTLParameters.get('advanced_mode'):
            enabled = TTLParameters.get('linestep_power_enabled') or {}
            fired = set(TTLParameters.get('target_device') or ())
            for gate in self._scanLimits().gates:
                if (gate.power_capable and gate.name in fired
                        and gate.name in (TTLParameters.get('linestep_power_percent') or {})
                        and enabled.get(gate.name, True)
                        and gate.name not in signalDict['scanSignalsDict']):
                    raise ScanDesignRefusedError(
                        f'Channel power for {gate.name} could not be built; '
                        'the scan was not started.'
                    )

        scanInfoDict[FRAME_GEOMETRY_KEY] = frame_geometry_from_scan(
            scanParameters, scanInfoDict
        ).to_dict()
        return signalDict, scanInfoDict

    # ------------------------------------------------------------------
    # Measured frame rate; learning the re-arm overhead (D6)
    # ------------------------------------------------------------------

    def framePeriodsMeasured(self, periods):
        """Shown, never planned on: the overview is the Size slider's alone.

        The measured period adds the re-arm between frames to the scan (the
        estimate leaves it out, and says so). Re-planning the overview to fit
        that inside the frame budget changed its pixels by itself, between
        runs, and on a rig whose re-arm takes most of a second collapsed every
        size to the smallest overview.
        """
        measured = sum(periods) / len(periods)
        self._view.setMeasuredRate(1.0 / measured if measured > 0 else None)

    # ------------------------------------------------------------------
    # Overview planning (D6)
    # ------------------------------------------------------------------

    def _planOverview(self):
        state = self._simple()
        limits = state['limits']
        axes = limits.overview_axes
        acquisition = state.get('acquisition')
        lane = ()
        if acquisition is not None and acquisition.channels:
            index = min(state['overviewChannel'], len(acquisition.channels) - 1)
            lane = acquisition.channels[index]

        def planFor(field, pixels, step, dwell):
            regions = {axis: AxisRegion(centre, pixels * step, step)
                       for axis, centre in zip(axes, (limits.axis(a).centre_um for a in axes))}
            plan = SimpleScanPlan(dims=tuple(axes), regions=regions, dwell_s=dwell,
                                  channels=(lane,) if lane else ())
            return plan_to_dicts(self._withCurrentPark(plan), limits)

        def estimate(field, pixels, step, dwell):
            analog, digital = planFor(field, pixels, step, dwell)
            return self._estimateFrameS(analog, digital)

        def fits(field, pixels, step, dwell):
            analog, digital = planFor(field, pixels, step, dwell)
            return not self._voltageRefusal(analog, digital)

        return plan_overview(limits, estimate=estimate, fits=fits,
                             budget_s=float(limits.config['overviewFrameTimeS']),
                             field_um=state['overviewFieldUm'])

    def setOverviewField(self, sizeUm: float):
        """The overview's size (µm, both axes), within what the scanners
        reach; pixels and dwell follow it."""
        low, high = self._scanLimits().overview_size_range_um()
        self._simple()['overviewFieldUm'] = min(max(float(sizeUm), low), high)
        timer = self.__dict__.get('_overviewTimer')
        if timer is not None:
            timer.start()
        else:
            self._replanOverview()

    def _replanOverview(self):
        state = self._simple()
        state['overview'] = self._planOverview()
        self._clearFramePeriods()
        self._pushToView()
        self._scheduleEstimate()

    def _estimateFrameS(self, analog, digital):
        designer = self._get_scan_designer()
        estimated = designer.estimateScanTime(
            self._stage_parameters(analog, digital), self._setupInfo
        )
        return float('inf') if estimated is None else float(estimated)

    def _voltageRefusal(self, analog, digital) -> str:
        """Whether the waveform stays inside the scanners' voltage ranges,
        turnaround included, without building it at full size: the fast axis
        from a two-line proxy (its extremes equal the full build's), stepped
        axes from their pixel positions."""
        designer = self._get_scan_designer()
        proxy = copy.deepcopy(analog)
        dims = [d for d in analog['scan_dim_target_device'] if d != 'None']
        for dim in dims[1:]:
            index = proxy['target_device'].index(dim)
            proxy['axis_length'][index] = 2 * proxy['axis_step_size'][index]
        try:
            _, _, info = designer.make_signal(
                self._stage_parameters(proxy, digital), self._setupInfo
            )
        except ScanDesignRefusedError as error:
            return str(error)
        except Exception as error:
            return str(error)
        for name, (low, high) in zip(info.get('axis_names', []), info.get('minmaxes', [])):
            props = self._setupInfo.positioners[name].managerProperties or {}
            conversion = float(props.get('conversionFactor', 1) or 1)
            index = analog['target_device'].index(name)
            if name != dims[0]:
                # the proxy shortened this axis: use its real pixel positions
                count = pixels_for_length_step(analog['axis_length'][index],
                                               analog['axis_step_size'][index])
                half = (count - 1) / 2.0 * float(analog['axis_step_size'][index])
                centre = float(analog['axis_centerpos'][index])
                low, high = (centre - half) / conversion, (centre + half) / conversion
            minVolt, maxVolt = props.get('minVolt'), props.get('maxVolt')
            if (minVolt is not None and low < minVolt) or (maxVolt is not None and high > maxVolt):
                return (f'{name} would need {low:.3g} to {high:.3g} V, outside its '
                        f'{minVolt:g} to {maxVolt:g} V: choose a smaller region, '
                        'smaller pixels or a longer dwell.')
        return ''

    # ------------------------------------------------------------------
    # Panel edits
    # ------------------------------------------------------------------

    def setSimpleScanMode(self, mode: str):
        if mode not in (OVERVIEW, ACQUISITION):
            raise ValueError(f'Unknown mode {mode!r}')
        if self._isBusy():
            self._view.showMessage('Stop the scan before switching modes.', error=True)
            self._pushToView()
            return
        state = self._simple()
        state['mode'] = mode
        if mode == OVERVIEW:
            state['regionRequested'] = False
        self._view.setLive(mode == OVERVIEW)
        self._pushToView()
        self._syncRecordingAcquisitionOwnership()
        self._scheduleEstimate()

    # ------------------------------------------------------------------
    # Save and Timepoints: the Simple MoNaLISA page's, for the acquisition
    # (ScanControllerSimpleMoNaLISA, same names). Start then records through
    # Recording's own transaction; Overview is never saved from here.
    # ------------------------------------------------------------------

    def _connectSaveAndTimepoints(self):
        self.__dict__['_recordedSeriesActive'] = False
        toggled = getattr(self._view, 'sigSaveAcquisitionToggled', None)
        if toggled is None:
            return
        toggled.connect(self._onSaveAcquisitionToggled)
        self._view.sigScanSeriesSettingsEdited.connect(self._onScanSeriesSettingsEdited)
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        changed = getattr(workflow, 'sigScanSeriesSettingsChanged', None)
        if changed is not None:
            changed.connect(self._onScanSeriesSettingsChanged)
        activity = getattr(workflow, 'sigScanSeriesActivityChanged', None)
        if activity is not None:
            activity.connect(self._onScanSeriesActivityChanged)

    def _savesAcquisition(self) -> bool:
        """Start records: the simple page, Acquisition, Save ticked."""
        wants = getattr(self._view, 'saveAcquisitionRequested', None)
        return bool(self._onSimplePage() and self._simple()['mode'] == ACQUISITION
                    and callable(wants) and wants())

    def _syncScanSeriesSettings(self) -> None:
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        getter = getattr(workflow, 'get_scan_series_settings', None)
        if not callable(getter) or not hasattr(self._view, 'setScanSeriesSettings'):
            return
        settings = getter()
        self._view.setScanSeriesSettings(
            settings.timepoints, settings.interval_s, settings.single_file)
        activeFor = getattr(workflow, 'scan_series_active_for', None)
        active = bool(activeFor(self)) if callable(activeFor) else False
        self.__dict__['_recordedSeriesActive'] = active
        self._view.setAcquisitionSeriesActive(active)

    def _onScanSeriesSettingsEdited(self, timepoints, interval_s, single_file) -> None:
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        setter = getattr(workflow, 'set_scan_series_settings', None)
        if not callable(setter):
            return
        try:
            setter(timepoints=timepoints, interval_s=interval_s, single_file=single_file)
        except Exception as error:
            self._view.showMessage(f'Invalid timelapse cadence: {error}', error=True)
            self._syncScanSeriesSettings()

    def _onScanSeriesSettingsChanged(self, settings) -> None:
        self._view.setScanSeriesSettings(
            settings.timepoints, settings.interval_s, settings.single_file)

    def _onScanSeriesActivityChanged(self, source, active) -> None:
        if source is not self:
            return
        self.__dict__['_recordedSeriesActive'] = bool(active)
        self._view.setAcquisitionSeriesActive(active)

    def _onSaveAcquisitionToggled(self, checked: bool) -> None:
        self._syncRecordingAcquisitionOwnership()

    def _setRecordingAcquisitionOwnership(self, active: bool) -> bool:
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        setter = getattr(workflow, 'set_recording_acquisition_owner', None)
        if not callable(setter):
            return not active
        try:
            return bool(setter(self, bool(active)))
        except Exception:
            self._logger.warning('Could not update Recording acquisition ownership.',
                                 exc_info=True)
            return False

    def _syncRecordingAcquisitionOwnership(self) -> None:
        """Recording's acquisition is this panel's while Start would record
        (one panel at a time); otherwise it is let go."""
        if not hasattr(self._view, 'setSaveAcquisitionRequested'):
            return
        wants = self._savesAcquisition()
        if self._setRecordingAcquisitionOwnership(wants):
            return
        if wants:
            self._view.setSaveAcquisitionRequested(False)
            self._view.showMessage(
                'Recording acquisition is already configured by another scan widget.',
                error=True)

    def runScan(self) -> None:
        """Start. With Save ticked in Acquisition it is Recording's
        "Acquire and save": one recorded scan, or the timelapse."""
        if self._onSimplePage() and self.__dict__.get('_recordedSeriesActive', False):
            # Between two timepoints nothing runs, but the timelapse owns the
            # scanners: a scan of its own would run inside it.
            self._view.showMessage(
                'A recorded timelapse of this panel runs: press Stop to end it first.',
                error=True)
            return None
        if not self._savesAcquisition():
            return super().runScan()
        if not self.cloakOwnsBackend():
            self._view.showMessage('Select a simple profile before acquiring.', error=True)
            return None
        try:
            result = self._commChannel.recordingWorkflow.record_scan_series(
                self, self._pointDetectorNames(), use_series=self._view.scanSeriesEnabled())
        except Exception as error:
            self._view.showMessage(f'Could not start recorded acquisition: {error}', error=True)
            return None
        if not result.accepted:
            self._view.showMessage(
                f'Could not start recorded acquisition: {result.reason}', error=True)
        else:
            self._view.showMessage('')
        return result

    def _onStopClicked(self):
        """The common Stop; between two timepoints of this panel's recorded
        timelapse (no scan runs) it ends the timelapse."""
        if (self._onSimplePage() and not self._isBusy()
                and self.__dict__.get('_recordedSeriesActive', False)):
            def seriesStop():
                workflow = getattr(self._commChannel, 'recordingWorkflow', None)
                stop = getattr(workflow, 'stop_scan_series', None)
                if callable(stop) and stop(self):
                    self._view.showMessage('Stopping the timelapse.')
                    return True
                self._view.showMessage('Could not stop the recorded timelapse.', error=True)
                return False
            request_common_stop(self._commChannel, fallback=seriesStop)
            coordinator = stop_coordinator_of(self._commChannel)
            state = coordinator.state() if coordinator is not None else None
            if state is not None and state.stage == STOP_GRACEFUL:
                self._view.showMessage(f'{state.message}\u2026 Click Stop again to stop now.')
            return
        return super()._onStopClicked()

    def setScanPage(self, page: str, discardAdvanced: bool = False) -> bool:
        switched = super().setScanPage(page, discardAdvanced=discardAdvanced)
        self._syncRecordingAcquisitionOwnership()
        return switched

    def _onOverviewChannelChanged(self, index: int):
        state = self._simple()
        state['overviewChannel'] = max(0, int(index))
        state['overview'] = self._planOverview()
        self._pushToView()
        self._scheduleEstimate()

    # -- a plan from code (the smart pipeline's run-scan action) ------------------

    def applyOverviewPlan(self, *, field_um=None, lasers=None):
        """ Put the panel on the overview page, with ``field_um`` and the
        overview's lasers when given; the plan is rebuilt at once. """
        if self._isBusy():
            raise RuntimeError('the Scan panel is busy (a scan is running or being released)')
        state = self._simple()
        if lasers:
            acquisition = state['acquisition']
            channels = acquisition.channels or ()
            if channels[:1] != ((tuple(lasers)),):
                self._onAcquisitionEdited(dataclasses.replace(acquisition, channels=(tuple(lasers),) + channels[1:]))
            state['overviewChannel'] = 0
        if field_um:
            state['overviewFieldUm'] = float(field_um)
        self._replanOverview()
        self.setSimpleScanMode(OVERVIEW)

    def applyAcquisitionPlan(self, *, centres_um=None, length_um=None, step_um=None, dwell_s=None, lasers=None):
        """ Put the panel on the acquisition page with a region centred at
        ``centres_um`` (axis -> µm; axes not named keep their centre), of
        ``length_um`` at ``step_um``, the dwell and the one channel of
        ``lasers`` when given.

        ``length_um`` and ``step_um`` are each a number, for the axes named in
        ``centres_um`` (a pipeline step's mapped ``axes``), or without centres
        for the lateral axes (those of the overview image a box is drawn on);
        or a mapping axis -> µm. A number never changes another axis: a
        Z-stack keeps its own length and step unless the step maps Z. The region is clamped to the scanners' range
        (a length longer than the range becomes the range) and the dwell to
        what the fast axis allows. """
        if self._isBusy():
            raise RuntimeError('the Scan panel is busy (a scan is running or being released)')
        state = self._simple()
        plan = state['acquisition']
        limits = state['limits']
        regions = dict(plan.regions)
        ranges = {axis.name: axis.range_um for axis in limits.axes if axis.range_um is not None}
        lateral = (set(centres_um) if centres_um
                   else set(getattr(limits, 'overview_axes', ()) or ()))

        def forAxis(value, device):
            if isinstance(value, Mapping):
                return value.get(device)
            return value if device in lateral else None

        for device, region in regions.items():
            centre = float((centres_um or {}).get(device, region.center_um))
            step = forAxis(step_um, device)
            length = forAxis(length_um, device)
            step = float(step) if step else region.step_um
            length = float(length) if length else region.length_um
            low, high = ranges.get(device, (centre - length, centre + length))
            length = min(length, high - low)
            centre = min(max(centre, low + length / 2), high - length / 2)
            regions[device] = dataclasses.replace(region, center_um=centre, length_um=length, step_um=step)
        changes = {'regions': regions}
        if dwell_s:
            changes['dwell_s'] = float(dwell_s)
        if lasers:
            changes['channels'] = (tuple(str(name) for name in lasers),)
        self._onAcquisitionEdited(dataclasses.replace(plan, **changes))
        self.setSimpleScanMode(ACQUISITION)

    def _onAcquisitionEdited(self, plan: SimpleScanPlan):
        state = self._simple()
        limits = state['limits']
        plan = normalize_plan(plan)
        if plan.dims:
            fast = plan.dims[0]
            step = plan.regions[fast].step_um
            shortest = limits.min_dwell_s(fast, step)
            dwell = snap_dwell_s(min(max(plan.dwell_s, shortest), limits.max_dwell_s),
                                 limits.sample_rate, minimum=shortest)
            plan = dataclasses.replace(plan, dwell_s=dwell)
        channelsChanged = plan.channels != state['acquisition'].channels
        state['acquisition'] = plan
        if channelsChanged:
            state['overview'] = self._planOverview()
        self._pushToView()
        self._scheduleEstimate()
        self._scheduleMirror()
        try:
            self.updateScanStageAttrs()
            self.updateScanTTLAttrs()
        except Exception:
            self._logger.debug('Updating shared scan attributes failed', exc_info=True)

    # ------------------------------------------------------------------
    # The rectangle in the viewer (plan §5.5)
    # ------------------------------------------------------------------

    def setReferenceDetector(self, name: str):
        """Draw and show the rectangle on this detector's live image."""
        if name not in self._pointDetectorNames():
            raise ValueError(f'{name!r} is not a point detector of this setup')
        self._simple()['reference'] = name
        self._view.setReferenceDetector(name)
        self._pushRegion()

    def _onScanGeometryShown(self, detectorName, shown):
        state = self._simple()
        previous = state['shown'].get(detectorName)
        state['shown'][detectorName] = shown
        # Every Live frame is a new iteration; the rectangle moves only when
        # the pixels land somewhere else.
        if detectorName == state['reference'] and _placement(shown) != _placement(previous):
            self._pushRegion()

    def _shownReference(self):
        state = self._simple()
        return state['shown'].get(state['reference'])

    def _regionExtents(self, shown) -> dict:
        """The acquisition's (low, high) per axis the shown image spans; a
        parked axis is a zero-width extent. None if one of them is neither."""
        plan = self._withCurrentPark(self._simple()['acquisition'])
        extents = {}
        for axis in shown.geometry.axes:
            if axis.device in plan.dims:
                region = plan.regions[axis.device]
                half = region.length_um / 2.0
                extents[axis.device] = (region.center_um - half, region.center_um + half)
            elif axis.device in plan.park:
                extents[axis.device] = (plan.park[axis.device],) * 2
            else:
                return None
        return extents

    def _pushRegion(self):
        state = self._simple()
        reference = state['reference']
        shown = self._shownReference()
        if not self._view.hasViewer():
            self._view.setDrawing(False, 'This setup has no image viewer.')
        elif reference is None:
            self._view.setDrawing(False, 'No point detector is configured.')
        elif shown is None:
            self._view.setDrawing(
                False, f'{reference} shows no scanned image yet: start the overview first.')
        else:
            self._view.setDrawing(True)
        visible = state['regionRequested']
        extents = self._regionExtents(shown) if visible and shown is not None else None
        self._view.showRegion(
            extents_to_rectangle(extents, shown) if extents is not None else None)

    def _onDrawClicked(self):
        self._simple()['regionRequested'] = True
        self._pushRegion()

    def _onRegionAccepted(self):
        """The rectangle is the region already (every edit is adopted as it
        lands); accepting only takes it, and its layer, off the viewer."""
        self._simple()['regionRequested'] = False
        self._pushRegion()
        self._view.showMessage('Region accepted.')

    def _onRegionDrawn(self, vertices):
        """A rectangle drawn, moved or resized on the reference layer.

        Every shown axis the acquisition scans takes the rectangle's extent,
        snapped to whole steps; a shown axis it does not scan is parked at
        the rectangle's centre (an XZ scan drawn on an XY image, plan §5.4).
        """
        state = self._simple()
        limits = state['limits']
        shown = self._shownReference()
        if shown is None:
            self._view.showMessage(
                'The live image has no scan geometry to draw on: start the overview '
                'first.', error=True)
            self._pushRegion()
            return
        plan = state['acquisition']
        regions = dict(plan.regions)
        park = dict(plan.park)
        for device, (low, high) in rectangle_to_extents(vertices, shown).items():
            if device not in limits.axis_names:
                continue
            reach = limits.axis(device).range_um
            if reach is not None:
                low, high = (min(max(v, reach[0]), reach[1]) for v in (low, high))
            centre = (low + high) / 2.0
            if device in plan.dims:
                step = regions[device].step_um
                regions[device] = AxisRegion(centre, snap_length_um(high - low, step), step)
            else:
                park[device] = centre
        self._onAcquisitionEdited(dataclasses.replace(plan, regions=regions, park=park))
        if self._isBusy():
            self._view.showMessage(
                'Region set. Stop the overview, then Start to acquire it.')
        else:
            self.setSimpleScanMode(ACQUISITION)
            self._view.showMessage('Region set.')

    # ------------------------------------------------------------------
    # Readouts
    # ------------------------------------------------------------------

    def _scheduleEstimate(self):
        timer = self.__dict__.get('_estimateTimer')
        if timer is not None:
            timer.start()

    def _refreshEstimate(self):
        state = self._simple()
        plan = self.currentPlan()
        limits = state['limits']
        refusal = power_refusal(plan, limits)
        estimate = None
        if not refusal and not plan.channels and limits.gates:
            refusal = 'Choose at least one laser.'
        analog, digital = plan_to_dicts(plan, limits)
        if not refusal:
            refusal = self._get_scan_designer().signalLengthRefusal(analog, self._setupInfo)
        if not refusal:
            try:
                estimate = self._estimateFrameS(analog, digital)
            except ScanDesignRefusedError as error:
                refusal = str(error)
        if not refusal:
            refusal = self._voltageRefusal(analog, digital)
        state['frameEstimateS'] = estimate
        steps = len(plan.channels)
        note = (f'{steps} line passes per line, one per channel.'
                if steps > 1 else '')
        self._view.setEstimate(estimate, None, note, refusal)

    def _pushToView(self):
        state = self._simple()
        limits = state['limits']
        acquisition = state['acquisition']
        coarse, fine = self._pixelRange(acquisition.channels)
        fast = acquisition.dims[0] if acquisition.dims else limits.axis_names[0]
        step = acquisition.regions[fast].step_um if acquisition.dims else coarse
        self._view.setSimpleScanState(
            mode=state['mode'],
            overview=state['overview'],
            overviewChannel=state['overviewChannel'],
            overviewSize=(state['overviewFieldUm'], *limits.overview_size_range_um()),
            acquisition=acquisition,
            pixelRange=(coarse, fine),
            dwellRange=(limits.min_dwell_s(fast, step), limits.max_dwell_s),
        )
        self._pushRegion()

    def _detectorNote(self) -> str:
        kinds = {}
        for name, info in self._setupInfo.detectors.items():
            kind = _POINT_DETECTOR_KINDS.get(getattr(info, 'managerName', ''))
            if kind:
                kinds[name] = kind
        if not kinds:
            return 'No point detector is configured.'
        note = 'Every point detector records every channel'
        if 'PMT' in kinds.values():
            note += '; a PMT adds the channels into one image'
        return note + '.'


# Copyright (C) 2020-2026 ImSwitch developers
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
