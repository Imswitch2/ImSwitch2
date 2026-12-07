"""The editor colours Python and the names of the scripting API, read from
the live ``api`` object: a misspelled API name stays uncoloured."""
import pytest
from qtpy import QtGui

from imswitch.imcommon.view.guitools import CodeEditor
from imswitch.imscripting._test.unit.fakeapi import fakeScope
from imswitch.imscripting.controller.basecontrollers import ImScrWidgetControllerFactory
from imswitch.imscripting.controller.CommunicationChannel import CommunicationChannel
from imswitch.imscripting.controller.ImScrMainViewController import ImScrMainViewController
from imswitch.imscripting.model.scriptnames import completionTree, highlightNames
from imswitch.imscripting.view.ImScrMainView import ImScrMainView

pytestmark = pytest.mark.nohardware

Lexer = CodeEditor.Qsci.QsciLexerPython


@pytest.fixture
def window(qtbot):
    scope = fakeScope()
    view = ImScrMainView()
    qtbot.addWidget(view)
    factory = ImScrWidgetControllerFactory(scope, CommunicationChannel(), scope['moduleCommChannel'])
    controller = factory.createController(ImScrMainViewController, view)
    yield view, controller
    controller.editorController.scriptExecutor.shutdown(timeoutMs=4000)


def test_the_names_come_from_the_live_scope():
    scope = fakeScope()
    tree = completionTree(scope)
    assert tree['api'] == ['imcontrol']
    assert 'setLaserValue' in tree['api.imcontrol'] and 'movePositioner' in tree['api.imcontrol']
    assert {'api', 'getLogger', 'importScript', 'getScriptDirPath', 'mainWindow'} <= set(tree[''])
    assert tree['mainWindow'] == ['setCurrentModule']
    names = highlightNames(scope)
    assert {'api', 'imcontrol', 'setLaserValue', 'getLogger', 'setCurrentModule'} <= names
    assert 'setLaserValu' not in names


def _style(editor, line, column):
    return editor.styleAt(line, column)


def test_api_names_are_coloured_and_typos_are_not(qtbot, window):
    view, _controller = window
    instance = view.editor.getCurrentInstance()
    editor = instance.scintilla
    instance.setText(
        "api.imcontrol.setLaserValue('488', 10.0)\n"      # 0
        "api.imcontrol.setLaserValu('488', 10.0)\n"       # 1: a typo
        "logger = getLogger()  # a comment\n"             # 2
        "for i in range(3):\n"                            # 3
    )
    highlighted = Lexer.HighlightedIdentifier
    assert _style(editor, 0, 0) == highlighted                         # api
    assert _style(editor, 0, len('api.')) == highlighted               # imcontrol
    assert _style(editor, 0, len('api.imcontrol.')) == highlighted     # setLaserValue
    assert _style(editor, 1, len('api.imcontrol.')) == Lexer.Identifier
    assert _style(editor, 0, len("api.imcontrol.setLaserValue(")) == Lexer.SingleQuotedString
    assert _style(editor, 0, len("api.imcontrol.setLaserValue('488', ")) == Lexer.Number
    assert _style(editor, 2, len('logger = ')) == highlighted          # getLogger
    assert _style(editor, 2, len('logger = getLogger()  ')) == Lexer.Comment
    assert _style(editor, 3, 0) == Lexer.Keyword                       # for


def test_a_new_tab_gets_the_names_too(qtbot, window):
    view, controller = window
    controller.editorController.newFile()
    editor = view.editor.getCurrentInstance().scintilla
    assert 'setLaserValue' in editor.highlightedNames().split()


def test_colours_follow_a_dark_or_light_theme(qtbot):
    editor = CodeEditor.PythonCodeEditor()
    qtbot.addWidget(editor)
    editor.applyTheme(True)
    dark = editor.lexer().paper(Lexer.Default)
    assert dark.lightness() < 128
    assert editor.lexer().color(Lexer.Default).lightness() > 128          # light text on it
    editor.applyTheme(False)
    assert editor.lexer().paper(Lexer.Default).lightness() > 128
    assert editor.lexer().color(Lexer.HighlightedIdentifier) == QtGui.QColor(
        CodeEditor.LIGHT_COLOURS['imswitch'])
