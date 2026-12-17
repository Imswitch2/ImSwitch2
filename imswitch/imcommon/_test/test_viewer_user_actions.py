"""User menu entries: one Python file per entry in the viewer_actions folder."""
import os
import time
from types import SimpleNamespace

from imswitch.imcommon.model.viewer_actions import (
    GestureContext, POINT, RECT, UserActionLoader, ViewerActionConfig, ViewerActionRegistry,
)


def _registry():
    return ViewerActionRegistry(configLoader=ViewerActionConfig)


def _write(folder, name, text, bump=0):
    path = os.path.join(folder, name)
    with open(path, 'w') as handle:
        handle.write(text)
    stamp = time.time() + bump
    os.utime(path, (stamp, stamp))


GOOD = '''
"""Say where the click was."""
LABEL = "Log here"
GESTURES = ["point", "rect"]
GROUP = "Mine"
def run(context, api):
    api.calls.append(context.center)
def enabled(context, api):
    return (False, "no calibration") if context.gesture == "rect" else True
'''


def test_a_file_becomes_a_menu_entry_that_runs_with_the_api(tmp_path):
    _write(tmp_path, 'log_here.py', GOOD)
    api = SimpleNamespace(calls=[])
    registry = _registry()
    loader = UserActionLoader(registry, 'imcontrol', lambda: api, folder=str(tmp_path))
    registry.refresh()
    point = GestureContext(POINT, [(3.0, 4.0)])
    offered = registry.actionsFor(point)
    assert [(a.actionId, a.label, a.group, ok) for a, ok, _ in offered] == [
        ('user.log_here', 'Log here', 'Mine', True)]
    assert registry.run(offered[0][0], point)
    assert api.calls == [(3.0, 4.0)]
    rect = GestureContext(RECT, [(0.0, 0.0), (2.0, 2.0)])
    (_, ok, reason), = registry.actionsFor(rect)
    assert not ok and reason == 'no calibration'
    loader.close()
    assert registry.actionsFor(point) == []


def test_edits_removals_and_broken_files_are_picked_up_without_a_restart(tmp_path):
    registry = _registry()
    UserActionLoader(registry, 'imcontrol', lambda: SimpleNamespace(calls=[]), folder=str(tmp_path))
    point = GestureContext(POINT, [(0.0, 0.0)])
    _write(tmp_path, 'a.py', GOOD)
    _write(tmp_path, 'broken.py', 'LABEL = "x"\nraise RuntimeError("boom")\n')
    _write(tmp_path, 'no_run.py', 'LABEL = "x"\n')
    registry.refresh()
    assert [a.actionId for a, _, _ in registry.actionsFor(point)] == ['user.a']
    _write(tmp_path, 'a.py', GOOD.replace('Log here', 'Renamed'), bump=5)
    registry.refresh()
    assert [a.label for a, _, _ in registry.actionsFor(point)] == ['Renamed']
    os.remove(tmp_path / 'a.py')
    registry.refresh()
    assert registry.actionsFor(point) == []


def test_a_file_for_another_module_is_left_out(tmp_path):
    registry = _registry()
    UserActionLoader(registry, 'improcess', lambda: None, folder=str(tmp_path))
    _write(tmp_path, 'only_control.py', GOOD + '\nMODULES = ["imcontrol"]\n')
    registry.refresh()
    assert registry.actionsFor(GestureContext(POINT, [(0.0, 0.0)])) == []


def test_a_user_action_can_be_bound_directly_to_a_gesture(tmp_path):
    api = SimpleNamespace(calls=[])
    registry = ViewerActionRegistry(configLoader=lambda: ViewerActionConfig(direct={'point': 'user.log_here'}))
    UserActionLoader(registry, 'imcontrol', lambda: api, folder=str(tmp_path))
    _write(tmp_path, 'log_here.py', GOOD)
    registry.refresh()
    context = GestureContext(POINT, [(1.0, 1.0)])
    assert registry.directAction(context).actionId == 'user.log_here'
