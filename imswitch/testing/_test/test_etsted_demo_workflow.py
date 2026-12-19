"""The etSTED demo as its user runs it, in the real program.

``python -m imswitch.demo etsted``: the Scan panel opens on the 40 x 40 µm
overview and the EtSTED panel on the 2 µm STED close-up (``etSTED.triggeredScan``).
The user records the overview, calibrates the camera to the scan from two live
snaps in the Transform Calibration panel and saves ``cam_to_scan``; that one
calibration then

* lands in scan µm (as one made from recordings does), and is applied live;
* drives the smart pipeline ``etsted_cell_events.json`` -- which refuses to arm
  without its cell overview instead of silently keeping no event;
* is what the EtSTED panel scans with: in Experiment the next camera event
  gets the close-up, centred where the event is on the sample, saved with the
  close-up's own scan metadata.

The demo camera is mounted rotated 1.5 degrees and shifted (0.6, -0.4) µm
against the scan (``etsted_advanced_mock_setup.json``), which is the truth the
numbers are checked against.
"""
import math

import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = "import json, os, time, glob, math\nimport numpy as np\nfrom imswitch.imcommon.model import dirtools\n\nic = rig.controllers['imcontrol']; C = ic.controllers\nmaster = ic._ImConMainController__masterController\nout = {}\ndef note(k, v): out[k] = v\nHOME = os.environ['HOME']\ndef mounting(row, col):\n    a = math.radians(1.5); cx, cy = (col - 255.5) * 0.05, (row - 255.5) * 0.05\n    return (math.sin(a) * cx + math.cos(a) * cy - 0.4, math.cos(a) * cx - math.sin(a) * cy + 0.6)  # (Y, X) um\ntry:\n    et = C['EtSTED']; tc = C['TransformCalibration']; w = tc._widget; rec = C['Recording']\n    note('et_scan_status_at_start', rig.onGui(lambda: et._widget.loadScanParametersStatus.toPlainText()))\n    note('scan_panel_length_at_start', rig.onGui(lambda: C['Scan'].getScanParameters()['analogParameterDict']['axis_length'][:2]))\n    api.imcontrol.setLiveViewActive(True)\n    # 1. the overview, as the Scan panel opens with it, at 640\n    api.imcontrol.setLaserValue('640 (EXC)', 50); api.imcontrol.setLaserActive('640 (EXC)', True)\n    folder = os.path.join(HOME, 'overview')\n    def overview():\n        rec.setDetectorToRecord('APD'); rec.setRecFolder(folder); rec.setRecFileFormat('HDF5'); rec.setRecModeScanOnce(); rec.startRecording()\n    rig.onGui(overview)\n    rig.waitUntil(lambda: glob.glob(os.path.join(folder, '*')) and not rec.isRecording(), timeout=200, what='overview')\n    rig.settle(1.0)\n    overviewFile = sorted(glob.glob(os.path.join(folder, '*')))[0]\n    # 2. calibrate from two snaps (camera at 488, the APD showing the overview)\n    api.imcontrol.setLaserActive('640 (EXC)', False)\n    api.imcontrol.setLaserValue('488 (EXC)', 5); api.imcontrol.setLaserActive('488 (EXC)', True)\n    rig.settle(1.5)\n    def snaps():\n        master.detectorsManager.setCurrentDetector('Camera'); tc.snapMoving()\n        master.detectorsManager.setCurrentDetector('APD'); tc.snapReference()\n        w.setBackgroundExecution(False); w.setSelectedCorrespondence('beads')\n        return {'fit': w.calibrate(), 'id': w.idEdit.text(), 'moving': w.slotFrame('source'),\n                'reference': w.slotFrame('target'), 'residual': w.residualLabel.text(),\n                'centre': w.predict(255.5, 255.5)}\n    snap = rig.onGui(snaps)\n    note('snap_calibration', snap)\n    note('expected_centre_YX', mounting(255.5, 255.5))\n    note('snap_saved', bool(rig.onGui(lambda: w.saveToStore('cam_to_scan'))))\n    # 2b. apply it live: the camera over the APD's overview\n    def apply():\n        targets = [w.applyTargetCombo.itemData(i) for i in range(w.applyTargetCombo.count())]\n        cam = next(t for t in targets if isinstance(t, dict) and t.get('name') == 'Camera')\n        w.applyTargetCombo.setCurrentIndex(targets.index(cam))\n        w.applyCheck.setChecked(True)\n        tc.setApplyEnabled(True)\n        layer = ic._ImConMainController__mainView.widgets['Image'].imgLayers['Camera']\n        return {'status': w.hostStatusLabel.text() or w.statusLabel.text(), 'affine': np.asarray(layer.affine.affine_matrix)[-3:, -3:].round(4).tolist()}\n    try:\n        note('apply_live', rig.onGui(apply))\n    finally:\n        pass\n    rig.onGui(lambda: (w.applyCheck.setChecked(False), tc.setApplyEnabled(False)))\n    # 3. smart pipeline: no overview -> refused; with it -> would scan\n    sp = C['SmartPipeline']; root = dirtools.UserFileDirs.Root\n    def arm(overviewPath):\n        sp.setPipelinePath(os.path.join(root, 'smart_pipelines', 'etsted_cell_events.json'))\n        if overviewPath: sp.setParameter('cell_overview', overviewPath)\n        sp.setParameter('warmup_frames', 3)\n        sp._widget.setMode('validate'); sp.arm()\n        return {'armed': sp._run is not None, 'issues': sp._widget.issuesLabel.text()}\n    note('pipeline_without_overview', rig.onGui(lambda: arm('')))\n    rig.onGui(sp.stop); rig.settle(0.5)\n    note('pipeline_with_overview', rig.onGui(lambda: arm(overviewFile)))\n    t0 = time.time()\n    while time.time() - t0 < 40:\n        time.sleep(0.5)\n        run = sp._run\n        if run is not None and run.engine.log.events('would', step='scan'):\n            break\n    def would():\n        run = sp._run\n        if run is None: return None\n        ev = run.engine.log.events('would', step='scan')\n        return [e.detail.get('message') for e in ev][:2]\n    note('pipeline_would', rig.onGui(would))\n    rig.onGui(sp.stop); rig.settle(1.0)\n    # 4. the EtSTED panel: Experiment on the camera's events, the close-up from the setup\n    api.imcontrol.setLaserValue('640 (EXC)', 50); api.imcontrol.setLaserValue('775 (STED)', 50)\n    pw = et._widget\n    def arm_et():\n        pw.analysisPipelinePar.setCurrentIndex(pw.analysisPipelines.index('dff_event'))\n        et.loadPipeline()\n        pw.experimentModesPar.setCurrentIndex(pw.experimentModes.index('Experiment'))\n        pw.scanInitiationPar.setCurrentIndex(0)\n        et.initiate()\n        return {'coefs': et.getTransformCoefName(), 'choices': list(pw.transformCoefs),\n                'status': pw.statusLabel.text() if hasattr(pw, 'statusLabel') else None}\n    note('etsted_armed', rig.onGui(arm_et))\n    t0 = time.time()\n    while time.time() - t0 < 120 and et._eventIndex < 1:\n        time.sleep(0.5)\n    rig.waitUntil(lambda: not et._experimentActive, timeout=60, what='scan end')\n    if et._eventSaver is not None:\n        et._eventSaver.wait_idle(20)\n    files = sorted(glob.glob(os.path.join(et._eventSaver.session_dir, 'event_*'))) if et._eventSaver else []\n    note('event_files', [os.path.basename(f) for f in files])\n    if files:\n        import h5py\n        with h5py.File(files[0], 'r') as f:\n            ev = dict(f['APD/metadata/EtSTED'].attrs); stage = dict(f['APD/metadata/ScanStage'].attrs)\n            shape = list(f['APD/data'].shape)\n        c1, c2 = [float(v) for v in ev['event_coords_px'][:2]]\n        note('event', {'coords_px_c1c2': [c1, c2], 'scan_center_um': [float(v) for v in ev['scan_center_um']],\n                       'scan_axes': [str(a) for a in ev['scan_axes']], 'transform': str(ev.get('transform_coefficients_name')),\n                       'data_shape': shape, 'axis_length': [float(v) for v in np.asarray(stage['axis_length'])[:2]]})\n        y, x = mounting(c2 - 0.5, c1 - 0.5)\n        note('event_expected_XY', [x, y])\n    note('etsted_status_end', rig.onGui(lambda: pw.statusLabel.text() if hasattr(pw, 'statusLabel') else None))\nfinally:\n    rig.report(**json.loads(json.dumps(out, default=str)))\n"


def _mounting(row, col):
    """Camera (row, col) -> scan (Y, X) µm, as the demo camera is mounted."""
    a = math.radians(1.5)
    cx, cy = (col - 255.5) * 0.05, (row - 255.5) * 0.05
    return math.sin(a) * cx + math.cos(a) * cy - 0.4, math.cos(a) * cx - math.sin(a) * cy + 0.6


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('etsted'), demo='etsted',
                 timeout=480.0)


def test_the_etsted_panel_starts_on_the_close_up_and_the_scan_panel_on_the_overview(r):
    assert r['scan_panel_length_at_start'] == [40.0, 40.0]
    status = r['et_scan_status_at_start']
    assert status.startswith('etsted_demo_sted_closeup.json') and '2.0 x 2.0 µm' in status, status


def test_two_live_snaps_calibrate_the_camera_to_the_scan_in_micrometres(r):
    snap = r['snap_calibration']
    assert snap['fit'] and snap['id'] == 'cam_to_scan'
    assert (snap['moving'], snap['reference']) == ('detector:Camera', 'scanner:galvo')
    y, x = _mounting(255.5, 255.5)
    assert abs(snap['centre']['Y'] - y) < 0.05 and abs(snap['centre']['X'] - x) < 0.05, snap['centre']
    assert r['snap_saved']


def test_the_calibration_in_micrometres_is_applied_live_over_the_scan(r):
    applied = r['apply_live']
    assert applied['status'].startswith('Applied detector:Camera -> scanner:galvo'), applied
    assert applied['affine'] != [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def test_the_smart_pipeline_refuses_to_arm_without_the_cell_overview_and_runs_with_it(r):
    refused = r['pipeline_without_overview']
    assert not refused['armed'] and 'cell: no overview recording is set' in refused['issues'], refused
    assert r['pipeline_with_overview']['armed']
    assert r['pipeline_would'] and r['pipeline_would'][0].startswith('would run-scan to'), r['pipeline_would']


def test_the_etsted_panel_scans_the_event_with_the_saved_calibration(r):
    assert r['etsted_armed']['coefs'] == 'calibration:cam_to_scan'
    assert r['event_files'], 'no triggered scan was saved'
    event = r['event']
    assert event['transform'] == 'calibration:cam_to_scan'
    c1, c2 = event['coords_px_c1c2']
    y, x = _mounting(c2 - 0.5, c1 - 0.5)
    centre = event['scan_center_um']            # the scan's axes: X, Y
    assert abs(centre[0] - x) < 0.05 and abs(centre[1] - y) < 0.05, (centre, x, y)


def test_the_saved_close_up_states_its_own_scan_not_the_scan_panels(r):
    event = r['event']
    assert event['data_shape'] == [1, 100, 100]
    assert event['axis_length'] == [2.0, 2.0]
