"""Indentation and whitespace rules for Python code typed into ImSwitch.

The code editors (ImScripting's and ImProcess's Python step) indent the way
PEP 8 asks: four spaces per level, never a tab. Python refuses a file whose
indentation mixes tabs and spaces (``TabError``), so everything that brings
text into an editor -- loading a file, pasting, a run of a fragment -- goes
through the helpers here. They are plain functions on strings, without Qt.
"""

import io
import re
import textwrap
import tokenize
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Set

#: Spaces per indentation level (PEP 8).
INDENT_WIDTH = 4
INDENT = ' ' * INDENT_WIDTH

#: Characters that look like a space but that Python does not accept as one
#: (web pages and word processors put them into copied code).
NON_BREAKING_SPACES = (' ', ' ', ' ')

_LEADING_WHITESPACE = re.compile(r'^[ \t]*')


def normalizeNewlines(text: str) -> str:
    """``\\r\\n`` (Windows) and lone ``\\r`` line ends become ``\\n``."""
    return text.replace('\r\n', '\n').replace('\r', '\n')


def leadingWhitespace(line: str) -> str:
    return _LEADING_WHITESPACE.match(line).group(0)


def _stringContinuationLines(text: str) -> Set[int]:
    """The 1-based lines that start inside a multi-line string: their
    leading whitespace is part of the string, not indentation."""
    lines: Set[int] = set()
    # f-strings are several tokens from Python 3.12 on.
    fstringStart = getattr(tokenize, 'FSTRING_START', None)
    fstringEnd = getattr(tokenize, 'FSTRING_END', None)
    openFstrings: List[int] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.STRING:
                lines.update(range(token.start[0] + 1, token.end[0] + 1))
            elif fstringStart is not None and token.type == fstringStart:
                openFstrings.append(token.start[0])
            elif fstringEnd is not None and token.type == fstringEnd and openFstrings:
                lines.update(range(openFstrings.pop() + 1, token.end[0] + 1))
    except (tokenize.TokenError, SyntaxError):
        pass
    return lines


def _logicalLineStarts(text: str) -> Optional[Set[int]]:
    """The 1-based lines a statement starts on -- the lines whose
    indentation Python compares -- or None when the text cannot be
    tokenized (then every non-blank, non-comment line counts)."""
    starts: Set[int] = set()
    atStart = True
    skip = (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT,
            tokenize.ENCODING)
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.NEWLINE:
                atStart = True
            elif token.type in skip or token.type == tokenize.ENDMARKER:
                continue
            elif atStart:
                starts.add(token.start[0])
                atStart = False
    except (tokenize.TokenError, SyntaxError):
        return None
    return starts


@dataclass
class IndentationReport:
    """How a text is indented. Line numbers are 1-based."""

    #: Statement lines indented with tabs (possibly followed by spaces).
    tabLines: List[int] = field(default_factory=list)
    #: Statement lines indented with spaces only.
    spaceLines: List[int] = field(default_factory=list)
    #: Lines whose indentation has a space before a tab.
    spaceBeforeTabLines: List[int] = field(default_factory=list)

    @property
    def usesTabs(self) -> bool:
        return bool(self.tabLines or self.spaceBeforeTabLines)

    @property
    def isMixed(self) -> bool:
        """Both tabs and spaces indent statements: no safe conversion."""
        return bool(self.spaceBeforeTabLines or (self.tabLines and self.spaceLines))

    @property
    def isTabsOnly(self) -> bool:
        """Indented with tabs only: converts to spaces safely."""
        return bool(self.tabLines) and not self.isMixed

    def describeMixed(self) -> str:
        """A sentence naming where tabs and spaces meet, for a mixed text."""
        if self.spaceBeforeTabLines:
            return (f'Line {self.spaceBeforeTabLines[0]} is indented with spaces '
                    f'followed by a tab.')
        return (f'Line {self.tabLines[0]} is indented with a tab, '
                f'line {self.spaceLines[0]} with spaces.')


def analyseIndentation(text: str) -> IndentationReport:
    """Classifies the indentation of every statement line of ``text``."""
    text = normalizeNewlines(text)
    report = IndentationReport()
    inString = _stringContinuationLines(text)
    starts = _logicalLineStarts(text)
    for number, line in enumerate(text.split('\n'), start=1):
        if number in inString:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if starts is not None and number not in starts:
            continue
        if starts is None and stripped.startswith('#'):
            continue
        whitespace = leadingWhitespace(line)
        if not whitespace:
            continue
        if ' \t' in whitespace:
            report.spaceBeforeTabLines.append(number)
        elif '\t' in whitespace:
            report.tabLines.append(number)
        else:
            report.spaceLines.append(number)
    return report


def convertTabIndentation(text: str) -> str:
    """Every tab in the indentation becomes :data:`INDENT`; tabs inside
    multi-line strings and after the first non-blank character are kept.
    Only safe for a text that :func:`analyseIndentation` calls tabs-only."""
    text = normalizeNewlines(text)
    inString = _stringContinuationLines(text)
    lines = text.split('\n')
    for index, line in enumerate(lines):
        if index + 1 in inString:
            continue
        whitespace = leadingWhitespace(line)
        if '\t' in whitespace:
            lines[index] = whitespace.replace('\t', INDENT) + line[len(whitespace):]
    return '\n'.join(lines)


def cleanPastedText(text: str) -> str:
    """Pasted or dropped code as the editor wants it: ``\\n`` line ends,
    non-breaking spaces turned into spaces, and tabs in the indentation
    expanded to :data:`INDENT_WIDTH` columns."""
    text = normalizeNewlines(text)
    for character in NON_BREAKING_SPACES:
        text = text.replace(character, ' ')
    lines = text.split('\n')
    for index, line in enumerate(lines):
        whitespace = leadingWhitespace(line)
        if '\t' in whitespace:
            lines[index] = whitespace.expandtabs(INDENT_WIDTH) + line[len(whitespace):]
    return '\n'.join(lines)


def _indentWidth(line: str) -> int:
    return len(leadingWhitespace(line).expandtabs(INDENT_WIDTH))


def reindentBlock(text: str, indent: str) -> str:
    """A pasted block placed after ``indent``, the whitespace before the
    cursor on a line with nothing else before it: the lines keep their
    indentation relative to each other and the block as a whole takes the
    cursor's. Pasted at the margin (``indent`` empty), the block keeps its
    own indentation.

    A first line without indentation above indented lines was copied from
    after its indentation; it then counts as one level less than the line
    below it when it opens a block (ends with ``:``), else as the least
    indented of the lines below."""
    text = cleanPastedText(text)
    lines = text.split('\n')
    rest = [line for line in lines[1:] if line.strip()]
    if not indent or not rest:
        return text
    first = lines[0]
    firstWidth = _indentWidth(first)
    restWidth = min(_indentWidth(line) for line in rest)
    if not first.strip():
        base = restWidth
    elif firstWidth == 0 and restWidth > 0:
        opensBlock = _codePart(first).endswith(':')
        base = (min(max(_indentWidth(rest[0]) - INDENT_WIDTH, 0), restWidth)
                if opensBlock else restWidth)
        firstWidth = base
    else:
        base = min(firstWidth, restWidth)
    out = [' ' * (firstWidth - base) + first.lstrip(' ')]
    for line in lines[1:]:
        if line.strip():
            out.append(indent + ' ' * (_indentWidth(line) - base) + line.lstrip(' '))
        else:
            out.append('')
    return '\n'.join(out)


def _scan(line: str):
    """(``line`` without a trailing comment and trailing blanks, brackets
    opened minus brackets closed in it); a ``#`` or bracket inside a string
    literal does not count."""
    quote = None
    depth = 0
    index = 0
    while index < len(line):
        character = line[index]
        if quote:
            if character == '\\':
                index += 1
            elif line.startswith(quote, index):
                index += len(quote) - 1
                quote = None
        elif character in '\'"':
            quote = line[index:index + 3] if line[index:index + 3] in ('"""', "'''") else character
            index += len(quote) - 1
        elif character == '#':
            return line[:index].rstrip(), depth
        elif character in '([{':
            depth += 1
        elif character in ')]}':
            depth -= 1
        index += 1
    return line.rstrip(), depth


def _codePart(line: str) -> str:
    """``line`` without a trailing comment and trailing blanks."""
    return _scan(line)[0]


#: Lines above the cursor searched for the start of a statement that spans
#: several lines.
MAX_STATEMENT_LINES = 50


def nextLineIndent(lineBeforeCursor: str, previousLines: Sequence[str] = ()) -> str:
    """The indentation of a new line started by Enter at the end of
    ``lineBeforeCursor``, given the lines above it: the indentation of the
    statement the line belongs to, one level more after a colon (``if x:``,
    ``def f():``) or inside a bracket left open (a hanging indent).

    A statement spread over several lines (``with f(a,`` / ``b):``, or
    lines ending in a backslash) counts from its first line, so the block under it is indented by whole levels."""
    lines = list(previousLines)[-MAX_STATEMENT_LINES:] + [lineBeforeCursor]
    code, depth = _scan(lineBeforeCursor)
    start = len(lines) - 1
    # Up while a bracket closed here was opened above, or the line above
    # continues onto this one with a backslash.
    while start > 0 and (depth < 0 or lines[start - 1].rstrip().endswith('\\')):
        start -= 1
        depth += _scan(lines[start])[1]
    width = _indentWidth(lines[start])
    if depth > 0 or code.endswith(':'):
        width += INDENT_WIDTH
    return ' ' * width


def dedentFragment(code: str) -> str:
    """A selection or cell cut out of a script, made runnable on its own:
    the indentation all its statement lines share is removed. Comment and
    blank lines do not count (a ``# %%`` marker at the margin above an
    indented block does not stop the block from being dedented)."""
    lines = code.split('\n')
    widths = [len(leadingWhitespace(line)) for line in lines
              if line.strip() and not line.lstrip().startswith('#')]
    if not widths:
        return code
    common = min(widths)
    if common == 0:
        return code
    prefixes = {leadingWhitespace(line)[:common] for line in lines
                if line.strip() and not line.lstrip().startswith('#')}
    if len(prefixes) != 1:
        return textwrap.dedent(code)  # tabs and spaces: as far as is safe
    out = []
    for line in lines:
        whitespace = leadingWhitespace(line)
        out.append(line[min(len(whitespace), common):])
    return '\n'.join(out)


def describeIndentationError(error: IndentationError) -> str:
    """One or two plain sentences for the output after an
    ``IndentationError`` or ``TabError``: the line, and whether a tab is
    involved."""
    line = error.lineno
    text = (error.text or '').rstrip('\r\n')
    whitespace = leadingWhitespace(text)
    where = f'Line {line}' if line else 'A line'
    if isinstance(error, TabError) or '\t' in whitespace:
        return (f'{where} is indented with a tab character while other lines use '
                f'spaces; Python does not allow mixing them. Replace the tab with '
                f'{INDENT_WIDTH} spaces (the editor\'s Tab key inserts spaces).')
    if whitespace:
        detail = f'it is indented with {len(whitespace)} spaces and no tabs'
    else:
        detail = 'it has no indentation'
    return (f'{where}: {error.msg} -- {detail}. Indent each block by '
            f'{INDENT_WIDTH} spaces more than the line ending in ":" above it.')


__all__ = [
    'INDENT', 'INDENT_WIDTH', 'NON_BREAKING_SPACES', 'IndentationReport',
    'analyseIndentation', 'cleanPastedText', 'convertTabIndentation',
    'MAX_STATEMENT_LINES', 'dedentFragment', 'describeIndentationError', 'leadingWhitespace',
    'nextLineIndent', 'normalizeNewlines', 'reindentBlock',
]
