"""Which detectors have a live layer in the image viewer, and in what state.

Qt- and napari-free: the image controller feeds it what happens (a frame, the
participants of a scan iteration, a run starting or ending, the user moving a
slider or locking an image) and applies the :class:`LayerAction` list each
event returns through the napari adapter
(:mod:`imswitch.imcontrol.view.widgets._napari_live_layers`), which is the only
code that creates, rebuilds, collapses or removes live layers.

The rule, as an operator sees it
--------------------------------
* A detector has a ``Live: <detector>`` layer once it has delivered a frame
  in this session -- free-running live view, or a scan it takes part in. A
  detector that has produced nothing has no layer.
* A scan's participants are known when it is built (NI-DAQ) or armed (any
  other engine). A participant gets its layer then, with the new scan's
  shape; a detector with a layer that is *not* in the scan becomes
  **stale**: its layer keeps only the plane it shows (no slider left over)
  and is drawn at half its opacity. It is not deleted.
  The exception is a camera that is acquiring at that moment (live view on
  and the camera ticked under *Acquire with*, or a recording using it): its
  frames keep coming, so it stays as it is. A camera whose live view was
  stopped, or that was unticked, becomes stale like the others.
* A stale layer comes back to full strength with the detector's next frame.
  It goes only when the user removes it (Remove stale) or when the setup
  says to remove stale layers automatically (``viewer.removeStaleLayers``).
* **Lock image** keeps a copy of a live image as an ordinary layer; a lock
  taken while a scan fills the image is marked partial.
* ``viewer.layerPerDetector`` restores the earlier rule for one release: a
  layer for every acquisition detector from startup, a non-participant
  reduced to its plane but neither dimmed nor removed.

States
------
``idle``           no layer (never delivered a frame, or its layer removed)
``live``           delivering frames outside a scan it takes part in
``armed``          in the scan being built, no frame of it yet
``participating``  delivered a frame of the current or the last run
``stale``          has a layer from earlier, not in the current scan
"""
from __future__ import annotations

import dataclasses
import enum
import time
from typing import Any, Iterable, Optional


class LayerState(str, enum.Enum):
    IDLE = 'idle'
    LIVE = 'live'
    ARMED = 'armed'
    PARTICIPATING = 'participating'
    STALE = 'stale'


#: States in which a detector has a live layer.
WITH_LAYER = frozenset({LayerState.LIVE, LayerState.ARMED,
                        LayerState.PARTICIPATING, LayerState.STALE})


@dataclasses.dataclass(frozen=True)
class LayerAction:
    """What the adapter has to do to one detector's live layer.

    ``kind``: ``create`` (make the layer, empty, if it is missing),
    ``collapse`` (keep only the shown plane), ``mark_stale`` /
    ``unmark_stale`` (dim / restore), ``remove`` (delete the layer).
    """
    kind: str
    detector: str


@dataclasses.dataclass
class Snapshot:
    """One locked image: a copy kept as its own layer."""
    name: str
    detector: str
    taken: float
    shape: tuple
    nbytes: int
    partial: bool


@dataclasses.dataclass
class DetectorRecord:
    name: str
    scanDriven: bool = False
    state: LayerState = LayerState.IDLE
    shape: Optional[tuple] = None
    scale: Optional[tuple] = None
    plane: Optional[tuple] = None
    #: Per axis of ``plane``: it advances faster than an image is completed
    #: (line steps) and is never followed.
    fast: tuple = ()
    geometry: Any = None
    #: Display properties to give the layer when it is created again after a
    #: removal (colormap, contrast_limits, gamma, opacity, blending, visible).
    display: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class FollowState:
    """Follow acquisition: whether the sliders follow the plane being written.

    On by default. Moving a slider during a run turns it off until the next
    run starts; the user unticking it keeps it off across runs.
    """
    on: bool = True
    offByUser: bool = False


#: Total size of locked images above which locking warns (MiB).
DEFAULT_SNAPSHOT_WARN_MB = 1024


class LiveLayerModel:
    """The live layers' state machine (see the module docstring)."""

    def __init__(self, detectors: dict, *, layerPerDetector: bool = False,
                 removeStaleLayers: bool = False,
                 snapshotWarnMB: float = DEFAULT_SNAPSHOT_WARN_MB,
                 clock=time.time, isAcquiring=None):
        """``detectors``: acquisition detector name -> whether a scan drives it."""
        self.records = {str(name): DetectorRecord(str(name), bool(scanDriven))
                        for name, scanDriven in dict(detectors).items()}
        self.layerPerDetector = bool(layerPerDetector)
        self.removeStaleLayers = bool(removeStaleLayers) and not self.layerPerDetector
        self.snapshotWarnBytes = int(float(snapshotWarnMB) * 1024 * 1024)
        self.follow = FollowState()
        self.runActive = False
        self.snapshots: list[Snapshot] = []
        self._participants: Optional[frozenset] = None
        self._clock = clock
        #: ``detector name -> bool``: whether it is acquiring now (see
        #: _isStreaming); None when nobody can say.
        self._isAcquiring = isAcquiring
        if self.layerPerDetector:
            for record in self.records.values():
                record.state = LayerState.LIVE

    # -- queries ---------------------------------------------------------------

    def record(self, name) -> DetectorRecord:
        name = str(name)
        if name not in self.records:
            self.records[name] = DetectorRecord(name)
        return self.records[name]

    def state(self, name) -> LayerState:
        return self.record(name).state

    def hasLayer(self, name) -> bool:
        return self.record(name).state in WITH_LAYER

    def initialLayers(self) -> list:
        """The detectors that get a layer at startup: none, or every one in
        the compatibility mode."""
        return list(self.records) if self.layerPerDetector else []

    def layered(self) -> list:
        return [name for name, r in self.records.items() if r.state in WITH_LAYER]

    def stale(self) -> list:
        return [name for name, r in self.records.items() if r.state is LayerState.STALE]

    def participants(self) -> Optional[frozenset]:
        return self._participants

    # -- events ----------------------------------------------------------------

    def frame(self, name, *, shape=None, scale=None, plane=None, fast=(), geometry=None) -> list:
        """A frame of ``name`` reached the viewer."""
        record = self.record(name)
        actions = []
        if record.state is LayerState.IDLE:
            actions.append(LayerAction('create', record.name))
        elif record.state is LayerState.STALE:
            if not self.layerPerDetector:
                actions.append(LayerAction('unmark_stale', record.name))
        inScan = (self.runActive and self._participants is not None
                  and record.name in self._participants)
        record.state = LayerState.PARTICIPATING if inScan else LayerState.LIVE
        record.shape = None if shape is None else tuple(int(v) for v in shape)
        record.scale = None if scale is None else tuple(float(v) for v in scale)
        record.plane = None if plane is None else tuple(int(v) for v in plane)
        record.fast = tuple(bool(v) for v in fast) if record.plane is not None else ()
        record.geometry = geometry
        return actions

    def runStarting(self) -> list:
        """A scan run starts: following comes back on unless the user turned
        it off, and the participants of the next iteration are awaited."""
        self.runActive = True
        self._participants = None
        if not self.follow.offByUser:
            self.follow.on = True
        return []

    def iterationParticipants(self, participants: Iterable[str]) -> list:
        """The detectors of the scan iteration being built or armed.

        Both sources feed this one input -- the NI-DAQ build's
        ``scanInfoDict`` and the scan coordinator's active iteration (every
        other engine) -- and the same set twice changes nothing.
        """
        participants = frozenset(str(name) for name in participants)
        if participants == self._participants:
            return []
        self._participants = participants
        actions = []
        for name in sorted(participants):
            record = self.record(name)
            if record.state is LayerState.IDLE:
                actions.append(LayerAction('create', name))
            elif record.state is LayerState.STALE and not self.layerPerDetector:
                actions.append(LayerAction('unmark_stale', name))
            record.state = LayerState.ARMED
        for name, record in self.records.items():
            if name in participants or record.state is LayerState.IDLE:
                continue
            if record.state is LayerState.STALE:
                continue
            if (record.state is LayerState.LIVE and not record.scanDriven
                    and (self.layerPerDetector or self._isStreaming(record))):
                # A camera streaming its own live view is not made stale by
                # a scan it is not in: its frames keep coming.
                continue
            actions.append(LayerAction('collapse', name))
            if self.layerPerDetector:
                record.state = LayerState.LIVE
                continue
            record.state = LayerState.STALE
            if self.removeStaleLayers:
                actions.append(LayerAction('remove', name))
                record.state = LayerState.IDLE
            else:
                actions.append(LayerAction('mark_stale', name))
        return actions

    def _isStreaming(self, record) -> bool:
        """ Whether this detector is acquiring right now, as the detectors
        manager says (live view on and the detector ticked under *Acquire
        with*, or a recording using it). A model that was given no way to
        ask assumes it is. """
        if self._isAcquiring is None:
            return True
        try:
            return bool(self._isAcquiring(record.name))
        except Exception:
            return True

    def runEnded(self) -> list:
        self.runActive = False
        return []

    def removeStale(self, names: Optional[Iterable[str]] = None) -> list:
        """The user removes stale layers (all, or the named ones)."""
        wanted = None if names is None else {str(n) for n in names}
        actions = []
        for name, record in self.records.items():
            if record.state is not LayerState.STALE:
                continue
            if wanted is not None and name not in wanted:
                continue
            record.state = LayerState.IDLE
            actions.append(LayerAction('remove', name))
        return actions

    def layerRemoved(self, name) -> None:
        """The layer went from the viewer some other way."""
        self.record(name).state = LayerState.IDLE

    def rememberDisplay(self, name, display: dict) -> None:
        self.record(name).display = dict(display or {})

    # -- following the acquisition -----------------------------------------------

    def followPlane(self, name) -> Optional[tuple]:
        """The plane the sliders should show for ``name``'s frame, or None
        (not following, no plane). An axis that advances faster than an
        image is completed (line steps) is None in it: its slider is left
        where it is."""
        if not self.follow.on:
            return None
        record = self.record(name)
        if record.plane is None:
            return None
        fast = record.fast if len(record.fast) == len(record.plane) else ()
        return tuple(None if fast and fast[k] else i for k, i in enumerate(record.plane))

    def userMovedSlider(self) -> bool:
        """A slider the view follows was moved by the user. Returns whether
        following was turned off (only during a run)."""
        if self.runActive and self.follow.on:
            self.follow.on = False
            return True
        return False

    def userToggledFollow(self, on: bool) -> None:
        self.follow.on = bool(on)
        self.follow.offByUser = not on

    # -- locked images -----------------------------------------------------------

    def lockCandidates(self, selected: Optional[str] = None) -> list:
        """What Lock image locks: the selected live detector, else every
        detector of the current scan that has a layer, else every one with a
        layer that is not stale."""
        if selected is not None and self.hasLayer(selected):
            return [str(selected)]
        if self._participants:
            names = [n for n in sorted(self._participants) if self.hasLayer(n)]
            if names:
                return names
        return [n for n in self.layered() if self.state(n) is not LayerState.STALE]

    def isPartial(self, name) -> bool:
        """Whether ``name``'s image is still being filled by a running scan."""
        record = self.record(name)
        return self.runActive and record.state in (LayerState.ARMED,
                                                   LayerState.PARTICIPATING)

    def addSnapshot(self, name, detector, shape, nbytes, partial) -> Optional[str]:
        """Record a locked image; returns a warning when the locked images
        together pass the memory warning threshold, else None."""
        self.snapshots.append(Snapshot(str(name), str(detector), self._clock(),
                                       tuple(shape), int(nbytes), bool(partial)))
        total = self.snapshotBytes()
        if total > self.snapshotWarnBytes:
            return (f'Locked images now hold {total / 2**20:.0f} MiB '
                    f'(warning above {self.snapshotWarnBytes / 2**20:.0f} MiB): '
                    f'delete the ones you no longer need.')
        return None

    def removeSnapshot(self, name) -> bool:
        before = len(self.snapshots)
        self.snapshots = [s for s in self.snapshots if s.name != str(name)]
        return len(self.snapshots) != before

    def snapshotBytes(self) -> int:
        return sum(s.nbytes for s in self.snapshots)
