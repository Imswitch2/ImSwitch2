"""Qt regressions for inline editor spacing in Setup Mode controlled settings."""

import pytest

pytest.importorskip('qtpy')
from qtpy import QtWidgets

from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

pytestmark = pytest.mark.nohardware


def test_manager_edit_rows_fit_comboboxes_and_both_roi_editor_modes(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    table = QtWidgets.QTableWidget()
    qtbot.addWidget(table)
    table.setColumnCount(4)
    table.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
    table.resize(1000, 450)
    widget._setupModeManagerWidgets = {'controlsTable': table}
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
    table.show()
    QtWidgets.QApplication.processEvents()
    view_heights = [table.rowHeight(i)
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

    assert isinstance(table, QtWidgets.QTableWidget)
    assert table.rowCount() == len(controls)
    assert table.verticalHeader().sectionResizeMode(0) == QtWidgets.QHeaderView.Fixed
    for index in range(len(controls)):
        editor = table.cellWidget(index, 2)
        remove = table.cellWidget(index, 3)
        rect = table.visualRect(table.model().index(index, 0))
        assert editor is not None
        assert remove is not None
        assert rect.height() >= view_heights[index]
        assert table.rowHeight(index) >= widget._managerControlEditorHeight(editor) + 6
        assert table.item(index, 2).text() == ""  # Editor is sole visible value
        assert table.rowHeight(index) >= table.fontMetrics().height() + 16
        if index:
            previous = table.visualRect(table.model().index(index - 1, 0))
            assert previous.bottom() < rect.top()

    # Switching Fixed/Follow changes which ROI child controls are visible.
    # The reserved row must accommodate either state without another pass.
    for index in (2, 3):
        editor = table.cellWidget(index, 2)
        source = editor.findChildren(QtWidgets.QComboBox)[0]
        for kind in ('fixed', 'follow'):
            source.setCurrentIndex(source.findData(kind))
            QtWidgets.QApplication.processEvents()
            assert table.rowHeight(index) >= (
                widget._managerControlEditorHeight(editor) + 6
            )
