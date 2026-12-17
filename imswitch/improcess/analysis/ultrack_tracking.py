"""Tracking with ultrack, run so that it can be stopped and written down.

`ultrack <https://github.com/royerlab/ultrack>`_ links segments over time by
solving an integer linear programme. Three of its habits decide how it is run
here:

* **the solver is chosen silently**: an empty ``solver_name`` means "Gurobi if
  it is installed, else CBC", so the same parameters give different tracks on
  two computers. The solver is therefore always named (:data:`SOLVERS`,
  default CBC) and recorded;
* **it keeps state in a database** in its working folder; reusing one from an
  earlier run changes the result. Every run gets a fresh temporary folder,
  deleted afterwards;
* **the solver cannot be interrupted** from Python, so ultrack runs in a
  child process (spawned, so no Qt or threads are inherited) that Cancel
  terminates.

:func:`effective_config` is the complete configuration a run used -- every
default included, not only what was changed -- because ultrack's defaults are
part of the result and can change between its versions. It is written in
ultrack's own section names (``segmentation``, ``linking``, ``tracking``,
``data``, as in its TOML files). ultrack ignores an unknown top-level key
without a word (it read ``tracking_config`` as nothing at all), so the child
compares the configuration ultrack actually holds with the intended one and
refuses to run on any difference.

Qt-free; ultrack is imported only in the child.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

import numpy as np

__all__ = [
    "DEFAULT_PARAMS",
    "SOLVERS",
    "TrackingCancelled",
    "UltrackOutput",
    "effective_config",
    "track_labels",
    "ultrack_problem",
]

PACKAGE = "ultrack"
INSTALL_HINT = "pip install 'imswitch2[ultrack]'"
SOLVERS = ("CBC", "GUROBI")

#: The parameters ImSwitch exposes, with ultrack 0.8's defaults except where
#: noted, and where each goes in ultrack's configuration.
DEFAULT_PARAMS: dict = {
    "solver": "CBC",              # ultrack: "" (Gurobi if installed, else CBC)
    "min_area": 100,
    "max_area": 1_000_000,
    "min_frontier": 0.0,
    "max_distance": 15.0,
    "max_neighbors": 5,
    "appear_weight": -0.001,
    "disappear_weight": -0.001,
    "division_weight": -0.001,
    "time_limit_s": 600,          # ultrack: 36000
    "solution_gap": 0.001,
}

_WHERE = {
    "min_area": ("segmentation", "min_area"),
    "max_area": ("segmentation", "max_area"),
    "min_frontier": ("segmentation", "min_frontier"),
    "max_distance": ("linking", "max_distance"),
    "max_neighbors": ("linking", "max_neighbors"),
    "appear_weight": ("tracking", "appear_weight"),
    "disappear_weight": ("tracking", "disappear_weight"),
    "division_weight": ("tracking", "division_weight"),
    "time_limit_s": ("tracking", "time_limit"),
    "solution_gap": ("tracking", "solution_gap"),
    "solver": ("tracking", "solver_name"),
}

#: Settings a run never takes from the user: one worker per stage (ultrack's
#: own pools do not mix with ImSwitch's process) and one thread for the
#: solver, so a run on another computer is the same run.
_FIXED = {
    ("segmentation", "n_workers"): 1,
    ("linking", "n_workers"): 1,
    ("data", "n_workers"): 1,
    ("tracking", "n_threads"): 1,
    ("data", "database"): "sqlite",
}


class TrackingCancelled(RuntimeError):
    """The run was stopped; nothing it made is kept."""


@dataclass
class UltrackOutput:
    tracks: np.ndarray                     # (N, 2 + D): track_id, t, (z), y, x
    graph: dict                            # {track_id: [parent track ids]}
    segments: np.ndarray                   # labels relabelled by track id, input shape
    config: dict                           # the effective configuration
    wall_s: float = 0.0
    stages_s: dict = field(default_factory=dict)
    log: str = ""


def ultrack_problem() -> str:
    """Why ultrack cannot run here, or ``""`` when it can."""
    import sys

    if getattr(sys, "frozen", False):
        # A frozen build has no site-packages for ultrack (and its torch), and
        # its child process would start the application again.
        return ("Tracking with ultrack is available in a pip installation of ImSwitch2, "
                f"not in the installer build ({INSTALL_HINT}).")
    # Found, not imported: this runs on the GUI thread, and importing ultrack
    # loads torch and numba (seconds). A broken install shows in the child's error.
    import importlib.util

    try:
        found = importlib.util.find_spec(PACKAGE) is not None
    except (ImportError, ValueError):
        found = False
    if not found:
        return f"Tracking with ultrack needs the optional 'ultrack' package ({INSTALL_HINT})."
    return ""


def effective_config(params: Mapping[str, Any], base: Optional[Mapping[str, Any]] = None,
                     overrides: Optional[Mapping[str, Any]] = None) -> dict:
    """The complete ultrack configuration of a run: ``base`` (ultrack's own
    defaults, ``MainConfig().model_dump(mode="json")``), the exposed
    ``params``, then ``overrides`` (``{"section": {"key": value}}`` for any
    other setting), then the fixed settings, all in ultrack's section names
    (``MainConfig().model_dump(mode="json", by_alias=True)``). Unknown
    sections and keys are refused, so a typo cannot silently do nothing
    (without ``base`` only the exposed params are checked; the child checks
    the rest against ultrack's defaults before it runs)."""
    config = json.loads(json.dumps(dict(base or {})))
    values = {**DEFAULT_PARAMS, **{k: v for k, v in dict(params or {}).items() if k in DEFAULT_PARAMS}}
    if values["solver"] not in SOLVERS:
        raise ValueError(f"solver must be one of {SOLVERS}, got {values['solver']!r}")
    for key, (section, name) in _WHERE.items():
        config.setdefault(section, {})[name] = values[key]
    for section, entries in dict(overrides or {}).items():
        if not isinstance(entries, Mapping) or (base is not None and section not in config):
            raise ValueError(f"unknown ultrack configuration section {section!r}")
        config.setdefault(section, {})
        for name, value in entries.items():
            if base is not None and name not in config[section]:
                raise ValueError(f"unknown ultrack setting {section}.{name}")
            config[section][name] = value
    for (section, name), value in _FIXED.items():
        config.setdefault(section, {})[name] = value
    return config


# --------------------------------------------------------------------------
# the child
# --------------------------------------------------------------------------

def _child(labels_path: str, spec_json: str, workdir: str, out_path: str) -> None:
    """Runs in the spawned child: ultrack on the labels, everything written
    to ``out_path`` (npz) -- or the error, so the parent can say what failed.

    ``spec_json`` holds either the complete ``config`` or the ``params`` and
    ``overrides`` to apply to ultrack's own defaults, which are read here so
    the parent (the GUI process) never imports ultrack and its torch."""
    import contextlib
    import io
    import traceback

    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log):
            from ultrack import MainConfig, to_tracks_layer, track, tracks_to_zarr

            spec = json.loads(spec_json)
            intended = spec.get("config")
            if intended is None:
                intended = effective_config(spec.get("params") or {},
                                            MainConfig().model_dump(mode="json", by_alias=True),
                                            spec.get("overrides"))
            config = MainConfig.model_validate(intended)
            held = config.model_dump(mode="json", by_alias=True)
            differs = [f"{section}.{key}: intended {value!r}, ultrack holds {held.get(section, {}).get(key)!r}"
                       for section, entries in intended.items() for key, value in entries.items()
                       if held.get(section, {}).get(key) != value]
            if differs:
                raise ValueError("ultrack did not take the configuration as given: " + "; ".join(differs))
            config.data_config.working_dir = workdir
            labels = np.load(labels_path, mmap_mode="r")
            stages = {}
            start = time.perf_counter()
            track(config, labels=np.asarray(labels), overwrite=True)
            stages["track"] = time.perf_counter() - start
            start = time.perf_counter()
            frame, graph = to_tracks_layer(config)
            segments = np.asarray(tracks_to_zarr(config, frame))
            stages["export"] = time.perf_counter() - start
        columns = ["track_id", "t", "z", "y", "x"] if "z" in frame.columns else ["track_id", "t", "y", "x"]
        np.savez(out_path, tracks=frame[columns].to_numpy(dtype=np.float64), segments=segments,
                 graph=json.dumps({str(int(k)): [int(p) for p in _parents(v)] for k, v in (graph or {}).items()}),
                 config=json.dumps(intended), stages=json.dumps(stages), log=log.getvalue(), error="")
    except BaseException:  # noqa: BLE001 - reported to the parent
        np.savez(out_path, error=traceback.format_exc(), log=log.getvalue())


def _parents(value) -> list:
    """ultrack 0.8 writes ``{child: parent}``; other versions a list of parents."""
    if isinstance(value, (int, np.integer)):
        return [value]
    return list(value)


def _spawn_executor(target: str, args: tuple, *, poll: Callable[[], None], timeout_s: Optional[float]) -> None:
    """Run ``target`` (``"module:function"``) with ``args`` in a spawned
    process; ``poll`` is called while it runs and may raise to stop it (the
    process is then terminated). A process that outlives ``timeout_s`` is
    terminated too."""
    module, _, name = target.partition(":")
    context = multiprocessing.get_context("spawn")
    process = context.Process(target=_run_dotted, args=(module, name, args), daemon=True)
    process.start()
    started = time.monotonic()
    try:
        while process.is_alive():
            process.join(0.2)
            poll()
            if timeout_s is not None and time.monotonic() - started > timeout_s:
                raise TimeoutError(f"ultrack did not finish within {timeout_s:.0f} s")
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join()


def _run_dotted(module: str, name: str, args: tuple) -> None:
    getattr(importlib.import_module(module), name)(*args)


def track_labels(labels, params: Mapping[str, Any], *, overrides: Optional[Mapping[str, Any]] = None,
                 poll: Callable[[], None] = lambda: None, timeout_s: Optional[float] = None,
                 base_config: Optional[Mapping[str, Any]] = None, executor=None) -> UltrackOutput:
    """Track ``labels`` (T, (Z,) Y, X; 0 = background) with ultrack.

    ``poll`` is called while ultrack runs; when it raises (a cancellation
    checkpoint), the child is terminated and :class:`TrackingCancelled` is
    raised. ``base_config`` defaults to ultrack's own defaults, which the
    child reads (this process never imports ultrack); ``executor`` replaces
    the child process (tests). Label ids must fit in int32 (what ultrack
    takes); larger or negative ids are refused rather than wrapped."""
    labels = np.asarray(labels)
    if labels.ndim not in (3, 4):
        raise ValueError(f"ultrack tracks a time series of 2-D or 3-D labels; got {labels.ndim} axes")
    if labels.shape[0] < 2:
        raise ValueError("ultrack needs at least two time points")
    if not np.issubdtype(labels.dtype, np.integer):
        raise ValueError(f"labels must be integers, got {labels.dtype}")
    if labels.size:
        low, high = int(labels.min()), int(labels.max())
        if low < 0 or high > np.iinfo(np.int32).max:
            raise ValueError(f"label ids must lie in 0..{np.iinfo(np.int32).max} for ultrack; "
                             f"these lie in {low}..{high} (relabel them first)")
    if base_config is not None:
        config = effective_config(params, base_config, overrides)
        spec = {"config": config}
    else:
        # Checked here against ultrack's sections and keys only in the child;
        # the exposed params are validated now (solver, ranges).
        effective_config(params, None, overrides)
        spec = {"config": None, "params": dict(params or {}), "overrides": dict(overrides or {})}
    workdir = tempfile.mkdtemp(prefix="imswitch-ultrack-")
    try:
        labels_path = os.path.join(workdir, "labels.npy")
        out_path = os.path.join(workdir, "out.npz")
        np.save(labels_path, labels.astype(np.int32, copy=False))
        db_dir = os.path.join(workdir, "db")
        os.mkdir(db_dir)
        run = executor or _spawn_executor
        start = time.perf_counter()
        cancelled = []

        def guarded_poll():
            try:
                poll()
            except BaseException:
                cancelled.append(True)
                raise

        try:
            run(f"{__name__}:_child", (labels_path, json.dumps(spec), db_dir, out_path),
                poll=guarded_poll, timeout_s=timeout_s)
        except BaseException as exc:
            if cancelled:
                raise TrackingCancelled("tracking stopped; nothing was kept") from exc
            raise
        wall = time.perf_counter() - start
        if not os.path.exists(out_path):
            raise RuntimeError("ultrack's process ended without a result (it may have run out of memory)")
        with np.load(out_path, allow_pickle=False) as out:
            error = str(out["error"])
            log = str(out["log"])
            if error:
                raise RuntimeError(f"ultrack failed:\n{error.strip().splitlines()[-1]}\n\n{log[-2000:]}")
            graph = {int(k): [int(p) for p in v] for k, v in json.loads(str(out["graph"])).items()}
            held = json.loads(str(out["config"])) if "config" in out.files else spec["config"]
            return UltrackOutput(tracks=np.array(out["tracks"]), graph=graph, segments=np.array(out["segments"]),
                                 config=held, wall_s=wall, stages_s=json.loads(str(out["stages"])), log=log)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
