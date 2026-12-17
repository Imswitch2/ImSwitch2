"""``python -m imswitch.improcess.workflows`` — run, validate or list.

    python -m imswitch.improcess.workflows validate WORKFLOW.yaml
    python -m imswitch.improcess.workflows run WORKFLOW.yaml --input a.h5 b.h5 --out results/
    python -m imswitch.improcess.workflows run WORKFLOW.yaml --manifest inputs.csv --out results/
    python -m imswitch.improcess.workflows run WORKFLOW.yaml --bind raw=scan.h5::data --out results/
    python -m imswitch.improcess.workflows run WORKFLOW.yaml --input a.h5 --out results/ --set radius=3
    python -m imswitch.improcess.workflows controls WORKFLOW.yaml
    python -m imswitch.improcess.workflows list
    python -m imswitch.improcess.workflows verify RESULT.h5 [--rtol 1e-6] [--json]
    python -m imswitch.improcess.workflows report RESULT.h5 [--json | --requirements]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _registry(args):
    from imswitch.improcess.workflows.runtime import bootstrap_registry

    return bootstrap_registry(user_plugins=not args.no_user_plugins)


def _load(path: str):
    from imswitch.improcess.workflows.steps import Workflow

    return Workflow.load(path)


def _control_values(items) -> dict:
    """``--set name=TEXT`` as raw control values (converted by the value
    contract against each control's field when the run is prepared)."""
    from imswitch.improcess.workflows.prepare import ControlText

    values = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--set expects name=value, got {item!r}")
        name, text = item.split("=", 1)
        if name.strip() in values:
            raise ValueError(f"--set {name.strip()} is given twice")
        values[name.strip()] = ControlText(text)
    return values


def _anchored(spec, missing, first=None):
    """A command-line path made absolute where it is found: ``first`` (a
    manifest's folder), the current directory, then the configured data
    folders (:mod:`.locate`). A path that is found nowhere is added to
    ``missing`` with every place tried. ``source_root`` would otherwise
    resolve it against the workflow file's folder, which is where a path
    written *inside* the file belongs, not one typed at the prompt."""
    from imswitch.improcess.workflows.locate import locate

    if not spec.path or Path(spec.path).is_absolute():
        return spec
    path, where, tried = locate(spec.path, first)
    if path is None:
        missing.append(f"{spec.path}: not found; looked in " + "; ".join(f"{label}: {candidate}" for label, candidate in tried))
        return spec.with_path(next(candidate for label, candidate in tried if label == "the current directory"))
    if where not in ("the current directory", first[0] if first else None):
        print(f"note: {spec.path} found in {where}: {path}")
    return spec.with_path(path)


def cmd_validate(args) -> int:
    from imswitch.improcess.workflows.prepare import ControlValueError, prepare_run, recipe_notes
    from imswitch.improcess.workflows.steps import WorkflowError, validate

    workflow = _load(args.workflow)
    registry = _registry(args)
    try:
        values = _control_values(args.set)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if values:
        try:
            prepare_run(workflow, registry=registry, values=values)
        except ControlValueError as exc:
            print(f"  {exc}", file=sys.stderr)
            print(f"{workflow.name}: the values cannot be used", file=sys.stderr)
            return 1
        except WorkflowError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        issues = []
    else:
        issues = validate(workflow, registry)
    if issues:
        for issue in issues:
            print(f"  {issue}", file=sys.stderr)
        print(f"{workflow.name}: {len(issues)} issue(s)", file=sys.stderr)
        return 1
    for note in recipe_notes(workflow, registry):
        print(f"note: {note}")
    print(f"{workflow.name}: OK ({len(workflow.steps)} steps)")
    return 0


def cmd_controls(args) -> int:
    from imswitch.improcess.workflows.prepare import describe_controls, format_value

    workflow = _load(args.workflow)
    described = describe_controls(workflow, _registry(args))
    if args.json:
        print(json.dumps(described, indent=2, default=str))
        return 0
    if not described:
        print(f"{workflow.name}: no controls")
        return 0
    for entry in described:
        if not entry.get("active", True):
            print(f"{entry['name']}: no effect while all its targets are inactive")
            for target in entry.get("targets", []):
                why = f" ({target['reason']})" if target.get("reason") else ""
                print(f"    -> {target['target']}{why}")
            continue
        kind = entry.get("type", "?")
        bounds = ""
        if entry.get("options"):
            bounds = " one of " + ", ".join(str(option) for option in entry["options"])
        elif entry.get("min") is not None or entry.get("max") is not None:
            low = entry.get("min") if entry.get("min") is not None else ""
            high = entry.get("max") if entry.get("max") is not None else ""
            bounds = f" {low}..{high}"
        unit = f" {entry['unit']}" if entry.get("unit") else ""
        value = format_value(entry["value"]) if "value" in entry else "?"
        print(f"{entry['name']}: {kind}{bounds}{unit} = {value}")
        if entry.get("label") and entry["label"] != entry["name"]:
            print(f"    {entry['label']}" + (f": {entry['help']}" if entry.get("help") else ""))
        for target in entry.get("targets", []):
            why = f" ({target['reason']})" if target.get("reason") else ""
            print(f"    -> {target['target']}{why}")
    return 0


def cmd_list(args) -> int:
    from imswitch.improcess.workflows.runtime import describe_registry

    description = describe_registry(_registry(args))
    if args.json:
        print(json.dumps(description, indent=2, default=str))
        return 0
    for section in ("reconstructors", "processors"):
        print(f"{section}:")
        for pid, info in description[section].items():
            extra = f"  ports={info['ports']}" if "ports" in info else ""
            if info.get("gui_only"):
                # Listed, but not usable here: say so now, not at validate time.
                extra += f"  GUI-ONLY: {info['gui_only']}"
            print(f"  {pid:28s} {info['name']}  [{info['version']}]{extra}")
    return 0


def _print_row(row) -> None:
    if row.ok:
        print(f"[{row.index}] ok  " + ", ".join(row.files))
        return
    line = f"[{row.index}] FAIL {row.failed_step}: {row.error}"
    if row.files:
        line += f" (written before the failure: {', '.join(row.files)})"
    print(line)


def cmd_run(args) -> int:
    from imswitch.improcess.workflows.batch import (
        bindings_for_inputs,
        rows_from_manifest,
        run_over,
    )
    from imswitch.improcess.workflows.sources import parse_binding
    from imswitch.improcess.workflows.steps import WorkflowError

    workflow = _load(args.workflow)
    source_root = args.source_root or str(Path(args.workflow).resolve().parent)
    try:
        values = _control_values(args.set)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    missing: list[str] = []
    if args.manifest:
        from imswitch.improcess.workflows.locate import locate

        manifest, where, tried = locate(args.manifest)
        if manifest is None:
            print(f"{args.manifest}: not found; looked in "
                  + "; ".join(f"{label}: {candidate}" for label, candidate in tried), file=sys.stderr)
            return 2
        if where != "the current directory":
            print(f"note: {args.manifest} found in {where}: {manifest}")
        args.manifest = str(manifest)
        bindings_list = rows_from_manifest(args.manifest, workflow)
        # Cells are relative to the manifest file, as in any CSV that lists
        # files; failing that, the same places as --input.
        manifest_dir = ("the manifest's folder", str(Path(args.manifest).resolve().parent))
        for row in bindings_list:
            row.bindings = {sid: _anchored(spec, missing, manifest_dir) for sid, spec in row.bindings.items()}
        for warning in (bindings_list[0].warnings if bindings_list else []):
            print(f"warning: {warning}", file=sys.stderr)
    elif args.input:
        bindings_list = [
            {sid: _anchored(spec, missing) for sid, spec in row.items()}
            for row in bindings_for_inputs(workflow, args.input, source_id=args.source)
        ]
    else:
        fixed = {}
        for item in args.bind or []:
            if "=" not in item:
                print(f"--bind expects source=path[::dataset], got {item!r}", file=sys.stderr)
                return 2
            sid, spec = item.split("=", 1)
            fixed[sid.strip()] = _anchored(parse_binding(spec.strip()), missing)
        bindings_list = [fixed]

    if missing:
        for line in dict.fromkeys(missing):
            print(line, file=sys.stderr)
        return 2

    # A factory, not the instance above: every row gets a fresh registry,
    # as the documentation promises, so no plugin state crosses rows.
    try:
        batch = run_over(
            workflow, bindings_list, registry=lambda: _registry(args), out_dir=args.out,
            overwrite=args.overwrite, source_root=source_root,
            mode=args.mode, allow_drift=args.allow_drift,
            verify_hash=args.verify_hash, hash_sources=args.hash_sources,
            on_row=_print_row, controls=values or None,
        )
    except WorkflowError as exc:
        # Refused before any row ran: run-wide values that cannot be used, or
        # a manifest column setting a control with no active target.
        print(str(exc), file=sys.stderr)
        return 2
    summary = Path(args.out) / (args.summary or f"{workflow.name}_summary.csv")
    batch.write_summary(summary)
    print(f"{len(batch.rows)} run(s), {len(batch.failures)} failed; summary: {summary}")
    return 0 if batch.ok else 1


def cmd_replay(args) -> int:
    from imswitch.improcess.workflows.replay import ReplayError, workflow_from_file

    registry = _registry(args)
    try:
        result = workflow_from_file(args.file, registry=registry, save_fmt=args.fmt)
    except ReplayError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    workflow = result.workflow
    if args.out_workflow:
        path = workflow.save(args.out_workflow)
        print(f"wrote {path} ({len(workflow.steps)} steps)")
    else:
        print(workflow.to_yaml() if args.out_workflow is None and not args.run else "")
    if args.run:
        from imswitch.improcess.workflows.batch import run_over

        if not args.out:
            print("--run needs --out", file=sys.stderr)
            return 2
        batch = run_over(
            workflow, [{}], registry=lambda: _registry(args), out_dir=args.out, overwrite=args.overwrite,
            mode="replay", allow_drift=args.allow_drift, verify_hash=args.verify_hash,
            on_row=lambda row: print(
                "replayed: " + ", ".join(row.files) if row.ok
                else f"FAILED at {row.failed_step}: {row.error}"
                + (f" (written before the failure: {', '.join(row.files)})" if row.files else "")
            ),
        )
        return 0 if batch.ok else 1
    return 0


def cmd_verify(args) -> int:
    from imswitch.improcess.workflows.verify import verify_file

    report = verify_file(args.file, registry=_registry(args), rtol=args.rtol, atol=args.atol,
                         allow_drift=args.allow_drift, verify_hash=args.verify_hash)
    print(report.to_json() if args.json else "\n".join(report.lines()))
    if report.verdict == "unverifiable":
        return 2
    return 0 if report.ok else 1


def cmd_report(args) -> int:
    from imswitch.improcess.model.methods_report import methods_report
    from imswitch.improcess.model.provenance_io import read_provenance

    document = read_provenance(args.file)
    if document.graph is None or not document.node:
        print(f"{args.file} holds no provenance graph", file=sys.stderr)
        return 2
    report = methods_report(document.graph, document.node)
    if args.json:
        print(report.to_json())
    elif args.requirements:
        print(report.requirements(), end="")
    else:
        print(report.text(), end="")
    return 0


def _loop_note(node: dict) -> str:
    """What a node looped over, for ``show-provenance``: ``[looped over T=2]``
    for an auto-indexed step, ``[map over T=12]`` / ``[fold over T=12, carry
    init=$item next=reg.out]`` for a loop step. Empty when it ran once."""
    looped = node.get("iterated_over") or {}
    axes = ", ".join(f"{axis}={count}" for axis, count in looped.items())
    if node.get("op") in ("map", "fold"):
        axes = axes or str((node.get("params") or {}).get("over") or "?")
        note = f"{node['op']} over {axes}"
        carry = node.get("carry")
        if node["op"] == "fold" and carry:
            note += f", carry init={carry.get('init')} next={carry.get('next')}"
        return f"  [{note}]"
    return f"  [looped over {axes}]" if axes else ""


def cmd_show(args) -> int:
    from imswitch.improcess.model.provenance_io import read_provenance

    document = read_provenance(args.file, validate=not args.no_validate)
    if args.json:
        print(json.dumps(document.to_dict(), indent=2, default=str))
        return 0
    print(f"schema {document.schema}")
    if document.artifact:
        print(f"artifact: {document.artifact.get('primary')} node={document.node} port={document.port} "
              f"files={document.artifact.get('files')}")
    if document.graph:
        nodes = document.graph["nodes"]
        print(f"graph: {len(nodes)} nodes, ImSwitch {document.graph.get('imswitch_version', '?')}")
        for node_id, node in nodes.items():
            inputs = ", ".join(f"{r['node'][-8:]}.{r['port']}" for r in node.get("inputs") or [])
            flag = "" if node.get("replayable", True) else "  [NOT REPLAYABLE: " + "; ".join(node.get("reasons") or []) + "]"
            print(f"  {node_id[-8:]}  {node.get('op'):12s} {node.get('plugin_id') or '':24s} <- {inputs or '-'}{_loop_note(node)}{flag}")
            if node.get("params"):
                print(f"           params: {json.dumps(node['params'], default=str)[:200]}")
    elif document.history:
        print("linear history only (schema 0):")
        for index, step in enumerate(document.history, start=1):
            print(f"  {index}. {step.get('operation')}  {json.dumps(step.get('params') or {}, default=str)[:200]}")
    else:
        print("no provenance in this file")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m imswitch.improcess.workflows",
                                     description="Run ImProcess workflows without the GUI")
    parser.add_argument("--no-user-plugins", action="store_true",
                        help="do not load drop-in plugins from the user plugins folder")
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate", help="check a workflow file against the installed plugins")
    p_validate.add_argument("workflow")
    p_validate.add_argument("--set", action="append", metavar="NAME=VALUE",
                            help="validate with this control value applied (repeatable)")
    p_validate.set_defaults(func=cmd_validate)

    p_controls = sub.add_parser("controls", help="list a workflow's controls: type, value, targets")
    p_controls.add_argument("workflow")
    p_controls.add_argument("--json", action="store_true")
    p_controls.set_defaults(func=cmd_controls)

    p_list = sub.add_parser("list", help="list plugins, their versions, ports and default params")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_run = sub.add_parser("run", help="run a workflow over one or more inputs")
    p_run.add_argument("workflow")
    p_run.add_argument("--out", required=True, help="output directory")
    p_run.add_argument("--input", nargs="*", help="input paths (path or path::dataset) for a one-source workflow; a relative path is "
                       "looked for in the current directory, then the configured data folders")
    p_run.add_argument("--source", help="which source step --input binds (when there are several)")
    p_run.add_argument("--manifest", help="CSV with one column per source id; a relative path in it is looked for in the CSV's folder, "
                       "then as for --input")
    p_run.add_argument("--bind", action="append", help="source=path[::dataset] (repeatable); a relative path is looked for as for --input")
    p_run.add_argument("--source-root", help="directory the relative `path:` of a source written in the workflow file resolves "
                             "against (default: the workflow file's folder)")
    p_run.add_argument("--overwrite", action="store_true", help="allow overwriting existing outputs")
    p_run.add_argument("--mode", choices=("run", "replay"), default="run")
    p_run.add_argument("--allow-drift", action="store_true", help="replay even if sources differ from the recorded ones")
    p_run.add_argument("--hash-sources", action="store_true",
                       help="record a sha256 of every file source in the provenance (slower; enables --verify-hash on replay)")
    p_run.add_argument("--verify-hash", action="store_true",
                       help="in replay mode, require and check the recorded sha256 of every source")
    p_run.add_argument("--summary", help="summary CSV name inside --out")
    p_run.add_argument("--set", action="append", metavar="NAME=VALUE",
                       help="set a control for every run (repeatable); a manifest column named after the "
                            "control overrides it per row")
    p_run.set_defaults(func=cmd_run)

    p_replay = sub.add_parser("replay", help="turn a saved result's provenance into a workflow, and optionally run it")
    p_replay.add_argument("file", help="a file ImProcess wrote (OME-TIFF, HDF5, Zarr, CSV with companion)")
    p_replay.add_argument("--out-workflow", help="write the workflow here (.yaml or .json); default: print YAML")
    p_replay.add_argument("--fmt", help="format for the replayed save (default: the file's own)")
    p_replay.add_argument("--run", action="store_true", help="also run it, in replay mode")
    p_replay.add_argument("--out", help="output directory for --run")
    p_replay.add_argument("--overwrite", action="store_true")
    p_replay.add_argument("--allow-drift", action="store_true", help="run even if the sources changed (then it is a run, not a replay)")
    p_replay.add_argument("--verify-hash", action="store_true",
                          help="require and check the sha256 recorded for every source (needs a run made with --hash-sources)")
    p_replay.set_defaults(func=cmd_replay)

    p_verify = sub.add_parser("verify", help="rebuild a saved result from its provenance, run it here and "
                                             "compare with the stored data (exit 0 reproduced, 1 different, 2 cannot tell)")
    p_verify.add_argument("file", help="a file ImProcess wrote")
    p_verify.add_argument("--rtol", type=float, default=0.0,
                          help="accept differences up to this fraction of the stored data's range (default 0: bit for bit)")
    p_verify.add_argument("--atol", type=float, default=0.0, help="accept absolute differences up to this")
    p_verify.add_argument("--allow-drift", action="store_true", help="run even if a source changed since")
    p_verify.add_argument("--verify-hash", action="store_true",
                          help="also require and check each source's recorded sha256")
    p_verify.add_argument("--json", action="store_true", help="the report as JSON")
    p_verify.set_defaults(func=cmd_verify)

    p_report = sub.add_parser("report", help="the methods text, software, pinned requirements and citations "
                                             "of a saved result, from its provenance")
    p_report.add_argument("file", help="a file ImProcess wrote")
    group = p_report.add_mutually_exclusive_group()
    group.add_argument("--json", action="store_true", help="the report as JSON")
    group.add_argument("--requirements", action="store_true", help="only the pinned requirements (pip -r)")
    p_report.set_defaults(func=cmd_report)

    p_show = sub.add_parser("show-provenance", help="print the provenance a file carries (what to hand an LLM)")
    p_show.add_argument("file")
    p_show.add_argument("--json", action="store_true", help="the full document as JSON")
    p_show.add_argument("--no-validate", action="store_true")
    p_show.set_defaults(func=cmd_show)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
