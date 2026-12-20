"""Where numerical work runs: CPU (NumPy), or a GPU through PyTorch.

A step offers the choice ``auto`` / ``cpu`` / ``gpu`` and calls
:func:`resolve` to learn where to run:

* ``cpu`` runs on the CPU.
* ``gpu`` runs on PyTorch's GPU -- CUDA (NVIDIA) first, then MPS (Apple
  silicon) -- or raises :class:`GpuUnavailable`, which says why.
* ``auto`` follows ``IMSWITCH_COMPUTE_DEVICE`` when that is ``cpu`` or
  ``gpu``, and otherwise takes the GPU when there is a working one.

The returned :class:`Target` says what was chosen and why, in words a
result's provenance can carry.

PyTorch is imported on first use, never at ImSwitch start-up. A GPU must pass
a self-check before it is used for a capability: for ``fft``, a real FFT round
trip on the device must match NumPy (PyTorch's MPS FFT has given wrong round
trips in some releases). A failed check is remembered for the session, and
``auto`` then runs on the CPU and says so.

GPU code runs in float32: Apple's GPU has no float64.

CuPy (CUDA only) stays available to the code that is written for it
(:func:`cupy_module`); new code uses PyTorch, which also runs on a Mac.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np

#: The choices a step offers, in the order a menu shows them.
DEVICE_CHOICES = ("auto", "cpu", "gpu")

#: Environment variable that sets what ``auto`` means: ``cpu`` or ``gpu``
#: (anything else, or unset, lets ``auto`` take a working GPU).
ENV_VAR = "IMSWITCH_COMPUTE_DEVICE"

#: Relative error a device FFT round trip may have against NumPy.
FFT_CHECK_TOLERANCE = 1e-4

_INSTALL_HINT = (
    "install PyTorch with GPU support (pip install \"imswitch2[gpu]\"; on Windows "
    "take the CUDA build from pytorch.org)"
)

_lock = threading.Lock()
_check_lock = threading.Lock()      # each self-check runs once, in one thread
_mps_lock = threading.RLock()       # MPS work runs one thread at a time
_torch: Any = None          # the module, False once its import failed
_torch_error = ""
_cupy: Any = None
_gpu: Any = None            # device string, False when there is none
_checks: dict = {}          # (device, capability) -> (ok, detail)


class GpuUnavailable(RuntimeError):
    """``gpu`` was asked for and cannot be used; the message says why."""


@dataclass(frozen=True)
class Target:
    """Where a step runs. ``device`` is a PyTorch device string, or ``cpu``."""

    choice: str
    device: str
    reason: str

    @property
    def is_gpu(self) -> bool:
        return self.device != "cpu"

    @property
    def label(self) -> str:
        if self.device == "mps":
            return "GPU (Apple MPS)"
        if self.device.startswith("cuda"):
            return f"GPU (CUDA, {_cuda_name()})"
        return "CPU"

    def provenance(self) -> dict:
        """What a result records about where it was computed."""
        record = {"device": self.label, "device_choice": self.choice, "device_reason": self.reason}
        if self.is_gpu:
            torch = torch_module()
            record["torch_version"] = getattr(torch, "__version__", "")
        return record


def _log():
    return logging.getLogger(__name__)


def torch_module():
    """PyTorch, imported on first use; ``None`` without it."""
    global _torch, _torch_error
    with _lock:
        if _torch is None:
            try:
                import torch
            except Exception as error:      # ImportError, or a broken CUDA/DLL install
                _torch, _torch_error = False, f"{type(error).__name__}: {error}"
            else:
                _torch = torch
        return _torch or None


def cupy_module():
    """CuPy for the code written for it (MoNaLISA, SNOUTY); ``None`` without it."""
    global _cupy
    with _lock:
        if _cupy is None:
            try:
                import cupy
            except Exception:
                _cupy = False
            else:
                _cupy = cupy
        return _cupy or None


def cupy_available() -> bool:
    return cupy_module() is not None


def gpu_device():
    """``"cuda"``, ``"mps"`` or ``None``: the GPU PyTorch can use."""
    global _gpu
    if _gpu is None:
        torch = torch_module()
        with _check_lock:
            if _gpu is not None:
                return _gpu or None
            device = False
            if torch is not None:
                try:
                    if torch.cuda.is_available():
                        device = "cuda"
                    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
                        device = "mps"
                except Exception:
                    device = False
            _gpu = device
    return _gpu or None


def default_choice() -> str:
    """What ``auto`` means here: ``cpu``, ``gpu`` or ``auto`` (by availability)."""
    value = str(os.environ.get(ENV_VAR, "")).strip().lower()
    return value if value in ("cpu", "gpu") else "auto"


def resolve(choice: str = "auto", *, needs=("fft",)) -> Target:
    """Where to run for ``choice`` (``auto``/``cpu``/``gpu``).

    ``needs`` names the GPU capabilities the step uses; each must pass its
    self-check on the device. ``gpu`` raises :class:`GpuUnavailable` when the
    GPU cannot be used; ``auto`` then runs on the CPU.
    """
    choice = str(choice or "auto").strip().lower()
    if choice not in DEVICE_CHOICES:
        raise ValueError(f"Unknown device {choice!r}; expected one of {list(DEVICE_CHOICES)}")
    effective = default_choice() if choice == "auto" else choice
    if effective == "cpu":
        reason = "asked for" if choice == "cpu" else f"{ENV_VAR}=cpu"
        return Target(choice, "cpu", reason)

    problem = _gpu_problem(needs)
    if problem is None:
        device = gpu_device()
        reason = "asked for" if choice == "gpu" else ("auto: a GPU is available" if effective == "auto" else f"{ENV_VAR}=gpu")
        return Target(choice, device, reason)
    if choice == "gpu" or effective == "gpu":
        raise GpuUnavailable(f"GPU asked for but not usable: {problem}")
    return Target(choice, "cpu", f"auto: {problem}")


def _gpu_problem(needs) -> str | None:
    torch = torch_module()
    if torch is None:
        detail = f" ({_torch_error})" if _torch_error and "No module named" not in _torch_error else ""
        return f"PyTorch is not installed{detail}; {_INSTALL_HINT}"
    device = gpu_device()
    if device is None:
        return f"PyTorch {torch.__version__} sees no CUDA or MPS GPU; {_INSTALL_HINT}"
    for capability in needs or ():
        ok, detail = _check(device, capability)
        if not ok:
            return detail
    return None


def _check(device: str, capability: str) -> tuple[bool, str]:
    key = (device, capability)
    if key in _checks:
        return _checks[key]
    with _check_lock:
        if key not in _checks:
            check = _CHECKS.get(capability)
            if check is None:
                raise ValueError(f"No self-check for GPU capability {capability!r}")
            try:
                with device_lock(device):
                    _checks[key] = check(torch_module(), device)
            except Exception as error:
                _checks[key] = (False, f"{capability} on {device} failed its self-check: "
                                       f"{type(error).__name__}: {error}")
            if not _checks[key][0]:
                _log().warning(_checks[key][1])
            else:
                _log().info(_checks[key][1])
    return _checks[key]


def register_check(capability: str, check) -> None:
    """Add a self-check: ``check(torch, device) -> (ok, detail)``, run once
    per device before a step that names ``capability`` in ``needs`` uses it.
    A check should run the step's own GPU code on a small input and compare
    it with the CPU's, so a device that computes wrongly (rather than
    failing) is caught."""
    _CHECKS[capability] = check


def self_check(capability: str = "fft"):
    """``(ok, detail)`` of ``capability``'s self-check on the GPU, running it
    if it has not run; ``None`` without a GPU."""
    device = gpu_device()
    return None if device is None else _check(device, capability)


def device_lock(device: str):
    """Context manager around GPU work on ``device``: on MPS one thread at a
    time (PyTorch's MPS backend shares one command queue between threads);
    on CUDA and the CPU it does nothing."""
    return _mps_lock if str(device) == "mps" else contextlib.nullcontext()


def memory_budget(device: str, default: int = 1 << 30) -> int:
    """Bytes a step may plan to use on ``device``: half the free CUDA memory,
    or half of what Metal recommends minus what it holds on MPS (unified
    memory: beyond it the Mac swaps rather than failing); ``default`` when
    the device does not say."""
    torch = torch_module()
    try:
        if str(device).startswith("cuda"):
            free, _total = torch.cuda.mem_get_info()
            return max(1, int(free) // 2)
        if str(device) == "mps":
            recommended = int(torch.mps.recommended_max_memory())
            held = int(torch.mps.driver_allocated_memory())
            return max(1, (recommended - held) // 2)
    except Exception:
        pass
    return int(default)


def _check_fft(torch, device: str) -> tuple[bool, str]:
    """Real 2D FFTs and their inverses on the device, against NumPy: a small
    grid with an odd and an even axis, and a larger one (MPS's FFT error has
    been seen to grow with size)."""
    rng = np.random.default_rng(0)
    error = 0.0
    for shape in ((48, 37), (512, 384)):
        data = rng.random(shape, dtype=np.float32)
        tensor = torch.as_tensor(data, device=device)
        spectrum = torch.fft.rfft2(tensor)
        back = torch.fft.irfft2(spectrum, s=data.shape).cpu().numpy()
        expected = np.fft.rfft2(data.astype(np.float64))
        got = spectrum.cpu().numpy()
        spectrum_error = float(np.max(np.abs(got - expected)) / np.max(np.abs(expected)))
        round_trip_error = float(np.max(np.abs(back - data)) / np.max(np.abs(data)))
        error = max(error, spectrum_error, round_trip_error)
    if error > FFT_CHECK_TOLERANCE:
        return False, (f"PyTorch {torch.__version__}'s FFT on {device} failed its self-check "
                       f"(relative error {error:.2g}); the CPU is used instead")
    return True, f"fft on {device}: relative error {error:.2g}"


_CHECKS = {"fft": _check_fft}


def is_device_array(array) -> bool:
    """True for a PyTorch tensor off the CPU or a CuPy array."""
    module = type(array).__module__.split(".")[0]
    if module == "torch":
        return getattr(getattr(array, "device", None), "type", "cpu") != "cpu"
    return module == "cupy"


def to_host(array) -> np.ndarray:
    """A NumPy array from NumPy, PyTorch (any device) or CuPy data."""
    module = type(array).__module__.split(".")[0]
    if module == "torch":
        return array.detach().cpu().numpy()
    if module == "cupy":
        return array.get()
    return np.asarray(array)


def release_memory() -> None:
    """Hand cached GPU memory back (PyTorch's caches and cuFFT plans, CuPy's
    pools)."""
    torch = _torch or None
    if torch is not None:
        try:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.backends.cuda.cufft_plan_cache.clear()
            mps = getattr(torch, "mps", None)
            if mps is not None and getattr(torch.backends, "mps", None) is not None \
                    and torch.backends.mps.is_available():
                with device_lock("mps"):
                    mps.empty_cache()
        except Exception:
            pass
    cupy = _cupy or None
    if cupy is not None:
        try:
            cupy.get_default_memory_pool().free_all_blocks()
            cupy.get_default_pinned_memory_pool().free_all_blocks()
        except Exception:
            pass


def _cuda_name() -> str:
    torch = torch_module()
    try:
        return torch.cuda.get_device_name(0)
    except Exception:
        return "unknown device"


def describe(*, probe: bool = True) -> str:
    """One line on what ``auto`` uses here, for a status label.

    ``probe=False`` imports nothing (for a panel being built on the GUI
    thread): until PyTorch has been loaded by a run it only says whether it
    is installed.
    """
    if not probe:
        import importlib.util

        if default_choice() == "cpu":
            return f"Auto uses the CPU ({ENV_VAR}=cpu)."
        if _torch is False or (_torch is None and importlib.util.find_spec("torch") is None):
            return f"Auto uses the CPU: PyTorch is not installed; {_INSTALL_HINT}."
        device = _gpu or None
        if _gpu is False:
            return "Auto uses the CPU: PyTorch sees no CUDA or MPS GPU."
        failed = [detail for (where, _), (ok, detail) in list(_checks.items()) if where == device and not ok]
        if failed:
            return f"Auto uses the CPU: {failed[0]}"
        return "Auto uses a GPU if PyTorch finds one that passes its self-check, else the CPU."
    try:
        target = resolve("auto")
    except GpuUnavailable as error:
        return str(error)
    if target.is_gpu:
        return f"Auto uses the {target.label}."
    return f"Auto uses the CPU ({target.reason})."


def _reset_for_tests() -> None:
    """Forget every cached answer (tests only)."""
    global _torch, _torch_error, _cupy, _gpu
    with _lock:
        _torch, _torch_error, _cupy, _gpu = None, "", None, None
        _checks.clear()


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
