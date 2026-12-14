"""Everything the user should know about how ImControl started, in one list.

Two levels, nothing else:

``error``    something the setup declares is missing: a device that is not
             connected, a device replaced by a mock because the real one
             failed, a panel that could not start.
``warning``  something works, but not as configured: a saved setting, a
             calibration or a saved value that was not applied, a fallback
             (a camera opened another way than configured), a default scan
             that was not found, a setup-file value replaced by its default.

The collector is Qt-free and knows no view. Its sources are either
*recomputed* (devices, panels, laser calibrations: :meth:`setSource`, so a
reconnect that succeeds removes its error) or *reported* once by whatever
produced them (:meth:`report`). Listeners are told whenever the list
changes; ImConMainController shows it on the viewer's welcome background,
in the window notice and in the Hardware status window.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, List, Tuple

from .startup_report import startupIssues

ERROR = "error"
WARNING = "warning"
LEVELS = (ERROR, WARNING)

#: Where a message came from; recomputed sources replace their messages.
SOURCE_DEVICES = "devices"
SOURCE_PANELS = "panels"
SOURCE_CALIBRATIONS = "calibrations"
SOURCE_SETTINGS = "settings"
SOURCE_SETUP_FILE = "setup file"
SOURCE_SCAN = "scan"


@dataclass(frozen=True)
class StartupMessage:
    """One line of the start-up report."""

    level: str          # ERROR or WARNING
    title: str          # short: a device or panel name, "Not applied", ...
    text: str           # one line
    detail: str = ""    # the whole story (tooltip, log)
    source: str = ""

    @property
    def key(self):
        return (self.source, self.level, self.title, self.text)

    @property
    def line(self) -> str:
        word = "Error" if self.level == ERROR else "Warning"
        detail = " ".join((self.detail or "").split())
        if detail.startswith(f"{self.title} ") or detail.startswith(f"{self.title}:"):
            return f"{word} - {detail}"      # the detail already says it all
        text = f"{word} - {self.title}: {self.text}"
        if detail and detail not in text:
            text += f" [{detail[:240]}{'...' if len(detail) > 240 else ''}]"
        return text

    def row(self) -> Tuple[str, str, str, str]:
        """Plain data for the view: ``(level, title, text, detail)``."""
        return (self.level, self.title, self.text, self.detail or self.text)


def deviceMessages(statuses) -> Tuple[StartupMessage, ...]:
    """Errors for the devices that failed (:func:`startupIssues`) and a
    warning for each device whose status carries a ``warning`` text (a
    fallback, e.g. a camera opened by list index because its configured
    serial was not found). ``warning`` is optional on a status."""
    messages = []
    for issue in startupIssues(statuses):
        if issue.state == "warning":
            continue   # a running device with a warning: the loop below
        if issue.state == "mock":
            text = "running on a MOCK instead of the real device"
        else:
            text = "not connected"
        # The status summary often repeats the state ("Stage not connected").
        summary = " ".join((issue.summary or "").split())
        if summary and "not connected" not in summary.casefold() \
                and "mock" not in summary.casefold():
            text += f" - {summary}"
        messages.append(StartupMessage(
            ERROR, issue.name, " ".join(text.split()), detail=issue.line,
            source=SOURCE_DEVICES))
    for status in statuses:
        warning = getattr(status, "warning", None)
        if isinstance(warning, str) and warning.strip():
            name = getattr(status, "name", "") or "Device"
            messages.append(StartupMessage(
                WARNING, str(name), " ".join(warning.split()), detail=warning.strip(),
                source=SOURCE_DEVICES))
    return tuple(messages)


def panelMessages(failedPanels, displayName: Callable[[str], str] = str
                  ) -> Tuple[StartupMessage, ...]:
    """An error for each panel left out at start-up (``{key: error}``)."""
    return tuple(
        StartupMessage(ERROR, f"{displayName(key)} panel", "could not start; left out",
                       detail=f"{displayName(key)} panel: {error}", source=SOURCE_PANELS)
        for key, error in sorted((failedPanels or {}).items()))


def laserCalibrationMessages(lasersManager) -> Tuple[StartupMessage, ...]:
    """A warning for each laser whose configured power calibration is not
    applied (the laser runs on raw units)."""
    if lasersManager is None:
        return ()
    from imswitch.imcontrol.model.calibrations import resolution_of
    messages = []
    try:
        lasers = list(lasersManager)
    except Exception:
        return ()
    for name, manager in lasers:
        try:
            resolution = resolution_of(manager)
        except Exception:
            continue
        if not resolution.failed:
            continue
        units = getattr(manager, "rawValueUnits", "") or ""
        messages.append(StartupMessage(
            WARNING, f"Laser {name}",
            f"calibration not applied; runs on raw units{f' ({units})' if units else ''}",
            detail=f"{resolution.requested or 'The configured calibration'}: {resolution.error}",
            source=SOURCE_CALIBRATIONS))
    return tuple(messages)


class StartupMessages:
    """The start-up report: messages per source, errors first."""

    def __init__(self):
        self._sources = {}       # source -> tuple of messages, in insertion order
        self._listeners = []
        self._dismissed = set()  # (level, title, text) the user dismissed

    # -- producers -----------------------------------------------------------

    def setSource(self, source: str, messages: Iterable[StartupMessage]) -> bool:
        """Replace everything ``source`` said; True when the list changed."""
        new = _unique(StartupMessage(m.level, m.title, m.text, m.detail, source)
                      for m in messages)
        if self._sources.get(source, ()) == new:
            return False
        if new:
            self._sources[source] = new
        else:
            self._sources.pop(source, None)
        # A dismissed message that went away is forgotten: when the same
        # problem comes back (a device fails again) it is shown again.
        self._dismissed &= {_shown(m) for ms in self._sources.values() for m in ms}
        self._changed()
        return True

    def report(self, level: str, title: str, text: str, detail: str = "",
               source: str = "") -> StartupMessage:
        """Add one message (a duplicate is ignored)."""
        if level not in LEVELS:
            raise ValueError(f"unknown start-up message level {level!r}")
        message = StartupMessage(level, str(title), " ".join(str(text).split()),
                                 str(detail or ""), source)
        existing = self._sources.get(source, ())
        if message.key not in {m.key for m in existing}:
            self._sources[source] = existing + (message,)
            self._changed()
        return message

    def dismiss(self, rows=None) -> int:
        """Hide messages the user has read: ``rows`` as :meth:`rows` gives
        them (only level, title and text count), or everything shown when
        None. The devices keep their state; a dismissed message returns when
        its problem went away and came back. Returns how many were hidden."""
        shown = {_shown(m) for m in self.messages()}
        wanted = shown if rows is None else {tuple(row[:3]) for row in rows} & shown
        if not wanted:
            return 0
        self._dismissed |= wanted
        self._changed()
        return len(wanted)

    def dismissedCount(self) -> int:
        return len(self._dismissed)

    # -- readers -------------------------------------------------------------

    def messages(self) -> Tuple[StartupMessage, ...]:
        everything = _unique(m for messages in self._sources.values() for m in messages
                             if _shown(m) not in self._dismissed)
        return tuple(sorted(everything, key=lambda m: LEVELS.index(m.level)))

    def count(self, level: str) -> int:
        return sum(1 for m in self.messages() if m.level == level)

    def rows(self) -> List[Tuple[str, str, str, str]]:
        return [m.row() for m in self.messages()]

    def addListener(self, listener: Callable[["StartupMessages"], None]) -> None:
        self._listeners.append(listener)

    def _changed(self):
        for listener in list(self._listeners):
            try:
                listener(self)
            except Exception:
                pass


def _shown(message) -> tuple:
    """What the user sees of a message (a row without its detail)."""
    return (message.level, message.title, message.text)


def _unique(messages) -> tuple:
    seen, unique = set(), []
    for message in messages:
        if message.key not in seen:
            seen.add(message.key)
            unique.append(message)
    return tuple(unique)


def startupHeading(messages) -> str:
    """``"Start-up: 2 errors, 1 warning"``; empty when there is nothing."""
    errors = sum(1 for m in messages if m.level == ERROR)
    warnings = sum(1 for m in messages if m.level == WARNING)
    parts = []
    if errors:
        parts.append(f"{errors} error{'s' if errors != 1 else ''}")
    if warnings:
        parts.append(f"{warnings} warning{'s' if warnings != 1 else ''}")
    return "Start-up: " + ", ".join(parts) if parts else ""


def startupMessagesNoticeText(issues, failedPanels=(), warnings: int = 0) -> str:
    """The window's one-line notice: the devices (:func:`startupNoticeText`
    wording), the panels that could not start and the number of warnings."""
    from .startup_report import startupNoticeText
    text = startupNoticeText(issues)
    panels = sorted(failedPanels or ())
    if panels:
        text = (text.rstrip(".") + ". " if text else "Hardware: ") + (
            f"{len(panels)} panel{'s' if len(panels) != 1 else ''} could not start "
            f"({', '.join(panels)}); see the log.")
    if warnings:
        count = f"{warnings} warning{'s' if warnings != 1 else ''}"
        if text:
            text = text.rstrip(".") + f". {count} (not as configured)."
        else:
            text = f"Start-up: {count} (not as configured); see Hardware \u2192 Hardware status."
    return text


def formatStartupMessages(messages) -> str:
    """Multi-line text for the notice's tooltip and the log."""
    return "\n".join(message.line for message in messages)
