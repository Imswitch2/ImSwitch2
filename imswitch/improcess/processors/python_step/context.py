"""What a Python step's code sees, and how its outputs are collected.

Qt-free on purpose: the namespace, the output rules and the error reporting
are the step's contract, and the workflow runner, the tests and a headless
``python -m imswitch.improcess.workflows run`` all use them without a GUI.
The panel lives in :mod:`.processor`.

The code runs in-process with full Python, like a drop-in plugin or an
ImScripting script; nothing here restricts it.
"""

from __future__ import annotations

import io
import re
import traceback
from dataclasses import dataclass
from typing import Any

import numpy as np

from imswitch.imcommon.model import currentRoute, routeThisThreadsOutputTo
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.contrast import finite_range
from imswitch.improcess.model.curve_result import CurveResult
from imswitch.improcess.model.labels_result import LabelsResult
from imswitch.improcess.model.measurement_result import MeasurementResult
from imswitch.improcess.model.plotting import PlotPayload, PlotSeries
from imswitch.improcess.model.points_result import PointsResult
from imswitch.improcess.model.result import RESULT_KINDS, ProcessingResult
from imswitch.improcess.model.result_source import result_attrs
from imswitch.improcess.model.value_result import EventResult, ValueResult
from imswitch.improcess.processors._axis_split import (
    axis_labels_for_result,
    axis_scales_for_result,
)

DEFAULT_PORTS = "out"

DEFAULT_CODE = '''\
# Names you can use: np, data (the first input as an array), inputs, axes,
# scales, unit, attrs, axis("Z"), results, make_result(...), make_labels(...),
# make_points(...), make_value(...), make_event(...), make_measurement(...),
# state (a dict kept between runs of this step). print() output is shown
# below the editor.
# Set `outputs` to {port: array} with one entry for each name in "Output ports".
outputs = {"out": data}
'''

#: The compile filename: the one frame name kept when a traceback is trimmed
#: to the user's own code.
SCRIPT_FILENAME = "<python step>"

_PORT_NAME = re.compile(r"^[A-Za-z0-9_\-]+$")
#: dtype kinds an output array may have: bool, signed and unsigned integer, float.
_NUMERIC_KINDS = "biuf"
#: Added to numpy's "... is read-only" when the code writes into an input.
_READ_ONLY_HINT = " (the inputs are read-only: change a copy, data.copy())"
#: Result kinds the code may hand over ready-made (``make_points`` and the
#: others): a result of any other kind is an input, or something the step
#: cannot vouch for, and its array is what the code outputs instead.
_PASSED_THROUGH_KINDS = ("points", "value", "event")


def _port_items(text) -> list[tuple[str, str | None]]:
    """``(name, kind)`` per port in ``text``; ``kind`` is ``None`` when not declared.

    A port is ``name`` or ``name:kind`` (``spots:points``), comma-separated,
    blanks dropped. Empty text is the single port ``out``.
    """
    items = []
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            continue
        name, _colon, kind = part.partition(":")
        name, kind = name.strip(), kind.strip()
        if not _PORT_NAME.match(name):
            raise ValueError(
                f"output port {name!r} is not a valid name: use letters, digits, '_' or '-'"
            )
        if _colon and kind not in RESULT_KINDS:
            raise ValueError(
                f"output port {name!r} declares the kind {kind!r}; "
                f"the kinds are {', '.join(RESULT_KINDS)}"
            )
        items.append((name, kind if _colon else None))
    if not items:
        return [(DEFAULT_PORTS, None)]
    names = [name for name, _kind in items]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise ValueError(f"output port {duplicated[0]!r} is listed more than once")
    return items


def parse_ports(text) -> tuple[str, ...]:
    """The output port names in ``text``: comma-separated, blanks dropped.

    Empty text is the single port ``out``. A name must be one a step
    reference can carry (letters, digits, ``_`` and ``-``), and may not repeat.
    A port may declare what it carries, ``name:kind`` (``spots:points``,
    ``score:value``); the kind is read by :func:`parse_port_kinds`, the name
    alone is returned here.
    """
    return tuple(name for name, _kind in _port_items(text))


def parse_port_kinds(text) -> dict[str, str]:
    """``{port: kind}`` for the ports in ``text`` that declare one (``spots:points``).

    A declared kind is what ``output_spec`` can promise before the run and
    what the run checks the port's result against. A port without one is
    left out: it carries whatever the code makes.
    """
    return {name: kind for name, kind in _port_items(text) if kind is not None}


class ScriptError(RuntimeError):
    """The code failed, or left outputs the step cannot use.

    ``str()`` is one line -- ``line 3: NameError: name 'x' is not defined`` --
    because that is what a status label and a workflow error can carry.
    ``line`` is the innermost line of the user's own code the error passed
    through (``None`` for a problem with the outputs as a whole), and
    ``traceback_text`` is the traceback trimmed to those frames. ``stdout`` is
    what the code printed before it failed (set by :func:`run_script`).
    """

    stdout: str = ""

    def __init__(self, message: str, *, line: int | None = None, traceback_text: str = ""):
        self.message = str(message)
        self.line = line
        self.traceback_text = traceback_text or self.message
        super().__init__(f"line {line}: {self.message}" if line else self.message)

    @classmethod
    def from_exception(cls, exc: BaseException, code: str, filename: str = SCRIPT_FILENAME) -> "ScriptError":
        """Describe ``exc``, raised while running ``code`` compiled as ``filename``."""
        source = str(code).splitlines()
        if isinstance(exc, SyntaxError):
            line = exc.lineno if isinstance(exc.lineno, int) else None
            message = f"SyntaxError: {exc.msg}"
            text = "".join(traceback.format_exception_only(type(exc), exc)).rstrip()
            return cls(message, line=line, traceback_text=text)

        name = "SystemExit" if isinstance(exc, SystemExit) else type(exc).__name__
        detail = "the code called exit()" if isinstance(exc, SystemExit) else str(exc)
        if isinstance(exc, ValueError) and "read-only" in detail:
            # numpy's "assignment destination is read-only" names no culprit;
            # here it is nearly always ``data`` or ``inputs``.
            detail += _READ_ONLY_HINT
        message = f"{name}: {detail}" if detail else name
        frames = [
            frame for frame in traceback.extract_tb(exc.__traceback__)
            if frame.filename == filename
        ]
        lines = ["Traceback (most recent call last):"]
        for frame in frames:
            lines.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
            if frame.lineno and 0 < frame.lineno <= len(source) and source[frame.lineno - 1].strip():
                lines.append("    " + source[frame.lineno - 1].strip())
        lines.append(message)
        return cls(
            message,
            line=frames[-1].lineno if frames else None,
            traceback_text="\n".join(lines),
        )


@dataclass(frozen=True)
class ScriptOutput:
    """An output the code described itself, from :func:`make_result` or :func:`make_labels`.

    ``axes`` / ``scales`` / ``name`` left ``None`` are filled in from the
    input; ``kind`` is ``"image"`` or ``"labels"``. ``attrs`` are set on the
    output over the first input's (``inherit_attrs``) or alone.
    """

    array: Any
    axes: tuple[str, ...] | None = None
    scales: tuple[float, ...] | None = None
    name: str | None = None
    kind: str = "image"
    attrs: dict | None = None
    inherit_attrs: bool = True


def _described(array, axes, scales, name, kind, attrs=None, inherit_attrs=True) -> ScriptOutput:
    if attrs is not None and not isinstance(attrs, dict):
        raise ScriptError(f"attrs must be a dict of name -> value, got {type(attrs).__name__}")
    return ScriptOutput(
        array=array,
        axes=tuple(str(label) for label in axes) if axes is not None else None,
        scales=tuple(float(scale) for scale in scales) if scales is not None else None,
        name=None if name is None else str(name),
        kind=kind,
        attrs=None if attrs is None else {str(key): value for key, value in attrs.items()},
        inherit_attrs=bool(inherit_attrs),
    )


def make_result(array, *, axes=None, scales=None, name=None, attrs=None, inherit_attrs=True) -> ScriptOutput:
    """An image output with the axes (and optionally scales and name) you give.

    Needed when the array's dimensionality differs from the input's; one of
    the same dimensionality inherits the input's axes without it.

    ``attrs`` is metadata the next step reads as the result's attributes, as
    a reconstructor reads a recording's (a deskew's tilt and scan step, a
    ``geometry: skewed`` marker). By default the output keeps the first
    input's attributes and ``attrs`` is set over them, so a reshape does not
    lose the geometry the recording carried; ``inherit_attrs=False`` starts
    from ``attrs`` alone.
    """
    return _described(array, axes, scales, name, "image", attrs, inherit_attrs)


def make_labels(array, *, axes=None, scales=None, name=None, attrs=None, inherit_attrs=True) -> ScriptOutput:
    """Like :func:`make_result`, for an integer label image (segmentation)."""
    return _described(array, axes, scales, name, "labels", attrs, inherit_attrs)


#: The name a ``make_points`` / ``make_value`` / ``make_event`` result has
#: until the step names it after its port.
_UNNAMED = ""


def make_points(coordinates, frame="unknown", *, frame_index=None, name=None, **properties) -> PointsResult:
    """``(N, 2)`` or ``(N, 3)`` coordinates measured in ``frame``, with per-point properties.

    ``frame`` names the frame of reference the coordinates are in
    (``"detector:Camera"`` pixels, ``"stage:XYStage"`` micrometres); a later
    step moves them between frames, a hardware action checks the frame before
    it acts. ``frame_index`` is the source frame they were measured on. Each
    extra keyword is a property column with one value per point
    (``make_points(spots, "detector:Cam", area=areas)``).
    """
    return PointsResult(
        _UNNAMED if name is None else str(name), coordinates,
        frame=frame, frame_index=frame_index, properties=properties or None,
    )


def make_value(x, unit="", *, name=None) -> ValueResult:
    """One number (a focus score, a count) with an optional ``unit``.

    A plain ``int`` or ``float`` set on a port becomes this on its own;
    the call is for a unit, or a numpy scalar / one-element array.
    """
    return ValueResult(_UNNAMED if name is None else str(name), x, unit=unit)


def make_event(fired, *, name=None, **payload) -> EventResult:
    """Whether something happened (``fired``), and what: each keyword is payload.

    A plain ``bool`` set on a port becomes an event without a payload.
    """
    return EventResult(_UNNAMED if name is None else str(name), fired, payload=payload or None)


def make_measurement(curves=None, table=None, *, x_label="", y_label="", title=None,
                     name=None, **arrays) -> MeasurementResult:
    """Curves, a table and named arrays as one result that is not an image.

    ``curves`` maps a name to its values, or to ``(x, y)``:
    ``make_measurement({"raw": (t, counts), "fit": (t, model)}, x_label="t (s)")``
    draws both in one graph. ``table`` is one row (a dict) or several (a list
    of dicts), shown in the Results dock: the numbers the curves were made
    for. Each extra keyword is an array kept beside them
    (``residuals=counts - model``). The result saves as HDF5, Zarr or CSV.
    """
    series = []
    for label, values in dict(curves or {}).items():
        if isinstance(values, tuple) and len(values) == 2:
            x, y = np.asarray(values[0], dtype=np.float64), np.asarray(values[1])
        else:
            x, y = None, np.asarray(values)
        if y.ndim != 1 or (x is not None and x.shape != y.shape):
            raise ScriptError(
                f"curve {label!r} must be one-dimensional values, or (x, y) of the same "
                f"length; got shape {y.shape}" + (f" against x {x.shape}" if x is not None else "")
            )
        if y.dtype.kind not in _NUMERIC_KINDS:
            raise ScriptError(f"curve {label!r} must be numbers, got dtype {y.dtype}")
        series.append(PlotSeries(str(label), np.array(y, dtype=np.float64), x))
    if isinstance(table, dict):
        table = [table]
    records = [dict(row) for row in (table or [])]
    if not series and not records and not arrays:
        raise ScriptError("make_measurement needs curves, a table or an array")
    label = _UNNAMED if name is None else str(name)
    plots = [PlotPayload(str(title or ""), str(x_label), str(y_label), series)] if series else []
    try:
        return MeasurementResult(label, plots=plots, records=records, arrays=arrays or None)
    except ValueError as exc:
        raise ScriptError(str(exc)) from exc


def _in_memory_or_lazy(data):
    """``data`` as it is when it is an array already or a lazy view, else an array."""
    if isinstance(data, np.ndarray) or (hasattr(data, "shape") and hasattr(data, "__getitem__")):
        return data
    return np.asarray(data)


def _read_only(array):
    """``array`` as a view that refuses writes; anything else (a lazy array) as it is.

    The inputs are results in the list, recorded as they are: code that wrote
    into ``data`` would change that result in place, under a provenance that
    still describes it unchanged. A view costs no copy, and a write into it
    fails at the line of the code that tried.
    """
    if isinstance(array, np.ndarray):
        view = array.view()
        view.flags.writeable = False
        return view
    return array


def _independent(array: np.ndarray, sources) -> np.ndarray:
    """``array``, or a copy of it when it is read-only or overlaps one of ``sources``.

    An output is a new result. Were it a window onto an input's pixels
    (``out = data``, a slice of it, the input result's own array), a later
    change to either -- a labels layer painted in napari, say -- would change
    both. A view of a read-only input is read-only itself, so the flag alone
    catches the common cases; ``sources`` catches a writable way in.
    """
    if not array.flags.writeable:
        return array.copy()
    for source in sources:
        if isinstance(source, np.ndarray) and np.may_share_memory(array, source):
            return array.copy()
    return array


def _make_axis_lookup(labels: list[str]):
    def axis(label_or_index) -> int:
        """The index of the axis called ``label_or_index`` ("Z"), or that index itself."""
        if isinstance(label_or_index, (int, np.integer)) and not isinstance(label_or_index, bool):
            index = int(label_or_index)
            if -len(labels) <= index < len(labels):
                return index % len(labels)
        elif isinstance(label_or_index, str):
            if label_or_index in labels:
                return labels.index(label_or_index)
            lowered = [label.lower() for label in labels]
            if label_or_index.lower() in lowered:
                return lowered.index(label_or_index.lower())
        raise ValueError(
            f"no axis {label_or_index!r}: the axes are {', '.join(labels)} "
            f"(indices 0 to {len(labels) - 1})"
        )

    return axis


def build_namespace(inputs, *, materialise: bool = True, state: dict | None = None) -> dict:
    """The names the code starts with, and no others.

    ``inputs`` are the step's input results, in the order the step lists
    them. ``data`` is the first one's array (a lazy source is read into
    memory) and ``inputs`` all of them, as read-only views: code that wants to
    change values in place changes a copy (``data.copy()``), never the input.

    ``state`` is the dict the code sees as ``state``: the runner hands the
    same one to every run of a step, so the code can count or remember
    across runs; without one the code starts from an empty dict.

    ``materialise=False`` leaves a result that is not in memory as the lazy
    array it is, for the console, which rebinds these names on every change
    of selection and must not read a whole recording each time.
    """
    results = list(inputs)
    first = results[0]
    labels = axis_labels_for_result(first)
    as_array = np.asarray if materialise else _in_memory_or_lazy
    # Each input is read once: ``data`` is ``inputs[0]``, not a second read of it.
    arrays = [_read_only(as_array(result.data)) for result in results]
    return {
        "np": np,
        "data": arrays[0],
        "inputs": arrays,
        "axes": labels,
        "scales": axis_scales_for_result(first),
        "unit": getattr(first, "scale_unit", "px"),
        # A copy: changing it changes nothing; pass changes on with
        # make_result(..., attrs={...}).
        "attrs": result_attrs(first),
        "axis": _make_axis_lookup(labels),
        "results": results,
        "make_result": make_result,
        "make_labels": make_labels,
        "make_points": make_points,
        "make_value": make_value,
        "make_event": make_event,
        "make_measurement": make_measurement,
        "state": {} if state is None else state,
        "outputs": None,
        "out": None,
    }


def run_script(
    code: str, inputs, ports, *, step_name: str = "python", state: dict | None = None,
    port_kinds: dict | None = None,
) -> tuple[list[ProcessingResult], str]:
    """Run ``code`` over ``inputs`` and collect one result per declared port.

    Returns ``(results, stdout)``: the results in the order of ``ports``, and
    what the code printed (stdout and stderr together). Raises
    :class:`ScriptError` for a failure in the code and for outputs that do not
    follow the rules. ``state`` is the step's dict between runs (see
    :func:`build_namespace`); ``port_kinds`` (``{port: kind}``, from
    :func:`parse_port_kinds`) are kinds the ports promised, which the results
    must have.
    """
    inputs = list(inputs)
    ports = tuple(ports)
    if not inputs:
        raise ScriptError("the Python step needs at least one input")
    # A named step shows up by name in a traceback; the processor, which is
    # not told its step's id, uses the plain name.
    filename = SCRIPT_FILENAME if step_name == "python" else f"<python step '{step_name}'>"
    namespace = build_namespace(inputs, state=state)
    capture = _Capture(currentRoute())
    try:
        compiled = compile(code, filename, "exec")
        # This thread's output only: a run on a worker thread must not swallow
        # what the GUI thread prints meanwhile. What the code prints is also
        # passed on to an outer route, which is how a panel streams it live.
        with routeThisThreadsOutputTo(capture):
            exec(compiled, namespace)  # noqa: S102 - the feature: code runs as typed, like a plugin
    except (Exception, SystemExit) as exc:
        error = ScriptError.from_exception(exc, code, filename)
        error.stdout = capture.buffer.getvalue()
        raise error from exc
    try:
        produced = _collect(namespace, ports)
        results = _build_results(produced, ports, inputs, port_kinds or {})
    except ScriptError as error:
        error.stdout = capture.buffer.getvalue()
        raise
    return results, capture.buffer.getvalue()


class _Capture:
    """What a run's code printed (stdout and stderr together), kept and passed on."""

    def __init__(self, outer=None):
        self.buffer = io.StringIO()
        self._outer = outer

    def write(self, text):
        self.buffer.write(text)
        if self._outer is not None:
            self._outer.write(text)
        return len(text)

    def flush(self):
        flush = getattr(self._outer, "flush", None)
        if callable(flush):
            flush()


def _collect(namespace: dict, ports: tuple[str, ...]) -> dict:
    """The ``{port: value}`` the code produced, checked against ``ports``."""
    outputs = namespace.get("outputs")
    out = namespace.get("out")
    if outputs is not None:
        if isinstance(outputs, dict):
            produced = dict(outputs)
        elif ports == ("out",):
            produced = {"out": outputs}
        else:
            raise ScriptError(
                f"'outputs' must be a dict of port -> array (ports: {', '.join(ports)}), "
                f"got {type(outputs).__name__}"
            )
    elif out is not None:
        if len(ports) != 1:
            raise ScriptError(
                f"'out' is for a single output port, but the ports are {', '.join(ports)}: "
                f"set 'outputs' to a dict with one entry for each"
            )
        produced = {ports[0]: out}
    else:
        raise ScriptError("the code set neither 'outputs' nor 'out'")

    declared = ", ".join(ports)
    missing = [port for port in ports if port not in produced]
    extra = [str(key) for key in produced if key not in ports]
    if missing or extra:
        parts = []
        if missing:
            parts.append(f"missing {', '.join(missing)}")
        if extra:
            parts.append(f"not declared: {', '.join(extra)}")
        raise ScriptError(
            f"the outputs do not match the declared ports ({declared}): {'; '.join(parts)}"
        )
    return produced


def _build_results(produced: dict, ports: tuple[str, ...], inputs, port_kinds: dict) -> list[ProcessingResult]:
    first = inputs[0]
    results = []
    for port in ports:
        result = result_from_value(
            produced[port], first,
            what=f"output {port!r}",
            default_name=f"{first.name} ({port})",
            metadata={"operation": "python", "port": port},
            sources=[result.data for result in inputs],
        )
        promised = port_kinds.get(port)
        if promised is not None and result.kind != promised:
            raise ScriptError(
                f"output {port!r} is declared as {promised!r} but the code produced "
                f"a {result.kind!r} result"
            )
        results.append(result)
    return results


def result_from_value(
    value,
    reference,
    *,
    what: str = "output",
    default_name: str | None = None,
    name=None,
    axes=None,
    scales=None,
    metadata=None,
    sources=(),
) -> ProcessingResult:
    """One result from an array, a number, or a ``make_*`` output.

    ``reference`` is the result the array is taken to be derived from (the
    step's first input): an array of its dimensionality inherits its axes,
    scales and unit, any other says its axes itself, and with no reference
    (``None``) every array must. ``name`` / ``axes`` / ``scales`` given here
    take the place of those a :class:`ScriptOutput` left unset. ``what`` names
    the value in error messages. The array is copied when it is read-only or
    shares memory with ``reference`` or one of ``sources`` (the inputs' data),
    so a result made here never shares its pixels with an existing one.

    A :func:`make_points` / :func:`make_value` / :func:`make_event` result is
    passed through as it is, named after the port when the code did not name
    it. A plain Python ``int`` or ``float`` becomes a value result, a ``bool``
    an event; a numpy scalar or 0-d array is refused (say what it is with
    ``make_value``), and a 1-D array is a curve.
    """
    metadata = dict(metadata or {})
    given_name = None if name is None else str(name)
    if isinstance(value, ProcessingResult):
        ready_made = value.kind in _PASSED_THROUGH_KINDS or isinstance(value, MeasurementResult)
        if not ready_made or value is reference:
            raise ScriptError(
                f"{what} is a {value.kind!r} result, not an array: output its array "
                f"(results[0].data), or a result made with make_points / make_value / "
                f"make_event / make_measurement"
            )
        value.name = given_name or value.name or default_name or "python result"
        if isinstance(value, MeasurementResult):
            # The graph of an unnamed measurement is titled after the result.
            value.title_untitled_plots()
        value.metadata.update(metadata)
        return value
    if isinstance(value, bool):
        return _named_row(make_event(value), given_name, default_name, metadata)
    if isinstance(value, (int, float)):
        return _named_row(make_value(value), given_name, default_name, metadata)
    described = value if isinstance(value, ScriptOutput) else ScriptOutput(array=value)
    array = _as_array(what, described)
    if array.ndim == 0:
        raise ScriptError(
            f"{what} is a single number, not an array: print() it, "
            f"output it as a one-element array, or make_value(x) for a value result"
        )
    if array.size == 0:
        # Almost always a selection that picked nothing (the wrong axis, a
        # stack shorter than the code assumed); as a result it would only
        # surface later, as an empty layer or a zero-size file.
        raise ScriptError(
            f"{what} is empty (shape {tuple(array.shape)}): "
            f"the code selected nothing along at least one axis"
        )
    array = _independent(array, [getattr(reference, "data", None), *sources])
    axes = described.axes if described.axes is not None else (
        tuple(str(label) for label in axes) if axes is not None else None
    )
    scales = described.scales if described.scales is not None else (
        tuple(float(scale) for scale in scales) if scales is not None else None
    )
    if reference is not None:
        reference_labels = axis_labels_for_result(reference)
        reference_scales = axis_scales_for_result(reference)
        unit = getattr(reference, "scale_unit", "px")
    else:
        reference_labels, reference_scales, unit = [], [], "px"
    if axes is not None:
        if len(axes) != array.ndim:
            raise ScriptError(
                f"{what}: axes {list(axes)} name {len(axes)} "
                f"dimensions but the array has {array.ndim}"
            )
        labels = list(axes)
        if scales is not None:
            scale_values = list(scales)
        else:
            # Keep the calibration of the axes the output shares with the input.
            by_label = dict(zip(reference_labels, reference_scales))
            scale_values = [by_label.get(label, 1.0) for label in labels]
    elif reference is not None and array.ndim == len(reference_labels):
        labels = list(reference_labels)
        scale_values = list(scales) if scales is not None else list(reference_scales)
    elif reference is None:
        raise ScriptError(
            f"{what} has {array.ndim} dimensions and there is no input to take its axes from: "
            f"say what they are with make_result(array, axes=[...])"
        )
    else:
        example = '["Frame"]' if array.ndim == 1 else "[...]"
        raise ScriptError(
            f"{what} has {array.ndim} dimensions but the input has "
            f"{len(reference_labels)} ({', '.join(reference_labels)}): say what its axes are "
            f"with make_result(array, axes={example})"
        )
    if len(scale_values) != array.ndim:
        raise ScriptError(f"{what}: {len(scale_values)} scales for {array.ndim} dimensions")
    result_name = described.name or given_name or default_name or "python result"
    if described.kind == "labels":
        made = LabelsResult(
            result_name, _as_labels(what, array), labels,
            axis_scales=scale_values, scale_unit=unit, metadata=metadata,
        )
    elif array.ndim == 1:
        # A row of numbers has nothing to show in the image viewer; it is a
        # curve, and the Graph panel is where it is drawn.
        made = CurveResult(
            result_name, array, labels,
            axis_scales=scale_values, scale_unit=unit, metadata=metadata,
        )
    else:
        made = ArrayProcessingResult(
            result_name, array, labels,
            display_levels=finite_range(array),
            axis_scales=scale_values, scale_unit=unit, metadata=metadata,
        )
    # The attributes travel on: the first input's (a reshape keeps the
    # recording's geometry) unless the code said otherwise, with what it set
    # on top.
    inherited = result_attrs(reference) if (reference is not None and described.inherit_attrs) else {}
    made.attrs = {**inherited, **(described.attrs or {})}
    return made


def _named_row(result, given_name, default_name, metadata: dict):
    """A value or event result made from a bare number, named and tagged like any output."""
    result.name = given_name or default_name or "python result"
    result.metadata.update(metadata)
    return result


def _as_array(what: str, described: ScriptOutput) -> np.ndarray:
    try:
        array = np.asarray(described.array)
    except Exception as exc:  # noqa: BLE001 - reported with the value's name
        raise ScriptError(f"{what} is not an array: {exc}") from exc
    if array.dtype.kind not in _NUMERIC_KINDS:
        raise ScriptError(
            f"{what} must be a numeric array, got "
            f"{type(described.array).__name__} of dtype {array.dtype}"
        )
    return array


def _as_labels(what: str, array: np.ndarray) -> np.ndarray:
    """``array`` as label values: integers, or floats that are whole numbers."""
    if array.dtype.kind in "biu":
        return array
    if array.size and not np.all(np.isfinite(array) & (array == np.round(array))):
        raise ScriptError(f"labels {what} must hold whole numbers, got dtype {array.dtype}")
    return array.astype(np.int32)


__all__ = [
    "DEFAULT_CODE",
    "DEFAULT_PORTS",
    "SCRIPT_FILENAME",
    "ScriptError",
    "ScriptOutput",
    "build_namespace",
    "make_event",
    "make_labels",
    "make_measurement",
    "make_points",
    "make_result",
    "make_value",
    "parse_port_kinds",
    "parse_ports",
    "result_from_value",
    "run_script",
]
