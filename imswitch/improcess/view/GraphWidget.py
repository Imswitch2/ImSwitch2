"""Generic graph panel for ImProcess results."""

import os

import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model.errortext import describeError
from imswitch.improcess.model import PlotPayload, PlotSeries
from imswitch.improcess.model.plotting import (
    build_graph_delta_x_record,
    payload_summary_records,
)
from imswitch.improcess.view.compact_buttons import iconButton, textToolButton


#: A PNG export is this many times the plot's size on screen.
PNG_EXPORT_SCALE = 2

#: Gap between the tool buttons, in pixels.
BUTTON_ROW_SPACING = 2

#: Colours of an export made on a white background.
EXPORT_BACKGROUND = "w"
EXPORT_FOREGROUND = "k"


class GraphWidget(QtWidgets.QWidget):
    """Display plot payloads published by ImProcess results."""

    sigResultPushed = QtCore.Signal(object, object)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._payloads: list[PlotPayload] = []
        # Payloads sent here deliberately (a pushed line profile, a table
        # plot) outlive the result they came from: the panel otherwise
        # re-renders from the current result on every switch, which is exactly
        # what makes comparing a curve from result A with one from result B
        # impossible.
        self._pinnedPayloads: list[PlotPayload] = []
        self._measurementRegion: pg.LinearRegionItem | None = None

        self.plotSelector = QtWidgets.QComboBox()
        self.plotSelector.currentIndexChanged.connect(self._plotSelected)

        self.overlayButton = iconButton(
            "overlay-curves",
            "Overlay",
            "Draw every pushed curve in one plot instead of showing them one "
            "at a time — this is how two profiles get compared",
            checkable=True,
        )
        self.overlayButton.toggled.connect(lambda _checked: self._renderCurrent())

        self.unpinButton = iconButton(
            "clear",
            "Clear pushed",
            "Forget the curves pushed into this panel",
        )
        self.unpinButton.clicked.connect(self.clearPinnedPayloads)

        self.measureButton = iconButton(
            "measure-dx",
            "Measure Δx",
            "Show two draggable vertical markers and measure their horizontal distance",
            checkable=True,
        )
        self.measureButton.toggled.connect(self._measurementToggled)

        self.pushMeasurementButton = iconButton(
            "append-table",
            "Push to table",
            "Append this plot's parameters and per-curve summary to the "
            "Results table, plus the Δx measurement when markers are shown",
        )
        self.pushMeasurementButton.clicked.connect(self._pushMeasurement)

        self.logYButton = textToolButton(
            "log Y",
            "Show the vertical axis on a logarithmic scale. Values at or "
            "below zero are not drawn.",
            checkable=True,
        )
        self.logYButton.toggled.connect(self._logYToggled)

        self.exportImageButton = iconButton(
            "export",
            "Export image…",
            "Save the plot as it is shown as a PNG picture or an SVG vector drawing",
        )
        self.exportImageAction = QtWidgets.QAction(
            self.exportImageButton.icon(), "Export graph…", self
        )
        self.exportImageAction.setIconText(self.exportImageButton.text())
        self.exportImageAction.setToolTip(self.exportImageButton.toolTip())
        self.exportImageAction.triggered.connect(self._onExportImage)
        self.exportImageButton.setDefaultAction(self.exportImageAction)

        self.exportWhiteButton = iconButton(
            "mdi6.invert-colors",
            "Export on white",
            "When on, Export image… writes a white background with dark axes "
            "and text, for a paper or a slide. The panel itself does not change.",
            checkable=True,
        )

        self.saveDataButton = iconButton(
            "mdi6.content-save-outline",
            "Save data…",
            "Save the numbers behind the plot shown (every plot, when Overlay "
            "is on) as HDF5, Zarr or CSV: the x and y of each curve, the "
            "labels and the plot's parameters",
        )
        self.saveDataButton.clicked.connect(self._onSaveData)

        self.measurementLabel = QtWidgets.QLabel("")
        self.measurementLabel.setWordWrap(True)
        self.measurementLabel.setToolTip(
            "Marker positions and their horizontal peak-to-peak distance"
        )

        # The plot choice has a row of its own and the tool buttons another,
        # so the panel's width is one button row, not the whole toolbar.
        buttonRow = QtWidgets.QHBoxLayout()
        buttonRow.setContentsMargins(0, 0, 0, 0)
        buttonRow.setSpacing(BUTTON_ROW_SPACING)
        for button in (
            self.overlayButton,
            self.unpinButton,
            self.measureButton,
            self.pushMeasurementButton,
            self.logYButton,
            self.saveDataButton,
            self.exportImageButton,
            self.exportWhiteButton,
        ):
            buttonRow.addWidget(button, 0)
        buttonRow.addStretch(1)

        toolbar = QtWidgets.QVBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.addWidget(self.plotSelector)
        toolbar.addLayout(buttonRow)
        toolbar.addWidget(self.measurementLabel)

        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.addLegend()

        self.emptyLabel = QtWidgets.QLabel("No graph data for the selected result")
        self.emptyLabel.setAlignment(QtCore.Qt.AlignCenter)
        # Wraps, so the hidden empty page does not set the panel's width.
        self.emptyLabel.setWordWrap(True)

        self.stack = QtWidgets.QStackedLayout()
        self.stack.addWidget(self.emptyLabel)
        self.stack.addWidget(self.plot)

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(toolbar)
        layout.addLayout(self.stack, 1)
        self.setLayout(layout)

        self.clear()

    def setPlotPayloads(self, payloads: list[PlotPayload]) -> None:
        """Replace the current result's plots, keeping the pushed ones."""
        self._payloads = list(payloads)
        self._rebuild(select=0 if payloads else None)

    def addPlotPayload(self, payload: PlotPayload) -> None:
        """Add a payload pushed here by another panel, and show it.

        Pushed payloads accumulate: pushing a line profile from one
        reconstruction and another from the next is how two curves get
        compared, so a later result switch must not throw the first away.
        A repeated title replaces its earlier version rather than growing the
        list with duplicates.
        """
        self._pinnedPayloads = [
            pinned for pinned in self._pinnedPayloads if pinned.title != payload.title
        ]
        self._pinnedPayloads.append(payload)
        self._rebuild(select=len(self._payloads) + len(self._pinnedPayloads) - 1)

    def clearPinnedPayloads(self) -> None:
        """Forget the pushed payloads, keeping the current result's own."""
        self._pinnedPayloads = []
        self._rebuild(select=0 if self._payloads else None)

    def pinnedPayloads(self) -> list[PlotPayload]:
        return list(self._pinnedPayloads)

    def clear(self) -> None:
        """Clear all graph data, pushed curves included."""
        self._payloads = []
        self._pinnedPayloads = []
        self._rebuild(select=None)

    def _allPayloads(self) -> list[PlotPayload]:
        return [*self._payloads, *self._pinnedPayloads]

    def _rebuild(self, *, select: int | None) -> None:
        payloads = self._allPayloads()
        self.plotSelector.blockSignals(True)
        self.plotSelector.clear()
        for index, payload in enumerate(payloads):
            pushed = index >= len(self._payloads)
            self.plotSelector.addItem(
                f"{payload.title} (pushed)" if pushed else payload.title
            )
        self.plotSelector.blockSignals(False)

        has_payloads = bool(payloads)
        self.plotSelector.setEnabled(has_payloads)
        self.measureButton.setEnabled(has_payloads)
        # Pushing reports the plot itself, so it no longer waits for a manual
        # Δx measurement to exist.
        self.pushMeasurementButton.setEnabled(has_payloads)
        self.exportImageAction.setEnabled(has_payloads)
        self.exportWhiteButton.setEnabled(has_payloads)
        self.saveDataButton.setEnabled(has_payloads)
        self.logYButton.setEnabled(has_payloads)
        self.overlayButton.setEnabled(len(payloads) > 1)
        self.unpinButton.setEnabled(bool(self._pinnedPayloads))

        if not has_payloads:
            self.measureButton.setChecked(False)
            self.overlayButton.setChecked(False)
            self._showEmpty()
            return

        index = 0 if select is None else max(0, min(int(select), len(payloads) - 1))
        self.plotSelector.blockSignals(True)
        self.plotSelector.setCurrentIndex(index)
        self.plotSelector.blockSignals(False)
        self._renderCurrent()

    def _renderCurrent(self) -> None:
        payloads = self._allPayloads()
        if not payloads:
            self._showEmpty()
            return
        if self.overlayButton.isChecked() and len(payloads) > 1:
            self._renderOverlay(payloads)
            return
        index = max(0, min(self.plotSelector.currentIndex(), len(payloads) - 1))
        self._renderPayload(payloads[index])

    def _plotSelected(self, index: int) -> None:
        self._renderCurrent()

    def _showEmpty(self) -> None:
        self.plot.clear()
        self._measurementRegion = None
        self.measurementLabel.clear()
        self.pushMeasurementButton.setEnabled(False)
        self.exportImageAction.setEnabled(False)
        self.exportWhiteButton.setEnabled(False)
        self.saveDataButton.setEnabled(False)
        self.logYButton.setEnabled(False)
        self.stack.setCurrentWidget(self.emptyLabel)

    def _renderPayload(self, payload: PlotPayload) -> None:
        self.plot.clear()
        self.plot.setTitle(payload.title)
        self.plot.setLabel("bottom", payload.x_label)
        self.plot.setLabel("left", payload.y_label)

        for index, series in enumerate(payload.series):
            self._renderSeries(series, index)

        self._measurementRegion = None
        if self.measureButton.isChecked():
            self._addMeasurementRegion(payload)

        self.stack.setCurrentWidget(self.plot)

    def _renderOverlay(self, payloads: list[PlotPayload]) -> None:
        """Draw every payload in one plot, series names prefixed by payload.

        The axes come from the first payload; curves measured in different
        units can still be overlaid, which is the user's call to make, so
        this warns in the title rather than refusing.
        """
        self.plot.clear()
        first = payloads[0]
        units = {payload.x_label for payload in payloads}
        title = f"Overlay of {len(payloads)} plots"
        if len(units) > 1:
            title += " (mixed x units)"
        self.plot.setTitle(title)
        self.plot.setLabel("bottom", first.x_label)
        self.plot.setLabel("left", first.y_label)

        index = 0
        for payload in payloads:
            for series in payload.series:
                if series.kind == "image":
                    continue  # an image has no meaning in an overlay of curves
                self._renderSeries(
                    PlotSeries(
                        name=f"{payload.title}: {series.name}",
                        y=series.y,
                        x=series.x,
                        kind=series.kind,
                        style=series.style,
                    ),
                    index,
                )
                index += 1

        self._measurementRegion = None
        if self.measureButton.isChecked():
            self._addMeasurementRegion(first)
        self.stack.setCurrentWidget(self.plot)

    def _measurementToggled(self, enabled: bool) -> None:
        payload = self._currentPayload()
        if enabled and payload is not None:
            self._addMeasurementRegion(payload)
            return
        self._removeMeasurementRegion()

    def _addMeasurementRegion(self, payload: PlotPayload) -> None:
        self._removeMeasurementRegion()
        x_min, x_max = self._payloadXRange(payload)
        span = x_max - x_min
        region = pg.LinearRegionItem(
            values=(x_min + span / 3.0, x_min + 2.0 * span / 3.0),
            orientation="vertical",
            brush=pg.mkBrush(255, 215, 0, 45),
            pen=pg.mkPen(255, 190, 0, width=2),
            hoverBrush=pg.mkBrush(255, 215, 0, 75),
            hoverPen=pg.mkPen(255, 225, 80, width=2),
            swapMode="sort",
        )
        region.setZValue(20)
        region.sigRegionChanged.connect(self._measurementChanged)
        self.plot.addItem(region)
        self._measurementRegion = region
        self._measurementChanged()

    def _removeMeasurementRegion(self) -> None:
        region = self._measurementRegion
        self._measurementRegion = None
        if region is not None:
            try:
                self.plot.removeItem(region)
            except Exception:
                pass
        self.measurementLabel.clear()
        self.pushMeasurementButton.setEnabled(self._currentPayload() is not None)

    def _measurementChanged(self) -> None:
        region = self._measurementRegion
        if region is None:
            return
        x_1, x_2 = sorted(float(value) for value in region.getRegion())
        delta_x = x_2 - x_1
        self.measurementLabel.setText(
            f"x₁={x_1:.6g}  x₂={x_2:.6g}  Δx={delta_x:.6g}"
        )
        self.pushMeasurementButton.setEnabled(self._currentPayload() is not None)

    def _pushMeasurement(self) -> None:
        """Send what this plot says to the Results table.

        Used to push the manual Δx marker record and nothing else, so pressing
        it on a plot carrying fit parameters put nothing in the table — and,
        with no markers on screen, put nothing in it at all. It now pushes the
        payload's own parameters (a fit's coefficients arrive in
        ``PlotPayload.metadata``, which nothing else renders) with one row per
        curve, and still adds the Δx row when markers are shown.
        """
        payload = self._currentPayload()
        if payload is None:
            return
        records = payload_summary_records(payload)
        region = self._measurementRegion
        if region is not None:
            records.append(build_graph_delta_x_record(payload, *region.getRegion()))
        if not records:
            return
        columns: list[str] = []
        for record in records:
            for key in record:
                if key not in columns:
                    columns.append(key)
        self.sigResultPushed.emit(columns, records)

    def _logYToggled(self, enabled: bool) -> None:
        self.plot.setLogMode(y=bool(enabled))

    def isLogY(self) -> bool:
        """Whether the vertical axis is on a logarithmic scale."""
        return self.logYButton.isChecked()

    def setLogY(self, enabled: bool) -> None:
        self.logYButton.setChecked(bool(enabled))

    def exportImage(self, path, *, white_background: bool | None = None) -> str:
        """Write the plot as shown to ``path``; ``.svg`` gives a vector drawing, else PNG.

        With ``white_background`` the picture has a white background and dark
        axes, text and legend; the panel looks the same afterwards. ``None``
        follows the *Export on white* button, which is off by default.

        Returns the path written. A name without a known ending gets ``.png``.
        """
        import pyqtgraph.exporters as exporters

        if white_background is None:
            white_background = self.exportWhiteButton.isChecked()
        path = str(path)
        ending = os.path.splitext(path)[1].lower().lstrip(".")
        if ending not in ("svg", "png"):
            path += ".png"
        restore = self._applyWhiteLook() if white_background else None
        try:
            if ending == "svg":
                exporters.SVGExporter(self.plot.plotItem).export(path)
                return path
            exporter = exporters.ImageExporter(self.plot.plotItem)
            # Twice the size on screen, so the picture stays sharp on a slide.
            exporter.parameters()["width"] = int(self.plot.plotItem.width() * PNG_EXPORT_SCALE)
            if white_background:
                exporter.parameters()["background"] = pg.mkColor(EXPORT_BACKGROUND)
            exporter.export(path)
            return path
        finally:
            if restore is not None:
                restore()

    def _applyWhiteLook(self):
        """Switch the plot to dark-on-white and return a function that undoes it."""
        plot_item = self.plot.plotItem
        saved_brush = self.plot.backgroundBrush()
        saved_axes = []
        for name in ("left", "bottom"):
            axis = plot_item.getAxis(name)
            saved_axes.append((axis, axis.pen(), axis.textPen()))
            axis.setPen(pg.mkPen(EXPORT_FOREGROUND))
            axis.setTextPen(pg.mkPen(EXPORT_FOREGROUND))
        title_item = plot_item.titleLabel
        saved_title = (title_item.text, title_item.opts.get("color"))
        title_item.setText(title_item.text, color=EXPORT_FOREGROUND)
        legend = plot_item.legend
        saved_legend = legend.opts.get("labelTextColor") if legend is not None else None
        if legend is not None:
            legend.setLabelTextColor(EXPORT_FOREGROUND)
            for _sample, label in legend.items:
                label.setText(label.text, color=EXPORT_FOREGROUND)
        self.plot.setBackground(EXPORT_BACKGROUND)

        def restore() -> None:
            self.plot.setBackgroundBrush(saved_brush)
            for axis, pen, text_pen in saved_axes:
                axis.setPen(pen)
                axis.setTextPen(text_pen)
            title_item.setText(saved_title[0], color=saved_title[1])
            if legend is not None:
                legend.opts["labelTextColor"] = saved_legend
                for _sample, label in legend.items:
                    label.setText(label.text, color=saved_legend)
                legend.update()

        return restore

    def _onExportImage(self) -> None:
        if self._currentPayload() is None:
            return
        path, chosen = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export graph image", "", "PNG picture (*.png);;SVG vector drawing (*.svg)"
        )
        if not path:
            return
        if not os.path.splitext(path)[1] and "svg" in chosen:
            path += ".svg"
        try:
            self.exportImage(path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Export graph image", f"Could not write {path}:\n{describeError(exc)}")

    def shownPayloads(self) -> list[PlotPayload]:
        """The plots on screen: the selected one, or all of them under Overlay."""
        payloads = self._allPayloads()
        if self.overlayButton.isChecked() and len(payloads) > 1:
            return list(payloads)
        current = self._currentPayload()
        return [] if current is None else [current]

    def saveData(self, path, fmt: str | None = None):
        """Write the numbers of the plots shown to ``path``; returns the receipt.

        HDF5 and Zarr hold every curve with its x, labels and the plot's
        parameters (the layout of a measurement result, so the file reopens
        in ImProcess as one); CSV holds the curves side by side. The format
        comes from ``fmt`` or the suffix. Raises ``ValueError`` with nothing
        shown.
        """
        from imswitch.improcess.model.measurement_result import MeasurementResult

        payloads = self.shownPayloads()
        if not payloads:
            raise ValueError("there is no plot to save")
        name = str(payloads[0].title or "graph") if len(payloads) == 1 else "graphs"
        result = MeasurementResult(name, plots=payloads, kind="curve")
        return result.save(path, fmt, overwrite=True)

    def _onSaveData(self) -> None:
        from imswitch.improcess.model.measurement_result import MeasurementResult
        from imswitch.improcess.model.save_protocol import (
            dialog_filter, resolve_save_target, save_choices_for,
        )

        if not self.shownPayloads():
            return
        # The formats are a measurement's, whatever is in the plots.
        probe = MeasurementResult("graph")
        choices = save_choices_for(probe)
        path, chosen = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save graph data", "", dialog_filter(choices)
        )
        if not path:
            return
        path, fmt = resolve_save_target(probe, path, chosen)
        try:
            self.saveData(path, fmt)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Save graph data", f"Could not write {path}:\n{exc}")

    def _currentPayload(self) -> PlotPayload | None:
        payloads = self._allPayloads()
        index = self.plotSelector.currentIndex()
        if 0 <= index < len(payloads):
            return payloads[index]
        return None

    @staticmethod
    def _payloadXRange(payload: PlotPayload) -> tuple[float, float]:
        """Return a finite horizontal range for initial measurement markers."""
        ranges = []
        for series in payload.series:
            if series.kind == "image":
                edges = np.asarray(series.style.get("x_edges", []), dtype=float)
                finite = edges[np.isfinite(edges)]
            elif series.kind == "histogram":
                values = np.asarray(series.y, dtype=float).ravel()
                finite = values[np.isfinite(values)]
            else:
                y = np.asarray(series.y)
                x = np.arange(y.size) if series.x is None else np.asarray(series.x)
                try:
                    x = np.asarray(x, dtype=float).ravel()
                except (TypeError, ValueError):
                    continue
                finite = x[np.isfinite(x)]
            if finite.size:
                ranges.append((float(np.min(finite)), float(np.max(finite))))

        if not ranges:
            return 0.0, 1.0
        x_min = min(start for start, _end in ranges)
        x_max = max(end for _start, end in ranges)
        if not np.isfinite(x_min) or not np.isfinite(x_max):
            return 0.0, 1.0
        if x_max <= x_min:
            padding = max(abs(x_min) * 0.5, 0.5)
            return x_min - padding, x_max + padding
        return x_min, x_max

    def _renderSeries(self, series: PlotSeries, index: int) -> None:
        y = np.asarray(series.y)
        x = np.arange(y.size) if series.x is None else np.asarray(series.x)
        pen = series.style.get("pen", pg.intColor(index))
        symbol = series.style.get("symbol", "o")

        if series.kind == "image":
            self._renderImage(series)
            return

        if series.kind == "histogram":
            bins = int(series.style.get("bins", min(50, max(10, int(np.sqrt(max(y.size, 1)))))))
            finite = y[np.isfinite(y)]
            if finite.size == 0:
                return
            counts, edges = np.histogram(finite, bins=bins)
            centers = 0.5 * (edges[:-1] + edges[1:])
            self.plot.plot(
                centers,
                counts,
                fillLevel=0,
                brush=series.style.get("brush", pg.intColor(index, alpha=80)),
                pen=pen,
                name=series.name,
            )
        elif series.kind == "scatter":
            self.plot.plot(
                x,
                y,
                pen=None,
                symbol=symbol,
                symbolBrush=series.style.get("symbolBrush", pg.intColor(index)),
                name=series.name,
            )
            self._renderErrorBars(series, x, y, index)
        else:
            self.plot.plot(x, y, pen=pen, name=series.name)
            self._renderErrorBars(series, x, y, index)

    def _renderImage(self, series: PlotSeries) -> None:
        """Render a 2D-histogram-style ``image`` series as a heatmap.

        ``series.y`` is the ``(n_x, n_y)`` count grid (col-major: y[i, j] is x-bin
        i, y-bin j). Bin edges in ``series.style`` map the grid into world
        coordinates so the heatmap lines up with the axes.
        """
        grid = np.asarray(series.y, dtype=float)
        if grid.ndim != 2 or grid.size == 0:
            return
        item = pg.ImageItem(grid)
        x_edges = np.asarray(series.style.get("x_edges", [0, grid.shape[0]]), dtype=float)
        y_edges = np.asarray(series.style.get("y_edges", [0, grid.shape[1]]), dtype=float)
        x0, x1 = float(x_edges[0]), float(x_edges[-1])
        y0, y1 = float(y_edges[0]), float(y_edges[-1])
        item.setRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
        try:
            item.setColorMap(pg.colormap.get("viridis"))
        except Exception:
            pass
        self.plot.addItem(item)

    def _renderErrorBars(self, series: PlotSeries, x: np.ndarray, y: np.ndarray, index: int) -> None:
        y_err = series.style.get("y_err")
        if y_err is None:
            return
        err = np.asarray(y_err, dtype=float)
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        valid = np.isfinite(x) & np.isfinite(y) & np.isfinite(err) & (err > 0)
        if not np.any(valid):
            return
        self.plot.addItem(
            pg.ErrorBarItem(
                x=x[valid],
                y=y[valid],
                height=2.0 * err[valid],
                pen=series.style.get("pen", pg.intColor(index)),
                beam=series.style.get("beam", 0.2),
            )
        )
