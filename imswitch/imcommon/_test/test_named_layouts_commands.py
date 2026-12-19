"""View > Layouts commands shared by ImControl and ImProcess
(imcommon/controller/named_layouts_commands.py), on a fake main view."""
from types import SimpleNamespace

import pytest

from imswitch.imcommon.controller import named_layouts_commands as layouts
from imswitch.imcommon.model import named_layouts as nl


class FakeView:
    def __init__(self, answers=()):
        self.answers = list(answers)
        self.names, self.lines, self.applied = None, [], []
        self.state = {'dock_area': {'main': 'A'}}

    def setNamedLayouts(self, names):
        self.names = list(names)

    def askLayoutName(self, message=''):
        self.lines.append(('ask', message))
        return self.answers.pop(0) if self.answers else None

    def askToReplaceLayout(self, name):
        return True

    def askLayoutToDelete(self, names):
        return names[0]

    def showStatusLine(self, text, error=False):
        self.lines.append((text, error))

    def getLayoutState(self):
        return dict(self.state)

    def setLayoutState(self, state):
        self.applied.append(state)


LOG = SimpleNamespace(error=lambda *a, **k: None, info=lambda *a, **k: None, warning=lambda *a, **k: None)


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / nl.IMPROCESS_LAYOUTS_FILENAME)


def test_save_switch_and_delete_in_their_own_file(path, tmp_path):
    view = FakeView(['Analysis'])
    assert layouts.saveAs(view, 'mock/x.json', LOG, path, getState=lambda: {'dock_area': 'mine', 'shown': {'Log': True}}) == 'Analysis'
    assert view.names == ['Analysis'] and nl.listLayouts('mock/x.json', path) == ['Analysis']
    assert nl.listLayouts('mock/x.json') == []              # ImControl's file is untouched
    applied = []
    assert layouts.switch(view, 'mock/x.json', 'Analysis', path, setState=applied.append)
    assert applied == [{'dock_area': 'mine', 'shown': {'Log': True}}]
    assert layouts.delete(view, 'mock/x.json', LOG, path) == 'Analysis'
    assert view.names == [] and view.lines[-1] == ('Layout “Analysis” deleted.', False)


def test_a_bad_name_is_asked_again_with_the_reason(path):
    view = FakeView(['   ', 'Default layout', 'Fine'])
    assert layouts.saveAs(view, None, LOG, path) == 'Fine'
    asked = [message for kind, message in view.lines if kind == 'ask']
    assert asked[1] == 'Enter a name for the layout.' and 'setup’s own arrangement' in asked[2]


def test_a_layout_that_cannot_be_read_says_so(path):
    view = FakeView()
    assert not layouts.switch(view, None, 'gone', path)
    assert view.lines[-1] == ('The layout “gone” could not be read.', True)


# ---- ImProcess: background tabs count as shown ------------------------------------

def test_a_tab_behind_another_is_saved_as_shown(qtbot):
    """A pyqtgraph tab behind another is Qt-hidden; a layout must still
    keep it, or switching to the layout would remove the tab."""
    from types import SimpleNamespace
    from imswitch.imcommon.view.guitools.dockarea import StableDockArea, isDockShown
    from imswitch.imcommon.view.guitools.docks import Dock
    from imswitch.improcess.view.ImProcessMainView import ImProcessMainView

    area = StableDockArea()
    qtbot.addWidget(area)
    front, behind = Dock('Graph'), Dock('Profile')
    area.addDock(behind)
    area.addDock(front, 'above', behind)
    area.show()
    assert behind.isHidden() and isDockShown(behind)
    fake = SimpleNamespace(docks={'Graph': front, 'Profile': behind},
                           getLayoutState=lambda: {'dock_area': {}})
    state = ImProcessMainView.getNamedLayoutState(fake)
    assert state['shown'] == {'Graph': True, 'Profile': True}


def test_switching_registers_and_wires_the_tools_a_layout_opens():
    """Switching to an ImProcess layout restores its tools as a session restore
    does: processors registered, choices refreshed, docks made, then wired."""
    from imswitch.improcess.controller.ImProcessMainController import _restoreLayoutWithTools

    calls = []
    controller = SimpleNamespace(
        _restore_runtime_processor=lambda tool: calls.append(('register', tool)),
        _refresh_runtime_processor_choices=lambda: calls.append(('refresh',)),
        _wire_runtime_result_processors=lambda: calls.append(('wire',)))
    _restoreLayoutWithTools(controller, {'runtime_analysis_tool_ids': ['frc', 'graph']},
                            lambda state: calls.append(('apply',)))
    assert calls == [('register', 'frc'), ('register', 'graph'), ('refresh',), ('apply',), ('wire',)]
