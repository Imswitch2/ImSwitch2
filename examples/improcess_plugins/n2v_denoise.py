"""Noise2Void denoising — ImProcess drop-in plugin.

Noise2Void (N2V) removes noise from an image *without* a clean reference and
without a second noisy copy: it trains on the noisy data itself. This plugin
uses CAREamics (https://github.com/CAREamics/careamics), the maintained
PyTorch implementation, and offers two processors in this one file:

* **N2V train** trains a model on the selected result, saves it, and outputs
  the denoised input.
* **N2V apply** runs a saved model on the selected result, in tiles for large
  images.

Prerequisite, outside ImProcess: ``pip install careamics`` in the Python
environment that runs ImSwitch2 (it brings PyTorch; for a GPU follow
https://pytorch.org to get a CUDA build). The plugin always registers, so it
shows up in *Load plugin* whether or not CAREamics is installed; running it
without CAREamics says what to install.

Supported data (anything else is refused with a message):

* a 2-D image ``(Y, X)``, or
* a stack ``(N, Y, X)`` whose first axis is time, Z or any other series of
  frames. Every frame is treated as an independent 2-D image (a Z axis is
  *not* treated as a third dimension); the frames of the stack are all used
  as training examples.

Higher-dimensional data (several channels, time and Z together, ...) is
refused: select one channel or one Z plane first, or project the data. Only
single-channel 2-D denoising is offered; 3-D N2V is not.

Models are stored in ``ImSwitchConfig/denoising_models/n2v/<model name>/``
(next to the built-in denoiser's models) as ``model.ckpt`` plus a small
``training.json`` that says what the model was trained on and with which
settings.

When N2V works and when it does not: it assumes the noise of each pixel is
independent of its neighbours (photon shot noise and read noise of a camera
or detector). It cannot tell noise from structure when the noise is
correlated between neighbouring pixels (sCMOS column patterns, line noise of
a point-scanning microscope): the correlated pattern is then kept, or the
output shows a checkerboard. N2V2 reduces the checkerboard but does not cure
correlated noise. The output is a prediction of what the image most likely
looked like, not a measurement: do not quantify intensities from it without
checking against the raw data. Training is only practical on a GPU; on a
CPU it works but is slow.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import logging
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from imswitch.imcommon.model.cancellation import checkpoint
from imswitch.imcommon.model.dirtools import getSystemUserDir
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor

_log = logging.getLogger(__name__)

# --- defaults and limits (each one is a deliberate choice) -----------------

# CAREamics' own default number of passes over the training data.
_DEFAULT_EPOCHS = 30
# A patch of 64 x 64 pixels holds enough structure to learn from and fits any
# GPU; it must be a power of two (the network halves it several times).
_DEFAULT_PATCH_SIZE = 64
# Smallest patch the network can work with (power of two).
_MIN_PATCH_SIZE = 16
# Upper bound offered in the panel; larger patches need a lot of GPU memory.
_MAX_PATCH_SIZE = 1024
# CAREamics' own default: patches processed together per training step.
_DEFAULT_BATCH_SIZE = 16
# N2V2 removes most of the checkerboard artefacts of plain N2V, at no cost.
_DEFAULT_USE_N2V2 = True
# Do not overwrite a trained model by accident.
_DEFAULT_OVERWRITE = False
# Image side length of one tile at apply time; images that fit are run whole.
_DEFAULT_TILE_SIZE = 256
# Smallest tile offered at apply time (must exceed twice the overlap below).
_MIN_TILE_SIZE = 64
# Overlap between neighbouring tiles, in pixels, so seams do not show
# (CAREamics' own default).
_TILE_OVERLAP = 48
# Frames sent to the network per call when applying a model to a stack: keeps
# memory bounded and gives Cancel a place to land between calls.
_FRAMES_PER_PREDICT_CALL = 16
# Number of epochs and batch size limits offered in the panel.
_MAX_EPOCHS = 10000
_MAX_BATCH_SIZE = 1024

_MODEL_SUBFOLDER = "n2v"
_CHECKPOINT_FILE = "model.ckpt"
_TRAINING_INFO_FILE = "training.json"
# Model names become folder names and CAREamics experiment names: letters,
# numbers, underscore, dash, space; no path separators.
_MODEL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\- ]*$")
_INSTALL_HINT = (
    "Noise2Void needs CAREamics, which is not installed in this environment. "
    "Install it into the Python environment that runs ImSwitch2 with "
    "`pip install careamics` (it brings PyTorch; for a GPU install a CUDA "
    "build of PyTorch first, see https://pytorch.org)."
)
_NO_GPU_WARNING = (
    "No GPU found: Noise2Void is training on the CPU, which is slow. A few "
    "epochs of a small image are fine; for real data use a computer with a "
    "CUDA GPU."
)


# --- small helpers ---------------------------------------------------------


def _models_dir() -> Path:
    """Folder holding the saved N2V models (next to the built-in denoiser's)."""
    return Path(getSystemUserDir()) / "ImSwitchConfig" / "denoising_models" / _MODEL_SUBFOLDER


def _installed_models() -> list[str]:
    root = _models_dir()
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if (p / _CHECKPOINT_FILE).is_file())


def _check_model_name(value) -> str:
    name = str(value or "").strip()
    if not _MODEL_NAME_PATTERN.match(name):
        raise ValueError(
            f"Model name {name!r} is not valid: use letters, numbers, spaces, '_' and '-', "
            "starting with a letter or number."
        )
    return name


def _import_careamics():
    """The ``careamics`` module, or a RuntimeError saying what to install."""
    try:
        return importlib.import_module("careamics")
    except ImportError as exc:
        raise RuntimeError(f"{_INSTALL_HINT} (import failed: {exc})") from exc


def _supported(function, kwargs: dict) -> dict:
    """``kwargs`` without the keys ``function`` does not accept.

    CAREamics renamed arguments between releases (and ``create_n2v_configuration``
    became ``create_n2v_config``); passing only what the installed version
    takes keeps one plugin file working across them.
    """
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return kwargs
    return {key: value for key, value in kwargs.items() if key in parameters}


def _device_description() -> tuple[str, bool]:
    """``(description, has_gpu)`` without making torch a hard requirement."""
    try:
        import torch
    except ImportError:
        return "unknown (PyTorch not importable)", False
    if torch.cuda.is_available():
        return f"cuda ({torch.cuda.get_device_name(0)})", True
    mps = getattr(getattr(torch, "backends", None), "mps", None)
    if mps is not None and mps.is_available():
        return "mps", True
    return "cpu", False


def _frame_stack(result: ProcessingResult) -> np.ndarray:
    """The data as float32 ``(Y, X)`` or ``(N, Y, X)``; anything else is refused."""
    data = np.asarray(result.data)
    if data.ndim not in (2, 3):
        raise ValueError(
            f"Noise2Void takes a 2-D image (Y, X) or a stack of frames (N, Y, X), "
            f"but this result has {data.ndim} axes (shape {data.shape}). Select one "
            "channel / one Z plane first, or project the data, so that three or "
            "fewer axes remain."
        )
    labels = list(result.axis_labels or [])[: data.ndim]
    if data.ndim == 3 and labels and labels[0] == "C":
        raise ValueError(
            "The first axis of this stack is channels (C), not frames. Noise2Void here "
            "denoises one channel at a time: select a single channel first."
        )
    if data.shape[-1] < _MIN_PATCH_SIZE or data.shape[-2] < _MIN_PATCH_SIZE:
        raise ValueError(
            f"The image ({data.shape[-2]} x {data.shape[-1]} pixels) is smaller than the "
            f"smallest patch the network handles ({_MIN_PATCH_SIZE} x {_MIN_PATCH_SIZE})."
        )
    return data.astype(np.float32, copy=False)


def _check_patch_size(patch_size: int, stack: np.ndarray) -> int:
    patch = int(patch_size)
    if patch < _MIN_PATCH_SIZE or patch & (patch - 1):
        raise ValueError(
            f"Patch size must be a power of two of at least {_MIN_PATCH_SIZE} "
            f"(16, 32, 64, 128, ...), got {patch}."
        )
    smallest_side = min(stack.shape[-2:])
    if patch > smallest_side:
        raise ValueError(
            f"Patch size {patch} is larger than the image ({stack.shape[-2]} x "
            f"{stack.shape[-1]} pixels). Choose a smaller patch size."
        )
    return patch


def _progress_callback(total_epochs: int):
    """A Lightning callback: one line per epoch, and Cancel lands here.

    Built on demand because the base class comes from Lightning, which is
    only there once CAREamics is. Without Lightning (a stand-in in the tests)
    a plain object with the same hook names is returned.
    """
    base = object
    for module_name in ("lightning.pytorch", "pytorch_lightning"):
        try:
            base = importlib.import_module(module_name).Callback
            break
        except (ImportError, AttributeError):
            continue

    class _EpochReporter(base):
        def on_train_batch_end(self, trainer, pl_module, *args, **kwargs):
            checkpoint()  # Cancel lands within one batch

        def on_train_epoch_end(self, trainer, pl_module, *args, **kwargs):
            checkpoint()
            loss = getattr(trainer, "callback_metrics", {}).get("train_loss")
            text = f"Epoch {int(trainer.current_epoch) + 1} of {total_epochs}"
            if loss is not None:
                text += f", training loss {float(loss):.4g}"
            print(text, flush=True)

    return _EpochReporter()


def _new_careamist(careamics, source, **kwargs):
    """``CAREamist`` from a configuration or from a checkpoint file."""
    cls = careamics.CAREamist
    kwargs = _supported(cls, kwargs)
    if isinstance(source, Path):
        if "checkpoint_path" in inspect.signature(cls).parameters:
            return cls(checkpoint_path=str(source), **kwargs)
        return cls(str(source), **kwargs)  # older releases: ``source``
    return cls(source, **kwargs)


def _prediction_array(prediction, expected_shape) -> np.ndarray:
    """One float32 array shaped like the input from whatever ``predict`` returned."""
    if isinstance(prediction, tuple) and len(prediction) == 2 and isinstance(prediction[0], list):
        prediction = prediction[0]  # newer releases: (predictions, sources)
    if isinstance(prediction, (list, tuple)):
        if len(prediction) != 1:
            raise RuntimeError(f"CAREamics returned {len(prediction)} predictions for one input.")
        prediction = prediction[0]
    array = np.asarray(prediction, dtype=np.float32)
    if array.size != int(np.prod(expected_shape)):
        raise RuntimeError(
            f"CAREamics returned an image of shape {array.shape}, which does not match "
            f"the input {tuple(expected_shape)}."
        )
    return array.reshape(expected_shape)


def _denoise(careamics, checkpoint_path: Path, stack: np.ndarray, tile_size: int) -> np.ndarray:
    """Run the saved model on ``(Y, X)`` or ``(N, Y, X)``; same shape out."""
    careamist = _new_careamist(careamics, Path(checkpoint_path), enable_progress_bar=False)
    height, width = stack.shape[-2:]
    tiled = tile_size and (height > tile_size or width > tile_size)
    if tiled and tile_size <= 2 * _TILE_OVERLAP:
        raise ValueError(
            f"Tile size {tile_size} must be larger than twice the tile overlap "
            f"({_TILE_OVERLAP}); use at least {_MIN_TILE_SIZE} or 0 to run whole images."
        )
    options = {
        "tile_size": (tile_size, tile_size) if tiled else None,
        "tile_overlap": (_TILE_OVERLAP, _TILE_OVERLAP) if tiled else None,
        "data_type": "array",
        "checkpoint": str(checkpoint_path),
    }
    options = _supported(careamist.predict, options)

    if stack.ndim == 2:
        return _prediction_array(
            careamist.predict(stack, axes="YX", **options), stack.shape
        )
    out = np.empty(stack.shape, dtype=np.float32)
    total = stack.shape[0]
    for start in range(0, total, _FRAMES_PER_PREDICT_CALL):
        checkpoint()
        chunk = stack[start : start + _FRAMES_PER_PREDICT_CALL]
        out[start : start + len(chunk)] = _prediction_array(
            careamist.predict(chunk, axes="SYX", **options), chunk.shape
        )
        print(f"Denoised {min(start + len(chunk), total)} of {total} frames", flush=True)
    return out


def _read_training_info(model_dir: Path) -> dict:
    try:
        return json.loads((Path(model_dir) / _TRAINING_INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _describe_training(info: dict) -> str:
    if not info:
        return "no training.json stored with the model"
    return (
        f"trained on '{info.get('trained_on', '?')}' (shape {info.get('input_shape', '?')}) "
        f"for {info.get('epochs', '?')} epochs, patch {info.get('patch_size', '?')}, "
        f"N2V2 {'on' if info.get('use_n2v2') else 'off'}"
    )


# --- result ----------------------------------------------------------------


class N2VResult(ProcessingResult):
    """A Noise2Void prediction, carrying the model that made it."""

    supported_formats = ("tiff", "hdf5")

    def __init__(self, name, data, axis_labels, *, model_name, trained_on="", **kwargs):
        super().__init__(name, data, axis_labels, **kwargs)
        self.model_name = str(model_name)
        self.trained_on = str(trained_on)

    def _extra(self) -> dict:
        return {"n2v_model_name": self.model_name, "n2v_trained_on": self.trained_on}

    def write_files(self, plan, document) -> None:
        if plan.fmt == "tiff":
            from imswitch.improcess.model.result_io import save_image_result

            save_image_result(self, plan.primary, "tiff", extra=self._extra(), document=document)
        elif plan.fmt == "hdf5":
            import h5py

            from imswitch.improcess.model.save_protocol import embed_hdf5

            with h5py.File(str(plan.primary), "w") as f:
                f.create_dataset(
                    "denoised", data=np.asarray(self.data, dtype=np.float32), compression="gzip"
                )
                f.attrs["axis_labels"] = "".join(self.axis_labels)
                f.attrs["axis_scales"] = np.asarray(self.axis_scales, dtype=float)
                f.attrs["scale_unit"] = self.scale_unit
                for key, value in self._extra().items():
                    f.attrs[key] = value
                embed_hdf5(f, document)
        else:
            raise ValueError(f"N2VResult supports TIFF or HDF5, got {plan.fmt!r}")


def _same_grid_result(source: ProcessingResult, data, model_name, trained_on, suffix) -> N2VResult:
    return N2VResult(
        name=f"{source.name}_{suffix}",
        data=data,
        axis_labels=list(source.axis_labels),
        model_name=model_name,
        trained_on=trained_on,
        view_modes=source.view_modes,
        display_levels=source.display_levels,
        axis_scales=source.axis_scales,
        scale_unit=source.scale_unit,
    )


# --- processors ------------------------------------------------------------


class _N2VShared:
    """What both processors share. A mixin, so no id-less Processor gets discovered."""

    category = "Restoration"
    kinds = ("image",)
    output_kind = "image"
    # The prediction sits pixel for pixel on the input, like the built-in Denoise.
    preserves_grid = True

    @property
    def applies_to(self):
        def _gate(result) -> bool:
            # Metadata only: must not read the pixels of a lazy result.
            ndim = getattr(getattr(result, "data", None), "ndim", None)
            return ndim in (2, 3)

        return _gate


class N2VTrainProcessor(_N2VShared, Processor):
    name = "N2V train"
    id = "n2v.train"
    run_label = "Train and denoise"
    # Training is random: two runs on the same data give different models.
    deterministic = False
    default_params_volatile = ()

    @classmethod
    def default_params(cls) -> dict:
        return {
            "model_name": "n2v_model",
            "epochs": _DEFAULT_EPOCHS,
            "patch_size": _DEFAULT_PATCH_SIZE,
            "batch_size": _DEFAULT_BATCH_SIZE,
            "use_n2v2": _DEFAULT_USE_N2V2,
            "overwrite": _DEFAULT_OVERWRITE,
        }

    @classmethod
    def param_spec(cls) -> tuple:
        d = cls.default_params()
        return (
            ParamField(
                "model_name", "text", d["model_name"], label="Model name",
                help="Name to save the trained model under "
                "(ImSwitchConfig/denoising_models/n2v/<name>). Letters, numbers, space, _ and -.",
            ),
            ParamField(
                "epochs", "int", d["epochs"], label="Epochs", min=1, max=_MAX_EPOCHS,
                help="How many times training goes through the data. More epochs take longer.",
            ),
            ParamField(
                "patch_size", "int", d["patch_size"], label="Patch size (px)",
                min=_MIN_PATCH_SIZE, max=_MAX_PATCH_SIZE,
                help="Side of the square pieces cut from the image for training. "
                "A power of two (16, 32, 64, ...) no larger than the image.",
            ),
            ParamField(
                "batch_size", "int", d["batch_size"], label="Batch size", min=1,
                max=_MAX_BATCH_SIZE,
                help="Patches processed together per step. Lower it if the GPU runs out of memory.",
            ),
            ParamField(
                "use_n2v2", "bool", d["use_n2v2"], label="Use N2V2",
                help="The improved version: fewer checkerboard artefacts. Recommended.",
            ),
            ParamField(
                "overwrite", "bool", d["overwrite"], label="Replace an existing model",
                help="Off: refuse to run when a model with this name exists.",
            ),
        )

    def make_param_widget(self, parent):
        from qtpy import QtWidgets

        d = self.default_params()
        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QFormLayout(widget)

        note = QtWidgets.QLabel(
            "Trains on the selected image or stack (each frame used as a separate 2-D image) "
            "and outputs the denoised result. Needs CAREamics; a GPU is strongly advised."
        )
        note.setWordWrap(True)
        layout.addRow(note)

        name_edit = QtWidgets.QLineEdit(d["model_name"])
        name_edit.setToolTip(self._help("model_name"))
        layout.addRow("Model name:", name_edit)

        epochs_spin = QtWidgets.QSpinBox()
        epochs_spin.setRange(1, _MAX_EPOCHS)
        epochs_spin.setValue(d["epochs"])
        epochs_spin.setToolTip(self._help("epochs"))
        layout.addRow("Epochs:", epochs_spin)

        patch_spin = QtWidgets.QSpinBox()
        patch_spin.setRange(_MIN_PATCH_SIZE, _MAX_PATCH_SIZE)
        patch_spin.setValue(d["patch_size"])
        patch_spin.setToolTip(self._help("patch_size"))
        layout.addRow("Patch size (px):", patch_spin)

        batch_spin = QtWidgets.QSpinBox()
        batch_spin.setRange(1, _MAX_BATCH_SIZE)
        batch_spin.setValue(d["batch_size"])
        batch_spin.setToolTip(self._help("batch_size"))
        layout.addRow("Batch size:", batch_spin)

        n2v2_check = QtWidgets.QCheckBox("Use N2V2 (fewer checkerboard artefacts)")
        n2v2_check.setChecked(d["use_n2v2"])
        n2v2_check.setToolTip(self._help("use_n2v2"))
        layout.addRow("", n2v2_check)

        overwrite_check = QtWidgets.QCheckBox("Replace an existing model with this name")
        overwrite_check.setChecked(d["overwrite"])
        overwrite_check.setToolTip(self._help("overwrite"))
        layout.addRow("", overwrite_check)

        widget.get_values = lambda: {
            "model_name": name_edit.text().strip(),
            "epochs": int(epochs_spin.value()),
            "patch_size": int(patch_spin.value()),
            "batch_size": int(batch_spin.value()),
            "use_n2v2": bool(n2v2_check.isChecked()),
            "overwrite": bool(overwrite_check.isChecked()),
        }
        return widget

    @classmethod
    def _help(cls, key: str) -> str:
        return next(f.help for f in cls.param_spec() if f.key == key)

    def apply(self, result, params):
        params = {**self.default_params(), **dict(params or {})}
        model_name = _check_model_name(params["model_name"])
        epochs = int(params["epochs"])
        batch_size = int(params["batch_size"])
        use_n2v2 = bool(params["use_n2v2"])
        if epochs < 1 or batch_size < 1:
            raise ValueError("Epochs and batch size must be at least 1.")

        careamics = _import_careamics()
        stack = _frame_stack(result)
        patch_size = _check_patch_size(params["patch_size"], stack)

        model_dir = _models_dir() / model_name
        if model_dir.exists() and not params["overwrite"]:
            raise ValueError(
                f"A model called '{model_name}' already exists. Pick another name or tick "
                "'Replace an existing model'."
            )

        device, has_gpu = _device_description()
        print(f"Training on: {device}", flush=True)
        if not has_gpu:
            _log.warning(_NO_GPU_WARNING)
            print(f"WARNING: {_NO_GPU_WARNING}", flush=True)

        config_module = importlib.import_module("careamics.config")
        make_config = getattr(config_module, "create_n2v_config", None) or getattr(
            config_module, "create_n2v_configuration"
        )
        config = make_config(
            **_supported(
                make_config,
                {
                    "experiment_name": model_name,
                    "data_type": "array",
                    "axes": "YX" if stack.ndim == 2 else "SYX",
                    "patch_size": [patch_size, patch_size],
                    "batch_size": batch_size,
                    "num_epochs": epochs,
                    "use_n2v2": use_n2v2,
                },
            )
        )

        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="improcess_n2v_") as work:
            careamist = _new_careamist(
                careamics,
                config,
                work_dir=work,
                callbacks=[_progress_callback(epochs)],
                enable_progress_bar=False,
            )
            checkpoint()
            careamist.train(**_supported(careamist.train, {"train_data": stack}))
            checkpoints = sorted(Path(work).rglob("*.ckpt"), key=lambda p: ("last" not in p.stem, p.name))
            if not checkpoints:
                raise RuntimeError("CAREamics finished training but wrote no checkpoint.")
            staging = Path(work) / "model_to_save"
            staging.mkdir()
            shutil.copy2(checkpoints[0], staging / _CHECKPOINT_FILE)
            trained_seconds = time.monotonic() - started
            info = {
                "model_name": model_name,
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "careamics_version": getattr(careamics, "__version__", "unknown"),
                "algorithm": "N2V2" if use_n2v2 else "N2V",
                "epochs": epochs,
                "patch_size": patch_size,
                "batch_size": batch_size,
                "use_n2v2": use_n2v2,
                "device": device,
                "training_seconds": round(trained_seconds, 1),
                "trained_on": str(result.name),
                "input_shape": list(stack.shape),
                "axis_labels": list(result.axis_labels or []),
                "n_training_frames": 1 if stack.ndim == 2 else int(stack.shape[0]),
            }
            (staging / _TRAINING_INFO_FILE).write_text(
                json.dumps(info, indent=2), encoding="utf-8"
            )
            if model_dir.exists():
                shutil.rmtree(model_dir)
            model_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(staging, model_dir)

        print(f"Model saved to {model_dir}", flush=True)
        prediction = _denoise(careamics, model_dir / _CHECKPOINT_FILE, stack, _DEFAULT_TILE_SIZE)
        return _same_grid_result(
            result, prediction, model_name, _describe_training(info), "n2v"
        )


class N2VApplyProcessor(_N2VShared, Processor):
    name = "N2V apply"
    id = "n2v.apply"
    run_label = "Denoise"
    default_params_volatile = ("model_name",)

    @classmethod
    def default_params(cls) -> dict:
        return {"model_name": "", "tile_size": _DEFAULT_TILE_SIZE}

    @classmethod
    def param_spec(cls) -> tuple:
        d = cls.default_params()
        return (
            ParamField(
                "model_name", "text", d["model_name"], label="Model name",
                help="A model saved by 'N2V train' "
                "(ImSwitchConfig/denoising_models/n2v/<name>).",
            ),
            ParamField(
                "tile_size", "int", d["tile_size"], label="Tile size (px)", min=0,
                max=_MAX_PATCH_SIZE * 8,
                help=f"Larger images are denoised in tiles of this side, overlapping by "
                f"{_TILE_OVERLAP} px. 0 runs the whole image at once.",
            ),
        )

    def make_param_widget(self, parent):
        from qtpy import QtWidgets

        d = self.default_params()
        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QFormLayout(widget)

        names = _installed_models()
        combo = QtWidgets.QComboBox()
        combo.setEditable(True)
        combo.addItems(names)
        combo.setEditText(names[0] if names else "")
        combo.setToolTip(self.param_spec()[0].help)
        if not names:
            note = QtWidgets.QLabel(
                f"No saved N2V models in {_models_dir()}. Train one with 'N2V train'."
            )
            note.setWordWrap(True)
            layout.addRow(note)
        layout.addRow("Model name:", combo)

        tile_spin = QtWidgets.QSpinBox()
        tile_spin.setRange(0, _MAX_PATCH_SIZE * 8)
        tile_spin.setSingleStep(_MIN_PATCH_SIZE)
        tile_spin.setValue(d["tile_size"])
        tile_spin.setSpecialValueText("Whole image")
        tile_spin.setToolTip(self.param_spec()[1].help)
        layout.addRow("Tile size (px):", tile_spin)

        widget.get_values = lambda: {
            "model_name": combo.currentText().strip(),
            "tile_size": int(tile_spin.value()),
        }
        return widget

    def apply(self, result, params):
        params = {**self.default_params(), **dict(params or {})}
        name = str(params["model_name"] or "").strip()
        existing = _installed_models()
        if not name:
            raise ValueError(
                "Choose a model name. Saved N2V models: "
                + (", ".join(existing) if existing else "none yet (train one with 'N2V train')")
                + "."
            )
        name = _check_model_name(name)
        tile_size = int(params["tile_size"] or 0)
        if tile_size < 0:
            raise ValueError("Tile size must be 0 (whole image) or positive.")

        careamics = _import_careamics()
        model_dir = _models_dir() / name
        if not (model_dir / _CHECKPOINT_FILE).is_file():
            raise ValueError(
                f"No N2V model called '{name}' in {_models_dir()}. Saved models: "
                + (", ".join(existing) if existing else "none yet (train one with 'N2V train')")
                + "."
            )
        info = _read_training_info(model_dir)
        stack = _frame_stack(result)
        print(f"Using model '{name}': {_describe_training(info)}", flush=True)
        prediction = _denoise(careamics, model_dir / _CHECKPOINT_FILE, stack, tile_size)
        return _same_grid_result(result, prediction, name, _describe_training(info), "n2v")
