"""View > Layouts: named panel arrangements, kept per setup in the user folder.

The store is Qt-free (first group); the rest runs a real ``ImConMainView``
offscreen, with the controller's methods bound to a stub of the main
controller as the Recordings folder dialog's tests do. Layouts are passive:
nothing here builds a hardware manager.
"""
import json
import os
from types import SimpleNamespace

import pytest
from qtpy import QtWidgets

from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.model import named_layouts as nl

_APP = None

STATE = {'dock_area': {'main': ['vertical', [['dock', 'Recording', {}]], {'sizes': [10]}],
                       'float': []}}


@pytest.fixture(autouse=True)
def userFolder(tmp_path, monkeypatch):
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(tmp_path / 'config'))
    return tmp_path / 'config'


# -- the store ----------------------------------------------------------------------------------


def test_save_list_load_delete_round_trip_per_setup():
    assert nl.listLayouts('a.json') == []
    assert nl.saveLayout('a.json', 'Imaging', STATE) == 'Imaging'
    nl.saveLayout('a.json', 'alignment', {'dock_area': None})
    nl.saveLayout('b.json', 'Other scope', STATE)
    assert nl.listLayouts('a.json') == ['alignment', 'Imaging']  # alphabetical, case-blind
    assert nl.listLayouts('b.json') == ['Other scope']
    assert nl.loadLayout('a.json', 'Imaging') == STATE
    assert nl.loadLayout('b.json', 'Imaging') is None  # not for another setup
    assert nl.deleteLayout('a.json', 'Imaging') and not nl.deleteLayout('a.json', 'Imaging')
    assert nl.listLayouts('a.json') == ['alignment'] and nl.listLayouts('b.json') == ['Other scope']


def test_saving_again_replaces_and_keeps_other_keys(userFolder):
    nl.saveLayout('a.json', 'X', STATE)
    path = userFolder / nl.LAYOUTS_FILENAME
    content = json.loads(path.read_text())
    content['futureKey'] = 5
    path.write_text(json.dumps(content))
    nl.saveLayout('a.json', 'X', {'dock_area': 'new'})
    after = json.loads(path.read_text())
    assert after['futureKey'] == 5 and nl.loadLayout('a.json', 'X') == {'dock_area': 'new'}


@pytest.mark.parametrize('name', [
    'Imaging "fast"', "O'Brien's", 'a/b\\c', '../../etc/passwd', 'Größe – 显微镜 🔬', 'R&D',
    '{date}', '100%', '  padded  ', 'null', '.hidden', 'a.b.c', '😀'])
def test_names_with_special_characters_round_trip(name):
    stored = nl.saveLayout('rig/setup one.json', name, STATE)
    assert stored == name.strip()
    assert stored in nl.listLayouts('rig/setup one.json')
    assert nl.loadLayout('rig/setup one.json', stored) == STATE
    assert nl.deleteLayout('rig/setup one.json', stored)


@pytest.mark.parametrize('name,reason', [
    ('', 'Enter a name'), ('   ', 'Enter a name'), ('a\nb', 'control'), ('tab\there', 'control'),
    ('Default layout', 'own arrangement'), ('DEFAULT LAYOUT', 'own arrangement'), ('x' * 101, '100')])
def test_names_that_cannot_be_used_are_refused_with_a_reason(name, reason):
    with pytest.raises(ValueError, match=reason):
        nl.saveLayout('a.json', name, STATE)
    assert nl.listLayouts('a.json') == []


def test_an_unreadable_file_has_no_layouts_and_a_save_keeps_it_aside_and_says_so(userFolder):
    userFolder.mkdir()
    (userFolder / nl.LAYOUTS_FILENAME).write_text('{ broken')
    assert nl.listLayouts('a.json') == [] and nl.loadLayout('a.json', 'x') is None
    assert nl.deleteLayout('a.json', 'x') is False
    kept = []
    nl.saveLayout('a.json', 'x', STATE, onKeptUnreadable=kept.append)
    assert nl.listLayouts('a.json') == ['x']
    assert len(kept) == 1 and os.path.basename(kept[0]).startswith(nl.LAYOUTS_FILENAME + '.bad-')
    assert open(kept[0]).read() == '{ broken'  # nothing of the user's file was lost
    nl.saveLayout('a.json', 'y', STATE, onKeptUnreadable=kept.append)  # readable now: nothing kept again
    assert len(kept) == 1


def test_the_controller_tells_the_user_where_the_unreadable_layouts_file_went(qapp, userFolder):
    view = _view(WIDGETS)
    lines = []
    view.showStatusLine = lambda text, error=False: lines.append((text, error))
    view.askLayoutName = lambda message='': 'Mine'
    userFolder.mkdir()
    (userFolder / nl.LAYOUTS_FILENAME).write_text('{ broken')
    _controller(view).saveLayoutAs()
    assert lines and lines[-1][1] and '.bad-' in lines[-1][0] and 'kept' in lines[-1][0]
    assert nl.listLayouts('x.json') == ['Mine']


def test_a_state_that_is_not_json_is_refused_not_half_written(userFolder):
    with pytest.raises(TypeError):
        nl.saveLayout('a.json', 'x', {'dock_area': object()})
    assert not (userFolder / nl.LAYOUTS_FILENAME).exists()


# -- the view and the controller's methods ------------------------------------------------------


@pytest.fixture(scope='module')
def qapp():
    global _APP
    _APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _APP


def _view(widgets):
    from imswitch.imcontrol.model.Options import Options
    from imswitch.imcontrol.view import ImConMainView, ViewSetupInfo
    return ImConMainView(Options(setupFileName='x.json'),
                         ViewSetupInfo.from_dict({'availableWidgets': widgets}, infer_missing=True))


def _controller(view, setup='x.json'):
    from imswitch.imcontrol.controller import ImConMainController as module
    stub = SimpleNamespace()
    stub._ImConMainController__mainView = view
    stub._ImConMainController__options = SimpleNamespace(setupFileName=setup)
    stub._ImConMainController__logger = SimpleNamespace(
        error=lambda *_a, **_k: None, info=lambda *_a, **_k: None,
        warning=lambda *_a, **_k: None)
    cls = module.ImConMainController
    for name in ('refreshLayoutsMenu', 'saveLayoutAs', 'switchLayout', 'deleteLayout'):
        setattr(stub, name, getattr(cls, name).__get__(stub))
    return stub


def _tree(view):
    """The arrangement without the sizes: nested dock names."""
    def walk(node):
        if node[0] == 'dock':
            return node[1]
        return [node[0], [walk(child) for child in node[1]]]
    return walk(view.getLayoutState()['dock_area']['main'])


def _menuTexts(view):
    return [a.text() for a in view.layoutsMenu.actions() if not a.isSeparator()]


WIDGETS = ['Settings', 'View', 'Recording', 'Console']


def _rearrange(view):
    """Move a panel somewhere a default layout would not put it."""
    view.dockArea.moveDock(view.docks['Console'], 'right', view.docks['Recording'])


def test_save_switch_delete_round_trip(qapp, monkeypatch):
    view = _view(WIDGETS)
    controller = _controller(view)
    controller.refreshLayoutsMenu()
    assert _menuTexts(view) == ['Save current layout as…', 'Delete layout…', 'Default layout']
    assert not [a for a in view.layoutsMenu.actions() if a.text() == 'Delete layout…'][0].isEnabled()

    default = _tree(view)
    _rearrange(view)
    arranged = _tree(view)
    assert arranged != default
    monkeypatch.setattr(view, 'askLayoutName', lambda message='': 'Imaging')
    controller.saveLayoutAs()
    assert _menuTexts(view) == ['Save current layout as…', 'Imaging', 'Delete layout…', 'Default layout']

    view.resetDockLayout()  # View > Layouts > Default layout does exactly this
    assert _tree(view) == default
    switched = []
    view.sigSwitchLayout.connect(switched.append)
    [a for a in view.layoutsMenu.actions() if a.text() == 'Imaging'][0].trigger()
    assert switched == ['Imaging']
    controller.switchLayout('Imaging')
    assert _tree(view) == arranged

    monkeypatch.setattr(view, 'askLayoutToDelete', lambda names: names[0])
    controller.deleteLayout()
    assert nl.listLayouts('x.json') == [] and 'Imaging' not in _menuTexts(view)


def test_the_default_layout_entry_puts_the_setups_arrangement_back(qapp):
    view = _view(WIDGETS)
    default = _tree(view)
    _rearrange(view)
    [a for a in view.layoutsMenu.actions() if a.text() == 'Default layout'][0].trigger()
    assert _tree(view) == default


def test_replacing_a_name_asks_first_and_cancelling_changes_nothing(qapp, monkeypatch):
    view = _view(WIDGETS)
    controller = _controller(view)
    nl.saveLayout('x.json', 'Imaging', {'dock_area': None})
    answers = iter(['Imaging', None])
    monkeypatch.setattr(view, 'askLayoutName', lambda message='': next(answers))
    monkeypatch.setattr(view, 'askToReplaceLayout', lambda name: False)
    controller.saveLayoutAs()  # asked to replace, said no, asked again, cancelled
    assert nl.loadLayout('x.json', 'Imaging') == {'dock_area': None}
    monkeypatch.setattr(view, 'askLayoutName', lambda message='': 'Imaging')
    monkeypatch.setattr(view, 'askToReplaceLayout', lambda name: True)
    controller.saveLayoutAs()
    assert nl.loadLayout('x.json', 'Imaging')['dock_area']['main']


def test_a_bad_name_asks_again_with_the_reason(qapp, monkeypatch):
    view = _view(WIDGETS)
    controller = _controller(view)
    seen = []
    answers = iter(['', 'Default layout', 'Fine'])

    def ask(message=''):
        seen.append(message)
        return next(answers)

    monkeypatch.setattr(view, 'askLayoutName', ask)
    controller.saveLayoutAs()
    assert seen[0] == '' and 'Enter a name' in seen[1] and 'own arrangement' in seen[2]
    assert nl.listLayouts('x.json') == ['Fine']


def test_names_with_special_characters_survive_the_menu_and_the_signal(qapp):
    view = _view(WIDGETS)
    name = 'R&D "fast" / Größe 🔬'
    nl.saveLayout('x.json', name, {'dock_area': None})
    _controller(view).refreshLayoutsMenu()
    entry = [a for a in view.layoutsMenu.actions() if name.replace('&', '&&') == a.text()]
    assert len(entry) == 1  # '&' is escaped so it is not taken as a mnemonic
    switched = []
    view.sigSwitchLayout.connect(switched.append)
    entry[0].trigger()
    assert switched == [name]


def test_a_layout_saved_with_a_panel_since_removed_restores_without_error(qapp):
    big = _view(WIDGETS)
    _rearrange(big)
    nl.saveLayout('x.json', 'Four panels', big.getLayoutState())

    small = _view(['Settings', 'View'])  # Recording and Console are gone from the setup
    small._layoutRestored = False
    _controller(small).switchLayout('Four panels')
    assert small._layoutRestored is True  # restored, not silently refused
    docked = {key for key, dock in small.docks.items() if dock.area is small.dockArea}
    assert docked == {'Settings', 'View', 'Log'}
    assert 'Recording' not in small.docks and 'Console' not in small.docks


def test_a_panel_added_since_the_layout_was_saved_goes_where_a_fresh_layout_puts_it(qapp):
    small = _view(['Settings', 'View'])
    nl.saveLayout('x.json', 'Two panels', small.getLayoutState())
    big = _view(WIDGETS)
    big._layoutRestored = False
    _controller(big).switchLayout('Two panels')
    assert big._layoutRestored is True
    assert all(big.docks[key].area is big.dockArea for key in WIDGETS)


def test_a_layout_that_cannot_be_read_says_so_and_changes_nothing(qapp, userFolder):
    view = _view(WIDGETS)
    lines = []
    view.showStatusLine = lambda text, error=False: lines.append((text, error))
    before = _tree(view)
    _controller(view).switchLayout('Gone')
    assert lines and lines[0][1] and 'could not be read' in lines[0][0]
    assert _tree(view) == before


def test_layouts_are_kept_per_setup(qapp):
    view = _view(WIDGETS)
    nl.saveLayout('rig_a.json', 'Mine', view.getLayoutState())
    controller = _controller(view, setup='rig_b.json')
    controller.refreshLayoutsMenu()
    assert 'Mine' not in _menuTexts(view)
    _controller(view, setup='rig_a.json').refreshLayoutsMenu()
    assert 'Mine' in _menuTexts(view)
