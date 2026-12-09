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

def test_viewer_update_full_replaces_visibility_and_selected_layer():
    """Updating an entire viewer must not preserve its obsolete layer state."""
    controller = ImageController.__new__(ImageController)
    old = {
        'activeLayer': 'Live: CAM',
        'liveLayers': {'CAM': True, 'IntermPlaneCam': False},
        'layers': {'Live: CAM': True, 'Live: IntermPlaneCam': False},
    }
    captured = {
        'activeLayer': 'Live: IntermPlaneCam',
        'liveLayers': {'CAM': False, 'IntermPlaneCam': True},
        'layers': {},
    }
    merged = controller.mergeSetupModeState(old, captured, selectedParts=None)
    assert merged == captured
    assert merged is not captured
    assert old['activeLayer'] == 'Live: CAM'


def test_viewer_partial_update_ignores_duplicate_legacy_live_layers():
    class Viewer:
        def getLayerVisibilityState(self):
            return {
                'activeLayer': 'Live: CAM',
                'liveLayers': {'CAM': True, 'IntermPlaneCam': False},
                'layers': {'Live: CAM': False, 'Live: IntermPlaneCam': True,
                           'Overlay': True},
            }

        def getSelectableLayerNames(self):
            return ['Live: CAM', 'Live: IntermPlaneCam', 'Overlay']

    controller = ImageController.__new__(ImageController)
    controller._widget = Viewer()
    snap = controller.getComponentState()
    item_ids = {item.id for item in controller.getSetupModeStateItems()}
    assert 'live/CAM/visible' in item_ids
    assert 'live/IntermPlaneCam/visible' in item_ids
    assert 'layer/Overlay/visible' in item_ids
    assert 'layer/Live: CAM/visible' not in item_ids
    values = controller.getSetupModeStateItemValues(snap)
    assert 'layer/Live: CAM/visible' not in values

    partial = controller.mergeSetupModeState(
        snap, {'activeLayer': 'Live: IntermPlaneCam',
               'liveLayers': {'CAM': False, 'IntermPlaneCam': True},
               'layers': {}}, selectedParts=['active_layer', 'live/CAM/visible'],
    )
    assert partial['activeLayer'] == 'Live: IntermPlaneCam'
    assert partial['liveLayers'] == {'CAM': False, 'IntermPlaneCam': False}
    assert partial['layers'] == snap['layers']
    # Empty explicit selection is a no-op; it must not mean "All settings".
    assert controller.mergeSetupModeState(snap, {'layers': {}}, selectedParts=[]) == snap


def test_live_camera_remains_editable_as_active_layer():
    class Viewer:
        def getLayerVisibilityState(self):
            return {'activeLayer': 'Live: CAM', 'liveLayers': {'CAM': True}, 'layers': {}}

        def getSelectableLayerNames(self):
            return ['Live: CAM', 'Live: IntermPlaneCam']

    controller = ImageController.__new__(ImageController)
    controller._widget = Viewer()
    items = {item.id: item for item in controller.getSetupModeStateItems()}
    choices = items['active_layer'].editor['choices']
    assert {item['value'] for item in choices} == {
        'Live: CAM', 'Live: IntermPlaneCam',
    }
    patched = controller.patchSetupModeStateItemValues(
        controller.getComponentState(), {'active_layer': 'Live: IntermPlaneCam'}
    )
    assert patched['activeLayer'] == 'Live: IntermPlaneCam'
