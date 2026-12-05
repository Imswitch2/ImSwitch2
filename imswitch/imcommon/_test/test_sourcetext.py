"""The indentation rules the code editors apply to text that comes in: a
file loaded, a paste, a fragment run on its own, an error explained."""
import pytest

from imswitch.imcommon.model.sourcetext import (
    analyseIndentation, cleanPastedText, convertTabIndentation, dedentFragment,
    describeIndentationError, nextLineIndent, normalizeNewlines, reindentBlock,
)

pytestmark = pytest.mark.nohardware


def test_windows_and_old_mac_line_ends_become_newlines():
    assert normalizeNewlines('a\r\nb\rc\n') == 'a\nb\nc\n'


def test_a_script_indented_with_tabs_only_converts_to_four_spaces():
    code = "def f():\n\tx = 1\n\tif x:\n\t\ty = '''a\n\tkept'''\n"
    report = analyseIndentation(code)
    assert report.isTabsOnly and not report.isMixed
    converted = convertTabIndentation(code)
    assert converted == "def f():\n    x = 1\n    if x:\n        y = '''a\n\tkept'''\n"
    compile(converted, 'converted', 'exec')


def test_tabs_and_spaces_both_indenting_statements_is_mixed_with_line_numbers():
    report = analyseIndentation('def f():\n\tx = 1\n\ndef g():\n    y = 2\n')
    assert report.isMixed and not report.isTabsOnly
    assert report.describeMixed() == 'Line 2 is indented with a tab, line 5 with spaces.'
    spaceBeforeTab = analyseIndentation('if 1:\n \tx = 1\n')
    assert spaceBeforeTab.isMixed and 'Line 2' in spaceBeforeTab.describeMixed()


def test_spaces_only_and_continuation_lines_are_not_reported():
    code = 'x = f(1,\n\t2)\nif x:\n    y = 2\n'                # a tab only in a continuation
    report = analyseIndentation(code)
    assert not report.isMixed and not report.isTabsOnly


def test_pasted_text_loses_tabs_non_breaking_spaces_and_crlf():
    assert cleanPastedText('if a:\r\n\tb\u00a0= 1\r\n') == 'if a:\n    b = 1\n'


@pytest.mark.parametrize('text, indent, expected', [
    # Whole lines copied, pasted deeper: relative indentation kept.
    ('    if a:\n        b()\n', '        ', 'if a:\n            b()\n'),
    # Copied from after the first line's indentation.
    ('if a:\n        b()\n    c()\n', '    ', 'if a:\n        b()\n    c()\n'),
    # At the margin the block stays as copied.
    ('    if a:\n        b()\n', '', '    if a:\n        b()\n'),
])
def test_a_pasted_block_takes_the_cursors_indentation(text, indent, expected):
    assert reindentBlock(text, indent) == expected


@pytest.mark.parametrize('line, indent', [
    ('x = 1', ''),
    ('    x = 1', '    '),
    ('    if x:', '        '),
    ('def f(a):  # a comment: with a colon', '    '),
    ("    s = 'ends with a colon:'", '    '),
])
def test_enter_keeps_the_indentation_and_adds_a_level_after_a_colon(line, indent):
    assert nextLineIndent(line) == indent


def test_a_fragment_is_dedented_even_below_a_marker_at_the_margin():
    fragment = '# %% inside\n    x = 1\n    if x:\n        y = 2\n'
    assert dedentFragment(fragment) == '# %% inside\nx = 1\nif x:\n    y = 2\n'
    compile(dedentFragment(fragment), 'fragment', 'exec')
    assert dedentFragment('x = 1\n    y\n') == 'x = 1\n    y\n'   # nothing shared


def test_an_indentation_error_names_the_line_and_the_tab():
    with pytest.raises(TabError) as tabError:
        compile('if 1:\n    a = 1\n\tb = 2\n', 'script', 'exec')
    message = describeIndentationError(tabError.value)
    assert message.startswith('Line 3 ') and 'tab character' in message

    with pytest.raises(IndentationError) as indentError:
        compile('a = 1\n    b = 2\n', 'script', 'exec')
    message = describeIndentationError(indentError.value)
    assert message.startswith('Line 2: unexpected indent') and 'no tabs' in message


def test_a_statement_over_several_lines_counts_from_its_first_line():
    above = ['    with first(a), \\', '            second({1: 2,']
    assert nextLineIndent('                    3: 4}):', above) == '        '
    assert nextLineIndent('    x = f(a,') == '        '            # hanging indent
    assert nextLineIndent('          b)', ['    x = f(a,']) == '    '
