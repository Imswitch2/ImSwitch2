"""A viewer action can offer sub-entries; the menu shows them as a submenu."""
import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcommon.model.viewer_actions import (  # noqa: E402
    POINT, GestureContext, ViewerAction, ViewerActionConfig, ViewerActionRegistry,
)
from imswitch.imcommon.view.guitools.viewer_gestures import ViewerGestureHandler  # noqa: E402


class _Viewer:
    mouse_drag_callbacks: list = []

    def __init__(self):
        self.mouse_drag_callbacks = []
        self.status = ''


@pytest.fixture(scope="module")
def qapp():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _handler(registry):
    return ViewerGestureHandler(_Viewer(), registry)


def test_children_become_a_submenu_and_run_with_the_context(qapp):
    registry = ViewerActionRegistry(configLoader=ViewerActionConfig)
    chosen = []
    registry.register(ViewerAction(
        'x.pick', 'Pick', (POINT,), run=lambda c: None, group='Process',
        children=lambda c: [('first', lambda ctx: chosen.append(('first', ctx))),
                            ('second', lambda ctx: chosen.append(('second', ctx)), 'tip')]))
    handler = _handler(registry)
    context = GestureContext(POINT, [(1.0, 2.0)])
    menu = handler.buildMenu(context)
    sub = [a for a in menu.actions() if a.menu() is not None][0]
    assert sub.text() == 'Pick'
    entries = sub.menu().actions()
    assert [e.text() for e in entries] == ['first', 'second']
    assert entries[1].toolTip() == 'tip'
    entries[1].trigger()
    assert chosen == [('second', context)]
    handler.detach()


def test_a_disabled_or_empty_submenu_is_greyed(qapp):
    registry = ViewerActionRegistry(configLoader=ViewerActionConfig)
    registry.register(ViewerAction(
        'x.none', 'Nothing', (POINT,), run=lambda c: None, children=lambda c: []))
    registry.register(ViewerAction(
        'x.off', 'Off', (POINT,), run=lambda c: None, enabled=lambda c: (False, 'why'),
        children=lambda c: [('a', lambda ctx: None)]))
    handler = _handler(registry)
    menu = handler.buildMenu(GestureContext(POINT, [(0.0, 0.0)]))
    subs = {a.text(): a for a in menu.actions() if a.menu() is not None}
    assert not subs['Nothing'].isEnabled()
    assert not subs['Off'].isEnabled() and subs['Off'].toolTip() == 'why'
    handler.detach()


def test_a_label_for_the_gesture_is_the_menu_text_and_the_shared_label_stays(qapp):
    registry = ViewerActionRegistry(configLoader=ViewerActionConfig)
    action = ViewerAction(
        'x.named', 'Use this thing', (POINT,), run=lambda c: None,
        labelFor=lambda c: f'Use {c.extra["name"]}')
    broken = ViewerAction(
        'x.broken', 'Static name', (POINT,), run=lambda c: None,
        labelFor=lambda c: 1 / 0)
    registry.register(action)
    registry.register(broken)
    handler = _handler(registry)
    first = GestureContext(POINT, [(0.0, 0.0)], extra={'name': 'APD'})
    second = GestureContext(POINT, [(0.0, 0.0)], extra={'name': 'PMT'})
    menuFirst, menuSecond = handler.buildMenu(first), handler.buildMenu(second)
    textsFirst = [a.text() for a in menuFirst.actions()]
    assert 'Use APD' in textsFirst and 'Use PMT' in [a.text() for a in menuSecond.actions()]
    assert 'Use PMT' not in textsFirst
    assert 'Static name' in textsFirst                   # a failing labelFor falls back to the label
    assert action.label == 'Use this thing' and action.labelIn(first) == 'Use APD'
    handler.detach()
