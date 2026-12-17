"""MicroManagerStageManager: one Micro-Manager Stage or XYStage as an ImSwitch2 positioner.

Built on the hub :class:`~.core.MicroManagerCoreManager` (``.host`` is the
:class:`~._core.MMCoreHost`); see plan ``micromanager-bridge.md`` sections 3
(Homing), 4.2 to 4.4 and 4.7. The camera manager (``camera.py``) is the model
for hub lookup, inline loading, status and reconnect.

Manager properties (``schemas/micromanager_stage.schema.json``):

- ``rs232device`` -- name of the ``micromanager.core`` hub in ``rs232devices``
- ``label`` -- the Micro-Manager device label
- ``adapter`` + ``device`` (+ ``parent``, ``preInitProperties``) -- *inline
  mode*: the manager loads the device itself and unloads it on finalize;
  without them the label must already be loaded by the hub's ``.cfg``
  (*system-config mode*)
- ``posRangeUm`` (**required**) -- the allowed positions in micrometres: ``[min, max]`` for a one-axis
  stage, ``{"X": [min, max], "Y": [min, max]}`` for an XYStage (the object form also works for one
  axis, keyed by its name). A stage entry without it does not load. Same name and unit as the
  Jena piezo's; every move is checked against it (see "Bounded moves")
- ``waitForDevice`` (default true) -- block until a move completes
- ``homeable`` (default false) -- the setup declares that the adapter supports
  a home command and that the reference action may use it

Bounded moves. Every move, absolute or relative, Z or XY, is refused with its reason, before anything
is sent to the device, when its target is not a finite number or lies outside ``posRangeUm`` of that
axis. A relative move is checked as ``position read from the device + distance``. A refusal raises
``ValueError`` and leaves the stage where it was. Only the axis that is moved is checked: the other
axis of an XYStage is sent its current value (or 0 relative), so a stage that stands outside its range
can still be moved back in. ``home`` (the Reference action, ``homeable`` only) goes to the adapter's
own origin and is not bounded by the range: it is an explicit user action on a setup that declared it.

Axes. A Micro-Manager ``Stage`` has one axis (any name in the setup's
``axes``, for example ``["Z"]``); an ``XYStage`` has exactly ``["X", "Y"]``.
Both systems use micrometres, so nothing is scaled.

Position. The tracked position is what the hardware says: ``initialPosition``
is read from the device, a blocking move reads the position back after the wait
and records that, and ``stagePositionChanged`` / ``XYStagePositionChanged``
events update it from MMCore's callback thread. The handlers only store, under
a lock of this manager's own, and never take the hub lock: they run on a thread
inside MMCore, and a command holds the hub lock around its MMCore call.

Waiting. A blocking move or home polls ``deviceBusy`` through
:meth:`~._bridge.MicroManagerDeviceMixin._wait_until_idle`, outside the hub lock,
so a slow stage does not stall the camera drain thread.

Homing. ``home`` moves hardware and MMCore has no query for whether an adapter
supports it, so it is called from :meth:`MicroManagerStageManager.reference`
and nowhere else. ``requiresReference`` is a class attribute of
``PositionerManager``; this manager sets it per instance from ``homeable``.
"""
from __future__ import annotations

import difflib
import math
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from imswitch.imcommon.model import initLogger
from imswitch.pluginapi import PositionerManager

from ._bridge import MicroManagerDeviceMixin

#: Axis names of a Micro-Manager XYStage, in the order ``getXYPosition`` returns them.
XY_AXES = ['X', 'Y']

#: Position of a stage whose device is not there yet (hub down at startup, transient
#: device not connected). Not a measurement: "unknown", so nothing can mistake it for
#: a position (a zero would be one). Replaced by the device's own position on adoption.
UNKNOWN_POSITION = float('nan')

#: ``model`` text of a stage whose device is not there yet.
ABSENT_MODEL = 'Micro-Manager stage (not connected)'



@dataclass
class _Adopted:
    """Everything read from Micro-Manager when the device is adopted."""

    is_xy: bool
    model: str
    position: Dict[str, float]


class MicroManagerStageManager(MicroManagerDeviceMixin, PositionerManager):
    """A Micro-Manager Stage (one axis) or XYStage (X and Y) as a positioner."""

    BRIDGE_MANAGER_ID = 'micromanager.stage'
    BRIDGE_CATEGORY = 'positioner'
    BRIDGE_DEVICE_NOUN = 'stage'
    BRIDGE_DEVICE_TYPES = ('Stage', 'XYStage')
    BRIDGE_TYPE_NOUN = 'stage'

    def __init__(self, positionerInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        properties = dict(positionerInfo.managerProperties or {})
        self._bridge_identify(properties, name, self.__logger)
        if positionerInfo.forScanning:
            raise ValueError(
                f"positioner {name!r}: forScanning must be false for a Micro-Manager stage; Micro-Manager "
                f"stages have no analog scan line (scanning stays with ImSwitch2's own waveform scanners)")
        self._axes = list(positionerInfo.axes)    # the base class only has them after its __init__
        self._check_axes_shape(self._axes)
        self._pos_range = self._parse_pos_range(properties.get('posRangeUm'))
        self._bridge_attach(properties, lowLevelManagers)
        self._wait_for_device = self._bool_property(properties, 'waitForDevice', True)
        self._homeable = self._bool_property(properties, 'homeable', False)
        #: Per instance, from the setup: the class attribute of PositionerManager stays False.
        #: Must be set before PositionerManager.__init__, which derives the reference state from it.
        self.requiresReference = self._homeable

        # Guards the tracked position against the callback thread of MMCore's events (see module doc).
        self._track_lock = threading.Lock()
        self._ready = False                       # False until the device was adopted
        self._is_xy = self._axes == XY_AXES
        self._model = ABSENT_MODEL
        self._events_core = None                  # the core the event handlers are connected to

        self._bridge_install_backend(positionerInfo)
        adopted: Optional[_Adopted] = None
        try:
            adopted = self._bridge_adopt(self._adopt)
            initial = adopted.position if adopted else {axis: UNKNOWN_POSITION for axis in self._axes}
            super().__init__(positionerInfo, name, initialPosition=initial)
        except BaseException:
            self._unload_inline()            # a setup error must not leave the device loaded in the core
            raise

        if adopted is not None:
            self._is_xy = adopted.is_xy
            self._model = adopted.model
            self._ready = True
            self._connect_events()
            self._setConnected(f'{self._model}: {self._label} connected')

    # ------------------------------------------------------------------ setup
    def _bool_property(self, properties, key, default: bool) -> bool:
        value = properties.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(
                f"positioner {self._setupName!r}: managerProperties.{key} must be true or false, got {value!r}")
        return value

    def _check_axes_shape(self, axes: List[str]) -> None:
        """A Stage has one axis, an XYStage exactly X and Y: nothing else can ever be valid."""
        if len(axes) == 1 or axes == XY_AXES:
            return
        raise ValueError(
            f"positioner {self._setupName!r}: axes {axes} do not fit a Micro-Manager stage; "
            f"a Stage needs exactly one axis (any name, for example ['Z']) and an XYStage exactly {XY_AXES}")

    def _parse_pos_range(self, value) -> Dict[str, Tuple[float, float]]:
        """``{axis: (min, max)}`` in micrometres from the required ``posRangeUm``; anything else is a setup error."""
        where = f"positioner {self._setupName!r}: managerProperties.posRangeUm"
        axes = self._axes
        example = ('[-100, 100]' if len(axes) == 1 else '{"X": [-1000, 1000], "Y": [-1000, 1000]}')
        if value is None:
            raise ValueError(
                f"{where} is required: the range of positions in micrometres every move of this stage is "
                f"checked against (for example {example}). Take it from the stage's travel with a margin "
                f"that keeps the objective clear of the sample; the bridge does not guess one")
        if isinstance(value, (list, tuple)) and len(axes) == 1:
            value = {axes[0]: value}
        if not isinstance(value, dict) or set(value) != set(axes):
            raise ValueError(f"{where} must give a range for each axis {axes}, for example {example}; got {value!r}")
        ranges: Dict[str, Tuple[float, float]] = {}
        for axis in axes:
            pair = value[axis]
            ok = (isinstance(pair, (list, tuple)) and len(pair) == 2
                  and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in pair))
            if not ok or not pair[0] < pair[1]:
                raise ValueError(
                    f"{where}[{axis!r}] must be [min, max] in micrometres, two finite numbers with min < max; "
                    f"got {pair!r}")
            ranges[axis] = (float(pair[0]), float(pair[1]))
        return ranges

    @property
    def posRangeUm(self) -> Dict[str, Tuple[float, float]]:
        """The allowed range of every axis, micrometres."""
        return dict(self._pos_range)

    def _check_target(self, axis: str, target: float, what: str) -> None:
        """Refuse a target that is not finite or outside the axis' range; nothing has been sent yet."""
        lo, hi = self._pos_range[axis]
        if not math.isfinite(target):
            raise ValueError(
                f"{self._setupName}: move refused, axis {axis}: {what} is {target!r}, not a finite number; "
                f"the stage stays where it is")
        if not lo <= target <= hi:
            raise ValueError(
                f"{self._setupName}: move refused, axis {axis}: {what} {target:g} um is outside posRangeUm "
                f"[{lo:g}, {hi:g}] um; the stage stays where it is")

    def _missing_message(self, label: str) -> str:
        """The "did you mean" error for a label the core has no stage under."""
        from pymmcore_plus import DeviceType

        host = self._host
        stages = host.labels_of_type(DeviceType.Stage)
        xy_stages = host.labels_of_type(DeviceType.XYStage)
        near = difflib.get_close_matches(label, stages + xy_stages, n=1)
        hint = f" Did you mean {near[0]!r}?" if near else ''
        return (f"Micro-Manager has no Stage or XYStage device {label!r}.{hint} "
                f"Loaded Stage devices: {stages}; loaded XYStage devices: {xy_stages}")

    def _resolve_label(self):
        """Make sure the label is a loaded Stage or XYStage that fits ``axes`` (inline mode loads it)."""
        from pymmcore_plus import DeviceType

        with self._host.lock:
            self._ensure_loaded()
            device_type = self._expect_device_type()
            label, axes = self._label, self._axes
            if device_type == DeviceType.Stage:
                if len(axes) != 1:
                    raise ValueError(
                        f"positioner {self._setupName!r}: Micro-Manager device {label!r} is a Stage (one axis), "
                        f"but axes is {axes}; give it exactly one axis, for example ['Z']")
                return False
            if axes != XY_AXES:
                raise ValueError(
                    f"positioner {self._setupName!r}: Micro-Manager device {label!r} is an XYStage, which "
                    f"needs axes {XY_AXES}, but axes is {axes}")
            return True

    def _adopt(self) -> _Adopted:
        """Resolve the label and read the device's identity and position; an inline device loaded
        by this call is unloaded again when anything fails."""
        loaded_before = self._inline_loaded
        try:
            with self._host.lock:
                is_xy = self._resolve_label()
                core = self._host.core
                return _Adopted(
                    is_xy=is_xy, model=f'{core.getDeviceLibrary(self._label)}/{core.getDeviceName(self._label)}',
                    position=self._read_position(core, is_xy))
        except BaseException:
            if self._inline_loaded and not loaded_before:
                self._unload_inline()
            raise

    def _read_position(self, core, is_xy: Optional[bool] = None) -> Dict[str, float]:
        """``{axis: position}`` from the device, in micrometres. Hub lock held."""
        is_xy = self._is_xy if is_xy is None else is_xy
        axes = self._axes
        if is_xy:
            x, y = core.getXYPosition(self._label)
            return {axes[0]: float(x), axes[1]: float(y)}
        return {axes[0]: float(core.getPosition(self._label))}

    # ------------------------------------------------------------- properties
    @property
    def homeable(self) -> bool:
        """Whether the setup declares that the adapter can home and the reference action may do so."""
        return self._homeable

    # ----------------------------------------------------------------- events
    def _connect_events(self) -> None:
        """Follow the device's own position notifications (a joystick or a front panel moves it too)."""
        with self._host.lock:
            self._disconnect_events()
            core = self._host.core
            signal = core.events.XYStagePositionChanged if self._is_xy else core.events.stagePositionChanged
            signal.connect(self._on_xy_event if self._is_xy else self._on_stage_event)
            self._events_core = core

    def _disconnect_events(self) -> None:
        core, self._events_core = self._events_core, None
        if core is None:
            return
        for signal_name, handler in (('stagePositionChanged', self._on_stage_event),
                                     ('XYStagePositionChanged', self._on_xy_event)):
            try:
                getattr(core.events, signal_name).disconnect(handler)
            except Exception:                          # noqa: BLE001 - not connected, or the core is already gone
                pass

    def _on_stage_event(self, name, position) -> None:
        """MMCore's callback thread: store only (never the hub lock, never Qt)."""
        if name == self._label:
            self._store_position({self.axes[0]: position})

    def _on_xy_event(self, name, x, y) -> None:
        """MMCore's callback thread: store only (never the hub lock, never Qt)."""
        if name == self._label:
            self._store_position({self.axes[0]: x, self.axes[1]: y})

    def _store_position(self, positions: Dict[str, float]) -> None:
        with self._track_lock:
            self.updateTrackedPosition(positions)

    # ----------------------------------------------------------------- motion
    def _check_axis(self, axis: str) -> None:
        if axis not in self.axes:
            raise ValueError(f'Axis {axis} not available. Available axes: {self.axes}')

    def move(self, dist: float, axis: str):
        """Move ``axis`` by ``dist`` micrometres; returns the position (read back after the wait)."""
        return self._move(float(dist), axis, relative=True)

    def setPosition(self, position: float, axis: str):
        """Move ``axis`` to ``position`` micrometres; returns the position (read back after the wait)."""
        return self._move(float(position), axis, relative=False)

    def _move(self, value: float, axis: str, *, relative: bool) -> Dict[str, float]:
        self._check_axis(axis)
        if not math.isfinite(value):
            self._check_target(axis, value, 'the requested distance' if relative else 'the target')
        host, label = self._use('move')
        with host.lock:
            core = host.core
            # The bound is checked under the hub lock, against the device's own position, before any command,
            # and the value that was checked is the value that is sent: a relative move becomes the absolute
            # target (position read + distance) and goes out as an absolute move, so the stage cannot end
            # up anywhere else than the target that was bounded.
            here = self._read_position(core)
            if relative:
                target = here[axis] + value
                self._check_target(axis, target, f'target (position {here[axis]:g} um + {value:g} um)')
            else:
                target = value
                self._check_target(axis, target, 'target')
            if not self._is_xy:
                core.setPosition(label, target)
            else:
                other = self.axes[1] if axis == self.axes[0] else self.axes[0]
                x, y = (target, here[other]) if axis == self.axes[0] else (here[other], target)
                core.setXYPosition(label, x, y)           # the other axis stays where the device has it
        if self._wait_for_device:
            self._wait_until_idle(host, label)
            with host.lock:
                self._store_position(self._read_position(host.core))
        with self._track_lock:
            return dict(self._position)

    def updatePosition(self) -> None:
        """Re-read the position from the device (the positioner controller calls this hook before it
        displays a position). The authoritative read for ``waitForDevice: false``, and the only one
        for adapters that send no position events."""
        host, label = self._use('updatePosition')
        with host.lock:
            self._store_position(self._read_position(host.core))

    # -------------------------------------------------------------- reference
    def reference(self, axis: str = None, position=None) -> None:
        """Home the device (``homeable`` only), wait for it and mark it referenced.

        Micro-Manager homes the whole device, so ``axis`` only selects what is reported; the
        stage's own origin is what the home command defines, so ``position`` is refused. An
        adapter without a home command raises Micro-Manager's own error here (and the device
        stays unreferenced).
        """
        if not self.requiresReference:
            return super().reference(axis, position)
        if axis is not None:
            self._check_axis(axis)
        if position is not None:
            raise ValueError(
                f"positioner {self._setupName!r}: referencing a Micro-Manager stage homes it to the "
                f"adapter's own origin; a reference position ({position!r}) cannot be set")
        host, label = self._use('reference')
        with host.lock:
            host.core.home(label)
        self._wait_until_idle(host, label)
        with host.lock:
            self._store_position(self._read_position(host.core))
        self.markReferenced()

    # --------------------------------------------------------------- lifecycle
    def _lifecycleSafeState(self, *, verified: bool):
        return []                       # a stage does not move by itself

    def _reconnected_summary(self) -> str:
        return f'{self._model}: {self._label} reconnected'

    def _reinitialise(self) -> List[str]:
        """Adopt the (re)loaded device: re-load an inline one, verify type and axes, re-read the
        position (the MHXY ``syncPositionFromHardware`` pattern) and follow its events again."""
        try:
            adopted = self._adopt()
            self._is_xy = adopted.is_xy
            self._model = adopted.model
            self._store_position(adopted.position)
            self._connect_events()
            if self.requiresReference:
                # A (re)loaded device: whatever `home` established is not known to
                # survive, so the stage must be referenced again before it counts as such.
                self.markUnreferenced()
            self._ready = True
        except Exception as exc:                          # noqa: BLE001 - reported to the lifecycle
            return [f'{type(exc).__name__}: {exc}']
        return []

    def finalize(self):
        """Stop following events, unload an inline device, then the base class."""
        self._disconnect_events()
        self._unload_inline()
        super().finalize()
        self._setFinalizedStatus()
