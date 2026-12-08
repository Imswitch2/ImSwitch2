"""Opening a Session scans its folder on a worker; the current one stays until the switch."""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import sip

from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController
from imswitch.improcess.model import processing_session as session_module
from imswitch.improcess.model.processing_session import SESSION_FILENAME
from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame


class _Signal:
    def connect(self, *_args):
        pass


class _Comm:
    def __getattr__(self, name):
        if name.startswith("sig"):
            return _Signal()
        raise AttributeError(name)

    def getAllResults(self):
        return []


def _raw(folder: Path, count: int = 3) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        with h5py.File(folder / f"scan{index}.h5", "w") as handle:
            handle.create_dataset("Camera", data=np.zeros((2, 4, 5), np.uint16))
    return folder


@pytest.fixture
def controller(qtbot):
    # Not qtbot.addWidget: pytest-qt deletes those before fixture teardown,
    # and the Session's metadata probes still render into the frame.
    frame = ProcessingSessionFrame()
    ctl = ProcessingSessionController(
        _Comm(), widget=frame, factory=None, moduleCommChannel=None,
        mainController=SimpleNamespace(_activeReconstructor=None, _currentDataObj=None),
    )
    yield ctl
    ctl.cancelOpeningSession()
    qtbot.waitUntil(lambda: ctl._openThread is None and ctl._acquisitionProbeThread is None,
                    timeout=10000)
    frame.deleteLater()


def _catalog(session):
    return sorted((ds.id, ds.label, ds.kind, ds.source_key, ds.scan_label, ds.decoded_bytes)
                  for ds in session.datasets)


def _gate_discovery(monkeypatch):
    """Hold every source open in the worker until the test releases the gate."""
    gate = threading.Event()
    opened = []
    real_open = session_module._open_raw_source

    def gated(path):
        opened.append(Path(path))
        assert gate.wait(10), "test never released the discovery gate"
        return real_open(path)

    monkeypatch.setattr(session_module, "_open_raw_source", gated)
    return gate, opened


def test_async_open_delivers_the_same_session_as_the_synchronous_open(qtbot, tmp_path, controller):
    raw = _raw(tmp_path / "raw")
    assert controller.openSession(raw, tmp_path / "sync_results")
    expected = _catalog(controller.session)
    # The open Session's metadata probes read the same files without SWMR;
    # discovery overlapping them would see those files as busy.
    qtbot.waitUntil(lambda: controller._acquisitionProbeThread is None, timeout=10000)

    opened = []
    assert controller.openSessionAsync(raw, tmp_path / "async_results",
                                       onOpened=lambda: opened.append(controller.session))
    qtbot.waitUntil(lambda: not controller.isOpeningSession(), timeout=10000)
    assert opened == [controller.session]
    assert controller.session.results_root == (tmp_path / "async_results").resolve()
    assert _catalog(controller.session) == expected
    assert (tmp_path / "async_results" / SESSION_FILENAME).is_file()


def test_async_open_keeps_the_current_session_until_the_candidate_is_ready(
    qtbot, tmp_path, monkeypatch, controller
):
    frame = controller._widget
    assert controller.openSession(_raw(tmp_path / "first"), tmp_path / "first_results")
    current = controller.session
    target = _raw(tmp_path / "second", count=4)
    gate, opened = _gate_discovery(monkeypatch)

    assert controller.openSessionAsync(target, tmp_path / "second_results")
    # Returned at once; the worker now waits inside the first source.
    qtbot.waitUntil(lambda: frame.openingProgress.maximum() == 4, timeout=5000)
    assert controller.isOpeningSession()
    assert not frame.openingRow.isHidden()
    assert controller.session is current
    # Re-entrancy: a second open is refused while one is scanning, both forms.
    assert not controller.openSessionAsync(target, tmp_path / "other_results")
    assert not controller.openSession(target, tmp_path / "other_results")
    assert "already opening" in frame.statusLabel.text().lower()
    # The candidate writes no manifest before it becomes the Session.
    assert not (tmp_path / "second_results" / SESSION_FILENAME).exists()

    gate.set()
    qtbot.waitUntil(lambda: not controller.isOpeningSession(), timeout=10000)
    assert controller.session is not current
    assert controller.session.raw_root == target.resolve()
    assert len(controller.session.datasets) == 4
    assert frame.openingRow.isHidden()
    assert (tmp_path / "second_results" / SESSION_FILENAME).is_file()


def test_a_failing_candidate_leaves_the_current_session(qtbot, tmp_path, controller):
    assert controller.openSession(_raw(tmp_path / "first"), tmp_path / "first_results")
    current = controller.session
    # A results folder that contains the raw folder is refused by the Session.
    bad_results = tmp_path / "outer"
    assert controller.openSessionAsync(_raw(bad_results / "raw"), bad_results)
    qtbot.waitUntil(lambda: not controller.isOpeningSession(), timeout=10000)
    assert controller.session is current
    assert "could not open session" in controller._widget.statusLabel.text().lower()


def test_closing_during_an_open_cancels_it_and_leaves_no_thread(
    qtbot, tmp_path, monkeypatch, controller
):
    assert controller.openSession(_raw(tmp_path / "first"), tmp_path / "first_results")
    current = controller.session
    gate, opened = _gate_discovery(monkeypatch)
    assert controller.openSessionAsync(_raw(tmp_path / "second", count=5), tmp_path / "r2")
    qtbot.waitUntil(lambda: len(opened) == 1, timeout=5000)
    thread = controller._openThread

    assert controller.closeEvent() is True
    assert not controller.shutdownComplete()      # the close barrier waits for the scan
    gate.set()
    qtbot.waitUntil(controller.shutdownComplete, timeout=10000)
    assert sip.isdeleted(thread) or thread.wait(5000)
    assert len(opened) == 1                       # stopped before the next source
    assert controller.session is current          # the candidate was discarded
    assert not (tmp_path / "r2" / SESSION_FILENAME).exists()
