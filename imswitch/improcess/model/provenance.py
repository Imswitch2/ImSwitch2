"""The provenance graph: how a result was made, as a replayable DAG.

The linear footprint (:mod:`.footprint`) answers "what was done to this
result" well enough for a tooltip, and badly for replay. It is copied from
the first input only, so a channel merge forgets its second branch; every
output of a split carries the same list, so "the previous result" is
ambiguous; and its parameters are summarised, so a step that was run cannot
be run again from what was written down.

This module records a graph instead, under ``metadata["provenance"]``:

* a **node** per operation (``source``, ``reconstruct``, ``consolidate``,
  ``process``, ``map`` -- a workflow's sub-workflow run once per index,
  recorded once with its body and ``iterated_over`` --, ``fold`` (a map
  whose indices hand a value on, recorded the same way plus its ``carry``),
  ``external-import`` for a result taken back from an interactive tool such
  as napari or Fiji, whose ``tool`` field names it; ``napari-import`` is the
  legacy name of the same op, read from older files and never written;
  ``opaque`` for a result whose origin is unknown), with a minted step id, the
  plugin that ran, its parameters,
  **ordered** input references and **named** output ports;
* every result carries the **transitive** union of its inputs' nodes plus its
  own, keyed by step id so shared ancestors deduplicate, and an ``output``
  reference saying which node and port *this* result is;
* parameters are encoded **strictly**: what cannot be written down losslessly
  marks the node ``replayable: false`` with a reason, instead of a summary
  quietly standing in for the value;
* a plugin that hands the work to other software declares it
  (``tool_packages``, optionally ``tool_environment()``): its node then
  carries the **environment** (versions of those packages, Python, platform,
  tool-specific extras; :mod:`imswitch.imcommon.model.tool_environment`) and
  the **digests** of what went in and came out. A replay warns about what
  changed (:func:`environment_drift_of`); the replayed result carries its own
  digests, so the two runs can be compared (nothing compares them for you yet).

Saves are not nodes. A written file describes itself with an ``artifact``
record added by the writer; the computational identity of a result is never
changed by saving it.

The readable linear history is *derived* from the graph (the chain of primary
inputs), so everything that reads ``processing_history`` keeps working.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

import numpy as np

from imswitch.imcommon.algorithms.spatial_frame import mint_uid

#: Where the graph lives on a result.
PROVENANCE_KEY = "provenance"
SCHEMA_VERSION = 1

# "napari-import" is legacy-read-only: graphs saved before the op became
# tool-neutral still validate and replay-skip, but no new node is written with it.
OPS = ("source", "reconstruct", "consolidate", "process", "map", "fold", "external-import", "napari-import",
       "opaque")
DEFAULT_PORT = "out"
SOURCE_PORT = "data"

#: Limits applied to graphs read from files we did not write ourselves.
MAX_NODES = 10_000
MAX_PAYLOAD_BYTES = 8 * 1024 * 1024
#: Largest array written verbatim into a node's parameters. A kernel is worth
#: keeping; a mask the size of the image is not, and would make the
#: provenance larger than the pixels.
MAX_ARRAY_ELEMENTS = 4096

#: Params never worth recording, mirroring the footprint.
_SKIP_PARAMS = frozenset({"results", "additional_results", "roi_restriction"})


class ProvenanceError(ValueError):
    """The graph is malformed, or cannot be built from what was given."""


class NotEncodable(ProvenanceError):
    """A parameter value has no lossless JSON form."""


class ProvenanceConflict(ProvenanceError):
    """Two graphs disagree about the content of one step id."""


# --------------------------------------------------------------------------
# strict parameter encoding
# --------------------------------------------------------------------------

def _is_marker_key(key: str) -> bool:
    """Whether a dict key could be mistaken for one of the encoder's markers."""
    return len(key) > 4 and key.startswith("__") and key.endswith("__")


def encode_strict(value: Any, *, _path: str = "") -> Any:
    """``value`` as JSON-compatible data, losslessly, or :class:`NotEncodable`.

    The footprint's ``json_safe`` truncates and summarises so that *something*
    is always written. That is the right choice for a tooltip and the wrong
    one for replay, where a parameter that reads back as ``"<array>"`` is a
    run that fails later with less information than we had here.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not np.isfinite(value):
            return {"__float__": str(value)}
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return encode_strict(float(value), _path=_path)
    if isinstance(value, dict):
        # A plain dict is written as-is only when it cannot be mistaken for
        # one of the encoder's own markers: string keys, none of them of the
        # ``__name__`` form. Anything else goes through the pairs form, which
        # the decoder always reads back as a dict, so a user value that
        # happens to be {"__tuple__": [1, 2]} stays exactly that.
        if all(isinstance(key, str) and not _is_marker_key(key) for key in value):
            return {
                key: encode_strict(item, _path=f"{_path}.{key}" if _path else key)
                for key, item in value.items()
            }
        pairs = []
        for key, item in value.items():
            if not isinstance(key, (str, int, float, bool, tuple)) and key is not None:
                raise NotEncodable(f"{_path or 'params'}: dict key {key!r} cannot be written down")
            pairs.append([
                encode_strict(key, _path=f"{_path}<key>"),
                encode_strict(item, _path=f"{_path}.{key}" if _path else str(key)),
            ])
        return {"__dict__": pairs}
    if isinstance(value, tuple):
        return {"__tuple__": [
            encode_strict(item, _path=f"{_path}[{index}]") for index, item in enumerate(value)
        ]}
    if isinstance(value, list):
        return [
            encode_strict(item, _path=f"{_path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, np.ndarray):
        if value.size > MAX_ARRAY_ELEMENTS:
            raise NotEncodable(
                f"{_path or 'params'}: array of {value.size} elements exceeds "
                f"the {MAX_ARRAY_ELEMENTS}-element limit"
            )
        if value.dtype.kind not in "biuf":
            raise NotEncodable(f"{_path or 'params'}: array dtype {value.dtype} is not numeric")
        return {"__ndarray__": value.tolist(), "dtype": str(value.dtype), "shape": list(value.shape)}
    encode = getattr(value, "encode_provenance", None)
    if callable(encode):
        return encode_strict(encode(), _path=_path)
    raise NotEncodable(f"{_path or 'params'}: {type(value).__name__} has no lossless JSON form")


def decode_strict(value: Any) -> Any:
    """Inverse of :func:`encode_strict` for the markers it introduces."""
    if isinstance(value, dict):
        if set(value) == {"__float__"}:
            return float(value["__float__"])
        if set(value) == {"__ndarray__", "dtype", "shape"}:
            return np.asarray(value["__ndarray__"], dtype=value["dtype"]).reshape(value["shape"])
        if set(value) == {"__tuple__"}:
            return tuple(decode_strict(item) for item in value["__tuple__"])
        if set(value) == {"__dict__"}:
            return {decode_strict(k): decode_strict(v) for k, v in value["__dict__"]}
        return {key: decode_strict(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_strict(item) for item in value]
    return value


def _not_json_lossless(encoded: dict) -> list:
    """Keys of ``encoded`` that do not survive ``json.dumps``/``json.loads``.

    The check is on the *whole mapping* as it would be written, not on the
    values one by one: JSON turns a non-string key into a string, keeps a
    ``True`` key as ``"true"``, and merges ``1`` and ``"1"`` keys into one.
    A key that is not a string is reported as itself so the caller can
    remove it.
    """
    bad: list = [key for key in encoded if not isinstance(key, str)]
    for key, value in encoded.items():
        if not isinstance(key, str):
            continue
        try:
            text = json.dumps({key: value}, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            bad.append(key)
            continue
        if json.loads(text) != {key: value}:
            bad.append(key)
    return bad


def json_safe_value(value: Any) -> Any:
    from imswitch.improcess.model.footprint import json_safe

    return json_safe(value)


def encode_params(params: dict | None) -> tuple[dict, list[str]]:
    """Encode every recordable parameter; the second item lists the failures.

    One parameter that cannot be encoded does not lose the others: the
    replayable ones are written strictly, the failed one is written as the
    footprint's readable summary, and the node is marked non-replayable with
    the reason. A replay can then say *which* setting it cannot reproduce.
    """
    from imswitch.improcess.model.footprint import json_safe

    encoded: dict[str, Any] = {}
    reasons: list[str] = []
    for key, value in (params or {}).items():
        name = str(key)
        if name in _SKIP_PARAMS or name.startswith("_"):
            continue
        try:
            encoded[name] = encode_strict(value, _path=name)
        except NotEncodable as exc:
            encoded[name] = json_safe(value)
            reasons.append(str(exc))
    return encoded, reasons


# --------------------------------------------------------------------------
# graph access
# --------------------------------------------------------------------------

def graph_of(result) -> dict | None:
    """The graph recorded on ``result``, or ``None``. Not a copy: never mutate."""
    metadata = getattr(result, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    graph = metadata.get(PROVENANCE_KEY)
    return graph if isinstance(graph, dict) else None


def set_graph(result, graph: dict) -> bool:
    """Record ``graph`` on ``result``, giving it a metadata dict if it has none."""
    metadata = getattr(result, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
        try:
            result.metadata = metadata
        except Exception:
            return False
    metadata[PROVENANCE_KEY] = graph
    return True


def output_of(graph: dict) -> tuple[str, str]:
    output = graph.get("output") or {}
    return str(output.get("node", "")), str(output.get("port", DEFAULT_PORT))


def output_node(result) -> dict | None:
    """The node that produced ``result``, if it has a graph."""
    graph = graph_of(result)
    if graph is None:
        return None
    node_id, _port = output_of(graph)
    return graph.get("nodes", {}).get(node_id)


def graph_json(result) -> str:
    graph = graph_of(result)
    return json.dumps(graph if graph is not None else {}, ensure_ascii=False)


def _describe(result) -> str:
    name = getattr(result, "name", "") or type(result).__name__
    uid = getattr(result, "result_uid", "")
    return f"{name} [{uid}]" if uid else str(name)


def output_ref(result) -> dict:
    """``{"node", "port"}`` for ``result``, minting an opaque node if it has none.

    A result that arrived without provenance -- loaded from a file written
    before this existed, produced by a plugin that built it by hand -- is still
    somebody's input. It gets an ``opaque`` node naming what is known (its
    display name and uid) so the graph downstream stays connected, and the
    node is attached to the result so a second use references the same id.
    """
    graph = graph_of(result)
    if graph is not None:
        node_id, port = output_of(graph)
        return {"node": node_id, "port": port}
    node_id, node = make_node(
        "opaque",
        outputs=(DEFAULT_PORT,),
        extra={"label": _describe(result)},
    )
    set_graph(result, new_graph({node_id: node}, node_id, DEFAULT_PORT))
    return {"node": node_id, "port": DEFAULT_PORT}


# --------------------------------------------------------------------------
# building
# --------------------------------------------------------------------------

def _imswitch_version() -> str:
    try:
        from imswitch import __version__

        return str(__version__)
    except Exception:
        return ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def recipe_id_for(plugin, encoded_params: dict) -> str:
    """Stable identity for one reconstruction recipe.

    The fingerprint deliberately contains only the reconstructor contract and
    the already-encoded effective parameters -- never source identity or result
    state.  It is recorded now for future "missing current recipe" UX, but is
    not used by Auto eligibility in this pass.
    """
    if plugin is None:
        return ""
    payload = {
        "plugin_id": str(getattr(plugin, "id", "") or type(plugin).__name__),
        "plugin_version": str(getattr(plugin, "version", "") or ""),
        "params_version": int(getattr(plugin, "params_version", 1) or 1),
        "params": encoded_params or {},
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def recipe_ids_from_graph(graph: dict | None) -> tuple[str, ...]:
    """Distinct reconstruction recipe ids present in ``graph`` in node order."""
    if not isinstance(graph, dict):
        return ()
    out = []
    seen = set()
    for node in (graph.get("nodes") or {}).values():
        if not isinstance(node, dict) or node.get("op") != "reconstruct":
            continue
        recipe_id = str(node.get("recipe_id") or "")
        if recipe_id and recipe_id not in seen:
            seen.add(recipe_id)
            out.append(recipe_id)
    return tuple(out)


def result_recipe_ids(result) -> tuple[str, ...]:
    """Recipe fingerprints carried by a result's reconstruction provenance."""
    return recipe_ids_from_graph(graph_of(result))


def make_node(
    op: str,
    *,
    plugin=None,
    params: dict | None = None,
    inputs=(),
    input_labels=(),
    outputs=(DEFAULT_PORT,),
    source: dict | None = None,
    extra: dict | None = None,
) -> tuple[str, dict]:
    """One node and its minted id.

    ``inputs`` are ``{"node", "port"}`` references in the order the operation
    consumed them; ``input_labels`` are the matching human-readable names,
    kept so the derived history can say "from MoNaLISA recon [uid]" without
    walking the graph.
    """
    if op not in OPS:
        raise ProvenanceError(f"unknown provenance op {op!r}")
    codec = getattr(plugin, "encode_params", None) if plugin is not None else None
    if callable(codec):
        # The plugin's own codec knows how to write down objects the strict
        # encoder would refuse; a codec that misbehaves must not lose the run,
        # and a codec that returns something JSON would quietly mangle must
        # not be trusted either: its output has to survive a JSON round trip
        # unchanged, or the node is not replayable.
        try:
            encoded, reasons = codec(params)
            encoded, reasons = dict(encoded or {}), list(reasons or [])
            problems = _not_json_lossless(encoded)
            if problems:
                fallback, _ = encode_params(params)
                for key in problems:
                    value = encoded.pop(key)
                    name = key if isinstance(key, str) else str(key)
                    encoded[name] = fallback.get(name, json_safe_value(value))
                reasons.extend(f"plugin codec output for {key!r} is not lossless JSON" for key in problems)
        except Exception as exc:  # noqa: BLE001
            encoded, reasons = encode_params(params)
            reasons.append(f"plugin codec failed: {exc}")
    else:
        encoded, reasons = encode_params(params)
    if plugin is not None and op in ("process", "reconstruct"):
        # A parameter-consuming step run by a plugin without a headless
        # contract (or whose widget disagrees with it) records parameters
        # that may not be the effective ones; it must not claim replay.
        # Consolidation takes no parameters and is left alone.
        from imswitch.improcess.model.plugin_contract import contract_problem

        problem = contract_problem(plugin)
        if problem:
            reasons.append(problem)
    node: dict[str, Any] = {
        "op": op,
        "time": _now(),
        "inputs": [dict(ref) for ref in inputs],
        "outputs": [str(port) for port in outputs],
        "replayable": not reasons,
    }
    if input_labels:
        node["input_labels"] = [str(label) for label in input_labels]
    if plugin is not None:
        node["plugin_id"] = str(getattr(plugin, "id", "") or type(plugin).__name__)
        node["label"] = str(getattr(plugin, "name", "") or node["plugin_id"])
        node["plugin_version"] = str(getattr(plugin, "version", "") or "")
        node["params_version"] = int(getattr(plugin, "params_version", 1) or 1)
        result_role = str(getattr(plugin, "result_role", "derived") or "derived")
        if result_role != "derived":
            node["result_role"] = result_role
    if params is not None or plugin is not None:
        node["params"] = encoded
    if reasons:
        node["reasons"] = reasons
    if source is not None:
        node["source"] = dict(source)
    if extra:
        node.update({str(key): value for key, value in extra.items()})
    if plugin is not None and op == "reconstruct":
        node["recipe_id"] = recipe_id_for(plugin, encoded)
    environment = tool_environment_of(plugin, node.get("params"))
    if environment is not None:
        node["environment"] = environment
    if op == "opaque":
        node["replayable"] = False
        node.setdefault("reasons", ["origin not recorded"])
    return mint_uid("step"), node


def _accepts_params(method) -> bool:
    """Whether ``method`` (a bound ``tool_environment``) takes a parameter."""
    import inspect

    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD, parameter.VAR_POSITIONAL):
            return True
    return False


def tool_environment_of(plugin, params: dict | None = None) -> dict | None:
    """The environment manifest of a plugin that declares the software it
    hands work to (``tool_packages``: distribution names; optionally a
    ``tool_environment()`` returning JSON-able extras such as a solver), or
    None for a plugin that declares none. A failing ``tool_environment`` is
    noted in the manifest, never raised: the run must not be lost to it.

    An environment may depend on the run: a plugin whose ``tool_environment``
    accepts a parameter is given the run's (plain, recorded) ``params``, so a
    step that runs one of many external functions can name which one. A
    zero-argument ``tool_environment()`` is called as before."""
    if plugin is None:
        return None
    packages = tuple(getattr(plugin, "tool_packages", ()) or ())
    extra_of = getattr(plugin, "tool_environment", None)
    if not packages and not callable(extra_of):
        return None
    from imswitch.imcommon.model.tool_environment import environment_manifest

    extra = None
    if callable(extra_of):
        try:
            extra = dict((extra_of(dict(params or {})) if _accepts_params(extra_of) else extra_of()) or {})
            json.dumps(extra, allow_nan=False)
        except Exception as exc:  # noqa: BLE001
            extra = {"error": f"tool_environment() failed: {exc}"}
    return environment_manifest(packages, extra)


def environment_drift_of(node: dict, plugin) -> list[str]:
    """What differs between the environment ``node`` recorded and the one
    ``plugin`` would record now (empty when nothing that matters changed, or
    when either says nothing)."""
    from imswitch.imcommon.model.tool_environment import environment_drift

    recorded = node or {}
    return environment_drift(recorded.get("environment"), tool_environment_of(plugin, recorded.get("params")))


#: Recorded in place of the digest of an input that is not in memory.
NOT_DIGESTED_LAZY = "not digested (lazy)"


def content_digest(result, *, only_in_memory: bool = False) -> str | None:
    """sha256 of what a result holds: its ``digest_payload()`` if it has one
    (a table's rows), else its ``data``; None when there is no array.

    A lazily loaded array (dask, HDF5, zarr, a memory map) is read in full to
    be hashed. ``only_in_memory`` hashes only what is already an in-memory
    array and returns :data:`NOT_DIGESTED_LAZY` for anything else, so
    recording a step never reads a stack from disk that the step did not."""
    from imswitch.imcommon.model.tool_environment import array_digest

    payload = getattr(result, "digest_payload", None)
    try:
        value = payload() if callable(payload) else getattr(result, "data", None)
    except Exception:  # noqa: BLE001
        return None
    if value is None:
        return None
    if only_in_memory and not callable(payload) and not (
            isinstance(value, np.ndarray) and not isinstance(value, np.memmap)):
        return NOT_DIGESTED_LAZY
    return array_digest(value)


def new_graph(nodes: dict, node_id: str, port: str = DEFAULT_PORT) -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "imswitch_version": _imswitch_version(),
        "output": {"node": node_id, "port": port},
        "nodes": dict(nodes),
    }


def _same_content(a: dict, b: dict) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def merge_nodes(*node_maps: dict) -> dict:
    """Union of node maps keyed by step id.

    Two graphs that both descend from one source carry the same node under
    the same id, and that is the normal case. The same id with *different*
    content is not something this code ever produces; when it turns up (two
    files edited by hand, a collision) it is reported, not resolved by
    whichever came last.
    """
    merged: dict[str, dict] = {}
    for nodes in node_maps:
        for node_id, node in (nodes or {}).items():
            existing = merged.get(node_id)
            if existing is None:
                merged[node_id] = node
            elif existing is not node and not _same_content(existing, node):
                raise ProvenanceConflict(
                    f"step {node_id!r} has two different definitions"
                )
    return merged


def _graphs_of(results) -> list[dict]:
    graphs = []
    for item in results:
        graph = graph_of(item)
        if graph is not None:
            graphs.append(graph)
    return graphs


def _attach(result, nodes: dict, node_id: str, port: str) -> None:
    graph = new_graph(nodes, node_id, port)
    if set_graph(result, graph):
        from imswitch.improcess.model.footprint import set_history

        set_history(result, derive_history(graph))


# --------------------------------------------------------------------------
# recording
# --------------------------------------------------------------------------

#: Largest ROI geometry written into a node verbatim. Beyond this the ROIs are
#: recorded by reference (set uid/revision) and the node is non-replayable.
MAX_RESTRICTION_BYTES = 256 * 1024


def encode_restriction(restriction) -> tuple[dict, list[str]]:
    """The ROI restriction a run was narrowed to, as node data.

    Runner-level, not a parameter: the run path strips the restriction from
    the processor's params before ``apply`` sees it, so no processor codec
    could ever record it. The geometry travels when it is small enough to be
    worth carrying (rectangles, polygons, modest masks); a mask the size of
    the image is kept by reference and the node says it cannot be replayed.
    """
    reasons: list[str] = []
    summary = {}
    describe = getattr(restriction, "provenance", None)
    if callable(describe):
        try:
            summary = dict(describe())
        except Exception:
            summary = {}
    encode = getattr(restriction, "encode_provenance", None)
    if not callable(encode):
        reasons.append("restriction: cannot be encoded")
        return {"summary": summary, "by_reference": True}, reasons
    try:
        geometry = encode_strict(encode(), _path="restriction")
    except NotEncodable as exc:
        reasons.append(str(exc))
        return {"summary": summary, "by_reference": True}, reasons
    size = len(json.dumps(geometry, ensure_ascii=False).encode("utf-8"))
    if size > MAX_RESTRICTION_BYTES:
        reasons.append(
            f"restriction: ROI geometry is {size} bytes, above the "
            f"{MAX_RESTRICTION_BYTES}-byte limit; recorded by reference"
        )
        geometry = {key: value for key, value in geometry.items() if key != "rois"}
        return {"summary": summary, "by_reference": True, **geometry}, reasons
    return {"summary": summary, "by_reference": False, **geometry}, reasons


def record_process(
    results, source, processor, params=None, inputs=(), ports=None, restriction=None
):
    """Record one processor run on each of its ``results``; returns ``results``.

    ``inputs`` is the ordered list a multi-input processor consumed
    (``params["results"]``); when empty, ``source`` is the one input. ``ports``
    names the outputs (one per result); a single output is ``"out"``, several
    unnamed ones are ``out0, out1, …`` so they are at least distinct.
    ``restriction`` is the ROI restriction the run was narrowed to, if any.
    """
    results = tuple(results)
    if processor is None:
        return results
    consumed = [item for item in (list(inputs) or [source]) if item is not None]
    refs = [output_ref(item) for item in consumed]
    labels = [_describe(item) for item in consumed]
    port_names = _ports_for(results, ports)
    node_id, node = make_node(
        "process",
        plugin=processor,
        params=params,
        inputs=refs,
        input_labels=labels,
        outputs=port_names,
    )
    if "environment" in node:
        # Work done by other software: what went in and what came out, so
        # two runs (a result and its replay) can be compared by their data.
        # Outputs were just made, in memory: always digested (``verify`` compares
        # them). An input is digested only when it is already in memory; one
        # backed by a file or a lazy array is not read in full for this.
        node["digests"] = {
            "inputs": [content_digest(item, only_in_memory=True) for item in consumed],
            "outputs": {port: content_digest(result) for result, port in zip(results, port_names)},
        }
    if restriction is not None:
        encoded, reasons = encode_restriction(restriction)
        node["restriction"] = encoded
        if reasons:
            # Parameter failures and restriction failures both count; keep both.
            node["replayable"] = False
            node["reasons"] = [*(node.get("reasons") or []), *reasons]
    ancestors = merge_nodes(*(graph.get("nodes", {}) for graph in _graphs_of(consumed)))
    nodes = merge_nodes(ancestors, {node_id: node})
    for result, port in zip(results, port_names):
        if result is source:
            # A processor that returns its input unchanged must not append a
            # step to the very history it inherited.
            continue
        _attach(result, nodes, node_id, port)
    return results


def _ports_for(results, ports) -> list[str]:
    if ports is not None:
        names = [str(port) for port in ports]
        if len(names) != len(results):
            raise ProvenanceError(
                f"{len(names)} output ports named for {len(results)} results"
            )
        if len(set(names)) != len(names):
            raise ProvenanceError(f"output ports are not unique: {names}")
        return names
    if len(results) == 1:
        return [DEFAULT_PORT]
    return [f"{DEFAULT_PORT}{index}" for index in range(len(results))]


SOURCE_KINDS = ("file", "memory", "live")


def source_kind_of(data_obj) -> str:
    """``file`` for data on disk, ``live`` for a stream, ``memory`` otherwise.

    A ``DataObj`` with a path is a file. A ``StreamInit`` (it carries
    ``stack_info``) is live. An in-memory wrapper (a buffered live stack, a
    RAM recording) has no path of its own; it may still know where the
    recording was written (``recording:dataset_path``), which is recorded
    as ``path`` because that is what a replay could open.
    """
    if getattr(data_obj, "stack_info", None) is not None:
        return "live"
    if getattr(data_obj, "dataPath", None) or getattr(data_obj, "path", None):
        return "file"
    return "memory"


def _source_path_of(data_obj, kind: str):
    path = getattr(data_obj, "dataPath", None) or getattr(data_obj, "path", None)
    if path:
        return str(path)
    if kind == "live":
        path = getattr(data_obj, "source_path", None)
        if not path:
            info = getattr(data_obj, "stack_info", None)
            path = getattr(info, "dataset_path", None)
        return _file_path_or_none(path)
    info = getattr(data_obj, "source_info", None) or getattr(data_obj, "_source_info", None) or {}
    path = info.get("dataset_path") if isinstance(info, dict) else None
    if not path:
        attrs = getattr(data_obj, "attrs", None) or getattr(data_obj, "_attrs", None) or {}
        try:
            path = attrs.get("recording:dataset_path")
        except Exception:
            path = None
    return _file_path_or_none(path)


def _file_path_or_none(path) -> str | None:
    """``path`` when it names a file on disk, else ``None``.

    The fallbacks above read a *dataset* path: ``recording:dataset_path`` as
    ImSwitch's recorder writes it (``/CAM/data``, the dataset inside the
    container), a ``DataObj``'s array path inside the handle it was given,
    a live stack's dataset path. None of those is a file a replay could
    open; only a path that is on disk is recorded as one. A recording that
    was never persisted, or a live stream read straight from the detector,
    is then described without a path and its reconstruction marked
    non-replayable, which is the truth.
    """
    if not path:
        return None
    path = str(path)
    try:
        return path if os.path.exists(path) else None
    except (OSError, ValueError):
        return None


def describe_source(data_obj, *, metadata: bool = True) -> dict:
    """What a replay needs to find and verify the raw data, and what the
    recording said about itself.

    The fingerprint is cheap on purpose (no pixel hashing): dataset shape and
    dtype, the file's size and modification time, and a digest of the
    attributes. It detects a file that was re-recorded or re-exported, which
    is what goes wrong in practice; a full hash is a replay-time option.

    ``kind`` says whether there is anything on disk to replay from at all
    (see :func:`source_kind_of`); a memory or live source without a path is
    described as far as it goes and the reconstruction node is marked
    non-replayable by the caller.

    With ``metadata`` (the default) the description also carries the
    recording's own metadata, complete and losslessly encoded
    (:func:`encode_metadata`): ``attrs`` -- exactly the attributes
    ``attrs_digest`` is computed over -- and, where the container has them,
    ``file_attrs``, ``group_attrs``, ``lapse`` and ``manifest_document``
    (see :func:`recording_metadata`). A result made from the recording keeps
    them when the recording is moved or deleted. Never a pixel is read.
    ``fingerprint_of`` asks for ``metadata=False``: a replay compares
    fingerprints only.
    """
    kind = source_kind_of(data_obj)
    path = _source_path_of(data_obj, kind)
    dataset = getattr(data_obj, "datasetName", None)
    if callable(dataset):
        dataset = None
    if dataset is None:
        dataset = getattr(data_obj, "dataset_name", None) or getattr(data_obj, "_datasetName", None)
    description: dict[str, Any] = {
        "kind": kind,
        "path": path,
        "dataset": str(dataset) if dataset else None,
        "name": str(getattr(data_obj, "name", "") or ""),
    }
    fingerprint: dict[str, Any] = {}
    if path:
        try:
            stat = os.stat(path)
            fingerprint["size"] = int(stat.st_size) if os.path.isfile(path) else None
            fingerprint["mtime"] = float(stat.st_mtime)
        except OSError:
            pass
    try:
        # Never materialise pixels here: a DataObj exposes its open handle,
        # an in-memory wrapper already holds its array, a stream init carries
        # its first frames.
        if hasattr(data_obj, "data_handle"):
            handle = data_obj.data_handle
        elif getattr(data_obj, "_data", None) is not None:
            handle = data_obj._data
        elif kind == "live":
            handle = getattr(data_obj, "data", None)
        else:
            handle = None
        if handle is not None and hasattr(handle, "shape"):
            fingerprint["shape"] = [int(n) for n in handle.shape]
            fingerprint["dtype"] = str(handle.dtype)
    except Exception:
        pass
    try:
        attrs = getattr(data_obj, "attrs", None)
        if attrs:
            fingerprint["attrs_digest"] = attrs_digest(attrs)
    except Exception:
        attrs = None
    if metadata:
        description.update(recording_metadata(data_obj, attrs))
    manifest = getattr(data_obj, "sourceFingerprint", None)
    if manifest:
        fingerprint["manifest"] = manifest if isinstance(manifest, (str, int, float)) else str(manifest)
    # A full content hash is opt-in (the runner computes it when asked to);
    # it is the only field that proves the pixels are the same.
    digest = getattr(data_obj, "_provenance_sha256", None)
    if digest:
        fingerprint["sha256"] = str(digest)
    description["fingerprint"] = fingerprint
    return description


def attrs_digest(attrs) -> str:
    """A sha256 over *every* attribute value, in full.

    The footprint's ``json_safe`` truncates long lists and strings, which is
    right for a readable summary and wrong for a fingerprint: two files
    whose attributes differ past the cut would hash the same. This uses a
    complete, order-independent rendering instead (arrays as their full
    element lists, bytes decoded, sets sorted).
    """
    payload = json.dumps(_full_json(dict(attrs)), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _full_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _full_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_full_json(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_full_json(item) for item in value)
    if isinstance(value, np.ndarray):
        return {"__ndarray__": value.tolist(), "dtype": str(value.dtype), "shape": list(value.shape)}
    if isinstance(value, (bytes, bytearray)):
        # Before ``np.generic``: ``np.bytes_`` is both, and must get the
        # typed marker, not ``str(b'..')``. Lossless: a replacement-decoded
        # string would hash b"\xff" and b"\xfe" the same.
        return {"__bytes__": bytes(value).hex()}
    if isinstance(value, np.generic):
        item = value.item()
        if isinstance(item, np.generic):
            # ``np.longdouble`` (and any scalar Python has no type for)
            # returns itself from ``item()``: hash its dtype and its shortest
            # exact text instead of recursing forever. Not its bytes: an
            # 80-bit long double sits in 16 with 6 bytes of padding garbage.
            if value.dtype.kind == "f":
                text = np.format_float_scientific(value, unique=True)
            else:
                text = repr(value)
            return {"__npscalar__": value.dtype.str, "value": text}
        return _full_json(item)
    if isinstance(value, float) and not np.isfinite(value):
        return str(value)
    return value


# --------------------------------------------------------------------------
# the recording's own metadata, carried in the source description
# --------------------------------------------------------------------------

#: Keys of a source description that hold the recording's metadata (as
#: :func:`encode_metadata` wrote it). Everything else in the description is
#: what a replay reads; these are never parameters and never compared.
SOURCE_METADATA_KEYS = ("attrs", "file_attrs", "group_attrs", "lapse", "manifest_document")

#: Largest recording metadata a graph read from a file may carry, counted
#: apart from :data:`MAX_PAYLOAD_BYTES` (which bounds the rest of the graph):
#: a recording with a long position list must not make the provenance of
#: every result made from it unreadable.
MAX_SOURCE_METADATA_BYTES = 64 * 1024 * 1024

#: Largest JSON manifest (a tiling run's ``tiles.json``) copied into the
#: description. A larger one is named, not copied.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024

_METADATA_MARKERS = {
    frozenset({"__ndarray__", "dtype", "shape"}),
    frozenset({"__ndarray_b64__", "dtype", "shape"}),
    frozenset({"__ndarray_objects__", "shape"}),
    frozenset({"__scalar__"}),
    frozenset({"__bytes__"}),
    frozenset({"__float__"}),
    frozenset({"__tuple__"}),
    frozenset({"__set__"}),
    frozenset({"__dict__"}),
    frozenset({"__str__", "type"}),
    frozenset({"__json__"}),
    frozenset({"__json_text__", "ascii"}),
    frozenset({"__xml_text__"}),
}

#: Shortest string worth checking for an embedded JSON document.
_JSON_TEXT_MIN = 64


def _plain_json(value: Any) -> bool:
    """Whether ``value`` is JSON as ``json.loads`` returns it, exactly.

    Only such a value can be stored verbatim and come back identical:
    ``dict`` with ``str`` keys, ``list``, ``str``, ``int``, finite ``float``,
    ``bool`` and ``None`` -- no tuple, no numpy, no subclass.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        kind = type(item)
        if kind is dict:
            for key, child in item.items():
                if type(key) is not str:
                    return False
                stack.append(child)
        elif kind is list:
            stack.extend(item)
        elif kind is float:
            if not np.isfinite(item):
                return False
        elif item is not None and kind not in (str, int, bool):
            return False
    return True


def _has_marker_key(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, child in item.items():
                if isinstance(key, str) and _is_marker_key(key):
                    return True
                stack.append(child)
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _json_text_marker(text: str) -> dict | None:
    """``text`` as the JSON it holds, when that reproduces it byte for byte.

    A saved result reloaded as a source carries its own provenance as JSON
    text (an HDF5 ``provenance`` attribute, a ``processing_history``, a TIFF
    description). Stored as a string, every save-and-reload cycle would
    escape the level below once more and the record would grow
    exponentially; stored as the object, each level is an object inside an
    object. Only taken when ``json.dumps`` with the writers' settings gives
    back exactly ``text``, so :func:`decode_metadata` returns the identical
    string and the attribute digest still verifies.
    """
    if len(text) < _JSON_TEXT_MIN or text[0] not in "{[" or text[-1] not in "}]":
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not _plain_json(parsed):
        return None
    for ascii_only in (False, True):
        if json.dumps(parsed, ensure_ascii=ascii_only) == text:
            return {"__json_text__": parsed, "ascii": ascii_only}
    return None


#: How XML writers escape element text: ``xml.sax.saxutils.escape`` with
#: these extra entities. tifffile writes ``&quot;``.
_XML_ESCAPES = ({}, {'"': "&quot;"}, {'"': "&quot;", "'": "&apos;"})
_XML_DESCRIPTION = None


def _xml_text_marker(text: str) -> dict | None:
    """An OME-XML text whose ``Description`` holds JSON, stored structurally.

    The text before and after the description is kept as it is; the
    description itself as :func:`_json_text_marker`. Taken only when
    re-escaping the decoded description reproduces the original bytes, so
    decoding returns ``text`` exactly.
    """
    global _XML_DESCRIPTION
    if "Description" not in text or not text.lstrip().startswith("<"):
        return None
    import re
    from xml.sax.saxutils import escape, unescape

    if _XML_DESCRIPTION is None:
        _XML_DESCRIPTION = re.compile(r"<(?:\w+:)?Description(?:\s[^>]*)?>(.*?)</(?:\w+:)?Description>", re.S)
    for match in _XML_DESCRIPTION.finditer(text):
        raw = match.group(1)
        inner = unescape(raw, {"&quot;": '"', "&apos;": "'"})
        marker = _json_text_marker(inner)
        if marker is None:
            continue
        for index, entities in enumerate(_XML_ESCAPES):
            if escape(inner, entities) == raw:
                return {"__xml_text__": {
                    "head": text[:match.start(1)], "tail": text[match.end(1):],
                    "text": marker, "escape": index,
                    # What the decoded text must hash to: a carrier outside
                    # ``attrs`` has no attribute digest to be checked against.
                    "length": len(text),
                    "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                }}
    return None


def _float_elements(value: Any) -> Any:
    """A ``tolist()`` with every non-finite float written as its name."""
    if isinstance(value, list):
        return [_float_elements(item) for item in value]
    if isinstance(value, float) and not np.isfinite(value):
        return str(value)
    return value


def encode_metadata(value: Any) -> Any:
    """``value`` as JSON that :func:`decode_metadata` turns back into it exactly.

    For a recording's attributes, which are whatever h5py, zarr or tifffile
    returned: numpy scalars keep their dtype, arrays their dtype (byte order
    included) and shape, bytes stay bytes, tuples tuples, and a non-finite
    float is not written as a bare ``NaN`` that strict JSON readers refuse.
    Unlike :func:`encode_strict` nothing is refused and nothing is limited in
    size -- this is a record, not a parameter -- and the one thing that has no
    exact form (an object no container should hold, an h5py reference) is
    written as its text with its type, which is also what
    :func:`attrs_digest` hashed for it.
    """
    if isinstance(value, np.generic):
        # Before the Python types: ``np.float64`` is a ``float`` and
        # ``np.str_`` a ``str``, and both would lose their dtype.
        return {"__scalar__": encode_metadata(np.asarray(value))}
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        value = str(value)
        return _json_text_marker(value) or _xml_text_marker(value) or value
    if isinstance(value, float):
        return float(value) if np.isfinite(value) else {"__float__": str(value)}
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": bytes(value).hex()}
    if isinstance(value, np.ndarray):
        return _encode_array(value)
    if isinstance(value, dict):
        if _has_marker_key(value) and _plain_json(value):
            # JSON that already holds markers -- a provenance document a
            # Zarr result carries as an object -- verbatim, once: encoding it
            # again would wrap every marker inside it on every reload.
            return {"__json__": value}
        if all(isinstance(key, str) and not _is_marker_key(key) for key in value):
            return {key: encode_metadata(item) for key, item in value.items()}
        return {"__dict__": [[encode_metadata(key), encode_metadata(item)] for key, item in value.items()]}
    if isinstance(value, tuple):
        return {"__tuple__": [encode_metadata(item) for item in value]}
    if isinstance(value, list):
        return [encode_metadata(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return {"__set__": [encode_metadata(item) for item in value]}
    if hasattr(value, "keys") and hasattr(value, "__getitem__"):
        return encode_metadata(dict(value))
    return {"__str__": str(value), "type": type(value).__name__}


def _encode_array(value: np.ndarray) -> dict:
    shape = [int(size) for size in value.shape]
    kind = value.dtype.kind
    if kind in "biu" or (kind == "f" and value.dtype.itemsize <= 8):
        # Python's float holds float16/32/64 exactly; a longdouble goes as bytes.
        return {"__ndarray__": _float_elements(value.tolist()), "dtype": value.dtype.str, "shape": shape}
    if kind == "U":
        return {"__ndarray__": value.tolist(), "dtype": value.dtype.str, "shape": shape}
    if kind == "O":
        # Element by element and flat: a variable-length string array from
        # h5py is an object array of str, and its elements may themselves be
        # lists, which a nested ``tolist`` could not tell from the shape.
        return {"__ndarray_objects__": [encode_metadata(item) for item in value.ravel().tolist()],
                "shape": shape}
    import base64
    from numpy.lib.format import dtype_to_descr

    return {
        "__ndarray_b64__": base64.b64encode(np.ascontiguousarray(value).tobytes()).decode("ascii"),
        "dtype": dtype_to_descr(value.dtype),
        "shape": shape,
    }


def _tuples(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


def decode_metadata(value: Any) -> Any:
    """Inverse of :func:`encode_metadata`."""
    if isinstance(value, list):
        return [decode_metadata(item) for item in value]
    if not isinstance(value, dict):
        return value
    keys = frozenset(value)
    if keys not in _METADATA_MARKERS:
        return {key: decode_metadata(item) for key, item in value.items()}
    if "__ndarray__" in keys:
        return np.asarray(value["__ndarray__"], dtype=np.dtype(value["dtype"])).reshape(value["shape"])
    if "__ndarray_objects__" in keys:
        items = [decode_metadata(item) for item in value["__ndarray_objects__"]]
        array = np.empty(len(items), dtype=object)
        for index, item in enumerate(items):
            array[index] = item
        return array.reshape(value["shape"])
    if "__ndarray_b64__" in keys:
        import base64
        from numpy.lib.format import descr_to_dtype

        descr = value["dtype"]
        dtype = descr_to_dtype(descr if isinstance(descr, str) else [_tuples(field) for field in descr])
        raw = base64.b64decode(value["__ndarray_b64__"])
        return np.frombuffer(raw, dtype=dtype).reshape(value["shape"]).copy()
    if "__json__" in keys:
        return json.loads(json.dumps(value["__json__"]))           # a copy, verbatim
    if "__json_text__" in keys:
        return json.dumps(value["__json_text__"], ensure_ascii=bool(value["ascii"]))
    if "__xml_text__" in keys:
        from xml.sax.saxutils import escape

        part = value["__xml_text__"]
        inner = decode_metadata(part["text"])
        return part["head"] + escape(inner, _XML_ESCAPES[int(part["escape"])]) + part["tail"]
    if "__scalar__" in keys:
        return decode_metadata(value["__scalar__"])[()]
    if "__bytes__" in keys:
        return bytes.fromhex(value["__bytes__"])
    if "__float__" in keys:
        return float(value["__float__"])
    if "__tuple__" in keys:
        return tuple(decode_metadata(item) for item in value["__tuple__"])
    if "__set__" in keys:
        return {decode_metadata(item) for item in value["__set__"]}
    if "__dict__" in keys:
        return {decode_metadata(key): decode_metadata(item) for key, item in value["__dict__"]}
    return value["__str__"]


def _encode_mapping(mapping) -> Any:
    """An attribute mapping, kept a mapping (its values encoded one by one)."""
    mapping = dict(mapping)
    if all(isinstance(key, str) and not _is_marker_key(key) for key in mapping):
        return {key: encode_metadata(value) for key, value in mapping.items()}
    return encode_metadata(mapping)


def _encoded_text(value: Any) -> str:
    return json.dumps(encode_metadata(value), sort_keys=True, ensure_ascii=False)


def _not_carried(mapping, attrs) -> dict:
    """The entries of ``mapping`` that ``attrs`` does not already carry unchanged.

    A ``DataObj``'s ``attrs`` merge the file's root attributes under the
    dataset's: a root key appears there unless a dataset key of the same
    name shadows it. Recording the root again in full would carry the same
    values twice -- and, for a file ImProcess wrote, its whole provenance
    twice, doubling with every save and reload.
    """
    attrs = attrs if isinstance(attrs, dict) else {}
    out = {}
    for key, value in dict(mapping).items():
        if key in attrs:
            try:
                if _encoded_text(attrs[key]) == _encoded_text(value):
                    continue
            except Exception:
                pass
        out[str(key)] = value
    return out


#: Page tags of a TIFF that carry text a writer chose to put there. The
#: ``ImageDescription`` is where OME-XML, ImageJ's header and an ImProcess
#: result's provenance live; none of these is in a TIFF source's ``attrs``.
_TIFF_TEXT_TAGS = (
    "ImageDescription", "Software", "DateTime", "Artist", "HostComputer",
    "Make", "Model", "DocumentName", "PageName",
)


def _container_metadata(data_obj, attrs) -> dict:
    """File- and group-level metadata of an open container that ``attrs`` lacks."""
    handle = getattr(data_obj, "_file", None)
    if handle is None:
        return {}
    out: dict[str, Any] = {}
    import h5py
    import tifffile

    from imswitch.improcess.model.image_sources import is_zarr_group

    if isinstance(handle, tifffile.TiffFile):
        page = handle.pages[0]
        tags = {}
        for name in _TIFF_TEXT_TAGS:
            tag = page.tags.get(name)
            if tag is not None and tag.value not in (None, "", b""):
                tags[f"tiff:{name}"] = tag.value
        if tags:
            out["file_attrs"] = _encode_mapping(tags)
        return out
    if not (isinstance(handle, h5py.Group) or is_zarr_group(handle)):
        return out
    root = _not_carried(handle.attrs, attrs)
    if root:
        out["file_attrs"] = _encode_mapping(root)
    image = getattr(data_obj, "_resolvedImage", None)
    array_path = str(getattr(image, "array_path", "") or "").strip("/")
    groups: dict[str, Any] = {}
    parts = array_path.split("/")[:-1]
    for depth in range(1, len(parts) + 1):
        group_path = "/".join(parts[:depth])
        try:
            group_attrs = _not_carried(handle[group_path].attrs, attrs)
        except Exception:
            continue
        if group_attrs:
            groups[group_path] = group_attrs
    if groups:
        out["group_attrs"] = encode_metadata(groups)
    return out


def _lapse_metadata(data_obj) -> dict:
    """A time lapse: the anchor's metadata and every member the run read.

    Members are written as what differs from the anchor (``attrs_changed``,
    ``attrs_removed``), which is lossless and keeps a 2000-point lapse whose
    points differ in three keys from carrying the same settings 2000 times.
    """
    index = getattr(data_obj, "sourceMetadata", None)
    if index is None or not hasattr(index, "anchor_attrs"):
        return {}
    anchor_attrs = dict(index.anchor_attrs)
    record: dict[str, Any] = {
        "storage": str(index.storage),
        "root": str(index.root),
        "planned_count": int(index.planned_count),
        "anchor": {"path": str(index.anchor.path), "dataset": index.anchor.dataset,
                   "lapse_index": int(index.anchor_index), "detector": str(index.anchor_detector)},
        "anchor_attrs": anchor_attrs,
    }
    headers = getattr(data_obj, "lapseHeaders", None)
    if headers is None:
        try:
            candidates = index.channel().candidates
        except Exception:
            candidates = ()
        record["members"] = [{"path": str(ref.path), "dataset": ref.dataset} for ref in candidates]
        record["members_read"] = False
        return {"lapse": encode_metadata(record)}
    members = []
    anchor_text = {key: _encoded_text(value) for key, value in anchor_attrs.items()}
    for header in headers.headers:
        member_attrs = dict(getattr(header, "attrs", None) or {})
        changed = {
            key: value for key, value in member_attrs.items()
            if key not in anchor_text or anchor_text[key] != _encoded_text(value)
        }
        members.append({
            "path": str(header.ref.path), "dataset": header.dataset,
            "lapse_index": header.lapse_index,
            "attrs_changed": changed,
            "attrs_removed": sorted(key for key in anchor_attrs if key not in member_attrs),
        })
    record["detector"] = str(headers.detector)
    record["members"] = members
    record["members_read"] = True
    record["unreadable"] = [
        {"path": str(failure.ref.path), "dataset": failure.ref.dataset, "reason": failure.reason}
        for failure in headers.failures
    ]
    return {"lapse": encode_metadata(record)}


def _manifest_metadata(data_obj) -> dict:
    """A source opened from a JSON manifest (a tiling run's ``tiles.json``)."""
    path = getattr(data_obj, "dataPath", None)
    if not path or not str(path).lower().endswith(".json") or not os.path.isfile(str(path)):
        return {}
    if os.path.getsize(str(path)) > MAX_MANIFEST_BYTES:
        return {"manifest_document": {"__str__": f"{path} is larger than {MAX_MANIFEST_BYTES} bytes; not copied",
                                      "type": "omitted"}}
    with open(str(path), "r", encoding="utf-8") as handle:
        return {"manifest_document": encode_metadata(json.load(handle))}


def recording_metadata(data_obj, attrs=None) -> dict:
    """The recording's metadata for the source description (encoded).

    * ``attrs`` -- the source's attributes as ImProcess reads them (for HDF5
      and Zarr the file's root attributes, overlaid by the dataset's, with a
      structured detector group's ``metadata/`` subtree flattened in; for a
      TIFF the series' OME pixel and annotation attributes), in full. This is
      exactly what ``fingerprint["attrs_digest"]`` hashes.
    * ``file_attrs`` -- HDF5/Zarr: root attributes ``attrs`` does not carry
      unchanged (shadowed by a dataset attribute of the same name); TIFF: the
      first page's text tags (``ImageDescription`` holds OME-XML or ImageJ's
      header), which ``attrs`` does not carry.
    * ``group_attrs`` -- the attributes of each group between the root and the
      array (a detector group's ``ome_xml``/``ome``, a ``scanN`` group), by
      path, where ``attrs`` lacks them.
    * ``lapse`` -- a time lapse: anchor metadata and each member's (see
      :func:`_lapse_metadata`).
    * ``manifest_document`` -- a source opened from a JSON manifest: its content.

    No pixel is read. A part that cannot be read is left out rather than
    stopping the reconstruction; ``attrs`` is always written (empty for a
    source that has none), so a reader can tell "recorded, nothing there"
    from a file written before this existed.
    """
    if attrs is None:
        try:
            attrs = getattr(data_obj, "attrs", None)
        except Exception:
            attrs = None
    out: dict[str, Any] = {}
    try:
        out["attrs"] = _encode_mapping(attrs or {})
    except Exception:
        # Not "recorded, empty": left out, so a reader says it was not recorded.
        pass
    parts = [lambda: _container_metadata(data_obj, attrs), lambda: _manifest_metadata(data_obj)]
    if str(getattr(data_obj, "sourceKind", "")) == "time-lapse":
        parts.append(lambda: _lapse_metadata(data_obj))
    for part in parts:
        try:
            out.update(part())
        except Exception:
            pass
    return out


def source_attrs_verified(description: dict) -> bool | None:
    """Whether the recorded ``attrs`` hash to the recorded ``attrs_digest``.

    ``None`` when there is nothing to compare (no ``attrs`` recorded, or no
    digest -- a source without attributes has none).
    """
    if not isinstance(description, dict) or "attrs" not in description:
        return None
    digest = (description.get("fingerprint") or {}).get("attrs_digest")
    attrs = decode_metadata(description["attrs"])
    if not digest:
        return None if not attrs else False
    return attrs_digest(attrs) == digest


def _carriers_verified(encoded: Any) -> bool | None:
    """Whether every XML carrier in ``encoded`` decodes to the text it hashed.

    ``None`` when there is none (plain values decode exactly by construction).
    """
    results = []
    stack = [encoded]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            if set(item) == {"__xml_text__"}:
                part = item["__xml_text__"]
                text = decode_metadata(item)
                results.append(
                    len(text) == part.get("length")
                    and hashlib.sha256(text.encode("utf-8")).hexdigest() == part.get("sha256")
                )
            elif set(item) not in ({"__json__"}, {"__json_text__", "ascii"}):
                stack.extend(item.values())
    return all(results) if results else None


def _graph_from(obj) -> dict | None:
    if isinstance(obj, dict):
        if isinstance(obj.get("nodes"), dict):
            return obj
        inner = obj.get("graph")
        return inner if isinstance(inner, dict) else None
    graph = getattr(obj, "graph", None)
    if isinstance(graph, dict):
        return graph
    return graph_of(obj)


def source_nodes(obj) -> list[tuple[str, dict]]:
    """``(node id, source description)`` of every source node in ``obj``'s graph."""
    graph = _graph_from(obj)
    if not graph:
        return []
    return [
        (str(node_id), dict(node.get("source") or {}))
        for node_id, node in (graph.get("nodes") or {}).items()
        if isinstance(node, dict) and node.get("op") == "source"
    ]


def _decoded_record(description: dict) -> dict:
    entry: dict[str, Any] = {
        "name": description.get("name") or "",
        "path": description.get("path"),
        "dataset": description.get("dataset"),
        "kind": description.get("kind") or "file",
        "attrs": decode_metadata(description.get("attrs") or {}),
        "attrs_verified": source_attrs_verified(description),
    }
    for key in SOURCE_METADATA_KEYS[1:]:
        if key in description:
            entry[key] = decode_metadata(description[key])
    if "file_attrs" in description:
        entry["file_attrs_verified"] = _carriers_verified(description["file_attrs"])
    lapse = entry.get("lapse")
    if isinstance(lapse, dict) and lapse.get("members_read"):
        anchor = dict(lapse.get("anchor_attrs") or {})
        for member in lapse.get("members") or []:
            attrs = {key: value for key, value in anchor.items()
                     if key not in set(member.get("attrs_removed") or ())}
            attrs.update(member.get("attrs_changed") or {})
            member["attrs"] = attrs
    return entry


def _embedded_graphs(entry: dict) -> list[dict]:
    """Provenance graphs a source file itself carries (a result ImProcess saved)."""
    from imswitch.improcess.model.provenance_io import (
        _document_from_ome_xml,
        _document_from_payload,
    )

    candidates = []
    for mapping in (entry.get("attrs"), entry.get("file_attrs")):
        if isinstance(mapping, dict) and PROVENANCE_KEY in mapping:
            candidates.append(("payload", {PROVENANCE_KEY: mapping[PROVENANCE_KEY]}))
    description = (entry.get("file_attrs") or {}).get("tiff:ImageDescription")
    if isinstance(description, bytes):
        description = description.decode("utf-8", errors="replace")
    if isinstance(description, str):
        candidates.append(("xml" if description.lstrip().startswith("<") else "payload", description))
    graphs = []
    for form, payload in candidates:
        try:
            document = _document_from_ome_xml(payload) if form == "xml" else _document_from_payload(payload)
            if document is not None and isinstance(document.graph, dict):
                graphs.append(validate_graph(document.graph))
        except Exception:
            continue
    return graphs


def source_metadata(obj, *, follow_saved_files: bool = True) -> dict[str, dict]:
    """The recorded metadata of every recording ``obj`` was made from.

    ``obj`` is a result, a graph, or a :class:`~.save_protocol.ProvenanceDocument`
    (``read_provenance(path)`` gives one for any saved file). Returns
    ``{source node id: {"name", "path", "dataset", "kind", "attrs", ...}}``
    with the original Python values restored -- arrays as arrays with their
    dtype, bytes as bytes, numpy scalars as numpy scalars -- plus
    ``file_attrs``, ``group_attrs``, ``lapse`` (each member's ``attrs``
    rebuilt) and ``manifest_document`` where recorded, and
    ``attrs_verified`` (the stored copy against the recorded digest). A
    source a series run (``_series``) went on from also has ``series``: every
    timepoint the run listed (``index``, ``path``, ``dataset``, ``time_s``,
    ``used``) and, for those it opened, their ``attrs`` rebuilt from what
    differed from this source's.

    A source recorded before this existed has no entry: a graph written by
    an older ImSwitch gives ``{}``.

    A source that was itself a result ImProcess saved (a file loaded back and
    processed further) carries that file's provenance among its attributes;
    with ``follow_saved_files`` the recordings *it* was made from are listed
    too, once each, with ``via`` naming the saved file(s) in between.
    """
    out: dict[str, dict] = {}
    _collect_sources(_graph_from(obj), out, (), follow_saved_files)
    return out


def _series_members(graph: dict, node_id: str, anchor_attrs: dict) -> list[dict] | None:
    """The timepoints a series run over source ``node_id`` read, each with its
    attributes rebuilt from the run's record (see
    :func:`~imswitch.improcess.reconstructors.series_run.series_extra`).
    ``None`` when no series run read that source; members recorded before
    their attributes were kept have no ``attrs``."""
    found = None
    for node in (graph.get("nodes") or {}).values():
        if not isinstance(node, dict) or node.get("op") != "reconstruct":
            continue
        record = node.get("series")
        inputs = node.get("inputs") or []
        if not isinstance(record, dict) or not inputs or not isinstance(inputs[0], dict):
            continue
        if str(inputs[0].get("node")) != node_id:
            continue
        members = []
        for member in record.get("members") or []:
            if not isinstance(member, dict):
                continue
            item = {key: member.get(key) for key in ("index", "path", "dataset", "time_s", "used")}
            if "attrs_changed" in member:
                try:
                    attrs = {key: value for key, value in anchor_attrs.items()
                             if key not in set(member.get("attrs_removed") or ())}
                    attrs.update(decode_metadata(member.get("attrs_changed") or {}))
                    item["attrs"] = attrs
                except Exception:  # noqa: BLE001 - a damaged record is reported without attrs
                    pass
            members.append(item)
        found = (found or []) + members
    return found


def _collect_sources(graph, out: dict, via: tuple, follow: bool, depth: int = 0) -> None:
    if not isinstance(graph, dict) or depth > 32:
        return
    for node_id, description in source_nodes(graph):
        if "attrs" not in description or node_id in out:
            continue
        entry = _decoded_record(description)
        if via:
            entry["via"] = list(via)
        series = _series_members(graph, node_id, dict(entry.get("attrs") or {}))
        if series is not None:
            entry["series"] = series
        out[node_id] = entry
        if follow:
            for embedded in _embedded_graphs(entry):
                _collect_sources(embedded, out, (*via, str(entry.get("path") or entry.get("name") or node_id)),
                                 follow, depth + 1)


_SOURCE_NODE_ATTR = "_provenance_source_node"


def source_node_for(data_obj) -> tuple[str, dict]:
    """The source node for ``data_obj``, minted once and remembered on it.

    Two reconstructions of one file must reference the same source node, or a
    consolidation of them would claim two different inputs.
    """
    cached = getattr(data_obj, _SOURCE_NODE_ATTR, None)
    if isinstance(cached, tuple) and len(cached) == 2:
        return cached
    node_id, node = make_node("source", source=describe_source(data_obj), outputs=(SOURCE_PORT,))
    try:
        setattr(data_obj, _SOURCE_NODE_ATTR, (node_id, node))
    except Exception:
        pass
    return node_id, node


def _unreplayable_source_reason(source_node: dict) -> str | None:
    """A source with no path on disk cannot be opened again, whatever its kind.

    A memory or live source that knows the recording it was also written to
    is fine: that file is what a replay opens.
    """
    description = source_node.get("source") or {}
    if not description.get("path"):
        return (
            f"source is {description.get('kind', 'unknown')} data that was not "
            "persisted to a file"
        )
    return None


def record_reconstruction(result, reconstructor, params, data_obj, *, extra: dict | None = None):
    """Record that ``result`` came from ``reconstructor`` over ``data_obj``.

    A source that is not a file (a buffered live stack, a RAM recording)
    leaves the node non-replayable with the reason, unless the wrapper knew
    the path the recording was also written to.

    A ``data_obj`` bridged from a result (it names the result as its
    ``provenance_parent``, see :mod:`~imswitch.improcess.model.result_source`)
    is not a source at all: the node's input is that result's output, and its
    whole graph is carried, so a reconstruction of a reshaped or deskewed
    result replays as the chain that made it.
    """
    parent = getattr(data_obj, "provenance_parent", None)
    if parent is not None:
        node_id, node = make_node(
            "reconstruct",
            plugin=reconstructor,
            params=params,
            inputs=[output_ref(parent)],
            input_labels=[_describe(parent)],
            outputs=(DEFAULT_PORT,),
            extra=extra,
        )
        ancestors = merge_nodes(*(graph.get("nodes", {}) for graph in _graphs_of([parent])))
        _attach(result, merge_nodes(ancestors, {node_id: node}), node_id, DEFAULT_PORT)
        return result
    source_id, source = source_node_for(data_obj)
    node_id, node = make_node(
        "reconstruct",
        plugin=reconstructor,
        params=params,
        inputs=[{"node": source_id, "port": SOURCE_PORT}],
        input_labels=[source.get("source", {}).get("name") or source_id],
        outputs=(DEFAULT_PORT,),
        extra=extra,
    )
    reason = _unreplayable_source_reason(source)
    if reason:
        node["replayable"] = False
        node["reasons"] = [*(node.get("reasons") or []), reason]
    _attach(result, merge_nodes({source_id: source}, {node_id: node}), node_id, DEFAULT_PORT)
    return result


COMPLETION_STATES = ("partial", "complete", "stalled", "failed")
_STREAM_NODE_ATTR = "_provenance_stream_node"


def record_streaming(result, reconstructor, params, source, *, session, completion: dict):
    """Record a streaming reconstruction snapshot on ``result``.

    Every ``result()`` snapshot and the final ``finish()`` go through here.
    The step id is minted once per ``session`` and reused, so a stream that
    yields a hundred snapshots does not leave a hundred nodes; the node is
    rewritten with the latest ``completion`` (``status`` in
    :data:`COMPLETION_STATES`, ``frames_committed``, ``expected_frames``).
    Only a ``complete`` run over a file source is replayable.
    """
    status = str(completion.get("status", "partial"))
    if status not in COMPLETION_STATES:
        raise ProvenanceError(f"unknown completion status {status!r}")
    source_id, source_node = source_node_for(source)
    cached = getattr(session, _STREAM_NODE_ATTR, None)
    node_id = cached if isinstance(cached, str) and cached else None
    new_id, node = make_node(
        "reconstruct",
        plugin=reconstructor,
        params=params,
        inputs=[{"node": source_id, "port": SOURCE_PORT}],
        input_labels=[source_node.get("source", {}).get("name") or source_id],
        outputs=(DEFAULT_PORT,),
        extra={
            "mode": "streaming",
            "completion": {
                "status": status,
                "frames_committed": completion.get("frames_committed"),
                "expected_frames": completion.get("expected_frames"),
            },
        },
    )
    if node_id is None:
        node_id = new_id
        try:
            setattr(session, _STREAM_NODE_ATTR, node_id)
        except Exception:
            pass
    reasons = list(node.get("reasons") or [])
    source_reason = _unreplayable_source_reason(source_node)
    if source_reason:
        reasons.append(source_reason)
    if status != "complete":
        reasons.append(f"stream finished as {status}")
    if reasons:
        node["replayable"] = False
        node["reasons"] = reasons
    _attach(result, merge_nodes({source_id: source_node}, {node_id: node}), node_id, DEFAULT_PORT)
    return result


def record_consolidation(merged, results, reconstructor, params=None):
    """Record ``merged`` as the consolidation of every result in ``results``."""
    results = list(results)
    refs = [output_ref(item) for item in results]
    node_id, node = make_node(
        "consolidate",
        plugin=reconstructor,
        params=params,
        inputs=refs,
        input_labels=[_describe(item) for item in results],
        outputs=(DEFAULT_PORT,),
    )
    ancestors = merge_nodes(*(graph.get("nodes", {}) for graph in _graphs_of(results)))
    _attach(merged, merge_nodes(ancestors, {node_id: node}), node_id, DEFAULT_PORT)
    return merged


def record_import(
    result,
    *,
    plugin_name: str,
    widget_name: str | None,
    layer_name: str,
    layer_type: str,
    grid: str,
    source_result=None,
    tool: str = "napari",
    details: dict | None = None,
):
    """Record a result taken back from an interactive tool as ``result``.

    ``tool`` names the program (``napari``, ``fiji``). Non-replayable by
    definition: what the tool did between receiving our data and producing
    this result is not something we can run again. ``details`` is free-form
    context (image id, dropped metadata); it is stored lossy-but-JSON-safe
    because the node is never replayed.
    """
    reason = (
        "produced interactively inside a napari plugin"
        if str(tool) == "napari"
        else f"produced interactively in {plugin_name}"
    )
    extra_details = {"details": json_safe_value(dict(details))} if details else {}
    inputs = [output_ref(source_result)] if source_result is not None else []
    labels = [_describe(source_result)] if source_result is not None else []
    node_id, node = make_node(
        "external-import",
        inputs=inputs,
        input_labels=labels,
        outputs=(DEFAULT_PORT,),
        extra={
            "tool": str(tool),
            "plugin_name": str(plugin_name),
            "widget_name": str(widget_name or ""),
            "layer_name": str(layer_name),
            "layer_type": str(layer_type),
            "grid": str(grid),
            "label": f"Imported from {plugin_name}",
            "replayable": False,
            "reasons": [reason],
            **extra_details,
        },
    )
    ancestors = merge_nodes(
        *(graph.get("nodes", {}) for graph in _graphs_of([source_result] if source_result is not None else []))
    )
    _attach(result, merge_nodes(ancestors, {node_id: node}), node_id, DEFAULT_PORT)
    return result


def record_external_table(result, path, *, table_format: str, reader: str = "smlm_import"):
    """Record a localization table read from another program's file as ``result``.

    The file is a real, fingerprinted ``source`` node (path, size, mtime), so
    a saved result says exactly which Picasso or ThunderSTORM table it came
    from. The step that turned it into a result is ``opaque`` and not
    replayable on purpose: no ImProcess reconstructor produced it, and a
    workflow has no step kind that opens a foreign table. ``show-provenance``
    still names the file and format, which is what an LLM or a person needs.
    """
    from types import SimpleNamespace

    origin = SimpleNamespace(path=str(path), name=os.path.basename(str(path)))
    source_id, source_node = source_node_for(origin)
    node_id, node = make_node(
        "opaque",
        inputs=[{"node": source_id, "port": SOURCE_PORT}],
        input_labels=[origin.name],
        outputs=(DEFAULT_PORT,),
        extra={
            "label": f"Imported localization table ({table_format})",
            "table_format": str(table_format),
            "reader": str(reader),
            "reasons": [
                f"imported from an external localization table ({table_format}); "
                "no ImProcess step produced it"
            ],
        },
    )
    _attach(result, {source_id: source_node, node_id: node}, node_id, DEFAULT_PORT)
    return result


def record_console_result(result, *, selection=()):
    """Record that ``result`` was made in the ImProcess console.

    An ``opaque`` node with no inputs, on purpose: the console cannot know
    which of the lines typed into it made the array, or from which result, so
    claiming a lineage would be guessing. ``selection`` -- the results that were
    selected when it was published -- is kept as a label, which is context and
    not a claim. The Python step is the recorded, replayable form of the same
    code (the console's *Send to Python step*).
    """
    node_id, node = make_node(
        "opaque",
        outputs=(DEFAULT_PORT,),
        extra={
            "label": "Made in the console",
            "console": True,
            "selected_when_published": [_describe(item) for item in selection],
            "reasons": [
                "made interactively in the ImProcess console; "
                "which code produced it is not recorded"
            ],
        },
    )
    _attach(result, {node_id: node}, node_id, DEFAULT_PORT)
    return result


# --------------------------------------------------------------------------
# derived linear history
# --------------------------------------------------------------------------

def primary_chain(graph: dict) -> list[tuple[str, dict]]:
    """The nodes from the output back along first inputs, oldest first."""
    nodes = graph.get("nodes", {})
    node_id, _port = output_of(graph)
    chain: list[tuple[str, dict]] = []
    seen: set[str] = set()
    while node_id and node_id in nodes and node_id not in seen:
        seen.add(node_id)
        node = nodes[node_id]
        chain.append((node_id, node))
        inputs = node.get("inputs") or []
        node_id = str(inputs[0].get("node", "")) if inputs else ""
    chain.reverse()
    return chain


#: The ``schema`` of the history a Fiji import stores in its node's details
#: (``fiji.tracker.HISTORY_SCHEMA``). Read as a string on purpose: this module
#: must not import a tool's package to understand its node.
_FIJI_HISTORY_SCHEMA = "fiji-history-v1"


def _external_substeps(node_id: str, node: dict) -> list[dict]:
    """What an external tool did before an import, as readable history steps.

    An import node is one opaque step in the graph, but the tool may have
    recorded what happened inside it (Fiji does: the commands run on the
    image). Those are shown in the ONE place history is read, ahead of the
    import step, so there is no second history to look in. They are readable
    only: not graph nodes, not replayable, never seen by workflows. Any tool
    whose details this does not know contributes nothing.
    """
    details = node.get("details")
    fiji = details.get("fiji_history") if isinstance(details, dict) else None
    if (
        str(node.get("tool", "")) != "fiji"
        or not isinstance(fiji, dict)
        or fiji.get("schema") != _FIJI_HISTORY_SCHEMA
        or not isinstance(fiji.get("steps"), list)
    ):
        return []
    substeps = []
    for number, recorded in enumerate(fiji["steps"], start=1):
        if not isinstance(recorded, dict) or not recorded.get("command"):
            continue
        command = str(recorded["command"])
        options = recorded.get("options")
        shown = str(options).strip() if options else ""
        substeps.append({
            "operation": f"fiji:{command}",
            "label": f"Fiji: {command}" + (f" ({shown})" if shown else ""),
            "time": node.get("time", ""),
            "params": {
                "options": options,
                "options_source": recorded.get("options_source"),
                "completeness": recorded.get("completeness"),
                "plugin_jar": recorded.get("plugin_jar"),
            },
            "step_id": f"{node_id}#{number}",
            "tool": "fiji",
            "replayable": False,
        })
    return substeps


def derive_history(graph: dict) -> list[dict]:
    """The footprint's linear list, computed from the graph.

    Source and opaque nodes are not steps -- nothing was *done* at them -- so
    a plain reconstruction has one step and a cropped one has two, exactly as
    the linear footprint recorded before the graph existed.
    """
    from imswitch.improcess.model.footprint import json_safe

    history = []
    for node_id, node in primary_chain(graph):
        op = node.get("op")
        if op in ("source", "opaque"):
            continue
        params = node.get("params") or {}
        if node.get("replayable", True):
            params = json_safe(decode_strict(params))
        restriction = node.get("restriction")
        if isinstance(restriction, dict) and restriction.get("summary"):
            # The readable chain says "filtered inside ROI cell-3", as the
            # linear footprint always did; the geometry stays on the node.
            params = {**params, "region": restriction["summary"]}
        if op == "external-import":
            history.extend(_external_substeps(node_id, node))
        step: dict[str, Any] = {
            "operation": node.get("plugin_id") or op,
            "label": node.get("label") or node.get("plugin_id") or op,
            "time": node.get("time", ""),
            "params": params,
            "step_id": node_id,
        }
        labels = node.get("input_labels") or []
        if labels:
            step["inputs"] = list(labels)
        history.append(step)
    return history


# --------------------------------------------------------------------------
# validation of graphs we did not build in this process
# --------------------------------------------------------------------------

def _source_metadata_bytes(nodes: dict) -> int:
    """Bytes the recordings' metadata takes in the JSON of ``nodes``.

    Measured as each value's own JSON plus its ``"key": `` and a separator,
    so subtracting it from the whole graph's size leaves what the graph
    would be without it.
    """
    total = 0
    for node in nodes.values():
        record = node.get("series") if isinstance(node, dict) and node.get("op") == "reconstruct" else None
        if isinstance(record, dict):
            # A series run's per-timepoint attributes are recording metadata too.
            for member in record.get("members") or []:
                if isinstance(member, dict) and "attrs_changed" in member:
                    total += len(json.dumps({"attrs_changed": member["attrs_changed"]}, ensure_ascii=False,
                                            default=str).encode("utf-8"))
        if not isinstance(node, dict) or node.get("op") != "source":
            continue
        description = node.get("source")
        if not isinstance(description, dict):
            continue
        for key in SOURCE_METADATA_KEYS:
            if key in description:
                total += len(json.dumps({key: description[key]}, ensure_ascii=False, default=str).encode("utf-8"))
    return total


def validate_graph(graph: Any) -> dict:
    """Check a graph read from a file; returns it, or raises :class:`ProvenanceError`.

    A file is not trusted just because we wrote files like it. The checks are
    the ones that would otherwise turn into an unbounded walk, a silent
    overwrite, or a replay of a step that never existed.
    """
    if not isinstance(graph, dict):
        raise ProvenanceError("provenance is not a JSON object")
    schema = graph.get("schema")
    if not isinstance(schema, int) or schema < 1 or schema > SCHEMA_VERSION:
        raise ProvenanceError(f"unsupported provenance schema {schema!r}")
    nodes = graph.get("nodes")
    if not isinstance(nodes, dict):
        raise ProvenanceError("provenance has no node table")
    if len(nodes) > MAX_NODES:
        raise ProvenanceError(f"provenance has {len(nodes)} nodes; the limit is {MAX_NODES}")
    payload = len(json.dumps(graph, ensure_ascii=False, default=str).encode("utf-8"))
    # The recordings' own metadata is bounded on its own: it is as large as
    # the recording made it, and a long position list must not make the rest
    # of the record unreadable.
    recorded = _source_metadata_bytes(nodes)
    if recorded > MAX_SOURCE_METADATA_BYTES:
        raise ProvenanceError(
            f"provenance carries {recorded} bytes of recording metadata; the limit is {MAX_SOURCE_METADATA_BYTES}"
        )
    if payload - recorded > MAX_PAYLOAD_BYTES:
        raise ProvenanceError(f"provenance is {payload - recorded} bytes; the limit is {MAX_PAYLOAD_BYTES}")

    for node_id, node in nodes.items():
        if not isinstance(node_id, str) or not isinstance(node, dict):
            raise ProvenanceError("malformed node table")
        if node.get("op") not in OPS:
            raise ProvenanceError(f"node {node_id!r} has unknown op {node.get('op')!r}")
        outputs = node.get("outputs")
        if not isinstance(outputs, list) or not outputs or len(set(outputs)) != len(outputs):
            raise ProvenanceError(f"node {node_id!r} has no distinct output ports")
        for ref in node.get("inputs") or []:
            target = nodes.get(str(ref.get("node", ""))) if isinstance(ref, dict) else None
            if target is None:
                raise ProvenanceError(f"node {node_id!r} references a missing input node")
            if str(ref.get("port", "")) not in (target.get("outputs") or []):
                raise ProvenanceError(
                    f"node {node_id!r} references port {ref.get('port')!r} that "
                    f"{ref.get('node')!r} does not have"
                )

    out_id, out_port = output_of(graph)
    if out_id not in nodes:
        raise ProvenanceError("provenance output points at a missing node")
    if out_port not in nodes[out_id].get("outputs", []):
        raise ProvenanceError(f"provenance output names an unknown port {out_port!r}")

    # Acyclic: iterative DFS with colours, so a hostile file cannot recurse us out.
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {node_id: WHITE for node_id in nodes}
    for start in nodes:
        if colour[start] != WHITE:
            continue
        stack = [(start, iter(ref["node"] for ref in nodes[start].get("inputs") or []))]
        colour[start] = GREY
        while stack:
            node_id, children = stack[-1]
            advanced = False
            for child in children:
                if colour[child] == GREY:
                    raise ProvenanceError(f"provenance has a cycle through {child!r}")
                if colour[child] == WHITE:
                    colour[child] = GREY
                    stack.append((child, iter(ref["node"] for ref in nodes[child].get("inputs") or [])))
                    advanced = True
                    break
            if not advanced:
                colour[node_id] = BLACK
                stack.pop()
    return graph


__all__ = [
    "COMPLETION_STATES",
    "DEFAULT_PORT",
    "SOURCE_KINDS",
    "record_streaming",
    "source_kind_of",
    "MAX_ARRAY_ELEMENTS",
    "MAX_NODES",
    "MAX_PAYLOAD_BYTES",
    "MAX_SOURCE_METADATA_BYTES",
    "SOURCE_METADATA_KEYS",
    "decode_metadata",
    "encode_metadata",
    "recording_metadata",
    "source_attrs_verified",
    "source_metadata",
    "source_nodes",
    "NotEncodable",
    "OPS",
    "PROVENANCE_KEY",
    "ProvenanceConflict",
    "ProvenanceError",
    "SCHEMA_VERSION",
    "SOURCE_PORT",
    "decode_strict",
    "derive_history",
    "NOT_DIGESTED_LAZY",
    "attrs_digest",
    "describe_source",
    "encode_params",
    "encode_strict",
    "graph_json",
    "graph_of",
    "make_node",
    "merge_nodes",
    "new_graph",
    "output_node",
    "output_ref",
    "primary_chain",
    "record_consolidation",
    "record_console_result",
    "record_external_table",
    "record_import",
    "record_process",
    "record_reconstruction",
    "recipe_id_for",
    "recipe_ids_from_graph",
    "result_recipe_ids",
    "set_graph",
    "source_node_for",
    "validate_graph",
]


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
