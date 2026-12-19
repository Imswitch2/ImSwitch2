import os
#from inspect import signature
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.model import initLogger

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.model.calibrationfolders import etMonalisaTransformsFolder
from imswitch.imcontrol.view import guitools
from imswitch.imcommon.view.guitools import naparitools
from .basewidgets import Widget#, NapariHybridWidget

_etMonalisaDir = os.path.join(dirtools.UserFileDirs.Root, 'imcontrol_etmonalisa')


class EtMonalisaWidget(Widget):
    """ Widget for controlling the etMonalisa implementation. """

    def __init__(self, *args, **kwargs):
        self.__logger = initLogger(self, instanceName='EtMonalisaWidget')
        super().__init__(*args, **kwargs)

        self.analysisDir = os.path.join(_etMonalisaDir, 'analysis_pipelines')
        self.transformDir = etMonalisaTransformsFolder()
        
        if not os.path.exists(self.analysisDir):
            os.makedirs(self.analysisDir)

        if not os.path.exists(self.transformDir):
            os.makedirs(self.transformDir)

        # add scatterplot to napari imageviewer to plot the detected coordinates 
        self.eventScatterPlot = naparitools.VispyScatterVisual(color='red', symbol='x')
        self.eventScatterPlot.hide()
        
        # add all available analysis pipelines to a dropdown list
        self.analysisPipelines = list()
        self.analysisPipelinePar = QtWidgets.QComboBox()
        for pipeline in os.listdir(self.analysisDir):
            if os.path.isfile(os.path.join(self.analysisDir, pipeline)):
                pipeline = pipeline.split('.')[0]
                self.analysisPipelines.append(pipeline)
        
        self.analysisPipelinePar.addItems(self.analysisPipelines)
        self.analysisPipelinePar.setCurrentIndex(0)

        self.__paramsExclude = ['img', 'prev_frames', 'binary_mask', 'exinfo', 'testmode']
        
        # add all available coordinate transformations to a dropdown list
        self.transformPipeline_label = QtWidgets.QLabel('Transform pipeline')
        self.transformPipeline_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.transformPipelines = list()
        self.transformPipelinePar = QtWidgets.QComboBox()
        for transform in os.listdir(self.transformDir):
            if os.path.isfile(os.path.join(self.transformDir, transform)):
                if transform.endswith('.py'):
                    transform = transform.split('.')[0]
                    self.transformPipelines.append(transform)
        
        self.transformPipelinePar.addItems(self.transformPipelines)
        self.transformPipelinePar.setCurrentIndex(0)
        
        # add all available coordinate transform coefs to a dropdown list
        self.transformCoefs_label = QtWidgets.QLabel('Transform coefficients')
        self.transformCoefs_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.transformCoefs = list()
        self.transformCoefsPar = QtWidgets.QComboBox()
        for transform in os.listdir(self.transformDir):
            if os.path.isfile(os.path.join(self.transformDir, transform)):
                if transform.endswith('.csv'):
                    transform = transform.split('.')[0]
                    self.transformCoefs.append(transform)
        
        self.transformCoefsPar.addItems(self.transformCoefs)
        self.transformCoefsPar.setCurrentIndex(0)

        # add all forAcquisition detectors in a dropdown list, for being the fastImgDetector (widefield)
        self.fastImgDetectors = list()
        self.fastImgDetectorsPar = QtWidgets.QComboBox()
        self.fastImgDetectorsPar_label = QtWidgets.QLabel('Fast detector')
        self.fastImgDetectorsPar_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        # add all lasers in a dropdown list, for being the fastImgLaser (widefield)
        self.fastImgLasers = list()
        self.fastImgLasersPar = QtWidgets.QComboBox()
        self.fastImgLasersPar_label = QtWidgets.QLabel('Fast laser')
        self.fastImgLasersPar_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        # add all experiment modes in a dropdown list
        self.experimentModes = ['Experiment','TestVisualize','TestValidate']
        self.experimentModesPar = QtWidgets.QComboBox()
        self.experimentModesPar_label = QtWidgets.QLabel('Experiment mode')
        self.experimentModesPar_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignCenter)
        self.experimentModesPar.addItems(self.experimentModes)
        self.experimentModesPar.setCurrentIndex(0)
        # add dropdown list for the type of recording I want to perform (pure scanWidget or recordingManager for timelapses with defined frequency)
        self.scanInitiation = list()
        self.scanInitiationPar = QtWidgets.QComboBox()
        self.scanInitiationPar_label = QtWidgets.QLabel('Scan type')
        self.scanInitiationPar_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)

        self.param_names = list()
        self.param_edits = list()

        self.initiateButton = guitools.BetterPushButton('Initiate etMonalisa', icon=instrumentIcon('play'))
        self.initiateButton.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        self.loadPipelineButton = guitools.BetterPushButton('Load pipeline', icon=instrumentIcon('open-folder'))
        
        self.coordTransfCalibButton = guitools.BetterPushButton('Transform calibration', icon=instrumentIcon('calibrate'))
        self.coordTransfCalibButton.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        self.recordBinaryMaskButton = guitools.BetterPushButton('Record binary mask', icon=instrumentIcon('record'))
        self.recordBinaryMaskButton.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        self.loadScanParametersButton = guitools.BetterPushButton('Load scan parameters', icon=instrumentIcon('open-folder'))
        self.setUpdatePeriodButton = guitools.BetterPushButton('Set update period', icon=instrumentIcon('timer'))
        self.setBusyFalseButton = guitools.BetterPushButton('Unlock softlock', icon=instrumentIcon('unlock'))

        self.loadScanParametersStatus = QtWidgets.QTextEdit('')
        self.loadScanParametersStatus.setEnabled(False)
        #self.loadScanParametersStatus.setTextColor(QtGui.QColor('white'))
        self.loadScanParametersStatus.setText('No scan parameters loaded.')

        self.endlessScanCheck = QtWidgets.QCheckBox('Endless')
        self.fastaxisshiftCheck = QtWidgets.QCheckBox('Fast scan axis shift')

        self.bin_thresh_label = QtWidgets.QLabel('Bin. threshold (int.)')
        self.bin_thresh_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.bin_thresh_edit = QtWidgets.QLineEdit(str(10))
        self.bin_smooth_label = QtWidgets.QLabel('Bin. smooth (px)')
        self.bin_smooth_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.bin_smooth_edit = QtWidgets.QLineEdit(str(2))
        self.update_period_label = QtWidgets.QLabel('Update period (ms)')
        self.update_period_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.update_period_edit = QtWidgets.QLineEdit(str(100))

        # help widget for coordinate transform
        self.coordTransformWidget = CoordTransformWidget(*args, **kwargs)

        # help widget for showing images from the analysis pipelines, i.e. binary masks or analysed images in live
        self.analysisHelpWidget = AnalysisWidget(*args, **kwargs)

        self.grid = QtWidgets.QGridLayout()
        self.setLayout(self.grid)

        # initialize widget controls
        currentRow = 0

        self.grid.addWidget(self.initiateButton, currentRow, 0)
        self.grid.addWidget(self.endlessScanCheck, currentRow, 1)
        self.grid.addWidget(self.experimentModesPar_label, currentRow, 2)
        self.grid.addWidget(self.experimentModesPar, currentRow, 3)
        self.grid.addWidget(self.setBusyFalseButton, currentRow, 4)

        currentRow += 1

        self.grid.addWidget(self.loadPipelineButton, currentRow, 0)
        self.grid.addWidget(self.analysisPipelinePar, currentRow, 1)
        self.grid.addWidget(self.bin_smooth_label, currentRow, 2)
        self.grid.addWidget(self.bin_smooth_edit, currentRow, 3)
        self.grid.addWidget(self.recordBinaryMaskButton, currentRow, 4, 2, 1)

        currentRow += 1

        self.grid.addWidget(self.bin_thresh_label, currentRow, 2)
        self.grid.addWidget(self.bin_thresh_edit, currentRow, 3)

        currentRow += 1

        self.grid.addWidget(self.transformPipeline_label, currentRow, 2)
        self.grid.addWidget(self.transformPipelinePar, currentRow, 3)
        self.grid.addWidget(self.coordTransfCalibButton, currentRow, 4, 2, 1)

        currentRow +=1

        self.grid.addWidget(self.transformCoefs_label, currentRow, 2)
        self.grid.addWidget(self.transformCoefsPar, currentRow, 3)

        currentRow += 1

        self.grid.addWidget(self.update_period_label, currentRow, 2)
        self.grid.addWidget(self.update_period_edit, currentRow, 3)
        self.grid.addWidget(self.setUpdatePeriodButton, currentRow, 4)

        currentRow +=1

        self.grid.addWidget(self.fastImgDetectorsPar_label, currentRow, 2)
        self.grid.addWidget(self.fastImgDetectorsPar, currentRow, 3)
        self.grid.addWidget(self.fastaxisshiftCheck, currentRow, 4)

        currentRow += 1

        self.grid.addWidget(self.fastImgLasersPar_label, currentRow, 2)
        self.grid.addWidget(self.fastImgLasersPar, currentRow, 3)

        currentRow +=1

        self.grid.addWidget(self.scanInitiationPar_label, currentRow, 2)
        self.grid.addWidget(self.scanInitiationPar, currentRow, 3)
        self.grid.addWidget(self.loadScanParametersButton, currentRow, 4)

        currentRow +=1

        self.grid.addWidget(self.loadScanParametersStatus, currentRow, 3, 2, 2)

    def initParamFields(self, parameters: dict):
        """ Initialized etMonalisa widget parameter fields. """
        # remove previous parameter fields for the previously loaded pipeline
        for param in self.param_names:
            self.grid.removeWidget(param)
            param.deleteLater()
        for param in self.param_edits:
            self.grid.removeWidget(param)
            param.deleteLater()

        # initiate parameter fields for all the parameters in the pipeline chosen
        currentRow = 2
        
        self.param_names = list()
        self.param_edits = list()
        for pipeline_param_name, pipeline_param_val in parameters.items():
            if pipeline_param_name not in self.__paramsExclude:
                # create param for input
                param_name = QtWidgets.QLabel('{}'.format(pipeline_param_name))
                param_value = pipeline_param_val.default if pipeline_param_val.default is not pipeline_param_val.empty else 0
                param_edit = QtWidgets.QLineEdit(str(param_value))
                # add param name and param to grid
                self.grid.addWidget(param_name, currentRow, 0)
                self.grid.addWidget(param_edit, currentRow, 1)
                # add param name and param to object list of temp widgets
                self.param_names.append(param_name)
                self.param_edits.append(param_edit)

                currentRow += 1

    def setFastDetectorList(self, detectorNames):
        """ Set combobox with available detectors to use for the fast method. """
        for detectorName, _ in detectorNames.items():
            self.fastImgDetectors.append(detectorName)
        self.fastImgDetectorsPar.addItems(self.fastImgDetectors)
        self.fastImgDetectorsPar.setCurrentIndex(0)

    def setFastLaserList(self, laserNames):
        """ Set combobox with available lasers to use for the fast method. """
        for laserName, _ in laserNames.items():
            self.fastImgLasers.append(laserName)
        self.fastImgLasersPar.addItems(self.fastImgLasers)
        self.fastImgLasersPar.setCurrentIndex(0)

    def setScanInitiationList(self, initiationTypes):
        """ Set combobox with types of scan initiation to use for the scan method. """
        for initiationType in initiationTypes:
            self.scanInitiation.append(initiationType)
        self.scanInitiationPar.addItems(self.scanInitiation)
        self.scanInitiationPar.setCurrentIndex(0)

    def updateCoordTransformCoeffPar(self, select=None):
        """ Update dropdown list of available coordinate transform coefficient
        parameters; ``select`` (a file just saved) is chosen when listed. """
        self.transformCoefs = list()
        self.transformCoefsPar.clear()
        for transform in os.listdir(self.transformDir):
            if os.path.isfile(os.path.join(self.transformDir, transform)):
                if transform.endswith('.csv'):
                    transform = transform.split('.')[0]
                    self.transformCoefs.append(transform)
        self.transformCoefsPar.addItems(self.transformCoefs)
        self.transformCoefsPar.setCurrentIndex(
            self.transformCoefs.index(select) if select in self.transformCoefs else 0)

    def setEventScatterData(self, x, y):
        """ Updates scatter plot of detected coordinates with new data. """
        self.eventScatterPlot.setData(x=x, y=y)
        
    def setEventScatterVisible(self, visible):
        """ Updates visibility of scatter plot. """
        pass
        #self.eventScatterPlot.setVisible(visible)

    def getEventScatterPlot(self):
        return self.eventScatterPlot

    def launchHelpWidget(self, widget, init=True):
        """ Launch the help widget. """
        if init:
            widget.show()
        else:
            widget.hide()


class AnalysisWidget(Widget):
    """ Pop-up widget for the live analysis images or binary masks. """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.imgVbWidget = pg.GraphicsLayoutWidget()
        self.imgVb = self.imgVbWidget.addViewBox(row=1, col=1)

        self.img = pg.ImageItem(axisOrder = 'row-major')
        self.img.setTransform(self.img.transform().translate(-0.5, -0.5))

        self.scatter = pg.ScatterPlotItem()

        self.imgVb.addItem(self.img)
        self.imgVb.setAspectLocked(True)
        self.imgVb.addItem(self.scatter)

        self.info_label = QtWidgets.QLabel('<image info>')
        
        self.grid = QtWidgets.QGridLayout()
        self.setLayout(self.grid)
        self.grid.addWidget(self.info_label, 0, 0)
        self.grid.addWidget(self.imgVbWidget, 1, 0)


class CoordTransformWidget(Widget):
    """ Pop-up widget for the coordinate transform between the two etMonalisa modalities. """

    def __init__(self, *args, setupSummary=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.loadLoResButton = guitools.BetterPushButton('Load low-res calibration image', icon=instrumentIcon('import'))
        self.loadHiResButton = guitools.BetterPushButton('Load high-res calibration image', icon=instrumentIcon('import'))
        self.autoCalibButton = guitools.BetterPushButton('Auto-detect && match beads', icon=instrumentIcon('beads'))
        self.saveCalibButton = guitools.BetterPushButton('Save calibration', icon=instrumentIcon('save'))
        self.resetCoordsButton = guitools.BetterPushButton('Reset coordinates', icon=instrumentIcon('crosshair'))
        self.autoCalibStatusLabel = QtWidgets.QLabel('')
        self.autoCalibStatusLabel.setWordWrap(True)

        self.napariViewerLo = naparitools.EmbeddedNapari(setupSummary=setupSummary)
        self.napariViewerHi = naparitools.EmbeddedNapari(setupSummary=setupSummary)

        # add points layers to the viewer
        self.pointsLayerLo = self.napariViewerLo.add_points(name="lo_points", symbol='ring', size=20, face_color='green', border_color='green')
        self.pointsLayerTransf = self.napariViewerHi.add_points(name="transf_points", symbol='cross', size=20, face_color='red', border_color='red')
        self.pointsLayerHi = self.napariViewerHi.add_points(name="hi_points", symbol='ring', size=20, face_color='green', border_color='green')

        self.grid = QtWidgets.QGridLayout()
        self.setLayout(self.grid)

        # initialize the controls for the coordinate transform help widget
        currentRow = 0
        self.grid.addWidget(self.loadLoResButton, currentRow, 0)
        self.grid.addWidget(self.loadHiResButton, currentRow, 1)

        currentRow += 1
        self.grid.addWidget(self.napariViewerLo.get_widget(), currentRow, 0)
        self.grid.addWidget(self.napariViewerHi.get_widget(), currentRow, 1)

        currentRow += 1
        self.grid.addWidget(self.autoCalibButton, currentRow, 0)
        self.grid.addWidget(self.autoCalibStatusLabel, currentRow, 1)

        currentRow += 1
        self.grid.addWidget(self.saveCalibButton, currentRow, 0)
        self.grid.addWidget(self.resetCoordsButton, currentRow, 1)
