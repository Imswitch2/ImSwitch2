"""The live action backend: hand-written, owner-aware adapters.

Each adapter is one catalogue action done for real: it says which
resources it needs reserved (:meth:`ActionAdapter.resources`, resource
keys of :mod:`imswitch.imcontrol.model.resources`) and performs the action
with the pipeline's reservation token on the manager-level call
(``setPosition(..., owner=token)``), so a device the pipeline holds refuses
the GUI and scripts while the pipeline's own moves go through. A move runs
through the process-wide control executor with a deadline: a stage that
does not return is *quarantined* -- its completion is done (failed) but not
ended, the engine reports the action as unfinished, and the run keeps that
resource reserved until the executor says it returned.

Nothing here is generated from the scripting API: the forms come from the
specs in :mod:`.catalog`, the execution is curated (plan §9, decision 6).
The backend is Qt-free; what must happen on the GUI thread (a snap through
the recording controller) is handed in as a ``marshal`` callable that runs
a function there and returns its result.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Protocol

import numpy as np

from imswitch.imcommon.model.smartpipeline import ActionCatalog, ActionSpec, Event, points_of
from imswitch.imcontrol.model.smartpipeline.boxes import BOX_COLUMNS, SOURCE_BOX_COLUMNS, box_of_row, plan_box_scan
from imswitch.imcontrol.model.smartpipeline.catalog import (
    FLIP_MIRROR,
    LASER,
    LOG,
    MOVE_TO,
    ROTATE,
    RUN_SCAN,
    SCAN_REGIONS,
    SETUP_MODE,
    SNAP,
    WAIT,
    SetupDevices,
    axis_targets,
    catalog,
)
from imswitch.imcontrol.model.smartpipeline.ports import ActionRequest, SimpleCompletion


class ActionAdapter(Protocol):
    spec: ActionSpec

    def resources(self, params: dict) -> set[str]:
        """The resource keys the action needs reserved for these params."""

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion: ...


def _result_for_log(request: ActionRequest) -> dict:
    return {"action": request.action, "tick": request.tick}


class LogAdapter:
    spec = LOG

    def resources(self, params: dict) -> set[str]:
        return set()

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        message = str(request.params.get("message") or "")
        return SimpleCompletion(request.epoch, result={"logged": True, "message": message}, done=True)


class WaitAdapter:
    """``wait``: a completion that settles after ``seconds``; abort ends it early."""

    spec = WAIT

    def resources(self, params: dict) -> set[str]:
        return set()

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        seconds = max(0.0, float(request.params.get("seconds") or 0.0))
        timer = threading.Timer(seconds, lambda: completion.complete({"waited": seconds}))
        timer.daemon = True
        completion.abort_hook = lambda: (timer.cancel(), True)[1]
        timer.start()
        return completion


class SnapAdapter:
    """One image through whatever ``snap(detector)`` does on the GUI thread
    (the recording controller's snap of exactly that detector), marshalled.
    ``snap`` returns the detectors it recorded; the action fails unless the
    named one is among them, and its result names what was recorded."""

    spec = SNAP

    def __init__(self, snap: Callable[[str], Any] | None, marshal: Callable[[Callable[[], Any]], Any] | None = None,
                 detectors: Callable[[], Any] | None = None):
        self._snap = snap
        self._marshal = marshal if marshal is not None else (lambda fn: fn())
        self._detectors = detectors

    def resources(self, params: dict) -> set[str]:
        return set()

    def problems(self, params: dict) -> list[str]:
        """Checked at arm: the step names a detector of this setup."""
        detector = str(params.get("detector") or "")
        if not detector:
            return ["snap: the step names no detector"]
        if self._detectors is not None:
            known = [str(d) for d in (self._detectors() or ())]
            if detector not in known:
                return [f"snap: no detector {detector!r} in this setup (have: {', '.join(known) or 'none'})"]
        return []

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        if self._snap is None:
            completion.fail("snap: no recording controller is available")
            return completion
        detector = str(request.params.get("detector") or "")
        if not detector:
            completion.fail("snap: the step names no detector")
            return completion
        try:
            result = self._marshal(lambda: self._snap(detector))
        except Exception as exc:
            completion.fail(f"snap: {type(exc).__name__}: {exc}")
            return completion
        recorded = [str(name) for name in result] if isinstance(result, (list, tuple)) else None
        if recorded is not None and detector not in recorded:
            completion.fail(f"snap: {detector!r} gave no frame; nothing was recorded"
                            + (f" (recorded: {', '.join(recorded)})" if recorded else ""))
            return completion
        completion.complete({"snapped": True, "detector": detector, "recorded": recorded})
        return completion


class MoveToAdapter:
    """``move-to`` on the positioners manager, one axis per coordinate column."""

    spec = MOVE_TO

    def __init__(self, positionersManager, *, executor=None, logger=None):
        self._positioners = positionersManager
        self._executor = executor
        self._logger = logger
        self.quarantined: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _key(positioner: str) -> str:
        from imswitch.imcontrol.model.resources import positioner_key

        return positioner_key(positioner)

    def resources(self, params: dict) -> set[str]:
        return {self._key(positioner) for positioner, _axis in axis_targets(params)}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        params = request.params
        try:
            targets = axis_targets(params)
        except ValueError as exc:
            completion.fail(str(exc))
            return completion
        coordinates = points_of(request.inputs[0]) if request.inputs else None
        if coordinates is None or coordinates.shape[0] == 0:
            completion.complete({"moved": False, "reason": "no points"})
            return completion
        point = [float(v) for v in coordinates[0]]
        if len(point) < len(targets):
            completion.fail(f"move-to: {len(targets)} axes for a {len(point)}-column point")
            return completion
        relative = bool(params.get("relative", False))
        deadline = float(params.get("deadline_s") or MOVE_TO.params["deadline_s"])
        # one bounded step per positioner, in column order
        by_positioner: dict[str, list[tuple[str, float]]] = {}
        for (positioner, axis), value in zip(targets, point):
            by_positioner.setdefault(positioner, []).append((axis, value))
        moved: dict[str, dict[str, float]] = {}
        for positioner, moves in by_positioner.items():
            resource = self._key(positioner)

            def step(positioner=positioner, moves=moves):
                manager = self._positioners[positioner]
                for axis, value in moves:
                    if relative:
                        manager.move(value, axis, owner=token)
                    else:
                        manager.setPosition(value, axis, owner=token)

            ok, cause = self._run(resource, f"move-to {positioner}", step, deadline)
            if not ok:
                unfinished = "did not finish" in cause
                if unfinished:
                    with self._lock:
                        self.quarantined.add(resource)
                completion.fail(f"move-to {positioner}: {cause}", ended=not unfinished)
                return completion
            moved[positioner] = {axis: value for axis, value in moves}
        completion.complete({"moved": True, "relative": relative, "position": moved})
        return completion

    def _run(self, resource: str, label: str, fn, deadline_s: float) -> tuple[bool, str]:
        executor = self._executor
        if executor is None:
            from imswitch.imcontrol.model.measurement.controls import get_control_executor

            executor = get_control_executor()
        return executor.run_step(resource, label, fn, deadline_s)

    def released(self, resource: str) -> None:
        with self._lock:
            self.quarantined.discard(resource)


class RunScanAdapter:
    """``run-scan`` through the Scan panel's controller (the SimplePointScan
    plan) and the scan workflow service's exact completion.

    ``controllers()`` is the comm channel's controller registry (the scan
    controller is found under the ``source`` parameter, ``Scan`` by
    default); ``scan_workflow`` the service whose ``run_scan_prepared``
    dispatches to the UI thread itself; ``marshal`` runs a function on the
    GUI thread (the plan setters are widget code); ``capture()`` is the
    live source's :meth:`~.live_source.LiveFrameSource.capture_latest`,
    called when a scan completed so its frame becomes the next tick.
    ``capture_required`` (a bool, or a callable read at each scan) says the
    pipeline's next tick needs that frame -- a scan-driven source has no
    other frames: a frame not captured is then retried briefly
    (:data:`CAPTURE_ATTEMPTS`) and else fails the action, instead of a scan
    that succeeds while the run waits for a frame that never comes. When it
    is not required (a camera source delivers frames of its own), a missed
    capture is reported in the result (``frame``) only.
    """

    spec = RUN_SCAN

    def __init__(self, controllers, scan_workflow, *, marshal=None, capture=None, logger=None, recorder=None,
                 capture_required=False):
        self._controllers = controllers
        self._workflow = scan_workflow
        self._marshal = marshal if marshal is not None else (lambda fn: fn())
        self._capture = capture
        self._capture_required = capture_required
        self._logger = logger
        #: A :class:`~.event_recording.TriggeredScanRecorder`: in Experiment,
        #: with ``save`` on, each scan is started as a scan-once recording of
        #: it (the scan is saved), not as a bare scan.
        self.recorder = recorder

    def _records(self, request: ActionRequest) -> bool:
        return (self.recorder is not None and request.mode == "experiment"
                and bool(request.params.get("save", True)))

    def resources(self, params: dict) -> set[str]:
        return set()   # scans admit the waveform output themselves (finding 1)

    def _controller(self, source: str):
        registry = self._controllers() if callable(self._controllers) else self._controllers
        controller = (registry or {}).get(source)
        if controller is None:
            raise RuntimeError(f"run-scan: no scan panel {source!r} in this setup")
        return controller

    def _centres(self, request: ActionRequest) -> list[dict]:
        """One scan centre (axis -> µm) per input point: all of them, or the
        first, as ``points`` says; at most ``max_points`` when above 0."""
        params = request.params
        coordinates = points_of(request.inputs[0]) if request.inputs else None
        if coordinates is None or coordinates.shape[0] == 0:
            return [{}]
        axes = [str(a) for a in (params.get("axes") or RUN_SCAN.params["axes"])]
        rows = coordinates if str(params.get("points", "all")).lower() == "all" else coordinates[:1]
        limit = int(params.get("max_points") or 0)
        if limit > 0:
            rows = rows[:limit]
        return [{axis: float(value) for axis, value in zip(axes, row)} for row in rows]

    def _prepare_advanced(self, controller, request: ActionRequest, centre: dict | None, mode: str,
                          lasers: list, dwell, plan: dict | None = None) -> dict:
        """The Advanced scan panel: its fields, through the controller's
        setters and its widget's. The scanned axes are the step's ``axes``
        (the positioners' names); an overview is ``field_um`` around 0, an
        acquisition ``length_um`` at ``pixel_um`` around the centre given. With
        a box ``plan`` (:func:`~.boxes.plan_box_scan`) the centre and the size
        are per axis, and only those are set (the panel keeps its step unless
        ``pixel_um`` is given)."""
        params = request.params
        axes = [str(a) for a in (params.get("axes") or RUN_SCAN.params["axes"])]
        widget = getattr(controller, "_widget", None)
        sizes: dict = {}
        steps: dict = {}
        if plan is not None:
            centre = dict(plan["centre"])
            sizes = dict(plan["size"])
            steps = dict(plan.get("steps") or {})
            size = None
            step = None
        elif mode == "overview":
            size = float(params.get("field_um") or 0.0) or None
            step = float(params.get("overview_pixel_um") or 0.0) or None
            centre = {axis: 0.0 for axis in axes}
        else:
            size = float(params.get("length_um") or 0.0) or None
            step = float(params.get("pixel_um") or 0.0) or None
        for axis in axes:
            if centre and axis in centre:
                controller.changeScanCenterPos(axis, float(centre[axis]))
            if plan is not None:
                if axis in sizes:
                    controller.changeScanSize(axis, float(sizes[axis]))
                if axis in steps and params.get("pixel_um") and widget is not None and hasattr(widget, "setScanStepSize"):
                    widget.setScanStepSize(axis, float(steps[axis]))
                continue
            if size:
                controller.changeScanSize(axis, size)
            if step and widget is not None and hasattr(widget, "setScanStepSize"):
                widget.setScanStepSize(axis, step)
        if dwell and widget is not None and hasattr(widget, "setSeqTimePar"):
            widget.setSeqTimePar(dwell)
        applied_lasers = []
        if lasers and widget is not None and hasattr(widget, "setLineStepEnabled"):
            known = list(getattr(getattr(controller, "_setupInfo", None), "lasers", {}) or {})
            for name in known:
                try:
                    widget.setLineStepEnabled(name, 0, name in lasers)
                    if name in lasers:
                        applied_lasers.append(name)
                except Exception:  # noqa: BLE001 - a laser the panel does not list
                    pass
        return {"mode": mode, "centre_um": dict(centre or {}), "size_um": (sizes or size), "pixel_um": (steps or step),
                "lasers": applied_lasers or lasers, "panel": "advanced"}

    # -- boxes (the Advanced panel) -----------------------------------------------

    @staticmethod
    def _is_advanced(controller) -> bool:
        return not hasattr(controller, "applyAcquisitionPlan")

    def _scanner_ranges(self, controller, axes: list, params: dict) -> dict:
        """``{axis: (low, high)}`` in micrometres the scanner of each axis can reach: the step's own
        ``range_um`` where given, else the positioner's ``minVolt``/``maxVolt`` times its
        ``conversionFactor`` (what the scan designer's voltage check compares against), narrowed
        by ``range_inset_um`` on both ends. An axis with no limit known is absent."""
        given = params.get("range_um") or {}
        inset = float(params.get("range_inset_um") or 0.0)
        positioners = getattr(getattr(controller, "_setupInfo", None), "positioners", None) or {}
        ranges: dict = {}
        for axis in axes:
            if axis in given and given[axis] is not None:
                low, high = (float(v) for v in given[axis])
            else:
                props = getattr(positioners.get(axis), "managerProperties", None) or {}
                lo_v, hi_v = props.get("minVolt"), props.get("maxVolt")
                if lo_v is None or hi_v is None:
                    continue
                conversion = float(props.get("conversionFactor", 1) or 1)
                low, high = sorted((float(lo_v) * conversion, float(hi_v) * conversion))
            ranges[axis] = (low + inset, high - inset)
        return ranges

    def _row_info(self, request: ActionRequest, row: int) -> dict:
        """What the trigger's row says, for the log: its label, dff, F, F0, the box in the camera's and
        the scan's coordinates, and the transform the points went through."""
        points = request.inputs[0]
        properties = getattr(points, "properties", None) or {}
        info: dict = {}
        for key in ("label", "dff", "F", "F0", "area", *SOURCE_BOX_COLUMNS, *BOX_COLUMNS):
            if key in properties:
                value = properties[key][row]
                info[key] = value.item() if hasattr(value, "item") else value
        coordinates = points_of(points)
        info["point"] = [float(v) for v in coordinates[row]]
        meta = getattr(points, "metadata", None) or {}
        if isinstance(meta, dict) and meta.get("transform"):
            info["transform"] = meta["transform"]
        return info

    def _box_targets(self, request: ActionRequest) -> list | None:
        """Per input point (as ``points``/``max_points`` select them) the scan the box asks for:
        ``{"row", "info", "plan"}``; None when the action is not box-driven (no box columns, the Advanced
        panel absent, ``box: off``)."""
        params = request.params
        if str(params.get("box") or "auto").lower() == "off" or not request.inputs:
            return None
        points = request.inputs[0]
        properties = getattr(points, "properties", None) or {}
        coordinates = points_of(points)
        if coordinates is None or not all(name in properties for name in BOX_COLUMNS):
            return None
        source = str(params.get("source") or "Scan")
        controller = self._controller(source)
        if not self._is_advanced(controller):
            return None
        axes = [str(a) for a in (params.get("axes") or RUN_SCAN.params["axes"])]
        rows = list(range(coordinates.shape[0]))
        if str(params.get("points", "all")).lower() != "all":
            rows = rows[:1]
        limit = int(params.get("max_points") or 0)
        if limit > 0:
            rows = rows[:limit]
        widget = getattr(controller, "_widget", None)

        def read():
            return {axis: (float(params.get("pixel_um") or 0.0) or float(widget.getScanStepSize(axis)))
                    for axis in axes[:2]}

        steps = self._marshal(read)
        ranges = self._scanner_ranges(controller, axes[:2], params)
        targets = []
        for row in rows:
            box = box_of_row(properties, row, axes)
            plan = plan_box_scan(
                box, steps=steps, margin_um=float(params.get("margin_um") or 0.0),
                margin_frac=float(params.get("margin_frac") or 0.0), min_size_um=float(params.get("min_size_um") or 0.0),
                max_size_um=float(params.get("max_size_um") or 0.0), ranges=ranges,
                min_overlap=float(params.get("min_overlap", 0.5)))
            plan["steps"] = steps
            plan["ranges"] = ranges
            targets.append({"row": row, "info": self._row_info(request, row), "plan": plan})
        return targets

    def plan(self, request: ActionRequest) -> dict:
        """What this request would scan, without touching the panel's fields or starting anything: the
        dry run's report (the box in scan micrometres, the padded and clamped rectangle, or why the trigger
        is skipped), and where an Experiment run would save it."""
        targets = self._box_targets(request)
        saving = {}
        if self.recorder is not None and bool(request.params.get("save", True)):
            saving = {"would_save_to": self.recorder.folder, "would_save_detectors": list(self.recorder.detectors)}
        if targets is None:
            return saving
        return {"scan_plan": [_plan_report(t) for t in targets],
                "message": "; ".join(_plan_sentence(t) for t in targets), **saving}

    def _snapshot_advanced(self, controller, axes: list) -> dict | None:
        """The panel's scan fields now (None when its widget has no getters: nothing to put back)."""
        widget = getattr(controller, "_widget", None)
        snap: dict = {"centre": {}, "size": {}, "step": {}, "dwell": None, "lines": {}}
        if widget is None or not hasattr(widget, "getScanCenterPos"):
            return None
        for axis in axes:
            snap["centre"][axis] = float(widget.getScanCenterPos(axis))
            snap["size"][axis] = float(widget.getScanSize(axis))
            snap["step"][axis] = float(widget.getScanStepSize(axis))
        if hasattr(widget, "getSeqTimePar"):
            snap["dwell"] = float(widget.getSeqTimePar())
        if hasattr(widget, "getLineStepEnabled"):
            for name in list(getattr(getattr(controller, "_setupInfo", None), "lasers", {}) or {}):
                snap["lines"][name] = bool(widget.getLineStepEnabled(name, 0))
        return snap

    def _restore_advanced(self, controller, snap: dict) -> None:
        widget = getattr(controller, "_widget", None)
        for axis, value in snap.get("centre", {}).items():
            controller.changeScanCenterPos(axis, value)
        for axis, value in snap.get("size", {}).items():
            controller.changeScanSize(axis, value)
        if widget is not None:
            for axis, value in snap.get("step", {}).items():
                widget.setScanStepSize(axis, value)
            if snap.get("dwell") is not None and hasattr(widget, "setSeqTimePar"):
                widget.setSeqTimePar(snap["dwell"])
            if hasattr(widget, "setLineStepEnabled"):
                for name, enabled in snap.get("lines", {}).items():
                    widget.setLineStepEnabled(name, 0, enabled)

    def _prepare(self, request: ActionRequest, centre: dict | None = None, plan: dict | None = None) -> dict:
        """On the GUI thread: put the Scan panel's plan as the step says."""
        params = request.params
        source = str(params.get("source") or "Scan")
        controller = self._controller(source)
        mode = str(params.get("mode") or "acquisition").lower()
        lasers = [str(name) for name in (params.get("lasers") or [])]
        dwell = float(params.get("dwell_s") or 0.0) or None
        if not hasattr(controller, "applyAcquisitionPlan"):
            return self._prepare_advanced(controller, request, centre, mode, lasers, dwell, plan)
        if mode == "overview":
            field = float(params.get("field_um") or 0.0)
            controller.applyOverviewPlan(field_um=field or None, lasers=lasers or None)
            return {"mode": mode, "field_um": field}
        centre = dict(centre or {})
        controller.applyAcquisitionPlan(
            centres_um=centre, length_um=float(params.get("length_um") or 0.0) or None,
            step_um=float(params.get("pixel_um") or 0.0) or None, dwell_s=dwell, lasers=lasers or None,
        )
        return {"mode": mode, "centre_um": centre, "length_um": params.get("length_um"),
                "pixel_um": params.get("pixel_um"), "lasers": lasers}

    def _busy_reason(self, source: str, timeout_s: float = 0.0) -> str:
        """Why the scan panel ``source`` cannot take a scan now ('' when it
        can), after waiting up to ``timeout_s`` for it to become free."""
        deadline = time.monotonic() + timeout_s
        while True:
            reason = self._marshal(lambda: scan_panel_busy(self._controller(source)))
            if not reason or time.monotonic() > deadline:
                return reason
            time.sleep(0.05)

    def _wait_idle(self, source: str, timeout_s: float = 5.0) -> None:
        """The panel releases its run a moment after the completion resolves;
        a plan set in that moment would be refused, so wait for it."""
        reason = self._busy_reason(source, timeout_s)
        if reason:
            raise RuntimeError(f"the Scan panel {source!r} stayed busy for {timeout_s:g} s ({reason})")

    def _one_scan(self, request: ActionRequest, centre: dict | None, state: dict, plan: dict | None = None,
                  info: dict | None = None):
        """Prepare and run one scan; returns its request completion (the
        scan runs while the caller waits on it). When the scan is saved
        (:meth:`_records`) it is started by its recording instead, and the
        completion is that recording's; ``None`` when a stop came before the
        submission (nothing was submitted)."""
        t0 = time.perf_counter()
        self._wait_idle(str(request.params.get("source") or "Scan"))
        t1 = time.perf_counter()
        summary = self._marshal(lambda: self._prepare(request, centre, plan))
        t2 = time.perf_counter()
        source = str(request.params.get("source") or "Scan")
        if not self._admit(state):
            return summary, None    # stopped before the submission: nothing is submitted
        current = None
        try:
            if self._records(request):
                request_completion = self._start_recording(request, source, summary, info, state)
                current = ("recording", request_completion)
            else:
                result = self._workflow.run_scan_prepared(True, False, notify_starting=True,
                                                          preferred_source=source, exact_completion=True)
                if not getattr(result, "accepted", False) or not result.acceptedCompletions:
                    raise RuntimeError(f"refused: {getattr(result, 'rejectionMessage', '') or 'not accepted'}")
                owner, run_token, request_completion = result.acceptedCompletions[0]
                current = (owner, run_token)
        finally:
            self._admitted(state, current)
        t3 = time.perf_counter()
        state["latency"] = {"wait_idle": round(t1 - t0, 4), "set_parameters": round(t2 - t1, 4),
                            "start_request": round(t3 - t2, 4)}
        return summary, request_completion

    # -- admission: a stop and a submission decided under one lock ----------------------

    @staticmethod
    def _admit(state: dict) -> bool:
        """Whether the scan may be submitted now (no stop yet); from here until :meth:`_admitted` a stop
        cannot claim the hardware is stopped, since the submission may already be on its way."""
        with state["lock"]:
            if state["abort"].is_set():
                return False
            state["admitting"] = True
            return True

    def _admitted(self, state: dict, current) -> None:
        """The submission returned (``current`` is what it started, None when refused). A stop that came
        while it was in flight aborts it now, and only then is the action ended."""
        with state["lock"]:
            state["admitting"] = False
            state["current"] = current
            late = state["abort"].is_set()
        if not late:
            return
        stopped = self._abort_current(current) if current else True
        if stopped:
            state["completion"].end()
        elif self._logger is not None:
            self._logger.warning("run-scan: a scan admitted while stopping could not be aborted")

    def _abort_current(self, current) -> bool:
        if current[0] == "recording":
            return bool(current[1].abort())
        return self._abort(*current)

    # -- saving the triggered scan ----------------------------------------------------

    def _event_fields(self, request: ActionRequest, summary: dict, info: dict | None, event: int) -> dict:
        """What the event's file records about it, before the scan."""
        info = dict(info or {})
        recorder = self.recorder
        context = dict(getattr(request, "context", {}) or {})
        label = info.get("label")
        fields = {
            "event": event, "region": recorder.region,
            "roi_label": label, "roi_id": None if label is None else f"R{recorder.region}-{int(float(label))}",
            "dff": info.get("dff"), "F": info.get("F"), "F0": info.get("F0"), "area_px": info.get("area"),
            "point": info.get("point"),
            "bbox_camera_px": ([info.get(k) for k in SOURCE_BOX_COLUMNS]
                               if all(k in info for k in SOURCE_BOX_COLUMNS) else None),
            "bbox_scan_um": [info.get(k) for k in BOX_COLUMNS] if all(k in info for k in BOX_COLUMNS) else None,
            "scan_centre_um": summary.get("centre_um"), "scan_size_um": summary.get("size_um"),
            "scan_pixel_um": summary.get("pixel_um"), "lasers": summary.get("lasers"),
            "frame_sequence": context.get("frame_sequence"), "frame_wall": context.get("frame_wall"),
            "decision_wall": context.get("decision_wall"), "tick": request.tick, "step": request.step_id,
            "stage_position_um": recorder.stage_position(),
        }
        # The leaves the etSTED route writes too (``EtSTED:<leaf>``), same names
        # and formats, so one reader handles the files of both routes.
        from imswitch.imcontrol.model.smartpipeline.event_recording import utc_iso

        axes = [str(a) for a in (request.params.get("axes") or RUN_SCAN.params["axes"])][:2]
        centre = summary.get("centre_um") or {}
        fields.update(route="smart-pipeline", event_index=event,
                      session_id=os.path.basename(os.path.normpath(recorder.folder)),
                      pipeline_name=str(recorder.base_attrs.get("SmartPipeline:pipeline", "")),
                      scan_axes=",".join(axes),
                      scan_center_um=(np.asarray([float(centre[a]) for a in axes], dtype=float)
                                      if all(a in centre for a in axes) else None),
                      trigger_frame_time_utc=(utc_iso(context["frame_wall"])
                                              if context.get("frame_wall") else None))
        if fields.get("bbox_camera_px"):
            y0, x0, y1, x1 = (float(v) for v in fields["bbox_camera_px"])
            fields.update(event_coords_px=np.asarray([(x0 + x1) / 2, (y0 + y1) / 2], dtype=float),
                          event_coords_order="column,row")
        transform = info.get("transform")
        if isinstance(transform, dict):
            fields["transform_id"] = transform.get("id")
            fields["transform_name"] = transform.get("id")
            fields["transform"] = transform
            for key in ("residual_rms_um", "residual_um", "residual"):
                if transform.get(key) is not None:
                    fields["transform_residual"] = transform.get(key)
                    break
        return fields

    def _start_recording(self, request: ActionRequest, source: str, summary: dict, info: dict | None,
                         state: dict | None = None):
        from imswitch.imcontrol.model.smartpipeline.event_recording import event_attrs, event_file_name, utc_iso

        recorder = self.recorder
        event = recorder.next_event()
        fields = self._event_fields(request, summary, info, event)
        fields["scan_start_wall"] = time.time()
        fields["scan_start_time_utc"] = utc_iso(fields["scan_start_wall"])
        name = event_file_name(event, fields.get("roi_label"), recorder.region)
        summary["event"] = event
        summary["file_base"] = name
        try:
            return recorder.start(source, file_name=name, attrs=event_attrs(fields), event=event, fields=fields,
                                  pre=state.get("pre") if state is not None else None)
        except Exception as exc:
            raise RuntimeError(f"the triggered scan was not started because it could not be saved: {exc}") from exc

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        mode = str(request.params.get("mode") or "acquisition").lower()
        state: dict = {"current": None, "abort": threading.Event(), "lock": threading.Lock(), "admitting": False,
                       "completion": completion}
        capture = self._capture
        t_request = time.perf_counter()
        try:
            targets = None if mode == "overview" else self._box_targets(request)
        except Exception as exc:  # noqa: BLE001 - reported as the action's failure
            completion.fail(f"run-scan: {type(exc).__name__}: {exc}")
            return completion
        if targets is not None:
            jobs = [{"centre": None, "plan": t["plan"], "info": t["info"], "row": t["row"]} for t in targets]
        else:
            jobs = [{"centre": c, "plan": None, "info": None, "row": None}
                    for c in ([None] if mode == "overview" else self._centres(request))]
        restore = bool(request.params.get("restore", True))
        source = str(request.params.get("source") or "Scan")
        # The camera frames before the trigger, taken now, on the engine's
        # thread at the decision (references): later they would be gone.
        archive = getattr(self.recorder, "archive", None) if self._records(request) else None
        state["pre"] = (archive.frames_before((request.context or {}).get("frame_sequence"))
                        if archive is not None else None)
        axes = [str(a) for a in (request.params.get("axes") or RUN_SCAN.params["axes"])]

        required = self._requires_capture()
        if required and capture is None:
            completion.fail("run-scan: the pipeline needs the scan's frame, but there is no way to capture it")
            return completion

        def run_all():
            scans, skipped = [], []
            snapshot = None
            controller = None
            try:
                runnable = [j for j in jobs if j["plan"] is None or not j["plan"]["skip"]]
                skipped = [{"row": j["row"], "reason": j["plan"]["skip"], "trigger": j["info"]}
                           for j in jobs if j["plan"] is not None and j["plan"]["skip"]]
                # A panel that is scanning or stopping (the user's scan, or the
                # end of the previous one that has not let go yet) is not
                # started into: the trigger is skipped, with the reason.
                busy = self._busy_reason(source, BUSY_WAIT_S) if runnable else ""
                if busy:
                    skipped += [{"row": j["row"], "reason": f"the scan panel {source!r} is busy: {busy}",
                                 "trigger": j["info"]} for j in runnable]
                    runnable = []
                if restore and runnable and self._is_advanced(self._controller(source)):
                    controller = self._controller(source)
                    self._wait_idle(source)
                    snapshot = self._marshal(lambda: self._snapshot_advanced(controller, axes))
                for index, job in enumerate(runnable):
                    if state["abort"].is_set():
                        completion.cancel()
                        return
                    summary, request_completion = self._one_scan(request, job["centre"], state, job["plan"],
                                                                 job["info"])
                    if request_completion is None:
                        completion.cancel()
                        return
                    if job["plan"] is not None:
                        summary["trigger"] = job["info"]
                        summary["notes"] = job["plan"]["notes"]
                        summary["pixels"] = job["plan"]["pixels"]
                        state["latency"]["request_to_start"] = round(time.perf_counter() - t_request, 4)
                    request_completion.wait()
                    state["current"] = None
                    recording = request_completion if summary.get("file_base") is not None else None
                    if not request_completion.successful:
                        what = "the triggered scan was not saved" if recording is not None else "the scan failed"
                        if recording is not None:
                            self.recorder.failed(recording, request_completion.message or "the recording failed")
                        completion.fail(f"run-scan: {what}: {request_completion.message or 'no reason given'}"
                                        + (f" (scan {index + 1} of {len(runnable)})" if len(runnable) > 1 else ""))
                        return
                    if recording is not None:
                        from imswitch.imcontrol.model.smartpipeline.event_recording import utc_iso

                        end = {"scan_end_wall": recording.ended_wall, "latency_s": dict(state.get("latency") or {}),
                               "scan_end_time_utc": utc_iso(recording.ended_wall) if recording.ended_wall else None}
                        warnings = self.recorder.finish(recording, end)
                        summary["saved"] = list(recording.paths)
                        if warnings:
                            summary["save_warnings"] = warnings
                    captured = self._capture_frame(capture, summary, required)
                    if required and captured is not True:
                        why = captured if isinstance(captured, str) else "no frame"
                        completion.fail(f"run-scan: the scan's frame was not captured after {CAPTURE_ATTEMPTS} "
                                        f"attempts ({why}); the pipeline's next decision needs it")
                        return
                    scans.append({**summary, "frame": captured, **({"latency_s": state["latency"]} if job["plan"] else {})})
                if archive is not None:
                    for skip in skipped:
                        info = dict(skip.get("trigger") or {})
                        archive.add_row({**{k: info.get(k) for k in ("dff", "F", "F0", "point")},
                                         "roi_label": info.get("label"), "status": "skipped",
                                         "reason": skip.get("reason"), "tick": request.tick,
                                         "stage_position_um": self.recorder.stage_position()})
                completion.complete({"scanned": bool(scans), "scans": len(scans), "mode": mode, "skipped": skipped,
                                     "nothing_done": not scans and bool(skipped),
                                     **(scans[-1] if scans else {}), "all": scans})
            except Exception as exc:  # noqa: BLE001 - the action failed
                completion.fail(f"run-scan: {type(exc).__name__}: {exc}")
            finally:
                if snapshot is not None:
                    try:
                        self._wait_idle(source)
                        self._marshal(lambda: self._restore_advanced(controller, snapshot))
                    except Exception as exc:  # noqa: BLE001 - say that the panel was not put back
                        if self._logger is not None:
                            self._logger.warning("run-scan: the panel's scan parameters were not restored: %s", exc)

        def abort():
            with state["lock"]:
                state["abort"].set()
                if state["admitting"]:
                    # The submission is in flight: it is aborted, and the action ended, when it returns.
                    return False
                current = state.get("current")
            return self._abort_current(current) if current else True

        completion.abort_hook = abort
        threading.Thread(target=run_all, name="run-scan", daemon=True).start()
        return completion

    def _requires_capture(self) -> bool:
        required = self._capture_required
        try:
            return bool(required() if callable(required) else required)
        except Exception:  # noqa: BLE001 - unknown: the safe side is to need the frame
            return True

    @staticmethod
    def _capture_frame(capture, summary: dict, required: bool):
        """True when the scan's frame became a tick; else False or why not. A required frame is tried
        :data:`CAPTURE_ATTEMPTS` times (the detector may publish it a moment after the completion)."""
        if capture is None:
            return False
        captured = False
        for attempt in range(CAPTURE_ATTEMPTS if required else 1):
            if attempt:
                time.sleep(CAPTURE_RETRY_S)
            try:
                captured = bool(capture(metadata={"scan": summary}))
            except Exception as exc:  # noqa: BLE001 - reported in the result
                captured = f"not captured: {exc}"
            if captured is True:
                break
        return captured

    def _abort(self, owner, run_token) -> bool:
        try:
            self._workflow.abort_scan_from(owner, run_token)
            return True
        except Exception:
            if self._logger is not None:
                self._logger.warning("run-scan: abort failed", exc_info=True)
            return False


class ScanRegionsAdapter(RunScanAdapter):
    """``scan-regions``: an overview's segmentation as ONE regions trajectory on the Expert scan panel.

    The mask arrives as the action's input (a labels result or a boolean array);
    :func:`~.regions_input.plan_from_overview` carries it into scanner micrometres through the calibration
    named by ``transform`` (the pipeline's calibration object, in the direction
    :func:`~imswitch.imcommon.model.smartpipeline.transforms.oriented` picks) and plans the path with the
    positioners' limits and range as the scan engine reads them. The program is put in the Expert panel
    (``setProgram``, on the GUI thread) and run by the same workflow route, completion and abort as
    ``run-scan``; a run is saved as ``run-scan`` saves its scans. ``transforms`` is the calibration registry
    (or a callable that returns it)."""

    spec = SCAN_REGIONS

    def __init__(self, controllers, scan_workflow, *, transforms=None, **kwargs):
        super().__init__(controllers, scan_workflow, **kwargs)
        self._transforms = transforms

    # -- planning (Qt-free apart from reading the panel's setup info) -----------------------------

    @staticmethod
    def _panel_kind(controller) -> str:
        if callable(getattr(controller, "setProgram", None)):
            return "expert"
        return "simple" if hasattr(controller, "applyAcquisitionPlan") else "advanced"

    def _registry(self):
        return self._transforms() if callable(self._transforms) else self._transforms

    def problems(self, params: dict) -> list[str]:
        name = str(params.get("transform") or "")
        if not name:
            return ["scan-regions: set 'transform', the calibration that maps the overview's pixels to the scanner's "
                    "micrometres"]
        registry = self._registry()
        if registry is not None and registry.get(name) is None:
            return [f"scan-regions: no calibration {name!r} in the calibrations folder"]
        return []

    def _mask_input(self, request: ActionRequest):
        from imswitch.imcommon.model.smartpipeline.frames import kind_of

        for value in request.inputs:
            if kind_of(value) in ("labels", "unknown") and getattr(value, "data", None) is not None:
                return value
            if isinstance(value, np.ndarray):
                return value
        raise RuntimeError("scan-regions: no mask in its inputs; wire a labels result (the overview's segmentation) into it")

    def _build(self, request: ActionRequest):
        """``(program, record, plan)`` for this request, or raises with the reason."""
        from imswitch.imcommon.model.smartpipeline.frames import frame_of
        from imswitch.imcommon.model.smartpipeline.transforms import oriented
        from imswitch.imcontrol.model.scan_program.regions import region_scan_program
        from imswitch.imcontrol.model.smartpipeline.regions_input import ScanRegionsError, plan_from_overview

        params = request.params
        source = str(params.get("source") or "Scan")
        controller = self._controller(source)
        kind = self._panel_kind(controller)
        if kind != "expert":
            label = {"simple": "the Simple point-scan panel", "advanced": "the Advanced panel"}[kind]
            raise ScanRegionsError(f"Scan regions needs the Expert scan panel; this setup's scan panel {source!r} is {label}.")
        problems = self.problems(params)
        if problems:
            raise ScanRegionsError(problems[0].removeprefix("scan-regions: "))
        mask = self._mask_input(request)
        registry = self._registry()
        stored = registry.get(str(params["transform"])) if registry is not None else None
        if stored is None:
            raise ScanRegionsError(f"no calibration {params['transform']!r} to map the mask with")
        orientation = oriented(stored, frame_of(mask), str(params.get("frame") or "") or None)
        if not orientation.ok:
            raise ScanRegionsError(orientation.error)
        axes = [str(a) for a in (params.get("axes") or SCAN_REGIONS.params["axes"])]
        plan, record = plan_from_overview(
            mask, orientation.transform, devices=axes[:2], setup_info=getattr(controller, "_setupInfo", None),
            dwell_s=float(params.get("dwell_s") or 0.0), pixel_um=float(params.get("pixel_um") or 0.0),
            fast_axis=str(params.get("fast_axis") or "auto"), min_pixels=int(params.get("min_region_px") or 1),
            margin_px=int(params.get("margin_px") if params.get("margin_px") is not None else 1),
            context={"params": params})
        laser = str(params.get("laser") or "") or None
        program = region_scan_program(plan, x_device=record["x_device"], y_device=record["y_device"],
                                      approach_s=float(params.get("approach_s", 5e-3)), laser=laser,
                                      record_measurements=bool(params.get("record_measurements", False)))
        record["transform_inverted"] = bool(orientation.inverted)
        record["laser"] = laser
        return program, record, plan

    def plan(self, request: ActionRequest) -> dict:
        try:
            _program, record, _plan = self._build(request)
        except Exception as exc:  # noqa: BLE001 - the dry run says why
            return {"message": f"would NOT scan regions: {exc}"}
        s = record["summary"]
        return {"regions_plan": record,
                "message": (f"would scan {s['regions']} region(s), {s['pixels_scanned']} px "
                            f"({100 * s['scan_fraction']:.1f} % of the field) in {s['duration_s']:.3g} s")}

    # -- running ----------------------------------------------------------------------------------

    def _prepare(self, request: ActionRequest, centre=None, plan=None) -> dict:
        """On the GUI thread: show this request's program (``plan['program']``) in the Expert panel."""
        controller = self._controller(str(request.params.get("source") or "Scan"))
        controller.setProgram((plan or {})["program"])
        return {"mode": "regions", "panel": "expert"}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        state: dict = {"current": None, "abort": threading.Event(), "lock": threading.Lock(), "admitting": False,
                       "completion": completion}
        source = str(request.params.get("source") or "Scan")
        try:
            program, record, _plan = self._build(request)
        except Exception as exc:  # noqa: BLE001 - reported as the action's refusal
            completion.fail(f"scan-regions: {exc}")
            return completion
        required = self._requires_capture()
        if required and self._capture is None:
            completion.fail("scan-regions: the pipeline needs the scan's frame, but there is no way to capture it")
            return completion
        restore = bool(request.params.get("restore", True))
        archive = getattr(self.recorder, "archive", None) if self._records(request) else None
        state["pre"] = (archive.frames_before((request.context or {}).get("frame_sequence"))
                        if archive is not None else None)

        def run_all():
            controller = self._controller(source)
            previous, have_previous = None, False
            outcome = ("fail", "scan-regions: ended without a result")
            try:
                busy = self._busy_reason(source, BUSY_WAIT_S)
                if busy:
                    outcome = ("fail", f"scan-regions: the scan panel {source!r} is busy: {busy}")
                    return
                if restore:
                    previous = self._marshal(lambda: (controller.program(),
                                                      getattr(controller, "_advancedOrigin", None)))
                    have_previous = True
                if state["abort"].is_set():
                    outcome = ("cancel", None)
                    return
                summary, request_completion = self._one_scan(request, None, state, {"program": program}, None)
                if request_completion is None:
                    outcome = ("cancel", None)
                    return
                request_completion.wait()
                state["current"] = None
                recording = request_completion if summary.get("file_base") is not None else None
                if not request_completion.successful:
                    what = "the regions scan was not saved" if recording is not None else "the regions scan failed"
                    if recording is not None:
                        self.recorder.failed(recording, request_completion.message or "the recording failed")
                    outcome = ("fail", f"scan-regions: {what}: {request_completion.message or 'no reason given'}")
                    return
                if recording is not None:
                    from imswitch.imcontrol.model.smartpipeline.event_recording import utc_iso

                    end = {"scan_end_wall": recording.ended_wall, "latency_s": dict(state.get("latency") or {}),
                           "scan_end_time_utc": utc_iso(recording.ended_wall) if recording.ended_wall else None}
                    warnings = self.recorder.finish(recording, end)
                    summary["saved"] = list(recording.paths)
                    if warnings:
                        summary["save_warnings"] = warnings
                summary.update(record)
                captured = self._capture_frame(self._capture, {"mode": "regions", **summary}, required)
                if required and captured is not True:
                    outcome = ("fail", f"scan-regions: the scan's frame was not captured ({captured or 'no frame'}); "
                                       "the pipeline's next decision needs it")
                    return
                outcome = ("complete", {"scanned": True, "scans": 1, "mode": "regions", "skipped": [],
                                        "nothing_done": False, "frame": captured, **summary,
                                        "latency_s": dict(state.get("latency") or {})})
            except Exception as exc:  # noqa: BLE001 - the action failed
                outcome = ("fail", f"scan-regions: {type(exc).__name__}: {exc}")
            finally:
                # The panel is put back before the action resolves, so the
                # pipeline's next action finds the panel as it was.
                if have_previous:
                    try:
                        self._wait_idle(source)
                        program_before, origin = previous
                        self._marshal(lambda: controller.setProgram(program_before, advancedOrigin=origin))
                    except Exception as exc:  # noqa: BLE001 - say that the panel was not put back
                        if self._logger is not None:
                            self._logger.warning("scan-regions: the panel's program was not restored: %s", exc)
                kind, value = outcome
                if kind == "complete":
                    completion.complete(value)
                elif kind == "cancel":
                    completion.cancel()
                else:
                    completion.fail(value)

        def abort():
            with state["lock"]:
                state["abort"].set()
                if state["admitting"]:
                    return False
                current = state.get("current")
            return self._abort_current(current) if current else True

        completion.abort_hook = abort
        threading.Thread(target=run_all, name="scan-regions", daemon=True).start()
        return completion


def _registry_of(controllers) -> dict:
    registry = controllers() if callable(controllers) else controllers
    return registry or {}


class RotateAdapter:
    """``rotate``: a rotator to an angle (or by one) on its manager, like
    ``move-to``: the rotator is reserved for the pipeline (``rotator:<name>``,
    the admission key its manager's ``move_abs``/``move_rel`` check), the move
    carries the reservation token and runs on the control executor with
    ``deadline_s``; a move that does not return is quarantined (the run stops,
    the rotator stays reserved until it returns). Then ``notify(name)`` -- the
    comm channel's ``sigUpdateRotatorPosition`` on the GUI thread -- makes the
    Rotator panel read and show the new angle, as the rotation scan does.

    ``rotators`` is ``{name: (min, max) or None}`` of the setup; a move to a
    mount that fell back to a simulation during the move fails (nothing
    turned)."""

    spec = ROTATE

    def __init__(self, rotatorsManager, rotators: dict, *, executor=None, notify=None):
        self._manager = rotatorsManager
        self._rotators = {str(k): (tuple(v) if v else None) for k, v in dict(rotators or {}).items()}
        self._executor = executor
        self._notify = notify
        self.quarantined: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _key(name: str) -> str:
        from imswitch.imcontrol.model.resources import rotator_key

        return rotator_key(name)

    def resources(self, params: dict) -> set[str]:
        name = str(params.get("rotator") or "")
        return {self._key(name)} if name else set()

    def problems(self, params: dict) -> list[str]:
        name = str(params.get("rotator") or "")
        if name not in self._rotators:
            return [f"rotate: no rotator {name!r} in this setup (have: {', '.join(self._rotators) or 'none'})"]
        value = params.get("position")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(float(value)):
            return [f"rotate: position {value!r} is not a number of degrees"]
        limits = self._rotators[name]
        if limits is not None and not params.get("relative"):
            low, high = float(limits[0]), float(limits[1])
            if not low <= float(value) <= high:
                return [f"rotate: {name!r} turns from {low:g} to {high:g} deg, not to {float(value):g}"]
        return []

    def plan(self, request: ActionRequest) -> dict:
        problems = self.problems(request.params)
        if problems:
            return {"message": f"would NOT rotate: {problems[0]}"}
        params = request.params
        how = "by" if params.get("relative") else "to"
        return {"message": f"would rotate {params['rotator']!r} {how} {float(params['position']):g} deg"}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        params = request.params
        problems = self.problems(params)
        if problems:
            completion.fail(problems[0])
            return completion
        name, value = str(params["rotator"]), float(params["position"])
        relative = bool(params.get("relative", False))
        try:
            manager = self._manager[name]
        except Exception:  # noqa: BLE001 - absent since arm
            completion.fail(f"rotate: no rotator {name!r} in this setup")
            return completion
        simulated = bool(getattr(manager, "isSimulated", False))

        def step():
            if relative:
                manager.move_rel(value, owner=token)
            else:
                manager.move_abs(value, owner=token)

        resource = self._key(name)
        executor = self._executor
        if executor is None:
            from imswitch.imcontrol.model.measurement.controls import get_control_executor

            executor = get_control_executor()
        ok, cause = executor.run_step(resource, f"rotate {name}", step,
                                      float(params.get("deadline_s") or ROTATE.params["deadline_s"]))
        if not ok:
            unfinished = "did not finish" in cause
            if unfinished:
                with self._lock:
                    self.quarantined.add(resource)
            completion.fail(f"rotate {name}: {cause}", ended=not unfinished)
            return completion
        if self._notify is not None:
            try:
                self._notify(name)
            except Exception:  # noqa: BLE001 - the panel's display must not fail the move
                pass
        if not simulated and bool(getattr(manager, "isSimulated", False)):
            completion.fail(f"rotate {name}: the mount fell back to a simulation during the move; it did not turn")
            return completion
        completion.complete({"rotator": name, "relative": relative, "requested_deg": value,
                             "position_deg": float(getattr(manager, "position", float("nan")))})
        return completion

    def released(self, resource: str) -> None:
        with self._lock:
            self.quarantined.discard(resource)


class FlipMirrorAdapter:
    """``flip-mirror``: the Flip Mirrors panel's ``move_flip`` (its followers
    move too, its row shows the new state), on the GUI thread.

    Reserves nothing: flip mirrors have no admission key in
    :mod:`imswitch.imcontrol.model.resources` (their manager is not guarded),
    so a reservation would protect nothing; like ``run-scan`` the action goes
    through the panel. ``mirrors`` is ``{name: position names}`` of the setup."""

    spec = FLIP_MIRROR

    def __init__(self, controllers, mirrors: dict, marshal=None):
        self._controllers = controllers
        self._mirrors = {str(k): tuple(v) for k, v in dict(mirrors or {}).items()}
        self._marshal = marshal if marshal is not None else (lambda fn: fn())

    def resources(self, params: dict) -> set[str]:
        return set()

    def problems(self, params: dict) -> list[str]:
        mirror = str(params.get("mirror") or "")
        positions = self._mirrors.get(mirror)
        if positions is None:
            return [f"flip-mirror: no flip mirror {mirror!r} in this setup (have: "
                    f"{', '.join(self._mirrors) or 'none'})"]
        try:
            position = int(params.get("position"))
        except (TypeError, ValueError):
            return [f"flip-mirror: position {params.get('position')!r} is not a whole number"]
        if not 0 <= position < max(1, len(positions)):
            return [f"flip-mirror: {mirror!r} has positions 0..{len(positions) - 1}, not {position}"]
        return []

    def _describe(self, params: dict) -> tuple[str, int, str]:
        mirror, position = str(params.get("mirror") or ""), int(params.get("position") or 0)
        names = self._mirrors.get(mirror) or ()
        name = str(names[position]) if 0 <= position < len(names) else str(position)
        return mirror, position, name

    def plan(self, request: ActionRequest) -> dict:
        problems = self.problems(request.params)
        if problems:
            return {"message": f"would NOT flip: {problems[0]}"}
        mirror, position, name = self._describe(request.params)
        return {"message": f"would set flip mirror {mirror!r} to position {position} ({name})"}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        problems = self.problems(request.params)
        if problems:
            completion.fail(problems[0])
            return completion
        mirror, position, name = self._describe(request.params)
        controller = _registry_of(self._controllers).get("FlipMirror")
        if controller is None or not hasattr(controller, "move_flip"):
            completion.fail("flip-mirror: no Flip Mirrors panel in this setup")
            return completion
        try:
            moved = self._marshal(lambda: controller.move_flip(mirror, position))
        except Exception as exc:  # noqa: BLE001 - the panel refused; reported, the run decides
            completion.fail(f"flip-mirror {mirror!r}: {type(exc).__name__}: {exc}")
            return completion
        if moved is not True:
            completion.fail(f"flip-mirror {mirror!r}: did not move to {position} ({name}); the Flip Mirrors "
                            "panel says why (disconnected, a linked follower, a device error)")
            return completion
        completion.complete({"mirror": mirror, "position": position, "name": name})
        return completion


class LaserAdapter:
    """``laser``: the Laser panel's ``setLaserValue`` / ``setLaserActive``
    (its row and the recorded metadata follow), on the GUI thread, then a
    read-back of the emission state.

    Reserves nothing: a reservation of the laser would refuse the panel's own
    commands, which carry no reservation token; the panel's own rules (read
    only while a scan uses the lasers) apply and refuse the action instead.
    ``lasers`` is ``{name: binary}`` of the setup."""

    spec = LASER

    def __init__(self, controllers, lasers: dict, marshal=None):
        self._controllers = controllers
        self._lasers = {str(k): bool(v) for k, v in dict(lasers or {}).items()}
        self._marshal = marshal if marshal is not None else (lambda fn: fn())

    def resources(self, params: dict) -> set[str]:
        return set()

    def problems(self, params: dict) -> list[str]:
        laser = str(params.get("laser") or "")
        if laser not in self._lasers:
            return [f"laser: no laser {laser!r} in this setup (have: {', '.join(self._lasers) or 'none'})"]
        if params.get("set_power") and self._lasers[laser]:
            return [f"laser: {laser!r} is an on/off laser; it has no power to set"]
        if params.get("set_power"):
            try:
                if float(params.get("power")) < 0:
                    return [f"laser: power {params.get('power')!r} is negative"]
            except (TypeError, ValueError):
                return [f"laser: power {params.get('power')!r} is not a number"]
        return []

    def plan(self, request: ActionRequest) -> dict:
        problems = self.problems(request.params)
        if problems:
            return {"message": f"would NOT switch: {problems[0]}"}
        params = request.params
        power = f" at {float(params['power']):g}" if params.get("set_power") else ""
        return {"message": f"would switch laser {params['laser']!r} {'on' if params.get('enabled') else 'off'}{power}"}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        params = request.params
        problems = self.problems(params)
        if problems:
            completion.fail(problems[0])
            return completion
        laser, enabled = str(params["laser"]), bool(params.get("enabled", True))
        controller = _registry_of(self._controllers).get("Laser")
        if controller is None:
            completion.fail("laser: no Laser panel in this setup")
            return completion

        def apply():
            if params.get("set_power") and controller.setLaserValue(laser, float(params["power"])) is False:
                return f"{laser!r} refused the power {float(params['power']):g}"
            controller.setLaserActive(laser, enabled)
            if bool(controller.getLaserActive(laser)) != enabled:
                return f"{laser!r} did not switch {'on' if enabled else 'off'}"
            return None

        try:
            problem = self._marshal(apply)
        except Exception as exc:  # noqa: BLE001 - the panel refused (read only during a scan, not connected)
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            completion.fail(f"laser: {problem}")
            return completion
        completion.complete({"laser": laser, "enabled": enabled,
                             **({"power": float(params["power"])} if params.get("set_power") else {})})
        return completion


class SetupModeAdapter:
    """``setup-mode``: apply a saved setup mode the way the run applies its
    roles (``apply_mode(name)`` returns ``None`` or the problem); ``modes()``
    lists the saved ones. Reserves nothing itself (roles do not either): a
    component the pipeline holds refuses and the action fails."""

    spec = SETUP_MODE

    def __init__(self, apply_mode, modes):
        self._apply = apply_mode
        self._modes = modes

    def resources(self, params: dict) -> set[str]:
        return set()

    def _known(self) -> list[str]:
        try:
            return [str(m) for m in (self._modes() if callable(self._modes) else self._modes) or ()]
        except Exception:  # noqa: BLE001 - unreadable: say so at the start
            return []

    def problems(self, params: dict) -> list[str]:
        mode = str(params.get("mode") or "")
        known = self._known()
        if mode not in known:
            return [f"setup-mode: no setup mode {mode!r} (have: {', '.join(known) or 'none'})"]
        return []

    def plan(self, request: ActionRequest) -> dict:
        problems = self.problems(request.params)
        if problems:
            return {"message": f"would NOT apply: {problems[0]}"}
        return {"message": f"would apply setup mode {request.params['mode']!r}"}

    def start(self, request: ActionRequest, token: str | None) -> SimpleCompletion:
        completion = SimpleCompletion(request.epoch)
        problems = self.problems(request.params)
        if problems:
            completion.fail(problems[0])
            return completion
        mode = str(request.params["mode"])
        try:
            problem = self._apply(mode)
        except Exception as exc:  # noqa: BLE001
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            completion.fail(f"setup-mode {mode!r}: {problem}")
            return completion
        completion.complete({"mode": mode})
        return completion


#: How long a trigger waits for a busy scan panel to let go before it is skipped, s.
BUSY_WAIT_S = 1.0
#: How often a scan's required frame is tried, and the pause between tries, s.
CAPTURE_ATTEMPTS = 3
CAPTURE_RETRY_S = 0.2


def scan_panel_busy(controller) -> str:
    """Why a scan panel's controller is busy -- a scan running, a stop still
    taking the devices down, a run held between iterations -- or ''."""
    state = getattr(controller, "__dict__", {})
    if state.get("_stopInFlight", False):
        return "its scan is stopping"
    if bool(getattr(controller, "isRunning", False)):
        return "a scan is running"
    busy = getattr(controller, "_isBusy", None)
    if callable(busy) and busy():
        return "a scan is running"
    if state.get("_scanRunToken") is not None:
        return "a scan run is still open"
    if state.get("_repeatPending", False):
        return "a repeated scan is pending"
    holds = getattr(controller, "_holdsScanRunBetweenIterations", None)
    if callable(holds):
        try:
            if holds():
                return "a scan run is held between iterations"
        except Exception:  # noqa: BLE001 - an unreadable state is not a reason to skip
            pass
    return ""


def _plan_report(target: dict) -> dict:
    plan = target["plan"]
    return {"row": target["row"], "trigger": target["info"], "skip": plan["skip"],
            "padded_um": {a: [round(v, 4) for v in lh] for a, lh in plan["padded"].items()},
            "centre_um": plan["centre"], "size_um": plan["size"], "pixels": plan["pixels"],
            "range_um": {a: list(r) for a, r in plan["ranges"].items()}, "notes": plan["notes"]}


def _plan_sentence(target: dict) -> str:
    plan, info = target["plan"], target["info"]
    who = f"ROI {info.get('label', '?')} (dff {info.get('dff', float('nan')):.3g})"
    if plan["skip"]:
        return f"would SKIP {who}: {plan['skip']}"
    where = ", ".join(f"{a}={plan['centre'][a]:.3f}+/-{plan['size'][a] / 2:.3f}" for a in plan["centre"])
    note = f" [{'; '.join(plan['notes'])}]" if plan["notes"] else ""
    return f"would scan {who}: centre/half-size um {where}{note}"


class LiveActionBackend:
    """The engine's action backend over the adapters; ``token`` is the
    pipeline's reservation token, set by the run after reserving."""

    def __init__(self, adapters, *, catalog: ActionCatalog | None = None):
        self._adapters: dict[str, ActionAdapter] = {adapter.spec.id: adapter for adapter in adapters}
        self.catalog = catalog if catalog is not None else ActionCatalog(adapter.spec for adapter in adapters)
        self.token: str | None = None
        self.started: list[ActionRequest] = []

    def adapter(self, action_id: str) -> ActionAdapter | None:
        return self._adapters.get(str(action_id))

    def resources_for(self, workflow) -> set[str]:
        """Every resource key the pipeline's action steps need."""
        from imswitch.imcommon.model.smartpipeline import action_chain

        keys: set[str] = set()
        for step in action_chain(workflow):
            adapter = self.adapter(step.action)
            if adapter is None:
                continue
            spec = adapter.spec
            keys |= adapter.resources({**spec.params, **step.params})
        return keys

    def resources_for_step(self, action_id: str, params: dict) -> set[str]:
        """The resource keys one action step needs with ``params`` (its
        catalogue defaults under them); none for an action without adapter."""
        adapter = self.adapter(action_id)
        if adapter is None:
            return set()
        return set(adapter.resources({**adapter.spec.params, **dict(params or {})}))

    def step_problems(self, action_id: str, params: dict) -> list[str]:
        """Why one action step cannot run on this setup with ``params`` (a
        device it names is absent), from its adapter's ``problems``; [] when
        it can, or when the adapter checks nothing."""
        adapter = self.adapter(action_id)
        check = getattr(adapter, "problems", None)
        if not callable(check):
            return []
        try:
            return [str(p) for p in check({**adapter.spec.params, **dict(params or {})})]
        except Exception as exc:  # noqa: BLE001 - a check that fails is itself the problem
            return [f"{action_id}: {type(exc).__name__}: {exc}"]

    def problems_for(self, workflow) -> list[str]:
        """Why the pipeline's action steps cannot run on this setup (a device
        they name is absent), one line per problem; checked at arm."""
        from imswitch.imcommon.model.smartpipeline import action_chain

        found = []
        for step in action_chain(workflow):
            found.extend(f"{step.id}: {problem}" for problem in self.step_problems(step.action, step.params))
        return found

    def quarantined(self) -> set[str]:
        found: set[str] = set()
        for adapter in self._adapters.values():
            found |= set(getattr(adapter, "quarantined", ()))
        return found

    def plan(self, request: ActionRequest) -> dict:
        """What the action would do, as a report (the dry run's log line); {} when the
        adapter has nothing to say."""
        adapter = self.adapter(request.action)
        planner = getattr(adapter, "plan", None)
        return planner(request) if callable(planner) else {}

    def start(self, request: ActionRequest) -> SimpleCompletion:
        adapter = self.adapter(request.action)
        if adapter is None:
            raise RuntimeError(f"no adapter for action {request.action!r}")
        if any(isinstance(value, Event) and not value.fired for value in request.inputs):
            # The engine never starts an action on an event that did not fire; refuse rather than act on one.
            raise RuntimeError(f"{request.action}: its input event did not fire")
        self.started.append(request)
        return adapter.start(request, self.token)


def live_backend(positionersManager, *, snap=None, marshal=None, executor=None, logger=None, scan=None,
                 transforms=None, devices: SetupDevices | None = None, controllers=None, apply_mode=None,
                 setup_modes=None, rotators=None, notify_rotator=None, detectors=None) -> LiveActionBackend:
    """The backend: move-to, snap, log, wait, -- with ``scan`` (a dict of
    ``controllers``, ``workflow``, ``capture``) -- run-scan, and the device
    actions of :func:`~.catalog.catalog` for what ``devices`` has (through
    the panels in ``controllers``; ``apply_mode``/``setup_modes`` apply and
    list the setup modes; ``rotators`` is the rotators manager and
    ``notify_rotator(name)`` refreshes the Rotator panel; ``detectors()``
    lists the setup's detectors, which a ``snap`` must name one of)."""
    adapters = [
        MoveToAdapter(positionersManager, executor=executor, logger=logger),
        SnapAdapter(snap, marshal, detectors),
        LogAdapter(),
        WaitAdapter(),
    ]
    if scan is not None:
        adapters.append(RunScanAdapter(scan.get("controllers"), scan.get("workflow"), marshal=marshal,
                                       capture=scan.get("capture"), logger=logger,
                                       recorder=scan.get("recorder"),
                                       capture_required=scan.get("capture_required", False)))
        adapters.append(ScanRegionsAdapter(scan.get("controllers"), scan.get("workflow"), marshal=marshal,
                                           capture=scan.get("capture"), logger=logger,
                                           recorder=scan.get("recorder"), transforms=transforms,
                                           capture_required=scan.get("capture_required", False)))
    if devices is not None:
        if devices.rotators and rotators is not None:
            adapters.append(RotateAdapter(rotators, devices.rotators, executor=executor, notify=notify_rotator))
        if devices.flip_mirrors:
            adapters.append(FlipMirrorAdapter(controllers, devices.flip_mirrors, marshal))
        if devices.lasers:
            adapters.append(LaserAdapter(controllers, devices.lasers, marshal))
        if devices.setup_modes is not None and apply_mode is not None:
            adapters.append(SetupModeAdapter(apply_mode, setup_modes if setup_modes is not None
                                             else tuple(devices.setup_modes)))
    full = catalog(devices)
    have = {adapter.spec.id for adapter in adapters}
    return LiveActionBackend(adapters, catalog=ActionCatalog(spec for spec in full.specs()
                                                             if spec.id in have or spec.id == RUN_SCAN.id))


__all__ = ["BUSY_WAIT_S", "CAPTURE_ATTEMPTS", "ActionAdapter", "FlipMirrorAdapter", "LaserAdapter", "LiveActionBackend", "LogAdapter",
           "MoveToAdapter", "RotateAdapter", "RunScanAdapter", "ScanRegionsAdapter", "SetupModeAdapter", "SnapAdapter", "WaitAdapter", "live_backend",
           "scan_panel_busy"]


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
