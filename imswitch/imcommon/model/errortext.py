"""Plain-text wording of an exception for a dialog the user reads.

``str(exc)`` is the wrong text for a dialog in three common cases: a
``KeyError`` says just ``'name'``, an exception raised without a message says
nothing, and an ``OSError`` carries a Python repr such as
``[Errno 2] No such file or directory: 'x'``. :func:`describeError` words
each of those for a person and leaves a deliberate sentence (the usual
``ValueError('Step must be positive')``) alone. No Qt, no HTML.
"""

from typing import Optional

from .logging import initLogger

_logger = initLogger('errortext')

#: Exceptions that mean a bug in ImSwitch (a missing key, a wrong type), not
#: something the user did. Their text is for developers, so it is logged with
#: its traceback and the dialog only says that something unexpected happened.
_PROGRAMMING_ERRORS = (KeyError, IndexError, AttributeError, TypeError, NameError)


def describeError(exc: BaseException, doing: Optional[str] = None) -> str:
    """Return text for a dialog about ``exc``; never empty, never HTML.

    ``doing`` names what was being attempted (``'Moving the rotator'``); it
    prefixes the wording of programming errors, where the exception's own
    text would not say it.

    - A programming error (``KeyError``, ``IndexError``, ``AttributeError``,
      ``TypeError``, ``NameError``) becomes ``'<doing>: unexpected <Type>
      (<text>); see the log'`` and its traceback is logged.
    - An ``OSError`` with an error number becomes ``'<strerror>: <filename>'``
      (or just the strerror) instead of ``[Errno 2] ...``.
    - Any other exception keeps its own message; an empty message becomes the
      exception's type name.
    """
    name = type(exc).__name__

    if isinstance(exc, _PROGRAMMING_ERRORS):
        _logger.error(f'{doing or "Operation"} failed unexpectedly',
                      exc_info=(type(exc), exc, exc.__traceback__))
        text = ' '.join(_ownText(exc).split())
        detail = f'unexpected {name} ({text})' if text else f'unexpected {name}'
        return f'{doing}: {detail}; see the log' if doing \
            else f'{detail[0].upper()}{detail[1:]}; see the log'

    if isinstance(exc, OSError) and exc.errno is not None:
        reason = (exc.strerror or '').strip()
        filename = exc.filename
        if filename is not None and exc.filename2 is not None:
            filename = f'{filename} -> {exc.filename2}'
        if not reason:
            return f'{name}: {filename}' if filename is not None else name
        return f'{reason}: {filename}' if filename is not None else reason

    return _ownText(exc) or name


def _ownText(exc: BaseException) -> str:
    try:
        return str(exc).strip()
    except Exception:  # an exception whose __str__ itself fails
        return ''
