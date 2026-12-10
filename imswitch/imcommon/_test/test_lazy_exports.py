"""A lazily exported name may be a module or its class; the factories take either."""

import importlib
import sys
import textwrap
from types import SimpleNamespace

import pytest

from imswitch.imcommon.model.lazy_exports import exported_class


@pytest.fixture
def package(tmp_path, monkeypatch):
    root = tmp_path / 'lazypkg'
    root.mkdir()
    (root / '__init__.py').write_text(textwrap.dedent('''
        from importlib import import_module

        _EXPORTS = {'Thing': 'Thing', 'Other': 'others'}

        def __getattr__(name):
            try:
                module_name = _EXPORTS[name]
            except KeyError as exc:
                raise AttributeError(name) from exc
            value = getattr(import_module(f'.{module_name}', __name__), name)
            globals()[name] = value
            return value
    '''))
    (root / 'Thing.py').write_text('class Thing:\n    pass\n')
    (root / 'others.py').write_text('class Other:\n    pass\n')
    monkeypatch.syspath_prepend(str(tmp_path))
    yield 'lazypkg'
    for name in list(sys.modules):
        if name == 'lazypkg' or name.startswith('lazypkg.'):
            del sys.modules[name]


def test_a_direct_submodule_import_binds_the_module_and_exported_class_unwraps_it(package):
    module = importlib.import_module(f'{package}.Thing')
    pkg = sys.modules[package]

    assert pkg.Thing is module                      # what the import system binds, and
                                                    # what dotted-path patchers rely on
    assert exported_class(pkg.Thing) is module.Thing
    assert exported_class(pkg.Other) is pkg.Other   # resolved lazily: already the class


def test_exported_class_leaves_anything_else_alone():
    import os.path

    class Plain:
        pass

    assert exported_class(Plain) is Plain
    assert exported_class(os.path) is os.path       # no attribute of its own name
    assert exported_class(42) == 42


def test_the_widget_factory_accepts_the_module(qtbot):
    from qtpy import QtCore

    from imswitch.imcontrol.view.widgets import basewidgets
    import importlib

    # The module itself: ``import a.b.C as m`` binds whatever ``a.b.C`` is,
    # the class once something has resolved the lazy export.
    module = importlib.import_module('imswitch.imcontrol.view.widgets.LiveReconWidget')

    factory = basewidgets.WidgetFactory(SimpleNamespace())
    widget = factory.createWidget(module)
    qtbot.addWidget(widget)
    try:
        assert isinstance(widget, module.LiveReconWidget)
    finally:
        # pytest-qt only holds a weak reference. A parentless widget that is
        # merely dropped is destroyed by the garbage collector with its
        # pyqtgraph scene's view boxes first, and the next event pass asks the
        # histogram's InfiniteLines for their bounds (a segmentation fault).
        # Close it and delete it while the event loop can still settle it.
        widget.close()
        widget.deleteLater()
        qtbot.wait(0)
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def test_the_controller_factory_accepts_the_module():
    from imswitch.imcommon.controller.basecontrollers import WidgetControllerFactory
    import types

    module = types.ModuleType('fake.pkg.Ctrl')

    class Ctrl:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs

    module.Ctrl = Ctrl
    factory = WidgetControllerFactory(moduleCommChannel=None)

    controller = factory.createController(module, widget='w')

    assert isinstance(controller, Ctrl) and controller.kwargs['widget'] == 'w'


def test_nothing_imports_a_lazily_exported_class_through_its_module_path():
    """``imswitch.imcommon.controller`` exports classes that live in modules of
    the same name (``ModuleCommunicationChannel`` ...). Importing such a module
    by its path binds the *module* on the package, and every later
    ``from imswitch.imcommon.controller import ModuleCommunicationChannel``
    then gets the module: "'module' object is not callable", in whichever
    code runs next -- which depended on the order tests ran in."""
    import re
    from pathlib import Path
    import imswitch
    from imswitch.imcommon import controller

    sameNamed = [name for name, (module, attr) in controller._EXPORTS.items() if module == attr]
    assert 'ModuleCommunicationChannel' in sameNamed
    pattern = re.compile(
        r'imswitch\\.imcommon\\.controller\\.(' + '|'.join(sameNamed) + r')\\b(?!\\.)'
        r'|from \\.(' + '|'.join(sameNamed) + r') import')
    root = Path(imswitch.__file__).parent
    offenders = []
    for path in root.rglob('*.py'):
        if path.name == 'test_lazy_exports.py':
            continue
        inPackage = path.parent == root / 'imcommon' / 'controller'
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            match = pattern.search(line)
            if match and (match.group(1) or inPackage):
                offenders.append(f'{path.relative_to(root)}:{number}: {line.strip()}')
    assert offenders == []
