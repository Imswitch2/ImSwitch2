"""A napari plugin's function as a reproducible step (``napari-function``).

The general form of ``track-ultrack``: that step is one plugin with a
hand-written adapter; this one runs *any* plugin function that qualifies
(:mod:`imswitch.improcess.model.napari_functions`: an npe2 ``autogenerate``
command or a ``magic_factory`` function taking image or labels layers and
returning data), so the user picks it from the installed plugins and the step
has parameters, a provenance node and a replay like any processor. A plugin
widget that is not a plain function stays in the napari panel and is shown
here refused, with the reason.

The node records

* the **parameters** ``{"command": npe2 command id, "kwargs": {...}, "fixed":
  {...}}``, the kwargs *complete* (every exposed parameter with the value used,
  defaults included) and ``fixed`` the ``repr`` of the default of every
  parameter the step cannot expose (a type no form expresses). A replay
  refuses when the installed plugin's default for one of those differs, so it
  never depends silently on what a later plugin version defaults to;
* the **software**: napari, npe2 and magicgui (``tool_packages``), and per run
  the plugin's distribution, version, command and python name
  (``napari_plugin.*``) with the installed versions of the packages the plugin
  requires (``napari_plugin.dep.*``), so a replay names what changed;
* the **digests** of every input and output (``tool_packages`` turns that on).

Each output is on the first input's grid only when shape, axes and scale
match and no translate, rotation, shear or affine is set (decided per run, so
``preserves_grid`` is not declared).

The function runs on the worker thread, with no viewer and no Qt widget: it is
given read-only arrays or napari layer objects (which need no GUI).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Callable

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model.cancellation import checkpoint
from imswitch.imcommon.model.param_spec import ParamField
from imswitch.improcess.model import napari_functions as nf
from imswitch.improcess.model.napari_functions import NapariFunction
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor, ProcessorOutput

_CHOOSE = "Choose a plugin function…"
_COMMAND_HELP = ("The npe2 command id of the plugin function (for example napari-skimage.make_gaussian_widget). "
                 "Recorded as written; a replay needs the same plugin installed.")
_KWARGS_HELP = ("Every parameter of the function with the value used, as JSON. Complete on purpose: "
                "a replay must not depend on a later plugin version's defaults.")


def plugin_manager():
    """The npe2 plugin manager to read (``None``: npe2's own). Tests replace it."""
    return None


_CACHE: dict[str, NapariFunction] = {}


def clear_function_cache() -> None:
    _CACHE.clear()


def function_for(command: str) -> NapariFunction | None:
    """The classified function behind ``command``, or None when no installed plugin has it."""
    command = str(command or "")
    if not command:
        return None
    if command not in _CACHE:
        found = nf.find_function(command, plugin_manager())
        if found is None:
            return None
        _CACHE[command] = found
    return _CACHE[command]


def _missing_reason(command: str) -> str:
    plugin = command.split(".", 1)[0]
    return (f"no installed napari plugin provides the command '{command}'; install the plugin "
            f"'{plugin}' (the part of the command before the first dot) in this environment")


def _problem(command: str, fn: NapariFunction | None) -> str:
    if not command:
        return "choose the plugin function to run"
    if fn is None:
        return _missing_reason(command)
    if not fn.available:
        return f"'{fn.title}' of {fn.plugin} cannot run as a step: {fn.reason}"
    return ""


class NapariFunctionProcessor(Processor):
    """Image or labels results in, what a napari plugin function makes out."""

    name = "napari plugin function"
    id = "napari-function"
    category = "Scripting"
    kinds = ("image", "labels")
    #: Image, labels or points, by the function.
    output_kind = "any"
    min_inputs = 1
    max_inputs = None
    tool_packages = ("napari", "npe2", "magicgui")
    citations = ("napari",)
    #: Decided per output and run (see the module docstring), never declared.
    preserves_grid = None
    reports_progress = False
    #: Recorded, never entered: ``{name: repr(default)}`` of the parameters the
    #: step cannot show (a type no form expresses) and keeps at the plugin's default.
    extra_param_keys = ("fixed",)

    @classmethod
    def default_params(cls) -> dict:
        return {"command": "", "kwargs": {}}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField("command", "text", "", label="Plugin function", help=_COMMAND_HELP),
            ParamField("kwargs", "json", {}, label="Parameters", help=_KWARGS_HELP),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: True

    def output_spec(self, params: dict | None = None, input_specs=None):
        from imswitch.imcommon.model.workflow.output_spec import OutputSpec

        # One result is "out"; several are out0, out1, ... in the order the function returned them.
        return OutputSpec(ports=("out",), pattern=r"out\d+", kind=self.output_kind)

    # -- provenance ---------------------------------------------------------------------------

    def encode_params(self, params):
        """The recorded kwargs are complete: the values used, defaults included."""
        params = dict(params or {})
        fn = function_for(params.get("command", "")) if params.get("command") else None
        if fn is not None and fn.available:
            if fn.fixed and "fixed" not in params:
                params["fixed"] = fn.fixed_values
            try:
                params["kwargs"] = nf.coerce_kwargs(fn, params.get("kwargs"))
            except ValueError:
                pass    # the run refuses it; the record says what was asked
        return super().encode_params(params)

    def tool_environment(self, params=None) -> dict:
        """The plugin behind the command, from its npe2 manifest (no import)."""
        command = str((params or {}).get("command") or "")
        widget = next((w for w in nf.candidate_widgets(plugin_manager()) if w.command == command), None)
        if widget is None:
            return {"napari_plugin.command": command, "napari_plugin.state": "not installed"}
        env = {
            "napari_plugin.distribution": widget.distribution,
            "napari_plugin.version": widget.version,
            "napari_plugin.command": widget.command,
            "napari_plugin.python_name": widget.python_name,
        }
        for name, version in nf.plugin_dependencies(widget.distribution).items():
            env[f"napari_plugin.dep.{name}"] = version
        return env

    # -- gate ---------------------------------------------------------------------------------

    #: The panel made by :meth:`make_param_widget`, so the gate can see which function it shows.
    _panel = None

    def check_inputs(self, results) -> tuple[bool, str]:
        """The base gate, then, when a panel shows a function, whether that function
        is installed, can run as a step and takes these inputs (with the reason if not).

        The function is a parameter, not a property of the class, so a processor
        without a panel (a headless run) is only gated by kind and count here;
        :meth:`apply` checks the rest with :meth:`check_run`.
        """
        ok, reason = super().check_inputs(results)
        if not ok or self._panel is None:
            return ok, reason
        try:
            params = self._panel.get_values()
        except Exception:  # noqa: BLE001 - a panel in teardown must not break the gate
            return ok, reason
        return self.check_run(params, results)

    def check_run(self, params: dict, results) -> tuple[bool, str]:
        """Whether the function ``params`` name can run on ``results``, and if not why."""
        command = str((params or {}).get("command") or "")
        fn = function_for(command)
        problem = _problem(command, fn)
        if problem:
            return False, problem
        return nf.check_function_inputs(fn, list(results or []))

    # -- run ----------------------------------------------------------------------------------

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult | ProcessorOutput:
        params = dict(self.default_params(), **(params or {}))
        inputs = list(params.get("results") or []) or [result]
        command = str(params.get("command") or "")
        ok, why = self.check_run(params, inputs)
        if not ok:
            raise ValueError(why)
        fn = function_for(command)
        changed = nf.fixed_changes(fn, params["fixed"]) if params.get("fixed") is not None else []
        if changed:
            raise ValueError(
                f"{fn.title} would not compute what was recorded: " + "; ".join(changed)
                + ". Delete the step's 'fixed' parameter to accept the installed plugin's defaults.")
        checkpoint()
        outputs = nf.call_function(fn, inputs, params.get("kwargs"))
        checkpoint()
        first = inputs[0]
        for output in outputs:
            grid = str(output.metadata.get("grid", ""))
            output.metadata["napari_function"] = {
                "command": fn.command,
                "plugin": fn.plugin,
                "python_name": fn.python_name,
                "returns": fn.returns,
                "grid": {"preserved": grid == "inherit", "reason": str(output.metadata.get("grid_reason", ""))},
            }
            if grid == "inherit":
                # The class declares no grid (it depends on the run); attach_provenance's later
                # fresh-grid adopt leaves a coordinate space this keeps.
                output.adopt_identity_from(first, same_grid=True)
        return outputs[0] if len(outputs) == 1 else ProcessorOutput(outputs)

    # -- panel --------------------------------------------------------------------------------

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        self._panel = _FunctionPanel(parent)
        return self._panel


class _FunctionPanel(QtWidgets.QWidget):
    """A combo of the installed plugin functions by plugin, and the form of the chosen one."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from imswitch.imcommon.view.workfloweditor.paramform import ParamForm

        self._resolved: dict[str, NapariFunction] = {}
        self._pending: dict = {}
        self._updating = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self._combo = QtWidgets.QComboBox()
        self._combo.setToolTip(
            "Functions of the installed napari plugins that can run as a step: an autogenerated command or a "
            "magic_factory function taking image or labels layers. Others are listed greyed out with the reason.")
        row.addWidget(self._combo, 1)
        self._check = QtWidgets.QPushButton("Check all")
        self._check.setToolTip("Load every plugin and grey out the functions that cannot run as a step "
                               "(imports each plugin, which can take a while)")
        row.addWidget(self._check)
        layout.addLayout(row)
        self._status = QtWidgets.QLabel()
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._form = ParamForm()
        self._form.set_reset_visible(False)
        layout.addWidget(self._form, 1)

        self._fill()
        self._combo.currentIndexChanged.connect(self._on_chosen)
        self._check.clicked.connect(self._check_all)
        self._show(None, "")

    # -- the list -----------------------------------------------------------------------------

    def _fill(self, keep: str = "") -> None:
        model = QtGui.QStandardItemModel(self._combo)
        placeholder = QtGui.QStandardItem(_CHOOSE)
        placeholder.setData("", QtCore.Qt.UserRole)
        model.appendRow(placeholder)
        widgets = nf.candidate_widgets(plugin_manager())
        by_plugin: dict[str, list] = {}
        for widget in widgets:
            by_plugin.setdefault(widget.plugin_name, []).append(widget)
        bold = QtGui.QFont()
        bold.setBold(True)
        for plugin in sorted(by_plugin, key=str.lower):
            header = QtGui.QStandardItem(plugin)
            header.setFlags(QtCore.Qt.NoItemFlags)
            header.setFont(bold)
            model.appendRow(header)
            for widget in sorted(by_plugin[plugin], key=lambda w: (w.display_name or w.command).lower()):
                item = QtGui.QStandardItem("    " + (widget.display_name or widget.command))
                item.setData(widget.command, QtCore.Qt.UserRole)
                item.setToolTip(widget.command)
                model.appendRow(item)
        self._updating = True
        try:
            self._combo.setModel(model)
            self._select(keep)
        finally:
            self._updating = False
        for command, fn in self._resolved.items():
            self._mark(command, fn)

    def _row_of(self, command: str) -> int:
        model = self._combo.model()
        for row in range(model.rowCount()):
            if model.item(row).data(QtCore.Qt.UserRole) == command:
                return row
        return -1

    def _select(self, command: str) -> None:
        row = self._row_of(command)
        if row < 0 and command:
            # Not installed here: still shown, so a recorded step's panel says what it names.
            item = QtGui.QStandardItem(f"{command} (not installed)")
            item.setData(command, QtCore.Qt.UserRole)
            item.setFlags(QtCore.Qt.NoItemFlags)
            item.setToolTip(_missing_reason(command))
            self._combo.model().appendRow(item)
            row = self._combo.model().rowCount() - 1
        self._combo.setCurrentIndex(max(row, 0))

    def _mark(self, command: str, fn: NapariFunction) -> None:
        row = self._row_of(command)
        if row < 0:
            return
        item = self._combo.model().item(row)
        if fn.available:
            item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            item.setToolTip(f"{fn.command}\n{fn.distribution} {fn.version}".strip())
        else:
            item.setFlags(QtCore.Qt.NoItemFlags)
            item.setToolTip(fn.reason)

    def _check_all(self) -> None:
        keep = self._command()
        for widget in nf.candidate_widgets(plugin_manager()):
            self._resolve(widget.command)
        self._updating = True
        try:
            for command, fn in self._resolved.items():
                self._mark(command, fn)
        finally:
            self._updating = False
        self._select(keep)

    def _resolve(self, command: str) -> NapariFunction | None:
        if command not in self._resolved:
            fn = function_for(command)
            if fn is None:
                return None
            self._resolved[command] = fn
        return self._resolved[command]

    # -- the chosen function ------------------------------------------------------------------

    def _command(self) -> str:
        return str(self._combo.currentData(QtCore.Qt.UserRole) or "")

    def _on_chosen(self, _index) -> None:
        if self._updating:
            return
        command = self._command()
        fn = self._resolve(command) if command else None
        if fn is not None:
            self._mark(command, fn)
        self._pending = {}
        self._show(fn, command)

    def _show(self, fn: NapariFunction | None, command: str, values=None) -> None:
        problem = _problem(command, fn) if command else ""
        if not command:
            self._status.setText("Pick a function of an installed napari plugin.")
        elif problem:
            self._status.setText(problem)
        else:
            fixed = f" Kept at their defaults: {', '.join(n for n, _ in fn.fixed)}." if fn.fixed else ""
            inputs = ", ".join(f"{i.name} ({i.kind})" for i in fn.inputs)
            self._status.setText(f"{fn.distribution} {fn.version}. Inputs, in this order: {inputs}.{fixed}")
        spec = SimpleNamespace(fields=tuple(fn.params) if fn is not None and fn.available else (),
                               extra_keys=(), series_fields=())
        self._form.set_plugin(spec, values or {})

    def get_values(self) -> dict:
        command = self._command()
        fn = self._resolved.get(command)
        if fn is not None and fn.available:
            return {"command": command, "kwargs": dict(self._form.values())}
        return {"command": command, "kwargs": dict(self._pending)}

    def set_values(self, values) -> None:
        values = dict(values or {})
        command = str(values.get("command") or "")
        kwargs = dict(values.get("kwargs") or {})
        self._updating = True
        try:
            self._select(command)
        finally:
            self._updating = False
        fn = self._resolve(command) if command else None
        if fn is not None:
            self._mark(command, fn)
        self._pending = kwargs if fn is None or not fn.available else {}
        self._show(fn, command, kwargs)


__all__ = ["NapariFunctionProcessor", "clear_function_cache", "function_for", "plugin_manager"]
