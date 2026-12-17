from typing import Callable, Dict, List, Optional, Union
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.controller.ShortcutManager import ShortcutManager


FILTER_MODES = ('All', 'Changed', 'Conflicts', 'Unbound')

# actionId prefix -> group title; unknown prefixes are capitalised.
GROUP_TITLES = {
    'app': 'Application',
    'file': 'File',
    'image': 'Image',
    'mode': 'Setup modes',
    'panel': 'Panels',
    'roi': 'ROI',
    'view': 'View',
    'positioner': 'Positioners',
    'recording': 'Recording',
    'settings': 'Settings',
    'widget': 'Widgets',
    'zarr': 'Zarr',
    'tiles': 'Tiles',
    'timelapse': 'Time-lapse',
}


class ShortcutEditorDialog(QtWidgets.QDialog):
    """Dialog for viewing and editing keyboard shortcut bindings.

    Module-agnostic: where the overrides are persisted is up to the caller via
    ``persistCallback(shortcutsMap)`` — imcontrol saves into the setup JSON,
    ImProcess into its own shortcuts file. Without a callback, OK applies the
    changes live for this session only.
    """

    def __init__(
        self,
        parent,
        shortcutManager: ShortcutManager,
        persistCallback: Optional[Callable[[Dict], None]] = None,
        viewerActionRegistry=None,
        viewerConfigPath: Optional[str] = None,
    ):
        """``viewerActionRegistry`` (a ``ViewerActionRegistry``) adds a second
        tab to customize the viewers' right-click menu; ``viewerConfigPath``
        overrides where that configuration is saved (default: the user's
        ``viewer_actions.json``)."""
        super().__init__(parent)
        self._registry = viewerActionRegistry
        if self._registry is not None:
            self._registry.refresh()  # user action files added since the last menu
        self._viewerConfigPath = viewerConfigPath
        self._manager = shortcutManager
        self._persistCallback = persistCallback
        self._pendingChanges = {}  # actionId -> keySequence | None
        self._originalBindings = {}  # actionId -> keySequence | None (for Cancel)
        self._conflictIds = set()  # actionIds currently in conflict
        self._items = {}  # actionId -> QTreeWidgetItem
        self._editors = {}  # actionId -> key editor widget
        self._groupItems = {}  # group title -> QTreeWidgetItem

        self.setWindowTitle('Configure Keyboard Shortcuts')
        self.setModal(True)
        self.resize(900, 600)

        outerLayout = QtWidgets.QVBoxLayout()
        self.setLayout(outerLayout)
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        if self._registry is not None:
            self.setWindowTitle('Shortcuts and right-click actions')
            self._tabs = QtWidgets.QTabWidget()
            self._tabs.addTab(page, 'Keyboard shortcuts')
            outerLayout.addWidget(self._tabs)
        else:
            self._tabs = None
            outerLayout.addWidget(page)

        instructions = QtWidgets.QLabel(
            'Edit keyboard shortcuts below. Changes are applied live but only '
            'persisted when you click OK. Mode shortcuts (mode.*) are managed in '
            'the Setup Modes widget and shown here as read-only.'
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)

        # Search and filter
        filterLayout = QtWidgets.QHBoxLayout()
        self._searchBox = QtWidgets.QLineEdit()
        self._searchBox.setPlaceholderText('Search by name, action ID or key')
        self._searchBox.setClearButtonEnabled(True)
        self._searchBox.textChanged.connect(self._applyFilter)
        filterLayout.addWidget(self._searchBox, stretch=1)
        self._filterCombo = QtWidgets.QComboBox()
        self._filterCombo.addItems(FILTER_MODES)
        self._filterCombo.currentIndexChanged.connect(self._applyFilter)
        filterLayout.addWidget(self._filterCombo)
        layout.addLayout(filterLayout)

        # Grouped tree
        self._tree = QtWidgets.QTreeWidget()
        self._tree.setColumnCount(4)
        self._tree.setHeaderLabels(['Action', 'Key', 'Default', 'Status'])
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(False)
        self._tree.setAlternatingRowColors(False)
        self._tree.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self._tree.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        layout.addWidget(self._tree)

        # Conflict warning label (colour set from the palette in _updateConflicts)
        self._conflictLabel = QtWidgets.QLabel()
        self._conflictLabel.setWordWrap(True)
        self._conflictLabel.setVisible(False)
        layout.addWidget(self._conflictLabel)

        # Buttons
        buttonLayout = QtWidgets.QHBoxLayout()

        self._applyButton = QtWidgets.QPushButton('Apply', icon=instrumentIcon('apply'))
        self._applyButton.setToolTip('Apply changes immediately (live rebind)')
        self._applyButton.clicked.connect(self._onApply)
        buttonLayout.addWidget(self._applyButton)

        buttonLayout.addStretch()

        self._okButton = QtWidgets.QPushButton('OK', icon=instrumentIcon('apply'))
        self._okButton.setToolTip('Apply and persist changes to setup config, then close')
        self._okButton.clicked.connect(self._onOk)
        buttonLayout.addWidget(self._okButton)

        self._cancelButton = QtWidgets.QPushButton('Cancel', icon=instrumentIcon('cancel'))
        self._cancelButton.setToolTip('Discard changes and restore previous bindings')
        self._cancelButton.clicked.connect(self._onCancel)
        buttonLayout.addWidget(self._cancelButton)

        outerLayout.addLayout(buttonLayout)

        if self._registry is not None:
            self._buildActionsTab()
        self._populateTable()

    # -- tree construction ------------------------------------------------
    @staticmethod
    def groupTitle(actionId: str) -> str:
        """Human-readable group title from the actionId prefix."""
        if '.' not in actionId:
            return 'Other'
        prefix = actionId.split('.')[0]
        return GROUP_TITLES.get(prefix, prefix.capitalize())

    def _populateTable(self):
        """(Re)build the grouped tree from the manager's actions."""
        allActions = self._manager.getAllActions()
        effectiveBindings = self._manager.getEffectiveBindings()
        self._originalBindings = effectiveBindings.copy()

        collapsed = {t for t, g in self._groupItems.items() if not g.isExpanded()}
        self._tree.clear()
        self._items.clear()
        self._editors.clear()
        self._groupItems.clear()

        groups = {}
        for actionId in allActions:
            groups.setdefault(self.groupTitle(actionId), []).append(actionId)

        boldFont = self._tree.font()
        boldFont.setBold(True)
        for title in sorted(groups):
            groupItem = QtWidgets.QTreeWidgetItem(self._tree, [title])
            groupItem.setFont(0, boldFont)
            groupItem.setFlags(QtCore.Qt.ItemIsEnabled)
            self._groupItems[title] = groupItem
            for actionId in sorted(groups[title]):
                action = allActions[actionId]
                item = QtWidgets.QTreeWidgetItem(groupItem)
                item.setText(0, action.displayName or actionId)
                item.setToolTip(0, actionId)
                item.setData(0, QtCore.Qt.UserRole, actionId)
                item.setText(2, self._formatKeySequence(action.defaultKeySequence))
                self._items[actionId] = item
                currentKey = self._formatKeySequence(effectiveBindings.get(actionId))
                self._tree.setItemWidget(
                    item, 1, self._createEditControls(actionId, currentKey, action))
                item.setText(3, self._computeStatus(
                    actionId, action.defaultKeySequence, effectiveBindings))
            groupItem.setExpanded(title not in collapsed)

        self._updateConflicts()
        self._applyFilter()

    def _createEditControls(self, actionId: str, currentKey: str, action) -> QtWidgets.QWidget:
        """Create edit controls for a row."""
        container = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout()
        layout.setContentsMargins(2, 2, 2, 2)
        container.setLayout(layout)

        # Mode shortcuts are read-only
        isMode = actionId.startswith('mode.')

        if hasattr(QtWidgets, 'QKeySequenceEdit'):
            editor = QtWidgets.QKeySequenceEdit()
            if currentKey and currentKey != '(none)':
                editor.setKeySequence(QtGui.QKeySequence(currentKey))
            editor.setEnabled(not isMode)
            editor.keySequenceChanged.connect(
                lambda seq, aid=actionId: self._onKeySequenceChanged(aid, seq)
            )
        else:
            editor = QtWidgets.QLineEdit(currentKey if currentKey != '(none)' else '')
            editor.setPlaceholderText('Ctrl+X')
            editor.setEnabled(not isMode)
            editor.textChanged.connect(
                lambda text, aid=actionId: self._onKeySequenceChangedText(aid, text)
            )
        self._editors[actionId] = editor
        layout.addWidget(editor, stretch=1)

        resetBtn = QtWidgets.QPushButton('Reset', icon=instrumentIcon('reset'))
        resetBtn.setToolTip('Reset to code default')
        resetBtn.setEnabled(not isMode)
        resetBtn.clicked.connect(lambda checked, aid=actionId: self._onReset(aid))
        layout.addWidget(resetBtn)

        disableBtn = QtWidgets.QPushButton('Disable', icon=instrumentIcon('cancel'))
        disableBtn.setToolTip('Disable this shortcut')
        disableBtn.setEnabled(not isMode)
        disableBtn.clicked.connect(lambda checked, aid=actionId: self._onDisable(aid))
        layout.addWidget(disableBtn)

        if isMode:
            modeNote = QtWidgets.QLabel('(Setup Modes)')
            # Dimmed text from the palette rather than a fixed colour.
            font = modeNote.font()
            font.setPointSizeF(max(font.pointSizeF() - 1, 6))
            modeNote.setFont(font)
            palette = modeNote.palette()
            palette.setColor(QtGui.QPalette.WindowText,
                             palette.color(QtGui.QPalette.Disabled, QtGui.QPalette.WindowText))
            modeNote.setPalette(palette)
            layout.addWidget(modeNote)

        return container

    # -- right-click actions tab ------------------------------------------
    def _buildActionsTab(self):
        from imswitch.imcommon.model.viewer_actions import GESTURES, ViewerActionConfig

        config = self._registry.config()
        self._viewerConfig = ViewerActionConfig(
            hidden=list(config.hidden), order=list(config.order), direct=dict(config.direct))
        self._orderTouched = False
        self._actionItems = {}  # actionId -> QTreeWidgetItem
        self._actionGroups = {}  # group -> QTreeWidgetItem
        self._directCombos = {}  # gesture -> QComboBox

        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        note = QtWidgets.QLabel(
            'Actions offered in the menu that opens when you right-click an image. '
            'Untick to hide one, move to change the order within its group. '
            'Changes are saved with OK.')
        note.setWordWrap(True)
        layout.addWidget(note)

        body = QtWidgets.QHBoxLayout()
        self._actionTree = QtWidgets.QTreeWidget()
        self._actionTree.setColumnCount(2)
        self._actionTree.setHeaderLabels(['Show in menu', 'Gestures'])
        self._actionTree.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self._actionTree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self._actionTree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        body.addWidget(self._actionTree, stretch=1)
        buttons = QtWidgets.QVBoxLayout()
        self._upButton = QtWidgets.QPushButton('Up')
        self._upButton.clicked.connect(lambda: self._moveAction(-1))
        self._downButton = QtWidgets.QPushButton('Down')
        self._downButton.clicked.connect(lambda: self._moveAction(1))
        buttons.addWidget(self._upButton)
        buttons.addWidget(self._downButton)
        buttons.addStretch()
        body.addLayout(buttons)
        layout.addLayout(body)

        labels = {'point': 'Right-click', 'rect': 'Right-drag', 'line': 'Shift + right-drag'}
        actions = self._registry.allActions()
        form = QtWidgets.QFormLayout()
        for gesture in GESTURES:
            combo = QtWidgets.QComboBox()
            combo.addItem('Menu', None)
            for action in actions:
                if gesture in action.gestures:
                    combo.addItem(action.label, action.actionId)
            wanted = self._viewerConfig.direct.get(gesture)
            if wanted:
                index = combo.findData(wanted)
                if index < 0:  # not registered now: keep it rather than drop it silently
                    combo.addItem(f'{wanted} (unavailable)', wanted)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
            combo.setToolTip('Run this action at once instead of showing the menu')
            self._directCombos[gesture] = combo
            form.addRow(f'{labels[gesture]} runs:', combo)
        layout.addLayout(form)

        # Group order as registered; inside a group, the user's order first.
        order = self._viewerConfig.order
        hidden = set(self._viewerConfig.hidden)
        position = {a.actionId: i for i, a in enumerate(actions)}
        inGroup = {}
        for action in actions:
            inGroup.setdefault(action.group or 'Other', []).append(action)
        for group, members in inGroup.items():
            members.sort(key=lambda a: (order.index(a.actionId) if a.actionId in order
                                        else len(order), position[a.actionId]))
            groupItem = QtWidgets.QTreeWidgetItem(self._actionTree, [group])
            groupItem.setFlags(QtCore.Qt.ItemIsEnabled)
            font = groupItem.font(0)
            font.setBold(True)
            groupItem.setFont(0, font)
            self._actionGroups[group] = groupItem
            for action in members:
                item = QtWidgets.QTreeWidgetItem(groupItem, [action.label, ', '.join(action.gestures)])
                item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
                              | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(0, QtCore.Qt.Unchecked if action.actionId in hidden
                                   else QtCore.Qt.Checked)
                item.setData(0, QtCore.Qt.UserRole, action.actionId)
                item.setToolTip(0, action.tooltip or action.actionId)
                self._actionItems[action.actionId] = item
            groupItem.setExpanded(True)
        self._tabs.addTab(page, 'Right-click actions')

    def _moveAction(self, delta: int):
        item = self._actionTree.currentItem()
        parent = item.parent() if item is not None else None
        if parent is None:
            return
        index = parent.indexOfChild(item)
        target = index + delta
        if not 0 <= target < parent.childCount():
            return
        parent.takeChild(index)
        parent.insertChild(target, item)
        self._actionTree.setCurrentItem(item)
        self._orderTouched = True

    def _collectViewerConfig(self):
        """The edited right-click configuration."""
        from imswitch.imcommon.model.viewer_actions import GESTURES, ViewerActionConfig

        known = set(self._actionItems)
        sequence = []
        for i in range(self._actionTree.topLevelItemCount()):
            group = self._actionTree.topLevelItem(i)
            sequence += [group.child(j).data(0, QtCore.Qt.UserRole)
                         for j in range(group.childCount())]
        # Entries for actions that are not registered right now are kept.
        hidden = [a for a in self._viewerConfig.hidden if a not in known]
        hidden += [a for a in sequence
                   if self._actionItems[a].checkState(0) != QtCore.Qt.Checked]
        if self._orderTouched:
            order = sequence + [a for a in self._viewerConfig.order if a not in known]
        else:
            order = list(self._viewerConfig.order)
        direct = {}
        for gesture in GESTURES:
            actionId = self._directCombos[gesture].currentData()
            if actionId:
                direct[gesture] = actionId
        return ViewerActionConfig(hidden=hidden, order=order, direct=direct)

    def _saveViewerConfig(self):
        if self._registry is not None:
            self._collectViewerConfig().save(self._viewerConfigPath)

    # -- filtering --------------------------------------------------------
    def _effectiveKey(self, actionId: str):
        """Binding of an action including pending (unapplied) changes."""
        if actionId in self._pendingChanges:
            change = self._pendingChanges[actionId]
            if change == '__RESET__':
                action = self._manager.getActionMetadata(actionId)
                return action.defaultKeySequence if action else None
            return change
        return self._originalBindings.get(actionId)

    def _isChanged(self, actionId: str) -> bool:
        if actionId in self._pendingChanges:
            return True
        action = self._manager.getActionMetadata(actionId)
        if action is None:
            return False
        return self._computeStatus(
            actionId, action.defaultKeySequence, self._originalBindings
        ) in ('Overridden', 'Custom', 'Disabled')

    def _rowMatches(self, actionId: str, text: str, mode: str) -> bool:
        item = self._items[actionId]
        if text:
            haystack = ' '.join([
                item.text(0), actionId,
                self._formatKeySequence(self._effectiveKey(actionId)),
            ]).lower()
            if text not in haystack:
                return False
        if mode == 'Changed':
            return self._isChanged(actionId)
        if mode == 'Conflicts':
            return actionId in self._conflictIds
        if mode == 'Unbound':
            return self._effectiveKey(actionId) in (None, '', [])
        return True

    def _applyFilter(self, *_):
        """Show only rows matching the search text and the filter mode."""
        text = self._searchBox.text().strip().lower()
        mode = self._filterCombo.currentText()
        for title, groupItem in self._groupItems.items():
            visible = 0
            for i in range(groupItem.childCount()):
                child = groupItem.child(i)
                actionId = child.data(0, QtCore.Qt.UserRole)
                show = self._rowMatches(actionId, text, mode)
                child.setHidden(not show)
                visible += show
            groupItem.setHidden(visible == 0)
            if text and visible:
                groupItem.setExpanded(True)

    def visibleActionIds(self) -> List[str]:
        """Action ids currently shown (not filtered out)."""
        return [a for a, item in self._items.items()
                if not item.isHidden() and not item.parent().isHidden()]

    def _formatKeySequence(self, keySeq: Union[str, List[str], None]) -> str:
        """Format key sequence(s) for display."""
        if keySeq is None:
            return '(none)'
        elif isinstance(keySeq, list):
            return ', '.join(keySeq) if keySeq else '(none)'
        else:
            return keySeq
    
    def _computeStatus(self, actionId: str, defaultKey, effectiveBindings: Dict) -> str:
        """Compute status string for an action."""
        effective = effectiveBindings.get(actionId)
        
        if effective is None:
            if defaultKey is None:
                return 'Unbound (default)'
            else:
                return 'Disabled'
        elif defaultKey is None:
            return 'Custom'
        elif self._normalizeForComparison(effective) == self._normalizeForComparison(defaultKey):
            return 'Default'
        else:
            return 'Overridden'
    
    def _normalizeForComparison(self, keySeq) -> str:
        """Normalize key sequence for comparison."""
        if keySeq is None:
            return ''
        elif isinstance(keySeq, list):
            return ','.join(sorted(keySeq))
        else:
            return keySeq
    
    def _onKeySequenceChanged(self, actionId: str, sequence: QtGui.QKeySequence):
        """Handle key sequence change from QKeySequenceEdit."""
        seqStr = sequence.toString().strip()
        if not seqStr:
            seqStr = None
        self._pendingChanges[actionId] = seqStr
        self._updateConflicts()
        self._updateRowDisplay(actionId)
    
    def _onKeySequenceChangedText(self, actionId: str, text: str):
        """Handle key sequence change from QLineEdit."""
        text = text.strip()
        if not text:
            text = None
        self._pendingChanges[actionId] = text
        self._updateConflicts()
        self._updateRowDisplay(actionId)
    
    def _onReset(self, actionId: str):
        """Reset action to code default."""
        self._pendingChanges[actionId] = '__RESET__'
        self._updateConflicts()
        self._updateRowDisplay(actionId)
    
    def _onDisable(self, actionId: str):
        """Disable action."""
        self._pendingChanges[actionId] = None
        self._updateConflicts()
        self._updateRowDisplay(actionId)
    
    def _updateRowDisplay(self, actionId: str):
        """Update the display of a specific row after changes."""
        item = self._items.get(actionId)
        action = self._manager.getAllActions().get(actionId)
        if item is not None and action is not None:
            effectiveBindings = self._manager.getEffectiveBindings()
            if actionId in self._pendingChanges:
                change = self._pendingChanges[actionId]
                if change == '__RESET__':
                    status = 'Default (pending)'
                elif change is None:
                    status = 'Disabled (pending)'
                else:
                    status = 'Modified (pending)'
            else:
                status = self._computeStatus(
                    actionId, action.defaultKeySequence, effectiveBindings)
            item.setText(3, status)
            self._syncEditor(actionId)
        self._applyFilter()

    def _syncEditor(self, actionId: str):
        """Make the editor widget show the pending key (e.g. after Reset)."""
        editor = self._editors.get(actionId)
        if editor is None:
            return
        key = self._effectiveKey(actionId)
        text = key if isinstance(key, str) else (', '.join(key) if key else '')
        editor.blockSignals(True)
        try:
            if hasattr(editor, 'setKeySequence'):
                editor.setKeySequence(QtGui.QKeySequence(text))
            else:
                editor.setText(text)
        finally:
            editor.blockSignals(False)

    def _effectiveBase(self) -> QtGui.QColor:
        """Background colour the tree really renders with.

        The app themes are style sheets, which do not change the QPalette, so
        the palette alone can be wrong; sample the rendered viewport and fall
        back to the palette.
        """
        try:
            viewport = self._tree.viewport()
            if viewport.width() > 4 and viewport.height() > 4:
                image = viewport.grab(QtCore.QRect(1, viewport.height() - 3, 2, 2)).toImage()
                if not image.isNull() and image.width() > 0 and image.height() > 0:
                    color = image.pixelColor(0, 0)
                    if color.isValid() and color.alpha() > 0:
                        return color
        except Exception:
            pass
        return self._tree.palette().color(QtGui.QPalette.Base)

    def _conflictColors(self):
        """(background, foreground) for conflict rows: the theme background
        blended with red, and a text colour that contrasts with the result."""
        base = self._effectiveBase()
        red = QtGui.QColor(220, 60, 60)
        k = 0.35
        bg = QtGui.QColor(
            int(base.red() * (1 - k) + red.red() * k),
            int(base.green() * (1 - k) + red.green() * k),
            int(base.blue() * (1 - k) + red.blue() * k),
        )
        fg = QtGui.QColor(255, 255, 255) if bg.lightness() < 140 else QtGui.QColor(20, 20, 20)
        return bg, fg

    def _warningColor(self) -> QtGui.QColor:
        """Red readable on the current background (lighter on dark themes)."""
        base = self._effectiveBase()
        return QtGui.QColor(255, 120, 120) if base.lightness() < 128 else QtGui.QColor(180, 0, 0)

    def _updateConflicts(self):
        """Update conflict display based on pending changes."""
        proposedBindings = self._originalBindings.copy()

        for actionId, change in self._pendingChanges.items():
            if change == '__RESET__':
                action = self._manager.getActionMetadata(actionId)
                if action:
                    proposedBindings[actionId] = action.defaultKeySequence
                else:
                    proposedBindings.pop(actionId, None)
            elif change is None:
                proposedBindings.pop(actionId, None)
            else:
                proposedBindings[actionId] = change

        conflicts = self._manager.getConflicts(proposedBindings)
        self._conflictIds = set(conflicts)

        if conflicts:
            conflictMsgs = []
            seen = set()
            for actionId, conflictingIds in conflicts.items():
                key = tuple(sorted([actionId] + conflictingIds))
                if key not in seen:
                    seen.add(key)
                    allIds = ', '.join([actionId] + conflictingIds)
                    keySeq = proposedBindings.get(actionId)
                    conflictMsgs.append(f'"{self._formatKeySequence(keySeq)}": {allIds}')

            self._conflictLabel.setText(
                'WARNING: Conflicts detected:\n' + '\n'.join(conflictMsgs)
            )
            palette = self._conflictLabel.palette()
            palette.setColor(QtGui.QPalette.WindowText, self._warningColor())
            self._conflictLabel.setPalette(palette)
            font = self._conflictLabel.font()
            font.setBold(True)
            self._conflictLabel.setFont(font)
            self._conflictLabel.setVisible(True)
        else:
            self._conflictLabel.setVisible(False)

        bg, fg = self._conflictColors()
        for actionId, item in self._items.items():
            for col in range(self._tree.columnCount()):
                if actionId in self._conflictIds:
                    item.setBackground(col, QtGui.QBrush(bg))
                    item.setForeground(col, QtGui.QBrush(fg))
                else:
                    # Never an explicit colour: the theme decides.
                    item.setData(col, QtCore.Qt.BackgroundRole, None)
                    item.setData(col, QtCore.Qt.ForegroundRole, None)
        self._applyFilter()

    def _onApply(self):
        """Apply pending changes live via manager.rebind/reset."""
        for actionId, change in self._pendingChanges.items():
            if change == '__RESET__':
                self._manager.reset(actionId)
            else:
                self._manager.rebind(actionId, change)
        
        # Rebuild shortcuts
        self._manager.computeEffectiveBindings()
        self._manager.build(self.parent().shortcutsMenu, self.parent())
        
        # Update original bindings and clear pending
        self._originalBindings = self._manager.getEffectiveBindings()
        self._pendingChanges.clear()
        
        # Refresh display
        self._populateTable()
    
    def _onOk(self):
        """Apply changes and persist them via the module's callback."""
        # Apply live first
        self._onApply()

        # Build shortcuts map and hand it to the module-specific persistence.
        if self._persistCallback is not None:
            self._persistCallback(self._buildShortcutsMap())

        self._saveViewerConfig()
        self.accept()
    
    def _onCancel(self):
        """Cancel changes and restore original bindings."""
        # Restore original bindings
        for actionId, keySeq in self._originalBindings.items():
            self._manager.rebind(actionId, keySeq)
        
        # Reset actions that were unbound originally
        effectiveBindings = self._manager.getEffectiveBindings()
        for actionId in effectiveBindings:
            if actionId not in self._originalBindings:
                self._manager.reset(actionId)
        
        # Rebuild
        self._manager.computeEffectiveBindings()
        self._manager.build(self.parent().shortcutsMenu, self.parent())
        
        self.reject()
    
    def _buildShortcutsMap(self) -> Dict[str, Union[str, List[str], None]]:
        """Build shortcuts map for setup config persistence.
        
        Only includes explicit overrides (different from code default) and disabled actions.
        Mode shortcuts are NOT included (they live in per-mode JSON).
        Reset actions are removed from the map.
        """
        shortcutsMap = {}
        allActions = self._manager.getAllActions()
        effectiveBindings = self._manager.getEffectiveBindings()
        
        for actionId, action in allActions.items():
            # Skip mode shortcuts
            if actionId.startswith('mode.'):
                continue
            
            effective = effectiveBindings.get(actionId)
            default = action.defaultKeySequence
            
            # If disabled (None) and had a default, persist as null
            if effective is None and default is not None:
                shortcutsMap[actionId] = None
            # If different from default, persist
            elif effective is not None and self._normalizeForComparison(effective) != self._normalizeForComparison(default):
                shortcutsMap[actionId] = effective
            # Otherwise, not in map (uses code default)
        
        return shortcutsMap


# Copyright (C) 2020-2021 ImSwitch developers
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
