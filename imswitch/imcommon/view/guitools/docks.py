"""Application docks with labels that retain their palette when rotated or stacked."""

from pyqtgraph.dockarea import Dock
from pyqtgraph.dockarea.Dock import DockLabel


class _DockLabel(DockLabel):
    def updateStyle(self) -> None:
        # Pyqtgraph updates the label's local sheet on every tab or orientation change.
        background = '#11263B' if self.dim else '#375B79'
        self.setStyleSheet(
            f"background-color: {background}; color: #EEECE5; "
            f"font-size: {self.fontSize}; padding: 2px; border: none;"
        )


def titledDock(name: str, **kwargs) -> Dock:
    """Create a standard dock with a Midnight Porcelain title."""
    return Dock(name, label=_DockLabel(name), **kwargs)
