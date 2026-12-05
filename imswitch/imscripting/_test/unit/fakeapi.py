"""A small stand-in for a live ``api`` object, built the way ImControl
builds its own (``generateAPI`` over controllers with ``@APIExport``
methods), for the editor and API browser tests."""
from typing import List

from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcommon.model import APIExport, generateAPI, pythontools
from imswitch.imscripting.model import getActionsScope


class LaserController:
    @APIExport()
    def getLaserNames(self) -> List[str]:
        """ Returns the device names of all lasers. """
        return ['488', '640']

    @APIExport(runOnUIThread=True)
    def setLaserValue(self, laserName: str, value: float) -> None:
        """ Sets the value of the specified laser, in the units that the
        laser uses. """

    @APIExport(runOnUIThread=True)
    def setLaserActive(self, laserName: str, active: bool) -> None:
        """ Sets whether the specified laser is powered on. """


class PositionerController:
    @APIExport()
    def getPositionerNames(self) -> List[str]:
        """ Returns the device names of all positioners. """
        return ['Stage']

    @APIExport()
    def getPositionerAxes(self, positionerName: str) -> List[str]:
        """ Returns the axes of the specified positioner. """
        return ['X', 'Y'] if positionerName == 'Stage' else []

    @APIExport(runOnUIThread=True)
    def movePositioner(self, positionerName: str, axis: str, dist: float) -> None:
        """ Moves the specified positioner axis by the specified number of
        micrometers. """


class DetectorsController:
    @APIExport()
    def getDetectorNames(self) -> List[str]:
        """ Returns the device names of all detectors. """
        return ['Camera']

    @APIExport(runOnUIThread=True)
    def snapImage(self, output: bool = False, toLiveView: bool = False):
        """ Takes a snap of the selected detectors. """

    @APIExport()
    def undocumentedCall(self, count: int, *, label='x'):
        pass


class MainWindow:
    @APIExport(runOnUIThread=True)
    def setCurrentModule(self, moduleId: str) -> None:
        """ Sets the currently displayed module to the module with the
        specified ID (e.g. "imcontrol"). """


def fakeScope():
    """The script scope ImScrMainController builds, with the fake API."""
    channel = ModuleCommunicationChannel()
    imcontrol = generateAPI([LaserController(), PositionerController(), DetectorsController()])
    scope = {
        'moduleCommChannel': channel,
        'mainWindow': generateAPI([MainWindow()]),
        'controllers': pythontools.dictToROClass({}),
        'api': pythontools.dictToROClass({'imcontrol': imcontrol}),
    }
    scope.update(getActionsScope(scope.copy()))
    return scope
