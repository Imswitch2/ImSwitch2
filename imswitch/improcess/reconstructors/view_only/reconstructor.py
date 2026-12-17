"""
View-only reconstructor.

The default fallback for any modality that doesn't need real reconstruction:
STED, FLIM, confocal, widefield, anything where the user just wants to inspect
raw frames with the same data-edit / multi-data / scan-params tooling that
ImProcess already provides.

`process()` does no signal processing — it returns the raw DataObj data or
lazy data handle wrapped as a ProcessingResult so the rest of ImProcess
(ReconstructionView, the save paths, etc.) can handle it uniformly.
"""

import os
from typing import TYPE_CHECKING

import numpy as np
from qtpy import QtWidgets

from imswitch.imcommon.algorithms.spatial_frame import content_digest_uid

from imswitch.improcess.model.core_dims import WHOLE_INPUT
from imswitch.improcess.model.result import ProcessingResult, ViewMode
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.reconstructors.base import Contract, RawInfo, StreamingReconstructor
from imswitch.improcess.model.result_io import save_image_result

if TYPE_CHECKING:
    from imswitch.improcess.model import DataObj


# Default axis labels for trailing dims. Truncated to data.ndim.
_DEFAULT_AXIS_LABELS = ["T", "Z", "C", "Y", "X"]


def _source_attrs(data_obj) -> dict:
    """The source's attributes as a dict, or ``{}`` when it cannot say."""
    try:
        return dict(getattr(data_obj, "attrs", None) or {})
    except Exception:
        return {}


def _grid_key(data_obj, dataset_uid: str) -> str:
    """What tells this array's pixel grid apart from the others of its file.

    A file with one image dataset is its dataset (as it always was, so ROI
    sets saved against it still match). A file with several -- the detectors
    of a multi-detector recording, the points of a lapse -- holds several
    grids, and each dataset is its own: otherwise a camera and a point
    detector of one recording would claim the same pixels.
    """
    from imswitch.improcess.model.DataObj import DataObj

    name = getattr(data_obj, "datasetName", None)
    if not name:
        return dataset_uid
    try:
        names = DataObj.getDatasetNames(getattr(data_obj, "dataPath", None))
    except Exception:
        names = None          # cannot tell: keep the datasets apart, the safe side
    if names is not None and len(names) <= 1:
        return dataset_uid
    return content_digest_uid("data", dataset_uid, str(name))


def _is_file_source(data_obj) -> bool:
    """A recording on disk, not a result handed back as data (whose attrs are
    its recording's, but whose pixels may have been cropped since)."""
    from imswitch.improcess.model.result_source import ResultDataObj

    return bool(getattr(data_obj, "dataPath", None)) and not isinstance(data_obj, ResultDataObj)


def _source_identity(data_obj) -> str | None:
    """A stable identity for the file this result was loaded from, if any.

    Uses the *source*, never the pixels. Sampling content was both unsound and
    expensive: a strided sum collides easily (two acquisitions of the same
    static field, or any two all-zero arrays), and calling ``np.asarray`` on a
    lazily-loaded stack materialises gigabytes purely to compute an id.

    A file path plus its size and mtime identifies the data without reading
    it. When there is no path — data handed over in memory — there is nothing
    trustworthy to derive an identity from, and the caller mints a fresh one
    instead of inventing an equivalence.
    """
    path = getattr(data_obj, "dataPath", None)
    if not path:
        return None
    try:
        stat = os.stat(path)
        return content_digest_uid("data", path, stat.st_size, int(stat.st_mtime))
    except OSError:
        return content_digest_uid("data", path)


class ViewOnlyResult(ProcessingResult):
    """Raw frame stack wrapped as a ProcessingResult."""

    def write_files(self, plan, document) -> None:
        save_image_result(self, plan.primary, plan.fmt, document=document)


class _NoParamsWidget(QtWidgets.QWidget):
    """Trivial empty widget — view-only takes no parameters."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel(
            "View-only: no parameters. Drop a file or load from disk."
        ))
        layout.addStretch()

    def get_values(self) -> dict:
        return {}


class ViewOnlyReconstructor(StreamingReconstructor):
    """
    Pass-through 'reconstructor' that loads the data and exposes it for viewing.

    Used as the standalone-mode default and as the fallback for any dataset
    whose modality has no dedicated plugin.
    """

    name = "View only"
    id = "view-only"

    #: Shows the input as it is: one call with the whole input, never looped.
    core_dims_in = WHOLE_INPUT
    output_kind = "image"
    file_extensions = ["hdf5", "tiff", "tif", "zarr"]
    description = "Display raw frames without any reconstruction"
    is_pass_through = True
    result_role = "inspection"
    supports_session_auto = True
    # Finite Auto may follow completed physical timepoints when Live is off
    # or the source cannot be read safely during acquisition. Each pass-through
    # timepoint can be assembled along the *logical* acquisition T axis.
    supports_progressive_finite = True

    @classmethod
    def contract(cls, info: RawInfo, params: dict) -> Contract:
        """Pass-through can start on one frame even for full scan stacks."""
        return Contract(init_frames=0, chunk_frames=1, params=dict(params or {}))

    @classmethod
    def default_params(cls) -> dict:
        return {}

    @classmethod
    def param_spec(cls) -> tuple:
        return ()

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        return _NoParamsWidget(parent)

    def make_session(self):
        """Create a session that passes raw frames through to the viewer.

        Imported here rather than at module scope because the session needs
        :class:`ViewOnlyResult` from this module -- the same cycle, and the
        same break, as ``SmlmLocalizer.make_session``.
        """
        from .live_session import ViewOnlyLiveSession

        return ViewOnlyLiveSession()

    def make_metadata_dialog(self, parent: QtWidgets.QWidget) -> QtWidgets.QDialog | None:
        return None

    def inspect_source(self, data_obj: "DataObj"):
        """Show how the acquisition was interpreted, without gating on it.

        View-only never refuses data, so it declares no requirements; but it is
        often the first place a user opens an unfamiliar file, which makes it
        the right place to say that the axis names are a guess.
        """
        from imswitch.improcess.reconstructors.base import SourceInspection

        try:
            resolved = data_obj.acquisition_layout
        except Exception as error:
            return SourceInspection(
                source_kind=getattr(data_obj, "sourceKind", "image"),
                issues=tuple(getattr(error, "issues", ())),
                warning=str(error),
            )
        if resolved is None:
            return None
        return SourceInspection(
            source_kind=getattr(data_obj, "sourceKind", "image"),
            metadata={
                "acquisition_layout_source": resolved.source,
                "acquisition_layout_confidence": resolved.confidence,
                "acquisition_payload_kind": resolved.layout.payload_kind,
            },
            issues=tuple(resolved.issues),
        )

    #: Provenance values that mean the layout was inferred rather than read.
    #: The container declared nothing, so its axis names are a rank guess.
    _INFERRED_PROVENANCE = frozenset({"shape-inference", "generic-fallback"})

    #: Canonical storage roles to the names shown on the viewer's sliders.
    _AXIS_DISPLAY_NAMES = {
        "frame": "Frame",
        "detector_y": "Y",
        "detector_x": "X",
        "scan_x": "X",
        "scan_y": "Y",
        "scan_z": "Z",
        "channel": "C",
        "condition": "Condition",
        "time": "T",
    }

    def _axis_labels_for(
        self, data_obj: "DataObj", source_axis_labels, ndim: int
    ) -> list[str]:
        """Name the axes from evidence, falling back to Frame rather than T/C.

        A source that declares its own axes keeps them -- also when its
        acquisition layout is only inferred: an ``axes`` attribute (a saved
        ``Z, Y, X`` volume) is evidence, a shape-inferred layout is not. A
        source that declares nothing used to be labelled from rank alone,
        which called a plain 3D camera stack ``C, Y, X`` -- channel data, on
        no evidence at all.

        A file whose acquisition metadata cannot be resolved still has pixels,
        and this reconstructor's whole promise is that it never refuses data.
        ``getattr`` with a default swallows only ``AttributeError``, so a
        resolution error propagated out of ``process`` and the user got no
        image at all -- for a *naming* decision with a perfectly good fallback.
        ``inspect_source`` reports the failure, so nothing is hidden by
        continuing here.
        """
        try:
            resolved = data_obj.acquisition_layout
        except Exception:
            resolved = None
        layout = getattr(resolved, "layout", None)
        inferred = layout is None or layout.provenance in self._INFERRED_PROVENANCE

        declared = bool(getattr(data_obj, "axis_labels_declared", False))
        if source_axis_labels and len(source_axis_labels) == ndim and (declared or not inferred):
            return list(source_axis_labels)
        if layout is not None and len(layout.storage_axes) == ndim:
            return [
                self._AXIS_DISPLAY_NAMES.get(axis, axis.capitalize())
                for axis in layout.storage_axes
            ]
        if ndim >= 2:
            # Only the trailing two axes are known to be the detector plane.
            leading = ndim - 2
            names = ["Frame"] if leading == 1 else [f"Frame{i}" for i in range(leading)]
            return names + ["Y", "X"]
        return _DEFAULT_AXIS_LABELS[-ndim:]

    def process(
        self, data_obj: "DataObj", params: dict, context=None
    ) -> ViewOnlyResult:
        virtual = (
            getattr(data_obj, "sourceLoaded", False)
            and not getattr(data_obj, "dataLoaded", False)
            and getattr(data_obj, "data_handle", None) is not None
        )
        if virtual:
            data = data_obj.data_handle
            source_axis_labels = data_obj.axis_labels
            source_axis_scales = data_obj.axis_scales
            source_scale_unit = data_obj.scale_unit
            source_attrs = _source_attrs(data_obj)
            axis_labels = self._axis_labels_for(data_obj, source_axis_labels, data.ndim)
        else:
            preloaded = data_obj.dataLoaded
            try:
                data_obj.checkAndLoadData()
                data = np.asarray(data_obj.data)
                source_axis_labels = data_obj.axis_labels
                source_axis_scales = data_obj.axis_scales
                source_scale_unit = data_obj.scale_unit
                # Read before the source is unloaded: asking afterwards would
                # open the file again and leave it open.
                source_attrs = _source_attrs(data_obj)
                axis_labels = self._axis_labels_for(data_obj, source_axis_labels, data.ndim)
            finally:
                if not preloaded:
                    data_obj.checkAndUnloadData()

        ndim = data.ndim
        # Finite Session Auto processes one *physical* timepoint at a time.
        # A T label inside that physical source represents its raw frame axis,
        # not the parent acquisition's elapsed-time axis. Leave the logical T
        # coordinate for the progressive assembler to insert unambiguously.
        per_timepoint = getattr(data_obj, "_improcess_timepoint_scope", None) is not None
        if per_timepoint and "T" in axis_labels:
            axis_labels = ["Frame" if axis == "T" else axis for axis in axis_labels]

        calibrated = bool(source_axis_scales) and len(source_axis_scales) == ndim
        axis_scales = (
            list(source_axis_scales) if calibrated
            # Progressive T assembly requires one scale per axis. If physical
            # calibration is absent, use honest unit-pixel coordinates.
            else ([1.0] * ndim if per_timepoint else None)
        )
        scale_unit = (
            "px" if per_timepoint and not calibrated
            else (source_scale_unit or "px")
        )
        view_modes = [ViewMode("Standard", tuple(range(ndim)))]

        # Loaded data carries no recorded identity. When it came from a file we
        # can identify the *source*, so the same file reopened lines up with an
        # ROI set saved against it. With no path there is nothing sound to
        # derive from, so the ids are minted: two unidentifiable datasets must
        # come out unrelated rather than accidentally equal.
        dataset_uid = _source_identity(data_obj)
        grid_key = None if dataset_uid is None else _grid_key(data_obj, dataset_uid)
        if dataset_uid is None:
            result = ViewOnlyResult(
                name=data_obj.name,
                data=data,
                axis_labels=axis_labels,
                view_modes=view_modes,
                display_levels=None,
                axis_scales=axis_scales,
                scale_unit=scale_unit,
                identity_kind="derived",
            )
        else:
            result = ViewOnlyResult(
                name=data_obj.name,
                data=data,
                axis_labels=axis_labels,
                view_modes=view_modes,
                display_levels=None,
                axis_scales=axis_scales,
                scale_unit=scale_unit,
                dataset_uid=dataset_uid,
                result_uid=content_digest_uid("result", grid_key, tuple(axis_labels)),
                coordinate_space_uid=content_digest_uid("space", grid_key, data.shape[-2:]),
                identity_kind="derived",
            )
        # The recording's attributes travel with the pixels, so a step further
        # down (a reshape, then a deskew) still finds the geometry the file
        # recorded. In memory only; see ProcessingResult.attrs.
        result.attrs = source_attrs
        from imswitch.improcess.model.result_placement import attach_recorded_placement

        if _is_file_source(data_obj):
            attach_recorded_placement(result, source_attrs, label=str(data_obj.name))
        else:
            result.sample_placement_problem = ("data handed over from another result: its recording's "
                                               "placement may not fit these pixels")
        return result
