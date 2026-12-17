"""Rewrite JSON text to hold a new value with the smallest text edits.

Config Studio writes the file it has open in its own layout. A change it
makes to *other* setup files (a setting applied to every setup that has the
same device) must leave the rest of those files as their owner wrote them:
:func:`rewrite` edits only the members that differ, keeps the indentation,
key order and line breaks of everything else, and checks that the result
parses to exactly the new object.
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Tuple

__all__ = ["rewrite"]

_WS = " \t\r\n"


class _Node:
    __slots__ = ("kind", "start", "end", "members")

    def __init__(self, kind: str, start: int):
        self.kind = kind          # "obj", "arr" or "lit"
        self.start = start
        self.end = start
        self.members: list = []   # obj: (key, keyStart, node); arr: nodes


def _parse(text: str) -> _Node:
    decoder = json.JSONDecoder()

    def skip(i: int) -> int:
        while i < len(text) and text[i] in _WS:
            i += 1
        return i

    def value(i: int) -> _Node:
        i = skip(i)
        char = text[i]
        if char in "{[":
            node = _Node("obj" if char == "{" else "arr", i)
            close = "}" if char == "{" else "]"
            i = skip(i + 1)
            if text[i] == close:
                node.end = i + 1
                return node
            while True:
                i = skip(i)
                if node.kind == "obj":
                    key_start = i
                    key, i = decoder.raw_decode(text, i)
                    i = skip(i)
                    if text[i] != ":":
                        raise ValueError(f"':' expected at {i}")
                    child = value(i + 1)
                    node.members.append((key, key_start, child))
                else:
                    child = value(i)
                    node.members.append(child)
                i = skip(child.end)
                if text[i] == ",":
                    i += 1
                    continue
                if text[i] != close:
                    raise ValueError(f"'{close}' expected at {i}")
                node.end = i + 1
                return node
        _, end = decoder.raw_decode(text, i)
        node = _Node("lit", i)
        node.end = end
        return node

    return value(0)


def _line_indent(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    return re.match(r"[ \t]*", text[line_start:]).group(0)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _edits(text: str, node: _Node, old: Any, new: Any, unit: str,
           out: List[Tuple[int, int, str]]) -> None:
    if not (node.kind == "obj" and isinstance(old, dict) and isinstance(new, dict)):
        out.append((node.start, node.end, _dump(new)))
        return
    members = {key: (key_start, child) for key, key_start, child in node.members}
    keys = [key for key, _, _ in node.members]
    removed = [key for key in keys if key not in new]
    added = [key for key in new if key not in old]

    # Removals, run by run so that the commas stay right.
    indices = sorted(keys.index(key) for key in removed)
    runs: list = []
    for index in indices:
        if runs and runs[-1][1] == index - 1:
            runs[-1][1] = index
        else:
            runs.append([index, index])
    for first, last in runs:
        last_end = members[keys[last]][1].end
        if first > 0:
            out.append((members[keys[first - 1]][1].end, last_end, ""))
        elif last + 1 < len(keys):
            out.append((members[keys[0]][0], members[keys[last + 1]][0], ""))
        else:
            out.append((node.start + 1, node.end - 1, ""))

    for key in keys:
        if key in new and old[key] != new[key]:
            _edits(text, members[key][1], old[key], new[key], unit, out)

    if added:
        remaining = [key for key in keys if key not in removed]
        if remaining:
            last = members[remaining[-1]][1]
            indent = _line_indent(text, members[remaining[0]][0])
            multiline = "\n" in text[node.start:members[remaining[0]][0]]
            separator = (",\n" + indent) if multiline else ", "
            insert = "".join(separator + _dump(key) + ": " + _dump(new[key]) for key in added)
            out.append((last.end, last.end, insert))
        else:
            outer = _line_indent(text, node.start)
            indent = outer + unit
            body = (",\n" + indent).join(_dump(key) + ": " + _dump(new[key]) for key in added)
            out.append((node.start + 1, node.end - 1, "\n" + indent + body + "\n" + outer))


def rewrite(text: str, new: Any) -> str:
    """``text`` (a JSON document) edited to parse to ``new``.

    Members that did not change keep their text exactly; changed values are
    written compactly in place; added keys go after the last member with that
    object's indentation. Raises ``ValueError`` when the result would not
    parse to ``new`` (it never writes a guess).
    """
    old = json.loads(text)
    root = _parse(text)
    match = re.search(r'\n([ \t]+)"', text)
    unit = match.group(1) if match else "    "
    out: List[Tuple[int, int, str]] = []
    _edits(text, root, old, new, unit, out)
    out.sort(key=lambda edit: (edit[0], edit[1]), reverse=True)
    for start, end, replacement in out:
        text = text[:start] + replacement + text[end:]
    if json.loads(text) != new:
        raise ValueError("the edited text does not hold the new value")
    return text
