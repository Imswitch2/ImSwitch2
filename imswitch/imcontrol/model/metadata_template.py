"""The fields a lab wants written into every recording: sample, user, project, condition.

A **metadata template** is a list of fields the operator fills in under
*File > Session notes…*, beside the free-text note. Each value is published as
the shared attribute ``notes:<key>`` -- the category the free-text note
already uses -- so it reaches every file format the way the note does
(HDF5/Zarr metadata groups, OME-TIFF annotations). A field marked
``required`` that is empty when a recording or snap that writes a file
starts refuses it, with the names of the missing fields: a file without its
sample name is not written.

The template is a property of the computer (the lab's practice), not of the
setup, so it lives in the user folder's config directory as
``metadata_template.json``::

    {"fields": [
      {"key": "sample", "label": "Sample", "required": true},
      {"key": "user", "label": "Operator", "required": true},
      {"key": "condition", "label": "Condition", "choices": ["control", "treated"]},
      {"key": "notes_id", "label": "Notebook page"}
    ]}

Like the note, the values are for this session only: tomorrow's sample is
not today's. Qt-free.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

__all__ = [
    "FIELD_CATEGORY", "MetadataField", "MetadataTemplate", "MetadataTemplateError", "default_template_path",
    "load_template", "missing_required", "refusal", "choice_problem", "published_values",
]

#: The shared-attribute category of the values: the session note's.
FIELD_CATEGORY = "notes"
#: Keys a template field may not take: the free-text note's own.
_RESERVED_KEYS = frozenset({"session"})
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")


class MetadataTemplateError(ValueError):
    """The template file cannot be used; the message says what is wrong."""


@dataclass(frozen=True)
class MetadataField:
    key: str
    label: str = ""
    required: bool = False
    #: When given, the value must be one of these (a drop-down).
    choices: tuple[str, ...] = ()
    help: str = ""

    def __post_init__(self):
        if not isinstance(self.key, str) or not _KEY.match(self.key):
            raise MetadataTemplateError(
                f"field key {self.key!r}: letters, digits and _ only, starting with a letter, at most 41 characters")
        if self.key in _RESERVED_KEYS:
            raise MetadataTemplateError(f"field key {self.key!r} is taken by the free-text note")
        object.__setattr__(self, "label", str(self.label or self.key))
        object.__setattr__(self, "choices", tuple(str(c) for c in (self.choices or ())))

    @property
    def attribute(self) -> tuple[str, str]:
        """The shared-attribute key the value is published under."""
        return (FIELD_CATEGORY, self.key)


@dataclass(frozen=True)
class MetadataTemplate:
    fields: tuple[MetadataField, ...] = ()
    #: Where it came from ("" for none), for messages.
    source: str = ""
    problems: tuple[str, ...] = field(default_factory=tuple)

    @property
    def required(self) -> tuple[MetadataField, ...]:
        return tuple(f for f in self.fields if f.required)


def default_template_path() -> str:
    from imswitch.imcommon.model import dirtools

    return os.path.join(dirtools.UserFileDirs.Config, "metadata_template.json")


def load_template(path: Optional[str] = None) -> MetadataTemplate:
    """The template at ``path`` (default: the user folder's), or an empty one.

    A missing file is no template. A file that cannot be read, or a field
    that is invalid, is reported in ``problems`` and left out -- never a
    crash at startup; duplicate keys keep the first.
    """
    path = path or default_template_path()
    if not os.path.exists(path):
        return MetadataTemplate(source="")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        return MetadataTemplate(source=path, problems=(f"{path} cannot be read: {error}",))
    entries = data.get("fields") if isinstance(data, Mapping) else None
    if not isinstance(entries, list):
        return MetadataTemplate(source=path, problems=(f'{path} has no "fields" list',))
    fields, problems, seen = [], [], set()
    for index, entry in enumerate(entries):
        try:
            if not isinstance(entry, Mapping):
                raise MetadataTemplateError("not an object")
            required = entry.get("required", False)
            if not isinstance(required, bool):
                # bool("false") is True: only a real JSON boolean counts
                problems.append(f'{path}: field {index + 1}: "required" must be true or false, '
                                f"not {required!r}; the field is not required")
                required = False
            item = MetadataField(key=entry.get("key"), label=entry.get("label", ""),
                                 required=required,
                                 choices=tuple(entry.get("choices") or ()), help=str(entry.get("help", "")))
        except (MetadataTemplateError, TypeError) as error:
            problems.append(f"{path}: field {index + 1}: {error}")
            continue
        if item.key in seen:
            problems.append(f"{path}: field {index + 1}: the key {item.key!r} is used twice; the first counts")
            continue
        seen.add(item.key)
        fields.append(item)
    return MetadataTemplate(tuple(fields), path, tuple(problems))


def missing_required(template: MetadataTemplate, values: Mapping[Any, Any]) -> list[str]:
    """Labels of the required fields that are empty in ``values`` (shared attributes)."""
    missing = []
    for item in template.required:
        value = values.get(item.attribute)
        if value is None or not str(value).strip():
            missing.append(item.label)
    return missing


def refusal(template: MetadataTemplate, values: Mapping[Any, Any]) -> str:
    """Why a file may not be written now ("" when it may)."""
    missing = missing_required(template, values)
    if not missing:
        return ""
    names = ", ".join(missing)
    return (f"Fill in {names} under File > Session notes… before recording: the metadata template "
            f"({template.source}) requires {'it' if len(missing) == 1 else 'them'} in every file.")


def choice_problem(item: MetadataField, value: Any) -> str:
    """Why ``value`` is not one of the field's choices ("" when it is or the field has none)."""
    text = "" if value is None else str(value)
    if item.choices and text and text not in item.choices:
        return f"{item.label}: {text!r} is not one of {', '.join(item.choices)}"
    return ""


def published_values(template: MetadataTemplate, values: Mapping[Any, Any]) -> dict[str, str]:
    """``{key: value}`` of the template's fields as currently published."""
    return {item.key: str(values.get(item.attribute) or "") for item in template.fields}


def keys(template: MetadataTemplate) -> Sequence[str]:
    return [item.key for item in template.fields]
