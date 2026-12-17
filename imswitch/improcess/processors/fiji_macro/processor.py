"""Run an ImageJ1 macro in a headless Fiji, as a step with its provenance.

The role model for the Fiji bridge, as ``track-ultrack`` is for napari
plugins. The Plugins > Fiji menu mirrors what a user did in their own Fiji
and can only record it after the fact; this step is the other way round:
ImProcess holds the macro, sends the image to a headless Fiji of its own
(:mod:`imswitch.improcess.fiji.steps`), runs the macro there and fetches the
output, so the provenance node records

* the **parameters**: the macro text and its argument string exactly as
  typed (replayable; ``macro_sha256`` in the result's metadata names the
  text in one line);
* the **software**: the parent's ``pyimagej``/``scyjava``/``jpype1`` and,
  from the host itself, ImageJ and IJ1 versions, Java vendor and version,
  the host interpreter's bridge packages, the Fiji update sites with their
  URLs and timestamps, and the sha256 of the ij.jar actually loaded
  (``tool_environment``);
* the **digests** of the image in and the image out (``tool_packages`` turns
  that on), so a result and its replay can be compared pixel for pixel.

The environment is the one of the host that ran the macro. A replay warns
about a changed ImageJ, Java, ij.jar or update site only when a headless host
is already running (building a replay never starts one); otherwise it compares
the bridge packages, and the replayed result records the new host's environment.

The output sits on the input's grid only when every statement of the macro
is known to keep every pixel where it was and the output's shape, axes and
calibration equal the input's; otherwise it gets a fresh grid.
"""

from __future__ import annotations

import threading
from typing import Callable

from qtpy import QtGui, QtWidgets

from imswitch.imcommon.model.cancellation import checkpoint
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor

#: The panel's example and the documented role model: deterministic and
#: built from core ij.jar commands only, for a 16-bit (Y, X) image. A 3 x 3
#: median (ImageJ's radius 1), then 255 where the filtered value is in
#: [100, 65535] and 0 elsewhere, as an 8-bit mask.
ROLE_MODEL_MACRO = (
    "// Role model: deterministic, core ImageJ1 (ij.jar) commands only.\n"
    "// For a 16-bit (Y, X) image: 3x3 median, fixed threshold, 0/255 mask.\n"
    'run("Median...", "radius=1");\n'
    "setThreshold(100, 65535);\n"
    'setOption("BlackBackground", true);\n'
    'run("Convert to Mask", "background=Dark black");\n'
)

DEFAULT_TIMEOUT_S = 600
MAX_TIMEOUT_S = 86400

_MACRO_HELP = (
    "An ImageJ1 macro. It runs in a headless Fiji of ImProcess's own (never in yours), on the "
    "selected image, which is its current image. The image current when it ends is the output. "
    "Recorded exactly as typed, so a replay runs the same text."
)
_ARGS_HELP = "The string the macro reads with getArgument()."
_TIMEOUT_HELP = "Longest the macro may run; a macro still running then is stopped with its Fiji host."


def _norm_unit(unit) -> str:
    text = str(unit or "px").strip().lower()
    return {"µm": "um", "μm": "um", "micron": "um", "pixel": "px", "pixels": "px", "": "px"}.get(text, text)


def _same_grid(source, out) -> tuple[bool, str]:
    """Whether ``out`` (a MacroStepOutput) has ``source``'s shape, axes and calibration."""
    shape = tuple(getattr(source.data, "shape", ()))
    if tuple(out.data.shape) != shape:
        return False, f"the output's shape {tuple(out.data.shape)} differs from the input's {shape}"
    labels = [str(a).upper() for a in (source.axis_labels or [])]
    if [str(a).upper() for a in out.axis_labels] != labels:
        return False, f"the output's axes {out.axis_labels} differ from the input's {source.axis_labels}"
    scales = list(getattr(source, "axis_scales", None) or [1.0] * len(labels))
    for axis, (a, b) in zip(labels, zip(scales, out.axis_scales)):
        if axis in ("C",):
            continue
        if abs(float(a) - float(b)) > 1e-9 * max(abs(float(a)), 1.0):
            return False, f"the {axis} scale changed in Fiji ({a} -> {b})"
    if _norm_unit(getattr(source, "scale_unit", "px")) != _norm_unit(out.scale_unit):
        return False, f"the unit changed in Fiji ({source.scale_unit} -> {out.scale_unit})"
    return True, ""


class FijiMacroProcessor(Processor):
    """An image in, the image an ImageJ1 macro leaves out."""

    name = "Fiji macro"
    id = "fiji-macro"
    category = "Scripting"
    kinds = ("image",)
    output_kind = "image"
    #: The host is another process; a cancel is honoured between send, run and fetch.
    cooperative_cancel_only = True
    #: Parent-side bridge packages. The host may run in another interpreter
    #: (fijiPython): what IT has is in the environment's fiji.host_packages.
    tool_packages = ("pyimagej", "scyjava", "jpype1")
    citations = ("fiji",)
    #: Decided per run from the macro (see the module docstring), never declared.
    preserves_grid = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        #: Per thread: the environment of the host that ran the last apply().
        self._last_run = threading.local()

    @classmethod
    def default_params(cls) -> dict:
        return {"macro": ROLE_MODEL_MACRO, "args": "", "timeout_s": DEFAULT_TIMEOUT_S}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField("macro", "code", ROLE_MODEL_MACRO, label="Macro", help=_MACRO_HELP),
            ParamField("args", "text", "", label="Arguments", help=_ARGS_HELP),
            ParamField("timeout_s", "int", DEFAULT_TIMEOUT_S, label="Time limit", min=1, max=MAX_TIMEOUT_S,
                       suffix="s", advanced=True, help=_TIMEOUT_HELP),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: True

    def tool_environment(self) -> dict:
        """The environment of the Fiji host that ran this thread's last run, flattened.

        :meth:`apply` asks the host that ran the macro and keeps the answer
        for this thread; the provenance node is made right after, on the same
        thread, so it records that host even if another run replaced it since.
        Outside a run (a replay's drift check, maybe on the GUI thread) this
        starts nothing and waits on nothing: it reports what a running host
        already said, or no ``fiji.*`` keys at all, and the drift check then
        compares only the parent's packages.
        """
        from imswitch.improcess.fiji.steps import environment_extra, headless_fiji

        ran = getattr(self._last_run, "environment", None)
        if ran is not None:
            return environment_extra(ran)
        provider = headless_fiji()
        problem = provider.problem()
        if problem:
            return {"fiji": "not configured", "fiji.reason": problem}
        cached = provider.cached_environment()
        if cached is None:
            return {"fiji.state": "host not running"}
        return environment_extra(cached)

    def check_inputs(self, results) -> tuple[bool, str]:
        from imswitch.improcess.fiji.steps import headless_fiji

        problem = headless_fiji().problem()
        if problem:
            return False, problem
        return super().check_inputs(results)

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        from imswitch.improcess.fiji.steps import headless_fiji

        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QtWidgets.QHBoxLayout()
        header.addWidget(QtWidgets.QLabel("Macro"))
        header.addStretch(1)
        example = QtWidgets.QPushButton("Example")
        example.setToolTip("Replace the macro by the role-model example (median, threshold, mask)")
        header.addWidget(example)
        layout.addLayout(header)

        editor = QtWidgets.QPlainTextEdit()
        editor.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        editor.setPlainText(ROLE_MODEL_MACRO)
        editor.setMinimumHeight(140)
        editor.setToolTip(_MACRO_HELP)
        layout.addWidget(editor, 1)

        form = QtWidgets.QFormLayout()
        args = QtWidgets.QLineEdit("")
        args.setToolTip(_ARGS_HELP)
        form.addRow("Arguments", args)
        timeout = QtWidgets.QSpinBox()
        timeout.setRange(1, MAX_TIMEOUT_S)
        timeout.setValue(DEFAULT_TIMEOUT_S)
        timeout.setSuffix(" s")
        timeout.setToolTip(_TIMEOUT_HELP)
        form.addRow("Time limit", timeout)
        layout.addLayout(form)

        status = QtWidgets.QLabel()
        status.setWordWrap(True)
        problem = headless_fiji().problem()
        status.setText(problem or "Runs in a headless Fiji of ImProcess's own; the first run starts it.")
        layout.addWidget(status)

        example.clicked.connect(lambda _checked=False: editor.setPlainText(ROLE_MODEL_MACRO))

        def get_values():
            # The recorded macro is the same text whichever platform typed it.
            text = editor.toPlainText().replace("\r\n", "\n").replace("\r", "\n")
            return {"macro": text, "args": args.text(), "timeout_s": int(timeout.value())}

        def set_values(values):
            if "macro" in values:
                editor.setPlainText(str(values["macro"]))
            if "args" in values:
                args.setText(str(values["args"]))
            if "timeout_s" in values:
                timeout.setValue(int(values["timeout_s"]))

        widget.get_values = get_values
        widget.set_values = set_values
        return widget

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        from imswitch.improcess.fiji.convert import NotSendable
        from imswitch.improcess.fiji.steps import (
            MACRO_GRID_POLICY,
            headless_fiji,
            macro_grid_decision,
            macro_sha256,
            run_macro_on_result,
        )
        from imswitch.imcommon.model.tool_environment import array_digest

        params = dict(self.default_params(), **(params or {}))
        macro, args = str(params["macro"]), str(params["args"])
        timeout_s = float(params["timeout_s"])
        checkpoint()
        self._last_run.environment = None
        session = headless_fiji().session()
        try:
            out = run_macro_on_result(session, result, macro, args, timeout_s=timeout_s, poll=checkpoint)
        except NotSendable as exc:
            raise ValueError(f"{getattr(result, 'name', 'the input')} cannot be sent to Fiji: {exc}") from exc
        # The host that ran it, asked now (once per host; cached afterwards).
        self._last_run.environment = session.environment()

        keeps, reason = macro_grid_decision(macro)
        if keeps:
            keeps, reason = _same_grid(result, out)
        digest = macro_sha256(macro)
        metadata = {
            "macro_sha256": digest,
            "fiji_macro": {
                "macro_sha256": digest,
                "args": args,
                "return_value": out.return_value,
                "log": out.log[-4000:],
                "output": "the input, changed in place" if out.in_place else "a new image the macro made",
                "grid": {"policy": MACRO_GRID_POLICY, "preserved": keeps, "reason": reason},
                "notes": list(out.notes),
                "fetched_digest": array_digest(out.data),
            },
        }
        if out.channel_names:
            metadata["channel_names"] = list(out.channel_names)
        output = ArrayProcessingResult(
            f"{result.name} (Fiji macro)", out.data, list(out.axis_labels),
            axis_scales=list(out.axis_scales), scale_unit=out.scale_unit, metadata=metadata,
        )
        if keeps:
            # The class declares no grid (it depends on the macro): adopt it
            # here; attach_provenance's later fresh-grid adopt keeps it.
            output.adopt_identity_from(result, same_grid=True)
        return output


__all__ = ["FijiMacroProcessor", "ROLE_MODEL_MACRO"]
