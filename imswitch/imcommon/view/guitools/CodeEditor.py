"""A Python code editor shared by ImScripting and ImProcess.

``PythonCodeEditor`` is QScintilla with the Python lexer (line numbers,
indentation guides, auto-indent, syntax colours) when QScintilla is
installed, and a plain monospaced text box otherwise. Both expose ``text()``,
``setText()``, ``selectedText()`` and ``textChanged``, and the line-based
helpers ``cursorLine()``, ``selectionFirstLine()`` and ``setCursorLine()``
(0-based lines), which is all a caller needs.

Both indent the PEP 8 way, four spaces and never a tab (see
:mod:`imswitch.imcommon.model.sourcetext`): Tab inserts spaces, Shift+Tab and
Backspace in the indentation take a level away, Enter keeps the indentation
and adds a level after a line ending in ``:``, and pasted text has its tabs,
non-breaking spaces and Windows line ends cleaned and keeps its relative
indentation. ``setHighlightedNames()`` colours extra names (ImScripting gives
it the names of the scripting API), and ``setCompletions()`` offers a list
after ``prefix.`` (QScintilla only).
"""

import re
from typing import Iterable, Mapping, Sequence

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model.sourcetext import (
    INDENT_WIDTH, MAX_STATEMENT_LINES, cleanPastedText, leadingWhitespace, nextLineIndent,
    normalizeNewlines, reindentBlock,
)

try:
    # ``import a.b as c`` rather than ``from a import b``: only the former
    # honours ``sys.modules["PyQt5.Qsci"] = None`` once the module has been
    # imported elsewhere, which is how a missing QScintilla is simulated.
    import PyQt5.Qsci as Qsci
except ImportError:
    Qsci = None

#: Whether the editor below is the QScintilla one.
QSCI_AVAILABLE = Qsci is not None

#: Point size of the editor font.
FONT_POINT_SIZE = 11

#: A window colour darker than this lightness (0-255) means a dark theme.
_DARK_LIGHTNESS_LIMIT = 128

#: Colours by role, for a dark and a light background.
DARK_COLOURS = {
    'paper': '#19232D', 'default': '#DFE1E2', 'comment': '#8A9BA8',
    'keyword': '#C792EA', 'string': '#C3E88D', 'number': '#F78C6C',
    'definition': '#82AAFF', 'decorator': '#FFCB6B', 'operator': '#89DDFF',
    'imswitch': '#4DD0E1', 'unclosed': '#FF5370',
    'margin': '#202B36', 'marginText': '#7F8C98', 'caret': '#FFFFFF',
    'selection': '#2F4A63', 'guide': '#3A4A5A', 'currentLine': '#1F2B37',
}
LIGHT_COLOURS = {
    'paper': '#FFFFFF', 'default': '#1F2328', 'comment': '#6E7781',
    'keyword': '#8250DF', 'string': '#116329', 'number': '#953800',
    'definition': '#0550AE', 'decorator': '#7D4E00', 'operator': '#24292F',
    'imswitch': '#0969DA', 'unclosed': '#CF222E',
    'margin': '#F3F4F6', 'marginText': '#8C959F', 'caret': '#000000',
    'selection': '#CDE4FA', 'guide': '#D0D7DE', 'currentLine': '#F6F8FA',
}

#: Lines of code the completion list shows at most.
COMPLETION_ROWS = 12

#: ``prefix.`` right before the cursor: the name chain completion is for.
_COMPLETION_CONTEXT = re.compile(r'(?<![\w.])([A-Za-z_][\w.]*)\.(\w*)$')
#: A bare name being typed at the cursor (global names).
_BARE_NAME = re.compile(r'(?<![\w.])([A-Za-z_]\w*)$')


def isDarkTheme() -> bool:
    """Whether code is shown on a dark background: ImSwitch's own style
    sheet (qdarkstyle) is dark, else the application palette decides."""
    app = QtWidgets.QApplication.instance()
    if app is None:
        return False
    sheet = app.styleSheet() or ''
    if sheet:
        try:
            from qdarkstyle import DarkPalette
            if DarkPalette.COLOR_BACKGROUND_1.lower() in sheet.lower():
                return True
        except ImportError:
            pass
    window = app.palette().color(QtGui.QPalette.Window)
    return window.lightness() < _DARK_LIGHTNESS_LIMIT


def fixedFont(point_size: int = FONT_POINT_SIZE) -> QtGui.QFont:
    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
    if not QtGui.QFontInfo(font).fixedPitch():
        # Some platforms answer with a proportional font.
        font.setFamily('monospace')
        font.setStyleHint(QtGui.QFont.TypeWriter)
        font.setFixedPitch(True)
        # QScintilla takes the family by name: give it the one Qt found.
        font.setFamily(QtGui.QFontInfo(font).family())
    font.setPointSize(point_size)
    return font


def _isPlainEnter(event: QtGui.QKeyEvent) -> bool:
    blocking = (QtCore.Qt.ControlModifier | QtCore.Qt.ShiftModifier
                | QtCore.Qt.AltModifier | QtCore.Qt.MetaModifier)
    return (event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter)
            and not (event.modifiers() & blocking))


def _isPlainTab(event: QtGui.QKeyEvent) -> bool:
    return event.key() == QtCore.Qt.Key_Tab and not (
        event.modifiers() & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier))


def _textToInsert(text: str, lineBeforeCursor: str) -> str:
    """Pasted or inserted ``text`` cleaned, and re-indented to the cursor's
    indentation when the cursor has only whitespace before it."""
    text = cleanPastedText(text)
    if '\n' in text and not lineBeforeCursor.strip():
        return reindentBlock(text, lineBeforeCursor)
    return text


def _unindentWidth(column: int) -> int:
    """Columns Backspace removes in the indentation at ``column``: back to
    the previous multiple of :data:`INDENT_WIDTH`."""
    return (column - 1) % INDENT_WIDTH + 1


if QSCI_AVAILABLE:

    #: The Python lexer's keyword set for "highlighted identifiers".
    _HIGHLIGHT_SET = 2

    class _PythonLexer(Qsci.QsciLexerPython):
        """The Python lexer with an extra word list (the second keyword
        set, shown in the ``HighlightedIdentifier`` style)."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.extraWords = ''

        def keywords(self, keywordSet):
            if keywordSet == _HIGHLIGHT_SET and self.extraWords:
                return self.extraWords
            return super().keywords(keywordSet)

    def _styles(colours):
        """{lexer style: (colour, bold, italic)}."""
        L = Qsci.QsciLexerPython
        return {
            L.Default: (colours['default'], False, False),
            L.Identifier: (colours['default'], False, False),
            L.Comment: (colours['comment'], False, True),
            L.CommentBlock: (colours['comment'], False, True),
            L.Number: (colours['number'], False, False),
            L.DoubleQuotedString: (colours['string'], False, False),
            L.SingleQuotedString: (colours['string'], False, False),
            L.TripleSingleQuotedString: (colours['string'], False, False),
            L.TripleDoubleQuotedString: (colours['string'], False, False),
            L.DoubleQuotedFString: (colours['string'], False, False),
            L.SingleQuotedFString: (colours['string'], False, False),
            L.TripleSingleQuotedFString: (colours['string'], False, False),
            L.TripleDoubleQuotedFString: (colours['string'], False, False),
            L.UnclosedString: (colours['unclosed'], False, False),
            L.Keyword: (colours['keyword'], True, False),
            L.ClassName: (colours['definition'], True, False),
            L.FunctionMethodName: (colours['definition'], False, False),
            L.Decorator: (colours['decorator'], False, False),
            L.Operator: (colours['operator'], False, False),
            L.HighlightedIdentifier: (colours['imswitch'], True, False),
        }

    class PythonCodeEditor(Qsci.QsciScintilla):
        #: The id of the completion list (Scintilla's "user list").
        COMPLETION_LIST_ID = 1

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._completions = {}

            self.setMargins(1)
            self.setMarginWidth(0, '00000000')
            self.setMarginType(0, Qsci.QsciScintilla.NumberMargin)

            # PEP 8: four spaces, never a tab. QScintilla's default indents
            # with tabs, so auto-indent and Tab used to put tabs into
            # space-indented scripts (TabError).
            self.setIndentationsUseTabs(False)
            self.setIndentationWidth(INDENT_WIDTH)
            self.setTabWidth(INDENT_WIDTH)
            self.setTabIndents(True)
            self.setBackspaceUnindents(True)
            self.setAutoIndent(True)
            self.setIndentationGuides(True)
            self.setEolMode(Qsci.QsciScintilla.EolUnix)

            self.setScrollWidth(1)
            self.setScrollWidthTracking(True)

            self._lexer = _PythonLexer(self)
            self.setLexer(self._lexer)
            self.applyTheme(isDarkTheme())

            self.userListActivated.connect(self._onCompletionChosen)

        # Theme and highlighting

        def applyTheme(self, dark: bool) -> None:
            """Colours for a dark or a light background."""
            colours = DARK_COLOURS if dark else LIGHT_COLOURS
            font = fixedFont()
            lexer = self._lexer
            lexer.setDefaultFont(font)
            lexer.setDefaultPaper(QtGui.QColor(colours['paper']))
            lexer.setDefaultColor(QtGui.QColor(colours['default']))
            lexer.setFont(font, -1)
            lexer.setPaper(QtGui.QColor(colours['paper']), -1)
            lexer.setColor(QtGui.QColor(colours['default']), -1)
            for style, (colour, bold, italic) in _styles(colours).items():
                styleFont = QtGui.QFont(font)
                styleFont.setBold(bold)
                styleFont.setItalic(italic)
                lexer.setFont(styleFont, style)
                lexer.setColor(QtGui.QColor(colour), style)
            self.setPaper(QtGui.QColor(colours['paper']))
            self.setColor(QtGui.QColor(colours['default']))
            self.setMarginsBackgroundColor(QtGui.QColor(colours['margin']))
            self.setMarginsForegroundColor(QtGui.QColor(colours['marginText']))
            self.setMarginsFont(font)
            self.setCaretForegroundColor(QtGui.QColor(colours['caret']))
            self.setCaretLineVisible(True)
            self.setCaretLineBackgroundColor(QtGui.QColor(colours['currentLine']))
            self.setSelectionBackgroundColor(QtGui.QColor(colours['selection']))
            self.setIndentationGuidesForegroundColor(QtGui.QColor(colours['guide']))
            self.setIndentationGuidesBackgroundColor(QtGui.QColor(colours['paper']))

        def setHighlightedNames(self, names: Iterable[str]) -> None:
            """Shows ``names`` in their own colour, wherever they appear as
            a word (a misspelled one stays plain)."""
            words = ' '.join(sorted({n for n in names if n and n.isidentifier()}))
            self._lexer.extraWords = words
            self.SendScintilla(Qsci.QsciScintilla.SCI_SETKEYWORDS,
                               _HIGHLIGHT_SET - 1, words.encode('utf-8'))
            self.SendScintilla(Qsci.QsciScintilla.SCI_COLOURISE, 0, -1)

        def highlightedNames(self) -> str:
            return self._lexer.extraWords

        def styleAt(self, line: int, index: int) -> int:
            """The lexer style of the character at (line, index)."""
            self.SendScintilla(Qsci.QsciScintilla.SCI_COLOURISE, 0, -1)
            position = self.positionFromLineIndex(line, index)
            return self.SendScintilla(Qsci.QsciScintilla.SCI_GETSTYLEAT, position)

        # Completion

        def setCompletions(self, completions: Mapping[str, Sequence[str]]) -> None:
            """``{prefix: names}``: typing ``prefix.`` (``api.``,
            ``api.imcontrol.``) offers ``names``; Ctrl+Space offers the
            names matching what is typed, the key ``''`` holding the
            global ones."""
            self._completions = {k: sorted(set(v), key=str.lower)
                                 for k, v in completions.items()}

        def _lineBeforeCursor(self) -> str:
            line, index = self.getCursorPosition()
            return self.text(line)[:index]

        def showCompletions(self, explicit: bool = False) -> bool:
            """Shows the completion list for the text before the cursor.
            Returns whether one is shown."""
            before = self._lineBeforeCursor()
            match = _COMPLETION_CONTEXT.search(before)
            if match:
                prefix, partial = match.group(1), match.group(2)
            elif explicit:
                bare = _BARE_NAME.search(before)
                prefix, partial = '', bare.group(1) if bare else ''
            else:
                return False
            if not explicit and partial:
                return False
            names = [n for n in self._completions.get(prefix, ())
                     if n.lower().startswith(partial.lower())]
            if not names:
                return False
            self.SendScintilla(Qsci.QsciScintilla.SCI_AUTOCSETMAXHEIGHT, COMPLETION_ROWS)
            self.showUserList(self.COMPLETION_LIST_ID, names)
            return True

        def _onCompletionChosen(self, listId, text):
            if listId != self.COMPLETION_LIST_ID:
                return
            line, index = self.getCursorPosition()
            partial = re.search(r'\w*$', self.text(line)[:index]).group(0)
            self.setSelection(line, index - len(partial), line, index)
            self.replaceSelectedText(text)

        # Keys, paste and drop

        def keyPressEvent(self, event):
            if self.isListActive():
                super().keyPressEvent(event)
                return
            if _isPlainEnter(event):
                self._newLine()
                return
            if event.key() == QtCore.Qt.Key_Backtab:
                self._unindentLines()
                return
            if event.matches(QtGui.QKeySequence.Paste):
                self.paste()
                return
            if (event.key() == QtCore.Qt.Key_Space
                    and event.modifiers() & QtCore.Qt.ControlModifier):
                self.showCompletions(explicit=True)
                return
            super().keyPressEvent(event)
            if event.text() == '.':
                self.showCompletions()

        def _newLine(self):
            """Enter: a new line at the indentation of this one, a level
            more after a colon; blanks right of the cursor are dropped."""
            if self.hasSelectedText():
                self.removeSelectedText()
            line, index = self.getCursorPosition()
            text = self.text(line).rstrip('\r\n')
            before, after = text[:index], text[index:]
            above = [self.text(number).rstrip('\r\n')
                     for number in range(max(line - MAX_STATEMENT_LINES, 0), line)]
            indent = nextLineIndent(before, above)
            if not before.strip():
                indent = before  # an indentation-only line keeps it
            dropped = len(after) - len(after.lstrip(' \t'))
            self.beginUndoAction()
            try:
                self.setSelection(line, index, line, index + dropped)
                self.replaceSelectedText('\n' + indent)
            finally:
                self.endUndoAction()
            self.ensureCursorVisible()

        def _unindentLines(self):
            """Shift+Tab: the current or selected lines one level left,
            wherever the cursor is in the line."""
            if self.hasSelectedText():
                lineFrom, indexFrom, lineTo, indexTo = self.getSelection()
                last = lineTo - 1 if indexTo == 0 and lineTo > lineFrom else lineTo
                self.beginUndoAction()
                try:
                    for line in range(lineFrom, last + 1):
                        self.unindent(line)
                finally:
                    self.endUndoAction()
                return
            line, index = self.getCursorPosition()
            before = self.indentation(line)
            self.unindent(line)
            removed = before - self.indentation(line)
            self.setCursorPosition(line, max(index - removed, 0))

        def paste(self):
            text = QtWidgets.QApplication.clipboard().text()
            if not text:
                super().paste()
                return
            self.insertCode(text)

        def insertCode(self, text: str) -> None:
            """Inserts ``text`` at the cursor (replacing a selection) as a
            paste does: cleaned and re-indented to the cursor's line."""
            if self.hasSelectedText():
                self.removeSelectedText()
            self.replaceSelectedText(_textToInsert(text, self._lineBeforeCursor()))
            self.ensureCursorVisible()

        def fromMimeData(self, source, *args):
            # Drag and drop (and any paste QScintilla does itself).
            data, rectangular = super().fromMimeData(source, *args)
            if rectangular:
                return data, rectangular
            text = bytes(data).decode('utf-8', errors='replace')
            return QtCore.QByteArray(cleanPastedText(text).encode('utf-8')), rectangular

        def setText(self, text: str) -> None:
            super().setText(normalizeNewlines(text))

        # Lines

        def cursorLine(self) -> int:
            return self.getCursorPosition()[0]

        def selectionFirstLine(self) -> int:
            lineFrom, _indexFrom, _lineTo, _indexTo = self.getSelection()
            return lineFrom if lineFrom >= 0 else self.cursorLine()

        def selectedLines(self) -> str:
            """The selection extended to whole lines (a selection that
            starts after a line's indentation would otherwise run as
            unexpectedly indented code); ``''`` without a selection."""
            if not self.hasSelectedText():
                return ''
            lineFrom, indexFrom, lineTo, indexTo = self.getSelection()
            if lineFrom == lineTo:
                return self.selectedText()
            last = lineTo - 1 if indexTo == 0 else lineTo
            return '\n'.join(self.text(line).rstrip('\r\n')
                             for line in range(lineFrom, last + 1))

        def setCursorLine(self, line: int) -> None:
            self.setCursorPosition(line, 0)
            self.ensureLineVisible(line)

else:

    class PythonCodeEditor(QtWidgets.QPlainTextEdit):
        """The fallback: a monospaced plain text box that indents with four
        spaces. It has no syntax colours and no completion."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.setFont(fixedFont())
            self.setTabStopDistance(INDENT_WIDTH * self.fontMetrics().horizontalAdvance(" "))
            self.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)

        def text(self) -> str:
            return self.toPlainText()

        def setText(self, text: str) -> None:
            self.setPlainText(normalizeNewlines(text))

        def selectedText(self) -> str:
            # Qt separates the paragraphs of a selection with U+2029.
            return self.textCursor().selectedText().replace(" ", "\n")

        def selectedLines(self) -> str:
            cursor = self.textCursor()
            if not cursor.hasSelection():
                return ''
            document = self.document()
            first = document.findBlock(cursor.selectionStart())
            last = document.findBlock(cursor.selectionEnd())
            if first == last:
                return self.selectedText()
            if cursor.selectionEnd() == last.position():
                last = last.previous()
            lines = []
            block = first
            while block.isValid():
                lines.append(block.text())
                if block == last:
                    break
                block = block.next()
            return '\n'.join(lines)

        def setHighlightedNames(self, names: Iterable[str]) -> None:
            """No syntax colours without QScintilla."""

        def setCompletions(self, completions: Mapping[str, Sequence[str]]) -> None:
            """No completion without QScintilla."""

        def _lineBeforeCursor(self) -> str:
            cursor = self.textCursor()
            return cursor.block().text()[:cursor.positionInBlock()]

        def keyPressEvent(self, event):
            cursor = self.textCursor()
            if _isPlainEnter(event):
                before = self._lineBeforeCursor()
                above = []
                block = cursor.block().previous()
                while block.isValid() and len(above) < MAX_STATEMENT_LINES:
                    above.insert(0, block.text())
                    block = block.previous()
                indent = before if not before.strip() else nextLineIndent(before, above)
                cursor.insertText('\n' + indent)
                return
            if _isPlainTab(event) and not cursor.hasSelection():
                column = len(self._lineBeforeCursor())
                cursor.insertText(' ' * (INDENT_WIDTH - column % INDENT_WIDTH))
                return
            if event.key() == QtCore.Qt.Key_Backtab:
                self._unindentLine()
                return
            if (event.key() == QtCore.Qt.Key_Backspace and not event.modifiers()
                    and not cursor.hasSelection()):
                before = self._lineBeforeCursor()
                if before and not before.strip(' '):
                    for _ in range(_unindentWidth(len(before))):
                        cursor.deletePreviousChar()
                    return
            super().keyPressEvent(event)

        def _unindentLine(self):
            cursor = self.textCursor()
            block = cursor.block()
            width = len(leadingWhitespace(block.text()))
            remove = min(width, INDENT_WIDTH)
            if not remove:
                return
            edit = QtGui.QTextCursor(block)
            edit.movePosition(QtGui.QTextCursor.Right, QtGui.QTextCursor.KeepAnchor, remove)
            edit.removeSelectedText()

        def insertFromMimeData(self, source):
            if source.hasText():
                self.insertCode(source.text())
                return
            super().insertFromMimeData(source)

        def insertCode(self, text: str) -> None:
            cursor = self.textCursor()
            cursor.insertText(_textToInsert(text, self._lineBeforeCursor()))
            self.setTextCursor(cursor)

        def cursorLine(self) -> int:
            return self.textCursor().blockNumber()

        def selectionFirstLine(self) -> int:
            cursor = self.textCursor()
            return self.document().findBlock(cursor.selectionStart()).blockNumber()

        def setCursorLine(self, line: int) -> None:
            block = self.document().findBlockByNumber(line)
            if block.isValid():
                cursor = self.textCursor()
                cursor.setPosition(block.position())
                self.setTextCursor(cursor)
                self.ensureCursorVisible()


__all__ = ["PythonCodeEditor", "QSCI_AVAILABLE", "fixedFont", "isDarkTheme"]
