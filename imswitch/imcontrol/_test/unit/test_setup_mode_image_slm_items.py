"""Regression coverage for independent viewer controls."""

from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.controllers.ImageController import ImageController


def test_granular_viewer_selected_layer_does_not_hide_other_layers():
    class Viewer:
        state = {
            'activeLayer': 'Cam1',
            'liveLayers': {'Cam1': True, 'IntermCam': True},
            'layers': {'Cam1': True, 'IntermCam': True, 'Overlay': True},
        }
        def __init__(self):
            self.visibility_applies = []
            self.selected = []
        def getLayerVisibilityState(self):
            return self.state
        def applyLayerVisibilityState(self, state):
            self.visibility_applies.append(state)
            return []
        def selectActiveLayer(self, layer):
            self.selected.append(layer)
            return []

    controller = ImageController.__new__(ImageController)
    controller._widget = Viewer()
    snap = controller.getComponentState()
    projected = controller.selectSetupModeStateItems(
        snap, selectedItems=['active_layer', 'live/Cam1/visible']
    )
    assert projected == {
        'activeLayer': 'Cam1', 'liveLayers': {'Cam1': True}, 'layers': {},
    }
    controller.applySetupModeState(
        snap, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['active_layer'],
    )
    assert controller._widget.selected == ['Cam1']
    assert controller._widget.visibility_applies == [
        {'activeLayer': 'Cam1', 'liveLayers': {}, 'layers': {}},
    ]

