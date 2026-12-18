"""Docking ImControl panels after startup, and the dialogs that go with it.

``ImConMainView`` builds its docks once, from the setup file, and this
module decides where each goes: the setup's ``widgetLayout`` where it places
a panel, else the panel's default stack and zone in ``model/panels.py``
(``placeDock``). The same rules place a dock a saved layout does not
mention (``restoreLayout``). This module also adds one more dock while the
application runs -- where those rules put it -- and takes it away again when building its controller
fails, so that a panel is either fully there or not at all. It also holds
the placeholder a panel shows instead of an empty dock when the section it
needs is missing, the *Add panel* dialog and the *save this panel?* choice.

The view keeps its own small hooks (``addPanel``, ``removePanel``,
``replacePlaceholder``); the work is done here.
"""

import dataclasses
from typing import Optional

from pyqtgraph.dockarea import Dock
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.view.guitools import docks as docktools
from imswitch.imcommon.view.guitools.dockarea import setDockVisible
from imswitch.imcommon.view.guitools.docks import panelIcon, titledDock
from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.model import panels


# --------------------------------------------------------------------------
# Placeholder for a panel whose section is missing
# --------------------------------------------------------------------------

class NotConfiguredPanel(QtWidgets.QWidget):
    """Stands in a dock for a panel that would do nothing without its setup
    section -- "Tiling is not configured" -- with a Configure… button when
    the section can be configured while ImSwitch runs."""

    sigConfigure = QtCore.Signal(str)

    def __init__(self, spec: panels.PanelSpec, parent=None):
        super().__init__(parent)
        self.key = spec.key
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self.title = QtWidgets.QLabel(f'<b>{spec.displayName} is not configured</b>')
        layout.addWidget(self.title)
        if spec.runtimeLoadable:
            text = (f'This setup lists the {spec.displayName} panel but has no '
                    f'<code>{spec.section}</code> section, so the panel would do '
                    f'nothing. Configure it now; you can then keep the '
                    f'configuration for this session or save it to the setup file.')
        else:
            text = (f'This setup lists the {spec.displayName} panel but has no '
                    f'<code>{spec.section}</code> section, so the panel does nothing. '
                    f'Add the section in Hardware &gt; Edit hardware configuration… '
                    f'and restart ImSwitch.')
        self.message = QtWidgets.QLabel(text)
        self.message.setWordWrap(True)
        self.message.setTextFormat(QtCore.Qt.RichText)
        layout.addWidget(self.message)
        self.configureButton = None
        if spec.runtimeLoadable:
            self.configureButton = QtWidgets.QPushButton('Configure…', icon=instrumentIcon('settings'))
            self.configureButton.clicked.connect(lambda: self.sigConfigure.emit(self.key))
            row = QtWidgets.QHBoxLayout()
            row.addWidget(self.configureButton)
            row.addStretch()
            layout.addLayout(row)
        layout.addStretch()


class UnavailablePanel(QtWidgets.QWidget):
    """Informational placeholder for a configured panel with a failed dependency."""

    def __init__(self, spec: panels.PanelSpec, error: panels.PanelDependencyError, parent=None):
        super().__init__(parent)
        self.key = spec.key
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self.title = QtWidgets.QLabel(f'{spec.displayName} is unavailable')
        layout.addWidget(self.title)
        self.message = QtWidgets.QLabel(f'{error}\n\nRestart ImSwitch after resolving the dependency.')
        self.message.setTextFormat(QtCore.Qt.PlainText)
        self.message.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        layout.addStretch()


def needsPlaceholder(key: str, setupInfo) -> bool:
    """Whether the panel ``key`` would be an empty dock on this setup."""
    if key == "SLMs":
        return not bool(getattr(setupInfo, "slms", None))
    spec = panels.panelSpec(key)
    return bool(spec is not None and spec.silentWithoutSection
                and getattr(setupInfo, spec.section, None) is None)


# --------------------------------------------------------------------------
# Where a dock goes: at startup, after a layout restore, and when added
# --------------------------------------------------------------------------

#: Rows of the setup's ``widgetLayout`` come before the default stacks of
#: the same column: a default stack's position is counted from here.
_DEFAULT_ROWS_START = 1000


def explicitPlacements(layoutRows) -> dict:
    """{key: Placement} for the panels a setup's ``widgetLayout`` places.

    ``layoutRows`` is ``{DockZone.LEFT: [[key, ...], ...], DockZone.RIGHT:
    ...}``: each inner list one tab group, the groups top to bottom. A panel
    keeps its default stack as ``related``, so a panel the layout does not
    mention still tabs with the panels it belongs with."""
    placements = {}
    for zone, rows in layoutRows.items():
        zone = panels.DockZone(zone)
        for row, group in enumerate(rows):
            for rank, key in enumerate(group):
                placements[key] = panels.Placement(
                    zone=zone, stack=f'{zone.value}:{row}', position=row, tabRank=rank,
                    order=0, related=panels.defaultPlacement(key).related)
    return placements


def placementFor(view, key) -> panels.Placement:
    """Where panel ``key`` goes in ``view``: the setup's ``widgetLayout``
    when it places it, else the registry's default (``panels.STACKS``)."""
    explicit = getattr(view, '_explicitPlacements', None) or {}
    if key in explicit:
        return explicit[key]
    default = panels.defaultPlacement(key)
    if explicit:
        return dataclasses.replace(default, position=_DEFAULT_ROWS_START + default.position)
    return default


def panelTitle(view, key) -> str:
    """The dock title of panel ``key``."""
    titles = getattr(view, '_panelTitles', None) or {}
    if key in titles:
        return titles[key]
    spec = panels.panelSpec(key)
    return spec.displayName if spec is not None else key


def placeDock(view, key, dock, pending=(), keepCurrentTab=False):
    """Dock ``dock`` (panel ``key``) where its placement puts it (the rule
    of ``dock_placement.chooseAnchor``); returns (position, anchor or None)."""
    return docktools.placeDock(view.dockArea, view.docks, key, dock,
                               lambda k: placementFor(view, k), 'Image', pending,
                               keepCurrentTab=keepCurrentTab)


def placeDocks(view, keys):
    """Dock the panels of ``keys`` as a fresh layout does, each stack's
    first tab in front."""
    docktools.placeDocks(view.dockArea, view.docks, keys,
                         lambda k: placementFor(view, k), 'Image')
    docktools.raiseFirstTabs(view.dockArea, view.docks, lambda k: placementFor(view, k))


def restoreLayout(view, state):
    """Restore a saved dock layout; docks it does not mention (a panel the
    setup gained since it was saved) are placed by the default rules instead
    of in a full-width row under everything, where pyqtgraph puts them, and
    the columns they joined are re-divided by content once on screen."""
    missing = docktools.restoreLayout(view.dockArea, view.docks, state,
                                      lambda k: placementFor(view, k), 'Image')
    if missing:
        # Once the restored containers have their real size: dividing them
        # now would use the size they were built at.
        later = getattr(view, 'runWhenShown', None)
        if callable(later):
            later(lambda: redivideColumnsOf(view, missing))
        else:
            redivideColumnsOf(view, missing)
    return missing


def redivideColumnsOf(view, keys, tabsToo=True):
    """Re-divide, by content, the columns that gained the docks of ``keys``
    -- and only those: a stack that gained a tab may have been the smallest
    of its column in the saved layout, and the rest of the window keeps the
    sizes the user gave it. ``tabsToo=False`` leaves a column alone when
    the dock only became one more tab of a stack."""
    sizing = getattr(view, 'applyContentAwareDockSizing', None)
    if callable(sizing):
        sizing()
    columns = []
    for key in keys:
        dock = view.docks.get(key)
        container = dock.container() if dock is not None and dock.area is view.dockArea else None
        if container is not None and container.type() == 'tab':
            if not tabsToo:
                continue
            container = container.container()
        if container is not None and container is not view.dockArea.topContainer \
                and container not in columns:
            columns.append(container)
    for column in columns:
        if hasattr(column, 'updateStretch'):
            column.updateStretch()


def _insertIntoState(state, anchorName: Optional[str], newName: str, position: str):
    """The saved layout ``state`` with dock ``newName`` placed relative to
    ``anchorName`` the way ``DockArea.addDock`` placed it. Returns None when
    the anchor is not in it (the dock then goes where restoreState puts
    extra docks)."""
    new = ('dock', newName, {})
    orientation = {'above': 'tab', 'below': 'tab', 'bottom': 'vertical', 'top': 'vertical',
                   'left': 'horizontal', 'right': 'horizontal'}[position]
    after = position in ('below', 'bottom', 'right')

    def isAnchor(node):
        # A dock beside (not into) a tab stack is placed against the whole
        # stack, as addDock does.
        if node[0] == 'dock':
            return node[1] == anchorName
        return (node[0] == 'tab' and orientation != 'tab'
                and any(child[0] == 'dock' and child[1] == anchorName for child in node[1]))

    def wrap(node):
        children = [node, new] if after else [new, node]
        if orientation == 'tab':
            return ('tab', children, {'index': children.index(new)})
        return (orientation, children, {'sizes': [100, 100]})

    def visit(node):
        kind, payload = node[0], node[1]
        if isAnchor(node):
            return wrap(node), True
        if kind == 'dock':
            return node, False
        children = list(payload)
        for index, child in enumerate(children):
            if isAnchor(child) and kind == orientation:
                at = index + 1 if after else index
                children.insert(at, new)
                options = dict(node[2])
                if 'sizes' in options:
                    sizes = list(options['sizes'])
                    sizes.insert(at, max(1, sum(sizes) // max(1, len(sizes))))
                    options['sizes'] = sizes
                if kind == 'tab':
                    options['index'] = at
                return (kind, children, options), True
            replaced, found = visit(child)
            if found:
                children[index] = replaced
                return (kind, children, node[2]), True
        return node, False

    if not isinstance(state, dict) or not state.get('main'):
        return None
    if anchorName is None:
        # Docked against the whole area, as DockArea.addDock(dock, position)
        # does: beside (or above/below) everything that is there.
        main = state['main']
        if orientation == 'tab':
            orientation = 'vertical'
        if main[0] == orientation:
            children = list(main[1]) + [new] if after else [new] + list(main[1])
            options = dict(main[2])
            if 'sizes' in options:
                sizes = list(options['sizes'])
                share = max(1, sum(sizes) // max(1, len(sizes)))
                options['sizes'] = sizes + [share] if after else [share] + sizes
            return {**state, 'main': (orientation, children, options)}
        children = [main, new] if after else [new, main]
        return {**state, 'main': (orientation, children, {'sizes': [100, 100]})}
    main, found = visit(state['main'])
    if not found:
        return None
    return {**state, 'main': main}


def addPanelDock(view, key: str, widget) -> Dock:
    """Dock ``widget`` as panel ``key`` where its placement puts it (see
    ``placeDock``), and record it in the default layout View > Reset panel
    layout returns to."""
    name = panelTitle(view, key)
    dock = titledDock(name, size=(1, 1))
    dock.addWidget(widget)
    position, anchor = placeDock(view, key, dock)
    if position in ('above', 'below') and hasattr(dock, 'raiseDock'):
        dock.raiseDock()
    defaultState = getattr(view, '_defaultDockState', None)
    if defaultState is not None:
        updated = _insertIntoState(defaultState, anchor.name() if anchor is not None else None,
                                   name, position)
        if updated is not None:
            view._defaultDockState = updated
    return dock


def removePanelDock(view, key: str) -> None:
    """Take the dock of panel ``key`` out again (rollback)."""
    dock = view.docks.pop(key, None)
    if dock is None:
        return
    try:
        dock.close()
    except Exception:  # noqa: BLE001 -- best effort; the dock is dropped either way
        dock.setParent(None)


def showPanel(view, key: str) -> None:
    if key == 'Log' and hasattr(view, 'logAction'):
        view.logAction.setChecked(True)  # keeps the View > Log tick in step
    dock = view.docks.get(key)
    if dock is None:
        return
    setDockVisible(dock, True)
    if hasattr(dock, 'raiseDock'):
        try:
            dock.raiseDock()
        except Exception:  # noqa: BLE001 -- not in a tab container
            pass


# --------------------------------------------------------------------------
# The Add panel dialog
# --------------------------------------------------------------------------

class AddPanelDialog(QtWidgets.QDialog):
    """Lists every panel, grouped as the Config Studio groups them: those
    that can be added now are enabled, the others greyed with the reason."""

    sigAddRequested = QtCore.Signal(str)

    _ACTION_TEXT = {'show': 'Open: shows it', 'add': 'Can be added',
                    'configure': 'Can be added after configuring'}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Add panel')
        self.resize(560, 520)
        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            'Add a panel to this session. It stays until ImSwitch closes; '
            'you are asked whether to save it to the setup file. Greyed panels '
            'can only be added in the setup file (hover for why).'
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(['Panel', 'Status'])
        self.tree.setRootIsDecorated(True)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.itemDoubleClicked.connect(lambda item, _col: self._request(item))
        self.tree.currentItemChanged.connect(lambda *_: self._syncButton())
        layout.addWidget(self.tree, 1)
        self.status = QtWidgets.QLabel('')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QtWidgets.QDialogButtonBox()
        self.addButton = buttons.addButton('Add', QtWidgets.QDialogButtonBox.AcceptRole)
        self.addButton.clicked.connect(lambda: self._request(self.tree.currentItem()))
        closeButton = buttons.addButton(QtWidgets.QDialogButtonBox.Close)
        closeButton.clicked.connect(self.reject)
        layout.addWidget(buttons)
        self._syncButton()

    def setEntries(self, entries):
        """``entries``: (PanelSpec, Availability) pairs."""
        current = self.tree.currentItem()
        currentKey = current.data(0, QtCore.Qt.UserRole) if current is not None else None
        self.tree.clear()
        groups = {}
        for spec, availability in entries:
            group = groups.get(spec.group)
            if group is None:
                group = QtWidgets.QTreeWidgetItem([spec.group, ''])
                group.setFlags(QtCore.Qt.ItemIsEnabled)
                font = group.font(0)
                font.setBold(True)
                group.setFont(0, font)
                groups[spec.group] = group
            status = (self._ACTION_TEXT[availability.action] if availability.possible
                      else availability.reason)
            item = QtWidgets.QTreeWidgetItem([spec.displayName, status])
            item.setIcon(0, panelIcon(spec.displayName))
            item.setData(0, QtCore.Qt.UserRole, spec.key)
            tip = availability.reason or status
            item.setToolTip(0, tip)
            item.setToolTip(1, tip)
            if not availability.possible:
                item.setFlags(QtCore.Qt.NoItemFlags)
            group.addChild(item)
            if spec.key == currentKey and availability.possible:
                self.tree.setCurrentItem(item)
        order = {name: index for index, name in enumerate(panels.GROUP_ORDER)}
        for name in sorted(groups, key=lambda g: order.get(g, len(order))):
            self.tree.addTopLevelItem(groups[name])
            groups[name].setExpanded(True)
        self._syncButton()

    def entryFor(self, key):
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            for j in range(group.childCount()):
                if group.child(j).data(0, QtCore.Qt.UserRole) == key:
                    return group.child(j)
        return None

    def setStatus(self, text: str):
        self.status.setText(text)

    def _syncButton(self):
        item = self.tree.currentItem()
        self.addButton.setEnabled(bool(
            item is not None and item.data(0, QtCore.Qt.UserRole)
            and item.flags() & QtCore.Qt.ItemIsEnabled))

    def _request(self, item):
        if item is None:
            return
        key = item.data(0, QtCore.Qt.UserRole)
        if key and item.flags() & QtCore.Qt.ItemIsEnabled:
            self.sigAddRequested.emit(key)


# --------------------------------------------------------------------------
# Keep for this session, or save?
# --------------------------------------------------------------------------

class SaveChoiceDialog(QtWidgets.QDialog):
    """After a panel is added: keep it for this session only (the default),
    save it to the setup file ImSwitch runs on, or save a new setup."""

    SESSION, CURRENT, NEW = 'session', 'current', 'new'

    def __init__(self, title: str, message: str, details: str = '', parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.choice = self.SESSION
        layout = QtWidgets.QVBoxLayout(self)
        label = QtWidgets.QLabel(message)
        label.setWordWrap(True)
        label.setTextFormat(QtCore.Qt.RichText)
        layout.addWidget(label)
        if details:
            detailLabel = QtWidgets.QLabel(details)
            detailLabel.setWordWrap(True)
            detailLabel.setTextFormat(QtCore.Qt.RichText)
            detailLabel.setStyleSheet('color: palette(mid);')
            layout.addWidget(detailLabel)
        row = QtWidgets.QHBoxLayout()
        row.addStretch()
        self.buttons = {}
        for choice, text in ((self.SESSION, 'Keep for this session only'),
                             (self.CURRENT, 'Save to current setup'),
                             (self.NEW, 'Save as new setup…')):
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(lambda _=False, c=choice: self._choose(c))
            row.addWidget(button)
            self.buttons[choice] = button
        self.buttons[self.SESSION].setDefault(True)
        layout.addLayout(row)
        self.resize(560, self.sizeHint().height())

    def _choose(self, choice):
        self.choice = choice
        self.accept()
