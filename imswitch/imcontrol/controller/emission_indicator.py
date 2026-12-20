"""Feeds the main window's laser emission indicator.

Reads only: it switches nothing and adds nothing to the (red-zone) Laser
controller. Inputs are the shared ``('Laser', <name>, 'Enabled')``
attributes and the channel's scan lifecycle (``sigScanStarting`` /
``sigScanEnded``); see ``imswitch/imcontrol/model/emission_state.py`` for why
a scan is shown as its own state.
"""

from qtpy import QtCore

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.guitools import colorutils
from imswitch.imcontrol.model.emission_state import EmissionState


def laserColours(setupInfo):
    """``[(name, '#rrggbb' or None), ...]`` of the setup's lasers, in order.
    ``wavelengthToHex`` returns a tuple outside the visible range; that and
    any failure give None (the indicator then uses the text colour)."""
    lasers = []
    for name, info in (getattr(setupInfo, 'lasers', None) or {}).items():
        colour = None
        wavelength = getattr(info, 'wavelength', None)
        if wavelength:
            try:
                value = colorutils.wavelengthToHex(wavelength)
                colour = value if isinstance(value, str) and value.startswith('#') else None
            except Exception:
                colour = None
        lasers.append((name, colour))
    return lasers


class EmissionIndicatorBridge(QtCore.QObject):
    """Lives on the GUI thread; signals emitted on another thread reach its
    slots queued, so the indicator is only touched on the GUI thread."""

    def __init__(self, commChannel, setupInfo, indicator, parent=None):
        super().__init__(parent)
        self.__logger = initLogger(self)
        self._sharedAttrs = commChannel.sharedAttrs
        self._indicator = indicator
        self.state = EmissionState(laserColours(setupInfo))
        # Connect first, then read: a value set in between is not lost.
        self._sharedAttrs.sigAttributeSet.connect(self.onAttributeSet)
        for name, running in (('sigScanStarting', True), ('sigScanEnded', False)):
            signal = getattr(commChannel, name, None)
            if signal is not None:
                signal.connect(self.onScanStarting if running else self.onScanEnded)
        self.state.load(self._sharedAttrs.snapshot())
        self._show()

    @QtCore.Slot(object, object)
    def onAttributeSet(self, key, value):
        # The stored value, not the emitted one: a refused switch is put back
        # from inside the first emit (LaserController's slot runs first), so
        # the emitted value can arrive after the one that replaced it.
        try:
            snapshot = self._sharedAttrs.snapshot()
            if key in snapshot and self.state.update(key, snapshot[key]):
                self._show()
        except Exception as error:  # never let a slot abort the program
            self.__logger.warning(f'Emission indicator not updated: {error}')

    @QtCore.Slot()
    def onScanStarting(self):
        if self.state.setScanRunning(True):
            self._show()

    @QtCore.Slot()
    def onScanEnded(self):
        if self.state.setScanRunning(False):
            self._show()

    def _show(self):
        self._indicator.setState(self.state.kind(), self.state.onLasers(),
                                 self.state.summary(), self.state.details())


__all__ = ['EmissionIndicatorBridge', 'laserColours']
