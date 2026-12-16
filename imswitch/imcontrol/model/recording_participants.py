"""What took part in one recording, worked out from the shared attributes.

A recording used to carry a copy of the whole shared attribute table: every
laser (also the ones that were off), every detector (also the ones not in the
file), the scan panel's settings (also for a camera snap). This module states
the answer once, per file, as one JSON block:

- ``Participants:schema`` = :data:`PARTICIPANTS_SCHEMA`
- ``Participants:json``   = the block of :func:`select_participants`, as text

Rule: only the file's detector; a laser when it was enabled at the start of
the recording (also at zero power) or when the scan fires it; every
positioner with its start position, marked when the scan moves it. A laser
that is absent from the block did not take part. Where the attributes cannot
tell (a scan whose pulse scheme is not published per device), the block says
``null`` instead of guessing, and the laser stays listed.

One exception keeps a default scan from listing every laser of the rig. A
laser the scan gates is left out when it provably emitted nothing, that is
when all of these hold at the start of the recording:

- it is not enabled (``Enabled`` is false, not merely missing);
- it publishes ``ScanPowerControl == 'direct'`` (the key must be present in
  the snapshot: only the Advanced scan publishes it, and absent means unknown,
  so the laser stays listed);
- its ``ScanValue`` is the number 0 and its ``Value`` is the number 0 (the
  two powers a scan can apply, see below);
- it has no ``power_device`` and is not the power device of a fired gate.

Such a laser is named in ``scan.gated_without_power`` only: its gate line was
driven, but it emitted nothing, so it is not in ``scan.fired_devices`` ("fired"
means light). The exception applies where the scheme states the laser power
(Base and Advanced pulse schemes); for an Expert program, whose timeline can
set a laser's level itself, every laser its timeline drives stays listed.
Anything else stays listed:
``ao`` control, a laser without these keys (binary lasers), a value that is
not a number, a non-zero value, an enabled laser.

What power a scan used is stated by four fields of a laser's entry, not by
one: ``value`` is the Live setpoint and ``scan_value`` the Scan setpoint
(equal to ``value`` while ``scan_value_follows_live`` is true). Which of the
two the scan applies depends on the Laser panel's power mode, which is not
in the attributes: with separate Live and Scan powers it is ``scan_value``,
with coupled powers it is ``value``. ``scan_power_control`` says who sets
the power during the scan: ``direct`` (the setpoint) or ``ao`` (an analog
waveform per line step; then neither setpoint is the scan's power). A
binary laser and a gate whose power is held by a ``power_device`` publish
no ``scan_power_control``.

The block is additive: :func:`filter_recording_attrs` removes nothing unless
``keep_legacy`` is off (``recording.writeLegacyMetadata`` in the options
file), and even then never thins ``ScanStage:*`` / ``ScanTTL:*``.

Qt-free and pure: attributes in, a dict out. Values may arrive as Python
objects (the live table), numpy arrays or scalars (read back from HDF5) or
``__imswitch_json__:``-prefixed text (how HDF5 stores a dict); all are read.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

import numpy as np

from imswitch.imcommon.model.SharedAttributes import JSON_ATTR_PREFIX

_logger = logging.getLogger(__name__)

PARTICIPANTS_SCHEMA = 'imswitch.recording-participants/1'
PARTICIPANTS_CATEGORY = 'Participants'
PARTICIPANTS_JSON_KEY = f'{PARTICIPANTS_CATEGORY}:json'
PARTICIPANTS_SCHEMA_KEY = f'{PARTICIPANTS_CATEGORY}:schema'

#: ``RecMode`` member names whose recording is one hardware scan (the same
#: set as ``recording_metadata.SCAN_MODE_NAMES``; repeated here so this module
#: does not import the recorder).
SCAN_MODE_NAMES = frozenset({'ScanOnce', 'ScanLapse'})

#: Device state that is neither a laser, a detector nor a positioner but
#: shapes the light path: copied into ``state`` under its full key.
STATE_PREFIXES = ('SLM:', 'FocusLock:', 'SetupMode:')


@dataclass(frozen=True)
class RecordingContext:
    """What the caller knows about the file the attributes are for.

    ``rec_mode`` is a ``RecMode`` member name, ``'Snap'`` or ``None``.
    ``scan_took_part`` says whether a hardware scan drove this file (the
    shared table holds the scan panel's settings whether or not one ran).
    ``scan_lasers`` overrides the devices the scan fires; ``None`` derives
    them from the ``ScanTTL:*`` attributes. ``positioner_units`` maps a
    positioner name to the unit its manager declares; one that is not in it
    gets no ``unit``. ``power_devices`` maps a gate laser to the laser the
    setup declares as its ``powerDevice`` (:func:`laser_power_devices`).
    """

    detector: Optional[str] = None
    rec_mode: Optional[str] = None
    scan_took_part: bool = False
    scan_lasers: Optional[frozenset] = None
    keep_legacy: bool = True
    positioner_units: Optional[Mapping[str, str]] = None
    power_devices: Optional[Mapping[str, str]] = None


def laser_power_devices(setup_info: Any) -> Dict[str, str]:
    """``{gate: power device}`` for every laser of a setup that declares a
    ``powerDevice`` which is itself a configured laser (the pairing the
    Laser panel arms for a scan). Anything else gives no entry; never raises.
    """
    try:
        lasers = getattr(setup_info, 'lasers', None) or {}
        out = {}
        for name, info in lasers.items():
            device = getattr(info, 'powerDevice', None)
            if (isinstance(device, str) and device and device != name
                    and device in lasers):
                out[str(name)] = device
        return out
    except Exception:
        return {}


def keeps_legacy_metadata(options: Any) -> bool:
    """``recording.writeLegacyMetadata`` of an ``Options`` object; True when
    the options, the section or the field is missing."""
    recording = getattr(options, 'recording', None)
    return getattr(recording, 'writeLegacyMetadata', True) is not False


def scan_took_part(rec_mode: Optional[str], is_scan_driven: bool = False) -> bool:
    """Whether a hardware scan drove a file: its mode is a scan mode, or its
    detector only produces frames from a scan."""
    return str(rec_mode) in SCAN_MODE_NAMES or bool(is_scan_driven)


# ---------------------------------------------------------------------------
# Reading values
# ---------------------------------------------------------------------------

def _decode(value: Any) -> Any:
    """A stored attribute value as plain Python (lists, dicts, scalars)."""
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    if isinstance(value, str):
        if value.startswith(JSON_ATTR_PREFIX):
            try:
                return json.loads(value[len(JSON_ATTR_PREFIX):])
            except (TypeError, ValueError):
                return value
        return value
    if isinstance(value, np.ndarray):
        return _decode(value.tolist())
    if isinstance(value, np.generic):
        return _decode(value.item())
    if isinstance(value, Mapping):
        return {str(key): _decode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_decode(item) for item in value]
    return value


def _jsonable(value: Any) -> Any:
    value = _decode(value)
    if isinstance(value, float) and value != value:     # NaN is not JSON
        return None
    if value is None or isinstance(value, (bool, int, float, str, list, dict)):
        return value
    return str(value)


def _flat(attrs: Any) -> Dict[str, Any]:
    """Attributes keyed ``'Category:key'``; tuple keys (``SharedAttributes``)
    are joined."""
    if attrs is None:
        return {}
    items = attrs.items() if hasattr(attrs, 'items') else attrs
    flat = {}
    for key, value in items:
        if isinstance(key, tuple):
            key = ':'.join(str(part) for part in key)
        flat[str(key)] = value
    return flat


def _truth(value: Any) -> Optional[bool]:
    value = _decode(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('true', '1', 'on', 'yes'):
            return True
        if text in ('false', '0', 'off', 'no'):
            return False
    return None


def _names(value: Any) -> list:
    value = _decode(value)
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [str(key) for key in value]
    try:
        return [str(item) for item in value]
    except TypeError:
        return []


def _any_true(value: Any) -> bool:
    if isinstance(value, (list, tuple)):
        return any(_any_true(item) for item in value)
    return bool(_truth(value))


def _any_number(value: Any) -> bool:
    if isinstance(value, (list, tuple)):
        return any(_any_number(item) for item in value)
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------

def _line_steps_play_all_low(flat: Mapping[str, Any], name: str,
                             enable: Any) -> bool:
    """Whether every enabled line step of ``name`` is played all-low by
    ``AdvancedScanTTLCycleDesigner._build_one_line``.

    That method renders an enabled line step as follows: without
    ``advanced_mode`` all-high; with it, a step with no window (after the
    start and end lists are cut to the shorter one) all-high, and a window
    whose start or end is ``None`` is skipped. So a step is certainly
    all-low only in advanced mode with at least one window and every window
    holding a ``None``. Windows of numbers can also round to nothing, but
    that depends on the sample rate: they count as driven. Anything that
    does not have exactly the published per-step shape gives ``False``.
    """
    if _truth(flat.get('ScanTTL:advanced_mode')) is not True:
        return False
    starts = _decode(flat.get('ScanTTL:pulse_starts_s'))
    ends = _decode(flat.get('ScanTTL:pulse_ends_s'))
    if not isinstance(starts, dict) or not isinstance(ends, dict):
        return False
    starts, ends = starts.get(name), ends.get(name)
    if not (isinstance(enable, list) and isinstance(starts, list)
            and isinstance(ends, list)
            and len(enable) == len(starts) == len(ends)):
        return False
    for on, stepStarts, stepEnds in zip(enable, starts, ends):
        if _truth(on) is False:
            continue
        if _truth(on) is not True:
            return False
        if not isinstance(stepStarts, list) or not isinstance(stepEnds, list):
            return False
        windows = list(zip(stepStarts, stepEnds))
        if not windows:
            return False
        if not all(start is None or end is None for start, end in windows):
            return False
    return True


def _is_zero(value: Any) -> bool:
    value = _decode(value)
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == 0)


def _gated_without_power(values: Mapping[str, Any], enabled: Optional[bool]) -> bool:
    """Whether a laser the scan gates provably emitted nothing (the
    exception of the module docstring, without its pairing condition)."""
    return (enabled is False
            and _decode(values.get('ScanPowerControl')) == 'direct'
            and _is_zero(values.get('ScanValue'))
            and _is_zero(values.get('Value')))


def scan_fired_devices(attrs: Any) -> Optional[Tuple[str, ...]]:
    """The devices whose line the scan's pulse scheme drives, or ``None``
    when the attributes do not say.

    Three published schemes are understood (``ScanTTL:target_device`` names
    the candidates in the first two):

    - line steps (Advanced and its cloaks): a device is driven when
      ``ScanTTL:linestep_enable`` is on for any line step. Pulse windows are
      not required: the TTL designer plays an enabled line step with no
      window as "on for the whole line". The one shape it plays all-low is
      recognised (:func:`_line_steps_play_all_low`): a device whose every
      enabled line step is of that shape is not driven.
    - pulse lists (Base, TriggerScopeRaster): a device is driven when its
      ``ScanTTL:TTL_start`` entry holds a time.
    - a scan program (Expert): a device is driven when the timeline of
      ``ScanStage:scan_program`` holds a ``ttl``, ``level`` or ``offset``
      event for it.

    A scan that publishes none of them (the TriggerScope sequence scans, which
    publish ``MS-RESOLFT_Scan:*``) gives ``None``: unknown, not "nothing".
    """
    return _scan_driven(attrs)[0]


def _program_driven_devices(flat: Mapping[str, Any]) -> Optional[Tuple[str, ...]]:
    """The devices an Expert scan program drives: those with a ``ttl``,
    ``level`` or ``offset`` event in ``ScanStage:scan_program``'s timeline
    (``detector`` and ``marker`` events drive nothing). ``None`` when the
    attributes hold no readable program."""
    program = _decode(flat.get('ScanStage:scan_program'))
    timeline = program.get('timeline') if isinstance(program, dict) else None
    if not isinstance(timeline, list):
        return None
    devices = set()
    for event in timeline:
        event = _decode(event)
        if (isinstance(event, dict) and event.get('device') is not None
                and event.get('kind') in ('ttl', 'level', 'offset')):
            devices.add(str(event['device']))
    return tuple(sorted(devices))


def _scan_driven(attrs: Any) -> Tuple[Optional[Tuple[str, ...]], bool]:
    """``(devices the scan drives, whether the scheme states the laser power)``.

    The Base and Advanced schemes state it: their lasers run at the Live or
    Scan setpoint the attributes hold. An Expert program (its timeline) can
    set a laser's level itself, and the laser panel's ``ScanPowerControl`` is
    only a default there, so for it the power is not known from the setpoints.
    """
    flat = _flat(attrs)
    enable = _decode(flat.get('ScanTTL:linestep_enable'))
    starts = _decode(flat.get('ScanTTL:TTL_start'))
    if 'ScanTTL:target_device' in flat and (
            isinstance(enable, dict) or isinstance(starts, (dict, list))):
        targets = _names(flat['ScanTTL:target_device'])
        if isinstance(enable, dict):
            return tuple(name for name in targets
                         if _any_true(enable.get(name))
                         and not _line_steps_play_all_low(
                             flat, name, enable.get(name))), True
        if isinstance(starts, dict):
            return tuple(name for name in targets
                         if _any_number(starts.get(name))), True
        if len(starts) != len(targets):
            return None, False
        return tuple(name for name, entry in zip(targets, starts)
                     if _any_number(entry)), True
    program = _program_driven_devices(flat)
    if program is not None:
        return program, False
    return None, False


def scan_moved_positioners(attrs: Any) -> Optional[Tuple[str, ...]]:
    """The positioners the scan moves, or ``None`` when the attributes do not
    say. ``ScanStage:scan_axis_devices`` is the recorder's own statement; a
    scan that does not publish it is read from ``target_device`` with the
    axes of one step left out."""
    flat = _flat(attrs)
    if 'ScanStage:scan_axis_devices' in flat:
        return tuple(_names(flat['ScanStage:scan_axis_devices']))
    if 'ScanStage:target_device' not in flat:
        return None
    targets = _names(flat['ScanStage:target_device'])
    lengths = _decode(flat.get('ScanStage:axis_length'))
    steps = _decode(flat.get('ScanStage:axis_step_size'))
    if not isinstance(lengths, list) or not isinstance(steps, list):
        return None
    moved = []
    for index, name in enumerate(targets):
        if not name or name == 'None':
            continue
        try:
            if abs(float(lengths[index])) <= abs(float(steps[index])):
                continue
        except (IndexError, TypeError, ValueError):
            return None
        moved.append(name)
    return tuple(moved)


# ---------------------------------------------------------------------------
# The block
# ---------------------------------------------------------------------------

def _grouped(flat: Mapping[str, Any], category: str) -> Dict[str, Dict[str, Any]]:
    """``{device: {rest-of-key: value}}`` for ``Category:<device>:<rest>``."""
    grouped: Dict[str, Dict[str, Any]] = {}
    prefix = category + ':'
    for key, value in flat.items():
        if not key.startswith(prefix):
            continue
        name, _, rest = key[len(prefix):].partition(':')
        if name and rest:
            grouped.setdefault(name, {})[rest] = value
    return grouped


def select_participants(attrs: Any, ctx: RecordingContext) -> Dict[str, Any]:
    """The participants block of one file (see the module docstring).

    ``lasers[*].fired_by_scan`` is ``True``/``False`` when a scan took part
    and its pulse scheme is known, ``None`` when it is not known, and
    ``False`` when no scan took part.

    A laser takes part when it is enabled, when the scan fires it, when it
    is unknown whether the scan fires it, or when it is the power device of
    a laser the scan fires (``power_for`` names the gates; the gate's entry
    names it as ``power_device``). A laser the scan gates while it was off
    at zero Live and zero Scan power under direct control is left out and
    named in ``scan['gated_without_power']`` (module docstring).
    """
    flat = _flat(attrs)
    scanned = bool(ctx.scan_took_part)

    fired: Optional[Tuple[str, ...]] = None
    powerKnown = False
    moved: Optional[Tuple[str, ...]] = None
    if scanned:
        if ctx.scan_lasers is not None:
            fired, powerKnown = tuple(sorted(str(n) for n in ctx.scan_lasers)), True
        else:
            fired, powerKnown = _scan_driven(flat)
        moved = scan_moved_positioners(flat)

    # The light of a gated laser is carried by its power device: the gate
    # has the TTL line, the power device is switched on for the scan.
    powerDevices = {str(gate): str(device)
                    for gate, device in (ctx.power_devices or {}).items()}
    powerFor: Dict[str, list] = {}
    for gate in (fired or ()):
        device = powerDevices.get(gate)
        if device is not None:
            powerFor.setdefault(device, []).append(gate)

    lasers = []
    withoutPower = []
    for name, values in _grouped(flat, 'Laser').items():
        if 'Enabled' not in values and 'Value' not in values:
            continue
        enabled = _truth(values.get('Enabled'))
        if not scanned:
            firedByScan: Optional[bool] = False
        elif fired is None:
            firedByScan = None
        else:
            firedByScan = name in fired
        if not (enabled or firedByScan is None or firedByScan
                or name in powerFor):
            continue
        if (firedByScan is True and powerKnown and name not in powerFor
                and name not in powerDevices
                and _gated_without_power(values, enabled)):
            withoutPower.append(name)
            continue
        entry = {
            'name': name,
            'enabled': enabled,
            'fired_by_scan': firedByScan,
            'value': _jsonable(values.get('Value')),
        }
        if name in powerDevices:
            entry['power_device'] = powerDevices[name]
        if name in powerFor:
            entry['power_for'] = list(powerFor[name])
        if 'ScanValue' in values:
            entry['scan_value'] = _jsonable(values['ScanValue'])
        if 'ScanPowerControl' in values:
            entry['scan_power_control'] = _jsonable(values['ScanPowerControl'])
        if 'ScanValueFollowsLive' in values:
            follows = _truth(values['ScanValueFollowsLive'])
            entry['scan_value_follows_live'] = (
                follows if follows is not None
                else _jsonable(values['ScanValueFollowsLive']))
        if 'Units' in values:
            entry['units'] = _jsonable(values['Units'])
        lasers.append(entry)

    units = ctx.positioner_units or {}
    positioners = []
    for name, values in _grouped(flat, 'Positioner').items():
        for rest, value in values.items():
            axis, _, attr = rest.partition(':')
            if attr != 'Position':
                continue
            entry = {
                'name': name,
                'axis': axis,
                'position': _jsonable(value),
                'scanned': (False if not scanned
                            else None if moved is None else name in moved),
            }
            if units.get(name):
                entry['unit'] = str(units[name])
            positioners.append(entry)

    scan: Dict[str, Any] = {'took_part': scanned}
    if scanned:
        # "Fired" means light: a gate line that was driven for a laser that
        # was off at zero power is named under gated_without_power instead.
        scan['fired_devices'] = (None if fired is None else
                                 [name for name in fired if name not in withoutPower])
        scan['gated_without_power'] = withoutPower
        scan['scanned_positioners'] = None if moved is None else list(moved)

    block: Dict[str, Any] = {
        'schema': PARTICIPANTS_SCHEMA,
        'detector': ctx.detector,
        'rec_mode': ctx.rec_mode,
        'lasers': lasers,
        'positioners': positioners,
        'scan': scan,
        'state': {key: _jsonable(value) for key, value in flat.items()
                  if key.startswith(STATE_PREFIXES)},
    }
    return block


def encode_participants(block: Mapping[str, Any]) -> str:
    """The block as the text ``Participants:json`` holds. Plain JSON text is
    what all three storers keep unchanged: an HDF5 string attribute, a Zarr
    string attribute, a TIFF MapAnnotation value."""
    return json.dumps(block, ensure_ascii=False, separators=(',', ':'),
                      default=str)


def decode_participants(attrs: Any) -> Optional[Dict[str, Any]]:
    """The participants block of a file's attributes, or ``None`` when the
    file has none or it is of another schema.

    ``attrs`` is what a reader has: a flat ``'Category:key'`` dict, a
    ``SharedAttributes`` (tuple keys, as ``fromHDF5File`` / ``fromZarrStore``
    return), or a nested ``{'Participants': {'json': ...}}`` dict. The value
    may be JSON text, ``__imswitch_json__:``-prefixed text, bytes or an
    already decoded dict.
    """
    if attrs is None:
        return None
    nested = None
    if isinstance(attrs, Mapping):
        nested = attrs.get(PARTICIPANTS_CATEGORY)
    try:
        flat = _flat(attrs)
    except (TypeError, ValueError):
        return None
    value = flat.get(PARTICIPANTS_JSON_KEY)
    if value is None and isinstance(nested, Mapping):
        value = nested.get('json')
    value = _decode(value)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, dict):
        return None
    if value.get('schema') != PARTICIPANTS_SCHEMA:
        return None
    return value


def filter_recording_attrs(attrs: Any, ctx: RecordingContext) -> Dict[str, Any]:
    """The attributes one file is written with: ``attrs`` plus the
    participants block.

    With ``ctx.keep_legacy`` (the default) nothing is removed. Without it
    three kinds of key go: ``Detector:<name>:*`` of other detectors,
    ``Laser:<name>:*`` of lasers that did not take part, and ``Rec:*`` whose
    value is the text ``'null'``. Everything else stays as it is, in
    particular every ``ScanStage:*`` / ``ScanTTL:*`` key with its full device
    lists (replay and the processing side index into them).

    Never raises: a block that cannot be built costs the file its block, not
    the recording.
    """
    out = _flat(attrs)
    try:
        block = select_participants(out, ctx)
        encoded = encode_participants(block)
    except Exception:
        _logger.warning('Could not work out the recording participants; '
                        'the file is written without the block.', exc_info=True)
        return out
    out[PARTICIPANTS_SCHEMA_KEY] = PARTICIPANTS_SCHEMA
    out[PARTICIPANTS_JSON_KEY] = encoded
    if ctx.keep_legacy:
        return out

    lasers = {entry['name'] for entry in block['lasers']}
    for key in list(out):
        category, _, rest = key.partition(':')
        name = rest.partition(':')[0]
        if category == 'Detector':
            drop = ctx.detector is not None and name != ctx.detector
        elif category == 'Laser':
            drop = name not in lasers
        elif category == 'Rec':
            value = out[key]
            if isinstance(value, bytes):
                value = value.decode('utf-8', 'replace')
            drop = isinstance(value, str) and value == 'null'
        else:
            drop = False
        if drop:
            del out[key]
    return out


def recording_attrs_for(shared_attrs: Any, detector: Optional[str], *,
                        rec_mode: Optional[str] = None,
                        is_scan_driven: bool = False,
                        scan_ran: Optional[bool] = None,
                        options: Any = None,
                        positioner_units: Optional[Mapping[str, str]] = None,
                        power_devices: Optional[Mapping[str, str]] = None,
                        extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """What every place that writes a file calls: the shared attributes
    (``extra`` merged on top, as the callers did before) with the block for
    ``detector``. ``scan_ran`` states outright whether a scan drove the file;
    left ``None`` it follows from ``rec_mode`` and ``is_scan_driven``.
    ``power_devices`` is :func:`laser_power_devices` of the setup."""
    merged = _flat(shared_attrs)
    if extra:
        merged.update(_flat(extra))
    ctx = RecordingContext(
        detector=detector,
        rec_mode=None if rec_mode is None else str(rec_mode),
        scan_took_part=(scan_took_part(rec_mode, is_scan_driven)
                        if scan_ran is None else bool(scan_ran)),
        keep_legacy=keeps_legacy_metadata(options),
        positioner_units=positioner_units,
        power_devices=power_devices,
    )
    return filter_recording_attrs(merged, ctx)


__all__ = [
    'PARTICIPANTS_SCHEMA', 'PARTICIPANTS_JSON_KEY', 'PARTICIPANTS_SCHEMA_KEY',
    'RecordingContext', 'scan_fired_devices', 'scan_moved_positioners',
    'select_participants', 'filter_recording_attrs', 'recording_attrs_for',
    'encode_participants', 'decode_participants', 'keeps_legacy_metadata',
    'scan_took_part', 'laser_power_devices',
]
