"""A panel value that follows the selected input unless the user edited it.

One small state machine for every parameter panel that shows what the
selected file says (MoNaLISA's pixel size, SNOUTY's geometry): the value of
an unedited field follows each newly selected input (and goes back to the
plugin default when the input gives none, never keeping the previous file's
value); a value the user edited stays and is the one that runs; the hint says
which of the two is shown. The panel owns the widget; this owns the rule.
"""

from __future__ import annotations


class FollowsInput:
    """The follow/edited state and the hint text of one parameter."""

    def __init__(self, default, *, label: str, unit: str = ""):
        self.default = default
        self.label = label
        self.unit = unit
        self.edited = False
        self.file_value = None
        self.file_source = ""

    def follow(self, value, source: str = ""):
        """A newly selected input says ``value`` (``None``: it gives none).
        Returns what the field should show now, or ``None`` when the user's
        own value stays."""
        self.file_value, self.file_source = (value, source) if value is not None else (None, "")
        return None if self.edited else self.target

    @property
    def target(self):
        """What the file gives, else the plugin default."""
        return self.file_value if self.file_value is not None else self.default

    def mark_edited(self) -> None:
        self.edited = True

    def reset(self):
        """Hand the field back to the file; returns the value to show."""
        self.edited = False
        return self.target

    def state(self) -> str:
        """``"edited"``, ``"file"`` or ``"default"``: what the shown value is."""
        if self.edited:
            return "edited"
        return "file" if self.file_value is not None else "default"

    def _number(self, value) -> str:
        text = f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)
        return f"{text} {self.unit}" if self.unit else text

    def hint(self, shown, *, reset_hint: str = "") -> str:
        """Where the shown value comes from, in one line."""
        head = f"{self.label} {self._number(shown)}"
        if self.edited:
            if self.file_value is not None:
                tail = f"set by you; the file says {self._number(self.file_value)} ({self.file_source})"
                return f"{head}: {tail}. {reset_hint}" if reset_hint else f"{head}: {tail}"
            return f"{head}: set by you; the file gives none"
        if self.file_value is not None:
            return f"{head}: from the file ({self.file_source})"
        return f"{head}: the default (assumed; the file gives none)"

    def marker(self) -> str:
        """A short suffix for a label: where the value comes from."""
        return {"edited": "set by you", "file": "from file", "default": "default"}[self.state()]
