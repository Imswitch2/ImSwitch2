import numpy as np

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices.status import backend_attribute
from .DetectorManager import DetectorManager, DetectorAction, DetectorNumberParameter, DetectorListParameter


class AVManager(DetectorManager):
    """ The no-hardware camera: serves synthetic frames from ``MockCameraTIS``.

    No video driver is bundled -- the Allied Vision interface this manager once
    wrapped was removed upstream in 2022 -- so every ``cameraListIndex`` loads
    the mock. It is what the shipped no-hardware setups and tests use, and it
    says so in its model name, so a recording made from it cannot be mistaken
    for one from a real camera.

    Manager properties:

    - ``cameraListIndex`` -- the camera's index in the Allied Vision camera list (list
      indexing starts at 0); set this string to an invalid value, e.g. the
      string "mock" to load a mocker
    - ``av`` -- dictionary of Allied Vision camera properties
    - ``cameraPixelSizeUm`` -- optically effective (sample-plane) pixel size in
      micrometers, i.e. physical sensor pitch divided by total optical
      magnification. Exposed at runtime as the 'Camera pixel size' detector
      parameter. Default: 0.15 µm.
    - ``mockSample`` -- the mock camera images a virtual sample through a
      camera modality (widefield, SIM, SMLM, light sheet), its field moved by
      the ``stage`` positioners and lit by the ``excitation`` lasers as they
      are set; see ``virtual_microscope.camera`` and
      ``docs/virtual-microscope.rst``. Default: null (synthetic noise).
    - ``mockRandomSeed`` -- seed of the ``mockSample`` camera noise and
      blinking. Default: null (a fresh seed each run).
    - ``mockSensorSize`` -- the mock camera's full chip in pixels, ``[width,
      height]``. Default: ``[800, 800]``.
    """

    def __init__(self, detectorInfo, name, **_lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)

        cameraId = detectorInfo.managerProperties['cameraListIndex']
        # read only when a mock is built: a real camera never depends on it
        self._mockSensorSizeValue = detectorInfo.managerProperties.get('mockSensorSize', [800, 800])
        self._mockName = name
        self._installBackend(
            lambda: self._getAVObj(cameraId),
            self._getMockAVObj,
            label=f'Allied Vision camera {cameraId}',
            configured_mock=str(cameraId).strip().lower().startswith('mock'),
            # A detector needs its sensor size at construction: an absent
            # camera keeps a mock until a reconnect replaces it.
            use_mock_on_failure=bool(
                detectorInfo.managerProperties.get('useMockOnFailure', True)),
        )
        self._requireBackend()

        model = self._camera.model
        self._running = False
        

        for propertyName, propertyValue in detectorInfo.managerProperties['avcam'].items():
            self._camera.setPropertyValue(propertyName, propertyValue)

        fullShape = (self._camera.getPropertyValue('image_width'),
                     self._camera.getPropertyValue('image_height'))

        self.crop(hpos=0, vpos=0, hsize=fullShape[0], vsize=fullShape[1])
        self.pixel_format = self._camera.getPropertyValue("pixel_format")
        # Prepare parameters. They start at what the setup's ``avcam`` block
        # gave the camera just above: a default of 100 ms here put every AV
        # camera at 100 ms once the detector settings were applied, whatever
        # the setup said (the STORM demo's 20 ms; audit 2026-12-18).
        avcam = detectorInfo.managerProperties['avcam']
        parameters = {
            'exposure': DetectorNumberParameter(group='Misc', value=avcam.get('exposure', 100.0),
                                                valueUnits='ms', editable=True),
            'gain': DetectorNumberParameter(group='Misc', value=avcam.get('gain', 1.0),
                                            valueUnits='arb.u.', editable=True),
            'blacklevel': DetectorNumberParameter(group='Misc', value=avcam.get('blacklevel', 100.0),
                                                  valueUnits='arb.u.', editable=True),
            'image_width': DetectorNumberParameter(group='Misc', value=fullShape[0], valueUnits='arb.u.',
                        editable=False),
            'image_height': DetectorNumberParameter(group='Misc', value=fullShape[1], valueUnits='arb.u.',
                        editable=False),
            'pixel_format': DetectorListParameter(group='Misc', value='Mono12', options=['Mono8','Mono12'], editable=True),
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

        # A mock camera can image the virtual sample (simulation only).
        self._virtualCamera = None
        mockSampleProperty = detectorInfo.managerProperties.get('mockSample')
        if mockSampleProperty:
            from imswitch.imcontrol.model.virtual_microscope.camera import (
                CameraOptics, VirtualCamera,
            )
            from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
            seed = detectorInfo.managerProperties.get('mockRandomSeed')
            self._virtualCamera = VirtualCamera(
                MockSample.from_property(mockSampleProperty, require_axes=False),
                CameraOptics.from_property(mockSampleProperty, seed=seed),
                self.pixelSizeUm[-1], seed=seed,
            )
            if self._virtualCamera.optics.modality == 'smlm':
                # At the reference readout (the dye's published conditions),
                # no activation: what the Laser widget then changes.
                self.__logger.info(f'Virtual SMLM on {name}: '
                                   f'{self._virtualCamera.smlm_summary()}.')

    @property
    def imagesVirtualSample(self):
        """Whether frames come from the virtual sample: a ``mockSample`` and
        the mock camera."""
        return self._virtualCamera is not None and getattr(self._camera, 'model', '') == 'mock'

    def attachMockLaserStates(self, states):
        """The lasers as the laser controller publishes them (read-only)."""
        if self._virtualCamera is not None:
            self._virtualCamera.lasers = states

    def attachMockPositionerStates(self, positions):
        """Where the positioners are, as the positioner controller publishes
        it (read-only): the stage of the virtual sample."""
        if self._virtualCamera is not None:
            self._virtualCamera.positioners = positions

    def _virtualFrame(self):
        camera = self._camera
        rows, cols = (int(v) for v in getattr(camera, 'shape', self.shape[::-1]))
        exposure_ms = float(getattr(camera, 'exposure', 100) or 100)
        self._virtualCamera.pixel_um = float(self.pixelSizeUm[-1])
        return self._virtualCamera.frame((rows, cols), exposure_ms * 1e-3)

    def getLatestFrame(self, is_save=False):
        if self.imagesVirtualSample:
            return self._virtualFrame()
        if is_save:
            return self._camera.getLast(is_resize=False)
        else:
            # for preview purpose (speed up GUI?)
            return self._camera.getLast(is_resize=True)
            #return self._camera.getLastChunk()
            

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
        if self.imagesVirtualSample:
            return self._virtualFrame()[None]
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
        self.__logger.debug('stoplive for roi change')

    def finalize(self) -> None:
        super().finalize()
        self.__logger.debug('Safely disconnecting the camera...')
        self._camera.close()

    def crop(self, hpos, vpos, hsize, vsize):
        '''
        def cropAction():
            # self.__logger.debug(
            #     f'{self._camera.model}: crop frame to {hsize}x{vsize} at {hpos},{vpos}.'
            # )
            self._camera.setROI(hpos, vpos, hsize, vsize)

        try:
            self._performSafeCameraAction(cropAction)
        except Exception as e:
            self.__logger.error(e)
            # TODO: unsure if frameStart is needed? Try without.
        # This should be the only place where self.frameStart is changed
        
        vsize = self._camera.getPropertyValue('image_height')
        hsize = self._camera.getPropertyValue('image_width')
        '''
        self._camera.setROI(hpos, vpos, hsize, vsize)
        self._shape = (hsize, vsize)
        self._frameStart = (hpos, vpos)
        pass
    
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

    #: The Vimba camera, read from the backend holder: a reconnect replaces it.
    _camera = backend_attribute()

    @staticmethod
    def _parseMockSensorSize(value, name):
        """``mockSensorSize`` as (width, height); (800, 800) when unset."""
        if value is None:
            return (800, 800)
        try:
            width, height = (int(v) for v in value)
        except (TypeError, ValueError):
            raise ValueError(f'{name}: mockSensorSize must be [width, height] in pixels, not {value!r}') from None
        if width < 1 or height < 1:
            raise ValueError(f'{name}: mockSensorSize must be positive, not {value!r}')
        return (width, height)

    def _getMockAVObj(self):
        from imswitch.imcontrol.model.interfaces.tiscamera_mock import MockCameraTIS
        width, height = self._parseMockSensorSize(
            getattr(self, '_mockSensorSizeValue', [800, 800]), getattr(self, '_mockName', 'AV camera'))
        return MockCameraTIS(width=width, height=height)

    def _getAVObj(self, cameraId):
        """Open the real camera (or the mock for ``cameraListIndex: mock``);
        raises when it cannot be opened."""
        if str(cameraId).strip().lower().startswith('mock'):
            camera = self._getMockAVObj()
            self.__logger.info(f'Initialized mock camera, model: {camera.model}')
            return camera
        from imswitch.imcontrol.model.interfaces.avcamera import CameraAV
        self.__logger.debug(f'Trying to initialize Allied Vision camera {cameraId}')
        camera = CameraAV(cameraId)
        self.__logger.info(f'Initialized camera, model: {camera.model}')
        return camera

    def flushBuffer(self):
        self.__logger.info('Flush buffer!')
        pass 
    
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
