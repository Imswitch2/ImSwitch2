"""Generate the scripting API reference pages in ``docs/api``.

Reads the ``@APIExport`` markers straight from the classes, so no GUI, setup
file or hardware is needed:

* ``api.imcontrol.rst`` — every method any ImControl controller exports, with
  the widget that provides it.  A running ``api.imcontrol`` holds the methods
  of the widgets its setup loads (plus the ones that are always there), so the
  page lists the union and says which widget each one needs.
* ``_actions.rst`` — the global helper functions of the scripting scope.
* ``mainWindow.rst`` — the ``mainWindow`` object.

Run from the repository root::

    HOME=$(mktemp -d) python tools/generateapidocs.py

after adding, removing or re-documenting an exported method, and commit the
result. ``--check`` writes nothing and fails when a page is stale or when an
exported method has no docstring; imscripting/_test/test_scripting_api_docs.py
runs it.

(Importing ImSwitch2 syncs the user folder in ``HOME``; a throwaway one keeps
the run from touching your own ``ImSwitchConfig``.)
"""

import importlib
import inspect
import os
import sys
import types
import typing

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from imswitch.imcommon.controller import MultiModuleWindowController  # noqa: E402
from imswitch.imscripting.model.actions import _Actions  # noqa: E402

docsDir = os.path.join(os.path.dirname(os.path.realpath(__file__)), '../docs')
apiDocsDir = os.path.join(docsDir, 'api')

#: Objects ImConMainController always adds to the API, whatever the setup loads.
_ALWAYS_LOADED = {
    'CommunicationChannel': 'imswitch.imcontrol.controller.CommunicationChannel',
    'SetupModeController': 'imswitch.imcontrol.controller.SetupModeController',
    'WorkflowFacadeController': 'imswitch.imcontrol.controller.controllers.WorkflowFacadeController',
    'ReplayController': 'imswitch.imcontrol.controller.controllers.ReplayController',
    'CalibrationsController': 'imswitch.imcontrol.controller.controllers.CalibrationsController',
    'CalibrationRunController': 'imswitch.imcontrol.controller.controllers.CalibrationRunController',
    'PlacementController': 'imswitch.imcontrol.controller.controllers.PlacementController',
}


def _indent(text, spaces):
    return '\n'.join(f'{" " * spaces}{line}' if line.strip() else ''
                     for line in text.splitlines())


def _rst(docstring):
    """A docstring as reStructuredText.

    Many controller docstrings are Google style (``Args:``, ``Returns:``),
    which only reads as RST after napoleon's conversion, the same one
    ``sphinx.ext.napoleon`` applies to autodoc pages.
    """
    try:
        from sphinx.ext.napoleon import Config
        from sphinx.ext.napoleon.docstring import GoogleDocstring
    except ImportError:
        # Without the conversion the pages come out different, so a run
        # without Sphinx would rewrite them, or fail --check, for nothing.
        sys.exit('tools/generateapidocs.py needs Sphinx: pip install "sphinx>=7,<9"')
    return str(GoogleDocstring(docstring, Config(napoleon_use_param=True, napoleon_use_rtype=True)))


def _signature(func):
    """The signature a script calls, without ``self``."""
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return '(...)'
    parameters = [p.replace(annotation=_Shown(p.annotation))
                  for name, p in signature.parameters.items() if name != 'self']
    return str(signature.replace(parameters=parameters,
                                 return_annotation=_Shown(signature.return_annotation)))


class _Shown:
    """An annotation as the pages show it, the same on every Python.

    ``inspect`` prints ``Optional[float]`` on 3.10 but ``float | None`` from
    3.14 on, so pages generated on a newer Python would fail CI's --check.
    Unions are spelled the 3.10 way here; everything else as ``inspect`` does.
    """

    def __new__(cls, annotation):
        if annotation is inspect.Parameter.empty:
            return annotation
        shown = super().__new__(cls)
        shown.text = _annotation(annotation)
        return shown

    def __repr__(self):
        return self.text


def _isUnion(annotation):
    origin = typing.get_origin(annotation)
    return origin is typing.Union or origin is getattr(types, 'UnionType', None)


def _hasUnion(annotation):
    return _isUnion(annotation) or any(
        _hasUnion(arg) for arg in typing.get_args(annotation)
        if not isinstance(arg, (list, str, int, bool)))


def _annotation(annotation):
    if isinstance(annotation, list):                  # Callable's parameters
        return '[' + ', '.join(_annotation(a) for a in annotation) + ']'
    if not _hasUnion(annotation):
        return inspect.formatannotation(annotation)
    args = typing.get_args(annotation)
    if _isUnion(annotation):
        others = [a for a in args if a is not type(None)]
        if len(others) == 1 and len(args) == 2:
            return f'Optional[{_annotation(others[0])}]'
        return 'Union[' + ', '.join(
            'NoneType' if a is type(None) else _annotation(a) for a in args) + ']'
    name = getattr(annotation, '_name', None) or typing.get_origin(annotation).__name__
    return f'{name}[' + ', '.join(_annotation(a) for a in args) + ']'


def _exported(cls):
    """(name, function) of every API-exported method on ``cls``, inherited too."""
    for name in dir(cls):
        if name.startswith('_'):
            continue
        member = getattr(cls, name, None)
        if callable(member) and getattr(member, '_APIExport', False):
            yield name, member


def _providerName(cls):
    name = cls.__name__
    return name[:-len('Controller')] if name.endswith('Controller') else name


def _imcontrolExports():
    """name -> (function, providers).

    A provider is the widget key a controller is loaded for (``Laser``,
    ``ScanAdvanced`` for the Advanced scan widget), or ``None`` for the
    objects that are always loaded. The controllers are the ones ImControl can
    load: the ``controllers`` package lists them, and ImConMainController
    loads ``<key>Controller`` (``ScanController<type>`` for the scan widget).
    """
    from imswitch.imcontrol.controller import controllers

    classes = {}
    for className in controllers._CONTROLLER_MODULES:
        if className in _ALWAYS_LOADED:
            continue
        if className.startswith('ScanController'):
            provider = 'Scan' + className[len('ScanController'):]
        else:
            provider = className[:-len('Controller')]
        classes[getattr(controllers, className)] = provider
    for className, moduleName in _ALWAYS_LOADED.items():
        classes[getattr(importlib.import_module(moduleName), className)] = None

    exports = {}
    for cls, provider in classes.items():
        for name, func in _exported(cls):
            entry = exports.setdefault(name, [func, set()])
            entry[1].add(provider)
    return exports


def _scanWidgets(providers):
    return {p for p in providers if p and p.startswith('Scan')}


def _availability(providers):
    if None in providers:
        return 'Always available.'
    widgets = sorted(providers - _scanWidgets(providers))
    scans = sorted(_scanWidgets(providers))
    parts = []
    if widgets:
        parts.append(' or '.join(f'*{w}*' for w in widgets))
    if scans:
        kinds = ', '.join(s[len('Scan'):] or 'Base' for s in scans)
        parts.append(f'the *Scan* widget ({kinds})')
    return 'Needs ' + ' or '.join(parts) + ' in ``availableWidgets``.'


def renderImcontrol():
    """The text of api.imcontrol.rst, and the number of methods on it."""
    exports = _imcontrolExports()
    title = 'api.imcontrol'
    lines = ['*' * len(title), title, '*' * len(title), '',
             '.. This page is generated by tools/generateapidocs.py; edit the',
             '   docstrings in the controllers, not this file.', '',
             f'.. class:: {title}', '',
             '   These functions are available in the ``api.imcontrol`` object of a',
             '   script.  Which ones a session has depends on the widgets its setup',
             '   file loads; each entry says what it needs.  Calling one the setup',
             '   does not provide raises ``AttributeError`` with that explanation.', '']
    for name in sorted(exports, key=str.lower):
        func, providers = exports[name]
        lines.append(f'   .. method:: {name}{_signature(func)}')
        lines.append('')
        doc = inspect.getdoc(func)
        if doc:
            lines.append(_indent(_rst(doc).rstrip(), 6))
            lines.append('')
        lines.append(_indent(_availability(providers), 6))
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n', len(exports)


def undocumentedExports():
    """The exported names a script can call that have no docstring."""
    names = [name for name, (func, _p) in _imcontrolExports().items()
             if not (inspect.getdoc(func) or '').strip()]
    names += [f'{name} (helper)' for name, func in _exported(_Actions)
              if not (inspect.getdoc(func) or '').strip()]
    return sorted(names)


def renderDocs(cls, isClass=True, displayName=None):
    def fixIndent(docstring, indent):
        # inspect.cleandoc keeps the docstring's own relative indentation,
        # which its literal blocks (``::``) need; napoleon renders Args:.
        return _indent(_rst(inspect.cleandoc(docstring)).rstrip(), indent)

    rst = ''
    indent = 0

    if not displayName:
        displayName = cls.__name__

    # Title
    title = displayName
    rst += f'{"*" * len(title)}\n'
    rst += f'{title}\n'
    rst += f'{"*" * len(title)}\n'
    rst += '\n'

    # Class
    if isClass:
        rst += f'.. class:: {displayName}\n'
        indent += 3
        if cls.__doc__:
            rst += '\n'
            rst += f'{fixIndent(cls.__doc__, indent)}\n'
        rst += '\n'

    # Attributes
    for attrName in dir(cls):
        if attrName.startswith('_'):
            continue  # Skip private members

        attr = getattr(cls, attrName)
        if callable(attr):
            # Method
            rst += f'{" " * indent}.. method:: {attr.__name__}{_signature(attr)}\n'
            indent += 3
            if attr.__doc__:
                rst += '\n'
                rst += f'{fixIndent(attr.__doc__, indent)}\n'
            rst += '\n'
            indent -= 3

    # End class
    if isClass:
        indent -= 3

    return rst


def renderPages():
    """{file name in docs/api: its text}."""
    pages = {}
    pages['api.imcontrol.rst'], _count = renderImcontrol()

    # Global-level functions
    class _actions:
        """ These functions are available at the global level. """
        pass

    for subObjName in dir(_Actions):
        subObj = getattr(_Actions, subObjName)
        if hasattr(subObj, '_APIExport') and subObj._APIExport:
            setattr(_actions, subObjName, subObj)

    pages['_actions.rst'] = renderDocs(_actions, isClass=False,
                                       displayName='Global-level functions')

    # mainWindow
    class mainWindow:
        """ These functions are available in the mainWindow object. """
        pass

    for subObjName in dir(MultiModuleWindowController):
        subObj = getattr(MultiModuleWindowController, subObjName)
        if hasattr(subObj, '_APIExport') and subObj._APIExport:
            setattr(mainWindow, subObjName, subObj)

    pages['mainWindow.rst'] = renderDocs(mainWindow)
    return pages


def main(argv):
    pages = renderPages()
    if '--check' in argv:
        problems = [f'docs/api/{name} is stale' for name, text in pages.items()
                    if _read(os.path.join(apiDocsDir, name)) != text]
        problems += [f'{name} is exported without a docstring'
                     for name in undocumentedExports()]
        if problems:
            sys.exit('\n'.join(problems)
                     + '\nWrite the docstrings, then run python tools/generateapidocs.py')
        print('docs/api is current')
        return
    os.makedirs(apiDocsDir, exist_ok=True)
    for name, text in pages.items():
        with open(os.path.join(apiDocsDir, name), 'w', encoding='utf-8') as file:
            file.write(text)
    print(f'api.imcontrol.rst: {pages["api.imcontrol.rst"].count(".. method::")} methods')


def _read(path):
    try:
        with open(path, encoding='utf-8') as file:
            return file.read()
    except FileNotFoundError:
        return None


if __name__ == '__main__':
    main(sys.argv[1:])


# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
