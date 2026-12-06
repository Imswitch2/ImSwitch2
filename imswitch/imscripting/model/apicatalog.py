"""What the API browser lists: every function and helper a script can use,
introspected from the live script scope, with a ready-to-paste call.

Nothing here imports ImControl or ImProcess: the functions are read from the
``api`` object a script gets, grouped by the controller that exports them
(``LaserController.setLaserValue`` -> group *Laser*), and values a parameter
can take on this setup (detector, laser, positioner names, axes) come from
the API's own getters.
"""

import inspect
import keyword
import os
import re
import typing
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .scriptnames import NAMESPACE_OBJECTS, members, scopeNames

#: Sections of the browser.
API_SECTION = 'api'
HELPERS_SECTION = 'helpers'

#: Tree folders of the helpers section.
FUNCTIONS_GROUP = 'Functions'
OBJECTS_GROUP = 'Objects'

#: What the objects of the script scope are, for the helpers section.
OBJECT_NOTES = {
    'api': 'The ImSwitch API. Each loaded module is an attribute: '
           'api.imcontrol drives the microscope. See the API tab for its functions.',
    'mainWindow': 'The main window: switch the visible module, for example.',
    'controllers': 'The module main controllers. Internal and changing: prefer api.',
    'moduleCommChannel': 'The signals modules use to talk to each other '
                         '(advanced: wait for one with getWaitForSignal).',
}

#: Placeholder for a value the user has to fill in (valid Python: Ellipsis).
FILL_IN = '...'

#: Placeholders by annotation.
_TYPE_PLACEHOLDERS = {
    'str': "'...'", 'int': '0', 'float': '0.0', 'bool': 'False',
    'list': '[]', 'dict': '{}', 'tuple': '()',
}

#: Parameter kinds whose values the setup can list, and the API getter that
#: lists them. A parameter matches by name: ``laserName``, ``laser``.
CHOICE_GETTERS = {
    'detector': 'getDetectorNames',
    'laser': 'getLaserNames',
    'positioner': 'getPositionerNames',
    'rotator': 'getRotatorNames',
}
#: The getter of a positioner's axes.
AXES_GETTER = 'getPositionerAxes'
#: Parameter names that take an axis.
AXIS_PARAMETERS = ('axis',)

#: Folders of the scripts folder searched for examples.
EXAMPLE_FOLDERS = ('tutorial', 'workflows')

_API_CALL = re.compile(r'\bapi\.(\w+)\.(\w+)')
_MAIN_WINDOW_CALL = re.compile(r'\bmainWindow\.(\w+)')
_BARE_CALL = re.compile(r'(?<![\w.])([A-Za-z_]\w*)\s*\(')


@dataclass
class CatalogEntry:
    """One function or object of the script scope."""

    key: str                     # unique: 'api.imcontrol.setLaserValue'
    section: str                 # API_SECTION or HELPERS_SECTION
    path: Tuple[str, ...]        # tree folders: ('imcontrol', 'Laser')
    name: str                    # 'setLaserValue'
    callName: str                # 'api.imcontrol.setLaserValue'
    isCallable: bool
    signature: Optional[inspect.Signature]
    doc: str
    group: Optional[str] = None  # the exporting controller, without "Controller"
    examples: List[str] = field(default_factory=list)

    @property
    def signatureText(self) -> str:
        if not self.isCallable:
            return self.callName
        return f'{self.callName}{_formatSignature(self.signature)}'

    @property
    def summary(self) -> str:
        """The first sentence-ish line of the docstring."""
        for line in self.doc.splitlines():
            if line.strip():
                return line.strip()
        return ''

    def matches(self, query: str) -> bool:
        """Whether every word of ``query`` is in the name or docstring."""
        text = f'{self.callName} {self.doc}'.lower()
        return all(word in text for word in query.lower().split())

    def parameters(self) -> List[inspect.Parameter]:
        if self.signature is None:
            return []
        return [p for p in self.signature.parameters.values()
                if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD) and p.name != 'self']

    def snippet(self, values: Optional[Mapping[str, str]] = None) -> str:
        """A call to paste: each parameter by name, with ``values[name]``
        (Python source) or its default or a placeholder for its type; the
        value of a getter is assigned to a name."""
        if not self.isCallable:
            return self.callName
        values = values or {}
        arguments = []
        for parameter in self.parameters():
            value = values.get(parameter.name) or placeholder(parameter)
            if parameter.kind == parameter.POSITIONAL_ONLY:
                arguments.append(value)
            else:
                arguments.append(f'{parameter.name}={value}')
        call = f'{self.callName}({", ".join(arguments)})'
        target = resultName(self.name, self.signature)
        return f'{target} = {call}' if target else call


#: A dotted module path before a class name in a signature.
_MODULE_PATH = re.compile(r'\b(?:[A-Za-z_]\w*\.)+(?=[A-Z]\w*)')


def _formatSignature(signature: Optional[inspect.Signature]) -> str:
    """The signature as text, classes without their module path
    (``Signal``, not ``imswitch.imcommon.framework.qt.Signal``)."""
    if signature is None:
        return '(...)'
    try:
        return _MODULE_PATH.sub('', str(signature))
    except Exception:  # noqa: BLE001 - an odd annotation only costs the text
        return '(...)'


def _annotationName(annotation: Any) -> str:
    """'str', 'float', 'Optional[str]' -> the type to make a placeholder for."""
    if annotation is inspect.Parameter.empty:
        return ''
    if isinstance(annotation, str):
        text = annotation.replace(' ', '').replace('typing.', '')
        match = re.fullmatch(r'(?:Optional|Union)\[(.+)\]', text)
        if match:
            text = match.group(1).replace(',', '|')
        return _unionName([part.split('[', 1)[0].lower() for part in text.split('|')
                           if part != 'None'])
    origin = typing.get_origin(annotation)
    if origin is typing.Union or type(annotation).__name__ == 'UnionType':
        return _unionName([_annotationName(a) for a in typing.get_args(annotation)
                           if a is not type(None)])
    if origin is not None:
        return getattr(origin, '__name__', '').lower()
    return getattr(annotation, '__name__', '').lower()


def _unionName(names: List[str]) -> str:
    """One type for a union: its only member, ``float`` for ``int`` or
    ``float``, else none."""
    if len(set(names)) == 1:
        return names[0]
    if set(names) == {'int', 'float'}:
        return 'float'
    return ''


def placeholder(parameter: inspect.Parameter) -> str:
    """Python source for a parameter's value in a snippet."""
    if parameter.default is not inspect.Parameter.empty:
        return repr(parameter.default)
    return _TYPE_PLACEHOLDERS.get(_annotationName(parameter.annotation), FILL_IN)


def resultName(functionName: str, signature: Optional[inspect.Signature]) -> str:
    """The variable a snippet assigns a call's value to: ``getLaserNames``
    -> ``laserNames``; nothing for a function that returns nothing."""
    returns = signature.return_annotation if signature is not None else inspect.Signature.empty
    if returns is None or returns == 'None':
        return ''
    match = re.match(r'get([A-Z]\w*)$', functionName)
    if match:
        name = match.group(1)
        name = name[0].lower() + name[1:]
        if name.isidentifier() and not keyword.iskeyword(name):
            return name
    if returns is not inspect.Signature.empty:
        return 'result'
    return ''


def choiceKind(parameterName: str, group: Optional[str] = None) -> Optional[str]:
    """Which list of :data:`CHOICE_GETTERS` (or ``'axis'``) a parameter
    takes values from, by its name: ``laserName`` -> ``'laser'``; a bare
    ``name`` of a function of the Laser group -> ``'laser'``."""
    name = parameterName.lower()
    if name in AXIS_PARAMETERS:
        return 'axis'
    stem = re.sub(r'names?$', '', name)
    if stem in CHOICE_GETTERS:
        return stem
    if stem == '' and group and group.lower() in CHOICE_GETTERS:
        return group.lower()
    return None


class SetupValues:
    """Values parameters can take on this setup, read once each from the
    API's own getters (``api.imcontrol.getLaserNames()``)."""

    def __init__(self, api: Any):
        self._api = api
        self._cache: Dict[str, List[str]] = {}

    def _call(self, getterName: str, *args) -> List[str]:
        for _moduleName, module in members(self._api).items():
            getter = members(module).get(getterName)
            if getter is None:
                continue
            try:
                return [str(v) for v in (getter(*args) or [])]
            except Exception:  # noqa: BLE001 - a getter that fails offers nothing
                return []
        return []

    def values(self, kind: str) -> List[str]:
        if kind not in self._cache:
            if kind == 'axis':
                axes: List[str] = []
                for positioner in self.values('positioner'):
                    axes += [a for a in self._call(AXES_GETTER, positioner) if a not in axes]
                self._cache[kind] = axes
            elif kind in CHOICE_GETTERS:
                self._cache[kind] = self._call(CHOICE_GETTERS[kind])
            else:
                self._cache[kind] = []
        return self._cache[kind]

    def choicesFor(self, entry: CatalogEntry) -> Dict[str, List[str]]:
        """{parameter name: values} for the parameters of ``entry`` the
        setup can fill in."""
        choices = {}
        for parameter in entry.parameters():
            kind = choiceKind(parameter.name, entry.group)
            if kind:
                values = self.values(kind)
                if values:
                    choices[parameter.name] = values
        return choices


def _group(function: Any) -> Optional[str]:
    """The controller that exports ``function``: ``LaserController.x`` ->
    ``'Laser'``, ``ScanControllerAdvanced.x`` -> ``'Scan (Advanced)'``."""
    qualname = getattr(function, '__qualname__', '') or ''
    if '.' not in qualname:
        return None
    owner = qualname.split('.')[-2]
    if owner == '<locals>':
        return None
    base, _controller, variant = owner.partition('Controller')
    if not base:
        return owner
    return f'{base} ({variant})' if variant else base


def _signature(value: Any) -> Optional[inspect.Signature]:
    try:
        return inspect.signature(value)
    except (TypeError, ValueError):
        return None


def _doc(value: Any) -> str:
    return inspect.cleandoc(getattr(value, '__doc__', None) or '')


def _functionEntry(section, path, name, callName, value, group=None) -> CatalogEntry:
    return CatalogEntry(
        key=callName, section=section, path=path, name=name, callName=callName,
        isCallable=True, signature=_signature(value), doc=_doc(value), group=group,
    )


def buildCatalog(scope: Mapping[str, Any]) -> List[CatalogEntry]:
    """Every function of ``api``'s modules (API section) and every other
    name of the scope (helpers section), introspected now."""
    entries: List[CatalogEntry] = []
    for moduleName, module in sorted(members(scope.get('api')).items()):
        for name, function in sorted(members(module).items(), key=lambda kv: kv[0].lower()):
            if not callable(function):
                continue
            group = _group(function)
            path = (moduleName, group) if group else (moduleName,)
            entries.append(_functionEntry(API_SECTION, path, name,
                                          f'api.{moduleName}.{name}', function, group))

    for name in scopeNames(scope):
        value = scope[name]
        if name in NAMESPACE_OBJECTS or not callable(value):
            entries.append(CatalogEntry(
                key=name, section=HELPERS_SECTION, path=(OBJECTS_GROUP,), name=name,
                callName=name, isCallable=False, signature=None,
                doc=OBJECT_NOTES.get(name, f'A {type(value).__name__} object.'),
            ))
            if name != 'api':
                for member, function in sorted(members(value).items(),
                                               key=lambda kv: kv[0].lower()):
                    if callable(function):
                        entries.append(_functionEntry(HELPERS_SECTION, (name,), member,
                                                      f'{name}.{member}', function))
            continue
        entries.append(_functionEntry(HELPERS_SECTION, (FUNCTIONS_GROUP,), name, name, value))
    return entries


def exampleScripts(scriptsRoot: str) -> List[str]:
    """The example scripts under ``scriptsRoot`` (its tutorial and workflow
    folders), as paths relative to it, sorted."""
    found = []
    for folder in EXAMPLE_FOLDERS:
        top = os.path.join(scriptsRoot, folder)
        for directory, _dirs, files in os.walk(top):
            for fileName in files:
                if fileName.endswith('.py'):
                    found.append(os.path.relpath(os.path.join(directory, fileName), scriptsRoot))
    return sorted(p.replace(os.sep, '/') for p in found)


def usedNames(code: str) -> Iterable[str]:
    """The catalog keys a script's code calls."""
    for module, name in _API_CALL.findall(code):
        yield f'api.{module}.{name}'
    for name in _MAIN_WINDOW_CALL.findall(code):
        yield f'mainWindow.{name}'
    yield from _BARE_CALL.findall(code)


def attachExamples(entries: Sequence[CatalogEntry], scriptsRoot: str,
                   read: Callable[[str], str] = None) -> None:
    """Fills each entry's ``examples`` with the example scripts that call
    it (paths relative to ``scriptsRoot``)."""
    if read is None:
        def read(path):
            with open(path, encoding='utf-8', errors='replace') as file:
                return file.read()
    byKey = {entry.key: entry for entry in entries if entry.isCallable}
    for relativePath in exampleScripts(scriptsRoot):
        try:
            code = read(os.path.join(scriptsRoot, relativePath))
        except OSError:
            continue
        for key in set(usedNames(code)):
            entry = byKey.get(key)
            if entry is not None:
                entry.examples.append(relativePath)


__all__ = [
    'API_SECTION', 'CHOICE_GETTERS', 'CatalogEntry', 'FUNCTIONS_GROUP', 'HELPERS_SECTION',
    'OBJECTS_GROUP', 'SetupValues', 'attachExamples', 'buildCatalog', 'choiceKind',
    'exampleScripts', 'placeholder', 'resultName', 'usedNames',
]
