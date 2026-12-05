from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcontrol.view.guitools import BetterPushButton
from .basewidgets import Widget


_CANCELLED_SETUP_VALUE = object()


class SetupModesWidget(Widget):
    """Compact widget for saving and applying named setup modes."""

    _transparentToolButtonStyle = """
        QToolButton {
            border: none;
            background: transparent;
        }
        QToolButton:hover {
            background: transparent;
        }
        QToolButton:pressed {
            background: transparent;
        }
    """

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
        self.modeWarningButton.setIcon(
            self.style().standardIcon(QtWidgets.QStyle.SP_MessageBoxWarning)
        )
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
        self.infoButton.setIcon(
            self.style().standardIcon(QtWidgets.QStyle.SP_MessageBoxInformation)
        )
        self.infoButton.setAutoRaise(True)
        self.infoButton.setFixedSize(18, 18)
        self.infoButton.setToolTip("Open setup mode manager")
        self.infoButton.setStyleSheet(self._transparentToolButtonStyle)
        self.reloadButton = QtWidgets.QToolButton()
        self.reloadButton.setIcon(
            self.style().standardIcon(
                getattr(QtWidgets.QStyle, "SP_BrowserReload", QtWidgets.QStyle.SP_ArrowRight)
            )
        )
        self.reloadButton.setAutoRaise(True)
        self.reloadButton.setFixedSize(22, 22)
        self.reloadButton.setToolTip("Reload selected mode")
        self.reloadButton.setStyleSheet(self._transparentToolButtonStyle)
        self.updateButton = BetterPushButton("Update")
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
            status = statuses.get(groupId)
            if selectedName and status in ('modified', 'unverified', 'selected'):
                index = combo.findData(selectedName)
                if index >= 0:
                    suffix = {'modified': ' [modified]',
                              'unverified': ' [unverified]',
                              'selected': ' [selected]'}[status]
                    combo.setItemText(index, combo.itemText(index) + suffix)
            combo.setToolTip({
                'applied': 'Applied: controlled settings match the current state.',
                'modified': 'Modified: controlled settings differ from the saved preset.',
                'unverified': 'Unverified: some settings could not be checked reliably.',
                'selected': 'Selected: this preset has not been applied in this session.',
            }.get(status, 'Select a preset to apply its settings.'))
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
                    reloadButton = QtWidgets.QToolButton()
                    reloadButton.setIcon(
                        self.style().standardIcon(
                            getattr(
                                QtWidgets.QStyle, "SP_BrowserReload",
                                QtWidgets.QStyle.SP_ArrowRight,
                            )
                        )
                    )
                    reloadButton.setAutoRaise(True)
                    reloadButton.setFixedSize(22, 22)
                    reloadButton.setToolTip("Reload selected preset")
                    reloadButton.setStyleSheet(self._transparentToolButtonStyle)
                    updateButton = BetterPushButton("Update")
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
        self, modeDetails, groups=None, selectedName=None, activeNames=None, activeName=None, statuses=None, selectedNames=None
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
                selectedNames=selectedNames
            )
            self._setupModeManagerDialog.raise_()
            self._setupModeManagerDialog.activateWindow()
            return

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Setup Modes")
        dialog.resize(980, 620)
        dialogFont = self._applyInspectDialogFont(dialog)
        self._setupModeManagerDialog = dialog

        mainLayout = QtWidgets.QHBoxLayout(dialog)

        leftWidget = QtWidgets.QWidget()
        leftLayout = QtWidgets.QVBoxLayout(leftWidget)
        leftLayout.setContentsMargins(0, 0, 0, 0)
        groupRow = QtWidgets.QHBoxLayout()
        groupCombo = QtWidgets.QComboBox()
        addGroupButton = BetterPushButton("+ Group")
        renameGroupButton = BetterPushButton("Rename")
        controlsGroupButton = BetterPushButton("Controls…")
        controlsGroupButton.setToolTip(
            "Define the settings allowed for every preset in this group. "
            "Change group controls here; choose active preset contents with Edit preset controls…"
        )
        showGroupCheck = QtWidgets.QCheckBox("Show")
        showGroupCheck.setToolTip("Show this group in the compact Setup widget")
        groupUpButton = QtWidgets.QToolButton()
        groupUpButton.setText("↑")
        groupDownButton = QtWidgets.QToolButton()
        groupDownButton.setText("↓")
        deleteGroupButton = QtWidgets.QToolButton()
        deleteGroupButton.setText("×")
        deleteGroupButton.setToolTip("Delete selected empty group")
        groupRow.addWidget(groupCombo, 1)
        groupRow.addWidget(addGroupButton)
        groupRow.addWidget(renameGroupButton)
        groupRow.addWidget(controlsGroupButton)
        groupRow.addWidget(showGroupCheck)
        groupRow.addWidget(groupUpButton)
        groupRow.addWidget(groupDownButton)
        groupRow.addWidget(deleteGroupButton)
        leftLayout.addLayout(groupRow)

        modeList = QtWidgets.QListWidget()
        modeList.setMinimumWidth(260)
        leftLayout.addWidget(modeList, 1)
        newModeButton = BetterPushButton("+ New preset…")
        newModeButton.setToolTip(
            "Create a preset in the selected group, optionally capturing current settings"
        )
        leftLayout.addWidget(newModeButton)
        mainLayout.addWidget(leftWidget, 0)

        detailWidget = QtWidgets.QWidget()
        detailLayout = QtWidgets.QVBoxLayout(detailWidget)
        detailLayout.setContentsMargins(6, 0, 0, 0)

        headerRow = QtWidgets.QHBoxLayout()
        nameLabel = QtWidgets.QLabel()
        nameFont = QtGui.QFont(dialogFont)
        nameFont.setBold(True)
        nameLabel.setFont(nameFont)
        activeLabel = QtWidgets.QLabel("Active")
        activeFont = QtGui.QFont(dialogFont)
        activeFont.setBold(True)
        activeLabel.setFont(activeFont)
        activeLabel.setVisible(False)
        headerRow.addWidget(nameLabel)
        headerRow.addWidget(activeLabel)
        headerRow.addStretch(1)
        detailLayout.addLayout(headerRow)

        form = QtWidgets.QFormLayout()
        groupLabel = QtWidgets.QLabel()
        shortcutLabel = QtWidgets.QLabel()
        updatedLabel = QtWidgets.QLabel()
        createdLabel = QtWidgets.QLabel()
        componentsLabel = QtWidgets.QLabel()
        componentsLabel.setWordWrap(True)
        inactiveLabel = QtWidgets.QLabel()
        inactiveLabel.setWordWrap(True)
        requirementsLabel = QtWidgets.QLabel()
        requirementsLabel.setWordWrap(True)
        form.addRow("Group:", groupLabel)
        form.addRow("Shortcut:", shortcutLabel)
        form.addRow("Updated:", updatedLabel)
        form.addRow("Created:", createdLabel)
        form.addRow("Uses:", componentsLabel)
        form.addRow("Saved but inactive:", inactiveLabel)
        form.addRow("Requires:", requirementsLabel)
        detailLayout.addLayout(form)

        descriptionHeader = QtWidgets.QHBoxLayout()
        descriptionLabel = QtWidgets.QLabel("Description")
        descriptionFont = QtGui.QFont(dialogFont)
        descriptionFont.setBold(True)
        descriptionLabel.setFont(descriptionFont)
        editDescriptionButton = BetterPushButton("Edit…")
        descriptionHeader.addWidget(descriptionLabel)
        descriptionHeader.addStretch(1)
        descriptionHeader.addWidget(editDescriptionButton)
        descriptionEdit = QtWidgets.QPlainTextEdit()
        descriptionEdit.setReadOnly(True)
        descriptionEdit.setMaximumHeight(80)
        descriptionEdit.setPlaceholderText("No description")
        self._applyPlainTextEditFont(descriptionEdit, dialogFont)
        detailLayout.addLayout(descriptionHeader)
        detailLayout.addWidget(descriptionEdit)

        smartRolesLabel = QtWidgets.QLabel("Smart microscopy roles")
        smartRolesFont = QtGui.QFont(dialogFont)
        smartRolesFont.setBold(True)
        smartRolesLabel.setFont(smartRolesFont)
        smartRolesEdit = QtWidgets.QPlainTextEdit()
        smartRolesEdit.setReadOnly(True)
        smartRolesEdit.setMaximumHeight(55)
        smartRolesEdit.setPlaceholderText("Not used in any workflow")
        self._applyPlainTextEditFont(smartRolesEdit, dialogFont)
        detailLayout.addWidget(smartRolesLabel)
        detailLayout.addWidget(smartRolesEdit)

        controlsHeader = QtWidgets.QHBoxLayout()
        controlsLabel = QtWidgets.QLabel("Controlled settings")
        controlsFont = QtGui.QFont(dialogFont)
        controlsFont.setBold(True)
        controlsLabel.setFont(controlsFont)
        editValueButton = BetterPushButton("Edit value…")
        editValueButton.setEnabled(False)
        editValueButton.setToolTip(
            "Edit this saved value only. Hardware is not changed until the preset is loaded."
        )
        detailsButton = BetterPushButton("Details…")
        detailsButton.setToolTip("Show the full component-provided saved-state summary")
        controlsHeader.addWidget(controlsLabel)
        controlsHeader.addStretch(1)
        controlsHeader.addWidget(editValueButton)
        controlsHeader.addWidget(detailsButton)
        detailLayout.addLayout(controlsHeader)

        controlsTree = QtWidgets.QTreeWidget()
        controlsTree.setColumnCount(3)
        controlsTree.setHeaderLabels(["Component", "Setting", "Saved value"])
        controlsTree.setRootIsDecorated(False)
        controlsTree.setAlternatingRowColors(True)
        controlsTree.header().setStretchLastSection(True)
        controlsTree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        controlsTree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        detailLayout.addWidget(controlsTree, 1)

        # Kept off-layout so the existing summary generation remains available
        # through Details… without making raw payload text the primary UI.
        stateSummary = QtWidgets.QPlainTextEdit()
        stateSummary.setReadOnly(True)

        actionRow = QtWidgets.QHBoxLayout()
        loadButton = BetterPushButton("Load")
        updateModeButton = BetterPushButton("Update")
        componentsButton = BetterPushButton("Edit preset controls…")
        componentsButton.setToolTip(
            "Select which of the group's permitted controls this preset saves. "
            "Newly added components capture their current values; existing ones are not overwritten."
        )
        requirementsButton = BetterPushButton("Requirements…")
        modeGroupButton = BetterPushButton("Group…")
        renameButton = BetterPushButton("Rename…")
        duplicateButton = BetterPushButton("Duplicate…")
        shortcutButton = BetterPushButton("Shortcut…")
        deleteButton = BetterPushButton("Delete")
        closeButton = BetterPushButton("Close")
        for button in (
            loadButton, updateModeButton, componentsButton, requirementsButton, modeGroupButton
        ):
            actionRow.addWidget(button)
        actionRow.addStretch(1)
        detailLayout.addLayout(actionRow)
        secondaryActions = QtWidgets.QHBoxLayout()
        for button in (renameButton, duplicateButton, shortcutButton, deleteButton):
            secondaryActions.addWidget(button)
        secondaryActions.addStretch(1)
        secondaryActions.addWidget(closeButton)
        detailLayout.addLayout(secondaryActions)

        mainLayout.addWidget(detailWidget, 1)

        self._setupModeManagerWidgets = {
            "modeList": modeList,
            "newModeButton": newModeButton,
            "groupCombo": groupCombo,
            "addGroupButton": addGroupButton,
            "renameGroupButton": renameGroupButton,
            "controlsGroupButton": controlsGroupButton,
            "showGroupCheck": showGroupCheck,
            "groupUpButton": groupUpButton,
            "groupDownButton": groupDownButton,
            "deleteGroupButton": deleteGroupButton,
            "groupLabel": groupLabel,
            "nameLabel": nameLabel,
            "activeLabel": activeLabel,
            "shortcutLabel": shortcutLabel,
            "updatedLabel": updatedLabel,
            "createdLabel": createdLabel,
            "componentsLabel": componentsLabel,
            "inactiveLabel": inactiveLabel,
            "requirementsLabel": requirementsLabel,
            "controlsTree": controlsTree,
            "editValueButton": editValueButton,
            "detailsButton": detailsButton,
            "descriptionEdit": descriptionEdit,
            "editDescriptionButton": editDescriptionButton,
            "smartRolesEdit": smartRolesEdit,
            "stateSummary": stateSummary,
            "actionButtons": (
                loadButton, updateModeButton, componentsButton, requirementsButton, modeGroupButton,
                renameButton, duplicateButton,
                shortcutButton, deleteButton
            ),
        }

        modeList.currentRowChanged.connect(self._updateSetupModeManagerDetails)
        newModeButton.clicked.connect(self._newManagerPreset)
        loadButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerLoadMode)
        )
        updateModeButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerUpdateMode)
        )
        componentsButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerComponentsMode)
        )
        requirementsButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerEditRequirements)
        )
        editValueButton.clicked.connect(self._editSelectedManagerControl)
        controlsTree.itemDoubleClicked.connect(
            lambda _item, _column: self._editSelectedManagerControl()
        )
        controlsTree.currentItemChanged.connect(
            lambda _current, _previous: self._syncManagerControlEditButton()
        )
        detailsButton.clicked.connect(self._showManagerStateDetails)
        modeGroupButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerMoveModeGroup)
        )
        editDescriptionButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerEditDescription)
        )
        renameButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerRenameMode)
        )
        duplicateButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerDuplicateMode)
        )
        shortcutButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerSetShortcut)
        )
        deleteButton.clicked.connect(
            lambda: self._emitManagerAction(self.sigManagerDeleteMode)
        )
        addGroupButton.clicked.connect(self.sigManagerCreateGroup)
        renameGroupButton.clicked.connect(
            lambda: self._emitManagerGroupAction(self.sigManagerRenameGroup)
        )
        controlsGroupButton.clicked.connect(
            lambda: self._emitManagerGroupAction(self.sigManagerEditGroupControls)
        )
        groupCombo.currentIndexChanged.connect(self._syncManagerGroupControls)
        showGroupCheck.toggled.connect(self._emitManagerGroupVisibility)
        groupUpButton.clicked.connect(
            lambda: self._emitManagerGroupMove(-1)
        )
        groupDownButton.clicked.connect(
            lambda: self._emitManagerGroupMove(1)
        )
        deleteGroupButton.clicked.connect(
            lambda: self._emitManagerGroupAction(self.sigManagerDeleteGroup)
        )
        closeButton.clicked.connect(dialog.accept)

        self.updateSetupModeManager(
            modeDetails, groups=groups, selectedName=selectedName,
            activeNames=activeNames, statuses=statuses,
            selectedNames=selectedNames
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

    def updateSetupModeManager(
        self, modeDetails, groups=None, selectedName=None, activeNames=None, activeName=None, statuses=None, selectedNames=None
    ):
        if self._setupModeManagerDialog is None:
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
                prefix = ({'applied': '  ● ', 'modified': '  * ',
                           'unverified': '  ? ', 'selected': '  · '}.get(status,
                           '  ● ' if isActive else '    '))
                item = QtWidgets.QListWidgetItem(
                    prefix + (details.get("displayName") or details["name"])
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

    def _updateSetupModeManagerDetails(self, row):
        widgets = self._setupModeManagerWidgets
        modeList = widgets.get("modeList")
        item = modeList.item(row) if modeList is not None and row >= 0 else None
        details = (
            self._setupModeManagerDetails.get(item.data(QtCore.Qt.UserRole), {})
            if item is not None else {}
        )
        hasMode = bool(details)
        for button in widgets.get("actionButtons", ()):
            button.setEnabled(hasMode)
        widgets.get("editDescriptionButton").setEnabled(hasMode)

        widgets.get("nameLabel").setText(
            details.get("name", "Select a preset or create a new one")
        )
        groupId = (details.get("groupId", "general") if hasMode else
                   (item.data(QtCore.Qt.UserRole + 1) if item is not None else None))
        groupCombo = widgets.get("groupCombo")
        if groupId and groupCombo is not None:
            groupIndex = groupCombo.findData(groupId)
            if groupIndex >= 0 and groupCombo.currentIndex() != groupIndex:
                groupCombo.blockSignals(True)
                groupCombo.setCurrentIndex(groupIndex)
                groupCombo.blockSignals(False)
                self._syncManagerGroupControls()
        selectedHere = (hasMode and details.get('name') ==
                        getattr(self, '_setupModeManagerSelectedNames', {}).get(groupId))
        currentStatus = (self._setupModeManagerStatuses.get(groupId) if selectedHere
                         else 'applied' if hasMode and details.get('name') ==
                         self._setupModeManagerActiveNames.get(groupId) else None)
        activeLabel = widgets.get('activeLabel')
        activeLabel.setVisible(bool(currentStatus))
        if currentStatus:
            activeLabel.setText(currentStatus.capitalize())
            activeLabel.setToolTip({
                'applied': 'Controlled settings match the saved preset.',
                'modified': 'Some controlled settings differ from saved values.',
                'unverified': 'Some settings could not be read back reliably.',
                'selected': 'Preset selected, not applied in this session.',
            }.get(currentStatus, ''))
        widgets.get("groupLabel").setText(
            (details.get("groupLabel") or groupId) if hasMode else "—"
        )
        widgets.get("shortcutLabel").setText(details.get("shortcut") or "None")
        widgets.get("updatedLabel").setText(details.get("updatedAt") or "Unknown")
        widgets.get("createdLabel").setText(details.get("createdAt") or "Unknown")

        included = (
            details.get("includedComponentLabels")
            or details.get("includedComponents")
            or []
        )
        inactive = (
            details.get("inactiveComponentLabels")
            or details.get("inactiveComponents")
            or []
        )
        widgets.get("componentsLabel").setText(
            ", ".join(included) if included else "None"
        )
        widgets.get("inactiveLabel").setText(
            ", ".join(inactive) if inactive else "None"
        )
        widgets.get("descriptionEdit").setPlainText(details.get("description") or "")
        widgets.get("smartRolesEdit").setPlainText(
            "\n".join(details.get("smartModeRoles") or [])
        )
        requirements = details.get("requirementLabels") or []
        widgets.get("requirementsLabel").setText(
            ", ".join(requirements) if requirements else "None"
        )
        widgets.get("stateSummary").setPlainText(
            "\n".join(details.get("stateSummary") or [])
        )
        self._populateManagerControls(details.get("controls") or [])

    def _populateManagerControls(self, controls):
        tree = self._setupModeManagerWidgets.get("controlsTree")
        if tree is None:
            return
        tree.clear()
        for row in controls:
            item = QtWidgets.QTreeWidgetItem([
                row.get("componentLabel") or row.get("componentName") or "",
                row.get("itemLabel") or "",
                row.get("valueText") or "—",
            ])
            item.setData(0, QtCore.Qt.UserRole, row)
            if row.get("description"):
                item.setToolTip(1, row["description"])
            if row.get("editable"):
                item.setToolTip(2, "Double-click to edit the saved value (hardware is not changed).")
            tree.addTopLevelItem(item)
        self._syncManagerControlEditButton()

    def _selectedManagerControl(self):
        tree = self._setupModeManagerWidgets.get("controlsTree")
        if tree is None or tree.currentItem() is None:
            return None
        return tree.currentItem().data(0, QtCore.Qt.UserRole)

    def _syncManagerControlEditButton(self):
        button = self._setupModeManagerWidgets.get("editValueButton")
        if button is not None:
            row = self._selectedManagerControl() or {}
            button.setEnabled(bool(row.get("editable")))

    def _editSelectedManagerControl(self):
        row = self._selectedManagerControl() or {}
        if not row.get("editable"):
            return
        modeName = self.getSetupModeManagerSelectedName()
        if not modeName:
            return
        value = self.showSetupModeValueDialog(row)
        if value is _CANCELLED_SETUP_VALUE:
            return
        self.sigManagerEditControlValue.emit(
            modeName, row.get("componentName"), row.get("itemId"), value
        )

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
        clearShortcutButton = BetterPushButton("Clear")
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
            if options.get('kind') == 'power_bindings':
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

                    sourceRow = QtWidgets.QWidget()
                    sourceLayout = QtWidgets.QHBoxLayout(sourceRow)
                    sourceLayout.setContentsMargins(
                        18 if sectionCheck is not None else 0, 0, 0, 0
                    )
                    sourceLayout.setSpacing(5)
                    sourceLayout.addWidget(QtWidgets.QLabel(
                        'Source:' if sectionCheck is not None else 'Power source:'
                    ))
                    sourceCombo = QtWidgets.QComboBox()
                    sourceCombo.addItem('Snapshot current powers', 'snapshot')
                    sourceCombo.addItem('Follow preset', 'preset')
                    requestedKind = section.get('bindingKind', 'snapshot')
                    sourceIndex = sourceCombo.findData(requestedKind)
                    sourceCombo.setCurrentIndex(max(0, sourceIndex))
                    sourceLayout.addWidget(sourceCombo)

                    presetCombo = QtWidgets.QComboBox()
                    presetCombo.addItem('', None)
                    for name in section.get('presetNames') or []:
                        presetCombo.addItem(str(name), str(name))
                    requestedPreset = section.get('presetName')
                    if requestedPreset:
                        presetIndex = presetCombo.findData(requestedPreset)
                        if presetIndex < 0:
                            presetCombo.addItem(str(requestedPreset), str(requestedPreset))
                            presetIndex = presetCombo.count() - 1
                        presetCombo.setCurrentIndex(presetIndex)
                    sourceLayout.addWidget(presetCombo, 1)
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
                        'preset': presetCombo,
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
                        optionWidget.setEnabled(allowed and check.isChecked())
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
                metadata = controls['metadata']
                sections = []
                anyIncluded = False
                for sectionMeta in metadata.get('sections', []):
                    sectionId = sectionMeta.get('id')
                    control = controls['sections'].get(sectionId)
                    if control is None:
                        continue
                    included = (
                        control['check'] is None or control['check'].isChecked()
                    )
                    anyIncluded = anyIncluded or included
                    bindingKind = control['source'].currentData()
                    presetName = control['preset'].currentData()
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
                if validate and metadata.get('powerMode') == 'separated' and not anyIncluded:
                    QtWidgets.QMessageBox.warning(
                        dialog, 'Save setup mode',
                        f'Select Live, Scan, or both for {component}.'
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

            if options.get('kind') == 'power_bindings':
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
                    separated = powerMode == 'separated'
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

                    sourceRow = QtWidgets.QWidget()
                    sourceLayout = QtWidgets.QHBoxLayout(sourceRow)
                    sourceLayout.setContentsMargins(18 if separated else 0, 0, 0, 0)
                    sourceLayout.setSpacing(5)
                    sourceLayout.addWidget(QtWidgets.QLabel(
                        'Source:' if separated else 'Power source:'
                    ))
                    sourceCombo = QtWidgets.QComboBox()
                    sourceCombo.addItem('Snapshot current powers', 'snapshot')
                    sourceCombo.addItem('Follow preset', 'preset')
                    requestedKind = section.get('bindingKind', 'snapshot')
                    sourceIndex = sourceCombo.findData(requestedKind)
                    sourceCombo.setCurrentIndex(max(0, sourceIndex))
                    sourceLayout.addWidget(sourceCombo)

                    presetCombo = QtWidgets.QComboBox()
                    presetCombo.addItem('', None)
                    for name in section.get('presetNames') or []:
                        presetCombo.addItem(str(name), str(name))
                    requestedPreset = section.get('presetName')
                    if requestedPreset:
                        presetIndex = presetCombo.findData(requestedPreset)
                        if presetIndex < 0:
                            presetCombo.addItem(str(requestedPreset), str(requestedPreset))
                            presetIndex = presetCombo.count() - 1
                        presetCombo.setCurrentIndex(presetIndex)
                    sourceLayout.addWidget(presetCombo, 1)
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
            for componentName, controls in captureControls.items():
                if componentName not in selectedComponents:
                    continue
                metadata = controls['metadata']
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
                    bindingKind = control['source'].currentData()
                    presetName = control['preset'].currentData()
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

                if metadata.get('powerMode') == 'separated':
                    if validate and controls['sections'] and not selectedSectionIds:
                        QtWidgets.QMessageBox.warning(
                            dialog, "Update setup mode",
                            f'Select Live, Scan, or both for {componentName}, '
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
        clearButton = BetterPushButton("Clear")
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

        suppressedCount = len(settings.get("suppressedWarnings", []) or [])
        clearSuppressedCheck = QtWidgets.QCheckBox(
            f"Show hidden warnings again ({suppressedCount} hidden)"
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
