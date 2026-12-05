"""A Python code editor shared by ImScripting and ImProcess.

``PythonCodeEditor`` is QScintilla with the Python lexer (line numbers,
indentation guides, auto-indent) when QScintilla is
installed, and a plain monospaced text box otherwise. Both expose ``text()``,
``setText()``, ``selectedText()`` and ``textChanged``, and the line-based
helpers ``cursorLine()``, ``selectionFirstLine()`` and ``setCursorLine()``
(0-based lines), which is all a caller needs.

Both indent the PEP 8 way, four spaces and never a tab (see
:mod:`imswitch.imcommon.model.sourcetext`): Tab inserts spaces, Shift+Tab and
Backspace in the indentation take a level away, Enter keeps the indentation
and adds a level after a line ending in ``:``, and pasted text has its tabs,
non-breaking spaces and Windows line ends cleaned and keeps its relative
indentation.
"""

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


def _fixed_font(point_size: int = FONT_POINT_SIZE) -> QtGui.QFont:
    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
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

    class PythonCodeEditor(Qsci.QsciScintilla):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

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

            font = _fixed_font()

            lexer = Qsci.QsciLexerPython()
            lexer.setFont(font)
            lexer.setDefaultFont(font)
            self.setLexer(lexer)

        # Keys, paste and drop

        def _lineBeforeCursor(self) -> str:
            line, index = self.getCursorPosition()
            return self.text(line)[:index]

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
            super().keyPressEvent(event)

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
        spaces."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.setFont(_fixed_font())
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


__all__ = ["PythonCodeEditor", "QSCI_AVAILABLE"]
