"""Where ImProcess docks its panels when no saved layout says otherwise.

The reconstruction viewer keeps the centre; the data a reconstruction starts
from is the column left of it, the tools are tabs of a column right of it,
the Profile and Graph are tabs under those, and the Results table is in a strip under it. The
docks are real pyqtgraph docks placed the way ``ImProcessMainView`` places
them (``panel_placement`` + ``imcommon/view/guitools/docks``); the widgets in
them are left out, as only where the docks go is under test.
"""

import importlib

import pytest
from pyqtgraph.dockarea import Dock, DockArea

from imswitch.imcommon.model.dock_placement import ZONES_FOR_SIZE, DockZone, SizeClass
from imswitch.imcommon.view.guitools import docks as docktools
from imswitch.improcess.model import panel_placement


# The module (the package exports the class under the same name).
mainview = importlib.import_module('imswitch.improcess.view.ImProcessMainView')

VIEWER = 'Reconstruction'
#: What a standalone ImProcess opens with (ImProcessMainView's defaults).
DEFAULT_OPEN = ['Parameters', 'Data', 'Current data', 'Directory watcher',
                'Results', 'Log']


def _structure(node):
    kind, payload = node[0], node[1]
    if kind == 'dock':
        return payload
    return (kind, [_structure(child) for child in payload])


@pytest.fixture
def area(qtbot):
    area = DockArea()
    qtbot.addWidget(area)
    area.resize(1920, 1000)
    docks = {VIEWER: Dock(VIEWER)}
    area.addDock(docks[VIEWER])
    return area, docks


def _open(area, docks, titles):
    """As ImProcessMainView builds its default layout."""
    for title in titles:
        docks[title] = Dock(title)
    docktools.placeDocks(area, docks, titles, panel_placement.placementFor, VIEWER)
    docktools.raiseFirstTabs(area, docks, panel_placement.placementFor)


def _add(area, docks, title):
    """As ImProcessMainView.ensureRuntimeAnalysisWidget docks a tool."""
    docks[title] = Dock(title)
    docktools.placeDock(area, docks, title, docks[title], panel_placement.placementFor, VIEWER)


@pytest.mark.parametrize('title', sorted(panel_placement.PANELS))
def test_every_panel_has_a_zone_that_fits_its_shape(title):
    placement = panel_placement.placementFor(title)
    assert placement.stack in panel_placement.STACKS
    assert placement.zone in ZONES_FOR_SIZE[panel_placement.sizeClassOf(title)]


def test_the_default_arrangement(area):
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)

    assert _structure(area.saveState()['main']) == ('horizontal', [
        ('vertical', ['Parameters', 'Data',
                      ('tab', ['Current data', 'Directory watcher'])]),
        ('vertical', [VIEWER, 'Results', 'Log']),
    ])
    assert docks['Current data'].container().stack.currentWidget() is docks['Current data']


def test_profile_and_graph_are_tabs_in_the_column_right_of_the_viewer(area):
    """Not under the viewer: there a plot takes the image's height on any
    screen that is wider than tall, or is left a sliver."""
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)
    _add(area, docks, 'Graph')
    _add(area, docks, 'Profile')

    plots = docks['Profile'].container()
    assert plots.type() == 'tab'
    assert [plots.widget(i).name() for i in range(plots.count())] == ['Profile', 'Graph']
    main = _structure(area.saveState()['main'])
    assert main[1][1] == ('vertical', [VIEWER, 'Results', 'Log']), 'the viewer keeps its height'
    assert main[1][2] == ('tab', ['Profile', 'Graph'])


def test_the_plots_go_under_the_tools_in_the_same_column(area):
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)
    _add(area, docks, 'Profile')
    _add(area, docks, 'Segmentation')
    _add(area, docks, 'ROI manager')

    main = _structure(area.saveState()['main'])
    assert main[1][2] == ('vertical', ['ROI manager', 'Segmentation', 'Profile'])


def test_tools_open_as_tabs_of_a_full_height_column_right_of_the_viewer(area):
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)
    for title in ('Annotations', 'Segmentation', 'Metadata'):
        _add(area, docks, title)

    main = _structure(area.saveState()['main'])
    assert main[0] == 'horizontal'
    # Beside the viewer *with* the strip under it, not squeezed next to the
    # viewer alone; in table order whatever order they were opened in.
    assert main[1][1] == ('vertical', [VIEWER, 'Results', 'Log'])
    assert main[1][2] == ('tab', ['Segmentation', 'Metadata', 'Annotations'])


def test_an_unknown_tool_is_a_tab_of_the_tools_column(area):
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)
    _add(area, docks, 'Segmentation')
    _add(area, docks, 'Some plugin tool')

    tabs = docks['Some plugin tool'].container()
    assert tabs.type() == 'tab'
    assert [tabs.widget(i).name() for i in range(tabs.count())] == ['Segmentation', 'Some plugin tool']
    assert panel_placement.placementFor('Some plugin tool').stack == panel_placement.FALLBACK_STACK


def test_a_saved_layout_restores_unchanged(area, qtbot):
    area, docks = area
    _open(area, docks, DEFAULT_OPEN)
    _add(area, docks, 'Segmentation')
    # The user moved Segmentation under the parameters.
    area.addDock(docks['Segmentation'], 'bottom', docks['Parameters'])
    saved = area.saveState()

    other = DockArea()
    qtbot.addWidget(other)
    again = {VIEWER: Dock(VIEWER)}
    other.addDock(again[VIEWER])
    _open(other, again, DEFAULT_OPEN)
    _add(other, again, 'Segmentation')

    assert docktools.restoreLayout(other, again, saved, panel_placement.placementFor, VIEWER) == []
    assert _structure(other.saveState()['main']) == _structure(saved['main'])


def test_the_default_sizes_fit_a_1920_wide_window():
    side = mainview._dockSize('Segmentation')[0]
    assert side == mainview._SIDE_COLUMN_WIDTH
    assert mainview._dockSize('Parameters')[0] == side
    viewer = mainview._dockSize(VIEWER)
    assert viewer[0] + 2 * side <= 1920
    assert viewer[0] > side, 'the viewer stays the largest area'
    assert mainview._dockSize('Results')[1] < viewer[1]
    assert mainview._dockSize('Data')[0] == side
    assert panel_placement.placementFor('Data').zone is DockZone.LEFT
    assert 'Actions' not in panel_placement.PANELS
    assert 'Multidata management' not in panel_placement.PANELS
    assert SizeClass.FORM in mainview._STACK_HEIGHT
    assert panel_placement.placementFor(VIEWER).zone is DockZone.CENTRE
