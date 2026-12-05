"""Rotatable instrument headers for the application's pyqtgraph docks."""

from pyqtgraph.dockarea import Dock
from pyqtgraph.dockarea.Dock import DockLabel
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon


_PANEL_SYMBOLS = {
    'Image Display': 'image', 'Image Controls': 'camera', 'Detector Settings': 'settings',
    'Viewer Tools': 'roi', 'Recording': 'record', 'Line Profile': 'line',
    'Positioner': 'stage', 'Rotator': 'rotate', 'Instruments': 'measure',
    'Laser': 'laser', 'Laser Control': 'laser', 'Scan': 'sweep', 'Focus Lock': 'panels/focus-lock',
    'Log': 'list', 'Parameters': 'settings', 'Actions': 'play',
    'Directory watcher': 'open-folder', 'Multidata management': 'stack',
    'Current data': 'image', 'Reconstruction': 'improcess/reconstruct', 'Script Editor': 'code',
    'Files': 'open-folder', 'Console (inspection)': 'code', 'Variables': 'number',
    'Output': 'list', 'API browser': 'list', 'Phase mask parameters': 'mask', 'Aberration correction parameters': 'optics',
    'Console': 'code', 'Axial Alignment Tool': 'align', 'Rotational Alignment Tool': 'rotate',
    'Alignment Tool': 'crosshair', 'uLenses Tool': 'microlenses', 'FFT Tool': 'panels/fft',
    'Lifetime (FLIM / STED)': 'panels/lifetime', 'Bead Rec': 'beads', 'BFTimelapse': 'timer',
    'File Watcher': 'open-folder', 'Tiling': 'tiles', 'SLM': 'mask', 'SLMs': 'split-pattern',
    'EtSTED': 'donut', 'EtMonalisa': 'hex-pattern', 'Autofocus': 'focus', 'Stand': 'panels/stand',
    'RotationScan': 'panels/rotation-scan', 'Motorized Correction Collar': 'panels/collar',
    'Setup Modes': 'panels/setup-modes', 'BSC203 Stage': 'stage', 'Flip Mirrors': 'panels/flip-mirror',
    'Light-Sheet Multicolor': 'improcess/channels', 'EtSnouty': 'panels/light-sheet',
    'Setup Status': 'checklist', 'Well Plate': 'panels/well-plate',
    'TriggerScope Raster Scan': 'panels/raster', 'TriggerScope pLS-RESOLFT': 'split-pattern',
    'TriggerScope Galvo Detection': 'panels/galvo', 'TriggerScope pLS-RESOLFT Multicolor': 'channels',
    'TriggerScope Scan': 'panels/trigger', 'TriggerScope LS-XY-RESOLFT': 'quad-pattern',
    'Graph': 'improcess/graph', 'Profile': 'improcess/profile', 'Metadata': 'metadata',
    'Results': 'improcess/results-table', 'ROI manager': 'improcess/roi-manager',
    'ROI stats': 'improcess/roi-stats', 'PSF resolution': 'panels/psf', 'PSF Bead Selection': 'beads',
    'Projection': 'improcess/projection', 'Segmentation': 'improcess/segmentation',
    'Colocalization': 'panels/colocalization', 'Multicolor': 'improcess/register', 'FRC': 'panels/frc',
    'Denoise': 'gaussian', 'Drift correction': 'align', 'SMLM drift correction': 'align',
    'COMET drift correction': 'improcess/register', 'SMLM filter': 'panels/filter',
    'SMLM group/link': 'connect', 'SMLM render': 'points', 'Convert type': 'number',
    'Filter': 'panels/filter', 'Deconvolve (Richardson-Lucy)': 'panels/psf',
    'Label morphology': 'brush', 'Python step': 'code', 'Math': 'image-calculator',
    'Scale/Resize': 'expand', 'Subtract background': 'contrast-range',
    'Table to localizations': 'points', 'Transform': 'rotate',
    'Merge channels': 'improcess/merge-channels', 'Split channels': 'improcess/split-channels',
    'Image calculator': 'improcess/image-calculator', 'Make composite': 'improcess/make-composite',
    'Make RGB': 'improcess/make-rgb', 'Stack/Combine': 'improcess/stack-combine',
    'Split stack': 'improcess/split-stack', 'Crop/Substack': 'improcess/crop-substack',
}


#: Panels and tools that exist only on the integration branch so far. They
#: borrow the closest existing symbol until each has one drawn for it.
_PANEL_SYMBOLS.update({
    'Timelapse': 'timer', 'Script Runner': 'code', 'Smart Pipeline': 'workflow',
    'Live Reconstruction': 'improcess/reconstruct', 'Transform Calibration': 'align',
    'Bead FWHM': 'beads', 'Spot count': 'points', 'Tile spots': 'tiles',
    'ROI dF/F': 'improcess/roi-stats', 'Region properties': 'improcess/measure-roi',
    'Pick point': 'crosshair', 'Points in cell mask': 'mask', 'Threshold': 'mask', 'Swap / Relabel Axes': 'rotate',
    'etSTED analysis pipeline': 'donut',
    'Annotations': 'annotations',
})


def panelIcon(title: str) -> QtGui.QIcon:
    """Use the same symbol in the panel chooser and its dock header."""
    return instrumentIcon(_PANEL_SYMBOLS.get(title, 'panels/panel'))


class _DockLabel(DockLabel):
    """Paint one compact header in either orientation, retaining dock drag and tab handling."""

    def __init__(self, name: str):
        self._symbol = panelIcon(name)
        super().__init__(name)
        self.setAccessibleName(name)
        self.setToolTip(name)

    def updateStyle(self) -> None:
        policy = QtWidgets.QSizePolicy
        if self.orientation == 'vertical':
            self.setSizePolicy(policy.Fixed, policy.Ignored)
        else:
            self.setSizePolicy(policy.Ignored, policy.Fixed)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QtCore.QSize:
        metrics = self.fontMetrics()
        size = QtCore.QSize(metrics.horizontalAdvance(self.text()) + 32,
                            max(22, metrics.height() + 6))
        return size.transposed() if self.orientation == 'vertical' else size

    def minimumSizeHint(self) -> QtCore.QSize:
        # QLabel's default minimum measures horizontal text even after rotation.
        size = self.sizeHint()
        if self.orientation == 'vertical':
            return QtCore.QSize(size.width(), 0)
        return QtCore.QSize(0, size.height())

    def paintEvent(self, event) -> None:
        painter = QtGui.QPainter(self)
        width, height = self.width(), self.height()
        if self.orientation == 'vertical':
            painter.translate(0, height)
            painter.rotate(-90)
            width, height = height, width
        surface = QtGui.QLinearGradient(0, 0, 0, height)
        surface.setColorAt(0, QtGui.QColor('#1C354A' if self.dim else '#28485F'))
        surface.setColorAt(1, QtGui.QColor('#132839' if self.dim else '#193247'))
        painter.fillRect(0, 0, width, height, surface)
        painter.fillRect(0, height - 2, width, 1, QtGui.QColor('#365269'))
        painter.fillRect(0, height - 1, width, 1, QtGui.QColor('#071320'))
        self._symbol.paint(painter, 6, (height - 14) // 2, 14, 14)
        text_area = QtCore.QRect(25, 0, max(0, width - 29), height - 1)
        title = self.fontMetrics().elidedText(self.text(), QtCore.Qt.ElideRight, text_area.width())
        painter.setPen(QtGui.QColor('#ADBFCD' if self.dim else '#EEECE5'))
        painter.drawText(text_area, QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, title)


#: Diagnostics: ``IMSWITCH_PLAIN_DOCKS=1`` gives every dock pyqtgraph's own
#: header instead of ours, to tell a layout problem of the header apart from
#: one of the dock area.
PLAIN_DOCKS_ENV = 'IMSWITCH_PLAIN_DOCKS'


def titledDock(name: str, **kwargs) -> Dock:
    """Create a standard dock with a Midnight Porcelain title."""
    import os
    if os.environ.get(PLAIN_DOCKS_ENV, '').strip() not in ('', '0'):
        return Dock(name, **kwargs)
    return Dock(name, label=_DockLabel(name), **kwargs)
