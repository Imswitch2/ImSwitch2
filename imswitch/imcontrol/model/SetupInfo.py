import dataclasses
from dataclasses import dataclass, field
import math
from collections.abc import Mapping
from typing import Any, ClassVar, Dict, List, Optional, Union

from dataclasses_json import dataclass_json, Undefined, CatchAll


def _upgradeEntryInPlace(info):
    """Format 1 names, from a file or from a setup made in code, become
    format 2 when a device entry is made, so its manager reads one set of
    names (``setup_migration.upgradeDeviceEntry``; silent here, the file
    loader reports the changes). The class's ``_SETUP_SECTION`` adds the
    rules of its setup section (a detector's display orientation, ...)."""
    import dataclasses
    from imswitch.imcontrol.model import setup_migration
    fields = {f.name: f for f in dataclasses.fields(info)}
    # A field left at its default is passed as absent, as a file that does
    # not name it: the upgrade then reads the entry the same way either way.
    entry = {}
    for name, f in fields.items():
        value = getattr(info, name)
        if name in ('managerName', 'managerProperties') or not _isDefault(f, value):
            entry[name] = value
    upgraded, changes = setup_migration.upgradeDeviceEntry(
        entry, getattr(type(info), '_SETUP_SECTION', None))
    if not changes:
        return
    for key, value in upgraded.items():
        if key in fields and entry.get(key, _MISSING) is not value:
            object.__setattr__(info, key, value)


_MISSING = object()


def _isDefault(f, value) -> bool:
    import dataclasses
    if f.default is not dataclasses.MISSING:
        return value == f.default and type(value) is type(f.default)
    if f.default_factory is not dataclasses.MISSING:
        return value == f.default_factory()
    return False


@dataclass(frozen=True, kw_only=True)
class DeviceInfo:
    managerName: str
    """ Manager class name. """

    analogChannel: Optional[Union[str, int]] = None
    """ Channel for analog communication. ``null`` if the device is digital or
    doesn't use NI-DAQ. If an integer is specified, it will be translated to
    "Dev1/ao{analogChannel}". """

    digitalLine: Optional[Union[str, int]] = None
    """ Line for digital communication. ``null`` if the device is analog or
    doesn't use NI-DAQ. If an integer is specified, it will be translated to
    "Dev1/port0/line{digitalLine}". """

    managerProperties: Dict[str, Any] = field(default_factory=dict)
    """ Properties to be read by the manager. Empty when omitted. """

    ttlActiveLevel: str = 'high'
    """ The electrical level of the ``digitalLine`` that means *on*: ``"high"``
    (default) or ``"low"`` for an inverted input. Every path that drives the
    line -- a scan, manual control, stopping, failure cleanup -- maps the
    device's logical on/off through it. """

    preparation: Optional[Union[str, Dict[str, float]]] = None
    """ Time from the request of the device's state (the line's edge, or the
    command) until it is ready (a shutter fully open, a laser emitting at its
    set level): ``"notRequired"``, ``{"durationS": seconds}`` or ``"unknown"``.
    Absent is not zero: see the scan-program plan, §2.4. """

    transient: bool = False
    """ Declared but not required at startup: left absent (not an error, no
    mock) until connected from the Hardware status window or a script. For
    devices that are plugged in only when needed. """

    connectOnStartup: bool = False
    """ For a transient device: still try to connect at startup; a failure
    leaves it absent with the error shown, never in mock. """

    simulate: Optional[str] = None
    """ Whether the device runs on its simulation instead of the hardware:
    ``"off"`` (the hardware or nothing: a device that cannot be reached is
    shown as not connected), ``"onFailure"`` (the hardware, and the
    simulation when it cannot be reached, reported as such) or ``"always"``
    (the simulation; no hardware is touched). ``null`` uses the manager's
    default, which is ``"off"`` except where the manager's documentation
    says otherwise. Setup format 1 spelled this per manager
    (``useMockOnFailure``, ``simulation``, a ``MOCK_`` serial, ...); those
    are read and converted (``setup_migration``). """

    def __post_init__(self):
        _upgradeEntryInPlace(self)

    def ttlLevel(self, on: bool) -> bool:
        """ The electrical level for logical ``on``/off on the digital line.

        :meta private: """
        if self.ttlActiveLevel not in ('high', 'low'):
            raise ValueError(f'ttlActiveLevel must be "high" or "low", not '
                             f'{self.ttlActiveLevel!r}')
        return bool(on) if self.ttlActiveLevel == 'high' else not bool(on)

    def getAnalogChannel(self):
        """ :meta private: """
        if isinstance(self.analogChannel, int):
            return f'Dev1/ao{self.analogChannel}'  # for backwards compatibility
        else:
            return self.analogChannel

    def getDigitalLine(self):
        """ :meta private: """
        if isinstance(self.digitalLine, int):
            return f'Dev1/port0/line{self.digitalLine}'  # for backwards compatibility
        else:
            return self.digitalLine


@dataclass(frozen=True, kw_only=True)
class RotatorNamedPositionInfo:
    label: str
    angleDeg: float
    matchByAngle: bool = True
    """Whether the rotator's reading identifies this position. ``False`` for a
    position that is only a command (a polarisation state, which another
    rotator's angle completes): it may share its angle with others and is never
    reported as the current position."""

    def __post_init__(self):
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError('Named position label must not be empty')
        if isinstance(self.angleDeg, bool) or not isinstance(self.angleDeg, (int, float)) or not math.isfinite(self.angleDeg):
            raise ValueError('Named position angle must be finite')


@dataclass(frozen=True, kw_only=True)
class RotatorInfo(DeviceInfo):
    positionToleranceDeg: float = 0.1
    """Maximum absolute readback error in degrees for a named position."""

    namedPositions: Optional[Dict[str, RotatorNamedPositionInfo]] = None
    """Stable position IDs mapped to labels and calibrated angles; null means no named positions."""

    def __post_init__(self):
        super().__post_init__()
        validateRotatorPositions(self.namedPositions, self.positionToleranceDeg)


def validateRotatorPositions(positions, tolerance):
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError('Position tolerance must be finite and positive')
    if positions is None:
        return
    if not isinstance(positions, dict):
        raise ValueError('Named positions must be a mapping')
    labels = set()
    angles = []
    for key, position in positions.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(position, RotatorNamedPositionInfo):
            raise ValueError('Invalid named position ID or definition')
        label = position.label.strip().casefold()
        if label in labels:
            raise ValueError('Named position labels must be unique')
        labels.add(label)
        if not position.matchByAngle:
            continue
        if any(abs(position.angleDeg - angle) <= 2 * tolerance for angle in angles):
            raise ValueError('Named position tolerance ranges overlap')
        angles.append(position.angleDeg)


@dataclass(frozen=True, kw_only=True)
class DetectorInfo(DeviceInfo):
    _SETUP_SECTION: ClassVar[str] = 'detectors'

    forAcquisition: bool = False
    """ Whether the detector is used for acquisition. """

    forFocusLock: bool = False
    """ Whether the detector is used for focus lock. """

    colormap: Optional[str] = None
    """ Colormap its live image starts with in the viewer: ``"grayclip"`` (gray
    with saturated pixels red; the default when ``null``), or a napari colormap
    name such as ``"red"``, ``"magenta"``, ``"hot"``, ``"hotcyan"``, ``"bipolarblack"`` or ``"viridis"``. An
    unknown name is logged and ``"grayclip"`` used. Only the initial colormap:
    changing it in the viewer is kept. """

    displayRotation: Optional[int] = None
    """ Rotation of the displayed image, clockwise in degrees: 0, 90, 180 or
    270 (``null``: 0). Display only: frames are recorded as the camera
    delivers them. Format 1 kept it in ``managerProperties``. """

    displayFlipX: Optional[bool] = None
    """ Mirror the displayed image left-right, after the rotation (``null``:
    no). Display only. """

    displayFlipY: Optional[bool] = None
    """ Mirror the displayed image top-bottom, after the rotation (``null``:
    no). Display only. """


@dataclass(frozen=True, kw_only=True)
class LaserInfo(DeviceInfo):
    valueRangeMin: Optional[Union[int, float]]
    """ Minimum value of the laser. ``null`` if laser doesn't setting a value.
    """

    valueRangeMax: Optional[Union[int, float]]
    """ maximum value of the laser. ``null`` if laser doesn't setting a value.
    """

    wavelength: Union[int, float]
    """ Laser wavelength in nanometres. """

    freqRangeMin: Optional[int] = 0
    """ Minimum value of frequency modulation. Don't fill if laser doesn't support it. """

    freqRangeMax: Optional[int] = 0
    """ Minimum value of frequency modulation. Don't fill if laser doesn't support it. """

    freqRangeInit: Optional[int] = 0
    """ Initial value of frequency modulation. Don't fill if laser doesn't support it. """

    valueRangeStep: float = 1.0
    """ The default step size of the value range that the laser can be set to.
    """

    powerDevice: Optional[str] = None
    """ Name of the laser device that sets this one's emission power, when the
    two are separate hardware.

    Some beam paths split one physical laser across two entries: this one owns
    the TTL line the scan gates (often a bare digital-line placeholder with no
    power of its own), while an attenuator such as an AOTF channel sets the
    power over a serial link. Naming that partner here lets a scan switch the
    power device on for the duration, instead of the laser emitting only when
    the user happens to have enabled it by hand.

    Leave ``null`` when one entry owns both gate and power (an AOM with its own
    analog channel and digital line, for instance). """


@dataclass(frozen=True, kw_only=True)
class PositionerInfo(DeviceInfo):
    axes: List[str]
    """ A list of axes (names) that the positioner controls. """

    isPositiveDirection: bool = True
    """ Whether the direction of the positioner is positive. """

    forPositioning: bool = False
    """ Whether the positioner is used for manual positioning. """

    forScanning: bool = False
    """ Whether the positioner is used for scanning. """

    resetOnClose: bool = False
    """ Whether the positioner should be moved to position 0 when ImSwitch closes.
    Off unless the setup asks for it: a stage that drives itself somewhere on
    exit can hit an objective, a sample or a stage limit nobody expected. """

    joystick: bool = False
    """ Whether the positioner is connected to a joystick. """

    liveUpdate: bool = False
    """ Whether live position updates are available for this positioner. """

    hide: bool = False
    """ Whether the positioner is hidden from the manual Positioner widget. """

    shortcutModifier: Optional[str] = None
    """ Keyboard-shortcut group used to jog this positioner from the Positioner
    widget. ``"ctrl"`` binds the Ctrl+Arrow set; ``"ctrl-shift"`` binds the
    Ctrl+Shift+Arrow set; ``null`` (default) keeps the legacy behaviour where the
    first positioner declaring a given axis claims the Ctrl+Arrow set. """

    physicalActuator: Optional[str] = None
    """ Identity of the physical device this positioner drives.

    Two positioners sharing the same non-null value are declared to be *one
    piece of hardware reached two ways* -- the STED setup does exactly this,
    addressing one piezo as the analog scanner ``ND-PiezoZ`` and as the serial
    ``PiezoZ``. Consumers that must not drive an actuator concurrently with a
    scan (the focus lock) use this to decide whether they conflict.

    The identifier is arbitrary; only equality between positioners matters.
    Leaving it unset falls back to comparing axis names, which is conservative
    -- two positioners carrying the same axis are assumed to be the same
    device. Giving two same-axis positioners **different** ids is therefore
    the way to declare that they really are independent stages. """




@dataclass(frozen=True)
class TransformCalibrationSetupInfo:
    auto_load: bool = False
    """Whether this named spatial transform is loaded when ImControl starts."""

    calibration_file: Optional[str] = None
    """JSON/HDF5 spatial-transform file. Relative paths use the calibration dir."""


@dataclass(frozen=True)
class CalibrationsInfo:
    transforms: Dict[str, TransformCalibrationSetupInfo] = field(default_factory=dict)
    """Named reusable spatial calibrations, keyed by workflow/purpose."""


@dataclass(frozen=True)
class RS232Info:
    _SETUP_SECTION: ClassVar[str] = 'rs232devices'

    managerName: str
    """ RS232 manager class name. """

    managerProperties: Dict[str, Any]
    """ Properties to be read by the RS232 manager. """

    simulate: Optional[str] = None
    """ ``"off"``, ``"onFailure"`` or ``"always"``, as for every device
    (``DeviceInfo.simulate``). ``null``: the manager's default; for
    ``RS232Manager`` that is ``"onFailure"``. """

    def __post_init__(self):
        _upgradeEntryInPlace(self)


@dataclass(frozen=True, kw_only=True)
class SLMsInfo(DeviceInfo):
    definition: Dict[str, Any] = field(default_factory=dict)
    """ Canonical SLMCore identity, geometry and section layout. """

    startup_preferences: Dict[str, Any] = field(default_factory=dict)
    """ SLMCore startup/session preferences; stored by ImSwitch. """

    monitorIdx: Optional[int] = None
    """ Host-specific display index for DVI SLMs. """

    # Retain old JSON keys for explicit migration, not for the new runtime.
    width: Optional[int] = None
    """ Legacy SLM width (migration input only). """
    height: Optional[int] = None
    """ Legacy SLM height (migration input only). """
    wavelength: Optional[int] = None
    """ Legacy illumination wavelength in nm (migration input only). """
    pixelSize: Optional[float] = None
    """ Legacy SLM pixel pitch (migration input only). """
    correctionPatternsDir: Optional[str] = None
    """ Legacy correction resource directory (migration input only). """
    wavelengthTableFile: Optional[str] = None
    """ Legacy wavelength table filename (migration input only). """
    nSections: Optional[int] = None
    """ Legacy section count (migration input only). """
    widgetOptions: Optional[Dict[str, Any]] = None
    """ Legacy widget options (migration input only). """
    serial_number: Optional[str] = None
    """ Legacy serial number (migration input only). """

@dataclass(frozen=True)
class FocusLockInfo:
    camera: str
    """ Detector name. """

    positioner: str
    """ Positioner name. """

    updateFreq: int
    """ Focus-estimate update rate, in hertz: the camera is read and the
    correction computed ``updateFreq`` times per second. (It was documented
    in milliseconds while being consumed as a rate, so ``100`` meant 100 Hz,
    not every 100 ms, and anything above 1000 asked for a sub-millisecond
    timer.) Must be positive; rates above 1000 Hz are floored to a 1 ms timer. """

    frameCropx: int
    """ Starting X position of camera frame crop. """

    frameCropy: int
    """ Starting Y position of camera frame crop. """

    frameCropw: int
    """ Width of camera frame crop. """

    frameCroph: int
    """ Height of camera frame crop. """

    piKp: float
    """ Default kp value of feedback loop. """

    piKi: float
    """ Default ki value of feedback loop. """

    swapImageAxes: bool = False
    """ Swap camera image axes when grabbing camera frame. """

    positionerAxis: Optional[Union[str, int]] = None
    """ Positioner axis used for focus-lock movements. Defaults to ``"Z"`` if
    available on the configured positioner, otherwise ``0``. """

    reacquireTimeoutS: float = 1.0
    """ Settle allowance for the actuator after a scan released it, in
    seconds. The reacquisition deadline is this plus the time the barrier's
    sample window takes, ``reacquireSamples / updateFreq``, so it cannot be
    structurally shorter than the window it waits for -- which it was: at
    5 Hz a five-sample window needs a second on its own, and the lock gave up
    on every tile of a tiling run.

    The lock is suspended for the duration of any scan that can reach its axis
    and does not resume the instant the scan ends -- it first waits for the
    signal to settle *and* to return near the setpoint it was holding. On
    timeout the lock is left off and a warning is logged, rather than
    re-engaging against a signal that never came back.

    At the default ``updateFreq`` this is only a handful of estimates, so raise
    it on rigs whose piezo takes longer to settle than the camera takes to
    deliver ``reacquireSamples`` frames. """

    reacquireTolerancePx: float = 0.5
    """ How close the focus signal must return to its pre-scan setpoint before
    the lock re-engages, in camera pixels.

    PLACEHOLDER DEFAULT -- chosen to match ``aboutToLockDiffMax`` and not
    measured on hardware. The meaningful value depends on the rig's px-to-µm
    calibration; too loose re-engages against a defocused sample, too tight
    times out on every tile. Calibrate this before relying on 3D tiling. """

    reacquireSamples: int = 5
    """ Number of consecutive focus estimates the reacquisition barrier
    averages before deciding the signal has settled. """

    def __post_init__(self):
        if not self.updateFreq or self.updateFreq <= 0:
            raise ValueError(
                f'focusLock.updateFreq must be a positive rate in hertz, got '
                f'{self.updateFreq!r}'
            )
        if self.reacquireTimeoutS < 0:
            raise ValueError('focusLock.reacquireTimeoutS must not be negative')
        if self.reacquireSamples < 2:
            raise ValueError('focusLock.reacquireSamples must be at least 2')

    def reacquireDeadlineS(self) -> float:
        """Seconds the reacquisition barrier is given after a scan ends."""
        return float(self.reacquireTimeoutS) + max(2, int(self.reacquireSamples)) / float(self.updateFreq)

@dataclass(frozen=True)
class AutofocusInfo:
    camera: str
    """ Detector name. """

    positioner: str
    """ Positioner name. """

    updateFreq: int
    """ Update rate of the autofocus plot, in hertz. """

    frameCropx: int
    """ Starting X position of frame crop. """

    frameCropy: int
    """ Starting Y position of frame crop. """

    frameCropw: int
    """ Width of frame crop. """

    frameCroph: int
    """ Height of frame crop. """

    settleTimeMs: float = 150.0
    """ Wait after each Z move before the focus metric's frame is taken, in
    milliseconds. The frame itself is taken through the same fresh-frame
    handshake tiling uses, so a camera slower than this wait still yields a
    frame that started exposing after the move. """


@dataclass(frozen=True)
class TilingInfo:
    xyPositioner: str
    """ Name of the XY positioner (must match a positioner in the setup). """

    zPositioner: str = ""
    """ Reserved Z-positioner reference for compatibility/site extensions.

    The built-in Tiling controller and TilingWorkflow do not consume this field
    and therefore do not perform per-tile autofocus from it. """

    camera: str = ""
    """ Detector used to build and align the mosaic.

    Empty selects the first forAcquisition detector. Other detectors selected
    in the Recording widget may also be saved when ``detectorTransforms``
    declares their relationship to this reference detector. """

    defaultTileStepUm: float = 100.0

    #: Default grid size. Equal values start the widget with its square lock
    #: engaged; unequal ones start it unlocked, so a rig that normally surveys
    #: a rectangle opens ready for one.
    defaultTilesX: int = 3
    defaultTilesY: int = 3
    #: ``"spiral"`` grows outward from the current position and can be stopped
    #: early with a filled, centred mosaic; ``"serpentine"`` rasters from the
    #: current position in +X and +Y with no move longer than one tile step.
    defaultPattern: str = 'spiral'
    """ Default stage step between tile centres, in µm. """

    settleTimeMs: float = 150.0
    """ Time to wait after each stage move before acquiring a tile, in ms.

    Covers mechanical settling of the stage. Too short and tiles are captured
    while the stage is still ringing, which shows up as a mosaic that will not
    overlap cleanly. The widget can override this per run. """

    mode: str = "free-running"
    """ Default acquisition timing model: ``free-running`` (grab a frame from a
    continuously running camera) or ``triggered`` (run one scan per tile).

    Triggered mode covers both scanned detectors, which build their image as
    the scan runs, and a camera wired to the scan's trigger output. """

    scanSource: str = ""
    """ Widget key of the scan controller to trigger in ``triggered`` mode.
    Empty resolves automatically, which is unambiguous unless the setup has
    several scan controllers. """

    scanTimeoutS: float = 300.0
    """ How long to wait for one tile's scan to finish before giving up. """

    saveTiles: bool = False
    """ Save every tile, plus the stitched mosaic and stitching sidecars, as
    each run proceeds.

    Tiles are written through the ordinary recording/storer layer in
    ``saveFormat``. OME-TIFF carries its stage position in
    ``Plane/@PositionX|Y``. A ``TileConfiguration.txt`` (Fiji Grid/Collection
    Stitching, BigStitcher) and a ``tiles.json`` manifest are written alongside
    the tile files. """

    saveFormat: str = "TIFF"
    """ Format for saved tiles: ``TIFF`` (OME-TIFF), ``HDF5`` or ``ZARR``
    (OME-NGFF). OME-TIFF is the default because it is what stitching tools read
    natively. """

    measurementsRoot: str = ""
    """ Base folder for saved tiling datasets. Empty uses the ImSwitch default
    measurements root. Each run gets its own ``<date>/tiling_<time>`` folder. """

    flipTileAxisX: bool = False
    """ Mirror the mosaic along X when assembling it.

    The stitcher assumes a positive stage X move places the next tile further
    right in the overview. Whether that holds depends on how the camera is
    mounted and on the stage's sign convention, so set this when the mosaic
    builds left/right opposite to the physical movement. Affects only how tiles
    are assembled and how a click maps back to a stage position — the stage
    itself traces the same physical spiral either way. """

    flipTileAxisY: bool = False
    """ Mirror the mosaic along Y when assembling it. See ``flipTileAxisX``. """

    swapTileAxes: bool = False
    """ Exchange the mosaic's X and Y axes, for a camera mounted at 90 degrees
    to the stage axes. Applied before ``flipTileAxisX``/``flipTileAxisY``. """

    registerTiles: bool = False
    """ Refine each tile's placement by phase correlation against its already-
    placed neighbours, instead of trusting the commanded stage position alone.

    Useful when the stage is not repeatable enough for seamless stitching. The
    measured corrections are also reported after each run, which distinguishes
    stage error from a wrong sample-plane pixel size. """

    registrationMaxShiftFraction: float = 0.5
    """ Reject registration corrections larger than this fraction of the tile
    step. Guards against false matches on periodic sample structure. """

    detectorTransforms: Dict[str, object] = field(default_factory=dict)
    """ How each additionally-saved detector's pixels relate to the one tiling
    aligns on, either as ``{"DetectorName": "identity"}`` shorthand or a
    transform schema containing ``kind``, ``matrix`` and calibration provenance.

    A tiling run can save several detectors at each position, but sharing a
    stage position establishes only the *tile grid* -- not pixel-level
    agreement between detectors. Sensor origin, ROI, orientation, rotation and
    optical-path offsets all differ independently, so equal pixel sizes prove
    nothing on their own.

    The relationship therefore has to be *declared* rather than inferred, and
    declaring ``identity`` is a statement about the rig that the person who
    wrote it owns. A detector in the save set with no entry here is **refused**
    rather than assumed aligned: silently producing a mosaic that is offset
    between channels is worse than not producing one.

    Only transforms that resolve to identity are accepted for acquisition for
    now; affine records can already be parsed and preserved for future readers,
    but tiling refuses to acquire them until calibrated placement is available.
    The detector tiling aligns on needs no entry -- it is the reference. """


def retiredScanWidgetTypeError(scanWidgetType):
    """ The error to raise for a retired scan.scanWidgetType, or None.

    "PointScan" was removed in favour of the Advanced panel. A setup that
    still names it cannot be mapped silently: its TTL designer
    (PointScanTTLCycleDesigner) is gone too and the Advanced panel needs
    AdvancedScanTTLCycleDesigner, so the setup file has to be edited.

    "MoNaLISA" was removed too. It was the Base panel plus automatic axial
    (XZ/YZ) follow-up scans; the follow-ups are dropped, so "Base" (same
    designers, same ms TTL timing, same Cont. Laser Pulses mode) is the
    drop-in replacement. """
    if scanWidgetType == "PointScan":
        return ValueError(
            'scan.scanWidgetType "PointScan" has been removed. Use "Advanced" '
            'instead and set scan.TTLCycleDesigner to "AdvancedScanTTLCycleDesigner" '
            '(keep "GalvoScanDesigner" as scan.scanDesigner for galvo scans). '
            'The PointScan-only TTL_sequence feature has no replacement in the '
            'Advanced panel. For a simpler panel over Advanced, also set '
            'scan.cloak to "SimplePointScan". See "Retired point-scan variant" '
            'in docs/gui.rst.'
        )
    if scanWidgetType == "MoNaLISA":
        return ValueError(
            'scan.scanWidgetType "MoNaLISA" has been removed. Use "Base" '
            '(keeps BetaScanDesigner + BetaTTLCycleDesigner, the TTL start/end '
            'in ms and the Cont. Laser Pulses mode) or "Advanced" (with '
            '"AdvancedScanTTLCycleDesigner"). The automatic axial XZ/YZ '
            'follow-up scans with bead-centre search have no replacement; '
            'record the axial scan as a separate scan. For the profile-driven '
            'MoNaLISA panel, use "Advanced" with scan.cloak "SimpleMoNaLISA". '
            'See "Retired MoNaLISA variant" in docs/gui.rst.'
        )
    return None


@dataclass(frozen=True)
class ViewerInfo:
    """ How the image viewer manages its live layers. The section is optional;
    the defaults are the current behaviour. """

    layerPerDetector: bool = False
    """ Give every acquisition detector a ``Live:`` layer from startup, as
    before the viewer kept layers only for detectors that delivered a frame,
    and never dim or remove a detector's layer (a detector left out of a scan
    still drops to the plane it shows). A compatibility setting, kept for one
    release. """

    removeStaleLayers: bool = False
    """ Remove a detector's live layer as soon as a scan leaves the detector
    out, instead of keeping it dimmed (stale) until it is removed by hand.
    Ignored with ``layerPerDetector``. """

    snapshotWarnMB: int = 1024
    """ Locked images (Lock image) together above this many MiB: each further
    lock warns that they hold that much memory. Nothing is refused. """


@dataclass(frozen=True)
class TimelapseInfo:
    """ Timelapse widget defaults. These are UI starting values only: every run
    uses what the operator entered, never these. """

    defaultKind: str = 'camera'
    """ Initial run kind: ``"camera"``, ``"scan"`` or ``"tiling"``. Only the
    widget's initial value; every run uses what the operator entered. """

    defaultTimepoints: int = 10
    """ Initial number of timepoints. Only the widget's initial value; every run
    uses what the operator entered. """

    defaultIntervalS: float = 60.0
    """ Initial interval between timepoints, in seconds. Only the widget's
    initial value; every run uses what the operator entered. """

    defaultIntervalMode: str = 'start_to_start'
    """ Initial interval meaning: ``"start_to_start"`` or ``"end_to_start"``.
    Only the widget's initial value; every run uses what the operator entered. """

    defaultFramesPerPoint: int = 1
    """ Initial frames recorded per timepoint (camera kind). Only the widget's
    initial value; every run uses what the operator entered. """

    defaultSingleFile: bool = True
    """ Initial "all timepoints in one file" choice. Only the widget's initial
    value; every run uses what the operator entered. """

    illuminationSettleMs: Optional[float] = None
    """ Extra wait, in ms, after switching the lasers on and before the frame
    boundary handshake, for sources slower than one camera frame (shutters,
    AOTF rise time). ``null`` means none declared and is recorded as such in
    the metadata -- it is never guessed. """


@dataclass(frozen=True)
class ScanInfo:
    scanWidgetType: str
    """ Type of scan widget to generate: Base, Advanced, SimplePointScan,
    Expert or TriggerScope. Expert uses no signal designers: scanDesigner and
    TTLCycleDesigner may be null for it. (The retired "PointScan" and
    "MoNaLISA" are refused with a pointer to the replacement.) """

    scanDesigner: str
    """ Name of the scan designer class to use. """

    scanDesignerParams: Dict[str, Any]
    """ Params to be read by the scan designer. """

    TTLCycleDesigner: str
    """ Name of the TTL cycle designer class to use. """

    TTLCycleDesignerParams: Dict[str, Any]
    """ Params to be read by the TTL cycle designer. """

    sampleRate: int
    """ The waveform sample rate in Hz: the analog and digital waveforms are
    built and played at it, and every dwell is a whole number of its
    samples (the pixel rate is this over the samples per pixel). 100000 is
    what every setup ran at; other rates are played from the board's
    100 MHz timebase divided down, within what the driver reports for each
    task, and must divide ``nidaq.detectionRateHz``. """

    cloak: Optional[str] = None
    """ Optional simplified frontend over ``scanWidgetType``. The cloak must
    declare that it supports the selected scan widget type. """

    maxScanTimeMin: Optional[float] = None
    """ Max scan time allowed, in min (``0.5`` = 30 s). ``null``/omitted = no
    limit. """

    lineClockLine: Optional[Union[str, int]] = None
    """ Line for line clock output. ``null`` if not wanted or NI-DAQ is not used.
    If integer, it will be translated to "Dev1/port0/line{lineClockLine}".
    """

    frameStartClockLine: Optional[Union[str, int]] = None
    """ Line for frame startclock output. ``null`` if not wanted or NI-DAQ is not used.
    If integer, it will be translated to "Dev1/port0/line{frameStartClockLine}".
    """

    frameEndClockLine: Optional[Union[str, int]] = None
    """ Line for frame end clock output. ``null`` if not wanted or NI-DAQ is not used.
    If integer, it will be translated to "Dev1/port0/line{frameEndClockLine}".
    """

    engine: Optional[str] = None
    """ The scan engine (``scanEngines`` entry) the scan panel runs on.
    ``null``/omitted: the NI-DAQ. """

    simplePointScan: Optional[Dict[str, Any]] = None
    """ Options for the ``SimplePointScan`` panel, all optional:
    ``objectiveNA``, ``nyquistPixelSizeUm``, ``overviewAxes``,
    ``overviewFieldUm``, ``overviewMinFieldUm``, ``overviewMinPixels``,
    ``overviewMaxPixels``, ``overviewFrameTimeS``, ``minSamplesPerPixel``,
    ``maxDwellMs``. Other scan panels ignore it. """

    simpleMoNaLISA: Optional[Dict[str, Any]] = None
    """ Options for the ``SimpleMoNaLISA`` cloak. FOV can use
    ``fovSource`` = ``"detector"`` (with ``fovUm`` as a persisted fallback) or
    ``"manual"``. Camera readout timing uses ``defaultCameraReadoutTimeMs`` as
    the setup default; profiles may override it with ``cameraReadoutTimeMs``.
    The detector-reported readout is diagnostic only and can be copied into a
    profile explicitly with Auto. ``ulensPeriodPolicy`` is ``"fixed"`` or
    ``"per_profile"``;
    fixed setups use the setup-level ``ulensPeriodUm``, while per-profile setups
    require ``ulensPeriodUm`` in every usable profile. Profiles may also choose
    ``scanExtentSource`` = ``"ulens"`` or ``"manual"`` (with ``scanExtentUm``),
    so lateral scan length is not intrinsically the uLens period. ``profiles``
    define ordered MoNaLISA sequence steps and modes selecting step/device
    subsets; modes never own uLens geometry. Profiles and these setup options are
    editable from SimpleMoNaLISA and persist back into the active setup file.
    An empty or omitted ``profiles`` mapping is valid and starts in a restricted
    state until the user creates one. Run defaults include ``defaultScanType``,
    ``defaultLateralStepUm``, ``defaultZScanLengthUm`` and ``defaultZStepUm``. """

    defaultScan: Optional[str] = None
    """ A saved scan (a scan file, as the Scan panel's Save writes it) the
    Scan panel opens with when it has no scan of its own saved for this
    setup: a file name in the user's ``imcontrol_scans`` folder (then the
    shipped one), or a path. ``null``/omitted: the panel's own defaults. """



@dataclass(frozen=True)
class EtSTEDDeviceInfo:
    detectorFast: str
    """ Name of the STED detector to use. """ #comment from Simone, should this be "widefield detector to use?"

    detectorSlow: str
    """ Name of the widefield detector to use. """ #comment from Simone, should this be "STED detector to use?"

    laserFast: str
    """ Name of the widefield laser to use. """


@dataclass(frozen=True)
class ScanEngineInfo:
    managerName: str
    """ The scan engine's manager: a registered ``scan_engine`` id or alias. """

    managerProperties: Dict[str, Any] = field(default_factory=dict)
    """ Properties to be read by the engine (its board's capabilities). """

    triggerInput: Optional[str] = None
    """ The line, driven by the engine the scan panel runs on, that this
    engine's trigger input is wired to. It then follows that engine step by
    step in a program that uses its devices (a pulse at every step). """

    simulate: Optional[str] = None
    """ Whether the device runs on its simulation: ``"off"``, ``"onFailure"``
    or ``"always"``; ``null`` uses the manager's default. See
    ``DeviceInfo.simulate``. """

    def __post_init__(self):
        _upgradeEntryInPlace(self)


@dataclass(frozen=True)
class PulseGeneratorInfo:
    managerName: str
    """ The generator's manager: a registered ``pulse_generator`` id or
    alias. """

    managerProperties: Dict[str, Any] = field(default_factory=dict)
    """ Properties to be read by the generator's manager (its port or
    address, and what it needs to connect). """

    simulate: Optional[str] = None
    """ Whether the device runs on its simulation: ``"off"``, ``"onFailure"``
    or ``"always"``; ``null`` uses the manager's default. See
    ``DeviceInfo.simulate``. """

    def __post_init__(self):
        _upgradeEntryInPlace(self)


@dataclass(frozen=True)
class MicroscopeStandInfo:
    managerName: str
    """ Name of the manager to use. """

    rs232device: str
    """ Name of the rs232 device to use. """

    managerProperties: Optional[dict]
    """ Dict with microscope stand-specific info such as available cubes"""

    simulate: Optional[str] = None
    """ Whether the device runs on its simulation: ``"off"``, ``"onFailure"``
    or ``"always"``; ``null`` uses the manager's default. See
    ``DeviceInfo.simulate``. """

    def __post_init__(self):
        _upgradeEntryInPlace(self)


@dataclass(frozen=True)
class EtSTEDInfo:
    swapXY: bool = False
    """ Swap X and Y axes before transforming coordinates of a detected event. """

    invertX: bool = False
    """ Invert X value before transforming coordinates of a detected event. """
    
    invertY: bool = False
    """ Invert Y value before transforming coordinates of a detected event. """

    triggeredScan: Optional[str] = None
    """ A saved scan (a file the Scan panel's Save wrote) the EtSTED panel
    starts with as the scan each event gets, so the Scan panel can keep its
    own (an overview): a file name in the user's ``imcontrol_scans`` folder
    (then the shipped one), or a path. ``null``/omitted: none until **Load
    scan parameters** or **Load scan file…**. """


@dataclass(frozen=True)
class NidaqInfo:
    timerCounterChannel: Optional[Union[str, int]] = None
    """ Output for Counter for timing purposes. If an integer is specified, it
    will be translated to "Dev1/ctr{timerCounterChannel}". """

    startTrigger: bool = False
    """ Start the digital output on the analog output's start trigger. The
    point detectors and their timer start on it whenever a scan has analog
    output, whatever this says. """

    simulation: Optional[bool] = False
    """ Use software NI-DAQ/scan simulation instead of physical NI-DAQ hardware.

    If ``False`` and the NI-DAQmx backend is unavailable, ImControl still
    starts but NI-DAQ operations remain unavailable rather than silently
    switching to simulated acquisition.
    """

    detectionRateHz: Optional[float] = None
    """ Rate of the timer counter's pulse train the point detectors (APD, PMT)
    sample on, in Hz. Absent: 1 000 000 Hz, as it always was. Must be a whole
    multiple of ``scan.sampleRate``. """

    def getTimerCounterChannel(self):
        """ :meta private: """
        if isinstance(self.timerCounterChannel, int):
            return f'Dev1/ctr{self.timerCounterChannel}'  # for backwards compatibility
        else:
            return self.timerCounterChannel


@dataclass(frozen=True)
class PulseStreamerInfo:
    ipAddress: Optional[str] = None
    """ IP address of Pulse Streamer hardware. """


@dataclass(frozen=True)
class TeensyPulseInfo:
    """Config for a Teensy / Arduino pulse generator running the
    ImSwitch v4 firmware (with v3 fallback).

    See ``imswitch.imcontrol.model.managers.pulsegen.TeensyPulseManager``
    for the consumer.  Leave ``port`` as ``None`` to skip construction
    entirely; the manager will not be instantiated.  Provide a port and
    set ``useMockOnFailure=True`` to get an in-process mock when the
    real device is unavailable.
    """
    port: Optional[str] = None
    """ Serial port, e.g. ``COM7`` or ``/dev/ttyACM0``.  ``None`` =
    pulse generator disabled. """

    baud: int = 115200

    pinMap: Dict[str, int] = field(default_factory=dict)
    """ Optional name → channel mapping.  Not enforced by the manager;
    purely a convenience for scripts to refer to ``pinMap['laser488']``
    rather than hardcoded integers. """

    useMockOnFailure: bool = False
    """ Fall back to the in-process mock if the port can't be opened.
    Set False to make a missing device a hard failure. """

    mockNChannels: int = 16
    mockMinPulseUs: int = 1
    mockMaxSteps: int = 256
    """ Capabilities the mock advertises when the real device is
    unavailable.  Ignored when a real connection succeeds (firmware
    reports its own via ``*IDN?``). """


#: What a Time Tagger input carries (``TimeTaggerInputInfo.kind``).
TIME_TAGGER_INPUT_KINDS = ("detector", "laser_sync", "line_clock", "frame_clock", "marker")

#: The well-known roles, the kind of input each one is, and the legacy
#: ``TimeTaggerInfo`` fields that declare it: (channel, trigger level, dead
#: time, delay); ``None`` where the role has no such field. The frame clock
#: takes the line clock's dead time and delay (one DAQ driver, one bounce).
#: The order is the order consumers and docs list them in.
TIME_TAGGER_ROLES: Dict[str, Dict[str, Any]] = {
    "photons": dict(kind="detector", fields=(
        "photonsChannel", "photonsTriggerV", "photonsDeadtimePs", None)),
    "laser_sync": dict(kind="laser_sync", fields=(
        "laserSyncChannel", "laserSyncTriggerV", None, None)),
    "line_clock": dict(kind="line_clock", fields=(
        "lineClockChannel", "lineClockTriggerV", "lineClockDeadtimePs", "lineClockDelayPs")),
    "frame_clock": dict(kind="frame_clock", fields=(
        "frameClockChannel", "frameClockTriggerV", "lineClockDeadtimePs", "lineClockDelayPs")),
    "sted_pulse": dict(kind="marker", fields=(
        "stedPulseChannel", "stedPulseTriggerV", None, None)),
}

#: Input names that mean something else where an input is named.
_RESERVED_INPUT_NAMES = frozenset({"none", "auto", ""})


class TimeTaggerConfigError(ValueError):
    """The ``timeTagger`` block is ambiguous or inconsistent."""


@dataclass(frozen=True)
class TimeTaggerInputInfo:
    """One input of a Time Tagger card, in the block's ``inputs``."""

    channel: int
    """ The input number; negative selects the falling edge (a SPAD's NIM
    pulse: ``-1``). """

    kind: str = "detector"
    """ What the input carries: ``"detector"`` (photon pulses, one detector
    each), ``"laser_sync"`` (a TCSPC reference), ``"line_clock"`` /
    ``"frame_clock"`` (the scan's clocks, at most one each per card) or
    ``"marker"`` (any other pulse source: a STED-beam photodiode, a trigger
    out). """

    triggerV: float = 0.5
    """ Trigger threshold in volts; inputs are 50 ohm, range +/-2.5 V. The
    sign goes with the channel's edge. """

    deadtimePs: int = 0
    """ Dead time in picoseconds; ``0`` = the card's minimum. """

    delayPs: int = 0
    """ Input delay in picoseconds. On the line clock a positive value moves
    the pixel markers instead (see ``lineClockDelayPs``). """

    mockSample: Optional[str] = None
    """ Mock card only: what a detector input images (a ``mockSample``
    preset). ``None`` = the block's ``mockSample``, varied per detector
    input so two inputs never image the same thing. Ignored with a real
    card. """


@dataclass(frozen=True)
class ResolvedTimeTaggerInputs:
    """The card's inputs by name, in order, and which input plays each role."""

    inputs: Dict[str, TimeTaggerInputInfo]
    roles: Dict[str, str]
    """ Role -> input name, for the roles some input plays. """
    fromInputsBlock: bool
    """ Whether the block declared an ``inputs`` map (else: legacy fields). """

    def detectorInputs(self) -> List[str]:
        return [name for name, spec in self.inputs.items() if spec.kind == "detector"]

    def role(self, name: str) -> Optional[str]:
        """The role an input plays, if any."""
        for role, input_name in self.roles.items():
            if input_name == name:
                return role
        return None


@dataclass(frozen=True)
class TimeTaggerInfo:
    """One Swabian Time Tagger card, shared by every detector and script
    that uses it.

    The card's inputs are declared once, either in the ``inputs`` map (any
    number of named inputs, each with its kind) or, the older form, in the
    role fields below (one input per role). A negative channel number
    selects the falling edge of that input, the Swabian convention (a
    SPAD's NIM pulse is triggered on its falling edge, so ``-1``). Consumers
    name inputs, or the roles ``photons``, ``laser_sync``, ``line_clock``,
    ``frame_clock``, ``sted_pulse``, which resolve to inputs
    (:meth:`resolvedInputs`). Consumed by
    ``imswitch.imcontrol.model.managers.TimeTaggerManager``.
    """

    inputs: Dict[str, TimeTaggerInputInfo] = field(default_factory=dict)
    """ The card's inputs by name, e.g. ``{"apd_green": {"channel": -1,
    "triggerV": -0.25}, "apd_red": {"channel": -2, "triggerV": -0.25},
    "line_clock": {"channel": 3, "kind": "line_clock"}}``. Empty = the
    role fields below describe the card (the older form, unchanged).

    With an ``inputs`` map, it is the card: a role field left at its
    default is ignored (the role fields have defaults -- photons on 1, the
    sync on 2, the line clock on 3 -- that a saved setup file carries
    whether or not they are cabled); one set to another value adds that
    role's input, and is refused when the map already has the role (same
    name, or the only input of that kind) with other values. A role
    resolves to the input named like it, else to the only input of its
    kind (``photons``: the only ``detector`` input). Two inputs on one
    physical input, and more than one line or frame clock, are refused. """
    serial: Optional[str] = None
    """ Serial number of the card to open; ``None`` = the first card found. """

    simulation: bool = False
    """ Use the in-process mock instead of a card, whether or not the
    vendor library is installed. """

    useMockOnFailure: bool = False
    """ Fall back to the mock when the vendor library is missing or the card
    cannot be opened -- only honoured while ``nidaq.simulation`` is also
    true. On a rig a missing card stays a hard error that rolls the scan
    back, so a cabling fault is never silently imaged as zeros. (The
    default differs from ``TeensyPulseInfo`` on purpose.) """

    photonsChannel: int = 1
    """ Input carrying the single-photon detector pulses. """

    photonsTriggerV: float = 0.5
    """ Trigger threshold in volts for the photon input. Inputs are 50 ohm;
    trigger range is +/-2.5 V. """

    photonsDeadtimePs: int = 0
    """ Dead time applied to the photon input, in picoseconds; ``0`` = the
    card's minimum. Set it to the detector's own dead time to suppress
    ringing and double counts. """

    laserSyncChannel: Optional[int] = 2
    """ Input carrying the laser sync (the TCSPC reference); ``null`` = no
    sync cabled (a card used for photon counting only, with no
    time-resolved detector on it). """

    laserSyncTriggerV: float = 0.5
    """ Trigger threshold in volts for the laser sync input. """

    lineClockChannel: Optional[int] = 3
    """ Input carrying the scan's line clock (``scan.lineClockLine``);
    ``null`` = not cabled. """

    lineClockTriggerV: float = 0.5
    """ Trigger threshold in volts for the line clock input. An NI DO line
    drives about 1-1.5 V into the card's 50 ohm input, so stay well below
    that. """

    lineClockDelayPs: int = 0
    """ Delay applied to the line clock (and the frame clock) in picoseconds,
    to line the Time Tagger image up with the APD/PMT image. The NI-DAQ
    already plays its clocks the scan's phase delay (D2) later, following
    the beam, so this is what remains: positive for a clock still early,
    negative for a late one (a long cable). A value measured before the
    clocks followed the beam holds the galvo's lag: measure it again
    (tutorial 09). """

    lineClockDeadtimePs: int = 0
    """ Dead time on the line clock (and the frame clock) inputs, in
    picoseconds; ``0`` = the card's minimum. A DAQ line into the card's 50
    ohm input has a slow falling edge that bounces back through the
    threshold, and each bounce counts as another line start, which
    re-triggers the FLIM pixel pattern mid-line. A dead time longer than the
    clock pulse (10 DAQ samples, 100 us at 100 kS/s) and far below the line
    period swallows the bounces; tutorial 07 measures and suggests it. """

    frameClockChannel: Optional[int] = None
    """ Input carrying the scan's frame-start clock, if cabled; ``None`` =
    not cabled. """

    frameClockTriggerV: float = 0.5
    """ Trigger threshold in volts for the frame clock input. """

    stedPulseChannel: Optional[int] = None
    """ Input carrying a photodiode on the STED beam, if cabled, for the
    STED-to-excitation delay readout; ``None`` = not cabled. """

    stedPulseTriggerV: float = 0.5
    """ Trigger threshold in volts for the STED photodiode input. """

    pixelPatternOffsetPs: int = 10000
    """ Where the first pixel marker sits after each line-clock edge, in
    picoseconds. The scan designer raises the frame clock on the same DAQ
    sample as the first line edge, and two DAQ lines through two cables and
    two comparators arrive nanoseconds apart; the offset keeps the frame
    marker ahead of the first pixel marker whatever the skew. Far below
    any pixel dwell. A positive ``lineClockDelayPs`` is added to it. """

    filterSyncByPhotons: bool = False
    """ Enable the card's conditional filter so only the first laser sync
    after each photon is transmitted. Needed on a Time Tagger 20 or Ultra
    with a sync at tens of MHz. The TCSPC direction then reverses (start =
    photon, click = sync); the FLIM detector handles that. """

    mockSample: str = "beads_two_lifetimes"
    """ What the mock card images when ``simulation`` is on: one of
    ``"beads_two_lifetimes"`` (1.5 ns and 4.0 ns beads on a dim background),
    ``"uniform"`` (2.5 ns everywhere) or ``"gradient"`` (1 to 5 ns across
    the field). Ignored with a real card. """

    mockFaults: Dict[str, Any] = field(default_factory=dict)
    """ Faults the mock card reproduces, for the debugging tutorials:
    ``{"missing_line_clock": true}``, ``{"line_delay_ps": 1200}``,
    ``{"wrong_sync_polarity": true}``, ``{"dead_photons": true}``,
    ``{"laser_rep_rate_mhz": 40}``. Ignored with a real card. """

    def resolvedInputs(self) -> ResolvedTimeTaggerInputs:
        """The card's inputs by name and the input each role resolves to.

        Without an ``inputs`` map: one input per configured role field,
        named by its role, exactly what the role fields always meant. With
        one: the map, plus any role field set away from its default; see
        ``inputs``. Raises ``TimeTaggerConfigError`` with what to change
        for an ambiguous or inconsistent block.
        """
        declared = dict(self.inputs or {})
        legacy = self._legacyRoleInputs()
        if not declared:
            return ResolvedTimeTaggerInputs(
                inputs=legacy, roles={role: role for role in legacy}, fromInputsBlock=False)

        inputs: Dict[str, TimeTaggerInputInfo] = {}
        for name, spec in declared.items():
            inputs[str(name)] = _coerceInput(name, spec)
        _checkInputs(inputs)

        defaults = {f.name: f.default for f in dataclasses.fields(TimeTaggerInfo)
                    if f.default is not dataclasses.MISSING}
        roles = _rolesOf(inputs)
        for role, spec in TIME_TAGGER_ROLES.items():
            chField, trigField, deadField, delayField = spec["fields"]
            channelSet = getattr(self, chField) != defaults[chField]
            if not channelSet:
                # Only the channel adds a role; its other fields must then
                # be untouched, or they would be silently ignored. The
                # frame clock's dead time and delay are the line clock's
                # fields and are checked there.
                if role == "frame_clock":
                    continue
                stray = [name for name in (trigField, deadField, delayField)
                         if name is not None and getattr(self, name) != defaults[name]]
                if stray:
                    raise TimeTaggerConfigError(
                        f"timeTagger: {', '.join(stray)} {'is' if len(stray) == 1 else 'are'} "
                        f"set but {chField} is not, and the block declares its inputs in "
                        f"'inputs': move the value into the {role} input's "
                        f"{_INPUT_FIELD_OF[stray[0]]} there"
                    )
                continue
            legacyInput = legacy[role]
            existing = roles.get(role)
            if existing is not None:
                if inputs[existing] != legacyInput:
                    raise TimeTaggerConfigError(
                        f"timeTagger: the {role} role is declared twice, as {chField} = "
                        f"{getattr(self, chField)} and as inputs[{existing!r}] (channel "
                        f"{inputs[existing].channel}); keep one of them"
                    )
                continue
            if role in inputs:
                raise TimeTaggerConfigError(
                    f"timeTagger: {chField} adds an input named {role!r}, but 'inputs' "
                    f"already has one of that name with kind {inputs[role].kind!r}"
                )
            inputs[role] = legacyInput
            _checkInputs(inputs)
            roles = _rolesOf(inputs)
        return ResolvedTimeTaggerInputs(inputs=inputs, roles=roles, fromInputsBlock=True)

    def _legacyRoleInputs(self) -> Dict[str, TimeTaggerInputInfo]:
        out: Dict[str, TimeTaggerInputInfo] = {}
        for role, spec in TIME_TAGGER_ROLES.items():
            chField, trigField, deadField, delayField = spec["fields"]
            channel = getattr(self, chField)
            if channel is None:
                continue
            out[role] = TimeTaggerInputInfo(
                channel=int(channel),
                kind=spec["kind"],
                triggerV=float(getattr(self, trigField)),
                deadtimePs=int(getattr(self, deadField)) if deadField else 0,
                delayPs=int(getattr(self, delayField)) if delayField else 0,
            )
        return out


#: Legacy field -> the input field that replaces it.
_INPUT_FIELD_OF = {
    fieldName: inputField
    for spec in TIME_TAGGER_ROLES.values()
    for fieldName, inputField in zip(spec["fields"], ("channel", "triggerV", "deadtimePs", "delayPs"))
    if fieldName is not None
}


def _coerceInput(name, spec) -> TimeTaggerInputInfo:
    """An ``inputs`` entry as loaded (a dataclass, or a dict when the block
    was built by hand), checked field by field."""
    where = f"timeTagger.inputs[{name!r}]"
    if not isinstance(name, str) or name.strip().lower() in _RESERVED_INPUT_NAMES:
        raise TimeTaggerConfigError(
            f"{where}: an input needs a name other than "
            f"{', '.join(repr(n) for n in sorted(_RESERVED_INPUT_NAMES) if n)}")
    if isinstance(spec, dict):
        unknown = set(spec) - {f.name for f in dataclasses.fields(TimeTaggerInputInfo)}
        if unknown:
            raise TimeTaggerConfigError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        if "channel" not in spec:
            raise TimeTaggerConfigError(f"{where}: 'channel' is required")
        spec = TimeTaggerInputInfo(**spec)
    if not isinstance(spec, TimeTaggerInputInfo):
        raise TimeTaggerConfigError(f"{where}: expected an object with a 'channel'")
    try:
        channel = int(spec.channel)
    except (TypeError, ValueError):
        raise TimeTaggerConfigError(f"{where}: channel {spec.channel!r} is not a number") from None
    if channel == 0:
        raise TimeTaggerConfigError(
            f"{where}: inputs are numbered from 1 (negative = falling edge), not 0")
    if spec.kind not in TIME_TAGGER_INPUT_KINDS:
        raise TimeTaggerConfigError(
            f"{where}: kind {spec.kind!r} is not one of {', '.join(TIME_TAGGER_INPUT_KINDS)}")
    return TimeTaggerInputInfo(
        channel=channel, kind=str(spec.kind), triggerV=float(spec.triggerV),
        deadtimePs=int(spec.deadtimePs), delayPs=int(spec.delayPs),
        mockSample=spec.mockSample,
    )


def _checkInputs(inputs: Dict[str, TimeTaggerInputInfo]) -> None:
    byInput: Dict[int, str] = {}
    for name, spec in inputs.items():
        other = byInput.get(abs(spec.channel))
        if other is not None:
            raise TimeTaggerConfigError(
                f"timeTagger: inputs {other!r} and {name!r} are both on input "
                f"{abs(spec.channel)} (one physical input has one trigger level); "
                f"give each its own input")
        byInput[abs(spec.channel)] = name
    for kind in ("line_clock", "frame_clock"):
        named = [name for name, spec in inputs.items() if spec.kind == kind]
        if len(named) > 1:
            raise TimeTaggerConfigError(
                f"timeTagger: {', '.join(repr(n) for n in named)} are all {kind} inputs; "
                f"a card's scan has one {kind.replace('_', ' ')}")
    for role, spec in TIME_TAGGER_ROLES.items():
        if role in inputs and inputs[role].kind != spec["kind"]:
            raise TimeTaggerConfigError(
                f"timeTagger: the input named {role!r} has kind {inputs[role].kind!r}; an "
                f"input named after the {role} role must be a {spec['kind']!r} input "
                f"(or rename it)")


def _rolesOf(inputs: Dict[str, TimeTaggerInputInfo]) -> Dict[str, str]:
    """Role -> input: the input named like the role, else the only input of
    the role's kind. ``sted_pulse`` (a ``marker``) only by name: markers
    are many things."""
    roles: Dict[str, str] = {}
    for role, spec in TIME_TAGGER_ROLES.items():
        if role in inputs:
            roles[role] = role
            continue
        if role == "sted_pulse":
            continue
        ofKind = [name for name, s in inputs.items() if s.kind == spec["kind"]]
        if len(ofKind) == 1:
            roles[role] = ofKind[0]
    return roles


@dataclass(frozen=True)
class PyroServerInfo:
    name: Optional[str] = 'ImSwitchServer'
    host: Optional[str] = '127.0.0.1'
    port: Optional[int] = 54333
    active: Optional[bool] = False


@dataclass(frozen=True)
class TriggerScopeInfo:
    rs232device: str
    """ Name of the RS232 device key (in rs232devices) that connects to the
    TriggerScope board over serial. """


@dataclass(frozen=True)
class FlipMirrorInfo:
    _SETUP_SECTION: ClassVar[str] = 'flipMirrors'

    managerName: str
    """ Flip mirror manager class name. """

    serial: Optional[str] = None
    """ Serial number used by hardware managers to find the device
    (format 1: ``serial_number``). """

    invert: bool = False
    """ Whether logical states 0 and 1 are swapped from hardware states. """

    initialState: Optional[int] = None
    """ Optional state to move to at startup. ``None`` keeps the current state
    (format 1: ``initial_state``). """

    stateNames: Dict[str, str] = field(default_factory=dict)
    """ Optional display names for logical states 0 and 1 (format 1:
    ``state_names``). """

    managerProperties: Dict[str, Any] = field(default_factory=dict)
    """ Optional manager-specific properties. """

    def __post_init__(self):
        _upgradeEntryInPlace(self)


@dataclass(frozen=True, kw_only=True)
class InstrumentInfo(DeviceInfo):
    """ A measurement instrument: one physical device sampled as a whole
    (``docs/design/plans/transient-instruments-step-scans.md``). Usually
    ``transient``. """


@dataclass_json(undefined=Undefined.INCLUDE)
@dataclass
class SetupInfo:
    # default_factory seems to be required for the field to show up in autodocs for deriving classes

    detectors: Dict[str, DetectorInfo] = field(default_factory=dict)
    """ Detectors in this setup. This is a map from unique detector names to
    DetectorInfo objects. """

    disabledDevices: Dict[str, Dict[str, Dict[str, Any]]] = field(default_factory=dict)
    """ Device definitions parked by the configuration editor.

    The outer key is the normal setup section name (for example ``detectors``
    or ``positioners``), and the inner mapping keeps the original raw device
    dictionaries keyed by device name. Disabled entries intentionally do not
    appear in the active device mappings above/below, so runtime manager
    construction and controllers continue to see only enabled hardware.
    """

    lasers: Dict[str, LaserInfo] = field(default_factory=dict)
    """ Lasers in this setup. This is a map from unique laser names to
    LaserInfo objects. """

    positioners: Dict[str, PositionerInfo] = field(default_factory=dict)
    """ Positioners in this setup. This is a map from unique positioner names
    to DetectorInfo objects. """

    rs232devices: Dict[str, RS232Info] = field(default_factory=dict)
    """ RS232 connections in this setup. This is a map from unique RS232
    connection names to RS232Info objects. Some detector/laser/positioner
    managers will require a corresponding RS232 connection to be referenced in
    their properties.
    """

    slms: Dict[str, SLMsInfo] = field(default_factory=dict)
    """ SLM settings. Required to be defined to use SLM functionality. """

    focusLock: Optional[FocusLockInfo] = field(default_factory=lambda: None)
    """ Focus lock settings. Required to be defined to use focus lock
    functionality. """
    
    autofocus: Optional[AutofocusInfo] = field(default_factory=lambda: None)
    """ Autofocus settings. Required to be defined to use autofocus 
    functionality. """

    tiling: Optional[TilingInfo] = field(default_factory=lambda: None)
    """ Tiling scan settings. None = tiling disabled. """

    timelapse: Optional[TimelapseInfo] = field(default_factory=lambda: None)
    """ Timelapse widget defaults. None = built-in defaults; the widget works without it. """

    viewer: ViewerInfo = field(default_factory=ViewerInfo)
    """ Image viewer: which detectors have a live layer (see :class:`ViewerInfo`). """

    scan: Optional[ScanInfo] = field(default_factory=lambda: None)
    """ Scan settings. Required to be defined to use scan functionality. """

    rotators: Optional[Dict[str, RotatorInfo]] = field(default_factory=lambda: None)
    """ Standa motorized rotator mounts settings. Required to be defined to use rotator functionality. """

    flipMirrors: Optional[Dict[str, FlipMirrorInfo]] = field(default_factory=lambda: None)
    """ Motorized flip mirror settings. """

    instruments: Optional[Dict[str, InstrumentInfo]] = field(default_factory=lambda: None)
    """ Measurement instruments (power meters, polarimeters, ...). Usually
    ``transient``: declared here, connected only when needed. """

    calibrations: CalibrationsInfo = field(default_factory=CalibrationsInfo)
    """Named transform-calibration startup settings."""

    microscopeStand: Optional[MicroscopeStandInfo] = field(default_factory=lambda: None)
    """ Microscope stand settings. Required to be defined to use MotCorr widget. """

    etSTED: Optional[EtSTEDInfo] = field(default_factory=lambda: None)
    """ EtSTED stand settings. """

    nidaq: NidaqInfo = field(default_factory=NidaqInfo)
    """ NI-DAQ settings. """

    pulseStreamer: PulseStreamerInfo = field(default_factory=PulseStreamerInfo)
    """ Pulse Streamer settings. """

    teensyPulse: Optional[TeensyPulseInfo] = field(default_factory=lambda: None)
    """ Teensy / Arduino pulse generator settings.  ``None`` = no
    Teensy in this setup.  See :class:`TeensyPulseInfo`. """

    pulseGenerators: Dict[str, PulseGeneratorInfo] = field(default_factory=dict)
    """ Pulse generators by name, each resolved through the device-plugin
    registry (kind ``pulse_generator``): several in one setup, or a
    plugin's. A scan engine or laser names the one it drives in its
    ``managerProperties.pulseGenerator``. ``teensyPulse`` still builds the
    generator named ``pulseGeneratorManager``. """

    timeTagger: Optional[TimeTaggerInfo] = field(default_factory=lambda: None)
    """ Swabian Time Tagger settings. ``None`` = no card in this setup (a
    ``SwabianTimeTaggerManager`` detector then builds a private one from its
    own channel properties, with a deprecation warning). See
    :class:`TimeTaggerInfo`. """

    pyroServerInfo: PyroServerInfo = field(default_factory=PyroServerInfo)

    triggerScope: Optional[TriggerScopeInfo] = field(default_factory=lambda: None)
    """ TriggerScope DAQ board settings. Required to use TriggerScope hardware. """

    scanEngines: Dict[str, ScanEngineInfo] = field(default_factory=dict)
    """ Scan engines besides the NI-DAQ, by name: what runs a scan program
    (docs/design/plans/scan-engines-and-expert-scan.md). Empty: the NI-DAQ
    alone, built from ``nidaq``. ``scan.engine`` chooses the one a scan panel
    runs on. A channel two engines claim is a setup error. """

    shortcuts: Optional[Dict[str, Union[str, List[str], None]]] = field(default_factory=lambda: None)
    """ Keyboard shortcut configuration. Maps action IDs to key sequences.
    Each value can be a single string (e.g., "Ctrl+R"), a list of strings for
    multiple sequences, or null to explicitly disable a default binding. """

    smartMicroscopyModes: Optional[Dict[str, Dict[str, str]]] = field(
        default_factory=lambda: None
    )
    """ Smart microscopy mode-switching configuration for event-triggered
    workflows. Maps ``workflowName -> {role: setupModeName}``, where each role
    names an existing setup mode to apply for that runtime phase. Recognized
    roles are ``scouting``, ``event``, ``resume``, ``idle``, and ``validation``.
    ``None`` (the default) or an absent key means no smart-mode mapping is
    configured; setups without this section still parse. """

    smartMicroscopyModePolicies: Optional[Dict[str, str]] = field(
        default_factory=lambda: None
    )
    """ Per-workflow non-interactive hazard policy for smart microscopy mode
    switching. Maps ``workflowName -> policyName``, where ``policyName`` is one
    of ``allow``, ``warnOnly``, or ``blockOnHazard``. Workflows that are absent
    (or name an unknown policy) default to ``blockOnHazard`` -- the safest
    choice, blocking arming when a preflight finds hazards or missing role modes.
    ``None`` (the default) or an absent key means every workflow uses the
    ``blockOnHazard`` default; setups without this section still parse. """

    smartMicroscopyModeSwitchingEnabled: Optional[Dict[str, bool]] = field(
        default_factory=lambda: None
    )
    """ Per-workflow rollout flag for replacing legacy workflow-specific mode
    switching with ``SmartMicroscopyModeService``. Maps ``workflowName -> bool``.
    ``False`` or an absent workflow keeps the legacy path so labs can opt in and
    roll back without changing code. """

    setupFormat: Optional[int] = None
    """ The format the setup file is written in. A file that leaves it out is
    format 1 (ImSwitch2 0.4.0 and earlier) and is upgraded when it is loaded
    (``setup_migration``); after loading this is always the current format. """

    _catchAll: CatchAll = None

    def getDevice(self, deviceName):
        """ Returns the DeviceInfo for a specific device.

        :meta private:
        """
        return self.getAllDevices()[deviceName]

    def getTTLDevices(self):
        """ Returns DeviceInfo from all devices that have a digitalLine.

        :meta private:
        """
        devices = {}
        i = 0
        for deviceInfos in self.lasers, self.detectors:
            deviceInfosCopy = deviceInfos.copy()
            for item in list(deviceInfosCopy):
                if deviceInfosCopy[item].getDigitalLine() is None:
                    del deviceInfosCopy[item]
            devices.update(deviceInfosCopy)
            i += 1

        return devices

    def getDetectors(self):
        """ :meta private: """
        devices = {}
        for deviceInfos in self.detectors:
            devices.update(deviceInfos)

        return devices

    def getAllDevices(self):
        """ :meta private: """
        devices = {}
        for deviceInfos in self.lasers, self.detectors, self.positioners:
            devices.update(deviceInfos)

        return devices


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
