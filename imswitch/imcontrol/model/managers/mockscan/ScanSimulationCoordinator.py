import time
from dataclasses import dataclass

import numpy as np

from imswitch.imcommon.framework import Signal, SignalInterface, Thread


@dataclass(frozen=True)
class SimulatedScanPlan:
    """Per-scan plan for software-only NI-DAQ simulation."""

    frameCounts: dict
    duration: float
    nPositions: int
    samplesTotal: int

    @classmethod
    def fromScan(cls, setupInfo, signalDict, scanInfoDict,
                 detectorIsArmed=None):
        ttlDict = (signalDict or {}).get('TTLCycleSignalsDict', {}) or {}
        try:
            imgDims = list((scanInfoDict or {}).get('img_dims', []) or [])
            nPositions = int(np.prod(imgDims)) if imgDims else 0
            samplesTotal = int((scanInfoDict or {}).get('scan_samples_total', 0) or 0)
        except Exception:
            nPositions, samplesTotal = 0, 0

        sampleRate = float(getattr(setupInfo.scan, 'sampleRate', 0) or 0)
        duration = samplesTotal / sampleRate if sampleRate > 0 else 0.0

        # Detectors the scan coordinator deliberately left out of this scan.
        # Simulating frames for them would hand the recorder data that real
        # hardware would never produce, which is exactly the divergence the
        # mock setup exists to avoid. Absent key = legacy scan = nothing
        # excluded.
        excluded = set((scanInfoDict or {}).get('excludedDetectors', []) or [])

        frameCounts = {}
        for detectorName, detectorInfo in (setupInfo.detectors or {}).items():
            if not getattr(detectorInfo, 'forAcquisition', True):
                continue
            if detectorName in excluded:
                continue
            if detectorIsArmed is not None:
                try:
                    if not detectorIsArmed(detectorName):
                        continue
                except Exception:
                    # A state provider that cannot resolve the detector is not
                    # evidence that hardware would have produced a frame.
                    continue

            nFrames = cls._countRisingEdges(ttlDict.get(detectorName))
            if nFrames <= 0:
                # No explicit camera TTL in the scan signal. For scan recordings
                # the expected fallback is one frame per physical scan position.
                nFrames = nPositions
            if nFrames > 0:
                frameCounts[detectorName] = int(nFrames)

        return cls(
            frameCounts=frameCounts,
            duration=float(duration),
            nPositions=int(nPositions),
            samplesTotal=int(samplesTotal),
        )

    @staticmethod
    def _countRisingEdges(ttl):
        if ttl is None:
            return 0
        try:
            ttlArr = np.asarray(ttl).astype(np.int8, copy=False)
            if ttlArr.size < 1:
                return 0
        except Exception:
            return 0
        return int(np.count_nonzero(np.diff(ttlArr, prepend=0) == 1))


class ScanSimulationCoordinator(SignalInterface):
    """Owns software-only scan timing and virtual frame-trigger dispatch."""

    sigFrameTrigger = Signal(str, int)
    sigDone = Signal()

    def __init__(self, setupInfo, detectorIsArmed=None):
        super().__init__()
        self._setupInfo = setupInfo
        self._detectorIsArmed = detectorIsArmed
        self._worker = None
        self._activePlan = None

    def setDetectorStateProvider(self, detectorIsArmed):
        self._detectorIsArmed = detectorIsArmed

    @property
    def activePlan(self):
        return self._activePlan

    @property
    def isRunning(self):
        return self._worker is not None and self._worker.isRunning()

    @property
    def isActive(self):
        return self._worker is not None

    @property
    def progress(self):
        """How far through its run the simulated scan is, 0 to 1: where a
        stop finds the simulated outputs (NidaqManager.stopScan)."""
        worker = self._worker
        return 0.0 if worker is None else worker.progress

    def start(self, signalDict, scanInfoDict):
        self.stop(wait=True)
        self._activePlan = SimulatedScanPlan.fromScan(
            self._setupInfo, signalDict, scanInfoDict,
            detectorIsArmed=self._detectorIsArmed,
        )
        self._worker = SimulatedScanWorker(self._activePlan)
        self._worker.sigFrameTrigger.connect(self.sigFrameTrigger)
        self._worker.sigDone.connect(self.sigDone)
        self._worker.finished.connect(self._clearFinishedWorker)
        self._worker.start()
        return self._activePlan

    def stop(self, wait=False):
        worker = self._worker
        if worker is None:
            return
        worker.stop()
        worker.quit()
        if wait and worker.isRunning():
            worker.wait()
        if not worker.isRunning():
            self._worker = None

    def _clearFinishedWorker(self):
        self._worker = None


class SimulatedScanWorker(Thread):
    """Runs one software-only scan plan.

    Frame triggers are spread across the scan's own duration (its samples
    at the scan's sample rate) so consumers see progressive arrival rather
    than one burst at scan end, and the scan is done when a real one would
    be. It was capped at 5 s: a longer scan was done while a simulated
    detector, which delivers its samples as the scan clock makes them, was
    still filling its image -- the recording and the image came apart
    (reported 2026-12-02).
    """

    sigFrameTrigger = Signal(str, int)
    sigDone = Signal()

    _MIN_DURATION = 0.2
    _TICK = 0.03

    def __init__(self, plan):
        super().__init__()
        self._plan = plan
        self._running = True
        self._progress = 0.0

    @property
    def progress(self):
        return self._progress

    def stop(self):
        self._running = False

    @property
    def duration(self) -> float:
        """Wall-clock seconds the scan runs: its own, at least the minimum."""
        return max(self._MIN_DURATION, float(self._plan.duration))

    def run(self):
        duration = self.duration
        nTicks = max(1, int(round(duration / self._TICK)))
        delivered = {det: 0 for det in self._plan.frameCounts}

        for tick in range(1, nTicks + 1):
            if not self._running:
                return
            time.sleep(self._TICK)
            self._progress = tick / nTicks
            for detectorName, total in self._plan.frameCounts.items():
                want = (int(total) * tick) // nTicks
                n = want - delivered[detectorName]
                if n > 0:
                    delivered[detectorName] += n
                    self.sigFrameTrigger.emit(detectorName, int(n))

        if not self._running:
            return

        for detectorName, total in self._plan.frameCounts.items():
            n = int(total) - delivered[detectorName]
            if n > 0:
                self.sigFrameTrigger.emit(detectorName, int(n))
        self.sigDone.emit()
