"""Methods and reproducibility of a result: what made it, with what, and whether it comes out the same.

Shows a :class:`~imswitch.improcess.model.methods_report.MethodsReport` (the
methods text, the software with versions, pinned requirements, citations and
what cannot be rebuilt) with Copy and Save, and a *Check by rerunning* button
that hands the result to a check (``check``: a callable taking a callback),
which reruns its recipe away from the GUI thread and reports here.
"""

from __future__ import annotations

from typing import Callable

from qtpy import QtCore, QtGui, QtWidgets


class ReproducibilityDialog(QtWidgets.QDialog):
    """Non-modal; one per request."""

    #: (verify report) -- delivered by the check, shown on the GUI thread.
    sigChecked = QtCore.Signal(object)

    def __init__(self, title: str, report, parent=None, *, check: Callable | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"Methods and reproducibility — {title}")
        self.setModal(False)
        self.resize(720, 520)
        self._report = report
        self._check = check

        self.tabs = QtWidgets.QTabWidget(self)
        self.methodsText = self._page("Methods", report.methods)
        software = "\n".join(f"{name} {version}" for name, version in sorted(report.software.items()))
        self.softwareText = self._page("Software", software)
        self.requirementsText = self._page("Requirements", report.requirements())
        cites = "\n\n".join(citation.line() for citation in report.citations)
        self.citationsText = self._page("Cite", cites)

        status = ("This result can be rebuilt from its record." if report.reproducible else
                  "Not reproducible from its record:\n" + "\n".join(f"• {gap}" for gap in report.gaps))
        self.statusLabel = QtWidgets.QLabel(status)
        self.statusLabel.setWordWrap(True)
        self.checkLabel = QtWidgets.QLabel("")
        self.checkLabel.setWordWrap(True)
        self.checkLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        self.copyButton = buttons.addButton("Copy", QtWidgets.QDialogButtonBox.ActionRole)
        self.copyButton.setToolTip("Copy the page shown")
        self.copyButton.clicked.connect(self.copyCurrent)
        self.saveButton = buttons.addButton("Save report…", QtWidgets.QDialogButtonBox.ActionRole)
        self.saveButton.clicked.connect(lambda _checked=False: self.saveReport())
        self.checkButton = buttons.addButton("Check by rerunning", QtWidgets.QDialogButtonBox.ActionRole)
        self.checkButton.setToolTip("Run the recipe again on the recorded sources and compare the pixels")
        self.checkButton.setEnabled(bool(report.reproducible and check is not None))
        self.checkButton.clicked.connect(self.startCheck)
        self.sigChecked.connect(self._showCheck)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.statusLabel)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.checkLabel)
        layout.addWidget(buttons)

    def _page(self, title: str, text: str) -> QtWidgets.QPlainTextEdit:
        edit = QtWidgets.QPlainTextEdit(text)
        edit.setReadOnly(True)
        edit.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
                     if title == "Requirements" else edit.font())
        self.tabs.addTab(edit, title)
        return edit

    def copyCurrent(self) -> None:
        widget = self.tabs.currentWidget()
        QtWidgets.QApplication.clipboard().setText(widget.toPlainText() if widget is not None else "")

    def saveReport(self, path: str | None = None) -> str | None:
        if path is None:
            path, _filter = QtWidgets.QFileDialog.getSaveFileName(self, "Save report", "methods.txt",
                                                                  "Text (*.txt);;JSON (*.json)")
            if not path:
                return None
        text = self._report.to_json() if str(path).lower().endswith(".json") else self._report.text()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return str(path)

    def startCheck(self) -> None:
        if self._check is None:
            return
        self.checkButton.setEnabled(False)
        self.checkLabel.setText("Rerunning the recipe on the recorded sources…")
        self._check(self.sigChecked.emit)

    def _showCheck(self, verify_report) -> None:
        self.checkButton.setEnabled(True)
        self.checkLabel.setText("\n".join(verify_report.lines()))


__all__ = ["ReproducibilityDialog"]
