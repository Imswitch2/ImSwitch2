import enum
import traceback
from abc import ABC, abstractmethod
from dataclasses import dataclass
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from imswitch.imcommon.framework import Signal, SignalInterface
from imswitch.imcontrol.model.devices.status import DeviceManagerStatusMixin
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model import memory_limits
from imswitch.imcontrol.model.scan_frame import with_frame_geometry


@dataclass
class DetectorAction:
    """ An action that is made available for the user to execute. """

    group: str
    """ The group to place the action in (does not need to be
    pre-defined). """

    func: callable
    """ The function that is called when the action is executed. """


@dataclass
class DetectorParameter(ABC):
    """ Abstract base class for detector parameters that are made available for
    the user to view/edit. """

    group: str
    """ The group to place the parameter in (does not need to be
    pre-defined). """

    value: Any
    """ The value of the parameter. """

    editable: bool
    """ Whether it is possible to edit the value of the parameter. """


@dataclass
class DetectorNumberParameter(DetectorParameter):
    """ A detector parameter with a numerical value. """

    value: float
    """ The value of the parameter. """

    valueUnits: str
    """ Parameter value units, e.g. "nm" or "fps". """


@dataclass
class DetectorListParameter(DetectorParameter):
    """ A detector parameter with a value from a list of options. """

    value: str
    """ The value of the parameter. """

    options: List[str]
    """ The available values to pick from. """


#: Standard parameter name for the optically effective (sample-plane) pixel
#: size of camera detectors. Used by ``DetectorManager.pixelSizeUm`` and by
#: downstream modules such as tiling, scale bars and stitching.
CAMERA_PIXEL_SIZE_PARAM = 'Camera pixel size'
#: Companion parameter naming where the pixel size came from.
CAMERA_PIXEL_SIZE_SOURCE_PARAM = 'Camera pixel size source'
PIXEL_SIZE_SOURCE_SETUP = 'setup file'
PIXEL_SIZE_SOURCE_DEFAULT = 'assumed default'
PIXEL_SIZE_SOURCE_USER = 'user'

#: Setup-file ``managerProperties`` key that seeds CAMERA_PIXEL_SIZE_PARAM.
CAMERA_PIXEL_SIZE_KEY = 'cameraPixelSizeUm'
#: Maximum frames retained per readChunk consumer queue. Only relevant for a
#: consumer that registered but stopped polling while another consumer keeps
#: draining; bounds the memory that consumer can retain.
#:
#: A *byte* budget rather than a frame count, because a frame count is not a
#: bound on anything. The queue exists to cap memory, and how much memory a
#: frame costs is a property of the detector and its ROI -- 3 kB for a 76x20
#: crop, 8 MB for a full 2048x2048 sensor, tens of megabytes for a point
#: detector's assembled volume. One number of *frames* is therefore three
#: orders of magnitude wrong for somebody however it is chosen, and choosing
#: it per detector means every new detector has to remember to declare which
#: category it belongs to. Counting bytes needs no category and no memory:
#: a fast camera with a small ROI gets tens of thousands of frames of slack, a
#: full-sensor camera gets tens, and both are bounded by the same amount of
#: RAM.
#:
#: This is per consumer, per detector. Several registered consumers on one
#: detector can each hold this much.
#:
#: The literal is the default; ``memory.perDetectorQueueMB`` in
#: ``imcontrol_options.json`` overrides it per machine (see
#: :func:`queueBudgetBytes`).
MAX_QUEUED_CONSUMER_BYTES = 256 * 1024 * 1024


def queueBudgetBytes() -> int:
    """The per-queue budget in force: the configured setting, else the literal (public: plugins read it
    through ``imswitch.pluginapi``)."""
    return memory_limits.effectiveBytes('perDetectorQueueBytes', MAX_QUEUED_CONSUMER_BYTES)


#: The old private name, kept for the internal callers (recording, PMT and APD managers).
_queueBudgetBytes = queueBudgetBytes


def _queueBudgetSetting() -> str:
    return memory_limits.settingRef('perDetectorQueueBytes')

#: Charged per queued frame on top of its pixels, so that a stream of tiny or
#: empty frames is bounded by the same budget. A queued frame costs a list
#: slot and an ndarray object, not only its buffer.
QUEUED_FRAME_OVERHEAD_BYTES = 128


class ChunkKind(enum.Enum):
    """Which representation of a chunk a consumer wants.

    ``DISPLAY`` is whatever the detector shows: for a point detector that is
    the reduced view its ``_linestep_view_mode`` asks for, which is a display
    preference and nothing more. ``RAW`` is the measurement — every axis, no
    reduction — which is what a recording must have and what it silently did
    not get before this existed.
    """

    DISPLAY = 'display'
    RAW = 'raw'


def _owning_array(frame):
    """The array that owns ``frame``'s memory (itself, or the end of its
    ``base`` chain); None when ``frame`` is not an array."""
    if not isinstance(frame, np.ndarray):
        return None
    owner = frame
    while isinstance(owner.base, np.ndarray):
        owner = owner.base
    return owner


def _frame_of_its_own(frame) -> np.ndarray:
    """``frame`` as an array that keeps no larger block alive.

    A camera driver hands a drain over as one block (the real Hamamatsu
    driver stacks every frame since the last drain, gigabytes after a
    backlog), and one frame of it is a view: latching that view kept the
    whole block alive until the next drain, long after its frames were
    written. A frame that is a view of something larger is copied; one that
    owns its memory, or fills its block, is kept as it is.
    """
    frame = np.asarray(frame)
    owner = _owning_array(frame)
    if owner is not None and owner is not frame and owner.nbytes > frame.nbytes:
        return frame.copy()
    return frame

@dataclass
class ChunkPayload:
    """One destructive drain's worth of frames, in every form wanted.

    Both fields are frame-stacked ``(numFrames, ...)``. For a camera they are
    the same object, because a camera's chunk *is* the frames; only detectors
    that reduce something for display need them to differ.

    ``raw`` may be empty while ``display`` is not. A scan-driven detector
    publishes a display frame at every boundary — once per Z plane — but its
    raw volume is only whole when the scan ends, and handing out a
    half-written one is worse than handing out nothing.

    ``display_geometry`` is the scan geometry of the ``display`` frames, when
    the scan that produced them carries one (``scan_frame.FrameGeometry``).
    The display latch re-attaches it, so a frame shown from the latch keeps
    it. ``None`` for every scan without one, and for cameras.

    ``raw_auxiliary`` is what travels with each ``raw`` frame to a recording,
    one ``{name: array}`` per frame -- a trajectory's measurements, recorded
    as one row per frame of a stream the detector declares in its
    ``recordingAuxiliary()`` (plan §6, M6). A raw consumer receives each
    frame carrying its own (:func:`frame_auxiliary_of`), so they cannot be
    paired with another scan's frame. ``None`` when there is none.
    """

    display: Any
    raw: Any = None
    display_geometry: Any = None
    raw_auxiliary: Any = None

    def of(self, kind: 'ChunkKind'):
        if kind is ChunkKind.RAW:
            return self.raw if self.raw is not None else _EMPTY_CHUNK
        return self.display


#: Stand-in for "this drain produced nothing of that kind".
_EMPTY_CHUNK = np.empty((0, 0, 0))


class _FrameWithAuxiliary(np.ndarray):
    """A raw frame and what travels with it to a recording. Only the exact
    delivered object carries it; anything derived from it does not."""

    frame_auxiliary = None

    def __array_finalize__(self, obj):
        self.frame_auxiliary = None


def frame_auxiliary_of(frame) -> Any:
    """What a raw frame carries to a recording (``{name: array}``), or
    ``None``."""
    if isinstance(frame, _FrameWithAuxiliary):
        return frame.frame_auxiliary
    return None


def _frames_with_auxiliary(frames, auxiliary):
    if not auxiliary:
        return frames
    out = []
    for frame, carried in zip(frames, auxiliary):
        item = np.asarray(frame).view(_FrameWithAuxiliary)
        item.frame_auxiliary = carried
        out.append(item)
    return out


def scanPixelSizesToZYX(pixel_sizes: List[float]) -> List[float]:
    """ Convert a scan's per-axis step sizes into ``DetectorManager.pixelSizeUm``.

    Scan designers publish ``scanInfoDict['pixel_sizes']`` in scan-axis order,
    low dim to high dim -- ``[x, y]`` for a 2D scan and ``[x, y, z]`` when a
    slow axis is active. ``pixelSizeUm`` is the opposite convention and always
    exactly three entries: ``[Z, Y, X]``, with a non-scanned ``Z`` set to 1.

    Every scan-driven detector must funnel through this, because the two
    orderings are indistinguishable whenever the steps happen to be equal --
    which is the common case, so a transposition here survives casual testing
    and only shows up as a wrong pixel size in a saved file.
    """
    sizes = list(pixel_sizes or [])
    x = float(sizes[0]) if len(sizes) > 0 else 1.0
    y = float(sizes[1]) if len(sizes) > 1 else x
    z = float(sizes[2]) if len(sizes) > 2 else 1.0
    return [z, y, x]


def configuredCameraPixelSize(managerProperties) -> Optional[float]:
    """ The sample-plane pixel size the setup file declares, or ``None``.

    ``None`` means "the setup file does not usably declare one" -- the key is
    absent, misspelled, or unparseable. Callers must treat all three the same:
    the runtime value is then a default, not a configured calibration, so it is
    the user's to set and to persist.
    """
    try:
        raw = managerProperties.get(CAMERA_PIXEL_SIZE_KEY, None)
    except AttributeError:
        return None  # e.g. managerProperties is None
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


class ChunkConsumerOverflowError(RuntimeError):
    """A consumer fell behind and lost frames from its broker queue."""


class RawFrameUnavailableError(RuntimeError):
    """The measurement is not whole yet, so there is nothing honest to return.

    Raised rather than substituting a display frame or the accumulation buffer
    mid-fill: both look like data and neither is the measurement. A caller that
    wants whatever is on screen should ask for it, by not passing ``is_save``.
    """


class DetectorManager(DeviceManagerStatusMixin, SignalInterface):
    """ Abstract base class for managers that control detectors. Each type of
    detector corresponds to a manager derived from this class. """

    sigImageUpdated = Signal(np.ndarray, bool, list)
    sigNewFrame = Signal()

    @staticmethod
    def makeCameraPixelSizeParameter(detectorInfo,
                                     default: float = 0.15
                                     ) -> 'DetectorNumberParameter':
        """ Build the standard ``'Camera pixel size'`` parameter for camera
        detector managers.

        IMPORTANT: this is the *optically effective* pixel size at the sample
        plane (physical sensor pitch divided by total optical magnification),
        in micrometers. It is **not** the physical sensor pitch — downstream
        consumers (tiling, scale bars, stitching, ...) only care about the
        sample-plane value, so that is what is exposed at runtime.

        The default value is read from
        ``detectorInfo.managerProperties['cameraPixelSizeUm']`` if present,
        otherwise falls back to ``default`` (0.15 µm, a typical high-mag
        value).

        A misspelled key or an unparseable value would otherwise fall back to
        ``default`` silently, which looks exactly like "the pixel size keeps
        resetting itself". Both cases are logged instead.
        """
        logger = initLogger('DetectorManager')
        properties = detectorInfo.managerProperties
        raw = properties.get(CAMERA_PIXEL_SIZE_KEY, None)

        if raw is None:
            # A key that only differs in case or separators is a typo, not an
            # omission -- say so rather than quietly using the default.
            def _canonical(key):
                return key.replace('_', '').replace(' ', '').lower()

            wanted = _canonical(CAMERA_PIXEL_SIZE_KEY)
            nearMisses = [key for key in properties if _canonical(key) == wanted]
            if nearMisses:
                logger.warning(
                    f'Manager property "{nearMisses[0]}" is not the pixel size'
                    f' setting -- the key must be spelled exactly'
                    f' "{CAMERA_PIXEL_SIZE_KEY}". Using the default'
                    f' {default} µm instead of the configured value.'
                )
            else:
                # An omission is allowed, but it is not a calibration: the
                # placeholder goes into every file's OME PhysicalSize, the
                # scale bar and the napari layer scale looking exactly like a
                # measured value. Say so once, here, and mark the provenance
                # (see the 'Camera pixel size source' parameter).
                logger.warning(
                    f'Manager property "{CAMERA_PIXEL_SIZE_KEY}" is not declared;'
                    f' assuming {default} µm/px. Recordings will carry this'
                    f' placeholder as their pixel size until it is declared in'
                    f' the setup file or set in the detector settings.'
                )
            return DetectorNumberParameter(
                group='Miscellaneous', value=float(default),
                valueUnits='µm', editable=True,
            )

        value = configuredCameraPixelSize(properties)
        if value is None:
            # e.g. "0,082" typed with a decimal comma.
            logger.warning(
                f'Manager property "{CAMERA_PIXEL_SIZE_KEY}" is {raw!r}, which'
                f' is not a number (a decimal comma instead of a point is the'
                f' usual cause). Using the default {default} µm.'
            )
            value = float(default)

        return DetectorNumberParameter(
            group='Miscellaneous', value=value,
            valueUnits='µm', editable=True,
        )

    @abstractmethod
    def __init__(self, detectorInfo, name: str, fullShape: Tuple[int, int],
                 supportedBinnings: List[int], model: str, *,
                 parameters: Optional[Dict[str, DetectorParameter]] = None,
                 actions: Optional[Dict[str, DetectorAction]] = None,
                 croppable: bool = True) -> None:
        """
        Args:
            detectorInfo: See setup file documentation.
            name: The unique name that the device is identified with in the
              setup file.
            fullShape: Maximum image size as a tuple ``(width, height)``.
            supportedBinnings: Supported binnings as a list.
            model: Detector device model name.
            parameters: Parameters to make available to the user to view/edit.
            actions: Actions to make available to the user to execute.
            croppable: Whether the detector image can be cropped.
        """

        super().__init__()
        self.__logger = initLogger(self, instanceName=name)

        self._detectorInfo = detectorInfo

        self._frameStart = (0, 0)
        self._shape = fullShape

        self.__name = name
        self.__model = model
        self.__parameters = parameters if parameters is not None else {}
        self.__actions = actions if actions is not None else {}
        self.__croppable = croppable

        self.__fullShape = fullShape
        self.__supportedBinnings = supportedBinnings
        self.__image = np.array([])

        # Multi-consumer chunk distribution state (see readChunk)
        self._chunkConsumers = {}
        self._chunkConsumerKinds = {}
        self._chunkConsumersWarned = set()
        self._chunkConsumersOverflowed = set()
        self._chunkConsumersLock = Lock()
        # One cache per representation. Sharing one would let a display
        # consumer's frame answer a getLatestFrameShared(is_save=True), which
        # is the bug this whole contract exists to remove.
        self._latestRawImage = None

        self.__forAcquisition = detectorInfo.forAcquisition
        self.__forFocusLock = detectorInfo.forFocusLock
        # getattr: a detector description from a plugin or an older caller may
        # not carry the field.
        self.__colormap = getattr(detectorInfo, 'colormap', None)
        if not detectorInfo.forAcquisition and not detectorInfo.forFocusLock:
            raise ValueError('At least one of forAcquisition and forFocusLock must be set in'
                             ' DetectorInfo.')

        # Acquisition-ownership mirrors — read-only for managers, written ONLY
        # by the DetectorsManager lease table (never conflate the two: leased
        # is bookkeeping, faulted is uncertain hardware state after a failed
        # stop).
        self._acquisitionLeased = False
        self._hardwareFaulted = False

        # Parameters whose authoritative value is the setup file, not the
        # runtime. Saved widget state must neither capture nor restore these:
        # a value the user edited into the config only takes effect if it wins
        # over whatever the last session happened to be running with.
        self.__configOwnedParameters = frozenset(
            name for name in (CAMERA_PIXEL_SIZE_PARAM,)
            if name in self.__parameters
            and configuredCameraPixelSize(
                getattr(detectorInfo, 'managerProperties', None)) is not None
        )

        # Where the pixel size came from, recorded next to it so a file can
        # tell a measured calibration from the assumed placeholder. Flips to
        # 'user' when the value is edited at runtime.
        if CAMERA_PIXEL_SIZE_PARAM in self.__parameters:
            declared = CAMERA_PIXEL_SIZE_PARAM in self.__configOwnedParameters
            self.__parameters[CAMERA_PIXEL_SIZE_SOURCE_PARAM] = DetectorListParameter(
                group='Miscellaneous',
                value=PIXEL_SIZE_SOURCE_SETUP if declared else PIXEL_SIZE_SOURCE_DEFAULT,
                options=[PIXEL_SIZE_SOURCE_SETUP, PIXEL_SIZE_SOURCE_DEFAULT,
                         PIXEL_SIZE_SOURCE_USER],
                editable=False,
            )
        self.setBinning(supportedBinnings[0])

    def updateLatestFrame(self, init):
        """ :meta private: """
        try:
            self.__image = self.getLatestFrameShared()
        except Exception:
            self.__logger.error(traceback.format_exc())
        else:
            self.sigImageUpdated.emit(self.__image, init, self.scale)

    def setParameter(self, name: str, value: Any) -> Dict[str, DetectorParameter]:
        """ Sets a parameter value and returns the updated list of parameters.
        If the parameter doesn't exist, i.e. the parameters field doesn't
        contain a key with the specified parameter name, an AttributeError will
        be raised. """

        if name not in self.__parameters:
            raise AttributeError(f'Non-existent parameter "{name}" specified')

        if (name == CAMERA_PIXEL_SIZE_PARAM
                and CAMERA_PIXEL_SIZE_SOURCE_PARAM in self.__parameters
                and value != self.__parameters[name].value):
            self.__parameters[CAMERA_PIXEL_SIZE_SOURCE_PARAM].value = PIXEL_SIZE_SOURCE_USER
        self.__parameters[name].value = value
        return self.parameters

    def setBinning(self, binning: int) -> None:
        """ Sets the detector's binning. """

        if binning not in self.__supportedBinnings:
            raise ValueError(f'Specified binning value "{binning}" not supported by the detector')

        self._binning = binning

    @property
    def name(self) -> str:
        """ Unique detector name, defined in the detector's setup info. """
        return self.__name

    @property
    def model(self) -> str:
        """ Detector model name. A mock that stands in for a camera that
        failed says so in the name, wherever the model is shown or recorded. """
        from imswitch.imcontrol.model.devices.status import (
            DeviceConnectionState, DeviceRuntimeMode,
        )
        if (getattr(self, 'runtimeMode', None) is DeviceRuntimeMode.MOCK
                and getattr(self, 'connectionState', None) is DeviceConnectionState.ERROR):
            return f'MOCK (real camera not connected) - {self.__model}'
        return self.__model

    @property
    def recordingAttributes(self) -> Dict[str, Any]:
        """ Extra per-detector facts for the recording metadata, published as
        ``Detector:<name>:<key>``. A manager lists here what its hardware
        actually is, when the setup alone does not say. """
        return {}

    def _setModel(self, model: str) -> None:
        """Update cached model identity after an in-place backend replacement."""
        self.__model = model

    def _setFullShape(self, fullShape: Tuple[int, ...]) -> None:
        """Update cached sensor geometry after an in-place backend replacement.

        Lifecycle implementations may replace a mock backend with real hardware
        whose authoritative sensor dimensions differ from the startup fallback.
        Ordinary detector code should continue treating ``fullShape`` as
        read-only.
        """
        self.__fullShape = tuple(fullShape)

    @property
    def binning(self) -> int:
        """ Current binning. """
        return self._binning

    @property
    def supportedBinnings(self) -> List[int]:
        """ Supported binnings as a list. """
        return self.__supportedBinnings

    @property
    def frameStart(self) -> Tuple[int, int]:
        """ Position of the top left corner of the current frame as a tuple
        ``(x, y)``. """
        return self._frameStart

    @property
    def shape(self) -> Tuple[int, ...]:
        """ Current image size as a tuple ``(width, height, ...)``. """
        return self._shape

    @property
    def fullShape(self) -> Tuple[int, ...]:
        """ Maximum image size as a tuple ``(width, height, ...)``. """
        return self.__fullShape

    @property
    def image(self) -> np.ndarray:
        """ Latest LiveView image. """
        return self.__image

    @property
    def parameters(self) -> Dict[str, DetectorParameter]:
        """ Dictionary of available parameters. """
        return self.__parameters

    @property
    def configOwnedParameters(self) -> frozenset:
        """ Names of parameters that the setup file declares and therefore owns.

        These are calibration constants of the instrument (currently the camera
        pixel size), not runtime settings. State persistence must skip them in
        both directions, so that editing the setup file is enough to change
        them and a stale snapshot can never reinstate the old value. """
        return self.__configOwnedParameters

    @property
    def actions(self) -> Dict[str, DetectorAction]:
        """ Dictionary of available actions. """
        return self.__actions

    @property
    def croppable(self) -> bool:
        """ Whether the detector supports frame cropping. """
        return self.__croppable

    @property
    def forAcquisition(self) -> bool:
        """ Whether the detector is used for acquisition. """
        return self.__forAcquisition

    @property
    def forFocusLock(self) -> bool:
        """ Whether the detector is used for focus lock. """
        return self.__forFocusLock

    @property
    def colormap(self) -> Optional[str]:
        """ Colormap the live image starts with; ``None`` means ``grayclip``. """
        return self.__colormap

    @property
    def isScanDriven(self) -> bool:
        """ Whether this detector is driven by the scan clock and produces its
        image *as* the scan runs (APD, PMT, TimeTagger), as opposed to a
        free-running detector that produces frames on its own schedule.

        This is the OWNERSHIP axis, and it is not the same question as how the
        frame clock is wired: a camera set to an external/scan trigger is still
        free-running by this definition (``isScanDriven=False``) — its frame
        clock changed, not who owns its acquisition. Only scan-driven detectors
        take part in the scan participant snapshot.
        """
        return False

    @property
    def acquisitionLeased(self) -> bool:
        """ Whether this detector holds at least one acquisition lease.
        Written only by the DetectorsManager lease table. """
        return self._acquisitionLeased

    @property
    def hardwareFaulted(self) -> bool:
        """ Whether this detector is quarantined because a hardware stop
        failed (uncertain hardware state — distinct from lease bookkeeping).
        Written only by the DetectorsManager lease table. """
        return self._hardwareFaulted

    @property
    def scale(self) -> List[float]:
        """ The pixel sizes in micrometers, all axes, in the format high dim
        to low dim (ex. [..., 'Z', 'Y', 'X']). Override in managers handling
        >3 dim images (e.g. APDManager). """
        return self.pixelSizeUm[1:]

    @property
    def pixelSizeUm(self) -> List[float]:
        """ The optically effective pixel size in micrometers, in 3D, in the
        format ``[Z, Y, X]``. Non-scanned ``Z`` set to 1.

        Default implementation reads from the standard
        ``'Camera pixel size'`` parameter (see
        :meth:`makeCameraPixelSizeParameter`) — this is the value used by
        all camera detectors. Scan-driven detectors (APD, PMT, Swabian, ...)
        override this property to derive pixel sizes from the scan
        configuration instead.
        """
        param = self.__parameters.get(CAMERA_PIXEL_SIZE_PARAM)
        if param is None:
            return [1.0, 1.0, 1.0]
        v = float(param.value)
        return [1.0, v, v]

    @property
    def dtype(self) -> np.dtype:
        """ The authoritative data type for this detector's recorded frames.
        
        This is the single source of truth for the storer's dataset dtype.
        For camera detectors, returns the dtype of the latest frame when
        available, otherwise defaults to uint16 (a sensible camera default).
        Scan-driven detectors (APD, PMT, Swabian) override this to return
        their known buffer dtype.
        """
        if self.__image is not None and getattr(self.__image, "size", 0) > 0:
            return np.dtype(self.__image.dtype)
        return np.dtype(np.uint16)

    @property
    def bitDepth(self) -> int:
        """ The bit depth of this detector's data type, derived from the
        authoritative dtype. """
        return int(np.dtype(self.dtype).itemsize * 8)

    @abstractmethod
    def crop(self, hpos: int, vpos: int, hsize: int, vsize: int) -> None:
        """ Crop the frame read out by the detector. """
        pass

    @abstractmethod
    def getLatestFrame(self) -> np.ndarray:
        """ Returns the frame that represents what the detector currently is
        capturing. The returned object is a numpy array of shape
        (height, width). """
        pass

    @abstractmethod
    def getChunk(self) -> np.ndarray:
        """ Returns the frames captured by the detector since getChunk was last
        called, or since the buffers were last flushed (whichever happened
        last). The returned object is a numpy array of shape
        (numFrames, height, width). """
        pass

    @abstractmethod
    def flushBuffers(self) -> None:
        """ Flushes the detector buffers so that getChunk starts at the last
        frame captured at the time that this function was called. """
        pass

    @property
    def rawFrameIsDeferred(self) -> bool:
        """Whether this detector's raw frame only exists once a scan ends.

        False for a camera, whose every frame is complete on arrival. True for
        a scan-driven detector, which fills one buffer progressively and can
        only offer it whole afterwards -- so "not cached" means "not ready",
        not "go and fetch it".
        """
        return False

    def _chunkKinds(self):
        """Per-consumer kinds, or None on a manager that has no such state.

        Read straight from the instance dict rather than with ``getattr``: a
        manager may mirror the broker's state without running this class's
        ``__init__`` -- the in-tree test doubles do, and out-of-tree managers
        may too -- and ``SignalInterface`` answers a missing attribute with a
        ``RuntimeError``, which a ``getattr`` default does not catch. Such a
        manager gets DISPLAY for every consumer, exactly as it did before
        kinds existed.
        """
        return self.__dict__.get('_chunkConsumerKinds')

    def drainChunk(self) -> ChunkPayload:
        """One destructive drain, in every representation a consumer wants.

        ``getChunk()`` is destructive — draining it twice returns nothing the
        second time, which is the whole reason ``readChunk`` exists — so a
        detector that can offer more than one form of its data must produce
        them together, here.

        The default is correct for every camera without an override: a camera's
        chunk *is* its frames, so display and raw are the same object rather
        than a copy of one. Only a detector that reduces something on its way to
        the screen — a point detector collapsing line steps — has any reason to
        override this, and then only to say what it reduced away.
        """
        frames = self.getChunk()
        return ChunkPayload(display=frames, raw=frames)

    def readChunk(self, consumerKey: str) -> List[np.ndarray]:
        """ Multi-consumer variant of getChunk().

        getChunk() is a destructive read: when several components poll it on
        the same detector (e.g. the RecordingManager and BeadRec during a
        scan-once recording), each frame goes to whichever caller drained
        first and every consumer sees an incomplete stream. readChunk drains
        the hardware chunk once and distributes the frames to EVERY
        registered consumer, returning (and clearing) the queue of the
        calling consumer.

        The consumer is auto-registered on its first call. Call
        releaseChunkConsumer() when done, so frames stop being retained for
        a consumer that no longer polls. A consumer that is registered but
        not polling has its queue bounded by MAX_QUEUED_CONSUMER_BYTES, so
        the number of frames it may fall behind by follows from how large
        this detector's frames actually are. Crossing that budget marks the
        stream incomplete: the oldest retained frames are discarded to bound
        memory, and the consumer's next read raises
        :class:`ChunkConsumerOverflowError` instead of silently returning a
        truncated recording.

        Returns a list of frames; an empty list when no new frames are
        queued for this consumer.
        """
        with self._chunkConsumersLock:
            queue = self._chunkConsumers.setdefault(consumerKey, [])
            kinds = self._chunkKinds()
            if kinds is not None:
                kinds.setdefault(consumerKey, ChunkKind.DISPLAY)
            self._distributeChunkLocked(self.drainChunk())
            if consumerKey in self._chunkConsumersOverflowed:
                # Quote the budget that actually tripped, and name the
                # detector. This message used to hardcode one frame count
                # whatever the consumer's kind, so a recording that fell 17
                # frames behind reported 1000 -- which sent the one field
                # diagnosis it ever had looking for a catastrophic backlog
                # instead of a hiccup.
                budget = memory_limits.describeBytes(_queueBudgetBytes())
                # The logger prefixes the detector name; a propagated
                # exception carries no such prefix, and the traceback alone
                # does not say which detector lost the stream.
                try:
                    detector = f'{self.name}: '
                except Exception:
                    detector = ''
                raise ChunkConsumerOverflowError(
                    f'{detector}readChunk consumer "{consumerKey}" fell far '
                    f'enough behind to exceed its {budget} queue budget '
                    f'({_queueBudgetSetting()}); its stream is incomplete'
                )
            frames = list(queue)
            queue.clear()
            self._chunkConsumerBytes()[consumerKey] = 0
            return frames

    def getLatestFrameShared(self, is_save=False) -> np.ndarray:
        """Read a latest frame without bypassing active chunk consumers.

        When Recording/BeadRec/etc. have registered broker queues, a direct
        SDK ``getLatestFrame`` call may destructively steal a pending hardware
        frame. In that state this method drains ``getChunk`` once, fans every
        frame out to the registered consumers, and returns the newest frame for
        display/focus/direct use. With no chunk consumers it delegates to the
        detector's ordinary latest-frame method under the same SDK lock.
        """
        with self._chunkConsumersLock:
            if self._chunkConsumers:
                # If somebody else has drained since this path last looked, the
                # latch already holds a frame nobody here has seen, and draining
                # again would only move more frames out of the driver's buffer
                # and into every registered consumer's queue -- including a
                # recorder that is blocked on its writer and cannot take them.
                # That is how a 300 ms live-view tick came to hand a stalled
                # recording thousands of frames at once. Reuse the latch
                # instead; when nothing else is draining, the flag stays
                # consumed and this path drains for itself, so the display
                # keeps updating either way.
                if not is_save and self._latchIsUnconsumed():
                    self._markLatchConsumed()
                    return self.__image
                # _distributeChunkLocked latches both representations, so any
                # drain refreshes them whichever participant performed it.
                self._distributeChunkLocked(self.drainChunk())
                # And honour the save hint, which this branch used to ignore
                # entirely -- so merely having a recording open silently
                # downgraded every other reader on the same detector.
                if is_save:
                    cachedRaw = self.__dict__.get('_latestRawImage')
                    if cachedRaw is not None:
                        return cachedRaw
                    if self.rawFrameIsDeferred:
                        # The detector publishes its measurement only when its
                        # scan completes, and that has not happened yet.
                        # Reaching past the latch to the accumulation buffer
                        # would hand back a half-filled volume -- the exact
                        # thing the latch exists to prevent -- and the display
                        # cache would be the ambiguity it exists to remove.
                        raise RawFrameUnavailableError(
                            f'{self.name}: no completed frame is available to '
                            'save yet; its scan has not finished'
                        )
                    # Nothing deferred: for a camera the raw frame *is* the
                    # displayed one, so asking the detector is exact.
                    try:
                        return self.getLatestFrame(is_save=True)
                    except TypeError:
                        return self.getLatestFrame()
                self._markLatchConsumed()
                return self.__image

            try:
                frame = self.getLatestFrame(is_save=is_save)
            except TypeError:
                # Most legacy managers expose getLatestFrame() without the
                # optional save hint.
                frame = self.getLatestFrame()
            if is_save:
                self._latestRawImage = frame
            else:
                self.__image = frame
            return frame

    def _latchIsUnconsumed(self) -> bool:
        """Whether a drain by someone else has refreshed the display latch.

        Read through ``__dict__`` for the same reason :meth:`_chunkKinds` does.
        Defaults to consumed, so a manager that never latched behaves exactly
        as it did before: it drains for itself.
        """
        if self.__dict__.get('_chunkLatchConsumed', True):
            return False
        image = self.__dict__.get('_DetectorManager__image')
        return image is not None and getattr(image, 'size', 0) > 0

    def _markLatchConsumed(self) -> None:
        self.__dict__['_chunkLatchConsumed'] = True

    def memoryHeld(self) -> Dict[str, int]:
        """Bytes this detector's manager holds now, by what holds them.

        ``consumer queues``: frames waiting for the registered chunk consumers
        (a recording, BeadRec, ...). ``latest frame``: the memory the latched
        display and raw frames keep alive, which is the whole block a frame
        is a view of. A manager whose driver keeps buffers of its own adds
        them under a name of its own. For the memory line a recording logs when
        it ends; reading it touches no hardware.
        """
        held = {}
        try:
            with self._chunkConsumersLock:
                held['consumer queues'] = int(sum(self._chunkConsumerBytes().values()))
        except Exception:
            pass
        blocks = {}
        for frame in (self.__dict__.get('_DetectorManager__image'),
                      self.__dict__.get('_latestRawImage')):
            owner = _owning_array(frame)
            if owner is not None:
                blocks[id(owner)] = int(owner.nbytes)
        held['latest frame'] = int(sum(blocks.values()))
        return held

    @staticmethod
    def _frameBytes(frame) -> int:
        """What one queued frame costs, pixels plus its own object overhead."""
        nbytes = getattr(frame, 'nbytes', None)
        if nbytes is None:
            try:
                nbytes = np.asarray(frame).nbytes
            except Exception:
                nbytes = 0
        return int(nbytes) + QUEUED_FRAME_OVERHEAD_BYTES

    def _chunkConsumerBytes(self) -> dict:
        """Queued bytes per consumer, created on first use.

        Read through ``__dict__`` for the same reason :meth:`_chunkKinds` does:
        a manager may mirror the broker's state without running this class's
        ``__init__``.
        """
        return self.__dict__.setdefault('_chunkConsumerQueueBytes', {})

    def _distributeChunkLocked(self, payload) -> None:
        """Fan one drain out, per consumer's kind; caller holds the lock.

        Accepts a :class:`ChunkPayload`, or a bare frame array for callers
        predating the split — those are display frames, which is what every
        such caller meant.
        """
        if not isinstance(payload, ChunkPayload):
            payload = ChunkPayload(display=payload, raw=payload)

        # Latch here rather than in the caller: any broker participant may be
        # the one that drains the hardware queue, so a faster chunk consumer
        # (BeadRec, say) must not leave the latest-frame readers on a stale
        # image. Each representation gets its own cache -- sharing one is how a
        # recording used to be handed a display plane, since whoever drained
        # last decided what everyone saw next.
        display = payload.of(ChunkKind.DISPLAY)
        if display is not None and len(display) > 0:
            self.__image = with_frame_geometry(
                _frame_of_its_own(display[-1]), payload.display_geometry
            )
            # A frame nobody on the display path has taken yet.
            self.__dict__['_chunkLatchConsumed'] = False
        raw = payload.of(ChunkKind.RAW)
        if raw is not None and len(raw) > 0:
            self._latestRawImage = _frame_of_its_own(raw[-1])

        kinds = self._chunkKinds() or {}
        for key, consumerQueue in self._chunkConsumers.items():
            kind = kinds.get(key, ChunkKind.DISPLAY)
            newFrames = payload.of(kind)
            if kind is ChunkKind.RAW and newFrames is not None:
                newFrames = _frames_with_auxiliary(newFrames, payload.raw_auxiliary)
            # A raw drain is routinely empty while a display one is not: the
            # volume is not whole until the scan ends. That is the contract,
            # not a fault.
            if newFrames is None or len(newFrames) == 0:
                continue

            queuedBytes = self._chunkConsumerBytes()
            if key in self._chunkConsumersOverflowed:
                # Its stream is already incomplete and its next read will say
                # so, so nothing retained for it can ever be returned. Holding
                # frames for it would only keep a queue-budget's worth of
                # memory alive and make every later drain trim it again.
                continue

            held = queuedBytes.get(key, 0)
            arriving = sum(self._frameBytes(frame) for frame in newFrames)
            total = held + arriving
            budget = _queueBudgetBytes()
            if total <= budget or not consumerQueue:
                # Within budget -- or nothing was waiting, in which case one
                # delivery is admitted however large. The budget bounds a
                # *backlog*: frames a consumer has not read yet. A delivery
                # that arrives to an empty queue is not a backlog, and for a
                # scan-driven detector it is the whole assembled volume, one
                # frame that can exceed the budget on its own. Refusing it
                # bounded nothing and dropped the measurement (the budget
                # replaced a frame count that admitted any single frame). The
                # writer applies the same rule on its side
                # (RecordingWriterThread.enqueue_frames). What the budget
                # still bounds is everything *behind* such a delivery: the
                # next one overflows until this one is read.
                consumerQueue.extend(newFrames)
                queuedBytes[key] = total
                if total > budget:
                    self._warnOversizedDelivery(key, arriving, len(newFrames))
                continue

            # Over budget: this consumer has stopped keeping up, and from here
            # its stream is incomplete however many frames are kept. Release
            # them in one go rather than trimming from the front on this and
            # every subsequent drain -- popping one frame at a time moved the
            # whole remaining queue each time, tens of thousands of frames of
            # it, while holding the lock every other consumer needs to read.
            dropped = len(consumerQueue) + len(newFrames)
            consumerQueue.clear()
            queuedBytes[key] = 0

            self._chunkConsumersOverflowed.add(key)
            if key in self._chunkConsumersWarned:
                continue
            self._chunkConsumersWarned.add(key)
            perFrame = self._frameBytes(newFrames[-1])
            mib = 1024 * 1024
            self.__logger.warning(
                f'readChunk consumer "{key}" has not read what was held for '
                f'it: {held / mib:.0f} MiB were waiting when a further '
                f'{arriving / mib:.0f} MiB arrived, exceeding its '
                f'{memory_limits.describeBytes(budget)} queue budget ({_queueBudgetSetting()}; '
                f'about {max(1, budget // max(1, perFrame))} '
                f'frames at this detector\'s {perFrame} bytes each); dropped '
                f'all {dropped} frame(s). Its stream is incomplete, so it will '
                f'fail on its next read rather than accept a gap; call '
                f'releaseChunkConsumer when done.'
            )

    def _oversizedWarned(self) -> set:
        """Consumers already told that one delivery outgrew the budget."""
        return self.__dict__.setdefault('_chunkConsumersOversizedWarned', set())

    def _warnOversizedDelivery(self, key, arriving, frameCount) -> None:
        """Say once per consumer that a delivery was admitted over budget.

        Not a fault -- the delivery was taken whole -- but the operator should
        know that no further backlog fits behind it: a scan-lapse whose
        volumes outgrow the budget has no slack at this queue, and only what
        the writer queue holds stands between a slow disk and a lost volume.
        """
        warned = self._oversizedWarned()
        if key in warned:
            return
        warned.add(key)
        mib = 1024 * 1024
        self.__logger.warning(
            f'readChunk consumer "{key}" was handed one delivery of '
            f'{arriving / mib:.0f} MiB ({frameCount} frame(s)) that alone '
            f'exceeds its {memory_limits.describeBytes(_queueBudgetBytes())} queue budget '
            f'({_queueBudgetSetting()}). It was admitted, since nothing was '
            f'waiting, but no further backlog fits behind it until it is read.'
        )

    def releaseChunkConsumer(self, consumerKey: str) -> None:
        """ Unregisters a readChunk() consumer and drops any frames still
        queued for it. Safe to call for a consumer that was never
        registered. """
        with self._chunkConsumersLock:
            self._chunkConsumers.pop(consumerKey, None)
            kinds = self._chunkKinds()
            if kinds is not None:
                kinds.pop(consumerKey, None)
            self._chunkConsumersWarned.discard(consumerKey)
            self._chunkConsumersOverflowed.discard(consumerKey)
            self._oversizedWarned().discard(consumerKey)
            self._chunkConsumerBytes().pop(consumerKey, None)

    def startChunkConsumer(self, consumerKey: str,
                           kind: ChunkKind = ChunkKind.DISPLAY) -> None:
        """Start one consumer at an atomic "frames after now" boundary.

        Pre-boundary hardware frames are drained exactly once and delivered to
        consumers that were already registered. They are excluded only from
        the new consumer, unlike a global ``flushBuffers()`` which can discard
        another owner's pending data.

        ``kind`` says which representation this consumer is asking for.
        Defaulting to ``DISPLAY`` keeps every existing caller — the viewer, the
        focus lock, tiling's fresh-frame handshake — exactly as it was; a
        recording asks for ``RAW`` because it wants the measurement rather than
        the picture of it.
        """
        with self._chunkConsumersLock:
            self._chunkConsumers.pop(consumerKey, None)
            kinds = self._chunkKinds()
            if kinds is not None:
                kinds.pop(consumerKey, None)
            self._chunkConsumersWarned.discard(consumerKey)
            self._chunkConsumersOverflowed.discard(consumerKey)
            self._oversizedWarned().discard(consumerKey)
            self._chunkConsumerBytes().pop(consumerKey, None)

            payload = self.drainChunk()
            self._distributeChunkLocked(payload)
            # Diagnostic: how many frames were already in the detector at this
            # boundary, i.e. are excluded from the new consumer. A scan whose
            # first trigger fired before its consumer's boundary shows >0.
            try:
                excluded = payload.of(ChunkKind.DISPLAY)
                if excluded is None:
                    excluded = payload.of(ChunkKind.RAW)
                excludedCount = 0 if excluded is None else len(excluded)
            except Exception:
                excludedCount = None
            self.__dict__.setdefault('_chunkBoundaryExcluded', {})[consumerKey] = excludedCount

            self._chunkConsumers[consumerKey] = []
            self._chunkConsumerBytes()[consumerKey] = 0
            kinds = self._chunkKinds()
            if kinds is not None:
                kinds[consumerKey] = kind

    def chunkBoundaryExcluded(self, consumerKey: str):
        """ Frames the last ``startChunkConsumer(consumerKey)`` drained and did
        NOT hand to that consumer (None when unknown / never started). """
        return self.__dict__.get('_chunkBoundaryExcluded', {}).get(consumerKey)

    @abstractmethod
    def startAcquisition(self) -> None:
        """ Starts image acquisition. """
        pass

    @abstractmethod
    def stopAcquisition(self) -> None:
        """ Stops image acquisition.

        Detector stop contract: teardown MUST raise on failure (logging first
        is fine, swallowing is not) — the DetectorsManager is the only catcher
        and records a failure as a hardware fault that quarantines the
        detector. """
        pass

    def finishScan(self, mode: str, acknowledge) -> None:
        """ Graceful-finish contract hook, called by the scan-execution
        coordinator for every scan participant on every scan-iteration
        termination, regardless of lease refcounts (a detector that keeps
        other leases still needs its end-of-scan handling).

        ``mode`` is ``'graceful'`` (normal completion — e.g. the TimeTagger
        signals done and produces its final read/fit/emit) or ``'abort'``
        (abrupt termination). Distinct from stopAcquisition(), which is
        hardware teardown and only happens when the last lease is released.

        ``acknowledge`` is a zero-argument callable that MUST be invoked once
        this detector's end-of-scan work is complete — possibly later, from
        another thread. The coordinator holds the scan lease open until every
        participant acknowledges, so hardware teardown and the next repeat
        iteration cannot race a final read that is still in flight. A manager
        with nothing asynchronous to do simply acknowledges immediately, which
        is what this default does. """
        acknowledge()

    def finalize(self) -> None:
        """ Close/cleanup detector. """
        pass

    def _lifecycleReinitialise(self) -> None:
        """ After the camera backend was replaced (device-reconnect-2.0 R-3):
        put every ImSwitch-owned parameter back on the new camera. The
        acquisition stays stopped; the first parameter that cannot be
        re-applied fails the reconnect with its name. """
        errors = []
        for name, parameter in list(self.parameters.items()):
            if not getattr(parameter, 'editable', True):
                continue
            try:
                self.setParameter(name, parameter.value)
            except Exception as exc:
                errors.append(f'{name}: {exc}')
        if errors:
            raise RuntimeError('parameters not re-applied: ' + '; '.join(errors))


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
