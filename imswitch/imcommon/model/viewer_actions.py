"""Right-click actions of an image viewer: a registry, no Qt.

A *gesture* is what the user did with the right mouse button on the viewer:
a click (``POINT``), a drag (``RECT``, the rectangle between the two corners)
or a Shift-drag (``LINE``). An *action* says which gestures it accepts, whether
it is available right now (and if not, why), and what it does. Panels register
actions; the viewer builds its menu from the registry and asks it to run one.

Users customize through ``viewer_actions.json`` in the ImSwitch config folder:
``hidden`` (action ids never offered), ``order`` (ids offered first, in this
order) and ``direct`` (gesture -> action id: run that action at once instead
of showing the menu). The file is read when the registry asks for it; a broken
file is ignored with a log line, never an error in the viewer.

Coordinates in a :class:`GestureContext` are *world* coordinates of the napari
viewer as ``(row, column)``, i.e. what a layer's ``scale`` and ``translate``
map data pixels into. Actions that need pixels convert with the layer they are
given (``context.layer``).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from imswitch.imcommon.model import dirtools, initLogger

POINT = 'point'
RECT = 'rect'
LINE = 'line'
GESTURES = (POINT, RECT, LINE)

CONFIG_FILENAME = 'viewer_actions.json'

# Menu group order; an action's ``group`` is one of these or any other string
# (those come after, alphabetically).
GROUP_ORDER = ('Stage', 'Camera', 'Scan', 'Measure', 'Regions', 'Process', 'View')


@dataclass
class GestureContext:
    """What happened and where.

    ``points``: one ``(row, col)`` for POINT, the two opposite corners for
    RECT, start and end for LINE (world coordinates). ``layer`` is the napari
    layer under the pointer (the topmost visible image layer) or None.
    ``extra`` is for the module that owns the viewer (detector name, ...).
    """
    gesture: str
    points: Sequence[Tuple[float, float]]
    layer: Any = None
    viewer: Any = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def center(self) -> Tuple[float, float]:
        rows = [p[0] for p in self.points]
        cols = [p[1] for p in self.points]
        return (sum(rows) / len(rows), sum(cols) / len(cols))

    @property
    def bounds(self) -> Tuple[float, float, float, float]:
        """(row_min, col_min, row_max, col_max)."""
        rows = [p[0] for p in self.points]
        cols = [p[1] for p in self.points]
        return (min(rows), min(cols), max(rows), max(cols))

    def toData(self, point: Tuple[float, float]) -> Tuple[float, float]:
        """A world point in the data pixels of ``layer`` (row, col), unrounded."""
        layer = self.layer
        if layer is None:
            return (float(point[0]), float(point[1]))
        scale = tuple(float(v) for v in tuple(layer.scale)[-2:])
        translate = tuple(float(v) for v in tuple(layer.translate)[-2:])
        return ((point[0] - translate[0]) / (scale[0] or 1.0),
                (point[1] - translate[1]) / (scale[1] or 1.0))


@dataclass
class ViewerAction:
    """One entry of the menu.

    ``enabled(context)`` returns True, False, or ``(False, reason)``; a
    disabled action is shown greyed with the reason as tooltip, so the user
    learns what is missing (for example a calibration).
    """
    actionId: str
    label: str
    gestures: Tuple[str, ...]
    run: Callable[[GestureContext], Any]
    enabled: Optional[Callable[[GestureContext], Any]] = None
    group: str = ''
    owner: Any = None
    tooltip: str = ''
    #: Optional sub-entries: ``children(context)`` returns ``[(label, callable)]``
    #: (or ``(label, callable, tooltip)``); the menu shows a submenu and calls
    #: ``callable(context)`` for the chosen one. ``run`` is then unused.
    children: Optional[Callable[[GestureContext], Sequence[Tuple]]] = None


def _asEnabled(result) -> Tuple[bool, str]:
    if isinstance(result, tuple):
        return bool(result[0]), str(result[1]) if len(result) > 1 else ''
    return bool(result), ''


def _groupKey(group: str):
    try:
        return (GROUP_ORDER.index(group), '')
    except ValueError:
        return (len(GROUP_ORDER), group)


def configPath() -> str:
    return os.path.join(dirtools.UserFileDirs.Root, CONFIG_FILENAME)


@dataclass
class ViewerActionConfig:
    hidden: List[str] = field(default_factory=list)
    order: List[str] = field(default_factory=list)
    direct: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Optional[str] = None) -> 'ViewerActionConfig':
        path = path or configPath()
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as err:
            initLogger('viewer_actions').warning(
                f'Ignoring unreadable {path}: {err}')
            return cls()
        if not isinstance(data, dict):
            return cls()
        direct = data.get('direct')
        return cls(
            hidden=[str(v) for v in data.get('hidden', []) if isinstance(v, str)],
            order=[str(v) for v in data.get('order', []) if isinstance(v, str)],
            direct={str(k): str(v) for k, v in direct.items()
                    if k in GESTURES and isinstance(v, str)}
            if isinstance(direct, dict) else {},
        )

    def save(self, path: Optional[str] = None) -> None:
        path = path or configPath()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump({'hidden': self.hidden, 'order': self.order,
                       'direct': self.direct}, handle, indent=2)
        os.replace(tmp, path)


class ViewerActionRegistry:
    """The actions of one viewer. ``configLoader`` is called on every query so
    edits in the customization dialog apply at once (cheap: a tiny file)."""

    def __init__(self, configLoader: Optional[Callable[[], ViewerActionConfig]] = None):
        self._actions: Dict[str, ViewerAction] = {}
        self._configLoader = configLoader or ViewerActionConfig.load
        self._logger = initLogger(self)

    # -- registration ----------------------------------------------------
    def register(self, action: ViewerAction) -> None:
        for gesture in action.gestures:
            if gesture not in GESTURES:
                raise ValueError(f'Unknown gesture {gesture!r} in {action.actionId}')
        if action.actionId in self._actions:
            raise ValueError(f'Viewer action {action.actionId!r} is already registered')
        self._actions[action.actionId] = action

    def unregister(self, actionId: str) -> None:
        self._actions.pop(actionId, None)

    def unregisterOwner(self, owner: Any) -> None:
        for actionId in [a for a, v in self._actions.items() if v.owner is owner]:
            del self._actions[actionId]

    def allActions(self) -> List[ViewerAction]:
        return sorted(self._actions.values(),
                      key=lambda a: (_groupKey(a.group), a.label))

    # -- queries ---------------------------------------------------------
    def config(self) -> ViewerActionConfig:
        return self._configLoader()

    def actionsFor(self, context: GestureContext) -> List[Tuple[ViewerAction, bool, str]]:
        """The actions to offer for this gesture: (action, enabled, reason),
        hidden ones left out, the user's ``order`` first, then by group."""
        config = self.config()
        offered = []
        for action in self._actions.values():
            if context.gesture not in action.gestures or action.actionId in config.hidden:
                continue
            ok, reason = True, ''
            if action.enabled is not None:
                try:
                    ok, reason = _asEnabled(action.enabled(context))
                except Exception as err:  # a faulty predicate must not break the menu
                    ok, reason = False, f'unavailable ({err})'
            offered.append((action, ok, reason))

        def key(item):
            action = item[0]
            if action.actionId in config.order:
                return (0, config.order.index(action.actionId), '', '')
            return (1, 0) + _groupKey(action.group) + (action.label,)

        return sorted(offered, key=lambda item: key(item))

    def directAction(self, context: GestureContext) -> Optional[ViewerAction]:
        """The action the user bound to this gesture, if it exists and applies."""
        actionId = self.config().direct.get(context.gesture)
        action = self._actions.get(actionId) if actionId else None
        if action is None or context.gesture not in action.gestures:
            return None
        return action

    def run(self, action: ViewerAction, context: GestureContext) -> bool:
        """Run an action; False (with the reason logged) if it is unavailable
        or raised. The caller shows the message; this never raises."""
        ok, reason = True, ''
        if action.enabled is not None:
            ok, reason = _asEnabled(action.enabled(context))
        if not ok:
            self._logger.warning(f'{action.actionId} unavailable: {reason}')
            return False
        try:
            action.run(context)
        except Exception as err:
            self._logger.error(f'{action.actionId} failed: {err}', exc_info=True)
            return False
        return True
