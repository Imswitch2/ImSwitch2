"""Where each ImProcess panel goes by default.

The reconstruction viewer keeps the centre. The data a reconstruction starts
from -- its parameters, unified Data workspace and current data -- is the
column left of it; the tools that work on a result (ROI manager, the
processors, metadata, annotations) are tabs in the column right of it, and
the plots (the Profile, the Graph) are tabs of a stack under those; the
Results table and the Console are tabs of a strip under the viewer, only as
wide as the viewer. The plots are in the column because height is what a
screen is short of: under the viewer a plot either takes the image's height
or is a sliver, while a column leaves it a quarter of the window. A tool opened from
*Tools* -- or a plugin's, which this table does not know -- goes to the
tools stack as a tab, never into a new row of the window.

Dock titles are the keys: they are what ``DockArea.saveState`` records. The
rule that turns a placement into docks is
``imswitch.imcommon.model.dock_placement``.

Qt-free.
"""

from typing import Dict

from imswitch.imcommon.model.dock_placement import (
    DockStack, DockZone, Placement, SizeClass, placementOf,
)


#: The tab groups of the default layout, top to bottom in each zone.
STACKS: Dict[str, DockStack] = {stack.name: stack for stack in (
    DockStack('reconstructor', DockZone.LEFT, 0, 'The active reconstructor and its parameters'),
    DockStack('workspace', DockZone.LEFT, 1, 'Data workspace and reconstruction actions'),
    DockStack('data', DockZone.LEFT, 2, 'Current data and streaming inspector'),
    DockStack('roi', DockZone.RIGHT, 0, 'Regions of interest'),
    DockStack('tools', DockZone.RIGHT, 1, 'Processors and tools that work on a result'),
    DockStack('plots', DockZone.RIGHT, 2, 'Profile and Graph: curves, with height'),
    DockStack('tables', DockZone.BOTTOM, 0, 'Results table and console'),
    DockStack('log', DockZone.BOTTOM, 1, 'Log'),
    DockStack('viewer', DockZone.CENTRE, 0, 'The reconstruction viewer'),
)}

#: Where a tool this table does not know (a processor, a plugin) goes.
FALLBACK_STACK = 'tools'

#: {dock title: (stack, size class, tab rank)} -- the lower the rank, the
#: further forward the tab; the first is the one used most.
PANELS = {
    'Parameters': ('reconstructor', SizeClass.FORM, 0),
    'Data': ('workspace', SizeClass.FORM, 0),
    'Current data': ('data', SizeClass.FORM, 0),
    'Directory watcher': ('data', SizeClass.FORM, 1),
    'Reconstruction': ('viewer', SizeClass.VIEWER, 0),
    'ROI manager': ('roi', SizeClass.FORM, 0),
    'ROI stats': ('roi', SizeClass.FORM, 1),
    'Segmentation': ('tools', SizeClass.FORM, 0),
    'Metadata': ('tools', SizeClass.FORM, 1),
    'Annotations': ('tools', SizeClass.FORM, 2),
    'PSF resolution': ('tools', SizeClass.FORM, 3),
    'Colocalization': ('tools', SizeClass.FORM, 4),
    'Multicolor': ('tools', SizeClass.FORM, 5),
    'Projection': ('tools', SizeClass.FORM, 6),
    'FRC': ('tools', SizeClass.FORM, 7),
    'SMLM render': ('tools', SizeClass.FORM, 8),
    'Sorter': ('tools', SizeClass.FORM, 9),
    'Results': ('tables', SizeClass.WIDE, 0),
    'Console': ('tables', SizeClass.WIDE, 1),
    'Profile': ('plots', SizeClass.PLOT, 0),
    'Graph': ('plots', SizeClass.PLOT, 1),
    'Log': ('log', SizeClass.WIDE, 0),
}

#: Tab rank of a tool this table does not know: after the known ones, in
#: the order they were opened.
UNKNOWN_TOOL_RANK = 100

_ORDER = {title: index for index, title in enumerate(PANELS)}


def placementFor(title: str) -> Placement:
    """Where the dock titled ``title`` goes by default."""
    stackName, _size, rank = PANELS.get(title, (FALLBACK_STACK, SizeClass.FORM, UNKNOWN_TOOL_RANK))
    return placementOf(STACKS[stackName], rank, _ORDER.get(title, len(_ORDER)))


def sizeClassOf(title: str) -> SizeClass:
    return PANELS.get(title, (FALLBACK_STACK, SizeClass.FORM, UNKNOWN_TOOL_RANK))[1]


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
