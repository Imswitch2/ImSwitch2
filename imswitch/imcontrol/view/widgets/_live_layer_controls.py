"""The viewer's live-layer controls, docked under the levels tool."""
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.guitools import naparitools


class NapariLiveLayerControls(naparitools.NapariBaseWidget):
    """**Lock image** keeps a copy of the selected live image (or of every
    detector of the running scan) as a layer of its own; **Remove stale**
    deletes the live layers of detectors the last scan left out."""

    sigLockRequested = QtCore.Signal()
    sigRemoveStaleRequested = QtCore.Signal()

    @property
    def name(self):
        return 'live layers'

    def __init__(self, napariViewer):
        super().__init__(napariViewer)
        self.lockButton = QtWidgets.QPushButton('Lock image')
        self.lockButton.setToolTip(
            'Keep a copy of the selected live image -- or, with no live layer '
            'selected, of every detector of the running scan -- as a layer '
            'of its own, hidden under the live layer. A lock taken while a '
            'scan fills the image is marked partial.'
        )
        self.removeStaleButton = QtWidgets.QPushButton('Remove stale')
        self.removeStaleButton.setToolTip(
            'Delete the dimmed live layers of detectors the last scan left out.'
        )
        self.lockButton.clicked.connect(self.sigLockRequested)
        self.removeStaleButton.clicked.connect(self.sigRemoveStaleRequested)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.lockButton)
        layout.addWidget(self.removeStaleButton)
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))

    def setStaleCount(self, count):
        self.removeStaleButton.setEnabled(bool(count))
        self.removeStaleButton.setText(
            f'Remove stale ({count})' if count else 'Remove stale')
