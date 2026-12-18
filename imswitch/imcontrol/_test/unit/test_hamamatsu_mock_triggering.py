import json
import time

import numpy as np
from qtpy import QtCore

from imswitch.imcontrol.model import DetectorInfo, SetupInfo
from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu
from imswitch.imcontrol.model.managers.NidaqManager import NidaqManager
from imswitch.imcontrol.model.managers.detectors.HamamatsuManager import (
    HamamatsuManager,
)


def _ensure_qcore_app():
    """The application, created as a full QApplication when there is none:
    a bare QCoreApplication would be reused by a widget test later in the
    same worker, and QWidget aborts the process on one (review round 1)."""
    app = QtCore.QCoreApplication.instance()
    if app is None:
        from qtpy import QtWidgets
        app = QtWidgets.QApplication([])
    return app


def _wait_for(predicate, timeout=1.0):
    app = _ensure_qcore_app()
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _minimal_simulated_setup():
    return SetupInfo.from_json(json.dumps({
        'detectors': {
            'Camera': {
                'analogChannel': None,
                'digitalLine': None,
                'managerName': 'HamamatsuManager',
                'managerProperties': {
                    'cameraListIndex': 'mock',
                    'hamamatsu': {'trigger_source': 2},
                },
                'forAcquisition': True,
            },
        },
        'lasers': {},
        'positioners': {},
        'scan': {
            'scanWidgetType': 'Advanced',
            'scanDesigner': 'GalvoScanDesigner',
            'scanDesignerParams': {},
            'TTLCycleDesigner': 'AdvancedScanTTLCycleDesigner',
            'TTLCycleDesignerParams': {},
            'sampleRate': 100000,
        },
        'nidaq': {
            'simulation': True,
            'timerCounterChannel': None,
            'startTrigger': False,
        },
    }), infer_missing=True)


def test_mock_hamamatsu_external_trigger_queue_is_exact_and_uint16():
    camera = MockHamamatsu()
    camera.startAcquisition()
    camera.setPropertyValue('trigger_source', 2)

    camera.mockTrigger(3)
    frames, shape = camera.getFrames()
    drained, _ = camera.getFrames()

    assert len(frames) == 3
    assert len(drained) == 0
    assert shape == (2048, 2048)
    assert all(frame.dtype == np.uint16 for frame in frames)


def test_mock_hamamatsu_internal_trigger_mode_free_runs():
    camera = MockHamamatsu()
    camera.setPropertyValue('subarray_hsize', 64)
    camera.setPropertyValue('subarray_vsize', 64)
    camera.setPropertyValue('internal_frame_rate', 500)
    camera.startAcquisition()
    camera.setPropertyValue('trigger_source', 1)

    time.sleep(0.02)
    frames, shape = camera.getFrames()

    assert len(frames) > 0
    assert shape == (64, 64)
    assert all(frame.shape == (64, 64) for frame in frames)
    assert all(frame.dtype == np.uint16 for frame in frames)


def test_mock_hamamatsu_flush_clears_external_trigger_queue():
    camera = MockHamamatsu()
    camera.startAcquisition()
    camera.setPropertyValue('trigger_source', 2)

    camera.mockTrigger(2)
    camera.updateIndices()
    frames, _ = camera.getFrames()

    assert frames == []


def test_hamamatsu_manager_exposes_mock_trigger_protocol():
    detector_info = DetectorInfo(
        managerName='HamamatsuManager',
        analogChannel=None,
        digitalLine=None,
        managerProperties={
            'cameraListIndex': 'mock',
            'hamamatsu': {
                'trigger_source': 2,
                'subarray_hsize': 32,
                'subarray_vsize': 32,
            },
        },
        forAcquisition=True,
    )
    manager = HamamatsuManager(detector_info, 'Camera')
    manager.startAcquisition()

    try:
        manager.mockTrigger(2)
        frames = manager.getChunk()

        assert len(frames) == 2
        assert all(frame.shape == (32, 32) for frame in frames)
        assert manager.mockScanDone() is True
    finally:
        manager.stopAcquisition()


def test_simulated_nidaq_triggers_hamamatsu_manager_mock_frames():
    setup_info = _minimal_simulated_setup()
    nidaq = NidaqManager(setup_info)
    detector_info = DetectorInfo(
        managerName='HamamatsuManager',
        analogChannel=None,
        digitalLine=None,
        managerProperties={
            'cameraListIndex': 'mock',
            'hamamatsu': {
                'trigger_source': 2,
                'subarray_hsize': 64,
                'subarray_vsize': 64,
            },
        },
        forAcquisition=True,
    )
    manager = HamamatsuManager(detector_info, 'Camera', nidaqManager=nidaq)
    manager.startAcquisition()
    done = []
    nidaq.sigScanDone.connect(lambda: done.append(True))

    try:
        nidaq.runScan(
            {
                'scanSignalsDict': {},
                'TTLCycleSignalsDict': {
                    'Camera': np.array([0, 1, 1, 0, 1, 0], dtype=bool),
                },
            },
            {'img_dims': [2, 1], 'scan_samples_total': 10},
        )

        assert _wait_for(lambda: done)
        frames = manager.getChunk()
        assert len(frames) == 2
        assert all(frame.shape == (64, 64) for frame in frames)
        assert all(frame.dtype == np.uint16 for frame in frames)
    finally:
        manager.stopAcquisition()


def test_the_mock_free_runs_once_per_exposure_at_most_ten_a_second():
    """A real camera free-running at a 500 ms exposure frames twice a
    second; the mock framed ten times a second whatever the exposure, so a
    long exposure gave five times the frames, and the light, of the
    instrument (audit 2026-12-18). The mock keeps its 10 fps cap, and a
    change keeps the frames counted so far."""
    cam = MockHamamatsu()
    assert cam.getPropertyValue('internal_frame_rate')[0] == 10
    cam.setPropertyValue('exposure_time', 0.5)
    assert cam.properties['internal_frame_rate'] == 2.0
    assert cam.properties['internal_frame_interval'] == 0.5
    cam.mock_start_time = time.time_ns() - int(3e9)        # 3 s at 2 fps: 6 frames
    assert cam._mock_frame_number() == 6
    cam.setPropertyValue('exposure_time', 0.01)            # back to the cap
    assert cam.properties['internal_frame_rate'] == 10.0
    assert cam._mock_frame_number() == 6                    # still 6, not 30
