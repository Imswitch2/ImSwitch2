import numpy as np

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices.status import backend_attribute
from imswitch.imcontrol.model.setup_migration import SIMULATE_ON_FAILURE, simulationOf
from .DetectorManager import DetectorManager, DetectorAction, DetectorNumberParameter


class PiCamManager(DetectorManager):
    """ DetectorManager for a Raspberry Pi camera served over a REST
    interface (``host`` and ``port``) and the parameters for frame extraction
    from it.

    Manager properties:

    - ``host`` -- the host name or address of the camera
    - ``port`` -- the port of the camera (format 1: ``cameraPort``)
    - ``simulate`` (device setting, beside ``managerName``) -- default
      ``"onFailure"``: a detector needs its sensor size when it is built, so a
      camera that cannot be reached is replaced by the mock until a reconnect
      finds it. ``"always"`` uses the mock without trying; ``"off"`` raises a
      device-named error instead.
    - ``cameraSettings`` -- dictionary of camera properties
    - ``cameraPixelSizeUm`` -- optically effective (sample-plane) pixel size in
      micrometers, i.e. physical sensor pitch divided by total optical
      magnification. Exposed at runtime as the 'Camera pixel size' detector
      parameter. Default: 0.15 µm.
    """

    def __init__(self, detectorInfo, name, **_lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)

        host = detectorInfo.managerProperties.get('host', '')
        port = detectorInfo.managerProperties['port']
        self._installBackend(
            lambda: self._getPiCamObj(host, port),
            self._getMockPiCamObj,
            label=f'Pi camera {host}',
            # A detector needs its sensor size at construction: by default an
            # absent camera keeps a mock until a reconnect replaces it.
            simulate=simulationOf(detectorInfo, SIMULATE_ON_FAILURE),
        )
        self._requireBackend()

        model = self._camera.model
        self._running = False
        self._adjustingParameters = False

        for propertyName, propertyValue in detectorInfo.managerProperties['cameraSettings'].items():
            self._camera.setPropertyValue(propertyName, propertyValue)

        fullShape = (self._camera.getPropertyValue('image_width'),
                     self._camera.getPropertyValue('image_height'))

        self.crop(hpos=0, vpos=0, hsize=fullShape[0], vsize=fullShape[1])

        # Prepare parameters
        parameters = {
            'exposure': DetectorNumberParameter(group='Misc', value=100, valueUnits='ms',
                                                editable=True),
            'gain': DetectorNumberParameter(group='Misc', value=1, valueUnits='arb.u.',
                                            editable=True),
            'blacklevel': DetectorNumberParameter(group='Misc', value=100, valueUnits='arb.u.',
                                            editable=True),
            'image_width': DetectorNumberParameter(group='Misc', value=fullShape[0], valueUnits='arb.u.',
                        editable=False),
            'image_height': DetectorNumberParameter(group='Misc', value=fullShape[1], valueUnits='arb.u.',
                        editable=False),
            'Camera pixel size': DetectorManager.makeCameraPixelSizeParameter(
                detectorInfo
            ),
            }            

        # Prepare actions
        actions = {
            'More properties': DetectorAction(group='Misc',
                                              func=self._camera.openPropertiesGUI)
        }

        super().__init__(detectorInfo, name, fullShape=fullShape, supportedBinnings=[1],
                         model=model, parameters=parameters, actions=actions, croppable=True)

    def getLatestFrame(self, is_save=False):
        if is_save:
            return self._camera.getLastChunk()
        else:
            return self._camera.getLast()

    def setParameter(self, name, value):
        """Sets a parameter value and returns the value.
        If the parameter doesn't exist, i.e. the parameters field doesn't
        contain a key with the specified parameter name, an error will be
        raised."""

        super().setParameter(name, value)

        value = self._camera.setPropertyValue(name, value)
        return value

    def getParameter(self, name):
        """Gets a parameter value and returns the value.
        If the parameter doesn't exist, i.e. the parameters field doesn't
        contain a key with the specified parameter name, an error will be
        raised."""

        if name not in self.parameters:
            raise AttributeError(f'Non-existent parameter "{name}" specified')

        value = self._camera.getPropertyValue(name)
        return value

    def setBinning(self, binning):
        super().setBinning(binning) 
        

    def getChunk(self):
        return self._camera.getLastChunk()

    def flushBuffers(self):
        pass

    def startAcquisition(self):
        if not self._running:
            self._camera.start_live()
            self._running = True
            self.__logger.debug('startlive')

    def stopAcquisition(self):
        if self._running:
            self._camera.suspend_live()
            self._running = False
            self.__logger.debug('suspendlive')

    def stopAcquisitionForROIChange(self):
        self._camera.stop_live()
        self._running = False
        self.__logger.debug('stoplive')

    def finalize(self) -> None:
        super().finalize()
        self.__logger.debug('Safely disconnecting the camera...')
        self._camera.close()

    def crop(self, hpos, vpos, hsize, vsize):
        if(0):
            def cropAction():
                # self.__logger.debug(
                #     f'{self._camera.model}: crop frame to {hsize}x{vsize} at {hpos},{vpos}.'
                # )
                self._camera.setROI(hpos, vpos, hsize, vsize)

            self._performSafeCameraAction(cropAction)
            # TODO: unsure if frameStart is needed? Try without.
            # This should be the only place where self.frameStart is changed
            self._frameStart = (hpos, vpos)
            # Only place self.shapes is changed
            self._shape = (hsize, vsize)
        # TODO: Reimplement

    def _performSafeCameraAction(self, function):
        """ This method is used to change those camera properties that need
        the camera to be idle to be able to be adjusted.
        """
        self._adjustingParameters = True
        wasrunning = self._running
        self.stopAcquisitionForROIChange()
        function()
        if wasrunning:
            self.startAcquisition()
        self._adjustingParameters = False

    def openPropertiesDialog(self):
        self._camera.openPropertiesGUI()

    #: The camera client, read from the backend holder: a reconnect replaces it.
    _camera = backend_attribute()

    @staticmethod
    def _getMockPiCamObj():
        from imswitch.imcontrol.model.interfaces.tiscamera_mock import MockCameraTIS
        return MockCameraTIS()

    def _getPiCamObj(self, host, port):
        """Open the real camera; raises when it cannot be reached."""
        from imswitch.imcontrol.model.interfaces.picamera import CameraPiCam
        self.__logger.debug(f'Trying to initialize PiCamera {host}')
        camera = CameraPiCam(host, port)
        self.__logger.info(f'Initialized camera, model: {camera.model}')
        return camera

    def closeEvent(self):
        self._camera.close()

# Copyright (C) ImSwitch developers 2021
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
