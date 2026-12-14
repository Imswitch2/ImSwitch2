"""One condition for every graph that decides: does this value pass?

A condition is a small set of parameters read against what a port carries:

- **points**: at least ``min_count`` of them (1 when not given);
- **a value**: within ``min``..``max`` (either end open when not given);
- **an event**: it fired;
- anything else: it is there.

``invert`` turns the answer round. There is no expression language: a number
to test is computed by a step (a processor, the Python step) and the
condition compares it. The smart pipeline's ``condition`` gate is this
function; a workflow step that branches or repeats reads the same parameters,
so a condition written for one reads the same in the other.

Qt-free and hardware-free.
"""

from __future__ import annotations

#: The parameters a condition reads; any other key is not the condition's.
CONDITION_PARAMS = ("min", "max", "min_count", "invert")


def normalise_condition(params: dict, *, owner: str = "condition") -> dict:
    """``params`` with the condition's own keys in their types (``min`` and
    ``max`` numbers, ``min_count`` a whole number of at least 0, ``invert``
    a yes/no), in place and returned. A bound that is not a number is refused
    with ``owner`` named."""
    for key in ("min", "max"):
        if params.get(key) is not None:
            try:
                params[key] = float(params[key])
            except (TypeError, ValueError):
                raise ValueError(f"{owner}: {key} must be a number, got {params[key]!r}") from None
    if params.get("min_count") is not None:
        try:
            params["min_count"] = max(0, int(params["min_count"]))
        except (TypeError, ValueError):
            raise ValueError(f"{owner}: min_count must be a whole number, got {params['min_count']!r}") from None
    if "invert" in params:
        params["invert"] = bool(params["invert"])
    return params


def evaluate_condition(value, params: dict | None = None) -> tuple[bool, str]:
    """Whether ``value`` passes the condition ``params`` describe, and why,
    in words for a log (``"3 point(s), need 1"``, ``"inverted: not fired"``)."""
    # Imported here: the smart pipeline package reads this module while it
    # is itself being imported (its gate normalises with normalise_condition).
    from imswitch.imcommon.model.smartpipeline.frames import fired_of, kind_of, points_of, value_of

    params = params or {}
    kind = kind_of(value)
    if kind == "points":
        count = int(points_of(value).shape[0])
        need = int(params.get("min_count", 1) or 0)
        holds = count >= need
        reason = f"{count} point(s), need {need}"
    elif kind == "value":
        number = value_of(value)
        low, high = params.get("min"), params.get("max")
        holds = (low is None or number >= low) and (high is None or number <= high)
        reason = f"{number:g} in [{low}, {high}]"
    elif kind == "event":
        holds = bool(fired_of(value))
        reason = "fired" if holds else "not fired"
    else:
        holds = bool(value is not None)
        reason = kind
    if params.get("invert"):
        holds = not holds
        reason = f"inverted: {reason}"
    return holds, reason


__all__ = ["CONDITION_PARAMS", "evaluate_condition", "normalise_condition"]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
