"""Detector-neutral workflows for time-resolved scan products.

These workflows sit above :class:`TimeResolvedDetectorFacade`, so they can use
the Swabian Time Tagger today and any future time-tagger manager that implements
the same small contract.
"""

from __future__ import annotations

from contextlib import ExitStack
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, TYPE_CHECKING, Optional

import numpy as np
import tifffile as tf

from imswitch.imcontrol.model.timeresolved.io import (
    _metadata_json as _io_metadata_json,
    safe_label,
    save_h5,
    save_npz,
    save_tiffs,
)
from imswitch.imcontrol.model.timeresolved import (
    GateSpec,
    LifetimeFitConfig,
    TimeResolvedScanConfig,
    TimeResolvedScanProducts,
)
from imswitch.imcontrol.model.workflows.paths import (
    default_measurements_root,
    resolve_measurements_root,
)

if TYPE_CHECKING:
    from imswitch.imcontrol.model.workflows.facade import MicroscopeFacade

logger = logging.getLogger(__name__)

DEFAULT_MEASUREMENTS_ROOT = default_measurements_root()
AcquisitionCallable = Callable[[], object]


@dataclass
class TimeResolvedWorkflowParams:
    """Common settings for time-resolved detector workflows."""

    capture_cube: bool = False
    gates: tuple[GateSpec, ...] = ()
    fit: LifetimeFitConfig = field(default_factory=LifetimeFitConfig)
    include_live_products: bool = False
    max_retained_products: int = 1
    timeout_s: float = 60.0
    measurements_root: Optional[Path | str] = field(
        default_factory=lambda: DEFAULT_MEASUREMENTS_ROOT
    )
    save_folder: Optional[Path | str] = None
    measurement_name: str = "time_resolved"
    save_h5: bool = True
    save_npz: bool = False
    save_tiff: bool = True
    #: With several detectors: raise when ANY of them returns no final
    #: products (after saving the others). By default the run raises only
    #: when all of them failed; ``result.errors_by_detector`` names the rest.
    strict: bool = False
    #: A fit configuration for some detectors by name, instead of ``fit``
    #: (the Lifetime panel gives each detector its own method, threshold
    #: and rep rate). Binwidth, t0 and the gates' peak are always the
    #: detector's own.
    fit_by_detector: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.capture_cube = bool(self.capture_cube)
        self.gates = tuple(self.gates or ())
        if self.fit is None:
            self.fit = LifetimeFitConfig()
        self.include_live_products = bool(self.include_live_products)
        self.max_retained_products = max(1, int(self.max_retained_products))
        self.timeout_s = float(self.timeout_s)
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.measurement_name = _safe_label(self.measurement_name or "time_resolved")
        self.save_h5 = bool(self.save_h5)
        self.save_npz = bool(self.save_npz)
        self.save_tiff = bool(self.save_tiff)
        self.strict = bool(self.strict)
        self.fit_by_detector = dict(self.fit_by_detector or {})

    def to_scan_config(self, detector_name: Optional[str] = None) -> TimeResolvedScanConfig:
        """Return the detector-manager config requested by this workflow
        (for ``detector_name``: with its entry of ``fit_by_detector``)."""

        fit = self.fit
        if detector_name is not None:
            fit = self.fit_by_detector.get(detector_name) or fit
        return TimeResolvedScanConfig(
            capture_cube=self.capture_cube,
            gates=self.gates,
            fit=fit,
            include_live_products=self.include_live_products,
            max_retained_products=self.max_retained_products,
        )


@dataclass
class BinnedPhotonArrivalParams(TimeResolvedWorkflowParams):
    """Workflow settings for retaining the full per-pixel TCSPC cube."""

    capture_cube: bool = True
    measurement_name: str = "photon_arrivals"


@dataclass
class GatedSTEDParams(TimeResolvedWorkflowParams):
    """Workflow settings for gated-STED image reconstruction."""

    capture_cube: bool = False
    measurement_name: str = "gated_sted"


@dataclass
class TauSTEDParams(TimeResolvedWorkflowParams):
    """Workflow settings for tau-STED lifetime-image reconstruction."""

    capture_cube: bool = False
    measurement_name: str = "tau_sted"


@dataclass
class TimeResolvedWorkflowResult:
    """Return value for a time-resolved workflow run.

    ``products`` and ``output_paths`` are the first detector's (with several
    detectors and the first one failed: the first that returned products,
    named by ``detector_name``); every detector's are in the ``..._by_detector``
    maps, and a detector without final products (a timeout, an error) is in
    ``errors_by_detector`` instead.
    """

    products: Optional[TimeResolvedScanProducts]
    save_folder: Path
    output_paths: dict[str, Path]
    products_by_detector: dict = field(default_factory=dict)
    output_paths_by_detector: dict = field(default_factory=dict)
    errors_by_detector: dict = field(default_factory=dict)
    run_id: str = ""
    detector_name: Optional[str] = None

    @property
    def invalid_detectors(self) -> list:
        """Detectors whose final frame came back marked invalid (overflows,
        a frame the card never closed): saved, flagged ``frame_valid`` False."""
        return [
            name for name, products in self.products_by_detector.items()
            if not (products.metadata or {}).get("frame_valid", True)
        ]


#: With several detectors the scan's timeout is one deadline for all of
#: them; a detector waited for after it has passed still gets this long.
MIN_FINAL_WAIT_S = 1.0


def time_resolved_detectors_of(facade) -> dict:
    """The facade's time-resolved detectors by name, in order:
    ``facade.time_resolved_detectors`` when set, else ``facade.time_resolved``
    alone (under its name, or ``"time_resolved"``)."""
    detectors = dict(getattr(facade, "time_resolved_detectors", None) or {})
    if detectors:
        return detectors
    detector = getattr(facade, "time_resolved", None)
    if detector is None:
        return {}
    name = getattr(detector, "name", None)
    return {name if isinstance(name, str) and name else "time_resolved": detector}


class TimeResolvedScanWorkflow:
    """Configure the time-resolved detectors, run an optional scan, and save products.

    ``acquisition`` is intentionally just a no-argument callable. Existing scan
    controllers, scripts, or future scan facades can be plugged in by passing a
    lambda without coupling this workflow to one scanner implementation.

    Every time-resolved detector of the facade takes part
    (``facade.time_resolved_detectors``, else ``facade.time_resolved``): each
    is leased and gets its own product session (its own owner token), the
    scan runs ONCE, each detector's final products are collected, every
    session is cleared, and one set of files per detector is written (see
    :func:`save_run_products`). If any detector's session is refused (another
    run owns it) none stays armed and the error names that detector. A
    detector that returns no final products is reported in
    ``result.errors_by_detector``; the run raises only when all of them
    failed, or when any did with ``params.strict``.
    """

    def __init__(
        self,
        facade: MicroscopeFacade,
        params: TimeResolvedWorkflowParams,
        acquisition: Optional[AcquisitionCallable] = None,
    ) -> None:
        self.facade = facade
        self.params = params
        self.acquisition = acquisition

    def run(
        self,
        acquisition: Optional[AcquisitionCallable] = None,
        measurement_name: Optional[str] = None,
    ) -> TimeResolvedWorkflowResult:
        detectors = time_resolved_detectors_of(self.facade)
        if not detectors:
            raise RuntimeError("Time-resolved workflow requires facade.time_resolved")
        single = len(detectors) == 1
        params = self.params
        if measurement_name is not None:
            params = replace(params, measurement_name=measurement_name)
        run_id = uuid.uuid4().hex[:12]

        products_by_detector: dict = {}
        errors_by_detector: dict = {}
        with ExitStack() as leases:
            for detector in detectors.values():
                leaseFactory = getattr(detector, "acquisition_lease", None)
                if callable(leaseFactory):
                    leases.enter_context(leaseFactory())

            # This run owns each detector's product session: a second run
            # that overlaps is refused at configure, before it touches the
            # scan, and its cleanup cannot erase this run's state.
            tokens: dict = {}
            try:
                for name, detector in detectors.items():
                    token = f"{params.measurement_name}-{uuid.uuid4().hex[:8]}"
                    detector.clear()  # an unowned leftover; an owned one stays put
                    try:
                        detector.configure(params.to_scan_config(name), owner=token)
                    except Exception as error:
                        if single:
                            raise
                        # The sessions opened so far are cleared below.
                        raise RuntimeError(
                            f"{name}: its time-resolved product session was refused "
                            f"({error}); no detector stays armed"
                        ) from error
                    tokens[name] = token

                acquire = acquisition or self.acquisition
                if acquire is None:
                    scan = getattr(self.facade, "scan", None)
                    if scan is not None and callable(getattr(scan, "run_once", None)):
                        acquire = lambda: scan.run_once(timeout_s=params.timeout_s)
                if acquire is not None:
                    acquire()

                started = time.monotonic()
                for index, (name, detector) in enumerate(detectors.items()):
                    timeout = params.timeout_s if index == 0 else max(
                        MIN_FINAL_WAIT_S, started + params.timeout_s - time.monotonic())
                    try:
                        products_by_detector[name] = detector.wait_for_final(
                            timeout_s=timeout, owner=tokens[name]
                        )
                    except Exception as error:
                        if single:
                            raise
                        logger.error("%s: no final time-resolved products: %s", name, error)
                        errors_by_detector[name] = error
            finally:
                # Product capture is armed for this run only. Left armed, every
                # later scan would copy products and compute gates, and the
                # Swabian backend would reject any later z/t scan as an
                # unsupported outer axis until something cleared it. One
                # failing clear must not leave the others armed.
                clearErrors = {}
                for name, token in tokens.items():
                    try:
                        detectors[name].clear(owner=token)
                    except Exception as error:
                        logger.error("%s: could not clear its product session: %s", name, error)
                        clearErrors[name] = error
                if clearErrors:
                    first = next(iter(clearErrors.values()))
                    if single:
                        raise first
                    raise RuntimeError(
                        "could not clear the product session of "
                        + ", ".join(f"{name} ({error})" for name, error in clearErrors.items())
                    ) from first

        if not products_by_detector:
            raise RuntimeError(
                "no detector returned its final time-resolved products: "
                + "; ".join(f"{name}: {error!r}" for name, error in errors_by_detector.items())
            ) from next(iter(errors_by_detector.values()), None)

        output_paths_by_detector = self._save_run(
            products_by_detector, params, run_id, list(detectors))
        if errors_by_detector and params.strict:
            raise RuntimeError(
                "strict run: "
                + "; ".join(f"{name}: {error!r}" for name, error in errors_by_detector.items())
                + " (the others were saved: "
                + ", ".join(str(paths.get("h5") or next(iter(paths.values()), ""))
                            for paths in output_paths_by_detector.values())
                + ")"
            ) from next(iter(errors_by_detector.values()))
        first = next(iter(products_by_detector))
        return TimeResolvedWorkflowResult(
            products=products_by_detector[first],
            save_folder=self._resolve_save_folder(params),
            output_paths=output_paths_by_detector.get(first, {}),
            products_by_detector=products_by_detector,
            output_paths_by_detector=output_paths_by_detector,
            errors_by_detector=errors_by_detector,
            run_id=run_id,
            detector_name=first,
        )

    def _save_run(self, products_by_detector, params, run_id, detector_names):
        return save_run_products(products_by_detector, params, run_id=run_id,
                                 detector_names=detector_names)

    def _save(
        self,
        products: TimeResolvedScanProducts,
        params: TimeResolvedWorkflowParams,
    ) -> dict[str, Path]:
        return save_products(products, params)

    @staticmethod
    def _resolve_save_folder(params: TimeResolvedWorkflowParams) -> Path:
        return resolve_save_folder(params)


def resolve_save_folder(params: TimeResolvedWorkflowParams) -> Path:
    """``params.save_folder``, else today's folder under the measurements root."""
    if params.save_folder is not None:
        return Path(params.save_folder)
    root = resolve_measurements_root(params.measurements_root)
    return root / time.strftime("%Y_%m_%d")


def save_products(
    products: TimeResolvedScanProducts,
    params: TimeResolvedWorkflowParams,
) -> dict[str, Path]:
    """Write the products the way a workflow run does (HDF5, NPZ, TIFFs as
    ``params`` select), so the Lifetime widget's Save and a script produce
    identical files. Returns ``{kind: path}``."""
    if not (params.save_h5 or params.save_npz or params.save_tiff):
        return {}
    stamp = time.strftime("%H%M%S")
    return _write_products(products, params, resolve_save_folder(params),
                           f"{params.measurement_name}_{stamp}")


def run_file_prefix(measurement_name: str, detector_name: Optional[str], stamp: str) -> str:
    """``<measurement>_<HHMMSS>`` for a run of one detector, and
    ``<measurement>_<detector>_<HHMMSS>`` for each detector of a run of
    several."""
    if detector_name is None:
        return f"{measurement_name}_{stamp}"
    return f"{measurement_name}_{_safe_label(detector_name)}_{stamp}"


def save_run_products(
    products_by_detector: dict,
    params: TimeResolvedWorkflowParams,
    *,
    run_id: Optional[str] = None,
    detector_names: Optional[list] = None,
    name_by_detector: Optional[bool] = None,
) -> dict:
    """Write one set of files per detector of one run; returns
    ``{detector: {kind: path}}``.

    With one detector the files are named as :func:`save_products` names
    them (``<measurement>_<HHMMSS>.h5``); with several each carries its
    detector's name (``<measurement>_<detector>_<HHMMSS>.h5``), all with the
    same time stamp. Every file's metadata gets ``run``: the common
    ``run_id``, this file's ``detector``, all ``detectors`` of the run (those
    that failed too) and the loadable sibling ``files`` by detector, so
    :func:`~imswitch.imcontrol.model.timeresolved.io.load_run` finds the set
    again. ``detector_names`` is every detector of the run (default: those
    in ``products_by_detector``); ``name_by_detector`` forces (or suppresses)
    the detector in the file names, which by default follows their number.
    """
    if not (params.save_h5 or params.save_npz or params.save_tiff):
        return {name: {} for name in products_by_detector}
    names = list(detector_names or products_by_detector)
    run_id = run_id or uuid.uuid4().hex[:12]
    folder = resolve_save_folder(params)
    stamp = time.strftime("%H%M%S")
    if name_by_detector is None:
        name_by_detector = len(names) > 1
    prefixes = {
        name: run_file_prefix(params.measurement_name, name if name_by_detector else None, stamp)
        for name in products_by_detector
    }
    loadable = ".h5" if params.save_h5 else ".npz" if params.save_npz else None
    files = ({name: prefix + loadable for name, prefix in prefixes.items()}
             if loadable else {})
    written = {}
    for name, products in products_by_detector.items():
        metadata = dict(products.metadata or {})
        metadata["run"] = {
            "run_id": run_id,
            "detector": name,
            "detectors": names,
            "files": files,
        }
        written[name] = _write_products(replace(products, metadata=metadata), params,
                                        folder, prefixes[name])
    return written


def _write_products(products, params, folder: Path, prefix: str) -> dict[str, Path]:
    output_paths: dict[str, Path] = {}
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if params.save_h5:
        output_paths["h5"] = save_h5(
            products,
            folder / f"{prefix}.h5",
            workflow_name=params.measurement_name,
            gates=params.gates,
        )
    if params.save_npz:
        output_paths["npz"] = save_npz(products, folder / f"{prefix}.npz")
    if params.save_tiff:
        output_paths.update(save_tiffs(products, folder, prefix))
    return output_paths


class BinnedPhotonArrivalWorkflow(TimeResolvedScanWorkflow):
    """Opt-in workflow that stores binned photon arrival times per pixel."""

    def __init__(
        self,
        facade: MicroscopeFacade,
        params: Optional[BinnedPhotonArrivalParams] = None,
        acquisition: Optional[AcquisitionCallable] = None,
    ) -> None:
        params = params or BinnedPhotonArrivalParams()
        if not params.capture_cube:
            params = replace(params, capture_cube=True)
        super().__init__(facade, params, acquisition)

    def run(
        self,
        acquisition: Optional[AcquisitionCallable] = None,
        measurement_name: Optional[str] = None,
    ) -> TimeResolvedWorkflowResult:
        result = super().run(acquisition=acquisition, measurement_name=measurement_name)
        missing = [name for name, products in result.products_by_detector.items()
                   if products.cube_counts is None]
        if missing:
            raise RuntimeError(
                "Binned photon-arrival workflow did not receive cube_counts"
                + ("" if len(result.products_by_detector) == 1 else f" from {', '.join(missing)}")
                + ". Check that the detector supports binned cubes and capture_cube=True."
            )
        return result


class GatedSTEDWorkflow(TimeResolvedScanWorkflow):
    """Workflow for software time-gated STED image products."""

    def __init__(
        self,
        facade: MicroscopeFacade,
        params: GatedSTEDParams,
        acquisition: Optional[AcquisitionCallable] = None,
    ) -> None:
        super().__init__(facade, params, acquisition)

    def run(
        self,
        acquisition: Optional[AcquisitionCallable] = None,
        measurement_name: Optional[str] = None,
    ) -> TimeResolvedWorkflowResult:
        if not self.params.gates:
            raise ValueError("GatedSTEDWorkflow requires at least one GateSpec")
        result = super().run(acquisition=acquisition, measurement_name=measurement_name)
        several = len(result.products_by_detector) > 1
        missing = [
            (f"{name}: {gate.name}" if several else gate.name)
            for name, products in result.products_by_detector.items()
            for gate in self.params.gates if gate.name not in products.gate_images
        ]
        if missing:
            raise RuntimeError("Missing gated-STED images: " + ", ".join(missing))
        return result


class TauSTEDWorkflow(TimeResolvedScanWorkflow):
    """Workflow for tau-STED lifetime products from a time-resolved detector."""

    def __init__(
        self,
        facade: MicroscopeFacade,
        params: Optional[TauSTEDParams] = None,
        acquisition: Optional[AcquisitionCallable] = None,
    ) -> None:
        super().__init__(facade, params or TauSTEDParams(), acquisition)

    def run(
        self,
        acquisition: Optional[AcquisitionCallable] = None,
        measurement_name: Optional[str] = None,
    ) -> TimeResolvedWorkflowResult:
        result = super().run(acquisition=acquisition, measurement_name=measurement_name)
        missing = [name for name, products in result.products_by_detector.items()
                   if products.lifetime_ns is None]
        if missing:
            raise RuntimeError(
                "TauSTEDWorkflow did not receive a lifetime_ns image"
                + ("" if len(result.products_by_detector) == 1 else f" from {', '.join(missing)}"))
        return result


# The writers live in timeresolved.io (shared with the Lifetime widget);
# the old private names stay importable.
_save_h5 = save_h5
_save_npz = save_npz
_save_tiffs = save_tiffs
_metadata_json = _io_metadata_json
_safe_label = safe_label
