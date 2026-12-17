"""Is a saved result reproducible here? Rebuild it from its provenance, run it, compare.

A result saved by ImProcess carries the graph of steps that made it. Replay
(:mod:`.replay`) turns that graph into a workflow; this module runs the
workflow on the recorded sources, in memory, and compares what comes out with
the pixels stored in the file:

* the **final output** against the file's own data: identical (bit for bit),
  within a tolerance (and how far apart), or different;
* every step that recorded **digests** (work handed to other software:
  ultrack, Fiji, COMET, …) against its own recorded output digest, so a
  difference is traced to the step where it starts;
* the **software**: what replay warns about (a package, ImageJ or Python that
  changed since the result was made).

It needs nothing but the file and its sources: no digests are required for
the final comparison, so it works for any saved result with a complete graph.
A graph with a step that cannot be replayed (done by hand in another program)
cannot be verified, and the report says which step.

Qt-free; the command line is ``python -m imswitch.improcess.workflows verify``.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["VERDICTS", "StepCheck", "VerifyReport", "compare_arrays", "verify_file", "verify_result"]

#: Verdicts, most to least reassuring; ``unverifiable`` says nothing about the data.
VERDICTS = ("identical", "within-tolerance", "different", "unverifiable")


@dataclass
class StepCheck:
    """A step whose output digest was recorded, and whether the replay matched it."""

    step: str
    plugin_id: str
    port: str
    recorded: str
    replayed: str | None

    @property
    def matches(self) -> bool:
        return self.replayed is not None and self.replayed == self.recorded


@dataclass
class VerifyReport:
    """What :func:`verify_file` found. ``verdict`` is one of :data:`VERDICTS`."""

    path: str
    verdict: str
    reason: str = ""
    max_abs_diff: float | None = None
    max_rel_diff: float | None = None
    shape: list[int] | None = None
    dtype: str = ""
    steps: list[StepCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Steps that may legitimately give other output on a rerun (declared not
    #: deterministic, or running user code): a "different" is then not proof
    #: of a broken record, and an "identical" not proof that they recomputed.
    caveats: list[str] = field(default_factory=list)
    #: "replay" (every source matched its recorded fingerprint) or "run"
    #: (a source had changed and allow_drift ran it anyway: a comparison only).
    mode: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict in ("identical", "within-tolerance")

    @property
    def first_divergent_step(self) -> StepCheck | None:
        return next((step for step in self.steps if not step.matches), None)

    def to_dict(self) -> dict:
        out = asdict(self)
        out["ok"] = self.ok
        divergent = self.first_divergent_step
        out["first_divergent_step"] = divergent.step if divergent else None
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, default=str)

    def lines(self) -> list[str]:
        """A human-readable report, one fact per line."""
        out = [f"{self.path}: {self.verdict}" + (f" ({self.reason})" if self.reason else "")]
        if self.mode == "run":
            out.append("  a source had changed since: this compared a new run, it did not verify the record")
        if self.max_abs_diff is not None and self.verdict != "identical":
            out.append(f"  largest difference: {self.max_abs_diff:.6g} absolute, "
                       f"{self.max_rel_diff:.3g} of the stored data's range")
        for step in self.steps:
            state = "same" if step.matches else ("not produced" if step.replayed is None else "DIFFERENT")
            out.append(f"  step {step.step} ({step.plugin_id}, {step.port}): {state}")
        out.extend(f"  note: {caveat}" for caveat in self.caveats)
        out.extend(f"  warning: {warning}" for warning in self.warnings)
        return out


def compare_arrays(stored: Any, replayed: Any, *, rtol: float = 0.0, atol: float = 0.0) -> tuple[str, str, float | None, float | None]:
    """``(verdict, reason, max_abs, max_rel)`` for two arrays.

    Identical means same shape, dtype and bytes (NaN in the same places).
    Otherwise the largest absolute difference and that difference relative
    to the stored data's finite range decide: within ``atol + rtol * range``
    is ``within-tolerance``. A different shape or a NaN pattern that differs
    is ``different`` with no tolerance.
    """
    a, b = np.asarray(stored), np.asarray(replayed)
    if a.shape != b.shape:
        return "different", f"shape {list(b.shape)} instead of {list(a.shape)}", None, None
    if a.dtype == b.dtype and np.array_equal(a, b, equal_nan=a.dtype.kind in "fc"):
        return "identical", "", 0.0, 0.0
    if a.dtype.kind not in "biufc" or b.dtype.kind not in "biufc":
        return "different", f"{b.dtype} data that differs from the stored {a.dtype}", None, None
    af, bf = a.astype(np.float64), b.astype(np.float64)
    if not np.array_equal(np.isnan(af), np.isnan(bf)):
        return "different", "missing values (NaN) in other places", None, None
    finite = np.isfinite(af) & np.isfinite(bf)
    diff = np.abs(af[finite] - bf[finite])
    max_abs = float(diff.max()) if diff.size else 0.0
    span = float(np.ptp(af[finite])) if finite.any() else 0.0
    max_rel = max_abs / span if span > 0 else (0.0 if max_abs == 0 else float("inf"))
    dtype_note = f"; {b.dtype} instead of {a.dtype}" if a.dtype != b.dtype else ""
    if max_abs == 0.0:
        return "within-tolerance", f"the same values{dtype_note}", 0.0, 0.0
    if max_abs <= atol + rtol * span:
        return "within-tolerance", f"differs by at most {max_abs:.3g}{dtype_note}", max_abs, max_rel
    return "different", f"differs by up to {max_abs:.3g} ({max_rel:.2%} of the range){dtype_note}", max_abs, max_rel


def _stored_data(path: Path):
    from imswitch.improcess.model.saved_result import load_saved_result

    result = load_saved_result(path)
    return np.asarray(result.data)


def verify_file(path, *, registry, rtol: float = 0.0, atol: float = 0.0,
                allow_drift: bool = False, verify_hash: bool = False) -> VerifyReport:
    """Rebuild the result saved at ``path`` from its provenance and compare.

    The replay checks each source against the fingerprint recorded with it
    (shape, size); ``verify_hash`` also requires and checks its sha256 (only
    runs made with hashing have one); ``allow_drift`` runs on a source whose
    fingerprint changed anyway (then it is a comparison, not a verification,
    and the report's warnings say so).
    Never raises for a result that cannot be verified: the report says why.
    """
    from imswitch.improcess.model.provenance_io import read_provenance

    path = Path(path)
    report = VerifyReport(str(path), "unverifiable")
    try:
        document = read_provenance(path)
    except Exception as error:  # noqa: BLE001
        report.reason = f"its provenance cannot be read: {error}"
        return report
    if document.graph is None or not document.node:
        report.reason = "it holds no provenance graph (saved by an older version, or not by ImProcess)"
        return report
    try:
        stored = _stored_data(path)
    except Exception as error:  # noqa: BLE001
        report.reason = f"the stored data cannot be read: {error}"
        return report
    return _verify(report, document, stored, registry=registry, rtol=rtol, atol=atol,
                   allow_drift=allow_drift, verify_hash=verify_hash)


def verify_result(result, *, registry, rtol: float = 0.0, atol: float = 0.0,
                  allow_drift: bool = False, verify_hash: bool = False) -> VerifyReport:
    """The same for a result in memory (saved or not): its own graph, its own pixels."""
    from imswitch.improcess.model.provenance import graph_of, output_of
    from imswitch.improcess.model.save_protocol import ProvenanceDocument

    report = VerifyReport(str(getattr(result, "name", "result")), "unverifiable")
    graph = graph_of(result)
    node_id, port = output_of(graph) if graph is not None else ("", "")
    if graph is None or node_id not in (graph.get("nodes") or {}):
        report.reason = "it carries no provenance graph"
        return report
    data = getattr(result, "data", None)
    if data is None:
        report.reason = "it holds no array to compare"
        return report
    document = ProvenanceDocument(graph=graph, artifact={"node": node_id, "port": port})
    return _verify(report, document, np.asarray(data), registry=registry, rtol=rtol, atol=atol,
                   allow_drift=allow_drift, verify_hash=verify_hash)


def _verify(report: VerifyReport, document, stored: np.ndarray, *, registry, rtol, atol, allow_drift,
            verify_hash) -> VerifyReport:
    """Rerun and compare; every failure becomes an ``unverifiable`` report, never an exception."""
    try:
        return _verify_unguarded(report, document, stored, registry=registry, rtol=rtol, atol=atol,
                                 allow_drift=allow_drift, verify_hash=verify_hash)
    except Exception as error:  # noqa: BLE001 - a record that cannot be rerun is a finding
        report.verdict = "unverifiable"
        report.reason = f"the record cannot be rerun: {error}"
        return report


def _caveat(node: dict, registry) -> str:
    """Why ``node``'s step may legitimately differ on a rerun ("" when it may not)."""
    plugin_id = str(node.get("plugin_id") or "")
    label = str(node.get("label") or plugin_id or node.get("op") or "a step")
    cls = None
    try:
        get = getattr(registry, "get_processor", None) or getattr(registry, "processor", None)
        plugin = get(plugin_id) if callable(get) and plugin_id else None
        cls = type(plugin) if plugin is not None else None
    except Exception:  # noqa: BLE001
        cls = None
    if cls is None:
        from imswitch.improcess.processors import _all_processor_classes

        cls = _all_processor_classes().get(plugin_id)
    if plugin_id == "python":
        return f"{label} runs user code, which may draw random numbers or read files the record does not hold"
    if cls is not None and getattr(cls, "deterministic", True) is False:
        return f"{label} is declared not deterministic: a rerun may differ"
    return ""


def _verify_unguarded(report: VerifyReport, document, stored: np.ndarray, *, registry, rtol, atol, allow_drift,
                      verify_hash) -> VerifyReport:
    from imswitch.improcess.model import provenance as prov
    from imswitch.improcess.workflows.replay import ReplayError, _ancestors, workflow_from_provenance
    from imswitch.improcess.workflows.runner import run

    try:
        replay = workflow_from_provenance(document, registry=registry)
    except ReplayError as error:
        report.reason = str(error)
        return report
    report.warnings.extend(replay.warnings)
    nodes = document.graph.get("nodes") or {}
    node_to_step = {node: step for step, node in (replay.workflow.metadata.get("provenance_nodes") or {}).items()}
    final_step = node_to_step.get(document.node)
    if final_step is None:
        report.reason = "the replayed workflow does not reach the result's step"
        return report
    involved = _ancestors(document.graph, document.node)        # dependency order, the result last
    report.caveats = [c for c in (_caveat(nodes.get(n) or {}, registry) for n in involved) if c]
    report.shape, report.dtype = list(stored.shape), str(stored.dtype)
    port = document.port or prov.DEFAULT_PORT
    with tempfile.TemporaryDirectory(prefix="imswitch-verify-") as scratch:
        try:
            with run(replay.workflow, registry=registry, out_dir=scratch, mode="replay", write_saves=False,
                     allow_drift=allow_drift, verify_hash=verify_hash) as again:
                report.mode = str(getattr(again, "mode", "") or "replay")
                if port not in again.ports_of(final_step):
                    report.reason = (f"the rerun of {final_step} did not produce the port {port!r} "
                                     f"(it produced {', '.join(again.ports_of(final_step)) or 'nothing'})")
                    return report
                replayed = again.result(f"{final_step}.{port}")
                for node_id in involved:
                    node = nodes.get(node_id) or {}
                    recorded = (node.get("digests") or {}).get("outputs") or {}
                    step = node_to_step.get(node_id)
                    for out_port, digest in sorted(recorded.items()):
                        produced = None
                        if step is not None and out_port in again.ports_of(step):
                            produced = prov.content_digest(again.result(f"{step}.{out_port}"))
                        report.steps.append(StepCheck(step or node_id, str(node.get("plugin_id") or ""),
                                                      out_port, str(digest), produced))
                verdict, reason, max_abs, max_rel = compare_arrays(stored, np.asarray(replayed.data),
                                                                   rtol=rtol, atol=atol)
                warnings = list(getattr(again, "warnings", None) or [])
        except Exception as error:  # noqa: BLE001 - a replay that fails is a finding, not a crash
            report.reason = f"the replay failed: {error}"
            return report
    report.warnings.extend(w for w in warnings if w not in report.warnings)
    report.verdict, report.reason, report.max_abs_diff, report.max_rel_diff = verdict, reason, max_abs, max_rel
    if verdict == "different" and report.caveats:
        report.reason += " -- not necessarily a broken record: see the notes"
    return report
