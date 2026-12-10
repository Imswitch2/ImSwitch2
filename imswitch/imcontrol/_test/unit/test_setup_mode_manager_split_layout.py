"""UX regression checks for the Setup Mode Manager's compact split inspector."""

import pytest

qtpy = pytest.importorskip("qtpy")
from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

pytestmark = pytest.mark.nohardware


def test_manager_uses_resizable_inspector_and_inline_edit_actions(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    mode = {
        "name": "3D 600", "groupId": "general", "groupLabel": "Mode",
        "description": "Test configuration", "shortcut": "",
        "createdAt": "2026-11-24T09:00:00", "updatedAt": "2026-11-26T09:00:00",
        "requirements": {"path": "ML"},
        "requirementCandidates": {"path": ["ML"], "plane": ["Sample", "Intermediate"]},
        "requirementLabels": ["Imaging path: ML"],
        "includedComponents": ["FlipMirror"], "savedComponents": ["FlipMirror"],
        "availableComponents": {"FlipMirror": {"allowed": True}},
        "controls": [{
            "componentName": "FlipMirror", "componentLabel": "Flip mirrors",
            "itemLabel": "All settings", "valueText": "2D / 3D: 3D",
            "included": True, "editable": False,
        }],
    }

    def inspect(dialog):
        dialog.show()
        QtWidgets.QApplication.processEvents()
        controls = widget._setupModeManagerWidgets
        splitter = controls["detailSplitter"]
        assert isinstance(splitter, QtWidgets.QSplitter)
        assert splitter.orientation() == QtCore.Qt.Vertical
        assert splitter.count() == 2
        assert not splitter.childrenCollapsible()
        previous_sizes = splitter.sizes()
        splitter.setSizes([previous_sizes[0] + 40, max(140, previous_sizes[1] - 40)])
        QtWidgets.QApplication.processEvents()
        assert splitter.sizes()[0] != previous_sizes[0]
        assert controls["updatedLabel"].text() == "Updated: 2026-11-26"
        assert "Created: 2026-11-24" in controls["updatedLabel"].toolTip()
        assert controls["groupLabel"].text() == "Mode"
        assert controls["requirementsLabel"].text() == "Imaging path: ML"
        assert controls["requirementsLabel"].y() > controls["groupLabel"].y()
        assert controls["controlsTable"].isColumnHidden(3)

        # Editing uses the same header action row; the remove column has no
        # raised grey button and is narrower than a normal table control.
        widget._beginManagerEdit()
        assert not controls["saveDraftButton"].isHidden()
        assert not controls["discardDraftButton"].isHidden()
        assert controls["editPresetButton"].text() == "Editing preset"
        assert len(widget._managerRequirementCombos) == 2
        combos = list(widget._managerRequirementCombos.values())
        # Independent requirement selectors share a single horizontal row.
        assert abs(combos[0].y() - combos[1].y()) < 5
        assert controls["requirementsEditor"].isVisible()
        assert not controls["editPresetButton"].isEnabled()
        assert controls["updatedLabel"].isHidden()
        table = controls["controlsTable"]
        remove = table.cellWidget(0, 3)
        assert isinstance(remove, QtWidgets.QToolButton)
        assert remove.width() == 18
        assert "background: transparent" in remove.styleSheet()
        assert not table.isColumnHidden(3)
        assert table.columnWidth(3) <= 24

        widget._discardManagerDraft()
        assert controls["editPresetButton"].text() == "Edit preset"
        assert not controls["updatedLabel"].isHidden()
        assert controls["saveDraftButton"].isHidden()
        dialog.close()

    monkeypatch.setattr(widget, "_execDialog", inspect)
    widget.showSetupModeManagerDialog(
        [mode], groups=[
            {"id": "general", "label": "Mode", "order": 0},
            {"id": "path", "label": "Imaging path", "order": 1},
            {"id": "plane", "label": "Observation plane", "order": 2},
        ],
        selectedName="3D 600",
    )


def test_manager_can_clear_shortcut_and_save_or_discard(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    mode = {"name": "3D", "groupId": "general", "shortcut": "F5"}
    saved = []
    widget.sigManagerSaveDraft.connect(lambda name, draft: saved.append((name, draft)))

    def inspect(dialog):
        dialog.show()
        QtWidgets.QApplication.processEvents()
        controls = widget._setupModeManagerWidgets
        clear = controls["clearShortcutButton"]
        editor = controls["shortcutEditor"]
        save = controls["saveDraftButton"]
        assert clear.isHidden()
        assert controls["shortcutLabel"].text() == "F5"

        widget._beginManagerEdit()
        assert not clear.isHidden()
        assert widget._shortcutEditorText(editor) == "F5"
        assert not save.isEnabled()
        qtbot.mouseClick(clear, QtCore.Qt.LeftButton)
        assert widget._shortcutEditorText(editor) == ""
        assert save.isEnabled()
        assert not saved  # Clearing changes only the draft.
        qtbot.mouseClick(controls["discardDraftButton"], QtCore.Qt.LeftButton)
        assert clear.isHidden()
        assert controls["shortcutLabel"].text() == "F5"
        assert not saved

        widget._beginManagerEdit()
        assert widget._shortcutEditorText(editor) == "F5"
        qtbot.mouseClick(clear, QtCore.Qt.LeftButton)
        qtbot.mouseClick(save, QtCore.Qt.LeftButton)
        assert len(saved) == 1
        name, draft = saved[0]
        assert name == "3D"
        assert draft["shortcut"] == ""

        # Acknowledge the successful save and refresh as the controller does.
        widget.finishManagerDraft()
        widget.updateSetupModeManager([{**mode, "shortcut": None}], selectedName="3D")
        assert clear.isHidden()
        assert controls["shortcutLabel"].text() == "None"
        widget._beginManagerEdit()
        assert not save.isEnabled()
        qtbot.mouseClick(clear, QtCore.Qt.LeftButton)
        assert not save.isEnabled()  # Clearing an empty shortcut is a no-op.
        widget._discardManagerDraft()
        dialog.close()

    monkeypatch.setattr(widget, "_execDialog", inspect)
    widget.showSetupModeManagerDialog([mode], selectedName="3D")
