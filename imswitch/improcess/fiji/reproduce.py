"""Turn what a user did in their Fiji into a reproducible step, and prove it reproduces.

An image taken back from the user's Fiji (Plugins > Fiji) carries the history
the tracker could rebuild: the menu commands, their options, which image each
ran on (:mod:`.tracker`, ``details["fiji_history"]`` on the import node). That
is a record, not a recipe -- but when it is a complete, linear chain of
recorded commands starting from the image ImSwitch sent, it *is* a macro:
:func:`macro_from_history` writes it, or says why it cannot.

The macro is then run as a ``fiji-macro`` step on the same input, in
ImProcess's own headless Fiji, and the output is compared with the imported
pixels (:func:`imswitch.improcess.workflows.verify.compare_arrays`). Only a
match is offered as the reproducible version of the import: a macro that
gives other pixels (a command whose result depends on something the record
does not hold -- a selection, an ROI Manager, a random seed) is reported with
how far apart they are, and the import stays what it was.

Qt-free.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = ["macro_from_history"]


def _quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def macro_from_history(history: Mapping[str, Any] | None) -> tuple[str | None, str]:
    """``(macro, "")`` for a history that is a complete linear chain from the
    sent image, else ``(None, why not)``."""
    if not history:
        return None, "the import records no Fiji history"
    if history.get("origin") != "sent":
        return None, "the image did not start as one ImSwitch sent, so there is no input to run it on"
    if history.get("completeness") != "recorded":
        return None, f"the history is {history.get('completeness', 'unknown')}: not every command was recorded"
    if history.get("unrecorded") not in ("none observed",):
        notes = "; ".join(history.get("unrecorded_notes") or []) or str(history.get("unrecorded"))
        return None, f"something changed the image that the recorder did not see ({notes})"
    steps = list(history.get("steps") or [])
    if not steps:
        return None, "nothing was done to the image in Fiji"
    current = history.get("origin_id")
    lines = ["// Rebuilt from what Fiji recorded when the image was taken back into ImProcess."]
    for number, step in enumerate(steps, 1):
        command = step.get("command")
        if step.get("completeness") != "recorded" or command is None:
            return None, f"step {number} ({command or '?'}) was not fully recorded"
        if step.get("options") is None:
            return None, f"step {number} ({command}): its options were not recorded"
        if step.get("input_id") != current:
            return None, (f"step {number} ({command}) ran on image {step.get('input_id')}, not on the result of "
                          f"the step before ({current}): the history branches")
        options = str(step["options"]).strip()
        lines.append(f"run({_quote(command)}, {_quote(options)});" if options else f"run({_quote(command)});")
        current = step.get("input_id") if step.get("in_place") else step.get("output_id")
    if current != history.get("image_id"):
        return None, f"the chain ends on image {current}, not on the imported image {history.get('image_id')}"
    return "\n".join(lines) + "\n", ""
