import importlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields as dataclass_fields

from imswitch.imcommon.model import pythontools, initLogger
from ..errors import InvalidChildClassError


def validate_scan_info_contract(scanInfoDict: dict) -> bool:
    """Validate the shared ScanInfoContract dictionary invariants."""
    required = [
        "img_dims",
        "img_axes_phys",
        "pixel_sizes",
        "scan_samples",
        "scan_samples_total",
        "scan_samples_d2_period",
        "n_pixels_fast",
        "samples_per_pixel",
        "dwell_time",
        "scan_time_step",
        "n_linesteps",
    ]
    missing = [key for key in required if key not in scanInfoDict]
    if missing:
        raise ValueError(f"ScanInfoContract missing required field(s): {missing}")

    img_dims = list(scanInfoDict["img_dims"])
    img_axes_phys = list(scanInfoDict["img_axes_phys"])
    pixel_sizes = list(scanInfoDict["pixel_sizes"])
    scan_samples = list(scanInfoDict["scan_samples"])

    if not img_dims:
        raise ValueError("ScanInfoContract img_dims must contain at least one physical axis")

    if len(img_axes_phys) != len(img_dims):
        raise ValueError(
            "ScanInfoContract img_axes_phys length must match img_dims length"
        )

    if len(pixel_sizes) != len(img_dims):
        raise ValueError(
            "ScanInfoContract pixel_sizes length must match img_dims length"
        )

    expected_sample_levels = len(img_dims) + 1
    if len(scan_samples) != expected_sample_levels:
        raise ValueError(
            "ScanInfoContract scan_samples length must be len(img_dims) + 1 "
            f"({expected_sample_levels}), got {len(scan_samples)}"
        )

    if any(int(dim) <= 0 for dim in img_dims):
        raise ValueError("ScanInfoContract img_dims values must be positive")

    if any(int(samples) <= 0 for samples in scan_samples):
        raise ValueError("ScanInfoContract scan_samples values must be positive")

    if int(scanInfoDict["scan_samples_total"]) <= 0:
        raise ValueError("ScanInfoContract scan_samples_total must be positive")

    if int(scanInfoDict["scan_samples_d2_period"]) <= 0:
        raise ValueError("ScanInfoContract scan_samples_d2_period must be positive")

    if int(scanInfoDict["n_pixels_fast"]) != int(img_dims[0]):
        raise ValueError(
            "ScanInfoContract n_pixels_fast must match the first physical img_dim"
        )

    if int(scanInfoDict["samples_per_pixel"]) != int(scan_samples[0]):
        raise ValueError(
            "ScanInfoContract samples_per_pixel must match scan_samples[0]"
        )

    if float(scanInfoDict["dwell_time"]) <= 0:
        raise ValueError("ScanInfoContract dwell_time must be positive")

    if float(scanInfoDict["scan_time_step"]) <= 0:
        raise ValueError("ScanInfoContract scan_time_step must be positive")

    n_linesteps = int(scanInfoDict["n_linesteps"])
    if n_linesteps < 1:
        raise ValueError("ScanInfoContract n_linesteps must be >= 1")

    expected_axes_with_linesteps = img_axes_phys + (
        ["linestep"] if n_linesteps > 1 else []
    )
    axes_with_linesteps = list(
        scanInfoDict.get("img_axes_with_linesteps") or expected_axes_with_linesteps
    )
    if axes_with_linesteps != expected_axes_with_linesteps:
        raise ValueError(
            "ScanInfoContract img_axes_with_linesteps must equal physical axes "
            "plus a trailing linestep axis when n_linesteps > 1"
        )

    return True


def _fmt_scan_number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(value) < 5e-13:
        value = 0.0
    text = f'{value:.6g}'
    return '0' if text == '-0' else text


def _fmt_scan_signed_number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(value) < 5e-13:
        value = 0.0
    sign = '+' if value >= 0 else '-'
    return sign + _fmt_scan_number(abs(value))


def _scan_positioner_label(positionerName, positionerInfo):
    axes = list(getattr(positionerInfo, 'axes', None) or [])
    if axes:
        return f'{positionerName} ({axes[0]})'
    return str(positionerName)


def scan_voltage_range_refusal(setupInfo, positionerName, voltageRange):
    """Return an actionable voltage-range refusal for one scan waveform."""
    if positionerName in (None, 'None') or 'Mock' in str(positionerName):
        return ''
    try:
        positionerInfo = setupInfo.positioners[positionerName]
    except (AttributeError, KeyError, TypeError):
        return ''
    props = getattr(positionerInfo, 'managerProperties', None) or {}
    minVolt = props.get('minVolt')
    maxVolt = props.get('maxVolt')
    if minVolt is None and maxVolt is None:
        return ''
    try:
        requiredMin, requiredMax = [float(v) for v in voltageRange]
        minVolt = None if minVolt is None else float(minVolt)
        maxVolt = None if maxVolt is None else float(maxVolt)
    except (TypeError, ValueError):
        return ''

    belowMin = minVolt is not None and requiredMin < minVolt
    aboveMax = maxVolt is not None and requiredMax > maxVolt
    if not belowMin and not aboveMax:
        return ''

    label = _scan_positioner_label(positionerName, positionerInfo)
    rangeMinText = '-inf' if minVolt is None else _fmt_scan_number(minVolt)
    rangeMaxText = '+inf' if maxVolt is None else _fmt_scan_number(maxVolt)
    prefix = (
        'Signal voltages outside scanner range: '
        f'{label} scan would require '
        f'{_fmt_scan_number(requiredMin)}...{_fmt_scan_number(requiredMax)} V, '
        f'outside configured {rangeMinText}...{rangeMaxText} V range. '
    )

    if minVolt is not None and maxVolt is not None:
        requiredSpan = requiredMax - requiredMin
        allowedSpan = maxVolt - minVolt
        if requiredSpan > allowedSpan:
            return prefix + (
                f'The scan span is {_fmt_scan_number(requiredSpan)} V, wider '
                f'than the configured {_fmt_scan_number(allowedSpan)} V range; '
                'reduce the scan extent.'
            )

    if belowMin:
        shiftVolt = minVolt - requiredMin
    else:
        shiftVolt = maxVolt - requiredMax

    conversionFactor = props.get('conversionFactor', 1)
    try:
        shiftPosition = float(shiftVolt) * float(conversionFactor)
    except (TypeError, ValueError):
        shiftPosition = shiftVolt
    unit = props.get('positionUnit') or props.get('unit') or 'um'
    shiftText = _fmt_scan_signed_number(shiftPosition)
    direction = 'positive' if float(shiftPosition) >= 0 else 'negative'
    return prefix + (
        f'Move the positioner by at least {shiftText} {unit}, apply a '
        f'{direction} Center offset of at least {shiftText} {unit}, or reduce '
        'the scan extent.'
    )


class SignalDesigner(ABC):
    """Parent class for any type of SignalDesigner. Any child should define
    self._expected_parameters and its own make_signal method."""

    def __init__(self):
        self._logger = initLogger(self)

        self.lastSignal = None
        self.lastParameterDict = None
        self._expectedParameters = None

    @property
    def expectedParameters(self):
        if self._expectedParameters is None:
            raise ValueError('Value "%s" is not defined')
        else:
            return self._expectedParameters

    def isValidSignalDesigner(self):
        if self._expectedParameters is None:
            raise InvalidChildClassError('Child of SignalDesigner should define \
                                 "self.expected_parameters" in __init__.')
        else:
            return True

    def parameterCompatibility(self, parameterDict):
        """ Method to check the compatibility of parameter 'parameterDict'
        and the expected parameters of the object. """
        expected = set(self._expectedParameters)
        incoming = set([*parameterDict])

        return expected.issubset(incoming)

    @abstractmethod
    def make_signal(self, parameterDict, setupInfo):
        """ Method to be defined by child. Should return a dictionary with
        {'target': signal} pairs. """
        pass


class ScanDesigner(SignalDesigner, ABC):
    @abstractmethod
    def checkSignalComp(self, scanParameters, setupInfo, scanInfo):
        """ Check analog scanning signals so that they are inside the range of
        the acceptable scanner voltages."""
        pass

    def checkSignalLength(self, scanParameters, setupInfo):
        """ Check that the signal would not be too large (to be stored in
        the RAM and to be generated and run inside a reasonable time). """
        return True

    def signalLengthRefusal(self, scanParameters, setupInfo):
        """ Why the scan is too long to run, or ``''`` when it is not.

        Designers with a specific reason (a time cap, a sample limit)
        override this and derive ``checkSignalLength`` from it; the default
        keeps a designer that only answers yes/no working. """
        if self.checkSignalLength(scanParameters, setupInfo):
            return ''
        return ('Signal too long: try scanning a smaller ROI, faster, or with '
                'a larger pixel size.')

    def estimateScanTime(self, parameterDict, setupInfo):
        """ Seconds the scan ``make_signal`` would build takes, estimated
        without building it, or ``None`` when this designer cannot say.

        ``parameterDict`` is what ``make_signal`` receives. A designer that
        can estimate may raise ScanDesignRefusedError for a design it would
        refuse. """
        return None

    def signalCompatibilityRefusal(self, scanParameters, setupInfo, scanInfo):
        """Why the scan waveform cannot be emitted, or ``''`` when it can."""
        if self.checkSignalComp(scanParameters, setupInfo, scanInfo):
            return ''
        return ('Signal voltages outside scanner ranges: try scanning a '
                'smaller ROI or a slower scan.')

    @abstractmethod
    def make_signal(self, parameterDict, setupInfo):
        """ Method to be defined by child. Should return a dictionary with
        {'target': signal} pairs. """
        pass


class TTLCycleDesigner(SignalDesigner, ABC):
    @property
    @abstractmethod
    def timeUnits(self):
        pass

    @abstractmethod
    def make_signal(self, parameterDict, setupInfo, scanInfoDict=None):
        """ Method to be defined by child. Should return a dictionary with
        {'target': signal} pairs. """
        pass


#: Removed designers, and what to name instead. A setup that still names one
#: (the config editor's scan template defaulted to PointScanTTLCycleDesigner)
#: gets this instead of a ModuleNotFoundError.
_RETIRED_DESIGNERS = {
    'PointScanTTLCycleDesigner': (
        'it went with the PointScan panel. Use "AdvancedScanTTLCycleDesigner" '
        'with scanWidgetType "Advanced", or "BetaTTLCycleDesigner" with "Base"'
    ),
}


class SignalDesignerFactory:
    """Factory class for creating a SignalDesigner object. Factory checks
    that the new object is compatible with the parameters that will we
    be sent to its make_signal method."""

    def __new__(cls, designerName):
        if designerName in _RETIRED_DESIGNERS:
            raise ValueError(f'Signal designer "{designerName}" has been removed: '
                             f'{_RETIRED_DESIGNERS[designerName]}.')
        currentPackage = '.'.join(__name__.split('.')[:-1])
        package = importlib.import_module(pythontools.joinModulePath(currentPackage, designerName))
        signalDesigner = getattr(package, designerName)()

        if signalDesigner.isValidSignalDesigner():
            return signalDesigner


@dataclass
class ScanInfoContract:
    """Complete contract for scan information exchanged between scan designers,
    TTL cycle designers, and detector managers.

    All ScanDesigner subclasses MUST return ``contract.to_dict()`` so that
    every downstream consumer receives a consistent, complete dictionary
    without ad-hoc normalization layers.

    Conventions
    -----------
    - ``img_dims`` contains PHYSICAL scan dimensions only (no linestep).
    - ``n_linesteps`` is always a separate field.
    - ``img_axes_with_linesteps`` is auto-derived in __post_init__ and
      appends ``"linestep"`` when ``n_linesteps > 1``.
    - ``scan_samples`` indices correspond to physical axes, not linestep.
    """

    # --- Required: image geometry (physical axes only) ---
    img_dims: list                  # pixel counts per physical axis, e.g. [Nx, Ny] or [Nx, Ny, Nz]
    img_axes_phys: list             # axis labels, e.g. ["x", "y", "z"]
    pixel_sizes: list               # physical pixel size per axis (µm)

    # --- Required: sample counts ---
    scan_samples: list              # samples per axis level: [per_pixel, per_line, per_frame, ...]
    scan_samples_total: int         # total samples in entire scan signal
    scan_samples_d2_period: int     # samples per fast-axis period (line active + flyback)

    # --- Required: fast-axis helpers ---
    n_pixels_fast: int              # == img_dims[0]
    samples_per_pixel: int          # == scan_samples[0]

    # --- Required: timing ---
    dwell_time: float               # pixel dwell time (seconds)
    scan_time_step: float           # time per sample (seconds), i.e. 1 / sampleRate

    # --- Linestep ---
    n_linesteps: int = 1

    # --- Throw / padding (in scan samples) ---
    scan_throw_startzero: int = 0
    scan_throw_settling: int = 0
    scan_throw_startacc: int = 0
    scan_pads_initpos: list = field(default_factory=list)

    # --- Phase and smoothing ---
    phase_delay: int = 0
    smooth_axes: list = field(default_factory=lambda: [False, False, False])

    # --- Auto-derived (populated in __post_init__) ---
    img_axes_with_linesteps: list = field(default_factory=list)
    axis_names: list = field(default_factory=list)

    # --- Optional / informational ---
    minmaxes: list = field(default_factory=list)
    tot_scan_time_s: float = 0.0
    #: The dwell as requested, when the designer realized another
    #: (``dwell_time`` is the one that plays); None when they agree.
    dwell_requested_s: float = None
    #: The pause before every slice, in µs, as it plays, and what declared it
    #: (a slice positioner's settleTimeS, ...); None where the designer has
    #: no slice pause.
    slice_pause_us: float = None
    slice_pause_source: str = None

    # --- Beta-designer compatibility (BetaTTLCycleDesigner reads these) ---
    positions: list = field(default_factory=list)
    return_time: float = 0.0

    def __post_init__(self):
        if not self.img_axes_with_linesteps:
            self.img_axes_with_linesteps = list(self.img_axes_phys) + (
                ["linestep"] if self.n_linesteps > 1 else []
            )
        if not self.axis_names:
            self.axis_names = list(self.img_axes_phys)
        # Ensure smooth_axes covers all physical axes
        while len(self.smooth_axes) < len(self.img_dims):
            self.smooth_axes = list(self.smooth_axes) + [False]
        validate_scan_info_contract(self.to_dict())

    def to_dict(self) -> dict:
        """Convert to a plain dict for backward compatibility with all consumers."""
        result = {}
        for f in dataclass_fields(self):
            result[f.name] = getattr(self, f.name)
        return result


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
