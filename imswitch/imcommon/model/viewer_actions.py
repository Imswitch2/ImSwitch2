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

import importlib.util
import json
import os
import types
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
        return worldToData(self.layer, point, self.viewer)


def _worldPosition(layer, point, viewer=None) -> List[float]:
    """``point`` (the displayed row, col) as a full world position: the
    viewer's current position in the other dimensions, else zeros."""
    current = None
    dims = getattr(viewer, 'dims', None) if viewer is not None else None
    try:
        current = [float(v) for v in tuple(getattr(dims, 'point', ()) or ())]
    except Exception:
        current = None
    if not current or len(current) < 2:
        current = [0.0] * max(2, int(getattr(layer, 'ndim', 2) or 2))
    current[-2], current[-1] = float(point[0]), float(point[1])
    return current


def worldToData(layer, point, viewer=None) -> Tuple[float, float]:
    """A world point in the data pixels of ``layer`` (row, col), unrounded.

    Through the layer's whole world transform (scale, translate, rotate,
    shear and affine, e.g. a registered or placed layer), via napari's
    ``world_to_data``; scale and translate alone only for a stand-in layer
    without it.
    """
    if layer is None:
        return (float(point[0]), float(point[1]))
    convert = getattr(layer, 'world_to_data', None)
    if callable(convert):
        try:
            data = [float(v) for v in tuple(convert(_worldPosition(layer, point, viewer)))]
            if len(data) >= 2:
                return (data[-2], data[-1])
        except Exception:
            pass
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
    #: Optional ``labelFor(context) -> str``: the entry's text in the menu for
    #: this gesture (``Use <detector> as ...``). ``label`` stays the static
    #: name (sorting, the shortcut editor, messages) and the fallback if it fails.
    labelFor: Optional[Callable[[GestureContext], str]] = None

    def labelIn(self, context: GestureContext) -> str:
        """The menu text for ``context``: ``labelFor(context)``, else ``label``."""
        if self.labelFor is not None:
            try:
                text = self.labelFor(context)
                if text:
                    return str(text)
            except Exception:
                pass
        return self.label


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
        self._refreshHooks: List[Callable[[], None]] = []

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

    def addRefreshHook(self, hook: Callable[[], None]) -> None:
        """``hook()`` is called before every menu (user action files are
        looked at again there)."""
        self._refreshHooks.append(hook)

    def refresh(self) -> None:
        for hook in list(self._refreshHooks):
            try:
                hook()
            except Exception as err:
                self._logger.error(f'refreshing the viewer actions failed: {err}', exc_info=True)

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


# ---------------------------------------------------------------------------
# User actions: a Python file per menu entry
# ---------------------------------------------------------------------------

USER_ACTIONS_FOLDER = 'viewer_actions'


def userActionsDir() -> str:
    return os.path.join(dirtools.UserFileDirs.Root, USER_ACTIONS_FOLDER)


class UserActionLoader:
    """Menu entries from ``<ImSwitchConfig>/viewer_actions/*.py``.

    A file defines ``LABEL`` (required), ``GESTURES`` (default ``['point']``;
    any of ``'point'``, ``'rect'``, ``'line'``), ``GROUP`` (default
    ``'Custom'``), ``MODULES`` (default: every module; ``['imcontrol']`` or
    ``['improcess']`` to limit it), ``run(context, api)`` and optionally
    ``enabled(context, api)`` (True/False or ``(False, reason)``). ``api`` is
    what ImScripting scripts get as ``api``: ``api.imcontrol.<call>`` (and
    ``api.improcess`` where the module has one), so everything a script can do
    a menu entry can do, nothing more -- a file runs with the user's rights,
    like a script or a plugin, and is read only from this folder. The id of an
    entry is ``user.<file name without .py>``, usable in ``viewer_actions.json``
    (``hidden``, ``order``, ``direct``).

    The folder is looked at again before each menu: an edited file is reloaded,
    a removed one disappears, a broken one is logged and skipped (the rest
    stay).
    """

    def __init__(self, registry: ViewerActionRegistry, module: str,
                 apiProvider: Callable[[], Any], folder: Optional[str] = None):
        self._registry = registry
        self._module = module
        self._apiProvider = apiProvider
        self._folder = folder
        self._loaded: Dict[str, float] = {}   # action id -> mtime it was loaded at
        self._logger = initLogger(self)
        self._failed: Dict[str, float] = {}
        registry.addRefreshHook(self.refresh)

    @property
    def folder(self) -> str:
        return self._folder or userActionsDir()

    def close(self) -> None:
        self._registry.unregisterOwner(self)
        self._loaded.clear()

    def refresh(self) -> None:
        folder = self.folder
        try:
            names = sorted(n for n in os.listdir(folder)
                           if n.endswith('.py') and not n.startswith('_'))
        except OSError:
            names = []
        present = set()
        for name in names:
            actionId = 'user.' + name[:-3]
            present.add(actionId)
            path = os.path.join(folder, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if self._loaded.get(actionId) == mtime or self._failed.get(actionId) == mtime:
                continue
            self._registry.unregister(actionId)
            self._loaded.pop(actionId, None)
            try:
                action = self._load(actionId, path)
            except Exception as err:
                self._failed[actionId] = mtime
                self._logger.error(f'Viewer action file {path} skipped: {err}')
                continue
            if action is not None:
                self._registry.register(action)
                self._loaded[actionId] = mtime
        for actionId in list(self._loaded):
            if actionId not in present:
                self._registry.unregister(actionId)
                del self._loaded[actionId]

    def _load(self, actionId: str, path: str) -> Optional[ViewerAction]:
        spec = importlib.util.spec_from_file_location(
            f'imswitch_viewer_action_{actionId.replace(".", "_")}', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules = getattr(module, 'MODULES', None)
        if modules is not None and self._module not in modules:
            return None
        label = getattr(module, 'LABEL', None)
        if not isinstance(label, str) or not label.strip():
            raise ValueError('LABEL (the menu text) is missing')
        run = getattr(module, 'run', None)
        if not callable(run):
            raise ValueError('run(context, api) is missing')
        gestures = tuple(getattr(module, 'GESTURES', (POINT,)))
        for gesture in gestures:
            if gesture not in GESTURES:
                raise ValueError(f'unknown gesture {gesture!r} in GESTURES')
        check = getattr(module, 'enabled', None)

        def runAction(context, _run=run):
            return _run(context, self._apiProvider())

        enabled = None
        if callable(check):
            def enabled(context, _check=check):
                return _check(context, self._apiProvider())

        return ViewerAction(
            actionId=actionId, label=label.strip(), gestures=gestures, run=runAction,
            enabled=enabled, group=str(getattr(module, 'GROUP', 'Custom')), owner=self,
            tooltip=(getattr(module, '__doc__', None) or '').strip().splitlines()[0]
            if getattr(module, '__doc__', None) else '')
