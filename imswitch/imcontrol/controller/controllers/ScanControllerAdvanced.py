import copy
import json
import time
import traceback
from typing import Dict, Any

import numpy as np

from imswitch.imcontrol.model.managers.NidaqManager import TIMER_COUNTER_RATE_HZ
from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import lag_note, slice_pause_note
from qtpy import QtCore
from imswitch.imcommon.model import APIExport
from imswitch.imcontrol.model.beta_scan_timing import beta_scan_timing_ui_warning
from imswitch.imcontrol.model import (
    LaserScanPowerControl,
    LaserScanState,
    getWidgetStatePersistence,
)
from imswitch.imcontrol.model.scan_program.engine import device_digital_line
from imswitch.imcontrol.model.scan_frame import FRAME_GEOMETRY_KEY, frame_geometry_from_scan
from imswitch.imcontrol.model.scan_parameters import (
    lag_report,
    samples_for_duration,
    seed_scan_delays_from_setup,
    AdvancedScanParameterSerializer,
    pixels_for_length_step,
)
from imswitch.imcontrol.model.scan_program import PolicyError, resolve_policy
from imswitch.imcontrol.model.scan_program.advanced import (
    AdvancedConversionError, axis_order_refusal, program_scan_signals, scan_timing_policy,
    schedule_summary, timing_note, uses_program_features, parse_axis_order,
)
from ..basecontrollers import SuperScanController
from ..setup_mode_apply_refusal import ComponentStateRefusal

# Optional: only if you want wavelength-based colors like MoNaLISA
from imswitch.imcommon.view.guitools import colorutils
from ...model import ScanDesignRefusedError, SignalDesignerFactory
from ._acquisition_layout_source import (
    build_advanced_scan_layouts,
    physical_kind_overrides,
    scan_devices,
    scan_directions,
    scan_driven_detector_names,
    validate_detector_edge_counts,
)


SCAN_PROGRESS_INTERVAL_MS = 250


def scan_duration_s(scanInfoDict):
    """Seconds one scan iteration takes on the card, or None if unknown.

    ``tot_scan_time_s`` when the designer reports it (Galvo), otherwise the
    sample count times the sample period (the contract's default for
    ``tot_scan_time_s`` is 0).
    """
    info = scanInfoDict or {}
    try:
        total = float(info.get("tot_scan_time_s") or 0.0)
        if total <= 0:
            total = (
                float(info.get("scan_samples_total") or 0)
                * float(info.get("scan_time_step") or 0.0)
            )
    except (TypeError, ValueError):
        return None
    return total if total > 0 else None


def _format_seconds(seconds):
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}:{seconds:02d}"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


#: What the removed ``changed3StepDelayPar`` script call says.
D3_REMOVED_MESSAGE = (
    'changed3StepDelayPar was removed with the D3 field of the Advanced scan '
    'panel. The pause before each slice of a 3-D galvo scan now comes from the '
    'slice positioner\'s settleTimeS (seconds) in its managerProperties in the '
    'setup. A setup\'s scan.scanDesignerParams.d3step_delay and a per-scan '
    'd3step_delay scan parameter (microseconds) are still honoured by the galvo '
    'scan designer; the longest pause wins.'
)


def scan_progress(elapsed_s, duration_s, frame, show_frame):
    """``(fraction, text)`` for the progress bar; fraction None = unknown."""
    prefix = f"Frame {frame} · " if show_frame else ""
    if duration_s is None:
        return None, f"{prefix}{_format_seconds(elapsed_s)}"
    if elapsed_s >= duration_s:
        return 1.0, f"{prefix}finishing…"
    return (
        elapsed_s / duration_s,
        f"{prefix}{_format_seconds(elapsed_s)} / {_format_seconds(duration_s)}",
    )


class ScanControllerAdvanced(SuperScanController):
    """
    Controller for a point-scan widget with:
      - line-step laser combinations (repeat same line multiple times with different device enables)
      - optional advanced intra-pixel pulse timing per device per linestep
      - TTL preview graph (stationary TTL generation, no scanInfo required)

    Digital parameter dict format (new, no backwards compat):
      target_device: list[str]
      n_linesteps: int
      linestep_enable: dict[str, list[bool]]
      pulse_starts_s: dict[str, list[list[float]]]
      pulse_ends_s: dict[str, list[list[float]]]
      sequence_time: float   # dwell time per pixel (sec)
      advanced_mode: bool
    """

    setupModeGroupedScan = True


    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # The last full scan design and the parameters that produced it, so a
        # recording's layout query, the run that follows it and repeated scan
        # frames all share one build instead of regenerating identical signals.
        self._designCache = None

        # Widget-state <-> scan-dict translation lives in a controller-free,
        # unit-testable serializer (audit 07). The controller binds widgets to it.
        self._scanParams = AdvancedScanParameterSerializer()

        # ---- widget init ----
        # Keep the Base signature (pos, TTL devices)
        self._widget.initControls(
            self.positioners.keys(),
            self.TTLDevices.keys(),
            "ms"
        )

        # Grey out TTL devices the scan engine cannot drive (plan §3.3); the
        # run refuses them in _make_full_scan.
        self._widget.setTTLAvailability(*self._ttlAvailability())
        # Visit orders other than forward are built for stepped scans (M2).
        if hasattr(self._widget, 'setAxisOrderAvailability'):
            self._widget.setAxisOrderAvailability(*self._axisOrderAvailability())

        # Tell the widget which TTL devices support per-linestep analog power (AO channel present)
        try:
            power_capable = []
            for name, info in getattr(self._setupInfo, "lasers", {}).items():
                ao = getattr(info, "analogChannel", None)
                if ao not in (None, "None"):
                    power_capable.append(name)
            self._widget.setLinestepPowerCapableDevices(power_capable)
        except Exception:
            self._logger.debug("Could not detect power-capable devices:\n%s", traceback.format_exc())

        # The setup's first dwell and delays, and the clock the dwell counts
        # on. Only now: setting a field emits the change signals the base
        # class wired to the shared-attribute updates, which read the whole
        # panel through the serializer and the controls built above (seeded
        # earlier, every setup with a dwell_ms logged an AttributeError).
        seed_scan_delays_from_setup(self._widget, self._setupInfo)
        if hasattr(self._widget, 'setScanClock'):
            self._widget.setScanClock(self._setupInfo.scan.sampleRate)

        # ---- initial state ----
        self.updatePixels()
        self.updateScanStageAttrs()
        self.updateScanTTLAttrs()

        # ---- plotting hooks (optional, depends on your widget) ----
        for sig_name in ("sigSeqTimeParChanged", "sigSignalParChanged"):
            sig = getattr(self._widget, sig_name, None)
            if sig is not None:
                sig.connect(self.plotSignalGraph)
                # The dwell and the line program decide the timing note.
                sig.connect(self._refreshTimingNote)
        if hasattr(self._widget, 'sigStageParChanged'):
            self._widget.sigStageParChanged.connect(self.updatePixels)
        if hasattr(self._widget, "sigPlotScanClicked"):
            self._widget.sigPlotScanClicked.connect(self.plotScanCurves)
        if hasattr(self._widget, "sigSeqTimeParChanged"):
            self._widget.sigSeqTimeParChanged.connect(self._refreshBetaTimingWarning)
        self._refreshBetaTimingWarning()

        # Try initial plot
        try:
            self.plotSignalGraph()
        except Exception:
            self._logger.debug("[ScanControllerAdvanced] initial plotSignalGraph failed:\n%s", traceback.format_exc())

        # Progress bar: elapsed card time of the running iteration, refreshed
        # by a timer while this controller owns a run. The timer stops itself
        # once the run is released, whichever way it ended.
        self._progressRun = None
        self._progressFrame = 0
        self._progressStarted = None
        self._progressDuration = None
        self._progressTimer = QtCore.QTimer(self)
        self._progressTimer.setInterval(SCAN_PROGRESS_INTERVAL_MS)
        self._progressTimer.timeout.connect(self._updateScanProgress)
        self._scanEngine.sigScanStarted.connect(
            self._onScanIterationStarted
        )

        # Register for widget state persistence
        getWidgetStatePersistence().register('Scan', self)

    # ---------------------------------------------------------------------
    # Internal helpers: designer instances (no ScanManager in this branch)
    # ---------------------------------------------------------------------

    def _refreshBetaTimingWarning(self):
        show = getattr(self._widget, 'setStageTimingWarning', None)
        if not callable(show):
            return
        scan = getattr(self._setupInfo, 'scan', None)
        if scan is None or scan.scanDesigner != 'BetaScanDesigner':
            show()
            return
        try:
            dwell = self._widget.getSeqTimePar()
        except (ValueError, TypeError):
            dwell = None
        message, details = beta_scan_timing_ui_warning(
            scan.scanDesignerParams, dwell
        )
        show(message, details)

    def _get_scan_designer(self):
        if not getattr(self._setupInfo, "scan", None):
            raise RuntimeError("setupInfo.scan is not defined; cannot scan")
        return SignalDesignerFactory(self._setupInfo.scan.scanDesigner)

    def _get_ttl_designer(self):
        if not getattr(self._setupInfo, "scan", None):
            raise RuntimeError("setupInfo.scan is not defined; cannot scan")
        return SignalDesignerFactory(self._setupInfo.scan.TTLCycleDesigner)

    #: What the panel says when the scan engine drives no TTL device at all.
    ANALOG_ONLY_NOTE = ('This scanner has no digital lines: the scan does not switch lasers. '
                        'Set them in the Laser panel.')

    def _ttlAvailability(self):
        """``({device: reason}, note)`` for the TTL devices the scan engine
        does not drive, and the analog-only note when it drives none."""
        engine = self._engineForScans()
        # The Advanced scan plays on the leading engine alone: a line a
        # follower owns is not driven by it (review 2026-10-16).
        player = getattr(engine, 'leader', None) or engine
        unavailable = {}
        for name, info in self.TTLDevices.items():
            line = device_digital_line(info)
            if line is not None and not player.owns(line):
                unavailable[name] = (f'{name} is wired to {line}, which the scan engine '
                                     f'{player.name!r} does not drive.')
        drivable = [name for name in self.TTLDevices if name not in unavailable]
        return unavailable, (self.ANALOG_ONLY_NOTE if not drivable else '')

    def _refuseUndrivenTTL(self, TTLParameters):
        """Refuse a scan that fires a TTL device the engine does not drive.
        Today such a line was dropped silently: the laser never fired."""
        devices = getattr(self, 'TTLDevices', None) or {}
        if not any(name in devices for name in TTLParameters.get('target_device', ())):
            return
        unavailable, _ = self._ttlAvailability()
        named = [name for name in TTLParameters.get('target_device', ()) if name in unavailable]
        if named:
            raise ScanDesignRefusedError(' '.join(unavailable[name] for name in named)
                                         + ' Remove it from the scan, or wire it to this engine.')

    def _make_full_scan(self, scanParameters, TTLParameters):
        """
        Constructs the full scan from scan parameters using the set parameters in the ScanWidgetAdvanced
        Returns:
          signalDict = {'scanSignalsDict': ..., 'TTLCycleSignalsDict': ...}
          scanInfoDict
        Raises ScanDesignRefusedError, with the reason, when the scan designer
        refuses the scan (too long, voltages outside a scanner's range).
        """
        self._refuseUndrivenTTL(TTLParameters)
        scan_des = self._get_scan_designer()
        ttl_des = self._get_ttl_designer()

        # --- stage / analog ---
        stage_param = self._stage_parameters(scanParameters, TTLParameters)

        # optional guard (like Base)
        if hasattr(scan_des, "signalLengthRefusal"):
            refusal = scan_des.signalLengthRefusal(scanParameters, self._setupInfo)
            if refusal:
                raise ScanDesignRefusedError(refusal)

        scanSignalsDict, positions, scanInfoDict = scan_des.make_signal(stage_param, self._setupInfo)
        try:
            programmed = uses_program_features(stage_param, stage_param)
        except AdvancedConversionError as error:
            raise ScanDesignRefusedError(str(error)) from error
        if programmed:
            # An interleaved order or an intra-pixel move: the analog
            # waveforms come from the scan-program interpreter (plan M2).
            scanSignalsDict, scanInfoDict = program_scan_signals(
                stage_param, self._setupInfo, scanSignalsDict, scanInfoDict,
                digital=self._ttl_parameters_without_positioners(TTLParameters))

        # Voltage compliance, like the Base makeFullScan: refuse waveforms
        # outside a scanner's configured minVolt/maxVolt. Without this the
        # only remaining bound is the NI-DAQ task's generic +-10 V range, so
        # e.g. a Z scan centered at 0 um on a 0..10 V piezo would reach the
        # hardware.
        if hasattr(scan_des, "signalCompatibilityRefusal"):
            refusal = scan_des.signalCompatibilityRefusal(
                scanParameters, self._setupInfo, scanInfoDict
            )
            if refusal:
                raise ScanDesignRefusedError(refusal)
        elif hasattr(scan_des, "checkSignalComp"):
            if not scan_des.checkSignalComp(
                scanParameters, self._setupInfo, scanInfoDict
            ):
                raise ScanDesignRefusedError(
                    "Signal voltages outside scanner ranges: try scanning a "
                    "smaller ROI or a slower scan."
                )

        # --- TTL / digital ---
        ttl_param = copy.deepcopy(getattr(self._setupInfo.scan, "TTLCycleDesignerParams", {}))
        ttl_param.update(self._ttl_parameters_without_positioners(TTLParameters))

        TTLCycleSignalsDict, scanInfoDict = ttl_des.make_signal(ttl_param, self._setupInfo, scanInfoDict)

        # scanInfoDict is already a complete ScanInfoContract dict from the scan designer.
        # No normalization or finalization needed.

        # Inject per-linestep analog power waveforms for AO-capable lasers (constant within each line)
        if TTLParameters.get("advanced_mode", False):
            try:
                self._inject_linestep_power_ao(
                    scanSignalsDict, TTLCycleSignalsDict, scanInfoDict, TTLParameters
                )
            except Exception:
                self._logger.debug(
                    "[ScanControllerAdvanced] inject linestep power failed:\n%s",
                    traceback.format_exc()
                )

        signalDict = {
            "scanSignalsDict": scanSignalsDict,
            "TTLCycleSignalsDict": TTLCycleSignalsDict,
        }

        self._log_linestep_scan_diagnostics(
            TTLParameters=TTLParameters,
            scanSignalsDict=scanSignalsDict,
            TTLCycleSignalsDict=TTLCycleSignalsDict,
            scanInfoDict=scanInfoDict,
        )

        self._lastScanInfoDict = scanInfoDict
        self._lastSignalDict = signalDict
        self._lastTTLCycleSignalsDict = signalDict.get("TTLCycleSignalsDict", None)
        self._lastTTLParameters = copy.deepcopy(TTLParameters)

        # Where the pixels of this scan are, for the scan-driven detectors'
        # frames (a smart pipeline maps detections back to scanner positions
        # with it). A design the helper cannot describe files none.
        if FRAME_GEOMETRY_KEY not in scanInfoDict:
            try:
                scanInfoDict[FRAME_GEOMETRY_KEY] = frame_geometry_from_scan(
                    scanParameters, scanInfoDict
                ).to_dict()
            except Exception:  # noqa: BLE001 - geometry is a convenience, never a refusal
                pass

        return signalDict, scanInfoDict

    def _axisOrderAvailability(self):
        refusal = axis_order_refusal(self._setupInfo)
        return not refusal, refusal

    # ------------------------------------------------------------------
    # Timing policy (plan §2.6): saved with the scan, shown on the panel
    # ------------------------------------------------------------------

    def getComponentState(self) -> dict:
        state = super().getComponentState()
        # Additive: a file without it is a legacy Advanced scan, which runs
        # under advanced-compatible-v1.
        state['timingPolicy'] = scan_timing_policy(self._stage_parameters(
            state['analogParameterDict'], state['digitalParameterDict']))
        return state

    def _prepareMergedScanSetupState(self, state):
        stage = self._stage_parameters(state['analogParameterDict'], state['digitalParameterDict'])
        for order in stage.get('axis_order') or ():
            parse_axis_order(order)
        if uses_program_features(stage, stage):
            refusal = axis_order_refusal(self._setupInfo)
            if refusal:
                raise ValueError(refusal)
        state['timingPolicy'] = scan_timing_policy(stage)
        return state

    def applyComponentState(self, state, *, applyMode):
        if isinstance(state, dict) and 'timingPolicy' in state:
            try:
                resolve_policy(state['timingPolicy'])
            except PolicyError as error:
                return [ComponentStateRefusal(f'{error} Scan state was not applied.')]
        return super().applyComponentState(state, applyMode=applyMode)

    def _refreshTimingNote(self):
        if getattr(self, 'settingParameters', False):
            return
        self.getParameters()
        self._updateTimingNote()

    def _updateTimingNote(self):
        if not hasattr(self._widget, 'setTimingNote'):
            return
        try:
            note = timing_note(
                self._stage_parameters(self._analogParameterDict, self._digitalParameterDict),
                self._setupInfo.scan.sampleRate,
                self._ttl_parameters_without_positioners(self._digitalParameterDict),
                self._setupInfo)
        except Exception as error:
            note = f'Timing: {error}'
        if getattr(self._setupInfo.scan, 'scanDesigner', None) == 'GalvoScanDesigner':
            try:
                settle = slice_pause_note(self._analogParameterDict, self._setupInfo)
            except Exception:
                settle = ''
            try:
                lag = lag_note(self._analogParameterDict.get('phase_delay', 0),
                               self._setupInfo.scan.sampleRate, self._detectorTimerRateHz())
            except Exception:
                lag = ''
            for extra in (settle, lag):
                if extra:
                    note = f'{note} {extra}'.strip()
        self._widget.setTimingNote(note)

    def _detectorTimerRateHz(self):
        """The rate the point detectors sample on: the NI-DAQ manager's
        timer, else the setup's nidaq.detectionRateHz, else its default."""
        try:
            return float(self._master.nidaqManager.timerRateHz)
        except (AttributeError, TypeError, ValueError):
            rate = getattr(getattr(self._setupInfo, 'nidaq', None), 'detectionRateHz', None)
            return float(rate) if rate else TIMER_COUNTER_RATE_HZ

    def _log_linestep_scan_diagnostics(
        self,
        *,
        TTLParameters,
        scanSignalsDict,
        TTLCycleSignalsDict,
        scanInfoDict,
    ):
        """Log the flattened-line contract at the Advanced Scan boundary."""
        requested_steps = max(
            1, int((TTLParameters or {}).get("n_linesteps", 1))
        )
        if requested_steps <= 1:
            return

        scan_dims = [
            int(value) for value in scanInfoDict.get("img_dims", [])
        ]
        scan_steps = max(
            1, int(scanInfoDict.get("n_linesteps", 1))
        )
        ui_ny = (TTLParameters or {}).get("Ny")
        physical_ny = scan_dims[1] if len(scan_dims) > 1 else None
        expected_line_periods = (
            int(np.prod(scan_dims[1:], dtype=np.int64)) * scan_steps
            if len(scan_dims) > 1 else None
        )

        line_clock = np.asarray(
            (TTLCycleSignalsDict or {}).get("line_clock", []),
            dtype=bool,
        ).reshape(-1)
        line_clock_edges = (
            int(bool(line_clock[0]))
            + int(np.count_nonzero(line_clock[1:] & ~line_clock[:-1]))
            if line_clock.size else None
        )
        scan_total = int(scanInfoDict.get("scan_samples_total", 0))
        stage_lengths = {
            name: int(np.asarray(signal).size)
            for name, signal in (scanSignalsDict or {}).items()
        }
        ttl_lengths = {
            name: int(np.asarray(signal).size)
            for name, signal in (TTLCycleSignalsDict or {}).items()
        }

        mismatches = []
        if scan_steps != requested_steps:
            mismatches.append(
                f"requested_S={requested_steps}!=scan_S={scan_steps}"
            )
        if (
            ui_ny is not None
            and physical_ny is not None
            and int(ui_ny) != physical_ny
        ):
            mismatches.append(f"UI_Ny={ui_ny}!=physical_Ny={physical_ny}")
        if (
            line_clock_edges is not None
            and expected_line_periods is not None
            and line_clock_edges != expected_line_periods
        ):
            mismatches.append(
                f"line_edges={line_clock_edges}"
                f"!=expected={expected_line_periods}"
            )
        wrong_stage_lengths = {
            name: length for name, length in stage_lengths.items()
            if length != scan_total
        }
        wrong_ttl_lengths = {
            name: length for name, length in ttl_lengths.items()
            if length != scan_total
        }
        if wrong_stage_lengths:
            mismatches.append(f"stage_lengths={wrong_stage_lengths}")
        if wrong_ttl_lengths:
            mismatches.append(f"TTL_lengths={wrong_ttl_lengths}")

        self._logger.info(
            "[LineStepDiag][AdvancedScan] requested_S=%s scan_S=%s "
            "UI_Ny=%s img_dims=%s expected_flat_lines=%s "
            "line_clock_edges=%s scan_samples_total=%s "
            "scan_samples_d2_period=%s scan_samples=%s "
            "stage_lengths=%s TTL_lengths=%s status=%s",
            requested_steps,
            scan_steps,
            ui_ny,
            scan_dims,
            expected_line_periods,
            line_clock_edges,
            scan_total,
            scanInfoDict.get("scan_samples_d2_period"),
            scanInfoDict.get("scan_samples"),
            stage_lengths,
            ttl_lengths,
            "OK" if not mismatches else "MISMATCH: " + "; ".join(mismatches),
        )

    def _copy_positioner_line_program_to_stage_params(self, stage_param, TTLParameters):
        """Forward intra-pixel positioner program metadata to scan designers that understand it."""
        for key in (
            "intra_pixel_positioner_movement",
            "positioner_target_device",
            "positioner_linestep_enable",
            "positioner_movement_starts_s",
            "positioner_movement_ends_s",
            "positioner_step_size_um",
        ):
            if key in (TTLParameters or {}):
                stage_param[key] = copy.deepcopy(TTLParameters[key])

    def _ttl_parameters_without_positioners(self, TTLParameters):
        """Keep scanning positioners out of the TTL designer target list."""
        out = copy.deepcopy(TTLParameters or {})
        ttl_device_names = set(self.TTLDevices.keys())
        out["target_device"] = [
            dev for dev in list(out.get("target_device", []) or [])
            if dev in ttl_device_names
        ]

        for dict_key in (
            "linestep_enable",
            "pulse_starts_s",
            "pulse_ends_s",
            "linestep_power_percent",
        ):
            values = out.get(dict_key, None)
            if isinstance(values, dict):
                out[dict_key] = {
                    dev: value for dev, value in values.items()
                    if dev in ttl_device_names
                }

        return out

    def _stage_parameters(self, scanParameters, TTLParameters):
        """What the scan designer receives: the setup's designer params, the
        analog scan parameters, the line-step count and the positioner line
        program. Building, plotting and estimating a scan all start here."""
        stage_param = copy.deepcopy(getattr(self._setupInfo.scan, "scanDesignerParams", {}))
        stage_param.update(scanParameters)
        stage_param["n_linesteps"] = int((TTLParameters or {}).get("n_linesteps", 1))
        self._copy_positioner_line_program_to_stage_params(stage_param, TTLParameters)
        return stage_param

    def _make_scan_only(self, scanParameters, TTLParameters):
        scan_des = self._get_scan_designer()
        stage_param = self._stage_parameters(scanParameters, TTLParameters)
        return scan_des.make_signal(stage_param, self._setupInfo)

    def estimateScanTimeS(self):
        """Seconds one frame of the current scan takes, from the scan
        designer's estimate, or ``None`` when the designer cannot estimate.

        Nothing is built at full size and no hardware is touched, so this is
        cheap enough to follow a slider. Raises ScanDesignRefusedError, with
        the reason, for a design the designer would refuse.
        """
        self.getParameters()
        return self._get_scan_designer().estimateScanTime(
            self._stage_parameters(
                self._analogParameterDict, self._digitalParameterDict
            ),
            self._setupInfo,
        )

    def plotScanCurves(self):
        """Build and plot analog scan curves without starting hardware tasks."""
        try:
            if getattr(self, "settingParameters", False):
                return

            self.getParameters()
            try:
                include_ttl = bool(self._widget.isPlotTTLIncluded())
            except Exception:
                include_ttl = False

            ttlSignalsDict = None
            with self._positionSnapshotForScanDesign():
                if include_ttl:
                    try:
                        signalDict, scanInfoDict = self._make_full_scan(
                            self._analogParameterDict, self._digitalParameterDict
                        )
                    except ScanDesignRefusedError as error:
                        self._logger.warning(f"Nothing to plot: {error}")
                        return
                    scanSignalsDict = signalDict.get("scanSignalsDict", {})
                    ttlSignalsDict = signalDict.get("TTLCycleSignalsDict", {})
                else:
                    # The speed rule (P0) can refuse the scan-only design too.
                    try:
                        scanSignalsDict, _, scanInfoDict = self._make_scan_only(
                            self._analogParameterDict, self._digitalParameterDict
                        )
                    except ScanDesignRefusedError as error:
                        self._logger.warning(f"Nothing to plot: {error}")
                        return
            if not scanSignalsDict:
                self._logger.warning("No scan curves to plot")
                return

            ordered_devices = [
                dev for dev in self._analogParameterDict.get("scan_dim_target_device", [])
                if dev != "None" and dev in scanSignalsDict
            ]
            if not ordered_devices:
                ordered_devices = [
                    dev for dev in self._analogParameterDict.get("target_device", [])
                    if dev in scanSignalsDict
                ]
            if not ordered_devices:
                self._logger.warning("No active scan axes to plot")
                return

            import matplotlib.pyplot as plt

            n_axes = len(ordered_devices)
            fig, axes = plt.subplots(
                n_axes,
                1,
                sharex=True,
                squeeze=False,
                figsize=(12, max(3, 2.2 * n_axes)),
            )
            axes = axes[:, 0]

            sample_rate = float(getattr(self._setupInfo.scan, "sampleRate", 1.0))
            ttl_handles = []
            ttl_labels = []
            for ax, dev in zip(axes, ordered_devices):
                signal = np.asarray(scanSignalsDict[dev], dtype=float)
                t_s = np.arange(signal.size) / sample_rate
                ax.plot(t_s, signal, color="black", linewidth=0.8, label=dev)
                ax.set_ylabel(dev)
                ax.grid(True, alpha=0.25)

                if include_ttl and ttlSignalsDict:
                    handles, labels = self._plot_ttl_overlay_on_axis(
                        ax, ttlSignalsDict, sample_rate, signal.size, signal
                    )
                    if not ttl_handles:
                        ttl_handles = handles
                        ttl_labels = labels

            axes[-1].set_xlabel("Time (s)")
            if ttl_handles:
                fig.legend(
                    ttl_handles,
                    ttl_labels,
                    loc="upper right",
                    bbox_to_anchor=(0.99, 0.99),
                    fontsize="small",
                )
            fig.suptitle("Scan Curves" + (" + TTL" if include_ttl else ""))
            fig.tight_layout()
            try:
                fig.canvas.manager.set_window_title("ImSwitch Scan Curves")
            except Exception:
                pass
            plt.show(block=False)

            self._lastPlottedScanInfoDict = scanInfoDict
            self._lastPlottedScanSignalsDict = scanSignalsDict
            self._lastPlottedTTLCycleSignalsDict = ttlSignalsDict
        except Exception:
            self._logger.error("[ScanControllerAdvanced] plotScanCurves failed:\n%s", traceback.format_exc())

    def _plot_ttl_overlay_on_axis(self, ax, ttlSignalsDict, sample_rate, max_samples, scan_signal):
        """Overlay full-scan TTL traces from the scan curve start level."""
        ttl_devices = [
            dev for dev in self.TTLDevices.keys()
            if dev in (ttlSignalsDict or {})
        ]
        active_targets = set(self._digitalParameterDict.get("target_device", []) or [])
        if active_targets:
            ttl_devices = [dev for dev in ttl_devices if dev in active_targets]

        handles = []
        labels = []

        ymin, ymax = ax.get_ylim()
        if ymin == ymax:
            ymin -= 0.5
            ymax += 0.5
        yrange = ymax - ymin
        scan_signal = np.asarray(scan_signal, dtype=float)
        ttl_low = float(scan_signal[0]) if scan_signal.size else ymin
        ttl_high = ttl_low + (yrange / 3.0)

        for dev in ttl_devices:
            signal = np.asarray(ttlSignalsDict[dev], dtype=float)
            n = min(int(max_samples), signal.size)
            if n <= 0:
                continue

            t_s = np.arange(n) / sample_rate
            y = np.where(signal[:n] > 0, ttl_high, ttl_low)
            line, = ax.step(
                t_s,
                y,
                where="post",
                linewidth=0.9,
                alpha=0.85,
                color=self._ttl_plot_color(dev),
                label=dev,
            )
            handles.append(line)
            labels.append(dev)

        ax.set_ylim(min(ymin, ttl_low), max(ymax, ttl_high))
        return handles, labels

    def _ttl_plot_color(self, deviceName):
        try:
            if deviceName in getattr(self._setupInfo, "lasers", {}):
                return colorutils.wavelengthToHex(
                    self._setupInfo.lasers[deviceName].wavelength,
                    gamma=6.0,
                )
        except Exception:
            pass

        lowered = str(deviceName).lower()
        if "camera" in lowered or "cam" in lowered:
            return "#864f1c"
        return "#4dabf7"

    # ---------------------------------------------------------------------
    # Scan geometry interface consumed by BeadRecController
    # ---------------------------------------------------------------------

    def getDimsScan(self):
        """Return (x, y, z) pixel counts for each scan axis (0 if axis not active)."""
        self.getParameters()
        lengths = self._analogParameterDict.get('axis_length', [])
        stepSizes = self._analogParameterDict.get('axis_step_size', [])
        dims = []
        for i in range(min(3, len(lengths))):
            step = stepSizes[i] if i < len(stepSizes) else 0
            # round(len/step) via the canonical helper (0 = inactive axis) so the
            # recorded OME dims match the GUI count and the real scanned lines.
            dims.append(pixels_for_length_step(lengths[i], step) if step != 0 else 0)
        # pad to 3 elements
        while len(dims) < 3:
            dims.append(0)
        return tuple(dims[:3])

    def getScanStepSizes(self):
        """Return step sizes for the first 3 scan axes (matching getDimsScan() length).

        BeadRecController indexes into this list with a boolean mask derived from
        getDimsScan(), so both methods must return the same number of elements (3).
        Virtual axes beyond index 2 (e.g. timelapse, repeat) are excluded.
        """
        stepSizes = self._analogParameterDict.get('axis_step_size', [])
        result = list(stepSizes[:3])
        while len(result) < 3:
            result.append(0.0)
        return result

    def _layoutPulseCounts(self, detectorNames, conditionCount):
        """Count actual per-condition detector edges for one generated pixel."""
        parameters = self._ttl_parameters_without_positioners(
            self._digitalParameterDict
        )
        targets = set(parameters.get("target_device", ()))
        requested = targets.intersection(str(name) for name in detectorNames)
        if not requested:
            return {}

        forced = copy.deepcopy(parameters)
        masks = forced.setdefault("linestep_enable", {})
        for detector in requested:
            masks[detector] = [True] * conditionCount
        signals = self._get_ttl_designer().make_single_pixel_signal(
            forced, self._setupInfo
        )
        samplesPerPixel = max(1, samples_for_duration(
            float(parameters["sequence_time"]), float(self._setupInfo.scan.sampleRate)))
        counts = {}
        for detector in requested:
            signal = signals.get(detector)
            if signal is None:
                continue
            counts[detector] = tuple(
                self._countRisingEdges(
                    signal[
                        condition * samplesPerPixel:
                        (condition + 1) * samplesPerPixel
                    ]
                )
                for condition in range(conditionCount)
            )
        return counts

    def getNumScanPositions(self):
        """Scan positions of the current parameters (a recording asks this
        before anything else has rebuilt the dicts from the widget or cloak)."""
        self.getParameters()
        return super().getNumScanPositions()

    def getNumCamTTL(self):
        """Return the exact uniform detector-frame multiplier when expressible."""
        self.getParameters()
        conditionCount = max(
            1, int(self._digitalParameterDict.get("n_linesteps", 1))
        )
        detectorNames = tuple(self._setupInfo.detectors)
        pulseCounts = self._layoutPulseCounts(
            detectorNames, conditionCount
        )
        masks = self._digitalParameterDict.get("linestep_enable", {})
        yCount = max(1, int(self.getDimsScan()[1]))
        result = {}
        for detector, counts in pulseCounts.items():
            mask = tuple(bool(value) for value in masks.get(detector, ()))
            if len(mask) == conditionCount:
                result[detector] = sum(
                    count for count, enabled in zip(counts, mask) if enabled
                )
                continue
            if len(mask) == conditionCount * yCount:
                total = sum(
                    counts[index % conditionCount]
                    for index, enabled in enumerate(mask)
                    if enabled
                )
                if total % yCount == 0:
                    result[detector] = total // yCount
        return result

    def getAcquisitionLayouts(self, detectorNames):
        """Return line-step-aware layouts from the generated scan signals."""
        signalDict, scanInfo = self._buildScanSignals()
        if signalDict is None or scanInfo is None:
            raise RuntimeError(
                "Advanced scan signal generation did not produce layout metadata"
            )
        conditionCount = max(1, int(scanInfo.get("n_linesteps", 1)))
        layouts = build_advanced_scan_layouts(
            scanInfo,
            detectorNames,
            scan_source=type(self).__name__,
            detector_masks=self._digitalParameterDict.get(
                "linestep_enable", {}
            ),
            pulse_counts_by_condition=self._layoutPulseCounts(
                detectorNames, conditionCount
            ),
            scan_driven_detectors=scan_driven_detector_names(
                self, detectorNames
            ),
            directions=scan_directions(self, scanInfo),
            devices=scan_devices(self, scanInfo),
            kind_overrides=physical_kind_overrides(self, scanInfo),
        )
        validate_detector_edge_counts(
            layouts,
            signalDict.get("TTLCycleSignalsDict", {}),
        )
        return layouts

    # ---------------------------------------------------------------------
    # Parameters: UI -> dicts
    # ---------------------------------------------------------------------

    def getParameters(self):
        """
        Populates:
          self._analogParameterDict
          self._digitalParameterDict
        from widget state.

        Analog format kept compatible with GalvoScanDesigner expectedParameters.
        Digital format expected by AdvancedScanTTLCycleDesigner.
        """
        if getattr(self, "settingParameters", False):
            return

        self._analogParameterDict, self._positionersScan = (
            self._buildAnalogParameterDict()
        )
        self._digitalParameterDict = self._buildDigitalParameterDict(
            self._analogParameterDict
        )
        self._publishLaserScanState()

    def _buildAnalogParameterDict(self):
        """Serialize point-scan-compatible analog scan parameters from the widget."""
        return self._scanParams.build_analog(self._widget, self.positioners)

    def _pixelsForScanDevice(self, analogParameterDict, deviceName: str) -> int:
        """Return pixel count for a selected scan device from analog params."""
        return self._scanParams.pixels_for_scan_device(analogParameterDict, deviceName)

    def _buildDigitalParameterDict(self, analogParameterDict):
        """Serialize advanced TTL and line-step parameters from the widget."""
        return self._scanParams.build_digital(
            self._widget, analogParameterDict, self.positioners, self.TTLDevices
        )

    def _laserScanStateFromParameters(self, parameters=None):
        """Build semantic laser participation/AO ownership from scan state.

        ``target_device`` is the canonical Advanced Scan participation model:
        the serializer includes a TTL device when at least one line step (or
        an explicit pulse program) uses it.  A declared ``powerDevice`` is
        reported as part of the same active optical path even though it does
        not itself appear in the TTL target list.
        """
        parameters = parameters if parameters is not None else getattr(
            self, '_digitalParameterDict', {}
        )
        laserInfos = getattr(self._setupInfo, 'lasers', {}) or {}
        states = {}

        activeTargets = {
            str(name) for name in (parameters.get('target_device', ()) or ())
            if name in laserInfos
        }
        advancedMode = bool(parameters.get('advanced_mode', False))
        powerEnabled = parameters.get('linestep_power_enabled', {}) or {}
        powerPercent = parameters.get('linestep_power_percent', {}) or {}

        def powerControlFor(name):
            info = laserInfos.get(name)
            analogChannel = getattr(info, 'analogChannel', None) if info else None
            ownsAO = (
                advancedMode
                and name in powerPercent
                and analogChannel not in (None, 'None')
                # Missing flag is enabled for backward compatibility with
                # scans saved before the checkbox existed.
                and bool(powerEnabled.get(name, True))
            )
            return (
                LaserScanPowerControl.AO
                if ownsAO else LaserScanPowerControl.DIRECT
            )

        for name in laserInfos:
            states[name] = LaserScanState(
                active_for_scan=False,
                power_control=powerControlFor(name),
            )

        for name in activeTargets:
            states[name] = LaserScanState(
                active_for_scan=True,
                power_control=powerControlFor(name),
            )

            info = laserInfos.get(name)
            powerDevice = getattr(info, 'powerDevice', None) if info else None
            if powerDevice and powerDevice in states:
                # The gate is the TTL participant; the declared partner owns
                # the actual optical power and therefore belongs to the active
                # path too. If that partner independently participates as a
                # TTL target, its own AO state is resolved in the loop.
                states[powerDevice] = LaserScanState(
                    active_for_scan=True,
                    power_control=powerControlFor(powerDevice),
                )

        return states

    def _publishLaserScanState(self):
        workflow = getattr(self._commChannel, 'scanWorkflow', None)
        publish = getattr(workflow, 'publish_laser_scan_state', None)
        if not callable(publish):
            return
        publish(self._laserScanStateFromParameters())

    # ---------------------------------------------------------------------
    # Parameters: dicts -> UI (used by loadScan)
    # ---------------------------------------------------------------------

    def setParameters(self):
        self.settingParameters = True
        try:
            self._scanParams.apply(
                self._widget,
                self._analogParameterDict,
                self._digitalParameterDict,
                self.positioners,
                self.TTLDevices,
            )
        finally:
            self.settingParameters = False
            try:
                self.updatePixels()
                self.plotSignalGraph()
            except Exception:
                self._logger.debug("[ScanControllerAdvanced] setParameters follow-up failed:\n%s", traceback.format_exc())

    # ---------------------------------------------------------------------
    # Scan run
    # ---------------------------------------------------------------------

    def runScanAdvanced(
        self,
        *,
        recalculateSignals=True,
        isNonFinalPartOfSequence=False,
        sigScanStartingEmitted=False,
    ):
        """Runs a scan with current parameters."""
        try:
            if self._beginScanRunWithDesign(
                sigScanStartingEmitted=sigScanStartingEmitted,
                recalculateSignals=recalculateSignals,
            ) is None:
                return
            self._widget.setScanButtonChecked(True)

            self.doingNonFinalPartOfSequence = isNonFinalPartOfSequence

            self._setNonScanPositionersToCenter()

            self.scanInfoDict = self._stampRunOnGeometry(
                self.scanInfoDict, newRun=not sigScanStartingEmitted)
            self._armScanIteration(self.signalDict, self.scanInfoDict)

        except Exception:
            self._logger.error(traceback.format_exc())
            self.scanFailed()

    def _stampRunOnGeometry(self, scanInfoDict, *, newRun):
        """The scan's frame geometry with which run and which iteration of it
        this is: a run per Start (or per external scan), an iteration per Live
        frame. The detectors overwrite their image in place only within a run
        (``_frame_publication.repeats_placement``); a new run starts blank. The
        design (and its cache) is not changed: a copy carries the stamp."""
        newRun = bool(self.__dict__.pop('_geometryNewRun', False)) or newRun
        geometry = (scanInfoDict.get(FRAME_GEOMETRY_KEY)
                    if isinstance(scanInfoDict, dict) else None)
        if not isinstance(geometry, dict):
            return scanInfoDict
        run = self.__dict__.get('_geometryRun')
        if newRun or run is None:
            run = (run or 0) + 1
            iteration = 0
        else:
            iteration = self.__dict__.get('_geometryIteration', 0) + 1
        self.__dict__['_geometryRun'] = run
        self.__dict__['_geometryIteration'] = iteration
        stamped = dict(scanInfoDict)
        stamped[FRAME_GEOMETRY_KEY] = {**geometry, 'run': run, 'iteration': iteration}
        return stamped

    def _buildScanSignals(self):
        self.getParameters()
        with self._positionSnapshotForScanDesign():
            built = self._cachedFullScan()
            self._publishScheduleSummary()
            return built

    def buildTriggeredScanSignals(self, analogParameterDict, digitalParameterDict):
        """The signals the panel would play for these parameters.

        Same chain as ``_buildScanSignals`` (position snapshot, then
        ``_make_full_scan``), but for caller-supplied copies of the parameters
        and without the design cache or the schedule publication: an
        event-triggered scan is built straight from the event, not from the
        panel's current fields.
        """
        analog = copy.deepcopy(analogParameterDict)
        digital = copy.deepcopy(digitalParameterDict)
        analog['axis_position_before_scan'] = self._positionsBeforeScan(analog)
        return self._make_full_scan(analog, digital)

    def _publishScheduleSummary(self):
        """The file says what ran (§7.9): every distinct time the scan
        realizes differently, from the sample the timing note reads; blank for
        a swept scan, which the program path does not describe. Published as
        the run is armed -- not by a design for a plot or an estimate. What
        it fails on is said, and the run is not held for its metadata."""
        try:
            summary = schedule_summary(
                self._stage_parameters(self._analogParameterDict, self._digitalParameterDict),
                self._ttl_parameters_without_positioners(self._digitalParameterDict),
                self._setupInfo, self._setupInfo.scan.sampleRate)
            self.setSharedAttr('ScanStage', 'scan_schedule',
                               summary if summary is not None else '')
        except Exception:
            logger = self.__dict__.get('_logger')
            if logger is not None:
                logger.warning('The scan\'s realized timing is not recorded', exc_info=True)
        # How the galvo's lag plays (scan timing plan, rule 7): the delay of
        # the digital lines in whole scan-clock samples, the detectors' in
        # whole timer samples, and the residual between them. Beside the
        # schedule, so the file has it under the same conditions.
        try:
            if getattr(self._setupInfo.scan, 'scanDesigner', None) == 'GalvoScanDesigner':
                self.setSharedAttr('ScanStage', 'lag', lag_report(
                    self._analogParameterDict.get('phase_delay', 0),
                    self._setupInfo.scan.sampleRate, self._detectorTimerRateHz()))
        except Exception:
            logger = self.__dict__.get('_logger')
            if logger is not None:
                logger.warning('How the phase delay plays is not recorded', exc_info=True)

    def positionerScaleChanged(self, positioner):
        """A positioner's µm per volt changed (a calibration applied): the
        cached design holds volts from the old factor under parameters in µm
        that did not change, so the next scan designs anew."""
        self.__dict__['_designCache'] = None

    def _cachedFullScan(self):
        """Full scan design for the current parameters, built at most once.

        Call inside ``_positionSnapshotForScanDesign`` so the snapshot covers
        the positions the design depends on. Designing a large scan takes
        seconds on the GUI thread, and starting a recording used to pay it
        twice: once for the acquisition layouts, once for the run. Parameters
        identical to the last build -- that pair, or repeated scan frames --
        now reuse its result; any parameter or position change rebuilds.
        """
        paramsSnapshot = (
            copy.deepcopy(self._analogParameterDict),
            copy.deepcopy(self._digitalParameterDict),
        )
        cache = self.__dict__.get("_designCache")
        if cache is not None and cache[0] == paramsSnapshot:
            return cache[1], cache[2]
        # TTL cycle (linestep_enable) is the sole authority for per-laser emission
        signalDict, scanInfoDict = self._make_full_scan(
            self._analogParameterDict, self._digitalParameterDict
        )
        self._designCache = (paramsSnapshot, signalDict, scanInfoDict)
        return signalDict, scanInfoDict

    def scanDone(self):
        """Called by the system when nidaq finishes."""
        self.isRunning = False
        try:
            if not self._widget.repeatEnabled():
                isFinalPart = not getattr(
                    self, "doingNonFinalPartOfSequence", False
                )
                self._restoreScanPositioners()
                if isFinalPart:
                    try:
                        self._widget.setScanButtonChecked(False)
                    except Exception:
                        self._logger.error(
                            'Failed to reset the scan widget after completion',
                            exc_info=True,
                        )
                self._publishScanDone(isFinalPart=isFinalPart)
            else:
                # Defer the re-arm so the finished scan's NI-DAQ tasks and
                # detector threads tear down before the next frame starts.
                self._armRepeatScan()
        except Exception:
            self._logger.error(traceback.format_exc())
            self.scanFailed()

    def _onScanIterationStarted(self):
        """NI-DAQ started an iteration; track it if this controller armed it."""
        token = self._scanCoordinator.tokenForOwner(self)
        if token is None:
            return
        run = self._scanCoordinator.runForOwner(self)
        if run is not self._progressRun:
            self._progressRun = run
            self._progressFrame = 0
        self._progressFrame += 1
        self._progressStarted = time.monotonic()
        self._progressDuration = scan_duration_s(
            getattr(token, "scanInfoDict", None) or self.scanInfoDict
        )
        self._updateScanProgress()
        self._progressTimer.start()

    def _updateScanProgress(self):
        run = self._scanCoordinator.runForOwner(self)
        if run is None or run is not self._progressRun:
            self._progressTimer.stop()
            self._progressRun = None
            hide = getattr(self._widget, "hideScanProgress", None)
            if callable(hide):
                hide()
            return
        show = getattr(self._widget, "showScanProgress", None)
        if not callable(show):
            return
        fraction, text = scan_progress(
            time.monotonic() - self._progressStarted,
            self._progressDuration,
            self._progressFrame,
            show_frame=self._progressFrame > 1 or self._widget.repeatEnabled(),
        )
        show(fraction, text)

    def emitScanSignal(self, signal, *args):
        signal.emit(*args)

    # ---------------------------------------------------------------------
    # Pixel counting
    # ---------------------------------------------------------------------

    def updatePixels(self):
        self.getParameters()
        try:
            for index, positionerName in enumerate(self._analogParameterDict["target_device"]):
                step = float(self._analogParameterDict["axis_step_size"][index])
                if step != 0:
                    length = float(self._analogParameterDict["axis_length"][index])
                    pixels = pixels_for_length_step(length, step)
                    self._widget.setScanPixels(positionerName, pixels)
        except Exception:
            self._logger.debug("updatePixels failed:\n%s", traceback.format_exc())
        self._updateTimingNote()

    # ---------------------------------------------------------------------
    # TTL preview plotting
    # ---------------------------------------------------------------------

    def plotSignalGraph(self):
        """
        Preview plots for Advanced widget:
          - graph_steps: scatter of enabled linesteps per device (length S)
          - graph_pixel: per-pixel TTL program constructed inside widget from pulse model
        """
        if getattr(self, "settingParameters", False):
            return

        try:
            self.getParameters()

            if not getattr(self._setupInfo, "scan", None):
                return

            sampleRate = self._setupInfo.scan.sampleRate

            # device order = stable order of TTLDevices
            labels = list(self.TTLDevices.keys())

            # number of linesteps (S)
            try:
                S = int(self._widget.getNumLineSteps())
            except Exception:
                S = int(self._digitalParameterDict.get("n_linesteps", 1))

            # build per-device enable vectors (length S)
            signals = []
            for dev in labels:
                try:
                    enable_vec = [bool(self._widget.getLineStepEnabled(dev, s)) for s in range(S)]
                except Exception:
                    enable_vec = [bool(self._widget.getTTLIncluded(dev))] + [False] * (S - 1)
                signals.append(np.asarray(enable_vec, dtype=bool))

            # colors (lasers get wavelength color, others white)
            colors = []
            for dev in labels:
                isLaser = dev in getattr(self._setupInfo, "lasers", {})
                colors.append(
                    colorutils.wavelengthToHex(self._setupInfo.lasers[dev].wavelength, gamma=6.0)
                    if isLaser else "#ffffff"
                )

            # Let the widget render BOTH plots:
            #  - graph_steps uses "signals" (length S)
            #  - graph_pixel uses the pulse editor / UI state internally
            self._widget.plotSignalGraph(signals, colors, sampleRate, labels=labels)

        except Exception:
            self._logger.debug(
                "[ScanControllerAdvanced] plotSignalGraph failed:\n%s",
                traceback.format_exc(),
            )

    def _inject_linestep_power_ao(self, scanSignalsDict, TTLCycleSignalsDict, scanInfoDict, TTLParameters):
        """
        Create AO waveforms for AO-capable lasers:
        - constant voltage during each line's active part
        - line index -> linestep index via (line_idx % S)
        - aligned using the generated line_clock (most robust across axis configs)
        """
        powers = (TTLParameters or {}).get("linestep_power_percent", {}) or {}
        power_enabled = (TTLParameters or {}).get("linestep_power_enabled", {}) or {}
        if not powers:
            return

        S = int((TTLParameters or {}).get("n_linesteps", 1))
        S = max(1, S)

        total = int(scanInfoDict.get("scan_samples_total", 0))
        if total <= 0:
            return

        # line geometry from scanInfo
        scan_samples = scanInfoDict.get("scan_samples", None)
        if not isinstance(scan_samples, (list, tuple)) or len(scan_samples) < 2:
            return

        line_len = int(scan_samples[1])
        period_len = int(scanInfoDict.get("scan_samples_d2_period", 0)) or line_len
        flyback = max(0, period_len - line_len)

        # Use line_clock to find line starts (best alignment)
        line_clock = TTLCycleSignalsDict.get("line_clock", None)
        if line_clock is None:
            # fallback: assume starts every period_len from 0
            line_starts = np.arange(0, total, period_len, dtype=int)
        else:
            lc = np.asarray(line_clock, dtype=bool)
            # rising edges mark new line
            rises = np.flatnonzero(np.logical_and(lc[1:], ~lc[:-1])) + 1
            # if clock starts high at index 0
            if lc.size and lc[0]:
                rises = np.concatenate(([0], rises))
            line_starts = rises.astype(int)

        for laserName, vec in powers.items():
            # Missing flag means enabled for backward compatibility with scans
            # saved before power modulation became optional.
            if not bool(power_enabled.get(laserName, True)):
                continue

            laserInfo = getattr(self._setupInfo, "lasers", {}).get(laserName, None)
            if laserInfo is None:
                continue

            ao_chan = getattr(laserInfo, "analogChannel", None)
            if ao_chan in (None, "None"):
                continue

            vec = list(vec) if vec is not None else [100.0] * S
            if len(vec) < S:
                vec = vec + [vec[-1] if vec else 100.0] * (S - len(vec))
            vec = [max(0.0, min(100.0, float(v))) for v in vec[:S]]

            vmin = float(getattr(laserInfo, "valueRangeMin", 0.0))
            vmax = float(getattr(laserInfo, "valueRangeMax", 10.0))

            ao = np.zeros(total, dtype=np.float64)

            for line_idx, i0 in enumerate(line_starts):
                s = line_idx % S
                pct = vec[s]
                volts = vmin + (pct / 100.0) * (vmax - vmin)

                j0 = int(i0)
                j1 = min(total, j0 + line_len)
                if j1 > j0:
                    ao[j0:j1] = volts
                # flyback remains 0 by default

            # Mask by TTL if present (keeps AO at 0 when laser is off)
            mask = TTLCycleSignalsDict.get(laserName, None)
            if mask is not None:
                ao *= np.asarray(mask, dtype=np.float64)

            scanSignalsDict[laserName] = ao

    # ---------------------------------------------------------------------
    # Save / Load
    # ---------------------------------------------------------------------

    @APIExport(runOnUIThread=True)
    def changeScanCenterPos(self, positionerName, positionerScanCenterPos):
        """ Sets the centre of the scan along a positioner, in µm (the Scan
        widget's *Center*). """
        self._widget.setScanCenterPos(positionerName, positionerScanCenterPos)

    @APIExport(runOnUIThread=True)
    def changeScanSize(self, positioner: str, size: float):
        """ Sets the size of the scan along a positioner, in µm (the Scan
        widget's *Size*). """
        self._widget.setScanSize(positioner, size)

    @APIExport()
    def changed3StepDelayPar(self, d3StepDelay):
        """ Removed: raises RuntimeError. The D3 (slice step delay) field is
        gone; the pause before each slice is the slice positioner's
        ``settleTimeS`` in the setup. Kept so that an old script stops with
        that message instead of an unknown name. """
        raise RuntimeError(D3_REMOVED_MESSAGE)

    # ------------------------------------------------------------------
    # Widget State Persistence Interface
    # ------------------------------------------------------------------

    def getStateSchemaVersion(self) -> int:
        return 1

    def getNumLineSteps(self) -> int:
        """Return the number of linesteps in the scan. Returns n_linesteps from digitalParameterDict."""
        return int(self._digitalParameterDict.get("n_linesteps", 1))

    def getFramesPerScanPixel(self) -> int:
        """Return the number of detector frames produced per physical scan pixel.

        The detector only acquires during linesteps where its TTL is enabled,
        firing once per pixel in each enabled linestep. This counts the enabled
        linesteps of the detector device(s) found in linestep_enable. Assumes
        one camera trigger per pixel per enabled linestep; advanced multi-pulse
        camera waveforms within a single linestep are not accounted for.
        """
        enable = self._digitalParameterDict.get("linestep_enable", {}) or {}
        counts = [
            sum(map(bool, vec))
            for dev, vec in enable.items()
            if dev in self._setupInfo.detectors
        ]
        return max(1, max(counts)) if counts else 1
