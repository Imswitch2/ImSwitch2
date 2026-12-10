from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.view.guitools import BetterPushButton
from .basewidgets import Widget
from .SetupModeBindingEditor import addBindingSourceControls
from .SetupModeValueEditor import editCompoundValue
from ...controller.setup_mode_value_fields import formatCompoundValue
from ...controller.setup_mode_bindings import scopeCaptureOptions
from ._toolbuttons import TRANSPARENT_TOOL_BUTTON_STYLE, makeReloadToolButton


_CANCELLED_SETUP_VALUE = object()
_CAPTURE_CURRENT_SETUP_VALUE = '__imswitch_capture_current_setup_value__'


class SetupModesWidget(Widget):
    """Compact widget for saving and applying named setup modes."""

    _transparentToolButtonStyle = TRANSPARENT_TOOL_BUTTON_STYLE

    inspectDialogFontPointSize = 10

    sigUpdateMode = QtCore.Signal()
    sigSaveAsMode = QtCore.Signal()
    sigNewMode = QtCore.Signal()
    sigManagerNewMode = QtCore.Signal(str)
    sigModeSelected = QtCore.Signal(str)
    sigGroupModeSelected = QtCore.Signal(str, str)
    sigReloadMode = QtCore.Signal()
    sigGroupReloadMode = QtCore.Signal(str)
    sigGroupUpdateMode = QtCore.Signal(str)
    sigInspectModes = QtCore.Signal()
    sigManagerLoadMode = QtCore.Signal(str)
    sigManagerUpdateMode = QtCore.Signal(str)
    sigManagerComponentsMode = QtCore.Signal(str)
    sigManagerEditDescription = QtCore.Signal(str)
    sigManagerRenameMode = QtCore.Signal(str)
    sigManagerDuplicateMode = QtCore.Signal(str)
    sigManagerSetShortcut = QtCore.Signal(str)
    sigManagerDeleteMode = QtCore.Signal(str)
    sigManagerMoveModeGroup = QtCore.Signal(str)
    sigManagerCreateGroup = QtCore.Signal()
    sigManagerRenameGroup = QtCore.Signal(str)
    sigManagerMoveGroup = QtCore.Signal(str, int)
    sigManagerSetGroupVisible = QtCore.Signal(str, bool)
    sigManagerDeleteGroup = QtCore.Signal(str)
    sigManagerEditGroupControls = QtCore.Signal(str)
    sigManagerEditRequirements = QtCore.Signal(str)
    sigManagerEditControlValue = QtCore.Signal(str, str, str, object)
    sigManagerSaveDraft = QtCore.Signal(str, object)
    sigRenameMode = QtCore.Signal()
    sigDuplicateMode = QtCore.Signal()
    sigSetShortcut = QtCore.Signal()
    sigSafetySettings = QtCore.Signal()
    sigDeleteMode = QtCore.Signal()
    sigRevealFolder = QtCore.Signal()
    sigSmartMicroscopyRoles = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._modeSummaries = {}
        self._groupSummaries = {}
        self._groupRows = {}
        self._backendAvailable = False
        self._setupModeManagerDialog = None
        self._setupModeManagerWidgets = {}
        self._setupModeManagerDetails = {}
        self._setupModeManagerGroups = []
        self._setupModeManagerActiveNames = {}
        self._setupModeManagerStatuses = {}
        self._managerDraft = None
        self._managerDraftEditors = []
        self._managerRequirementCombos = {}

        self.setMinimumWidth(260)

        mainLayout = QtWidgets.QVBoxLayout(self)
        mainLayout.setContentsMargins(6, 6, 6, 6)
        mainLayout.setSpacing(6)

        title = QtWidgets.QLabel("Setup Modes")
        title.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        font = title.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 4)
        title.setFont(font)
        title.setContentsMargins(0, 6, 0, 2)

        self.modeWarningButton = QtWidgets.QToolButton()
        self.modeWarningButton.setIcon(instrumentIcon('warning'))
        self.modeWarningButton.setStyleSheet(self._transparentToolButtonStyle)
        self.modeWarningButton.setAutoRaise(True)
        self.modeWarningButton.setFixedSize(20, 20)
        self.modeWarningButton.setToolTip(
            "Selecting a mode immediately applies saved hardware settings."
        )

        titleLayout = QtWidgets.QHBoxLayout()
        titleLayout.setContentsMargins(0, 0, 0, 0)
        titleLayout.addWidget(title)
        titleLayout.addWidget(self.modeWarningButton)
        titleLayout.addStretch(1)

        separator = QtWidgets.QFrame()
        separator.setFrameShape(QtWidgets.QFrame.HLine)
        separator.setFrameShadow(QtWidgets.QFrame.Sunken)
        separator.setMaximumHeight(12)

        controlsWidget = QtWidgets.QWidget()
        layout = QtWidgets.QGridLayout(controlsWidget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(4)
        layout.setVerticalSpacing(0)

        self.modeLabel = QtWidgets.QLabel("Mode:")
        self.modeCombo = QtWidgets.QComboBox()
        self.modeCombo.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Fixed
        )
        self.modeCombo.view().setMouseTracking(True)
        self.modeCombo.wheelEvent = lambda event: None

        self.infoButton = QtWidgets.QToolButton()
        self.infoButton.setIcon(instrumentIcon('info'))
        self.infoButton.setAutoRaise(True)
        self.infoButton.setFixedSize(18, 18)
        self.infoButton.setToolTip("Open setup mode manager")
        self.infoButton.setStyleSheet(self._transparentToolButtonStyle)
        self.reloadButton = makeReloadToolButton(self, "Reload selected mode")
        self.updateButton = BetterPushButton("Update", icon=instrumentIcon('refresh'))
        self.moreButton = QtWidgets.QToolButton()
        self.moreButton.setText("More")
        self.moreButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)

        self.moreMenu = QtWidgets.QMenu(self.moreButton)
        self.newModeAction = self.moreMenu.addAction("New preset…")
        self.saveAsAction = self.moreMenu.addAction("Save current settings as preset…")
        self.manageModesAction = self.moreMenu.addAction("Manage presets…")
        self.moreMenu.addSeparator()
        self.selectedModeHeader = self.moreMenu.addAction("Selected Mode preset")
        self.selectedModeHeader.setEnabled(False)
        self.renameAction = self.moreMenu.addAction("Rename selected Mode preset…")
        self.duplicateAction = self.moreMenu.addAction("Duplicate selected Mode preset…")
        self.shortcutAction = self.moreMenu.addAction("Shortcut for selected Mode preset…")
        self.moreMenu.addSeparator()
        self.smartMicroscopyRolesAction = self.moreMenu.addAction("Smart microscopy roles...")
        self.safetySettingsAction = self.moreMenu.addAction("Safety settings...")
        self.revealFolderAction = self.moreMenu.addAction("Open modes folder")
        self.moreMenu.addSeparator()
        self.deleteAction = self.moreMenu.addAction("Delete selected Mode preset")
        self.moreButton.setMenu(self.moreMenu)

        self.controlsLayout = layout
        layout.addWidget(self.modeLabel, 0, 0)
        layout.addWidget(self.modeCombo, 0, 1)
        layout.addWidget(self.reloadButton, 0, 3)
        layout.addWidget(self.updateButton, 0, 4)
        titleLayout.addWidget(self.infoButton)
        titleLayout.addWidget(self.moreButton)
        layout.setColumnStretch(1, 1)

        mainLayout.addLayout(titleLayout)
        mainLayout.addWidget(separator)
        mainLayout.addWidget(controlsWidget)
        mainLayout.addStretch(1)

        self._groupRows["general"] = {
            "label": self.modeLabel,
            "combo": self.modeCombo,
            "reloadButton": self.reloadButton,
            "updateButton": self.updateButton,
            "dynamic": False,
        }

        self.modeCombo.currentIndexChanged.connect(self._onModeIndexChanged)
        self.modeCombo.activated.connect(self._onModeActivated)
        self.infoButton.clicked.connect(self.sigInspectModes)
        self.reloadButton.clicked.connect(self.sigReloadMode)
        self.updateButton.clicked.connect(self.sigUpdateMode)
        self.newModeAction.triggered.connect(self.sigNewMode)
        self.saveAsAction.triggered.connect(self.sigSaveAsMode)
        self.manageModesAction.triggered.connect(self.sigInspectModes)
        self.renameAction.triggered.connect(self.sigRenameMode)
        self.duplicateAction.triggered.connect(self.sigDuplicateMode)
        self.shortcutAction.triggered.connect(self.sigSetShortcut)
        self.smartMicroscopyRolesAction.triggered.connect(self.sigSmartMicroscopyRoles)
        self.safetySettingsAction.triggered.connect(self.sigSafetySettings)
        self.deleteAction.triggered.connect(self.sigDeleteMode)
        self.revealFolderAction.triggered.connect(self.sigRevealFolder)

        self.setBackendAvailable(False)
        self.setModes([])

        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Maximum)
        self.setMaximumHeight(105)

    def setBackendAvailable(self, available):
        self._backendAvailable = bool(available)
        self.saveAsAction.setEnabled(self._backendAvailable)
        self.revealFolderAction.setEnabled(self._backendAvailable)
        self._updateModeControls()

    def setModes(self, modeSummaries, selectedName=None):
        """Compatibility wrapper for the original single-group UI."""
        self.setModeGroups(
            [{
                "id": "general",
                "label": "Mode",
                "order": 0,
                "showInCompactWidget": True,
            }],
            [dict(summary, groupId=summary.get("groupId", "general"))
             for summary in modeSummaries],
            {"general": selectedName} if selectedName else {},
        )

    def setModeGroups(self, groups, modeSummaries, selectedNames=None, statuses=None):
        selectedNames = selectedNames or {}
        self._modeSummaries = {
            summary["name"]: summary for summary in modeSummaries
            if summary.get("name")
        }
        self._groupSummaries = {
            group["id"]: dict(group) for group in groups if group.get("id")
        }

        visibleGroups = [
            group for group in sorted(groups, key=lambda item: item.get("order", 0))
            if group.get("showInCompactWidget", True)
        ]
        if not any(group.get("id") == "general" for group in visibleGroups):
            general = self._groupSummaries.get("general")
            if general:
                visibleGroups.insert(0, general)

        self._rebuildDynamicGroupRows(visibleGroups)

        modesByGroup = {}
        for summary in modeSummaries:
            modesByGroup.setdefault(summary.get("groupId", "general"), []).append(summary)

        statuses = statuses or {}
        for group in visibleGroups:
            groupId = group["id"]
            row = self._groupRows[groupId]
            label = row["label"]
            combo = row["combo"]
            label.setText(f'{group.get("label", groupId)}:')
            combo.blockSignals(True)
            combo.clear()
            groupModes = modesByGroup.get(groupId, [])
            if groupModes:
                combo.addItem("", None)
                for summary in groupModes:
                    combo.addItem(
                        summary.get("displayName", summary["name"]),
                        summary["name"],
                    )
                    combo.setItemData(
                        combo.count() - 1,
                        self._modeTooltipText(summary),
                        QtCore.Qt.ToolTipRole,
                    )
            else:
                combo.addItem("No saved modes", None)

            selectedName = selectedNames.get(groupId)
            if selectedName:
                index = combo.findData(selectedName)
                if index >= 0:
                    combo.setCurrentIndex(index)
            self._setGroupStatus(groupId, selectedName, statuses.get(groupId))
            combo.blockSignals(False)
            current = combo.currentData()
            groupLabel = group.get('label', groupId)
            row['reloadButton'].setToolTip(
                f'Reapply {current} ({groupLabel})' if current else f'No {groupLabel} preset selected'
            )
            row['updateButton'].setToolTip(
                f'Update {current} from current settings (only controls of {groupLabel})'
                if current else f'No {groupLabel} preset selected'
            )

        self._updateInfoButton()
        self._updateModeControls()
        self.setMaximumHeight(105 + max(0, len(visibleGroups) - 1) * 30)

    def _setGroupStatus(self, groupId, selectedName, status):
        """Update one selector's status without rebuilding its choices."""
        row = self._groupRows.get(groupId)
        if row is None:
            return
        combo = row['combo']
        if selectedName:
            index = combo.findData(selectedName)
            summary = self._modeSummaries.get(selectedName)
            if index >= 0 and summary is not None:
                label = summary.get('displayName', summary['name'])
                suffix = {'modified': ' [modified]',
                          'unverified': ' [unverified]',
                          'selected': ' [selected]'}.get(status, '')
                combo.setItemText(index, label + suffix)
        combo.setToolTip({
            'applied': 'Applied: controlled settings match the current state.',
            'modified': 'Modified: controlled settings differ from the saved preset.',
            'unverified': 'Unverified: some settings could not be checked reliably.',
            'selected': 'Selected: this preset has not been applied in this session.',
        }.get(status, 'Select a preset to apply its settings.'))

    def setModeStatuses(self, statuses, *, selectedNames=None, activeNames=None):
        """Refresh read-only status badges without rebuilding controls or drafts.

        Runtime notifications change the current state, not saved mode definitions;
        neither the preset list nor its inline editors should be recreated.
        """
        selectedNames = selectedNames or {}
        for groupId, row in self._groupRows.items():
            combo = row['combo']
            combo.blockSignals(True)
            try:
                self._setGroupStatus(groupId, selectedNames.get(groupId),
                                     statuses.get(groupId))
            finally:
                combo.blockSignals(False)
        self._updateManagerStatuses(statuses, selectedNames, activeNames or {})

    def _updateManagerStatuses(self, statuses, selectedNames, activeNames):
        """Update Manager status labels in place, preserving any active draft."""
        if self._setupModeManagerDialog is None:
            return
        self._setupModeManagerStatuses = dict(statuses)
        self._setupModeManagerSelectedNames = dict(selectedNames)
        self._setupModeManagerActiveNames = dict(activeNames)
        modeList = self._setupModeManagerWidgets.get('modeList')
        if modeList is None:
            return
        for row in range(modeList.count()):
            item = modeList.item(row)
            name = item.data(QtCore.Qt.UserRole)
            if name is None:
                continue
            details = self._setupModeManagerDetails.get(name)
            if details is None:
                continue
            groupId = details.get('groupId', 'general')
            selected = name == selectedNames.get(groupId)
            active = name == activeNames.get(groupId)
            status = statuses.get(groupId) if selected else None
            statusText = {
                'applied': 'Applied', 'modified': 'Modified',
                'unverified': 'Unverified', 'selected': 'Selected',
            }.get(status, 'Applied' if active else '')
            label = details.get('displayName') or name
            item.setText(f'  {label} ({statusText})' if statusText else f'  {label}')
            font = item.font()
            font.setBold(bool(status or active))
            item.setFont(font)
            item.setToolTip({
                'applied': 'Applied: all controlled settings match.',
                'modified': 'Modified: controlled settings differ.',
                'unverified': 'Unverified: hardware or state not fully checked.',
                'selected': 'Selected, not applied in this session.',
            }.get(status, 'Last cleanly applied preset.' if active else ''))
        name = self.getSetupModeManagerSelectedName()
        details = self._setupModeManagerDetails.get(name)
        activeLabel = self._setupModeManagerWidgets.get('activeLabel')
        if activeLabel is not None and details is not None:
            groupId = details.get('groupId', 'general')
            status = (statuses.get(groupId) if name == selectedNames.get(groupId)
                      else 'applied' if name == activeNames.get(groupId) else None)
            activeLabel.setVisible(bool(status))
            if status:
                activeLabel.setText(status.capitalize())
                activeLabel.setToolTip({
                    'applied': 'Controlled settings match the saved preset.',
                    'modified': 'Some controlled settings differ from saved values.',
                    'unverified': 'Some settings could not be verified.',
                    'selected': 'Selected but not fully applied.',
                }.get(status, ''))

    def _rebuildDynamicGroupRows(self, visibleGroups):
        wantedIds = {group["id"] for group in visibleGroups}
        for groupId, row in list(self._groupRows.items()):
            if groupId == "general" or groupId in wantedIds:
                continue
            if row.get("dynamic"):
                for widget in (
                    row.get("label"), row.get("combo"),
                    row.get("reloadButton"), row.get("updateButton"),
                ):
                    if widget is not None:
                        self.controlsLayout.removeWidget(widget)
                        widget.deleteLater()
                self._groupRows.pop(groupId, None)

        rowIndex = 0
        for group in visibleGroups:
            groupId = group["id"]
            if groupId == "general":
                row = self._groupRows["general"]
                for widget in (row["label"], row["combo"],
                               row["reloadButton"], row["updateButton"]):
                    self.controlsLayout.removeWidget(widget)
                self.controlsLayout.addWidget(row["label"], rowIndex, 0)
                self.controlsLayout.addWidget(row["combo"], rowIndex, 1)
                self.controlsLayout.addWidget(row["reloadButton"], rowIndex, 3)
                self.controlsLayout.addWidget(row["updateButton"], rowIndex, 4)
            else:
                row = self._groupRows.get(groupId)
                if row is None:
                    label = QtWidgets.QLabel()
                    combo = QtWidgets.QComboBox()
                    combo.setSizePolicy(
                        QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
                    )
                    combo.view().setMouseTracking(True)
                    combo.wheelEvent = lambda event: None
                    reloadButton = makeReloadToolButton(self, "Reload selected preset")
                    updateButton = BetterPushButton("Update", icon=instrumentIcon('refresh'))
                    row = {
                        "label": label,
                        "combo": combo,
                        "reloadButton": reloadButton,
                        "updateButton": updateButton,
                        "dynamic": True,
                    }
                    self._groupRows[groupId] = row
                    combo.currentIndexChanged.connect(
                        lambda _index, gid=groupId: self._onGroupIndexChanged(gid)
                    )
                    combo.activated.connect(
                        lambda _index, gid=groupId: self._onGroupActivated(gid)
                    )
                    reloadButton.clicked.connect(
                        lambda _checked=False, gid=groupId: self.sigGroupReloadMode.emit(gid)
                    )
                    updateButton.clicked.connect(
                        lambda _checked=False, gid=groupId: self.sigGroupUpdateMode.emit(gid)
                    )
                for widget in (
                    row["label"], row["combo"],
                    row["reloadButton"], row["updateButton"],
                ):
                    self.controlsLayout.removeWidget(widget)
                self.controlsLayout.addWidget(row["label"], rowIndex, 0)
                self.controlsLayout.addWidget(row["combo"], rowIndex, 1)
                self.controlsLayout.addWidget(row["reloadButton"], rowIndex, 3)
                self.controlsLayout.addWidget(row["updateButton"], rowIndex, 4)
            rowIndex += 1

    def getSelectedModeName(self, groupId="general"):
        row = self._groupRows.get(groupId)
        return row["combo"].currentData() if row else None

    def getSelectedModeNames(self):
        return {
            groupId: row["combo"].currentData()
            for groupId, row in self._groupRows.items()
            if row["combo"].currentData()
        }

    def showSetupModeManagerDialog(
        self, modeDetails, groups=None, selectedName=None, activeNames=None,
        activeName=None, statuses=None, selectedNames=None,
    ):
        if activeNames is None:
            activeNames = {"general": activeName} if activeName else {}
        groups = groups or [{
            "id": "general", "label": "Mode", "order": 0,
            "showInCompactWidget": True,
        }]
        if self._setupModeManagerDialog is not None:
            self.updateSetupModeManager(
                modeDetails, groups=groups, selectedName=selectedName,
                activeNames=activeNames, statuses=statuses,
                selectedNames=selectedNames,
            )
            self._setupModeManagerDialog.raise_()
            self._setupModeManagerDialog.activateWindow()
            return

        owner = self

        class _ManagerDialog(QtWidgets.QDialog):
            def reject(self):
                if owner._confirmManagerDiscard():
                    super().reject()

        dialog = _ManagerDialog(self)
        dialog.setWindowTitle("Setup Modes")
        dialog.resize(1060, 690)
        dialogFont = self._applyInspectDialogFont(dialog)
        self._setupModeManagerDialog = dialog
        self._managerDraft = None
        self._managerDraftEditors = []
        self._managerRequirementCombos = {}
        self._managerUpdatingSelection = False
        self._managerSelectedName = None

        mainLayout = QtWidgets.QHBoxLayout(dialog)

        # Group management remains separate: a group controls permissions for
        # many presets, whereas the right panel edits one selected preset.
        leftWidget = QtWidgets.QWidget()
        leftLayout = QtWidgets.QVBoxLayout(leftWidget)
        leftLayout.setContentsMargins(0, 0, 0, 0)
        groupRow = QtWidgets.QHBoxLayout()
        groupCombo = QtWidgets.QComboBox()
        groupMenuButton = QtWidgets.QToolButton()
        groupMenuButton.setText('Group…')
        groupMenuButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        groupMenu = QtWidgets.QMenu(groupMenuButton)
        addGroupButton = groupMenu.addAction('New group…')
        renameGroupButton = groupMenu.addAction('Rename group…')
        controlsGroupButton = groupMenu.addAction('Group controls…')
        controlsGroupButton.setToolTip('Edit the settings available to every preset in this group')
        groupMenu.addSeparator()
        showGroupCheck = groupMenu.addAction('Show in compact widget')
        showGroupCheck.setCheckable(True)
        groupUpButton = groupMenu.addAction('Move group up')
        groupDownButton = groupMenu.addAction('Move group down')
        groupMenu.addSeparator()
        deleteGroupButton = groupMenu.addAction('Delete empty group…')
        groupMenuButton.setMenu(groupMenu)
        groupRow.addWidget(groupCombo, 1)
        groupRow.addWidget(groupMenuButton)
        leftLayout.addLayout(groupRow)
        modeList = QtWidgets.QListWidget()
        modeList.setMinimumWidth(265)
        leftLayout.addWidget(modeList, 1)
        newModeButton = BetterPushButton("New preset…")
        leftLayout.addWidget(newModeButton)
        mainLayout.addWidget(leftWidget, 0)

        # The right pane is one inspector.  A vertical splitter lets the user
        # allocate space between compact preset information and the saved-state
        # table without making the entire dialog taller.
        detailWidget = QtWidgets.QWidget()
        detailLayout = QtWidgets.QVBoxLayout(detailWidget)
        detailLayout.setContentsMargins(8, 0, 0, 0)
        detailLayout.setSpacing(5)
        detailSplitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        detailSplitter.setChildrenCollapsible(False)
        detailSplitter.setHandleWidth(6)

        infoWidget = QtWidgets.QWidget()
        infoLayout = QtWidgets.QVBoxLayout(infoWidget)
        infoLayout.setContentsMargins(4, 3, 6, 3)
        infoLayout.setSpacing(5)
        infoScroll = QtWidgets.QScrollArea()
        infoScroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        infoScroll.setWidgetResizable(True)
        infoScroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        infoScroll.setMinimumHeight(115)
        infoScroll.setWidget(infoWidget)
        detailSplitter.addWidget(infoScroll)

        # One compact row for the name, shortcut, update date and editing flow.
        # Save and Discard sit next to Edit, never in an unrelated footer.
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(7)
        nameLabel = QtWidgets.QLabel("Select a preset")
        nameFont = QtGui.QFont(dialogFont)
        nameFont.setBold(True)
        nameFont.setPointSize(nameFont.pointSize() + 3)
        nameLabel.setFont(nameFont)
        nameEditor = QtWidgets.QLineEdit()
        nameEditor.setPlaceholderText("Preset name")
        nameEditor.setMinimumWidth(110)
        nameEditor.hide()
        header.addWidget(nameLabel)
        header.addWidget(nameEditor, 1)
        shortcutCaption = QtWidgets.QLabel("Shortcut:")
        shortcutLabel = QtWidgets.QLabel("None")
        shortcutEditor = self._makeShortcutEditor('')
        shortcutEditor.setMaximumWidth(130)
        shortcutEditor.hide()
        clearShortcutButton = BetterPushButton("Clear", icon=instrumentIcon('clear'))
        clearShortcutButton.setToolTip('Remove the preset shortcut on Save changes')
        clearShortcutButton.clicked.connect(lambda: self._clearShortcutEditor(shortcutEditor))
        clearShortcutButton.hide()
        header.addWidget(shortcutCaption)
        header.addWidget(shortcutLabel)
        header.addWidget(shortcutEditor)
        header.addWidget(clearShortcutButton)
        updatedLabel = QtWidgets.QLabel("Updated: —")
        updatedLabel.setStyleSheet('color: palette(mid);')
        header.addWidget(updatedLabel)
        activeLabel = QtWidgets.QLabel()
        activeLabel.setStyleSheet('font-weight: bold; color: palette(mid);')
        header.addWidget(activeLabel)
        header.addStretch(1)
        editPresetButton = BetterPushButton("Edit preset")
        editPresetButton.setToolTip("Edit saved values without changing hardware")
        saveDraftButton = BetterPushButton("Save changes")
        discardDraftButton = BetterPushButton("Discard changes")
        saveDraftButton.hide()
        discardDraftButton.hide()
        header.addWidget(editPresetButton)
        header.addWidget(saveDraftButton)
        header.addWidget(discardDraftButton)
        infoLayout.addLayout(header)

        def sectionTitle(text):
            label = QtWidgets.QLabel(text)
            font = QtGui.QFont(dialogFont)
            font.setBold(True)
            label.setFont(font)
            return label

        # Group and requirements each have a labelled row.  Editing stays
        # inline with "Requires:" instead of growing into a vertical form.
        groupRow = QtWidgets.QHBoxLayout()
        groupRow.setSpacing(7)
        groupRow.addWidget(sectionTitle("Group:"))
        groupLabel = QtWidgets.QLabel("—")
        groupRow.addWidget(groupLabel)
        groupRow.addStretch(1)
        infoLayout.addLayout(groupRow)

        requiresRow = QtWidgets.QHBoxLayout()
        requiresRow.setSpacing(7)
        requiresRow.addWidget(sectionTitle("Requires:"))
        requirementsLabel = QtWidgets.QLabel("None")
        requirementsLabel.setWordWrap(True)
        requiresRow.addWidget(requirementsLabel, 1)
        requirementsEditor = QtWidgets.QWidget()
        requirementsEditorLayout = QtWidgets.QHBoxLayout(requirementsEditor)
        requirementsEditorLayout.setContentsMargins(0, 0, 0, 0)
        requirementsEditorLayout.setSpacing(5)
        requirementsEditor.hide()
        requiresRow.addWidget(requirementsEditor, 1)
        infoLayout.addLayout(requiresRow)

        smartRow = QtWidgets.QHBoxLayout()
        smartRow.setSpacing(7)
        smartRow.addWidget(sectionTitle("Smart microscopy:"))
        smartRolesLabel = QtWidgets.QLabel("Not assigned")
        smartRolesLabel.setWordWrap(True)
        smartRow.addWidget(smartRolesLabel, 1)
        smartRolesButton = QtWidgets.QToolButton()
        smartRolesButton.setText("Manage…")
        smartRolesButton.setAutoRaise(True)
        smartRolesButton.setToolTip(
            "Edit global smart-microscopy workflow mappings (saved separately from this preset)."
        )
        smartRow.addWidget(smartRolesButton)
        infoLayout.addLayout(smartRow)

        descriptionRow = QtWidgets.QHBoxLayout()
        descriptionRow.setSpacing(7)
        descriptionRow.addWidget(sectionTitle("Description:"), 0, QtCore.Qt.AlignTop)
        descriptionLabel = QtWidgets.QLabel("No description")
        descriptionLabel.setWordWrap(True)
        descriptionLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        descriptionRow.addWidget(descriptionLabel, 1)
        descriptionEditor = QtWidgets.QPlainTextEdit()
        descriptionEditor.setPlaceholderText("Preset description")
        descriptionEditor.setMaximumHeight(85)
        descriptionEditor.hide()
        self._applyPlainTextEditFont(descriptionEditor, dialogFont)
        descriptionRow.addWidget(descriptionEditor, 1)
        infoLayout.addLayout(descriptionRow)
        infoLayout.addStretch(1)

        settingsWidget = QtWidgets.QWidget()
        settingsLayout = QtWidgets.QVBoxLayout(settingsWidget)
        settingsLayout.setContentsMargins(4, 3, 4, 3)
        settingsLayout.setSpacing(5)
        settingsHeader = QtWidgets.QHBoxLayout()
        settingsHeader.addWidget(sectionTitle("Controlled settings"))
        settingsHeader.addStretch(1)
        addSettingsButton = BetterPushButton("Add settings…")
        addSettingsButton.setToolTip(
            "Add a permitted component; its current values will be captured when saving."
        )
        addSettingsButton.hide()
        settingsHeader.addWidget(addSettingsButton)
        detailsButton = QtWidgets.QToolButton()
        detailsButton.setText("Details…")
        detailsButton.setToolTip("Show the full saved-state summary")
        settingsHeader.addWidget(detailsButton)
        settingsLayout.addLayout(settingsHeader)

        # These settings form a flat editable list, not a tree.  A table lets
        # us explicitly control each row's actual geometry when cell editors
        # (including the compound Fixed/Follow ROI editor) are installed.
        controlsTable = QtWidgets.QTableWidget()
        controlsTable.setColumnCount(4)
        controlsTable.setHorizontalHeaderLabels(["Component", "Setting", "Saved value", ""])
        controlsTable.verticalHeader().hide()
        controlsTable.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
        controlsTable.setAlternatingRowColors(True)
        controlsTable.setShowGrid(False)
        controlsTable.setWordWrap(False)
        controlsTable.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        controlsTable.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        controlsTable.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        controlsTable.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        controlsTable.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        controlsTable.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        controlsTable.horizontalHeader().setStretchLastSection(False)
        controlsTable.horizontalHeader().setMinimumSectionSize(18)
        controlsTable.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Fixed)
        controlsTable.setColumnWidth(3, 24)
        settingsLayout.addWidget(controlsTable, 1)
        detailSplitter.addWidget(settingsWidget)
        detailSplitter.setStretchFactor(0, 0)
        detailSplitter.setStretchFactor(1, 1)
        detailSplitter.setSizes([190, 390])
        detailLayout.addWidget(detailSplitter, 1)

        # Details are read from saved payloads; the default view remains compact.
        stateSummary = QtWidgets.QPlainTextEdit()
        stateSummary.setReadOnly(True)

        footer = QtWidgets.QHBoxLayout()
        loadButton = BetterPushButton("Load preset")
        updateModeButton = BetterPushButton("Update from microscope…")
        footer.addWidget(loadButton)
        footer.addWidget(updateModeButton)
        footer.addStretch(1)
        presetMoreButton = QtWidgets.QToolButton()
        presetMoreButton.setText("More…")
        presetMoreButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        presetMenu = QtWidgets.QMenu(presetMoreButton)
        duplicateAction = presetMenu.addAction("Duplicate preset…")
        groupAction = presetMenu.addAction("Move preset to group…")
        presetMenu.addSeparator()
        deleteAction = presetMenu.addAction("Delete preset…")
        presetMoreButton.setMenu(presetMenu)
        footer.addWidget(presetMoreButton)
        closeButton = BetterPushButton("Close")
        footer.addWidget(closeButton)
        detailLayout.addLayout(footer)
        mainLayout.addWidget(detailWidget, 1)

        self._setupModeManagerWidgets = {
            'modeList': modeList, 'newModeButton': newModeButton,
            'groupCombo': groupCombo, 'groupMenuButton': groupMenuButton,
            'addGroupButton': addGroupButton,
            'renameGroupButton': renameGroupButton,
            'controlsGroupButton': controlsGroupButton,
            'showGroupCheck': showGroupCheck,
            'groupUpButton': groupUpButton, 'groupDownButton': groupDownButton,
            'deleteGroupButton': deleteGroupButton,
            'groupLabel': groupLabel, 'nameLabel': nameLabel,
            'nameEditor': nameEditor, 'editPresetButton': editPresetButton,
            'activeLabel': activeLabel, 'shortcutLabel': shortcutLabel,
            'shortcutEditor': shortcutEditor, 'clearShortcutButton': clearShortcutButton,
            'updatedLabel': updatedLabel,
            'descriptionLabel': descriptionLabel, 'descriptionEditor': descriptionEditor,
            'smartRolesLabel': smartRolesLabel, 'smartRolesButton': smartRolesButton,
            'requirementsLabel': requirementsLabel,
            'requirementsEditor': requirementsEditor,
            'requirementsEditorLayout': requirementsEditorLayout,
            'detailSplitter': detailSplitter,
            'controlsTable': controlsTable, 'addSettingsButton': addSettingsButton,
            'detailsButton': detailsButton, 'stateSummary': stateSummary,
            'loadButton': loadButton, 'updateModeButton': updateModeButton,
            'saveDraftButton': saveDraftButton, 'discardDraftButton': discardDraftButton,
            'presetMoreButton': presetMoreButton,
            'actionButtons': (loadButton, updateModeButton, editPresetButton,
                              presetMoreButton),
        }
        modeList.currentRowChanged.connect(self._onManagerModeSelected)
        newModeButton.clicked.connect(self._newManagerPreset)
        loadButton.clicked.connect(lambda: self._emitManagerAction(self.sigManagerLoadMode))
        updateModeButton.clicked.connect(lambda: self._emitManagerAction(self.sigManagerUpdateMode))
        editPresetButton.clicked.connect(lambda: self._beginManagerEdit())
        smartRolesButton.clicked.connect(self.sigSmartMicroscopyRoles)
        addSettingsButton.clicked.connect(self._showManagerAddSettings)
        saveDraftButton.clicked.connect(self._saveManagerDraft)
        discardDraftButton.clicked.connect(self._discardManagerDraft)
        nameEditor.textChanged.connect(self._syncManagerDraftSaveEnabled)
        descriptionEditor.textChanged.connect(self._syncManagerDraftSaveEnabled)
        if isinstance(shortcutEditor, QtWidgets.QLineEdit):
            shortcutEditor.textChanged.connect(self._syncManagerDraftSaveEnabled)
        elif hasattr(shortcutEditor, 'keySequenceChanged'):
            shortcutEditor.keySequenceChanged.connect(self._syncManagerDraftSaveEnabled)
        controlsTable.cellDoubleClicked.connect(self._onManagerControlDoubleClick)
        detailsButton.clicked.connect(self._showManagerStateDetails)
        duplicateAction.triggered.connect(lambda: self._emitManagerAction(self.sigManagerDuplicateMode))
        groupAction.triggered.connect(lambda: self._emitManagerAction(self.sigManagerMoveModeGroup))
        deleteAction.triggered.connect(lambda: self._emitManagerAction(self.sigManagerDeleteMode))
        addGroupButton.triggered.connect(self.sigManagerCreateGroup)
        renameGroupButton.triggered.connect(lambda: self._emitManagerGroupAction(self.sigManagerRenameGroup))
        controlsGroupButton.triggered.connect(lambda: self._emitManagerGroupAction(self.sigManagerEditGroupControls))
        groupCombo.currentIndexChanged.connect(self._syncManagerGroupControls)
        showGroupCheck.toggled.connect(self._emitManagerGroupVisibility)
        groupUpButton.triggered.connect(lambda: self._emitManagerGroupMove(-1))
        groupDownButton.triggered.connect(lambda: self._emitManagerGroupMove(1))
        deleteGroupButton.triggered.connect(lambda: self._emitManagerGroupAction(self.sigManagerDeleteGroup))
        closeButton.clicked.connect(dialog.reject)

        self.updateSetupModeManager(
            modeDetails, groups=groups, selectedName=selectedName,
            activeNames=activeNames, statuses=statuses,
            selectedNames=selectedNames,
        )
        try:
            self._execDialog(dialog)
        finally:
            self._setupModeManagerDialog = None
            self._setupModeManagerWidgets = {}
            self._setupModeManagerDetails = {}
            self._setupModeManagerGroups = []
            self._setupModeManagerActiveNames = {}
            self._setupModeManagerStatuses = {}
            self._setupModeManagerSelectedNames = {}
            self._managerDraft = None
            self._managerDraftEditors = []
            self._managerRequirementCombos = {}
            self._managerSelectedName = None

    def updateSetupModeManager(
        self, modeDetails, groups=None, selectedName=None, activeNames=None, activeName=None, statuses=None, selectedNames=None
    ):
        if self._setupModeManagerDialog is None:
            return
        # Never replace an in-progress draft with an unrelated refresh.
        if self._managerDraft is not None:
            return

        widgets = self._setupModeManagerWidgets
        modeList = widgets.get("modeList")
        if modeList is None:
            return

        if activeNames is None:
            activeNames = {"general": activeName} if activeName else {}
        groups = groups or [{
            "id": "general", "label": "Mode", "order": 0,
            "showInCompactWidget": True,
        }]

        currentName = self.getSetupModeManagerSelectedName()
        targetName = selectedName if selectedName is not None else currentName
        self._setupModeManagerDetails = {
            details["name"]: details for details in modeDetails if details.get("name")
        }
        self._setupModeManagerGroups = list(
            sorted(groups, key=lambda group: group.get("order", 0))
        )
        self._setupModeManagerActiveNames = dict(activeNames or {})
        self._setupModeManagerStatuses = dict(statuses or {})
        self._setupModeManagerSelectedNames = dict(selectedNames or {})

        groupCombo = widgets.get("groupCombo")
        selectedGroupId = groupCombo.currentData() if groupCombo is not None else None
        if targetName and targetName in self._setupModeManagerDetails:
            selectedGroupId = self._setupModeManagerDetails[targetName].get(
                "groupId", "general"
            )
        if groupCombo is not None:
            groupCombo.blockSignals(True)
            groupCombo.clear()
            for group in self._setupModeManagerGroups:
                groupCombo.addItem(group.get("label", group["id"]), group["id"])
            if selectedGroupId:
                index = groupCombo.findData(selectedGroupId)
                if index >= 0:
                    groupCombo.setCurrentIndex(index)
            groupCombo.blockSignals(False)
        self._syncManagerGroupControls()

        detailsByGroup = {}
        for details in modeDetails:
            detailsByGroup.setdefault(details.get("groupId", "general"), []).append(details)

        modeList.blockSignals(True)
        modeList.clear()
        targetRow = -1
        firstModeRow = -1
        for group in self._setupModeManagerGroups:
            groupId = group["id"]
            header = QtWidgets.QListWidgetItem(group.get("label", groupId))
            headerFont = header.font()
            headerFont.setBold(True)
            header.setFont(headerFont)
            header.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            header.setData(QtCore.Qt.UserRole, None)
            header.setData(QtCore.Qt.UserRole + 1, groupId)
            modeList.addItem(header)

            for details in detailsByGroup.get(groupId, []):
                isActive = details["name"] == self._setupModeManagerActiveNames.get(groupId)
                status = (self._setupModeManagerStatuses.get(groupId)
                          if details["name"] == self._setupModeManagerSelectedNames.get(groupId)
                          else None)
                # Text status instead of glyphs that render inconsistently
                # across Qt platforms and fonts.
                statusText = {
                    'applied': 'Applied', 'modified': 'Modified',
                    'unverified': 'Unverified', 'selected': 'Selected',
                }.get(status, 'Applied' if isActive else '')
                label = details.get("displayName") or details["name"]
                item = QtWidgets.QListWidgetItem(
                    f'  {label} ({statusText})' if statusText else f'  {label}'
                )
                item.setData(QtCore.Qt.UserRole, details["name"])
                item.setData(QtCore.Qt.UserRole + 1, groupId)
                if status or isActive:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setToolTip({
                        'applied': 'Applied: all controlled settings match.',
                        'modified': 'Modified: controlled settings differ.',
                        'unverified': 'Unverified: hardware or state not fully checked.',
                        'selected': 'Selected, not applied in this session.',
                    }.get(status, 'Last cleanly applied preset.'))
                modeList.addItem(item)
                row = modeList.count() - 1
                if firstModeRow < 0:
                    firstModeRow = row
                if details["name"] == targetName:
                    targetRow = row

        if targetRow < 0:
            targetRow = firstModeRow
        modeList.setCurrentRow(targetRow)
        modeList.blockSignals(False)
        self._updateSetupModeManagerDetails(targetRow)

    def getSetupModeManagerSelectedName(self):
        modeList = self._setupModeManagerWidgets.get("modeList")
        if modeList is None:
            return None
        item = modeList.currentItem()
        if item is None:
            return None
        return item.data(QtCore.Qt.UserRole)

    def _newManagerPreset(self):
        combo = self._setupModeManagerWidgets.get("groupCombo")
        groupId = combo.currentData() if combo is not None else "general"
        self.sigManagerNewMode.emit(groupId or "general")

    def _emitManagerAction(self, signal):
        modeName = self.getSetupModeManagerSelectedName()
        if modeName:
            signal.emit(modeName)

    def _emitManagerGroupAction(self, signal):
        combo = self._setupModeManagerWidgets.get("groupCombo")
        groupId = combo.currentData() if combo is not None else None
        if groupId:
            signal.emit(groupId)

    def _emitManagerGroupMove(self, offset):
        combo = self._setupModeManagerWidgets.get("groupCombo")
        groupId = combo.currentData() if combo is not None else None
        if groupId:
            self.sigManagerMoveGroup.emit(groupId, int(offset))

    def _emitManagerGroupVisibility(self, visible):
        combo = self._setupModeManagerWidgets.get("groupCombo")
        groupId = combo.currentData() if combo is not None else None
        if groupId:
            self.sigManagerSetGroupVisible.emit(groupId, bool(visible))

    def _syncManagerGroupControls(self, _index=None):
        widgets = self._setupModeManagerWidgets
        combo = widgets.get("groupCombo")
        groupId = combo.currentData() if combo is not None else None
        group = next(
            (item for item in self._setupModeManagerGroups if item.get("id") == groupId),
            {},
        )
        showCheck = widgets.get("showGroupCheck")
        if showCheck is not None:
            showCheck.blockSignals(True)
            showCheck.setChecked(bool(group.get("showInCompactWidget", True)))
            showCheck.setEnabled(bool(groupId and groupId != "general"))
            showCheck.blockSignals(False)
        deleteButton = widgets.get("deleteGroupButton")
        if deleteButton is not None:
            deleteButton.setEnabled(bool(groupId and groupId != "general"))
        renameButton = widgets.get("renameGroupButton")
        if renameButton is not None:
            renameButton.setEnabled(bool(groupId))
        controlsButton = widgets.get("controlsGroupButton")
        if controlsButton is not None:
            controlsButton.setEnabled(bool(groupId))

    def _onManagerModeSelected(self, row):
        if getattr(self, '_managerUpdatingSelection', False):
            return
        listWidget = self._setupModeManagerWidgets.get('modeList')
        item = listWidget.item(row) if listWidget is not None and row >= 0 else None
        newName = item.data(QtCore.Qt.UserRole) if item else None
        previous = getattr(self, '_managerSelectedName', None)
        if self._managerDraft is not None and newName != previous:
            if not self._confirmManagerDiscard():
                self._managerUpdatingSelection = True
                try:
                    for index in range(listWidget.count()):
                        entry = listWidget.item(index)
                        if entry.data(QtCore.Qt.UserRole) == previous:
                            listWidget.setCurrentRow(index)
                            break
                finally:
                    self._managerUpdatingSelection = False
                return
            self._managerDraft = None
            self._managerDraftEditors = []
        self._managerSelectedName = newName
        self._updateSetupModeManagerDetails(row)

    def _confirmManagerDiscard(self):
        if self._managerDraft is None or not self._managerDraftHasChanges():
            return True
        answer = QtWidgets.QMessageBox.question(
            self, 'Discard preset edits?',
            'Discard unsaved changes to this preset?',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return answer == QtWidgets.QMessageBox.Yes

    def _managerDraftHasChanges(self):
        draft = self._managerDraft
        if draft is None:
            return False
        widgets = self._setupModeManagerWidgets
        if (widgets['nameEditor'].text().strip() != draft['name'] or
                widgets['descriptionEditor'].toPlainText() != draft['description'] or
                self._shortcutEditorText(widgets['shortcutEditor']) != draft['shortcut'] or
                set(draft['includedComponents']) != set(draft['initialIncluded']) or
                draft['selectedScopes'] != draft['initialScopes'] or
                self._managerEditedRequirements() != draft['requires']):
            return True
        return any(getter() != row.get('value') for row, getter in self._managerDraftEditors)

    def _managerEditedRequirements(self):
        return {groupId: combo.currentData()
                for groupId, combo in self._managerRequirementCombos.items()
                if combo.currentData()}

    def _beginManagerEdit(self, focusKey=None):
        if self._managerDraft is not None:
            widget = self._setupModeManagerWidgets.get(focusKey) if focusKey else None
            if widget is not None:
                widget.setFocus()
            return
        name = self.getSetupModeManagerSelectedName()
        details = self._setupModeManagerDetails.get(name) if name else None
        if not details:
            return
        widgets = self._setupModeManagerWidgets
        originalIncluded = list(details.get('includedComponents') or [])
        presetScopes = dict(details.get('presetScopes') or {})
        if not presetScopes:
            # Also support callers that supply a minimal Manager detail model.
            for row in details.get('controls') or []:
                if not row.get('included', True) or row.get('componentName') not in originalIncluded:
                    continue
                componentName = row['componentName']
                if row.get('itemId') is None:
                    presetScopes[componentName] = {'kind': 'all'}
                elif (componentName not in presetScopes or
                      presetScopes[componentName].get('kind') != 'all'):
                    scope = presetScopes.setdefault(componentName, {'kind': 'items', 'items': []})
                    if row['itemId'] not in scope['items']:
                        scope['items'].append(row['itemId'])
        self._managerDraft = {
            'modeName': name, 'name': name,
            'description': details.get('description') or '',
            'shortcut': details.get('shortcut') or '',
            'requires': dict(details.get('requirements') or {}),
            'initialIncluded': originalIncluded,
            'includedComponents': list(originalIncluded),
            'expectedUpdatedAt': details.get('updatedAt'),
            'expectedRevision': details.get('revision'),
            'pendingItemValues': {},
            'selectedScopes': {name: dict(scope) for name, scope in
                               presetScopes.items()},
            'initialScopes': {name: dict(scope) for name, scope in
                              presetScopes.items()},
        }
        widgets['nameEditor'].setText(name)
        widgets['descriptionEditor'].setPlainText(details.get('description') or '')
        self._clearShortcutEditor(widgets['shortcutEditor'])
        if details.get('shortcut'):
            widgets['shortcutEditor'].setKeySequence(QtGui.QKeySequence(details['shortcut']))
        self._renderManagerRequirementsEditor(details)
        widgets['nameLabel'].hide()
        widgets['nameEditor'].show()
        widgets['shortcutLabel'].hide()
        widgets['shortcutEditor'].show()
        widgets['clearShortcutButton'].show()
        widgets['descriptionLabel'].hide()
        widgets['descriptionEditor'].show()
        widgets['requirementsLabel'].hide()
        widgets['requirementsEditor'].show()
        widgets['editPresetButton'].setText('Editing preset')
        widgets['editPresetButton'].setEnabled(False)
        widgets['updatedLabel'].hide()  # Give the inline editors more width.
        widgets['activeLabel'].hide()
        widgets['addSettingsButton'].show()
        widgets['saveDraftButton'].show()
        widgets['discardDraftButton'].show()
        for key in ('loadButton', 'updateModeButton', 'presetMoreButton', 'smartRolesButton'):
            widgets[key].setEnabled(False)
        self._populateManagerControls(details.get('controls') or [])
        self._syncManagerDraftSaveEnabled()
        for key in ('groupCombo', 'groupMenuButton', 'addGroupButton',
                    'renameGroupButton', 'controlsGroupButton',
                    'showGroupCheck', 'groupUpButton', 'groupDownButton',
                    'deleteGroupButton', 'newModeButton'):
            widgets[key].setEnabled(False)
        focus = widgets.get(focusKey) if focusKey else None
        (focus or widgets['nameEditor']).setFocus()

    def _renderManagerRequirementsEditor(self, details):
        layout = self._setupModeManagerWidgets['requirementsEditorLayout']
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._managerRequirementCombos = {}
        ownGroup = details.get('groupId', 'general')
        choices = details.get('requirementCandidates') or {}
        required = details.get('requirements') or {}
        for group in self._setupModeManagerGroups:
            groupId = group.get('id')
            if not groupId or groupId == ownGroup:
                continue
            combo = QtWidgets.QComboBox()
            combo.addItem('No requirement', None)
            for name in sorted(choices.get(groupId) or []):
                combo.addItem(name, name)
            index = combo.findData(required.get(groupId))
            if index >= 0:
                combo.setCurrentIndex(index)
            label = QtWidgets.QLabel(f"{group.get('label', groupId)}:")
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMaximumWidth(165)
            layout.addWidget(label)
            layout.addWidget(combo, 1)
            combo.currentIndexChanged.connect(self._syncManagerDraftSaveEnabled)
            self._managerRequirementCombos[groupId] = combo
        layout.addStretch(1)

    def _compoundValueEditor(self, spec, value, *, title='Edit saved values'):
        """One compact button; accepted edits stay in the Manager draft getter."""
        current = dict(value) if isinstance(value, dict) else None
        container = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        summary = QtWidgets.QLabel()
        edit = QtWidgets.QPushButton('Edit…')
        layout.addWidget(summary, 1)
        layout.addWidget(edit)

        def refresh():
            summary.setText(formatCompoundValue(current, spec, compact=True)
                            if current is not None else 'Capture current on Save')
            summary.setToolTip(formatCompoundValue(current, spec) if current is not None else
                               'Save this setting first to capture its values.')
            edit.setEnabled(current is not None and bool(current))

        def openEditor():
            nonlocal current
            if current is None:
                return
            updated = editCompoundValue(self, spec, current, title=title, execute=self._execDialog)
            if updated is not None:
                current = updated
                refresh()
                self._syncManagerDraftSaveEnabled()

        edit.clicked.connect(openEditor)
        refresh()
        return container, lambda: (dict(current) if current is not None else
                                    _CAPTURE_CURRENT_SETUP_VALUE)

    def _savedBindingEditor(self, spec, value, *, allowCapture=False):
        """One source selector; component-specific fixed-value editors/adapters."""
        container = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        initial = value if isinstance(value, dict) else {}
        editorKind = spec.get('kind')
        if editorKind == 'power_binding':  # older editor descriptors
            editorKind = 'compound_binding'
        kind = initial.get('kind', 'fixed')
        referenceKey = spec.get('referenceKey', {'roi': 'preset', 'scalar_binding': 'positionId',
                        'compound_binding': 'reference'}[editorKind])
        valueKey = spec.get('valueKey', {'roi': 'coordinates', 'scalar_binding': 'angleDeg',
                    'compound_binding': 'value'}[editorKind])
        reference = initial.get(referenceKey)
        fixed = initial.get(valueKey)
        if fixed is None:
            fixed = spec.get('fixedDefault')
        choices = spec.get('choices') or []
        if allowCapture and not initial:
            kind = 'capture'
        source, refs = addBindingSourceControls(
            layout, choices, kind=kind, reference=reference, allowCapture=allowCapture)
        fields = []
        if editorKind == 'roi':
            maxShape = spec.get('fullShape') or [65536, 65536]
            coordinates = fixed if isinstance(fixed, (list, tuple)) and len(fixed) == 4 else [0, 0, *maxShape]
            for index, title in enumerate(('X', 'Y', 'W', 'H')):
                field = QtWidgets.QSpinBox()
                field.setToolTip(f'{title} in sensor pixels')
                field.setRange(0 if index < 2 else 1, max(1, int(maxShape[index % 2])))
                field.setValue(int(coordinates[index]))
                field.setMinimumWidth(48)
                field.setMaximumWidth(78)
                layout.addWidget(field)
                fields.append(field)
            def readFixed():
                return [field.value() for field in fields]
        elif editorKind == 'compound_binding':
            compoundSpec = spec.get('fixedEditor') or {'kind': 'fields', 'fields': [],
                                                        'countLabel': 'lasers'}
            # Older caller descriptors did not provide field metadata.
            if 'fixedEditor' not in spec and isinstance(fixed, dict):
                compoundSpec['fields'] = [{'key': name, 'label': name, 'kind': 'float'}
                                          for name in fixed]
            control, readFixed = self._compoundValueEditor(
                compoundSpec, fixed, title=compoundSpec.get('title', 'Edit fixed values'))
            layout.addWidget(control, 1)
            fields.append(control)
            # Newly added items can capture on Save or Follow, but cannot
            # manufacture a fixed snapshot before a current value is captured.
            if not isinstance(fixed, dict) or not fixed:
                source.model().item(source.findData('fixed')).setEnabled(False)
        else:
            number = QtWidgets.QDoubleSpinBox()
            number.setDecimals(int(spec.get('decimals', 9)))
            minimum, maximum = float(spec.get('minimum', -1e12)), float(spec.get('maximum', 1e12))
            saved = float(fixed or 0)
            number.setRange(min(minimum, saved), max(maximum, saved))
            number.setSuffix(spec.get('unit', '°'))
            number.setKeyboardTracking(False)
            number.setSingleStep(0.1)
            number.setValue(saved)
            layout.addWidget(number, 1)
            fields.append(number)
            def readFixed():
                if fixed is not None and number.value() == round(saved, number.decimals()):
                    return fixed
                return number.value()

        def sync(*_):
            visible = source.currentData() == 'fixed'
            for field in fields:
                field.setVisible(visible)
        source.currentIndexChanged.connect(sync)
        sync()

        def getValue():
            selected = source.currentData()
            if selected == 'capture':
                return _CAPTURE_CURRENT_SETUP_VALUE
            if selected == 'follow':
                if kind == 'follow' and refs.currentData() == reference:
                    return dict(initial)
                return {'kind': 'follow', referenceKey: refs.currentData()}
            fixedValue = readFixed()
            if fixedValue == _CAPTURE_CURRENT_SETUP_VALUE:
                return dict(initial) if initial else _CAPTURE_CURRENT_SETUP_VALUE
            if kind == 'fixed' and initial and fixedValue == fixed:
                return dict(initial)
            return {'kind': 'fixed', valueKey: fixedValue}
        return container, getValue

    def _scalarBindingEditor(self, spec, value, *, allowCapture=False):
        return self._savedBindingEditor({**spec, 'kind': 'scalar_binding'}, value,
                                        allowCapture=allowCapture)

    def _managerValueEditor(self, row):
        spec = row.get('editor') or {}
        kind = spec.get('kind')
        value = row.get('value')
        if self._managerDraft is not None:
            value = self._managerDraft.get('pendingItemValues', {}).get(
                (row.get('componentName'), row.get('itemId')), value,
            )
        isNew = not row.get('valuePresent', False)
        if kind in ('scalar_binding', 'roi', 'power_binding', 'compound_binding'):
            return self._savedBindingEditor(spec, value, allowCapture=isNew)
        if kind == 'fields' and spec.get('presentation') == 'dialog':
            return self._compoundValueEditor(spec, value, title=f"Edit {row.get('itemLabel', 'saved values')}")
        if kind in ('bool', 'enum'):
            control = QtWidgets.QComboBox()
            if isNew:
                control.addItem('Capture current on Save', _CAPTURE_CURRENT_SETUP_VALUE)
            if kind == 'bool':
                control.addItem('On', True)
                control.addItem('Off', False)
            else:
                for choice in spec.get('choices') or []:
                    control.addItem(str(choice.get('label', choice.get('value'))),
                                    choice.get('value'))
            pending = self._managerDraft.get('pendingItemValues', {}) if self._managerDraft else {}
            key = (row.get('componentName'), row.get('itemId'))
            if not isNew or key in pending:
                index = control.findData(value)
                if index >= 0:
                    control.setCurrentIndex(index)
                elif not isNew:
                    # Preserve an older saved value not in current choices.
                    control.insertItem(0, f'Unavailable: {value}', value)
                    control.setCurrentIndex(0)
            return control, lambda c=control: c.currentData()
        if kind in ('int', 'float', 'string'):
            if kind == 'int':
                editor = QtWidgets.QSpinBox()
                editor.setRange(int(spec.get('minimum', -2147483647)),
                                int(spec.get('maximum', 2147483647)))
                editor.setValue(int(value or 0))
                editor.setSuffix(spec.get('unit', ''))
                current = editor.value
            elif kind == 'float':
                editor = QtWidgets.QDoubleSpinBox()
                editor.setRange(float(spec.get('minimum', -1e12)),
                                float(spec.get('maximum', 1e12)))
                editor.setDecimals(int(spec.get('decimals', 6)))
                editor.setValue(float(value or 0))
                editor.setSuffix(spec.get('unit', ''))
                current = editor.value
            else:
                editor = QtWidgets.QLineEdit(str(value or ''))
                current = editor.text
            if not isNew:
                return editor, current
            container = QtWidgets.QWidget()
            layout = QtWidgets.QHBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(3)
            source = QtWidgets.QComboBox()
            source.addItem('Capture current', _CAPTURE_CURRENT_SETUP_VALUE)
            source.addItem('Set value', 'set')
            layout.addWidget(source)
            layout.addWidget(editor, 1)
            pending = self._managerDraft.get('pendingItemValues', {}) if self._managerDraft else {}
            if (row.get('componentName'), row.get('itemId')) in pending and value != _CAPTURE_CURRENT_SETUP_VALUE:
                source.setCurrentIndex(source.findData('set'))
            editor.setEnabled(source.currentData() == 'set')
            source.currentIndexChanged.connect(
                lambda _index, src=source, ctrl=editor:
                    ctrl.setEnabled(src.currentData() == 'set')
            )
            return container, lambda src=source, get=current: (
                get() if src.currentData() == 'set' else _CAPTURE_CURRENT_SETUP_VALUE
            )
        return None, None

    def _showManagerAddSettings(self):
        if self._managerDraft is None:
            return
        draft = self._managerDraft
        details = self._setupModeManagerDetails.get(draft['modeName']) or {}
        available = details.get('availableComponents') or {}
        menu = QtWidgets.QMenu(self)
        actions = {}
        for component, entry in available.items():
            if not entry.get('allowed', True):
                continue
            groupScope = entry.get('scope') or {'kind': 'all'}
            current = draft['selectedScopes'].get(component)
            if current and current.get('kind') == 'all':
                continue
            componentLabel = entry.get('label') or component
            if (groupScope.get('kind') == 'all' and current is None
                    and not entry.get('presetItemsOnly')):
                action = menu.addAction(f'{componentLabel} — All settings')
                actions[action] = (component, None)
            permitted = (None if groupScope.get('kind') == 'all'
                         else set(groupScope.get('items') or []))
            for spec in entry.get('items') or []:
                itemId = spec.get('id')
                if (not itemId or (permitted is not None and itemId not in permitted)
                        or (current is not None and
                            itemId in (current.get('items') or []))):
                    continue
                section = spec.get('section')
                prefix = (f'{section} — ' if section and section != 'Detector selection'
                          else '')
                action = menu.addAction(
                    f'{componentLabel} — {prefix}{spec.get("label") or itemId}'
                )
                actions[action] = (component, itemId)
        if not actions:
            action = menu.addAction('No additional settings available')
            action.setEnabled(False)
        anchor = self._setupModeManagerWidgets['addSettingsButton']
        selected = (menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
                    if hasattr(menu, 'exec') else
                    menu.exec_(anchor.mapToGlobal(anchor.rect().bottomLeft())))
        if selected not in actions:
            return
        self._captureManagerInlineDraftValues()
        component, itemId = actions[selected]
        if itemId is None:
            draft['selectedScopes'][component] = {'kind': 'all'}
        else:
            existing = draft['selectedScopes'].get(component) or {'kind': 'items', 'items': []}
            draft['selectedScopes'][component] = {
                'kind': 'items',
                'items': list(dict.fromkeys([*(existing.get('items') or []), itemId])),
            }
        if component not in draft['includedComponents']:
            draft['includedComponents'].append(component)
        self._populateManagerControls(details.get('controls') or [])
        self._syncManagerDraftSaveEnabled()

    def _removeManagerSetting(self, component, itemId):
        if self._managerDraft is None:
            return
        self._captureManagerInlineDraftValues()
        draft = self._managerDraft
        scope = draft['selectedScopes'].get(component) or {}
        if itemId is None or scope.get('kind') == 'all':
            draft['selectedScopes'].pop(component, None)
            draft['includedComponents'] = [name for name in draft['includedComponents']
                                           if name != component]
        else:
            remaining = [item for item in scope.get('items') or [] if item != itemId]
            if remaining:
                draft['selectedScopes'][component] = {'kind': 'items', 'items': remaining}
            else:
                draft['selectedScopes'].pop(component, None)
                draft['includedComponents'] = [name for name in draft['includedComponents']
                                               if name != component]
        details = self._setupModeManagerDetails.get(draft['modeName']) or {}
        self._populateManagerControls(details.get('controls') or [])
        self._syncManagerDraftSaveEnabled()

    def _syncManagerDraftSaveEnabled(self, *_args):
        button = self._setupModeManagerWidgets.get('saveDraftButton')
        if button is not None:
            button.setEnabled(self._managerDraft is not None and self._managerDraftHasChanges())

    def _captureManagerInlineDraftValues(self):
        if self._managerDraft is None:
            return
        pending = self._managerDraft['pendingItemValues']
        for row, getter in self._managerDraftEditors:
            pending[(row.get('componentName'), row.get('itemId'))] = getter()

    def _onManagerControlDoubleClick(self, rowIndex, column):
        table = self._setupModeManagerWidgets['controlsTable']
        item = table.item(rowIndex, 0)
        row = item.data(QtCore.Qt.UserRole) if item is not None else {}
        if not (row or {}).get('editable'):
            return
        # Entering edit mode rebuilds the table; the original cell widget
        # and row index are not safe to reuse without looking up the new row.
        if self._managerDraft is None:
            self._beginManagerEdit()
            for index in range(table.rowCount()):
                current = table.item(index, 0)
                data = current.data(QtCore.Qt.UserRole) if current else {}
                if ((data or {}).get('componentName') == row.get('componentName')
                        and (data or {}).get('itemId') == row.get('itemId')):
                    rowIndex = index
                    break
            else:
                return
        editor = table.cellWidget(rowIndex, 2)
        if editor is not None:
            editor.setFocus()

    def _saveManagerDraft(self):
        draft = self._managerDraft
        if draft is None:
            return
        widgets = self._setupModeManagerWidgets
        name = widgets['nameEditor'].text().strip()
        if not name:
            self.showError('Preset name', 'Enter a non-empty preset name.')
            widgets['nameEditor'].setFocus()
            return
        edits = []
        self._captureManagerInlineDraftValues()
        for row, getter in self._managerDraftEditors:
            value = getter()
            if value != _CAPTURE_CURRENT_SETUP_VALUE and (not row.get('valuePresent', True) or
                                      value != row.get('value')):
                edits.append({
                    'componentName': row.get('componentName'),
                    'itemId': row.get('itemId'), 'value': value,
                })
        payload = {
            'name': name,
            'description': widgets['descriptionEditor'].toPlainText(),
            'shortcut': self._shortcutEditorText(widgets['shortcutEditor']),
            'requires': self._managerEditedRequirements(),
            'includedComponents': list(draft['includedComponents']),
            'selectedScopes': dict(draft['selectedScopes']),
            'itemValues': edits,
            'expectedUpdatedAt': draft.get('expectedUpdatedAt'),
            'expectedRevision': draft.get('expectedRevision'),
        }
        self.sigManagerSaveDraft.emit(draft['modeName'], payload)

    def finishManagerDraft(self):
        """Called only after the controller reports a successful commit."""
        self._managerDraft = None
        self._managerDraftEditors = []
        self._managerRequirementCombos = {}
        self._setManagerViewMode()

    def _discardManagerDraft(self):
        if self._managerDraft is None:
            return
        self.finishManagerDraft()
        modeList = self._setupModeManagerWidgets.get('modeList')
        if modeList is not None:
            self._updateSetupModeManagerDetails(modeList.currentRow())

    def _setManagerViewMode(self):
        widgets = self._setupModeManagerWidgets
        if not widgets:
            return
        for key in ('nameLabel', 'shortcutLabel', 'descriptionLabel',
                    'requirementsLabel', 'editPresetButton', 'updatedLabel',
                    'loadButton', 'updateModeButton', 'presetMoreButton',
                    'smartRolesButton'):
            widgets[key].show()
        for key in ('nameEditor', 'shortcutEditor', 'clearShortcutButton', 'descriptionEditor',
                    'requirementsEditor', 'addSettingsButton',
                    'saveDraftButton', 'discardDraftButton'):
            widgets[key].hide()
        widgets['editPresetButton'].setText('Edit preset')
        for key in ('loadButton', 'updateModeButton', 'presetMoreButton',
                    'smartRolesButton', 'groupCombo', 'groupMenuButton',
                    'addGroupButton', 'newModeButton'):
            widgets[key].setEnabled(True)
        self._syncManagerGroupControls()
        for key in ('groupUpButton', 'groupDownButton'):
            widgets[key].setEnabled(True)

    def _updateSetupModeManagerDetails(self, row):
        widgets = self._setupModeManagerWidgets
        modeList = widgets.get('modeList')
        item = modeList.item(row) if modeList is not None and row >= 0 else None
        modeName = item.data(QtCore.Qt.UserRole) if item is not None else None
        details = self._setupModeManagerDetails.get(modeName, {}) if modeName else {}
        hasMode = bool(details)
        self._managerSelectedName = modeName
        if self._managerDraft is None:
            self._setManagerViewMode()
        for button in widgets.get('actionButtons', ()):
            button.setEnabled(hasMode)
        for key in ('smartRolesButton', 'detailsButton'):
            widgets[key].setEnabled(hasMode)
        widgets['nameLabel'].setText(details.get('name', 'Select a preset or create one'))
        widgets['nameLabel'].setToolTip(details.get('name') or '')
        groupId = (details.get('groupId', 'general') if hasMode else
                   item.data(QtCore.Qt.UserRole + 1) if item is not None else None)
        groupCombo = widgets.get('groupCombo')
        if groupId and groupCombo is not None:
            index = groupCombo.findData(groupId)
            if index >= 0 and groupCombo.currentIndex() != index:
                groupCombo.blockSignals(True)
                groupCombo.setCurrentIndex(index)
                groupCombo.blockSignals(False)
                self._syncManagerGroupControls()
        selectedHere = (hasMode and modeName ==
                        getattr(self, '_setupModeManagerSelectedNames', {}).get(groupId))
        status = (self._setupModeManagerStatuses.get(groupId) if selectedHere
                  else 'applied' if hasMode and modeName ==
                  self._setupModeManagerActiveNames.get(groupId) else None)
        widgets['activeLabel'].setVisible(bool(status))
        if status:
            widgets['activeLabel'].setText(status.capitalize())
            widgets['activeLabel'].setToolTip({
                'applied': 'Controlled settings match the saved preset.',
                'modified': 'Some controlled settings differ from saved values.',
                'unverified': 'Some settings could not be verified.',
                'selected': 'Selected but not fully applied.',
            }.get(status, ''))
        widgets['groupLabel'].setText(details.get('groupLabel') or groupId or '—')
        widgets['shortcutLabel'].setText(details.get('shortcut') or 'None')
        updatedAt = str(details.get('updatedAt') or '')
        widgets['updatedLabel'].setText(
            f"Updated: {updatedAt.split('T', 1)[0]}" if updatedAt else "Updated: —"
        )
        widgets['updatedLabel'].setToolTip(
            f"Created: {details.get('createdAt') or 'Unknown'}\n"
            f"Last updated: {updatedAt or 'Unknown'}"
        )
        description = details.get('description') or ''
        widgets['descriptionLabel'].setText(description or 'No description')
        roles = details.get('smartModeRoles') or []
        widgets['smartRolesLabel'].setText('; '.join(roles) or 'Not assigned')
        requirements = details.get('requirementLabels') or []
        widgets['requirementsLabel'].setText('; '.join(requirements) or 'None')
        widgets['stateSummary'].setPlainText('\n'.join(details.get('stateSummary') or []))
        self._populateManagerControls(details.get('controls') or [])

    @staticmethod
    def _managerControlEditorHeight(editor):
        """Measure an inline editor, including alternate single-line controls.

        The ROI editor swaps a preset combo for four spin boxes.  Its layout
        size hint alone only accounts for currently visible widgets, so also
        consider direct children of horizontal layouts before sizing the row.
        """
        editor.ensurePolished()
        layout = editor.layout()
        if layout is not None:
            layout.activate()
        height = max(editor.sizeHint().height(), editor.minimumSizeHint().height())
        if isinstance(layout, QtWidgets.QHBoxLayout):
            margins = layout.contentsMargins()
            for index in range(layout.count()):
                child = layout.itemAt(index).widget()
                if child is not None:
                    child.ensurePolished()
                    height = max(
                        height,
                        max(child.sizeHint().height(), child.minimumSizeHint().height())
                        + margins.top() + margins.bottom(),
                    )
        return height

    def _sizeManagerEditRow(self, table, rowIndex, editor=None, remove=None):
        """Set real table row geometry, not just a model size hint.

        Give edit rows a comfortable font-relative baseline, and expand for
        embedded editors with larger style-dependent size hints.  Read-only
        rows are intentionally compact.
        """
        if self._managerDraft is None:
            height = table.fontMetrics().height() + 6
        else:
            height = table.fontMetrics().height() + 16
            if editor is not None:
                height = max(height, self._managerControlEditorHeight(editor) + 6)
            if remove is not None:
                height = max(height, remove.sizeHint().height() + 6)
        table.setRowHeight(rowIndex, height)

    def _populateManagerControls(self, controls):
        table = self._setupModeManagerWidgets.get('controlsTable')
        if table is None:
            return
        if self._managerDraft is not None:
            self._captureManagerInlineDraftValues()
        # QWidget cell editors belong to the old rows; clear them only after
        # harvesting their pending values.
        table.setRowCount(0)
        self._managerDraftEditors = []
        draft = self._managerDraft
        if draft is None:
            rows = [row for row in controls if row.get('selected', row.get('included', True))]
        else:
            scopes = draft['selectedScopes']
            rows = []
            for row in controls:
                scope = scopes.get(row.get('componentName'))
                if scope is None:
                    continue
                selected = ((scope.get('kind') == 'all' and
                             (row.get('itemId') is None or row.get('fullBinding')))
                            or (scope.get('kind') == 'items' and
                                row.get('itemId') in (scope.get('items') or [])))
                if selected:
                    rows.append(row)
        table.setRowCount(len(rows))
        table.setColumnHidden(3, draft is None)
        if draft is not None:
            table.setColumnWidth(3, 24)
        for rowIndex, row in enumerate(rows):
            component = row.get('componentName')
            itemId = row.get('itemId')
            cells = [
                QtWidgets.QTableWidgetItem(str(row.get('componentLabel') or component or '')),
                QtWidgets.QTableWidgetItem(str(row.get('itemLabel') or '')),
                QtWidgets.QTableWidgetItem(str(row.get('valueText') or '—')),
            ]
            cells[0].setData(QtCore.Qt.UserRole, row)
            if row.get('description'):
                cells[1].setToolTip(row['description'])
            if row.get('editable'):
                cells[2].setToolTip('Edit this saved value; no hardware is changed.')
            for column, cell in enumerate(cells):
                table.setItem(rowIndex, column, cell)
            editor = None
            remove = None
            if draft is not None:
                if row.get('editable'):
                    editor, getter = self._managerValueEditor(row)
                    if editor is not None:
                        # The editor covers this cell; don't leave the textual
                        # snapshot underneath it (some styles are transparent).
                        cells[2].setText('')
                        table.setCellWidget(rowIndex, 2, editor)
                        self._managerDraftEditors.append((row, getter))
                        if isinstance(editor, QtWidgets.QComboBox):
                            editor.currentIndexChanged.connect(self._syncManagerDraftSaveEnabled)
                        elif isinstance(editor, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                            editor.valueChanged.connect(self._syncManagerDraftSaveEnabled)
                        elif isinstance(editor, QtWidgets.QLineEdit):
                            editor.textChanged.connect(self._syncManagerDraftSaveEnabled)
                        elif isinstance(editor, QtWidgets.QWidget):
                            # Compound ROI and new-value capture/set controls.
                            for combo in editor.findChildren(QtWidgets.QComboBox):
                                combo.currentIndexChanged.connect(self._syncManagerDraftSaveEnabled)
                            for controlType in (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox):
                                for control in editor.findChildren(controlType):
                                    control.valueChanged.connect(self._syncManagerDraftSaveEnabled)
                            for control in editor.findChildren(QtWidgets.QLineEdit):
                                control.textChanged.connect(self._syncManagerDraftSaveEnabled)
                if row.get('fullBinding') and draft['selectedScopes'].get(component, {}).get('kind') == 'all':
                    self._sizeManagerEditRow(table, rowIndex, editor)
                    continue
                remove = QtWidgets.QToolButton()
                remove.setText('x')
                remove.setAutoRaise(True)
                remove.setFixedSize(18, 18)
                remove.setStyleSheet("""
                    QToolButton { border: 0; background: transparent;
                                  padding: 0; margin: 0; }
                    QToolButton:hover { color: palette(highlight); }
                """)
                remove.setToolTip(
                    f'Stop controlling {row.get("itemLabel") or component} in this preset'
                )
                remove.clicked.connect(lambda _checked=False, name=component, setting=itemId:
                                       self._removeManagerSetting(name, setting))
                table.setCellWidget(rowIndex, 3, remove)
            self._sizeManagerEditRow(table, rowIndex, editor, remove)

    def _showManagerStateDetails(self):
        modeName = self.getSetupModeManagerSelectedName()
        details = self._setupModeManagerDetails.get(modeName, {}) if modeName else {}
        lines = details.get("stateSummary") or []
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(f"Saved-state details — {modeName or 'Setup mode'}")
        dialog.resize(650, 500)
        layout = QtWidgets.QVBoxLayout(dialog)
        text = QtWidgets.QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(lines) if lines else "No saved state details.")
        layout.addWidget(text)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        buttons.clicked.connect(dialog.accept)
        layout.addWidget(buttons)
        self._execDialog(dialog)

    def showSetupModeValueDialog(self, row):
        editor = row.get("editor") or {}
        kind = editor.get("kind")
        current = row.get("value")
        title = f"Edit saved value — {row.get('itemLabel') or row.get('itemId')}"
        if kind == 'fields' and editor.get('presentation') == 'dialog':
            if not isinstance(current, dict):
                return _CANCELLED_SETUP_VALUE
            value = editCompoundValue(self, editor, current, title=title, execute=self._execDialog)
            return value if value is not None else _CANCELLED_SETUP_VALUE
        if kind in ('scalar_binding', 'roi', 'power_binding', 'compound_binding'):
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(title)
            layout = QtWidgets.QVBoxLayout(dialog)
            control, getter = self._savedBindingEditor(editor, current)
            layout.addWidget(control)
            buttons = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if self._execDialog(dialog) == QtWidgets.QDialog.Accepted:
                return getter()
            return _CANCELLED_SETUP_VALUE
        if kind == "bool":
            labels = ["On", "Off"]
            currentIndex = 0 if bool(current) else 1
            text, accepted = QtWidgets.QInputDialog.getItem(
                self, title, "Saved value:", labels, currentIndex, False
            )
            return (text == "On") if accepted else _CANCELLED_SETUP_VALUE
        if kind == "enum":
            choices = list(editor.get("choices") or [])
            labels = [str(choice.get("label", choice.get("value"))) for choice in choices]
            currentIndex = next(
                (i for i, choice in enumerate(choices) if choice.get("value") == current), 0
            )
            text, accepted = QtWidgets.QInputDialog.getItem(
                self, title, "Saved value:", labels, currentIndex, False
            )
            if not accepted:
                return _CANCELLED_SETUP_VALUE
            return choices[labels.index(text)].get("value")
        if kind == "int":
            value, accepted = QtWidgets.QInputDialog.getInt(
                self, title, "Saved value:", int(current or 0),
                int(editor.get("minimum", -2147483647)),
                int(editor.get("maximum", 2147483647)),
            )
            return value if accepted else _CANCELLED_SETUP_VALUE
        if kind == "float":
            value, accepted = QtWidgets.QInputDialog.getDouble(
                self, title, "Saved value:", float(current or 0.0),
                float(editor.get("minimum", -1e12)),
                float(editor.get("maximum", 1e12)),
                int(editor.get("decimals", 6)),
            )
            return value if accepted else _CANCELLED_SETUP_VALUE
        if kind == "string":
            value, accepted = QtWidgets.QInputDialog.getText(
                self, title, "Saved value:", text=str(current or "")
            )
            return value if accepted else _CANCELLED_SETUP_VALUE
        return _CANCELLED_SETUP_VALUE

    def showModeRequirementsDialog(self, modeName, ownGroupId, groups, modeSummaries, current):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(f"Requirements — {modeName}")
        layout = QtWidgets.QVBoxLayout(dialog)
        label = QtWidgets.QLabel(
            "Optionally require a preset from another group. Required presets are "
            "applied first; their state is not copied into this preset."
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        form = QtWidgets.QFormLayout()
        combos = {}
        modesByGroup = {}
        for summary in modeSummaries:
            modesByGroup.setdefault(summary.get("groupId", "general"), []).append(summary)
        for group in sorted(groups, key=lambda item: item.get("order", 0)):
            groupId = group.get("id")
            if not groupId or groupId == ownGroupId:
                continue
            combo = QtWidgets.QComboBox()
            combo.addItem("No requirement", None)
            for summary in modesByGroup.get(groupId, []):
                combo.addItem(summary.get("name"), summary.get("name"))
            requiredName = (current or {}).get(groupId)
            if requiredName:
                index = combo.findData(requiredName)
                if index >= 0:
                    combo.setCurrentIndex(index)
            combos[groupId] = combo
            form.addRow(f"{group.get('label', groupId)}:", combo)
        layout.addLayout(form)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None
        return {
            groupId: combo.currentData()
            for groupId, combo in combos.items()
            if combo.currentData()
        }

    def showGroupControlsDialog(self, groupLabel, components):
        """Edit advanced group-level state ownership.

        The normal Setup Mode workflow stays whole-component based.  Users only
        see per-item detail after explicitly opening this Manager dialog.
        """
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(f"Controls — {groupLabel}")
        dialog.resize(560, 520)
        layout = QtWidgets.QVBoxLayout(dialog)

        explanation = QtWidgets.QLabel(
            "Choose what this group controls. Keep ‘All settings’ for the "
            "current simple behavior, or use Customize only where independent "
            "state ownership is useful."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        content = QtWidgets.QWidget()
        contentLayout = QtWidgets.QVBoxLayout(content)
        contentLayout.setContentsMargins(4, 4, 4, 4)
        entries = {}

        for component in components:
            componentName = component.get("name")
            if not componentName:
                continue
            scope = component.get("scope")
            items = list(component.get("items") or [])

            box = QtWidgets.QGroupBox(component.get("label") or componentName)
            box.setCheckable(True)
            box.setChecked(scope is not None)
            boxLayout = QtWidgets.QVBoxLayout(box)

            scopeCombo = None
            itemChecks = {}
            if items:
                scopeRow = QtWidgets.QHBoxLayout()
                scopeRow.addWidget(QtWidgets.QLabel("Scope:"))
                scopeCombo = QtWidgets.QComboBox()
                scopeCombo.addItem("All settings", "all")
                scopeCombo.addItem("Customize…", "items")
                scopeRow.addWidget(scopeCombo, 1)
                boxLayout.addLayout(scopeRow)

                itemsWidget = QtWidgets.QWidget()
                itemsLayout = QtWidgets.QVBoxLayout(itemsWidget)
                itemsLayout.setContentsMargins(18, 0, 0, 0)
                selectedItems = set(
                    ((scope or {}).get("items") or [])
                    if (scope or {}).get("kind") == "items"
                    else []
                )
                currentSection = object()
                for item in items:
                    section = item.get("section")
                    if section and section != currentSection:
                        sectionLabel = QtWidgets.QLabel(section)
                        sectionFont = sectionLabel.font()
                        sectionFont.setBold(True)
                        sectionLabel.setFont(sectionFont)
                        itemsLayout.addWidget(sectionLabel)
                        currentSection = section
                    check = QtWidgets.QCheckBox(item.get("label") or item.get("id"))
                    check.setChecked(item.get("id") in selectedItems)
                    if item.get("description"):
                        check.setToolTip(item["description"])
                    itemChecks[item.get("id")] = check
                    itemsLayout.addWidget(check)
                boxLayout.addWidget(itemsWidget)

                kind = (scope or {}).get("kind", "all")
                scopeCombo.setCurrentIndex(max(0, scopeCombo.findData(kind)))
                itemsWidget.setVisible(kind == "items")
                scopeCombo.currentIndexChanged.connect(
                    lambda _index, combo=scopeCombo, widget=itemsWidget:
                        widget.setVisible(combo.currentData() == "items")
                )
            else:
                label = QtWidgets.QLabel("All settings")
                label.setToolTip(
                    "This component does not expose granular setup-mode controls yet."
                )
                boxLayout.addWidget(label)

            entries[componentName] = {
                "box": box,
                "scopeCombo": scopeCombo,
                "itemChecks": itemChecks,
            }
            contentLayout.addWidget(box)

        contentLayout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttonBox)
        result = {"ownedState": None}

        def acceptIfValid():
            ownedState = {}
            for componentName, entry in entries.items():
                if not entry["box"].isChecked():
                    continue
                combo = entry["scopeCombo"]
                if combo is None or combo.currentData() == "all":
                    ownedState[componentName] = {"kind": "all"}
                    continue
                selected = [
                    itemId for itemId, check in entry["itemChecks"].items()
                    if check.isChecked()
                ]
                if not selected:
                    QtWidgets.QMessageBox.warning(
                        dialog,
                        "Setup mode group controls",
                        f'Select at least one control for "{entry["box"].title()}" '
                        "or disable that component.",
                    )
                    return
                ownedState[componentName] = {
                    "kind": "items",
                    "items": selected,
                }
            result["ownedState"] = ownedState
            dialog.accept()

        buttonBox.accepted.connect(acceptIfValid)
        buttonBox.rejected.connect(dialog.reject)
        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None
        return result["ownedState"]

    def showDescriptionDialog(self, modeName, currentDescription):
        description, accepted = QtWidgets.QInputDialog.getMultiLineText(
            self,
            f"Edit description — {modeName}",
            "Description:",
            currentDescription or "",
        )
        if not accepted:
            return None
        return description.strip()

    def showModeComponentsDialog(self, modeName, components, includedComponents):
        """Enable saved controls and optionally capture new ones (without applying)."""
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(f"Edit preset controls — {modeName}")
        dialog.resize(490, 430)
        layout = QtWidgets.QVBoxLayout(dialog)
        explanation = QtWidgets.QLabel(
            "Choose which component settings this preset uses. Enabling a setting "
            "not yet saved captures its <b>current hardware value</b>; existing saved "
            "values are preserved. The group determines which settings are available."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        scroller = QtWidgets.QScrollArea()
        scroller.setWidgetResizable(True)
        inner = QtWidgets.QWidget()
        choicesLayout = QtWidgets.QVBoxLayout(inner)
        includedSet = set(includedComponents or [])
        checks = {}
        for component in components:
            name = component.get('name')
            if not name:
                continue
            row = QtWidgets.QWidget()
            rowLayout = QtWidgets.QVBoxLayout(row)
            rowLayout.setContentsMargins(0, 0, 0, 5)
            rowLayout.setSpacing(1)
            check = QtWidgets.QCheckBox(component.get('label') or name)
            allowed = bool(component.get('allowed', True))
            check.setChecked(allowed and name in includedSet)
            check.setEnabled(allowed)
            rowLayout.addWidget(check)
            scope = component.get('summary') or ''
            detail = ('Already saved — no recapture' if component.get('saved')
                      else 'New — capture current settings when enabled')
            if not allowed:
                detail = component.get('reason') or 'Outside group controls'
            elif scope:
                detail = scope + '  ·  ' + detail
            description = QtWidgets.QLabel(detail)
            description.setWordWrap(True)
            description.setStyleSheet('color: palette(mid); margin-left: 20px;')
            rowLayout.addWidget(description)
            choicesLayout.addWidget(row)
            checks[name] = check
        choicesLayout.addStretch(1)
        scroller.setWidget(inner)
        layout.addWidget(scroller, 1)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None
        return [name for name, check in checks.items() if check.isChecked()]

    def _modeTooltipText(self, summary):
        lines = []

        description = summary.get("description")
        if description:
            lines.append(description)

        shortcut = summary.get("shortcut")
        if shortcut:
            lines.append(f"Shortcut: {shortcut}")

        components = (
            summary.get("includedComponentLabels")
            or summary.get("includedComponents")
            or []
        )
        if components:
            lines.append("Includes: " + ", ".join(components))

        return "\n\n".join(lines)

    def _applyInspectDialogFont(self, dialog):
        font = QtGui.QFont(dialog.font())
        font.setPointSize(self.inspectDialogFontPointSize)
        dialog.setFont(font)
        dialog.setStyleSheet(
            f"QDialog QWidget {{ font-size: {self.inspectDialogFontPointSize}pt; }}"
        )
        return font

    def _applyPlainTextEditFont(self, edit, font):
        edit.setFont(font)
        edit.document().setDefaultFont(font)

    def _bindingCaptureRows(self, parentLayout, options):
        controls = {}
        for item in options.get('items') or []:
            row = QtWidgets.QWidget()
            layout = QtWidgets.QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(QtWidgets.QLabel(item['label']))
            source, refs = addBindingSourceControls(
                layout, item.get('choices') or [], kind=item.get('kind', 'fixed'),
                reference=item.get('reference'), capture=True)
            parentLayout.addWidget(row)
            controls[item['id']] = {'row': row, 'source': source, 'preset': refs}
        return controls

    def _collectBindingCaptureRows(self, dialog, controls, *, validate=False):
        result = {}
        for itemId, control in controls.items():
            if control['row'].isHidden():
                continue
            kind = control['source'].currentData()
            value = {'kind': kind}
            if kind == 'follow':
                reference = control['preset'].currentData()
                if not reference and validate:
                    QtWidgets.QMessageBox.warning(dialog, 'Setup mode',
                                                   f'Select a reference for {itemId}.')
                    return None
                value['reference'] = reference
            result[itemId] = value
        return {'bindings': result}

    def showSaveModeDialog(
            self, defaultName, defaultDescription, defaultShortcut,
            components, selectedComponents, componentCaptureOptions=None,
            groups=None, selectedGroupId="general", groupChoices=None,
            creation=False):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("New preset" if creation else "Save setup mode")
        dialog.resize(610, 610)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        nameEdit = QtWidgets.QLineEdit(defaultName or "")
        groupCombo = QtWidgets.QComboBox()
        groups = groups or [{"id": "general", "label": "Mode", "order": 0}]
        for group in sorted(groups, key=lambda item: item.get("order", 0)):
            groupCombo.addItem(group.get("label", group["id"]), group["id"])
        groupIndex = groupCombo.findData(selectedGroupId or "general")
        if groupIndex >= 0:
            groupCombo.setCurrentIndex(groupIndex)
        descriptionEdit = QtWidgets.QPlainTextEdit(defaultDescription or "")
        descriptionEdit.setFixedHeight(70)

        shortcutRow = QtWidgets.QWidget()
        shortcutLayout = QtWidgets.QHBoxLayout(shortcutRow)
        shortcutLayout.setContentsMargins(0, 0, 0, 0)
        shortcutEdit = self._makeShortcutEditor(defaultShortcut)
        clearShortcutButton = BetterPushButton("Clear", icon=instrumentIcon('clear'))
        clearShortcutButton.clicked.connect(lambda: self._clearShortcutEditor(shortcutEdit))
        shortcutLayout.addWidget(shortcutEdit, 1)
        shortcutLayout.addWidget(clearShortcutButton)

        form.addRow("Name:", nameEdit)
        form.addRow("Group:", groupCombo)
        form.addRow("Description:", descriptionEdit)
        form.addRow("Shortcut:", shortcutRow)
        layout.addLayout(form)

        includeGroup = QtWidgets.QGroupBox("Include in snapshot")
        includeLayout = QtWidgets.QVBoxLayout(includeGroup)
        includeLayout.setContentsMargins(6, 6, 6, 6)
        includeLayout.setSpacing(4)

        selectedComponents = set(selectedComponents or [])
        componentCaptureOptions = componentCaptureOptions or {}
        groupChoices = groupChoices or {}
        componentChecks = {}
        componentScopeLabels = {}
        captureControls = {}

        for component in components:
            componentWidget = QtWidgets.QWidget()
            componentLayout = QtWidgets.QVBoxLayout(componentWidget)
            componentLayout.setContentsMargins(0, 0, 0, 0)
            componentLayout.setSpacing(2)

            check = QtWidgets.QCheckBox(component)
            check.setChecked(component in selectedComponents)
            componentChecks[component] = check
            componentLayout.addWidget(check)
            scopeLabel = QtWidgets.QLabel()
            scopeLabel.setWordWrap(True)
            scopeLabel.setStyleSheet('color: palette(mid); margin-left: 20px;')
            componentLayout.addWidget(scopeLabel)
            componentScopeLabels[component] = scopeLabel

            options = componentCaptureOptions.get(component) or {}
            if options.get('kind') == 'bindings':
                optionsWidget = QtWidgets.QWidget()
                optionsLayout = QtWidgets.QVBoxLayout(optionsWidget)
                optionsLayout.setContentsMargins(22, 0, 0, 4)
                rows = self._bindingCaptureRows(optionsLayout, options)
                check.toggled.connect(optionsWidget.setEnabled)
                componentLayout.addWidget(optionsWidget)
                captureControls[component] = {'metadata': options, 'items': rows,
                                              'widget': optionsWidget}
            elif options.get('kind') == 'snapshot_groups':
                optionsWidget = QtWidgets.QWidget()
                optionsLayout = QtWidgets.QVBoxLayout(optionsWidget)
                optionsLayout.setContentsMargins(22, 0, 0, 4)
                allCheck = QtWidgets.QCheckBox('All settings')
                allCheck.setChecked(True)
                optionsLayout.addWidget(allCheck)
                groupChecks = {}
                for item in options.get('items') or []:
                    itemCheck = QtWidgets.QCheckBox(item.get('label') or item['id'])
                    itemCheck.setChecked(True)
                    groupChecks[item['id']] = itemCheck
                    optionsLayout.addWidget(itemCheck)
                def toggleGroups(checked, *, checks=groupChecks):
                    for itemCheck in checks.values():
                        itemCheck.setEnabled(not checked)
                allCheck.toggled.connect(toggleGroups)
                toggleGroups(allCheck.isChecked())
                check.toggled.connect(optionsWidget.setEnabled)
                componentLayout.addWidget(optionsWidget)
                captureControls[component] = {'metadata': options, 'widget': optionsWidget,
                                              'allCheck': allCheck, 'groupChecks': groupChecks}
            elif options.get('kind') == 'power_bindings':
                optionsWidget = QtWidgets.QWidget()
                optionsLayout = QtWidgets.QVBoxLayout(optionsWidget)
                optionsLayout.setContentsMargins(22, 0, 0, 4)
                optionsLayout.setSpacing(3)
                sectionControls = {}

                for section in options.get('sections', []):
                    sectionId = section.get('id')
                    if not sectionId:
                        continue
                    sectionCheck = None
                    if section.get('checkable'):
                        sectionCheck = QtWidgets.QCheckBox(section.get('label') or sectionId)
                        sectionCheck.setChecked(bool(section.get('included', True)))
                        optionsLayout.addWidget(sectionCheck)

                    if section.get('snapshotOnly'):
                        sectionControls[sectionId] = {'check': sectionCheck, 'source': None, 'preset': None}
                        continue
                    sourceRow = QtWidgets.QWidget()
                    sourceLayout = QtWidgets.QHBoxLayout(sourceRow)
                    sourceLayout.setContentsMargins(
                        18 if sectionCheck is not None else 0, 0, 0, 0
                    )
                    sourceLayout.setSpacing(5)
                    sourceLayout.addWidget(QtWidgets.QLabel(
                        'Source:' if sectionCheck is not None else 'Power source:'
                    ))
                    sourceCombo, presetCombo = addBindingSourceControls(
                        sourceLayout, [{'label': name, 'value': name}
                                       for name in section.get('presetNames') or []],
                        kind=section.get('bindingKind', 'snapshot'),
                        reference=section.get('presetName'), capture=True,
                        fixedKind='snapshot', followKind='preset',
                        fixedLabel='Fixed (current values)')
                    optionsLayout.addWidget(sourceRow)

                    def updatePresetVisibility(
                        _index=None, *, source=sourceCombo, preset=presetCombo,
                        sectionCheck=sectionCheck, row=sourceRow
                    ):
                        included = sectionCheck is None or sectionCheck.isChecked()
                        row.setEnabled(included)
                        preset.setVisible(source.currentData() == 'preset')

                    sourceCombo.currentIndexChanged.connect(updatePresetVisibility)
                    if sectionCheck is not None:
                        sectionCheck.toggled.connect(updatePresetVisibility)
                    updatePresetVisibility()

                    sectionControls[sectionId] = {
                        'check': sectionCheck,
                        'source': sourceCombo,
                        'preset': presetCombo, 'row': sourceRow,
                    }

                optionsWidget.setEnabled(check.isChecked())
                check.toggled.connect(optionsWidget.setEnabled)
                componentLayout.addWidget(optionsWidget)
                captureControls[component] = {
                    'metadata': options,
                    'sections': sectionControls,
                    'widget': optionsWidget,
                }

            includeLayout.addWidget(componentWidget)

        scopeScroll = QtWidgets.QScrollArea()
        scopeScroll.setWidgetResizable(True)
        scopeScroll.setWidget(includeGroup)
        layout.addWidget(scopeScroll, 1)
        groupHint = QtWidgets.QLabel(
            "Group Controls… in the Manager defines the allowed settings. "
            "Unchecked components are not captured."
        )
        groupHint.setWordWrap(True)
        layout.addWidget(groupHint)

        def updateGroupScope(_index=None):
            groupId = groupCombo.currentData() or 'general'
            choices = groupChoices.get(groupId, {})
            anyAllowed = False
            for component, check in componentChecks.items():
                choice = choices.get(component, {})
                allowed = bool(choice.get('allowed', True))
                anyAllowed = anyAllowed or allowed
                check.setEnabled(allowed)
                if not allowed:
                    check.setChecked(False)
                label = componentScopeLabels[component]
                label.setText((choice.get('summary') or 'All settings') if allowed
                              else 'Unavailable in this group — see tooltip / group Controls…')
                label.setToolTip(choice.get('reason') or choice.get('summary') or '')
                if component in captureControls:
                    optionWidget = captureControls[component].get('widget')
                    if optionWidget is not None:
                        controls = captureControls[component]
                        scoped = scopeCaptureOptions(controls['metadata'],
                            choice.get('scope') or ({'kind': 'all'} if allowed else None))
                        optionWidget.setVisible(bool(scoped) and allowed)
                        optionWidget.setEnabled(allowed and check.isChecked())
                        if controls['metadata'].get('kind') == 'snapshot_groups':
                            allCheck = controls['allCheck']
                            allowAll = bool((scoped or {}).get('allowAll'))
                            allCheck.setVisible(allowAll)
                            allCheck.setChecked(allowAll)
                            visibleIds = {item['id'] for item in (scoped or {}).get('items', [])}
                            for itemId, itemCheck in controls['groupChecks'].items():
                                itemCheck.setVisible(itemId in visibleIds)
                                itemCheck.setChecked(itemId in visibleIds)
                                itemCheck.setEnabled(not allowAll)
                        elif 'items' in controls:
                            visibleIds = {item['id'] for item in (scoped or {}).get('items', [])}
                            for itemId, control in controls['items'].items():
                                control['row'].setVisible(itemId in visibleIds)
                        elif controls['metadata'].get('itemScoped'):
                            visibleIds = {item['id'] for item in (scoped or {}).get('sections', [])}
                            for itemId, control in controls['sections'].items():
                                visible = itemId in visibleIds
                                if control['check'] is not None:
                                    control['check'].setVisible(visible)
                                if control.get('row') is not None:
                                    control['row'].setVisible(visible)
            groupHint.setText(
                "Only group-permitted settings will be saved. "
                "Configure group controls in the Manager to change this scope."
                if anyAllowed else
                "No available components in this group. You may create an empty preset, "
                "then configure its group controls in the Manager."
            )

        groupCombo.currentIndexChanged.connect(updateGroupScope)
        updateGroupScope()

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttonBox)

        def collectCaptureOptions(validate=False):
            collected = {}
            for component, controls in captureControls.items():
                if not componentChecks[component].isChecked():
                    continue
                if controls['widget'].isHidden():
                    continue
                metadata = controls['metadata']
                if metadata.get('kind') == 'snapshot_groups':
                    allSelected = not controls['allCheck'].isHidden() and controls['allCheck'].isChecked()
                    itemIds = [itemId for itemId, itemCheck in controls['groupChecks'].items()
                               if not itemCheck.isHidden() and itemCheck.isChecked()]
                    if validate and not allSelected and not itemIds:
                        QtWidgets.QMessageBox.warning(dialog, 'Save setup mode',
                                                      f'Select at least one setting for {component}.')
                        return None
                    collected[component] = {'kind': 'snapshot_groups', 'all': allSelected,
                                            'items': itemIds}
                    continue
                if metadata.get('kind') == 'bindings':
                    values = self._collectBindingCaptureRows(dialog, controls['items'], validate=validate)
                    if values is None:
                        return None
                    collected[component] = values
                    continue
                sections = []
                anyIncluded = False
                for sectionMeta in metadata.get('sections', []):
                    sectionId = sectionMeta.get('id')
                    control = controls['sections'].get(sectionId)
                    if control is None or (metadata.get('itemScoped') and
                            control['check'] is not None and control['check'].isHidden()):
                        continue
                    included = (
                        control['check'] is None or control['check'].isChecked()
                    )
                    anyIncluded = anyIncluded or included
                    bindingKind = control['source'].currentData() if control['source'] is not None else 'snapshot'
                    presetName = control['preset'].currentData() if control['preset'] is not None else None
                    if validate and included and bindingKind == 'preset' and not presetName:
                        QtWidgets.QMessageBox.warning(
                            dialog, 'Save setup mode',
                            f'Select a preset for {component}'
                            + (f' / {sectionMeta.get("label")}' if sectionMeta.get('label') else '')
                            + '.'
                        )
                        return None
                    sections.append({
                        'id': sectionId,
                        'included': included,
                        'bindingKind': bindingKind,
                        'presetName': presetName,
                        'fallbackPowers': sectionMeta.get('fallbackPowers') or {},
                    })
                if validate and (metadata.get('itemScoped') or metadata.get('powerMode') == 'separated') and not anyIncluded:
                    QtWidgets.QMessageBox.warning(
                        dialog, 'Save setup mode',
                        f'Select at least one setting for {component}.'
                    )
                    return None
                collected[component] = {
                    'kind': metadata.get('kind'),
                    'powerMode': metadata.get('powerMode'),
                    'sections': sections,
                }
            return collected

        def acceptIfValid():
            if not nameEdit.text().strip():
                QtWidgets.QMessageBox.warning(dialog, "Save setup mode", "Mode name is required.")
                return

            included = [
                component for component, check in componentChecks.items()
                if check.isChecked()
            ]
            if not included:
                confirmation = QtWidgets.QMessageBox.question(
                    dialog, "Create empty preset?",
                    "No components selected. Create a preset without saved settings? "
                    "You can add settings later in the Manager.",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
                if confirmation != QtWidgets.QMessageBox.Yes:
                    return
            if collectCaptureOptions(validate=True) is None:
                return
            dialog.accept()

        buttonBox.accepted.connect(acceptIfValid)
        buttonBox.rejected.connect(dialog.reject)

        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None

        return {
            "name": nameEdit.text().strip(),
            "groupId": groupCombo.currentData() or "general",
            "description": descriptionEdit.toPlainText().strip(),
            "shortcut": self._shortcutEditorText(shortcutEdit),
            "components": [
                component for component, check in componentChecks.items()
                if check.isChecked()
            ],
            "captureOptions": collectCaptureOptions(validate=False),
        }

    def showUpdateModeDialog(self, modeName, summaries, warnings):
        """Show a structured, selective setup-mode Update dialog.

        Returns ``None`` on cancel or a dict containing selected components,
        component subsection selections, and component capture options.
        """
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Update setup mode")
        dialog.resize(680, 520 if summaries else 250)

        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(
            f'Changed settings in "{modeName}" are listed below. '
            'Unchecked state is kept unchanged.'
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        content = QtWidgets.QWidget()
        contentLayout = QtWidgets.QVBoxLayout(content)
        contentLayout.setContentsMargins(6, 6, 6, 6)
        contentLayout.setSpacing(8)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        componentChecks = {}
        partChecks = {}
        captureControls = {}
        plainPartChecks = {}

        def addDiffLines(parentLayout, lines, changed):
            if not lines:
                text = (
                    "(difference detected, but this component does not describe it)"
                    if changed else "(no changes)"
                )
                label = QtWidgets.QLabel(text)
                label.setEnabled(False)
                parentLayout.addWidget(label)
                return
            for line in lines:
                label = QtWidgets.QLabel(str(line))
                label.setWordWrap(True)
                if not changed:
                    label.setEnabled(False)
                parentLayout.addWidget(label)

        if not summaries:
            emptyLabel = QtWidgets.QLabel(
                'No changes detected in the available saved settings.'
            )
            emptyLabel.setWordWrap(True)
            contentLayout.addWidget(emptyLabel)

        for summary in summaries:
            componentName = summary.get('name')
            if not componentName:
                continue
            available = bool(summary.get('available', True))
            diff = summary.get('diff') or {}
            options = summary.get('captureOptions') or {}

            frame = QtWidgets.QFrame()
            frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
            frameLayout = QtWidgets.QVBoxLayout(frame)
            frameLayout.setContentsMargins(8, 6, 8, 6)
            frameLayout.setSpacing(4)

            check = QtWidgets.QCheckBox(summary.get('label') or componentName)
            check.setChecked(bool(summary.get('selected', True)) and available)
            check.setEnabled(available)
            font = check.font()
            font.setBold(True)
            check.setFont(font)
            componentChecks[componentName] = check
            frameLayout.addWidget(check)

            body = QtWidgets.QWidget()
            bodyLayout = QtWidgets.QVBoxLayout(body)
            bodyLayout.setContentsMargins(22, 0, 0, 2)
            bodyLayout.setSpacing(3)
            body.setEnabled(check.isChecked() and available)
            check.toggled.connect(lambda checked, body=body: body.setEnabled(checked))

            notice = diff.get('notice') or options.get('notice')
            if notice:
                noticeLabel = QtWidgets.QLabel(str(notice))
                noticeLabel.setWordWrap(True)
                bodyLayout.addWidget(noticeLabel)

            if options.get('kind') == 'bindings':
                addDiffLines(bodyLayout, diff.get('lines') or [], bool(diff.get('changed')))
                rows = self._bindingCaptureRows(bodyLayout, options)
                captureControls[componentName] = {'metadata': options, 'items': rows}
            elif options.get('kind') == 'power_bindings':
                powerMode = options.get('powerMode')
                sectionDiffs = {
                    section.get('id'): section
                    for section in diff.get('sections') or []
                    if isinstance(section, dict) and section.get('id')
                }
                sectionControls = {}
                partChecks[componentName] = {}

                visibleSectionIds = {
                    sectionId for sectionId, sectionDiff in sectionDiffs.items()
                    if sectionDiff.get('changed')
                }
                for section in options.get('sections') or []:
                    sectionId = section.get('id')
                    if not sectionId:
                        continue
                    separated = options.get('itemScoped') or powerMode == 'separated'
                    if separated and sectionId not in visibleSectionIds:
                        continue
                    sectionCheck = None
                    sectionContainer = QtWidgets.QWidget()
                    sectionLayout = QtWidgets.QVBoxLayout(sectionContainer)
                    sectionLayout.setContentsMargins(0, 0, 0, 3)
                    sectionLayout.setSpacing(2)

                    if separated:
                        sectionCheck = QtWidgets.QCheckBox(section.get('label') or sectionId)
                        sectionCheck.setChecked(bool(section.get('updateSelected', True)))
                        sectionLayout.addWidget(sectionCheck)
                        partChecks[componentName][sectionId] = sectionCheck

                    sectionDiff = sectionDiffs.get(sectionId) or {}
                    diffHolder = QtWidgets.QWidget()
                    diffLayout = QtWidgets.QVBoxLayout(diffHolder)
                    diffLayout.setContentsMargins(18 if separated else 0, 0, 0, 0)
                    diffLayout.setSpacing(1)
                    addDiffLines(
                        diffLayout,
                        sectionDiff.get('lines') if separated else diff.get('lines'),
                        bool(sectionDiff.get('changed') if separated else diff.get('changed')),
                    )
                    sectionLayout.addWidget(diffHolder)

                    if section.get('snapshotOnly'):
                        sectionControls[sectionId] = {'check': sectionCheck, 'source': None, 'preset': None}
                        bodyLayout.addWidget(sectionContainer)
                        continue
                    sourceRow = QtWidgets.QWidget()
                    sourceLayout = QtWidgets.QHBoxLayout(sourceRow)
                    sourceLayout.setContentsMargins(18 if separated else 0, 0, 0, 0)
                    sourceLayout.setSpacing(5)
                    sourceLayout.addWidget(QtWidgets.QLabel(
                        'Source:' if separated else 'Power source:'
                    ))
                    sourceCombo, presetCombo = addBindingSourceControls(
                        sourceLayout, [{'label': name, 'value': name}
                                       for name in section.get('presetNames') or []],
                        kind=section.get('bindingKind', 'snapshot'),
                        reference=section.get('presetName'), capture=True,
                        fixedKind='snapshot', followKind='preset',
                        fixedLabel='Fixed (current values)')
                    sectionLayout.addWidget(sourceRow)

                    def updateSourceState(
                        _value=None, *, source=sourceCombo, preset=presetCombo,
                        row=sourceRow, sectionCheck=sectionCheck
                    ):
                        selected = sectionCheck is None or sectionCheck.isChecked()
                        row.setEnabled(selected)
                        preset.setVisible(source.currentData() == 'preset')

                    sourceCombo.currentIndexChanged.connect(updateSourceState)
                    if sectionCheck is not None:
                        sectionCheck.toggled.connect(updateSourceState)
                    updateSourceState()

                    sectionControls[sectionId] = {
                        'check': sectionCheck,
                        'source': sourceCombo,
                        'preset': presetCombo,
                    }
                    bodyLayout.addWidget(sectionContainer)

                captureControls[componentName] = {
                    'metadata': options,
                    'sections': sectionControls,
                }
                # A changed internal field may not belong to Live or Scan.
                # Still show the actual difference in that case.
                if not sectionControls and diff.get('changed'):
                    addDiffLines(bodyLayout, diff.get('lines') or [], True)
            elif diff.get('itemScoped'):
                checks = {}
                for section in diff.get('sections') or []:
                    if not section.get('changed'):
                        continue
                    sectionCheck = QtWidgets.QCheckBox(section.get('label') or section['id'])
                    sectionCheck.setChecked(True)
                    checks[section['id']] = sectionCheck
                    bodyLayout.addWidget(sectionCheck)
                    holder = QtWidgets.QWidget()
                    holderLayout = QtWidgets.QVBoxLayout(holder)
                    holderLayout.setContentsMargins(18, 0, 0, 0)
                    addDiffLines(holderLayout, section.get('lines') or [], True)
                    sectionCheck.toggled.connect(holder.setEnabled)
                    bodyLayout.addWidget(holder)
                plainPartChecks[componentName] = checks
            else:
                addDiffLines(
                    bodyLayout, diff.get('lines') or [], bool(diff.get('changed'))
                )

            frameLayout.addWidget(body)
            contentLayout.addWidget(frame)

        contentLayout.addStretch(1)

        if warnings:
            warningLabel = QtWidgets.QLabel(
                "Snapshot warnings:\n" + "\n".join(str(w) for w in warnings)
            )
            warningLabel.setWordWrap(True)
            layout.addWidget(warningLabel)

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel
        )
        saveButton = buttonBox.button(QtWidgets.QDialogButtonBox.Save)
        if saveButton is not None:
            saveButton.setText("Update selected")
            saveButton.setEnabled(bool(componentChecks))
        layout.addWidget(buttonBox)

        def collectResult(validate=False):
            selectedComponents = [
                name for name, check in componentChecks.items() if check.isChecked()
            ]
            if validate and not selectedComponents:
                QtWidgets.QMessageBox.warning(
                    dialog, "Update setup mode", "Select at least one component to update."
                )
                return None

            selectedParts = {}
            captureOptions = {}
            for componentName, checks in plainPartChecks.items():
                if componentName not in selectedComponents:
                    continue
                selected = [item for item, check in checks.items() if check.isChecked()]
                if validate and not selected:
                    QtWidgets.QMessageBox.warning(dialog, 'Update setup mode',
                        f'Select at least one setting for {componentName}, or uncheck this component.')
                    return None
                selectedParts[componentName] = selected

            for componentName, controls in captureControls.items():
                if componentName not in selectedComponents:
                    continue
                metadata = controls['metadata']
                if metadata.get('kind') == 'bindings':
                    values = self._collectBindingCaptureRows(dialog, controls['items'], validate=validate)
                    if values is None:
                        return None
                    captureOptions[componentName] = values
                    continue
                sections = []
                selectedSectionIds = []
                for sectionMeta in metadata.get('sections') or []:
                    sectionId = sectionMeta.get('id')
                    control = controls['sections'].get(sectionId)
                    if control is None:
                        # Keep the original capture policy for unchanged
                        # sections; mergeSetupModeState will retain their
                        # saved values when only changed sections are selected.
                        sections.append({
                            'id': sectionId,
                            'included': True,
                            'bindingKind': sectionMeta.get('bindingKind', 'snapshot'),
                            'presetName': sectionMeta.get('presetName'),
                            'fallbackPowers': sectionMeta.get('fallbackPowers') or {},
                        })
                        continue
                    selected = control['check'] is None or control['check'].isChecked()
                    if selected:
                        selectedSectionIds.append(sectionId)
                    bindingKind = control['source'].currentData() if control['source'] is not None else 'snapshot'
                    presetName = control['preset'].currentData() if control['preset'] is not None else None
                    if validate and selected and bindingKind == 'preset' and not presetName:
                        QtWidgets.QMessageBox.warning(
                            dialog, "Update setup mode",
                            f'Select a preset for {componentName}'
                            + (f' / {sectionMeta.get("label")}' if sectionMeta.get('label') else '')
                            + '.'
                        )
                        return None
                    sections.append({
                        'id': sectionId,
                        # Update candidates contain the current subsection; the
                        # merge hook decides whether an unchecked subsection is
                        # kept from the old payload.
                        'included': True,
                        'bindingKind': bindingKind,
                        'presetName': presetName,
                        'fallbackPowers': sectionMeta.get('fallbackPowers') or {},
                    })

                if metadata.get('itemScoped') or metadata.get('powerMode') == 'separated':
                    if validate and controls['sections'] and not selectedSectionIds:
                        QtWidgets.QMessageBox.warning(
                            dialog, "Update setup mode",
                            f'Select at least one setting for {componentName}, '
                            'or uncheck this component.'
                        )
                        return None
                    selectedParts[componentName] = selectedSectionIds

                captureOptions[componentName] = {
                    'kind': metadata.get('kind'),
                    'powerMode': metadata.get('powerMode'),
                    'sections': sections,
                }

            return {
                'components': selectedComponents,
                'selectedParts': selectedParts,
                'captureOptions': captureOptions,
            }

        def acceptIfValid():
            if collectResult(validate=True) is None:
                return
            dialog.accept()

        buttonBox.accepted.connect(acceptIfValid)
        buttonBox.rejected.connect(dialog.reject)

        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None
        return collectResult(validate=False)

    def showShortcutDialog(self, modeName, currentShortcut):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Set setup mode shortcut")

        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel(modeName))

        row = QtWidgets.QWidget()
        rowLayout = QtWidgets.QHBoxLayout(row)
        rowLayout.setContentsMargins(0, 0, 0, 0)
        shortcutEdit = self._makeShortcutEditor(currentShortcut)
        clearButton = BetterPushButton("Clear", icon=instrumentIcon('clear'))
        clearButton.clicked.connect(lambda: self._clearShortcutEditor(shortcutEdit))
        rowLayout.addWidget(shortcutEdit, 1)
        rowLayout.addWidget(clearButton)
        layout.addWidget(row)

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttonBox)
        buttonBox.accepted.connect(dialog.accept)
        buttonBox.rejected.connect(dialog.reject)

        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None

        return self._shortcutEditorText(shortcutEdit)

    def showSafetySettingsDialog(self, settings):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Setup mode safety")

        layout = QtWidgets.QVBoxLayout(dialog)

        warnCheck = QtWidgets.QCheckBox("Warn above laser power threshold")
        warnCheck.setChecked(bool(settings.get("warnAboveLaserPowerThreshold", True)))
        layout.addWidget(warnCheck)

        thresholdSpin = QtWidgets.QDoubleSpinBox()
        thresholdSpin.setRange(0.0, 1000000.0)
        thresholdSpin.setDecimals(3)
        thresholdSpin.setSuffix(" mW")
        try:
            thresholdValue = float(settings.get("laserPowerThresholdMw", 50.0))
        except (TypeError, ValueError):
            thresholdValue = 50.0
        thresholdSpin.setValue(thresholdValue)

        form = QtWidgets.QFormLayout()
        form.addRow("Threshold:", thresholdSpin)
        layout.addLayout(form)

        shortcutCheck = QtWidgets.QCheckBox("Confirm shortcut applies when warning is triggered")
        shortcutCheck.setChecked(bool(settings.get("confirmHighPowerShortcutApply", True)))
        layout.addWidget(shortcutCheck)

        suppressedCount = sum(len(settings.get(key, []) or []) for key in
                              ("suppressedWarnings", "suppressedFailures", "suppressedRequirementFailures"))
        clearSuppressedCheck = QtWidgets.QCheckBox(
            f"Show hidden warnings and confirmations again ({suppressedCount} hidden)"
        )
        clearSuppressedCheck.setEnabled(suppressedCount > 0)
        layout.addWidget(clearSuppressedCheck)

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttonBox)
        buttonBox.accepted.connect(dialog.accept)
        buttonBox.rejected.connect(dialog.reject)

        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None

        return {
            "warnAboveLaserPowerThreshold": warnCheck.isChecked(),
            "laserPowerThresholdMw": thresholdSpin.value(),
            "confirmHighPowerShortcutApply": shortcutCheck.isChecked(),
            "clearSuppressedWarnings": clearSuppressedCheck.isChecked(),
        }

    def showSmartMicroscopyRolesDialog(self, workflowNames, availableModes, currentConfig):
        """Show dialog for configuring smart microscopy role-to-mode mappings.

        Args:
            workflowNames: List of workflow names (from controllers + setupInfo)
            availableModes: List of available setup mode names
            currentConfig: Dict with 'modes', 'policies', 'enabled' keys containing
                current configuration from setupInfo

        Returns:
            Dict with 'modes', 'policies', 'enabled' keys, or None if cancelled
        """
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Smart Microscopy Roles")
        dialog.setMinimumWidth(600)

        layout = QtWidgets.QVBoxLayout(dialog)

        label = QtWidgets.QLabel(
            "Assign setup modes to workflow roles. Each workflow can define modes for "
            "scouting, event, resume, idle, and validation phases."
        )
        label.setWordWrap(True)
        layout.addWidget(label)

        layout.addSpacing(8)

        currentModes = currentConfig.get("modes", {})
        currentPolicies = currentConfig.get("policies", {})
        currentEnabled = currentConfig.get("enabled", {})

        roleNames = ("scouting", "event", "resume", "idle", "validation")
        policyNames = ("blockOnHazard", "warnOnly", "allow")

        roleWidgets = {}
        missingAssignments = []

        scrollArea = QtWidgets.QScrollArea()
        scrollArea.setWidgetResizable(True)
        scrollWidget = QtWidgets.QWidget()
        scrollLayout = QtWidgets.QVBoxLayout(scrollWidget)

        for workflowName in sorted(workflowNames):
            groupBox = QtWidgets.QGroupBox(workflowName)
            groupLayout = QtWidgets.QVBoxLayout(groupBox)

            enabledCheck = QtWidgets.QCheckBox("Enable smart mode switching for this workflow")
            enabledCheck.setChecked(currentEnabled.get(workflowName, False))
            groupLayout.addWidget(enabledCheck)

            rolesForm = QtWidgets.QFormLayout()
            workflowRoleCombos = {}
            workflowModes = currentModes.get(workflowName, {})

            for role in roleNames:
                combo = QtWidgets.QComboBox()
                combo.addItem("", "")
                for modeName in availableModes:
                    combo.addItem(modeName, modeName)

                currentMode = workflowModes.get(role, "")
                if currentMode and currentMode not in availableModes:
                    combo.addItem(f"{currentMode} (missing)", currentMode)
                    missingAssignments.append(f"{workflowName}.{role}: {currentMode}")

                index = combo.findData(currentMode)
                combo.setCurrentIndex(index if index >= 0 else 0)
                rolesForm.addRow(f"{role.capitalize()}:", combo)
                workflowRoleCombos[role] = combo

            groupLayout.addLayout(rolesForm)

            policyForm = QtWidgets.QFormLayout()
            policyCombo = QtWidgets.QComboBox()
            policyCombo.addItems(policyNames)
            currentPolicy = currentPolicies.get(workflowName, 'blockOnHazard')
            if currentPolicy in policyNames:
                policyCombo.setCurrentText(currentPolicy)
            else:
                policyCombo.setCurrentText('blockOnHazard')
            policyForm.addRow("Hazard policy:", policyCombo)
            groupLayout.addLayout(policyForm)

            roleWidgets[workflowName] = {
                'enabled': enabledCheck,
                'roles': workflowRoleCombos,
                'policy': policyCombo,
            }

            scrollLayout.addWidget(groupBox)

        scrollLayout.addStretch(1)
        scrollArea.setWidget(scrollWidget)
        layout.addWidget(scrollArea)

        statusLabel = QtWidgets.QLabel("")
        statusLabel.setWordWrap(True)
        if missingAssignments:
            statusLabel.setText(
                "Missing configured setup modes: " + "; ".join(missingAssignments)
            )
        layout.addWidget(statusLabel)

        buttonBox = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        layout.addWidget(buttonBox)
        buttonBox.accepted.connect(dialog.accept)
        buttonBox.rejected.connect(dialog.reject)

        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None

        resultModes = {}
        resultPolicies = {}
        resultEnabled = {}

        for workflowName, widgets in roleWidgets.items():
            enabled = widgets['enabled'].isChecked()
            resultEnabled[workflowName] = enabled

            workflowModes = {}
            for role, combo in widgets['roles'].items():
                modeName = combo.currentData()
                modeName = str(modeName).strip() if modeName is not None else ""
                if modeName:
                    workflowModes[role] = modeName

            if workflowModes:
                resultModes[workflowName] = workflowModes

            policy = widgets['policy'].currentText()
            if policy and policy != 'blockOnHazard':
                resultPolicies[workflowName] = policy

        return {
            'modes': resultModes,
            'policies': resultPolicies,
            'enabled': resultEnabled,
        }

    def showModeGroupDialog(self, modeName, groups, currentGroupId):
        labels = [group.get("label", group["id"]) for group in groups]
        ids = [group["id"] for group in groups]
        currentIndex = ids.index(currentGroupId) if currentGroupId in ids else 0
        selectedLabel, accepted = QtWidgets.QInputDialog.getItem(
            self, "Setup mode group", f'Group for "{modeName}":',
            labels, currentIndex, False
        )
        if not accepted:
            return None
        try:
            return ids[labels.index(selectedLabel)]
        except (ValueError, IndexError):
            return None

    def askDeleteGroup(self, groupLabel):
        return self._askQuestion(
            "Delete setup mode group",
            f'Delete empty group "{groupLabel}"?'
        )

    def showNameDialog(self, title, label, suggested=""):
        result, okClicked = QtWidgets.QInputDialog.getText(
            self, title, label,
            flags=QtCore.Qt.WindowSystemMenuHint | QtCore.Qt.WindowTitleHint,
            text=suggested or ""
        )
        return result.strip() if okClicked and result.strip() else None

    def askOverwriteMode(self, modeName):
        return self._askQuestion(
            "Overwrite setup mode",
            f'Setup mode "{modeName}" already exists. Overwrite it?'
        )

    def askDeleteMode(self, modeName):
        return self._askQuestion(
            "Delete setup mode",
            f'Delete setup mode "{modeName}"?'
        )

    def askShortcutConflict(self, shortcut, otherModeName):
        return self._askQuestion(
            "Shortcut already used",
            f'Shortcut "{shortcut}" is already assigned to "{otherModeName}". Replace it?'
        )

    def confirmHighPowerApply(self, modeName, laserEntries, thresholdMw):
        details = "\n".join(
            f'- {entry["laserName"]}: {entry["value"]:.3g} {entry["units"]}'
            for entry in laserEntries
        )

        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle("Laser power warning")
        box.setText(
            f'Setup mode "{modeName}" turns on laser power above {thresholdMw:.3g} mW.'
        )
        box.setInformativeText(details)

        applyButton = box.addButton("Apply", QtWidgets.QMessageBox.AcceptRole)
        cancelButton = box.addButton(QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(cancelButton)
        self._execDialog(box)
        return box.clickedButton() == applyButton

    def confirmRequiredSetupModeFailure(self, requestedName, requiredName, warnings,
                                        failedComponents):
        """Ask whether to continue a paused load; remember only an affirmative choice for this session."""
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle("Required Setup Mode failed")
        box.setTextFormat(QtCore.Qt.PlainText)
        box.setText(f'Setup mode "{requestedName}" has not been applied.')
        box.setInformativeText(
            f'The required setup mode "{requiredName}" could not be fully applied.\n'
            f'Failed components: {", ".join(failedComponents)}.\n\n'
            + "\n".join(warnings)
            + "\n\nSome settings may already have changed. Cancel stops the sequence; "
              "Apply anyway continues despite the failed requirement."
        )
        applyButton = box.addButton("Apply anyway", QtWidgets.QMessageBox.AcceptRole)
        cancelButton = box.addButton(QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(cancelButton)
        box.setEscapeButton(cancelButton)
        remember = QtWidgets.QCheckBox("Don't ask again for these failures during this session")
        box.setCheckBox(remember)
        self._execDialog(box)
        proceed = box.clickedButton() == applyButton
        return proceed, proceed and remember.isChecked()

    def showWarnings(self, title, warnings, allowSuppress=False):
        if not warnings:
            return False

        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle(title)
        box.setText(title)
        box.setInformativeText("\n".join(warnings))
        box.addButton(QtWidgets.QMessageBox.Ok)

        suppressCheck = None
        if allowSuppress:
            suppressCheck = QtWidgets.QCheckBox("Don't show these warnings again")
            if hasattr(box, "setCheckBox"):
                box.setCheckBox(suppressCheck)

        if allowSuppress and suppressCheck is not None and not hasattr(box, "setCheckBox"):
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(title)
            layout = QtWidgets.QVBoxLayout(dialog)
            label = QtWidgets.QLabel("\n".join(warnings))
            label.setWordWrap(True)
            layout.addWidget(label)
            layout.addWidget(suppressCheck)
            buttonBox = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok)
            buttonBox.accepted.connect(dialog.accept)
            layout.addWidget(buttonBox)
            self._execDialog(dialog)
            return suppressCheck.isChecked()

        self._execDialog(box)
        return bool(suppressCheck is not None and suppressCheck.isChecked())

    def showError(self, title, message):
        QtWidgets.QMessageBox.critical(self, title, message)

    def showInformation(self, title, message):
        QtWidgets.QMessageBox.information(self, title, message)

    def _onModeIndexChanged(self, _index):
        self._updateInfoButton()
        self._updateModeControls()

    def _onModeActivated(self, _index):
        modeName = self.getSelectedModeName()
        if modeName:
            self.sigModeSelected.emit(modeName)

    def _onGroupIndexChanged(self, groupId):
        self._updateModeControls()

    def _onGroupActivated(self, groupId):
        modeName = self.getSelectedModeName(groupId)
        if modeName:
            self.sigGroupModeSelected.emit(groupId, modeName)

    def _updateInfoButton(self):
        self.infoButton.setToolTip("Open setup mode manager")
        self.infoButton.setEnabled(self._backendAvailable)

    def _updateModeControls(self):
        for groupId, row in self._groupRows.items():
            hasModes = any(
                summary.get("groupId", "general") == groupId
                for summary in self._modeSummaries.values()
            )
            hasMode = row["combo"].currentData() is not None
            row["combo"].setEnabled(self._backendAvailable and hasModes)
            row["reloadButton"].setEnabled(self._backendAvailable and hasMode)
            row["updateButton"].setEnabled(self._backendAvailable and hasMode)

        hasGeneralMode = self.getSelectedModeName("general") is not None
        hasUsableGeneralMode = self._backendAvailable and hasGeneralMode
        self.moreButton.setEnabled(self._backendAvailable)
        self.newModeAction.setEnabled(self._backendAvailable)
        self.manageModesAction.setEnabled(self._backendAvailable)
        self.selectedModeHeader.setText(
            f"Selected Mode preset: {self.getSelectedModeName('general')}"
            if hasGeneralMode else "No Mode preset selected"
        )
        self.renameAction.setEnabled(hasUsableGeneralMode)
        self.duplicateAction.setEnabled(hasUsableGeneralMode)
        self.shortcutAction.setEnabled(hasUsableGeneralMode)
        self.smartMicroscopyRolesAction.setEnabled(self._backendAvailable)
        self.deleteAction.setEnabled(hasUsableGeneralMode)

    def _makeShortcutEditor(self, shortcut):
        if hasattr(QtWidgets, "QKeySequenceEdit"):
            editor = QtWidgets.QKeySequenceEdit()
            if shortcut:
                editor.setKeySequence(QtGui.QKeySequence(shortcut))
        else:
            editor = QtWidgets.QLineEdit(shortcut or "")
            editor.setPlaceholderText("F3")
        return editor

    def _clearShortcutEditor(self, editor):
        if hasattr(QtWidgets, "QKeySequenceEdit") and isinstance(editor, QtWidgets.QKeySequenceEdit):
            editor.setKeySequence(QtGui.QKeySequence())
        else:
            editor.clear()

    def _shortcutEditorText(self, editor):
        if hasattr(QtWidgets, "QKeySequenceEdit") and isinstance(editor, QtWidgets.QKeySequenceEdit):
            sequence = editor.keySequence()
            try:
                return sequence.toString(QtGui.QKeySequence.NativeText).strip()
            except TypeError:
                return sequence.toString().strip()

        return editor.text().strip()

    def _askQuestion(self, title, question):
        result = QtWidgets.QMessageBox.question(
            self, title, question,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        return result == QtWidgets.QMessageBox.Yes

    def _execDialog(self, dialog):
        if hasattr(dialog, "exec_"):
            return dialog.exec_()
        return dialog.exec()


# Copyright (C) 2026 ImSwitch developers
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
