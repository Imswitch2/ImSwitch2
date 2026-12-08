"""ROI statistics panel for ImProcess."""

from __future__ import annotations

import numpy as np
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.guitools.viewer_tools import ViewerToolService
from imswitch.improcess.analysis.roi_stats import ROIStats, compute_roi_stats
from imswitch.improcess.analysis.roi_frame_adapter import world_to_data
from imswitch.imcommon.algorithms.layer_selection import active_image_layer
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.icons import improcessIcon
from imswitch.improcess.view.compact_buttons import iconButton
from .ResultsTableWidget import ResultsTableWidget

#: The shortest the mode drop-down may get, in characters ("Rectangle ROI").
MODE_COMBO_MIN_CHARS = 8


class ROIStatsWidget(QtWidgets.QWidget):
    """Compute basic statistics for the active image layer or a rectangle ROI."""

    sigResultPushed = QtCore.Signal(object, object)

    #: Stable owner key for the shared drawing tool. Not id(self), so a panel
    #: that is closed and reopened reclaims its own shapes.
    TOOL_OWNER = "improcess.roi-stats"

    def __init__(self, napariViewer, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._viewer = napariViewer
        self._toolService = ViewerToolService.for_viewer(napariViewer)
        # Register, do not acquire: taking the tool at construction time
        # means startup panels preempt each other before the user has
        # reached for anything.
        self._toolToken = self._toolService.register(self.TOOL_OWNER)
        self._current_stats = None

        self.modeCombo = QtWidgets.QComboBox()
        self.modeCombo.addItems(["Full image", "Rectangle ROI"])
        self.modeCombo.setToolTip(
            "Measure the whole image, or a rectangle you draw on it"
        )
        self.modeCombo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.modeCombo.setMinimumContentsLength(MODE_COMBO_MIN_CHARS)
        self.runButton = iconButton(
            instrumentIcon('refresh'), "Update", "Measure again with the current image and rectangle"
        )
        self.clearButton = iconButton(
            instrumentIcon('clear'), "Clear ROI", "Remove the rectangle drawn for this panel"
        )
        self.pushButton = iconButton(
            improcessIcon('append-table'),
            "Push to table",
            "Append these statistics as one row to the Results table",
        )

        self.table = ResultsTableWidget(show_filter=False, show_csv=False, show_copy=False)

        controls = QtWidgets.QHBoxLayout()
        controls.addWidget(self.modeCombo, 1)
        controls.addWidget(self.runButton)
        controls.addWidget(self.clearButton)
        controls.addWidget(self.pushButton)

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(controls)
        layout.addWidget(self.table)
        self.setLayout(layout)

        self.modeCombo.currentIndexChanged.connect(self._mode_changed)
        self.runButton.clicked.connect(self.update_stats)
        self.clearButton.clicked.connect(self._clear_roi)
        self.pushButton.clicked.connect(self._push_to_table)
        self._toolService.on_shapes_changed(self._toolToken, self.update_stats)
        try:
            # Through the broker so release() tears this down too; connecting
            # straight to the viewer left the callback firing after close.
            self._toolService.on_viewer_event(
                self._toolToken,
                self._viewer.dims.events.current_step,
                lambda _event=None: self.update_stats(),
            )
        except Exception:
            pass

        self._mode_changed()
        self._set_message("No statistics computed.")

    def setCurrentResult(self, result) -> None:
        """Recompute against the newly selected result.

        Same ROI, different pixels: statistics computed from the previous
        reconstruction are indistinguishable from fresh ones on screen.
        """
        self.update_stats()

    def update_stats(self) -> None:
        image = self._current_image_2d()
        if image is None:
            self._set_message("No image layer selected.")
            return

        try:
            roi = self._current_rectangle_roi() if self.modeCombo.currentText() == "Rectangle ROI" else None
            stats = compute_roi_stats(image, roi=roi)
        except Exception as exc:
            self._set_message(str(exc))
            return

        self._show_stats(stats)

    def _mode_changed(self) -> None:
        if self.modeCombo.currentText() == "Rectangle ROI":
            # Acquiring is what makes the next shape drawn ours.
            self._toolToken = self._toolService.acquire(self.TOOL_OWNER, "rectangle")
        elif self._toolService.is_active(self.TOOL_OWNER):
            # Only stand the tool down if it is still ours to stand down.
            self._toolService.set_mode(self._toolToken, "pan")
        self.update_stats()

    def _clear_roi(self) -> None:
        # Clears only this panel's shapes; the Profile panel's line survives.
        self._toolService.clear(self._toolToken)
        self.update_stats()

    def closeEvent(self, event):  # noqa: N802 - Qt naming
        """Give up the drawing tool and disconnect our viewer callbacks.

        There is no dock-close signal to hang teardown on, so without this the
        handlers this panel installed keep firing after it is gone.
        """
        try:
            self._toolService.release(self._toolToken)
        except Exception:
            pass
        super().closeEvent(event)

    def _push_to_table(self) -> None:
        if self._current_stats is None:
            return
        stats = self._current_stats
        record = {
            # Which result these numbers came from. The Results table is an
            # accumulating log, so rows pushed from two reconstructions are
            # otherwise indistinguishable apart from the values themselves.
            "source": self._source_name(),
            "kind": "roi-stats",
            "area_px": float(stats.area_pixels),
            "finite_px": float(stats.finite_pixels),
            "mean": float(stats.mean),
            "median": float(stats.median),
            "std": float(stats.std),
            "min": float(stats.minimum),
            "max": float(stats.maximum),
            "sum": float(stats.total),
        }
        columns = list(record.keys())
        self.sigResultPushed.emit(columns, [record])

    def _show_stats(self, stats: ROIStats) -> None:
        self._current_stats = stats
        rows = [
            {"Metric": "Area px", "Value": stats.area_pixels},
            {"Metric": "Finite px", "Value": stats.finite_pixels},
            {"Metric": "Mean", "Value": stats.mean},
            {"Metric": "Median", "Value": stats.median},
            {"Metric": "Std", "Value": stats.std},
            {"Metric": "Min", "Value": stats.minimum},
            {"Metric": "Max", "Value": stats.maximum},
            {"Metric": "Sum", "Value": stats.total},
        ]
        self.table.set_records(["Metric", "Value"], rows)

    def _set_message(self, message: str) -> None:
        self._current_stats = None
        self.table.set_records(["Metric", "Value"], [{"Metric": "Status", "Value": message}])

    def _current_rectangle_roi(self) -> tuple[int, int, int, int] | None:
        # Only this panel's shapes: a rectangle drawn for the Profile panel is
        # not ours to measure.
        for index, shape_type, _vertices in self._toolService.shapes(self._toolToken):
            if shape_type == "rectangle":
                r0, c0, r1, c1 = self._toolService.get_rectangle_bounds(index)
                # Bounds come from the Shapes layer in world coordinates.
                # Inverted through napari's own mapping rather than divided by
                # scale, which ignores translate and rotation.
                corners = self._world_to_pixels([(r0, c0), (r1, c1)])
                rows = sorted((corners[0][0], corners[1][0]))
                cols = sorted((corners[0][1], corners[1][1]))
                return (
                    int(round(rows[0])), int(round(rows[1])),
                    int(round(cols[0])), int(round(cols[1])),
                )
        return None

    def _world_to_pixels(self, points):
        """World coordinates → image pixel coordinates, via napari's mapping."""
        layer = self._active_image_layer()
        if layer is None:
            return [tuple(point) for point in points]
        try:
            return [tuple(world_to_data(layer, point)) for point in points]
        except Exception:
            return [tuple(point) for point in points]

    def _source_name(self) -> str:
        """Name of the layer the statistics were measured on."""
        layer = self._active_image_layer()
        return str(getattr(layer, "name", "") or "image")

    def _current_image_2d(self):
        layer = self._active_image_layer()
        if layer is None:
            return None
        # Slice before converting: a lazy stack read whole is not a plane.
        data = layer.data
        if not hasattr(data, "ndim"):
            data = np.asarray(data)
        if data.ndim < 2:
            return None
        if data.ndim == 2:
            return np.asarray(data)
        step = self._current_step(data.ndim)
        indexer = []
        for axis, size in enumerate(data.shape):
            if axis >= data.ndim - 2:
                indexer.append(slice(None))
            else:
                indexer.append(min(max(step[axis], 0), size - 1))
        return np.asarray(data[tuple(indexer)])

    def _current_step(self, ndim: int) -> tuple[int, ...]:
        try:
            step = tuple(int(v) for v in self._viewer.dims.current_step)
        except Exception:
            step = ()
        if len(step) < ndim:
            step = (*step, *(0 for _ in range(ndim - len(step))))
        return step

    def _active_image_layer(self):
        return active_image_layer(self._viewer)
