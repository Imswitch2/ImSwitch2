"""Editing a script in the Scripting editor keeps it valid Python.

QScintilla indents with tab characters unless told otherwise, so pressing
Enter (auto-indent), Tab, Backspace or Shift+Tab in one of the shipped,
space-indented scripts put tabs next to spaces: ``TabError: inconsistent use
of tabs and spaces in indentation`` on the next run. These tests drive the
real editor with key presses on every shipped script and compile the result,
and cover the other ways text comes in: loading, pasting, and running a
selection or a cell."""
import io
import tokenize
from pathlib import Path

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcommon.model import dirtools
from imswitch.imscripting.controller.basecontrollers import ImScrWidgetControllerFactory
from imswitch.imscripting.controller.CommunicationChannel import CommunicationChannel
from imswitch.imscripting.controller.ImScrMainViewController import ImScrMainViewController
from imswitch.imscripting.model import getActionsScope
from imswitch.imscripting.view.ImScrMainView import ImScrMainView

pytestmark = pytest.mark.nohardware

SHIPPED = Path(dirtools.DataFileDirs.Root) / 'user_defaults'
SCRIPTS = sorted(SHIPPED.rglob('*.py'))
#: Block openers edited per script: enough to reach nested blocks.
EDITS_PER_SCRIPT = 8


@pytest.fixture
def window(qtbot):
    channel = ModuleCommunicationChannel()
    scope = {'moduleCommChannel': channel}
    scope.update(getActionsScope(scope.copy()))
    view = ImScrMainView()
    qtbot.addWidget(view)
    factory = ImScrWidgetControllerFactory(scope, CommunicationChannel(), channel)
    controller = factory.createController(ImScrMainViewController, view)
    executor = controller.editorController.scriptExecutor
    yield view, controller, executor
    executor.shutdown(timeoutMs=4000)


def _key(qtbot, editor, key, modifier=QtCore.Qt.NoModifier):
    qtbot.keyClick(editor, key, modifier)


def _blockOpeners(code):
    """0-based lines that end a statement with ``:`` (if, for, def, ...)."""
    """(0-based line that ends a statement with ``:`` -- if, for, def, ...
    --, 0-based line the statement starts on)."""
    tokens = [t for t in tokenize.generate_tokens(io.StringIO(code).readline)
              if t.type not in (tokenize.COMMENT, tokenize.NL)]
    openers, start = [], None
    for token, after in zip(tokens, tokens[1:]):
        if start is None and token.type not in (tokenize.INDENT, tokenize.DEDENT,
                                                 tokenize.NEWLINE):
            start = token.start[0] - 1
        if token.type == tokenize.NEWLINE:
            start = None
        elif (token.type == tokenize.OP and token.string == ':'
              and after.type == tokenize.NEWLINE):
            openers.append((token.start[0] - 1, start))
    return openers


def _indent(line):
    return len(line) - len(line.lstrip(' '))


def test_the_editor_indents_with_four_spaces(qtbot, window):
    editor = window[0].editor.getCurrentInstance().scintilla
    assert not editor.indentationsUseTabs()
    assert editor.indentationWidth() == 4 and editor.tabWidth() == 4
    assert editor.tabIndents() and editor.backspaceUnindents()


@pytest.mark.parametrize('path', SCRIPTS, ids=lambda p: p.relative_to(SHIPPED).as_posix())
def test_typing_in_a_shipped_script_keeps_it_valid(qtbot, window, path):
    view, controller, _executor = window
    controller.editorController.openFile(str(path))
    instance = view.editor.getCurrentInstance()
    editor = instance.scintilla
    openers = _blockOpeners(instance.getText())
    for line, start in reversed(openers[:EDITS_PER_SCRIPT]):   # bottom up: lines stay put
        opener = editor.text(line).rstrip('\n')
        level = _indent(editor.text(start))      # a statement over several lines
        editor.setCursorPosition(line, len(opener))
        _key(qtbot, editor, QtCore.Qt.Key_Return)          # after the colon: one level in
        qtbot.keyClicks(editor, 'pass')
        _key(qtbot, editor, QtCore.Qt.Key_Return)          # keeps the level
        qtbot.keyClicks(editor, 'pass')
        body = editor.text(line + 2).rstrip('\n')
        assert _indent(body) == level + 4, body

        editor.setCursorPosition(line + 2, 0)
        _key(qtbot, editor, QtCore.Qt.Key_Tab)             # a level more ...
        assert _indent(editor.text(line + 2)) == level + 8
        editor.setCursorPosition(line + 2, level + 8)
        _key(qtbot, editor, QtCore.Qt.Key_Backspace)       # ... and back
        assert _indent(editor.text(line + 2)) == level + 4
        _key(qtbot, editor, QtCore.Qt.Key_Backtab)         # a level less ...
        _key(qtbot, editor, QtCore.Qt.Key_Tab)             # ... and back
        assert editor.text(line + 2).rstrip('\n') == body

    text = instance.getText()
    assert '\t' not in text
    compile(text, str(path), 'exec')


def test_paste_cleans_tabs_and_non_breaking_spaces_and_follows_the_cursor(qtbot, window):
    instance = window[0].editor.getCurrentInstance()
    editor = instance.scintilla
    instance.setText('for i in range(3):\n    \n')
    QtWidgets.QApplication.clipboard().setText('if i:\r\n\tprint(i)\r\nelse:\r\n\u00a0\u00a0\u00a0\u00a0pass')
    editor.setCursorPosition(1, 4)
    _key(qtbot, editor, QtCore.Qt.Key_V, QtCore.Qt.ControlModifier)
    assert instance.getText() == ('for i in range(3):\n    if i:\n        print(i)\n'
                                  '    else:\n        pass\n')


def test_a_loaded_script_with_tabs_and_crlf_is_converted_and_said_so(qtbot, window, tmp_path):
    view, controller, _executor = window
    path = tmp_path / 'tabbed.py'
    path.write_bytes(b'def f():\r\n\tif True:\r\n\t\treturn 1\r\n')
    output = []
    controller.editorController._commChannel.sigOutputAppended.connect(output.append)
    controller.editorController.openFile(str(path))
    instance = view.editor.getCurrentInstance()
    assert instance.getText() == 'def f():\n    if True:\n        return 1\n'
    assert controller.editorController.scriptStore[instance.getID()].unsaved
    assert 'indented with tabs' in ''.join(output)


def test_a_loaded_script_with_only_crlf_is_quietly_normalised(qtbot, window, tmp_path):
    view, controller, _executor = window
    path = tmp_path / 'windows.py'
    path.write_bytes(b'if True:\r\n    x = 1\r\n')
    output = []
    controller.editorController._commChannel.sigOutputAppended.connect(output.append)
    controller.editorController.openFile(str(path))
    instance = view.editor.getCurrentInstance()
    assert instance.getText() == 'if True:\n    x = 1\n'
    assert not controller.editorController.scriptStore[instance.getID()].unsaved
    assert output == []


def test_a_loaded_script_mixing_tabs_and_spaces_is_reported_not_changed(qtbot, window, tmp_path):
    view, controller, _executor = window
    path = tmp_path / 'mixed.py'
    code = 'def f():\n\treturn 1\n\ndef g():\n    return 2\n'
    path.write_text(code)
    output = []
    controller.editorController._commChannel.sigOutputAppended.connect(output.append)
    controller.editorController.openFile(str(path))
    assert view.editor.getCurrentInstance().getText() == code
    assert 'Line 2 is indented with a tab, line 5 with spaces' in ''.join(output)


def test_run_selection_from_after_the_indentation_runs_whole_lines(qtbot, window):
    view, _controller, executor = window
    instance = view.editor.getCurrentInstance()
    editor = instance.scintilla
    instance.setText('def f():\n    a = 1\n    if a:\n        b = 2\n')
    editor.setSelection(1, 4, 3, len('        b = 2'))      # starts at "a = 1"
    _key(qtbot, editor, QtCore.Qt.Key_F9)
    qtbot.waitUntil(lambda: not executor.isBusy(), timeout=5000)
    assert executor.session.namespace.get('b') == 2


def test_run_cell_dedents_an_indented_cell(qtbot, window):
    view, _controller, executor = window
    instance = view.editor.getCurrentInstance()
    instance.setText('# %% setup\nx = 1\n# %% inside a block\n    y = x + 1\n    z = y * 2\n')
    instance.setCursorLine(1)
    _key(qtbot, instance.scintilla, QtCore.Qt.Key_Return, QtCore.Qt.ControlModifier)
    qtbot.waitUntil(lambda: not executor.isBusy(), timeout=5000)
    instance.setCursorLine(3)
    _key(qtbot, instance.scintilla, QtCore.Qt.Key_Return, QtCore.Qt.ControlModifier)
    qtbot.waitUntil(lambda: not executor.isBusy(), timeout=5000)
    assert executor.session.namespace['z'] == 4


def test_a_tab_error_names_the_line_and_the_tab(qtbot, window):
    _view, _controller, executor = window
    result = executor.execute(None, 'if True:\n    a = 1\n\tb = 2\n')
    qtbot.waitUntil(lambda: not executor.isBusy(), timeout=5000)
    assert 'TabError' in result.error
    assert 'Line 3 is indented with a tab character' in result.error


@pytest.fixture
def plainEditorModule(monkeypatch):
    """``CodeEditor`` imported again as if QScintilla were not installed."""
    import importlib
    import sys

    from imswitch.imcommon.view import guitools

    name = 'imswitch.imcommon.view.guitools.CodeEditor'
    monkeypatch.setitem(sys.modules, 'PyQt5.Qsci', None)
    monkeypatch.setattr(guitools, 'CodeEditor', guitools.CodeEditor)
    monkeypatch.delitem(sys.modules, name)
    return importlib.import_module(name)


def test_the_plain_fallback_editor_indents_with_spaces_too(qtbot, plainEditorModule):
    editor = plainEditorModule.PythonCodeEditor()
    qtbot.addWidget(editor)
    editor.setText('if True:')
    editor.moveCursor(editor.textCursor().End)
    _key(qtbot, editor, QtCore.Qt.Key_Return)
    qtbot.keyClicks(editor, 'x = 1')
    _key(qtbot, editor, QtCore.Qt.Key_Return)
    _key(qtbot, editor, QtCore.Qt.Key_Tab)
    _key(qtbot, editor, QtCore.Qt.Key_Backspace)
    qtbot.keyClicks(editor, 'y = 2')
    assert editor.text() == 'if True:\n    x = 1\n    y = 2'
    _key(qtbot, editor, QtCore.Qt.Key_Backtab)
    assert editor.text() == 'if True:\n    x = 1\ny = 2'

    QtWidgets.QApplication.clipboard().setText('if y:\r\n\tz = 3')
    editor.setText('for i in ():\n    ')
    editor.moveCursor(editor.textCursor().End)
    editor.paste()
    assert editor.text() == 'for i in ():\n    if y:\n        z = 3'
