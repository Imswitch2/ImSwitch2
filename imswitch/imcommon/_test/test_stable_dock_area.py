"""Moving one dock changes only the panes next to it, and a hidden dock
stays hidden (``imswitch.imcommon.view.guitools.dockarea``).

The layout under test is the one every module window has: a column of
panels, the viewer with a strip under it, a column of tabbed tools.

    pytest imswitch/imcommon/_test/test_stable_dock_area.py -v
"""

import pytest

pytest.importorskip('pytestqt')

from pyqtgraph.dockarea import Dock  # noqa: E402
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcommon.view.guitools.dockarea import (  # noqa: E402
    MIN_ARRIVAL_EXTENT, StableDockArea, isDockShown, setDockVisible,
)


@pytest.fixture
def window(qtbot):
    """(area, docks): Left column [A, B, C] | [Viewer over Strip] | tabs [T1, T2]."""
    area = StableDockArea()
    qtbot.addWidget(area)
    docks = {name: Dock(name, size=(1, 1))
             for name in ('A', 'B', 'C', 'Viewer', 'Strip', 'T1', 'T2')}
    for dock in docks.values():
        dock.addWidget(QtWidgets.QWidget())
    area.addDock(docks['Viewer'])
    area.addDock(docks['A'], 'left', docks['Viewer'])
    area.addDock(docks['B'], 'bottom', docks['A'])
    area.addDock(docks['C'], 'bottom', docks['B'])
    area.addDock(docks['Strip'], 'bottom', docks['Viewer'])
    area.addDock(docks['T1'], 'right')
    area.addDock(docks['T2'], 'below', docks['T1'])
    area.resize(1200, 800)
    area.show()
    qtbot.waitExposed(area)
    area.topContainer.setSizes([300, 600, 300])
    docks['A'].container().setSizes([200, 250, 350])
    docks['Viewer'].container().setSizes([600, 200])
    qtbot.wait(10)
    yield area, docks
    for temp in list(area.tempAreas):
        temp.win.close()


def _heights(docks, *names):
    return [docks[name].height() for name in names]


def _widths(docks, *names):
    return [docks[name].width() for name in names]


# ----------------------------------------------------------------------
# A dock that leaves gives its room to the pane beside it
# ----------------------------------------------------------------------

def test_a_dock_that_leaves_a_column_gives_its_room_to_the_one_above(window, qtbot):
    area, docks = window
    a, b, c = _heights(docks, 'A', 'B', 'C')
    columns = area.topContainer.sizes()

    area.floatDock(docks['C'])
    qtbot.wait(10)

    assert docks['A'].height() == a, 'A is nowhere near the dock that left'
    assert docks['B'].height() > b + c - 20
    assert area.topContainer.sizes() == columns


def test_the_first_dock_of_a_column_gives_its_room_to_the_one_below(window, qtbot):
    area, docks = window
    a, b, c = _heights(docks, 'A', 'B', 'C')

    area.floatDock(docks['A'])
    qtbot.wait(10)

    assert docks['C'].height() == c
    assert docks['B'].height() > a + b - 20


def test_floating_the_strip_gives_its_height_to_the_viewer_only(window, qtbot):
    area, docks = window
    left = _heights(docks, 'A', 'B', 'C')
    columns = area.topContainer.sizes()

    area.floatDock(docks['Strip'])
    qtbot.wait(10)

    assert _heights(docks, 'A', 'B', 'C') == left
    assert area.topContainer.sizes() == columns
    assert docks['Viewer'].height() > 780


# ----------------------------------------------------------------------
# A dock that arrives takes its room from the pane it was dropped on
# ----------------------------------------------------------------------

def test_a_dock_dropped_beside_the_viewer_keeps_its_width(window, qtbot):
    """It used to open as a sliver: the viewer's stretch outweighs any panel's."""
    area, docks = window
    width = docks['C'].width()
    columns = area.topContainer.sizes()
    strip = docks['Strip'].height()

    area.moveDock(docks['C'], 'right', docks['Viewer'])
    qtbot.wait(10)

    assert abs(docks['C'].width() - width) <= 10
    assert area.topContainer.sizes() == columns, 'the room came from the viewer, not the columns'
    assert docks['Strip'].height() == strip


def test_a_dock_dropped_into_a_column_splits_the_dock_it_was_dropped_on(window, qtbot):
    area, docks = window
    a, b, c = _heights(docks, 'A', 'B', 'C')

    area.moveDock(docks['Strip'], 'bottom', docks['C'])
    qtbot.wait(10)

    assert _heights(docks, 'A', 'B') == [a, b]
    assert docks['Strip'].height() >= MIN_ARRIVAL_EXTENT
    assert abs(docks['C'].height() + docks['Strip'].height() - c) <= 12


def test_a_dock_never_takes_more_than_half_of_the_pane_it_splits(window, qtbot):
    area, docks = window
    b = docks['B'].height()

    # The viewer is far taller than B.
    area.moveDock(docks['Viewer'], 'top', docks['B'])
    qtbot.wait(10)

    assert docks['Viewer'].height() <= b // 2 + 6
    assert docks['B'].height() >= b // 2 - 6


def test_a_new_tab_changes_no_size_at_all(window, qtbot):
    area, docks = window
    columns = area.topContainer.sizes()
    viewerColumn = docks['Viewer'].container().sizes()

    area.moveDock(docks['T2'], 'above', docks['B'])
    qtbot.wait(10)

    assert docks['B'].container().type() == 'tab'
    assert area.topContainer.sizes() == columns
    assert docks['Viewer'].container().sizes() == viewerColumn


def test_moving_a_dock_away_and_back_leaves_the_rest_as_it_was(window, qtbot):
    area, docks = window
    others = ('C', 'Viewer', 'Strip')
    before = {name: (docks[name].width(), docks[name].height()) for name in others}
    columns = area.topContainer.sizes()
    both = docks['A'].height() + docks['B'].height()

    area.moveDock(docks['B'], 'right', docks['Viewer'])
    qtbot.wait(10)
    area.moveDock(docks['B'], 'bottom', docks['A'])
    qtbot.wait(10)

    assert {name: (docks[name].width(), docks[name].height()) for name in others} == before
    assert area.topContainer.sizes() == columns
    assert abs(docks['A'].height() + docks['B'].height() - both) <= 12


# ----------------------------------------------------------------------
# A floated dock returns to where it left from
# ----------------------------------------------------------------------

def test_closing_a_floating_window_returns_the_dock_to_its_place(window, qtbot):
    """pyqtgraph puts it in a full-width row under everything."""
    area, docks = window
    column = docks['B'].container()
    before = _heights(docks, 'A', 'B', 'C')

    area.floatDock(docks['B'])
    qtbot.wait(10)
    area.tempAreas[0].win.close()
    qtbot.wait(10)

    assert docks['B'].area is area
    assert docks['B'].container() is column
    assert [column.widget(i).name() for i in range(column.count())] == ['A', 'B', 'C']
    after = _heights(docks, 'A', 'B', 'C')
    assert all(abs(x - y) <= 12 for x, y in zip(before, after))


def test_a_floated_tab_returns_to_its_tab_group(window, qtbot):
    area, docks = window
    area.floatDock(docks['T2'])
    qtbot.wait(10)
    area.tempAreas[0].win.close()
    qtbot.wait(10)

    assert docks['T2'].container() is docks['T1'].container()
    assert docks['T2'].container().type() == 'tab'


def test_a_dock_whose_place_is_gone_goes_where_the_window_says(window, qtbot):
    area, docks = window
    asked = []

    def place(dock):
        asked.append(dock.name())
        area.addDock(dock, 'above', docks['T1'])
        return True

    area.returnPlacement = place
    area.floatDock(docks['Strip'])      # left from under the viewer ...
    qtbot.wait(10)
    area.floatDock(docks['Viewer'])     # ... which then left too
    qtbot.wait(10)
    for temp in list(area.tempAreas):
        if docks['Strip'].area is temp:
            temp.win.close()
    qtbot.wait(10)

    assert asked == ['Strip']
    assert docks['Strip'].container() is docks['T1'].container()


# ----------------------------------------------------------------------
# A hidden dock stays hidden
# ----------------------------------------------------------------------

def test_a_hidden_dock_stays_hidden_when_its_neighbour_is_moved(window, qtbot):
    """pyqtgraph shows whatever it re-inserts: floating the viewer dissolved
    its column and the Log under it came back."""
    area, docks = window
    setDockVisible(docks['Strip'], False)
    qtbot.wait(10)
    assert docks['Strip'].isHidden()

    area.moveDock(docks['Viewer'], 'bottom', docks['C'])
    qtbot.wait(10)

    assert docks['Strip'].isHidden()
    assert not isDockShown(docks['Strip'])


def test_hiding_a_tab_hides_its_label_and_brings_another_to_the_front(window, qtbot):
    area, docks = window
    docks['T2'].raiseDock()
    setDockVisible(docks['T2'], False)
    qtbot.wait(10)

    assert docks['T2'].label.isHidden()
    assert docks['T1'].isVisible()
    assert isDockShown(docks['T1']), 'a background tab counts as shown'


def test_hiding_every_tab_hides_the_group_and_showing_one_brings_it_back(window, qtbot):
    area, docks = window
    group = docks['T1'].container()
    setDockVisible(docks['T1'], False)
    setDockVisible(docks['T2'], False)
    qtbot.wait(10)
    assert group.isHidden(), 'no empty pane is left where the tools were'

    setDockVisible(docks['T2'], True)
    qtbot.wait(10)
    assert not group.isHidden()
    assert docks['T2'].isVisible()
    assert docks['T1'].label.isHidden()


def test_a_hidden_tab_does_not_come_to_the_front_when_the_front_tab_leaves(window, qtbot):
    area, docks = window
    area.moveDock(docks['B'], 'below', docks['T2'])
    docks['T1'].raiseDock()
    setDockVisible(docks['T2'], False)
    qtbot.wait(10)

    area.floatDock(docks['T1'])
    qtbot.wait(10)

    assert docks['B'].isVisible()
    assert docks['T2'].isHidden()


def test_a_restored_layout_keeps_its_saved_sizes_and_its_hidden_docks(window, qtbot):
    area, docks = window
    setDockVisible(docks['Strip'], False)
    state = area.saveState()
    columns = area.topContainer.sizes()

    area.moveDock(docks['C'], 'right', docks['Viewer'])
    area.restoreState(state)
    qtbot.wait(10)

    assert area.topContainer.sizes() == columns
    assert docks['Strip'].isHidden()


def test_a_layout_built_before_the_window_is_shown_is_sized_by_stretch(qtbot):
    """Default layouts are divided by the docks' stretch, as before."""
    area = StableDockArea()
    qtbot.addWidget(area)
    area.resize(1000, 600)
    wide, narrow = Dock('Wide', size=(800, 1)), Dock('Narrow', size=(200, 1))
    area.addDock(wide)
    area.addDock(narrow, 'right', wide)
    area.show()
    qtbot.waitExposed(area)

    assert wide.width() > 3 * narrow.width()


def test_the_floated_viewer_returns_with_its_width_beside_a_hidden_strip(window, qtbot):
    """Its place is "above the strip", and a hidden strip has no room to
    split: the viewer came back zero pixels wide."""
    area, docks = window
    setDockVisible(docks['Strip'], False)
    qtbot.wait(10)
    width = docks['Viewer'].width()
    left = docks['A'].width()

    area.floatDock(docks['Viewer'])
    qtbot.wait(10)
    area.tempAreas[0].win.close()
    qtbot.wait(10)

    assert docks['Viewer'].area is area
    assert abs(docks['Viewer'].width() - width) <= 12
    assert abs(docks['A'].width() - left) <= 12
    assert docks['Strip'].isHidden()


# ----------------------------------------------------------------------
# Found in review
# ----------------------------------------------------------------------

def test_a_drop_on_the_edge_of_the_window_takes_a_share_not_the_window(window, qtbot):
    """The split made for it has no geometry yet; sized against that, the
    whole former layout was squeezed into 133 px."""
    area, docks = window
    area.moveDock(docks['T2'], 'bottom', None)
    qtbot.wait(20)

    top = area.topContainer
    assert top.type() == 'vertical'
    former, arrived = top.sizes()
    assert former >= arrived, 'at most half goes to the dock that arrived'
    assert arrived >= MIN_ARRIVAL_EXTENT


def test_a_dock_dropped_beside_its_neighbour_in_a_column_leaves_the_third_alone(window, qtbot):
    area, docks = window
    a, b, c = _heights(docks, 'A', 'B', 'C')

    area.moveDock(docks['A'], 'right', docks['B'])
    qtbot.wait(20)

    assert abs(docks['C'].height() - c) <= 2, 'C was not part of the move'
    assert abs(docks['B'].height() - (a + b)) <= 12
    assert docks['A'].height() == docks['B'].height()


def test_a_tab_dropped_under_its_own_group_takes_its_room_from_that_group(window, qtbot):
    area, docks = window
    area.moveDock(docks['T2'], 'below', docks['B'])
    qtbot.wait(20)
    a, c = _heights(docks, 'A', 'C')
    group = docks['B'].container().height()

    area.moveDock(docks['T2'], 'bottom', docks['B'])   # the group dissolves
    qtbot.wait(20)

    assert _heights(docks, 'A', 'C') == [a, c]
    assert abs(docks['B'].height() + docks['T2'].height() - group) <= 12


def test_a_dock_switched_on_again_after_a_move_has_its_room_back(window, qtbot):
    """The move fixed the sizes at what was on screen -- 0 for the hidden
    dock -- and it came back zero pixels high."""
    area, docks = window
    strip = docks['Strip'].height()
    setDockVisible(docks['Strip'], False)
    qtbot.wait(20)

    area.moveDock(docks['A'], 'bottom', docks['C'])
    qtbot.wait(20)
    setDockVisible(docks['Strip'], True)
    qtbot.wait(20)

    assert abs(docks['Strip'].height() - strip) <= 12


def test_a_tab_added_to_a_group_that_is_switched_off_has_room(window, qtbot):
    area, docks = window
    setDockVisible(docks['T1'], False)
    setDockVisible(docks['T2'], False)
    qtbot.wait(20)
    new = Dock('New', size=(1, 1))
    new.addWidget(QtWidgets.QWidget())

    area.addDock(new, 'below', docks['T2'])
    qtbot.wait(20)

    assert new.isVisible()
    assert new.width() >= MIN_ARRIVAL_EXTENT


def test_a_layout_saved_with_a_group_switched_off_keeps_its_room(window, qtbot):
    """What is switched off is not part of a saved layout: saved at 0, the
    group came back as a sliver at the next start."""
    area, docks = window
    width = docks['T1'].container().width()
    setDockVisible(docks['T1'], False)
    setDockVisible(docks['T2'], False)
    qtbot.wait(20)

    saved = area.saveState()['main'][2]['sizes']

    assert abs(saved[2] - width) <= 12


def test_a_column_that_became_the_whole_window_is_shown_again(window, qtbot):
    area, docks = window
    for name in ('A', 'B', 'C'):
        setDockVisible(docks[name], False)
    for name in ('Viewer', 'Strip', 'T1', 'T2'):
        area.floatDock(docks[name])
    qtbot.wait(20)

    setDockVisible(docks['A'], True)
    qtbot.wait(20)

    assert docks['A'].isVisible()
