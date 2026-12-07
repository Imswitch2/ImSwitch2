"""Every engine's participants reach the viewer when the iteration is armed,
before its backend starts -- TriggerScope included, which publishes
``sigScanBuilt`` before arming and without a scanInfoDict.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol._test.unit._napari_model_viewer import imageControllerRig, layerNames
from imswitch.imcontrol.model.managers._scan_execution import ScanExecutionCoordinator

pytestmark = pytest.mark.nohardware


def _coordinator(participants):
    detectors = Mock()
    detectors.acquire.return_value = object()
    coordinator = ScanExecutionCoordinator(detectors, Mock())
    coordinator.composeParticipants = lambda: tuple(participants)
    coordinator.scanDrivenDetectors = lambda: ('APDred', 'APDgreen')
    return coordinator


def test_the_layers_exist_when_the_iteration_is_armed_before_the_backend_starts(qapp):
    rig = imageControllerRig()
    coordinator = _coordinator(['APDred'])
    rig.master.scanExecutionCoordinator = coordinator
    coordinator.addArmListener(rig.controller._onIterationArmed)

    seen = []
    coordinator.armWithStarter(lambda: seen.append(layerNames(rig.viewer)))

    assert seen == [['Live: APDred']]
    rig.widget.close()


def test_a_failing_observer_does_not_stop_the_scan(qapp):
    coordinator = _coordinator(['APDred'])
    coordinator.addArmListener(lambda participants: 1 / 0)
    started = []
    coordinator.armWithStarter(lambda: started.append(True))
    assert started == [True]


def test_the_controller_registers_and_removes_its_listener(qapp):
    coordinator = _coordinator(['APDred'])
    rig = imageControllerRig()
    from unittest.mock import patch
    from imswitch.imcontrol.controller.controllers.ImageController import ImageController
    master = SimpleNamespace(detectorsManager=rig.master.detectorsManager,
                             nidaqManager=Mock(), scanExecutionCoordinator=coordinator)
    with patch('imswitch.imcontrol.controller.controllers.ImageController.'
               'getWidgetStatePersistence', return_value=Mock()):
        controller = ImageController(SimpleNamespace(detectors={}, viewer=None), Mock(),
                                     master, widget=rig.widget, factory=Mock(),
                                     moduleCommChannel=Mock())
    assert controller._onIterationArmed in coordinator._armListeners
    controller.closeEvent()
    assert controller._onIterationArmed not in coordinator._armListeners
    rig.widget.close()
