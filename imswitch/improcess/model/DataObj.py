import os

import h5py
import numpy as np
import tifffile as tiff
import zarr
import time

from imswitch.imcommon.model import initLogger, memory_limits
from imswitch.improcess.model.dataset_sources import TILING_MANIFEST_SPEC, resolve_dataset_source
from imswitch.improcess.model.lapse_source import TIME_LAPSE_SOURCE_KIND
from imswitch.improcess.model.acquisition_layout_resolver import (
    ResolvedAcquisitionLayout,
    adapt_tiling_manifest,
    persist_layout_override,
    resolve_acquisition_layout,
)
from imswitch.improcess.model.hdf5_access import open_raw_hdf5
from imswitch.improcess.model.image_sources import (
    axis_scales_from_element_size,
    default_axis_labels,
    dataset_names,
    flatten_metadata_attrs,
    is_array_node,
    is_structured_detector_group,
    is_zarr_array as _is_zarr_array,
    is_zarr_group as _is_zarr_group,
    resolve_image,
)
from imswitch.improcess.model.plane_navigation import (
    plane_axes,
    extract_plane,
    iter_planes,
    mean_plane,
    plane_count,
)
from imswitch.improcess.model.virtual_image import virtual_source_from_resolved_image


#: Planes the Data panel's mean preview averages at most.
MEAN_PREVIEW_MAX_PLANES = 256

#: Working set automatic work may spend: the mean preview computed on load, and
#: the notice before a dataset larger than this is materialised. The literal
#: is the default -- 1 GiB, the same as ``MemoryOptions`` -- and
#: ``memory.processingWorkingSetMB`` in ``imcontrol_options.json`` overrides it
#: per machine.
_PROCESSING_WORKING_SET_BYTES = 1024 * 1024 * 1024
#: What ``getMeanData`` allocates per pixel of one plane besides the input
#: plane it holds: a float64 accumulator (divided in place) and the float32
#: result. The input plane's own bytes are added per its dtype.
_MEAN_PREVIEW_BYTES_PER_PIXEL = 8 + 4


def _processing_working_set_bytes() -> int:
    return memory_limits.effectiveBytes(
        'processingWorkingSetBytes', _PROCESSING_WORKING_SET_BYTES
    )


class DataObj:
    def __init__(self, name, datasetName, *, path=None, file=None):
        self.__logger = initLogger(self, instanceName=f'{name}/{datasetName}')

        self.name = name
        raw_path = path or (name if isinstance(name, str) and os.path.exists(name) else None)
        if raw_path is not None:
            try:
                self.dataPath = str(resolve_dataset_source(raw_path).path)
            except Exception:
                self.dataPath = raw_path
        else:
            self.dataPath = None
        self.darkFrame = None
        self._meanData = None
        self._file = file
        # Handles supplied by callers (notably memory recordings) are shared
        # resources.  Path-opened files belong to this DataObj and may be
        # closed as soon as fully materialized pixels no longer need them.
        self._ownsFileHandle = file is None
        self._data = None
        self._dataSource = None
        self._datasetName = datasetName
        self._attrs = None
        self._resolvedImage = None
        self._axis_labels = None
        self._axis_labels_declared = False
        self._axis_scales = None
        self._scale_unit = None
        self._source_info = None
        self._recordingLifecycle = None
        self._recordingLifecycleReady = False
        self._acquisitionLayoutResolution = None
        self._acquisitionLayoutOverride = None
        self.sourceKind = "image"
        self.sourceMetadata = None
        self.sourceSummary = None
        self.sourceFingerprint = None
        self._metadataSourceReady = False
        self.__logger = initLogger(self, tryInheritParent=False)

    @classmethod
    def fromMetadataSource(
        cls, name, path, sourceKind, sourceMetadata, originalPath=None
    ):
        """Create a routing-ready source without opening an image container.

        ``originalPath`` is what the user actually selected, which is not
        always ``path``: opening any file inside a tiling run resolves to that
        run's manifest. Keeping it means a later choice of a reconstructor that
        wants the file itself can still be honoured, instead of the inferred
        source kind becoming permanent.
        """
        obj = cls(name, sourceKind)
        obj.dataPath = str(path)
        obj.sourceOriginalPath = str(
            path if originalPath is None else originalPath
        )
        obj.sourceKind = str(sourceKind)
        obj.sourceMetadata = sourceMetadata
        obj._attrs = {}
        obj._source_info = {
            "dataset_name": None,
            "dataset_path": str(path),
            "source_format": str(sourceKind),
        }
        obj._metadataSourceReady = True
        return obj

    @property
    def data(self):
        if self.sourceKind != "image":
            return None
        if self._data is not None:
            return self._data

        source = self.data_source
        if source is None:
            return None
        self._data = source.array.asarray()
        self._detachMaterializedSource()
        return self._data

    @property
    def data_source(self):
        if self.sourceKind != "image":
            return None
        if self._dataSource is None:
            self.checkAndOpenData()
        return self._dataSource

    @property
    def data_handle(self):
        if self._data is not None:
            return self._data
        source = self.data_source
        return source.array if source is not None else None

    @property
    def attrs(self):
        if self.sourceKind != "image":
            return self._attrs or {}
        if self._attrs is not None:
            return self._attrs

        if self._data is None and self._file is None and self.dataPath is not None:
            try:
                self.checkAndOpenData()
            except Exception:
                return self._attrs

        if isinstance(self._file, h5py.File):
            attrs = dict(self._file.attrs)
            attrs.update(self._resolveImage().attrs)
            self._attrs = attrs
        if _is_zarr_group(self._file):
            attrs = dict(self._file.attrs)
            attrs.update(self._resolveImage().attrs)
            self._attrs = attrs
        if isinstance(self._file, tiff.TiffFile):
            self._attrs = dict(self._resolveImage().attrs)
        return self._attrs

    @property
    def axis_labels(self):
        self._ensureMetadata()
        return self._axis_labels

    @property
    def axis_labels_declared(self) -> bool:
        """Whether the file names its axes (an ``axes`` attribute, OME/NGFF
        axes, a known writer's layout), rather than the labels being a
        default guessed from the array's rank."""
        self._ensureMetadata()
        return self._axis_labels_declared

    @property
    def axis_scales(self):
        self._ensureMetadata()
        return self._axis_scales

    @property
    def scale_unit(self):
        self._ensureMetadata()
        return self._scale_unit

    @property
    def source_info(self):
        self._ensureMetadata()
        return self._source_info

    @property
    def acquisition_layout(self) -> ResolvedAcquisitionLayout:
        """Resolve acquisition semantics without materializing image pixels."""
        if self._acquisitionLayoutResolution is not None:
            return self._acquisitionLayoutResolution
        if self.sourceKind == TIME_LAPSE_SOURCE_KIND:
            # Every point of a lapse records the same layout, apart from which
            # point it is; the one the user opened speaks for the lapse.
            index = self.sourceMetadata
            self._acquisitionLayoutResolution = resolve_acquisition_layout(
                dict(index.anchor_attrs),
                shape=tuple(index.anchor_shape),
                detector=str(index.anchor_detector),
                source_path=str(index.anchor.path),
                dataset_path=index.anchor.dataset,
            )
            return self._acquisitionLayoutResolution
        if self.sourceKind != "image":
            self._acquisitionLayoutResolution = adapt_tiling_manifest(
                self.sourceMetadata,
            )
            return self._acquisitionLayoutResolution

        if self._data is None and self._file is None and self.dataPath is not None:
            self.checkAndOpenData()
        image = self._resolveImage() if self._file is not None else None
        if image is not None:
            attrs = image.attrs
            shape = image.array.shape
            detector = (
                attrs.get("recording:detector_name")
                or attrs.get("detector_name")
                or self._datasetName
                or "unknown"
            )
            axis_labels = image.axis_labels
            dataset_path = image.array_path
            explicit_axes = any(
                key in attrs
                for key in ("ngff:axes", "tiff:axes", "axes", "_ARRAY_DIMENSIONS")
            )
        else:
            attrs = self._attrs or {}
            shape = np.shape(self._data)
            detector = (
                attrs.get("recording:detector_name")
                or attrs.get("detector_name")
                or self._datasetName
                or "unknown"
            )
            axis_labels = self._axis_labels
            dataset_path = (self._source_info or {}).get("dataset_path")
            explicit_axes = any(
                key in attrs
                for key in ("ngff:axes", "tiff:axes", "axes", "_ARRAY_DIMENSIONS")
            )

        # Remember what resolution was keyed on, so a persisted override can
        # be written against the same identity it will be read back with.
        self._acquisitionLayoutDetector = str(detector)
        self._acquisitionLayoutResolution = resolve_acquisition_layout(
            attrs,
            shape=shape,
            detector=str(detector),
            axis_labels=axis_labels,
            axis_metadata_explicit=explicit_axes,
            user_override=self._acquisitionLayoutOverride,
            source_path=self.dataPath,
            dataset_path=dataset_path,
            fingerprint=self.sourceFingerprint,
        )
        return self._acquisitionLayoutResolution

    @property
    def recording_lifecycle(self):
        if self.sourceKind != "image":
            return None
        if self._recordingLifecycleReady:
            return self._recordingLifecycle
        if self._data is None and self._file is None and self.dataPath is not None:
            self.checkAndOpenData()
        if self._file is None:
            return None
        lifecycle = self._resolveImage().recording_lifecycle
        self._recordingLifecycle = lifecycle
        self._recordingLifecycleReady = True
        return lifecycle

    def setAcquisitionLayoutOverride(self, layout, *, persist: bool = False) -> None:
        """Apply a validated user choice, optionally in a fingerprinted sidecar."""
        self._acquisitionLayoutOverride = layout
        self._acquisitionLayoutResolution = None
        resolved = self.acquisition_layout
        if not persist:
            return
        if self.dataPath is None:
            raise ValueError("Cannot persist a layout override without a source path")
        # The identity the *resolver* will use when it reads the sidecar back,
        # not the one the layout happens to declare. They differ whenever the
        # container names its data something else -- a TIFF series is
        # ``Image0`` while the layout says ``Camera`` -- and the override was
        # then rejected as targeting a different detector the moment the file
        # was reopened, silently restoring the metadata it was written to
        # correct.
        persist_layout_override(
            self.dataPath,
            resolved.layout,
            detector=self._resolutionDetectorName(resolved),
            dataset_path=(self._source_info or {}).get("dataset_path"),
            fingerprint=self.sourceFingerprint,
        )

    def _resolutionDetectorName(self, resolved) -> str:
        """The detector name resolution is keyed on for this source."""
        name = self.__dict__.get("_acquisitionLayoutDetector")
        if name:
            return str(name)
        return str(getattr(resolved.layout, "detector", "") or "unknown")

    @property
    def dataLoaded(self):
        return self._data is not None

    @property
    def dataMaterialized(self):
        return self._data is not None

    @property
    def sourceLoaded(self):
        return self._dataSource is not None

    @property
    def sourceReady(self):
        """Whether this object is ready to be routed to source consumers."""
        if self.sourceKind != "image":
            return self._metadataSourceReady
        return self.dataLoaded or self.sourceLoaded

    @property
    def datasetName(self):
        return self._datasetName

    @property
    def numFrames(self):
        """Number of 2D planes available for display.

        This is ``shape[0]`` for the usual ``(frames, Y, X)`` stack, but it is
        the *product* of every non-``(Y, X)`` axis in general: a 4D dataset has
        to expose all of its planes on the one frame slider, and a plain 2D
        image has exactly one plane rather than one "frame" per pixel row.
        """
        if self.sourceKind != "image":
            return None
        if self._data is not None:
            shape = np.shape(self._data)
        else:
            source = self.data_source
            shape = source.array.shape if source is not None else ()
        if not shape:
            return None
        return plane_count(shape, self.axis_labels)

    def checkAndLoadData(self):
        if self.sourceKind != "image":
            return
        if not self.dataLoaded:
            try:
                self.checkAndOpenData()
                # Said before it starts, not after: a dataset larger than the
                # working set is about to be decoded whole, and the operator
                # who did not mean that has a lazy alternative to know about.
                notice = self.materializationNotice()
                if notice:
                    self.__logger.warning(notice)
                if self.data is not None:
                    self.__logger.debug('Data loaded')
            except Exception:
                self.__logger.exception(
                    f"Failed to load data source {self.dataPath or self.name}"
                )
                # Error-path cleanup only. Successful loaded objects keep the
                # existing lifecycle for now so the separate handle-lifetime
                # issue remains reproducible.
                self.checkAndUnloadData()
                raise

    # --- what loading and previewing would cost --------------------------

    def decodedBytes(self):
        """Bytes the selected dataset occupies once decoded, or None if unknown.

        Read from the source's shape and dtype without materialising anything:
        a compressed HDF5 well under a gigabyte on disk can decode to many, a
        Zarr source is a directory, and one file can hold several datasets of
        which only this one is being opened.
        """
        if self.sourceKind != "image":
            return None
        if self._data is not None:
            return int(getattr(self._data, 'nbytes', 0))
        source = self.data_source
        array = getattr(source, 'array', None)
        if array is None:
            return None
        try:
            shape = tuple(int(size) for size in array.shape)
            itemsize = int(np.dtype(array.dtype).itemsize)
        except Exception:
            return None
        return int(np.prod(shape, dtype=np.int64)) * itemsize

    def sourceHasLazyPath(self):
        """Whether the open source serves planes without reading the whole.

        A TIFF series without zarr support answers False: its virtual array
        serves every plane by a whole-series read, so opening it "virtually"
        bounds nothing.
        """
        array = getattr(self._dataSource, 'array', None)
        return bool(getattr(array, 'supports_lazy_indexing', False))

    def materializationNotice(self):
        """Why loading this dataset whole is worth saying first, or None.

        None when the data is already in memory, its size is unknown, or it
        fits the processing working set. The notice names the size, the
        setting and whether a lazy path exists for this source.
        """
        if self._data is not None:
            return None
        nbytes = self.decodedBytes()
        if nbytes is None:
            return None
        budget = _processing_working_set_bytes()
        if nbytes <= budget:
            return None
        if self.sourceHasLazyPath():
            alternative = 'this source can be opened lazily instead (Open virtual)'
        else:
            alternative = 'this source has no lazy path, so opening it means decoding it whole'
        return (
            f'Materialising {memory_limits.describeBytes(nbytes)} for '
            f'{self.name}/{self.datasetName}, above the '
            f'{memory_limits.describeBytes(budget)} processing working set '
            f'({memory_limits.settingRef("processingWorkingSetBytes")}); '
            f'{alternative}.'
        )

    def meanPreviewBytes(self):
        """What ``getMeanData`` allocates at its peak, or None if unknown.

        Per pixel of one plane: the float64 accumulator, the float32 result
        and the input plane in its own dtype. The preview is bounded in plane
        count already (``MEAN_PREVIEW_MAX_PLANES``); this is its in-plane
        cost, which that bound says nothing about.

        A source without a lazy path is charged the whole decoded dataset on
        top: its "plane" read decodes the entire series (see
        :meth:`sourceHasLazyPath`), so the preview loop does that once per
        sampled plane, and the reader's capability, not the plane's size, is
        what decides whether it is affordable.
        """
        if self.sourceKind != "image":
            return None
        if self._data is not None:
            array = self._data
        else:
            array = self.data_handle
            if array is None:
                return None
        try:
            shape = tuple(int(size) for size in array.shape)
            itemsize = int(np.dtype(array.dtype).itemsize)
        except Exception:
            return None
        if len(shape) < 2:
            return None
        plane = plane_axes(shape, self.axis_labels)
        if plane is None:
            return None
        planeBytes = int(shape[plane[0]]) * int(shape[plane[1]]) * (
            _MEAN_PREVIEW_BYTES_PER_PIXEL + itemsize
        )
        if self._data is None and not self.sourceHasLazyPath():
            decoded = self.decodedBytes()
            if decoded is not None:
                planeBytes += decoded
        return planeBytes

    def meanPreviewNotice(self):
        """Why computing the mean preview is worth saying first, or None."""
        nbytes = self.meanPreviewBytes()
        if nbytes is None:
            return None
        budget = _processing_working_set_bytes()
        if nbytes <= budget:
            return None
        if self._data is None and not self.sourceHasLazyPath():
            how = (
                f'needs {memory_limits.describeBytes(nbytes)}: this source has '
                f'no lazy path, so every plane read decodes the whole series'
            )
        else:
            how = f'needs {memory_limits.describeBytes(nbytes)} for one plane'
        return (
            f'The mean preview of {self.name}/{self.datasetName} {how}, above the '
            f'{memory_limits.describeBytes(budget)} processing working set '
            f'({memory_limits.settingRef("processingWorkingSetBytes")}).'
        )

    def planeReadIsBounded(self):
        """Whether reading one plane costs one plane.

        True for data in memory and for sources with a lazy path; False for
        a virtual source whose plane read decodes the whole series, where
        showing even the first plane costs as much as loading everything.
        """
        return self._data is not None or self.sourceHasLazyPath()

    def checkAndOpenData(self):
        if self.sourceKind != "image":
            return
        if self._dataSource is not None:
            return
        if self._file is None:
            if self.dataPath is None:
                return
            self._file, self._datasetName = DataObj._open(self.dataPath, self._datasetName)
        self._resolveImage()

    def checkAndLoadDarkFrame(self):
        pass

    def checkAndUnloadData(self):
        self._releaseBackingSource()
        # A tiling index is a metadata-only catalog source: there are no
        # image pixels to unload. Preserve the manifest snapshot so switching
        # Current data does not invalidate this Loaded row or its provenance.
        if self.sourceKind == TILING_MANIFEST_SPEC.id:
            return
        self._data = None
        self._attrs = None
        self._axis_labels = None
        self._axis_scales = None
        self._scale_unit = None
        self._source_info = None
        self._recordingLifecycle = None
        self._recordingLifecycleReady = False
        self._acquisitionLayoutResolution = None
        self._meanData = None
        if self.sourceKind != "image":
            self._metadataSourceReady = False

    def getMeanData(self):
        """Mean 2D plane, averaged over every navigation axis.

        A lazy handle is accumulated one plane at a time so a dataset larger
        than memory can still be summarised.
        """
        if self.sourceKind != "image":
            return None
        if self._meanData is None:
            labels = self.axis_labels
            handle = self.data_handle
            if handle is not None and handle.ndim > 0 and not self.dataMaterialized:
                frame_count = plane_count(handle.shape, labels)
                if frame_count > 0:
                    # A display preview, so bounded like every other display
                    # reduction: at most MEAN_PREVIEW_MAX_PLANES planes, taken
                    # at an even stride. Reading every plane of a 60 000-frame
                    # recording on the GUI thread froze the window for the
                    # duration, for a preview.
                    stride = max(1, -(-frame_count // MEAN_PREVIEW_MAX_PLANES))
                    indices = range(0, frame_count, stride)
                    accumulator = None
                    for index in indices:
                        frame = np.asarray(extract_plane(handle, index, labels))
                        if accumulator is None:
                            accumulator = np.zeros(frame.shape, dtype=np.float64)
                        accumulator += frame
                        # Released before the next read, not after it: the
                        # assignment above evaluates the new plane while the
                        # old one is still bound, which for a source without a
                        # lazy path meant two decoded series at once.
                        del frame
                    # Divide in place: ``accumulator / n`` made a second
                    # float64 plane that lived alongside the first until the
                    # float32 conversion, which is what the estimate charges
                    # for and what a 16k x 16k plane cannot afford twice.
                    accumulator /= len(indices)
                    self._meanData = accumulator.astype(np.float32)
                else:
                    self._meanData = mean_plane(self.data, labels)
            else:
                self._meanData = mean_plane(self.data, labels)

        return self._meanData

    def _resolveImage(self):
        if self._resolvedImage is None:
            self._resolvedImage = resolve_image(
                self._file,
                self._datasetName,
                validate_layout_metadata=False,
            )
            self._dataSource = virtual_source_from_resolved_image(self._resolvedImage)
            self._applyResolvedImageMetadata(self._resolvedImage)
        return self._resolvedImage

    def _applyResolvedImageMetadata(self, image):
        ndim = len(image.array.shape)
        self._axis_labels = image.axis_labels or default_axis_labels(ndim)
        self._axis_labels_declared = bool(image.axis_labels)
        fallback_scales, fallback_unit = axis_scales_from_element_size(
            image.attrs, ndim, self._axis_labels
        )

        self._axis_scales = image.axis_scales or fallback_scales or [1.0] * ndim
        increment = image.attrs.get("time_increment_s")
        if increment is not None and "T" in self._axis_labels and len(
            self._axis_scales
        ) == len(self._axis_labels):
            try:
                self._axis_scales = list(self._axis_scales)
                self._axis_scales[self._axis_labels.index("T")] = float(increment)
            except (TypeError, ValueError):
                pass
        self._scale_unit = image.scale_unit or fallback_unit or "px"
        self._source_info = {
            "dataset_name": image.name,
            "dataset_path": image.array_path,
            "source_format": image.source_format,
        }
        self._recordingLifecycle = image.recording_lifecycle
        self._recordingLifecycleReady = True

    def _snapshotOpenSourceMetadata(self):
        """Cache metadata needed after an owned backing file is detached."""
        if self._file is None:
            return
        image = self._resolveImage()
        if self._attrs is None:
            if isinstance(self._file, h5py.File):
                attrs = dict(self._file.attrs)
                attrs.update(image.attrs)
                self._attrs = attrs
            elif _is_zarr_group(self._file):
                attrs = dict(self._file.attrs)
                attrs.update(image.attrs)
                self._attrs = attrs
            elif isinstance(self._file, tiff.TiffFile):
                self._attrs = dict(image.attrs)

    def _releaseBackingSource(self):
        """Release this object's lazy source/file handles without dropping pixels."""
        if self._dataSource is not None:
            closer = getattr(self._dataSource, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    self.__logger.exception("Error closing data source")

        if self._file is not None and self._ownsFileHandle:
            # HDF5/TIFF handles own an explicit close method. Zarr groups/stores
            # generally do not, and treating the absence of close() as an error
            # produced a misleading log message every time Session metadata
            # probing released a Zarr DataObj.
            closer = getattr(self._file, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    self.__logger.exception("Error closing file")
            self._file = None

        self._dataSource = None
        self._resolvedImage = None

    def _detachMaterializedSource(self):
        """Detach fully loaded path-backed data from its owned disk source."""
        if self._data is None or not self._ownsFileHandle:
            return
        self._snapshotOpenSourceMetadata()
        self._releaseBackingSource()

    def _ensureMetadata(self):
        if self.sourceKind != "image":
            return
        if self._axis_labels is not None:
            return

        if self._dataSource is not None:
            return

        if self._data is None and self._file is None and self.dataPath is not None:
            try:
                self.checkAndOpenData()
                return
            except Exception:
                pass

        if (
            isinstance(self._file, h5py.File)
            or _is_zarr_group(self._file)
            or isinstance(self._file, tiff.TiffFile)
        ):
            self._resolveImage()
            return

        data = self._data
        if data is not None:
            ndim = np.ndim(data)
            self._axis_labels = default_axis_labels(ndim)
            self._axis_scales = [1.0] * ndim
            self._scale_unit = "px"
            self._source_info = {
                "dataset_name": self._datasetName,
                "dataset_path": None,
                "source_format": type(self._file).__name__ if self._file is not None else None,
            }

    @staticmethod
    def getDatasetNames(path):
        file, _ = DataObj._open(path, allowMultipleDatasets=True)
        try:
            if isinstance(file, h5py.File) or _is_zarr_group(file):
                return dataset_names(file)
            elif isinstance(file, tiff.TiffFile):
                return dataset_names(file)
            else:
                raise ValueError(f'Unsupported file type "{type(file).__name__}"')
        finally:
            if isinstance(file, h5py.File) or isinstance(file, tiff.TiffFile):
                file.close()

    @staticmethod
    def _open(path, datasetName=None, allowMultipleDatasets=False):
        source = resolve_dataset_source(path)
        path = str(source.path)
        if source.format_id == 'hdf5':
            file = open_raw_hdf5(path)
            datasetNames = dataset_names(file)
            if len(datasetNames) < 1:
                raise RuntimeError('File does not contain any datasets')
            elif len(datasetNames) > 1 and datasetName is None and not allowMultipleDatasets:
                raise RuntimeError('File contains multiple datasets')

            if datasetName is None and not allowMultipleDatasets:
                datasetName = datasetNames[0]
            elif datasetName not in datasetNames and len(datasetNames) == 1 and not allowMultipleDatasets:
                datasetName = datasetNames[0]

            return file, datasetName
        elif source.format_id == 'tiff':
            file = tiff.TiffFile(path)
            datasetNames = dataset_names(file)
            if len(datasetNames) < 1:
                raise RuntimeError('File does not contain any datasets')
            elif len(datasetNames) > 1 and datasetName is None and not allowMultipleDatasets:
                raise RuntimeError('File contains multiple datasets')

            if datasetName is None and not allowMultipleDatasets:
                datasetName = datasetNames[0]
            elif datasetName not in datasetNames and len(datasetNames) == 1 and not allowMultipleDatasets:
                datasetName = datasetNames[0]

            return file, datasetName
        elif source.format_id == 'zarr':
            file = zarr.open(path, mode='r')
            datasetNames = dataset_names(file)
            if len(datasetNames) < 1:
                raise RuntimeError('File does not contain any datasets')
            elif len(datasetNames) > 1 and datasetName is None and not allowMultipleDatasets:
                raise RuntimeError('File contains multiple datasets')

            if datasetName is None and not allowMultipleDatasets:
                datasetName = datasetNames[0]
            elif datasetName not in datasetNames and len(datasetNames) == 1 and not allowMultipleDatasets:
                datasetName = datasetNames[0]

            return file, datasetName
        else:
            raise ValueError(f'Unsupported file extension "{os.path.splitext(path)[1]}"')

    @staticmethod
    def _is_structured_detector_group(node):
        return is_structured_detector_group(node)

    @staticmethod
    def _is_array_node(node):
        return is_array_node(node)

    @staticmethod
    def _dataset_names(file):
        return dataset_names(file)

    @staticmethod
    def _resolve_dataset(file, datasetName):
        return resolve_image(file, datasetName).array

    @staticmethod
    def _read_dataset_attrs(file, datasetName):
        return resolve_image(file, datasetName).attrs

    @staticmethod
    def _flatten_metadata_attrs(metadata_group, prefix=None):
        return flatten_metadata_attrs(metadata_group, prefix)

    def describesSameAs(self, other):  # Don't use __eq__, that makes the class unhashable
        try:
            sameFile = self._file == other._file or self._file.filename == other._file.filename
        except AttributeError:
            sameFile = False

        return (self.name == other.name and
                self.dataPath == other.dataPath and
                sameFile and
                self.datasetName == other.datasetName)

    def checkLock(self):
        try:
            if self.attrs['writing']:
                raise OSError(f'Writing in progress')
        except Exception:
            pass
    
    def checkModifTime(self,minDiffTime):
        """ 
        This function checks last modif time of the file and throw error if too close to current time.
        arg:
            `minDiffTime`: float or int
                minimum difference time in sec for not throwing exception
        """

        lastModif = os.path.getmtime(self.dataPath)
        if lastModif + minDiffTime > time.time():
            raise OSError(f'Modif time less than {minDiffTime}sec ago')



# Copyright (C) 2020-2021 ImSwitch developers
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
