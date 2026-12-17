"""``#tag`` words in the notes of a recording.

An operator writes ``#mitochondria`` in the session notes (File -> Session
notes...); the note travels into every recording's metadata, and ImProcess
reads the tags back from there to filter recordings. This module is the one
place that says what a tag is, so the writer's hint, the reader and the filter
agree.

A tag is ``#`` followed by letters, digits, ``_``, ``-``, ``.`` or ``/`` (a
slash nests: ``#cells/hela``). It must start at a word boundary, so a URL
fragment or ``C#`` is not a tag. Tags are compared case-insensitively and
stored lower-case without the ``#``.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

_TAG = re.compile(r'(?<![\w#&/])#([^\W_][\w./-]*)', re.UNICODE)
_TRAILING = '.-/'


def extract_tags(text: Any) -> tuple[str, ...]:
    """The distinct tags in ``text``, in order of first appearance."""
    if text is None:
        return ()
    seen: dict[str, None] = {}
    for match in _TAG.finditer(str(text)):
        tag = match.group(1).rstrip(_TRAILING).lower()
        if tag:
            seen.setdefault(tag, None)
    return tuple(seen)


def tags_from_attrs(attrs: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Tags in the ``notes:*`` entries of a recording's flat attribute dict.

    Keys may be prefixed by a group path; only the last segment has to start
    with ``notes:``.
    """
    if not attrs:
        return ()
    found: dict[str, None] = {}
    for key, value in attrs.items():
        if not isinstance(key, str):
            continue
        if not key.rsplit('/', 1)[-1].startswith('notes:'):
            continue
        for tag in extract_tags(value):
            found.setdefault(tag, None)
    return tuple(found)


def normalize_tag(text: str) -> str:
    return str(text or '').strip().lstrip('#').rstrip(_TRAILING).lower()


def matches_tags(entry_tags: Iterable[str], wanted: Iterable[str]) -> bool:
    """True when every wanted tag is on the entry.

    A wanted tag also matches deeper tags (``cells`` finds ``cells/hela``) and,
    so that filtering works while typing, any tag it is a prefix of.
    """
    have = tuple(entry_tags or ())
    return all(any(h.startswith(w) for h in have)
               for w in (normalize_tag(t) for t in wanted) if w)


def split_query(query: str) -> tuple[tuple[str, ...], str]:
    """Split a filter box text into its ``#tag`` tokens and the remaining text."""
    tags, rest = [], []
    for token in str(query or '').split():
        if token.startswith('#') and normalize_tag(token):
            tags.append(normalize_tag(token))
        else:
            rest.append(token)
    return tuple(tags), ' '.join(rest)
