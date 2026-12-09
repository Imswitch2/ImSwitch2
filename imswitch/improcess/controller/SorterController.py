"""Controller of the Sorter panel.

Holds the pass (a :class:`~imswitch.improcess.model.sorter.SortSession`),
shows each item through the reconstruction list -- selecting a result, or
moving the stack's slider -- and on Apply carries out the plan: results of
the removing category leave the list the way *Remove current* takes them
(after one confirmation for the batch), other categories are labelled, and
a stack's categories become new results. Nothing changes before Apply.
"""

from __future__ import annotations

from qtpy import QtWidgets

from imswitch.improcess.model.sorter import (
    MODE_RESULTS,
    MODE_STACK,
    SortSession,
    labelled_name,
    results_summary,
    sortable_axes,
    stack_summary,
)

from .basecontrollers import ImProcessWidgetController

#: Metadata key a labelled result records its category under.
CATEGORY_METADATA_KEY = "sort_category"


def _confirmRemoval(parent, count: int, total: int) -> bool:
    answer = QtWidgets.QMessageBox.question(
        parent,
        "Remove sorted results",
        f"Remove {count} of {total} results from the list?\n\n"
        "Only the list changes: files on disk are not touched. A result not "
        "saved yet is gone once removed.",
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        QtWidgets.QMessageBox.No,
    )
    return answer == QtWidgets.QMessageBox.Yes


class SorterController(ImProcessWidgetController):
    """Run a sorting pass over the results or the planes of the current stack."""

    def __init__(self, *args, reconstructionController, keyScope=(), confirm=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._recon = reconstructionController
        self._confirm = confirm or _confirmRemoval
        self._session: SortSession | None = None
        self._mode = MODE_RESULTS
        self._items: list = []          # (name, result) per item, results mode
        self._source = None             # the stack, stack mode
        self._axis = None
        self._axisLabel = ""
        self._firstRemoves = True

        self._widget.setKeyScope(list(keyScope), acceptsWindow=self._acceptsWindow)
        self._widget.sigStartRequested.connect(self.start)
        self._widget.sigApplyRequested.connect(self.apply)
        self._widget.sigCancelRequested.connect(self.cancel)
        self._widget.sigCategoryChosen.connect(self.decide)
        self._widget.sigBackRequested.connect(self.back)
        self._widget.sigModeChanged.connect(lambda _mode: self._refreshAxes())
        self._commChannel.sigCurrentResultChanged.connect(lambda _result: self._refreshAxes())
        self._refreshAxes()

    # -- state ----------------------------------------------------------------

    @property
    def session(self) -> SortSession | None:
        return self._session

    def _refreshAxes(self) -> None:
        if self._session is not None:
            return
        result = self._activeResult()
        choices = []
        data = getattr(result, "data", None)
        if data is not None and hasattr(data, "shape"):
            choices = sortable_axes(data.shape, getattr(result, "axis_labels", None))
        self._widget.setAxisChoices(choices)

    def _activeResult(self):
        try:
            return self._recon.getActiveResult()
        except Exception:
            return None

    # -- the pass -------------------------------------------------------------

    def start(self) -> None:
        settings = self._widget.settings()
        self._mode = settings["mode"]
        self._firstRemoves = bool(settings["first_removes"])
        try:
            if self._mode == MODE_STACK:
                count = self._startStack(settings["axis"])
            else:
                count = self._startResults()
            self._session = SortSession(count, settings["names"])
        except ValueError as exc:
            self._session = None
            self._widget.setSummary(str(exc))
            return
        self._widget.setSummary("")
        self._widget.setRunning(True)
        self._show()

    def _startResults(self) -> int:
        self._items = [(str(name), result) for name, result in self._recon.getAllResults()]
        if not self._items:
            raise ValueError("The list holds no results to sort.")
        return len(self._items)

    def _startStack(self, axis) -> int:
        result = self._activeResult()
        data = getattr(result, "data", None)
        if result is None or data is None or not hasattr(data, "shape"):
            raise ValueError("Select a stack to sort its planes.")
        choices = dict(sortable_axes(data.shape, getattr(result, "axis_labels", None)))
        if not choices:
            raise ValueError(f"{getattr(result, 'name', 'This result')} has no stack axis to sort.")
        axis = axis if axis in choices else next(iter(choices))
        self._source, self._axis, self._axisLabel = result, int(axis), choices[axis]
        return int(data.shape[self._axis])

    def _acceptsWindow(self, window) -> bool:
        """A separate image window takes the sorting keys when it shows the
        data being sorted: the stack, or one of the results of the pass."""
        result = getattr(window, "result", None)
        if self._session is None or result is None:
            return False
        if self._mode == MODE_STACK:
            return result is self._source
        return any(result is item for _name, item in self._items)

    def decide(self, category: int) -> None:
        if self._session is None or self._session.finished:
            return
        self._session.decide(category)
        self._show()

    def back(self) -> None:
        if self._session is not None and self._session.back():
            self._widget.setAwaitingApply(False)
            self._show()

    def cancel(self) -> None:
        if self._session is None:
            return
        self._end()
        self._widget.setSummary("Cancelled: nothing was changed.")

    def _end(self) -> None:
        self._session = None
        self._items = []
        self._source = None
        self._widget.setRunning(False)
        self._refreshAxes()

    def _show(self) -> None:
        session = self._session
        if session.finished:
            self._widget.showProgress(
                f"{session.count} / {session.count}",
                "All sorted — Apply (Enter), or Back to change.",
                session.counts_text(),
            )
            self._widget.setAwaitingApply(True)
            return
        index = session.current
        if self._mode == MODE_STACK:
            if self._activeResult() is not self._source:
                self._recon.selectResult(self._source)
            self._recon.showPlane(self._axisLabel, index)
            item = f"{self._axisLabel} {index}"
        else:
            name, result = self._items[index]
            self._recon.selectResult(result)
            item = name
        self._widget.showProgress(
            session.progress_text(), item, session.counts_text(), session.decisions[index]
        )

    # -- apply ----------------------------------------------------------------

    def apply(self) -> None:
        session = self._session
        if session is None:
            return
        if self._mode == MODE_STACK:
            summary = self._applyStack(session)
        else:
            summary = self._applyResults(session)
            if summary is None:  # the removal was not confirmed: nothing changes
                self._show()
                return
        self._end()
        self._widget.setSummary(summary)

    def _applyResults(self, session: SortSession):
        plan = session.results_plan(self._firstRemoves)
        if plan.remove and not self._confirm(self._widget, len(plan.remove), session.count):
            return None
        for index, category in plan.label.items():
            name, result = self._items[index]
            metadata = getattr(result, "metadata", None)
            if isinstance(metadata, dict):
                metadata[CATEGORY_METADATA_KEY] = category
            self._recon.relabelResult(result, labelled_name(name, category))
        if plan.remove:
            self._recon.removeResults([self._items[index][1] for index in plan.remove])
        return results_summary(plan, session.count)

    def _applyStack(self, session: SortSession) -> str:
        from imswitch.improcess.processors.stack_subset.processor import planes_result

        source = self._source
        plan = session.stack_plan(self._firstRemoves, str(getattr(source, "name", "")))
        produced = []
        for substack in plan.substacks:
            try:
                produced.append(planes_result(
                    source, self._axis, substack.planes,
                    name=substack.name, operation="sorter",
                    metadata={CATEGORY_METADATA_KEY: session.categories[substack.category]},
                ))
            except Exception as exc:
                self._logger.exception("Could not make the substack %s", substack.name)
                return f"Could not make {substack.name}: {exc}"
        for result in produced:
            self._commChannel.sigResultProduced.emit(result, result.name)
        if produced:
            self._commChannel.sigCurrentResultChanged.emit(produced[-1])
        return stack_summary(plan, session.count, self._axisLabel)


__all__ = ["CATEGORY_METADATA_KEY", "SorterController"]
