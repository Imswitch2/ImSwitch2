"""The API browser of the Scripting window lists what the live ``api``
offers, shows how to call a function with values of this setup, inserts
the call into the editor and opens the tutorials that use it; the editor
completes ``api.`` from the same data."""
import inspect
import os
import typing

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imscripting._test.unit.fakeapi import fakeScope
from imswitch.imscripting.controller.basecontrollers import ImScrWidgetControllerFactory
from imswitch.imscripting.controller.CommunicationChannel import CommunicationChannel
from imswitch.imscripting.controller.ImScrMainViewController import ImScrMainViewController
from imswitch.imscripting.model.apicatalog import (
    CatalogEntry, buildCatalog, choiceKind, placeholder, resultName, usedNames,
)
from imswitch.imscripting.view.ImScrMainView import ImScrMainView

pytestmark = pytest.mark.nohardware


@pytest.fixture
def window(qtbot):
    scope = fakeScope()
    view = ImScrMainView()
    qtbot.addWidget(view)
    factory = ImScrWidgetControllerFactory(scope, CommunicationChannel(), scope['moduleCommChannel'])
    controller = factory.createController(ImScrMainViewController, view)
    yield view, controller
    controller.editorController.scriptExecutor.shutdown(timeoutMs=4000)


# The catalog (no Qt)

def test_the_catalog_groups_api_functions_by_the_controller_that_exports_them(qapp):
    entries = {e.key: e for e in buildCatalog(fakeScope())}
    laser = entries['api.imcontrol.setLaserValue']
    assert laser.path == ('imcontrol', 'Laser') and laser.section == 'api'
    assert laser.signatureText == 'api.imcontrol.setLaserValue(laserName: str, value: float) -> None'
    assert laser.doc.startswith('Sets the value of the specified laser')
    assert entries['api.imcontrol.movePositioner'].path == ('imcontrol', 'Positioner')
    helpers = {k for k, e in entries.items() if e.section == 'helpers'}
    assert {'getLogger', 'importScript', 'getScriptDirPath', 'mainWindow',
            'mainWindow.setCurrentModule', 'api', 'waitUntil'} <= helpers
    assert entries['getLogger'].path == ('Functions',)
    assert entries['api'].path == ('Objects',) and not entries['api'].isCallable


def test_search_matches_names_and_docstrings(qapp):
    entries = {e.key: e for e in buildCatalog(fakeScope())}
    assert entries['api.imcontrol.movePositioner'].matches('micrometers')
    assert entries['api.imcontrol.movePositioner'].matches('MOVE positioner')
    assert not entries['api.imcontrol.setLaserValue'].matches('micrometers')


def test_snippets_name_every_parameter_with_a_sensible_value(qapp):
    entries = {e.key: e for e in buildCatalog(fakeScope())}
    assert entries['api.imcontrol.setLaserValue'].snippet({'laserName': "'488'"}) == \
        "api.imcontrol.setLaserValue(laserName='488', value=0.0)"
    assert entries['api.imcontrol.snapImage'].snippet() == \
        'api.imcontrol.snapImage(output=False, toLiveView=False)'
    assert entries['api.imcontrol.getLaserNames'].snippet() == \
        'laserNames = api.imcontrol.getLaserNames()'
    assert entries['api.imcontrol.undocumentedCall'].snippet() == \
        "api.imcontrol.undocumentedCall(count=0, label='x')"
    assert entries['getLogger'].snippet() == 'logger = getLogger()'
    for entry in entries.values():
        compile(entry.snippet(), entry.key, 'exec')                  # all valid Python


@pytest.mark.parametrize('annotation, expected', [
    (str, "'...'"), (float, '0.0'), (int, '0'), (bool, 'False'),
    ('Optional[str]', "'...'"), ('dict', '{}'), (inspect.Parameter.empty, '...'),
    (typing.Union[int, float], '0.0'), ('Union[int, float]', '0.0'), ('str | None', "'...'"),
    (typing.Optional[typing.List[str]], '[]'), (typing.Union[str, int], '...'),
])
def test_placeholders_follow_the_annotation(annotation, expected):
    parameter = inspect.Parameter('x', inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                  annotation=annotation)
    assert placeholder(parameter) == expected


def test_parameters_the_setup_can_fill_in_are_known_by_name():
    assert choiceKind('laserName') == 'laser'
    assert choiceKind('detectorName') == 'detector'
    assert choiceKind('positionerName') == 'positioner'
    assert choiceKind('axis') == 'axis'
    assert choiceKind('name', 'Rotator') == 'rotator'
    assert choiceKind('value') is None
    assert resultName('getDetectorNames', inspect.Signature()) == 'detectorNames'
    assert resultName('setLaserValue', inspect.Signature(return_annotation=None)) == ''


def test_example_scripts_are_found_by_what_they_call():
    code = "x = api.imcontrol.getLaserNames()\nlog = getLogger()\nmainWindow.setCurrentModule('a')"
    assert {'api.imcontrol.getLaserNames', 'getLogger', 'mainWindow.setCurrentModule'} <= \
        set(usedNames(code))


def test_an_entry_without_signature_still_makes_a_snippet():
    entry = CatalogEntry(key='f', section='helpers', path=('Functions',), name='f',
                         callName='f', isCallable=True, signature=None, doc='')
    assert entry.snippet() == 'f()' and entry.signatureText == 'f(...)'


# The panel

def _apiBrowser(view):
    return view.apiBrowser


def test_the_panel_lists_the_live_api_and_filters_it(qtbot, window):
    view, _controller = window
    browser = _apiBrowser(view)
    assert view.isApiBrowserVisible()
    keys = browser.visibleKeys('api')
    assert 'api.imcontrol.setLaserValue' in keys and 'api.imcontrol.movePositioner' in keys
    browser.searchEdit.setText('micrometers')
    assert browser.visibleKeys('api') == ['api.imcontrol.movePositioner']
    browser.searchEdit.setText('')
    assert 'getLogger' in browser.visibleKeys('helpers')


def test_selecting_a_function_offers_this_setups_values(qtbot, window):
    view, _controller = window
    browser = _apiBrowser(view)
    assert browser.selectKey('api.imcontrol.movePositioner')
    assert 'micrometers' in browser.docBrowser.toPlainText()
    assert browser.snippet() == "api.imcontrol.movePositioner(positionerName='Stage', axis='X', dist=0.0)"
    axisBox = browser.choiceBox('axis')
    assert [axisBox.itemText(i) for i in range(axisBox.count())] == ["'X'", "'Y'"]
    axisBox.setCurrentIndex(1)
    assert browser.snippet() == "api.imcontrol.movePositioner(positionerName='Stage', axis='Y', dist=0.0)"

    browser.selectKey('api.imcontrol.setLaserValue')
    assert [browser.choiceBox('laserName').itemText(i) for i in range(2)] == ["'488'", "'640'"]


def test_insert_puts_the_call_at_the_cursor_with_its_indentation(qtbot, window):
    view, _controller = window
    browser = _apiBrowser(view)
    instance = view.editor.getCurrentInstance()
    instance.setText('for i in range(3):\n    \n')
    instance.scintilla.setCursorPosition(1, 4)
    browser.selectKey('api.imcontrol.setLaserValue')
    qtbot.mouseClick(browser.insertButton, QtCore.Qt.LeftButton)
    assert instance.getText() == ("for i in range(3):\n"
                                  "    api.imcontrol.setLaserValue(laserName='488', value=0.0)\n")
    compile(instance.getText(), 'inserted', 'exec')

    browser.copySnippet()
    assert QtWidgets.QApplication.clipboard().text() == browser.snippet()


def test_double_click_inserts(qtbot, window):
    view, _controller = window
    browser = _apiBrowser(view)
    instance = view.editor.getCurrentInstance()
    instance.setText('')
    browser.selectKey('getLogger')
    item = browser.helpersTree.currentItem()
    browser.helpersTree.itemDoubleClicked.emit(item, 0)
    assert instance.getText() == 'logger = getLogger()'


def test_used_in_links_open_the_tutorial(qtbot, window):
    view, controller = window
    browser = _apiBrowser(view)
    browser.selectKey('api.imcontrol.movePositioner')
    examples = controller.apiBrowserController.entry('api.imcontrol.movePositioner').examples
    assert any(path.startswith('tutorial/basic/') for path in examples)
    assert 'Used in:' in browser.docBrowser.toPlainText()
    browser._onLinkClicked(QtCore.QUrl('example:0'))
    opened = view.editor.tabText(view.editor.currentIndex())
    assert opened == os.path.basename(examples[0])


def test_the_panel_can_be_closed_and_opened_again(qtbot, window):
    view, _controller = window
    view.apiBrowserDock.close()
    assert not view.isApiBrowserVisible() and not view.apiBrowserAction.isChecked()
    view.apiBrowserAction.setChecked(True)
    assert view.isApiBrowserVisible()
    assert view.apiBrowser.parent() is not None


# Completion in the editor

def test_typing_api_dot_offers_the_modules_and_their_functions(qtbot, window):
    view, _controller = window
    editor = view.editor.getCurrentInstance().scintilla
    editor.setText('')
    editor.setFocus()
    qtbot.keyClicks(editor, 'api.')
    assert editor.isListActive()
    qtbot.keyClick(editor, QtCore.Qt.Key_Return)                 # the only module
    assert editor.text() == 'api.imcontrol'
    qtbot.keyClicks(editor, '.setLaserV')
    assert editor.isListActive()
    qtbot.keyClick(editor, QtCore.Qt.Key_Return)
    assert editor.text() == 'api.imcontrol.setLaserValue'


def test_ctrl_space_completes_global_names(qtbot, window):
    view, _controller = window
    editor = view.editor.getCurrentInstance().scintilla
    editor.setText('getScr')
    editor.setCursorPosition(0, len('getScr'))
    qtbot.keyClick(editor, QtCore.Qt.Key_Space, QtCore.Qt.ControlModifier)
    assert editor.isListActive()
    qtbot.keyClick(editor, QtCore.Qt.Key_Return)
    assert editor.text() == 'getScriptDirPath'
    qtbot.keyClick(editor, QtCore.Qt.Key_Return)                 # Enter works again
    assert editor.text() == 'getScriptDirPath\n'
