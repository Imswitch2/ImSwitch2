"""The default placement rule (``model/dock_placement``) and its Qt side.

A panel no layout places goes to its stack, as a tab; else to a new stack of
its zone; else beside the viewer, or under it -- never into a full-width row
under everything, which is where pyqtgraph puts a dock it is not told about.
"""

import pytest
from pyqtgraph.dockarea import Dock, DockArea

from imswitch.imcommon.model.dock_placement import (
    DockStack, DockZone, Placement, chooseAnchor, placementOf,
)
from imswitch.imcommon.view.guitools import docks as docktools


LEFT = DockStack('controls', DockZone.LEFT, 0, '')
RIGHT_A = DockStack('acquire', DockZone.RIGHT, 0, '')
RIGHT_B = DockStack('tools', DockZone.RIGHT, 1, '')
UNDER = DockStack('text', DockZone.BOTTOM, 0, '')
VIEWER = DockStack('image', DockZone.CENTRE, 0, '')

PLACEMENTS = {
    'Image': placementOf(VIEWER),
    'Settings': placementOf(LEFT, 0, 0),
    'Recording': placementOf(RIGHT_A, 0, 1),
    'Timelapse': placementOf(RIGHT_A, 2, 2),
    'Pipeline': placementOf(RIGHT_A, 3, 3),
    'Align': placementOf(RIGHT_B, 0, 4),
    'Console': placementOf(UNDER, 0, 5),
}


# -- the rule, without Qt ----------------------------------------------------

def test_a_panel_tabs_with_its_stack_in_tab_rank_order():
    placed = {k: PLACEMENTS[k] for k in ('Settings', 'Recording', 'Pipeline')}
    assert chooseAnchor(PLACEMENTS['Timelapse'], placed, 'Image') == ('below', 'Recording')
    placed = {k: PLACEMENTS[k] for k in ('Timelapse',)}
    assert chooseAnchor(PLACEMENTS['Recording'], placed, 'Image') == ('above', 'Timelapse')


def test_a_new_stack_goes_below_the_one_before_it_in_its_zone():
    placed = {k: PLACEMENTS[k] for k in ('Settings', 'Recording')}
    assert chooseAnchor(PLACEMENTS['Align'], placed, 'Image') == ('bottom', 'Recording')
    placed = {k: PLACEMENTS[k] for k in ('Align',)}
    assert chooseAnchor(PLACEMENTS['Recording'], placed, 'Image') == ('top', 'Align')


def test_the_first_stack_of_a_zone_goes_beside_or_under_the_viewer():
    assert chooseAnchor(PLACEMENTS['Settings'], {}, 'Image') == ('left', 'Image')
    assert chooseAnchor(PLACEMENTS['Recording'], {}, 'Image') == ('right', 'Image')
    assert chooseAnchor(PLACEMENTS['Console'], {}, 'Image') == ('bottom', 'Image')
    # No viewer: against the whole area.
    assert chooseAnchor(PLACEMENTS['Recording'], {}, None) == ('right', None)


def test_a_panel_placed_elsewhere_by_a_layout_still_pulls_its_relatives():
    """A setup's own layout put Recording in row 3 of the left column: a
    Timelapse it does not mention joins Recording's tabs there."""
    placed = {'Recording': Placement(DockZone.LEFT, 'left:3', 3, 0, 0, related='acquire')}
    assert chooseAnchor(PLACEMENTS['Timelapse'], placed, 'Image') == ('below', 'Recording')


# -- docked for real ------------------------------------------------------------

@pytest.fixture
def area(qtbot):
    area = DockArea()
    qtbot.addWidget(area)
    area.resize(1600, 900)
    docks = {key: Dock(key) for key in PLACEMENTS}
    area.addDock(docks['Image'])
    return area, docks


def _place(area, docks, keys):
    docktools.placeDocks(area, docks, keys, PLACEMENTS.__getitem__, 'Image')
    docktools.raiseFirstTabs(area, docks, PLACEMENTS.__getitem__)


def _structure(node):
    kind, payload = node[0], node[1]
    if kind == 'dock':
        return payload
    return (kind, [_structure(child) for child in payload])


def test_a_fresh_layout_has_columns_beside_the_viewer_and_a_strip_under_it(area):
    area, docks = area
    _place(area, docks, [k for k in PLACEMENTS if k != 'Image'])

    assert _structure(area.saveState()['main']) == ('horizontal', [
        'Settings',
        ('vertical', ['Image', 'Console']),
        ('vertical', [('tab', ['Recording', 'Timelapse', 'Pipeline']), 'Align']),
    ])
    # The first tab of a stack is the one in front.
    assert docks['Recording'].container().stack.currentWidget() is docks['Recording']


def test_a_restored_layout_is_kept_and_only_new_docks_are_placed(area, qtbot):
    area, docks = area
    keys = ['Settings', 'Recording', 'Pipeline', 'Align']
    _place(area, docks, keys)
    # The user moved Align to the left column and brought Pipeline to the front.
    area.addDock(docks['Align'], 'bottom', docks['Settings'])
    docks['Pipeline'].raiseDock()
    saved = area.saveState()

    other = DockArea()
    qtbot.addWidget(other)
    other.resize(1600, 900)
    again = {key: Dock(key) for key in PLACEMENTS}
    other.addDock(again['Image'])
    docktools.placeDocks(other, again, keys + ['Timelapse'], PLACEMENTS.__getitem__, 'Image')

    missing = docktools.restoreLayout(other, again, saved, PLACEMENTS.__getitem__, 'Image')

    assert missing == ['Timelapse']
    restored = _structure(other.saveState()['main'])
    assert restored == ('horizontal', [
        ('vertical', ['Settings', 'Align']),
        'Image',
        ('tab', ['Recording', 'Timelapse', 'Pipeline']),
    ])
    # The user's tab stays in front.
    assert again['Pipeline'].container().stack.currentWidget() is again['Pipeline']


def test_a_saved_layout_with_every_dock_restores_unchanged(area, qtbot):
    area, docks = area
    keys = [k for k in PLACEMENTS if k != 'Image']
    _place(area, docks, keys)
    area.addDock(docks['Console'], 'right', docks['Image'])
    saved = area.saveState()

    other = DockArea()
    qtbot.addWidget(other)
    again = {key: Dock(key) for key in PLACEMENTS}
    other.addDock(again['Image'])
    docktools.placeDocks(other, again, keys, PLACEMENTS.__getitem__, 'Image')

    assert docktools.restoreLayout(other, again, saved, PLACEMENTS.__getitem__, 'Image') == []
    assert _structure(other.saveState()['main']) == _structure(saved['main'])


def test_state_dock_names_include_floating_docks():
    state = {'main': ('horizontal', [('dock', 'A', {}), ('tab', [('dock', 'B', {})], {})], {}),
             'float': [({'main': ('dock', 'C', {})}, (0, 0, 10, 10))]}
    assert docktools.stateDockNames(state) == {'A', 'B', 'C'}


def test_a_default_layout_is_divided_by_stretch_once_shown(qtbot):
    area = DockArea()
    qtbot.addWidget(area)
    docks = {'Image': Dock('Image', size=(1200, 700)), 'Settings': Dock('Settings', size=(400, 700))}
    area.addDock(docks['Image'])
    docktools.placeDocks(area, docks, ['Settings'], PLACEMENTS.__getitem__, 'Image')
    area.resize(1600, 900)
    area.show()
    qtbot.waitExposed(area)

    docktools.divideByStretch(area)

    sizes = area.topContainer.sizes()
    assert sizes[0] < sizes[1]
    assert abs(sizes[0] / sum(sizes) - 400 / 1600) < 0.05
