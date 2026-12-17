"""Fiji as a reproducible ImProcess step: one headless host per process, and a macro run on a result.

The Plugins > Fiji menu mirrors what a user does in THEIR Fiji, which can only
be recorded after the fact. A step is the other way round: ImProcess sends an
image, runs a macro text it holds, and fetches the output, so the step has
parameters (the macro and its arguments), a provenance node with the
software and the digests, and a replay, like any processor. This module is
the Qt-free part of that:

* :class:`HeadlessFiji` -- the ONE headless host of this ImProcess process,
  started on first use, reused by every run, stopped at exit (and when the
  Fiji menu's controller closes). A host that died or timed out is replaced
  by a fresh one on the next run;
* :func:`run_macro_on_result` -- send, run, fetch, close, with the output's
  calibration restored by :func:`convert.to_snapshot` (the same rules as an
  import from the menu);
* :func:`macro_grid_decision` -- whether every statement of a macro provably
  keeps every pixel where it was (the menu's grid policy,
  :data:`~imswitch.improcess.fiji.tracker.GRID_PRESERVING_COMMANDS_V1`, applied
  to the macro text, plus the statements that change no pixel);
* :func:`environment_extra` -- the host's environment reply flattened into
  provenance extras, so a replay's drift lines name the one thing that changed.
"""

from __future__ import annotations

import atexit
import hashlib
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from imswitch.improcess.fiji.convert import plan_send, to_snapshot
from imswitch.improcess.fiji.protocol import FijiLinkError
from imswitch.improcess.fiji.tracker import (
    DUPLICATE_COMMAND,
    GRID_POLICY_VERSION,
    GRID_PRESERVING_COMMANDS_V1,
    parse_run_line,
)

#: The grid rule for macro text, stored beside every decision. Bumped when the
#: statement whitelist below or the menu policy it builds on changes.
#: v2: a neutral statement's arguments must be literals (v1 accepted any
#: expression, so ``print(eval("run('Translate...', ...)"))`` passed).
MACRO_GRID_POLICY = f"{GRID_POLICY_VERSION}+macro-v2"

#: One literal argument: a quoted string, a number, true or false.
_LITERAL = (r"""\s*(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'"""
            r"|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|true|false)\s*")

#: Statements that change no pixel and no geometry: thresholds and options are
#: state for a later command (which is judged itself), print goes to the log.
#: Only with literal arguments: an expression could call eval() or a function.
_NEUTRAL_STATEMENTS = re.compile(
    r"^(?:setThreshold|resetThreshold|setOption|setBatchMode|print|setAutoThreshold)"
    rf"\s*\((?:{_LITERAL}(?:,{_LITERAL})*)?\)$"
)

#: How the step tells the user to configure Fiji when it is not.
CONFIGURE_HINT = (
    "Choose the Fiji folder with Plugins \N{RIGHTWARDS ARROW} Fiji \N{RIGHTWARDS ARROW} Fiji location\N{HORIZONTAL ELLIPSIS} "
    "(it is stored as fijiDir in improcess_options.json; set fijiPython there too when pyimagej "
    "is installed in another Python)"
)


def macro_sha256(macro: str) -> str:
    """``"sha256:<hex>"`` of the macro text as UTF-8, exactly as recorded."""
    return "sha256:" + hashlib.sha256(str(macro).encode("utf-8")).hexdigest()


def _statements(macro: str) -> list[str]:
    """Statements of ``macro`` (split at ``;`` and line ends outside strings), comments dropped."""
    out, current, quote, i = [], [], None, 0
    text = str(macro).replace("\r\n", "\n")
    while i < len(text):
        ch = text[i]
        if quote is None and text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        if quote is None and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        if quote is not None:
            current.append(ch)
            if ch == "\\" and i + 1 < len(text):
                current.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            current.append(ch)
        elif ch in ";\n":
            out.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    out.append("".join(current).strip())
    return [s for s in out if s]


def macro_grid_decision(macro: str) -> tuple[bool, str]:
    """``(True, "")`` when every statement provably keeps the pixel grid, else ``(False, why)``.

    A NECESSARY condition, like the menu's: the caller still compares the
    output's shape, axes and calibration with the input's. A statement this
    rule does not know (a variable, a loop, a plugin call) is not proven to
    keep the grid, so the output gets a fresh grid -- the answer that cannot
    make an ROI measure the wrong pixels.
    """
    for statement in _statements(macro):
        parsed = parse_run_line(statement)
        if parsed is None:
            if _NEUTRAL_STATEMENTS.match(statement):
                continue
            return False, f"{statement!r} is not known to keep every pixel where it was ({MACRO_GRID_POLICY})"
        command, options = parsed
        if command == DUPLICATE_COMMAND:
            if "range=" in options:
                return False, "Duplicate with a range keeps only part of the stack"
            continue
        if command not in GRID_PRESERVING_COMMANDS_V1:
            return False, f"{command} is not known to keep every pixel where it was ({MACRO_GRID_POLICY})"
    return True, ""


# --------------------------------------------------------------------------
# the one headless host
# --------------------------------------------------------------------------

def _default_factory():
    """A headless :class:`FijiSession` from the user's Fiji preferences (raises when not configured)."""
    from imswitch.improcess.fiji.preferences import launch_config, load_fiji_preferences
    from imswitch.improcess.fiji.session import FijiSession

    prefs = load_fiji_preferences()
    return FijiSession(launch_config(prefs), python=prefs.fijiPython or sys.executable, headless=True)


def _default_problem() -> str:
    from imswitch.improcess.fiji.preferences import availability, load_fiji_preferences

    ok, reason = availability(load_fiji_preferences())
    return "" if ok else f"Fiji is not configured for ImProcess steps: {reason}. {CONFIGURE_HINT}"


class HeadlessFiji:
    """The headless Fiji host this process's steps share; see the module docstring.

    ``factory`` makes a new (not yet started) headless session, ``problem``
    says why none can be made ("" when one can). Both default to the user's
    preferences; tests pass a fake host.
    """

    def __init__(self, factory: Callable | None = None, problem: Callable[[], str] | None = None):
        self._factory = factory or _default_factory
        self._problem = problem or _default_problem
        self._lock = threading.RLock()
        self._session = None

    def problem(self) -> str:
        """Why no step can run Fiji right now ("" when it can); cheap, starts nothing."""
        try:
            return str(self._problem() or "")
        except Exception as exc:  # noqa: BLE001 - a broken preference file is a reason, not a crash
            return f"Fiji is not configured for ImProcess steps: {exc}. {CONFIGURE_HINT}"

    @property
    def running(self) -> bool:
        session = self._session
        return session is not None and session.state == "ready"

    def session(self):
        """A ready headless session: the running one, else a new one (which can take seconds)."""
        with self._lock:
            session = self._session
            if session is not None and session.state == "ready":
                return session
            problem = self.problem()
            if problem:
                raise FijiLinkError(problem)
            if session is not None:
                session.stop()          # a dead or timed-out host: tidy it before replacing it
            session = self._factory()
            self._session = session
            session.start()
            return session

    def environment(self) -> dict:
        """The running host's environment reply (starting the host when none runs)."""
        return self.session().environment()

    def cached_environment(self) -> dict | None:
        """What the running host already reported, or None. Starts nothing and
        waits on nothing (not on a start, not on a running macro): safe on the GUI thread."""
        session = self._session
        if session is None or session.state != "ready":
            return None
        return session.cached_environment()

    def stop(self) -> None:
        """Stop the host if one runs; the next run starts a new one. Idempotent.

        Does not wait for :attr:`_lock`, which a start holds for as long as it
        takes: the session being started is taken over and stopped, and
        :meth:`FijiSession.stop` makes that start give up."""
        session, self._session = self._session, None
        if session is not None:
            session.stop()


_HEADLESS = HeadlessFiji()
atexit.register(lambda: _HEADLESS.stop())


def headless_fiji() -> HeadlessFiji:
    """This process's headless Fiji (what the ``fiji-macro`` processor uses)."""
    return _HEADLESS


def use_headless_fiji(provider: HeadlessFiji) -> HeadlessFiji:
    """Replace this process's headless Fiji (tests); returns the previous one, which is NOT stopped."""
    global _HEADLESS
    previous, _HEADLESS = _HEADLESS, provider
    return previous


def stop_headless_fiji() -> None:
    _HEADLESS.stop()


def environment_extra(environment: dict) -> dict:
    """The host's environment reply as flat provenance extras (``fiji.<what>``).

    Flat, so a replay's drift line names the one thing that changed
    (``fiji.ij1: '1.54f' then, '1.54g' now``) instead of quoting two dicts.
    """
    java = environment.get("java") or {}
    jar = environment.get("ij_jar") or {}
    return {
        "fiji.imagej": environment.get("imagej"),
        "fiji.ij1": environment.get("ij1"),
        "fiji.java": " ".join(str(java.get(k)) for k in ("vendor", "version") if java.get(k)) or None,
        "fiji.ij_jar": jar.get("name"),
        "fiji.ij_jar_sha256": jar.get("sha256"),
        "fiji.host_python": environment.get("host_python"),
        "fiji.host_packages": dict(environment.get("host_packages") or {}),
        "fiji.update_sites": [
            {k: site.get(k) for k in ("name", "url", "timestamp", "active") if k in site}
            for site in (environment.get("update_sites") or [])
        ],
        "fiji.dir": environment.get("fiji_dir"),
    }


# --------------------------------------------------------------------------
# one macro on one result
# --------------------------------------------------------------------------

@dataclass
class MacroStepOutput:
    """What :func:`run_macro_on_result` brings back."""

    data: np.ndarray
    axis_labels: list
    axis_scales: list
    scale_unit: str
    channel_names: list | None
    in_place: bool
    return_value: str | None
    log: str
    notes: list = field(default_factory=list)


def run_macro_on_result(session, result, macro: str, args: str = "", *, timeout_s=None,
                        poll: Callable[[], None] = lambda: None) -> MacroStepOutput:
    """Send ``result`` to the headless ``session``, run ``macro`` on it, fetch the output.

    The output is the image that was current when the macro ended (the input
    itself for an in-place macro). Every image the run opened is closed again,
    also on failure, so a long-lived host does not fill its heap. The
    calibration comes back by :func:`convert.to_snapshot`'s rules (units
    normalised, origin and unknown time units noted).
    """
    from imswitch.improcess.fiji.session import DEFAULT_TIMEOUT

    plan = plan_send(result)
    image_id = session.send(plan)
    opened = [image_id]
    try:
        poll()
        run = session.run_macro(image_id, macro, args, interrupt=poll,
                                timeout_s=DEFAULT_TIMEOUT if timeout_s is None else timeout_s)
        opened.extend(i for i in run.new_ids if i not in opened)
        if run.output_id is None:
            raise RuntimeError("the macro left no current image, so there is no output to fetch")
        if run.output_id not in opened:
            raise RuntimeError(
                f"the macro ended on image {run.output_id}, which it neither received nor opened; "
                "select the output image (selectImage) before the macro ends"
            )
        poll()
        data, desc = session.fetch(run.output_id)
        snapshot, notes = to_snapshot(desc, data, sent=session.sent.get(image_id))
    finally:
        for opened_id in opened:
            try:
                session.close_image(opened_id)
            except FijiLinkError:
                pass            # a dead host holds no images any more
    extra = [i for i in run.new_ids if i != run.output_id]
    if extra:
        notes.append(f"the macro opened {len(extra)} other image(s); they were closed and not kept")
    meta = snapshot.metadata
    return MacroStepOutput(
        data=snapshot.data,
        axis_labels=list(meta["axis_labels"]),
        axis_scales=[float(v) for v in snapshot.scale],
        scale_unit=str(meta["scale_unit"]),
        channel_names=list(meta["channel_names"]) if meta.get("channel_names") else None,
        in_place=run.output_id == image_id,
        return_value=run.return_value,
        log=run.log,
        notes=[*(f"on send: {n}" for n in plan.notes), *notes],
    )


__all__ = [
    "CONFIGURE_HINT", "MACRO_GRID_POLICY", "HeadlessFiji", "MacroStepOutput", "environment_extra",
    "headless_fiji", "macro_grid_decision", "macro_sha256", "run_macro_on_result", "stop_headless_fiji",
    "use_headless_fiji",
]
