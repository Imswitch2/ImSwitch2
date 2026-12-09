"""Shortcuts keep working while one of the module's floating windows has focus."""
from unittest.mock import Mock

import pytest
from qtpy import QtCore, QtGui, QtTest, QtWidgets

from imswitch.imcommon.controller.ShortcutManager import ShortcutManager
from imswitch.imcommon.model.shortcut import ShortcutScope


class _FakeArea(QtWidgets.QWidget):
    """Stands in for the pyqtgraph DockArea a floating window is a part of."""

    def __init__(self, home=None):
        super().__init__()
        self.home = home


class _FakeTempAreaWindow(QtWidgets.QWidget):
    """Parentless top-level like pyqtgraph's TempAreaWindow."""

    def __init__(self, area):
        super().__init__()
        self.dockarea = area


def _module(qtbot, name, key='Ctrl+Right', scope=ShortcutScope.Application):
    window = QtWidgets.QMainWindow()
    window.setCentralWidget(_FakeArea())
    window.dockArea = window.centralWidget()
    menu = window.menuBar().addMenu('&Shortcuts')
    qtbot.addWidget(window)
    window.show()
    callback = Mock()
    manager = ShortcutManager()
    manager.registerAction(f'{name}.jog', 'Jog', callback, key, scope=scope)
    manager.computeEffectiveBindings()
    manager.build(menu, window)
    return window, manager, callback


def _float(qtbot, window):
    floating = _FakeTempAreaWindow(_FakeArea(home=window.dockArea))
    qtbot.addWidget(floating)
    floating.show()
    return floating


def _activate(qtbot, widget):
    widget.activateWindow()
    widget.raise_()
    QtWidgets.QApplication.setActiveWindow(widget)
    qtbot.waitUntil(lambda: QtWidgets.QApplication.activeWindow() is widget, timeout=2000)


def _press(widget, key=QtCore.Qt.Key_Right, mod=QtCore.Qt.ControlModifier):
    QtTest.QTest.keyClick(widget, key, mod)


@pytest.mark.parametrize('scope', [ShortcutScope.Application, ShortcutScope.Window])
def test_floating_window_is_recognised_and_fires(qtbot, scope):
    window, manager, callback = _module(qtbot, 'a', scope=scope)
    floating = _float(qtbot, window)
    assert manager._isOwnFloatingWindow(floating)
    manager._syncFloatingWindows()
    try:
        _activate(qtbot, floating)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(floating)
    callback.assert_called_once()


def test_still_fires_from_main_window(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    _float(qtbot, window)
    try:
        _activate(qtbot, window)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(window)
    callback.assert_called_once()


def test_floated_after_build_is_picked_up_on_focus(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    floating = _float(qtbot, window)  # created after build()
    try:
        _activate(qtbot, floating)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    manager._syncFloatingWindows()  # what the focus-window hook runs
    _press(floating)
    callback.assert_called_once()


def test_other_module_and_unrelated_windows_do_not_fire(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    other, otherManager, otherCallback = _module(qtbot, 'b')
    otherFloating = _float(qtbot, other)
    unrelated = QtWidgets.QWidget()
    qtbot.addWidget(unrelated)
    unrelated.show()
    for w in (otherFloating, unrelated):
        assert not manager._isOwnFloatingWindow(w)
    manager._syncFloatingWindows()
    assert not any(a.property('imswitchFloatingWindows') and a in otherFloating.actions()
                   for a in manager._qtObjects['a.jog'])
    # The other module's windows must not carry this module's actions, and the
    # main window itself is not treated as a floating window.
    assert not manager._isOwnFloatingWindow(window)
    try:
        _activate(qtbot, unrelated)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(unrelated)
    callback.assert_not_called()


def test_modal_dialog_blocks_shortcut(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    floating = _float(qtbot, window)
    manager._syncFloatingWindows()
    dialog = QtWidgets.QDialog(floating)
    dialog.setModal(True)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        _activate(qtbot, dialog)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(dialog)
    callback.assert_not_called()


def test_hidden_module_bindings_stay_disabled_in_floating_window(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    floating = _float(qtbot, window)
    manager._syncFloatingWindows()
    manager.setBindingsEnabled(False)
    try:
        _activate(qtbot, floating)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(floating)
    callback.assert_not_called()


def test_rebuild_rebinds_floating_windows(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    floating = _float(qtbot, window)
    manager.build(window.menuBar().actions()[0].menu(), window)
    assert any(a in floating.actions() for a in manager._qtObjects['a.jog'])


def _snapshot(widget):
    return list(widget.actions())


def test_menus_popups_and_dialogs_never_receive_actions(qtbot):
    window, manager, callback = _module(qtbot, 'a')
    toolbar = window.addToolBar('tools')
    button = QtWidgets.QToolButton()
    toolbar.addWidget(button)
    buttonMenu = QtWidgets.QMenu(button)
    button.setMenu(buttonMenu)
    context = QtWidgets.QMenu(window)
    popup = QtWidgets.QWidget(window, QtCore.Qt.Popup)
    tip = QtWidgets.QWidget(window, QtCore.Qt.ToolTip)
    dialog = QtWidgets.QDialog(window)
    combo = QtWidgets.QComboBox(window)
    combo.addItems(['x', 'y'])
    shortcutsMenu = window.menuBar().actions()[0].menu()
    before = {w: _snapshot(w) for w in
              (buttonMenu, context, popup, tip, dialog, toolbar, window.menuBar(), shortcutsMenu)}
    for w in (buttonMenu, context, popup, tip, dialog):
        w.show()
        assert not manager._isOwnFloatingWindow(w)
    manager._syncFloatingWindows()
    manager._syncFloatingWindows()
    QtWidgets.QApplication.instance().focusWindowChanged.emit(None)
    for w, acts in before.items():
        assert _snapshot(w) == acts
    # The module's Shortcuts menu lists each action once.
    assert [a for a in shortcutsMenu.actions() if a.text() == 'Jog'] == manager._qtObjects['a.jog']


def test_sync_is_idempotent_on_real_pyqtgraph_dockarea(qtbot):
    from pyqtgraph.dockarea import Dock, DockArea
    window = QtWidgets.QMainWindow()
    area = DockArea()
    window.setCentralWidget(area)
    menu = window.menuBar().addMenu('&Shortcuts')
    qtbot.addWidget(window)
    window.show()
    callback = Mock()
    manager = ShortcutManager()
    manager.registerAction('a.jog', 'Jog', callback, 'Ctrl+Right')
    manager.computeEffectiveBindings()
    manager.build(menu, window)
    dock = Dock('Image')
    area.addDock(dock)
    dock.float()
    floating = dock.area.window()
    assert floating is not window and hasattr(floating, 'dockarea')
    assert manager._isOwnFloatingWindow(floating)
    manager._syncFloatingWindows()
    manager._syncFloatingWindows()
    mine = manager._qtObjects['a.jog']
    assert [a for a in floating.actions() if a in mine] == mine
    try:
        _activate(qtbot, floating)
    except Exception:
        pytest.skip('window activation unsupported by this platform plugin')
    _press(floating)
    callback.assert_called_once()
    assert not manager._isOwnFloatingWindow(window)
    floating.close()
