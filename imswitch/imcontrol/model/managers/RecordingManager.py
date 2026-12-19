import asyncio
import enum
import json
import math
import os
import shutil
import sys
import time
import threading
import queue
from datetime import datetime, timezone
from io import BytesIO
from dataclasses import dataclass, replace
from dataclasses import replace as dataclass_replace
from typing import Any, Dict, List, Optional, Tuple, Type, Union

import h5py
import sip
import zarr
import numpy as np

from imswitch.imcommon.model import memory_limits
from imswitch.imcommon.model.acquisition_metadata import VALID_COMPLETION_OUTCOMES
import tifffile as tiff
from qtpy import QtCore

from imswitch.imcommon.framework import Signal, SignalInterface, Thread, Worker
from imswitch.imcontrol.model.recording_actions import (
    FILES_RECORDING, FILES_SNAP, FilesWritten, saveFormatOfPath,
)
from imswitch.imcommon.model import (
    ACQUISITION_LAYOUT_SCHEMA,
    AcquisitionLayout,
    AcquisitionLayoutError,
    JSON_ATTR_PREFIX,
    LayoutIssue,
    NOTES_ATTR_CATEGORY,
    decode_acquisition_layout,
    encode_acquisition_layout,
    initLogger,
    validate_acquisition_layout,
)
from imswitch.imcommon.model.acquisition_layout import (
    PAYLOAD_ASSEMBLED_IMAGE,
    PAYLOAD_DETECTOR_FRAME_STREAM,
    scan_position_count,
)
from imswitch.imcommon.model.ome_from_layout import axes_from_layout
import abc
import logging

import imswitch
from imswitch.imcontrol.model.managers.DetectorsManager import DetectorsManager
from imswitch.imcontrol.model.managers._acquisition_leases import LeasePurpose
from imswitch.imcontrol.model.managers.hdf5_publication import (
    Hdf5PublicationError, Hdf5PublicationRegistry,
)
from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
    ChunkKind, RawFrameUnavailableError, _queueBudgetBytes, frame_auxiliary_of,
)
from imswitch.imcontrol.model.managers import recording_metadata as _ome
from imswitch.imcontrol.model.recording_participants import decode_participants
from imswitch.imcommon.model import ome_metadata as _ome_model
from imswitch.imcontrol.model import storage_profiles as _storage
from imswitch.imcommon.model.zarr_compat import (
    install_zarr_create_array_compat,
    write_zarr_json_sidecar,
)

logger = logging.getLogger(__name__)
install_zarr_create_array_compat()

# Recording loop constants
FRAME_POLL_INTERVAL = 0.0001  # seconds; prevents UI freezing during acquisition
DEFAULT_STALL_TIMEOUT = 10.0  # seconds; watchdog triggers if no frames arrive within this period
#: A detector is declared stalled after this many of *its own* declared frame
#: intervals without a frame, never sooner than DEFAULT_STALL_TIMEOUT. The flat
#: ten seconds alone was a proxy for "this detector has died" sized for a
#: camera that frames at least every few seconds; a 30 s luminescence exposure
#: -- routine, and within what the Orca-Quest and Zelux will do -- was killed
#: at frame zero as stalled, with a message about scan TTL wiring in a mode
#: that has no scan, and its file deleted. The manager already reads each
#: detector's exposure or frame interval for the OME metadata; the watchdog
#: now reads the same number.
STALL_FRAME_INTERVALS = 3.0
_RECORDING_CHUNK_CONSUMER = 'RecordingManager'  # readChunk consumer key (see DetectorManager.readChunk)
RECORDING_THREAD_STOP_TIMEOUT_MS = 30000

# Off-thread writer constants
#: How much unwritten frame data may sit between the acquisition loop and the
#: storer before the acquisition loop is made to wait. This is the buffer that
#: absorbs a disk or compression hiccup, so it is stated in bytes: it used to
#: be 64 *queue items*, and an item holds whatever one poll returned. At the
#: 0.1 ms poll interval below that is about one frame, so the buffer was 64
#: frames -- 7 ms on a fast camera, not the seconds the number suggests, and
#: less than the detector-side budget downstream of it. A recording could not
#: use its own buffer.
WRITER_QUEUE_MAX_BYTES = 512 * 1024 * 1024


def framePixelSizeUm(detector) -> list:
    """The size in the sample of one pixel of the frames ``detector``
    delivers, as ``[..., Y, X]`` in micrometres: its ``pixelSizeUm`` times
    its binning in Y and X.

    ``pixelSizeUm`` is the *unbinned* pixel size (``setBinning`` changes the
    frame, not that parameter), so a recording at 2x2 binning was written
    with half the true pixel size in its OME, NGFF and ``element_size_um``
    metadata. A scan-driven detector's pixel size is the scan step and has
    no binning."""
    sizes = [float(value) for value in detector.pixelSizeUm]
    if getattr(detector, 'isScanDriven', False):
        return sizes
    try:
        binning = max(1, int(getattr(detector, 'binning', 1) or 1))
    except (TypeError, ValueError):
        binning = 1
    if binning != 1:
        for index in range(max(0, len(sizes) - 2), len(sizes)):
            sizes[index] *= binning
    return sizes


def _writerQueueMaxBytes() -> int:
    """The writer budget in force: ``memory.writerQueueMB`` if set, else the literal."""
    return memory_limits.effectiveBytes('writerQueueBytes', WRITER_QUEUE_MAX_BYTES)


#: A recording kept only in memory ("Save in memory") grows in a BytesIO
#: until ImProcess drops it; unbounded, a Run until STOP fills the computer
#: and ImSwitch dies with the data. Unless ``memory.memoryRecordingMB`` sets
#: a fixed limit, a recording may fill this share of the memory available
#: when it starts (what is already held is no longer "available" then); the
#: rest is headroom for the buffer's own growth and everything else.
MEMORY_RECORDING_AVAILABLE_SHARE = 0.5
#: ... but never less than this, unless less than that is available at all.
MEMORY_RECORDING_FLOOR_BYTES = 512 * 1024 * 1024
#: The limit when the available memory cannot be read.
MEMORY_RECORDING_FALLBACK_BYTES = 2 * 1024 * 1024 * 1024


def _availableMemoryBytes() -> Optional[int]:
    """Physical memory available now, or None when it cannot be read."""
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:
        return None


def _describeMemory(nbytes) -> str:
    nbytes = int(nbytes)
    if nbytes >= 1024 ** 3:
        return f'{nbytes / 1024 ** 3:.1f} GiB'
    return memory_limits.describeBytes(nbytes)

def _processMemoryBytes() -> Tuple[Optional[int], Optional[int]]:
    """(memory this process holds now, the most it has held), in bytes; None
    for what cannot be read. The peak is only known on Windows."""
    try:
        import psutil
        info = psutil.Process().memory_info()
        return int(info.rss), (int(info.peak_wset) if hasattr(info, 'peak_wset') else None)
    except Exception:
        return None, None


def memoryAfterRecordingLine(recordingManager, detectorNames) -> str:
    """One log line saying what holds memory once a recording has ended.

    "RAM stayed high after the scan" cannot be diagnosed from a report: the
    line names the process's memory and, of what ImSwitch can account for,
    who holds it -- each detector's queues, latest frame and driver
    buffers, and the recordings kept in memory for ImProcess. What the
    process holds beyond that sum is held elsewhere (another panel, ImProcess,
    a vendor library).
    """
    describe = _describeMemory
    parts = []
    accounted = 0
    try:
        # Every detector, not only the recorded ones: a camera left running
        # beside the recording holds memory too.
        names = list(recordingManager.detectorsManager.getAllDeviceNames())
    except Exception:
        names = list(detectorNames or ())
    for name in names:
        try:
            held = recordingManager.detectorsManager[name].memoryHeld()
        except Exception:
            continue
        held = {what: int(nbytes) for what, nbytes in held.items() if nbytes}
        accounted += sum(held.values())
        parts.append(f'{name}: ' + (', '.join(
            f'{what} {describe(nbytes)}' for what, nbytes in held.items()) or 'nothing'))
    try:
        kept = int(recordingManager.heldMemoryRecordingBytes())
    except Exception:
        kept = 0
    accounted += kept
    parts.append(f'recordings kept in memory: {describe(kept)}')
    rss, peak = _processMemoryBytes()
    available = _availableMemoryBytes()
    process = 'process memory unknown' if rss is None else f'process holds {describe(rss)}'
    if peak is not None:
        process += f' (peak {describe(peak)})'
    if available is not None:
        process += f', {describe(available)} free on this computer'
    return (f'Memory after the recording: {process}. Accounted for by the recording '
            f'side, {describe(accounted)}: ' + '; '.join(parts) + '.')


# Finishing a recording drains whatever the writer queue holds -- up to
# WRITER_QUEUE_MAX_BYTES of full-size camera frames, minutes of writing on a
# slow disk -- so the drain is bounded by *progress*, not by a deadline: a
# fixed one asserts a disk throughput nobody declared (512 MiB in 30 s is
# 17 MiB/s), and missing it was not a warning -- the caller raised, cleanup
# aborted, and the abort DELETED a recording whose frames had all been
# captured. The writer is given up on only after this long without writing
# anything (stall), or after WRITER_FINALIZE_TIMEOUT_S inside the storer's
# single finalize call, which reports no progress of its own: queued bytes
# have reached zero by then, so a bytes-only progress signal would call a
# long compression flush a stall. Aborting discards the output anyway, so it
# keeps a fixed bound.
WRITER_STALL_TIMEOUT_S = 30.0
WRITER_FINALIZE_TIMEOUT_S = 300.0
WRITER_ABORT_TIMEOUT_S = 30.0


def _memoryEstimateLine(detectorNames, shapes, dtypes, scanDriven, *,
                        writerBudget=None, queueBudget=None) -> str:
    """One line saying what a recording can hold, per queue, before it starts.

    An estimate, not a cap: the limits are what ImSwitch chooses to hold, and
    every number names the setting that moves it. Camera drivers' own ring
    buffers and the data on disk are outside all of them. For a scan-driven
    detector the frame is the assembled volume, sized only when the scan is
    built -- its manager logs that itself, and the shape here is whatever it
    last had.
    """
    writerBudget = _writerQueueMaxBytes() if writerBudget is None else int(writerBudget)
    queueBudget = _queueBudgetBytes() if queueBudget is None else int(queueBudget)
    describe = memory_limits.describeBytes
    parts = []
    for name in detectorNames:
        shape = tuple(int(x) for x in (shapes.get(name) or ()))
        try:
            itemsize = int(np.dtype(dtypes.get(name)).itemsize)
        except Exception:
            itemsize = 2
        frameBytes = int(np.prod(shape, dtype=np.int64)) * itemsize if shape else 0
        part = f'{name}: {describe(frameBytes)} per frame'
        if scanDriven.get(name):
            part += ' (scan-driven: the volume is sized when the scan is built)'
        part += (
            f', {memory_limits.frameBudgetNote(frameBytes, queueBudget)}; '
            f'write batch up to {WRITE_BATCH_FRAMES} frames = '
            f'{describe(frameBytes * WRITE_BATCH_FRAMES)}, plus one chunk in hand'
        )
        parts.append(part)
    return (
        f'Recording memory (an estimate, not a cap): writer queue up to '
        f'{describe(writerBudget)} ({memory_limits.settingRef("writerQueueBytes")}); '
        f'each detector queue up to {describe(queueBudget)} '
        f'({memory_limits.settingRef("perDetectorQueueBytes")}). '
        + ' | '.join(parts)
    )


def _framesNBytes(frames) -> int:
    """Bytes one enqueued chunk of frames occupies."""
    nbytes = getattr(frames, 'nbytes', None)
    if nbytes is not None:
        return int(nbytes)
    try:
        return int(sum(getattr(frame, 'nbytes', 0) for frame in frames))
    except TypeError:
        return 0
WRITE_BATCH_FRAMES = 32  # Number of frames to accumulate per detector before flushing to disk
#: How large one on-disk chunk of a streaming HDF5/Zarr dataset should be. A
#: chunk is what a reader must decompress to reach any frame in it, so its
#: *size* is the number that matters; the depth used to be the write batch,
#: 32 frames, which is 100 kB for a small ROI, 256 MiB for a 2048x2048 camera
#: (larger than any default chunk cache, so every frame read on the slider
#: re-inflated the whole chunk, a ~30x read amplification), and 32 whole
#: assembled volumes for a point detector -- which the old HDF5 file format
#: refuses outright once a chunk reaches 4 GiB, at 128 MiB per volume. Sized
#: from the frame, a small ROI gets a full write batch, a big camera one or
#: two frames, and a point detector's volume exactly one, without any detector
#: declaring anything. The write batch keeps its own meaning: how much the
#: writer accumulates before flushing, which need not match the layout on
#: disk. 4 MiB fits the 8 MiB chunk cache h5py opens files with on HDF5 2.x
#: and sits in the single-digit-MiB range NGFF recommends.
TARGET_CHUNK_BYTES = _storage.TARGET_CHUNK_BYTES


def _chunkFrames(dtype, frameShape) -> int:
    """Frames per on-disk chunk for frames of ``frameShape`` and ``dtype``.

    The reference of today's rule. The storers take it from the storage
    profile (``storage_profiles.default_chunk_frames``); a test pins the two
    equal, so the profile's "Default" cannot drift from it."""
    frameBytes = int(np.dtype(dtype).itemsize) * int(np.prod(frameShape, dtype=np.int64))
    if frameBytes <= 0:
        return 1
    return int(max(1, min(WRITE_BATCH_FRAMES, TARGET_CHUNK_BYTES // frameBytes)))


#: The longest a captured frame may sit in the writer's batch before it is
#: written. A batch used to flush on frame count alone, so how stale the file
#: on disk could be was 32 divided by the frame rate: 3 ms on a fast camera and
#: 32 s at one frame per second -- and a recording shorter than the batch had
#: no dataset on disk at all until it finalized. A live reader following the
#: file saw nothing for the whole of a slow acquisition. Count still decides
#: how *large* a write is; time decides how *late* it may be.
WRITE_FLUSH_MAX_LATENCY_S = 0.5
WRITER_OPEN_TIMEOUT_S = 30.0
#: How long the detectors may take to arm once the writer has opened the file.
DETECTOR_ARM_TIMEOUT_S = 5.0
#: How long a scan controller waits for the recording to report armed before
#: it starts the scan. The worker opens the file first (the writer has
#: WRITER_OPEN_TIMEOUT_S for that) and arms the detectors second, so this
#: outer wait contains both and must exceed their sum. It used to be a flat
#: 5 s: a file open that took longer -- a network share, a folder with a few
#: hundred recordings to number past -- was reported as "detectors did not
#: report armed", the writer's own deadline could never be reached, and the
#: abort that followed still blocked until the open it had given up on
#: returned.
RECORDING_ARM_TIMEOUT = WRITER_OPEN_TIMEOUT_S + DETECTOR_ARM_TIMEOUT_S
#: How often an acquisition loop that stays blocked on a full writer queue
#: says so again. The first line is logged the moment it blocks: the block is
#: the signal, and the one-second delay this used to have let a detector's
#: chunk queue overflow before the line that explained it (a 256 MiB queue at
#: 512 MiB/s fills in half a second).
PRODUCER_STALL_REPEAT_S = 5.0
# SWMR requires HDF5 1.10+ object formats, but libver='latest' maps to
# ('v200', 'v200') with HDF5 2.x. Pin the writer to the oldest SWMR-capable
# format so Fiji/HDFView builds that do not understand HDF5 2.0 can still open
# completed recordings.
HDF5_STREAM_LIBVER = ('v110', 'v110')
#: Width of the fixed-length completion-outcome attribute a streaming HDF5
#: dataset is created with. It was a literal S13 -- the length of the longer
#: of the two outcomes that existed -- so a third, longer outcome would have
#: been cut to thirteen characters on modify without an error, and
#: 'stopped_early_on_stall' would have become a valid, wrong 'stopped_early'.
#: The width now follows the vocabulary it stores.
COMPLETION_OUTCOME_ATTR_DTYPE = f"S{max(len(value) for value in VALID_COMPLETION_OUTCOMES)}"

#: Attribute categories copied into OME annotations as provenance (see
#: :func:`annotationsFromAttrs`).
_PROVENANCE_ANNOTATION_PREFIXES = ('setup:', 'metadata:', 'replay:')


def annotationsFromAttrs(detectorAttrs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Pull the OME annotations out of one detector's flat attribute dict.

    The ``notes:`` category is what an operator wrote about this session rather
    than what a device reported, and is the only part of the shared attributes
    that OME has a place for: ``notes:session`` is free text and becomes the
    OME ``Description``, anything else under ``notes:`` becomes a key/value
    pair. Returns an empty dict when nothing was written, which leaves the
    emitted OME byte-for-byte identical to a recording made without notes.

    The setup identity and replay provenance (``setup:*``, ``metadata:*``,
    ``replay:*``) are carried the same way, under their full key, because an
    OME-TIFF has no other place for them and they are what tells a reader
    which setup -- and, after a replay, which source recording -- its
    settings came from.
    """
    if not detectorAttrs:
        return {}

    annotations: Dict[str, Any] = {}
    prefix = f'{NOTES_ATTR_CATEGORY}:'
    for key, value in detectorAttrs.items():
        if isinstance(key, str) and key.startswith(_PROVENANCE_ANNOTATION_PREFIXES):
            if value is not None and str(value).strip() != '':
                annotations[key] = value
            continue
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        name = key[len(prefix):]
        if value is None or str(value).strip() == '':
            continue
        annotations[_ome.NOTE_KEY if name == 'session' else name] = value
    return annotations


def layoutFromAttrs(detectorAttrs: Optional[Dict[str, Any]]) -> Optional[AcquisitionLayout]:
    """The acquisition layout one detector's flat attributes carry, or None."""
    encoded = (detectorAttrs or {}).get('AcquisitionLayout:json')
    if not encoded:
        return None
    try:
        return decode_acquisition_layout(encoded)
    except Exception:
        return None


def axesAttrsFromMeta(meta) -> Dict[str, Any]:
    """The ``Axes:*`` annotations of ``meta`` (what decided its axes, where
    each step came from), as file attributes."""
    return {key: value for key, value in (meta.annotations or {}).items()
            if isinstance(key, str) and key.startswith('Axes:')}


def withAxesAttrs(attrs, omeMeta) -> Dict[str, Dict[str, Any]]:
    """``attrs`` (per detector) with what decided each detector's axes added:
    a snap has no layout, so its axes say ``Axes:source`` = ``frame-count``."""
    merged = {name: dict(values or {}) for name, values in (attrs or {}).items()}
    for name, meta in (omeMeta or {}).items():
        merged.setdefault(name, {}).update(axesAttrsFromMeta(meta))
    return merged


@dataclass(frozen=True)
class StreamPayloadInfo:
    """Exact container location and shape of one finalising stream.

    This is deliberately reported while the backend is still open.  HDF5 and
    Zarr handles no longer expose their datasets after finalisation, while a
    manifest needs the exact detector group and the shape actually committed
    to disk rather than a prediction made from the acquisition settings.
    """

    group: Optional[str]
    stored_shape: Tuple[int, ...]
    #: Whether the container stores the writer's outer frame dimension.  A
    #: singleton outer dimension is storage detail and is removed from the
    #: logical payload descriptor; a multi-frame dimension remains logical.
    frame_axis_stored: bool


class AsTemporaryFile(object):
    """ A temporary file that when exiting the context manager is renamed to its original name. """
    def __init__(self, filepath, tmp_extension='.tmp'):
        if os.path.exists(filepath):
            raise FileExistsError(f'File {filepath} already exists.')
        self.path = filepath
        self.tmp_path = filepath + tmp_extension

    def __enter__(self):
        return self.tmp_path

    def __exit__(self, *args, **kwargs):
        if args and args[0] is not None:
            return False
        os.rename(self.tmp_path, self.path)


def auxiliary_tiff_path(path, name):
    """``x.ome.tif`` -> ``x_coverage.tif``: an auxiliary array's sidecar."""
    stem = str(path)
    for suffix in ('.ome.tiff', '.ome.tif', '.tiff', '.tif'):
        if stem.lower().endswith(suffix):
            stem = stem[:-len(suffix)]
            break
    return f'{stem}_{name}.tif'


def _json_safe(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def recording_auxiliary(detectorManager, detectorName):
    """What a detector records beside its image (plan §6): ``{'attrs': {...},
    'arrays': {name: (array, attrs)}}`` -- a trajectory's unit, reduction and
    coverage -- or ``None``. Asked once, when its first frame is written: a
    scan-driven detector's frame comes after its scan, complete.

    ``'streams': {name: (row shape, dtype, attrs)}`` declares arrays with one
    row per recorded frame, filled from what travels with each frame (a
    trajectory's measurements, M6): created with the image, appended as its
    frames are written (``writeFrameAuxiliary``)."""
    try:
        get = getattr(detectorManager[detectorName], 'recordingAuxiliary', None)
        return get() if callable(get) else None
    except Exception:
        logger.error(f'Could not read what {detectorName} records beside its image',
                     exc_info=True)
        return None


def auxiliary_stream_rows(carried, name, shape):
    """Stream ``name``'s rows for frames that carried ``carried`` (one
    ``{name: array}`` or ``None`` per frame): NaN for a frame without it, so
    rows and frames stay in step."""
    rows = np.full((len(carried), *shape), np.nan)
    for index, item in enumerate(carried):
        if item and name in item:
            rows[index] = np.asarray(item[name], dtype=float).reshape(shape)
    return rows


#: Recording-level attributes saying how the image data was written, beside
#: the other ``recording:*`` keys: the profile (JSON) and what the file holds.
STORAGE_PROFILE_KEY = 'recording:storage_profile'
STORAGE_WRITTEN_KEY = 'recording:storage_written'


class Storer(abc.ABC):
    """Base class for storing detector data to disk.
    
    All storers use the (T, Y, X) axis convention:
    - T: time/frame dimension
    - Y: vertical image dimension (rows)
    - X: horizontal image dimension (columns)
    
    This matches numpy array indexing and the _record streaming format.
    No axis reversal or transposition is applied.
    """
    #: The file format's name in :mod:`storage_profiles` ("HDF5", "ZARR", "TIFF").
    storageFormat: str = ''

    def __init__(self, filepath, detectorManager, profile=None):
        self.filepath = filepath
        self.detectorManager: DetectorsManager = detectorManager
        #: How the image data is compressed and chunked. The recorder sets it
        #: to the resolved profile before anything is written.
        self.profile: _storage.StorageProfile = profile or _storage.DEFAULT_PROFILE
        # Per-detector OmeImageMeta, set by RecordingManager before snap()/openStream().
        # None for legacy/fallback paths; storers that understand it (TiffStorer)
        # use it to write standard OME metadata.
        self.omeMeta: Dict[str, Any] = {}

    def _storageAttrs(self, dtype, frameShape, nFrames=None, ram=False) -> Dict[str, str]:
        """The two recording-level attributes every file carries: the profile
        asked for, and what was actually written for this array (the codec in
        the file, which RAM mode and the format's defaults can make differ from
        the profile's name; the chunk frames used)."""
        written = self.profile.describe_for(
            self.storageFormat, dtype=dtype, frame_shape=tuple(frameShape),
            n_frames=nFrames, ram=ram)
        return {
            STORAGE_PROFILE_KEY: self.profile.to_json(),
            STORAGE_WRITTEN_KEY: json.dumps(written, sort_keys=True, separators=(',', ':')),
        }

    def _stampSimulation(self, detectorName: str, attrs: Dict[str, Any] | None) -> Dict[str, Any]:
        """``attrs`` with a note when the detector's frames are simulated.

        A mock standing in for a camera that failed must never pass as real
        data: the file says so, and why.
        """
        stamped = dict(attrs or {})
        try:
            manager = self.detectorManager[detectorName]
            from imswitch.imcontrol.model.devices.status import (
                DeviceConnectionState, DeviceRuntimeMode,
            )
            if getattr(manager, "runtimeMode", None) is not DeviceRuntimeMode.MOCK:
                return stamped
            fallback = getattr(manager, "connectionState", None) is DeviceConnectionState.ERROR
            summary = getattr(manager, "connectionStatusSummary", None) or ""
            details = getattr(manager, "connectionStatusDetails", None)
            if details:
                summary = f"{summary} ({details})"
            stamped["recording:detector_simulated"] = "True"
            stamped["recording:detector_simulation_reason"] = (
                ("real device failed, mock fallback: " if fallback else "configured mock: ")
                + summary).strip()
        except Exception:
            pass
        return stamped

    def _withSimulationAttrs(self, attrs: Dict[str, Dict[str, Any]] | None):
        if not isinstance(attrs, dict):
            return attrs
        return {name: self._stampSimulation(name, values) for name, values in attrs.items()}

    @staticmethod
    def _layout_attrs(attrs: Dict[str, Any]) -> Dict[str, Any]:
        return {
            key: value
            for key, value in (attrs or {}).items()
            if isinstance(key, str) and key.startswith("AcquisitionLayout:")
        }

    @staticmethod
    def _ome_annotation_attrs(attrs: Dict[str, Any]) -> Dict[str, Any]:
        recording_keys = {
            "recording:completion_outcome",
            "recording:planned_frames",
            "recording:actual_frames",
            "recording:planned_partitions",
            "recording:actual_partitions",
            # Without this an OME-TIFF was the one format that could not tell
            # a reader its camera had produced frames the scan did not account
            # for -- the single fact this field exists to carry.
            "recording:discarded_frames",
            "recording:pre_scan_frames_discarded",
            "recording:stop_reason",
            # Frames from a mock must not pass as real in any format.
            "recording:detector_simulated",
            "recording:detector_simulation_reason",
            # How the image data was compressed: part of what the file says
            # about itself in every format.
            STORAGE_PROFILE_KEY,
            STORAGE_WRITTEN_KEY,
        }
        return {
            key: value
            for key, value in (attrs or {}).items()
            if (
                isinstance(key, str)
                and (key.startswith(("AcquisitionLayout:", "Axes:"))
                     or key in recording_keys)
            )
        }

    def _set_ome_annotations(self, detectorName: str, attrs: Dict[str, Any]) -> None:
        meta = (getattr(self, "omeMeta", None) or {}).get(detectorName)
        if meta is not None:
            meta.annotations.update(self._ome_annotation_attrs(attrs))
            self._set_ome_typed_fields(detectorName, meta, attrs)

    @staticmethod
    def _set_ome_typed_fields(detectorName: str, meta: Any, attrs: Dict[str, Any]) -> None:
        """Give ``meta`` what the file's attributes say for OME's typed
        fields: the start time, the detector and the lasers that took part
        (:func:`imswitch.imcommon.model.ome_metadata.typed_ome_fields`).

        Done here, where every storer meets the attributes of the file it
        writes, so all three formats and every caller (recording, snap,
        tiling, live reconstruction) get the same fields. A value the
        attributes do not hold leaves ``meta`` as it was."""
        try:
            fields = _ome_model.typed_ome_fields(
                detectorName, attrs, decode_participants(attrs))
        except Exception as error:  # noqa: BLE001 - metadata never costs the image
            logger.warning(
                f'Could not derive the typed OME fields of {detectorName!r}: {error}')
            return
        if fields.get('acquisition_time'):
            meta.acquisition_time = fields['acquisition_time']
        if fields.get('instrument') is not None:
            meta.instrument = fields['instrument']

    def _collapse_layout_frame_axis(self, detectorName: str) -> None:
        """Drop the leading ``frame`` axis from the layout this file embeds.

        A single-frame OME-TIFF stores the plane itself rather than a
        one-element stack, so the container has one axis fewer than the layout
        declares. The layout is then rejected outright -- an explicit layout
        that disagrees with the container is never fallen back from, by design,
        so a scan-driven detector's recording became unreadable rather than
        merely unannotated. The frame axis is the one the storer dropped, so
        the recorded layout drops it too and goes on describing what is
        actually there.
        """
        meta = (getattr(self, "omeMeta", None) or {}).get(detectorName)
        if meta is None:
            return
        encoded = meta.annotations.get("AcquisitionLayout:json")
        if not encoded:
            return
        try:
            layout = decode_acquisition_layout(encoded)
            if not layout.storage_axes or layout.storage_axes[0] != "frame":
                return
            collapsed = replace(layout, storage_axes=layout.storage_axes[1:])
            meta.annotations["AcquisitionLayout:json"] = (
                encode_acquisition_layout(collapsed)
            )
        except Exception as error:
            logger.warning(
                f"Could not adapt the acquisition layout of {detectorName!r} "
                f"to the collapsed single-frame TIFF axis; the file will carry "
                f"a layout that does not match its rank: {error}"
            )

    def _snapshot_attrs(
        self,
        detectorName: str,
        attrs: Dict[str, Any] | None,
        image: Any,
    ) -> Dict[str, Any]:
        completed = self._stampSimulation(detectorName, attrs)
        array = np.asarray(image)
        actual_frames = 1 if array.ndim <= 2 else int(array.shape[0])
        completed.setdefault("recording:planned_frames", actual_frames)
        completed["recording:actual_frames"] = actual_frames
        completed.setdefault("recording:planned_partitions", 1)
        completed["recording:actual_partitions"] = 1
        completed["recording:completion_outcome"] = "complete"
        self._set_ome_annotations(detectorName, completed)
        return completed

    def noteDiscardedFrames(self, discarded: Dict[str, int],
                            preScan: Optional[Dict[str, int]] = None) -> None:
        """Frames the producer received beyond the plan and did not write.

        Recorded per detector as ``recording:discarded_frames`` at finalize,
        so a file whose camera ran free or was pulsed more often than the
        scan declared does not look like a clean scan to a reader.

        ``preScan``: for a recording that held for its scan's boundary, the
        frames discarded before it, per detector (zeros included), recorded as
        ``recording:pre_scan_frames_discarded``. None for any other recording,
        which then carries no such attribute.
        """
        self._discardedFrames = {
            str(k): int(v) for k, v in (discarded or {}).items() if int(v) > 0
        }
        self._preScanDiscarded = (
            None if preScan is None else {str(k): int(v) for k, v in preScan.items()}
        )

    def noteStoppedEarly(self, reason: str) -> None:
        """The recording was stopped before its end for ``reason``.

        Recorded at finalize as ``recording:completion_outcome`` =
        ``stopped_early`` and ``recording:stop_reason``, whatever the frame
        counts say: a recording until Stop has no planned count to fall short
        of.
        """
        self._stoppedEarlyReason = str(reason)

    def _finalize_recording_attrs(
        self,
        currentFrames: Dict[str, int],
    ) -> Dict[str, Dict[str, Any]]:
        """Add final counts/outcomes without changing writer-liveness markers."""
        finalized: Dict[str, Dict[str, Any]] = {}
        stopReason = getattr(self, "_stoppedEarlyReason", None)
        source = getattr(self, "_attrs", {}) or {}
        discarded = getattr(self, "_discardedFrames", {}) or {}
        detector_names = set(source) | set(currentFrames)
        for detectorName in detector_names:
            attrs = dict(source.get(detectorName, {}) or {})
            actual_frames = int(max(0, currentFrames.get(detectorName, 0)))
            attrs["recording:discarded_frames"] = int(discarded.get(detectorName, 0))
            preScan = getattr(self, "_preScanDiscarded", None)
            if preScan is not None:
                attrs["recording:pre_scan_frames_discarded"] = int(
                    preScan.get(detectorName, 0))
            planned_frames = attrs.get("recording:planned_frames")
            try:
                planned_frames = int(planned_frames) if planned_frames is not None else None
            except (TypeError, ValueError):
                planned_frames = None
            attrs["recording:actual_frames"] = actual_frames
            attrs.setdefault("recording:planned_partitions", 1)
            attrs["recording:actual_partitions"] = 1
            attrs["recording:completion_outcome"] = (
                "stopped_early"
                if stopReason is not None or (
                    planned_frames is not None and actual_frames < planned_frames
                )
                else "complete"
            )
            if stopReason is not None:
                attrs["recording:stop_reason"] = stopReason
            finalized[detectorName] = attrs
            self._set_ome_annotations(detectorName, attrs)
        self._attrs = finalized
        return finalized

    def snap(self, images: Dict[str, np.ndarray], attrs: Dict[str, Dict[str, str]] = None):
        """Store snapshot images with metadata.
        
        Args:
            images: Dict mapping detector name to image array (T, Y, X) or (Y, X)
            attrs: Dict mapping detector name to flat metadata dict with ':'-separated keys

        Returns:
            ``{detector: stored_shape}`` for what was actually written, or None
            from a storer that does not report it. A container may add axes of
            its own -- HDF5 gives every 2-D snapshot a leading frame axis -- so
            the stored shape is the writer's to state and no one else's to
            guess.
        """
        raise NotImplementedError

    # Streaming lifecycle for RecordingWorker
    def openStream(self, fileDests: Dict[str, Union[str, 'BytesIO']], detectorNames: List[str],
                   shapes: Dict[str, tuple], attrs: Dict[str, Dict[str, str]], *,
                   singleMultiDetectorFile: bool, singleLapseFile: bool, saveMode) -> None:
        """Initialize streaming recording session.
        
        Called once before frame acquisition starts. Opens files and prepares for streaming writes.
        
        Args:
            fileDests: Dict mapping detector name to file path (str) or BytesIO for RAM mode
            detectorNames: List of detector names to record
            shapes: Dict mapping detector name to detector shape (Y, X)
            attrs: Dict mapping detector name to flat metadata dict
            singleMultiDetectorFile: Whether all detectors share one file
            singleLapseFile: Whether lapse scans share one file with multiple datasets
            saveMode: SaveMode enum value (Disk, RAM, DiskAndRAM)
        """
        raise NotImplementedError

    def writeFrames(self, detectorName: str, frames: np.ndarray) -> None:
        """Write frame chunk to stream.
        
        Lazily creates dataset on first call (deriving dtype from frames).
        Subsequent calls append to the dataset.
        
        Args:
            detectorName: Name of detector
            frames: Frame chunk array, shape (N, Y, X) or (Y, X)
        """
        raise NotImplementedError

    def finalizeStream(self, currentFrames: Dict[str, int], filePaths: Dict[str, str],
                       recordingManager, saveMode) -> None:
        """Finalize streaming session and emit signals.
        
        Called once after acquisition ends. Closes files, removes empty datasets,
        and emits sigMemoryRecordingAvailable for RAM/DiskAndRAM modes.
        
        Args:
            currentFrames: Dict mapping detector name to total frames written
            filePaths: Dict mapping detector name to file path (for signal emission)
            recordingManager: RecordingManager instance (for signal emission)
            saveMode: SaveMode enum value
        """
        raise NotImplementedError

    def streamPayloadInfo(
        self, detectorName: str, currentFrames: Dict[str, int]
    ) -> Optional[StreamPayloadInfo]:
        """Describe a stream immediately before finalisation.

        Third-party storers predating payload manifests may return ``None``;
        the built-in storers override this with an exact locator.
        """
        return None

    def abortStream(self, filePaths: Dict[str, str],
                    fileDests: Dict[str, Union[str, 'BytesIO']], saveMode) -> None:
        """Abort a streaming session, discarding partial output.

        Internal discard path for empty or RAM-only interrupted recordings.
        Closes handles and removes the current partition, not previously
        finalized timepoints. Best-effort: failures are logged, not
        raised, so an abort always completes.

        Args:
            filePaths: Dict mapping detector name to on-disk file path
            fileDests: Dict mapping detector name to file path or BytesIO
            saveMode: SaveMode enum value
        """
        raise NotImplementedError

    def recoverableFrameCounts(self) -> Dict[str, int]:
        """Confirmed on-disk frames, including a partially successful batch."""
        return {}

    def closePartialStream(self, currentFrames: Dict[str, int]) -> None:
        """Close a failed stream's handles and leave its output on disk.

        The fallback when a recording failed after frames were written and
        finalizing what it holds failed too: what is on disk is still worth
        more to the user than nothing, so it is closed, never removed.
        Best-effort; failures are logged, not raised.
        """

    @staticmethod
    def _group_metadata_by_category(attrs: Dict[str, str]) -> Dict[str, Dict[str, str]]:
        """Group flat metadata by category prefix.
        
        Input attrs have keys like 'detector:exposure', 'lasers:laser1:power', 'uncategorized'.
        Output groups by first component: {'detector': {'exposure': ...}, 'lasers': {'laser1:power': ...}}.
        Keys without ':' go to the '' (empty string) category.
        
        Args:
            attrs: Flat dict with ':'-separated keys
            
        Returns:
            Dict mapping category to sub-dict of keys within that category
        """
        grouped = {}
        if not isinstance(attrs, dict):
            # Defensive: callers occasionally pass a scalar (e.g. a single
            # description string) where a flat per-detector attribute dict is
            # expected. Treat that as "no metadata" rather than blowing up
            # inside .items(), since the structured detector group is still
            # valid without metadata.
            return grouped
        for key, value in attrs.items():
            if ':' in key:
                category, _, rest = key.partition(':')
            else:
                category, rest = '', key
            
            if category not in grouped:
                grouped[category] = {}
            grouped[category][rest or key] = value
        
        return grouped


if hasattr(zarr.storage, "LocalStore"):
    class _RetryingLocalStore(zarr.storage.LocalStore):
        """Retry Zarr-v3 atomic metadata renames blocked by readers on Windows.

        A live ImProcess reader may temporarily hold ``zarr.json`` open while
        the Zarr writer calls os.replace().  This is a transient sharing
        conflict, not an acquisition failure.  Do not retry other exceptions.
        """

        _WRITE_ATTEMPTS = 50
        _RETRY_DELAY_S = 0.01

        async def set(self, key, value):
            for attempt in range(self._WRITE_ATTEMPTS):
                try:
                    return await super().set(key, value)
                except PermissionError:
                    if attempt == self._WRITE_ATTEMPTS - 1:
                        raise
                    await asyncio.sleep(self._RETRY_DELAY_S)


class ZarrStorer(Storer):
    """Storer for Zarr format with the same structured layout as HDF5."""
    storageFormat = 'ZARR'

    @staticmethod
    def _make_store(path: str) -> Any:
        if hasattr(zarr.storage, 'DirectoryStore'):
            return zarr.storage.DirectoryStore(path)
        return _RetryingLocalStore(path)

    @staticmethod
    def _close_store(store) -> None:
        close = getattr(store, 'close', None)
        if close is not None:
            close()

    @staticmethod
    def _create_array(root: Any, name: str, *, data: Any = None,
                      shape: tuple | None = None, chunks: tuple | None = None,
                      dtype: Any = None, dimension_names: tuple | None = None,
                      compression: Dict[str, Any] | None = None) -> Any:
        # ``compression``: the compressor arguments of the storage profile
        # (empty for the library's default), spelled for this zarr version.
        compression = dict(compression or {})
        if hasattr(root, 'create_array'):
            # Zarr v3: flat v2-style chunk keys ("0.0.0") instead of the v3
            # default nested folders ("c/0/0/0"), so a recording creates far
            # fewer on-disk directories. On zarr v2 this method may be the
            # compatibility shim installed above, which ignores v3-only kwargs.
            kwargs = {'chunks': chunks,
                      'chunk_key_encoding': {'name': 'v2', 'configuration': {'separator': '.'}},
                      **compression}
            if dimension_names is not None:
                kwargs['dimension_names'] = tuple(dimension_names)
            if data is not None:
                kwargs['data'] = data
            else:
                kwargs['shape'] = shape
                kwargs['dtype'] = dtype
            try:
                return root.create_array(name, **kwargs)
            except TypeError:
                # Older zarr builds do not expose dimension_names yet. The NGFF
                # multiscales block remains authoritative in that case.
                kwargs.pop('dimension_names', None)
                array = root.create_array(name, **kwargs)
                write_zarr_json_sidecar(array, dimension_names)
                return array

        kwargs = {'chunks': chunks, **compression}
        if data is not None:
            kwargs['data'] = data
        if shape is not None:
            kwargs['shape'] = shape
        if dtype is not None:
            kwargs['dtype'] = dtype
        dataset = root.create_dataset(name, **kwargs)
        write_zarr_json_sidecar(dataset, dimension_names)
        return dataset

    @staticmethod
    def _require_group(parent: Any, name: str) -> Any:
        if name in parent:
            return parent[name]
        return parent.create_group(name)

    @staticmethod
    def _zarr_attr_value(value: Any) -> Any:
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, bytes):
            return value.decode(errors='replace')
        if isinstance(value, (list, tuple)):
            return [ZarrStorer._zarr_attr_value(item) for item in value]
        if isinstance(value, dict):
            return {str(key): ZarrStorer._zarr_attr_value(val)
                    for key, val in value.items()}
        return value

    def _set_attrs(self, target: Any, attrs: Dict[str, Any], context: str) -> None:
        for key, value in attrs.items():
            try:
                target.attrs[key] = self._zarr_attr_value(value)
            except Exception as e:
                logger.debug(f'Could not save Zarr metadata {context}/{key}={value}: {e}')

    def _dimension_names(self, detectorName: str, ndim: int) -> tuple[str, ...]:
        meta = (self.omeMeta or {}).get(detectorName)
        if meta is not None:
            return tuple(axis.name for axis in meta.padded_to(ndim).axes)
        fallback = ('t', 'y', 'x')
        return fallback[-int(ndim):]

    #: The group of a bioformats2raw collection that lists its images.
    _OME_GROUP = 'OME'
    _OME_XML_NAME = 'METADATA.ome.xml'
    #: Above this many images in one store ``METADATA.ome.xml`` is no longer
    #: rewritten (each rewrite reads, merges and writes the whole document on
    #: the writer thread: 0.09 s at 500 images, 0.43 s at 2000). The series
    #: list and the per-image ``ome`` attributes keep growing.
    OME_XML_MAX_IMAGES = 200

    def _register_root_series(self, root: Any, path: str) -> None:
        """List the image group at ``path`` in the store's collection metadata.

        The root is an OME-Zarr 0.5 *bioformats2raw* collection (the
        transitional multi-image layout of the specification): the root
        carries ``ome = {version, bioformats2raw.layout: 3}`` and the ``OME``
        group ``ome = {version, series: [<path>, ...]}``, a list of path
        strings. ImSwitch names an image group after its detector
        (``Camera``, or ``scan0/Camera`` in a single-file lapse) and the
        series list says so, so a reader need not assume ``0``, ``1``, ...

        A root written before this layout held ``ome.series`` as a list of
        ``{"path": ...}`` objects; when such a store is appended to, those
        entries are carried over.
        """
        try:
            ome = dict(root.attrs.get('ome', {}) or {})
            carried = [str(item['path']) for item in ome.pop('series', []) or []
                       if isinstance(item, dict) and item.get('path')]
            ome['version'] = '0.5'
            ome['bioformats2raw.layout'] = 3
            root.attrs['ome'] = ome

            group = self._require_group(root, self._OME_GROUP)
            listing = dict(group.attrs.get('ome', {}) or {})
            series = [item for item in listing.get('series', []) or []
                      if isinstance(item, str)]
            for item in (*carried, str(path)):
                if item not in series:
                    series.append(item)
            listing['version'] = '0.5'
            listing['series'] = series
            group.attrs['ome'] = listing
        except Exception as e:
            logger.debug(f'Could not update root OME-Zarr series metadata: {e}')

    def _series_paths(self, root: Any) -> List[str]:
        try:
            listing = dict(root[self._OME_GROUP].attrs.get('ome', {}) or {})
            return [item for item in listing.get('series', []) or []
                    if isinstance(item, str)]
        except Exception:
            return []

    def _publish_collection(self, root: Any, storePath: Any,
                            images: List[Tuple[str, str, tuple]]) -> None:
        """Make the store a collection of its finished images.

        ``images`` are ``(group path, detector name, stored shape)`` of the
        image groups this writer completed. Each is listed in the series, and
        ``OME/METADATA.ome.xml`` gets one OME-XML ``Image`` per series entry,
        in series order: the same document an OME-TIFF or HDF5 file of the
        recording carries. A single-file lapse adds its timepoint's images to
        the document the earlier timepoints left.

        Called once the images are complete, so an unfinished or aborted
        group is never listed. Never raises: the pixels and the per-image
        metadata are already written, and a store without the XML is still a
        valid collection.
        """
        try:
            already = self._series_paths(root)
            added = [image for image in images if image[0] not in already]
            for path, _detector, _shape in images:
                self._register_root_series(root, path)
            series = self._series_paths(root)
            if not isinstance(storePath, str) or not series:
                return
            folder = os.path.join(storePath, self._OME_GROUP)
            if not os.path.isdir(folder):
                return      # not a directory store: there is no file to write
            if len(series) > self.OME_XML_MAX_IMAGES:
                if len(series) - len(added) <= self.OME_XML_MAX_IMAGES:
                    # the image that crossed the cap: warn once per store
                    logger.warning(
                        f'Zarr: {storePath} holds more than '
                        f'{self.OME_XML_MAX_IMAGES} images; '
                        f'{self._OME_XML_NAME} is no longer updated (it lists '
                        f'the first images only). The series list and the '
                        f'metadata of every image group are still written.')
                return
            target = os.path.join(folder, self._OME_XML_NAME)

            documents: List[str] = []
            described = 0
            if already and os.path.isfile(target):
                with open(target, encoding='utf-8') as handle:
                    earlier = handle.read()
                described = _ome_model.ome_xml_image_count(earlier)
                documents.append(earlier)
            complete = described == len(already)
            if complete:
                for path, detector, shape in added:
                    meta = (self.omeMeta or {}).get(detector)
                    if meta is None:
                        complete = False
                        break
                    documents.append(_ome_model.build_ome_xml(
                        meta.padded_to(len(shape)), shape,
                        container=_ome_model.CONTAINER_ZARR))
            text = _ome_model.merge_ome_xml(documents) if (
                complete and documents) else None
            if text is None or _ome_model.ome_xml_image_count(text) != len(series):
                # One image per series entry or no document at all: a
                # document that skips an image would describe the wrong one.
                if os.path.isfile(target):
                    os.remove(target)
                logger.warning(
                    f'Zarr: {storePath} gets no {self._OME_XML_NAME}: not every '
                    f'image of the store has OME metadata.')
                return
            temporary = target + '.tmp'
            with open(temporary, 'w', encoding='utf-8') as handle:
                handle.write('<?xml version="1.0" encoding="UTF-8"?>\n' + text)
            os.replace(temporary, target)
        except Exception as e:
            logger.warning(
                f'Zarr: could not write the collection metadata of {storePath}: {e}')

    def _set_ngff_attrs(self, det_group: Any, detectorName: str, dataset: Any) -> None:
        """Write OME-NGFF 0.5 ``multiscales`` metadata onto the detector group.

        Spec-compliant standard layout: ``datasets[].path`` points at the existing
        ``data`` array (a relative path is allowed), so standard OME-Zarr readers
        resolve axes/pixel-size while ImSwitch's own readers (which still open
        ``data``) are unaffected. ImSwitch extras stay in ``metadata/`` and the
        legacy array attrs, never under ``ome``.
        """
        meta = (self.omeMeta or {}).get(detectorName)
        if meta is None:
            return
        try:
            det_group.attrs['ome'] = meta.ngff_ome_metadata(path='data', ndim=dataset.ndim)
        except Exception as e:
            logger.debug(f'Could not write OME-NGFF metadata for {detectorName}: {e}')
        try:
            # NGFF gives every axis a scale, so its 1.0 for ``t`` cannot say
            # "no interval known" the way a left-out TimeIncrement does. This
            # plain attribute says it; ImProcess reads it when it saves again.
            padded = meta.padded_to(dataset.ndim)
            if (not padded.time_interval_known
                    and any(axis.name == 't' for axis in padded.axes)):
                det_group.attrs['time_interval_known'] = False
        except Exception as e:
            logger.debug(f'Could not mark the time interval of {detectorName}: {e}')

    def _createDetectorGroup(self, root: Any, detectorName: str, dtype: Any,
                             attrs: Dict[str, Any], *, data: Any = None,
                             groupPath: str | None = None, writing: bool = False) -> Any:
        """Create structured Zarr detector group with ``data`` and ``metadata``."""
        parent = root
        if groupPath:
            parent = self._require_group(root, groupPath)

        det_group = self._require_group(parent, detectorName)
        if 'data' in det_group:
            raise ValueError(f'Zarr data array already exists for detector {detectorName}')

        if data is not None:
            data = np.asarray(data)
            if data.ndim == 2:
                data = data[np.newaxis, ...]
            spatialShape = data.shape[-2:]
            arrayKwargs = _storage.zarr_array_kwargs(
                self.profile, dtype, spatialShape, n_frames=data.shape[0])
            chunks = arrayKwargs.pop('chunks')
            dataset = self._create_array(
                det_group,
                'data',
                data=data,
                chunks=chunks,
                dtype=dtype,
                dimension_names=self._dimension_names(detectorName, data.ndim),
                compression=arrayKwargs,
            )
            dataset.attrs.update({
                key: self._zarr_attr_value(value) for key, value in self._storageAttrs(
                    dtype, spatialShape, data.shape[0]).items()})
        else:
            spatialShape = None
            dataset = None

        if dataset is None:
            raise ValueError('Zarr detector group creation requires data or streaming frames')

        dataset.attrs['detector_name'] = detectorName
        dataset.attrs['element_size_um'] = self._zarr_attr_value(
            framePixelSizeUm(self.detectorManager[detectorName])
        )
        dataset.attrs['axes'] = [name.upper()
                                 for name in self._dimension_names(detectorName, dataset.ndim)]
        dataset.attrs['writing'] = writing

        for key, value in self._layout_attrs(attrs).items():
            dataset.attrs[key] = self._zarr_attr_value(value)

        grouped = self._group_metadata_by_category(
            {key: value for key, value in attrs.items() if key not in self._layout_attrs(attrs)}
        )
        if grouped:
            meta_group = det_group.create_group('metadata')
            for category, cat_attrs in grouped.items():
                if category:
                    cat_group = meta_group.create_group(category)
                    self._set_attrs(cat_group, cat_attrs, category)
                else:
                    self._set_attrs(meta_group, cat_attrs, 'metadata')

        self._set_ngff_attrs(det_group, detectorName, dataset)
        return dataset

    def _createStreamingDetectorGroup(self, root: Any, detectorName: str,
                                      dtype: np.dtype, spatialShape: tuple, attrs: Dict[str, Any],
                                      groupPath: str | None = None) -> Any:
        parent = root
        if groupPath:
            parent = self._require_group(root, groupPath)

        det_group = self._require_group(parent, detectorName)
        if 'data' in det_group:
            raise ValueError(f'Zarr data array already exists for detector {detectorName}')

        arrayKwargs = _storage.zarr_array_kwargs(self.profile, dtype, spatialShape)
        chunks = arrayKwargs.pop('chunks')
        dataset = self._create_array(
            det_group,
            'data',
            shape=(0, *spatialShape),
            dtype=dtype,
            chunks=chunks,
            dimension_names=self._dimension_names(
                detectorName, 1 + len(spatialShape)
            ),
            compression=arrayKwargs,
        )
        dataset.attrs['detector_name'] = detectorName
        dataset.attrs['element_size_um'] = self._zarr_attr_value(
            framePixelSizeUm(self.detectorManager[detectorName])
        )
        dataset.attrs['axes'] = [name.upper()
                                 for name in self._dimension_names(detectorName, dataset.ndim)]
        dataset.attrs['writing'] = True
        # Committed-frames barrier for live readers: Zarr resizes the array
        # BEFORE writing frame data, so array.shape runs ahead of the data on
        # disk. This attr is updated AFTER each batch write, so a reader that
        # honours it never reads uninitialised chunks.
        dataset.attrs['recording:frames_committed'] = 0

        for key, value in self._layout_attrs(attrs).items():
            dataset.attrs[key] = self._zarr_attr_value(value)

        recording_attrs, other_attrs = self._split_recording_attrs(attrs)
        recording_attrs['detector_name'] = detectorName
        recording_attrs['dataset_path'] = (
            f'/{groupPath}/{detectorName}/data' if groupPath else f'/{detectorName}/data'
        )
        recording_attrs.setdefault('source_format', 'ZARR')
        recording_attrs.update({
            key.split(':', 1)[1]: value for key, value in self._storageAttrs(
                dtype, spatialShape).items()})
        for key, value in recording_attrs.items():
            try:
                dataset.attrs[f'recording:{key}'] = self._zarr_attr_value(value)
            except Exception as e:
                logger.debug(f'Could not save Zarr recording metadata {key}={value}: {e}')

        grouped = self._group_metadata_by_category(
            {
                key: value
                for key, value in other_attrs.items()
                if key not in self._layout_attrs(other_attrs)
            }
        )
        if grouped:
            meta_group = det_group.create_group('metadata')
            for category, cat_attrs in grouped.items():
                if category:
                    cat_group = meta_group.create_group(category)
                    self._set_attrs(cat_group, cat_attrs, category)
                else:
                    self._set_attrs(meta_group, cat_attrs, 'metadata')

        self._set_ngff_attrs(det_group, detectorName, dataset)

        # What the detector records beside its image (a trajectory's coverage).
        auxiliary = recording_auxiliary(self.detectorManager, detectorName)
        if auxiliary:
            for key, value in auxiliary['attrs'].items():
                dataset.attrs[key] = self._zarr_attr_value(value)
            for name, (array, arrayAttrs) in auxiliary['arrays'].items():
                array = np.asarray(array)
                extra = self._create_array(det_group, name, shape=array.shape,
                                           chunks=array.shape, dtype=array.dtype)
                extra[...] = array
                for key, value in arrayAttrs.items():
                    extra.attrs[key] = self._zarr_attr_value(value)
            for name, (shape, dtype, streamAttrs) in (auxiliary.get('streams') or {}).items():
                shape = tuple(int(n) for n in shape)
                stream = self._create_array(det_group, name, shape=(0, *shape),
                                            chunks=(1, *shape), dtype=np.dtype(dtype))
                for key, value in streamAttrs.items():
                    stream.attrs[key] = self._zarr_attr_value(value)
                self.__dict__.setdefault('_auxStreams', {}).setdefault(
                    detectorName, {})[name] = (stream, shape)
        return dataset

    @staticmethod
    def _split_recording_attrs(attrs: Dict[str, Any]) -> tuple[Dict[str, Any], Dict[str, Any]]:
        recording_attrs = {}
        other_attrs = {}
        for key, value in attrs.items():
            if isinstance(key, str) and key.startswith('recording:'):
                recording_attrs[key.split(':', 1)[1]] = value
            else:
                other_attrs[key] = value
        return recording_attrs, other_attrs

    def snap(self, images: Dict[str, np.ndarray],
             attrs: Dict[str, Dict[str, Any]] = None):
        attrs = attrs or {}
        storedShapes = {}
        with AsTemporaryFile(f'{self.filepath}.zarr') as path:
            store = self._make_store(path)
            root = zarr.group(store=store, overwrite=True)
            root.attrs['timestamp'] = time.time()
            root.attrs['rec_mode'] = 'snap'

            for channel, image in images.items():
                channel_attrs = self._snapshot_attrs(channel, attrs.get(channel, {}), image)
                self._createDetectorGroup(
                    root,
                    channel,
                    np.asarray(image).dtype,
                    channel_attrs,
                    data=image,
                )
                array = np.asarray(image)
                storedShapes[channel] = (
                    (1,) + array.shape if array.ndim == 2 else array.shape
                )
            self._publish_collection(root, path, [
                (channel, channel, tuple(shape))
                for channel, shape in storedShapes.items()])
            self._close_store(store)
            logger.info(f"Saved image to zarr store {path} with structured layout")
        return storedShapes
    
    def openStream(self, fileDests: Dict[str, Union[str, BytesIO]],
                   detectorNames: List[str], shapes: Dict[str, tuple],
                   attrs: Dict[str, Dict[str, Any]], *,
                   singleMultiDetectorFile: bool, singleLapseFile: bool,
                   saveMode: 'SaveMode') -> None:
        """Initialize Zarr streaming session.

        The first pass supports disk-backed stores. RAM-backed Zarr recording
        needs a separate MemoryStore policy because a Zarr directory cannot be
        represented by the existing BytesIO memory-recording signal contract.
        """
        if saveMode == SaveMode.RAM:
            raise NotImplementedError('Zarr RAM streaming is not supported yet')

        if not singleLapseFile:
            for detectorName in detectorNames:
                if str(detectorName).casefold() == self._OME_GROUP.casefold():
                    raise ValueError(
                        f'Cannot record the detector {detectorName!r} to Zarr: '
                        f'its image group would collide with the "{self._OME_GROUP}" '
                        f'group that lists the images of an OME-Zarr store (the '
                        f'name is compared without regard to case, as file systems '
                        f'may). Rename the detector in the setup file or record to '
                        f'HDF5 or OME-TIFF.')

        self._stores = {}
        self._roots = {}
        self._datasets = {}
        # Shared lapse stores may contain already sealed scanN groups. Never
        # remove such a directory on abort of one later timepoint.
        self._preexistingStores = {}
        self._singleLapseFile = bool(singleLapseFile)
        self._attrs = self._withSimulationAttrs(attrs)
        self._fileDests = fileDests
        self._currentFrames = {}
        self._groupPaths = {}
        self._dtypeWarned = set()  # Track detectors for which dtype mismatch was warned
        for detectorName in detectorNames:
            dest = fileDests[detectorName]
            if dest not in self._stores:
                self._preexistingStores[dest] = os.path.exists(dest)
                store = self._make_store(dest)
                self._stores[dest] = store
                root = zarr.group(store=store, overwrite=not singleLapseFile)
                root.attrs['timestamp'] = time.time()
                root.attrs['rec_mode'] = 'recording'
                self._roots[dest] = root

            if singleLapseFile:
                scanNum = 0
                scanGroup = f'scan{scanNum}'
                root = self._roots[dest]
                while scanGroup in root:
                    scanNum += 1
                    scanGroup = f'scan{scanNum}'
                self._groupPaths[detectorName] = scanGroup
            else:
                self._groupPaths[detectorName] = None

            self._currentFrames[detectorName] = 0
    
    def writeFrames(self, detectorName: str, frames: np.ndarray) -> None:
        """Write frames to Zarr dataset, lazily creating it from declared dtype."""
        if len(frames) == 0:
            return

        frames = np.asarray(frames)
        if frames.ndim == 2:
            frames = frames[np.newaxis, ...]

        if detectorName not in self._datasets:
            # Read the authoritative dtype from the detector (the contract's single source of truth)
            declared = self.detectorManager[detectorName].dtype
            # Everything after the leading frame axis belongs to one logical
            # detector frame. Scan-driven point detectors may include a
            # linestep plane axis: (N, S, Y, X).
            spatialShape = frames.shape[1:]
            
            root = self._roots.get(self._fileDests[detectorName])
            if root is None:
                raise RuntimeError(f'No Zarr root available for detector {detectorName}')
            # Create dataset with the DECLARED dtype (the contract), not frames.dtype
            self._datasets[detectorName] = self._createStreamingDetectorGroup(
                root,
                detectorName,
                declared,
                spatialShape,
                self._attrs[detectorName],
                groupPath=self._groupPaths[detectorName],
            )

        # Warn-once on dtype mismatch (loud alert, not silent)
        dataset = self._datasets[detectorName]
        if frames.dtype != dataset.dtype and detectorName not in self._dtypeWarned:
            logger.warning(
                f"ZarrStorer dtype mismatch for '{detectorName}': "
                f"declared={dataset.dtype}, actual frame={frames.dtype}. "
                f"Recording with declared dtype (frames will be cast). "
                f"This warning is shown once per detector per recording."
            )
            self._dtypeWarned.add(detectorName)

        # Append frames to dataset (cast happens on assignment if needed)
        it = self._currentFrames[detectorName]
        newSize = it + len(frames)
        dataset.resize((newSize, *dataset.shape[1:]))
        dataset[it:newSize, ...] = frames
        # Barrier AFTER the data: a reader seeing frames_committed=N is
        # guaranteed frames [0, N) are on disk, even though shape resized early.
        dataset.attrs['recording:frames_committed'] = newSize

        self._currentFrames[detectorName] += len(frames)
    
    def writeFrameAuxiliary(self, detectorName, carried):
        """Append what travelled with the frames just written to the
        detector's declared streams, one row per frame."""
        for name, (stream, shape) in self.__dict__.get('_auxStreams', {}).get(
                detectorName, {}).items():
            rows = auxiliary_stream_rows(carried, name, shape)
            start = stream.shape[0]
            stream.resize((start + len(rows), *shape))
            stream[start:start + len(rows), ...] = rows

    def recoverableFrameCounts(self):
        counts = {}
        for name, dataset in getattr(self, '_datasets', {}).items():
            try:
                counts[name] = int(dataset.attrs['recording:frames_committed'])
            except Exception:
                pass
        return counts

    def closePartialStream(self, currentFrames):
        for dataset in getattr(self, '_datasets', {}).values():
            try:
                dataset.attrs['recording:completion_outcome'] = 'stopped_early'
                dataset.attrs['recording:stop_reason'] = getattr(
                    self, '_stoppedEarlyReason', 'Recording finalization failed')
            except Exception as error:
                logger.warning(f'Zarr: could not mark interrupted output: {error}')
        for store in getattr(self, '_stores', {}).values():
            try:
                self._close_store(store)
            except Exception as e:
                logger.warning(f'Zarr: failed to close the store of a failed recording: {e}')

    def finalizeStream(self, currentFrames: Dict[str, int], filePaths: Dict[str, str],
                       recordingManager, saveMode: 'SaveMode') -> None:
        """Close Zarr stores and emit memory-recording signals when applicable."""
        finalized_attrs = self._finalize_recording_attrs(currentFrames)
        for detectorName, dataset in self._datasets.items():
            # Empty, or longer than what was committed: a write that failed
            # had already grown the array.
            committed = int(max(0, currentFrames[detectorName]))
            if dataset.shape[0] > committed:
                dataset.resize((committed, *dataset.shape[1:]))
            dataset.attrs['recording:frames_committed'] = int(
                max(0, currentFrames.get(detectorName, 0))
            )
            for key, value in finalized_attrs.get(detectorName, {}).items():
                if isinstance(key, str) and key.startswith("recording:"):
                    dataset.attrs[key] = self._zarr_attr_value(value)
            dataset.attrs['writing'] = False

        # A detector that delivered nothing has no array -- creation is lazy --
        # so the store it leaves behind said nothing at all about which
        # detector it was for or that a recording had been interrupted.
        for detectorName, dest in self._fileDests.items():
            if self._datasets.get(detectorName) is not None:
                continue
            if int(currentFrames.get(detectorName, 0)) > 0:
                continue
            root = self._roots.get(dest)
            if root is None:
                continue
            attrs = finalized_attrs.get(detectorName, {}) or {}
            try:
                root.attrs['recording:detector_name'] = str(detectorName)
                for key in (
                    'recording:planned_frames',
                    'recording:lapse_index',
                    'recording:num_timepoints',
                ):
                    if key in attrs:
                        root.attrs[key] = self._zarr_attr_value(attrs[key])
                root.attrs['recording:completion_outcome'] = 'stopped_early'
                root.attrs['recording:actual_frames'] = 0
            except Exception as error:
                logger.warning(
                    f'Zarr finalize: could not describe the empty recording '
                    f'for {detectorName!r}: {error}'
                )
            else:
                logger.info(
                    f'Recording for {detectorName!r} finalized with no frames; '
                    f'the store holds no image and is marked stopped_early.'
                )

        if saveMode == SaveMode.DiskAndRAM:
            for detectorName in self._datasets:
                filePath = filePaths[detectorName]
                name = os.path.basename(filePath)
                recordingManager.sigMemoryRecordingAvailable.emit(
                    name, self._roots[self._fileDests[detectorName]], filePath, True
                )

        # Last, when every image is complete: list them in the collection.
        try:
            finished: Dict[Any, list] = {}
            for detectorName, dataset in self._datasets.items():
                parent = self._groupPaths.get(detectorName)
                finished.setdefault(self._fileDests[detectorName], []).append((
                    f'{parent}/{detectorName}' if parent else detectorName,
                    detectorName, tuple(int(size) for size in dataset.shape)))
            for dest, images in finished.items():
                self._publish_collection(self._roots[dest], dest, images)
        except Exception as error:
            # The pixels are written; collection metadata never fails a recording.
            logger.warning(f'Zarr finalize: collection metadata not written: {error}')

        for store in self._stores.values():
            self._close_store(store)

    def streamPayloadInfo(self, detectorName, currentFrames):
        dataset = getattr(self, '_datasets', {}).get(detectorName)
        if dataset is None:
            return None
        parent = getattr(self, '_groupPaths', {}).get(detectorName)
        group = f'{parent}/{detectorName}' if parent else detectorName
        return StreamPayloadInfo(
            group=group,
            stored_shape=tuple(int(size) for size in dataset.shape),
            frame_axis_stored=True,
        )

    def abortStream(self, filePaths, fileDests, saveMode):
        """Discard only this writer's unfinished partition, not earlier scanN.

        A single-file lapse reuses the same Zarr directory across successive
        writer generations. Deleting it would destroy the already finalized
        timepoints. Remove only this generation's scan group(s), including its
        NGFF discovery entries. Non-shared stores retain destructive abort.
        """
        roots = getattr(self, '_roots', {})
        paths = getattr(self, '_groupPaths', {})
        destinations = getattr(self, '_fileDests', {})
        for dest, root in roots.items():
            groups = {paths.get(det) for det, path in destinations.items()
                      if path == dest and paths.get(det)}
            if not groups:
                continue
            for group in groups:
                try:
                    if group in root:
                        del root[group]
                except Exception as e:
                    logger.warning(f'Zarr abort: could not discard {dest}/{group}: {e}')
                    # An unremovable incomplete group remains non-finalized;
                    # continue writer teardown rather than risking earlier data.
            try:
                ome = dict(root.attrs.get('ome', {}) or {})
                if 'series' in ome:
                    ome['series'] = [entry for entry in ome['series']
                                     if not (isinstance(entry, dict) and
                                             any(str(entry.get('path', '')).startswith(group + '/')
                                                 for group in groups))]
                    root.attrs['ome'] = ome
            except Exception as e:
                logger.warning(f'Zarr abort: could not update NGFF series: {e}')
        remove_empty_shared = {
            dest for dest, root in roots.items()
            if (getattr(self, '_singleLapseFile', False)
                and not getattr(self, '_preexistingStores', {}).get(dest, True)
                and not list(root.keys()))
        }
        for store in getattr(self, '_stores', {}).values():
            try:
                self._close_store(store)
            except Exception as e:
                logger.warning(f'Zarr abort: failed to close store: {e}')
        for dest in set(destinations.values()):
            try:
                if not isinstance(dest, str) or not os.path.isdir(dest):
                    continue
                if not getattr(self, '_singleLapseFile', False):
                    shutil.rmtree(dest)
                elif dest in remove_empty_shared:
                    # Entirely new, still-empty shared store: no scientific
                    # timepoint exists to keep or advertise for discovery.
                    shutil.rmtree(dest)
            except Exception as e:
                logger.warning(f'Zarr abort: failed to remove empty store {dest}: {e}')


class HDF5Storer(Storer):
    """Storer for HDF5 format with structured layout.
    
    Snapshot layout:
        <file>.h5
          @imswitch_version (future)
          @timestamp
          @rec_mode = 'snap'
          <detectorName>/
            data              # (T, Y, X) or (Y, X), dtype from frame, gzip compressed
              @detector_name
              @element_size_um
            metadata/
              <category>/     # e.g., 'detector', 'lasers', 'scan'
                @key = value  # attrs within category

    Compression: the storage profile's (``storage_profiles``). The default
    profile is gzip with the shuffle filter, lossless and readable by
    Fiji/h5view; a recording kept only in memory (BytesIO) is uncompressed.
    """
    storageFormat = 'HDF5'

    def __init__(self, filepath, detectorManager, profile=None):
        """Initialize HDF5 storer.

        Args:
            filepath: Base path for output file (without extension)
            detectorManager: DetectorsManager instance
            profile: the :class:`~storage_profiles.StorageProfile` (default:
                     the Default profile, gzip with shuffle)
        """
        super().__init__(filepath, detectorManager, profile)

    @staticmethod
    def _set_hdf5_attr(target, key, value, context) -> None:
        """Write an HDF5 attribute, JSON-encoding values h5py can't store natively.

        h5py attrs only accept native scalar/array dtypes; a dict or ragged list
        (e.g. per-device ScanTTL timing maps) raises "Object dtype ... has no
        native HDF5 equivalent" and used to be dropped silently. JSON-encoding
        keeps the value round-trippable through SharedAttributes.fromHDF5File
        instead of losing it.
        """
        try:
            if key in target.attrs:
                attr_id = target.attrs.get_id(key)
                if attr_id.dtype.kind == "S" and isinstance(value, str):
                    value = value.encode("utf-8")
                if (attr_id.dtype.kind == "S" and isinstance(value, bytes)
                        and len(value) > attr_id.dtype.itemsize):
                    # modify() cuts a value to the attribute's fixed width
                    # without a word; recreate the attribute at the width the
                    # value needs instead.
                    del target.attrs[key]
                    target.attrs[key] = value
                else:
                    target.attrs.modify(key, value)
            else:
                target.attrs[key] = value
            return
        except Exception:
            pass
        try:
            target.attrs[key] = JSON_ATTR_PREFIX + json.dumps(value, default=str)
        except Exception as e:
            logger.debug(f'Could not save metadata {context}/{key}={value}: {e}')

    def _createDetectorGroup(self, h5file, detectorName, dtype, attrs, *,
                             maxshape=None, data=None, groupPath=None, ram=False):
        """Create structured HDF5 detector group with data and metadata.

        Creates the unified structured layout used by both snapshots and recordings:
            <groupPath>/<detectorName>/data           - dataset with compression
            <groupPath>/<detectorName>/metadata/      - grouped attributes

        Args:
            h5file: Open h5py.File
            detectorName: Name of detector (used as group name)
            dtype: Numpy dtype for data dataset
            attrs: Flat dict of metadata attributes (with ':'-separated keys)
            maxshape: If provided, creates extendable dataset (for streaming).
                      Should be (None, Y, X) for time-extendable recordings.
            data: If provided (and maxshape is None), creates fixed dataset from data.
            groupPath: Optional parent path (e.g., 'scan0' for lapse files).
                       Detector group created at <groupPath>/<detectorName>.
            ram: The file is kept in memory (BytesIO): written uncompressed,
                 whatever the storage profile says, and recorded as such.

        Returns:
            dataset: The created data dataset (for further writes)
        """
        # Create group hierarchy
        if groupPath:
            if groupPath not in h5file:
                parent = h5file.create_group(groupPath)
            else:
                parent = h5file[groupPath]
            det_group = parent.create_group(detectorName)
        else:
            det_group = h5file.create_group(detectorName)

        # Create data dataset
        if maxshape is not None:
            # Extendable dataset for streaming (start with 0 frames)
            shape = maxshape[1:]
            dataset = det_group.create_dataset(
                'data',
                shape=(0, *shape),
                maxshape=maxshape,
                dtype=dtype,
                **_storage.hdf5_dataset_kwargs(self.profile, dtype, shape, ram=ram),
            )
            attrs = {**attrs, **self._storageAttrs(dtype, shape, ram=ram)}
        else:
            # Fixed dataset from data (snapshot)
            if data is None:
                raise ValueError("Must provide either maxshape or data")
            # Ensure a leading logical-frame axis. This is exactly the kind of
            # change a reader cannot predict from the array it was handed, so
            # snap() reports the resulting shape back to the caller.
            if data.ndim == 2:
                data = data[np.newaxis, ...]
            dataset = det_group.create_dataset(
                'data',
                data=data,
                dtype=dtype,
                **_storage.hdf5_dataset_kwargs(
                    self.profile, dtype, data.shape[1:], n_frames=data.shape[0], ram=ram),
            )
            attrs = {**attrs, **self._storageAttrs(
                dtype, data.shape[1:], data.shape[0], ram=ram)}

        # Dataset-level metadata
        dataset.attrs['detector_name'] = detectorName
        dataset.attrs['element_size_um'] = self._elementSizeUm(detectorName, dataset.ndim)
        if data is not None:
            dataset.attrs["writing"] = False

        layout_attrs = self._layout_attrs(attrs)
        for key, value in layout_attrs.items():
            self._set_hdf5_attr(dataset, key, value, "acquisition-layout")

        recording_attrs, other_attrs = self._split_recording_attrs(attrs)
        if maxshape is not None or recording_attrs:
            if maxshape is not None:
                # These final fields must exist before SWMR is enabled. A live
                # reader may keep the file open during post-close finalization;
                # modifying existing attrs is safe, while creating new attrs
                # can block in HDF5. Blank outcome is normalized as absent.
                recording_attrs.setdefault("planned_partitions", 1)
                recording_attrs.setdefault("actual_frames", 0)
                recording_attrs.setdefault("actual_partitions", 0)
            recording_attrs['detector_name'] = detectorName
            recording_attrs['dataset_path'] = (
                f'/{groupPath}/{detectorName}/data' if groupPath else f'/{detectorName}/data'
            )
            recording_attrs.setdefault('source_format', 'HDF5')
            for key, value in recording_attrs.items():
                self._set_hdf5_attr(dataset, f'recording:{key}', value, 'recording')
            if maxshape is not None and "recording:completion_outcome" not in dataset.attrs:
                dataset.attrs.create(
                    "recording:completion_outcome",
                    np.bytes_(""),
                    dtype=COMPLETION_OUTCOME_ATTR_DTYPE,
                )

        # Group attrs by category and create metadata subgroups
        grouped = self._group_metadata_by_category(
            {key: value for key, value in other_attrs.items() if key not in layout_attrs}
        )

        if grouped:
            meta_group = det_group.create_group('metadata')
            for category, cat_attrs in grouped.items():
                if category:  # Non-empty category -> subgroup
                    cat_group = meta_group.create_group(category)
                    for key, value in cat_attrs.items():
                        self._set_hdf5_attr(cat_group, key, value, category)
                else:  # Empty category -> flat in metadata group
                    for key, value in cat_attrs.items():
                        self._set_hdf5_attr(meta_group, key, value, 'metadata')

        # Snapshot: shape is known now, so embed OME-XML. Streaming (maxshape)
        # defers to finalizeStream (frame count unknown here, and SWMR forbids
        # adding attrs once enabled).
        if data is not None:
            self._embed_ome_xml(det_group, detectorName, dataset.shape)

        return dataset

    def _elementSizeUm(self, detectorName, ndim) -> list:
        """Fiji ``element_size_um`` = spatial ``[z, y, x]`` pixel sizes.

        When OME metadata is available, spatial axes take their calibrated size
        from it — crucially the scan Z *step* rather than the detector's static
        Z pixel size, so a z-stack reads back with the right axial spacing. A
        recording without a Z axis (snap/timelapse) keeps the detector's Z pixel
        size in the leading slot; the time interval is a temporal quantity and
        does not belong in the spatial ``element_size_um``.
        """
        detector_px = framePixelSizeUm(self.detectorManager[detectorName])
        while len(detector_px) < 3:
            detector_px.insert(0, 1.0)
        meta = (self.omeMeta or {}).get(detectorName)
        if meta is None:
            return detector_px
        try:
            padded = meta.padded_to(ndim)
            by_name = {axis.name: scale for axis, scale in zip(padded.axes, padded.scale)}
        except Exception:
            return detector_px
        return [
            float(by_name.get('z', detector_px[0])),
            float(by_name.get('y', detector_px[1])),
            float(by_name.get('x', detector_px[2])),
        ]

    def _embed_ome_xml(self, group, detectorName, shape) -> None:
        """Embed the shared OME model as OME-XML (``ome_xml`` group attr) for
        logical metadata parity with OME-TIFF/OME-NGFF. HDF5 has no OME container
        standard, so this is a best-effort payload alongside Fiji ``element_size_um``;
        no reader auto-detects it. The document describes this HDF5 dataset,
        not a TIFF: ``MetadataOnly`` in place of ``TiffData`` blocks, ImSwitch
        as its creator, and the same typed fields an OME-TIFF gets.

        Also records the axis order as an explicit ``axes`` attr on the ``data``
        dataset (mirroring the Zarr storer and ImageJ/TIFF ``axes`` metadata).
        This is what lets the reader label a timelapse's leading axis ``T``
        instead of defaulting a 3D stack's first axis to ``C``.
        """
        meta = (self.omeMeta or {}).get(detectorName)
        if meta is None:
            return
        try:
            group.attrs['ome_xml'] = _ome_model.build_ome_xml(
                meta.padded_to(len(shape)), shape,
                container=_ome_model.CONTAINER_HDF5)
        except Exception as e:
            logger.debug(f'Could not embed OME-XML for {detectorName}: {e}')
        try:
            data_node = group.get('data')
            if data_node is not None:
                data_node.attrs['axes'] = meta.padded_to(len(shape)).axes_string
        except Exception as e:
            logger.debug(f'Could not write HDF5 axes attr for {detectorName}: {e}')

    @staticmethod
    def _split_recording_attrs(attrs: Dict[str, Any]) -> tuple[Dict[str, Any], Dict[str, Any]]:
        recording_attrs = {}
        other_attrs = {}
        for key, value in attrs.items():
            if isinstance(key, str) and key.startswith('recording:'):
                recording_attrs[key.split(':', 1)[1]] = value
            else:
                other_attrs[key] = value
        return recording_attrs, other_attrs

    def writeStack(self, path, detectorName, frames, attrs, *, recMode='recording'):
        """Write one whole stack of ``detectorName`` as a finished recording file.

        The same structured layout a streamed recording ends up with (the
        detector group, its ``data`` dataset with the ``recording:*`` and
        layout attributes, the categorised metadata groups, the OME payload
        when ``omeMeta`` is set), written in one go from frames already in
        memory. For a stack that was never streamed to disk -- the live
        reconstruction tool keeps its run's frames in RAM and saves them on
        request. ``attrs`` is the finished attribute block
        (:func:`recording_metadata.completed_recording_attrs`). Returns the
        stored shape.
        """
        data = np.asarray(frames)
        if data.ndim == 2:
            data = data[np.newaxis, ...]
        attrs = dict(attrs or {})
        self._set_ome_annotations(detectorName, attrs)
        with AsTemporaryFile(path) as tmpPath:
            with h5py.File(tmpPath, 'w') as file:
                file.attrs['timestamp'] = time.time()
                file.attrs['rec_mode'] = str(recMode)
                self._createDetectorGroup(file, detectorName, data.dtype, attrs, data=data)
        logger.info(f'Saved {detectorName} stack {tuple(data.shape)} to {path}')
        return tuple(data.shape)

    def snap(self, images: Dict[str, np.ndarray], attrs: Dict[str, Dict[str, str]] = None):
        """Save snapshot with structured HDF5 layout.

        Creates one file per detector with structured groups and lossless compression.
        """
        attrs = attrs or {}

        storedShapes = {}
        for channel, image in images.items():
            with AsTemporaryFile(f'{self.filepath}_{channel}.h5') as path:
                with h5py.File(path, 'w') as file:
                    # File-level metadata
                    file.attrs['timestamp'] = time.time()
                    file.attrs['rec_mode'] = 'snap'

                    # Create structured detector group using shared helper
                    channel_attrs = self._snapshot_attrs(channel, attrs.get(channel, {}), image)
                    self._createDetectorGroup(
                        file, channel, image.dtype, channel_attrs,
                        data=image
                    )
                    # The same leading frame axis _createDetectorGroup adds to
                    # a 2-D image. Reported, not left for a reader to deduce.
                    stored = np.asarray(image)
                    storedShapes[channel] = (
                        (1,) + stored.shape if stored.ndim == 2
                        else stored.shape
                    )

                logger.info(f"Saved snapshot to {path} with structured HDF5 layout")
    
        return storedShapes

    def openStream(self, fileDests, detectorNames, shapes, attrs, *,
                   singleMultiDetectorFile, singleLapseFile, saveMode):
        """Initialize HDF5 streaming session."""
        self._files = {}
        self._datasets = {}
        self._fileDests = fileDests
        self._shapes = shapes
        self._attrs = self._withSimulationAttrs(attrs)
        self._singleMultiDetectorFile = singleMultiDetectorFile
        self._singleLapseFile = singleLapseFile
        self._groupPaths = {}  # Track group paths for lapse files
        # Files that were already on disk when this session opened. A lapse
        # appends into one, and the timepoints already in it are complete
        # recordings that an abort of a *later* timepoint must not destroy.
        self._preexistingFiles = {
            dest for dest in fileDests.values()
            if isinstance(dest, str) and os.path.exists(dest)
        }
        self._saveMode = saveMode
        self._dtypeWarned = set()  # Track detectors for which dtype mismatch was warned
        self._swmr_enabled = set()  # Track files for which SWMR mode was enabled
        # Committed-frames barrier + completion marker for live SWMR readers.
        # SWMR forbids attribute writes after swmr_mode=True, but dataset
        # writes are allowed - so these live as 1-element datasets next to
        # 'data' instead of attrs (see writeFrames/finalizeStream).
        self._committedDatasets = {}
        self._completeDatasets = {}

        # RAM mode (BytesIO) writes uncompressed due to h5py instability, whatever
        # the storage profile says; the file records that it did.
        self._ram = saveMode == SaveMode.RAM

        # Open HDF5 files
        for detectorName in detectorNames:
            if singleMultiDetectorFile and len(self._files) > 0:
                # Reuse first file for all detectors
                self._files[detectorName] = list(self._files.values())[0]
            else:
                # Open new file (append mode for lapse files, write mode otherwise)
                mode = 'a' if singleLapseFile else 'w-'
                # Enable SWMR for disk-based streaming recordings
                # (not RAM mode, which uses BytesIO and doesn't support SWMR)
                if saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
                    self._files[detectorName] = h5py.File(
                        fileDests[detectorName], mode, libver=HDF5_STREAM_LIBVER
                    )
                else:
                    self._files[detectorName] = h5py.File(fileDests[detectorName], mode)

            # Determine group path for lapse files (structured: scan{N}/detector)
            if singleLapseFile:
                scanNum = 0
                scanGroup = f'scan{scanNum}'
                file = self._files[detectorName]
                while scanGroup in file:
                    scanNum += 1
                    scanGroup = f'scan{scanNum}'
                self._groupPaths[detectorName] = scanGroup
            else:
                self._groupPaths[detectorName] = None

            # Dataset creation is LAZY - deferred until first writeFrames call

    def writeFrames(self, detectorName, frames):
        """Write frames to HDF5 dataset, lazily creating structured group on first call."""
        if len(frames) == 0:
            return

        # Lazy dataset creation using structured layout
        if detectorName not in self._datasets:
            # Read the authoritative dtype from the detector (the contract's single source of truth)
            declared = self.detectorManager[detectorName].dtype
            
            # Derive spatial dims from the frame arrays themselves. The detector
            # .shape attribute is (X, Y) while frame arrays follow numpy's
            # (n, Y, X) convention, so using _shapes here would mis-broadcast
            # for non-square detectors.
            # Preserve all per-frame axes, including APD/PMT linesteps.
            spatialShape = frames.shape[1:]

            file = self._files[detectorName]
            groupPath = self._groupPaths[detectorName]

            # Create dataset with the DECLARED dtype (the contract), not frames.dtype
            dataset = self._createDetectorGroup(
                file, detectorName, declared, self._attrs[detectorName],
                maxshape=(None, *spatialShape),
                groupPath=groupPath,
                ram=self._ram,
            )
            
            dataset.attrs['writing'] = True
            self._datasets[detectorName] = dataset

            # Live-reader barrier: frames_committed is updated AFTER each data
            # write+flush, so a SWMR reader that honours it never reads ahead
            # of the data actually on disk. stream_complete is set at finalize
            # WHILE the SWMR handle is still open - unlike the writing attr,
            # which is rewritten via a post-close r+ reopen that a live SWMR
            # reader can never see. Both must exist before SWMR is enabled
            # (no new objects afterwards).
            det_group = dataset.parent
            self._committedDatasets[detectorName] = det_group.create_dataset(
                'frames_committed', shape=(1,), dtype=np.int64
            )
            self._completeDatasets[detectorName] = det_group.create_dataset(
                'stream_complete', shape=(1,), dtype=np.uint8
            )
            # What the detector records beside its image (a trajectory's
            # coverage): created here, before SWMR forbids new objects.
            auxiliary = recording_auxiliary(self.detectorManager, detectorName)
            if auxiliary:
                for key, value in auxiliary['attrs'].items():
                    dataset.attrs[key] = value
                for name, (array, arrayAttrs) in auxiliary['arrays'].items():
                    extra = det_group.create_dataset(name, data=np.asarray(array))
                    for key, value in arrayAttrs.items():
                        extra.attrs[key] = value
                # Streams grow with the frames; created now, as SWMR allows
                # resizing a dataset but not creating one.
                for name, (shape, dtype, streamAttrs) in (
                        auxiliary.get('streams') or {}).items():
                    shape = tuple(int(n) for n in shape)
                    stream = det_group.create_dataset(
                        name, shape=(0, *shape), maxshape=(None, *shape),
                        chunks=(1, *shape), dtype=np.dtype(dtype))
                    for key, value in streamAttrs.items():
                        stream.attrs[key] = value
                    self.__dict__.setdefault('_auxStreams', {}).setdefault(
                        detectorName, {})[name] = (stream, shape)

            # Enable SWMR mode after creating datasets and metadata
            # (SWMR forbids creating objects after swmr_mode=True)
            file_id = id(file)
            if self._saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM) and file_id not in self._swmr_enabled:
                file.flush()
                file.swmr_mode = True
                self._swmr_enabled.add(file_id)

        # Warn-once on dtype mismatch (loud alert, not silent)
        dataset = self._datasets[detectorName]
        if frames.dtype != dataset.dtype and detectorName not in self._dtypeWarned:
            logger.warning(
                f"HDF5Storer dtype mismatch for '{detectorName}': "
                f"declared={dataset.dtype}, actual frame={frames.dtype}. "
                f"Recording with declared dtype (frames will be cast). "
                f"This warning is shown once per detector per recording."
            )
            self._dtypeWarned.add(detectorName)

        # Append frames to structured dataset (cast happens on assignment if needed)
        currentSize = dataset.shape[0]
        newSize = currentSize + len(frames)
        dataset.resize(newSize, axis=0)
        dataset[currentSize:newSize, ...] = frames

        # Flush after each write so SWMR readers see growth
        if self._saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
            file = self._files[detectorName]
            file.flush()

        # Barrier AFTER the data is flushed: a reader seeing
        # frames_committed=N is guaranteed frames [0, N) are visible.
        committed = self._committedDatasets.get(detectorName)
        if committed is not None:
            committed[0] = newSize
            if self._saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
                self._files[detectorName].flush()
    
    def writeFrameAuxiliary(self, detectorName, carried):
        """Append what travelled with the frames just written to the
        detector's declared streams, one row per frame."""
        streams = self.__dict__.get('_auxStreams', {}).get(detectorName, {})
        for name, (stream, shape) in streams.items():
            rows = auxiliary_stream_rows(carried, name, shape)
            start = stream.shape[0]
            stream.resize(start + len(rows), axis=0)
            stream[start:start + len(rows), ...] = rows
        if streams and self._saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
            self._files[detectorName].flush()

    def finalizeStream(self, currentFrames, filePaths, recordingManager, saveMode):
        """Close HDF5 files and emit signals."""
        finalized_attrs = self._finalize_recording_attrs(currentFrames)
        pending_memory_signals = []
        pending_disk_memory_signals = []

        # Track dataset paths for updating writing attribute after SWMR close
        dataset_paths = {}
        for detectorName, dataset in self._datasets.items():
            if dataset is not None:
                dataset_paths[detectorName] = dataset.name

        # Finalize every detector dataset before closing any shared file handle.
        # In singleMultiDetectorFile mode multiple detector names point to the
        # same h5py.File; closing inside this loop invalidates later datasets.
        for detectorName, dataset in self._datasets.items():
            file = self._files[detectorName]
            # Remove empty datasets (if no frames captured), and frames past
            # the committed ones that a failed write had already grown.
            committedFrames = int(max(0, currentFrames[detectorName]))
            if dataset is not None and dataset.shape[0] > committedFrames:
                dataset.resize(committedFrames, axis=0)

            # Final barrier + completion marker, written while the SWMR handle
            # is still open so a live SWMR reader (which never sees the
            # writing=False attr rewritten after close) can terminate.
            committed = self._committedDatasets.get(detectorName)
            if committed is not None:
                committed[0] = int(max(0, currentFrames.get(detectorName, 0)))
            complete = self._completeDatasets.get(detectorName)
            if complete is not None:
                if dataset is not None:
                    final = finalized_attrs[detectorName]
                    for key in ('actual_frames', 'actual_partitions', 'completion_outcome'):
                        # These attributes are allocated before entering SWMR.
                        name = f'recording:{key}'
                        value = final[name]
                        if key == 'completion_outcome':
                            value = value.encode('ascii')
                        dataset.attrs.modify(name, value)
                complete[0] = 1
            if (committed is not None or complete is not None) and \
                    saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
                file.flush()

            # For RAM mode, we can directly modify attributes now (no SWMR).
            if saveMode == SaveMode.RAM and dataset is not None:
                dataset.attrs['writing'] = False
                for key, value in finalized_attrs.get(detectorName, {}).items():
                    if isinstance(key, str) and key.startswith("recording:"):
                        self._set_hdf5_attr(dataset, key, value, "recording")
                if currentFrames.get(detectorName, 0) >= 1:
                    self._embed_ome_xml(dataset.parent, detectorName, dataset.shape)
            
            # Emit signal for each detector (even in singleMultiDetectorFile mode).
            # RAM-backed BytesIO recordings are announced after their HDF5 file
            # handle is closed below, so consumers never see a half-finalized
            # in-memory file.
            if saveMode == SaveMode.RAM or saveMode == SaveMode.DiskAndRAM:
                filePath = filePaths[detectorName]
                name = os.path.basename(filePath)
                if saveMode == SaveMode.RAM:
                    pending_memory_signals.append(
                        (name, self._fileDests[detectorName], filePath, False)
                    )
                else:  # DiskAndRAM
                    pending_disk_memory_signals.append((name, filePath, True))

        # A detector that never delivered a frame has no dataset -- creation is
        # lazy -- so nothing above ran for it and the file it left behind said
        # nothing at all: not which detector, not that a recording had been
        # stopped, not how much of the plan was missing. Stamp the file itself,
        # so a stub is recognisable as an interrupted recording rather than as
        # a corrupt file.
        self._stamp_empty_files(currentFrames, finalized_attrs)

        # Only close/flush each unique file once (handles singleMultiDetectorFile mode).
        processed_files = set()
        for file in self._files.values():
            file_id = id(file)
            if file_id in processed_files:
                continue
            processed_files.add(file_id)

            if saveMode == SaveMode.RAM:
                file.close()
            elif saveMode == SaveMode.DiskAndRAM:
                file.flush()
                file.close()
            elif saveMode == SaveMode.Disk:
                file.close()

        # For disk-based SWMR recordings, reopen files to set writing=False
        # (cannot modify attributes while in SWMR mode)
        if saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
            paths_to_datasets = {}
            for detectorName, dataset_path in dataset_paths.items():
                filePath = filePaths[detectorName]
                paths_to_datasets.setdefault(filePath, []).append((detectorName, dataset_path))

            for filePath, entries in paths_to_datasets.items():
                # Reopen file in read/write mode (not SWMR) to update writing
                # attribute and embed OME-XML (both forbidden under SWMR).
                # This reopen can fail while a live reader holds a SWMR handle
                # on the file (e.g. improcess live reconstruction following
                # the recording) - HDF5 refuses attribute writes then. That
                # must not crash the recording teardown: live readers
                # terminate via the stream_complete marker written above, and
                # the completion gate accepts the marker as well.
                try:
                    with h5py.File(filePath, 'r+', libver=HDF5_STREAM_LIBVER) as f:
                        for detectorName, dataset_path in entries:
                            if dataset_path in f:
                                f[dataset_path].attrs['writing'] = False
                                for key, value in finalized_attrs.get(detectorName, {}).items():
                                    if isinstance(key, str) and key.startswith("recording:"):
                                        self._set_hdf5_attr(
                                            f[dataset_path], key, value, "recording"
                                        )
                                if currentFrames.get(detectorName, 0) >= 1:
                                    self._embed_ome_xml(
                                        f[dataset_path].parent, detectorName, f[dataset_path].shape)
                except OSError as e:
                    logger.warning(
                        f'HDF5 finalize: could not rewrite writing=False / embed '
                        f'OME-XML in {filePath} (a live reader may hold the file '
                        f'open): {e}. The stream_complete marker still marks the '
                        f'recording as finished.'
                    )

        if recordingManager is not None:
            for signalArgs in pending_memory_signals:
                recordingManager.sigMemoryRecordingAvailable.emit(*signalArgs)

            # DiskAndRAM should not keep the SWMR writer handle open after
            # finalization. Reopen read-only for in-app consumers; the saved file
            # is then a normal, completed HDF5 file for external viewers too.
            for name, filePath, savedToDisk in pending_disk_memory_signals:
                try:
                    if self._singleLapseFile:
                        # Every later timepoint of this lapse reopens this very
                        # path for append, and HDF5 refuses that while any read
                        # handle is open. The consumer keeps the handle for the
                        # life of the recording, so a read handle here made the
                        # next timepoint fail to open -- and the abort that
                        # followed removed the file, taking the timepoints
                        # already recorded with it. Hand over a detached copy,
                        # which is what the RAM mode gives consumers anyway.
                        with open(filePath, 'rb') as sourceFile:
                            readFile = h5py.File(BytesIO(sourceFile.read()), 'r')
                    else:
                        readFile = h5py.File(
                            filePath, 'r', libver=HDF5_STREAM_LIBVER
                        )
                except (OSError, MemoryError) as e:
                    logger.warning(f'HDF5 finalize: could not reopen {filePath} for memory hand-off: {e}')
                    continue
                recordingManager.sigMemoryRecordingAvailable.emit(
                    name, readFile, filePath, savedToDisk
                )

    def _stamp_empty_files(self, currentFrames, finalized_attrs) -> None:
        """Describe a file whose detectors delivered nothing."""
        stamped = set()
        for detectorName, file in self._files.items():
            if self._datasets.get(detectorName) is not None:
                continue
            if int(currentFrames.get(detectorName, 0)) > 0:
                continue
            if id(file) in stamped:
                continue
            stamped.add(id(file))
            attrs = finalized_attrs.get(detectorName, {}) or {}
            try:
                file.attrs['recording:detector_name'] = str(detectorName)
                for key in (
                    'recording:completion_outcome',
                    'recording:actual_frames',
                    'recording:planned_frames',
                    'recording:lapse_index',
                    'recording:num_timepoints',
                ):
                    if key in attrs:
                        self._set_hdf5_attr(file, key, attrs[key], 'recording')
                file.attrs['recording:completion_outcome'] = 'stopped_early'
                file.attrs['recording:actual_frames'] = 0
            except Exception as error:
                logger.warning(
                    f'HDF5 finalize: could not describe the empty recording '
                    f'for {detectorName!r}: {error}'
                )
            else:
                logger.info(
                    f'Recording for {detectorName!r} finalized with no frames; '
                    f'the file holds no image and is marked stopped_early.'
                )

    def recoverableFrameCounts(self):
        counts = {}
        for name, committed in getattr(self, '_committedDatasets', {}).items():
            try:
                counts[name] = int(committed[0])
            except Exception:
                pass
        return counts

    def closePartialStream(self, currentFrames):
        """Keep the file readable without certifying a failed acquisition.

        Only existing SWMR attributes and datasets are changed while the
        writer is open. If the interrupted outcome cannot be persisted, do
        not set the completion marker. Never shrink uncertain image data.
        """
        for detectorName, dataset in getattr(self, '_datasets', {}).items():
            try:
                complete = self._completeDatasets.get(detectorName)
                if complete is not None:
                    complete[0] = 0
                committed = self._committedDatasets.get(detectorName)
                if committed is not None and dataset is not None:
                    # Respect the last known committed extent, not the
                    # allocated shape (which may include an incomplete write).
                    dataset.attrs.modify('recording:actual_frames', int(committed[0]))
                    dataset.attrs.modify('recording:actual_partitions', 1)
                    dataset.attrs.modify('recording:completion_outcome', b'stopped_early')
                    if complete is not None:
                        complete[0] = 1
            except Exception as e:
                logger.warning(
                    f'HDF5: could not mark the failed stream of '
                    f'{detectorName!r}: {e}'
                )
        processed = set()
        for file in getattr(self, '_files', {}).values():
            if id(file) in processed:
                continue
            processed.add(id(file))
            try:
                file.close()
            except Exception as e:
                logger.warning(f'HDF5: failed to close the file of a failed recording: {e}')
        # A finalization exception may have occurred *after* closing handles.
        # Reopen only this generation's datasets and stamp the stop reason
        # where possible; leave earlier scanN groups untouched.
        for name, dest in getattr(self, '_fileDests', {}).items():
            if not isinstance(dest, str):
                continue
            group = getattr(self, '_groupPaths', {}).get(name)
            group = f'{group}/{name}' if group else name
            try:
                with h5py.File(dest, 'r+', libver=HDF5_STREAM_LIBVER) as file:
                    if group not in file or 'data' not in file[group]:
                        continue
                    node = file[group]
                    attrs = node['data'].attrs
                    attrs['writing'] = False
                    attrs['recording:completion_outcome'] = 'stopped_early'
                    attrs['recording:stop_reason'] = getattr(
                        self, '_stoppedEarlyReason', 'Recording finalization failed')
            except Exception as e:
                logger.warning(f'HDF5: could not stamp interrupted output {dest}: {e}')

    def abortStream(self, filePaths, fileDests, saveMode):
        """Close HDF5 files and remove this session's partial output.

        A single-lapse file is shared with the timepoints already recorded into
        it, which are complete and are not this session's to discard. Aborting
        one timepoint of a lapse therefore keeps the file and removes only the
        ``scanN`` group this session added to it; a file this session created
        is removed.
        """
        # The lapse group this session opened, per file (openStream picked a
        # scanN that did not exist yet, so all of it is this session's).
        sessionGroups = {}
        for detectorName, groupPath in getattr(self, '_groupPaths', {}).items():
            path = filePaths.get(detectorName)
            if groupPath and path:
                sessionGroups.setdefault(path, set()).add(groupPath)
        processed = set()
        for file in getattr(self, '_files', {}).values():
            if id(file) in processed:
                continue
            processed.add(id(file))
            try:
                file.close()
            except Exception as e:
                logger.warning(f'HDF5 abort: failed to close file: {e}')
        if saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
            preexisting = getattr(self, '_preexistingFiles', set())
            for path in set(filePaths.values()):
                if path in preexisting:
                    logger.info(
                        f'HDF5 abort: keeping {path}; it holds timepoints '
                        f'recorded before this one.'
                    )
                    # Left in place, the partial group reads as one more
                    # timepoint still being written (writing=True,
                    # stream_complete=0).
                    self._removeSessionGroups(path, sessionGroups.get(path, ()))
                    continue
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except Exception as e:
                    logger.warning(f'HDF5 abort: failed to remove {path}: {e}')

    @staticmethod
    def _removeSessionGroups(path, groupPaths) -> None:
        if not groupPaths:
            return
        try:
            with h5py.File(path, 'r+', libver=HDF5_STREAM_LIBVER) as file:
                for groupPath in sorted(groupPaths):
                    if groupPath in file:
                        del file[groupPath]
                        logger.info(
                            f'HDF5 abort: removed the aborted timepoint '
                            f'{groupPath!r} from {path}.'
                        )
        except Exception as e:
            logger.warning(
                f'HDF5 abort: could not remove the aborted timepoint '
                f'{sorted(groupPaths)} from {path}: {e}'
            )

    def streamPayloadInfo(self, detectorName, currentFrames):
        dataset = getattr(self, '_datasets', {}).get(detectorName)
        if dataset is None:
            return None
        parent = getattr(self, '_groupPaths', {}).get(detectorName)
        group = f'{parent}/{detectorName}' if parent else detectorName
        return StreamPayloadInfo(
            group=group,
            stored_shape=tuple(int(size) for size in dataset.shape),
            frame_axis_stored=True,
        )


class TiffStorer(Storer):
    """Storer for OME-TIFF.

    Snap writes a native OME-TIFF in one shot. Streaming writes a plain BigTIFF
    (per-frame contiguous appends -- no 4 GB limit) and embeds the OME-XML at
    finalize, once the frame count is known: tifffile's OME mode needs the full
    dimensional shape up front, which a stream doesn't have. The shared
    :class:`OmeImageMeta` (``self.omeMeta``) provides the axes/pixel-size; a
    minimal detector-derived meta is used as a fallback.

    Compression is the storage profile's: uncompressed by default; a
    compressed stream writes one page per frame (``contiguous`` appending is
    uncompressed only), described by the same OME-XML.
    """
    storageFormat = 'TIFF'

    def _meta_for(self, detectorName, image=None, n_frames=None):
        meta = (self.omeMeta or {}).get(detectorName)
        if meta is not None:
            return meta
        det = self.detectorManager[detectorName]
        if image is not None:
            n_frames = 1 if np.asarray(image).ndim == 2 else int(np.asarray(image).shape[0])
        mode = _ome.MODE_SNAP if (n_frames or 1) <= 1 else _ome.MODE_TIMELAPSE
        pix = framePixelSizeUm(det)
        py = pix[1] if len(pix) > 1 else 1.0
        px = pix[2] if len(pix) > 2 else py
        return _ome.build_ome_image_meta(
            detectorName, mode, n_frames or 1,
            pixel_size_yx_um=(py, px), dtype=det.dtype)

    @staticmethod
    def _with_attr_annotations(meta, detector_attrs):
        """Copy of ``meta`` with the detector's shared attrs merged into its
        OME annotations (never mutates -- ``self.omeMeta`` is shared across
        storers). HDF5/Zarr serialize the shared attributes natively; TIFF's
        equivalent is the MapAnnotation ``build_ome_xml`` emits, so without
        this the scan-axis provenance would be absent from OME-TIFF.

        The meta's own annotations win over the raw attrs: they hold the
        curated recording keys and a layout already adapted to what the file
        stores (a single-frame TIFF drops the frame axis), while the raw
        attrs still describe the plan.
        """
        annotations = getattr(meta, 'annotations', None)
        if not detector_attrs or annotations is None:
            return meta
        return dataclass_replace(
            meta, annotations={**detector_attrs, **annotations})

    def snap(self, images: Dict[str, np.ndarray], attrs: Dict[str, Dict[str, str]] = None):
        """Save snapshot as a native OME-TIFF (one shot, shape known)."""
        attrs = attrs or {}
        storedShapes = {}
        for channel, image in images.items():
            image = np.asarray(image)
            self._snapshot_attrs(channel, attrs.get(channel, {}), image)
            # OME-TIFF stores the array as handed over.
            storedShapes[channel] = image.shape
            writeKwargs = _storage.tiff_write_kwargs(self.profile)
            storage = self._storageAttrs(image.dtype, image.shape[-2:], 1 if image.ndim <= 2
                                         else int(image.shape[0]))
            channelAttrs = {**(attrs.get(channel) or {}), **storage}
            with AsTemporaryFile(f'{self.filepath}_{channel}.ome.tiff') as path:
                meta = self._meta_for(channel, image=image)
                tiff.imwrite(path, image, ome=True, bigtiff=True,
                             metadata=meta.tiff_metadata(image.shape), **writeKwargs)
                # tifffile's metadata mapping has no slot for arbitrary
                # key/values; rewrite the description with our own OME-XML
                # (same axes/sizes) carrying the layout annotations and the
                # shared attrs as a MapAnnotation. A metadata failure must
                # not cost the already-written image -- the native OME
                # description then stands.
                try:
                    stored_meta = self._with_attr_annotations(meta, channelAttrs)
                    tiff.tiffcomment(
                        path, _ome.build_ome_xml(
                            stored_meta.padded_to(image.ndim), image.shape))
                except Exception:
                    logger.error(
                        f'Could not embed the OME-XML of the OME-TIFF snapshot '
                        f'for "{channel}"; the image is saved with tifffile\'s '
                        f'native description only.',
                        exc_info=True,
                    )
                logger.info(f"Saved OME-TIFF snapshot to {path}")

        return storedShapes

    def openStream(self, fileDests, detectorNames, shapes, attrs, *,
                   singleMultiDetectorFile, singleLapseFile, saveMode):
        """Open one plain BigTIFF per detector; OME-XML is embedded at finalize."""
        self._writers = {}
        self._paths = {}
        self._spatial = {}            # detectorName -> per-frame shape
        self._dtypeWarned = set()
        # Kept for finalize: the OME-XML embedded there carries these shared
        # attributes as a MapAnnotation (TIFF's counterpart of the HDF5/Zarr
        # attribute serialization), completed with the recording's outcome.
        self._attrs = self._withSimulationAttrs(attrs)
        # Resolved once, here: the same arguments for every frame of the file.
        self._writeKwargs = _storage.tiff_write_kwargs(self.profile)
        for detectorName in detectorNames:
            path = fileDests[detectorName]
            self._paths[detectorName] = path
            # ome=False + plain BigTIFF: appended frame-by-frame with no size
            # cap. OME mode is deferred to finalize (it needs the full shape).
            self._writers[detectorName] = tiff.TiffWriter(path, ome=False, bigtiff=True)

    def writeFrames(self, detectorName, frames):
        """Append frames (2D contiguous) to the detector's BigTIFF."""
        if len(frames) == 0:
            return
        frames = np.asarray(frames)
        if frames.ndim == 2:
            frames = frames[np.newaxis, ...]

        declared = self.detectorManager[detectorName].dtype
        if frames.dtype != declared and detectorName not in self._dtypeWarned:
            logger.warning(
                f"TiffStorer dtype mismatch for '{detectorName}': "
                f"declared={declared}, actual frame={frames.dtype}. "
                f"Recording with declared dtype (frames will be cast). "
                f"This warning is shown once per detector per recording."
            )
            self._dtypeWarned.add(detectorName)
        if frames.dtype != declared:
            frames = frames.astype(declared)

        if detectorName not in self._spatial:
            # What the detector records beside its image (a trajectory's
            # coverage): its attributes go into the OME MapAnnotation, its
            # arrays into a sidecar TIFF each, written at finalize.
            auxiliary = recording_auxiliary(self.detectorManager, detectorName)
            if auxiliary:
                attrs = self._attrs.setdefault(detectorName, {})
                attrs.update(auxiliary['attrs'])
                self.__dict__.setdefault('_auxiliary', {})[detectorName] = auxiliary
        frameShape = tuple(int(s) for s in frames.shape[1:])
        if self._spatial.setdefault(detectorName, frameShape) != frameShape:
            # As HDF5/Zarr: one frame shape per file. Appended, the frames
            # would start a second series the OME-XML cannot describe.
            raise ValueError(
                f'TIFF recording of {detectorName!r} holds frames of shape '
                f'{self._spatial[detectorName]}, not {frameShape}'
            )
        tw = self._writers[detectorName]
        written = self.__dict__.setdefault('_framesWritten', {})
        # One contiguous (N,Y,X) series: write each 2D plane appended in place.
        compressed = self._writeKwargs
        for frame in frames:
            if not compressed:
                tw.write(frame, contiguous=True)
            else:
                # tifffile cannot append compressed data contiguously: every
                # frame is a page of its own. Only the first carries the
                # description finalize replaces with the OME-XML.
                first = written.get(detectorName, 0) == 0
                tw.write(frame, **({} if first else {'metadata': None}), **compressed)
            # Counted per frame: after a failed write, the frames of its batch
            # already in the file are described too.
            written[detectorName] = written.get(detectorName, 0) + 1

    def writeFrameAuxiliary(self, detectorName, carried):
        """Keep what travelled with the frames just written, for the
        detector's declared streams; each is a sidecar TIFF at finalize."""
        streams = ((self.__dict__.get('_auxiliary', {}).get(detectorName) or {})
                   .get('streams') or {})
        kept = self.__dict__.setdefault('_auxStreamRows', {}).setdefault(detectorName, {})
        for name, (shape, _dtype, _attrs) in streams.items():
            kept.setdefault(name, []).append(
                auxiliary_stream_rows(carried, name, tuple(int(n) for n in shape)))

    def finalizeStream(self, currentFrames, filePaths, recordingManager, saveMode):
        """Close writers, then embed OME-XML now that the frame count is known."""
        # The frames in the file. The same as the writer's count, except after
        # a failed write, which can leave part of its batch in the file.
        currentFrames = {
            **currentFrames, **(self.__dict__.get('_framesWritten') or {})
        }
        for detectorName, frameShape in getattr(self, '_spatial', {}).items():
            if int(currentFrames.get(detectorName, 0)) <= 0:
                continue
            try:
                self.__dict__.setdefault('_attrs', {}).setdefault(detectorName, {}).update(
                    self._storageAttrs(self.detectorManager[detectorName].dtype,
                                       frameShape))
            except Exception as error:
                # The image is on disk; losing this note must not lose the file.
                logger.warning(f'TIFF finalize: could not note the storage profile '
                               f'of {detectorName!r}: {error}')
        self._finalize_recording_attrs(currentFrames)
        errors = []
        for detectorName, tw in getattr(self, '_writers', {}).items():
            try:
                tw.close()
            except Exception as e:
                errors.append((
                    f'failed to close writer for "{detectorName}"', e
                ))
                logger.error(
                    f'TIFF finalize: failed to close writer for '
                    f'{detectorName}: {e}',
                    exc_info=True,
                )
        for detectorName, path in getattr(self, '_paths', {}).items():
            try:
                n = int(currentFrames.get(detectorName, 0))
                if n <= 0 or detectorName not in self._spatial:
                    continue
                frame_shape = self._spatial[detectorName]
                meta = self._meta_for(detectorName, n_frames=n)
                if n == 1 and len(meta.axes) == len(frame_shape):
                    self._collapse_layout_frame_axis(detectorName)
                    stored_meta = meta
                    shape = frame_shape
                else:
                    shape = (n, *frame_shape)
                    stored_meta = meta.padded_to(len(shape))
                stored_meta = self._with_attr_annotations(
                    stored_meta,
                    (getattr(self, '_attrs', None) or {}).get(detectorName))
                tiff.tiffcomment(path, _ome.build_ome_xml(stored_meta, shape))
                auxiliary = self.__dict__.get('_auxiliary', {}).get(detectorName) or {}
                for name, (array, arrayAttrs) in auxiliary.get('arrays', {}).items():
                    tiff.imwrite(auxiliary_tiff_path(path, name), np.asarray(array),
                                 description=json.dumps(_json_safe(arrayAttrs)))
                rows = self.__dict__.get('_auxStreamRows', {}).get(detectorName, {})
                for name, (_shape, _dtype, streamAttrs) in (
                        auxiliary.get('streams') or {}).items():
                    if rows.get(name):
                        tiff.imwrite(auxiliary_tiff_path(path, name),
                                     np.concatenate(rows[name], axis=0),
                                     description=json.dumps(_json_safe(streamAttrs)))
            except Exception as e:
                errors.append((
                    f'failed to embed OME-XML for "{detectorName}" at {path}',
                    e,
                ))
                logger.error(
                    f'Failed to embed OME-XML in {path}: {e}',
                    exc_info=True,
                )

        if errors:
            summary = '; '.join(
                f'{context}: {type(error).__name__}: {error}'
                for context, error in errors
            )
            raise RuntimeError(
                f'TIFF stream finalization failed ({len(errors)} error(s)): '
                f'{summary}'
            ) from errors[0][1]

    def streamPayloadInfo(self, detectorName, currentFrames):
        frame_shape = getattr(self, '_spatial', {}).get(detectorName)
        n_frames = int(currentFrames.get(detectorName, 0))
        if frame_shape is None or n_frames < 1:
            return None
        stored_shape = (
            tuple(frame_shape) if n_frames == 1
            else (n_frames, *tuple(frame_shape))
        )
        return StreamPayloadInfo(
            group=None,
            stored_shape=stored_shape,
            frame_axis_stored=n_frames > 1,
        )

    def recoverableFrameCounts(self):
        return dict(getattr(self, '_framesWritten', {}))

    def closePartialStream(self, currentFrames):
        for tw in getattr(self, '_writers', {}).values():
            try:
                tw.close()
            except Exception as e:
                logger.warning(f'TIFF: failed to close the file of a failed recording: {e}')

    def abortStream(self, filePaths, fileDests, saveMode):
        """Close any open writers and delete the partial file(s)."""
        for tw in getattr(self, '_writers', {}).values():
            try:
                tw.close()
            except Exception:
                pass
        candidates = set(filePaths.values())
        candidates.update(getattr(self, '_paths', {}).values())
        for path in candidates:
            try:
                if isinstance(path, str) and os.path.exists(path):
                    os.remove(path)
            except Exception as e:
                logger.warning(f'TIFF abort: failed to remove {path}: {e}')


class FailureKind(enum.Enum):
    """What kind of thing went wrong, so a caller can decide whether to go on.

    A caller that survives some failures and not others cannot work this out
    from a message string. Matching on text would be worse than not
    classifying at all: it would look like a policy while silently
    misclassifying anything reworded.

    Only ``WRITER`` is recoverable in the sense that the run producing the
    recording may sensibly continue without it — the measurement happened, the
    file did not. Everything else means the data itself is suspect.
    """

    #: Serialising or writing failed. Nothing is wrong with the acquisition.
    WRITER = 'writer'
    #: Frames were lost, late, or never arrived.
    ACQUISITION = 'acquisition'
    #: The scan producing the data failed, was refused, or timed out.
    SCAN = 'scan'
    #: A device faulted or was lost.
    HARDWARE = 'hardware'
    #: Not classified at the point it was raised. Treated as unrecoverable —
    #: the safe reading, since the alternative is continuing past something
    #: nobody understood.
    UNKNOWN = 'unknown'

    @property
    def recoverable(self) -> bool:
        """Whether a multi-point run may reasonably continue past this."""
        return self is FailureKind.WRITER


@dataclass(frozen=True)
class PayloadLocator:
    """Where one detector's recorded data actually ended up.

    A filename is not enough to find it again: grouped HDF5/Zarr needs the
    group, and separate files may have been de-duplicated against existing
    ones. This is filled in from what the writer reports **after
    finalisation**, never guessed at dispatch — ``snapImagePrev`` already had
    to learn that lesson, and returns its written paths for the same reason.
    """

    path: str
    detector: str
    group: Optional[str] = None
    axes: str = ''
    stored_axes: str = ''
    shape: Tuple[int, ...] = ()
    stored_shape: Tuple[int, ...] = ()
    generation: Optional[int] = None
    complete: bool = False

    def asdict(self) -> Dict:
        return {
            'path': self.path,
            'detector': self.detector,
            'group': self.group,
            'axes': self.axes,
            'stored_axes': self.stored_axes,
            'shape': list(self.shape),
            'stored_shape': list(self.stored_shape),
            'generation': self.generation,
            'complete': self.complete,
        }


class SaveMode(enum.Enum):
    Disk = 1
    RAM = 2
    DiskAndRAM = 3
    Numpy = 4


class SaveFormat(enum.Enum):
    HDF5 = 1
    TIFF = 2
    ZARR = 3


DEFAULT_STORER_MAP: Dict[str, Type[Storer]] = {
    SaveFormat.ZARR: ZarrStorer,
    SaveFormat.HDF5: HDF5Storer,
    SaveFormat.TIFF: TiffStorer
}


class RecordingManager(SignalInterface):
    """ RecordingManager handles single frame captures as well as continuous
    recordings of detector data. """
    sigRecordingStarted = Signal()
    sigRecordingEnded = Signal()
    sigRecordingFailed = Signal(str)
    # Internal identity-carrying companions. The legacy signals above remain
    # stable for plugins and the CommunicationChannel, while controllers that
    # can observe successive sessions use these to reject queued callbacks
    # from an older recording.
    sigRecordingStartedDetailed = Signal(int)
    sigRecordingEndedDetailed = Signal(int)
    sigRecordingFailedDetailed = Signal(str, int)
    #: message, generation, FailureKind value. The typed form; the two
    #: above stay for callers that only want to know that it failed.
    sigRecordingFailedTyped = Signal(str, int, str)
    #: Files a successful recording or a snap has written and closed:
    #: one :class:`~imswitch.imcontrol.model.recording_actions.FilesWritten`
    #: (paths on disk, kind ``recording`` or ``snap``, detectors, save format).
    #: The trigger of Preferences > After recording... Emitted after the
    #: writer has closed the files, on the thread that finished them. A
    #: recording that stopped early (it keeps what it recorded, marked
    #: ``stopped_early``) is announced with ``FilesWritten.stoppedEarly`` set,
    #: HDF5 and Zarr, one file or one per timepoint. Never for an aborted or
    #: failed recording, for a RAM-only one (no file exists), nor for a point
    #: of a single-file lapse until the lapse file is complete or stopped.
    sigFilesWritten = Signal(object)
    sigRecordingStalled = Signal(str)  # (detectorName) - emitted when watchdog detects zero-progress stall
    sigRecordingFrameNumUpdated = Signal(int)  # (frameNumber)
    sigRecordingTimeUpdated = Signal(int)  # (recTime)
    sigMemorySnapAvailable = Signal(
        str, np.ndarray, object, bool
    )  # (name, image, filePath, savedToDisk)
    sigMemoryRecordingAvailable = Signal(
        str, object, object, bool
    )  # (name, file, filePath, savedToDisk)

    # Defaults of the storage-profile state, so that a manager built without
    # __init__ (a test shell) behaves as one with the Default profile.
    _storageProfileName = _storage.DEFAULT_PROFILE_NAME
    _startChecks = ()
    _lapseProfile = None

    def __init__(self, detectorsManager, storerMap: Optional[Dict[str, Type[Storer]]] = None):
        super().__init__()
        self.__logger = initLogger(self)
        self.__storerMap = storerMap or DEFAULT_STORER_MAP
        # The name of the storage profile recordings and snaps are written with
        # (Options.recording.storageProfile); resolved when one starts.
        self._storageProfileName = _storage.DEFAULT_PROFILE_NAME
        # Callables returning why no file may be written now ("" when it may),
        # asked where the storage profile is resolved: before any recording or
        # snap that writes a file does anything (the metadata template's
        # required fields, say).
        self._startChecks = []
        # The profile a multi-timepoint lapse started with, so that editing or
        # switching profiles between its timepoints cannot change the files:
        # (saveFormat, recLapseTotal, profile), set at timepoint 0.
        self._lapseProfile = None
        self._memRecordings = {}  # { filePath: bytesIO }
        # Where the current single-file lapse is writing, resolved once at its
        # first timepoint: { requested base path: path actually opened }.
        self._lapseFilePaths = {}
        # Disk-HDF5 timelapse outputs remain invisible to Session until closed.
        self._hdf5Publication = Hdf5PublicationRegistry()
        self.__detectorsManager = detectorsManager
        self.__record = False
        self.__abort = False
        self.__activeDetectorNames = ()
        self.__acqStartedEvent = threading.Event()
        self.__acqStartFailed = False
        self.__recordingSignalLock = threading.Lock()
        self.__recordingGeneration = 0
        # Where each session's data actually landed, keyed by generation.
        # Filled by the worker once paths are resolved (they are de-duplicated
        # against existing files, so they cannot be predicted), and marked
        # complete only at writer finalisation.
        self.__payloadLocators = {}
        # (generation, reason) of the last session that ended itself before
        # its end and kept its frames; read by the Recording panel.
        self._stoppedEarly = (None, None)
        self._successfulPayloadGenerations = set()
        self._abortEmitSignal = False
        self.__endSignalEmitted = False
        self.__failureSignalEmitted = False
        self.__lastRecordingError = None
        # Scan-driven detectors publish one assembled frame only after the
        # scan has finished. Their no-frame watchdog is therefore anchored to
        # this completion time, not to recording arm time.
        self.__scanExpectedCompletionGeneration = None
        self.__scanExpectedCompletionTime = None
        self.__scanCompletionGeneration = None
        self.__scanCompletionTime = None
        self.__scanIdleS = 0.0
        self.__recordingWorker = None
        self.__thread = None
        self.__prepareRecordingThread()

    @property
    def storageProfileName(self) -> str:
        """The name of the storage profile new recordings and snaps use."""
        return self._storageProfileName

    def setStorageProfile(self, name) -> None:
        """Use the storage profile called ``name`` from the next recording or
        snap on (empty: Default). The name is not checked here: a name that no
        profile has -- a user profile deleted since it was chosen -- is
        refused, with the reason, when a recording or snap starts, never
        replaced by another profile."""
        self._storageProfileName = str(name).strip() if name else _storage.DEFAULT_PROFILE_NAME

    def addStartCheck(self, check) -> None:
        """Ask ``check()`` before every recording or snap that writes a file;
        a non-empty answer refuses it with that reason
        (:class:`~storage_profiles.StorageRefusedError`), before any detector
        is armed or file created. Memory-only save modes (RAM, Numpy) write
        no file and are not asked."""
        self._startChecks = [*self._startChecks, check]

    @staticmethod
    def _writesAFile(saveMode) -> bool:
        return saveMode not in (SaveMode.RAM, SaveMode.Numpy)

    def _runStartChecks(self) -> None:
        for check in list(self._startChecks):
            why = str(check() or "")
            if why:
                self.__logger.warning(why)
                raise _storage.StorageRefusedError(why)

    def resolveStorageProfile(self, saveFormat, saveMode=None, detectorNames=None,
                              startChecked=False) -> '_storage.StorageProfile':
        """The profile to write a ``saveFormat`` file with, checked usable.

        Called before a recording or snap does anything, so an unusable choice
        (an unknown name, a codec this format or installation cannot write, a
        chunk size above the cap for one of ``detectorNames``) refuses it with
        the reason and leaves no file. Raises StorageRefusedError (a
        RuntimeError).
        The start checks (the metadata template) are asked here for a save
        mode that writes a file, unless ``startChecked``: the caller asked once
        for a whole series (a lapse, a tiling, an armed EtSTED run) and only
        that outcome applies to its parts.
        ``saveMode`` RAM: HDF5 kept in memory is uncompressed, so needs no codec.
        ``detectorNames``: the detectors of a streaming recording; their frame
        shape and dtype are checked against the chunk cap
        (:data:`storage_profiles.MAX_CHUNK_BYTES`).
        """
        if not startChecked and self._writesAFile(saveMode):
            self._runStartChecks()
        try:
            profile = _storage.resolve_profile(self._storageProfileName)
            ok, why = _storage.availability(
                profile, getattr(saveFormat, 'name', saveFormat),
                ram=(saveMode == SaveMode.RAM))
            # TIFF has no chunks: the cap concerns HDF5 and Zarr only.
            if (ok and detectorNames and saveMode != SaveMode.RAM
                    and getattr(saveFormat, 'name', saveFormat) != 'TIFF'):
                why = self.__chunkSizeProblem(profile, detectorNames)
                ok = not why
        except _storage.StorageProfileError as error:
            ok, why = False, str(error)
        if not ok:
            why = why if why.rstrip().endswith('.') else why.rstrip() + '.'
            message = (f'{why} Choose another storage profile (the Default profile '
                       f'always works).')
            self.__logger.warning(message)
            raise _storage.StorageRefusedError(message)
        return profile

    def __chunkSizeProblem(self, profile, detectorNames) -> str:
        if isinstance(detectorNames, str):
            detectorNames = (detectorNames,)
        try:
            detectorNames = tuple(dict.fromkeys(detectorNames))
        except TypeError:
            return ''   # the selection's own validation reports this
        for detectorName in detectorNames:
            try:
                detector = self.__detectorsManager[detectorName]
                shape = tuple(int(n) for n in detector.shape)
                dtype = np.dtype(detector.dtype)
            except Exception:  # noqa: BLE001 - unknown shape: the writer's own check stands
                continue
            why = _storage.chunk_size_problem(profile, dtype, shape)
            if why:
                return f'{detectorName}: {why}'
        return ''

    def __del__(self):
        try:
            self.endRecording(emitSignal=False, wait=True)
        except Exception:
            # Destructors must not leak cleanup failures as an ignored
            # exception. Explicit endRecording()/abortRecording() calls still
            # surface the same failure to their caller.
            pass
        if hasattr(super(), '__del__'):
            super().__del__()

    def __prepareRecordingThread(self):
        if self.__thread is not None:
            self.__quitRecordingThread()
            self.__waitForRecordingThread()
        self.__recordingWorker = RecordingWorker(self)
        self.__thread = Thread()
        self.__recordingWorker.moveToThread(self.__thread)
        self.__thread.started.connect(self.__recordingWorker.run)

    def __quitRecordingThread(self):
        """Request QThread shutdown, tolerating a deleted retained wrapper."""
        if (
            isinstance(self.__thread, QtCore.QThread)
            and sip.isdeleted(self.__thread)
        ):
            return
        try:
            self.__thread.quit()
        except RuntimeError:
            if (
                isinstance(self.__thread, QtCore.QThread)
                and sip.isdeleted(self.__thread)
            ):
                return
            raise

    def __waitForRecordingThread(self):
        """Wait for the owned QThread without ever blocking indefinitely."""
        if isinstance(self.__thread, QtCore.QThread):
            # A completed ImSwitch Thread may already have been deleteLater'd
            # while its Python wrapper is still retained by this manager. The
            # framework's unbounded wait() treats that as stopped; mirror that
            # behavior before invoking Qt's bounded C++ method.
            if sip.isdeleted(self.__thread):
                return
            try:
                stopped = QtCore.QThread.wait(
                    self.__thread, RECORDING_THREAD_STOP_TIMEOUT_MS
                )
            except RuntimeError:
                if sip.isdeleted(self.__thread):
                    return
                raise
            if not stopped:
                raise TimeoutError(
                    'Recording worker did not stop within 30 seconds'
                )
            return
        # Lightweight test/fallback thread implementations are synchronous.
        self.__thread.wait()

    @property
    def record(self):
        """ Whether a recording is currently being recorded. """
        return self.__record

    @property
    def aborting(self):
        """Whether the current recording was explicitly interrupted."""
        return self.__abort

    @property
    def detectorsManager(self):
        return self.__detectorsManager

    def shutdownComplete(self) -> bool:
        """Whether producer and writer workers have both left their run loops."""
        if self.__record:
            return False
        thread = self.__thread
        if thread is not None:
            try:
                if (
                    isinstance(thread, QtCore.QThread)
                    and sip.isdeleted(thread)
                ):
                    threadRunning = False
                else:
                    threadRunning = bool(thread.isRunning())
            except RuntimeError:
                threadRunning = False
            except Exception:
                return False
            if threadRunning:
                return False

        worker = self.__recordingWorker
        writer = getattr(worker, '_writerThread', None)
        if writer is not None:
            try:
                if writer.is_alive():
                    return False
            except Exception:
                return False
            # Reap the retained identity only after termination is proven.
            # A timed-out finish/abort deliberately leaves it here so a new
            # recording cannot overwrite an orphan that may still own files.
            if getattr(worker, '_writerThread', None) is writer:
                worker._writerThread = None
        return True

    def __normalizeDetectorNames(self, detectorNames):
        """Materialize, de-duplicate and validate a detector selection."""
        if isinstance(detectorNames, str):
            detectorNames = (detectorNames,)
        try:
            normalized = tuple(dict.fromkeys(detectorNames))
        except TypeError as e:
            raise ValueError(
                'detectorNames must be an iterable of hashable detector names'
            ) from e
        if not normalized:
            raise ValueError('No detectors to record specified')

        # Resolve every name before mutating recording state. This makes an
        # invalid selection fail synchronously instead of leaving record=True
        # for a worker that can never acquire its detector.
        for detectorName in normalized:
            self.__detectorsManager[detectorName]
        return normalized

    @staticmethod
    def __layoutFrameCount(layout):
        if layout.payload_kind != PAYLOAD_DETECTOR_FRAME_STREAM:
            return None
        if layout.recorded_event_spans is not None:
            return sum(
                span.count * span.repeats
                for span in layout.recorded_event_spans
            )
        return math.prod(loop.count for loop in layout.event_loops)

    def __normalizeAcquisitionLayouts(
        self,
        acquisitionLayouts,
        detectorNames,
        recMode,
        recFrames,
        numCamTTL,
        attrs=None,
    ):
        """Canonicalize and cross-check layouts before opening any writer."""
        if acquisitionLayouts is None:
            return {}
        try:
            supplied = dict(acquisitionLayouts)
        except (TypeError, ValueError) as error:
            raise TypeError(
                'acquisitionLayouts must be a detector-to-layout mapping'
            ) from error

        unknown = set(supplied) - set(detectorNames)
        if unknown:
            raise ValueError(
                'Acquisition layouts were supplied for unselected detectors: '
                f'{sorted(unknown)}'
            )

        normalized = {}
        for detectorName, rawLayout in supplied.items():
            if isinstance(rawLayout, AcquisitionLayout):
                layout = rawLayout
            elif isinstance(rawLayout, (str, bytes, bytearray)):
                layout = decode_acquisition_layout(rawLayout)
            else:
                raise TypeError(
                    f'Acquisition layout for {detectorName!r} must be an '
                    'AcquisitionLayout or encoded JSON'
                )

            issues = list(validate_acquisition_layout(layout))
            if layout.detector != detectorName:
                issues.append(
                    LayoutIssue(
                        'error',
                        'DETECTOR_MISMATCH',
                        f'Layout detector {layout.detector!r} does not match '
                        f'mapping key {detectorName!r}',
                        'detector',
                    )
                )

            if recMode in (RecMode.ScanOnce, RecMode.ScanLapse):
                detector = self.__detectorsManager[detectorName]
                scanDriven = bool(getattr(detector, 'isScanDriven', False))
                expectedKind = (
                    PAYLOAD_ASSEMBLED_IMAGE
                    if scanDriven else PAYLOAD_DETECTOR_FRAME_STREAM
                )
                if layout.payload_kind != expectedKind:
                    issues.append(
                        LayoutIssue(
                            'error',
                            'DETECTOR_PAYLOAD_MISMATCH',
                            f'Detector {detectorName!r} requires '
                            f'{expectedKind!r}, got {layout.payload_kind!r}',
                            'payload_kind',
                        )
                    )

                producerPositions = scan_position_count(layout)
                if producerPositions is None:
                    # Loop kinds are an open vocabulary. A layout using a kind
                    # this version cannot classify must not be rejected before
                    # a writer opens merely because the unknown loop was
                    # assumed to advance the scan.
                    self.__logger.info(
                        f'Skipping the scan-position cross-check for '
                        f'{detectorName!r}: its layout uses a loop kind this '
                        f'version cannot classify as positional.'
                    )
                elif recFrames is not None and producerPositions != int(recFrames):
                    issues.append(
                        LayoutIssue(
                            'error',
                            'SCAN_POSITION_COUNT_MISMATCH',
                            f'Layout describes {producerPositions} scan '
                            f'positions but recFrames is {recFrames}',
                            'event_loops',
                        )
                    )

                plannedFrames = self.__layoutFrameCount(layout)
                if plannedFrames is not None:
                    if plannedFrames <= 0:
                        issues.append(
                            LayoutIssue(
                                'error',
                                'EMPTY_FRAME_SELECTION',
                                'A selected detector must record at least one frame',
                                'recorded_event_spans',
                            )
                        )
                    elif (
                        producerPositions is not None
                        and producerPositions > 0
                        and plannedFrames % producerPositions == 0
                    ):
                        layoutPulses = plannedFrames // producerPositions
                        declared = (numCamTTL or {}).get(detectorName)
                        if declared is None and not scanDriven:
                            # The producer and this gate both used to default
                            # an undeclared detector to one pulse per position,
                            # so the check below compared a default with
                            # itself and a free-running camera was recorded as
                            # a certain, complete scan.
                            issues.append(
                                LayoutIssue(
                                    'error',
                                    'DETECTOR_PULSES_UNDECLARED',
                                    f'The scan declares no TTL pulse per '
                                    f'position for detector {detectorName!r} '
                                    f'(getNumCamTTL has no entry), so its '
                                    f'frames cannot be tied to scan '
                                    f'positions. Gate it in the scan, '
                                    f'deselect it, or record it in a '
                                    f'non-scan mode.',
                                    'recorded_event_spans',
                                )
                            )
                        elif declared is not None and layoutPulses != int(declared):
                            issues.append(
                                LayoutIssue(
                                    'error',
                                    'DETECTOR_PULSE_COUNT_MISMATCH',
                                    f'Layout selects {layoutPulses} detector '
                                    f'frame(s) per scan position but numCamTTL '
                                    f'is {int(declared)}',
                                    'recorded_event_spans',
                                )
                            )
                    elif producerPositions is not None and producerPositions > 0:
                        # A per-expanded-line mask can select a frame count
                        # that is not a multiple of the position count; that
                        # is legitimate, but the pulse cross-check cannot run
                        # on it and used to say nothing at all.
                        self.__logger.warning(
                            f'Skipping the pulses-per-position cross-check for '
                            f'{detectorName!r}: the layout selects '
                            f'{plannedFrames} frame(s) over {producerPositions} '
                            f'scan position(s), which is not a whole number of '
                            f'pulses per position (numCamTTL says '
                            f'{(numCamTTL or {}).get(detectorName)!r}).'
                        )

            self.__reportLayoutDisagreements(
                detectorName, layout, (attrs or {}).get(detectorName)
            )

            errors = tuple(
                issue for issue in issues if issue.severity == 'error'
            )
            if errors:
                raise AcquisitionLayoutError(
                    f'Invalid acquisition layout for {detectorName!r}',
                    errors,
                )
            # Encoding here enforces the common inline-size budget before
            # __prepareRecordingThread can create a writer or destination.
            encode_acquisition_layout(layout)
            normalized[detectorName] = layout
        return normalized

    def __reportLayoutDisagreements(self, detectorName, layout, detectorAttrs):
        """Log where the layout and the legacy attributes describe differently.

        Both are still written, so this is the window in which a producer bug
        is cheap to find: if the layout disagrees with the attributes recorded
        beside it, one of them is wrong, and today a reader can pick either.
        Nothing is failed on a disagreement -- the legacy attributes are on
        their way out and are not worth blocking a measurement over.
        """
        if not isinstance(detectorAttrs, dict):
            return
        loops = {loop.kind: loop for loop in layout.event_loops}
        expected = {
            'ScanTTL:Nx': getattr(loops.get('scan_x'), 'count', None),
            'ScanTTL:Ny': getattr(loops.get('scan_y'), 'count', None),
            'ScanTTL:n_linesteps': getattr(loops.get('condition'), 'count', None),
        }
        for key, derived in expected.items():
            if derived is None or key not in detectorAttrs:
                continue
            try:
                recorded = int(detectorAttrs[key])
            except (TypeError, ValueError):
                continue
            if recorded != derived:
                self.__logger.warning(
                    f'Acquisition layout for {detectorName!r} implies '
                    f'{key}={derived}, but the recording writes {recorded}. '
                    f'One of the two descriptions of this scan is wrong.'
                )

    def startRecording(self, detectorNames, recMode, savename, saveMode, attrs,
                       saveFormat=SaveFormat.HDF5, singleMultiDetectorFile=False, singleLapseFile=False,
                       recFrames=None, recTime=None, numCamTTL=None, stallTimeout=None,
                       recLapseTotal=1, recLapseIndex=0, scanDims=None,
                       scanStepSizes=None, recLapseIntervalS=None,
                       recLapseScheduledTime=None, acquisitionLayouts=None,
                       holdUntilScanBoundary=False):
        """ Starts a recording with the specified detectors, recording mode,
        file name prefix and attributes to save to the recording per detector.
        In SpecFrames mode, recFrames (the number of frames) must be specified,
        and in SpecTime mode, recTime (the recording time in seconds) must be
        specified.

        Disk-only HDF5 single-file camera/scan lapses remain staged until the
        operation's terminal. Callers driving this manager directly must call
        :meth:`publishPendingHdf5Lapse` once the entire lapse has stopped and
        its writer has finished, including when a later point fails. Do not
        publish between points. RecordingController normally owns this step.

        Args:
            stallTimeout: Maximum seconds without frame progress before aborting
                         (None uses DEFAULT_STALL_TIMEOUT). Watchdog only applies
                         to streaming recording, not snap().
            recLapseTotal: Total timepoints in the lapse (default 1 for non-lapse).
            recLapseIndex: 0-based index of this stack within the lapse (default 0).
            recLapseIntervalS: Requested camera-lapse interval in seconds.
            recLapseScheduledTime: ISO-8601 planned start for this timepoint.
            acquisitionLayouts: Optional synthetic or producer-authored
                ``{detector: AcquisitionLayout}`` mapping. Layouts are
                canonicalized and cross-checked before a writer is opened.
            holdUntilScanBoundary: A scan-bound recording only. The producer
                discards every frame it reads until :meth:`markScanBoundary`
                is called, which the scan's owner does after the detectors are
                armed and BEFORE the scan's first trigger. Frames that reach
                the recording between its own arming and the scan (a late
                frame of the previous scan, a stray trigger) are then not
                frame 0 of the file. The number discarded is written as
                ``recording:pre_scan_frames_discarded``.
        """

        self.__logger.info('Starting recording')
        if self.__record:
            raise RuntimeError('Cannot start a new recording while one is active')
        if not self.shutdownComplete():
            raise RuntimeError(
                'Cannot start a new recording while the previous producer or '
                'writer is still shutting down'
            )

        # Admitted before anything changes: refused while a device reconnects.
        from imswitch.imcontrol.model.devices.acquisition_gate import (
            AcquisitionBlockedError,
            get_acquisition_gate,
        )
        gate = get_acquisition_gate()
        try:
            acquisitionTicket = gate.admit('recording')
        except AcquisitionBlockedError as exc:
            raise RuntimeError(f'Cannot start a recording: {exc}') from None
        try:
            return self.__startRecordingAdmitted(
                gate, acquisitionTicket, detectorNames, recMode, savename, saveMode,
                attrs, saveFormat, singleMultiDetectorFile, singleLapseFile, recFrames,
                recTime, numCamTTL, stallTimeout, recLapseTotal, recLapseIndex,
                scanDims, scanStepSizes, recLapseIntervalS, recLapseScheduledTime,
                acquisitionLayouts, holdUntilScanBoundary)
        except BaseException:
            if getattr(self.__recordingWorker, 'acquisitionTicket', None) is not acquisitionTicket:
                gate.release(acquisitionTicket)      # the worker never took it over
            raise

    def __startRecordingAdmitted(self, gate, acquisitionTicket, detectorNames, recMode,
                                 savename, saveMode, attrs, saveFormat,
                                 singleMultiDetectorFile, singleLapseFile, recFrames,
                                 recTime, numCamTTL, stallTimeout, recLapseTotal,
                                 recLapseIndex, scanDims, scanStepSizes,
                                 recLapseIntervalS, recLapseScheduledTime,
                                 acquisitionLayouts, holdUntilScanBoundary=False):
        # Before anything changes: an unusable storage profile refuses here.
        # A lapse resolves it once, at its first timepoint, and keeps it: a
        # profile edited, switched or deleted meanwhile must not change the
        # codec between timepoints (or inside one single-file lapse).
        detectorNames = self.__normalizeDetectorNames(detectorNames)
        pinned = self._lapseProfile
        if (recLapseTotal and recLapseTotal > 1 and recLapseIndex and pinned is not None
                and pinned[:2] == (saveFormat, recLapseTotal)):
            # later timepoint: the profile and the start checks (metadata
            # template) were settled at the first one; only that outcome applies
            storageProfile = pinned[2]
        else:
            storageProfile = self.resolveStorageProfile(saveFormat, saveMode, detectorNames)
            self._lapseProfile = ((saveFormat, recLapseTotal, storageProfile)
                                  if recLapseTotal and recLapseTotal > 1 else None)
        acquisitionLayouts = self.__normalizeAcquisitionLayouts(
            acquisitionLayouts,
            detectorNames,
            recMode,
            recFrames,
            numCamTTL,
            attrs,
        )
        self.__prepareRecordingThread()
        self.__recordingWorker.detectorNames = detectorNames
        self.__recordingWorker.recMode = recMode
        self.__recordingWorker.savename = savename
        self.__recordingWorker.saveMode = saveMode
        self.__recordingWorker.saveFormat = saveFormat
        self.__recordingWorker.storageProfile = storageProfile
        self.__recordingWorker.attrs = attrs
        self.__recordingWorker.recFrames = recFrames
        self.__recordingWorker.numCamTTL = numCamTTL
        self.__recordingWorker.recTime = recTime
        self.__recordingWorker.singleMultiDetectorFile = singleMultiDetectorFile
        self.__recordingWorker.singleLapseFile = singleLapseFile
        self.__recordingWorker.recLapseTotal = recLapseTotal
        self.__recordingWorker.recLapseIndex = recLapseIndex
        self.__recordingWorker.scanDims = scanDims
        self.__recordingWorker.scanStepSizes = scanStepSizes
        self.__recordingWorker.recLapseIntervalS = recLapseIntervalS
        self.__recordingWorker.recLapseScheduledTime = recLapseScheduledTime
        self.__recordingWorker.acquisitionLayouts = acquisitionLayouts
        self.__recordingWorker.holdUntilScanBoundary = bool(holdUntilScanBoundary)
        self.__recordingWorker.stallTimeout = stallTimeout if stallTimeout is not None else DEFAULT_STALL_TIMEOUT
        if saveMode == SaveMode.RAM:
            self.__refuseMemoryRecordingThatCannotFit(self.__recordingWorker)

        self.__activeDetectorNames = detectorNames
        self.__abort = False
        self._abortEmitSignal = False
        self.__acqStartedEvent.clear()
        self.__acqStartFailed = False
        with self.__recordingSignalLock:
            self.__recordingGeneration += 1
            recordingGeneration = self.__recordingGeneration
            self.__endSignalEmitted = False
            self.__failureSignalEmitted = False
            self.__lastRecordingError = None
            self.__scanExpectedCompletionGeneration = None
            self.__scanExpectedCompletionTime = None
            self.__scanCompletionGeneration = None
            self.__scanCompletionTime = None
            self.__scanIdleS = 0.0
        self.__recordingWorker.recordingGeneration = recordingGeneration
        # Held until the worker has physically ended (its run() finally):
        # no device reconnect can overlap the recording.
        self.__recordingWorker.acquisitionTicket = acquisitionTicket
        self.__record = True
        try:
            self.__thread.start()
        except Exception as error:
            gate.release(acquisitionTicket)
            self.__recordingWorker.acquisitionTicket = None
            self.__record = False
            self.__activeDetectorNames = ()
            # The worker thread never started: nothing was acquired and
            # nothing was written, so this is not a writer problem.
            self._signalRecordingFailed(error, recordingGeneration,
                                        FailureKind.HARDWARE)
            raise
        return recordingGeneration

    def markScanBoundary(self):
        """The scan this recording is bound to is about to trigger its detectors.

        Called by the scan's owner at the scan's own frame boundary (see
        ``beadRecBoundary`` on the scan controllers), once, after the
        detectors are armed and before the first trigger. Everything the
        recording read or the detectors hold at this instant is discarded and
        counted; from here on every frame is the scan's. Returns the number
        discarded per detector, or None when the active recording is not
        holding for a boundary (or has already had it: it is one-shot, so a
        later call, e.g. for the next iteration of a repeat, cannot drop
        frames of the scan).
        """
        worker = self.__dict__.get('_RecordingManager__recordingWorker')
        if worker is None or not self.__record:
            return None
        return worker.releaseScanBoundary()

    def endRecording(self, emitSignal=True, wait=True):
        """ Ends the current recording. Unless emitSignal is false, the
        sigRecordingEnded signal will be emitted. Unless wait is False, this
        method will wait until the recording is complete before returning. """

        failure = None
        if self.__record:
            self.__logger.info('Stopping recording')
        # Stop the producer before touching its consumer state. The previous
        # terminal flush raced readChunk() and could discard frames that had
        # not reached the writer yet.
        self.__record = False
        self.__activeDetectorNames = ()

        if self.__thread is not None:
            try:
                self.__quitRecordingThread()
            except Exception as e:
                failure = e
        if wait and self.__thread is not None:
            try:
                self.__waitForRecordingThread()
            except Exception as e:
                failure = failure or e
        if emitSignal and failure is None:
            try:
                self._signalRecordingEnded()
            except Exception as e:
                failure = failure or e

        if failure is not None:
            raise failure

    def abortRecording(self, emitSignal=True, wait=True):
        """Interrupt the recording, retaining recoverable disk output.

        The producer stops at its next iteration; the writer drains accepted
        frames and finalizes them with an explicit stopped-early outcome.

        Note: this stops the recording sink only. For scan-driven detectors the
        scan hardware source is not stopped here - see the source-abort design
        in docs/design/plans/recording-dataflow.md. """

        failure = None
        if self.__record:
            self.__logger.info('Aborting recording')
        self._abortEmitSignal = bool(emitSignal)
        self.__abort = True
        if self.__record:
            self._noteSessionStoppedEarly(self.recordingGeneration, 'Recording interrupted')
        self.__record = False
        self.__activeDetectorNames = ()

        if self.__recordingWorker is not None:
            try:
                self.__recordingWorker.requestWriterAbort()
            except Exception as e:
                failure = e
        if self.__thread is not None:
            try:
                self.__quitRecordingThread()
            except Exception as e:
                failure = failure or e
        if wait and self.__thread is not None:
            try:
                self.__waitForRecordingThread()
            except Exception as e:
                failure = failure or e
        if emitSignal and wait and failure is None:
            try:
                self._signalRecordingFailed(RuntimeError("Recording interrupted"))
            except Exception as e:
                failure = failure or e

        if failure is not None:
            raise failure

    def _signalRecordingEnded(self, generation=None, *, emitLegacy=True):
        """Publish one identity-carrying successful terminal.

        ``sigRecordingEndedDetailed`` is the manager's writer-finalization
        boundary.  Scan-mode workers suppress the legacy UI signal because the
        controller also waits for scan completion, but they must still publish
        this detailed terminal after their writer has drained.
        """
        with self.__recordingSignalLock:
            if generation is None:
                generation = self.__recordingGeneration
            if generation != self.__recordingGeneration or generation <= 0:
                return False
            if self.__endSignalEmitted:
                return False
            self.__endSignalEmitted = True
            stoppedEarly = bool(self.stoppedEarlyReason(generation))
            successful = not stoppedEarly
            if successful:
                self.__dict__.setdefault('_successfulPayloadGenerations', set()).add(generation)
        self.sigRecordingEndedDetailed.emit(int(generation))
        if emitLegacy:
            self.sigRecordingEnded.emit()
        self._announceRecordedFiles(generation, stoppedEarly=stoppedEarly)
        return True

    def _lapseFileIncomplete(self) -> bool:
        """Whether the last session was a point, not the last, of a lapse that
        writes one file."""
        worker = self.__recordingWorker
        return bool(
            getattr(worker, 'singleLapseFile', False)
            and getattr(worker, 'recMode', None) in (RecMode.ScanLapse, RecMode.CameraLapse)
            and int(getattr(worker, 'recLapseIndex', 0) or 0) + 1
            < int(getattr(worker, 'recLapseTotal', 1) or 1))

    def _announceRecordedFiles(self, generation, stoppedEarly=False) -> None:
        """Publish :attr:`sigFilesWritten` for an ended session.

        ``stoppedEarly`` sessions (a recording that ended before its planned
        end, keeping what it recorded) are announced too, with
        ``FilesWritten.stoppedEarly`` set: the data are worth keeping, and the
        actions decide what they do with them.

        A point of a single-file lapse is not announced until the lapse file
        is complete: HDF5 when it is published (:meth:`publishPendingHdf5Lapse`,
        which is why a still-pending file is skipped here), Zarr at the last
        point or, when the lapse is stopped, :meth:`announceStoppedLapseFile`.
        """
        try:
            if self._lapseFileIncomplete():
                return
            locators = self.payloadLocators(generation)
            if stoppedEarly:  # not "complete" by definition: the file is closed all the same
                publication = self._hdf5Publication
                locators = {name: locator for name, locator in locators.items()
                            if not publication.pending(locator.path)}
            else:
                locators = {name: locator for name, locator in locators.items()
                            if locator.complete}
            self._emitFilesWritten(
                [locator.path for locator in locators.values()], FILES_RECORDING,
                tuple(locators), stoppedEarly=stoppedEarly)
        except Exception:
            self.__logger.error('Could not announce the files of the recording',
                                exc_info=True)

    def announceStoppedLapseFile(self, generation=None):
        """A lapse into one Zarr (or other non-staged) file ended before its
        last timepoint: announce the file, ``stoppedEarly``. The operation
        terminal calls this; a complete lapse announced itself at its last
        point, so nothing is emitted then."""
        if generation is None:
            generation = self.__recordingGeneration
        if not self._lapseFileIncomplete():
            return None
        try:
            publication = self._hdf5Publication
            locators = {name: locator for name, locator
                        in self.payloadLocators(generation).items()
                        if not publication.pending(locator.path)}
            return self._emitFilesWritten(
                [locator.path for locator in locators.values()], FILES_RECORDING,
                tuple(locators), stoppedEarly=True)
        except Exception:
            self.__logger.error('Could not announce the stopped lapse file', exc_info=True)
            return None

    def _emitFilesWritten(self, paths, kind, detectors, stoppedEarly=False) -> Optional[FilesWritten]:
        """Emit :attr:`sigFilesWritten` for those of ``paths`` that exist on
        disk (a RAM-only recording has none, and then nothing is emitted)."""
        written = tuple(dict.fromkeys(
            str(path) for path in paths if path and os.path.exists(str(path))))
        if not written:
            return None
        record = FilesWritten(paths=written, kind=kind, detectors=tuple(detectors),
                              saveFormat=saveFormatOfPath(written[0]),
                              stoppedEarly=bool(stoppedEarly))
        self.sigFilesWritten.emit(record)
        return record

    def registerPayloadLocators(self, generation, locators) -> None:
        """Record where a session's files were actually written.

        Called by the worker once ``getSaveFilePath`` has resolved them.
        Nothing is complete at this point — the paths exist, the data is not
        yet finalised — which is why :meth:`payloadLocators` reports
        ``complete`` separately.
        """
        if generation is None:
            return
        with self.__recordingSignalLock:
            self.__payloadLocators[int(generation)] = dict(locators)

    def heldMemoryRecordingBytes(self) -> int:
        """What the recordings kept only in memory hold now. One that
        ImProcess dropped is closed, and counts nothing."""
        held = 0
        for buffer in list(self._memRecordings.values()):
            try:
                if not buffer.closed:
                    with buffer.getbuffer() as view:
                        held += view.nbytes
            except Exception:
                continue
        return held

    def memoryRecordingRoom(self) -> Tuple[int, str]:
        """(bytes, why): what a recording kept only in memory may hold.

        ``memory.memoryRecordingMB`` when set, less what the recordings still
        held in memory take; otherwise a share of the memory available now
        (MEMORY_RECORDING_AVAILABLE_SHARE, at least the floor).
        """
        setting = memory_limits.settingRef('memoryRecordingBytes')
        configured = memory_limits.configuredBytes('memoryRecordingBytes')
        if configured is not None:
            held = self.heldMemoryRecordingBytes()
            why = f'{setting} is {_describeMemory(configured)}'
            if held:
                why += (f', of which earlier recordings kept in memory hold '
                        f'{_describeMemory(held)}')
            return max(0, configured - held), why
        available = _availableMemoryBytes()
        if available is None:
            return MEMORY_RECORDING_FALLBACK_BYTES, (
                f'the available memory could not be read; {setting} sets '
                f'another limit')
        room = max(int(available * MEMORY_RECORDING_AVAILABLE_SHARE),
                   min(MEMORY_RECORDING_FLOOR_BYTES, int(available * 0.9)))
        return room, (f'{_describeMemory(available)} of memory is available '
                      f'now; {setting} sets a fixed limit')

    def __refuseMemoryRecordingThatCannotFit(self, worker) -> None:
        """Refuse, before anything opens, a recording kept only in memory
        whose planned size does not fit (lapse: its remaining timepoints)."""
        planned = worker.plannedMemoryBytes()
        if planned is None:
            return       # length unknown: the running limit stops it instead
        room, why = self.memoryRecordingRoom()
        if planned <= room:
            return
        message = (
            f'This recording would hold about {_describeMemory(planned)} in '
            f'memory, more than the {_describeMemory(room)} a recording kept '
            f'in memory may use ({why}). Record it to disk instead ("Save on '
            f'disk", or "Save on disk and keep in memory", which keeps the '
            f'frames in the file), or record fewer frames.'
        )
        self.__logger.warning(message)
        raise RuntimeError(message)

    def stoppedEarlyReason(self, generation) -> Optional[str]:
        """Why session ``generation`` ended itself before its end, keeping
        what it recorded (``stopped_early``), or None."""
        recorded, reason = self.__dict__.get('_stoppedEarly', (None, None))
        return reason if recorded is not None and recorded == generation else None

    def _noteSessionStoppedEarly(self, generation, reason) -> None:
        self._stoppedEarly = (generation, str(reason))

    def payloadLocators(self, generation) -> Dict[str, 'PayloadLocator']:
        """Where a session's data ended up, per detector.

        Authoritative only after the session has finalised: before that the
        entries exist but report ``complete=False``. A caller writing these
        into a manifest must wait for the terminal, not the dispatch — pointing
        a manifest at a file whose writer never drained is the same mistake as
        guessing its name.
        """
        with self.__recordingSignalLock:
            found = self.__payloadLocators.get(int(generation), {})
            complete = int(generation) in self.__dict__.get('_successfulPayloadGenerations', ())
        # A per-timepoint writer may have finalized a shared single-file
        # lapse, but the logical run has not published the disk file yet.
        publication = self._hdf5Publication
        return {
            name: PayloadLocator(
                path=locator.path, detector=locator.detector,
                group=locator.group, axes=locator.axes,
                stored_axes=locator.stored_axes, shape=locator.shape,
                stored_shape=locator.stored_shape,
                generation=int(generation),
                complete=(complete and not publication.pending(locator.path)),
            )
            for name, locator in found.items()
        }

    def reportRecordingFailure(self, error, generation=None, kind=None):
        """Publish an externally detected failure for the active session."""
        return self._signalRecordingFailed(error, generation, kind)

    def _signalRecordingStarted(self, generation=None):
        """Publish start with identity while preserving the legacy signal."""
        if generation is None:
            with self.__recordingSignalLock:
                generation = self.__recordingGeneration
        self.sigRecordingStartedDetailed.emit(int(generation))
        self.sigRecordingStarted.emit()

    def _signalAcquisitionStarted(self):
        """Called by the worker once detector acquisition has started (armed)."""
        self.__acqStartedEvent.set()

    def _signalAcquisitionFailed(self):
        """Unblock scan-start waiters when recording setup cannot be armed."""
        self.__acqStartFailed = True
        self.__acqStartedEvent.set()

    def _signalRecordingFailed(self, error, generation=None,
                               kind=None):
        """Publish one terminal failure without masquerading as completion.

        ``kind`` is a :class:`FailureKind`; omitting it means UNKNOWN, which
        is deliberately *not* recoverable. A caller that continues past
        failures must be told what it is continuing past.
        """
        message = str(error) or type(error).__name__
        kind = kind or getattr(error, 'failureKind', None) or FailureKind.UNKNOWN
        with self.__recordingSignalLock:
            if generation is None:
                generation = self.__recordingGeneration
            if generation != self.__recordingGeneration:
                return False
            if self.__failureSignalEmitted or self.__endSignalEmitted:
                return False
            self.__lastRecordingError = error
            self.__failureSignalEmitted = True
            # Failure replaces ordinary completion for this session. This also
            # makes re-entrant UI cleanup unable to emit a misleading "ended".
            self.__endSignalEmitted = True
        self._signalAcquisitionFailed()
        self.sigRecordingFailedDetailed.emit(message, int(generation))
        self.sigRecordingFailedTyped.emit(message, int(generation), kind.value)
        self.sigRecordingFailed.emit(message)
        return True

    @property
    def lastRecordingError(self):
        with self.__recordingSignalLock:
            return self.__lastRecordingError

    @property
    def recordingGeneration(self):
        """Identity of the most recently started recording session."""
        with self.__recordingSignalLock:
            return self.__recordingGeneration

    def markScanCompleted(self, generation=None):
        """Start the final-frame watchdog for one exact scan recording.

        APD/PMT/TimeTagger managers integrate the complete scan and cannot
        produce frame progress while it is still running. RecordingController
        calls this at the owner-scoped scan terminal so their normal stall
        timeout measures delayed final-frame publication rather than total
        scan duration.
        """
        with self.__recordingSignalLock:
            if generation is None:
                generation = self.__recordingGeneration
            if (
                generation != self.__recordingGeneration
                or generation <= 0
                or not self.__record
            ):
                return False
            if self.__scanCompletionGeneration == generation:
                return False
            self.__scanCompletionGeneration = generation
            self.__scanCompletionTime = time.time()
            return True

    def markScanStarted(self, scanInfoDict, generation=None):
        """Set an expected end time for a scan-driven recording watchdog.

        The generated sample count already includes line steps, flyback and
        higher scan axes. Adding the ordinary stall timeout after that expected
        duration preserves detection of a missing NI-DAQ trigger without
        mistaking a long, healthy scan for a detector stall.
        """
        try:
            duration = (
                float(scanInfoDict['scan_samples_total'])
                * float(scanInfoDict['scan_time_step'])
            )
        except (KeyError, TypeError, ValueError):
            return False
        if not np.isfinite(duration) or duration < 0:
            return False

        with self.__recordingSignalLock:
            if generation is None:
                generation = self.__recordingGeneration
            recMode = getattr(self.__recordingWorker, 'recMode', None)
            if (
                generation != self.__recordingGeneration
                or generation <= 0
                or not self.__record
                or recMode not in (RecMode.ScanOnce, RecMode.ScanLapse)
            ):
                return False
            self.__scanExpectedCompletionGeneration = generation
            self.__scanExpectedCompletionTime = time.time() + duration
            # The scan's own idle stretches (a time-lapse wait, a long move):
            # a camera it triggers has no frame in them.
            try:
                idle = float(scanInfoDict.get('scan_longest_idle_s') or 0.0)
            except (TypeError, ValueError):
                idle = 0.0
            self.__scanIdleS = idle if np.isfinite(idle) and idle > 0 else 0.0
            return True

    def scanIdleAllowance(self, generation):
        """The longest stretch, in s, the scan of ``generation`` holds
        without a step (0 when it declared none): a scan-triggered camera
        may go that much longer without a frame."""
        with self.__recordingSignalLock:
            if self.__scanExpectedCompletionGeneration == generation:
                return self.__scanIdleS
            return 0.0

    def scanCompletionTime(self, generation):
        """Return observed or expected scan completion time for ``generation``."""
        with self.__recordingSignalLock:
            if self.__scanCompletionGeneration == generation:
                return self.__scanCompletionTime
            if self.__scanExpectedCompletionGeneration == generation:
                return self.__scanExpectedCompletionTime
            return None

    def waitForAcquisitionStarted(self, timeout=None):
        """Block until the recording worker is ready for incoming frames, or
        until timeout.

        Returns True once acquisition detectors are armed and the recording
        stream/chunk consumer is ready. Scan-driven recordings use this to gate
        scan TTL output on actual recording readiness instead of a fixed sleep.
        Safe to call from the GUI thread: waits on a threading.Event set
        directly by the worker thread, so it does not depend on the Qt event
        loop.
        """
        signaled = self.__acqStartedEvent.wait(timeout)
        return signaled and not self.__acqStartFailed

    def snap(self, detectorNames, savename, saveMode, saveFormat, attrs):
        """ Saves an image with the specified detectors to a file
        with the specified name prefix, save mode, file format and attributes
        to save to the capture per detector. Returns ``{detector: image}`` of
        what was taken (a detector with no complete frame is left out). """
        # Iterators/generators must be materialized once: acquire(), the frame
        # loop and filename generation all consume this selection.
        detectorNames = tuple(detectorNames)
        # An unusable storage profile refuses the snap before any detector is
        # armed. A snap kept only in memory writes no file.
        profile = (self.resolveStorageProfile(saveFormat, saveMode)
                   if saveFormat and saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM)
                   else _storage.DEFAULT_PROFILE)
        # Lease exactly what is being snapped. This used to arm every
        # forAcquisition detector for a subset snap, spinning up hardware
        # nobody asked for.
        acqHandle = self.__detectorsManager.acquire(detectorNames,
                                                    LeasePurpose.SNAP)

        images = {}
        try:
            # Acquire data
            for detectorName in detectorNames:
                try:
                    images[detectorName] = (
                        self.__detectorsManager[detectorName]
                        .getLatestFrameShared(is_save=True)
                    )
                except RawFrameUnavailableError as error:
                    # A scan-driven detector mid-scan has nothing complete to
                    # offer. Saving the buffer it is still filling would look
                    # like data, so this detector is left out of the snapshot
                    # and said so, rather than the whole snap failing.
                    self.__logger.warning('%s', error)
                    continue
                image = images[detectorName]

            if saveFormat:
                storer = self.__storerMap[saveFormat]

                if saveMode == SaveMode.Disk or saveMode == SaveMode.DiskAndRAM:
                    savename = self.getSaveSnapName(savename, saveFormat, detectorNames)
                    # Save images to disk
                    store = storer(savename, self.__detectorsManager)
                    store.profile = profile
                    store.omeMeta = {
                        det: self.buildOmeMeta(
                            det, _ome.MODE_SNAP,
                            1 if np.asarray(img).ndim == 2 else int(np.asarray(img).shape[0]),
                            annotations=annotationsFromAttrs((attrs or {}).get(det)))
                        for det, img in images.items()
                    }
                    store.snap(images, withAxesAttrs(attrs, store.omeMeta))
                    self._emitFilesWritten(
                        self._snapSavePaths(savename, saveFormat, detectorNames),
                        FILES_SNAP, tuple(images))

                if saveMode == SaveMode.RAM or saveMode == SaveMode.DiskAndRAM:
                    for channel, image in images.items():
                        name = os.path.basename(f'{savename}_{channel}')
                        self.sigMemorySnapAvailable.emit(name, image, savename, saveMode == SaveMode.DiskAndRAM)

        finally:
            self.__detectorsManager.release(acqHandle)
        return images

    def snapImagePrev(self, detectorName, savename, saveFormat, image, attrs,
                      stagePositionUm=None, zStepUm=None, startChecked=False):
        """Save a previously captured image using the appropriate Storer.
        
        Routes through Storer.snap() for unified snapshot saving logic.
        This ensures consistent file format, metadata structure, and axis ordering
        between snap() and snapImagePrev().
        
        Args:
            detectorName: Name of the detector
            savename: Base filename (without extension)
            saveFormat: SaveFormat enum value
            image: Image array to save (T, Y, X) or (Y, X)
            attrs: Dict mapping detector name to flat metadata dict
            stagePositionUm: Optional ``(x, y, z)`` stage position in µm,
                written as OME ``Plane/@PositionX|Y|Z``. This is what lets a
                set of separately saved images (tiling, for one) be
                reassembled into a mosaic by any OME-aware reader.

        Returns:
            The list of paths actually written. Callers that index the saved
            files (a tiling manifest, say) must use these rather than guess:
            the storer appends the detector name and its own extension, and
            de-duplicates the basename against existing files.
        """
        return self.snapImagesPrev({detectorName: image}, savename, saveFormat,
                                   attrs, stagePositionUm=stagePositionUm,
                                   zStepUm=zStepUm, startChecked=startChecked)

    def snapImagesPrev(self, images, savename, saveFormat, attrs,
                       stagePositionUm=None, zStepUm=None, startChecked=False):
        """Save several already-captured images that share one stage position.

        The multi-detector form of :meth:`snapImagePrev`. Every image was
        captured at the same place at the same time — a tiling run's tile,
        across whichever detectors the operator selected — so they share the
        stage position written into their OME metadata, which is what lets them
        be reassembled into one mosaic per detector afterwards.

        The images are passed in rather than re-read: the caller had to capture
        them under its own timing constraints (a stage that must not move, a
        scan that must have finished), and re-reading here would hand back
        whatever arrived since.

        Args:
            images: ``{detectorName: array}``, each ``(Y, X)`` or ``(..., Y, X)``.
            zStepUm: Optional Z spacing, applied to every image. A caller with
                differing spacings per detector must call once per detector.
            startChecked: The caller asked the start checks (the metadata
                template) once for its whole series (a tiling run, armed
                triggered scans); only that outcome applies to this save.

        Returns:
            The paths actually written, in the order the detectors were given.
        """
        if not images:
            return []

        detectorNames = list(images)
        profile = self.resolveStorageProfile(saveFormat, SaveMode.Disk,
                                             startChecked=startChecked)
        storer = self.__storerMap[saveFormat]
        savename = self.getSaveSnapName(savename, saveFormat, detectorNames)
        savePaths = self._snapSavePaths(savename, saveFormat, detectorNames)
        store = storer(savename, self.__detectorsManager)
        store.profile = profile

        omeMeta = {}
        for detectorName, image in images.items():
            array = np.asarray(image)
            nf = 1 if array.ndim == 2 else int(array.shape[0])
            # A caller that knows its planes are a Z stack says so with
            # zStepUm. Without it the leading axis is labelled T, which would
            # mislabel every plane of a 3D tile and silently corrupt its
            # calibration.
            annotations = annotationsFromAttrs((attrs or {}).get(detectorName))
            if zStepUm:
                omeMeta[detectorName] = self.buildOmeMeta(
                    detectorName, _ome.MODE_SCAN, nf, scanDims=(1, 1, nf),
                    scanStepSizes=(0, 0, zStepUm), annotations=annotations,
                    stagePositionUm=stagePositionUm)
            else:
                omeMeta[detectorName] = self.buildOmeMeta(
                    detectorName, _ome.MODE_SNAP, nf, annotations=annotations,
                    stagePositionUm=stagePositionUm)

        store.omeMeta = omeMeta
        storedShapes = store.snap(dict(images), withAxesAttrs(attrs, omeMeta))
        self._emitFilesWritten(savePaths, FILES_SNAP, detectorNames)

        # What the container actually wrote, which the caller cannot infer: an
        # HDF5 snapshot of a 2-D image gains a leading frame axis, a TIFF does
        # not. Reported per detector so a manifest can describe the file rather
        # than the array that went in.
        self.__lastSnapStoredShapes = {
            name: tuple(shape) for name, shape in (storedShapes or {}).items()
        }
        return savePaths

    def lastSnapStoredShapes(self) -> Dict[str, Tuple[int, ...]]:
        """Stored shapes from the most recent :meth:`snapImagesPrev`.

        Empty when the storer did not report them, in which case a reader must
        reconcile against the file itself rather than trust a guess.
        """
        return dict(getattr(self, '_RecordingManager__lastSnapStoredShapes', {}))

    @staticmethod
    def _parameter_seconds(param) -> Optional[float]:
        try:
            value = float(getattr(param, 'value'))
        except Exception:
            return None
        unit = str(getattr(param, 'valueUnits', '') or '').strip().lower()
        if unit in ('s', 'sec', 'second', 'seconds'):
            return value
        if unit in ('ms', 'millisecond', 'milliseconds'):
            return value / 1000.0
        if unit in ('us', 'µs', 'μs', 'microsecond', 'microseconds'):
            return value / 1_000_000.0
        return None

    def _declaredFrameIntervalSeconds(self, det) -> Optional[float]:
        """The frame interval a detector itself declares, or ``None``.

        Only a parameter that names an interval counts. An exposure time is
        how long one frame integrates, not how far apart frames are: read as
        an interval it would be written as the OME ``TimeIncrement`` of a
        series whose frames come at a different rhythm, so no exposure key
        and no ``getExposureTime`` answer is used here.

        No fallback either, on purpose. One second substituted for an
        undeclared interval is a wrong basis for anything that acts on it: a
        watchdog that took it as "this camera frames every second" would have
        given every undeclared detector a three-second allowance it never
        earned, and the OME metadata below would claim a time increment nobody
        measured. With ``None`` it writes none. A camera time lapse passes
        its own lapse interval to :meth:`buildOmeMeta` explicitly.
        """
        params = getattr(det, 'parameters', {}) or {}
        for key in ('Internal frame interval', 'Frame interval'):
            if key in params:
                seconds = self._parameter_seconds(params[key])
                if seconds is not None and seconds > 0:
                    return seconds
        return None

    def _declaredExposureSeconds(self, det) -> Optional[float]:
        """How long one frame of ``det`` integrates, or ``None``.

        Not an interval: it is only a lower bound on how long a frame can take,
        which is all a stall watchdog needs from it. It never reaches the
        image metadata.
        """
        params = getattr(det, 'parameters', {}) or {}
        for key in ('Real exposure time', 'Set exposure time', 'Exposure', 'exposure'):
            if key in params:
                seconds = self._parameter_seconds(params[key])
                if seconds is not None and seconds > 0:
                    return seconds
        try:
            if hasattr(det, 'getExposureTime'):
                value = float(det.getExposureTime())
                if value > 0:
                    return value
        except Exception:
            pass
        return None

    @staticmethod
    def _scanStep(scanStepSizes, axis) -> float:
        """One axis of ``getScanStepSizes()`` as a magnitude, 0 when unusable."""
        if scanStepSizes is None:
            return 0.0
        try:
            return abs(float(scanStepSizes[axis]))
        except (IndexError, KeyError, TypeError, ValueError):
            return 0.0

    def buildOmeMeta(self, detectorName, mode, nFrames, scanDims=None,
                     scanStepSizes=None, frameIntervalS=None, annotations=None,
                     stagePositionUm=None, layout=None):
        """Build the shared :class:`OmeImageMeta` for a detector from recording
        context. ``mode`` is a normalized recording mode (see recording_metadata).

        ``layout`` is the detector's declared acquisition layout. When it
        names the axes (:func:`~imswitch.imcommon.model.ome_from_layout.axes_from_layout`)
        the leading axes and their steps come from it alone, and ``scanDims``
        and ``nFrames`` are not consulted for them. Without a layout, or one
        that cannot name the axes, ``scanDims`` (``(Nx, Ny, Nz)`` from the
        scan controller) and the frame count guess them
        (:func:`recording_metadata.axes_for_recording`, the fallback).
        ``scanStepSizes`` is ``(x, y, z)``; scan steps are authoritative
        spatial calibration for scan-driven detectors."""
        det = self.__detectorsManager[detectorName]
        pix = framePixelSizeUm(det)
        py = pix[1] if len(pix) > 1 else 1.0
        px = pix[2] if len(pix) > 2 else py
        # An inactive axis reports a 0 step (getScanStepSizes pads to 3), and 0
        # is not a pixel size -- it would emit PhysicalSize=0 and make every
        # downstream consumer that divides by the scale blow up. So a 0 step
        # always leaves the detector's own value in place.
        xStep, yStep, zStep = (self._scanStep(scanStepSizes, axis)
                               for axis in range(3))
        xySource = 'detector'
        if getattr(det, 'isScanDriven', False):
            # Scan geometry is authoritative for point detectors: their pixel
            # size *is* the scan step. The detector's own cache is only written
            # once the scan is built, which is after this metadata is
            # snapshotted, so it still describes the previous scan (or the
            # startup default) at this point. A layout that declares the scan
            # steps overrides both (see build_ome_image_meta).
            if xStep or yStep:
                xySource = 'scan-step-sizes'
            px = xStep or px
            py = yStep or py
        # The Z step: the scan controller's, else the detector's own z pixel
        # size; None -- unknown, never an invented 1.0 -- when neither says.
        # (A layout that names the axes replaces this: only its own step counts.)
        if zStep:
            z_step, zSource = zStep, 'scan-step-sizes'
        elif pix and pix[0]:
            z_step, zSource = float(pix[0]), 'detector'
        else:
            z_step, zSource = None, 'unknown'
        # None when neither the caller nor the detector declares one: the
        # file then claims no time increment instead of an invented second.
        if frameIntervalS is not None:
            t_interval, tSource = float(frameIntervalS), 'lapse-interval'
        else:
            t_interval = self._declaredFrameIntervalSeconds(det)
            tSource = 'detector:frame-interval'
        layoutAxes = axes_from_layout(layout, nFrames)
        if layout is None:
            axesSource = _ome.AXES_SOURCE_FRAME_COUNT
        elif layoutAxes is not None:
            axesSource = _ome.AXES_SOURCE_LAYOUT
        else:
            axesSource = _ome.AXES_SOURCE_UNRESOLVED
        return _ome.build_ome_image_meta(
            detectorName, mode, nFrames,
            pixel_size_yx_um=(py, px), scan_dims=scanDims,
            z_step_um=z_step, t_interval_s=t_interval,
            dtype=det.dtype, annotations=annotations or {},
            stage_position_um=stagePositionUm,
            scan_driven=bool(getattr(det, 'isScanDriven', False)),
            layout_axes=layoutAxes, xy_source=xySource, z_source=zSource,
            t_source=tSource, axes_source=axesSource)

    @staticmethod
    def _splitRecordingSuffix(path):
        """Split a recording path into its name and its full suffix.

        ``os.path.splitext`` splits on the last dot only, so an OME-TIFF's
        two-part suffix came apart in the middle and a de-duplicated file was
        named ``rec_Camera.ome_1.tiff``: it neither sorts beside its siblings
        nor matches the ``*.ome.tiff`` glob anyone would write.
        """
        lowered = path.lower()
        for suffix in ('.ome.tiff', '.ome.tif'):
            if lowered.endswith(suffix):
                return path[:-len(suffix)], path[-len(suffix):]
        return os.path.splitext(path)

    def reserveStagedHdf5Path(self, requested):
        """Resolve a unique *public* name, reserving its .partial counterpart.

        A crashed or publication-failed stage is never reused or overwritten.
        Existing getSaveFilePath naming (``_1``, ``_2``...) is preserved.
        """
        self._hdf5Publication.discard_missing_unfinalized()
        candidate = self.getSaveFilePath(requested)
        sequence = 0
        stem, ext = self._splitRecordingSuffix(requested)
        while True:
            try:
                self._hdf5Publication.reserve(candidate)
                return candidate
            except FileExistsError:
                # Another process may have won the atomic .claim creation
                # between our lookup and reservation. Select another name.
                sequence += 1
                candidate = f'{stem}_{sequence}{ext}'

    def publishPendingHdf5Lapse(self, generation=None):
        """Publish preserved, finalized single-file data at run-level terminal.

        Called by RecordingController (or a direct manager caller) only after
        the operation has stopped and the writer has finished. An interrupted
        point with committed frames can authorize publication only if the writer
        successfully finalized it with stopped-early metadata. A discarded empty
        point does not invalidate previously finalized points.
        """
        if self.record:
            raise RuntimeError('Cannot publish HDF5 while recording')
        writer = getattr(self.__recordingWorker, '_writerThread', None)
        if writer is not None and writer.is_alive():
            raise RuntimeError('Cannot publish HDF5 while writer is running')
        if generation is None:
            generation = self.__recordingGeneration
        with self.__recordingSignalLock:
            locators = self.__payloadLocators.get(int(generation), {})
            public_paths = tuple(locator.path for locator in locators.values())
        published = self._hdf5Publication.publish_pending_finalized(public_paths)
        try:
            self._emitFilesWritten(
                published, FILES_RECORDING,
                tuple(name for name, locator in locators.items() if locator.path in published),
                stoppedEarly=bool(self.stoppedEarlyReason(generation)) or self._lapseFileIncomplete())
        except Exception:
            self.__logger.error('Could not announce the published lapse file',
                                exc_info=True)
        return published

    def releaseMemoryRecording(self, filePath) -> bool:
        """Forget the in-memory buffer of a RAM recording that was handed over.

        The buffer is kept here only so a later recording is not named like
        one still held in memory and a lapse can reopen its own file. Once
        ImProcess removes the recording, holding on to the bytes would keep
        them alive for the rest of the session. Returns whether anything was
        held for ``filePath``.
        """
        return self._memRecordings.pop(filePath, None) is not None

    def getSaveFilePath(self, path, allowOverwriteDisk=False, allowOverwriteMem=False):
        newPath = path
        numExisting = 0

        def existsFunc(pathToCheck):
            if not allowOverwriteDisk and os.path.exists(pathToCheck):
                return True
            if not allowOverwriteMem and pathToCheck in self._memRecordings:
                return True
            return False

        while existsFunc(newPath):
            numExisting += 1
            pathWithoutExt, pathExt = self._splitRecordingSuffix(path)
            newPath = f'{pathWithoutExt}_{numExisting}{pathExt}'
        return newPath

    def getSaveSnapName(self, savename, saveFormat, detectorNames):
        """Return a snapshot basename whose final output path(s) do not exist."""
        detectorNames = tuple(detectorNames)
        newSavename = savename
        numExisting = 0

        def existingSnapPath(saveNameToCheck):
            for pathToCheck in self._snapSavePaths(saveNameToCheck, saveFormat, detectorNames):
                if os.path.exists(pathToCheck):
                    return True
            return False

        while existingSnapPath(newSavename):
            numExisting += 1
            newSavename = f'{savename}_{numExisting}'
        return newSavename

    @staticmethod
    def _snapSavePaths(savename, saveFormat, detectorNames):
        if saveFormat == SaveFormat.ZARR:
            return [f'{savename}.zarr']
        if saveFormat == SaveFormat.HDF5:
            return [f'{savename}_{detectorName}.h5' for detectorName in detectorNames]
        if saveFormat == SaveFormat.TIFF:
            return [f'{savename}_{detectorName}.ome.tiff' for detectorName in detectorNames]
        raise ValueError(f'Unsupported save format: {saveFormat}')


class WriterThread(threading.Thread):
    """Dedicated writer thread that owns all storer I/O operations.
    
    Runs compression and disk writes off the acquisition thread, fed by a bounded
    queue from the acquisition loop. Batches frames per detector for efficiency.
    """
    def __init__(self, storer, fileDests, detectorNames, shapes, attrs,
                 singleMultiDetectorFile, singleLapseFile, saveMode, filePaths,
                 recordingManager, *, recordingGeneration=None,
                 recordingMode=_ome.MODE_TIMELAPSE, scanDims=None,
                 scanDrivenDetectors=None, publicPaths=None,
                 publishHdf5OnFinalize=False, plannedFrames=None):
        # Normal shutdown still joins with a deadline and reports a failure.
        # The daemon fail-safe prevents an uninterruptible storage-backend call
        # from keeping the whole application process alive forever.
        super().__init__(daemon=True, name='RecordingWriterThread')
        self._storer = storer
        self._fileDests = fileDests
        self._detectorNames = detectorNames
        self._shapes = shapes
        self._attrs = attrs
        self._singleMultiDetectorFile = singleMultiDetectorFile
        self._singleLapseFile = singleLapseFile
        self._saveMode = saveMode
        self._filePaths = filePaths
        # HDF5 storer uses the physical path, but locator consumers see only
        # the unchanged public filename (and complete=False until published).
        self._publicPaths = dict(publicPaths or filePaths)
        self._publishHdf5OnFinalize = bool(publishHdf5OnFinalize)
        self._recordingManager = recordingManager
        self._recordingGeneration = recordingGeneration
        self._recordingMode = recordingMode
        self._scanDims = scanDims
        self._scanDrivenDetectors = dict(scanDrivenDetectors or {})
        # Frames planned per detector, where the mode plans a count: the
        # file's axes were named from it, so the locator names them from it.
        self._plannedFrames = dict(plannedFrames or {})
        
        # Bounded queue for backpressure (put() blocks when full)
        # Unbounded as a container; the real bound is WRITER_QUEUE_MAX_BYTES,
        # applied by enqueue_frames against _queuedBytes below. Bounding the
        # item count would be bounding the wrong thing -- an item is one poll's
        # worth of frames, which is one frame on a fast camera and hundreds on
        # a slow one.
        self._queue = queue.Queue()
        self._queuedBytesLock = threading.Lock()
        self._queuedBytes = 0
        
        # Per-detector batching buffers
        self._batches = {detectorName: [] for detectorName in detectorNames}
        self._batch_frame_counts = {detectorName: 0 for detectorName in detectorNames}
        # When each detector's current batch received its first frame, so a
        # batch that fills slowly is written on time rather than on count.
        self._batch_started = {detectorName: None for detectorName in detectorNames}
        
        # Track total frames written per detector
        self._currentFrames = {detectorName: 0 for detectorName in detectorNames}
        self._writeAttempted = False
        # Frames the producer discarded beyond the plan, reported at finalize.
        self._discardedFrames: Dict[str, int] = {}
        # Why the producer ended the recording before its end, if it did.
        self._stoppedEarlyReason = None
        # Set by stopAfterFailure(): the recording failed, and what it wrote
        # is kept as stopped early (or removed when it wrote nothing).
        self._failureStop = False
        # The paths of a failed recording's output kept on disk, once kept.
        self._keptPartialOutput = None
        
        # Handshake for openStream completion (success or exception)
        self._opened_event = threading.Event()
        self._open_exception = None
        # Exception raised in the write loop (surfaced to the producer so it
        # never blocks forever on a dead writer; see enqueue_frames).
        self._write_exception = None
        # Set by abort(): queued frames are discarded and the partial output is
        # deleted (abortStream) instead of being flushed and finalized.
        self._abort_event = threading.Event()
        self._stop_requested = threading.Event()
        self._stop_lock = threading.Lock()
        self._stream_cleanup_done = threading.Event()
        # Progress ticks (queue items consumed, batches written, finalize
        # steps) and the current phase, read by _request_stop's drain wait.
        self._progress = 0
        self._phase = 'writing'

    def _abort_partial_stream(self):
        """Best-effort partial-output cleanup, owned by the writer thread."""
        if self._stream_cleanup_done.is_set():
            return
        try:
            self._storer.abortStream(
                self._filePaths, self._fileDests, self._saveMode
            )
            publication = getattr(self._recordingManager, '_hdf5Publication', None)
            if publication is not None:
                publication.discard_missing_unfinalized()
        except Exception as cleanupError:
            logger.error(
                f'Recording writer failed to clean up partial output: '
                f'{cleanupError}',
                exc_info=True,
            )
        finally:
            self._stream_cleanup_done.set()

    def _publish_finalized_hdf5(self):
        """Publish closed HDF5 data; completion of writing is not scan success."""
        publication = getattr(self._recordingManager, '_hdf5Publication', None)
        staged = tuple(path for path in self._publicPaths.values()
                       if publication is not None and publication.pending(path))
        if staged:
            publication.mark_finalized(staged, deferred=self._singleLapseFile)
            # Never run destructive cleanup after a publication failure.
            self._stream_cleanup_done.set()
            if self._publishHdf5OnFinalize:
                publication.publish(staged)

    def _retained_output_paths(self):
        return sorted({working if os.path.exists(working) else public
                       for detector, working in self._filePaths.items()
                       if isinstance(working, str)
                       for public in (self._publicPaths[detector],)})

    def _keepOrAbortPartialStream(self, reason):
        """After a failure, keep what the recording wrote, marked as stopped
        early with ``reason``; remove the output only when nothing was written.

        A truncated recording is worth more than none. Its failure is still
        reported; the file says where it stops and why. RAM-only output
        and streams without any confirmed frames retain the empty cleanup path.
        A failed first write is discarded unless the backend confirms that
        some frames of that batch were committed.
        """
        if self._stream_cleanup_done.is_set():
            return
        if (self._saveMode not in (SaveMode.Disk, SaveMode.DiskAndRAM)
                or (not self._writeAttempted and not any(self._currentFrames.values()))):
            self._abort_partial_stream()
            return
        paths = sorted({
            path for path in self._filePaths.values() if isinstance(path, str)
        })
        discarded = False
        try:
            noteStopped = getattr(self._storer, 'noteStoppedEarly', None)
            if callable(noteStopped):
                noteStopped(reason)
            recover = getattr(self._storer, 'recoverableFrameCounts', None)
            if callable(recover):
                for name, count in recover().items():
                    self._currentFrames[name] = max(self._currentFrames.get(name, 0), count)
            if not any(self._currentFrames.values()):
                # No acknowledged or backend-confirmed frames: discard this
                # generation. Shared lapse storers preserve earlier points.
                discarded = True
                self._abort_partial_stream()
                return
            self._phase = 'finalizing'
            self._storer.finalizeStream(
                self._currentFrames,
                self._filePaths,
                self._recordingManager,
                self._saveMode,
            )
            self._publish_finalized_hdf5()
            paths = self._retained_output_paths()
            logger.warning(
                f'The recording failed after {dict(self._currentFrames)} '
                f'frames were written. They are kept in {", ".join(paths)}, '
                f'marked as stopped early: {reason}'
            )
        except Exception as finalizeError:
            publication = getattr(self._recordingManager, '_hdf5Publication', None)
            if publication is not None and not isinstance(finalizeError, Hdf5PublicationError):
                publication.withhold(self._publicPaths.values())
            # Left as written rather than removed: whatever it holds is the
            # user's to recover.
            logger.error(
                f'Could not finalize the partial recording in '
                f'{", ".join(paths)} ({finalizeError}); the file(s) are left '
                f'in place as written, without the stopped-early mark.',
                exc_info=True,
            )
            closePartial = getattr(self._storer, 'closePartialStream', None)
            if callable(closePartial):
                try:
                    closePartial(dict(self._currentFrames))
                except Exception as closeError:
                    logger.error(
                        f'Could not close the partial recording: {closeError}',
                        exc_info=True,
                    )
        finally:
            if not discarded:
                self._keptPartialOutput = self._retained_output_paths()
            self._stream_cleanup_done.set()

    @property
    def keptPartialOutput(self):
        """The paths of a failed recording's output kept on disk, or None."""
        return self._keptPartialOutput

    def _raise_if_failed(self):
        if self._open_exception is not None:
            raise self._open_exception
        if self._write_exception is not None:
            raise self._write_exception

    @staticmethod
    def _logical_axes(mode, n_frames, scan_dims, logical_rank, scan_driven,
                      planned_frames=None):
        """Name the dimensions the acquisition produced, not writer wrappers.

        ``planned_frames`` is the frame count the recording planned for this
        detector, where it planned one. The file's own axes were named from
        it before a frame arrived (``startRecording`` builds the storer's
        ``OmeImageMeta`` with ``max(2, planned)``), so the frame axis is
        named from the same number here: a camera scan stopped after 4 of
        2000 frames is the ``T`` stream the file says, not a ``Z`` stack of
        4 planes. Without a plan the frames written decide, as before.
        """
        if logical_rank < 2:
            raise ValueError(
                f'A recorded image needs at least Y/X, got rank {logical_rank}'
            )
        target_leading = logical_rank - 2
        naming_frames = (n_frames if planned_frames is None
                         else max(2, int(planned_frames)))
        base = ''.join(
            axis.upper()
            for axis in _ome.axes_for_recording(
                mode, naming_frames, scan_dims, scan_driven=scan_driven)
        )
        leading = list(base[:-2])
        if (planned_frames is not None and n_frames <= 1 and leading
                and (not scan_driven or leading == ['T'])):
            # The plan names a frame axis that a payload of one frame does
            # not have (its wrapper is named by the caller). A scan-driven
            # detector's Z is inside its frame and stays.
            leading = leading[1:]
        # A scan-driven detector returns one assembled raw frame. Extra axes in
        # that frame are channels first, then Z. For an actual sequence of
        # assembled frames, the writer's outer dimension is logical time.
        candidates = (
            (('T', 'C', 'Z') if scan_driven else ('T', 'Z', 'C'))
            if n_frames > 1
            else (('C', 'Z') if scan_driven else ('Z', 'C'))
        )
        for axis in candidates:
            if len(leading) >= target_leading:
                break
            if axis not in leading:
                leading.append(axis)
        if len(leading) != target_leading:
            raise ValueError(
                f'Cannot describe rank-{logical_rank} recording payload with '
                'the supported T/C/Z/Y/X axis model'
            )
        order = {'T': 0, 'C': 1, 'Z': 2}
        leading.sort(key=order.__getitem__)
        return ''.join(leading) + 'YX'

    @classmethod
    def _layout_logical_axes(cls, layout, n_frames, logical_rank):
        """The payload's axes as its acquisition layout declares them, or None.

        See :func:`imswitch.imcommon.model.ome_from_layout.axes_from_layout`
        for the rules; ``None`` means the caller keeps the frame-count guess.
        """
        declared = axes_from_layout(layout, n_frames, logical_rank)
        return None if declared is None else declared.letters

    def _declared_layout(self, detectorName):
        """This detector's recorded acquisition layout, or None."""
        return layoutFromAttrs(self._attrs.get(detectorName))

    def _container_axes(self, detectorName, layout, rank):
        """The axes the container was named with, for an array of ``rank``
        stored axes, or None when the layout cannot name them.

        One source for the container and the locator: the metadata the storer
        was given (``omeMeta``), made to the stored rank exactly as the
        container does (:meth:`OmeImageMeta.padded_to`). Where that metadata
        is not at hand (a writer driven without a storer's metadata) the same
        layout function names them, for the frame count the container was
        named for (at least two: the frame axis present).
        """
        meta = ((getattr(getattr(self, '_storer', None), 'omeMeta', None) or {})
                .get(detectorName))
        if (meta is not None
                and (meta.annotations or {}).get(_ome.AXES_SOURCE_KEY)
                == _ome.AXES_SOURCE_LAYOUT):
            return meta.padded_to(rank).axes_string
        declared = axes_from_layout(layout, 2)
        if declared is None or len(declared.letters) < rank:
            return None
        return declared.letters[len(declared.letters) - rank:]

    def _note_axes_unresolved(self, detectorName):
        """Say in the file's metadata that its axes could not be resolved."""
        try:
            attrs = self._attrs.setdefault(detectorName, {})
            attrs[_ome.AXES_SOURCE_KEY] = _ome.AXES_SOURCE_UNRESOLVED
            meta = ((getattr(getattr(self, '_storer', None), 'omeMeta', None)
                     or {}).get(detectorName))
            if meta is not None:
                meta.annotations[_ome.AXES_SOURCE_KEY] = _ome.AXES_SOURCE_UNRESOLVED
        except Exception:  # noqa: BLE001 - metadata never costs the recording
            pass

    def _payload_axes(self, detectorName, layout, n_frames, stored_shape,
                      logical_shape, remove_frame_wrapper):
        """``(axes, stored_axes)`` of one payload; ``('', '')`` when unresolved.

        Never raises: a payload whose axes cannot be named is still located,
        without axes, and the file's ``Axes:source`` says ``unresolved``.
        """
        try:
            if layout is not None:
                stored_axes = self._container_axes(
                    detectorName, layout, len(stored_shape))
                if stored_axes is not None:
                    axes = stored_axes[1:] if remove_frame_wrapper else stored_axes
                    if (axes.endswith('YX') and len(set(stored_axes)) == len(stored_axes)):
                        return axes, stored_axes
                logger.warning(
                    f'Payload axes for "{detectorName}": the acquisition layout '
                    f'(storage axes {tuple(layout.storage_axes)}) cannot name '
                    f'this {len(stored_shape)}-axis array of {n_frames} '
                    f'frame(s); its axes are written as unresolved.')
                self._note_axes_unresolved(detectorName)
                return '', ''
            axes = self._logical_axes(
                self._recordingMode,
                n_frames,
                self._scanDims,
                len(logical_shape),
                self._scanDrivenDetectors.get(detectorName, False),
                planned_frames=(getattr(self, '_plannedFrames', None)
                                or {}).get(detectorName),
            )
            stored_axes = f'T{axes}' if remove_frame_wrapper else axes
            if len(set(stored_axes)) != len(stored_axes):
                # The wrapper cannot be called T beside a logical T, so it
                # takes the first letter the logical axes leave free.
                free = next((letter for letter in 'TCZ' if letter not in axes), None)
                if free is None:
                    raise ValueError('no free letter for the writer frame axis')
                logger.warning(
                    f'Payload for "{detectorName}" has a logical T axis inside '
                    f'a singleton writer frame; the writer frame is named '
                    f'{free} in its stored axes.')
                stored_axes = f'{free}{axes}'
            return axes, stored_axes
        except Exception as error:  # noqa: BLE001 - never lose data over metadata
            logger.warning(
                f'Payload axes for "{detectorName}" could not be named '
                f'({error}); the payload is located without axes.')
            self._note_axes_unresolved(detectorName)
            return '', ''

    def _final_payload_locators(self, payload_info):
        locators = {}
        for detectorName, info in payload_info.items():
            if info is None:
                # Preserve the resolved path for compatibility. There is no
                # exact group/shape to publish when a detector wrote no array.
                locators[detectorName] = PayloadLocator(
                    path=str(self._publicPaths[detectorName]),
                    detector=detectorName,
                )
                continue
            n_frames = int(self._currentFrames.get(detectorName, 0))
            stored_shape = tuple(int(size) for size in info.stored_shape)
            remove_frame_wrapper = bool(
                info.frame_axis_stored and n_frames == 1
            )
            logical_shape = (
                stored_shape[1:] if remove_frame_wrapper else stored_shape
            )
            axes, stored_axes = self._payload_axes(
                detectorName, self._declared_layout(detectorName), n_frames,
                stored_shape, logical_shape, remove_frame_wrapper)
            locators[detectorName] = PayloadLocator(
                path=str(self._publicPaths[detectorName]),
                detector=detectorName,
                group=info.group,
                axes=axes,
                stored_axes=stored_axes,
                shape=logical_shape,
                stored_shape=stored_shape,
            )
        return locators

    def run(self):
        """Writer thread main loop."""
        try:
            # Open streaming session (h5py/zarr file handles must be touched by one thread only)
            self._storer.openStream(
                fileDests=self._fileDests,
                detectorNames=self._detectorNames,
                shapes=self._shapes,
                attrs=self._attrs,
                singleMultiDetectorFile=self._singleMultiDetectorFile,
                singleLapseFile=self._singleLapseFile,
                saveMode=self._saveMode
            )
        except Exception as e:
            # openStream may have created a subset of its files/handles before
            # failing. Clean that partial session in the writer thread, which
            # is the only thread allowed to own those backend objects.
            # Store exception to re-raise on acquisition thread
            self._open_exception = e
            self._abort_partial_stream()
            self._opened_event.set()
            return
        
        # Signal that openStream succeeded
        self._opened_event.set()
        
        # Main write loop: process frames until sentinel
        try:
            while True:
                try:
                    item = self._queue.get(timeout=WRITE_FLUSH_MAX_LATENCY_S)
                except queue.Empty:
                    # Nothing new arrived, but what has already arrived may be
                    # overdue on disk.
                    self._flush_stale_batches()
                    continue
                self._progress += 1
                if isinstance(item, tuple) and len(item) in (3, 4):
                    # Release the producer's reservation as soon as the chunk
                    # leaves the queue: from here the frames are this thread's
                    # to batch and write.
                    with self._queuedBytesLock:
                        self._queuedBytes = max(
                            0, self._queuedBytes - int(item[2])
                        )
                    item = (item[0], item[1]) + tuple(item[3:])

                if item is None:
                    # Sentinel. On abort, discard partial output; otherwise flush
                    # remaining batches and finalize normally.
                    if self._abort_event.is_set():
                        self._storer.abortStream(
                            self._filePaths, self._fileDests, self._saveMode
                        )
                        publication = getattr(
                            self._recordingManager, '_hdf5Publication', None
                        )
                        if publication is not None:
                            publication.discard_missing_unfinalized()
                        self._stream_cleanup_done.set()
                    else:
                        self._flush_all_batches()
                        if not self._stoppedEarlyReason:
                            # The writer has the authoritative number of committed frames.
                            for name, count in self._currentFrames.items():
                                planned = self._attrs.get(name, {}).get('recording:planned_frames')
                                try:
                                    short = planned is not None and count < int(planned)
                                except (TypeError, ValueError):
                                    short = False
                                if short:
                                    self.noteStoppedEarly('Recording ended before the planned frame count')
                                    break
                        if self._stoppedEarlyReason:
                            notify = getattr(self._recordingManager, '_noteSessionStoppedEarly', None)
                            if callable(notify):
                                notify(self._recordingGeneration, self._stoppedEarlyReason)
                        if (self._failureStop
                                and not any(self._currentFrames.values())):
                            # The recording failed before a frame was
                            # written: there is nothing to keep.
                            self._abort_partial_stream()
                            break
                        payloadInfo = {
                            detectorName: self._storer.streamPayloadInfo(
                                detectorName, self._currentFrames
                            )
                            if hasattr(self._storer, 'streamPayloadInfo')
                            else None
                            for detectorName in self._detectorNames
                        }
                        finalLocators = self._final_payload_locators(payloadInfo)
                        # A user abort can arrive while a slow backend is
                        # flushing. Re-check at both blocking boundaries so a
                        # late abort cannot leave a finalized file behind
                        # while the session reports it discarded.
                        if self._abort_event.is_set():
                            self._storer.abortStream(
                                self._filePaths,
                                self._fileDests,
                                self._saveMode,
                            )
                        else:
                            noteDiscarded = getattr(self._storer, 'noteDiscardedFrames', None)
                            if callable(noteDiscarded):
                                noteDiscarded(
                                    dict(self._discardedFrames),
                                    preScan=getattr(self, '_preScanDiscarded', None),
                                )
                            noteStopped = getattr(self._storer, 'noteStoppedEarly', None)
                            if self._stoppedEarlyReason and callable(noteStopped):
                                noteStopped(self._stoppedEarlyReason)
                            self._phase = 'finalizing'
                            self._storer.finalizeStream(
                                self._currentFrames,
                                self._filePaths,
                                self._recordingManager,
                                self._saveMode,
                            )
                            self._progress += 1
                            if self._abort_event.is_set():
                                self._storer.abortStream(
                                    self._filePaths,
                                    self._fileDests,
                                    self._saveMode,
                                )
                            else:
                                self._publish_finalized_hdf5()
                                if self._failureStop:
                                    self._keptPartialOutput = self._retained_output_paths()
                                if self._recordingManager is not None:
                                    self._recordingManager.registerPayloadLocators(
                                        self._recordingGeneration, finalLocators,
                                    )
                        self._stream_cleanup_done.set()
                    break

                # Discard frames once an abort has been requested.
                if self._abort_event.is_set():
                    continue

                # Real frame item: (detectorName, frames[, auxiliary])
                detectorName, frames = item[0], item[1]
                carried = item[2] if len(item) > 2 else None
                
                # Append to batch
                if not self._batches[detectorName]:
                    self._batch_started[detectorName] = time.monotonic()
                self._batches[detectorName].append(frames)
                self.__dict__.setdefault('_batchAuxiliary', {}).setdefault(
                    detectorName, []).extend(carried or [None] * len(frames))
                self._batch_frame_counts[detectorName] += len(frames)
                
                # Flush batch if threshold reached
                if self._batch_frame_counts[detectorName] >= WRITE_BATCH_FRAMES:
                    self._flush_batch(detectorName)
                # And any batch, this detector's or another's, that has been
                # waiting longer than a reader should have to.
                self._flush_stale_batches()
        
        except Exception as e:
            # Record the failure and exit. Do NOT re-raise into the thread void:
            # the producer (enqueue_frames) and finish() detect the dead writer
            # via is_alive() and surface this exception, so the acquisition
            # thread never blocks forever on a full queue.
            logger.exception(f"WriterThread failed during write loop: {e}")
            self._write_exception = e
            if isinstance(e, Hdf5PublicationError):
                self._stream_cleanup_done.set()
                return
            # A write/finalize failure is not a successful recording, and is
            # reported as a failure. What was written before it is kept,
            # marked as stopped early with the reason, so it cannot pass for
            # a completed acquisition; a stream with nothing written is
            # removed.
            step = (
                'Finalizing' if self._phase == 'finalizing' else 'Writing'
            )
            self._keepOrAbortPartialStream(
                f'{step} the recording failed ({type(e).__name__}: {e}); '
                f'the recording stopped there.'
            )
    
    def _flush_batch(self, detectorName):
        """Flush accumulated frames for a detector to disk."""
        if not self._batches[detectorName]:
            return
        
        # Concatenate all accumulated frames
        batch = np.concatenate(self._batches[detectorName], axis=0)
        
        # Write batch (compression + I/O happens here, off acquisition thread)
        self._writeAttempted = True
        self._storer.writeFrames(detectorName, batch)
        # Image frames were committed even if the auxiliary stream fails.
        self._currentFrames[detectorName] += len(batch)
        # Then what travels with those frames, in the same order.
        carried = self.__dict__.setdefault('_batchAuxiliary', {}).pop(detectorName, [])
        writeAuxiliary = getattr(self._storer, 'writeFrameAuxiliary', None)
        if callable(writeAuxiliary):
            # Every batch, carried or not: a declared stream keeps a row per
            # frame (NaN for one that carried nothing), in step with them.
            writeAuxiliary(detectorName, carried or [None] * len(batch))
        
        self._progress += 1

        # Clear batch
        self._batches[detectorName] = []
        self._batch_frame_counts[detectorName] = 0
        self._batch_started[detectorName] = None

    def _flush_stale_batches(self):
        """Write any batch that has been accumulating for too long."""
        if self._abort_event.is_set():
            return
        now = time.monotonic()
        for detectorName in self._detectorNames:
            started = self._batch_started.get(detectorName)
            if started is None or not self._batches[detectorName]:
                continue
            if now - started >= WRITE_FLUSH_MAX_LATENCY_S:
                self._flush_batch(detectorName)
    
    def _flush_all_batches(self):
        """Flush all remaining per-detector batches."""
        for detectorName in self._detectorNames:
            self._flush_batch(detectorName)
    
    def wait_for_open(self, timeout=WRITER_OPEN_TIMEOUT_S):
        """Wait for openStream handshake and re-raise any exception.
        
        Returns:
            None if openStream succeeded
            
        Raises:
            Any exception that occurred during openStream
        """
        if not self._opened_event.wait(timeout):
            raise TimeoutError(
                f'Recording writer did not open within {timeout:g} seconds'
            )
        self._raise_if_failed()
    
    def enqueue_frames(self, detectorName, frames, auxiliary=None):
        """Enqueue frames for the writer thread. ``auxiliary``: what travels
        with each frame (one ``{name: array}`` or ``None`` per frame), written
        in step with it.

        Blocks while the queue is full (intended backpressure), but NEVER
        forever: if the writer thread has died, raises so the failure surfaces
        on the acquisition thread instead of deadlocking the producer.

        A long block here is invisible in a log otherwise: the acquisition loop
        simply stops draining, and what gets reported is the *consequence* --
        a detector's chunk consumer overflowing, filled meanwhile by the
        live-view poller. Say that the producer stalled, and for how long, so
        the writer is a candidate rather than a deduction.
        """
        payloadBytes = _framesNBytes(frames)
        blockedSince = None
        lastReport = None
        stallReported = False
        while True:
            self._raise_if_failed()
            if not self.is_alive():
                raise RuntimeError(
                    'RecordingWriterThread is not running; frames cannot be '
                    'enqueued'
                )
            with self._queuedBytesLock:
                # An empty queue always admits, however large the payload:
                # otherwise a single chunk bigger than the whole budget -- one
                # assembled volume, say -- would wait for room that can never
                # appear.
                admitted = (
                    self._queuedBytes == 0
                    or self._queuedBytes + payloadBytes <= _writerQueueMaxBytes()
                )
                if admitted:
                    self._queuedBytes += payloadBytes
            if admitted:
                if auxiliary is None:
                    self._queue.put((detectorName, frames, payloadBytes))
                else:
                    self._queue.put((detectorName, frames, payloadBytes, list(auxiliary)))
                # Cover the race where the writer failed while this put was
                # completing. finish() performs the same check for a failure
                # that occurs after the producer's final enqueue.
                self._raise_if_failed()
                if not self.is_alive():
                    raise RuntimeError(
                        'RecordingWriterThread stopped while frames were being '
                        'enqueued'
                    )
                if stallReported:
                    logger.warning(
                        f'Recording producer resumed for "{detectorName}" '
                        f'after {time.time() - blockedSince:.1f}s blocked on '
                        f'the writer queue.'
                    )
                return
            else:
                self._raise_if_failed()
                if not self.is_alive():
                    raise RuntimeError(
                        'RecordingWriterThread died before frames could be '
                        'enqueued; recording aborted'
                    ) from self._write_exception
                # Writer still alive and draining - keep applying backpressure.
                if blockedSince is None:
                    # Said at once: the block itself is the event, and what
                    # follows it -- the detector queue filling behind a
                    # producer that has stopped draining -- is only
                    # explicable with this line already in the log.
                    blockedSince = lastReport = time.time()
                    stallReported = True
                    mib = 1024 * 1024
                    logger.warning(
                        f'Recording producer blocked enqueuing '
                        f'{payloadBytes / mib:.1f} MiB for "{detectorName}": '
                        f'the writer queue holds {self._queuedBytes / mib:.0f} '
                        f'of its {_writerQueueMaxBytes() // mib} MiB '
                        f'({memory_limits.settingRef("writerQueueBytes")}) '
                        f'and is not draining fast enough. Frames arriving '
                        f'meanwhile are held in the detector\'s chunk queue, '
                        f'bounded by '
                        f'{memory_limits.settingRef("perDetectorQueueBytes")}.'
                    )
                elif time.time() - lastReport >= PRODUCER_STALL_REPEAT_S:
                    lastReport = time.time()
                    logger.warning(
                        f'Recording producer still blocked after '
                        f'{time.time() - blockedSince:.0f}s enqueuing frames '
                        f'for "{detectorName}".'
                    )
                time.sleep(0.01)
                continue
    
    def noteDiscardedFrames(self, discarded: Dict[str, int],
                            preScan: Optional[Dict[str, int]] = None) -> None:
        """Record how many frames the producer dropped beyond the plan, and
        (``preScan``, None when the recording did not hold for a scan boundary)
        before the scan's first trigger."""
        self._discardedFrames = {k: int(v) for k, v in (discarded or {}).items() if int(v) > 0}
        self._preScanDiscarded = (
            None if preScan is None else {k: int(v) for k, v in preScan.items()}
        )

    def noteStoppedEarly(self, reason: str) -> None:
        """The producer ended the recording early; the files say why."""
        self._stoppedEarlyReason = str(reason)

    def stopAfterFailure(self, reason: str) -> None:
        """End an interrupted recording (user request or external failure).

        The frames received are written and finalized, marked as stopped
        early with ``reason``, and kept; a recording that wrote nothing is
        removed. A RAM recording is discarded, as by abort().
        """
        if self._saveMode not in (SaveMode.Disk, SaveMode.DiskAndRAM):
            self._request_stop(abort=True)
            return
        self._stoppedEarlyReason = str(reason)
        self._failureStop = True
        self._request_stop(abort=False)

    def finish(self):
        """Signal end of recording and wait for writer thread to complete.
        
        Uses a timeout to avoid deadlock if queue is full. The writer thread
        will drain the queue, making space for the sentinel.
        """
        self._request_stop(abort=False)

    def abort(self):
        """Abort: discard queued frames and partial output, then stop the writer.

        Unlike finish(), does NOT flush or finalize - the storer deletes the
        partial file(s)/store(s) via abortStream. Drains the queue aggressively
        so the sentinel is deliverable even under full-queue backpressure (the
        discarded frames are not needed).
        """
        self._request_stop(abort=True)

    def _request_stop(self, abort):
        if abort:
            self._abort_event.set()
        stopped_unexpectedly = False
        with self._stop_lock:
            if not self._stop_requested.is_set():
                self._stop_requested.set()
                if not self.is_alive():
                    stopped_unexpectedly = (
                        self._open_exception is None
                        and self._write_exception is None
                    )
                else:
                    # The queue is unbounded as a container -- the bound is the
                    # producer's byte budget -- so the sentinel always fits and
                    # never has to displace queued frames to get in.
                    self._queue.put(None)

        # join() itself rejects a thread that was never started. Surface that
        # as a lifecycle error rather than silently claiming success.
        if self.ident is None and not self.is_alive():
            self._raise_if_failed()
            raise RuntimeError('RecordingWriterThread was never started')

        if abort:
            self.join(timeout=WRITER_ABORT_TIMEOUT_S)
            if self.is_alive():
                raise TimeoutError(
                    'RecordingWriterThread did not finish within '
                    f'{WRITER_ABORT_TIMEOUT_S:g} seconds'
                )
        else:
            self._join_while_progressing()
        self._raise_if_failed()
        if stopped_unexpectedly:
            raise RuntimeError(
                'RecordingWriterThread stopped before finalization completed'
            )


    def pendingFrames(self):
        """Frames not yet on disk: queued chunks are counted by their length,
        plus the per-detector batches still being accumulated."""
        pending = sum(self._batch_frame_counts.values())
        with self._queue.mutex:
            items = list(self._queue.queue)
        for item in items:
            if item is not None:
                pending += len(item[1])
        return pending

    def _join_while_progressing(self):
        """Wait for the writer to drain and finalize, giving up only on a
        stall. Raises TimeoutError naming the phase and the backlog."""
        startedAt = time.monotonic()
        lastProgress = self._progress
        lastChange = startedAt
        loggedSlow = False
        while True:
            self.join(timeout=0.5)
            if not self.is_alive():
                return
            now = time.monotonic()
            progress = self._progress
            if progress != lastProgress:
                lastProgress = progress
                lastChange = now
            phase = self._phase
            limit = (
                WRITER_FINALIZE_TIMEOUT_S if phase == 'finalizing'
                else WRITER_STALL_TIMEOUT_S
            )
            if now - lastChange >= limit:
                raise TimeoutError(
                    f'RecordingWriterThread made no progress for {limit:g} s '
                    f'while {phase} ({self._queue.qsize()} queued chunks, '
                    f'{self.pendingFrames()} frames pending, '
                    f'{self._queuedBytes / (1024 * 1024):.0f} MiB in flight)'
                )
            if not loggedSlow and now - startedAt >= 5.0:
                loggedSlow = True
                logger.info(
                    'Recording writer is still draining: '
                    f'{self._queue.qsize()} queued chunks, '
                    f'{self.pendingFrames()} frames pending, '
                    f'{self._queuedBytes / (1024 * 1024):.0f} MiB in flight; '
                    'waiting for it to finish rather than discarding the '
                    'recording.'
                )


def _describeFailure(error) -> str:
    """``error`` in plain words, with its type unless it is a plain
    RuntimeError, whose message already says what happened."""
    if type(error) is RuntimeError:
        return str(error) or 'RuntimeError'
    return f'{type(error).__name__}: {error}'


def _keptOutputNote(writerThread):
    """What a failed recording kept on disk, for its failure message; None
    when it kept nothing."""
    kept = writerThread.keptPartialOutput
    if kept:
        return (
            f'The frames written before the failure were kept in '
            f'{", ".join(kept)}, marked as stopped early.'
        )
    if writerThread.is_alive() and not writerThread._abort_event.is_set():
        paths = sorted({
            path for path in writerThread._filePaths.values()
            if isinstance(path, str)
        })
        if paths and writerThread._saveMode in (SaveMode.Disk, SaveMode.DiskAndRAM):
            return (
                f'The file(s) are left in place at {", ".join(paths)}; the '
                f'writer may still be completing them.'
            )
    return None


class RecordingWorker(Worker):
    def __init__(self, recordingManager):
        super().__init__()
        self.__logger = initLogger(self)
        self.__recordingManager = recordingManager
        self.__logger = initLogger(self)
        self._writerThread = None
        self._producerActive = False
        # The storage profile this session writes with, resolved and checked by
        # RecordingManager.startRecording before the worker starts.
        self.storageProfile = _storage.DEFAULT_PROFILE
        # A scan-bound recording discards what it reads until the scan's frame
        # boundary (RecordingManager.markScanBoundary). The lock makes "read
        # the detector and decide" one step, so a frame read before the
        # boundary instant is always discarded and one read after is never.
        self.holdUntilScanBoundary = False
        self._boundaryLock = threading.Lock()
        self._boundaryReleased = True
        self._preScanDiscarded: Dict[str, int] = {}

    def requestWriterAbort(self):
        writerThread = self._writerThread
        if writerThread is not None:
            # Do not enqueue the sentinel here: the producer can still be
            # enqueuing a chunk. Its finally block owns draining/finalization.
            if self._producerActive:
                writerThread.noteStoppedEarly('Recording interrupted')
            else:
                # A timed-out/orphaned writer has no producer left to drain it.
                writerThread.stopAfterFailure('Recording interrupted')

    def _clearWriterReferenceIfStopped(self, writerThread):
        """Forget a writer only after its thread is proven terminated."""
        try:
            stopped = not writerThread.is_alive()
        except Exception:
            stopped = False
        if stopped and self._writerThread is writerThread:
            self._writerThread = None
        return stopped

    def run(self):
        self._producerActive = True
        detectorsManager = self.__recordingManager.detectorsManager
        # Lease exactly the detectors being recorded, not every
        # forAcquisition detector. Scan-driven participants are additionally
        # held by the scan's own SCAN lease, so a recording that names one
        # keeps it armed across the whole recording rather than only for the
        # scan iteration.
        detectorNames = list(getattr(self, 'detectorNames', None) or [])
        acqHandle = None
        try:
            # Keep acquisition inside the guarded lifecycle. Previously an
            # acquire failure escaped before readiness was signalled and before
            # RecordingManager.record was reset, wedging scan-start waiters and
            # the recording UI.
            if detectorNames:
                acqHandle = detectorsManager.acquire(
                    detectorNames, LeasePurpose.RECORDING
                )
            self._record()
            self._logMemoryAfterRecording(detectorNames)

        except Exception as e:
            self.__logger.error(f'Recording failed: {e}', exc_info=True)
            self._logMemoryAfterRecording(detectorNames)
            signalFailure = getattr(
                self.__recordingManager, '_signalRecordingFailed', None
            )
            if callable(signalFailure):
                signalFailure(
                    e, getattr(self, 'recordingGeneration', None)
                )

            # If setup failed before _record announced readiness, wake any scan
            # controller waiting to emit TTL and make that wait return False.
            if not self.__recordingManager.waitForAcquisitionStarted(timeout=0):
                self.__recordingManager._signalAcquisitionFailed()

            # _record owns normal writer finalization once it enters its main
            # loop. Failures before that loop (file setup, writer open, mode
            # validation) leave RecordingManager.record True and need explicit
            # abort/manager cleanup here.
            if self.__recordingManager.record or self._writerThread is not None:
                writerThread = self._writerThread
                if writerThread is not None:
                    try:
                        writerThread.stopAfterFailure(f'The recording failed: {_describeFailure(e)}')
                    except Exception as cleanupError:
                        self.__logger.error(
                            f'Failed to abort recording writer: {cleanupError}',
                            exc_info=True,
                        )
                    finally:
                        self._clearWriterReferenceIfStopped(writerThread)
                try:
                    # This callback is running on the recording worker's own
                    # QThread. Never wait for that same thread, and do not let
                    # a detector-flush or signal-slot failure bypass the lease
                    # release in the outer finally.
                    self.__recordingManager.endRecording(
                        emitSignal=False, wait=False
                    )
                except Exception as cleanupError:
                    self.__logger.error(
                        f'Failed to finish recording manager cleanup: '
                        f'{cleanupError}',
                        exc_info=True,
                    )

        finally:
            if acqHandle is not None:
                try:
                    detectorsManager.release(acqHandle)
                except Exception as e:
                    self.__logger.error(
                        f'Failed to release recording detector lease: {e}',
                        exc_info=True,
                    )
            from imswitch.imcontrol.model.devices.acquisition_gate import get_acquisition_gate
            get_acquisition_gate().release(getattr(self, 'acquisitionTicket', None))
            self.acquisitionTicket = None
            self._producerActive = False
    
    def _getFileDests(self):
        """Resolve physical destinations and unchanged public recording names.

        Only disk-backed HDF5 timelapses are staged. The writer must receive
        physical paths for its post-close metadata rewrite and abort cleanup.
        The public-path mapping is retained separately for payload locators.
        """
        singleMultiDetectorFile = self.singleMultiDetectorFile
        lapse = self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse)
        singleLapseFile = lapse and self.singleLapseFile
        stageHdf5 = (
            lapse and self.saveFormat == SaveFormat.HDF5
            and self.saveMode == SaveMode.Disk
        )

        if self.saveFormat == SaveFormat.TIFF:
            extension = 'ome.tiff'
        elif self.saveFormat == SaveFormat.HDF5:
            extension = 'hdf5'
        elif self.saveFormat == SaveFormat.ZARR:
            extension = 'zarr'
        else:
            raise ValueError(f'Unsupported save format: {self.saveFormat}')

        publicPaths = {}
        filePaths = {}
        resolved = {}
        publication = self.__recordingManager._hdf5Publication
        for detectorName in self.detectorNames:
            if singleMultiDetectorFile and self.saveFormat != SaveFormat.TIFF:
                baseFilePath = f'{self.savename}.{extension}'
            else:
                baseFilePath = f'{self.savename}_{detectorName}.{extension}'

            pinned = self.__recordingManager._lapseFilePaths
            isLaterLapseItem = singleLapseFile and int(
                getattr(self, 'recLapseIndex', 0) or 0
            ) > 0
            if baseFilePath in resolved:
                public = resolved[baseFilePath]
            elif isLaterLapseItem and baseFilePath in pinned:
                public = pinned[baseFilePath]
            elif stageHdf5:
                public = self.__recordingManager.reserveStagedHdf5Path(baseFilePath)
            else:
                public = self.__recordingManager.getSaveFilePath(
                    baseFilePath,
                    allowOverwriteDisk=isLaterLapseItem and self.saveMode != SaveMode.RAM,
                    allowOverwriteMem=isLaterLapseItem and self.saveMode == SaveMode.RAM,
                )
            resolved[baseFilePath] = public
            publicPaths[detectorName] = public
            if singleLapseFile:
                pinned[baseFilePath] = public
            filePaths[detectorName] = (
                publication.working_path(public) if stageHdf5 else public
            )

        fileDests = {}
        for detectorName in self.detectorNames:
            if self.saveMode == SaveMode.RAM:
                memRecordings = self.__recordingManager._memRecordings
                if (filePaths[detectorName] not in memRecordings or
                        memRecordings[filePaths[detectorName]].closed):
                    memRecordings[filePaths[detectorName]] = BytesIO()
                fileDests[detectorName] = memRecordings[filePaths[detectorName]]
            else:
                fileDests[detectorName] = filePaths[detectorName]

        self._publicFilePaths = publicPaths
        # Only independent files publish at the writer terminal. A shared
        # single-file lapse is owned by RecordingController's run terminal.
        self._publishHdf5OnFinalize = bool(stageHdf5 and not singleLapseFile)

        # Public names remain authoritative; their "complete" flag stays
        # false until the physical working file has actually been published.
        try:
            self.__recordingManager.registerPayloadLocators(
                getattr(self, 'recordingGeneration', None),
                {
                    name: PayloadLocator(path=str(path), detector=name)
                    for name, path in publicPaths.items()
                },
            )
        except Exception:
            pass
        return fileDests, filePaths

    def _recordingPlan(self, recFrames=None, numCamTTL=None) -> _ome.RecordingPlan:
        """The worker's inputs as a :class:`recording_metadata.RecordingPlan`.

        Read off the instance dict: ``startRecording`` copies these fields onto
        the worker before it runs, and the frame-accounting helpers are also
        exercised on partially configured workers (tests, dry runs), which
        must see a default rather than an attribute error. ``recFrames`` and
        ``numCamTTL`` may be given explicitly, as ``_record`` does.
        """
        state = self.__dict__
        recMode = state.get('recMode')
        saveFormat = state.get('saveFormat')
        if numCamTTL is None:
            numCamTTL = state.get('numCamTTL') or {}
        return _ome.RecordingPlan(
            rec_mode=getattr(recMode, 'name', str(recMode or '')),
            rec_frames=recFrames if recFrames is not None else state.get('recFrames'),
            num_cam_ttl=dict(numCamTTL),
            acquisition_layouts=state.get('acquisitionLayouts') or {},
            source_format=getattr(saveFormat, 'name', 'HDF5'),
            num_timepoints=int(state.get('recLapseTotal') or 1),
            lapse_index=int(state.get('recLapseIndex') or 0),
            single_lapse_file=bool(state.get('singleLapseFile') or False),
            lapse_interval_s=state.get('recLapseIntervalS'),
            planned_start_time=state.get('recLapseScheduledTime'),
        )

    def _exposureTimeFor(self, detectorName):
        """The detector's exposure time in ms for the attrs, or ``None``."""
        try:
            detector = self.__recordingManager.detectorsManager[detectorName]
        except Exception as e:
            logger.debug(
                "Could not get exposure time for detector %s: %s",
                detectorName, e
            )
            return None
        return _ome.exposure_time_ms_for(detector)

    def _augment_attrs_with_recording_metadata(
        self,
        attrs: Dict[str, Dict[str, Any]],
        expected_frames: Dict[str, int] | None = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Augment attrs with acquisition and live-source recording metadata.

        The attribute block itself is
        :func:`recording_metadata.build_recording_attrs`, shared with the
        in-process live reconstruction path so both describe an acquisition
        identically; this method only supplies the worker's plan, one start
        time for the whole session and each detector's exposure.

        Args:
            attrs: Dict mapping detector name to flat metadata dict.
            expected_frames: Optional total frame count per detector.

        Returns:
            New dict with augmented metadata for each detector.
        """
        plan = self._recordingPlan()
        acquisition_start = datetime.now(timezone.utc).isoformat()
        expected_frames = expected_frames or {}
        augmented = {}
        for detectorName, detector_attrs in attrs.items():
            augmented[detectorName] = _ome.build_recording_attrs(
                plan,
                detectorName,
                detector_attrs,
                expected_frames=expected_frames.get(detectorName),
                exposure_time_ms=self._exposureTimeFor(detectorName),
                start_time=acquisition_start,
            )
        return augmented

    def _isScanDrivenDetector(self, detectorName) -> bool:
        try:
            detector = self.__recordingManager.detectorsManager[detectorName]
        except Exception:
            return False
        return bool(getattr(detector, 'isScanDriven', False))

    def _expectedFramesFor(self, detectorName, recFrames, numCamTTL) -> int:
        """How many frames this detector produces for the recording session.

        The rules (a camera yields one frame per scan position, a scan-driven
        detector one assembled image per scan, a recorded layout answers
        first) live in :func:`recording_metadata.expected_frames_for`, shared
        with the live reconstruction path; this method only supplies the
        worker's plan and whether the detector is scan-driven.
        """
        return _ome.expected_frames_for(
            self._recordingPlan(recFrames, numCamTTL),
            detectorName,
            is_scan_driven=self._isScanDrivenDetector(detectorName),
        )

    def plannedMemoryBytes(self) -> Optional[int]:
        """The frame bytes this session -- and a lapse's remaining
        timepoints -- will record, or None when the length is not known
        (time or Run until STOP, an unreadable plan). A scan-driven
        detector's volume is sized only when its scan is built, so it is left
        to the running limit."""
        planned = (RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
                   RecMode.CameraLapse)
        if self.recMode not in planned or self.recFrames is None:
            return None
        scanMode = self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
        total = 0
        try:
            for name in self.detectorNames:
                if scanMode and self._isScanDrivenDetector(name):
                    continue
                detector = self.__recordingManager.detectorsManager[name]
                frameBytes = (int(np.prod(detector.shape, dtype=np.int64))
                              * int(np.dtype(detector.dtype).itemsize))
                total += frameBytes * self._expectedFramesFor(
                    name, self.recFrames, self.numCamTTL or {})
        except Exception:
            return None
        if self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse):
            total *= max(1, int(getattr(self, 'recLapseTotal', 1) or 1)
                         - int(getattr(self, 'recLapseIndex', 0) or 0))
        return total

    def _stallAllowanceFor(self, detectorName) -> float:
        """How long this detector may go without a frame before it is stalled.

        The larger of the flat floor and a few of the detector's own declared
        frame intervals, or of its exposure where it declares no interval (a
        frame cannot arrive faster than it integrates). The exposure only
        sizes this allowance; it is never an interval in the image metadata.
        A detector that declares nothing keeps the floor exactly as before.
        """
        floor = float(self.stallTimeout)
        try:
            det = self.__recordingManager.detectorsManager[detectorName]
            interval = (
                self.__recordingManager._declaredFrameIntervalSeconds(det)
                or self.__recordingManager._declaredExposureSeconds(det))
        except Exception:
            return floor
        if interval is None or interval <= 0:
            return floor
        return max(floor, STALL_FRAME_INTERVALS * float(interval))

    def _scanIdleAllowance(self) -> float:
        """The scan's own longest stretch without a step, which a camera it
        triggers spends without a frame (0 when unknown)."""
        allowance = getattr(self.__recordingManager, 'scanIdleAllowance', None)
        if not callable(allowance):
            return 0.0
        try:
            return float(allowance(getattr(self, 'recordingGeneration', None)))
        except Exception:
            return 0.0

    def _stallReferenceTimeFor(self, detectorName, lastFrameTime):
        """Return when no-frame timing may begin, or ``None`` while scanning."""
        if (
            self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
            and self._isScanDrivenDetector(detectorName)
        ):
            completionTime = getattr(
                self.__recordingManager, 'scanCompletionTime', None
            )
            if not callable(completionTime):
                return None
            return completionTime(
                getattr(self, 'recordingGeneration', None)
            )
        return lastFrameTime

    def _record(self):
        """Unified streaming recording loop delegating all I/O to Storer.
        
        Collapses recMode branches into a single loop with stop-condition predicates.
        """
        # Validate inputs
        if len(self.detectorNames) < 1:
            raise ValueError('No detectors to record specified')
        
        # Prepare file destinations
        fileDests, filePaths = self._getFileDests()
        # A recording kept only in memory stops, keeping its frames, when it
        # reaches what it may hold (counted in frame bytes, shared by all its
        # detectors).
        memoryRoom = memoryWhy = None
        if self.saveMode == SaveMode.RAM:
            memoryRoom, memoryWhy = self.__recordingManager.memoryRecordingRoom()
        memoryUsed = 0
        
        # Get detector shapes
        shapes = {detectorName: self.__recordingManager.detectorsManager[detectorName].shape
                  for detectorName in self.detectorNames}
        self._logMemoryEstimate(shapes)

        # Initialize storer for streaming
        storerClass = self.__recordingManager._RecordingManager__storerMap[self.saveFormat]
        storer = storerClass(self.savename, self.__recordingManager.detectorsManager)
        storer.profile = self.storageProfile
        
        # Frame counters and stall watchdog timestamps
        currentFrame = {detectorName: 0 for detectorName in self.detectorNames}
        # Frames delivered beyond the plan, per detector (see the clip below).
        discardedFrames: Dict[str, int] = {}
        discardWarned: set = set()
        self.discardedFrames = discardedFrames
        holdForBoundary = bool(
            getattr(self, 'holdUntilScanBoundary', False)
            and self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
        )
        with self._boundaryLock:
            self._boundaryReleased = not holdForBoundary
            self._preScanDiscarded = (
                {detectorName: 0 for detectorName in self.detectorNames}
                if holdForBoundary else {}
            )
        lastFrameTime = {detectorName: time.time() for detectorName in self.detectorNames}
        stallAllowance = {
            detectorName: self._stallAllowanceFor(detectorName)
            for detectorName in self.detectorNames
        }
        
        # Prepare shapes for storer
        for detectorName in shapes:
            shape = shapes[detectorName]
            if len(shape) > 2:
                shapes[detectorName] = shape[-2:]
        
        expected_frames = None
        if self.recMode in [
            RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
            RecMode.CameraLapse,
        ]:
            recFrames = self.recFrames
            if recFrames is None:
                raise ValueError(
                    'recFrames must be specified in SpecFrames, ScanOnce, '
                    'ScanLapse or CameraLapse mode'
                )

            numCamTTL = self.numCamTTL if self.numCamTTL is not None else {}
            expected_frames = {
                detectorName: self._expectedFramesFor(detectorName, recFrames,
                                                      numCamTTL)
                for detectorName in self.detectorNames
            }
            # A recording that stalls or truncates almost always comes down to
            # this number being wrong for one detector: a scan-driven detector
            # emits ONE assembled frame per scan while a camera emits one per
            # position, so log what is actually being waited for, per detector.
            self.__logger.debug(
                f'{self.recMode.name} recording expects: '
                + ', '.join(
                    f'{name} {count} frame(s)'
                    f'{" [scan-driven]" if self._isScanDrivenDetector(name) else ""}'
                    for name, count in expected_frames.items()
                )
            )

        # Augment attrs with recording metadata (exposure, version, timestamp)
        augmented_attrs = self._augment_attrs_with_recording_metadata(
            self.attrs,
            expected_frames,
        )

        # Shared OME metadata for the storer (axes from recording mode + scan
        # geometry). A streaming stack is always (N, Y, X), so build with a
        # >=2 frame count to force the leading axis; the actual count is filled
        # in at finalize from the real frames written.
        mode = _ome.normalize_mode(self.recMode.name)
        scanDims = getattr(self, 'scanDims', None)
        scanStepSizes = getattr(self, 'scanStepSizes', None)
        frameIntervalS = (
            getattr(self, 'recLapseIntervalS', None)
            if self.recMode == RecMode.CameraLapse else None
        )
        # Where the acquisition is declared (a layout), the axes and their
        # steps are the declaration's; the frame-count guess names them only
        # for a recording without one. The file says which decided.
        layouts = {
            detectorName: layoutFromAttrs(augmented_attrs.get(detectorName))
            for detectorName in self.detectorNames
        }
        omeFrames = {
            detectorName: max(2, int((expected_frames or {}).get(detectorName, 2)))
            for detectorName in self.detectorNames
        }
        storer.omeMeta = {
            detectorName: self.__recordingManager.buildOmeMeta(
                detectorName, mode, omeFrames[detectorName],
                scanDims=scanDims,
                scanStepSizes=scanStepSizes,
                frameIntervalS=frameIntervalS,
                annotations=annotationsFromAttrs(
                    augmented_attrs.get(detectorName)),
                layout=layouts[detectorName])
            for detectorName in self.detectorNames
        }
        # What decided the axes and where each step came from goes into the
        # file's attributes too (HDF5, Zarr), not only into its OME metadata.
        for detectorName in self.detectorNames:
            augmented_attrs.setdefault(detectorName, {}).update(
                axesAttrsFromMeta(storer.omeMeta[detectorName]))

        # Start writer thread and wait for openStream handshake
        writerThread = WriterThread(
            storer=storer,
            fileDests=fileDests,
            detectorNames=self.detectorNames,
            shapes=shapes,
            attrs=augmented_attrs,
            singleMultiDetectorFile=self.singleMultiDetectorFile,
            singleLapseFile=(
                self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse)
                and self.singleLapseFile
            ),
            saveMode=self.saveMode,
            filePaths=filePaths,
            publicPaths=self._publicFilePaths,
            publishHdf5OnFinalize=self._publishHdf5OnFinalize,
            recordingManager=self.__recordingManager,
            recordingGeneration=getattr(self, 'recordingGeneration', None),
            recordingMode=mode,
            scanDims=scanDims,
            scanDrivenDetectors={
                detectorName: self._isScanDrivenDetector(detectorName)
                for detectorName in self.detectorNames
            },
            plannedFrames=expected_frames,
        )
        self._writerThread = writerThread
        writerThread.start()
        
        # Wait for openStream to complete (blocks until success or raises on error)
        writerThread.wait_for_open()
        
        # Determine stop condition based on recMode
        if self.recMode in [
            RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
            RecMode.CameraLapse,
        ]:
            nFramesPerDetector = expected_frames
            
            def should_stop():
                return not any(currentFrame[det] < nFramesPerDetector[det]
                               for det in self.detectorNames)
        
        elif self.recMode == RecMode.SpecTime:
            recTime = self.recTime
            if recTime is None:
                raise ValueError('recTime must be specified in SpecTime mode')
            
            startTime = time.time()
            
            def should_stop():
                return (time.time() - startTime) >= recTime
        
        elif self.recMode == RecMode.UntilStop:
            def should_stop():
                return False  # Only external record flag stops this mode
        
        else:
            raise ValueError('Unsupported recording mode specified')
        
        startedConsumers = []
        recordingSucceeded = False
        shouldStopNext = False
        # The loop polls every FRAME_POLL_INTERVAL; each emit is a queued
        # event for the GUI thread, so only report a value that changed.
        lastProgress = None
        # The frame shape each detector is being recorded with, from its
        # first written frames. A file holds one shape per detector.
        recordedShapes = {}
        try:
            # Establish an atomic per-consumer boundary after detector
            # ownership and writer readiness. Existing consumers retain
            # pre-boundary frames; this recording sees only frames captured
            # after it is fully armed. Registration is part of the guarded
            # transaction so a later detector failing cannot leak earlier
            # consumer queues.
            for detectorName in self.detectorNames:
                detector = (
                    self.__recordingManager.detectorsManager[detectorName]
                )
                startConsumer = getattr(
                    detector, 'startChunkConsumer', None
                )
                if callable(startConsumer):
                    # A recording wants the measurement, not the picture of
                    # it. For a point detector these differ: what reaches the
                    # screen is whatever its line-step view mode reduced the
                    # scan to, which is a display preference and was never
                    # meant to decide what got saved.
                    try:
                        startConsumer(_RECORDING_CHUNK_CONSUMER,
                                      kind=ChunkKind.RAW)
                    except TypeError:
                        # An out-of-tree detector predating the kind argument
                        # serves one representation; take it rather than fail.
                        startConsumer(_RECORDING_CHUNK_CONSUMER)
                else:
                    # Compatibility for out-of-tree detector implementations
                    # that have not yet adopted the atomic boundary API.
                    detector.releaseChunkConsumer(
                        _RECORDING_CHUNK_CONSUMER
                    )
                startedConsumers.append(detectorName)
            self.__recordingManager._signalAcquisitionStarted()
            self.__recordingManager._signalRecordingStarted(
                getattr(self, 'recordingGeneration', None)
            )

            while self.__recordingManager.record and not shouldStopNext:
                for detectorName in self.detectorNames:
                    # Skip detector if it has reached its frame target
                    if (self.recMode in [
                            RecMode.SpecFrames, RecMode.ScanOnce,
                            RecMode.ScanLapse, RecMode.CameraLapse,
                    ] and
                            currentFrame[detectorName] >= nFramesPerDetector[detectorName]):
                        continue
                    
                    # Get new frames
                    with self._boundaryLock:
                        newFrames = self._getNewFrames(detectorName)
                        frameAuxiliary = list(self.__dict__.get('_newFrameAuxiliary') or ())
                        changedShape, heldBack = (
                            self.__dict__.pop('_chunkShapeChange', None)
                            or (None, 0)
                        )
                        n = len(newFrames)
                        if not self._boundaryReleased:
                            # Read before the scan's frame boundary: not the
                            # scan's. Counted, not written.
                            if n + heldBack > 0:
                                self._preScanDiscarded[detectorName] = (
                                    self._preScanDiscarded.get(detectorName, 0)
                                    + n + heldBack
                                )
                            n = 0
                            changedShape = None
                    if n > 0:
                        shape = tuple(newFrames.shape[1:])
                        expected = recordedShapes.setdefault(detectorName, shape)
                        if shape != expected:
                            changedShape, n = shape, 0
                    if changedShape is not None:
                        # The ROI or binning changed under the recording. The
                        # file cannot take frames of another shape, so the
                        # recording ends here and what it holds is kept,
                        # marked as stopped early, rather than failing and
                        # being deleted. The frames before the change in this
                        # read are still written below.
                        reason = (
                            f'The frame shape of detector {detectorName!r} '
                            f'changed from {recordedShapes[detectorName]} to '
                            f'{tuple(changedShape)} during the recording (ROI '
                            f'or binning changed); the recording was stopped '
                            f'there.'
                        )
                        self.__logger.error(reason)
                        writerThread.noteStoppedEarly(reason)
                        self.__recordingManager._noteSessionStoppedEarly(
                            getattr(self, 'recordingGeneration', None), reason)
                        shouldStopNext = True
                    if n > 0:
                        # Clip frames if needed for SpecFrames mode
                        if self.recMode in [
                            RecMode.SpecFrames, RecMode.ScanOnce,
                            RecMode.ScanLapse, RecMode.CameraLapse,
                        ]:
                            remaining = nFramesPerDetector[detectorName] - currentFrame[detectorName]
                            if n > remaining:
                                # Frames beyond the plan are not written; say
                                # so, and record it, rather than finalising a
                                # file that looks exactly like a clean scan. A
                                # surplus means the detector produced frames
                                # the scan did not account for -- free-running,
                                # or pulsed more often than declared.
                                surplus = n - remaining
                                discardedFrames[detectorName] = (
                                    discardedFrames.get(detectorName, 0) + surplus
                                )
                                if detectorName not in discardWarned:
                                    discardWarned.add(detectorName)
                                    self.__logger.warning(
                                        f'Detector {detectorName!r} delivered '
                                        f'{surplus} frame(s) beyond the '
                                        f'{nFramesPerDetector[detectorName]} '
                                        f'planned for this recording; they are '
                                        f'not written. The recording is not the '
                                        f'clean scan its metadata describes -- '
                                        f'check numCamTTL and the camera '
                                        f'trigger mode.'
                                    )
                                newFrames = newFrames[:remaining]
                                frameAuxiliary = frameAuxiliary[:remaining]
                                n = remaining

                        if (memoryRoom is not None
                                and memoryUsed + newFrames.nbytes > memoryRoom):
                            fit = max(0, memoryRoom - memoryUsed) // max(
                                1, newFrames.nbytes // n)
                            newFrames = newFrames[:fit]
                            frameAuxiliary = frameAuxiliary[:fit]
                            n = fit
                            if memoryWhy is not None:
                                reason = (
                                    f'The memory limit of '
                                    f'{_describeMemory(memoryRoom)} for a '
                                    f'recording kept in memory was reached '
                                    f'({memoryWhy}); the recording was '
                                    f'stopped there and keeps the frames '
                                    f'recorded before it. Record to disk for '
                                    f'a longer recording.'
                                )
                                self.__logger.warning(reason)
                                writerThread.noteStoppedEarly(reason)
                                self.__recordingManager._noteSessionStoppedEarly(
                                    getattr(self, 'recordingGeneration', None),
                                    reason)
                                memoryWhy = None      # said once
                            shouldStopNext = True
                        memoryUsed += newFrames.nbytes

                    if n > 0:
                        # Enqueue frames for writer thread (blocks if queue full, providing backpressure)
                        if any(item is not None for item in frameAuxiliary):
                            writerThread.enqueue_frames(detectorName, newFrames,
                                                        auxiliary=frameAuxiliary)
                        else:
                            writerThread.enqueue_frames(detectorName, newFrames)
                        currentFrame[detectorName] += n
                        lastFrameTime[detectorName] = time.time()  # Update watchdog timestamp
                
                # Emit progress signals based on recMode
                if self.recMode in [
                    RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
                    RecMode.CameraLapse,
                ]:
                    # Report the lowest frame number (for multi-detector)
                    progress = min(list(currentFrame.values()))
                    if progress != lastProgress:
                        lastProgress = progress
                        self.__recordingManager.sigRecordingFrameNumUpdated.emit(
                            progress
                        )
                elif self.recMode == RecMode.SpecTime:
                    # sigRecordingTimeUpdated is declared Signal(int); PyQt5 does
                    # NOT coerce a numpy.float64 here, it reinterprets the bits
                    # into a garbage int. Emit a plain Python int.
                    progress = int(time.time() - startTime)
                    if progress != lastProgress:
                        lastProgress = progress
                        self.__recordingManager.sigRecordingTimeUpdated.emit(
                            progress
                        )
                
                # Check for stalled detectors (only for modes with frame targets)
                if self.recMode in [
                    RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
                    RecMode.CameraLapse,
                ] and not shouldStopNext:
                    now = time.time()
                    for detectorName in self.detectorNames:
                        # Skip detectors that have already reached their target
                        if currentFrame[detectorName] >= nFramesPerDetector[detectorName]:
                            continue

                        referenceTime = self._stallReferenceTimeFor(
                            detectorName, lastFrameTime[detectorName]
                        )
                        if referenceTime is None:
                            # A scan-driven detector has no frame-level
                            # progress to report before the full scan ends.
                            continue

                        elapsed = now - referenceTime
                        allowed = stallAllowance[detectorName]
                        if (self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
                                and not self._isScanDrivenDetector(detectorName)):
                            allowed += self._scanIdleAllowance()
                        if elapsed > allowed:
                            if self._isScanDrivenDetector(detectorName):
                                message = (
                                    f"Detector '{detectorName}' stalled: no "
                                    f"assembled frame received for "
                                    f"{elapsed:.1f}s after scan completion "
                                    f"(timeout: {allowed:g}s). "
                                    f"Current: {currentFrame[detectorName]} "
                                    f"frames, expected: "
                                    f"{nFramesPerDetector[detectorName]} "
                                    f"frames. Check the detector input, scan "
                                    f"trigger, and sample-clock configuration."
                                )
                            elif self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse):
                                message = (
                                    f"Detector '{detectorName}' stalled: no "
                                    f"frames received for {elapsed:.1f}s "
                                    f"(timeout: {allowed:g}s). "
                                    f"Current: {currentFrame[detectorName]} "
                                    f"frames, expected: "
                                    f"{nFramesPerDetector[detectorName]} "
                                    f"frames. Check camera triggering and "
                                    f"numCamTTL configuration."
                                )
                            else:
                                # No scan is involved, so scan wiring is not
                                # the place to look; the detector's own
                                # declared cadence is what the deadline came
                                # from, so say so.
                                message = (
                                    f"Detector '{detectorName}' stalled: no "
                                    f"frames received for {elapsed:.1f}s, "
                                    f"longer than its allowance of "
                                    f"{allowed:g}s (the larger of "
                                    f"{self.stallTimeout:g}s and "
                                    f"{STALL_FRAME_INTERVALS:g} x its declared "
                                    f"frame interval). Current: "
                                    f"{currentFrame[detectorName]} frames, "
                                    f"expected: "
                                    f"{nFramesPerDetector[detectorName]}. "
                                    f"Check the detector's exposure and that it "
                                    f"is acquiring."
                                )
                            self.__logger.error(message)
                            self.__recordingManager.sigRecordingStalled.emit(detectorName)
                            # A truncated stream is a recording failure, not a
                            # successful short file. Raising routes through the
                            # abort/partial-output cleanup and distinct failure
                            # signal.
                            raise RuntimeError(message)
                
                # Check stop condition
                if should_stop():
                    shouldStopNext = True
                
                time.sleep(FRAME_POLL_INTERVAL)  # Yield to event loop to prevent UI freezing
            
            # Reset progress signals
            if self.recMode in [
                RecMode.SpecFrames, RecMode.ScanOnce, RecMode.ScanLapse,
                RecMode.CameraLapse,
            ]:
                self.__recordingManager.sigRecordingFrameNumUpdated.emit(0)
            elif self.recMode == RecMode.SpecTime:
                self.__recordingManager.sigRecordingTimeUpdated.emit(0)
            recordingSucceeded = True
        
        finally:
            # Stop retaining frames for this consumer now that the recording
            # is over (other readChunk consumers may keep draining).
            cleanupErrors = []
            for detectorName in startedConsumers:
                try:
                    self.__recordingManager.detectorsManager[
                        detectorName
                    ].releaseChunkConsumer(_RECORDING_CHUNK_CONSUMER)
                except Exception as error:
                    cleanupErrors.append(error)
                    self.__logger.error(
                        f'Failed to release recording frame consumer for '
                        f'"{detectorName}": {error}',
                        exc_info=True,
                    )
            
            # Tear down the writer thread. User interruption and failure both
            # keep recoverable disk output, marked as stopped early. All
            # enqueue a sentinel and join, so finalize/abortStream completes
            # before _record returns.
            userAbort = self.__recordingManager.aborting
            # What ended the recording, when something failed.
            failure = sys.exc_info()[1] or (
                cleanupErrors[0] if cleanupErrors else None
            )
            aborting = (
                userAbort
                or not recordingSucceeded
                or bool(cleanupErrors)
            )
            try:
                if aborting:
                    reason = (f'The recording failed: {_describeFailure(failure)}'
                              if failure is not None else 'Recording interrupted')
                    self.__recordingManager._noteSessionStoppedEarly(
                        self.recordingGeneration, reason)
                    writerThread.stopAfterFailure(reason)
                else:
                    writerThread.noteDiscardedFrames(
                        discardedFrames,
                        preScan=(dict(self._preScanDiscarded)
                                 if holdForBoundary else None),
                    )
                    writerThread.finish()
            except Exception as error:
                cleanupErrors.append(error)
                self.__logger.error(
                    f'Failed to finalize recording writer: {error}',
                    exc_info=True,
                )
                if not aborting:
                    # The writer stalled while draining, or failed while
                    # finalizing (it then kept what it wrote itself). Not
                    # aborted: that would delete the frames written. A
                    # writer still busy finalizes them when it gets there,
                    # marked as stopped early.
                    writerThread.noteStoppedEarly(
                        f'The recording writer did not finish: '
                        f'{_describeFailure(error)}'
                    )
                aborting = True
            finally:
                self._clearWriterReferenceIfStopped(writerThread)

            # End recording. When aborting, abortRecording() already emitted
            # its requested terminal signal (or a failure terminal was
            # published), so suppress success here.
            if aborting:
                self.__recordingManager.endRecording(emitSignal=False, wait=False)
                if userAbort and not failure and not cleanupErrors and getattr(
                        self.__recordingManager, '_abortEmitSignal', False):
                    self.__recordingManager._signalRecordingFailed(
                        RuntimeError('Recording interrupted'), self.recordingGeneration)
            else:
                # The detailed signal is the authoritative writer-drained
                # boundary for every mode. Scan-driven modes suppress only the
                # legacy UI signal; RecordingController waits for both this
                # terminal and sigScanDone before advancing/resetting.
                emitLegacy = self.recMode not in [
                    RecMode.ScanOnce, RecMode.ScanLapse
                ]
                self.__recordingManager.endRecording(
                    emitSignal=False, wait=False
                )
                self.__recordingManager._signalRecordingEnded(
                    self.recordingGeneration,
                    emitLegacy=emitLegacy,
                )
            kept = _keptOutputNote(writerThread) if (failure or cleanupErrors) else None
            if kept is not None:
                # Still a failure, and the user is told where the frames
                # written before it are.
                cause = failure or cleanupErrors[0]
                keptError = RuntimeError(f'{_describeFailure(cause)} {kept}')
                keptError.failureKind = getattr(cause, 'failureKind', None)
                raise keptError from cause
            if cleanupErrors:
                if any(isinstance(error, Hdf5PublicationError)
                       for error in cleanupErrors):
                    raise RuntimeError(
                        'HDF5 publication failed; finalized .partial file '
                        'was preserved for recovery'
                    ) from cleanupErrors[0]
                # finish()/stopAfterFailure() also surface the original writer
                # exception. With no retained frames, that exception still
                # needs to reach the failure signal, not a generic cleanup error.
                cause = failure if failure is not None else cleanupErrors[0]
                additionalErrors = [error for error in cleanupErrors
                                    if error is not cause]
                if not additionalErrors:
                    raise cause
                # A genuinely separate cleanup failure is important too.
                # Keep the combined failure unclassified (not recoverable).
                raise RuntimeError(
                    f'{_describeFailure(cause)}; recording cleanup also failed: '
                    + '; '.join(_describeFailure(error) for error in additionalErrors)
                ) from cause

    def _logMemoryEstimate(self, shapes):
        """Say what this recording can hold before it starts; never fail over it."""
        try:
            detectors = self.__recordingManager.detectorsManager
            dtypes = {}
            for name in self.detectorNames:
                try:
                    dtypes[name] = detectors[name].dtype
                except Exception:
                    dtypes[name] = None
            scanDriven = {
                name: bool(self._isScanDrivenDetector(name)) for name in self.detectorNames
            }
            self.__logger.info(
                _memoryEstimateLine(self.detectorNames, shapes, dtypes, scanDriven)
            )
        except Exception as exc:
            self.__logger.debug(f'No memory estimate for this recording: {exc!r}')

    def _logMemoryAfterRecording(self, detectorNames) -> None:
        """Say in the log what holds memory now that the recording is over."""
        try:
            self.__logger.info(
                memoryAfterRecordingLine(self.__recordingManager, detectorNames))
        except Exception as exc:
            self.__logger.debug(f'No memory line for this recording: {exc!r}')

    def releaseScanBoundary(self):
        """The scan's frame boundary (see RecordingManager.markScanBoundary).

        One-shot, and atomic with the producer's reads: whatever the producer
        has read so far, and whatever the detectors hold now, is before the
        scan's first trigger and is discarded. Returns ``{detector: frames
        discarded so far}``, or None when not holding.
        """
        with self._boundaryLock:
            if self._boundaryReleased:
                return None
            for detectorName in list(getattr(self, 'detectorNames', None) or []):
                dropped = len(self._getNewFrames(detectorName))
                dropped += (self.__dict__.pop('_chunkShapeChange', None)
                            or (None, 0))[1]
                self._preScanDiscarded[detectorName] = (
                    self._preScanDiscarded.get(detectorName, 0) + dropped
                )
            self._boundaryReleased = True
            counts = dict(self._preScanDiscarded)
        if any(counts.values()):
            self.__logger.warning(
                'Discarded frames that reached the recording before its scan '
                f'started (per detector): {counts}. They are not part of the '
                'scan; the file records the number as '
                'recording:pre_scan_frames_discarded.'
            )
        return counts

    def _getNewFrames(self, detectorName):
        # readChunk (not getChunk): the destructive getChunk would steal
        # frames from concurrent consumers such as BeadRec — see
        # DetectorManager.readChunk.
        newFrames = self.__recordingManager.detectorsManager[detectorName].readChunk(
            _RECORDING_CHUNK_CONSUMER
        )
        # What travels with each frame (a trajectory's measurements), read
        # before stacking, which keeps only the pixels.
        self._newFrameAuxiliary = [frame_auxiliary_of(frame) for frame in newFrames]
        # A shape change inside one read (ROI or binning changed between two
        # frames): hand on the frames before it and say what came after, as
        # the frames cannot be stacked into one array.
        shapes = [np.shape(frame) for frame in newFrames]
        cut = next(
            (i for i, shape in enumerate(shapes) if shape != shapes[0]), None
        )
        if cut is not None:
            # (the new shape, how many frames of the read were held back)
            self._chunkShapeChange = (shapes[cut], len(newFrames) - cut)
            newFrames = newFrames[:cut]
            self._newFrameAuxiliary = self._newFrameAuxiliary[:cut]
        # Preserve native dtype: no silent promotion to float64.
        # readChunk returns List[ndarray] already in detector's native dtype.
        if len(newFrames) == 0:
            # Empty chunk: return a correctly typed empty array (not float64).
            detector_dtype = self.__recordingManager.detectorsManager[detectorName].dtype
            return np.empty((0,), dtype=detector_dtype)
        # Non-empty: stack preserves native dtype, no copy needed.
        return np.stack(newFrames)


class RecMode(enum.Enum):
    SpecFrames = 1
    SpecTime = 2
    ScanOnce = 3
    ScanLapse = 4
    UntilStop = 5
    CameraLapse = 6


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
