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

import threading
import time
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


def refresh_installed_plugins() -> None:
    """Forget what was learned about the installed plugins (the panel's *Check all*):
    the next lookup reads the environment again and imports the plugin again."""
    _CACHE.clear()
    nf.candidate_widgets(plugin_manager(), refresh=True)


def function_for(command: str, timeout: float | None = None) -> NapariFunction | None:
    """The classified function behind ``command``, or None when no installed plugin has it.

    Imports the plugin's module (once; the answer is cached). ``timeout`` bounds that
    import; a plugin that exceeds it is a refused function (not cached, so a later
    call tries again).
    """
    command = str(command or "")
    if not command:
        return None
    if command not in _CACHE:
        found = nf.find_function(command, plugin_manager(), timeout=timeout)
        if found is None:
            return None
        if timeout is not None and found.reason.startswith("importing the plugin took longer"):
            return found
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
        """The plugin behind the command, from the manifest data read once per
        process (or from the function already resolved for it). Never imports a
        plugin module: it runs for every node and every drift check."""
        command = str((params or {}).get("command") or "")
        resolved = _CACHE.get(command)
        if resolved is not None:
            distribution, version, command_id, python_name = (
                resolved.distribution, resolved.version, resolved.command, resolved.python_name)
        else:
            widget = nf.widget_of(command, plugin_manager()) if command else None
            if widget is None:
                return {"napari_plugin.command": command, "napari_plugin.state": "not installed"}
            distribution, version, command_id, python_name = (
                widget.distribution, widget.version, widget.command, widget.python_name)
        env = {
            "napari_plugin.distribution": distribution,
            "napari_plugin.version": version,
            "napari_plugin.command": command_id,
            "napari_plugin.python_name": python_name,
        }
        for name, dependency in nf.plugin_dependencies(distribution).items():
            env[f"napari_plugin.dep.{name}"] = dependency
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
            command = str(params.get("command") or "")
            # The gate runs on the GUI thread: it never imports a plugin. The panel's worker does.
            fn = self._panel.function_of(command)
            if command and fn is None and self._panel.is_loading(command):
                return False, f"still loading {command}"
        except Exception:  # noqa: BLE001 - a panel in teardown must not break the gate
            return ok, reason
        return self.check_run(params, results, import_plugin=False)

    def check_run(self, params: dict, results, import_plugin: bool = True) -> tuple[bool, str]:
        """Whether the function ``params`` name can run on ``results``, and if not why."""
        command = str((params or {}).get("command") or "")
        fn = function_for(command) if import_plugin else _CACHE.get(command) or (
            self._panel.function_of(command) if self._panel is not None else None)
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


class _Bridge(QtCore.QObject):
    """Runs a job on a daemon thread; what it emits arrives on the thread this object lives in
    (the GUI thread), as a queued signal.

    The bridge has no Qt parent and is kept alive until its last job has ended: a job can
    outlive the panel (a panel built and closed at once, as in a test), and emitting a signal
    of a QObject that its parent's destruction deleted crashes the process. The panel's
    connection goes when the panel does, so a late result is simply dropped.
    """

    delivered = QtCore.Signal(object)
    _ended = QtCore.Signal()

    #: Bridges with a job still running; released on the GUI thread when the last one ends.
    _alive: "set[_Bridge]" = set()

    def __init__(self):
        super().__init__()
        self._running = 0
        self._ended.connect(self._release)

    def spawn(self, job: Callable) -> None:
        self._running += 1
        _Bridge._alive.add(self)

        def run():
            try:
                job(self._emit)
            except BaseException as exc:  # noqa: BLE001 - a job that dies must still end the panel's busy state
                self._emit(("failed", exc))
            finally:
                self._ended.emit()

        threading.Thread(target=run, name="napari-function-panel", daemon=True).start()

    def _emit(self, payload) -> None:
        self.delivered.emit(payload)

    def _release(self) -> None:
        self._running -= 1
        if self._running <= 0:
            _Bridge._alive.discard(self)


class _FunctionPanel(QtWidgets.QWidget):
    """A combo of the installed plugin functions by plugin, and the form of the chosen one.

    Nothing here imports a plugin on the GUI thread. The list of installed plugins, a chosen
    function and *Check all* are resolved by worker threads and applied here when they
    deliver; each import is bounded (:data:`~imswitch.improcess.model.napari_functions.IMPORT_TIMEOUT`),
    so a plugin that hangs or exits becomes a refused entry and the panel stays usable.
    """

    #: Seconds the one-time reading of the installed plugins may take.
    LIST_TIMEOUT = 90.0

    def __init__(self, parent=None):
        super().__init__(parent)
        from imswitch.imcommon.view.workfloweditor.paramform import ParamForm

        self._resolved: dict[str, NapariFunction] = {}
        self._pending: dict = {}
        self._want = ""                 # the command set_values asked for, kept until the list is there
        self._shown = ""                # the command whose form is on screen
        self._widgets = None            # None until the installed plugins are listed
        self._resolving: set[str] = set()
        self._checking = False
        self._cancel = False
        self._updating = False
        self._bridge = _Bridge()
        self._bridge.delivered.connect(self._deliver)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self._combo = QtWidgets.QComboBox()
        self._combo.setToolTip(
            "Functions of the installed napari plugins that can run as a step: an autogenerated command or a "
            "magic_factory function taking image or labels layers. Others are listed greyed out with the reason.")
        row.addWidget(self._combo, 1)
        self._check = QtWidgets.QPushButton("Check all")
        self._check.setToolTip("Read the installed plugins again, load every one in the background and grey out the "
                               "functions that cannot run as a step (imports each plugin, which can take a while)")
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
        self._start_listing()

    # -- background work ----------------------------------------------------------------------

    def is_busy(self) -> bool:
        """Whether a worker is still reading the installed plugins or importing one."""
        return self._widgets is None or bool(self._resolving) or self._checking

    def wait_until_idle(self, timeout: float = 60.0) -> bool:
        """Process events until no worker is running (tests, headless use); False on timeout."""
        deadline = time.monotonic() + float(timeout)
        while self.is_busy():
            if time.monotonic() > deadline:
                return False
            QtWidgets.QApplication.processEvents()
            time.sleep(0.005)
        QtWidgets.QApplication.processEvents()
        return True

    def _start_listing(self) -> None:
        self._status.setText("Listing the installed napari plugins…")
        self._check.setEnabled(False)

        def job(emit):
            finished, value, error = nf.run_bounded(lambda: nf.candidate_widgets(plugin_manager()), self.LIST_TIMEOUT)
            emit(("listed", finished, value, error))

        self._bridge.spawn(job)

    def _deliver(self, payload) -> None:
        kind = payload[0]
        if kind == "listed":
            self._on_listed(*payload[1:])
        elif kind == "resolved":
            self._on_resolved(*payload[1:])
        elif kind == "checked":
            self._on_checked(*payload[1:])
        elif kind == "check-done":
            self._on_check_done()
        elif kind == "failed":
            self._resolving.clear()
            self._checking = False
            self._check.setEnabled(self._widgets is not None)
            self._status.setText(f"Loading the plugins failed: {type(payload[1]).__name__}: {payload[1]}")

    def _on_listed(self, finished, widgets, error) -> None:
        if not finished:
            self._status.setText(f"Reading the installed plugins took longer than {self.LIST_TIMEOUT:g} s; "
                                 "none are listed. Restart ImSwitch, or type the command id of the function.")
            widgets = []
        elif error is not None:
            self._status.setText(f"The installed plugins could not be read: {type(error).__name__}: {error}")
            widgets = []
        self._widgets = list(widgets or [])
        self._check.setEnabled(True)
        self._fill(keep=self._want)
        self._load(self._want, self._pending)

    # -- the list -----------------------------------------------------------------------------

    def _fill(self, keep: str = "") -> None:
        model = QtGui.QStandardItemModel(self._combo)
        placeholder = QtGui.QStandardItem(_CHOOSE)
        placeholder.setData("", QtCore.Qt.UserRole)
        model.appendRow(placeholder)
        by_plugin: dict[str, list] = {}
        for widget in self._widgets or []:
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
        if row < 0 and command and self._widgets is not None:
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

    # -- Check all ----------------------------------------------------------------------------

    def _check_all(self) -> None:
        if self._checking:
            self._cancel = True
            self._check.setEnabled(False)
            self._status.setText("Stopping after the plugin being checked…")
            return
        self._checking, self._cancel = True, False
        self._check.setText("Stop")
        self._status.setText("Reading the installed plugins again…")

        def job(emit):
            finished, widgets, error = nf.run_bounded(
                lambda: (refresh_installed_plugins(), nf.candidate_widgets(plugin_manager()))[1], self.LIST_TIMEOUT)
            if not finished or error is not None:
                emit(("check-done",))
                return
            commands = [w.command for w in widgets]
            for number, command in enumerate(commands, 1):
                if self._cancel:
                    break
                emit(("checked", command, function_for(command, timeout=nf.IMPORT_TIMEOUT), number, len(commands)))
            emit(("check-done",))

        self._bridge.spawn(job)

    def _on_checked(self, command, fn, number, total) -> None:
        if fn is not None:
            self._resolved[command] = fn
            self._mark(command, fn)
        if command == self._command() and self._shown != command:
            self._show(fn, command, self._pending)
        self._status.setText(f"Checked {number} of {total} functions…")

    def _on_check_done(self) -> None:
        self._checking = False
        stopped, self._cancel = self._cancel, False
        self._check.setText("Check all")
        self._check.setEnabled(True)
        command = self._command()
        self._show(self._resolved.get(command), command, None, keep_form=self._shown == command)
        if stopped:
            self._status.setText("Check stopped. " + self._status.text())

    # -- the chosen function ------------------------------------------------------------------

    def _command(self) -> str:
        if self._widgets is None:
            return self._want
        return str(self._combo.currentData(QtCore.Qt.UserRole) or "")

    def _on_chosen(self, _index) -> None:
        if self._updating:
            return
        self._want = self._command()
        self._pending = {}
        self._load(self._want, {})

    def _load(self, command: str, values=None) -> None:
        """Show ``command``'s form; when its plugin is not imported yet, a worker does that first."""
        fn = self._resolved.get(command) or _CACHE.get(command)
        if not command:
            self._show(None, "")
        elif fn is not None:
            self._resolved[command] = fn
            self._mark(command, fn)
            self._show(fn, command, values)
        else:
            self._shown = ""
            self._form.set_plugin(SimpleNamespace(fields=(), extra_keys=(), series_fields=()), {})
            self._status.setText(f"Loading {command} (imports its plugin; the panel stays usable)…")
            if command not in self._resolving:
                self._resolving.add(command)
                self._bridge.spawn(lambda emit: emit(("resolved", command, function_for(command, timeout=nf.IMPORT_TIMEOUT))))

    def _on_resolved(self, command, fn) -> None:
        self._resolving.discard(command)
        if fn is not None:
            self._resolved[command] = fn
            self._mark(command, fn)
        if command == self._command():
            self._show(fn, command, self._pending)

    def _status_text(self, fn: NapariFunction | None, command: str) -> str:
        problem = _problem(command, fn) if command else ""
        if not command:
            return "Pick a function of an installed napari plugin."
        if problem:
            return problem
        fixed = f" Kept at their defaults: {', '.join(n for n, _ in fn.fixed)}." if fn.fixed else ""
        inputs = ", ".join(f"{i.name} ({i.kind}{', optional' if i.optional else ''})" for i in fn.inputs)
        return f"{fn.distribution} {fn.version}. Inputs, in this order: {inputs}.{fixed}"

    def _show(self, fn: NapariFunction | None, command: str, values=None, keep_form: bool = False) -> None:
        self._status.setText(self._status_text(fn, command))
        if keep_form:
            return
        self._shown = command
        spec = SimpleNamespace(fields=tuple(fn.params) if fn is not None and fn.available else (),
                               extra_keys=(), series_fields=())
        self._form.set_plugin(spec, values or {})

    def function_of(self, command: str) -> NapariFunction | None:
        """The function behind ``command`` if it is already loaded (never imports)."""
        return self._resolved.get(command) or _CACHE.get(command)

    def is_loading(self, command: str = "") -> bool:
        return self._widgets is None or (command or self._command()) in self._resolving

    def get_values(self) -> dict:
        command = self._command()
        fn = self._resolved.get(command)
        if fn is not None and fn.available and self._shown == command:
            return {"command": command, "kwargs": dict(self._form.values())}
        return {"command": command, "kwargs": dict(self._pending)}

    def set_values(self, values) -> None:
        values = dict(values or {})
        self._want = str(values.get("command") or "")
        self._pending = dict(values.get("kwargs") or {})
        if self._widgets is None:
            return                      # applied when the list of installed plugins arrives
        self._updating = True
        try:
            self._select(self._want)
        finally:
            self._updating = False
        self._load(self._want, self._pending)


__all__ = ["NapariFunctionProcessor", "clear_function_cache", "function_for", "plugin_manager",
           "refresh_installed_plugins"]
