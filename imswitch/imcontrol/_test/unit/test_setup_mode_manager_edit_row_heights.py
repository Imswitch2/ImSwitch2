"""Qt regressions for inline editor spacing in Setup Mode controlled settings."""

import pytest

pytest.importorskip('qtpy')
from qtpy import QtWidgets

from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

pytestmark = pytest.mark.nohardware


def test_manager_edit_rows_fit_comboboxes_and_both_roi_editor_modes(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    tree = QtWidgets.QTreeWidget()
    qtbot.addWidget(tree)
    tree.setColumnCount(4)
    tree.resize(1000, 450)
    widget._setupModeManagerWidgets = {'controlsTree': tree}
    controls = [
        {
            'componentName': 'LeicaStand', 'componentLabel': 'Leica stand',
            'itemId': 'stand/port', 'itemLabel': 'Port',
            'value': 'Right', 'valueText': 'Right', 'valuePresent': True,
            'editable': True, 'included': True,
            'editor': {'kind': 'enum', 'choices': [
                {'label': 'Left', 'value': 'Left'},
                {'label': 'Right', 'value': 'Right'},
            ]},
        },
        {
            'componentName': 'Settings', 'componentLabel': 'Detector',
            'itemId': 'detector/current', 'itemLabel': 'Current detector',
            'value': 'CAM', 'valueText': 'CAM', 'valuePresent': True,
            'editable': True, 'included': True,
            'editor': {'kind': 'enum', 'choices': [
                {'label': 'CAM', 'value': 'CAM'},
                {'label': 'IntermPlaneCam', 'value': 'IntermPlaneCam'},
            ]},
        },
        {
            'componentName': 'Settings', 'componentLabel': 'CAM',
            'itemId': 'detector/CAM/roi', 'itemLabel': 'ROI',
            'value': {'kind': 'fixed', 'coordinates': [256, 600, 1420, 1448]},
            'valueText': 'Fixed', 'valuePresent': True,
            'editable': True, 'included': True,
            'editor': {'kind': 'roi', 'fullShape': [2048, 2048],
                       'choices': [{'label': 'Full chip', 'value': 'Full chip'},
                                   {'label': 'Main', 'value': 'Main'}]},
        },
        {
            'componentName': 'Settings', 'componentLabel': 'IntermPlaneCam',
            'itemId': 'detector/IntermPlaneCam/roi', 'itemLabel': 'ROI',
            'value': {'kind': 'follow', 'preset': 'Full chip'},
            'valueText': 'Follow Full chip', 'valuePresent': True,
            'editable': True, 'included': True,
            'editor': {'kind': 'roi', 'fullShape': [2048, 2048],
                       'choices': [{'label': 'Full chip', 'value': 'Full chip'}]},
        },
    ]
    widget._managerDraft = None
    widget._managerDraftEditors = []
    widget._populateManagerControls(controls)
    tree.show()
    QtWidgets.QApplication.processEvents()
    view_heights = [tree.visualItemRect(tree.topLevelItem(i)).height()
                    for i in range(len(controls))]

    widget._managerDraft = {
        'pendingItemValues': {},
        'selectedScopes': {
            'LeicaStand': {'kind': 'items', 'items': ['stand/port']},
            'Settings': {'kind': 'items', 'items': [
                'detector/current', 'detector/CAM/roi',
                'detector/IntermPlaneCam/roi',
            ]},
        },
    }
    widget._populateManagerControls(controls)
    QtWidgets.QApplication.processEvents()

    assert not tree.uniformRowHeights()
    for index in range(len(controls)):
        item = tree.topLevelItem(index)
        editor = tree.itemWidget(item, 2)
        remove = tree.itemWidget(item, 3)
        rect = tree.visualItemRect(item)
        assert editor is not None
        assert remove is not None
        assert rect.height() >= view_heights[index]
        assert rect.height() >= widget._managerControlEditorHeight(editor) + 6
        assert rect.height() >= tree.fontMetrics().height() + 16
        if index:
            previous = tree.visualItemRect(tree.topLevelItem(index - 1))
            assert previous.bottom() < rect.top()

    # Switching Fixed/Follow changes which ROI child controls are visible.
    # The reserved row must accommodate either state without another pass.
    for index in (2, 3):
        item = tree.topLevelItem(index)
        editor = tree.itemWidget(item, 2)
        source = editor.findChildren(QtWidgets.QComboBox)[0]
        for kind in ('fixed', 'follow'):
            source.setCurrentIndex(source.findData(kind))
            QtWidgets.QApplication.processEvents()
            assert tree.visualItemRect(item).height() >= (
                widget._managerControlEditorHeight(editor) + 6
            )
