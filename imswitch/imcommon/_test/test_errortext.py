import logging

import pytest

from imswitch.imcommon.model.errortext import describeError


def test_a_deliberate_message_is_kept_as_it_is():
    assert describeError(ValueError('Step must be positive')) == 'Step must be positive'
    assert describeError(RuntimeError('  Camera is busy \n')) == 'Camera is busy'


@pytest.mark.parametrize('exc, expected', [
    (ValueError(), 'ValueError'),
    (RuntimeError(''), 'RuntimeError'),
    (Exception('   '), 'Exception'),
    (OSError(), 'OSError'),
])
def test_an_empty_message_becomes_the_type_name(exc, expected):
    assert describeError(exc) == expected


@pytest.mark.parametrize('exc', [
    KeyError('name'), IndexError('list index out of range'),
    AttributeError("'NoneType' object has no attribute 'x'"),
    TypeError('unsupported operand'), NameError('foo'),
])
def test_programming_errors_say_unexpected_and_point_to_the_log(exc):
    text = describeError(exc, 'Moving the rotator')
    assert text == (f'Moving the rotator: unexpected {type(exc).__name__} '
                    f'({str(exc)}); see the log')


def test_programming_error_without_doing_starts_with_a_capital():
    assert describeError(KeyError('k')) == "Unexpected KeyError ('k'); see the log"


def test_programming_error_with_no_text_has_no_empty_parentheses():
    assert describeError(IndexError(), 'Loading') == 'Loading: unexpected IndexError; see the log'


def test_programming_error_is_logged_with_its_traceback(caplog):
    try:
        {}['name']
    except KeyError as exc:
        caught = exc
    with caplog.at_level(logging.ERROR):
        describeError(caught, 'Saving')
    records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert records and records[-1].exc_info[0] is KeyError
    assert 'Saving' in records[-1].getMessage()


def test_a_deliberate_error_is_not_logged(caplog):
    with caplog.at_level(logging.ERROR):
        describeError(ValueError('fine'), 'Saving')
    assert not caplog.records


def test_doing_is_ignored_for_deliberate_messages():
    assert describeError(ValueError('fine'), 'Saving') == 'fine'


def test_os_error_drops_the_errno_repr(tmp_path):
    missing = tmp_path / 'nope.json'
    try:
        open(missing)
    except OSError as exc:
        assert str(exc).startswith('[Errno 2]')
        assert describeError(exc) == f'No such file or directory: {missing}'


def test_os_error_without_filename_gives_the_strerror():
    assert describeError(OSError(28, 'No space left on device')) == 'No space left on device'


def test_os_error_with_two_filenames():
    exc = OSError(13, 'Permission denied', 'a.json', None, 'b.json')
    assert describeError(exc) == 'Permission denied: a.json -> b.json'


def test_os_error_with_errno_but_no_text_falls_back_to_type_and_file():
    assert describeError(PermissionError(13, '', 'a.json')) == 'PermissionError: a.json'
    assert describeError(PermissionError(13, '')) == 'PermissionError'


def test_os_error_with_only_a_sentence_keeps_it():
    assert describeError(OSError('Port COM3 is in use')) == 'Port COM3 is in use'


def test_never_returns_empty_or_html_markup_added():
    class Broken(Exception):
        def __str__(self):
            raise RuntimeError('boom')
    assert describeError(Broken()) == 'Broken'
    assert describeError(KeyError('')) .startswith('Unexpected KeyError')
    for exc in (ValueError(), KeyError(), OSError(2, 'x')):
        out = describeError(exc, 'Doing')
        assert out and '<' not in out
