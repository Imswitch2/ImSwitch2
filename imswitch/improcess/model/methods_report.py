"""What a saved result's methods section and environment are, written from its provenance.

A result carries the graph of the steps that made it (:mod:`.provenance`):
what was loaded, every processing step with its parameters and plugin
version, the software of steps done by other packages, and steps done by
hand elsewhere. :func:`methods_report` turns that into

* a **methods paragraph** to adapt for a paper (one sentence per step, in the
  order they ran, with the parameters that were set);
* the **software** with versions, and a **requirements** list pinned to them
  (``pip install -r``) to rebuild the environment;
* the **citations** of the software it used, as declared by the processors
  (``citations`` class attribute) plus ImSwitch, napari and Fiji where they
  were involved -- each with a DOI that was checked when it was written down.

Every statement comes from the record, nothing is inferred: a step done by
hand says so, and the report says that such a result cannot be rebuilt from
its record. Qt-free.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

__all__ = ["CITATIONS", "Citation", "MethodsReport", "methods_report"]


@dataclass(frozen=True)
class Citation:
    key: str
    text: str
    doi: str

    def line(self) -> str:
        return f"{self.text} https://doi.org/{self.doi}"


#: Citations of software ImSwitch itself relies on. Each DOI was resolved at
#: its registry (Crossref / DataCite) when it was added: keep it that way.
CITATIONS: dict[str, Citation] = {
    "imswitch": Citation("imswitch", "Casas Moreno, X. et al. ImSwitch: Generalizing microscope control in "
                                     "Python. Journal of Open Source Software 6, 3394 (2021).", "10.21105/joss.03394"),
    "fiji": Citation("fiji", "Schindelin, J. et al. Fiji: an open-source platform for biological-image analysis. "
                             "Nature Methods 9, 676-682 (2012).", "10.1038/nmeth.2019"),
    "napari": Citation("napari", "napari contributors. napari: a multi-dimensional image viewer for Python. "
                                 "Zenodo.", "10.5281/zenodo.3555620"),
    "ultrack": Citation("ultrack", "Bragantini, J. et al. Ultrack: pushing the limits of cell tracking across "
                                   "biological scales. Nature Methods (2025).", "10.1038/s41592-025-02778-0"),
}

#: Import tools (``node["tool"]``) -> the citation of the program the work was done in.
_TOOL_CITATION = {"fiji": "fiji", "napari": "napari"}

#: Python distribution names of ImSwitch itself, for the requirements line.
_IMSWITCH_DISTRIBUTION = "imswitch2"


@dataclass
class MethodsReport:
    """See the module docstring."""

    sentences: list[str] = field(default_factory=list)
    software: dict[str, str] = field(default_factory=dict)
    citations: list[Citation] = field(default_factory=list)
    reproducible: bool = True
    gaps: list[str] = field(default_factory=list)
    #: Packages two steps recorded at different versions: ``{name: [versions]}``.
    conflicts: dict[str, list[str]] = field(default_factory=dict)

    def _note_software(self, name: str, version: str) -> None:
        known = self.software.get(name)
        if known is not None and known != version:
            seen = self.conflicts.setdefault(name, [known])
            if version not in seen:
                seen.append(version)
        self.software[name] = version

    @property
    def methods(self) -> str:
        return " ".join(self.sentences)

    def requirements(self) -> str:
        """``pip`` requirements pinned to the recorded versions (comments for what pip cannot pin)."""
        lines = ["# Requirements recorded with the result (pip install -r this file)."]
        for name, version in sorted(self.software.items()):
            pip_name = _IMSWITCH_DISTRIBUTION if name == "ImSwitch" else name
            if name in self.conflicts:
                lines.append(f"# {pip_name}: the steps used different versions ({', '.join(self.conflicts[name])})")
            elif name.lower() in ("python",):
                lines.append(f"# Python {version}")
            elif name.startswith("fiji.") or name.lower() in ("imagej", "java", "platform"):
                lines.append(f"# {name}: {version} (outside pip)")
            elif not version or version == "not installed":
                continue
            elif "+" in version or ".dev" in version:
                lines.append(f"# {pip_name}=={version} (a development build: not on the package index)")
            else:
                lines.append(f"{pip_name}=={version}")
        return "\n".join(lines) + "\n"

    def text(self) -> str:
        parts = ["Methods", "", self.methods, "", "Software"]
        parts += [f"  {name} {version}" for name, version in sorted(self.software.items())]
        if self.citations:
            parts += ["", "Cite"] + [f"  {citation.line()}" for citation in self.citations]
        if self.conflicts:
            parts += ["", "Different versions in one result"] + [
                f"  {name}: {', '.join(versions)}" for name, versions in sorted(self.conflicts.items())]
        if self.gaps:
            parts += ["", "Not reproducible from the record"] + [f"  {gap}" for gap in self.gaps]
        return "\n".join(parts) + "\n"

    def to_dict(self) -> dict:
        return {"methods": self.methods, "sentences": list(self.sentences), "software": dict(self.software),
                "citations": [{"key": c.key, "text": c.text, "doi": c.doi} for c in self.citations],
                "reproducible": self.reproducible, "gaps": list(self.gaps),
                "conflicts": {k: list(v) for k, v in self.conflicts.items()}}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


def _order(nodes: Mapping[str, dict], node_id: str) -> list[str]:
    """``node_id`` and its ancestors, every node after its inputs (iterative:
    a long chain must not meet Python's recursion limit)."""
    ordered, done = [], set()
    stack = [(node_id, False)]
    while stack:
        current, expanded = stack.pop()
        if current in done or current not in nodes:
            continue
        if expanded:
            done.add(current)
            ordered.append(current)
            continue
        stack.append((current, True))
        for ref in reversed(nodes[current].get("inputs") or []):
            if str(ref.get("node")) not in done:
                stack.append((str(ref.get("node")), False))
    return ordered


def _value(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, str):
        return value if len(value) <= 40 else f"{len(value.splitlines()) or 1}-line text"
    text = json.dumps(value, default=str)
    return text if len(text) <= 60 else text[:57] + "..."


def _params(params: Mapping[str, Any] | None) -> str:
    items = [(k, v) for k, v in dict(params or {}).items() if not str(k).startswith("_")]
    return ", ".join(f"{key} {_value(value)}" for key, value in items)


def _default_citations_for(plugin_id: str) -> Iterable[str]:
    try:
        from imswitch.improcess.processors import _all_processor_classes

        cls = _all_processor_classes().get(plugin_id)
    except Exception:  # noqa: BLE001 - a report must not fail on the registry
        cls = None
    return tuple(getattr(cls, "citations", ()) or ())


def methods_report(graph: Mapping[str, Any], node_id: str, *,
                   citations_for: Callable[[str], Iterable[str]] = _default_citations_for) -> MethodsReport:
    """The report for ``node_id`` of ``graph`` (a provenance graph dict)."""
    nodes = dict((graph or {}).get("nodes") or {})
    report = MethodsReport()
    if node_id not in nodes:
        report.reproducible = False
        report.gaps.append("the result's step is not in its provenance graph")
        return report
    imswitch_version = str(graph.get("imswitch_version") or "")
    if imswitch_version:
        report.software["ImSwitch"] = imswitch_version
    keys = ["imswitch"]
    for current in _order(nodes, node_id):
        node = nodes[current]
        op = str(node.get("op") or "")
        label = str(node.get("label") or node.get("plugin_id") or op)
        version = str(node.get("plugin_version") or "")
        if op == "source":
            source = node.get("source") or {}
            name = source.get("name") or source.get("path") or "a recording"
            shape = (source.get("fingerprint") or {}).get("shape")
            report.sentences.append(f"Data were read from {name}" + (f" ({' x '.join(map(str, shape))})" if shape
                                                                       else "") + ".")
        elif op == "opaque":
            report.sentences.append(f"{label} entered the analysis with no record of how it was made.")
            report.reproducible = False
            report.gaps.append(f"{label}: its origin was not recorded")
        elif op in ("external-import", "napari-import"):
            tool = str(node.get("tool") or "")
            details = node.get("details") or {}
            plugin = details.get("plugin_distribution") or node.get("plugin_name") or tool or "another program"
            plugin_version = details.get("plugin_version")
            report.sentences.append(f"{label} was done by hand in {plugin}"
                                    + (f" {plugin_version}" if plugin_version else "") + " and imported.")
            report.reproducible = False
            report.gaps.append(f"{label}: done by hand in {plugin}; only its result is recorded")
            if _TOOL_CITATION.get(tool):
                keys.append(_TOOL_CITATION[tool])
        else:
            params = _params(node.get("params"))
            report.sentences.append(f"{label}{f' (version {version})' if version else ''} was applied"
                                    + (f" with {params}" if params else "") + ".")
            if not node.get("replayable", True):
                report.reproducible = False
                report.gaps.append(f"{label}: " + "; ".join(node.get("reasons") or ["not replayable"]))
            keys.extend(citations_for(str(node.get("plugin_id") or "")))
        environment = node.get("environment") or {}
        for package, package_version in (environment.get("packages") or {}).items():
            report._note_software(str(package), str(package_version or "not installed"))
        if environment.get("python"):
            report._note_software("Python", str(environment["python"]))
        extra = dict(environment.get("extra") or {})
        for key, value in extra.items():
            key = str(key)
            if key.startswith("fiji.") and value and not isinstance(value, (dict, list)):
                report._note_software(key, str(value))
                keys.append("fiji")
            elif key.startswith(("python.import.", "napari_plugin.dep.")) and value:
                # What a Python step's code or a plugin function imports: pinnable.
                report._note_software(key.split(".", 2)[2], str(value))
        if extra.get("napari_plugin.distribution") and extra.get("napari_plugin.version"):
            report._note_software(str(extra["napari_plugin.distribution"]), str(extra["napari_plugin.version"]))
    seen = set()
    for key in keys:
        if key in CITATIONS and key not in seen:
            seen.add(key)
            report.citations.append(CITATIONS[key])
    return report
