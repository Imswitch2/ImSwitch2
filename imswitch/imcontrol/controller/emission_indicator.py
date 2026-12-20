"""Feeds the main window's laser emission indicator from the shared
attributes (``('Laser', <name>, 'Enabled')``) the Laser panel's controller
writes. Reads only: it switches nothing and adds nothing to the Laser
controller.
"""

from qtpy import QtCore

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.guitools import colorutils
from imswitch.imcontrol.model.emission_state import EmissionState


def _laserColours(setupInfo):
    lasers = []
    for name, info in (getattr(setupInfo, 'lasers', None) or {}).items():
        wavelength = getattr(info, 'wavelength', None)
        try:
            colour = colorutils.wavelengthToHex(wavelength) if wavelength else None
        except Exception:
            colour = None
        lasers.append((name, colour))
    return lasers


class EmissionIndicatorBridge(QtCore.QObject):
    """Lives on the GUI thread; shared attributes set from another thread
    reach :meth:`onAttributeSet` queued, so the indicator is only touched on
    the GUI thread."""

    def __init__(self, sharedAttrs, setupInfo, indicator, parent=None):
        super().__init__(parent)
        self.__logger = initLogger(self)
        self._indicator = indicator
        self.state = EmissionState(_laserColours(setupInfo))
        self.state.load(sharedAttrs.snapshot())
        self._show()
        sharedAttrs.sigAttributeSet.connect(self.onAttributeSet)

    @QtCore.Slot(object, object)
    def onAttributeSet(self, key, value):
        try:
            if self.state.update(key, value):
                self._show()
        except Exception as error:  # never let a slot abort the program
            self.__logger.warning(f'Emission indicator not updated: {error}')

    def _show(self):
        self._indicator.setLasers(self.state.onLasers(), self.state.summary())


__all__ = ['EmissionIndicatorBridge']
