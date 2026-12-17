"""napari plugin *functions* as reproducible ImProcess steps (Qt-free).

Most "widgets" of a napari plugin are plain functions that napari wraps in a
form: an npe2 command marked ``autogenerate``, or a ``magic_factory`` whose
underlying function takes layers (or arrays) and returns data. Such a function
needs no napari window to run, so ImProcess can run it as a step with recorded
parameters, environment and digests, and replay it like any processor
(:mod:`imswitch.improcess.processors.napari_function`).

This module finds them and runs them:

* :func:`discover_functions` reads the installed npe2 widget contributions and
  classifies each. A *function* qualifies: an ``autogenerate`` command, or a
  ``MagicFactory`` (the function and its ``param_options`` are read from it).
  Everything else -- a ``QWidget``/``Container`` class, a ``FunctionGui``
  instance, anything that needs the ``napari.Viewer`` -- is an interactive
  widget and stays in the napari panel; it is listed as *refused*, with the
  reason, never hidden and never a crash. A plugin whose import fails is a
  refused entry too.
* :class:`NapariFunction` says what the function takes: ``inputs`` (the layer
  parameters, in order: image or labels, as a napari layer or as an array),
  ``params`` (a :class:`~imswitch.imcommon.model.param_spec.ParamField` for
  every scalar, choice or enum parameter), ``fixed`` (parameters of another
  type that have a default and stay at it; the step records their ``repr`` and
  :func:`fixed_changes` compares it on a replay) and what it ``output``\\ s. A
  parameter of another type without a default makes the function refused.
* :func:`call_function` builds the inputs from results, calls the function and
  turns what it returns (arrays by their return annotation, ``LayerDataTuple``
  or a list of them, napari layers) into typed results through
  :func:`~imswitch.improcess.model.napari_import.result_from_snapshot`, the
  conversion an import uses. An output is on its input's grid only when shape,
  axes and scale match and no translate, rotation, shear or affine is set.

napari, Qt and the plugins are imported lazily, inside functions.
"""

from __future__ import annotations

import dataclasses
import enum
import functools
import importlib
import inspect
import math
import numbers
import threading
import typing
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from imswitch.imcommon.model.param_spec import ParamField
from imswitch.improcess.model.napari_endpoints import InstalledWidget, inspect_installed_plugins
from imswitch.improcess.model.napari_import import NotImportable, result_from_snapshot, snapshot_layer
from imswitch.improcess.model.result import result_kind

#: Layer kinds a function may take as input.
INPUT_KINDS = ("image", "labels")
#: Output kinds :func:`call_function` can turn into results.
OUTPUT_KINDS = ("image", "labels", "points")

INTERACTIVE = "an interactive widget; use it from the napari panel"

_LAYER_NAMES = {"image": "image", "labels": "labels", "points": "points"}
_ARRAY_NAMES = {"imagedata": "image", "labelsdata": "labels", "pointsdata": "points"}
_PIXEL_UNITS = ("pixel", "pixels", "px", "none", "")
_SCALARS = {bool: "bool", int: "int", float: "float", str: "text"}


class FunctionRefused(ValueError):
    """A function cannot be run as a step; the message says why."""


@dataclass(frozen=True)
class LayerInput:
    """One layer parameter: its name, the kind of result it wants, and whether
    the function wants a napari layer object (else the array)."""

    name: str
    kind: str
    as_layer: bool = True
    #: ``Optional[...] = None``: the function runs without it (only trailing inputs may be left out).
    optional: bool = False


@dataclass(frozen=True)
class NapariFunction:
    """One npe2 widget contribution that is (or is not) a plain function."""

    command: str
    plugin: str
    distribution: str = ""
    version: str = ""
    display_name: str = ""
    python_name: str = ""
    inputs: tuple = ()
    params: tuple = ()
    #: ``(name, repr(default))`` of parameters kept at their default.
    fixed: tuple = ()
    #: ``"image"``, ``"labels"``, ``"points"`` or ``"layer-data"`` (``LayerDataTuple``(s)).
    output: str = ""
    #: The return annotation as written, for display.
    returns: str = ""
    #: Why this cannot run as a step; empty when it can.
    reason: str = ""
    function: Callable | None = field(default=None, compare=False, repr=False)
    #: Enum classes of select parameters whose options are member names.
    enums: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def available(self) -> bool:
        return self.function is not None and not self.reason

    @property
    def title(self) -> str:
        return self.display_name or self.command

    @property
    def fixed_values(self) -> dict:
        """``{name: repr(default)}`` of the parameters kept at their default."""
        return dict(self.fixed)

    @property
    def default_kwargs(self) -> dict:
        return {f.key: f.default for f in self.params}


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------

def candidate_widgets(manager=None, *, include_npe1: bool = True, refresh: bool = False) -> list[InstalledWidget]:
    """Every installed npe2 widget contribution, without importing a plugin's
    widget module (indexing the first-generation plugins does import theirs).

    Read once per process (see :func:`~.napari_endpoints.inspect_installed_plugins`);
    ``refresh`` reads the environment again; ``include_npe1=False`` reads manifests only.
    """
    return list(inspect_installed_plugins(manager, include_npe1=include_npe1, refresh=refresh).widgets)


def discover_functions(manager=None, *, command: str | None = None) -> list[NapariFunction]:
    """Classify the installed plugins' widget contributions; never raises.

    ``command`` restricts it to one npe2 command id (and imports only that
    plugin's module). The result is sorted by plugin, then display name.
    """
    out = []
    for widget in candidate_widgets(manager):
        if command is not None and widget.command != command:
            continue
        out.append(describe_widget(widget))
    return sorted(out, key=lambda f: (f.plugin.lower(), f.title.lower(), f.command))


def widget_of(command: str, manager=None) -> InstalledWidget | None:
    """The installed widget contribution with npe2 command id ``command`` (manifest
    data only), or None. Manifests are read first; first-generation plugins are
    indexed (which imports them) only when the command is not among them."""
    command = str(command)
    for include_npe1 in (False, True):
        for widget in candidate_widgets(manager, include_npe1=include_npe1):
            if widget.command == command:
                return widget
    return None


def find_function(command: str, manager=None, *, timeout: float | None = None) -> NapariFunction | None:
    """The contribution with npe2 command id ``command``, classified, or None.

    ``timeout`` bounds the import of the plugin's module (see :func:`describe_widget_bounded`)."""
    widget = widget_of(command, manager)
    if widget is None:
        return None
    return describe_widget(widget) if timeout is None else describe_widget_bounded(widget, timeout)


def describe_widget(widget: InstalledWidget) -> NapariFunction:
    """Resolve and classify one widget contribution (imports its module)."""
    base = dict(
        command=widget.command, plugin=widget.plugin_name, distribution=widget.distribution,
        version=widget.version, display_name=widget.display_name, python_name=widget.python_name,
    )
    if not widget.python_name:
        return NapariFunction(**base, reason="the manifest names no callable for this widget")
    try:
        target = resolve_python_name(widget.python_name)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - a broken plugin (even one that exits) is a refused entry
        return NapariFunction(**base, reason=f"the plugin cannot be imported: {type(exc).__name__}: {exc}")
    try:
        function, options = _function_of(target, widget.autogenerate)
        return _describe(base, function, options)
    except FunctionRefused as exc:
        return NapariFunction(**base, reason=str(exc))
    except Exception as exc:  # noqa: BLE001
        return NapariFunction(**base, reason=f"the function could not be inspected: {type(exc).__name__}: {exc}")


#: Seconds a plugin module may take to import when a caller asks for a bounded resolve.
IMPORT_TIMEOUT = 30.0


def run_bounded(job: Callable, timeout: float):
    """``(finished, value, error)`` of ``job()`` run on a daemon thread that is
    waited for at most ``timeout`` seconds.

    A job that raises (anything, ``SystemExit`` included) gives ``error``; one
    that does not finish in time gives ``finished=False`` and goes on in the
    background (a hung import cannot be interrupted; it only holds its own
    module's import lock). The caller is never blocked longer than ``timeout``.
    """
    box: dict = {}

    def target():
        try:
            box["value"] = job()
        except BaseException as exc:  # noqa: BLE001 - nothing a plugin does may end the waiter's thread silently
            box["error"] = exc

    thread = threading.Thread(target=target, name="napari-function-bounded", daemon=True)
    thread.start()
    thread.join(max(0.0, float(timeout)))
    if thread.is_alive():
        return False, None, None
    return True, box.get("value"), box.get("error")


def describe_widget_bounded(widget: InstalledWidget, timeout: float = IMPORT_TIMEOUT) -> NapariFunction:
    """:func:`describe_widget` that returns, as a refused entry, when the plugin
    takes longer than ``timeout`` seconds to import (or dies trying)."""
    finished, value, error = run_bounded(lambda: describe_widget(widget), timeout)
    if finished and error is None:
        return value
    base = dict(command=widget.command, plugin=widget.plugin_name, distribution=widget.distribution,
                version=widget.version, display_name=widget.display_name, python_name=widget.python_name)
    if not finished:
        return NapariFunction(**base, reason=f"importing the plugin took longer than {timeout:g} s; it was left "
                                             "importing in the background (restart ImSwitch if it never finishes)")
    return NapariFunction(**base, reason=f"the plugin cannot be imported: {type(error).__name__}: {error}")


def resolve_python_name(python_name: str):
    """The object ``module:attr[.attr]`` names (imports the module)."""
    module_name, _, attribute = str(python_name).partition(":")
    if not module_name or not attribute:
        raise ValueError(f"{python_name!r} is not 'module:attribute'")
    target = importlib.import_module(module_name)
    for part in attribute.split("."):
        target = getattr(target, part)
    return target


def _function_of(target, autogenerate: bool) -> tuple[Callable, dict]:
    """``(function, param_options)`` or :class:`FunctionRefused`."""
    if isinstance(target, functools.partial) and type(target).__name__ == "MagicFactory":
        function = target.keywords.get("function")
        if not callable(function) or inspect.isclass(function):
            raise FunctionRefused(INTERACTIVE)
        return function, dict(target.keywords.get("param_options") or {})
    if inspect.isclass(target):
        raise FunctionRefused(INTERACTIVE)
    if autogenerate and (inspect.isfunction(target) or inspect.ismethod(target)):
        return target, {}
    raise FunctionRefused(INTERACTIVE)


def plugin_dependencies(distribution: str, limit: int = 40) -> dict:
    """The installed versions of the packages a plugin's distribution requires.

    A plugin's version alone does not fix what its function computes: the same
    ``gaussian_filter_widget`` through another scikit-image gives another image.
    Requirements behind an ``extra`` are left out; one whose environment marker
    does not hold here is too. ``{name: version or None}``, sorted, at most
    ``limit`` of them; ``{}`` when the distribution is unknown.
    """
    from importlib import metadata

    try:
        lines = metadata.requires(str(distribution)) or []
    except Exception:  # noqa: BLE001 - not installed, or a broken install
        return {}
    from imswitch.imcommon.model.tool_environment import distribution_version

    names = set()
    for line in lines:
        try:
            from packaging.requirements import Requirement

            requirement = Requirement(line)
            if requirement.marker is not None and ("extra" in str(requirement.marker)
                                                   or not requirement.marker.evaluate()):
                continue
            names.add(requirement.name)
        except Exception:  # noqa: BLE001 - an unparseable line is not worth a failure
            continue
    return {name: distribution_version(name) for name in sorted(names, key=str.lower)[: int(limit)]}


# --------------------------------------------------------------------------
# annotations
# --------------------------------------------------------------------------

def _name_of(annotation) -> str:
    """Lower-cased last dotted name of a class, NewType or string annotation."""
    if isinstance(annotation, str):
        text = annotation.strip().strip("'\"")
    else:
        text = getattr(annotation, "__name__", "") or ""
    return text.rsplit(".", 1)[-1].lower()


def _is_napari(annotation) -> bool:
    if isinstance(annotation, str):
        # An annotation still a string was not resolved to an object (see
        # :func:`_resolved`): only an explicit napari path is taken for napari.
        return annotation.strip().strip("'\"").startswith("napari.")
    return str(getattr(annotation, "__module__", "")).startswith("napari")


def _strip(annotation):
    """``(annotation without Annotated/Optional, annotated options, nullable)``."""
    options: dict = {}
    nullable = False
    for _ in range(4):
        origin = typing.get_origin(annotation)
        if origin is typing.Annotated:
            args = typing.get_args(annotation)
            for extra in args[1:]:
                if isinstance(extra, dict):
                    options.update(extra)
            annotation = args[0]
            continue
        if origin is typing.Union or (origin is not None and type(annotation).__name__ == "UnionType"):
            args = [a for a in typing.get_args(annotation) if a is not type(None)]
            if len(args) == 1 and len(typing.get_args(annotation)) == 2:
                nullable = True
                annotation = args[0]
                continue
        break
    return annotation, options, nullable


def _layer_kind(annotation) -> tuple[str, bool] | None:
    """``(kind, as_layer)`` for a napari layer class or array type, else None."""
    name = _name_of(annotation)
    if not _is_napari(annotation):
        return None
    if name in _ARRAY_NAMES:
        return _ARRAY_NAMES[name], False
    if name in _LAYER_NAMES:
        return _LAYER_NAMES[name], True
    return None


def _needs_viewer(annotation) -> bool:
    return _name_of(annotation) == "viewer" and _is_napari(annotation)


def _output_kind(annotation) -> tuple[str, str]:
    """``(output, text)``; output is '' when the return cannot become results."""
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", None) or str(annotation)
    if annotation is inspect.Signature.empty:
        return "", "no return annotation"
    annotation, _, _ = _strip(annotation)
    name = _name_of(annotation)
    if name == "layerdatatuple" and _is_napari(annotation):
        return "layer-data", text
    origin = typing.get_origin(annotation)
    if origin in (list, typing.List, typing.Sequence, tuple) or name.startswith(("list[", "list", "sequence")):
        args = typing.get_args(annotation)
        if args and _name_of(args[0]) == "layerdatatuple":
            return "layer-data", text
        if not args and isinstance(annotation, str) and "layerdatatuple" in annotation.lower():
            return "layer-data", text
    if isinstance(annotation, str) and "layerdatatuple" in annotation.lower():
        return "layer-data", text
    kind = _layer_kind(annotation)
    if kind is not None:
        return kind[0], text
    return "", text


def _hints(function) -> dict:
    try:
        return typing.get_type_hints(function, include_extras=True)
    except Exception:  # noqa: BLE001 - unresolved names: read the annotations as written
        return {}


def _resolved(annotation, function):
    """A string annotation looked up in the function's module (what it names
    there), else left as written."""
    if not isinstance(annotation, str):
        return annotation
    text = annotation.strip().strip("'\"")
    head, *rest = text.split(".")
    target = getattr(function, "__globals__", {}).get(head)
    if target is None:
        return annotation
    try:
        for part in rest:
            target = getattr(target, part)
    except AttributeError:
        return annotation
    return target


def _describe(base: dict, function: Callable, options: dict) -> NapariFunction:
    signature = inspect.signature(function)
    hints = _hints(function)
    inputs: list[LayerInput] = []
    params: list[ParamField] = []
    fixed: list[tuple[str, str]] = []
    enums: dict = {}
    for name, parameter in signature.parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise FunctionRefused(f"it takes *{name}, which a step cannot be given")
        annotation = hints.get(name, parameter.annotation)
        annotation, annotated, nullable = _strip(_resolved(annotation, function))
        annotation = _resolved(annotation, function)
        if _needs_viewer(annotation):
            raise FunctionRefused(f"it needs the napari viewer ({INTERACTIVE})")
        layer = _layer_kind(annotation)
        if layer is not None:
            kind, as_layer = layer
            if kind not in INPUT_KINDS:
                raise FunctionRefused(f"parameter '{name}' is a {kind} layer; only image and labels inputs are supported")
            optional = nullable or (parameter.default is None)
            inputs.append(LayerInput(name, kind, as_layer, optional))
            continue
        merged = {**annotated, **dict(options.get(name) or {})}
        has_default = parameter.default is not parameter.empty
        try:
            made = _scalar_field(name, annotation, parameter.default if has_default else None, has_default, merged)
        except _Unsupported as exc:
            if has_default:
                fixed.append((name, repr(parameter.default)))
                continue
            raise FunctionRefused(f"parameter '{name}' ({exc}) has no default and cannot be a step parameter") from None
        params.append(made[0])
        if made[1] is not None:
            enums[name] = made[1]
    if not inputs:
        raise FunctionRefused("it takes no image or labels layer, so there is nothing for a step to run on")
    output, returns = _output_kind(hints.get("return", signature.return_annotation))
    if not output:
        raise FunctionRefused(
            f"it does not say what it returns ({returns}); a step needs an image, labels, points, "
            "LayerDataTuple or layer return annotation")
    return NapariFunction(
        **base, inputs=tuple(inputs), params=tuple(params), fixed=tuple(fixed), output=output,
        returns=returns, function=function, enums=enums,
    )


class _Unsupported(Exception):
    """A parameter type a form cannot express (private to this module)."""


def _number(value):
    return value if isinstance(value, numbers.Real) and not isinstance(value, bool) else None


def _scalar_field(name, annotation, default, has_default, options) -> tuple[ParamField, type | None]:
    """``(ParamField, enum class or None)`` for a scalar, choice or enum parameter."""
    label = str(options.get("label") or name.replace("_", " ").capitalize())
    help_text = str(options.get("tooltip") or "")
    choices = options.get("choices")
    enum_type = None
    kind = None
    if inspect.isclass(annotation) and issubclass(annotation, enum.Enum):
        enum_type = annotation
        choices = [member.name for member in annotation]
        default = default.name if isinstance(default, enum.Enum) else default
        kind = "select"
    elif typing.get_origin(annotation) is typing.Literal:
        choices = list(typing.get_args(annotation))
        kind = "select"
    elif choices is not None:
        kind = "select"
    elif annotation in _SCALARS:
        kind = _SCALARS[annotation]
    elif annotation is inspect.Parameter.empty and has_default and type(default) in _SCALARS:
        kind = _SCALARS[type(default)]
    else:
        raise _Unsupported(f"type {getattr(annotation, '__name__', annotation)!r}")
    if kind == "select":
        if isinstance(choices, (set, frozenset)):
            # An unordered set has no order of its own: sorted, so the list is the same every run.
            choices = sorted(choices, key=lambda c: (type(c).__name__, str(c)))
        if callable(choices) or not isinstance(choices, (list, tuple)) or not choices:
            raise _Unsupported("choices computed at run time")
        if not all(isinstance(c, (str, int, float, bool)) and not isinstance(c, enum.Enum) for c in choices):
            raise _Unsupported("choices that are not plain values")
        first = choices[0]
        value = default if has_default and default in choices else first
        return ParamField(name, "select", value, label=label, help=help_text, options=tuple(choices)), enum_type
    if has_default:
        if kind == "float" and (not isinstance(default, numbers.Real) or isinstance(default, bool)
                                or not math.isfinite(default)):
            raise _Unsupported("a default that is not a finite number")
        if kind == "int" and isinstance(default, numbers.Real) and not isinstance(default, (bool, numbers.Integral)) \
                and math.isfinite(default) and float(default).is_integer():
            # ``ksize: int = 3.0``: magicgui builds an int field, so the function is given 3.
            default = int(default)
        if kind == "int" and (not isinstance(default, numbers.Integral) or isinstance(default, bool)):
            raise _Unsupported("a default that is not an integer")
        if kind == "bool" and not isinstance(default, bool):
            raise _Unsupported("a default that is not true or false")
        if kind == "text" and not isinstance(default, str):
            raise _Unsupported("a default that is not text")
    value = default if has_default else {"bool": False, "int": 0, "float": 0.0, "text": ""}[kind]
    extra: dict = {}
    if kind in ("int", "float"):
        for key in ("min", "max", "step"):
            number = _number(options.get(key))
            if number is not None:
                extra[key] = number
        if kind == "int" and "step" in extra:
            extra["step"] = max(1, int(extra["step"]))
        if kind == "float":
            extra["decimals"] = 6
        value = float(value) if kind == "float" else int(value)
        # A bound the default itself violates (a plugin's loose options) is not a bound.
        if "min" in extra and value < extra["min"]:
            del extra["min"]
        if "max" in extra and value > extra["max"]:
            del extra["max"]
    return ParamField(name, kind, value, label=label, help=help_text, **extra), None


# --------------------------------------------------------------------------
# running
# --------------------------------------------------------------------------

def coerce_kwargs(fn: NapariFunction, kwargs: dict | None) -> dict:
    """``kwargs`` completed with the defaults and checked against the fields.

    Returns the plain (recordable) values, enum members as their names.
    Unknown names and values a field refuses raise ``ValueError``.
    """
    given = dict(kwargs or {})
    known = {f.key: f for f in fn.params}
    unknown = sorted(set(given) - set(known))
    if unknown:
        raise ValueError(f"{fn.title} has no parameter {', '.join(map(repr, unknown))}; "
                         f"it takes {', '.join(known) or 'none'}")
    out = {}
    for key, spec in known.items():
        value = given.get(key, spec.default)
        if spec.type == "int" and isinstance(value, float) and value.is_integer():
            value = int(value)
        if spec.type == "float" and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        problem = spec.problem_with(value)
        if problem:
            raise ValueError(f"{fn.title}: '{key}' {problem}")
        out[key] = value
    return out


def fixed_changes(fn: NapariFunction, recorded: dict | None) -> list[str]:
    """Lines saying how the installed plugin's kept-at-default parameters differ
    from the ``recorded`` ``{name: repr(default)}``; empty when they agree."""
    recorded = {str(k): str(v) for k, v in dict(recorded or {}).items()}
    now = fn.fixed_values
    lines = []
    for name in sorted(set(recorded) | set(now)):
        if name not in now:
            lines.append(f"'{name}' was kept at {recorded[name]}; the installed plugin no longer has it as a fixed parameter")
        elif name not in recorded:
            lines.append(f"'{name}' is kept at {now[name]}; the recording does not have it")
        elif recorded[name] != now[name]:
            lines.append(f"'{name}' was kept at {recorded[name]}, the installed plugin's default is now {now[name]}")
    return lines


def check_function_inputs(fn: NapariFunction, results) -> tuple[bool, str]:
    """Whether ``results`` can be bound to the function's layer parameters, in order."""
    results = list(results or [])
    if not fn.available:
        return False, fn.reason or "this function is not available"
    required = max((n for n, spec in enumerate(fn.inputs, 1) if not spec.optional), default=0)
    if not required <= len(results) <= len(fn.inputs):
        wanted = ", ".join(f"{i.name} ({i.kind}{', optional' if i.optional else ''})" for i in fn.inputs)
        count = str(len(fn.inputs)) if required == len(fn.inputs) else f"{required} to {len(fn.inputs)}"
        return False, f"{fn.title} takes {count} input(s), in this order: {wanted}; {len(results)} given"
    for spec, result in zip(fn.inputs, results):
        kind = result_kind(result)
        if kind != spec.kind:
            return False, (f"'{spec.name}' of {fn.title} wants a {spec.kind} result; "
                           f"'{getattr(result, 'name', 'the input')}' is {kind}")
    return True, ""


def _input_object(spec: LayerInput, result):
    data = np.asarray(result.data)
    # Read-only: a plugin that changes its input in place would change the
    # stored result under the provenance; it fails instead, and says so.
    view = data.view()
    view.flags.writeable = False
    if not spec.as_layer:
        return view
    import napari.layers as layers

    scales = [float(v) for v in (getattr(result, "axis_scales", None) or [1.0] * data.ndim)]
    common = dict(name=str(getattr(result, "name", "") or spec.name), scale=scales,
                  metadata={"axis_labels": list(getattr(result, "axis_labels", []) or [])})
    if spec.kind == "labels":
        return layers.Labels(view, **common)
    return layers.Image(view, rgb=False, **common)


def call_function(fn: NapariFunction, inputs, kwargs: dict | None = None) -> list:
    """Run ``fn`` on ``inputs`` (results, in the order of ``fn.inputs``) and
    return the typed results it produced. Nothing is recorded here."""
    ok, why = check_function_inputs(fn, inputs)
    if not ok:
        raise ValueError(why)
    values = coerce_kwargs(fn, kwargs)
    call = {name: (fn.enums[name][value] if name in fn.enums else value) for name, value in values.items()}
    for spec, result in zip(fn.inputs, inputs):
        call[spec.name] = _input_object(spec, result)
    try:
        returned = fn.function(**call)
    except ValueError as exc:
        if "read-only" in str(exc):
            raise ValueError(f"{fn.title} changes its input in place, which a step does not allow: {exc}") from exc
        raise
    return _results_from(fn, returned, inputs[0])


def _is_layer(value) -> bool:
    return any(c.__module__.startswith("napari.layers") and c.__name__ == "Layer" for c in type(value).__mro__)


def _is_layer_tuple(value) -> bool:
    return (isinstance(value, tuple) and 1 <= len(value) <= 3 and hasattr(value[0], "shape")
            and (len(value) < 2 or value[1] is None or isinstance(value[1], dict))
            and (len(value) < 3 or isinstance(value[2], str)))


def _results_from(fn: NapariFunction, returned, source) -> list:
    if returned is None:
        raise ValueError(f"{fn.title} returned nothing; it must return {fn.returns or 'data'}")
    if _is_layer(returned):
        items = [returned]
    elif _is_layer_tuple(returned):
        items = [returned]
    elif isinstance(returned, (list, tuple)) and returned and all(
            _is_layer(x) or _is_layer_tuple(x) for x in returned):
        items = list(returned)
    elif hasattr(returned, "shape") and fn.output in ("image", "labels", "points"):
        items = [(returned, {}, fn.output)]
    else:
        raise ValueError(
            f"{fn.title} returned a {type(returned).__name__}, which is none of an array "
            f"({fn.returns or 'by its return annotation'}), a LayerDataTuple or a napari layer")
    return [_result_from_item(fn, item, source, index) for index, item in enumerate(items)]


def _result_from_item(fn: NapariFunction, item, source, index: int):
    from napari.layers import Layer

    if _is_layer(item):
        layer = item
    else:
        data = item[0]
        meta = dict(item[1] or {}) if len(item) > 1 else {}
        kind = str(item[2] if len(item) > 2 else "image").lower()
        if kind not in OUTPUT_KINDS:
            raise ValueError(f"{fn.title} made a {kind} layer; only image, labels and points become results")
        if "scale" not in meta and np.ndim(data) == len(getattr(source, "axis_scales", None) or ()) and kind != "points":
            # An array return takes the scale of the first input, as napari does.
            meta["scale"] = list(source.axis_scales)
        meta.setdefault("name", f"{getattr(source, 'name', 'input')} ({fn.title})")
        layer = Layer.create(data, meta, kind)
    snapshot = snapshot_layer(layer)
    if snapshot.units and all(str(u).strip().lower() in _PIXEL_UNITS for u in snapshot.units):
        # napari's default unit says nothing about the data: the input's unit stays.
        snapshot = dataclasses.replace(snapshot, units=None)
    if snapshot.layer_type not in OUTPUT_KINDS:
        raise ValueError(f"{fn.title} made a {snapshot.layer_type} layer; only image, labels and points become results")
    try:
        made = result_from_snapshot(snapshot, source, preserves_grid=True)
    except NotImportable as exc:
        raise ValueError(f"{fn.title}: {exc}") from exc
    result = made.result
    result.metadata = {**dict(getattr(result, "metadata", None) or {}), "grid": made.grid, "grid_reason": made.reason}
    return result


__all__ = [
    "FunctionRefused",
    "INPUT_KINDS",
    "INTERACTIVE",
    "LayerInput",
    "NapariFunction",
    "OUTPUT_KINDS",
    "call_function",
    "candidate_widgets",
    "check_function_inputs",
    "coerce_kwargs",
    "describe_widget",
    "describe_widget_bounded",
    "discover_functions",
    "find_function",
    "fixed_changes",
    "IMPORT_TIMEOUT",
    "plugin_dependencies",
    "resolve_python_name",
    "run_bounded",
    "widget_of",
]
