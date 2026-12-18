"""The ``scan-regions`` action at the adapter level: the real adapter, planner, calibration and Nidaq scan engine
(compile only, no hardware), against a fake Expert scan panel and a fake scan workflow (the harness of
``test_smartpipeline_scan``; ScanControllerExpert itself is red zone and needs a GUI, so the panel is a stand-in
that keeps ``setProgram``/``program`` and compiles what it is given)."""
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.model.smartpipeline import ScaleFlip, TransformRegistry
from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import NidaqScanEngine
from imswitch.imcontrol.model.scan_program.engine import setup_channels
from imswitch.imcontrol.model.smartpipeline.catalog import catalog
from imswitch.imcontrol.model.smartpipeline.live_actions import ScanRegionsAdapter, live_backend
from imswitch.imcontrol.model.smartpipeline.ports import ActionRequest

from imswitch.imcontrol._test.unit.test_smartpipeline_regions_input import (
    CALIBRATION, CAMERA, GALVO, SETUP, _overview,
)


class _Completion:
    def __init__(self):
        self._callbacks, self.successful, self.message, self.runToken = [], True, "", "tok-1"
        self._done = threading.Event()

    def add_done_callback(self, callback):
        self._callbacks.append(callback)

    def wait(self, timeout=None):
        return self._done.wait(timeout)

    def finish(self, successful=True, message=""):
        self.successful, self.message = successful, message
        self._done.set()
        for callback in self._callbacks:
            callback(self)


class _Workflow:
    def __init__(self, panel, *, accept=True):
        self.panel, self.accept, self.calls, self.programs = panel, accept, [], []
        self.completion, self.started = None, threading.Event()

    def run_scan_prepared(self, recalculate, non_final, notify_starting=True, preferred_source=None,
                          exact_completion=False):
        self.calls.append(preferred_source)
        self.programs.append(self.panel.program())
        self.completion = _Completion()
        self.started.set()
        return SimpleNamespace(accepted=self.accept, rejectionMessage="busy" if not self.accept else "",
                               acceptedCompletions=[("owner", "tok-1", self.completion)] if self.accept else [])

    def next_scan(self, timeout=5.0):
        assert self.started.wait(timeout), "no scan was started"
        self.started.clear()
        return self.completion

    def abort_scan_from(self, *args, **kwargs):
        pass


class _ExpertPanel:
    """What the adapter may call on ScanControllerExpert: ``program``, ``setProgram`` and ``_setupInfo``."""

    def __init__(self):
        self._setupInfo, self._program, self.set_programs = SETUP, "the user's program", []

    def program(self):
        return self._program

    def setProgram(self, program, *, advancedOrigin=None):
        self._program = program
        self.set_programs.append(program)
        self.origins = getattr(self, "origins", []) + [advancedOrigin]

    def _isBusy(self):
        return False


class _AdvancedPanel:
    _setupInfo = SETUP
    _widget = None


class _Labels:
    kind = "labels"
    frame = CAMERA

    def __init__(self, data):
        self.data = data


def _adapter(panel, workflow=None, **kwargs):
    registry = TransformRegistry([CALIBRATION])
    return ScanRegionsAdapter(lambda: {"Scan": panel}, workflow or _Workflow(panel), transforms=registry, **kwargs)


def _request(**params):
    full = {**ScanRegionsAdapter.spec.params, "transform": "cam_to_scan", "frame": GALVO, "margin_px": 0, **params}
    return ActionRequest(step_id="regions", action="scan-regions", params=full, inputs=[_Labels(_overview())],
                         mode="experiment", tick=1, epoch=1)


def test_the_action_sets_one_regions_program_runs_it_and_puts_the_panel_back():
    panel = _ExpertPanel()
    workflow = _Workflow(panel)
    adapter = _adapter(panel, workflow, capture=lambda metadata=None: True)
    completion = adapter.start(_request(), None)
    scan = workflow.next_scan()
    program = workflow.programs[0]
    assert workflow.calls == ["Scan"] and program.trajectory.pattern == "regions"
    assert program.trajectory.devices == ("X", "Y")
    params = program.trajectory.params
    assert params["field"]["shape"] == [64, 64] and params["field"]["first_um"] == pytest.approx([-16.0, -16.0])
    assert params["pixel_um"] == pytest.approx(0.5)
    # the real Nidaq engine accepts it (limits and range as the setup declares them)
    compiled = NidaqScanEngine(None, nidaqManager=None, setupInfo=SETUP).compile(
        program, setup_channels(SETUP), captured_um={"X": 0, "Y": 0})
    assert compiled.report.runnable
    scan.finish()
    assert completion.wait(5) and completion.outcome == "ok"
    result = completion.result
    assert result["scanned"] and result["mode"] == "regions" and result["scans"] == 1
    assert result["summary"]["regions"] == 2 and result["summary"]["pixels_scanned"] == 148
    assert result["mapping"]["transform"] == "cam_to_scan" and result["scan_pixel_um"] == pytest.approx(0.5)
    assert 0 < result["summary"]["scan_fraction"] < 0.05 and result["summary"]["duration_s"] > 0
    assert "path_extent_um" in result["summary"]
    assert panel.set_programs[-1] == "the user's program"        # put back (restore)


def test_the_panel_is_put_back_before_the_action_resolves_with_its_advanced_origin():
    """The pipeline's next action may start the moment this one resolves: the
    panel must already hold what it held before, Advanced file origin too."""
    panel = _ExpertPanel()
    panel._advancedOrigin = ("advanced program", "analog", "digital")
    workflow = _Workflow(panel)
    seen = {}
    adapter = _adapter(panel, workflow, capture=lambda metadata=None: True)
    completion = adapter.start(_request(), None)
    scan = workflow.next_scan()
    original_complete = completion.complete

    def complete(value):
        seen["program"], seen["origin"] = panel._program, panel.origins[-1]
        original_complete(value)

    completion.complete = complete
    scan.finish()
    assert completion.wait(5) and completion.outcome == "ok"
    assert seen == {"program": "the user's program",
                    "origin": ("advanced program", "analog", "digital")}


def test_the_overview_pixel_is_the_default_and_a_finer_one_resamples_the_mask():
    panel = _ExpertPanel()
    workflow = _Workflow(panel)
    adapter = _adapter(panel, workflow)
    program, record, _ = adapter._build(_request(pixel_um=0.25, dwell_s=5e-6))
    assert record["scan_grid"]["shape"] == [128, 128] and record["summary"]["pixels_scanned"] == 4 * 148


@pytest.mark.parametrize("panel, text", [
    (_AdvancedPanel(), "needs the Expert scan panel; this setup's scan panel 'Scan' is the Advanced panel"),
])
def test_refused_when_the_panel_is_not_the_expert_panel(panel, text):
    completion = _adapter(panel).start(_request(), None)
    assert completion.wait(2) and completion.outcome == "failed" and text in completion.error


def test_refused_with_the_reason_for_no_mask_no_regions_planner_and_engine_refusals():
    panel = _ExpertPanel()
    adapter = _adapter(panel)
    empty = _request()
    empty.inputs = [_Labels(np.zeros((64, 64), np.uint8))]
    assert "no region to scan" in adapter.start(empty, None).error
    none = _request()
    none.inputs = []
    assert "no mask" in adapter.start(none, None).error
    assert "maxVelocityUmPerUs" in adapter.start(_request(dwell_s=1e-7), None).error                  # the planner's own message
    assert "set 'transform'" in adapter.start(_request(transform=""), None).error
    refused = _adapter(panel, _Workflow(panel, accept=False)).start(_request(), None)       # the engine/workflow refuses
    assert refused.wait(5) and refused.outcome == "failed" and "refused: busy" in refused.error
    assert panel.set_programs[-1] == "the user's program"


def test_the_dry_run_reports_the_plan_without_touching_the_panel():
    panel = _ExpertPanel()
    report = _adapter(panel).plan(_request())
    assert "would scan 2 region(s), 148 px" in report["message"]
    assert report["regions_plan"]["mapping"]["transform"] == "cam_to_scan" and panel.set_programs == []
    assert "would NOT scan regions" in _adapter(_AdvancedPanel()).plan(_request())["message"]


def test_the_action_is_in_the_catalogue_and_in_the_live_backend():
    assert "scan-regions" in catalog().ids()
    backend = live_backend(None, scan={"controllers": lambda: {}, "workflow": None}, transforms=TransformRegistry([]))
    assert backend.adapter("scan-regions") is not None and "scan-regions" in backend.catalog.ids()
