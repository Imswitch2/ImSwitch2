"""Setup file format versions, and the upgrade from older formats.

A setup file says which format it is written in with ``"setupFormat"``; a
file without it is format 1, the format of ImSwitch2 0.4.0 and earlier. The
program reads only the current format: an older file is upgraded in memory
each time it is loaded, before anything else reads it, and the file on disk
is left as it is. The Config Studio offers to save the upgraded file, keeping
the old one beside it, because an ImSwitch2 0.4.0 installed on the same
computer shares the setup folder and cannot read format 2.

Format 2 names each concept one way (see ``docs/setup-format.rst``). The
upgrade renames and moves keys, drops keys nothing reads, and writes a value
in its proper type (``"false"`` as ``false``, a travel range ``100`` as
``[0, 100]``); it never changes what a setting means, so a device behaves
exactly as it did.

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

#: Setup sections that hold one device entry rather than a map of them.
SINGLE_DEVICE_SECTIONS = ('microscopeStand',)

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


#: Converts one value to its format 2 form; must return a value it would
#: leave as it is (the upgrade runs on every load, also on format 2 files).
ValueRule = Callable[[Any], Any]

#: Free-form step for what the declarative parts cannot say. It edits the
#: entry and its (copied) properties in place and returns ``(old, new)``
#: change descriptions; it must be idempotent.
EntryHook = Callable[[Dict[str, Any], Dict[str, Any]], List[Tuple[str, str]]]


@dataclass(frozen=True)
class DeviceRule:
    """How a manager's (or a section's) format 1 entry becomes format 2.

    Applied in this order: ``managerName``, ``simulation``, ``renames``,
    ``nested``, ``drops``, ``hooks``, ``values``, ``lifts``, ``topRenames``,
    ``topValues``. Every step is idempotent, and the order makes the whole
    rule idempotent: a hook's output still gets its value types."""
    #: Old property name -> new property name (values copied unchanged).
    renames: Mapping[str, str] = field(default_factory=dict)
    #: Rules that together give the device's ``simulate`` value; the
    #: strongest one wins (``always`` over ``onFailure`` over ``off``).
    simulation: Tuple[SimulationRule, ...] = ()
    #: The ``simulate`` value of this manager when the setup leaves it out.
    #: Documentation for the editor and the converter; the manager passes the
    #: same value to :func:`simulationOf`.
    defaultSimulate: str = SIMULATE_OFF
    #: Renames inside a property that is itself an object:
    #: ``{"cameraSettings": {"exposure_us": "exposureUs"}}``.
    nested: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Properties nothing reads: removed (and reported).
    drops: Tuple[str, ...] = ()
    #: Property (by its format 2 name) -> how its value is written in format 2.
    values: Mapping[str, ValueRule] = field(default_factory=dict)
    #: Property -> top-level key of the entry it belongs to. When both are
    #: set the top-level one wins (as the managers read it in format 1).
    lifts: Mapping[str, str] = field(default_factory=dict)
    #: Old top-level key -> new top-level key.
    topRenames: Mapping[str, str] = field(default_factory=dict)
    #: Top-level key -> how its value is written in format 2.
    topValues: Mapping[str, ValueRule] = field(default_factory=dict)
    #: Steps the fields above cannot express.
    hooks: Tuple[EntryHook, ...] = ()
    #: A retired manager name: entries naming it get this one instead.
    managerName: Optional[str] = None


# Value rules ---------------------------------------------------------------

def asBool(value):
    """``"true"``/``"false"`` (and yes/no, on/off, 1/0) as a boolean; other
    values as they are, for validation to report."""
    if isinstance(value, str) and value.strip().lower() in _TRUE_WORDS | _FALSE_WORDS:
        return value.strip().lower() in _TRUE_WORDS
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    return value


def asNumber(value):
    """A number written as a string (``"90"``) as the number."""
    if isinstance(value, str):
        text = value.strip()
        try:
            number = float(text)
        except ValueError:
            return value
        if number != number or number in (float('inf'), float('-inf')):
            return value
        return int(number) if number.is_integer() and '.' not in text and 'e' not in text.lower() else number
    return value


def asRange(value):
    """A travel range: a single number ``x`` means ``[0, x]``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [0, value]
    return value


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


def _hamamatsuMockIndex(out, props):
    """Format 1 wrote ``index: "mock"`` / ``"mock-512"`` to simulate a
    Hamamatsu camera; the upgrade turned that into ``simulate: "always"`` and
    this removes the sentinel value. The mock sensor was 2048 x 2048 for
    exactly ``"mock"`` (any case) and sized from ``cameraSettings`` for any
    other ``"mock..."`` value: the first becomes an explicit
    ``mockSensorSizePx``, the second needs nothing. Only when the device is
    simulated ``"always"`` (otherwise the value was a plain, wrong index)."""
    index = props.get('index')
    if not isinstance(index, str) or not index.strip().lower().startswith('mock'):
        return []
    if normalizeSimulate(out.get('simulate')) != SIMULATE_ALWAYS:
        return []
    props.pop('index')
    if index.strip().lower() == 'mock' and props.get('mockSensorSizePx') is None:
        props['mockSensorSizePx'] = [2048, 2048]
        return [(f'managerProperties.index: {_show(index)}', 'managerProperties.mockSensorSizePx: [2048, 2048]')]
    return [(f'managerProperties.index: {_show(index)}', '(removed; the mock sensor is sized from cameraSettings)')]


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
                            renames={**_CAMERA, 'avcam': 'cameraSettings',
                                     'mockSensorSize': 'mockSensorSizePx'},
                            defaultSimulate=SIMULATE_ON_FAILURE),
    'HamamatsuManager': DeviceRule(
        simulation=(prefix('cameraListIndex', 'mock', keep='all', caseSensitive=False),),
        renames={**_CAMERA, 'cameraSerialNumber': 'serial', 'hamamatsu': 'cameraSettings'},
        hooks=(_hamamatsuMockIndex,),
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
                               renames={'cameraHost': 'host', 'cameraPort': 'port',
                                        'picam': 'cameraSettings'},
                               defaultSimulate=SIMULATE_ON_FAILURE),
    'TISManager': DeviceRule(simulation=(_mockIndex(),),
                             renames={**_CAMERA, 'tis': 'cameraSettings'},
                             defaultSimulate=SIMULATE_ON_FAILURE),
    'ThorCamTSIManager': DeviceRule(
        simulation=(_MOCK_ON_FAILURE, _mockPrefix('cameraSerial', keep='all')),
        renames={'cameraSerial': 'serial', 'defaults': 'cameraSettings'},
        # ImSwitch's own block (not vendor driver names): camelCase with unit.
        nested={'cameraSettings': {'exposure_us': 'exposureUs', 'operation_mode': 'operationMode',
                                   'trigger_polarity': 'triggerPolarity',
                                   'frame_rate': 'frameRateHz'}},
        defaultSimulate=SIMULATE_ON_FAILURE),
    # lasers
    'AAAOTFLaserManager': _onFailureOnly(),
    # minVolt/maxVolt of a TriggerScope laser are NOT dead: TriggerScopeManager
    # reads them as the board's DAC range check (MinV/MaxV), so no rule here.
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
    'BSC203StageManager': DeviceRule(renames={'home': 'homeOnInit', 'travelRangeUm': 'rangeUm'},
                                     values={'rangeUm': asRange}),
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
    'PiezoconceptZManager2': _onFailureOnly(renames={'range_um': 'rangeUm'},
                                            values={'rangeUm': asRange}),
    'JenaPiezoZManager': DeviceRule(renames={'posRangeUm': 'rangeUm'}, values={'rangeUm': asRange}),
    'MockPositionerManager': DeviceRule(
        renames={'vel_max': 'maxVelocityUmPerUs', 'acc_max': 'maxAccelerationUmPerUs2',
                 'jerk_max': 'maxJerkUmPerUs3'}),
    'NidaqPositionerManager': DeviceRule(
        renames={'vel_max': 'maxVelocityUmPerUs', 'acc_max': 'maxAccelerationUmPerUs2',
                 'jerk_max': 'maxJerkUmPerUs3'}),
    'StepBoardPositionerManager': DeviceRule(
        renames={'vel_max': 'maxVelocityUmPerUs', 'acc_max': 'maxAccelerationUmPerUs2',
                 'jerk_max': 'maxJerkUmPerUs3'}),
    'TriggerScopePositionerManager': DeviceRule(
        renames={'vel_max': 'maxVelocityUmPerUs', 'acc_max': 'maxAccelerationUmPerUs2',
                 'jerk_max': 'maxJerkUmPerUs3'}),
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
    # rtscts/dsrdtr/xonxoff were never passed to the port, bytesize was read
    # and then discarded (interfaces/RS232Driver.py): the port always used the
    # driver defaults, so dropping them changes nothing.
    'RS232Manager': DeviceRule(
        renames={'send_termination': 'sendTermination', 'recv_termination': 'receiveTermination'},
        drops=('rtscts', 'dsrdtr', 'xonxoff', 'bytesize'),
        defaultSimulate=SIMULATE_ON_FAILURE),
    'ESP32Manager': DeviceRule(renames={'serialport': 'port'}),
    'GRBLManager': DeviceRule(renames={'is_home': 'homeOnInit'}),
    'SQUIDManager': DeviceRule(renames={'serialport': 'port'}),
    # stands, pulse generators, scan engines
    'LeicaDMIStandManager': _onFailureOnly(),
    'PulseStreamerManager': DeviceRule(renames={'ipAddress': 'host'}),
    'TeensyPulseManager': _onFailureOnly(renames={'baud': 'baudrate'}),
    'StepProtocolScanEngine': DeviceRule(
        simulation=(prefix('port', 'simulated', keep='none', caseSensitive=False),),
        nested={'simulatedBoard': {'gridNs': 'timingGridNs', 'ttlLines': 'digitalLineCount',
                                   'clockPpm': 'clockAccuracyPpm'}}),
}



def _displayTransformBlock(out, props):
    """The nested ``displayTransform: {rotation, flipX, flipY}`` spelling of
    the detector display orientation, as the three top-level keys."""
    block = props.get('displayTransform')
    if not isinstance(block, Mapping):
        return []
    props.pop('displayTransform')
    changes = []
    for old, alt, new in (('rotation', None, 'displayRotation'),
                          ('flipX', 'flip_x', 'displayFlipX'), ('flipY', 'flip_y', 'displayFlipY')):
        value = block.get(old, block.get(alt) if alt else None)
        if value is None:
            continue
        if out.get(new) is None:
            out[new] = value
            changes.append((f'managerProperties.displayTransform.{old}', new))
    return changes or [('managerProperties.displayTransform', '(removed; empty)')]


#: Rules every entry of a setup section shares, applied before the
#: manager's own rule.
SECTION_RULES: Dict[str, DeviceRule] = {
    # The display orientation is not a manager setting: every detector has
    # it, and only the image display reads it (``controller/display_transform``).
    'detectors': DeviceRule(
        hooks=(_displayTransformBlock,),
        lifts={'displayRotation': 'displayRotation', 'displayFlipX': 'displayFlipX',
               'displayFlipY': 'displayFlipY'},
        topValues={'displayRotation': asNumber, 'displayFlipX': asBool, 'displayFlipY': asBool}),
    # Flip mirrors read these top-level fields, falling back to managerProperties.
    'flipMirrors': DeviceRule(
        lifts={'serial_number': 'serial_number', 'initial_state': 'initial_state',
               'state_names': 'state_names', 'invert': 'invert'},
        topRenames={'serial_number': 'serial', 'initial_state': 'initialState',
                    'state_names': 'stateNames'},
        topValues={'invert': asBool, 'initialState': asNumber}),
}

#: Registered alias names of the managers above (``model/plugins/builtins.py``).
_RULE_ALIASES = {
    'builtin.teensy-pulse': 'TeensyPulseManager',
    'builtin.step-protocol-scan-engine': 'StepProtocolScanEngine',
    'LeicaDMIManager': 'LeicaDMIStandManager',
}


_ALIASES_FROM_REGISTRY: Optional[Dict[str, str]] = None


def _ruleAliases() -> Dict[str, str]:
    """:data:`_RULE_ALIASES` plus every alias the built-in managers register
    (``model/plugins/builtins.py``: ``hamamatsu.orca``, ``builtin.av``, ...)."""
    global _ALIASES_FROM_REGISTRY
    if _ALIASES_FROM_REGISTRY is None:
        aliases = dict(_RULE_ALIASES)
        try:
            from imswitch.imcontrol.model.plugins.builtins import BUILTIN_DEVICE_MANAGERS
        except Exception:  # pragma: no cover - the registry is part of the package
            BUILTIN_DEVICE_MANAGERS = []
        for contribution in BUILTIN_DEVICE_MANAGERS:
            for alias in contribution.manager_name_aliases:
                aliases.setdefault(alias, contribution.id)
        _ALIASES_FROM_REGISTRY = aliases
    return _ALIASES_FROM_REGISTRY


def ruleFor(managerName) -> Optional[DeviceRule]:
    """The format 1 rule of a manager, by its name or a registered alias."""
    name = str(managerName or '')
    return DEVICE_RULES.get(name) or DEVICE_RULES.get(_ruleAliases().get(name, name))


def upgradeDeviceEntry(entry: Mapping[str, Any], section: Optional[str] = None
                       ) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
    """A device entry (``{"managerName": ..., "managerProperties": ...}``)
    in format 2, and the changes as ``(old, new)`` descriptions.

    ``section`` (``"detectors"``, ...) adds the rule every entry of that
    section shares (:data:`SECTION_RULES`). Idempotent: a format 2 entry
    comes back unchanged. An explicit ``simulate`` already in the entry wins
    over anything old keys say, and the old keys are dropped either way, so
    the manager has one source."""
    out = dict(entry)
    rawProps = out.get('managerProperties')
    if rawProps is not None and not isinstance(rawProps, Mapping):
        return out, []  # not readable as properties: left for validation to report
    props = copy.deepcopy(dict(rawProps or {}))
    changes: List[Tuple[str, str]] = []

    managerRule = ruleFor(out.get('managerName'))
    if managerRule is not None and managerRule.managerName:
        changes.append((f'managerName: {out.get("managerName")}', f'managerName: {managerRule.managerName}'))
        out['managerName'] = managerRule.managerName
        renamedRule = ruleFor(managerRule.managerName)
        rules = [managerRule, renamedRule]
    else:
        rules = [managerRule]
    rules = [SECTION_RULES.get(section)] + rules
    for rule in rules:
        if rule is not None:
            changes.extend(_applyRule(rule, out, props))

    if 'managerProperties' in out or props:
        out['managerProperties'] = props
    return out, changes


def _applyRule(rule: DeviceRule, out: Dict[str, Any], props: Dict[str, Any]) -> List[Tuple[str, str]]:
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
        changes.extend(_rename(props, old, new, 'managerProperties.'))
    for key, renames in rule.nested.items():
        inner = props.get(key)
        if isinstance(inner, dict):
            for old, new in renames.items():
                changes.extend(_rename(inner, old, new, f'managerProperties.{key}.'))
    for key in rule.drops:
        if key in props:
            changes.append((f'managerProperties.{key}: {_show(props.pop(key))}', '(removed; nothing reads it)'))
    for hook in rule.hooks:
        changes.extend(hook(out, props))
    for key, convert in rule.values.items():
        if key in props:
            changes.extend(_convert(props, key, convert, 'managerProperties.'))
    for key, top in rule.lifts.items():
        if key in props:
            value = props.pop(key)
            if _unset(out.get(top)):
                out[top] = value
                changes.append((f'managerProperties.{key}', top))
            else:
                changes.append((f'managerProperties.{key}', f'(removed; {top} is set)'))
    for old, new in rule.topRenames.items():
        changes.extend(_rename(out, old, new, ''))
    for key, convert in rule.topValues.items():
        if key in out:
            changes.extend(_convert(out, key, convert, ''))
    return changes


def _rename(mapping: Dict[str, Any], old: str, new: str, where: str) -> List[Tuple[str, str]]:
    if old not in mapping:
        return []
    value = mapping.pop(old)
    if _unset(mapping.get(new)):
        mapping[new] = value
        return [(f'{where}{old}', f'{where}{new}')]
    return [(f'{where}{old}', f'(removed; {where}{new} is set)')]


def _unset(value) -> bool:
    """None, or an empty object/list: what a field's default leaves."""
    return value is None or (isinstance(value, (dict, list)) and not value)


def _convert(mapping: Dict[str, Any], key: str, convert: ValueRule, where: str) -> List[Tuple[str, str]]:
    before = mapping[key]
    after = convert(before)
    if after == before and type(after) is type(before):
        return []
    mapping[key] = after
    return [(f'{where}{key}: {_showJson(before)}', f'{where}{key}: {_showJson(after)}')]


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
    if fromFormat > CURRENT_SETUP_FORMAT:
        return out, []
    # Also run on a current-format file: every step is idempotent, and a file
    # saved by an earlier build of this format gets what was added since.
    changes: List[SetupChange] = []
    for hook in FILE_HOOKS:
        changes.extend(SetupChange((), old, new) for old, new in hook(out))
    for section in SINGLE_DEVICE_SECTIONS:
        entry = out.get(section)
        if isinstance(entry, dict) and 'managerName' in entry:
            out[section], entryChanges = upgradeDeviceEntry(entry, section)
            changes.extend(SetupChange((section,), old, new) for old, new in entryChanges)
    for section in DEVICE_SECTIONS:
        devices = out.get(section)
        if not isinstance(devices, dict):
            continue
        for name, entry in list(devices.items()):
            if not isinstance(entry, dict):
                continue
            upgraded, entryChanges = upgradeDeviceEntry(entry, section)
            devices[name] = upgraded
            changes.extend(SetupChange((section, str(name)), old, new) for old, new in entryChanges)
    if fromFormat < CURRENT_SETUP_FORMAT:
        out[FORMAT_KEY] = CURRENT_SETUP_FORMAT
    return out, changes


def _commentToDescription(data: Dict[str, Any]) -> List[Tuple[str, str]]:
    """``"__comment__"`` (shown nowhere) is the setup's ``"// description"``
    (shown in the setup picker); kept as is when the file has both."""
    if '__comment__' not in data or '// description' in data:
        return []
    items = list(data.items())
    data.clear()
    for key, value in items:
        data['// description' if key == '__comment__' else key] = value
    return [('__comment__', '// description')]


#: Steps on the whole file, before the device entries.
FILE_HOOKS: Tuple[Callable[[Dict[str, Any]], List[Tuple[str, str]]], ...] = (
    _commentToDescription,
)


# --------------------------------------------------------------------------

_TRUE_WORDS = frozenset({'true', 'yes', 'on', '1'})
_FALSE_WORDS = frozenset({'false', 'no', 'off', '0', ''})


def _asBool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_WORDS
    return bool(value)


def _showJson(value) -> str:
    import json
    return json.dumps(value)


def _show(value) -> str:
    return f'"{value}"' if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)
