import html

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.guitools.CodeEditor import fixedFont

from .guitools import BetterPushButton

#: Item data roles of the trees.
KEY_ROLE = QtCore.Qt.UserRole
SEARCH_ROLE = QtCore.Qt.UserRole + 1

#: Lines of the call snippet box.
SNIPPET_LINES = 3
#: Example scripts named under a function before "and N more".
MAX_EXAMPLES_SHOWN = 6
#: Starting sizes of the tree and the details below it.
SPLITTER_SIZES = (240, 360)


class ApiBrowserView(QtWidgets.QWidget):
    """ Lists what a script can call -- the ``api`` functions by module and
    group, and the script helpers -- with a search box. A selected entry
    shows its signature, its docstring, the example scripts that use it and
    a call to paste; parameters the setup can fill in (detector, laser,
    positioner names) get a drop-down. """

    sigEntrySelected = QtCore.Signal(str)        # (key)
    sigValuesChanged = QtCore.Signal(str, dict)  # (key, {parameter: source})
    sigInsertClicked = QtCore.Signal(str)        # (code)
    sigExampleClicked = QtCore.Signal(str)       # (path relative to the scripts folder)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._key = None
        self._examples = []
        self._choiceBoxes = {}

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.searchEdit = QtWidgets.QLineEdit()
        self.searchEdit.setPlaceholderText('Search names and descriptions')
        self.searchEdit.setClearButtonEnabled(True)
        self.searchEdit.setToolTip('Shows the functions whose name or description '
                                   'contains every word typed here.')
        self.searchEdit.textChanged.connect(self._filter)
        layout.addWidget(self.searchEdit)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)

        self.tabs = QtWidgets.QTabWidget()
        self.apiTree = self._makeTree()
        self.helpersTree = self._makeTree()
        self.tabs.addTab(self.apiTree, 'API')
        self.tabs.setTabToolTip(0, 'The functions of api.imcontrol and the other '
                                   'modules, as this setup offers them.')
        self.tabs.addTab(self.helpersTree, 'Script helpers')
        self.tabs.setTabToolTip(1, 'Functions and objects every script has without '
                                   'importing them.')
        splitter.addWidget(self.tabs)

        details = QtWidgets.QWidget()
        detailsLayout = QtWidgets.QVBoxLayout(details)
        detailsLayout.setContentsMargins(0, 0, 0, 0)

        self.docBrowser = QtWidgets.QTextBrowser()
        self.docBrowser.setOpenLinks(False)
        self.docBrowser.anchorClicked.connect(self._onLinkClicked)
        detailsLayout.addWidget(self.docBrowser, 1)

        self.choicesForm = QtWidgets.QFormLayout()
        self.choicesForm.setContentsMargins(0, 0, 0, 0)
        detailsLayout.addLayout(self.choicesForm)

        self.snippetEdit = QtWidgets.QPlainTextEdit()
        self.snippetEdit.setToolTip('The call to paste. Edit it here or after inserting.')
        self.snippetEdit.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth)
        font = fixedFont()
        self.snippetEdit.setFont(font)
        lineHeight = QtGui.QFontMetrics(font).lineSpacing()
        frame = 2 * self.snippetEdit.frameWidth() + 2 * self.snippetEdit.document().documentMargin()
        self.snippetEdit.setFixedHeight(int(SNIPPET_LINES * lineHeight + frame))
        detailsLayout.addWidget(self.snippetEdit)

        buttons = QtWidgets.QHBoxLayout()
        self.insertButton = BetterPushButton('Insert at cursor')
        self.insertButton.setToolTip('Puts the call into the open script at the cursor, '
                                     'at the indentation of its line (or double-click '
                                     'the function).')
        self.insertButton.clicked.connect(self._emitInsert)
        self.copyButton = BetterPushButton('Copy')
        self.copyButton.setToolTip('Copies the call to the clipboard.')
        self.copyButton.clicked.connect(self.copySnippet)
        buttons.addWidget(self.insertButton)
        buttons.addWidget(self.copyButton)
        detailsLayout.addLayout(buttons)
        splitter.addWidget(details)
        splitter.setSizes(list(SPLITTER_SIZES))

        self.showEntry(None)

    def _makeTree(self):
        tree = QtWidgets.QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setUniformRowHeights(True)
        tree.currentItemChanged.connect(self._onCurrentItemChanged)
        tree.itemDoubleClicked.connect(self._onItemDoubleClicked)
        return tree

    # Filling

    def setEntries(self, section, rows):
        """ Fills the tab of ``section`` ('api' or 'helpers'). ``rows`` are
        (folder path, name, key, tooltip, search text), in display order. """
        tree = self.apiTree if section == 'api' else self.helpersTree
        tree.clear()
        folders = {}
        for path, name, key, tooltip, searchText in rows:
            parent = tree.invisibleRootItem()
            for depth in range(len(path)):
                folderKey = tuple(path[:depth + 1])
                if folderKey not in folders:
                    folder = QtWidgets.QTreeWidgetItem([path[depth]])
                    boldFont = folder.font(0)
                    boldFont.setBold(depth == 0)
                    folder.setFont(0, boldFont)
                    folder.setFlags(QtCore.Qt.ItemIsEnabled)
                    parent.addChild(folder)
                    folders[folderKey] = folder
                parent = folders[folderKey]
            item = QtWidgets.QTreeWidgetItem([name])
            item.setData(0, KEY_ROLE, key)
            item.setData(0, SEARCH_ROLE, searchText.lower())
            item.setToolTip(0, tooltip)
            parent.addChild(item)
        for folderKey, folder in folders.items():
            folder.setExpanded(len(folderKey) == 1)
        self._filter(self.searchEdit.text())

    def _filter(self, query):
        words = query.lower().split()
        for tree in (self.apiTree, self.helpersTree):
            root = tree.invisibleRootItem()
            for index in range(root.childCount()):
                self._filterItem(root.child(index), words)

    def _filterItem(self, item, words):
        """ Hides the leaves that do not match, and folders left empty.
        Returns whether ``item`` stays visible. """
        if item.childCount() == 0:
            text = item.data(0, SEARCH_ROLE) or ''
            visible = all(word in text for word in words)
        else:
            visible = False
            for index in range(item.childCount()):
                visible = self._filterItem(item.child(index), words) or visible
            if words and visible:
                item.setExpanded(True)
        item.setHidden(not visible)
        return visible

    def visibleKeys(self, section='api'):
        """ The keys of the entries the search leaves visible. """
        tree = self.apiTree if section == 'api' else self.helpersTree
        keys = []
        iterator = QtWidgets.QTreeWidgetItemIterator(tree)
        while iterator.value():
            item = iterator.value()
            key = item.data(0, KEY_ROLE)
            if key and not item.isHidden() and not (item.parent() and item.parent().isHidden()):
                keys.append(key)
            iterator += 1
        return keys

    def selectKey(self, key):
        """ Selects the entry ``key`` in whichever tab has it. """
        for index, tree in enumerate((self.apiTree, self.helpersTree)):
            iterator = QtWidgets.QTreeWidgetItemIterator(tree)
            while iterator.value():
                if iterator.value().data(0, KEY_ROLE) == key:
                    self.tabs.setCurrentIndex(index)
                    tree.setCurrentItem(iterator.value())
                    return True
                iterator += 1
        return False

    # Selection

    def _onCurrentItemChanged(self, current, _previous):
        key = current.data(0, KEY_ROLE) if current is not None else None
        if key:
            self.sigEntrySelected.emit(key)

    def _onItemDoubleClicked(self, item, _column):
        if item.data(0, KEY_ROLE):
            self._emitInsert()

    def showEntry(self, key, signature='', doc='', examples=(), choices=None, snippet=''):
        """ Shows an entry: ``examples`` are paths relative to the scripts
        folder, ``choices`` {parameter: [values as Python source]}. """
        self._key = key
        self._examples = list(examples)
        enabled = key is not None
        self.insertButton.setEnabled(enabled)
        self.copyButton.setEnabled(enabled)
        if not enabled:
            self.docBrowser.setHtml(
                '<p>Select a function to see what it does and how to call it. '
                'Double-click it to insert the call into the script.</p>')
            self._setChoices({})
            self.snippetEdit.setPlainText('')
            return

        parts = [f'<p><code><b>{html.escape(signature)}</b></code></p>']
        if doc:
            parts.append(f'<pre style="white-space: pre-wrap">{html.escape(doc)}</pre>')
        else:
            parts.append('<p><i>No description.</i></p>')
        if self._examples:
            links = [f'<a href="example:{i}">{html.escape(path)}</a>'
                     for i, path in enumerate(self._examples[:MAX_EXAMPLES_SHOWN])]
            more = len(self._examples) - MAX_EXAMPLES_SHOWN
            if more > 0:
                links.append(f'and {more} more')
            parts.append('<p>Used in: ' + ', '.join(links) + '</p>')
        self.docBrowser.setHtml(''.join(parts))
        self._setChoices(choices or {})
        self.snippetEdit.setPlainText(snippet)
        self.insertButton.setEnabled(bool(snippet))
        self.copyButton.setEnabled(bool(snippet))

    def _setChoices(self, choices):
        while self.choicesForm.rowCount():
            self.choicesForm.removeRow(0)
        self._choiceBoxes = {}
        for parameter, values in choices.items():
            box = QtWidgets.QComboBox()
            box.setEditable(True)
            box.addItems(values)
            box.setToolTip(f'Values this setup offers for {parameter}.')
            box.currentTextChanged.connect(self._emitValues)
            self.choicesForm.addRow(f'{parameter}:', box)
            self._choiceBoxes[parameter] = box

    def choiceBox(self, parameter):
        return self._choiceBoxes.get(parameter)

    def _emitValues(self, *_args):
        if self._key is not None:
            self.sigValuesChanged.emit(
                self._key, {p: box.currentText() for p, box in self._choiceBoxes.items()})

    def setSnippet(self, snippet):
        self.snippetEdit.setPlainText(snippet)

    def snippet(self):
        return self.snippetEdit.toPlainText()

    def _onLinkClicked(self, url):
        text = url.toString()
        if text.startswith('example:'):
            index = int(text.split(':', 1)[1])
            if 0 <= index < len(self._examples):
                self.sigExampleClicked.emit(self._examples[index])

    def _emitInsert(self):
        if self.snippet().strip():
            self.sigInsertClicked.emit(self.snippet())

    def copySnippet(self):
        QtWidgets.QApplication.clipboard().setText(self.snippet())


__all__ = ['ApiBrowserView']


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
