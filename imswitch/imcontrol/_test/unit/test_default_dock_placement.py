"""Where ImControl docks a panel no layout places.

Every registered panel declares a stack (a tab group) in a zone -- the column
left or right of the viewer, or the strip under it -- and a size class. The
docks here are real pyqtgraph docks in the view's own dock area, placed by
``view/panel_docks.py``; the panels in them are stand-ins, as only where the
docks end up is under test (``test_runtime_panels`` does it on the real view).
"""

from types import SimpleNamespace

import pytest
from pyqtgraph.dockarea import Dock

from imswitch.imcommon.model.dock_placement import ZONES_FOR_SIZE, DockZone, SizeClass
from imswitch.imcontrol.model import panels
from imswitch.imcontrol.model.panels import PANELS, STACKS
from imswitch.imcontrol.view import panel_docks
from imswitch.imcontrol.view.ImConMainView import _LayoutPreservingDockArea


pytestmark = pytest.mark.nohardware

SIDE_COLUMNS = (DockZone.LEFT, DockZone.RIGHT)


# -- the registry ---------------------------------------------------------------

@pytest.mark.parametrize('key', sorted(PANELS))
def test_every_registered_panel_has_a_zone_and_a_size(key):
    spec = PANELS[key]
    assert spec.stack in STACKS, f'{key} names no stack of panels.STACKS'
    assert isinstance(spec.size, SizeClass)
    assert spec.zone in ZONES_FOR_SIZE[spec.size], (
        f'{key} is {spec.size.value} but sits in {spec.zone.value}: a narrow, tall '
        f'panel belongs in a side column, a wide, short one under the viewer')


def test_only_the_viewer_is_in_the_centre():
    assert [k for k, s in PANELS.items() if s.zone is DockZone.CENTRE] == ['Image']


def test_workflow_panels_are_tabs_of_one_side_stack_with_recording_first():
    workflow = ('Recording', 'Scan', 'Timelapse', 'SmartPipeline', 'Tiling', 'ScriptRunner')
    assert {PANELS[k].stack for k in workflow} == {'acquisition'}
    assert STACKS['acquisition'].zone in SIDE_COLUMNS
    ranks = [PANELS[k].tabRank for k in workflow]
    assert ranks == sorted(ranks) and ranks[0] < min(
        s.tabRank for k, s in PANELS.items() if s.stack == 'acquisition' and k != 'Recording')


def test_hardware_panels_share_one_column():
    zones = {PANELS[k].zone for k in ('Settings', 'Laser', 'Positioner', 'FocusLock')}
    assert len(zones) == 1 and zones <= set(SIDE_COLUMNS)


def test_an_unknown_panel_goes_to_a_side_column_as_a_tab():
    placement = panels.defaultPlacement('SomePluginPanel')
    assert placement.stack == panels.FALLBACK_STACK
    assert placement.zone in SIDE_COLUMNS


# -- docked ----------------------------------------------------------------------

def _view(qtbot, keys, explicit=None):
    area = _LayoutPreservingDockArea()
    qtbot.addWidget(area)
    area.resize(1920, 1000)
    docks = {key: Dock(panel_docks.panelTitle(SimpleNamespace(), key)) for key in keys}
    view = SimpleNamespace(dockArea=area, docks=docks,
                           _explicitPlacements=panel_docks.explicitPlacements(explicit or {}))
    if 'Image' in docks:
        area.addDock(docks['Image'])
    panel_docks.placeDocks(view, [k for k in keys if k != 'Image'])
    return view


def _columnOf(view, key):
    """The child of the top container that holds ``key``'s dock."""
    node = view.docks[key]
    while node.container() is not view.dockArea.topContainer:
        node = node.container()
    return node


def _tabsOf(view, key):
    container = view.docks[key].container()
    if container.type() != 'tab':
        return [key]
    names = [container.widget(i).name() for i in range(container.count())]
    return [k for name in names for k, d in view.docks.items() if d.name() == name]


def test_smart_pipeline_and_timelapse_open_as_tabs_in_a_side_column(qtbot):
    view = _view(qtbot, ['Image', 'Settings', 'View', 'Laser', 'Recording', 'Scan',
                         'Timelapse', 'SmartPipeline', 'Lifetime', 'Console'])

    top = view.dockArea.topContainer
    assert top.type() == 'horizontal', 'columns side by side, no full-width row'
    assert _tabsOf(view, 'SmartPipeline') == ['Recording', 'Scan', 'Timelapse', 'SmartPipeline']
    column = _columnOf(view, 'SmartPipeline')
    assert column is not _columnOf(view, 'Image')
    assert top.indexOf(column) > top.indexOf(_columnOf(view, 'Image'))  # right of it
    # Recording, the most used, is the tab in front.
    container = view.docks['Recording'].container()
    assert container.stack.currentWidget() is view.docks['Recording']
    # The hardware is in the column left of the viewer.
    assert top.indexOf(_columnOf(view, 'Laser')) < top.indexOf(_columnOf(view, 'Image'))
    # The console is under the viewer, and only as wide as it.
    assert _columnOf(view, 'Console') is _columnOf(view, 'Image')
    assert view.docks['Console'].container().type() == 'vertical'


def test_a_panel_the_setup_layout_leaves_out_joins_its_relatives(qtbot):
    """example_no_hardware.json style: everything in one left column."""
    view = _view(qtbot, ['Image', 'Settings', 'Recording', 'Timelapse', 'FFT'],
                 explicit={DockZone.LEFT: [['Settings'], ['Recording']]})

    assert _tabsOf(view, 'Timelapse') == ['Recording', 'Timelapse']
    top = view.dockArea.topContainer
    assert top.indexOf(_columnOf(view, 'Recording')) < top.indexOf(_columnOf(view, 'Image'))
    # FFT has no relative there: a column of its own, right of the viewer.
    assert top.indexOf(_columnOf(view, 'FFT')) > top.indexOf(_columnOf(view, 'Image'))


def test_an_unknown_panel_is_tabbed_with_the_fallback_stack(qtbot):
    view = _view(qtbot, ['Image', 'Recording', 'AlignXY', 'SomePluginPanel'])
    assert _tabsOf(view, 'SomePluginPanel') == ['AlignXY', 'SomePluginPanel']

    alone = _view(qtbot, ['Image', 'Settings', 'SomePluginPanel'])
    top = alone.dockArea.topContainer
    assert top.type() == 'horizontal'
    assert top.indexOf(_columnOf(alone, 'SomePluginPanel')) > top.indexOf(_columnOf(alone, 'Image'))


def test_a_panel_added_later_goes_to_its_stack(qtbot):
    view = _view(qtbot, ['Image', 'Settings', 'Recording', 'AlignXY'])
    view._defaultDockState = view.dockArea.saveState()
    view._panelTitles = {}

    dock = panel_docks.addPanelDock(view, 'Timelapse', Dock('stand-in'))
    view.docks['Timelapse'] = dock

    assert _tabsOf(view, 'Timelapse') == ['Recording', 'Timelapse']
    assert dock.container().stack.currentWidget() is dock  # just added: in front
    # View > Reset panel layout keeps it there.
    names = panel_docks.docktools.stateDockNames(view._defaultDockState)
    assert 'Timelapse' in names
    panel_docks.restoreLayout(view, view._defaultDockState)
    assert _tabsOf(view, 'Timelapse') == ['Recording', 'Timelapse']


def test_a_saved_layout_that_lacks_new_panels_keeps_its_own_arrangement(qtbot):
    keys = ['Image', 'Settings', 'Laser', 'Recording', 'Scan']
    old = _view(qtbot, keys)
    # The user's arrangement: Scan dragged to the left column.
    old.dockArea.addDock(old.docks['Scan'], 'bottom', old.docks['Laser'])
    saved = old.dockArea.saveState()

    new = _view(qtbot, keys + ['Timelapse', 'SmartPipeline'])
    missing = panel_docks.restoreLayout(new, saved)

    assert sorted(missing) == ['SmartPipeline', 'Timelapse']
    # Nothing in a full-width row under everything: the new panels are tabs
    # next to Scan, wherever the user put it, and Scan stays in front.
    assert new.dockArea.topContainer.type() == 'horizontal'
    assert _tabsOf(new, 'Timelapse') == ['Scan', 'Timelapse', 'SmartPipeline']
    assert new.docks['Scan'].container().stack.currentWidget() is new.docks['Scan']
    assert _columnOf(new, 'Scan') is _columnOf(new, 'Laser')


def test_reset_layout_state_learns_a_tab_added_to_a_stack():
    state = {'main': ('horizontal', [
        ('dock', 'Image Display', {}),
        ('vertical', [('tab', [('dock', 'Recording', {}), ('dock', 'Scan', {})],
                       {'index': 0}), ('dock', 'FFT Tool', {})], {'sizes': [1, 1]}),
    ], {'sizes': [3, 1]}), 'float': []}

    tabbed = panel_docks._insertIntoState(state, 'Scan', 'Timelapse', 'below')
    assert tabbed['main'][1][1][1][0][1][2] == ('dock', 'Timelapse', {})
    # A new row next to a tab stack goes beside the stack, not into it.
    row = panel_docks._insertIntoState(state, 'Scan', 'Lifetime (FLIM / STED)', 'bottom')
    column = row['main'][1][1]
    assert [child[0] for child in column[1]] == ['tab', 'dock', 'dock']
    assert column[1][1] == ('dock', 'Lifetime (FLIM / STED)', {})
