"""The dock area every module window uses: moving one dock changes only the
panes next to it, and a hidden dock stays hidden.

pyqtgraph's ``DockArea`` sizes its splitters from the docks' stretch factors
whenever a dock is inserted or leaves, and shows whatever it re-inserts. On a
window somebody has arranged, that means

- dragging one dock re-divides panes nowhere near it;
- a dock dropped beside a large one (the viewer) opens as a sliver, because
  the stretch factors say so;
- a dock switched off in the View menu comes back when its neighbour moves;
- a floated dock whose window is closed returns as a full-width row under
  everything.

``StableDockArea`` keeps pyqtgraph's structure handling and replaces the
sizing around it with one rule (``addDock``):

1. a pane that neither gained nor lost a dock keeps its size, exactly;
2. a dock that leaves gives its room to the pane beside it;
3. a dock that arrives takes its room from the pane it was dropped on -- the
   size it had before, at most half of that pane (a third for a dock that
   was not on screen: a panel being opened);
4. a dock hidden with ``setDockVisible`` stays hidden, whatever moves;
5. a floated dock returns to where it left from (``returnDock``).

A layout restored from a saved state is not touched: its sizes are the
user's own. Neither is one built before its window is on screen: that is the
program arranging a default layout, sized from the docks' stretch as before.
"""

import weakref

from pyqtgraph.dockarea import Dock, DockArea
from pyqtgraph.dockarea.Container import HContainer, VContainer
from pyqtgraph.dockarea.DockArea import TempAreaWindow
from qtpy import QtWidgets


#: The least a dock dropped next to another opens with, along the split
#: (pixels) -- unless the pane it splits is smaller than twice this.
MIN_ARRIVAL_EXTENT = 120

#: What a dock returning to the place it was floated from leaves the pane
#: that took its room in the meantime, at least: a title bar.
MIN_RETURN_REMAINDER = 24


# --------------------------------------------------------------------------
# Visibility: a dock the user hid stays hidden
# --------------------------------------------------------------------------

def isDockShown(dock) -> bool:
    """Whether ``dock`` is switched on (``setDockVisible``). A background
    tab is shown in this sense although Qt reports it hidden."""
    hidden = getattr(dock, '_userHidden', None)
    if hidden is not None:
        return not hidden
    # Never switched through setDockVisible: as Qt has it, except that a
    # tab group hides its background tabs itself.
    try:
        container = dock.container()
        if container is not None and container.type() == 'tab':
            return True
    except AttributeError:
        pass
    return not dock.isHidden()


def setDockVisible(dock, visible: bool, raiseTab: bool = True) -> None:
    """Switch ``dock`` on or off: the dock, its tab and -- when nothing in
    it is left to show -- the tab group or column around it.

    Plain ``dock.hide()`` hides the dock's own widget only: its tab stays in
    the tab bar, the tab group stays as an empty pane, and pyqtgraph shows
    the dock again the next time a neighbour is moved. ``raiseTab`` brings a
    dock that is switched on to the front of its tab group.
    """
    dock._userHidden = not visible
    area = getattr(dock, 'area', None)
    if not isinstance(area, DockArea):
        # Not docked (yet): the dock and its label by themselves.
        dock.show() if visible else dock.hide()
        label = getattr(dock, 'label', None)
        try:
            label.setVisible(bool(visible))
        except Exception:  # noqa: BLE001 -- a dock without a label
            pass
        return
    applyVisibility(area)
    if visible and raiseTab:
        container = dock.container()
        if container is not None and container.type() == 'tab':
            container.raiseDock(dock)


def applyVisibility(area) -> None:
    """Make ``area`` show exactly the docks that are switched on: hide the
    others with their tabs, bring a shown tab to the front of a group whose
    front tab was switched off, and hide a group or column with nothing to
    show (an empty pane otherwise)."""

    def settle(node) -> bool:
        """Apply to ``node``; returns whether it shows anything."""
        if isinstance(node, Dock):
            return isDockShown(node)
        if node is None or not hasattr(node, 'count'):
            return False
        children = [node.widget(i) for i in range(node.count())]
        if node.type() == 'tab':
            shown = [dock for dock in children if isDockShown(dock)]
            for dock in children:
                label = getattr(dock, 'label', None)
                if label is not None:
                    label.setVisible(dock in shown)
                if dock not in shown:
                    dock.hide()
            if shown and node.stack.currentWidget() not in shown:
                node.raiseDock(shown[0])
            elif shown:
                # The stack hides its front page with the group and does not
                # show it again by itself.
                node.stack.currentWidget().show()
            node.setVisible(bool(shown))
            return bool(shown)
        sizesBefore = node.sizes() if _isSplitter(node) else []
        hiddenBefore = [child.isHidden() for child in children]
        anyShown = False
        for child in children:
            childShown = settle(child)
            if isinstance(child, Dock):
                child.setVisible(childShown)
            anyShown = anyShown or childShown
        # The top container is never hidden; one that was hidden as a column
        # and became the top since must be shown again.
        node.setVisible(anyShown or node is area.topContainer)
        if _isSplitter(node):
            _keepRoomOfHidden(node, children, sizesBefore, hiddenBefore)
        return anyShown

    try:
        shown = settle(area.topContainer)
        window = getattr(area, 'win', None)
        if getattr(area, 'temporary', False) and window is not None \
                and area.topContainer is not None:
            window.setVisible(shown)
    except RuntimeError:  # a container deleted under us (area being torn down)
        pass


def _keepRoomOfHidden(splitter, children, sizesBefore, hiddenBefore) -> None:
    """Remember the room of the panes of ``splitter`` that were just hidden,
    and give a pane that is shown again without any (a dock moved meanwhile,
    which fixed the sizes at what was on screen: 0 for it) its room back
    from the pane beside it."""
    for child, size, wasHidden in zip(children, sizesBefore, hiddenBefore):
        if not wasHidden and child.isHidden() and size > 0:
            child._roomBeforeHide = size
    if splitter.isHidden() or len(children) < 2:
        return
    sizes = splitter.sizes()
    changed = False
    for index, child in enumerate(children):
        if child.isHidden() or sizes[index] > 0:
            continue
        beside = [i for i in (index - 1, index + 1)
                  if 0 <= i < len(sizes) and sizes[i] > 0 and not children[i].isHidden()]
        if not beside:
            beside = [i for i in range(len(sizes)) if sizes[i] > 0 and not children[i].isHidden()]
        if not beside:
            continue
        donor = max(beside, key=lambda i: sizes[i])
        remembered = getattr(child, '_roomBeforeHide', 0)
        if remembered:
            take = min(remembered, sizes[donor] - MIN_RETURN_REMAINDER)
        else:
            take = min(_openingExtent(child, _axisOf(splitter)), sizes[donor] // 3)
        if take <= 0:
            continue
        sizes[index] = take
        sizes[donor] -= take
        changed = True
    if changed:
        splitter.setSizes(sizes)


def _openingExtent(node, axis) -> int:
    """What a pane that was not on screen asks for along ``axis``: its
    stretch where the window gave it one in pixels (both module windows do),
    else its size hint."""
    try:
        stretch = node.stretch()[axis]
    except Exception:  # noqa: BLE001
        stretch = 0
    if stretch and stretch >= MIN_ARRIVAL_EXTENT:
        return int(stretch)
    hint = node.sizeHint()
    return max(hint.width() if axis == 0 else hint.height(), MIN_ARRIVAL_EXTENT)


def _docksOf(node) -> list:
    """The docks in ``node`` (itself, for a dock)."""
    if isinstance(node, Dock):
        return [node]
    if node is None or not hasattr(node, 'count'):
        return []
    docks = []
    for i in range(node.count()):
        docks.extend(_docksOf(node.widget(i)))
    return docks


# --------------------------------------------------------------------------
# Containers
# --------------------------------------------------------------------------

class _ResizeOnlyWhatMoved:
    """ Mixin: a descendant's stretch change must not re-divide our own panes.

    pyqtgraph turns stretch factors into splitter sizes in
    ``Container.updateStretch()``, and every container between the dock and
    the top runs it whenever a *descendant's* stretch changes -- which any
    dock move does, because a column's stretch is the sum of its docks'.  So
    dragging a dock inside the right-hand column re-divided the whole window
    width from stretch factors alone and threw away every splitter the user
    had dragged, including ones nowhere near the dock they moved.

    The stretch value still has to travel upward (the containers above need it
    for the next real layout), so this suppresses only the resize.
    """

    _suppressResize = False

    def childStretchChanged(self):
        self._suppressResize = True
        try:
            self.updateStretch()
        finally:
            self._suppressResize = False

    def setSizes(self, sizes):
        if self._suppressResize:
            return
        super().setSizes(sizes)


class _StableVContainer(_ResizeOnlyWhatMoved, VContainer):
    pass


class _StableHContainer(_ResizeOnlyWhatMoved, HContainer):
    pass


class _FloatWindow(TempAreaWindow):
    """The window of a floated dock. Closing it sends its docks back to
    where they were floated from, not to a new row under everything."""

    def closeEvent(self, *args):
        for dock in list(self.dockarea.findAll()[1].values()):
            home = getattr(dock, 'orig_area', None)
            if isinstance(home, StableDockArea):
                home.returnDock(dock)
            elif home is not None:
                home.addDock(dock)
        self.dockarea.clear()
        self.dockarea.apoptose()
        QtWidgets.QWidget.closeEvent(self, *args)


def _isSplitter(node) -> bool:
    return node is not None and hasattr(node, 'type') and callable(node.type) \
        and node.type() in ('horizontal', 'vertical')


def _axisOf(splitter) -> int:
    """0 where ``splitter`` divides width, 1 where it divides height."""
    return 0 if splitter.type() == 'horizontal' else 1


# --------------------------------------------------------------------------
# The area
# --------------------------------------------------------------------------

class StableDockArea(DockArea):
    """A ``DockArea`` that follows the rule in this module's docstring."""

    #: Set by the window: ``returnPlacement(dock) -> bool`` docks a dock that
    #: comes home from a closed floating window when the place it left from
    #: is gone, and says whether it did. Without it the dock goes under
    #: everything, as in pyqtgraph.
    returnPlacement = None

    _restoring = False

    def makeContainer(self, typ):
        if typ == 'vertical':
            return _StableVContainer(self)
        if typ == 'horizontal':
            return _StableHContainer(self)
        return super().makeContainer(typ)

    # -- floating ---------------------------------------------------------

    def addTempArea(self):
        """ Float docks into an area of this class (pyqtgraph hard-codes
        ``DockArea``), in a window that returns them where they came from. """
        if self.home is not None:
            return self.home.addTempArea()

        area = type(self)(temporary=True, home=self)
        self.tempAreas.append(area)
        window = _FloatWindow(area)
        area.win = window
        window.show()
        return area

    def floatDock(self, dock):
        """Float ``dock``, remembering where it leaves from (``returnDock``)."""
        if not self.temporary:
            dock._returnSlot = self._slotOf(dock)
        super().floatDock(dock)

    def _slotOf(self, dock):
        """(position, weak neighbour, extent) to dock ``dock`` back to where
        it is now, or None when it is alone."""
        container = dock.container()
        if container is None or not hasattr(container, 'indexOf'):
            return None
        extent = self._extentOf(dock)
        index = container.indexOf(dock)
        count = container.count()
        if count < 2:
            # Alone in its tab group or column cannot happen (pyqtgraph
            # dissolves those); alone in the area has nowhere to return to.
            return None
        before = index > 0
        neighbour = container.widget(index - 1 if before else index + 1)
        if container.type() == 'tab':
            position = 'below' if before else 'above'
        elif container.type() == 'vertical':
            position = 'bottom' if before else 'top'
        else:
            position = 'right' if before else 'left'
        return position, weakref.ref(neighbour), extent

    def returnDock(self, dock):
        """Dock ``dock`` (coming home from a floating window) where it was
        floated from; where that place is gone, where ``returnPlacement``
        puts it; else under everything."""
        slot = getattr(dock, '_returnSlot', None)
        dock._returnSlot = None
        if slot is not None:
            position, neighbourRef, extent = slot
            neighbour = neighbourRef()
            try:
                alive = neighbour is not None and neighbour.area is self \
                    and neighbour.container() is not None
            except RuntimeError:
                alive = False
            if alive:
                dock._arrivalExtent = extent
                try:
                    return self.addDock(dock, position, neighbour)
                finally:
                    dock._arrivalExtent = None
        placement = self.returnPlacement
        if callable(placement):
            try:
                if placement(dock):
                    return dock
            except Exception:  # noqa: BLE001 -- the dock must come home either way
                pass
        return self.addDock(dock)

    # -- restoring a saved layout -------------------------------------------

    def restoreState(self, state, missing='error', extra='bottom'):
        """ As pyqtgraph, with the saved sizes left alone and the docks that
        are switched off still off afterwards. """
        self._restoring = True
        try:
            super().restoreState(state, missing=missing, extra=extra)
        finally:
            self._restoring = False
            applyVisibility(self)
            for area in list(self.tempAreas):
                applyVisibility(area)

    def childState(self, obj):
        """ As pyqtgraph, but a pane that is switched off is saved with the
        room it had: the switches are not part of a saved layout, and a pane
        saved at 0 would come back as a sliver next time. """
        state = super().childState(obj)
        if _isSplitter(obj) and isinstance(state[2], dict) and 'sizes' in state[2]:
            sizes = list(state[2]['sizes'])
            for index in range(min(obj.count(), len(sizes))):
                child = obj.widget(index)
                if sizes[index] == 0 and child.isHidden():
                    sizes[index] = getattr(child, '_roomBeforeHide', 0) \
                        or _openingExtent(child, _axisOf(obj))
            state = (state[0], state[1], {**state[2], 'sizes': sizes})
        return state

    # -- moving one dock ----------------------------------------------------

    def addDock(self, dock=None, position='bottom', relativeTo=None, **kwds):
        """ Add or move a dock, resizing only the panes it leaves and joins
        (the rule in this module's docstring). """
        home = self.home if self.home is not None else self
        if dock is None or self._restoring or getattr(home, '_restoring', False):
            return super().addDock(dock, position, relativeTo, **kwds)

        areas = [self]
        source = getattr(dock, 'area', None)
        if source is not self and isinstance(source, StableDockArea):
            areas.append(source)
        # A window that is not on screen is being built or restored by the
        # program: its sizes come from the docks' stretch, as in pyqtgraph.
        snapshots = [(area, area._snapshot() if area.isVisible() else None)
                     for area in areas]
        extent = getattr(dock, '_arrivalExtent', None) or self._extentOf(dock)
        # The docks of what it is dropped on: a tab group can dissolve in
        # the move, its docks stay.
        droppedOn = [d for d in _docksOf(relativeTo) if d is not dock] \
            if relativeTo is not None and relativeTo is not self else []
        try:
            return super().addDock(dock, position, relativeTo, **kwds)
        finally:
            for area, snapshot in snapshots:
                try:
                    # First: what is hidden has no room to keep or to give.
                    applyVisibility(area)
                    if snapshot is not None:
                        area._settle(snapshot, dock, extent, droppedOn)
                        # Again: a pane that is shown now and was hidden
                        # before the move was just given its former 0.
                        applyVisibility(area)
                except RuntimeError:
                    # A temporary area is torn down as its last dock leaves:
                    # its containers are deleted C++ objects by now.
                    pass

    @staticmethod
    def _extentOf(dock):
        """(width, height) ``dock`` occupies now -- its tab group's when it
        is a tab -- or None when it is not on screen."""
        try:
            container = dock.container()
            node = container if container is not None and container.type() == 'tab' else dock
            if container is None or node.isHidden() or node.width() <= 0 or node.height() <= 0:
                return None
            return node.width(), node.height()
        except (RuntimeError, AttributeError):
            return None

    def _snapshot(self):
        """Sizes and children of every splitter, and the size of every node."""
        snapshot = {'children': {}, 'sizes': {}, 'extent': {}, 'docks': {}}

        def walk(node):
            if node is None:
                return
            snapshot['extent'][node] = (node.width(), node.height())
            snapshot['docks'][node] = _docksOf(node)
            if not hasattr(node, 'count') or isinstance(node, Dock):
                return
            children = [node.widget(i) for i in range(node.count())]
            if _isSplitter(node):
                snapshot['children'][node] = children
                snapshot['sizes'][node] = node.sizes()
            for child in children:
                walk(child)

        try:
            walk(self.topContainer)
        except RuntimeError:
            return {'children': {}, 'sizes': {}, 'extent': {}, 'docks': {}}
        return snapshot

    def _settle(self, snapshot, moved, movedExtent, droppedOn):
        """Size the splitters of the tree as it is now from ``snapshot``."""

        def formerExtent(node, axis):
            """What ``node`` measured along ``axis`` before the move; of a
            container made by the move, what its former contents did."""
            if node is moved:
                return 0
            known = snapshot['extent'].get(node)
            if known is not None:
                return known[axis]
            if isinstance(node, Dock) or not hasattr(node, 'count'):
                return 0
            parts = [formerExtent(node.widget(i), axis) for i in range(node.count())]
            if _isSplitter(node) and _axisOf(node) == axis:
                return sum(parts)
            return max(parts, default=0)

        def settle(node):
            if node is None or isinstance(node, Dock) or not hasattr(node, 'count'):
                return
            children = [node.widget(i) for i in range(node.count())]
            if _isSplitter(node):
                sizes = sizesFor(node, children)
                if sizes is not None and any(size > 0 for size in sizes):
                    node.setSizes(sizes)
            for child in children:
                settle(child)

        def sizesFor(splitter, children):
            axis = _axisOf(splitter)
            former = snapshot['children'].get(splitter)
            formerSizes = snapshot['sizes'].get(splitter, [])
            if former is not None and former == children:
                return list(formerSizes)
            former = former or []
            slot = dict(zip(former, formerSizes))
            # A child that took another's place (a tab group where its last
            # other dock left, a new split around the dock dropped on) has
            # that one's slot; what is left over was freed.
            lost = [child for child in former if child not in children]
            arrived = [child for child in children
                       if child not in slot and child is not moved]
            # Which pane each newcomer stands for: the one it shares docks
            # with (the moved dock aside).
            successor = {}
            for newcomer in arrived:
                now = [d for d in _docksOf(newcomer) if d is not moved]
                for gone in lost:
                    if gone in successor:
                        continue
                    if any(d in now for d in snapshot['docks'].get(gone, ())):
                        successor[gone] = newcomer
                        break
            freed = []
            for gone in lost:
                newcomer = successor.get(gone)
                if newcomer is None or newcomer.isHidden():
                    # Nothing took its place, or only a hidden dock is left.
                    freed.append((former.index(gone), slot[gone]))
                    if newcomer is not None:
                        slot[newcomer] = 0
                else:
                    slot[newcomer] = slot[gone]

            def holdsOnlyTheArrival(child):
                # A split made around a pane that had no room (a hidden
                # dock): what arrives is the moved dock, in effect.
                return (child is not moved and child not in snapshot['extent']
                        and isinstance(moved, QtWidgets.QWidget)
                        and hasattr(child, 'isAncestorOf') and child.isAncestorOf(moved))

            sizes = []
            for child in children:
                if child is moved and child not in slot:
                    sizes.append(None)
                elif child in slot:
                    sizes.append(slot[child])
                else:
                    sizes.append(formerExtent(child, axis))
                if not sizes[-1] and sizes[-1] is not None and None not in sizes \
                        and holdsOnlyTheArrival(child):
                    sizes[-1] = None

            # The pane that takes up the difference a handle more or less makes.
            absorbs = None

            # Rule 2: room that was freed goes to the pane beside it.
            for formerIndex, room in freed:
                def nowAt(child):
                    child = successor.get(child, child)
                    return children.index(child) if child in children else None

                survivorsBefore = [nowAt(child) for child in former[:formerIndex]
                                   if nowAt(child) is not None]
                survivorsAfter = [nowAt(child) for child in former[formerIndex + 1:]
                                  if nowAt(child) is not None]
                heirs = [i for i in reversed(survivorsBefore) if sizes[i]] \
                    + [i for i in survivorsAfter if sizes[i]]
                if heirs:
                    sizes[heirs[0]] += room
                    absorbs = heirs[0]

            # Rule 3: the dock that arrived takes its room from its neighbour.
            if None in sizes:
                index = sizes.index(None)
                beside = [i for i in (index - 1, index + 1)
                          if 0 <= i < len(sizes) and sizes[i]]
                target = None
                for i in beside:
                    if any(d in droppedOn for d in _docksOf(children[i])):
                        target = i
                if target is None and beside:
                    target = max(beside, key=lambda i: sizes[i])
                if target is None:
                    # Nothing on screen to take room from.
                    sizes[index] = (movedExtent or (0, 0))[axis] \
                        or _openingExtent(moved, axis)
                else:
                    available = sizes[target]
                    wanted = (movedExtent or (0, 0))[axis]
                    opening = not wanted
                    if opening:
                        wanted = _openingExtent(moved, axis)
                    # A dock coming back to the place it was floated from
                    # gets the room it had there; any other at most half.
                    # One that opens (it was not on screen) at most a third:
                    # nobody dropped it there, and on a small screen it
                    # opens beside the viewer.
                    most = available // 3 if opening else available // 2
                    if getattr(moved, '_arrivalExtent', None):
                        most = max(most, available - MIN_RETURN_REMAINDER)
                    take = min(max(wanted, MIN_ARRIVAL_EXTENT), most)
                    sizes[index] = take
                    sizes[target] = available - take
                    absorbs = target
            # One splitter handle more or less than before: the panes that
            # were not part of the move keep their size to the pixel.
            # (A splitter made by this move has no geometry yet: its sizes
            # are proportions, which Qt scales when it gets one.)
            total = sum(splitter.sizes()) if splitter in snapshot['extent'] else 0
            if absorbs is not None and total > 0:
                sizes[absorbs] = max(1, sizes[absorbs] + total - sum(sizes))
            return sizes

        settle(self.topContainer)


__all__ = ['StableDockArea', 'setDockVisible', 'isDockShown', 'applyVisibility',
           'MIN_ARRIVAL_EXTENT']
