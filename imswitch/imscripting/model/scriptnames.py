"""The names a script can use, read from the live script scope.

The editor colours them and the API browser lists them. They are read from
the objects themselves -- ``api`` and its modules, ``mainWindow``, the
helper functions -- so a function a setup adds or lacks shows up or
disappears without anything to keep in sync, and a misspelled name stays
uncoloured.
"""

from typing import Any, Dict, List, Mapping, Set

#: Objects whose attributes are listed one level down (``api.imcontrol``,
#: ``mainWindow.setCurrentModule``); ``api``'s modules are listed two levels
#: down (``api.imcontrol.setLaserValue``).
NAMESPACE_OBJECTS = ('api', 'mainWindow')


def members(obj: Any) -> Dict[str, Any]:
    """The public attributes of an API object (``api``, ``api.imcontrol``,
    ``mainWindow``): their read-only classes keep them in ``_asdict()``."""
    asdict = getattr(obj, '_asdict', None)
    if not callable(asdict):
        return {}
    try:
        return {name: value for name, value in asdict().items()
                if not name.startswith('_')}
    except Exception:  # noqa: BLE001 - an odd object only means no names
        return {}


def scopeNames(scope: Mapping[str, Any]) -> List[str]:
    """The global names of the script scope (``api``, ``getLogger``, ...)."""
    return sorted((n for n in scope if not n.startswith('_')), key=str.lower)


def completionTree(scope: Mapping[str, Any]) -> Dict[str, List[str]]:
    """``{prefix: names}``: ``''`` the global names, ``'api'`` the modules,
    ``'api.imcontrol'`` its functions, ``'mainWindow'`` its functions."""
    tree = {'': scopeNames(scope)}
    for objectName in NAMESPACE_OBJECTS:
        if objectName not in scope:
            continue
        children = members(scope[objectName])
        tree[objectName] = sorted(children, key=str.lower)
        if objectName != 'api':
            continue
        for moduleName, module in children.items():
            tree[f'api.{moduleName}'] = sorted(members(module), key=str.lower)
    return tree


def highlightNames(scope: Mapping[str, Any]) -> Set[str]:
    """Every name of :func:`completionTree`, flat: the words the editor
    colours as ImSwitch names."""
    names: Set[str] = set()
    for prefix, children in completionTree(scope).items():
        names.update(prefix.split('.') if prefix else ())
        names.update(children)
    return {n for n in names if n.isidentifier()}


__all__ = ['NAMESPACE_OBJECTS', 'completionTree', 'highlightNames', 'members', 'scopeNames']
