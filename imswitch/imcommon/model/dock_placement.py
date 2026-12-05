"""Where a dock goes when nothing else decides it: zones, stacks and the rule.

ImControl and ImProcess each lay their panels out around one image viewer.
Every panel declares a *stack* -- a named tab group -- and each stack sits in
one *zone*: the column left or right of the viewer, or a strip under it that
is only as wide as the viewer. Panels of one stack are tabs of one dock, in
``tabRank`` order, the most used first.

The same rule (``chooseAnchor``) places a panel in a fresh layout, a panel
added while the program runs, and a panel a saved layout does not mention:

1. a tab of its stack, when a panel of that stack is docked -- else of a
   docked panel of its *related* stack (its default stack, where a setup's
   own layout put a panel elsewhere) -- in tab-rank order;
2. else a new stack in its zone, below the docked stack that comes before
   it, or above the one that comes after;
3. else a new column beside the viewer, or a strip under it.

So no panel ever lands in a full-width row under everything, which is where
pyqtgraph puts any dock it is not told about.

Qt-free: the views turn the answer into ``DockArea.addDock`` calls
(``imswitch.imcommon.view.guitools.docks``), and the tests check it as is.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional, Tuple


class DockZone(str, Enum):
    """Where a stack of docks goes, relative to the image viewer."""
    LEFT = 'left'
    """ The column left of the viewer. """
    RIGHT = 'right'
    """ The column right of the viewer. """
    BOTTOM = 'bottom'
    """ A strip under the viewer, only as wide as the viewer. """
    CENTRE = 'centre'
    """ The viewer itself. """


class SizeClass(str, Enum):
    """The shape a panel's content asks for (judged from its real size hint)."""
    COMPACT = 'compact'
    """ A few rows: fits a side column with room to spare. """
    FORM = 'form'
    """ Narrow and tall: a form or a list; a side column, as a tab. """
    PLOT = 'plot'
    """ Narrow, with plots stacked down it: a side column, and height. """
    WIDE = 'wide'
    """ Wide and short (a table, a log, a curve): the strip under the viewer. """
    VIEWER = 'viewer'
    """ The image viewer. """


#: The zone each size class belongs in, unless a panel says otherwise.
ZONES_FOR_SIZE = {
    SizeClass.COMPACT: (DockZone.LEFT, DockZone.RIGHT),
    SizeClass.FORM: (DockZone.LEFT, DockZone.RIGHT),
    SizeClass.PLOT: (DockZone.LEFT, DockZone.RIGHT),
    SizeClass.WIDE: (DockZone.BOTTOM,),
    SizeClass.VIEWER: (DockZone.CENTRE,),
}

#: The order zones are filled in when a default layout is built.
ZONE_ORDER = (DockZone.CENTRE, DockZone.LEFT, DockZone.RIGHT, DockZone.BOTTOM)

#: How a dock is put against the viewer when its zone has no dock yet
#: (``DockArea.addDock`` positions).
ZONE_SIDE = {
    DockZone.LEFT: 'left',
    DockZone.RIGHT: 'right',
    DockZone.BOTTOM: 'bottom',
    DockZone.CENTRE: 'right',
}

#: Tab rank of a panel that does not ask to come first in its stack.
DEFAULT_TAB_RANK = 50


@dataclass(frozen=True)
class DockStack:
    """One tab group of a default layout."""

    name: str
    zone: DockZone
    position: int
    """ Top to bottom within its zone. """
    purpose: str


@dataclass(frozen=True)
class Placement:
    """Where one panel's dock goes: a tab of ``stack``, in ``zone``."""

    zone: DockZone
    stack: str
    position: int
    """ Of the stack, top to bottom within the zone. """
    tabRank: int = DEFAULT_TAB_RANK
    order: int = 0
    """ Breaks ``tabRank`` ties (the panel's place in its table). """
    related: str = ''
    """ The default stack: a panel tabs with docked panels of the same one
    when its own stack has no dock yet. Empty: the same as ``stack``. """

    @property
    def relatedStack(self) -> str:
        return self.related or self.stack

    def sortKey(self):
        return (ZONE_ORDER.index(self.zone), self.position, self.tabRank, self.order)

    def tabKey(self):
        return (self.tabRank, self.order)


def placementOf(stack: DockStack, tabRank: int = DEFAULT_TAB_RANK, order: int = 0) -> Placement:
    return Placement(zone=stack.zone, stack=stack.name, position=stack.position,
                     tabRank=tabRank, order=order, related=stack.name)


def chooseAnchor(target: Placement, placed: Mapping[str, Placement],
                 centreKey: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """``(position, anchor key or None)`` for ``DockArea.addDock`` of a panel
    placed at ``target``, given the panels already docked (``placed``,
    without the viewer) -- the rule in this module's docstring. Rule 3
    anchors on ``centreKey`` (the viewer), or on the whole area without one.
    """
    for sameGroup in (lambda p: p.stack == target.stack,
                      lambda p: p.relatedStack == target.relatedStack):
        tabs = sorted((k for k, p in placed.items() if sameGroup(p)),
                      key=lambda k: placed[k].tabKey())
        if tabs:
            # Equal ranks keep the order they were opened in.
            before = [k for k in tabs if placed[k].tabKey() <= target.tabKey()]
            if before:
                return 'below', before[-1]
            return 'above', tabs[0]

    inZone = sorted((p.position, k) for k, p in placed.items() if p.zone == target.zone)
    earlier = [k for position, k in inZone if position < target.position]
    if earlier:
        return 'bottom', earlier[-1]
    later = [k for position, k in inZone if position > target.position]
    if later:
        return 'top', later[0]
    return ZONE_SIDE[target.zone], centreKey


# Copyright (C) 2020-2026 ImSwitch developers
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
