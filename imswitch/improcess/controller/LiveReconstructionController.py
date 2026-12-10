"""Generic live reconstruction controller: drives LiveSource + any Reconstructor."""

from qtpy import QtCore

from imswitch.imcommon.model.logging import initLogger
from imswitch.improcess.live.buffer import RawDataBuffer
from imswitch.improcess.live.workers import LiveProcessWorker, LiveStreamWorker
from imswitch.improcess.live.batch_session import StackBatchSession
from imswitch.improcess.model.processing_config import (
    live_stall_timeout_s,
    live_viewer_update_interval_s,
    load_processing_config,
)
from imswitch.improcess.reconstructors.base import StreamInit


class LiveReconstructionController(QtCore.QObject):
    """
    Controller for live reconstruction that works with any Reconstructor.

    A ``StreamingReconstructor`` supplies its own session, which consumes
    frames as they arrive. Any other reconstructor is driven through a
    :class:`~imswitch.improcess.live.StackBatchSession`, which reconstructs
    once per complete stack; the workers, buffer, cadence and provenance are
    the same either way.
    """

    sigFinished = QtCore.Signal()
    sigFinalResult = QtCore.Signal(object)
    sigPausedChanged = QtCore.Signal(bool)
    sigTimepointProgress = QtCore.Signal(int)  # completed timepoints, 1-based
    # Emitted on the GUI thread, received on the process thread: a queued
    # marker that lands behind every frame already posted (see stop()).
    sigRequestDrain = QtCore.Signal()

    def __init__(self, comm_channel):
        super().__init__()
        self._commChannel = comm_channel
        self._logger = initLogger(self, tryInheritParent=False)
        self._processing_config = load_processing_config(self._logger)
        self._viewer_update_interval_s = live_viewer_update_interval_s(
            self._processing_config
        )
        # Upper bound on how long a graceful stop waits for the timepoint in
        # flight before giving up and tearing down anyway.
        self._drain_timeout_ms = 30_000

        self._reconstructor = None
        self._source = None
        self._source_arg = None
        self._source_dataset_name = None
        self._params = {}
        self._run_name = None

        self._stream_thread = None
        self._process_thread = None
        self._stream_worker = None
        self._process_worker = None
        self._session = None
        self._raw_buffer = None
        self._frames_per_stack = None

        self._stack_info = None
        self._is_streaming = False
        self._running = False
        self._finishing = False
        self._stopping = False
        self._notify_on_stop = False
        self._finish_emit_finished = True
        self._shutdown_warning_pending = False
        self._pause_requested = False
        self._paused = False
        self._allow_legacy_live_session = False

    @property
    def is_running(self) -> bool:
        """Whether a live reconstruction is in progress."""
        return bool(self._running)

    def start(
        self,
        reconstructor,
        source,
        params: dict | None = None,
        source_arg=None,
        name: str | None = None,
        source_dataset_name: str | None = None,
        allow_legacy_live_session: bool = False,
    ) -> bool:
        """
        Start live reconstruction with the given reconstructor and source.

        Args:
            reconstructor: A Reconstructor or StreamingReconstructor instance.
            source: A LiveSource instance (not yet opened).
            params: Reconstruction parameters dict.
            source_arg: Path or handle passed to ``source.open(...)`` — e.g. the
                Zarr/HDF5 recording path for ZarrLiveSource/Hdf5LiveSource.
                ``None`` for sources pre-configured with their target.
            name: Display name for this run's result, and therefore for the
                viewer entry it creates. A queue driver passes the job's name
                (e.g. the timelapse folder) so each job lands in its own data
                object instead of every run sharing one. Falls back to the
                source's ``name`` attribute, then to ``"live"``.
            source_dataset_name: Logical dataset identity recorded in provenance.
                Lapse sources use the synthetic ``"time-lapse"`` identity so
                Session can associate the persisted result with the whole logical
                acquisition rather than one detector payload inside ``scan0``.
            allow_legacy_live_session: The caller asks for the reconstructor's
                ``make_legacy_live_session()`` by name, also for a unified
                parameter set. Without it such a set is refused here rather
                than run by an algorithm the caller did not choose. The
                ImControl Live reconstruction panel passes ``True``: it has no
                generalized Session executor and offers this session as such.

        Returns:
            ``True`` if the worker threads were started. For the streaming path
            this is always ``True`` — the source is opened (with bounded retry)
            on the worker thread, so a recording discovered before its data
            array exists is waited on, not skipped; ``sigFinished`` fires when
            the stack completes (or if startup ultimately fails, so a queue
            driver still advances). ``False`` only when the streaming path
            fails to open the source synchronously.
        """
        if self._running:
            self._logger.warning("Live reconstruction already running, stopping first")
            self.stop(graceful=False)
            # Teardown is intentionally asynchronous: never overwrite the only
            # references to QThreads that have not actually emitted finished yet.
            if self._running:
                self._logger.warning(
                    "Previous live reconstruction is still stopping; start rejected"
                )
                return False

        self._reconstructor = reconstructor
        self._source = source
        self._source_arg = source_arg
        self._source_dataset_name = source_dataset_name
        self._params = params or {}
        self._run_name = name
        self._allow_legacy_live_session = bool(allow_legacy_live_session)
        self._stack_info = None
        self._finishing = False
        self._pause_requested = False
        self._paused = False

        self._is_streaming = True
        started = self._start_streaming_path()

        if not started:
            self._reset_workers()
            return False

        self._running = True
        return True

    def _make_session(self):
        """The reconstructor's own session, or a stack-batch adapter around it.

        Read off the reconstructor, so the branch costs no I/O -- the
        streaming path opens the source lazily on its worker thread.
        """
        if getattr(self._reconstructor, "supports_streaming", False):
            return self._reconstructor.make_session()
        self._logger.info(
            f"{getattr(self._reconstructor, 'name', type(self._reconstructor).__name__)} "
            f"does not stream; reconstructing once per complete stack"
        )
        return StackBatchSession(self._reconstructor)

    def _effective_stall_timeout(self) -> float | None:
        """Compute the effective stall timeout for the current source.
        
        When the source has ``idles_between_stacks == True`` (single-file lapse
        sources that present multiple timepoints through one long-lived stream)
        and the config key was not explicitly set, return None to disable the
        watchdog (avoid false triggers on slow timelapses). An explicitly
        configured value applies everywhere.
        """
        timeout, was_explicit = live_stall_timeout_s(self._processing_config)
        if not was_explicit and getattr(self._source, "idles_between_stacks", False):
            return None
        return timeout

    def _reset_workers(self) -> None:
        """Drop worker/thread references after a failed or finished startup."""
        self._stream_thread = None
        self._process_thread = None
        self._stream_worker = None
        self._process_worker = None
        self._session = None
        self._raw_buffer = None
        self._frames_per_stack = None
        self._finishing = False
        self._stopping = False
        self._notify_on_stop = False
        self._finish_emit_finished = True
        self._shutdown_warning_pending = False
        self._pause_requested = False
        if self._paused:
            self._paused = False
            self.sigPausedChanged.emit(False)

    @property
    def is_paused(self) -> bool:
        return bool(self._paused or self._pause_requested)

    def pause(self) -> bool:
        """Pause processing at the next timepoint boundary.

        Acquisition may continue writing to disk. Already-prefetched frames stay
        bounded by the raw buffer; the process worker stops before the next
        timepoint and the stream worker's stall watchdog is suspended while the
        pause is intentional.
        """
        if not self._running or self._finishing or self._stopping:
            return False
        self._pause_requested = True
        worker = self._process_worker
        if worker is not None:
            worker.request_pause()
        stream = self._stream_worker
        if stream is not None:
            stream.set_consumer_paused(True)
        if not self._paused:
            self._paused = True
            self.sigPausedChanged.emit(True)
        return True

    def resume(self) -> bool:
        """Resume a live run paused at a timepoint boundary."""
        if not self._running or not self.is_paused:
            return False
        self._pause_requested = False
        worker = self._process_worker
        if worker is not None:
            worker.resume_processing()
        stream = self._stream_worker
        if stream is not None:
            stream.set_consumer_paused(False)
        if self._paused:
            self._paused = False
            self.sigPausedChanged.emit(False)
        return True

    def stop(self, *, graceful: bool = True, notify_finished: bool = False) -> None:
        """Stop live reconstruction and clean up threads.

        Args:
            notify_finished: Emit ``sigFinished`` once teardown completes, as a
                normal end-of-run would. A queue driver skipping the current job
                needs this: a graceful stop returns immediately and tears down
                later, so the driver must not free its slot until the run is
                really gone -- otherwise the next ``start()`` would force-kill
                the run that is still draining, losing the very timepoint the
                graceful stop was preserving. Leave ``False`` when the caller is
                shutting the whole mode down and no queue should advance.
            graceful: Let the timepoint in flight finish first. The frames for
                it are normally already queued on the process thread (the stream
                worker blocks on the frame gate once it has dispatched
                a whole stack), so this just drains that queue instead of
                killing the thread mid-timepoint and leaving the viewer with a
                half-reconstructed last timepoint. Teardown then happens
                asynchronously, so the UI never blocks waiting for it.
                ``False`` tears down immediately -- used when a new run has to
                start and cannot wait.
        """
        if not self._running or self._stopping:
            return

        self._notify_on_stop = notify_finished
        if self.is_paused:
            graceful = False

        # Draining only means something while the process thread is alive to
        # run the marker; without this the watchdog would stall the teardown for
        # its full timeout on an already-finished run.
        can_drain = (
            graceful
            and not self._finishing
            and self._process_worker is not None
            and self._process_thread is not None
            and self._process_thread.isRunning()
        )
        if can_drain:
            self._logger.debug("Stopping after the current timepoint")
            self._begin_graceful_stop()
            return

        self._logger.debug("Stopping live reconstruction")
        self._finish_run(emit_finished=notify_finished)

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Tear the run down now and wait for it, for application close only.

        ``stop()`` returns before the worker threads have ended and reports
        the end through ``sigFinished``, which needs an event loop that a
        closing application no longer runs. This is the one blocking
        counterpart: it cancels a drain in progress, asks both threads to
        end, waits for them for at most ``timeout_ms`` in total (``wait``
        releases the GIL) and completes the teardown in the calling thread.
        ``sigFinished`` is not emitted.

        Returns:
            ``True`` when nothing is running any more. ``False`` when a
            thread outlived the wait: its references stay owned, exactly as
            after ``stop()``, and the teardown completes on the thread's
            ``finished`` signal if an event loop still delivers it.
        """
        if not self._running:
            return True
        self._notify_on_stop = False
        self._stopping = False
        if self._finishing:
            self._finish_emit_finished = False
        else:
            self._finish_run(emit_finished=False)
        if not self._running:
            return True
        deadline = QtCore.QDeadlineTimer(max(0, int(timeout_ms)))
        for thread in (self._stream_thread, self._process_thread):
            if thread is not None and thread.isRunning():
                thread.wait(max(0, int(deadline.remainingTime())))
        if self._workers_stopped():
            self._complete_finish_run()
        return not self._running

    def _begin_graceful_stop(self) -> None:
        """Stop feeding frames, drain the timepoint in flight, then tear down.

        Ordering is what makes this work: the stream worker is stopped *first*,
        so it posts no further frames, and only then is the drain marker posted.
        Qt processes a thread's queued calls in post order, so the marker runs
        after every frame already queued -- the remainder of the current
        timepoint. ``sigDrained`` then triggers the real teardown.

        A watchdog covers the case where the process thread never gets there
        (wedged in a long push, or already gone), so a stop can never hang.
        """
        self._stopping = True
        if self._stream_worker is not None:
            self._stream_worker.stop()

        self._process_worker.sigDrained.connect(self._on_drained)
        self.sigRequestDrain.connect(self._process_worker.finish_pending)
        self.sigRequestDrain.emit()

        QtCore.QTimer.singleShot(self._drain_timeout_ms, self._on_drain_timeout)

    @QtCore.Slot()
    def _on_drained(self) -> None:
        """The in-flight timepoint finished -- now tear the run down."""
        self._stopping = False
        self._finish_run(emit_finished=self._notify_on_stop)

    @QtCore.Slot()
    def _on_drain_timeout(self) -> None:
        """Watchdog: tear down anyway if the drain never reported back."""
        if not self._stopping:
            return
        self._logger.warning(
            f"Timepoint did not finish within {self._drain_timeout_ms / 1000:.0f}s; "
            f"stopping with a partial timepoint"
        )
        self._stopping = False
        self._finish_run(emit_finished=self._notify_on_stop)

    def _shutdown_workers(self) -> None:
        """Request worker shutdown without blocking the GUI thread.

        QThread.quit() is asynchronous. The old implementation waited up to two
        seconds per thread on the GUI thread and then cleared the references even
        if a thread was still running. That could both freeze the UI and trigger
        ``QThread: Destroyed while thread is still running``. References now stay
        owned until the real ``QThread.finished`` signals arrive.
        """
        if self._stream_worker:
            self._stream_worker.stop()

        for thread in (self._stream_thread, self._process_thread):
            if thread and thread.isRunning():
                thread.requestInterruption()
                thread.quit()

    def _workers_stopped(self) -> bool:
        return all(
            thread is None or not thread.isRunning()
            for thread in (self._stream_thread, self._process_thread)
        )

    @QtCore.Slot()
    def _worker_thread_finished(self) -> None:
        if self._finishing and self._workers_stopped():
            self._complete_finish_run()

    @QtCore.Slot()
    def _warn_shutdown_pending(self) -> None:
        if not self._finishing or self._workers_stopped():
            return
        if self._shutdown_warning_pending:
            return
        self._shutdown_warning_pending = True
        running = []
        if self._stream_thread is not None and self._stream_thread.isRunning():
            running.append("stream")
        if self._process_thread is not None and self._process_thread.isRunning():
            running.append("process")
        self._logger.warning(
            "Live reconstruction thread shutdown is still pending: "
            + ", ".join(running)
        )

    def _complete_finish_run(self) -> None:
        """Release live resources only after both QThreads really stopped."""
        if not self._finishing or not self._workers_stopped():
            return

        emit_finished = bool(self._finish_emit_finished)
        stopped_threads = (self._stream_thread, self._process_thread)
        # isRunning() is already False while a thread is still in QThread's
        # finish code. Releasing the last reference to it then runs ~QThread,
        # which waits for that code while PyQt5 holds the GIL, and the finish
        # code can need the GIL (deleting Python objects): a GUI deadlock no
        # Python timeout can break. wait() releases the GIL and returns as soon
        # as the finish code ends.
        for thread in stopped_threads:
            if thread is not None:
                thread.wait()
        try:
            if (
                self._is_streaming
                and self._session is not None
                and hasattr(self._session, 'close')
            ):
                self._session.close()
            if self._source:
                self._source.close()
        finally:
            self._running = False
            self._stack_info = None
            self._source = None
            self._source_arg = None
            self._source_dataset_name = None
            self._reset_workers()
            for thread in stopped_threads:
                deleter = getattr(thread, "deleteLater", None)
                if callable(deleter):
                    deleter()

        if emit_finished:
            self.sigFinished.emit()

    def _finish_run(
        self,
        result=None,
        *,
        emit_result: bool = False,
        emit_finished: bool = True,
    ) -> None:
        """Complete or cancel the current run after all worker threads are stopped."""
        if self._finishing:
            return

        self._finishing = True
        self._finish_emit_finished = bool(emit_finished)
        self._shutdown_warning_pending = False

        if emit_result and result is not None:
            # Queue completion and Session persistence are separate:
            # sigFinalResult is the queue-controller callback, while the
            # communication-channel signal is the semantic result lifecycle.
            self.sigFinalResult.emit(result)
            if self._is_streaming:
                # The streaming run already owns a viewer entry, created on
                # its first result and updated ever since. Publishing on
                # sigResultProduced here would append a *second* entry for
                # the same job, so deliver the final snapshot down the same
                # live path and let it update that entry in place.
                self._commChannel.sigLiveResultUpdated.emit(result)
            else:
                self._commChannel.sigResultProduced.emit(
                    result, self._run_name or "Live Reconstruction"
                )
            finalized = getattr(self._commChannel, "sigResultFinalized", None)
            if finalized is not None:
                finalized.emit(
                    result,
                    self._run_name or getattr(result, "name", "Live Reconstruction"),
                )

        self._shutdown_workers()
        if self._workers_stopped():
            self._complete_finish_run()
        else:
            # Diagnostic only: never time out by dropping live QThread refs.
            QtCore.QTimer.singleShot(2000, self._warn_shutdown_pending)

    def _start_streaming_path(self) -> bool:
        """Start the streaming path.

        The stream worker opens the source (with bounded retry) and collects the
        first stack ON ITS THREAD, then emits ``sigInitStackReady``; the session
        is begun in ``_on_init_stack_ready`` and the worker is resumed to stream
        the remainder. Always returns ``True`` — startup waiting/failure is
        handled asynchronously (a ``sigFinished`` still fires on failure so a
        queue driver advances).
        """
        self._logger.debug("Starting streaming reconstruction path")

        # The historical live controller predates the unified Gaussian Fast
        # contract and still uses legacy frame-by-frame output conventions.
        # Preserve that explicit compatibility route for old parameter sets,
        # but never silently substitute it for a requested unified preset.
        legacy_factory = getattr(self._reconstructor, "make_legacy_live_session", None)
        if callable(legacy_factory):
            if (
                not self._allow_legacy_live_session
                and "preset" in self._params
                and "reconstruction_method" not in self._params
            ):
                self._logger.error(
                    "Unified MoNaLISA Fast requires the generalized Session Live "
                    "executor; the legacy direct-live controller cannot run it"
                )
                return False
            self._session = legacy_factory()
        else:
            self._session = self._make_session()

        # The process worker is built later, in _on_init_stack_ready, once the
        # stack shape is known (it needs the RawDataBuffer + frames_per_stack, both
        # derived from the StackInfo the stream worker produces on open).
        self._stream_thread = QtCore.QThread()
        self._stream_thread.finished.connect(self._worker_thread_finished)
        self._stream_worker = LiveStreamWorker(
            self._source,
            source_arg=self._source_arg,
            do_open=True,
            stall_timeout_s=self._effective_stall_timeout(),
        )
        self._stream_worker.moveToThread(self._stream_thread)
        self._stream_worker.sigOpened.connect(self._on_opened)
        self._stream_worker.sigInitStackReady.connect(self._on_init_stack_ready)
        self._stream_worker.sigFailed.connect(self._on_stream_failed)
        self._stream_worker.sigStalled.connect(self._on_stalled)

        self._stream_thread.started.connect(self._stream_worker.run)
        self._stream_thread.start()
        return True

    @QtCore.Slot(object)
    def _on_opened(self, stack_info) -> None:
        """Record the stack metadata and allocate the shared raw buffer."""
        # A queued delivery can arrive after the run was torn down (Live switched
        # off straight after it was switched on): the workers are gone by then.
        if self._finishing or self._stream_worker is None:
            return

        self._stack_info = stack_info
        self._frames_per_stack = self._stream_worker.frames_per_stack

        try:
            # Sized for this job: a whole timepoint must fit, with a floor so
            # a recording whose timepoint is one frame does not end up with a
            # one-slot buffer and lock-step producer/consumer.
            self._raw_buffer = RawDataBuffer.for_job(
                self._frames_per_stack,
                stack_info.frame_shape,
                stack_info.dtype,
            )
        except ValueError as e:
            self._logger.error(f"Cannot allocate raw buffer: {e}")
            self._finish_without_result()
            return

        self._logger.info(
            f"Live stream metadata: frames_per_stack={self._frames_per_stack}, "
            f"planned_timepoints={getattr(stack_info, 'planned_timepoints', None)}, "
            f"expected_frames={getattr(stack_info, 'expected_frames', None)}"
        )
        self._logger.info(
            f"Allocated RawDataBuffer: {self._raw_buffer.capacity} x "
            f"{tuple(stack_info.frame_shape)} ({self._raw_buffer.nbytes / 1e6:.1f} MB)"
        )

    @QtCore.Slot(object)
    def _on_init_stack_ready(self, init_data) -> None:
        """Begin the session, build the process worker, then resume streaming.

        Runs on the controller thread (queued from the worker). The expensive
        WAITING already happened off the UI thread; ``begin()`` itself is a
        one-time localize/allocate step.
        """
        if self._finishing or self._stream_worker is None:
            return          # the run was torn down while this was queued
        stack_info = self._stack_info
        init_obj = StreamInit(
            name=self._run_name or getattr(self._source, "name", "live"),
            dataset_name=(
                self._source_dataset_name
                or ((stack_info.detector_name if stack_info else None) or "detector")
            ),
            data=init_data,
            attrs=stack_info.attrs if stack_info else {},
            source_path=(str(self._source_arg) if self._source_arg is not None else None),
            stack_info=stack_info,
        )
        # Build the process worker now that the ring + frames_per_stack exist.
        # session.begin() runs ON the process thread (it can be seconds of
        # localization for real data) -- wired to the thread's `started` signal.
        self._process_thread = QtCore.QThread()
        self._process_thread.finished.connect(self._worker_thread_finished)
        self._process_worker = LiveProcessWorker(
            self._session,
            self._raw_buffer,
            self._stream_worker.frame_gate,
            self._frames_per_stack,
            viewer_update_interval_s=self._viewer_update_interval_s,
        )
        self._process_worker.set_init(init_obj, self._params)
        if self._pause_requested:
            self._process_worker.request_pause()
            self._stream_worker.set_consumer_paused(True)
        # Provenance for every snapshot and the final result: what was
        # reconstructed, with which settings, from which stream. The first
        # stack is consumed by begin() and never arrives as a frame; it counts
        # towards the committed frames all the same.
        init_shape = getattr(init_data, "shape", None)
        self._process_worker.setProvenance(
            self._reconstructor, self._params, init_obj,
            expected_frames=getattr(stack_info, "expected_frames", None),
            initial_frames=int(init_shape[0]) if init_shape else 0,
        )
        self._process_worker.moveToThread(self._process_thread)
        self._process_worker.sigResultUpdated.connect(self._on_result_updated)
        self._process_worker.sigTimepointUpdated.connect(self._on_timepoint_updated)
        self._process_worker.sigStackFinished.connect(self._on_stack_finished)
        self._process_worker.sigSessionBegun.connect(self._on_session_begun)
        self._process_worker.sigTimepointDone.connect(self._on_timepoint_done)
        self._process_worker.sigFailed.connect(self._on_process_failed)
        self._process_thread.started.connect(self._process_worker.begin_session)
        self._process_thread.start()

    @QtCore.Slot(object)
    def _on_session_begun(self, plan) -> None:
        """Session is ready (off-thread) -- wire the stream->process hot path."""
        if self._finishing or self._stream_worker is None or self._process_worker is None:
            return          # the run was torn down while this was queued
        self._logger.debug(
            f"Session initialized with output shape {getattr(plan, 'out_shape', '?')}"
        )
        self._announce_pattern()
        # A stall is forwarded so the final record says "stalled", not
        # "complete".
        self._stream_worker.sigStalled.connect(self._process_worker.markStalled)
        # begin() consumed stack 0, so tell the gate those frames are done --
        # otherwise the producer waits for a consumer that will never report
        # them. Then release the stream worker.
        self._stream_worker.sigFramesReady.connect(self._process_worker.process_chunk)
        self._stream_worker.sigStackComplete.connect(self._process_worker.finalize)
        self._stream_worker.frame_gate.consumed_through(self._frames_per_stack - 1)
        self._stream_worker.resume(self._raw_buffer)

    def _announce_pattern(self) -> None:
        """Tell the widgets which grid a MoNaLISA session localized (if it did)."""
        pattern = getattr(self._session, 'pattern_params', None)
        if not pattern:
            return
        payload = dict(pattern)
        payload['source'] = getattr(self._session, 'pattern_source', None) or 'auto'
        self._commChannel.sigLivePatternLocalized.emit(payload)

    @QtCore.Slot(str)
    def _on_stream_failed(self, message: str) -> None:
        """Startup ultimately failed (store never became readable)."""
        self._logger.warning(f"Live stream did not start: {message}")
        self._finish_without_result()

    @QtCore.Slot(str)
    def _on_process_failed(self, message: str) -> None:
        """Streaming session processing/finalization failed."""
        self._logger.warning(f"Live stream processing failed: {message}")
        self._finish_without_result()

    @QtCore.Slot(float)
    def _on_stalled(self, seconds_waited: float) -> None:
        """Writer appears to have crashed (no progress and no completion marker).
        
        The worker has already emitted sigStackComplete to finalize with partial
        data, so just log the event here. The partial result flows through the
        normal completion path.
        """
        self._logger.warning(
            f"Live stream stalled for {seconds_waited:.0f}s; "
            f"finalizing with partial data"
        )

    def _finish_without_result(self) -> None:
        """Signal completion without a result so a queue driver advances."""
        self._finish_run()

    @QtCore.Slot(int)
    def _on_timepoint_done(self, timepoint: int) -> None:
        """Relay completion to the viewer and queue-progress consumers."""
        self._commChannel.sigLiveTimepointDone.emit(timepoint)
        self.sigTimepointProgress.emit(int(timepoint) + 1)

    @QtCore.Slot(object)
    def _on_result_updated(self, result) -> None:
        """Emit live result update to the comm channel."""
        self._commChannel.sigLiveResultUpdated.emit(result)

    @QtCore.Slot(int, object)
    def _on_timepoint_updated(self, index: int, plane) -> None:
        """Relay one reconstructed timepoint plane to the viewer."""
        self._commChannel.sigLiveTimepointUpdated.emit(index, plane)

    @QtCore.Slot(object)
    def _on_stack_finished(self, result) -> None:
        """Emit final result to the comm channel."""
        self._finish_run(result, emit_result=True)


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
