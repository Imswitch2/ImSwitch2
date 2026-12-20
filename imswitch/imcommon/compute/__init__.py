"""Where numerical work runs: CPU, or a GPU through PyTorch (CUDA or Apple MPS).

See :mod:`imswitch.imcommon.compute.backend`.
"""

from imswitch.imcommon.compute.backend import (
    DEVICE_CHOICES,
    ENV_VAR,
    GpuUnavailable,
    Target,
    cupy_available,
    cupy_module,
    default_choice,
    describe,
    gpu_device,
    is_device_array,
    release_memory,
    resolve,
    to_host,
    torch_module,
)

__all__ = [
    "DEVICE_CHOICES",
    "ENV_VAR",
    "GpuUnavailable",
    "Target",
    "cupy_available",
    "cupy_module",
    "default_choice",
    "describe",
    "gpu_device",
    "is_device_array",
    "release_memory",
    "resolve",
    "to_host",
    "torch_module",
]
