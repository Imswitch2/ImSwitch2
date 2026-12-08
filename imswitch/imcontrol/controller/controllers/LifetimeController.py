"""The Lifetime widget's controller: FLIM, tau-STED and the card's signals.

What it owns (Lifetime 2.0 plan, section 5.2):

* the live views, fed by the ``sigTimeResolvedProducts`` of every
  time-resolved detector (queued from the worker thread; the panel stays
  subscribed to all of them, and what the unselected ones deliver is only
  cached, per detector, so that selecting one redraws it at once) -- decay, lifetime histogram, phasor
  readout, scatter, and the viewer layers (lifetime, intensity, an
  intensity-weighted overlay, the pile-up map), created and updated in
  place through ``sigUpsertStaticLayer``;
* the Run path: ``TimeResolvedScanWorkflow.run()`` on a worker thread
  (``run_once`` refuses the GUI thread), results marshalled back with
  ``_invokeOnControllerThread``; Live re-arms from the worker; Stop is
  ``sigAbortScan`` plus an event the worker polls between runs. The
  widget and the scripts share one code path and produce identical files;
* product configuration *inside* its own run only (the workflow opens and
  clears the session with its run token), never on a mode or gate change;
* the Signals panel: the card's health sampler, trigger levels, sweeps,
  scope snapshots and the pre-flight checklist, every blocking call on the
  worker thread;
* "Keep histograms (per-pixel)": with it ticked, Run once and Live run
  every time-resolved detector that takes part in the scan (one product
  session each, ``capture_cube=True``) and keep the last valid per-pixel
  cube of each in RAM (``_kept``) for Save, within
  ``memory.keptHistogramsMB``; scans started from the Scan panel are not
  covered (that would need a product session armed outside this panel's
  runs, see ``_onKeepHistogramsToggled``);
* widget state (mode, display, colour range, accumulate, name, keep
  histograms) through ``StatefulComponentMixin``. Device conditioning is setup-file state and
  is never restored from widget state.
"""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Optional

import numpy as np

from imswitch.imcommon.model import initLogger, memory_limits
from imswitch.imcommon.model.cancellation import (
    CancelToken,
    OperationCancelled,
    clearCurrentCancelToken,
    setCurrentCancelToken,
)
from imswitch.imcontrol.model.timeresolved import (
    PILEUP_WARN,
    GateSpec,
    LifetimeFitConfig,
    TimeResolvedScanProducts,
    load_gate_preset,
    pileup_fraction,
)
from imswitch.imcontrol.view.widgets.LifetimeWidget import GATE_COLORMAPS, overlayColours
from .._common_stop import CommonStopMember, commonStopOf
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    StatefulComponentMixin,
)

#: widget setting key -> detector parameter name
SETTING_TO_PARAMETER = {
    'fit_method': 'fit_method',
    'min_counts': 'min_counts_per_pixel',
    'rep_rate_mhz': 'laser_rep_rate_mhz',
    'binwidth_ps': 'binwidth_ps',
    'n_bins': 'n_bins',
    't0_ps': 't0_ps',
    'background_hz': 'background_rate_hz',
}
#: Default lifetime colour range when the widget has none yet (ns).
DEFAULT_TAU_RANGE = (0.5, 5.0)
#: The scan's timeout per run, generous: a slow scan is not an error.
RUN_TIMEOUT_S = 600.0
#: Roles a scope snapshot shows (never the photons: millions of edges).
SCOPE_ROLES = ('line_clock', 'frame_clock', 'laser_sync')
#: Metadata that must agree between scans summed into one result.
ACCUMULATION_KEYS = ('binwidth_ps', 'n_bins', 'fit_method', 'laser_rep_rate_mhz',
                     't0_ps', 'background_rate_hz', 'min_counts_per_pixel')
#: The pooled lifetime histogram keeps at most this many values: a uniform
#: random sample of every pooled scan's pixels (reservoir sampling), so a
#: long accumulation neither grows without bound nor makes each render
#: concatenate every scan so far on the GUI thread.
POOL_MAX_VALUES = 1_000_000
#: What the panel remembers per detector (the attributes of the selected one
#: live on the controller; those of the others in ``_cache[name]``), each
#: with its empty value. Only the last result is kept, never a history.
DETECTOR_STATE = (
    ('_lastLive', None), ('_lastProducts', None), ('_lastLifetime', None), ('_lastRender', None),
    ('_lastDecay', None), ('_lastGateImages', None), ('_lastRunParams', None),
    ('_stedPeakNs', None), ('_t0SourceId', None), ('_pooledLifetimes', list), ('_pooledSeen', 0),
    ('_pileupMax', 0.0),
)
#: The kept histograms' limit when ``memory.keptHistogramsMB`` is not set.
KEPT_HISTOGRAMS_DEFAULT_BYTES = 2048 * memory_limits.MIB
#: Bytes per histogram bin of a kept cube: the card's counts as uint32.
CUBE_BIN_BYTES = 4


def add_cube(total, cube):
    """``total + cube`` for summing per-pixel histograms over scans, in place
    where it can be. Integer counts stay in their dtype (uint32 from the
    card) unless a bin could exceed it: the sum is then promoted to uint64
    first, so it never wraps silently. ``total`` None: ``cube`` itself."""
    cube = np.asarray(cube)
    if total is None:
        return cube
    if total.shape != cube.shape:
        raise ValueError(f'histograms of {total.shape} and {cube.shape} cannot be summed')
    dtype = np.promote_types(total.dtype, cube.dtype)
    if np.issubdtype(dtype, np.integer):
        top = int(total.max(initial=0)) + int(cube.max(initial=0))
        if top > np.iinfo(dtype).max:
            dtype = np.dtype(np.uint64)
    if total.dtype != dtype:
        total = total.astype(dtype)
    np.add(total, cube, out=total, casting='unsafe')
    return total


def describe_cube(shape, nbytes) -> str:
    """``64 × 64 × 391 bins: 6.1 MiB``."""
    dims = ' × '.join(str(int(n)) for n in shape)
    return f'{dims} bins: {memory_limits.describeBytes(nbytes)}'


#: Trigger-level verdicts whose level may be applied from the widget.
APPLICABLE_VERDICTS = ('good', 'too_small', 'needs_scan')
#: Where the gate presets live, relative to the user's scripts folder (the
#: same files tutorial 12 loads); the shipped defaults are the fallback.
GATE_PRESETS_RELATIVE = os.path.join('scripts', 'tutorial', 'timetagger', 'gate_presets')


def gate_preset_folders():
    """The user's gate-preset folder first, then the shipped one."""
    from imswitch.imcommon.model import dirtools
    folders = []
    for root in (getattr(dirtools.UserFileDirs, 'Root', None),
                 getattr(dirtools.DataFileDirs, 'UserDefaults', None)):
        if root:
            folder = Path(root) / GATE_PRESETS_RELATIVE
            if folder.is_dir():
                folders.append(folder)
    return folders


def ratio_image(numerator, denominator):
    """``numerator / denominator`` per pixel, 0 where the denominator is 0."""
    num = np.asarray(numerator, dtype=np.float64)
    den = np.asarray(denominator, dtype=np.float64)
    out = np.zeros(np.broadcast(num, den).shape, dtype=np.float32)
    good = den > 0
    out[good] = (num[good] / den[good]).astype(np.float32)
    return out


def tau_overlay_rgb(lifetime_ns, intensity, tau_range, hue_span=(0.0, 0.7)):
    """An intensity-weighted lifetime image as RGB (uint8, ``(..., 3)``):
    hue from the lifetime over ``tau_range`` (red = short, blue = long),
    value from the intensity (its 99.5th percentile is white)."""
    tau = np.asarray(lifetime_ns, dtype=np.float64)
    inten = np.asarray(intensity, dtype=np.float64)
    lo, hi = float(tau_range[0]), float(tau_range[1])
    if hi <= lo:
        hi = lo + 1.0
    hue_lo, hue_hi = hue_span
    frac = np.clip((tau - lo) / (hi - lo), 0.0, 1.0)
    valid = np.isfinite(tau) & (tau > 0)
    hue = hue_lo + frac * (hue_hi - hue_lo)
    top = np.percentile(inten[np.isfinite(inten)], 99.5) if np.isfinite(inten).any() else 0.0
    value = np.clip(inten / top, 0.0, 1.0) if top > 0 else np.zeros_like(inten)
    sat = np.where(valid, 1.0, 0.0)  # pixels without a lifetime show grey
    # HSV -> RGB, vectorised (h in [0, 1)).
    h6 = (hue % 1.0) * 6.0
    i = np.floor(h6).astype(int) % 6
    f = h6 - np.floor(h6)
    p = value * (1 - sat)
    q = value * (1 - sat * f)
    t = value * (1 - sat * (1 - f))
    r = np.choose(i, [value, q, p, p, t, value])
    g = np.choose(i, [t, value, value, q, p, p])
    b = np.choose(i, [p, p, t, value, value, q])
    rgb = np.stack([r, g, b], axis=-1)
    return np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8)


def phasor_point(t_axis_ns, decay_counts, rep_rate_mhz, peak_ns=0.0):
    """The decay's first-harmonic phasor ``(g, s)`` at the laser frequency,
    referenced to the IRF peak; ``(None, None)`` without photons."""
    t = (np.asarray(t_axis_ns, dtype=np.float64) - float(peak_ns)) * 1e-9
    c = np.asarray(decay_counts, dtype=np.float64)
    total = c.sum()
    if c.size == 0 or total <= 0 or rep_rate_mhz <= 0:
        return None, None
    omega = 2.0 * np.pi * float(rep_rate_mhz) * 1e6
    g = float((c * np.cos(omega * t)).sum() / total)
    s = float((c * np.sin(omega * t)).sum() / total)
    return g, s


def combine_products(products_list):
    """Sum ``n`` scans into one product set: intensities and decays add,
    the lifetime image is the intensity-weighted mean of the per-scan
    lifetimes (pixels without a valid lifetime in a scan do not count),
    the global lifetime the photon-weighted mean. One scan is returned as
    is. ``metadata['frames_accumulated']`` says how many went in."""
    products_list = [p for p in products_list if p is not None]
    if not products_list:
        raise ValueError('nothing to combine')
    if len(products_list) == 1:
        return products_list[0]
    first = products_list[0]
    # Scans summed into one result must be the same acquisition: the same
    # time axis and settings. An edit between scans makes them something
    # else, and the sum would carry the last scan's labels on the first
    # scan's photons.
    for k, p in enumerate(products_list[1:], start=2):
        if (np.shape(p.t_axis_ns) != np.shape(first.t_axis_ns)
                or not np.allclose(p.t_axis_ns, first.t_axis_ns)):
            raise ValueError(f'scan {k} has a different time axis: not accumulated')
        if np.shape(p.intensity) != np.shape(first.intensity):
            raise ValueError(f'scan {k} has a different image size: not accumulated')
        for key in ACCUMULATION_KEYS:
            if (p.metadata or {}).get(key) != (first.metadata or {}).get(key):
                raise ValueError(
                    f'scan {k} was taken with a different {key} '
                    f'({(p.metadata or {}).get(key)!r} vs {(first.metadata or {}).get(key)!r}): '
                    'not accumulated; keep the settings for the whole accumulation')
        if p.tcspc_direction != first.tcspc_direction:
            raise ValueError(f'scan {k} was taken in the other TCSPC direction: not accumulated')
    intensity = sum(np.asarray(p.intensity, dtype=np.float64) for p in products_list)
    decay = sum(np.asarray(p.decay_counts, dtype=np.float64) for p in products_list)
    weighted = np.zeros_like(intensity)
    weight = np.zeros_like(intensity)
    for p in products_list:
        if p.lifetime_ns is None:
            continue
        tau = np.asarray(p.lifetime_ns, dtype=np.float64)
        w = np.asarray(p.intensity, dtype=np.float64) * (np.isfinite(tau) & (tau > 0))
        weighted += np.nan_to_num(tau) * w
        weight += w
    lifetime = np.where(weight > 0, weighted / np.maximum(weight, 1e-30), 0.0).astype(np.float32)
    photons = np.array([float(np.asarray(p.decay_counts).sum()) for p in products_list])
    taus = np.array([float(p.global_tau_ns) for p in products_list])
    global_tau = float((photons * taus).sum() / photons.sum()) if photons.sum() > 0 else 0.0
    metadata = dict(products_list[-1].metadata)
    metadata['frames_accumulated'] = len(products_list)
    # One invalid constituent (dropped tags, a frame the card never
    # closed) makes the sum invalid; say how many.
    invalid = [k for k, p in enumerate(products_list, start=1)
               if not (p.metadata or {}).get('frame_valid', True)]
    metadata['frame_valid'] = not invalid
    metadata['invalid_scans'] = invalid
    gate_images = {}
    for name in first.gate_images:
        images = [p.gate_images[name] for p in products_list if name in p.gate_images]
        gate_images[name] = sum(np.asarray(im, dtype=np.float64) for im in images).astype(np.float32)
    return TimeResolvedScanProducts(
        cube_counts=None,
        cube_axes=first.cube_axes,
        t_axis_ns=np.asarray(first.t_axis_ns),
        intensity=intensity.astype(np.float32),
        lifetime_ns=lifetime if weight.any() else None,
        gate_images=gate_images,
        decay_counts=decay.astype(np.float32),
        global_tau_ns=global_tau,
        metadata=metadata,
        is_final=True,
        tcspc_direction=str(products_list[-1].tcspc_direction),
        background_rate_hz=float(products_list[-1].background_rate_hz),
        pileup_max=max(float(p.pileup_max) for p in products_list),
        overflows=sum(int(p.overflows) for p in products_list),
        frames_accumulated=len(products_list),
    )


class LifetimeController(ImConWidgetController, StatefulComponentMixin):
    """See the module docstring."""

    componentName = 'Lifetime'
    stateSchemaVersion = 1
    legacyStateNames = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._logger = initLogger(self)
        self._detectors = self._findTimeResolvedDetectors()
        self._detectorName: Optional[str] = None
        #: The unselected detectors' state, by name (see ``DETECTOR_STATE``);
        #: the selected one's lives in the attributes themselves.
        self._cache = {name: self._emptyState() for name in self._detectors}
        self._productSlots = {}
        self._lastLive = None
        self._lastProducts: Optional[TimeResolvedScanProducts] = None
        self._lastLifetime = None
        self._pooledLifetimes: list = []
        self._layers: set = set()
        self._worker: Optional[threading.Thread] = None
        self._stopEvent = threading.Event()
        #: The cancel token of the diagnostic running on the worker (sweep,
        #: scope, pre-flight, save): Stop and shutdown request it to stop.
        self._cardToken: Optional[CancelToken] = None
        #: The parameters of the run that produced ``_lastProducts``: Save
        #: writes those gates, not whatever the table says now.
        self._lastRunParams = None
        self._live = False
        self._overflowsSeen = 0
        self._pileupMax = 0.0
        self._card = None
        self._tt = None
        self._closed = False
        #: "Keep histograms": the last valid run's products of each detector
        #: WITH its per-pixel cube, by detector: ``{name: dict(products,
        #: params, run_id, nbytes)}``. Not per-detector panel state (switching
        #: the detector keeps them); one entry per detector, never a history.
        self._kept = {}
        #: (nx, ny) of the last scan this panel saw, for the memory estimate
        #: when the scan panel cannot say.
        self._lastScanDims = None

        widget = self._widget
        widget.sigDetectorChanged.connect(self._onDetectorChanged)
        widget.sigShowAllToggled.connect(self._onShowAllToggled)
        widget.sigModeChanged.connect(self._onModeChanged)
        widget.sigSettingChanged.connect(self._onSettingChanged)
        widget.sigDisplayChanged.connect(lambda _d: self._renderLast())
        widget.sigPileupMapToggled.connect(lambda _on: self._renderLast())
        widget.sigMeasureRepRate.connect(self._onMeasureRepRate)
        widget.sigFindT0.connect(self._onFindT0)
        widget.sigRunOnce.connect(lambda: self._startRun(live=False))
        widget.sigLiveToggled.connect(self._onLiveToggled)
        # The common Stop (docs/gui.rst, "Stop") while a Run or Live runs:
        # graceful = the scan being acquired finishes and is shown, no further
        # one starts (accumulate and Live stop there); now = this panel's Stop
        # as it was (the stop event, the card call cancelled, sigAbortScan).
        # A card diagnostic (sweep, scope, preflight) is not an acquisition:
        # Stop cancels it as before.
        self._runActive = False
        self._commonStop = CommonStopMember(
            self, 'Lifetime', unit='scan',
            requestGraceful=self._stopAfterScan, requestNow=self._stopNowForCommonStop,
            drives=True, alive=lambda: bool(self.__dict__.get('_runActive', False)),
            show=getattr(widget, 'setStopState', None))
        widget.sigStop.connect(self._onStopClicked)
        widget.sigSave.connect(self._onSave)
        widget.sigKeepHistogramsToggled.connect(self._onKeepHistogramsToggled)
        widget.sigTriggerLevelEdited.connect(self._onTriggerLevelEdited)
        widget.sigFindLevel.connect(self._onFindLevel)
        widget.sigApplyLevel.connect(self._onApplyLevel)
        widget.sigCopyLevel.connect(self._onCopyLevel)
        widget.sigScopeSnapshot.connect(self._onScopeSnapshot)
        widget.sigPreflight.connect(self._onPreflight)
        widget.histBinsSpin.valueChanged.connect(lambda _v: self._renderHistogram())
        widget.accumulateHistCheck.toggled.connect(self._onPoolToggled)
        widget.sigGatesChanged.connect(self._onGatesChanged)
        widget.sigPresetSelected.connect(self._onPresetSelected)
        widget.sigGateLayersToggled.connect(lambda _on: self._renderLast())
        widget.sigRatioToggled.connect(lambda _on: self._renderLast())
        widget.sigMeasureStedPulse.connect(self._onMeasureStedPulse)
        self._presets = {}
        self._loadPresetList()
        self._stedPeakNs = None
        #: The last ``find_trigger_level`` result, for Apply / Copy.
        self._levelResult = None
        #: Whether a scan runs (a scan clock's 0 Hz is only news then).
        self._scanRunning = False
        self._pooledSeen = 0
        for name, running in (('sigScanStarted', True), ('sigScanEnded', False)):
            signal = getattr(self._commChannel, name, None)
            if signal is not None:
                signal.connect(lambda *_a, r=running: setattr(self, '_scanRunning', r))

        names = list(self._detectors)
        widget.setDetectors(names, names[0] if names else None)
        widget.setDetectorColours(overlayColours(
            {name: getattr(self._detectors[name], 'colormap', None) for name in names}))
        # Every detector's products, for the life of the panel: one slot each,
        # told which detector it is. The signal is queued to this (GUI) thread
        # like the single connection was.
        for name, detector in self._detectors.items():
            slot = partial(self._onDetectorProducts, name)
            self._productSlots[name] = slot
            detector.sigTimeResolvedProducts.connect(slot)
        if names:
            self._selectDetector(names[0])
        else:
            widget.setFooterStatus('no time-resolved detector in this setup', error=True)
            widget.runButton.setEnabled(False)
            widget.liveButton.setEnabled(False)
        widget.setSetting('tau_min_ns', DEFAULT_TAU_RANGE[0])
        widget.setSetting('tau_max_ns', DEFAULT_TAU_RANGE[1])
        self._refreshKeepHint()
        self._attachCard()

    # ------------------------------------------------------------------ #
    # Detectors and the card                                               #
    # ------------------------------------------------------------------ #

    def _findTimeResolvedDetectors(self) -> dict:
        found = {}
        manager = getattr(self._master, 'detectorsManager', None)
        if manager is None:
            return found
        try:
            names = list(manager.getAllDeviceNames())
        except Exception:
            return found
        for name in names:
            try:
                detector = manager[name]
            except Exception:
                continue
            if not (hasattr(detector, 'configureTimeResolvedProducts') and hasattr(
                    detector, 'sigTimeResolvedProducts')):
                continue
            try:
                capabilities = detector.timeResolvedCapabilities()
            except Exception:
                capabilities = {}
            if capabilities.get('supports_lifetime_fit') is False:
                # A counting detector on the card: no time axis, nothing to
                # show here (its image is in the viewer like any detector's).
                continue
            found[name] = detector
        return found

    @property
    def detector(self):
        return self._detectors.get(self._detectorName)

    @staticmethod
    def _emptyState() -> dict:
        return {key: (empty() if callable(empty) else empty) for key, empty in DETECTOR_STATE}

    def _stateOf(self, name) -> dict:
        """The state of one detector: the controller's own attributes for the
        selected one, its cache for the others."""
        return self.__dict__ if name == self._detectorName else self._cache[name]

    def _selectDetector(self, name: str):
        if name not in self._detectors:
            return
        self._removeAllLayers()
        if name != self._detectorName:
            if self._detectorName is not None:
                self._cache[self._detectorName] = {key: self.__dict__[key] for key, _e in DETECTOR_STATE}
            self._detectorName = name
            self.__dict__.update(self._cache[name])
        else:
            # Selected again (a state restore): start afresh, as before.
            self.__dict__.update(self._emptyState())
        self._cache[name] = {}
        self._loadSettingsFromDetector()
        self._widget.setStedMarker(self._stedPeakNs)
        self._widget.setOverlaySelected(name)
        self._redrawSelected()

    def _redrawSelected(self):
        """Draw the selected detector from what is cached for it: the decay,
        phasor, lifetime histogram, scatter and viewer layers of its last
        products, or the empty panel when it has none. No analysis re-runs."""
        widget = self._widget
        self._drawDecay()
        if self._lastRender is None:
            widget.updateScatter(np.zeros(0), np.zeros(0))
            self._renderHistogram()
        else:
            self._renderLast()
        self._renderOverlayOthers()

    def _onDetectorChanged(self, name: str):
        if name and name != self._detectorName:
            self._selectDetector(name)

    def _loadSettingsFromDetector(self):
        detector = self.detector
        if detector is None:
            return
        for key, param in SETTING_TO_PARAMETER.items():
            try:
                self._widget.setSetting(key, detector.parameters[param].value)
            except Exception:
                pass

    def _attachCard(self):
        """The shared card manager, when the setup has one and it is open."""
        card = getattr(self._master, 'timeTaggerManager', None)
        if card is None or not getattr(card, 'connected', False):
            failed = (getattr(self._master, 'startupFailures', None) or {}).get('timeTaggerManager')
            if card is None and failed is not None:
                self._widget.setStatusStrip('● Time Tagger did not start (see the log)', warn=True)
            else:
                self._widget.setStatusStrip('● no Time Tagger in this setup' if card is None
                                            else '● Time Tagger not connected',
                                            warn=card is not None)
            for button in (self._widget.sweepButton, self._widget.scopeButton,
                           self._widget.preflightButton, self._widget.measureRepRateButton):
                button.setEnabled(False)
            return
        from imswitch.imcontrol.model.workflows.time_tagger_facade import TimeTaggerFacade
        self._card = card
        self._tt = TimeTaggerFacade(card, getattr(self._master, 'detectorsManager', None))
        # Every declared input by name (the roles, without an inputs map).
        roles = self._tt.inputs()
        channels = self._tt.channels()
        self._widget.setRoles(roles, {role: report.channel for role, report in channels.items()})
        for role, report in channels.items():
            self._widget.setTriggerLevel(role, report.trigger_v)
        self._refreshLevelWarnings()
        try:
            card.startHealthSampling(1.0, self._onHealthSampled)
        except Exception as error:
            self._logger.warning(f'Could not start the card health sampler: {error}')

    def _onHealthSampled(self, health):
        """Thread-side callback of the sampler: marshal to the GUI thread."""
        if self._closed:
            return
        self._invokeOnControllerThread(partial(self._showHealth, health))

    def _showHealth(self, health):
        if self._closed:
            return
        self._overflowsSeen += int(getattr(health, 'overflows', 0) or 0)
        rates = dict(getattr(health, 'rates_hz', {}) or {})
        direction = getattr(health, 'tcspc_direction', 'forward')
        filter_on = bool(getattr(health, 'filter_on', False))
        self._widget.updateRates(rates, direction=direction, filter_on=filter_on,
                                 overflows=self._overflowsSeen)
        self._refreshLevelWarnings(rates, filter_on=filter_on)
        parts = []
        for role, rate in rates.items():
            label = ('sync (filtered)' if role == 'laser_sync' else f'{role} (filtered)') \
                if self._isSync(role) and filter_on else role
            text = ('—' if rate is None else f'{rate / 1e6:.2f} Mcps' if rate >= 1e6
                    else f'{rate / 1e3:.1f} kcps' if rate >= 1e3 else f'{rate:.0f} cps')
            parts.append(f'● {label} {text}')
        parts.append(f'pile-up max {100 * self._pileupMax:.0f} %')
        parts.append(f'overflows {self._overflowsSeen}')
        if getattr(health, 'is_mock', False):
            parts.append('[mock]')
        warn = self._overflowsSeen > 0 or self._pileupMax > PILEUP_WARN
        self._widget.setStatusStrip('   '.join(parts), warn=warn)

    # ------------------------------------------------------------------ #
    # Settings                                                             #
    # ------------------------------------------------------------------ #

    def _onModeChanged(self, mode: str):
        self._renderLast()

    def _onSettingChanged(self, key: str, value):
        param = SETTING_TO_PARAMETER.get(key)
        if param is None:
            self._renderLast()
            return
        detector = self.detector
        if detector is None:
            return
        try:
            detector.setParameter(param, value)
        except Exception as error:
            self._logger.warning(f'{self._detectorName}.{param} = {value!r} refused: {error}')
            self._widget.setFooterStatus(f'{param}: {error}', error=True)
            self._loadSettingsFromDetector()
        if param in ('n_bins', 'binwidth_ps', 'laser_rep_rate_mhz'):
            self._refreshKeepHint()

    # ------------------------------------------------------------------ #
    # Gates                                                                #
    # ------------------------------------------------------------------ #

    def _gateSpecs(self) -> tuple:
        specs = []
        for gate in self._widget.getGates():
            try:
                specs.append(GateSpec(gate['name'], gate['start_ns'], gate['stop_ns'],
                                      reference=gate['reference']))
            except ValueError as error:
                self._widget.setGateStatus(str(error), error=True)
                return ()
        names = [s.name for s in specs]
        if len(set(names)) != len(names):
            self._widget.setGateStatus('gate names must be unique', error=True)
            return ()
        return tuple(specs)

    def _onGatesChanged(self):
        specs = self._gateSpecs()
        if specs:
            self._widget.setGateStatus(f'{len(specs)} gate(s); they apply on the next Run.')
        elif not self._widget.getGates():
            self._widget.setGateStatus('no gates: add one or load a preset', error=False)

    def _loadPresetList(self):
        self._presets = {}
        for folder in gate_preset_folders():
            for path in sorted(folder.glob('*.json')):
                self._presets.setdefault(path.stem, path)
        self._widget.setPresets(list(self._presets))

    def _onPresetSelected(self, name: str):
        path = self._presets.get(name)
        if path is None:
            return
        try:
            preset = load_gate_preset(path)
        except Exception as error:
            self._widget.setGateStatus(f'{name}: {error}', error=True)
            return
        self._widget.setGates(preset['gates'])
        if preset['ratio'] is not None:
            self._widget.ratioCheck.setChecked(True)
        self._onGatesChanged()
        if self._gateSpecs():
            self._widget.setGateStatus(f"preset {preset['name']}: {len(preset['gates'])} gate(s), "
                                       "applied on the next Run.")

    def _onMeasureStedPulse(self):
        if self._tt is None:
            return
        if 'sted_pulse' not in self._tt.roles():
            self._widget.setGateStatus('no sted_pulse role on the card (stedPulseChannel)', error=True)
            return
        rep = float(self._widget.getSetting('rep_rate_mhz'))
        t0_ns = float(self._widget.getSetting('t0_ps')) / 1000.0
        detector = self._detectorName   # the marker belongs to this one, selected or not

        def body():
            hist = self._tt.sted_pulse_delay(duration_s=1.0, laser_rep_rate_mhz=rep)
            # The decay is shown with t0 applied (the IRF peak at 0); the
            # photodiode histogram is absolute, so the marker moves by t0.
            marker = float(hist.peak_ns) - t0_ns

            def show():
                self._stateOf(detector)['_stedPeakNs'] = marker
                if detector == self._detectorName:
                    self._widget.setStedMarker(marker)
                self._widget.setGateStatus(f'STED pulse at {hist.peak_ns:.3f} ns after the sync '
                                           f'({marker:+.3f} ns on the decay axis)')
            self._invokeOnControllerThread(show)
        self._runOnWorker(body, 'measuring the STED pulse')

    def _onPoolToggled(self, enabled: bool):
        if not enabled:
            for name in self._detectors:
                state = self._stateOf(name)
                state['_pooledLifetimes'] = []
                state['_pooledSeen'] = 0
        self._renderHistogram()
        self._renderOverlayOthers()

    def _poolLifetimes(self, lifetime_ns, state=None):
        """Add one scan's valid lifetimes to the pooled histogram's sample.

        The pool is one array of at most ``POOL_MAX_VALUES``: below that every
        value is kept; above it a uniform reservoir sample of all values
        seen, so the histogram's shape is that of every scan pooled while
        memory and the per-render cost stay bounded.
        """
        state = self.__dict__ if state is None else state   # a detector's own pool
        values = np.asarray(lifetime_ns, dtype=np.float32).ravel()
        values = values[np.isfinite(values) & (values > 0)]
        pool = state['_pooledLifetimes'][0] if state['_pooledLifetimes'] else np.zeros(0, np.float32)
        seen = int(state.get('_pooledSeen', pool.size))
        total = seen + values.size
        if pool.size + values.size <= POOL_MAX_VALUES:
            pool = np.concatenate([pool, values])
        elif values.size:
            rng = np.random.default_rng()
            if pool.size < POOL_MAX_VALUES:   # fill up first
                room = POOL_MAX_VALUES - pool.size
                pool = np.concatenate([pool, values[:room]])
                values = values[room:]
                seen += room
            # Each new value replaces a pooled one with probability
            # POOL_MAX_VALUES / (values seen so far): the reservoir rule,
            # vectorised per scan.
            take = int(rng.binomial(values.size, min(1.0, POOL_MAX_VALUES / max(1, total))))
            if take:
                slots = rng.choice(pool.size, size=min(take, pool.size), replace=False)
                pool[slots] = rng.choice(values, size=slots.size, replace=False)
        state['_pooledLifetimes'] = [pool]
        state['_pooledSeen'] = total

    def _onMeasureRepRate(self):
        if self._tt is None:
            return
        self._runOnWorker(self._measureRepRate, 'measuring the rep rate')

    def _measureRepRate(self):
        result = self._tt.rep_rate(duration_s=2.0)
        mhz = result.rate_hz / 1e6

        def apply():
            self._widget.setSetting('rep_rate_mhz', round(mhz, 4))
            self._onSettingChanged('rep_rate_mhz', round(mhz, 4))
            self._widget.setFooterStatus(result.summary())
        self._invokeOnControllerThread(apply)

    def _onFindT0(self):
        """Move t0 by where the last decay peaks: the worker's decay already
        carries the current t0 (a card delay or a roll), so the peak it
        shows is what is left to correct."""
        source = self._lastLive or self._lastProducts
        if source is None:
            self._widget.setFooterStatus('no decay yet: run a scan first', error=True)
            return
        peak_ns = getattr(source, 'peak_time_ns', None)
        if peak_ns is None:
            t = np.asarray(source.t_axis_ns)
            c = np.asarray(source.decay_counts)
            peak_ns = float(t[int(np.argmax(c))]) if c.size and c.sum() > 0 else 0.0
        if getattr(self, '_t0SourceId', None) == id(source):
            self._widget.setFooterStatus('t0 already taken from this decay: run a scan first',
                                         error=True)
            return
        # The decay was taken with the t0 of *its* acquisition, which the
        # widget's field may no longer show; the correction adds to that.
        acquired_t0 = (source.metadata or {}).get('t0_ps')
        base_t0 = float(acquired_t0 if acquired_t0 is not None
                        else self._widget.getSetting('t0_ps'))
        new_t0 = int(round(base_t0 + peak_ns * 1000.0))
        self._t0SourceId = id(source)
        self._widget.setSetting('t0_ps', new_t0)
        self._onSettingChanged('t0_ps', new_t0)
        self._widget.setFooterStatus(f't0_ps = {new_t0} (peak at {peak_ns:.3f} ns on top of the '
                                     f'acquisition\'s {int(base_t0)} ps); takes effect at the next scan')

    # ------------------------------------------------------------------ #
    # Live products                                                        #
    # ------------------------------------------------------------------ #

    def _onDetectorProducts(self, name, live):
        """One detector's products. The selected detector's are shown; the
        others' are only cached (below), so this costs no more per frame than
        a single detector did."""
        if self._closed or live is None:
            return
        if name == self._detectorName:
            self._onLiveProducts(live)
        else:
            self._cacheLiveProducts(name, live)

    def _cacheLiveProducts(self, name, live):
        """What a detector that is not selected delivered: kept as the
        selected one's would be, nothing drawn and no layer touched. The fit is
        the detector's own (upstream); the histogram, phasor and layers are
        made when the detector is selected, from this. With "Show all
        detectors" on, its curves are updated here."""
        state = self._cache.get(name)
        if state is None:
            return
        state['_lastLive'] = live
        state['_pileupMax'] = float(getattr(live, 'pileup_max', 0.0) or 0.0)
        state['_lastDecay'] = dict(
            t=np.asarray(live.t_axis_ns, dtype=float), counts=live.decay_counts,
            peak_ns=live.peak_time_ns, background_per_bin=live.background_per_bin,
            direction=live.tcspc_direction, tau_ns=live.global_tau_ns)
        if live.gate_images:
            state['_lastGateImages'] = dict(live.gate_images)
        if live.lifetime_ns is not None:
            state['_lastLifetime'] = np.asarray(live.lifetime_ns, dtype=np.float32)
        state['_lastRender'] = (live.intensity, state['_lastLifetime'], live.metadata)
        pooled = (live.is_final and live.lifetime_ns is not None
                  and self._widget.accumulateHistCheck.isChecked())
        if pooled:
            self._poolLifetimes(live.lifetime_ns, state)
        if self._widget.isShowAll():
            self._widget.updateOverlayDecay(name, state['_lastDecay']['t'], live.decay_counts)
            if pooled or live.lifetime_ns is not None:
                self._widget.updateOverlayHistogram(name, self._histogramValues(state))

    def _onLiveProducts(self, live):
        if self._closed or live is None:
            return
        self._lastLive = live
        self._pileupMax = float(getattr(live, 'pileup_max', 0.0) or 0.0)
        self._render(live.intensity, live.lifetime_ns, live.decay_counts, live.t_axis_ns,
                     peak_ns=live.peak_time_ns, background_per_bin=live.background_per_bin,
                     direction=live.tcspc_direction, tau_ns=live.global_tau_ns,
                     metadata=live.metadata, is_final=live.is_final,
                     gate_images=live.gate_images)
        if live.is_final and live.lifetime_ns is not None and self._widget.accumulateHistCheck.isChecked():
            self._poolLifetimes(live.lifetime_ns)
            self._renderHistogram()

    def _render(self, intensity, lifetime_ns, decay_counts, t_axis_ns, *, peak_ns, background_per_bin,
                direction, tau_ns, metadata, is_final, gate_images=None):
        widget = self._widget
        t = np.asarray(t_axis_ns, dtype=float)
        binwidth_ps = float(t[1] - t[0]) * 1000.0 if t.size > 1 else None
        self._lastDecay = dict(t=t, counts=decay_counts, peak_ns=peak_ns,
                               background_per_bin=background_per_bin, direction=direction,
                               tau_ns=tau_ns, binwidth_ps=binwidth_ps)
        self._drawDecay()
        if gate_images:
            self._lastGateImages = dict(gate_images)
        # An intensity-only preview (live_fit_period_s = 0, or between fits)
        # carries no lifetime: the views keep the last fitted one.
        if lifetime_ns is not None:
            self._lastLifetime = np.asarray(lifetime_ns, dtype=np.float32)
        lifetime_ns = self._lastLifetime
        self._lastRender = (intensity, lifetime_ns, metadata)
        self._renderHistogram()
        if widget.getMode() == 'Tau STED' and lifetime_ns is not None:
            widget.updateScatter(intensity, lifetime_ns)
        self._renderLayers(intensity, lifetime_ns, metadata)

    def _drawDecay(self):
        """The selected detector's decay and phasor from ``_lastDecay`` (the
        empty decay plot when it has none)."""
        widget = self._widget
        decay = self._lastDecay
        if decay is None:
            widget.clearDecay(self._detectorName)
            widget.updatePhasor(None, None)
            return
        t = decay['t']
        binwidth_ps = decay.get('binwidth_ps')
        if binwidth_ps is None and t.size > 1:
            binwidth_ps = float(t[1] - t[0]) * 1000.0
        widget.updateDecay(t, decay['counts'], peak_ns=decay['peak_ns'],
                           background_per_bin=decay['background_per_bin'],
                           direction=decay['direction'], tau_ns=decay['tau_ns'],
                           binwidth_ps=binwidth_ps, sted_ns=self._stedPeakNs,
                           detector=self._detectorName)
        g, s = phasor_point(t, decay['counts'], float(widget.getSetting('rep_rate_mhz')),
                            decay['peak_ns'] or 0.0)
        widget.updatePhasor(g, s)

    def _renderLast(self):
        render = getattr(self, '_lastRender', None)
        if render is None:
            return
        intensity, lifetime_ns, metadata = render
        self._renderHistogram()
        if self._widget.getMode() == 'Tau STED' and lifetime_ns is not None:
            self._widget.updateScatter(intensity, lifetime_ns)
        self._renderLayers(intensity, lifetime_ns, metadata)

    def _renderGateLayers(self, wanted: set):
        """One layer per gate image of the last frame (``FLIM › gate:late``),
        plus the ratio of the last to the first gate, in Gated STED mode."""
        widget = self._widget
        images = getattr(self, '_lastGateImages', None) or {}
        if widget.getMode() != 'Gated STED' or not images:
            return
        names = list(images)
        if widget.gateLayersCheck.isChecked():
            for index, name in enumerate(names):
                kind = f'gate:{name}'
                self._upsertLayer(kind, np.asarray(images[name], dtype=np.float32),
                                  colormap=GATE_COLORMAPS[index % len(GATE_COLORMAPS)])
                wanted.add(self._layerName(kind))
        if widget.ratioCheck.isChecked() and len(names) >= 2:
            self._upsertLayer('gate ratio', ratio_image(images[names[-1]], images[names[0]]),
                              colormap='inferno')
            wanted.add(self._layerName('gate ratio'))

    def _histogramValues(self, state=None):
        """The lifetimes the histogram of a detector (default: the selected
        one) shows: its pooled sample, or its last lifetime image."""
        state = self.__dict__ if state is None else state
        if self._widget.accumulateHistCheck.isChecked() and state['_pooledLifetimes']:
            return state['_pooledLifetimes'][0]
        render = state['_lastRender']
        if render is None or render[1] is None:
            return np.zeros(0)
        return np.asarray(render[1]).ravel()

    def _renderHistogram(self):
        self._widget.updateLifetimeHistogram(self._histogramValues(), detector=self._detectorName)

    def _onShowAllToggled(self, on: bool):
        """Show all detectors: draw the selected detector's curves (which
        the widget now takes as overlay curves) and every other's from its
        cache. Off: the widget has restored the single-detector plots; they
        are drawn again from the same data."""
        self._widget.ensureOverlayCurves(list(self._detectors))
        self._drawDecay()
        self._renderHistogram()
        self._renderOverlayOthers()

    def _renderOverlayOthers(self):
        """The other detectors' decay and histogram curves, from their caches
        (nothing unless "Show all detectors" is on)."""
        widget = self._widget
        if not widget.isShowAll():
            return
        for name in self._detectors:
            if name == self._detectorName:
                continue
            state = self._cache[name]
            decay = state['_lastDecay']
            if decay is None:
                widget.updateOverlayDecay(name, np.zeros(0), np.zeros(0))
            else:
                widget.updateOverlayDecay(name, decay['t'], decay['counts'])
            widget.updateOverlayHistogram(name, self._histogramValues(state))

    # ------------------------------------------------------------------ #
    # Viewer layers                                                        #
    # ------------------------------------------------------------------ #

    def _layerName(self, kind: str) -> str:
        return f'{self._detectorName} › {kind}'

    def _layerScale(self):
        detector = self.detector
        try:
            sizes = list(detector.pixelSizeUm)
        except Exception:
            return None
        return [float(v) for v in sizes[-2:]] if len(sizes) >= 2 else None

    def _upsertLayer(self, kind: str, image, **options):
        name = self._layerName(kind)
        image = np.ascontiguousarray(image)
        self._commChannel.sigUpsertStaticLayer.emit(name, image, self._layerScale(), dict(options))
        self._layers.add(name)

    def _removeLayer(self, name: str):
        if name in self._layers:
            self._commChannel.sigRemoveStaticLayer.emit(name)
            self._layers.discard(name)

    def _removeAllLayers(self):
        for name in list(self._layers):
            self._removeLayer(name)

    def _renderLayers(self, intensity, lifetime_ns, metadata):
        widget = self._widget
        display = widget.getDisplay()
        wanted = set()
        tau_range = widget.getColourRange()
        intensity = np.asarray(intensity, dtype=np.float32)
        if display == 'lifetime' and lifetime_ns is not None:
            self._upsertLayer('lifetime', np.asarray(lifetime_ns, dtype=np.float32),
                              colormap='viridis', contrast_limits=tau_range)
            wanted.add(self._layerName('lifetime'))
        elif display == 'intensity':
            self._upsertLayer('intensity', intensity, colormap='gray')
            wanted.add(self._layerName('intensity'))
        elif display == 'overlay' and lifetime_ns is not None:
            self._upsertLayer('τ overlay', tau_overlay_rgb(lifetime_ns, intensity, tau_range), rgb=True)
            wanted.add(self._layerName('τ overlay'))
        self._renderGateLayers(wanted)
        if widget.pileupMapCheck.isChecked() and widget.getMode() == 'Tau STED':
            dwell_s = float((metadata or {}).get('dwell_s', 0.0) or 0.0)
            # Accumulated intensities span that many scans' worth of pulses;
            # the rate is the acquisition's, not the widget's current field.
            frames = int((metadata or {}).get('frames_accumulated', 1) or 1)
            rep_hz = float((metadata or {}).get('laser_rep_rate_mhz', 0.0) or 0.0) * 1e6
            if rep_hz <= 0:
                rep_hz = float(widget.getSetting('rep_rate_mhz')) * 1e6
            if dwell_s > 0 and rep_hz > 0:
                self._upsertLayer('pile-up', pileup_fraction(intensity, rep_hz, dwell_s * frames),
                                  colormap='inferno', contrast_limits=(0.0, 0.1))
                wanted.add(self._layerName('pile-up'))
        for name in list(self._layers):
            if name not in wanted:
                self._removeLayer(name)

    # ------------------------------------------------------------------ #
    # The Run path (worker thread)                                         #
    # ------------------------------------------------------------------ #

    def _buildFacade(self, detectorName):
        """The workflow facade of one detector (a name), or of several (a
        list: "Keep histograms" runs them all in one scan)."""
        from imswitch.imcontrol.model.workflows.facade import build_facade_from_master
        several = not isinstance(detectorName, str)
        return build_facade_from_master(
            self._master,
            time_resolved_detector_name=None if several else detectorName,
            time_resolved_detector_names=list(detectorName) if several else None,
            scan_workflow=getattr(self._commChannel, 'scanWorkflow', None),
            scan_done_signal=getattr(self._commChannel, 'sigScanDone', None),
        )

    def _workerBusy(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def _fitConfig(self) -> LifetimeFitConfig:
        widget = self._widget
        return LifetimeFitConfig(
            method=str(widget.getSetting('fit_method')),
            min_counts_per_pixel=int(widget.getSetting('min_counts')),
            laser_rep_rate_mhz=float(widget.getSetting('rep_rate_mhz')),
        )

    def _detectorFitConfig(self, name) -> Optional[LifetimeFitConfig]:
        """A detector's own fit settings (method, threshold, rep rate) from
        its parameters, for the detectors of a run that are not selected:
        the widget's fields are the selected one's."""
        try:
            parameters = self._detectors[name].parameters
            return LifetimeFitConfig(
                method=str(parameters['fit_method'].value),
                min_counts_per_pixel=int(parameters['min_counts_per_pixel'].value),
                laser_rep_rate_mhz=float(parameters['laser_rep_rate_mhz'].value),
            )
        except Exception:
            return None

    def _runParams(self, keep: bool = False, detectors=()):
        from imswitch.imcontrol.model.workflows.time_resolved import TimeResolvedWorkflowParams
        gates = self._gateSpecs() if self._widget.getMode() == 'Gated STED' else ()
        fits = {}
        for name in detectors:
            if name != self._detectorName:
                fit = self._detectorFitConfig(name)
                if fit is not None:
                    fits[name] = fit
        return TimeResolvedWorkflowParams(
            capture_cube=bool(keep), gates=gates, fit=self._fitConfig(), timeout_s=RUN_TIMEOUT_S,
            measurement_name=str(self._widget.nameEdit.text() or 'lifetime'),
            save_h5=False, save_npz=False, save_tiff=False, fit_by_detector=fits,
        )

    # ------------------------------------------------------------------ #
    # Keep histograms                                                      #
    # ------------------------------------------------------------------ #

    def _keepHistograms(self) -> bool:
        return bool(self._widget.keepHistogramsCheck.isChecked())

    def _keepDetectorNames(self) -> list:
        """The detectors a "Keep histograms" run covers: the selected one,
        then every other that takes part in scans (``enabled``). A detector
        switched off would never deliver its final frame."""
        names = [self._detectorName] if self._detectorName is not None else []
        for name, detector in self._detectors.items():
            if name in names:
                continue
            try:
                enabled = str(detector.parameters['enabled'].value).strip().lower() in (
                    'true', '1', 'yes', 'on')
            except Exception:
                enabled = True
            if enabled:
                names.append(name)
        return names

    @staticmethod
    def _keepLimitBytes() -> int:
        return memory_limits.effectiveBytes('keptHistogramsBytes', KEPT_HISTOGRAMS_DEFAULT_BYTES)

    def _scanDims(self):
        """(nx, ny) of the scan the panel would run: the Scan panel's, else
        the last scan this panel saw, else None."""
        getter = getattr(self._commChannel, 'getDimsScan', None)
        if callable(getter):
            try:
                dims = getter()
                nx, ny = int(dims[0]), int(dims[1])
                if nx > 0 and ny > 0:
                    return nx, ny
            except Exception:
                pass
        return self._lastScanDims

    def _cubeEstimate(self, names):
        """``({name: (shape, bytes)}, total bytes)`` of the cubes a run of
        ``names`` would keep; None for what cannot be known before a scan."""
        dims = self._scanDims()
        shapes = {}
        for name in names:
            try:
                bins = int(self._detectors[name].parameters['n_bins'].value)
            except Exception:
                bins = None
            if dims is None or not bins:
                shapes[name] = None
            else:
                shape = (dims[1], dims[0], bins)
                shapes[name] = (shape, int(np.prod(shape)) * CUBE_BIN_BYTES)
        if any(v is None for v in shapes.values()):
            return shapes, None
        return shapes, sum(v[1] for v in shapes.values())

    def _estimateText(self, names) -> str:
        shapes, total = self._cubeEstimate(names)
        limit = memory_limits.describeBytes(self._keepLimitBytes())
        if total is None:
            return (f'Size: known at the first scan ({len(names)} detector'
                    f'{"s" if len(names) != 1 else ""}; limit {limit}, '
                    f'{memory_limits.settingRef("keptHistogramsBytes")}).')
        distinct = {v[0] for v in shapes.values()}
        if len(distinct) == 1:
            shape, nbytes = next(iter(shapes.values()))
            text = f'{describe_cube(shape, nbytes)} per detector'
        else:
            text = '; '.join(f'{name} {describe_cube(*v)}' for name, v in shapes.items())
        return (f'This scan: {text}; {len(names)} detector{"s" if len(names) != 1 else ""} '
                f'{memory_limits.describeBytes(total)} of the {limit} limit '
                f'({memory_limits.settingRef("keptHistogramsBytes")}).')

    def _refreshKeepHint(self):
        try:
            self._widget.setKeepHistogramsHint(self._estimateText(self._keepDetectorNames()))
        except Exception as error:   # a hint must never break the panel
            self._logger.debug(f'keep-histograms hint: {error}')

    def _keepRefusal(self, names) -> Optional[str]:
        """Why a "Keep histograms" run of ``names`` must not start, or None."""
        shapes, total = self._cubeEstimate(names)
        limit = self._keepLimitBytes()
        if total is not None and total > limit:
            each = '; '.join(f'{name} {describe_cube(*v)}' for name, v in shapes.items())
            return (f'Keep histograms: {each} -- {memory_limits.describeBytes(total)} together, '
                    f'above the {memory_limits.describeBytes(limit)} limit '
                    f'({memory_limits.settingRef("keptHistogramsBytes")}); untick it or '
                    'scan fewer pixels or bins')
        return None

    def _onKeepHistogramsToggled(self, on: bool):
        """Ticked: the next Run once / Live keeps the cubes. Unticked: the
        kept cubes are freed at once.

        Only this panel's runs are covered. Keeping the cube of a scan
        started from the Scan panel would need a product session armed for
        it: its shape is not known at ``scanStarting`` (an armed session
        makes the Swabian backend refuse a z/t scan), a script that opens
        its own session during it would be refused, and the final frame
        lands after scan-done -- in all, the standing session the run path
        avoids."""
        if not on:
            self._freeKept()
        self._refreshKeepHint()
        self._showKeptStatus()

    def _freeKept(self):
        self._kept = {}

    def _showKeptStatus(self, note: str = '', error: bool = False):
        kept = self._kept
        if kept:
            total = sum(int(entry['nbytes']) for entry in kept.values())
            text = (f'histograms kept: {len(kept)} detector{"s" if len(kept) != 1 else ""}, '
                    f'{memory_limits.describeBytes(total)}')
        elif self._keepHistograms():
            text = 'histograms: none kept yet'
        else:
            text = ''
        self._widget.setKeptStatus(text + (f' -- {note}' if note else ''), error=error)

    def _keepResults(self, products_by_detector: dict, params, run_id: str):
        """Keep the cubes of a finished run, replacing each detector's
        previous one -- unless the new frame is invalid and a valid one is
        kept (a stopped or broken frame must not throw away a good cube)."""
        notes = []
        for name, products in products_by_detector.items():
            cube = products.cube_counts
            if cube is None:
                continue
            valid = bool((products.metadata or {}).get('frame_valid', True))
            previous = self._kept.get(name)
            if not valid and previous is not None and previous['valid']:
                notes.append(f'{name}: frame invalid, the previous histograms are kept')
                continue
            self._kept[name] = dict(products=products, params=params, run_id=run_id,
                                    nbytes=int(np.asarray(cube).nbytes), valid=valid)
        total = sum(int(entry['nbytes']) for entry in self._kept.values())
        limit = self._keepLimitBytes()
        if total > limit:
            # Only when the size was not known before the scan.
            self._freeKept()
            self._showKeptStatus(
                f'{memory_limits.describeBytes(total)} is above the '
                f'{memory_limits.describeBytes(limit)} limit '
                f'({memory_limits.settingRef("keptHistogramsBytes")}): not kept', error=True)
            return
        self._showKeptStatus('; '.join(notes), error=bool(notes))

    # ------------------------------------------------------------------ #
    # The run                                                              #
    # ------------------------------------------------------------------ #

    def _onLiveToggled(self, enabled: bool):
        if enabled:
            if not self._startRun(live=True):
                self._widget.setRunning(False)
        else:
            self._onStop()

    def _startRun(self, live: bool) -> bool:
        if self._detectorName is None:
            return False
        if self._workerBusy():
            self._widget.setFooterStatus('a run is in progress', error=True)
            return False
        if self._widget.getMode() == 'Gated STED' and not self._gateSpecs():
            self._widget.setFooterStatus('Gated STED needs at least one gate', error=True)
            return False
        refusal = commonStopOf(self).refusal('The lifetime run')
        if refusal:
            self._widget.setFooterStatus(refusal, error=True)
            return False
        keep = self._keepHistograms()
        names = self._keepDetectorNames() if keep else [self._detectorName]
        if keep:
            self._refreshKeepHint()
            refusal = self._keepRefusal(names)
            if refusal:
                self._widget.setFooterStatus(refusal, error=True)
                self._showKeptStatus('run refused: above the memory limit', error=True)
                return False
        self._stopEvent.clear()
        self._live = live
        snapshot = dict(detector=self._detectorName, detectors=names, keep=keep,
                        params=self._runParams(keep, names),
                        accumulate=max(1, int(self._widget.accumulateSpin.value())))
        self._worker = threading.Thread(target=self._runLoop, args=(snapshot,),
                                        name='LifetimeRun', daemon=True)
        self._widget.setRunning(True, live)
        self._widget.setFooterStatus('running…' if not keep else
                                     f'running {", ".join(names)}, keeping histograms…')
        self._runActive = True
        # Before its first scan, which nests under it.
        commonStopOf(self).begin(parent=None)
        self._worker.start()
        return True

    def _runLoop(self, snapshot: dict):
        from imswitch.imcontrol.model.workflows.time_resolved import TimeResolvedScanWorkflow
        error = None
        keep = snapshot.get('keep', False)
        try:
            facade = self._buildFacade(snapshot['detectors'] if keep else snapshot['detector'])
            while not self._stopEvent.is_set():
                if not keep:
                    collected = []
                    for _k in range(snapshot['accumulate']):
                        if self._stopEvent.is_set():
                            break
                        result = TimeResolvedScanWorkflow(facade, snapshot['params']).run()
                        collected.append(result.products)
                    if collected:
                        products = combine_products(collected)
                        self._invokeOnControllerThread(partial(
                            self._onDetectorRunProducts, snapshot['detector'],
                            products, snapshot['params']))
                else:
                    self._runKeepingOnce(facade, snapshot, TimeResolvedScanWorkflow)
                if not self._live:
                    break
        except Exception as exc:  # reported on the GUI thread
            error = exc
        finally:
            self._invokeOnControllerThread(partial(self._onRunFinished, error))

    def _runKeepingOnce(self, facade, snapshot, workflowClass):
        """One Run once / Live frame of a "Keep histograms" run: every
        detector, ``accumulate`` scans, ONE summed cube per detector (each
        scan's cube is added and dropped, so at most one more is in RAM)."""
        collected, cubes, errors, runId = {}, {}, {}, ''
        for _k in range(snapshot['accumulate']):
            if self._stopEvent.is_set():
                break
            result = workflowClass(facade, snapshot['params']).run()
            runId = result.run_id or runId
            for name, products in result.products_by_detector.items():
                if products.cube_counts is not None:
                    cubes[name] = add_cube(cubes.get(name), products.cube_counts)
                    products = replace(products, cube_counts=None)
                collected.setdefault(name, []).append(products)
            errors.update(result.errors_by_detector)
        if not collected:
            return
        combined = {}
        for name, items in collected.items():
            try:
                products = combine_products(items)
            except ValueError as exc:
                errors[name] = exc
                continue
            if name in cubes:
                products = replace(products, cube_counts=cubes[name])
            combined[name] = products
        self._invokeOnControllerThread(
            partial(self._onRunResults, combined, snapshot['params'], errors, runId))

    def _onRunResults(self, products_by_detector: dict, params, errors: dict, run_id: str):
        """A "Keep histograms" run's results: each detector's products into
        its own state (the selected one is shown), its cube kept."""
        if self._closed:
            return
        self._keepResults(products_by_detector, params, run_id)
        for name, products in products_by_detector.items():
            light = replace(products, cube_counts=None)   # the cube lives in _kept only
            if name == self._detectorName:
                self._onRunProducts(light, params)
            elif name in self._cache:
                self._cacheRunProducts(name, light, params)
        if errors:
            self._widget.setFooterStatus(
                self._widget.footerStatus.text() + '   ' + '; '.join(
                    f'{name}: {error}' for name, error in errors.items()), error=True)

    def _onDetectorRunProducts(self, name, products: TimeResolvedScanProducts, params=None):
        """A Run's products, filed under ``name``, the detector the run was
        started on: shown when it is still selected, otherwise only cached
        for it (the selection may have changed while the run was going)."""
        if self._closed:
            return
        if name == self._detectorName:
            self._onRunProducts(products, params)
        elif name in self._cache:
            self._cacheRunProducts(name, products, params)
            self._widget.setFooterStatus(f'run on {name} finished: select {name} to see it')

    def _cacheRunProducts(self, name, products: TimeResolvedScanProducts, params):
        """A Run's products for a detector that is not selected: kept as
        :meth:`_cacheLiveProducts` keeps live ones, nothing drawn."""
        state = self._cache[name]
        self._noteRunGates(products, params)
        metadata = products.metadata or {}
        state['_lastProducts'] = products
        state['_lastRunParams'] = params
        state['_pileupMax'] = float(products.pileup_max or metadata.get('pileup_max', 0.0) or 0.0)
        state['_lastDecay'] = dict(
            t=np.asarray(products.t_axis_ns, dtype=float), counts=products.decay_counts,
            peak_ns=metadata.get('peak_time_ns'),
            background_per_bin=float(metadata.get('background_per_bin', 0.0) or 0.0),
            direction=str(products.tcspc_direction or 'forward'),
            tau_ns=float(products.global_tau_ns or 0.0))
        if products.gate_images:
            state['_lastGateImages'] = dict(products.gate_images)
        if products.lifetime_ns is not None:
            state['_lastLifetime'] = np.asarray(products.lifetime_ns, dtype=np.float32)
            if self._widget.accumulateHistCheck.isChecked():
                self._poolLifetimes(products.lifetime_ns, state)
        state['_lastRender'] = (products.intensity, state['_lastLifetime'], products.metadata)
        self._renderOverlayOthers()

    @staticmethod
    def _noteRunGates(products: TimeResolvedScanProducts, params):
        if params is not None and params.gates:
            products.metadata['gates_configured'] = [
                dict(name=g.name, start_ns=g.start_ns, stop_ns=g.stop_ns, reference=g.reference)
                for g in params.gates
            ]

    def _onRunProducts(self, products: TimeResolvedScanProducts, params=None):
        if self._closed:
            return
        self._lastProducts = products
        self._lastRunParams = params
        shape = np.shape(products.intensity)
        if len(shape) == 2:
            self._lastScanDims = (int(shape[1]), int(shape[0]))
        self._noteRunGates(products, params)
        self._pileupMax = float(products.pileup_max or (products.metadata or {}).get('pileup_max', 0.0) or 0.0)
        self._render(products.intensity, products.lifetime_ns, products.decay_counts,
                     products.t_axis_ns, peak_ns=(products.metadata or {}).get('peak_time_ns'),
                     background_per_bin=float((products.metadata or {}).get('background_per_bin', 0.0) or 0.0),
                     direction=str(products.tcspc_direction or 'forward'),
                     tau_ns=float(products.global_tau_ns or 0.0), metadata=products.metadata,
                     is_final=True, gate_images=products.gate_images)
        if products.lifetime_ns is not None and self._widget.accumulateHistCheck.isChecked():
            self._poolLifetimes(products.lifetime_ns)
            self._renderHistogram()
        n = int((products.metadata or {}).get('frames_accumulated', 1) or 1)
        valid = bool((products.metadata or {}).get('frame_valid', True))
        self._widget.setFooterStatus(
            f'{"live" if self._live else "run"}: {n} scan{"s" if n != 1 else ""}, '
            f'global τ {float(products.global_tau_ns or 0.0):.2f} ns, '
            f'{int(np.asarray(products.decay_counts).sum()):,} photons'
            + ('' if valid else '  -- FRAME INVALID: the card did not close it or dropped tags'),
            error=not valid)

    def _onRunFinished(self, error):
        self._runActive = False
        commonStopOf(self).end()
        if self._closed:
            return
        self._live = False
        self._widget.setRunning(False)
        if error is not None:
            self._logger.error(f'Lifetime run failed: {error}')
            self._widget.setFooterStatus(f'run failed: {error}', error=True)
        elif self._stopEvent.is_set():
            self._widget.setFooterStatus('stopped')
        self._refreshKeepHint()

    def _onStopClicked(self):
        """The panel's Stop: the common Stop during a Run or Live; a card
        diagnostic is cancelled by the panel's own stop."""
        if self.__dict__.get('_runActive', False):
            commonStopOf(self).clicked(fallback=self._onStop)
        else:
            self._onStop()

    def _stopAfterScan(self) -> bool:
        self._stopEvent.set()
        if self._workerBusy():
            self._widget.setFooterStatus('stopping after this scan…')
        return True

    def _stopNowForCommonStop(self) -> bool:
        self._onStop()
        return True

    def _onStop(self):
        self._stopEvent.set()
        self._cancelCardCall()
        if self._workerBusy():
            try:
                self._commChannel.sigAbortScan.emit()
            except Exception:
                pass
            self._widget.setFooterStatus('stopping…')

    def _runOnWorker(self, function, what: str):
        """One blocking card call on a worker thread (sweep, scope, preflight)."""
        if self._workerBusy():
            self._widget.setFooterStatus(f'busy; {what} must wait for the run', error=True)
            return

        token = CancelToken()
        self._cardToken = token

        def body():
            error = None
            setCurrentCancelToken(token)   # Stop / shutdown reach the card's waits
            try:
                function()
            except OperationCancelled as exc:
                error = exc
            except Exception as exc:
                error = exc
            finally:
                clearCurrentCancelToken()
                self._invokeOnControllerThread(partial(self._onCardCallFinished, what, error))
        self._worker = threading.Thread(target=body, name='LifetimeCard', daemon=True)
        self._widget.setRunning(True)        # Stop cancels the diagnostic too
        self._widget.setFooterStatus(f'{what}…')
        self._worker.start()

    def _cancelCardCall(self):
        token = self._cardToken
        if token is not None:
            try:
                token.requestStop()
            except Exception:
                pass

    def _onCardCallFinished(self, what: str, error):
        if self._closed:
            return
        self._widget.setRunning(False)
        if error is not None:
            self._logger.warning(f'{what} failed: {error}')
            self._widget.setFooterStatus(f'{what}: {error}', error=True)
            self._widget.appendSignalsText(f'{what}: {error}')
        elif self._widget.footerStatus.text().startswith(what):
            self._widget.setFooterStatus(f'{what} done')

    # ------------------------------------------------------------------ #
    # Save                                                                 #
    # ------------------------------------------------------------------ #

    def _onSave(self):
        """Save the last products into the Recording widget's folder.

        With "Keep histograms" ticked and cubes kept, the kept products are
        written, cube included -- the selected detector's, or with "Show all
        detectors" on every kept detector's, one set of files each named by
        its detector (``save_run_products``: what a script's run writes).
        Otherwise the selected detector's last products, as before (no cube).
        """
        from imswitch.imcontrol.model.workflows.time_resolved import (
            save_products,
            save_run_products,
        )
        folder = None
        getter = getattr(self._commChannel, 'getRecordingFolder', None)
        if callable(getter):
            try:
                folder = getter()
            except Exception:
                folder = None
        name = str(self._widget.nameEdit.text() or '')

        def paramsFor(runParams):
            # The gates (and fit) that produced these images, not the table's
            # current state: the file must describe what was measured.
            base = runParams if runParams is not None else self._runParams()
            return replace(base, save_h5=True, save_tiff=True, save_folder=folder,
                           measurement_name=name or base.measurement_name)

        kept = dict(self._kept) if self._keepHistograms() else {}
        if kept and self._widget.isShowAll():
            entries = kept
        elif self._detectorName in kept:
            entries = {self._detectorName: kept[self._detectorName]}
        else:
            entries = {}
        if entries:
            several = len(entries) > 1
            # One save per run the kept cubes came from (an invalid frame
            # leaves a detector's earlier cube kept).
            groups = {}
            for detector, entry in entries.items():
                groups.setdefault(entry['run_id'], {})[detector] = entry

            def body():
                paths = []
                for runId, group in groups.items():
                    first = next(iter(group.values()))
                    written = save_run_products(
                        {d: e['products'] for d, e in group.items()}, paramsFor(first['params']),
                        run_id=runId or None, detector_names=list(group),
                        name_by_detector=several)
                    for files in written.values():
                        paths.extend(str(p) for p in files.values())
                self._invokeOnControllerThread(
                    lambda: self._widget.setFooterStatus('saved (with histograms) ' + ', '.join(paths)))
            self._runOnWorker(body, 'saving')
            return

        products = self._lastProducts
        if products is None:
            self._widget.setFooterStatus('nothing to save: run a scan first', error=True)
            return
        params = paramsFor(self._lastRunParams)

        def body():
            paths = save_products(products, params)
            self._invokeOnControllerThread(
                lambda: self._widget.setFooterStatus(
                    'saved ' + ', '.join(str(p) for p in paths.values())))
        self._runOnWorker(body, 'saving')

    # ------------------------------------------------------------------ #
    # Signals panel                                                        #
    # ------------------------------------------------------------------ #

    def _onTriggerLevelEdited(self, role: str, volts: float):
        """A level typed into the Signals table: written on the card's I/O
        thread (the GUI never waits on the card); edits in quick succession
        land in order. A refusal puts the card's level back in the box."""
        if self._tt is None:
            return
        self._refreshLevelWarnings()
        self._writeLevel(role, volts, keep=False)

    def _writeLevel(self, role: str, volts: float, *, keep: bool):
        card = self._card
        try:
            card.assertWritable('trigger level')
            future = card.setTriggerLevelAsync(role, float(volts))
        except Exception as error:
            self._onLevelWritten(role, volts, keep, error)
            return
        future.add_done_callback(lambda done: self._invokeOnControllerThread(
            partial(self._onLevelWritten, role, volts, keep, done.exception())))

    def _onLevelWritten(self, role, volts, keep, error):
        if self._closed:
            return
        if error is not None:
            self._widget.setFooterStatus(f'{role}: {error}', error=True)
            try:
                self._widget.setTriggerLevel(role, self._tt.channels()[role].trigger_v)
            except Exception:
                pass
            self._refreshLevelWarnings()
            return
        self._widget.setTriggerLevel(role, volts)
        self._refreshLevelWarnings()
        text = f'{role} trigger level {volts:+.3f} V'
        if keep:
            text += self._keepLevel(role, volts)
        else:
            text += ' (until restart)'
        self._widget.setFooterStatus(text)

    def _refreshLevelWarnings(self, rates=None, *, filter_on=None):
        """The check column: for every configured input, what is wrong with
        its level, from the level alone and -- with a health sample -- from
        what it counts. The sync's rate is compared with the selected
        detector's laser_rep_rate_mhz when a sync is configured and the
        conditional filter is off."""
        if self._tt is None:
            return
        from imswitch.imcontrol.model.timeresolved.preflight import rep_rate_mismatch
        from imswitch.imcontrol.model.workflows.time_tagger_facade import level_warnings
        for role in self._tt.inputs():
            level = self._widget.triggerLevel(role)
            if level is None:
                continue
            rate = None if rates is None else rates.get(role)
            warnings = level_warnings(self._card, role, level, rate_hz=rate,
                                      scan_running=self._scanRunning)
            if (self._isSync(role) and rate and filter_on is False
                    and self.detector is not None):
                mismatch = rep_rate_mismatch(rate, float(self._widget.getSetting('rep_rate_mhz')))
                if mismatch:
                    warnings.append(mismatch)
            self._widget.setLevelWarnings(role, warnings)

    def _onFindLevel(self, role: str):
        """Find a trigger level for one input on the worker thread; the
        result is shown, never applied: Apply is the user's."""
        if self._tt is None or not role:
            return
        from imswitch.imcontrol.model.workflows.time_tagger_facade import signal_kind
        kind = signal_kind(role, self._card)
        if kind.get('scan_only') and getattr(self._card, 'scanHeld', False):
            self._widget.setLevelResult(
                f'{role} fires only during a scan, and this scan holds the card (the '
                'time-resolved detector takes part). Run the scan with the detector\'s '
                '"enabled" set to False (Repeat on) and find the level then; until '
                f'then keep about +0.5 V ({kind["typical"]}).', warn=True)
            return

        def body():
            result = self._tt.find_trigger_level(role, duration_s=0.1)
            self._invokeOnControllerThread(partial(self._showLevelResult, result))
        self._runOnWorker(body, f'finding the {role} level')

    def _showLevelResult(self, result):
        if self._closed:
            return
        self._levelResult = result
        lines = [result.summary(), f'  {"level (V)":>10}  rate (Hz)']
        lines += [f'  {v:+10.3f}  {r:,.0f}' for v, r in zip(result.levels_v, result.rates_hz)]
        self._widget.setSignalsText('\n'.join(lines))
        applicable = result.verdict in APPLICABLE_VERDICTS and result.level_v is not None
        line = result.block_line()
        self._widget.setLevelResult(
            result.summary() + (f'   Setup line: {line}' if line else ''),
            can_apply=applicable, can_keep=applicable and result.field_name is not None,
            can_copy=line is not None, warn=result.verdict != 'good')

    def _onApplyLevel(self, keep: bool):
        result = self._levelResult
        if result is None or result.level_v is None or result.role is None:
            return
        self._widget.setTriggerLevel(result.role, result.level_v)
        self._writeLevel(result.role, result.level_v, keep=keep)

    def _isSync(self, name) -> bool:
        """Whether an input carries a laser sync."""
        try:
            return self._card.channelInfo(name).kind == 'laser_sync'
        except Exception:
            return name == 'laser_sync'

    def _keepLevel(self, role, volts) -> str:
        """Write an applied level into the active setup file's timeTagger
        block -- into the input's entry of the ``inputs`` map, or its role
        field -- with the mechanism the laser presets and the shortcut
        editor use (``configfiletools.saveSetupInfo`` of the in-memory
        setup, restricted to the ``timeTagger`` section it owns)."""
        from imswitch.imcontrol.model import configfiletools
        from imswitch.imcontrol.model.managers.TimeTaggerManager import ROLE_FIELDS
        info = getattr(self._setupInfo, 'timeTagger', None)
        inputs = dict(getattr(info, 'inputs', None) or {})
        fields = ROLE_FIELDS.get(role)
        if info is None or (role not in inputs and fields is None):
            return '; not kept: this setup has no timeTagger block to keep it in'
        level = round(float(volts), 3)
        if role in inputs:
            name = f'inputs.{role}.triggerV'
            part = ('timeTagger', 'inputs', role, 'triggerV')
            inputs[role] = replace(inputs[role], triggerV=level)
            updated = replace(info, inputs=inputs)
        else:
            name = fields[1]
            part = ('timeTagger', fields[1])
            updated = replace(info, **{fields[1]: level})
        try:
            # The block is a frozen dataclass: the setup gets an updated copy.
            self._setupInfo.timeTagger = updated
            # Only this level is written into the file as it is on disk.
            configfiletools.saveSetupInfo(configfiletools.loadOptions()[0], self._setupInfo,
                                          sections=[part])
        except Exception as error:
            self._logger.warning(f'Could not keep {name} in the setup file: {error}')
            return f'; NOT kept in the setup file ({error}): copy the setup line instead'
        return f'; kept in the setup file ({name} = {float(volts):.3f})'

    def _onCopyLevel(self):
        result = self._levelResult
        line = result.block_line() if result is not None else None
        if not line:
            return
        from qtpy import QtWidgets
        QtWidgets.QApplication.clipboard().setText(line)
        self._widget.setFooterStatus(f'copied: {line}')

    def _onScopeSnapshot(self):
        if self._tt is None:
            return
        roles = [r for r in SCOPE_ROLES if r in self._tt.roles()]
        if not roles:
            self._widget.setSignalsText('no clock roles to show')
            return
        trigger = 'line_clock' if 'line_clock' in roles else roles[0]
        detector = self._detectorName

        def body():
            trace = self._tt.scope(roles, trigger_role=trigger, window_ps=2_000_000_000,
                                   duration_s=0.5, detector_name=detector)
            lines = [f'scope: 2 ms after the first {trigger} edge (rising edges, us)']
            for name, events in trace.items():
                rising = [t for t, state in events if state == 'rising']
                shown = ', '.join(f'{t / 1e6:.3f}' for t in rising[:8])
                more = f' … ({len(rising)} edges)' if len(rising) > 8 else ''
                lines.append(f'  {name:14s} {shown or "no edge"}{more}')
            self._invokeOnControllerThread(lambda: self._widget.setSignalsText('\n'.join(lines)))
        self._runOnWorker(body, 'scope snapshot')

    def _onPreflight(self):
        if self._tt is None:
            return
        detector = self._detectorName

        def body():
            report = self._tt.preflight(detector_name=detector, duration_s=1.0)
            items = [('ok' if report.ok and not report.warnings else 'warn' if report.ok else 'fail',
                      report.summary().split('\n')[0])]
            items += [(item.status, item.line()) for item in report.items]
            self._invokeOnControllerThread(lambda: self._widget.setPreflight(items))
        self._runOnWorker(body, 'pre-flight')

    # ------------------------------------------------------------------ #
    # Component state                                                      #
    # ------------------------------------------------------------------ #

    def getComponentState(self) -> dict:
        widget = self._widget
        return {
            'detector': self._detectorName,
            'mode': widget.getMode(),
            'display': widget.getDisplay(),
            'tau_min_ns': float(widget.getSetting('tau_min_ns')),
            'tau_max_ns': float(widget.getSetting('tau_max_ns')),
            'accumulate': int(widget.accumulateSpin.value()),
            'name': str(widget.nameEdit.text()),
            'log': bool(widget.logCheck.isChecked()),
            'pileup_map': bool(widget.pileupMapCheck.isChecked()),
            'hist_bins': int(widget.histBinsSpin.value()),
            'pool_scans': bool(widget.accumulateHistCheck.isChecked()),
            'gates': widget.getGates(),
            'gate_layers': bool(widget.gateLayersCheck.isChecked()),
            'ratio_layer': bool(widget.ratioCheck.isChecked()),
            'keep_histograms': bool(widget.keepHistogramsCheck.isChecked()),
        }

    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        """Settings only, in either mode: never a run, never a card write."""
        warnings = []
        widget = self._widget
        detector = state.get('detector')
        if detector:
            if detector in self._detectors:
                widget.setDetectors(list(self._detectors), detector)
                self._selectDetector(detector)
            else:
                warnings.append(f'detector {detector!r} is not in this setup')
        if 'mode' in state:
            widget.setMode(str(state['mode']))
        if 'display' in state:
            widget.setDisplay(str(state['display']))
        for key in ('tau_min_ns', 'tau_max_ns'):
            if key in state:
                try:
                    widget.setSetting(key, float(state[key]))
                except Exception as error:
                    warnings.append(f'{key}: {error}')
        if 'accumulate' in state:
            widget.accumulateSpin.setValue(int(state['accumulate']))
        if 'name' in state:
            widget.nameEdit.setText(str(state['name']))
        if 'log' in state:
            widget.logCheck.setChecked(bool(state['log']))
        if 'pileup_map' in state:
            widget.pileupMapCheck.setChecked(bool(state['pileup_map']))
        if 'hist_bins' in state:
            widget.histBinsSpin.setValue(int(state['hist_bins']))
        if 'pool_scans' in state:
            widget.accumulateHistCheck.setChecked(bool(state['pool_scans']))
        if 'gates' in state:
            try:
                widget.setGates(list(state['gates']))
            except Exception as error:
                warnings.append(f'gates: {error}')
        if 'gate_layers' in state:
            widget.gateLayersCheck.setChecked(bool(state['gate_layers']))
        if 'ratio_layer' in state:
            widget.ratioCheck.setChecked(bool(state['ratio_layer']))
        if 'keep_histograms' in state:
            widget.keepHistogramsCheck.setChecked(bool(state['keep_histograms']))
        return warnings

    def describeComponentState(self, state: dict) -> list[str]:
        return [f"mode: {state.get('mode', 'FLIM')}", f"display: {state.get('display', 'intensity')}",
                f"colour range: {state.get('tau_min_ns', '?')}–{state.get('tau_max_ns', '?')} ns",
                f"accumulate: {state.get('accumulate', 1)} scans"]

    # ------------------------------------------------------------------ #
    # Shutdown                                                             #
    # ------------------------------------------------------------------ #

    #: How long shutdown waits for a run or a diagnostic to drain.
    CLOSE_JOIN_S = 5.0

    def closeEvent(self):
        """Stop everything this controller runs and say whether it drained.

        A diagnostic (sweep, scope, pre-flight) owns the card's calibration
        transaction while it runs, so it is cancelled cooperatively (the
        facade's waits poll a cancel token) and joined; a run is aborted
        and joined. Returns ``False`` while a worker is still alive, so
        the card is not finalized under it.
        """
        self._closed = True
        self._stopEvent.set()
        self._cancelCardCall()
        self._freeKept()
        if self._card is not None:
            try:
                self._card.stopHealthSampling()
            except Exception:
                pass
        worker = self._worker
        drained = True
        if worker is not None and worker.is_alive():
            try:
                self._commChannel.sigAbortScan.emit()
            except Exception:
                pass
            worker.join(self.CLOSE_JOIN_S)
            if worker.is_alive():
                drained = False
                self._logger.error(
                    f'Lifetime worker {worker.name} is still running after '
                    f'{self.CLOSE_JOIN_S:g} s; the Time Tagger must not be freed under it'
                )
        for name, slot in list(self._productSlots.items()):
            try:
                self._detectors[name].sigTimeResolvedProducts.disconnect(slot)
            except Exception:
                pass
        self._productSlots.clear()
        return drained
