"""Setup file format versions, and the upgrade from older formats.

A setup file says which format it is written in with ``"setupFormat"``; a
file without it is format 1, the format of ImSwitch2 0.4.0 and earlier. The
program reads only the current format: an older file is upgraded in memory
each time it is loaded, before anything else reads it, and the file on disk
is left as it is. The Config Studio offers to save the upgraded file, keeping
the old one beside it, because an ImSwitch2 0.4.0 installed on the same
computer shares the setup folder and cannot read format 2.

Format 2 names each concept one way (see ``docs/setup-format.rst``). The
upgrade only renames and moves keys; it never changes a number, so a device
behaves exactly as it did.

The same upgrade runs for a single device entry when a ``DeviceInfo`` is made
(:func:`upgradeDeviceEntry`), so a setup put together in a script or a test
with the old names keeps working too. That path is silent; the file-level
upgrade (:func:`upgradeSetupData`) reports each change.

This module is Qt-free and imports no manager: it is used by the setup
loader, the Config Studio and the ``validate-setup`` command line alike.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

#: The format this version of ImSwitch2 reads and writes.
CURRENT_SETUP_FORMAT = 2

#: Top-level key that carries the format.
FORMAT_KEY = 'setupFormat'

#: The values of a device's ``simulate`` setting.
SIMULATE_OFF = 'off'
SIMULATE_ON_FAILURE = 'onFailure'
SIMULATE_ALWAYS = 'always'
SIMULATE_VALUES = (SIMULATE_OFF, SIMULATE_ON_FAILURE, SIMULATE_ALWAYS)

#: Setup sections whose values are devices (``{name: {managerName, ...}}``).
DEVICE_SECTIONS = (
    'detectors', 'lasers', 'positioners', 'rotators', 'slms',
    'instruments', 'flipMirrors', 'scanEngines', 'pulseGenerators',
    'rs232devices',
)

_SIMULATE_RANK = {SIMULATE_OFF: 0, SIMULATE_ON_FAILURE: 1, SIMULATE_ALWAYS: 2}


def normalizeSimulate(value) -> Optional[str]:
    """``value`` as one of :data:`SIMULATE_VALUES`, or None when it is none
    of them (``None`` itself, or a typo: the caller then uses the manager's
    default and says so). Case and the separators ``-``/``_`` are ignored, so
    ``"on_failure"`` and ``"Always"`` read as meant."""
    if not isinstance(value, str):
        return None
    folded = value.strip().replace('-', '').replace('_', '').replace(' ', '').lower()
    for known in SIMULATE_VALUES:
        if known.lower() == folded:
            return known
    return None


def simulationOf(deviceInfo, default: str = SIMULATE_OFF) -> str:
    """The ``simulate`` setting of a device: ``"off"``, ``"onFailure"`` or
    ``"always"``; ``default`` (the manager's own) when the setup leaves it
    out. Every manager reads its simulation choice through this."""
    value = normalizeSimulate(getattr(deviceInfo, 'simulate', None))
    return value if value is not None else default


@dataclass(frozen=True)
class SetupChange:
    """One change the upgrade made: where, what it was, what it is now."""
    path: Tuple[str, ...]
    old: str
    new: str

    def __str__(self):
        where = '.'.join(self.path)
        return f'{where}: {self.old} -> {self.new}' if where else f'{self.old} -> {self.new}'


# --------------------------------------------------------------------------
# Rules for one device entry
# --------------------------------------------------------------------------

#: A simulation rule reads (and removes) old keys from a copy of the
#: ``managerProperties`` and returns the ``simulate`` value they meant, or
#: None when they say nothing. It also returns a short description of what it
#: read, for the change report.
SimulationRule = Callable[[Dict[str, Any]], Tuple[Optional[str], List[str]]]


def flag(key: str, *, true: Optional[str], false: Optional[str] = None) -> SimulationRule:
    """A boolean property: ``true``/``false`` mean the given ``simulate``
    values (None: says nothing). Strings ``"true"``/``"false"`` are read as
    the setup loader reads them."""
    def rule(props):
        if key not in props:
            return None, []
        raw = props.pop(key)
        value = _asBool(raw)
        meaning = true if value else false
        return meaning, [f'{key}: {_show(raw)}']
    return rule


def prefix(key: str, marker: str, *, keep: str, caseSensitive: bool = True) -> SimulationRule:
    """A string property whose value starting with ``marker`` configured the
    mock (``"MOCK_COM15"``, ``"mock"``): that means ``"always"``. ``keep``
    says what is left of the value: ``"rest"`` (``"COM15"``; the key goes
    when nothing is left), ``"none"`` (the key goes) or ``"all"`` (the value
    stays as written, for a manager that also uses it as the mock's name)."""
    if keep not in ('rest', 'none', 'all'):
        raise ValueError(f'keep must be rest, none or all, not {keep!r}')

    def rule(props):
        raw = props.get(key)
        if not isinstance(raw, str):
            return None, []
        text = raw.strip()
        head = text[:len(marker)]
        if caseSensitive:
            matches = head == marker
        else:
            matches = head.lower() == marker.lower()
        if not matches:
            return None, []
        rest = text[len(marker):]
        if keep == 'none' or (keep == 'rest' and not rest):
            props.pop(key)
        elif keep == 'rest':
            props[key] = rest
        return SIMULATE_ALWAYS, [f'{key}: {_show(raw)}']
    return rule


@dataclass(frozen=True)
class DeviceRule:
    """How a manager's format 1 properties become format 2."""
    #: Old property name -> new property name (values copied unchanged).
    renames: Mapping[str, str] = field(default_factory=dict)
    #: Rules that together give the device's ``simulate`` value; the
    #: strongest one wins (``always`` over ``onFailure`` over ``off``).
    simulation: Tuple[SimulationRule, ...] = ()
    #: The ``simulate`` value of this manager when the setup leaves it out.
    #: Documentation for the editor and the converter; the manager passes the
    #: same value to :func:`simulationOf`.
    defaultSimulate: str = SIMULATE_OFF


#: One entry per manager whose format 1 properties differ from format 2.
#: A manager is listed here when -- and only when -- it reads the format 2
#: names; the key-rule test (``test_setup_key_rules.py``) checks both sides.
_MOCK_ON_FAILURE = flag('useMockOnFailure', true=SIMULATE_ON_FAILURE, false=SIMULATE_OFF)


def _onFailureOnly(**extra) -> DeviceRule:
    """A manager whose only format 1 switch was ``useMockOnFailure``."""
    return DeviceRule(simulation=(_MOCK_ON_FAILURE,), **extra)


def _mockPrefix(key, marker='MOCK_', keep='rest'):
    return prefix(key, marker, keep=keep)


def _mockIndex(key='cameraListIndex'):
    return prefix(key, 'mock', keep='none', caseSensitive=False)


_CAMERA = {'cameraListIndex': 'index'}

# Kept on purpose: ``conversionFactor`` (the same name on every analog positioner and
# read by ~30 scan/stage modules) and the Swabian time tagger's snake_case block (one
# consistent sub-format shared with the lifetime pipeline and tutorial scripts).
DEVICE_RULES: Dict[str, DeviceRule] = {
    # detectors
    'APDManager': DeviceRule(
        simulation=(flag('simulation_mode', true=SIMULATE_ALWAYS),),
        renames={'mock_photon_count_max': 'mockPhotonCountMax',
                 'mock_photon_count_mean': 'mockPhotonCountMean',
                 'mock_random_seed': 'mockRandomSeed'}),
    'AVManager': DeviceRule(simulation=(_MOCK_ON_FAILURE, _mockIndex()),
                            renames={**_CAMERA, 'avcam': 'cameraSettings'},
                            defaultSimulate=SIMULATE_ON_FAILURE),
    'HamamatsuManager': DeviceRule(
        simulation=(prefix('cameraListIndex', 'mock', keep='all', caseSensitive=False),),
        renames={**_CAMERA, 'cameraSerialNumber': 'serial', 'hamamatsu': 'cameraSettings'},
        defaultSimulate=SIMULATE_ON_FAILURE),
    'PMTManager': DeviceRule(
        simulation=(flag('simulation_mode', true=SIMULATE_ALWAYS),),
        renames={'mock_random_seed': 'mockRandomSeed', 'mock_voltage_max': 'mockVoltageMax',
                 'mock_voltage_mean': 'mockVoltageMean', 'mock_voltage_min': 'mockVoltageMin',
                 'mock_voltage_noise_std': 'mockVoltageNoiseStd', 'offset_v': 'offsetV'}),
    'PhotometricsManager': DeviceRule(simulation=(_MOCK_ON_FAILURE, _mockIndex()),
                                      renames={**_CAMERA, 'Photometrics': 'cameraSettings'},
                                      defaultSimulate=SIMULATE_ON_FAILURE),
    'PiCamManager': DeviceRule(simulation=(_MOCK_ON_FAILURE, _mockIndex('cameraHost')),
                               renames={'cameraHost': 'host', 'picam': 'cameraSettings'},
                               defaultSimulate=SIMULATE_ON_FAILURE),
    'TISManager': DeviceRule(simulation=(_mockIndex(),),
                             renames={**_CAMERA, 'tis': 'cameraSettings'},
                             defaultSimulate=SIMULATE_ON_FAILURE),
    'ThorCamTSIManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, _mockPrefix('cameraSerial', keep='all')),
        renames={'cameraSerial': 'serial', 'defaults': 'cameraSettings'},
        defaultSimulate=SIMULATE_ON_FAILURE),
    # lasers
    'AAAOTFLaserManager': _onFailureOnly(),
    'Cobolt0601LaserManager': _onFailureOnly(renames={'digitalPorts': 'ports'}),
    'CoboltLaserManager': _onFailureOnly(renames={'digitalPorts': 'ports'}),
    'Cobolt0601NewLaserManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, flag('simulation', true=SIMULATE_ALWAYS)),
        renames={'digitalPorts': 'ports'}),
    'CoolLEDLaserManager': _onFailureOnly(renames={'channel_index': 'channel'}),
    'ESP32LEDLaserManager': _onFailureOnly(renames={'channel_index': 'channel'}),
    'ESP32LEDMatrixManager': DeviceRule(renames={'n_leds': 'nLeds'}),
    'LantzLaserManager': _onFailureOnly(renames={'digitalPorts': 'ports'}),
    'MPBLaserManager': _onFailureOnly(),
    'PulseStreamerLaserManager': _onFailureOnly(),
    'PyMicroscopeLaserManager': _onFailureOnly(renames={'digitalPorts': 'port'}),
    # positioners
    'BSC203StageManager': DeviceRule(renames={'home': 'homeOnInit'}),
    'ESP32StageManager': DeviceRule(renames={'PHYS_FACTOR': 'physFactor', 'SPEED': 'speed'}),
    'GRBLStageManager': DeviceRule(renames={'PHYS_TO_GRBL_FAC': 'physToGrblFactor',
                                            'PHYS_TO_GRBL_FAC_Z': 'physToGrblFactorZ'}),
    'KDC101PositionerManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, _mockPrefix('port')),
        renames={'posConvFac': 'countsPerUnit', 'velConvFac': 'velocityCountsPerUnit',
                 'accConvFac': 'accelerationCountsPerUnit', 'unit': 'positionUnit'}),
    'KinesisStageManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, _mockPrefix('snr')),
        renames={'snr': 'serial', 'unitsPerUm': 'driverUnitsPerPositionUnit'}),
    'MHXYStageManager': _onFailureOnly(),
    'PIStageManager': _onFailureOnly(renames={'runtime_timeout_ms': 'runtimeTimeoutMs',
                                              'usb_description': 'usbDescription'}),
    'PiezoconceptZManager': _onFailureOnly(),
    'PiezoconceptZManager2': _onFailureOnly(renames={'range_um': 'rangeUm'}),
    'SQUIDStageManager': _onFailureOnly(),
    'SerialDacZManager': DeviceRule(renames={
        'clamp_voltage': 'clampVoltage', 'command_timeout': 'commandTimeoutS',
        'dac_command': 'dacCommand', 'initial_position': 'initialPosition',
        'max_voltage': 'maxVolt', 'min_voltage': 'minVolt', 'offset_voltage': 'offsetVolt',
        'safe_voltage_on_close': 'safeVoltOnClose', 'volts_per_um': 'voltsPerUm',
        'timeout': 'timeoutS'}),
    'SmarACTPositionerManager': DeviceRule(renames={'axis_lookup_table': 'axisLookupTable',
                                                    'holdTime': 'holdTimeMs'}),
    # rotators
    'ElliptecRotatorManager': DeviceRule(simulation=(_MOCK_ON_FAILURE, _mockPrefix('port'))),
    'KinesisRotatorManager': DeviceRule(simulation=(_MOCK_ON_FAILURE, _mockPrefix('snr')),
                                        renames={'snr': 'serial', 'unitsPerDegree': 'countsPerDeg'}),
    'StandaRotatorManager': _onFailureOnly(renames={'motorListIndex': 'index'}),
    # SLMs
    'HamamatsuSLMdviManager': DeviceRule(simulation=(flag('mockermode', true=SIMULATE_ALWAYS),)),
    'HamamatsuSLMusbManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, flag('mockermode', true=SIMULATE_ALWAYS)),
        renames={'dll_base_directory': 'dllBaseDirectory'}),
    # low-level serial managers (rs232devices)
    'ESP32Manager': DeviceRule(renames={'serialport': 'port'}),
    'GRBLManager': DeviceRule(renames={'is_home': 'homeOnInit'}),
    'SQUIDManager': DeviceRule(renames={'serialport': 'port'}),
    # stands, pulse generators, scan engines
    'LeicaDMIStandManager': _onFailureOnly(),
    'PulseStreamerManager': DeviceRule(renames={'ipAddress': 'host'}),
    'TeensyPulseManager': _onFailureOnly(renames={'baud': 'baudrate'}),
    'StepProtocolScanEngine': DeviceRule(
        simulation=(prefix('port', 'simulated', keep='none', caseSensitive=False),)),
}

#: Registered alias names of the managers above (``model/plugins/builtins.py``).
_RULE_ALIASES = {
    'builtin.teensy-pulse': 'TeensyPulseManager',
    'builtin.step-protocol-scan-engine': 'StepProtocolScanEngine',
    'LeicaDMIManager': 'LeicaDMIStandManager',
}


def ruleFor(managerName) -> Optional[DeviceRule]:
    """The format 1 rule of a manager, by its name or a registered alias."""
    name = str(managerName or '')
    return DEVICE_RULES.get(_RULE_ALIASES.get(name, name))


def upgradeDeviceEntry(entry: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
    """A device entry (``{"managerName": ..., "managerProperties": ...}``)
    in format 2, and the changes as ``(old, new)`` descriptions.

    Idempotent: a format 2 entry comes back unchanged. An explicit
    ``simulate`` already in the entry wins over anything old keys say, and
    the old keys are dropped either way, so the manager has one source."""
    out = dict(entry)
    rule = ruleFor(out.get('managerName'))
    if rule is None:
        return out, []
    rawProps = out.get('managerProperties')
    if rawProps is not None and not isinstance(rawProps, Mapping):
        return out, []  # not readable as properties: left for validation to report
    props = dict(rawProps or {})
    changes: List[Tuple[str, str]] = []

    meant = None
    read: List[str] = []
    for simulationRule in rule.simulation:
        value, seen = simulationRule(props)
        read.extend(seen)
        if value is not None and (meant is None or _SIMULATE_RANK[value] > _SIMULATE_RANK[meant]):
            meant = value
    if read:
        explicit = normalizeSimulate(out.get('simulate'))
        if explicit is None and meant is not None:
            out['simulate'] = meant
            changes.append((', '.join(f'managerProperties.{r}' for r in read), f'simulate: {meant}'))
        else:
            changes.append((', '.join(f'managerProperties.{r}' for r in read),
                            f'(removed; simulate: {explicit or rule.defaultSimulate})'))

    for old, new in rule.renames.items():
        if old in props:
            value = props.pop(old)
            if new not in props:
                props[new] = value
                changes.append((f'managerProperties.{old}', f'managerProperties.{new}'))
            else:
                changes.append((f'managerProperties.{old}', f'(removed; managerProperties.{new} is set)'))

    if 'managerProperties' in out or props:
        out['managerProperties'] = props
    return out, changes


# --------------------------------------------------------------------------
# Whole files
# --------------------------------------------------------------------------

def setupFormatOf(data: Mapping[str, Any]) -> int:
    """The format a parsed setup file is written in (1 when it does not say)."""
    value = data.get(FORMAT_KEY, 1) if isinstance(data, Mapping) else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 1
    return value


def upgradeSetupData(data: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[SetupChange]]:
    """A parsed setup file in the current format, and the changes made.

    ``data`` itself is not modified. A file already in the current format
    comes back as an equal copy with no changes; a file from a newer format
    is returned as it is (with no changes), and the loader warns."""
    out = copy.deepcopy(dict(data))
    fromFormat = setupFormatOf(out)
    if fromFormat >= CURRENT_SETUP_FORMAT:
        return out, []
    changes: List[SetupChange] = []
    for section in DEVICE_SECTIONS:
        devices = out.get(section)
        if not isinstance(devices, dict):
            continue
        for name, entry in list(devices.items()):
            if not isinstance(entry, dict):
                continue
            upgraded, entryChanges = upgradeDeviceEntry(entry)
            devices[name] = upgraded
            changes.extend(SetupChange((section, str(name)), old, new) for old, new in entryChanges)
    out[FORMAT_KEY] = CURRENT_SETUP_FORMAT
    return out, changes


# --------------------------------------------------------------------------

_TRUE_WORDS = frozenset({'true', 'yes', 'on', '1'})


def _asBool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_WORDS
    return bool(value)


def _show(value) -> str:
    return f'"{value}"' if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)
