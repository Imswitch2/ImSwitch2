"""The workflow being edited, and the operations an editor needs on it.

A :class:`WorkflowDocument` wraps one :class:`Workflow`. Every edit goes
through a method here rather than through the step dataclasses directly, so
the rules that make a workflow file run stay in one place: an id that is
free, a reference that points backwards, ``params`` that hold only what
differs from the plugin's defaults, a step that is never moved in front of
its inputs. After any edit :meth:`issues` says what is now wrong -- the
runtime's own :func:`validate` first, then what the editor can add to it
(a value that is not one of its field, a path template with a placeholder
nobody fills, two saves writing one file).

Graph operations -- connect, disconnect, splice, delete, copy and paste --
keep the file runnable as a graph editor uses it: the list is put back in a
valid order after a connection (moving as little as possible and keeping the
order of Source and Save steps), a loop is refused, a Save never loses its
input, and positions live in ``metadata.editor``. ``history`` undoes and redoes
any edit made inside ``history.edit(label)``.

**Controls** (schema 2) name parameters a run may set; their value lives in
the target steps' ``params``, always written explicitly, and the control owns
it: editing a target's parameter sets the control (every target), resetting
it resets the control, and bulk edits leave targets alone unless they set
them. **Bypass** keeps a process or save step in the file but out of the run.
The rules are in ``docs/design/plans/improcess-workflow-schema-2.md`` (8.1).

Qt-free, so the same object serves a test, a command line and a window.
"""

from __future__ import annotations

import copy
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from imswitch.imcommon.model.param_spec import ParamField
from imswitch.imcommon.model.workfloweditor.catalog import PROCESSOR, RECONSTRUCTOR, Catalog, PluginEntry
from imswitch.imcommon.model.workfloweditor.commands import DocumentHistory
from imswitch.imcommon.model.workfloweditor.graph import CycleError, ancestors, is_ordered, stable_order
from imswitch.imcommon.model.workflow.sources import SourceSpec
from imswitch.imcommon.model.workflow.steps import (
    CARRY_PORT,
    CONTROL_NAME_PATTERN,
    DEFAULT_PORT,
    DEFAULT_SAVE_TEMPLATE,
    SOURCE_PORT,
    Consolidate,
    Control,
    Fold,
    Map,
    Issue,
    Process,
    Reconstruct,
    Ref,
    Save,
    Source,
    Workflow,
    WorkflowError,
    parse_ref,
    parse_target,
    step_from_dict,
    validate,
)

STEP_KINDS = ("source", "reconstruct", "consolidate", "process", "save")
_ID_PREFIX = {"source": "src", "reconstruct": "rec", "consolidate": "cons", "process": "proc", "save": "save"}
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_\-]+$")
_KEEP = object()


class DocumentError(ValueError):
    """The edit cannot be made as asked; the document is unchanged."""


@dataclass(frozen=True)
class PortOption:
    """One port an earlier step can offer to a later one.

    ``port`` is ``None`` for a step's only port (a source's ``data``, a
    reconstruction's ``out``): the reference is then just the step id, as
    the file format prefers. A ``pattern`` option stands for a family of
    data-dependent ports (``C0, C1, …``); its ``port`` is the pattern and the
    user types the member.
    """

    step: str
    port: str | None
    label: str
    pattern: bool = False

    @property
    def ref(self) -> str:
        return self.step if self.port is None or self.pattern else f"{self.step}.{self.port}"


def _kind(step) -> str:
    return str(getattr(step, "kind", ""))


def _refs_of(step) -> list[Ref]:
    if isinstance(step, Save):
        return [step.input]
    return list(getattr(step, "inputs", []) or [])


def _set_refs(step, refs: list[Ref]) -> None:
    if isinstance(step, Save):
        step.input = refs[0]
    else:
        step.inputs = list(refs)


def _prune_editor_state(metadata) -> None:
    """Drop an empty ``positions`` or ``frames`` and then an empty ``editor`` from ``metadata``."""
    if not isinstance(metadata, dict) or not isinstance(metadata.get("editor"), dict):
        return
    editor = metadata["editor"]
    if editor.get("positions") == {}:
        del editor["positions"]
    if editor.get("frames") == []:
        del editor["frames"]
    if not editor:
        del metadata["editor"]


def _refs_point_backwards(steps: list) -> str | None:
    """Why the order is wrong (a reference to a later or missing step), or None."""
    seen: set[str] = set()
    for step in steps:
        for ref in _refs_of(step):
            if ref.step not in seen:
                return f"{step.id} would come before its input {ref.step!r}"
        seen.add(step.id)
    return None


class WorkflowDocument:
    """One workflow under edit; see the module docstring."""

    def __init__(self, workflow: Workflow | None = None, *, catalog: Catalog | None = None, path=None):
        self.workflow = workflow if workflow is not None else Workflow("workflow")
        self.catalog = catalog
        self.path = Path(path) if path else None
        self.dirty = False
        #: Bumped on every edit; a view compares it to know whether to rebuild.
        self.revision = 0
        #: Notes from the last import (replay warnings); informational.
        self.notes: list[str] = []
        #: Undo/redo of edits made inside ``history.edit(label)``.
        self.history = DocumentHistory(self)
        #: Inputs to bind and the warnings about interactive steps left out, when the
        #: document was made around a Fiji/napari step (``from_result``); else empty.
        self.inputs: list[tuple[str, str]] = []
        self.interactive: list[str] = []
        #: The schema of the file as last read or written (None: no file yet).
        self._file_schema = int(getattr(self.workflow, "schema", 1) or 1) if self.path else None
        #: Set by :meth:`save` when that save made the file schema 2: the
        #: editor says once that it now needs this version of ImSwitch.
        self.schema_raised = False

    # -- files ------------------------------------------------------------------

    @classmethod
    def load(cls, path, catalog: Catalog | None = None) -> "WorkflowDocument":
        return cls(Workflow.load(path), catalog=catalog, path=path)

    def save(self, path=None) -> Path:
        target = Path(path) if path else self.path
        if target is None:
            raise DocumentError("no file name to save to")
        self._prune_empty_editor_state()
        written = self.workflow.save(target)
        schema = self.workflow.required_schema
        self.schema_raised = schema > 1 and (self._file_schema or 1) < schema
        self._file_schema = schema
        self.path = written
        self.dirty = False
        return written

    def to_dict(self) -> dict:
        self._prune_empty_editor_state()
        return self.workflow.to_dict()

    def to_yaml(self) -> str:
        self._prune_empty_editor_state()
        return self.workflow.to_yaml()

    def snapshot(self) -> dict:
        """A deep copy of :meth:`to_dict` that leaves the document as it is
        (what undo records: reading :attr:`editor_metadata` is not an edit)."""
        payload = copy.deepcopy(self.workflow.to_dict())
        _prune_editor_state(payload.get("metadata"))
        if payload.get("metadata") == {}:
            del payload["metadata"]
        return payload

    def _prune_empty_editor_state(self) -> None:
        """Reading :attr:`editor_metadata` creates it; a file nobody laid out
        must not gain an empty ``editor: {}`` just because it was opened."""
        _prune_editor_state(self.workflow.metadata)

    @property
    def name(self) -> str:
        return self.workflow.name

    @property
    def editor_metadata(self) -> dict:
        """Editor-only state, kept under ``metadata.editor``: it round-trips
        through the file and the runner never reads it."""
        return self.workflow.metadata.setdefault("editor", {})

    # -- queries ----------------------------------------------------------------

    @property
    def steps(self) -> list:
        return self.workflow.steps

    def has(self, step_id: str) -> bool:
        return any(step.id == step_id for step in self.steps)

    def step(self, step_id: str):
        return self.workflow.step(step_id)

    def index_of(self, step_id: str) -> int:
        for index, step in enumerate(self.steps):
            if step.id == step_id:
                return index
        raise KeyError(step_id)

    def entry_for(self, step) -> PluginEntry | None:
        """The catalogue entry behind a reconstruct/consolidate/process step."""
        if self.catalog is None:
            return None
        if isinstance(step, (Reconstruct, Consolidate)):
            return self.catalog.reconstructor(step.reconstructor)
        if isinstance(step, Process):
            return self.catalog.processor(step.processor)
        return None

    def descriptor_for(self, step):
        """The catalogue's descriptor of a registered step kind (one the
        editor does not know by class), or ``None``."""
        if self.catalog is None or isinstance(step, (Source, Reconstruct, Consolidate, Process, Save)):
            return None
        return self.catalog.step(_kind(step))

    def _takes_params(self, step) -> bool:
        if isinstance(step, (Reconstruct, Process)):
            return True
        return self.descriptor_for(step) is not None and hasattr(step, "params")

    def defaults_for(self, step_id: str) -> dict:
        step = self.step(step_id)
        entry = self.entry_for(step)
        if entry is not None:
            more = {f.key: f.default for f in entry.step_fields(getattr(step, "params", None))}
            # A reconstructor's series options are reserved step parameters:
            # at their default they are not written, like any other.
            series = {f.key: f.default for f in getattr(entry, "series_fields", ())}
            return {**more, **entry.defaults(), **series}
        descriptor = self.descriptor_for(step)
        return descriptor.defaults(step) if descriptor is not None else {}

    def effective_params(self, step_id: str) -> dict:
        """What the run will use: the defaults with the step's params over them."""
        step = self.step(step_id)
        return {**self.defaults_for(step_id), **dict(getattr(step, "params", {}) or {})}

    def new_id(self, kind: str) -> str:
        """The first free ``src1``, ``rec1``, ``cons1``, ``proc1`` or ``save1``."""
        prefix = _ID_PREFIX.get(kind, re.sub(r"[^a-z0-9]", "", str(kind).lower())[:4] or "step")
        taken = {step.id for step in self.steps} | {control.name for control in self.workflow.controls}
        number = 1
        while f"{prefix}{number}" in taken:
            number += 1
        return f"{prefix}{number}"

    def producers_before(self, step_id: str | None) -> list:
        """Earlier steps that produce a port (every kind but ``Save``)."""
        stop = self.index_of(step_id) if step_id is not None else len(self.steps)
        return [step for step in self.steps[:stop]
                if not isinstance(step, Save) and getattr(self.descriptor_for(step), "produces", True)]

    def port_options(self, step_id: str | None) -> list[PortOption]:
        """Every port a step placed at ``step_id`` (or at the end) may reference."""
        options: list[PortOption] = []
        for step in self.producers_before(step_id):
            if isinstance(step, Source):
                options.append(PortOption(step.id, None, f"{step.id} ({SOURCE_PORT})"))
            elif isinstance(step, (Reconstruct, Consolidate, Map)):
                options.append(PortOption(step.id, None, f"{step.id} ({DEFAULT_PORT})"))
                if isinstance(step, Fold):
                    options.append(PortOption(step.id, CARRY_PORT, f"{step.id}.{CARRY_PORT} (last carried value)"))
            elif isinstance(step, Process):
                entry = self.entry_for(step)
                spec = entry.output_spec(step.params) if entry is not None else None
                ports = tuple(spec.ports or ()) if spec is not None else (DEFAULT_PORT,)
                fan_out = len(step.inputs) > 1 and entry is not None and entry.max_inputs == 1
                for index, port in enumerate(ports):
                    only = len(ports) == 1 and not (spec is not None and spec.pattern)
                    options.append(PortOption(step.id, None if only and index == 0 else port,
                                              f"{step.id}.{port}" if not only else f"{step.id} ({port})"))
                    if fan_out and only:
                        for position in range(1, len(step.inputs)):
                            options.append(PortOption(step.id, f"{port}{position}", f"{step.id}.{port}{position}"))
                if spec is not None and spec.pattern:
                    options.append(PortOption(step.id, spec.pattern, f"{step.id}.<{spec.pattern}>", pattern=True))
            else:
                descriptor = self.descriptor_for(step)
                if descriptor is None:
                    continue
                ports = descriptor.ports_of(step)
                for index, port in enumerate(ports):
                    lone = len(ports) == 1
                    options.append(PortOption(step.id, None if lone else port,
                                              f"{step.id} ({port})" if lone else f"{step.id}.{port}"))
        return options

    # -- issues -----------------------------------------------------------------

    def issues(self) -> list[Issue]:
        """Everything wrong, the runtime's checks first, the editor's after."""
        registry = self.catalog.registry if self.catalog is not None else None
        found = list(validate(self.workflow, registry, field_for=self._field_for))
        found.extend(self._editor_issues())
        return found

    def issues_for(self, step_id: str) -> list[Issue]:
        return [issue for issue in self.issues() if issue.step == step_id]

    def _editor_issues(self) -> list[Issue]:
        found: list[Issue] = []
        placeholders = set(self.catalog.path_placeholders) if self.catalog is not None else None
        saves_seen: dict[tuple, Save] = {}
        for step in self.steps:
            if getattr(step, "bypass", False):
                continue        # it never runs: its parameters and file are not checked (plan 5.3)
            if isinstance(step, (Reconstruct, Process)):
                entry = self.entry_for(step)
                if entry is None:
                    continue
                for key, value in dict(step.params or {}).items():
                    field = entry.field(key)
                    if field is None:
                        continue
                    problem = field.problem_with(value)
                    if problem:
                        found.append(Issue(step.id, f"{key}: {value!r} {problem}"))
            elif isinstance(step, Save):
                if placeholders is not None:
                    for unknown in self._unknown_placeholders(step.path_template, placeholders):
                        found.append(Issue(step.id, f"unknown placeholder {{{unknown}}} in path template"))
                signature = self._save_signature(step)
                if signature is not None:
                    earlier = saves_seen.get(signature)
                    if earlier is not None:
                        found.append(Issue(step.id, f"writes the same file as save {earlier.id!r}"))
                    else:
                        saves_seen[signature] = step
        return found

    @staticmethod
    def _unknown_placeholders(template: str, known: set[str]) -> list[str]:
        try:
            names = [name for _text, name, _spec, _conv in string.Formatter().parse(template) if name]
        except ValueError:
            return ["<malformed template>"]
        return sorted({name.split(".")[0].split("[")[0] for name in names} - known)

    @staticmethod
    def _save_signature(step: Save):
        """What makes two saves land on one file: the same template, the same
        format, and nothing in the template that tells them apart."""
        template = step.path_template
        if "{step}" in template:
            return None
        input_part = str(step.input) if "{input_step}" in template or "{name}" in template else ""
        return (template, step.fmt, input_part)

    # -- edits ------------------------------------------------------------------

    def _touch(self) -> None:
        self.dirty = True
        self.revision += 1

    def set_name(self, name: str) -> None:
        self.workflow.name = str(name or "workflow")
        self._touch()

    def set_description(self, text: str) -> None:
        self.workflow.description = str(text or "")
        self._touch()

    def add_step(self, kind: str, plugin_id: str | None = None, *, after: str | None = None,
                 step_id: str | None = None, inputs: Iterable = ()):
        """Insert a new step and return it.

        It goes right after ``after`` (or at the end), but never before one
        of its ``inputs``. A process or save step given no inputs takes the
        step it follows as its input when that step produces a port.
        """
        descriptor = self.catalog.step(kind) if self.catalog is not None and kind not in STEP_KINDS else None
        if kind not in STEP_KINDS and descriptor is None:
            raise DocumentError(f"unknown step kind {kind!r}")
        step_id = self._check_free_id(step_id) if step_id else self.new_id(kind)
        refs = [parse_ref(ref) for ref in inputs]
        takes_input = kind in ("process", "save") or (descriptor is not None and not descriptor.is_source)
        if not refs and after is not None and takes_input:
            previous = self.step(after)
            if not isinstance(previous, Save) and getattr(self.descriptor_for(previous), "produces", True):
                refs = [Ref(previous.id)]
        if descriptor is not None:
            if descriptor.make is None:
                raise DocumentError(f"the editor cannot make a {kind!r} step")
            try:
                step = descriptor.make(step_id, refs if not descriptor.is_source else [])
            except (ValueError, TypeError) as exc:
                raise DocumentError(f"cannot make a {kind!r} step: {exc}") from exc
            index = self.index_of(after) + 1 if after is not None else len(self.steps)
            for ref in refs:
                if self.has(ref.step):
                    index = max(index, self.index_of(ref.step) + 1)
            self.steps.insert(index, step)
            self._touch()
            return step
        if kind in ("reconstruct", "consolidate", "process") and not plugin_id:
            raise DocumentError(f"a {kind} step needs a plugin id")
        if kind == "source":
            step = Source(step_id)
        elif kind == "reconstruct":
            step = Reconstruct(step_id, plugin_id, inputs=refs)
        elif kind == "consolidate":
            step = Consolidate(step_id, plugin_id, inputs=refs)
        elif kind == "process":
            step = Process(step_id, plugin_id, inputs=refs)
        else:
            if not refs:
                raise DocumentError("a save step needs an input")
            step = Save(step_id, input=refs[0])
        index = self.index_of(after) + 1 if after is not None else len(self.steps)
        for ref in refs:
            if self.has(ref.step):
                index = max(index, self.index_of(ref.step) + 1)
        self.steps.insert(index, step)
        self._touch()
        return step

    def remove_step(self, step_id: str):
        """Remove a step. References to it are left in place and reported."""
        removed = self.steps.pop(self.index_of(step_id))
        self._drop_targets({step_id})
        self._touch()
        return removed

    def move_step(self, step_id: str, new_index: int) -> None:
        """Reorder; refused when a step would precede one of its inputs."""
        steps = list(self.steps)
        step = steps.pop(self.index_of(step_id))
        new_index = max(0, min(int(new_index), len(steps)))
        steps.insert(new_index, step)
        problem = _refs_point_backwards(steps)
        if problem:
            raise DocumentError(problem)
        self.steps[:] = steps
        self._touch()

    def rename_step(self, step_id: str, new_id: str) -> None:
        """Rename a step and every reference to it, its position, and the
        provenance node a replayed workflow recorded for it."""
        if new_id == step_id:
            return
        new_id = self._check_free_id(new_id)
        step = self.step(step_id)
        step.id = new_id
        for later in self.steps:
            if isinstance(later, Map):
                # A map's body reads outer steps by id too: rename those
                # first, so the map's cables already match the new id.
                later.rename_outer({step_id: Ref(new_id)})
            refs = _refs_of(later)
            if any(ref.step == step_id for ref in refs):
                _set_refs(later, [Ref(new_id, ref.port) if ref.step == step_id else ref for ref in refs])
        positions = self._stored_positions()
        if positions is not None and step_id in positions:
            positions[new_id] = positions.pop(step_id)
        nodes = self.workflow.metadata.get("provenance_nodes")
        if isinstance(nodes, dict) and step_id in nodes:
            nodes[new_id] = nodes.pop(step_id)
        for control in self.workflow.controls:
            control.targets = [f"{new_id}.{parse_target(t)[1]}" if (parse_target(t) or ("",))[0] == step_id else t
                               for t in control.targets]
        self._touch()

    def _check_free_id(self, step_id: str) -> str:
        step_id = str(step_id or "")
        if not _ID_PATTERN.match(step_id):
            raise DocumentError(f"bad step id {step_id!r}; use letters, digits, '_' and '-'")
        if self.has(step_id):
            raise DocumentError(f"a step named {step_id!r} already exists")
        if any(control.name == step_id for control in self.workflow.controls):
            raise DocumentError(f"{step_id!r} is the name of a control; a manifest column could not tell them apart")
        return step_id

    def set_plugin(self, step_id: str, plugin_id: str) -> None:
        """Change the plugin; parameters the new one does not take are dropped."""
        step = self.step(step_id)
        if isinstance(step, (Reconstruct, Consolidate)):
            step.reconstructor = str(plugin_id)
        elif isinstance(step, Process):
            step.processor = str(plugin_id)
        else:
            raise DocumentError(f"{step_id} is a {_kind(step)} step and has no plugin")
        entry = self.entry_for(step)
        allowed = entry.param_keys() if entry is not None else None
        if allowed is not None and step.params:
            step.params = {key: value for key, value in step.params.items() if key in allowed}
        self._touch()

    def set_param(self, step_id: str, key: str, value) -> None:
        """Set one parameter; a value equal to the plugin's default is removed
        instead, so ``params`` keeps holding only what differs. A parameter a
        control owns is set through the control: every target takes it."""
        step = self.step(step_id)
        if not self._takes_params(step):
            raise DocumentError(f"{step_id} takes no parameters")
        control = self.control_of(step_id, key)
        if control is not None:
            self.set_control_value(control.name, value)
            return
        params = dict(step.params or {})
        defaults = self.defaults_for(step_id)
        if key in defaults and _same(defaults[key], value):
            params.pop(key, None)
        else:
            params[key] = value
        step.params = params
        self._touch()

    def clear_param(self, step_id: str, key: str) -> None:
        """Back to the default; for a parameter a control owns, the control's
        reset (refused when its targets' defaults differ)."""
        if self.control_of(step_id, key) is not None:
            self.reset_control(self.control_of(step_id, key).name)
            return
        step = self.step(step_id)
        params = dict(getattr(step, "params", {}) or {})
        params.pop(key, None)
        if hasattr(step, "params"):
            step.params = params
        self._touch()

    def set_params(self, step_id: str, params: Mapping[str, Any]) -> None:
        """Replace every parameter; defaults are dropped as in :meth:`set_param`.

        A parameter a control owns keeps its control's value unless ``params``
        gives it another, which then sets the control; two of one control's
        parameters given different new values are refused.
        """
        step = self.step(step_id)
        if not self._takes_params(step):
            raise DocumentError(f"{step_id} takes no parameters")
        params = dict(params)
        owned = self.exposed(step_id)
        changes: dict[str, list] = {}
        current = dict(step.params or {})
        for key, name in owned.items():
            if key in params and not _same(params[key], current.get(key, _KEEP)):
                changes.setdefault(name, []).append(params[key])
        for name, values in changes.items():
            if any(not _same(values[0], other) for other in values[1:]):
                raise DocumentError(f"two parameters of control {name!r} were given different values; "
                                    "a control has one value")
        defaults = self.defaults_for(step_id)
        kept = {key: current[key] for key in owned if key in current}
        step.params = {
            **{key: value for key, value in params.items()
               if key not in owned and not (key in defaults and _same(defaults[key], value))},
            **kept,
        }
        for name, values in changes.items():
            self.set_control_value(name, values[0])
        self._touch()

    def minimize_params(self) -> int:
        """Drop every parameter equal to its default, workflow-wide.

        A workflow exported from a result carries the full effective
        parameter set; this brings it back to "only what you change".
        Returns how many values were dropped.
        """
        dropped = 0
        for step in self.steps:
            if not self._takes_params(step) or not step.params:
                continue
            defaults = self.defaults_for(step.id)
            owned = self.exposed(step.id)      # a control's value is always written
            kept = {key: value for key, value in step.params.items()
                    if key in owned or not (key in defaults and _same(defaults[key], value))}
            dropped += len(step.params) - len(kept)
            step.params = kept
        if dropped:
            self._touch()
        return dropped

    def set_attribute(self, step_id: str, key: str, value) -> None:
        """Set one of a registered step's own fields (``step.<key>``), as its
        descriptor declares them; the step checks the value as it does when
        loaded. When the step's parameters depend on the field (a gate's on
        its rule), the ones the new value does not take are dropped and the
        missing ones take their defaults."""
        step = self.step(step_id)
        descriptor = self.descriptor_for(step)
        if descriptor is None or descriptor.attribute(key) is None:
            raise DocumentError(f"{step_id} has no field {key!r}")
        before = dict(step.__dict__)
        setattr(step, key, value)
        if descriptor.fields_for is not None and hasattr(step, "params"):
            fields = descriptor.params_fields(step)
            keys = {field.key for field in fields}
            kept = {k: v for k, v in dict(step.params or {}).items() if k in keys}
            step.params = kept
        check = getattr(step, "__post_init__", None)
        try:
            if callable(check):
                check()
        except ValueError as exc:
            step.__dict__.update(before)
            raise DocumentError(str(exc)) from exc
        self._touch()

    def set_inputs(self, step_id: str, refs: Iterable) -> None:
        step = self.step(step_id)
        parsed = [parse_ref(ref) for ref in refs]
        if isinstance(step, Source) or getattr(self.descriptor_for(step), "is_source", False):
            raise DocumentError("a source has no inputs")
        if isinstance(step, Save):
            if len(parsed) != 1:
                raise DocumentError("a save step takes exactly one input")
            step.input = parsed[0]
        else:
            step.inputs = parsed
        self._touch()

    def set_source(self, step_id: str, *, path=_KEEP, dataset=_KEEP, source_kind=_KEEP) -> None:
        """Change where a source points. A new path or dataset drops the
        recorded fingerprint, which described the old file."""
        step = self.step(step_id)
        if not isinstance(step, Source):
            raise DocumentError(f"{step_id} is not a source step")
        old = step.source
        new_path = old.path if path is _KEEP else (str(path) if path else None)
        new_dataset = old.dataset if dataset is _KEEP else (str(dataset) if dataset else None)
        new_kind = old.source_kind if source_kind is _KEEP else str(source_kind or "auto")
        changed = (new_path, new_dataset) != (old.path, old.dataset)
        try:
            step.source = SourceSpec(
                path=new_path, dataset=new_dataset, source_kind=new_kind,
                metadata=dict(old.metadata), fingerprint={} if changed else dict(old.fingerprint),
            )
        except Exception as exc:
            raise DocumentError(str(exc)) from exc
        self._touch()

    def set_save(self, step_id: str, *, fmt: str | None = None, path_template: str | None = None) -> None:
        step = self.step(step_id)
        if not isinstance(step, Save):
            raise DocumentError(f"{step_id} is not a save step")
        if fmt is not None:
            step.fmt = str(fmt)
        if path_template is not None:
            step.path_template = str(path_template) or DEFAULT_SAVE_TEMPLATE
        self._touch()

    def set_restriction(self, step_id: str, restriction: dict | None) -> None:
        step = self.step(step_id)
        if not isinstance(step, Process):
            raise DocumentError(f"{step_id} is not a process step")
        step.restriction = dict(restriction) if restriction else None
        self._touch()

    # -- controls (schema 2) ----------------------------------------------------

    @property
    def controls(self) -> list[Control]:
        return list(self.workflow.controls)

    def control(self, name: str) -> Control:
        for control in self.workflow.controls:
            if control.name == name:
                return control
        raise DocumentError(f"there is no control {name!r}")

    def control_of(self, step_id: str, key: str) -> Control | None:
        """The control that owns ``step_id.key``, if one does."""
        target = f"{step_id}.{key}"
        for control in self.workflow.controls:
            if target in control.targets:
                return control
        return None

    def exposed(self, step_id: str) -> dict[str, str]:
        """``{key: control name}`` for the parameters of ``step_id`` a control owns."""
        found = {}
        for control in self.workflow.controls:
            for target in control.targets:
                parsed = parse_target(target)
                if parsed is not None and parsed[0] == step_id:
                    found[parsed[1]] = control.name
        return found

    def _registry(self):
        return self.catalog.registry if self.catalog is not None else None

    def _field_for(self, step, key: str):
        """A registered step kind's parameter field (its descriptor's), so a
        control may expose it too (a pipeline's gate interval, an action's
        margin); ``None`` for anything else."""
        descriptor = self.descriptor_for(step)
        if descriptor is None or not hasattr(step, "params"):
            return None
        return next((field for field in descriptor.params_fields(step) if field.key == key), None)

    def _control_states(self, trial, **kwargs):
        from imswitch.imcommon.model.workflow.prepare import control_states

        return control_states(trial, self._registry(), field_for=self._field_for, **kwargs)

    def control_state(self, name: str):
        """The control's :class:`~imswitch.imcommon.model.workflow.prepare.ControlState`:
        its targets (active unless bypassed), combined field and value. A
        control whose targets are all bypassed is given the field its targets
        would have, so it stays editable (it writes their parameters)."""
        control = self.control(name)
        trial = Workflow(self.workflow.name, self.workflow.steps, controls=[control])
        states, _issues = self._control_states(trial)
        state = states.get(name)
        if state is not None and not state.active:
            everything, _issues = self._control_states(trial, reason_for=lambda _sid: "")
            inactive = everything.get(name)
            if inactive is not None:
                inactive.targets = list(state.targets)
                state = inactive
        return state

    def control_value(self, name: str):
        """The value the control's active targets hold (its first target's when
        all are bypassed); ``None`` when no target holds one."""
        targets = [parse_target(t) for t in self.control(name).targets]
        targets = [t for t in targets if t is not None and self.has(t[0])]
        active = [t for t in targets if not getattr(self.step(t[0]), "bypass", False)]
        for step_id, key in active or targets:
            params = self.effective_params(step_id)
            if key in params:
                return params[key]
        return None

    def _check_control_name(self, name: str, *, renaming: str | None = None) -> str:
        name = str(name or "").strip()
        if not CONTROL_NAME_PATTERN.match(name):
            raise DocumentError(f"bad control name {name!r}: use letters, digits and '_', not starting with a digit")
        if any(c.name == name for c in self.workflow.controls if c.name != renaming):
            raise DocumentError(f"there already is a control named {name!r}")
        if self.has(name):
            raise DocumentError(f"{name!r} is the id of a step; a manifest column could not tell them apart")
        return name

    def _write_target(self, target: str, value) -> None:
        """Write ``value`` into a target's ``params``, explicitly (even when it
        equals the default: a control's value is always written)."""
        parsed = parse_target(target)
        if parsed is None or not self.has(parsed[0]):
            return
        step = self.step(parsed[0])
        if isinstance(step, (Reconstruct, Process)) or self._field_for(step, parsed[1]) is not None:
            step.params = {**dict(step.params or {}), parsed[1]: value}

    def _target_problems(self, name: str) -> list[str]:
        """What the target rules (plan 4.5) say about control ``name``, checked
        on its own: another control's problems do not refuse an edit of this
        one (names and ownership are checked by the operations themselves)."""
        trial = Workflow(self.workflow.name, self.workflow.steps, controls=[self.control(name)])
        _states, issues = self._control_states(trial)
        return [issue.message for issue in issues]

    def _guarded(self, name: str, change) -> None:
        """Make ``change`` and keep it only when control ``name`` still obeys
        the target rules; otherwise put everything back and refuse."""
        controls = copy.deepcopy(self.workflow.controls)
        params = {step.id: dict(step.params or {}) for step in self.steps if hasattr(step, "params")}
        try:
            change()
            problems = self._target_problems(name)
        except BaseException:
            problems = None
            self._restore_controls(controls, params)
            raise
        if problems:
            self._restore_controls(controls, params)
            raise DocumentError(problems[0])

    def _restore_controls(self, controls, params) -> None:
        self.workflow.controls = controls
        for step in self.steps:
            if step.id in params:
                step.params = params[step.id]

    def add_control(self, name: str, target: str, *, label: str = "", help: str = "") -> Control:
        """Expose ``target`` (``step.param``) as a new control; its value is the
        target's current one, written into its ``params``."""
        name = self._check_control_name(name)
        if parse_target(target) is None:
            raise DocumentError(f"bad target {target!r}; expected 'step.param'")
        owner = self._owner(target)
        if owner is not None:
            raise DocumentError(f"{target} is already exposed as {owner!r}")
        step_id, key = parse_target(target)
        if not self.has(step_id):
            raise DocumentError(f"there is no step {step_id!r}")
        value = self.effective_params(step_id).get(key)
        control = Control(name, [target], label=str(label or ""), help=str(help or ""))

        def change():
            self.workflow.controls.append(control)
            self._write_target(target, value)

        self._guarded(name, change)
        self._touch()
        return control

    def _owner(self, target: str) -> str | None:
        for control in self.workflow.controls:
            if target in control.targets:
                return control.name
        return None

    def add_target(self, name: str, target: str) -> None:
        """Add ``target`` to control ``name``: it **adopts** the control's value.
        Refused, with the reason, when it cannot share the control's field or
        that value does not fit it."""
        from imswitch.imcommon.model.workflow.prepare import control_value as checked_value

        control = self.control(name)
        if parse_target(target) is None:
            raise DocumentError(f"bad target {target!r}; expected 'step.param'")
        owner = self._owner(target)
        if owner == name:
            raise DocumentError(f"{target} is already a target of {name!r}")
        if owner is not None:
            raise DocumentError(f"{target} is already exposed as {owner!r}")
        value = self.control_value(name)

        def change():
            control.targets.append(target)
            self._write_target(target, value)
            problems = self._target_problems(name)       # can they share a field at all?
            if problems:
                raise DocumentError(problems[0])
            state = self.control_state(name)
            if state is not None and state.spec is not None:
                try:
                    checked_value(value, state)
                except ValueError as exc:
                    raise DocumentError(f"{target} cannot take {name!r}'s value: {exc}") from None
            self._check_field(target, value)

        self._guarded(name, change)
        self._touch()

    def _check_field(self, target: str, value) -> None:
        """A target's own field must take ``value`` (a bypassed target is not
        in the combined field, but will run with the value once switched on)."""
        parsed = parse_target(target)
        if parsed is None or not self.has(parsed[0]):
            return
        entry = self.entry_for(self.step(parsed[0]))
        field = entry.field(parsed[1]) if entry is not None else self._field_for(self.step(parsed[0]), parsed[1])
        problem = field.problem_with(value) if field is not None else None
        if problem:
            raise DocumentError(f"{target} cannot take {value!r}: {problem}")

    def remove_target(self, name: str, target: str) -> None:
        """Stop ``target`` being set by ``name`` (its value stays); a control
        left without targets goes."""
        control = self.control(name)
        if target not in control.targets:
            raise DocumentError(f"{target} is not a target of {name!r}")
        control.targets = [t for t in control.targets if t != target]
        if not control.targets:
            self.workflow.controls = [c for c in self.workflow.controls if c is not control]
        self._touch()

    def rename_control(self, old: str, new: str) -> None:
        control = self.control(old)
        if new == old:
            return
        control.name = self._check_control_name(new, renaming=old)
        self._touch()

    def set_control_label(self, name: str, label: str = "", help: str | None = None) -> None:
        control = self.control(name)
        control.label = str(label or "")
        if help is not None:
            control.help = str(help or "")
        self._touch()

    def remove_control(self, name: str) -> None:
        """Stop exposing: the targets keep the value they hold."""
        control = self.control(name)
        self.workflow.controls = [c for c in self.workflow.controls if c is not control]
        self._touch()

    def set_control_value(self, name: str, value) -> None:
        """Set the control: checked against its combined field (and each active
        target's own field), then written into **every** target."""
        from imswitch.imcommon.model.workflow.prepare import control_value as checked_value

        control = self.control(name)
        state = self.control_state(name)
        if state is not None and state.spec is not None:
            try:
                value = checked_value(value, state)
            except ValueError as exc:
                raise DocumentError(f"control {name!r}: {exc}") from None
        # A bypassed target is not in the combined field, but runs with this
        # value once switched back on: its own field must take it too.
        for target in control.targets:
            try:
                self._check_field(target, value)
            except DocumentError as exc:
                raise DocumentError(f"control {name!r}: {exc}") from None
        for target in control.targets:
            self._write_target(target, value)
        self._touch()

    def control_reset(self, name: str) -> tuple[Any, str | None]:
        """``(value, None)`` when the control's targets share a default, else
        ``(None, why Reset is not offered)``."""
        state = self.control_state(name)
        if state is None or state.spec is None:
            return None, f"control {name!r} has no field to reset"
        if state.spec.has_reset:
            return state.spec.reset, None
        defaults = []
        for target, field, _value in state.fields:
            defaults.append(f"{target} defaults to {field.default!r}")
        listed = ", ".join(defaults[:3]) if defaults else "its targets have no common default"
        return None, f"{listed}: set a value instead"

    def reset_control(self, name: str) -> None:
        """Write the default the targets share into every target, explicitly;
        refused when they have none in common."""
        value, problem = self.control_reset(name)
        if problem:
            raise DocumentError(problem)
        self.set_control_value(name, value)

    def _drop_targets(self, step_ids) -> None:
        gone = set(step_ids)
        kept = []
        for control in self.workflow.controls:
            control.targets = [t for t in control.targets if (parse_target(t) or ("",))[0] not in gone]
            if control.targets:
                kept.append(control)
        self.workflow.controls = kept

    # -- bypass (schema 2) ------------------------------------------------------

    def bypass_problem(self, step_id: str) -> str | None:
        """Why ``step_id`` cannot be bypassed (plan 5.4), or None."""
        step = self.step(step_id)
        if isinstance(step, Save):
            return None
        if not isinstance(step, Process):
            return f"a {_kind(step)} step cannot be bypassed: only processing and save steps can"
        if len(step.inputs) != 1:
            return (f"it reads {len(step.inputs)} inputs; a bypassed step passes exactly one through"
                    if step.inputs else "it reads nothing, so there is nothing to pass through")
        for other in self.steps:
            for ref in _refs_of(other):
                if ref.step == step_id and ref.port not in (None, DEFAULT_PORT):
                    return f"{other.id!r} reads its port {ref.port!r}, which nothing would stand for"
        return None

    def set_bypass(self, step_id: str, on: bool) -> None:
        """Bypass ``step_id`` (or stop). Switching it back on makes its targets
        adopt their controls' values, so the active targets agree."""
        step = self.step(step_id)
        if not isinstance(step, (Process, Save)):
            raise DocumentError(f"a {_kind(step)} step cannot be bypassed: only processing and save steps can")
        on = bool(on)
        if on == bool(step.bypass):
            return
        if on:
            problem = self.bypass_problem(step_id)
            if problem:
                raise DocumentError(f"cannot bypass {step_id!r}: {problem}")
        else:
            for key, name in self.exposed(step_id).items():
                others = [parse_target(t) for t in self.control(name).targets]
                for other_id, other_key in [t for t in others if t is not None]:
                    if other_id != step_id and self.has(other_id) and not getattr(self.step(other_id), "bypass", False):
                        value = self.effective_params(other_id).get(other_key)
                        self._write_target(f"{step_id}.{key}", value)
                        break
        step.bypass = on
        self._touch()

    def bypassed(self) -> list[str]:
        return [step.id for step in self.steps if getattr(step, "bypass", False)]

    # -- graph operations -------------------------------------------------------

    def _stored_positions(self) -> dict | None:
        editor = self.workflow.metadata.get("editor")
        positions = editor.get("positions") if isinstance(editor, dict) else None
        return positions if isinstance(positions, dict) else None

    @property
    def positions(self) -> dict[str, tuple[float, float]]:
        """Where each step is drawn (step id -> (x, y)); empty for a file nobody
        laid out. An entry that is not two numbers is skipped (the step is then
        placed as if it had none)."""
        found: dict[str, tuple[float, float]] = {}
        for step_id, xy in (self._stored_positions() or {}).items():
            try:
                x, y = xy
                found[str(step_id)] = (float(x), float(y))
            except (TypeError, ValueError):
                continue
        return found

    def set_position(self, step_id: str, x, y) -> None:
        """Remember where ``step_id`` is drawn, as plain floats (a numpy number
        would not survive the YAML writer)."""
        self.step(step_id)
        positions = self.editor_metadata.setdefault("positions", {})
        positions[step_id] = [float(x), float(y)]
        self._touch()

    # -- frames: labelled areas behind groups of steps (editor state only) ----------

    @property
    def frames(self) -> list[dict]:
        """``[{"title", "rect": [x, y, w, h], "colour"}]``; malformed entries are skipped."""
        editor = self.workflow.metadata.get("editor")
        stored = editor.get("frames") if isinstance(editor, dict) else None
        found = []
        for frame in stored if isinstance(stored, list) else []:
            try:
                x, y, w, h = (float(v) for v in frame["rect"])
            except (KeyError, TypeError, ValueError):
                continue
            found.append({"title": str(frame.get("title", "")), "rect": [x, y, w, h],
                          "colour": str(frame.get("colour", "") or "")})
        return found

    def _store_frames(self, frames: list[dict]) -> None:
        self.editor_metadata["frames"] = frames
        self._touch()

    def add_frame(self, title: str, rect, colour: str = "") -> int:
        """Add a frame; returns its index."""
        x, y, w, h = (float(v) for v in rect)
        if w <= 0 or h <= 0:
            raise DocumentError("a frame needs a width and a height")
        frames = self.frames
        frames.append({"title": str(title), "rect": [x, y, w, h], "colour": str(colour or "")})
        self._store_frames(frames)
        return len(frames) - 1

    def set_frame(self, index: int, *, title=None, rect=None, colour=None) -> None:
        frames = self.frames
        if not 0 <= index < len(frames):
            raise DocumentError(f"there is no frame {index}")
        if title is not None:
            frames[index]["title"] = str(title)
        if rect is not None:
            x, y, w, h = (float(v) for v in rect)
            frames[index]["rect"] = [x, y, max(w, 40.0), max(h, 40.0)]
        if colour is not None:
            frames[index]["colour"] = str(colour)
        self._store_frames(frames)

    def remove_frame(self, index: int) -> None:
        frames = self.frames
        if not 0 <= index < len(frames):
            raise DocumentError(f"there is no frame {index}")
        del frames[index]
        self._store_frames(frames)

    def connect(self, source, step_id: str, *, index: int | None = None, add: bool = False) -> None:
        """Make ``step_id`` read from ``source`` (``step`` or ``step.port``).

        ``index`` replaces that input. Otherwise a step that takes several
        inputs gains one, and a single-input step has its input **replaced** --
        unless ``add``, which makes a single-input *process* step run once per
        input (fan-out; its ports gain the input's position: ``out1``, ...).
        The list is reordered when the connection needs it; a connection that
        would make a loop is refused.
        """
        ref = parse_ref(source)
        target = self.step(step_id)
        producer = self.step(ref.step)
        if isinstance(producer, Save):
            raise DocumentError(f"{ref.step!r} is a save step and produces nothing to connect")
        if not getattr(self.descriptor_for(producer), "produces", True):
            raise DocumentError(f"{ref.step!r} produces nothing to connect")
        if isinstance(target, Source) or getattr(self.descriptor_for(target), "is_source", False):
            raise DocumentError("a source has no inputs")
        if ref.step == step_id or step_id in ancestors(self.steps, ref.step):
            raise DocumentError(f"connecting {ref} to {step_id!r} would make a loop")
        if isinstance(target, Reconstruct) and not isinstance(producer, Source):
            from imswitch.imcommon.model.workfloweditor.nodes import kinds_of
            from imswitch.imcommon.model.workflow.steps import RECONSTRUCTION_INPUT_KINDS, recording_file_refusal

            kind = kinds_of(self).get(ref.step)
            if kind is not None and kind not in RECONSTRUCTION_INPUT_KINDS:
                raise DocumentError(f"a reconstruction reads an image; {ref.step!r} produces {kind} results")
            entry = self.entry_for(target)
            if entry is not None and getattr(entry.plugin, "reads_recording_file", False):
                raise DocumentError(recording_file_refusal(entry.plugin))
        refs = _refs_of(target)
        if isinstance(target, (Save, Reconstruct)):
            refs = [ref]
        elif index is not None and 0 <= index < len(refs):
            refs[index] = ref
        elif isinstance(target, Consolidate) or self._takes_several(target):
            refs.append(ref)
        elif add and isinstance(target, Process):
            refs.append(ref)
        else:
            refs = [ref] + refs[1:] if refs else [ref]
        _set_refs(target, refs)
        self._reorder()
        self._touch()

    def disconnect(self, step_id: str, index: int = 0) -> None:
        """Remove one input of ``step_id``; refused for a Save, which needs one."""
        target = self.step(step_id)
        if isinstance(target, Save):
            raise DocumentError("a save step needs an input; delete the save instead")
        if isinstance(target, Source):
            raise DocumentError("a source has no inputs")
        refs = _refs_of(target)
        if not 0 <= index < len(refs):
            raise DocumentError(f"{step_id!r} has no input {index}")
        del refs[index]
        _set_refs(target, refs)
        self._touch()

    def splice(self, step_id: str, target_id: str, index: int = 0) -> None:
        """Put ``step_id`` on the cable into input ``index`` of ``target_id``:
        it reads what that input read, and the input reads from it."""
        inserted = self.step(step_id)
        if not isinstance(inserted, Process):
            raise DocumentError("only a processing step can be put on a cable")
        target = self.step(target_id)
        refs = _refs_of(target)
        if not 0 <= index < len(refs):
            raise DocumentError(f"{target_id!r} has no input {index}")
        upstream = refs[index]
        if step_id in (target_id, upstream.step) or step_id in ancestors(self.steps, upstream.step):
            raise DocumentError(f"putting {step_id!r} on that cable would make a loop")
        inserted.inputs = [upstream]
        refs[index] = Ref(step_id)
        _set_refs(target, refs)
        self._reorder()
        self._touch()

    def delete_step(self, step_id: str) -> list[str]:
        """Delete a step, and every Save that read from it; returns the ids removed.

        A Save cannot exist without its input. Any other step that read from
        the deleted one loses that input (an empty input list loads, and is
        reported), rather than keeping a reference to nothing.
        """
        self.step(step_id)
        doomed = {step_id} | {step.id for step in self.steps
                              if isinstance(step, Save) and step.input.step == step_id}
        for step in self.steps:
            if step.id in doomed or isinstance(step, (Source, Save)) or not hasattr(step, "inputs"):
                continue
            if isinstance(step, Map):
                # Its input and its body's broadcast reads go separately: a
                # map whose input is gone keeps its body and is reported.
                if step.input is not None and step.input.step in doomed:
                    step.input = None
                step.drop_outer(doomed)
                continue
            kept = [ref for ref in step.inputs if ref.step not in doomed]
            if len(kept) != len(step.inputs):
                step.inputs = kept
        self.steps[:] = [step for step in self.steps if step.id not in doomed]
        positions = self._stored_positions()
        if positions is not None:
            for removed in doomed:
                positions.pop(removed, None)
        self._drop_targets(doomed)
        self._touch()
        return [step_id] + sorted(doomed - {step_id})

    def fragment(self, step_ids: Iterable[str]) -> str:
        """The selected steps, in file order, with their positions, as YAML text."""
        import yaml

        wanted = set(step_ids)
        steps = [step.to_dict() for step in self.steps if step.id in wanted]
        positions = {sid: list(xy) for sid, xy in self.positions.items() if sid in wanted}
        return yaml.safe_dump({"steps": steps, "positions": positions}, sort_keys=False)

    def paste(self, text: str, *, offset: tuple[float, float] = (30.0, 30.0)) -> list[str]:
        """Add the steps in a :meth:`fragment`; returns their ids in this document.

        A pasted id that is taken gets a number (``smooth`` -> ``smooth2``) and
        the fragment's references follow it. A reference to a step outside the
        fragment becomes an empty input; a Save whose input is outside it is
        left out, since a Save needs one.
        """
        import yaml

        try:
            payload = yaml.safe_load(text)
            dicts = list(payload.get("steps") or [])
            positions = dict(payload.get("positions") or {})
        except Exception as exc:
            raise DocumentError(f"not a workflow fragment: {exc}") from exc
        try:
            steps = [step_from_dict(item) for item in dicts]
        except WorkflowError as exc:
            raise DocumentError(f"not a workflow fragment: {exc}") from exc
        if len({step.id for step in steps}) != len(steps):
            raise DocumentError("not a workflow fragment: two steps share an id")
        renamed: dict[str, str] = {}
        taken = {step.id for step in self.steps} | {control.name for control in self.workflow.controls}
        for step in steps:
            new_id = step.id
            number = 2
            while new_id in taken:
                new_id = f"{step.id}{number}"
                number += 1
            renamed[step.id] = new_id
            taken.add(new_id)
        added: list = []
        placed: dict[str, list[float]] = {}
        try:
            for step in steps:
                old_id = step.id
                if isinstance(step, Save):
                    if step.input.step not in renamed:
                        continue
                    step.input = Ref(renamed[step.input.step], step.input.port)
                elif not isinstance(step, Source) and hasattr(step, "inputs"):
                    step.inputs = [Ref(renamed[ref.step], ref.port) for ref in step.inputs if ref.step in renamed]
                step.id = renamed[old_id]
                added.append(step)
                if old_id in positions:
                    x, y = positions[old_id]
                    placed[step.id] = [float(x) + offset[0], float(y) + offset[1]]
            ordered = stable_order(self.steps + added)
        except CycleError as exc:
            raise DocumentError(f"not a workflow fragment: {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise DocumentError(f"not a workflow fragment: bad position ({exc})") from exc
        self.steps[:] = ordered
        if placed:
            self.editor_metadata.setdefault("positions", {}).update(placed)
        self._touch()
        return [step.id for step in added]

    def _takes_several(self, step) -> bool:
        descriptor = self.descriptor_for(step)
        if descriptor is not None:
            return descriptor.max_inputs is None or descriptor.max_inputs > 1
        entry = self.entry_for(step)
        return entry is not None and (entry.max_inputs is None or entry.max_inputs > 1)

    def _reorder(self) -> None:
        """Put the list back in a runnable order if an edit broke it."""
        if is_ordered(self.steps):
            return
        try:
            self.steps[:] = stable_order(self.steps)
        except CycleError as exc:                  # pragma: no cover - refused before
            raise DocumentError(str(exc)) from exc


def _same(a, b) -> bool:
    from imswitch.imcommon.model.param_spec import _same as same

    return same(a, b)


__all__ = ["STEP_KINDS", "DocumentError", "PortOption", "WorkflowDocument"]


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
