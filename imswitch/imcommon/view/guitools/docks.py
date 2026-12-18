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
    'File Watcher': 'open-folder', 'Tiling': 'tiles', 'Timelapse': 'timer', 'Script Runner': 'code', 'SLMs': 'split-pattern',
    'EtSTED': 'donut', 'EtMonalisa': 'hex-pattern', 'Autofocus': 'focus', 'Stand': 'panels/stand',
    'RotationScan': 'panels/rotation-scan', 'Motorized Correction Collar': 'panels/collar',
    'Setup Modes': 'panels/setup-modes', 'BSC203 Stage': 'stage', 'Flip Mirrors': 'panels/flip-mirror',
    'Light-Sheet Multicolor': 'improcess/channels', 'EtSnouty': 'panels/light-sheet',
    'Setup Status': 'checklist',
    'TriggerScope Raster Scan': 'panels/raster', 'TriggerScope pLS-RESOLFT': 'split-pattern',
    'TriggerScope Galvo Detection': 'panels/galvo', 'TriggerScope pLS-RESOLFT Multicolor': 'channels',
    'TriggerScope Scan': 'panels/trigger', 'TriggerScope LS-XY-RESOLFT': 'quad-pattern',
    'Annotations': 'annotations', 'Sorter': 'sort', 'Graph': 'improcess/graph', 'Profile': 'improcess/profile', 'Metadata': 'metadata',
    'Results': 'improcess/results-table', 'ROI manager': 'improcess/roi-manager',
    'ROI stats': 'improcess/roi-stats', 'PSF resolution': 'panels/psf', 'PSF Bead Selection': 'beads',
    'Projection': 'improcess/projection', 'Segmentation': 'improcess/segmentation',
    'Colocalization': 'panels/colocalization', 'Multicolor': 'improcess/register', 'FRC': 'panels/frc',
    'Denoise': 'gaussian', 'Drift correction': 'align', 'SMLM drift correction': 'align',
    'COMET drift correction': 'improcess/register', 'Apply drift from…': 'improcess/register',
    'SMLM filter': 'panels/filter',
    'SMLM group/link': 'connect', 'SMLM render': 'points', 'Convert type': 'number',
    'Filter': 'panels/filter', 'Deconvolve (Richardson-Lucy)': 'panels/psf',
    'Label morphology': 'brush', 'Python step': 'code', 'Math': 'image-calculator',
    'Track cells (ultrack)': 'connect', 'Fiji macro': 'code',
    'napari plugin function': 'plugin-add',
    'Scale/Resize': 'expand', 'Subtract background': 'contrast-range',
    'Table to localizations': 'points', 'Transform': 'rotate',
    'Merge channels': 'improcess/merge-channels', 'Split channels': 'improcess/split-channels',
    'Image calculator': 'improcess/image-calculator', 'Overlay by placement': 'improcess/register', 'Make composite': 'improcess/make-composite',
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
    'etSTED analysis pipeline': 'donut', 'Dynamic contrast (temporal fluctuations)': 'improcess/overlay-curves',
    'Annotations': 'annotations',
    'Auto ROI': 'crosshair',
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


class ShrinkablePanel(QtWidgets.QScrollArea):
    """A panel in a scroll area, for a dock: the dock can be made narrower
    and shorter than the panel needs, at the cost of a scrollbar.

    A column of docks is as wide as its widest panel insists on, on every
    screen; a panel laid out for 450 px therefore takes a third of a laptop
    screen from the viewer whether or not anyone is looking at it.
    """

    def __init__(self, panel, minimumSize=(200, 80), parent=None):
        super().__init__(parent)
        self._minimumSize = QtCore.QSize(*minimumSize)
        self.setObjectName('panelScrollArea')
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setWidget(panel)

    def sizeHint(self) -> QtCore.QSize:
        panel = self.widget()
        return panel.sizeHint() if panel is not None else super().sizeHint()

    def minimumSizeHint(self) -> QtCore.QSize:
        panel = self.widget()
        if panel is None:
            return self._minimumSize
        needed = panel.minimumSizeHint()
        return QtCore.QSize(min(needed.width(), self._minimumSize.width()),
                            min(needed.height(), self._minimumSize.height()))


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


# --------------------------------------------------------------------------
# Default placement (see imswitch.imcommon.model.dock_placement)
# --------------------------------------------------------------------------

def _inArea(area, dock) -> bool:
    return dock is not None and getattr(dock, 'area', None) is area


def _joinedStacks(area) -> dict:
    """{key: Placement} of the docks in ``area`` that joined a relative's
    stack rather than their own (see ``placeDock``)."""
    return area.__dict__.setdefault('_joinedStacks', {})


def placeDock(area, docks, key, dock, placementFor, centreKey=None, pending=(),
              keepCurrentTab=False):
    """Dock ``dock`` (panel ``key``) into ``area`` where
    ``dock_placement.chooseAnchor`` puts it among the other docks of
    ``docks`` ({key: Dock}) that are in ``area`` and not ``pending``.

    ``placementFor(key)`` gives each panel's ``Placement``; ``centreKey`` is
    the viewer's key. A new tab comes to the front, as pyqtgraph does it,
    unless ``keepCurrentTab``. Returns (position, anchor dock or None).
    """
    import dataclasses

    from imswitch.imcommon.model.dock_placement import chooseAnchor

    joined = _joinedStacks(area)
    others = {k: d for k, d in docks.items()
              if k != key and k not in pending and d is not dock and _inArea(area, d)}
    placed = {k: joined.get(k) or placementFor(k) for k in others if k != centreKey}
    target = placementFor(key)
    position, anchorKey = chooseAnchor(target, placed,
                                       centreKey if centreKey in others else None)
    anchor = others.get(anchorKey) if anchorKey is not None else None
    if anchorKey is not None and anchorKey == centreKey and position in ('left', 'right'):
        anchor = _viewerColumn(area, anchor)
    # A panel that joined the tabs of a relative placed elsewhere (by a
    # setup's own layout) is where that relative is, for the panels after it.
    joined.pop(key, None)
    if position in ('above', 'below') and placed[anchorKey].stack != target.stack:
        joined[key] = dataclasses.replace(placed[anchorKey], tabRank=target.tabRank,
                                          order=target.order)
    current = None
    if keepCurrentTab and position in ('above', 'below') and anchor is not None:
        container = anchor.container()
        if container is not None and container.type() == 'tab':
            current = container.stack.currentWidget()
        else:
            current = anchor
    area.addDock(dock, position, anchor)
    if current is not None:
        try:
            current.raiseDock()
        except Exception:  # noqa: BLE001 -- cosmetic only
            pass
    return position, anchor


def _viewerColumn(area, viewer):
    """What a new side column goes beside: the viewer with the strips under
    it, so the column is as tall as the window rather than as tall as the
    viewer alone. ``None`` (the whole area) when that is everything."""
    node = viewer
    # (A column holding the viewer alone is as tall as it already.)
    while node.container() is not None and node.container().type() == 'vertical' \
            and node.container().count() > 1:
        node = node.container()
    return None if node is area.topContainer else node


def placeDocks(area, docks, keys, placementFor, centreKey=None, keepCurrentTab=False):
    """Place the docks of ``keys`` one by one, in default-layout order."""
    order = sorted(keys, key=lambda k: placementFor(k).sortKey())
    pending = set(order)
    for key in order:
        pending.discard(key)
        placeDock(area, docks, key, docks[key], placementFor, centreKey, pending,
                  keepCurrentTab=keepCurrentTab)
    return order


def divideByStretch(area):
    """Size every split of ``area`` in proportion to its docks' stretch,
    outermost first. pyqtgraph does it as each dock is inserted, against the
    size the area had then -- before the window is shown, a default one --
    so a default layout is divided again once the window has its size."""
    def divide(container):
        if container is None or not hasattr(container, 'count'):
            return
        if container.type() in ('horizontal', 'vertical'):
            container.updateStretch()
        for i in range(container.count()):
            child = container.widget(i)
            if hasattr(child, 'type') and callable(child.type):
                divide(child)

    divide(area.topContainer)


def raiseFirstTabs(area, docks, placementFor):
    """Bring the first tab (lowest tab rank) of every tab stack to the front."""
    stacks = {}
    for key, dock in docks.items():
        container = dock.container() if _inArea(area, dock) else None
        if container is not None and container.type() == 'tab':
            stacks.setdefault(id(container), []).append(key)
    for keys in stacks.values():
        first = min(keys, key=lambda k: placementFor(k).sortKey())
        try:
            docks[first].raiseDock()
        except Exception:  # noqa: BLE001 -- cosmetic only
            pass


def stateDockNames(state) -> set:
    """Titles of every dock a ``DockArea.saveState()`` mentions."""
    names = set()

    def walk(node):
        if not node:
            return
        if node[0] == 'dock':
            names.add(node[1])
        else:
            for child in node[1]:
                walk(child)

    if isinstance(state, dict):
        walk(state.get('main'))
        for floating in state.get('float') or ():
            walk((floating[0] or {}).get('main'))
    return names


def restoreLayout(area, docks, state, placementFor, centreKey=None):
    """``area.restoreState(state)``, except that docks the saved layout does
    not mention (panels that came after it was saved) go where the default
    placement puts them -- as tabs of their stack when it is there -- not in
    a full-width row under everything, where pyqtgraph puts them. The user's
    current tab of a stack that gains one stays in front. Returns the keys
    of those docks."""
    named = stateDockNames(state)
    missing = [key for key, dock in docks.items()
               if getattr(dock, 'area', None) is not None and dock.name() not in named]
    area.restoreState(state, missing='ignore', extra='bottom')
    placeDocks(area, docks, missing, placementFor, centreKey, keepCurrentTab=True)
    return missing
