"""Run works on first start: the shipped default setup, hardware-free.

``example_no_hardware.json`` is preselected on a first start. Its Scan panel
is the Advanced one, on simulated galvos, a simulated APD imaging a virtual
sample and one switchable laser; the panel opens with values that scan as
they stand. Here the real master controller, the real controller and the real
panel are built from the shipped file (only the napari window, which needs
OpenGL, is missing), the panel's first-start values are left untouched, and
the scan runs.
"""
import json
import time

import numpy as np
import pytest
from qtpy import QtTest

from imswitch.imcontrol._test import optionsBasic
from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.controller.basecontrollers import ImConWidgetControllerFactory
from imswitch.imcontrol.controller.controllers.ScanControllerAdvanced import (
    ScanControllerAdvanced,
)
from imswitch.imcontrol.view import ViewSetupInfo
from imswitch.imcontrol.view.widgets.ScanWidgetAdvanced import ScanWidgetAdvanced

from .test_simple_point_scan_controller import _Main

DEFAULT = 'imswitch/_data/user_defaults/imcontrol_setups/example_no_hardware.json'


class FirstStartRig:
    def __init__(self):
        self.setup = ViewSetupInfo.from_json(open(DEFAULT).read())
        self.main = _Main()
        self.channel = CommunicationChannel(self.main, self.setup)
        self.master = MasterController(self.setup, self.channel, self.main._moduleCommChannel)
        self.factory = ImConWidgetControllerFactory(
            self.setup, self.master, self.channel, self.main._moduleCommChannel)
        self.widget = ScanWidgetAdvanced(optionsBasic)
        self.scan = self.factory.createController(ScanControllerAdvanced, self.widget)
        self.main.controllers['Scan'] = self.scan
        self.ended = []
        self.rejections = []
        self.channel.sigScanEnded.connect(lambda *a: self.ended.append(1))
        self.channel.sigScanRequestRejected.connect(self.rejections.append)

    def close(self):
        try:
            self.factory.closeAllCreatedControllers(waitTimeoutS=5.0)
        finally:
            self.master.closeEvent()


@pytest.fixture
def rig(qtbot):
    rig = FirstStartRig()
    yield rig
    rig.close()


def test_the_default_setup_is_a_simulated_point_scanner_beside_the_cameras():
    setup = json.loads(open(DEFAULT).read())
    assert setup['scan']['scanWidgetType'] == 'Advanced'
    assert setup['nidaq']['simulation'] is True
    assert {'Scan', 'Laser'} <= set(setup['availableWidgets'])
    managers = sorted(info['managerName'] for info in setup['detectors'].values())
    assert managers == ['APDManager', 'AVManager', 'ThorCamTSIManager']
    scanning = [name for name, info in setup['positioners'].items() if info.get('forScanning')]
    assert scanning == ['Galvo X', 'Galvo Y']
    assert setup['lasers']


def test_the_panel_opens_on_a_valid_scan(rig):
    """Seen on the panel: a 2D field of a few micrometres, fine pixels, a
    short dwell, the laser on."""
    scan = rig.widget.scanPar
    assert float(scan['sizeGalvo X'].value()) > 0 and float(scan['sizeGalvo Y'].value()) > 0
    assert 0.05 <= scan['stepSizeGalvo X'].value() <= 0.2
    assert scan['stepSizeGalvo X'].isEnabled()
    assert 1e-5 <= rig.widget.getSeqTimePar() <= 1e-4      # seconds
    rig.scan.getParameters()
    assert rig.scan._digitalParameterDict['linestep_enable'] == {'Mock 488 laser': [True]}
    assert rig.scan._analogParameterDict['axis_length'][:2] == [5.0, 5.0]


def test_run_works_on_first_start(rig, qtbot):
    """The contract: untouched panel, Run, a finished scan, an image that
    shows structure."""
    rig.scan.runScanAdvanced()
    deadline = time.monotonic() + 60
    while not rig.ended and time.monotonic() < deadline:
        QtTest.QTest.qWait(50)
    assert rig.rejections == [], rig.rejections
    assert rig.ended, 'the scan did not end'
    image = np.array(rig.master.detectorsManager['Mock point detector']._image, dtype=float)
    assert image.ndim >= 2 and image.shape[-1] > 10 and image.shape[-2] > 10
    assert np.isfinite(image).all()
    assert image.std() > 0.05 * image.mean() > 0
