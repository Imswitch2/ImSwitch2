"""One detached, cancellable Session discovery operation.

No Qt objects or live Session references cross into this worker. The GUI polls
its latest progress and terminal outcome; only the GUI owner can publish it.
"""
from concurrent.futures import Future
from pathlib import Path
from threading import Event, Lock, Thread

from imswitch.improcess.model.processing_session import ProcessingSession
from imswitch.improcess.model.session_watch_snapshot import (
    capture_session_watch_snapshot, watch_reconcile_index,
)


class ReconciliationCancelled(Exception):
    pass


class SessionReconcileTask:
    def __init__(self, raw_root, results_root, *, monitor_candidate=None):
        self._roots = raw_root, results_root
        self._monitor_candidate = monitor_candidate
        self.monitor_baseline = None
        self.monitor_changed = False
        self.monitor_index = None
        self._cancel = Event()
        self._lock = Lock()
        self._progress = ("Enumerating recordings", 0, None)
        self._future = Future()
        # A blocked network filesystem call cannot be interrupted. In normal
        # shutdown the controller cooperatively cancels and waits via its
        # shutdown barrier. A non-daemon thread also prevents Python teardown
        # from racing a native HDF5 read if the shutdown barrier times out.
        self._thread = Thread(target=self._run, name="SessionReconciliation", daemon=False)

    def start(self):
        self._thread.start()

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    @property
    def progress(self):
        with self._lock:
            return self._progress

    def done(self):
        return self._future.done() and not self._thread.is_alive()

    def result(self):
        return self._future.result()

    def _report(self, stage, completed, total):
        if self.cancelled:
            raise ReconciliationCancelled()
        with self._lock:
            self._progress = (stage, completed, total)

    def _run(self):
        try:
            self._report("Enumerating recordings", 0, None)
            raw, results = self._roots
            raw = Path(raw).expanduser()
            if not raw.is_dir():
                raise FileNotFoundError(f"Raw-data folder does not exist: {raw}")
            candidate = self._monitor_candidate
            if candidate is None:
                candidate = ProcessingSession(raw, results)
                candidate.reconcile_all(save_manifest=False, on_progress=self._report)
            else:
                # Record arrivals BEFORE catch-up. Do not seed from the later
                # catalog: it can contain recordings created during catch-up.
                checkpoint = lambda: self._report("Establishing Monitor baseline", 0, None)
                checkpoint()
                self.monitor_baseline = capture_session_watch_snapshot(
                    candidate.raw_root, candidate.results_root,
                    known=candidate._known_folder_boundaries(), checkpoint=checkpoint,
                )
                self.monitor_changed = candidate.reconcile_since_refresh(
                    save_manifest=False, on_progress=self._report,
                )
                self.monitor_index = watch_reconcile_index(
                    candidate, checkpoint=lambda: self._report("Indexing Monitor entries", 0, None),
                )
            self._report("Finalizing catalog", 1, 1)
        except BaseException as exc:
            # Always deliver a terminal outcome, including unexpected thread
            # exits, without raising SystemExit/KeyboardInterrupt in the GUI.
            self._future.set_exception(exc if isinstance(exc, Exception) else RuntimeError(str(exc)))
        else:
            self._future.set_result(candidate)
