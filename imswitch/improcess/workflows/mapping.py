"""Running a ``map`` or ``fold`` step: a sub-workflow once per index, the outputs stacked.

Auto-indexing (:mod:`~imswitch.improcess.model.iteration`) loops *one* plugin
over the axes in front of its core dims. A ``map`` loops a *group* of steps --
deskew, crop, reconstruct -- over one named axis, for a chain whose
intermediates are only wanted frame by frame. It stays a DAG: the body is a
fixed list of steps, the number of indices is the length of the axis, and the
provenance records the body once with ``iterated_over``, never a node per
index, so a replay runs the same map again.

Each index runs the body through :func:`~imswitch.improcess.workflows.runner.run`
itself -- the same paths, checks and provenance as any workflow -- with the
slice and the broadcast outer results *bound* as results: the body is
prefixed with stand-in steps that are never run, only bound.

A ``fold`` is the same loop with one more binding: ``$carry``, the value the
previous index left on the body port ``carry.next`` (at the first index,
``carry.init``). Its indices therefore run strictly in order; everything
else -- slicing, stacking, the memory guard, progress, cancel, the one
provenance node -- is the map's.
"""

from __future__ import annotations

import numpy as np

from imswitch.improcess.workflows.steps import (
    CARRY_PORT,
    CARRY_STEP,
    DEFAULT_PORT,
    ITEM_REF,
    ITEM_STEP,
    Fold,
    Map,
    Process,
    Ref,
    Source,
    Workflow,
    WorkflowError,
)

#: The stand-in source the bound stand-ins hang from (never opened).
_ROOT = "_map_root"


def _standin(step_id: str, ports: list[str]) -> Process:
    """A step that is bound to a result and never run; it only has to
    validate, with the ports the body reads from it."""
    names = ", ".join(port for port in ports if port) or DEFAULT_PORT
    return Process(step_id, "python", {"code": "out = data\n", "ports": names}, inputs=[_ROOT])


def slice_along(result, axis_label: str, index: int):
    """``result`` at ``index`` of its ``axis_label`` axis, as a result without that axis."""
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.model.labels_result import LabelsResult
    from imswitch.improcess.model.result_source import slice_attrs

    labels = list(getattr(result, "axis_labels", None) or [])
    axis = labels.index(axis_label)
    key = (slice(None),) * axis + (int(index),)
    piece = np.asarray(result.data[key])
    scales = list(getattr(result, "axis_scales", None) or [1.0] * len(labels))
    rest_labels = labels[:axis] + labels[axis + 1:]
    rest_scales = scales[:axis] + scales[axis + 1:]
    name = f"{result.name} [{axis_label}={index + 1}/{np.shape(result.data)[axis]}]"
    unit = getattr(result, "scale_unit", "px")
    if getattr(result, "kind", "image") == "labels":
        made = LabelsResult(name, piece, rest_labels, axis_scales=rest_scales, scale_unit=unit)
    else:
        made = ArrayProcessingResult(name, piece, rest_labels, axis_scales=rest_scales, scale_unit=unit)
    made.attrs = slice_attrs(getattr(result, "attrs", None) or {})
    return made


def run_map(step: Map, report, registry, *, logger=None, progress=None, cancel=None):
    """Run ``step`` against the results in ``report``; returns the stacked output."""
    return run_loop(step, report, registry, logger=logger, progress=progress, cancel=cancel)[DEFAULT_PORT]


def run_loop(step: Map, report, registry, *, logger=None, progress=None, cancel=None) -> dict:
    """Run a map or fold against the results in ``report``; returns
    ``{port: result}``: ``out`` (the stacked output) and, for a fold,
    ``carry`` (the value ``carry.next`` had after the last index)."""
    from imswitch.improcess.model import iteration
    from imswitch.improcess.model.core_dims import CoreMatch
    from imswitch.improcess.model.provenance import (
        _attach,
        _describe,
        _graphs_of,
        make_node,
        merge_nodes,
        output_ref,
    )
    from imswitch.improcess.workflows.runner import run

    folding = isinstance(step, Fold)
    source = report.result(step.input)
    labels = list(getattr(source, "axis_labels", None) or [])
    if step.over not in labels:
        raise WorkflowError(
            f"{step.id}: the input has no {step.over!r} axis to {step.kind} over (its axes are {', '.join(labels)})"
        )
    axis = labels.index(step.over)
    count = int(np.shape(source.data)[axis])
    outer = step.outer_refs()
    # One stand-in per outer step the body reads, bound to that step's
    # results (every port the body names).
    outer_ports: dict[str, list[str]] = {}
    for ref in outer:
        outer_ports.setdefault(ref.step, [])
        if ref.port and ref.port not in outer_ports[ref.step]:
            outer_ports[ref.step].append(ref.port)
    outer_bindings = {}
    for step_id, ports in outer_ports.items():
        if ports:
            outer_bindings[step_id] = {port: report.result(Ref(step_id, port)) for port in ports}
        else:
            outer_bindings[step_id] = report.result(Ref(step_id))
    standins = [Source(_ROOT)]
    standins += [_standin(ITEM_STEP, [])]
    if folding:
        standins += [_standin(CARRY_STEP, [])]
    standins += [_standin(step_id, ports) for step_id, ports in outer_ports.items()]
    body = Workflow(f"{step.id}-body", [*standins, *step.body])

    init = None
    if folding:
        init_ref = step.init_ref
        if init_ref is not None:
            init = report.result(init_ref)
        elif step.carry.get("init") != ITEM_REF:
            raise WorkflowError(f"{step.id}: carry.init is not set (write 'init: $item' or 'init: <step>')")
    carry = init
    outputs = []
    body_records: list[dict] = []        # per index: body step id -> its provenance node
    for index in range(count):
        iteration.check_cancelled(cancel)
        item = slice_along(source, step.over, index)
        bindings = {ITEM_STEP: item, **outer_bindings}
        if folding:
            if index == 0 and carry is None:
                carry = item                    # init: $item -- the first slice itself
            bindings[CARRY_STEP] = carry
        with run(body, registry=registry, bindings=bindings, logger=logger, cancel=cancel,
                 write_saves=False) as inner:
            produced = inner.result(step.output)
            if folding:
                nxt = step.next_ref
                carry = _checked_carry(step, carry, inner.result(nxt) if nxt is not None else carry, index, count)
            body_records.append(_body_nodes(step, inner))
        if index == 0:
            iteration.guard_memory(produced, count, f"{step.kind} {step.id!r}")
        outputs.append(produced)
        if progress is not None:
            progress(index + 1, count, f"{step.over}={index + 1}/{count}")
    iteration.check_cancelled(cancel)

    scales = list(getattr(source, "axis_scales", None) or [])
    match = CoreMatch(loop_labels=(step.over,), loop_shape=(count,),
                      core_labels=tuple(labels[:axis] + labels[axis + 1:]))
    stacked = iteration.stack_results(outputs, match, loop_scales=[scales[axis]] if len(scales) > axis else None)

    # One node for the whole map: the body as it was written, what was
    # looped over, and the inputs it read (the mapped one first).
    consumed = [source] + [
        value for binding in outer_bindings.values()
        for value in (binding.values() if isinstance(binding, dict) else [binding])
    ]
    broadcast = {}
    position = 1
    for step_id, binding in outer_bindings.items():
        if isinstance(binding, dict):
            broadcast[step_id] = {port: position + offset for offset, port in enumerate(binding)}
            position += len(binding)
        else:
            broadcast[step_id] = position
            position += 1
    body_steps, varying, reasons = _summarise_body(body_records)
    extra = {
        "label": f"{step.kind} over {step.over}",
        "body": step.to_dict()["body"],
        "body_steps": body_steps,
        "broadcast": broadcast,
        "iterated_over": {step.over: count},
    }
    if folding:
        # The carry as written; an outer init is also an input of the node
        # (its last one), so the graph links to what the first index read.
        extra["carry"] = {"init": step.carry.get("init"), "next": step.carry["next"]}
        if init is not None:
            extra["carry"]["init_input"] = len(consumed)
            consumed.append(init)
    if varying:
        extra["body_params_by_index"] = varying
    node_id, node = make_node(
        step.kind,
        params={"over": step.over, "output": str(step.output)},
        inputs=[output_ref(item) for item in consumed],
        input_labels=[_describe(item) for item in consumed],
        outputs=step.ports,
        extra=extra,
    )
    if reasons:
        # A body step that cannot be replayed makes the whole map
        # unreplayable, for the same reason, as it would on its own.
        node["replayable"] = False
        node["reasons"] = list(dict.fromkeys([*(node.get("reasons") or []), *reasons]))
    ancestors = merge_nodes(*(graph.get("nodes", {}) for graph in _graphs_of(consumed)))
    nodes = merge_nodes(ancestors, {node_id: node})
    _attach(stacked, nodes, node_id, DEFAULT_PORT)
    produced_ports = {DEFAULT_PORT: stacked}
    if folding:
        last = _own_copy(carry)
        _attach(last, nodes, node_id, CARRY_PORT)
        produced_ports[CARRY_PORT] = last
    return produced_ports


#: Kinds whose shape is the content's grid: a carried one must keep it.
_GRID_KINDS = ("image", "labels", "composite", "rgb")


def _checked_carry(step: Fold, before, after, index: int, count: int):
    """``after`` if it may follow ``before`` as ``$carry``: the same kind,
    and for an image the same shape. A fold's carry is one thing changing
    over the loop, not a different thing at each index."""
    from imswitch.improcess.model.result import result_kind

    where = f"{step.id}: at {step.over}={index + 1}/{count}, carry.next {step.carry['next']!r}"
    was, now = result_kind(before), result_kind(after)
    if was != now:
        raise WorkflowError(f"{where} made a {now} result, but $carry holds {was} results (from carry.init); "
                            "a fold hands one kind of result from index to index")
    if now in _GRID_KINDS:
        old, new = np.shape(before.data), np.shape(after.data)
        if old != new:
            raise WorkflowError(f"{where} changed the shape of $carry from {old} to {new}; a fold carries an "
                                "image of one shape (crop or pad it to a fixed size in the body)")
    return after


def _own_copy(result):
    """``result`` as a result of its own: a new uid and metadata, so attaching
    a node to it does not touch the result it came from (an outer ``init``
    is still that step's result)."""
    import copy

    from imswitch.imcommon.algorithms.spatial_frame import mint_uid

    made = copy.copy(result)
    made.metadata = dict(getattr(result, "metadata", None) or {})
    if hasattr(result, "result_uid"):
        made.result_uid = mint_uid("result")
    return made


#: What a body step's own provenance node contributes to the map's record:
#: who ran (plugin and version), with what (its parameters, encoded by the
#: plugin's own codec, so exactly as a standalone step would record them),
#: and whether that can be replayed.
_BODY_NODE_KEYS = ("op", "plugin_id", "plugin_version", "params_version", "params", "replayable",
                   "reasons", "iterated_over", "iterate", "restriction", "environment")


def _body_nodes(step: Map, inner) -> dict[str, dict]:
    """``{body step id: its node}`` for one index, from the inner run's results."""
    from imswitch.improcess.model.provenance import output_node

    found: dict[str, dict] = {}
    for body_step in step.body:
        for port in inner.ports_of(body_step.id):
            node = output_node(inner.result(Ref(body_step.id, port)))
            if node:
                found[body_step.id] = {key: node[key] for key in _BODY_NODE_KEYS if key in node}
                break
    return found


def _summarise_body(records: list[dict]) -> tuple[dict, dict, list[str]]:
    """The body steps as recorded at the first index; the parameters of any
    step that differed between indices (a parameter a plugin derives from its
    input, per slice); and every reason a body step is not replayable."""
    first = dict(records[0]) if records else {}
    varying: dict[str, list] = {}
    for step_id, node in first.items():
        values = [record.get(step_id, {}).get("params") for record in records]
        if any(value != node.get("params") for value in values):
            varying[step_id] = values
    reasons = []
    for step_id, node in first.items():
        if not node.get("replayable", True):
            reasons.extend(f"body step {step_id!r}: {reason}" for reason in (node.get("reasons") or ["not replayable"]))
    return first, varying, reasons


__all__ = ["run_loop", "run_map", "slice_along"]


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
