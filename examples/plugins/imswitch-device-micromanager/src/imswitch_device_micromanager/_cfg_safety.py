"""What a Micro-Manager ``.cfg`` does to the hardware the moment MMCore loads it.

``loadSystemConfiguration`` does more than declare devices. After the devices are
initialised it applies the configuration preset ``System`` / ``Startup`` (and any
``Property`` line that follows ``Property,Core,Initialize,1``), and it does so at
every start **and on every reconnect**. Such a preset can move a stage, open a
shutter, switch a light source or turn a filter wheel before any ImSwitch2 manager
has looked at the device, and before any range or "off" check of the bridge exists.

This module reads the file as text, before MMCore does, **the way MMCore's loader does**
(:func:`parse`: lines end at ``\\n``, are cut at CR and NUL, ``#`` only in column 1 starts a comment,
fields split on ``,`` with empty ones dropped), refuses any line it cannot place
(:func:`unreadable_lines`, fail closed), and says which lines act on a device that is not known to be
inert (:func:`risky_lines`, deny by default). :class:`~._core.MMCoreHost` then loads exactly the
bytes it checked. Qt-free and free of MMCore except for the one function that asks the adapter
libraries for a type.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

#: The preset MMCore applies by itself when a configuration is loaded.
STARTUP_GROUP = 'System'
STARTUP_PRESET = 'Startup'

#: Every command MMCore 12.5.1 accepts in a ``.cfg`` and the token counts (command included) it
#: accepts for it, read off the real core by loading files (``Equipment`` and ``ImageSynchro`` are
#: constants of MMCore that no token count makes it accept). A line MMCore would not take is not
#: guessed at: the file is refused (:func:`unreadable_lines`). ``Config`` is the older spelling of
#: ``ConfigGroup`` in name only: with five tokens MMCore takes it and defines nothing.
KNOWN_COMMANDS: Dict[str, Tuple[int, ...]] = {
    'Device': (4,), 'Label': (4,), 'Property': (3, 4), 'Delay': (3,), 'FocusDirection': (3,),
    'ConfigGroup': (2, 5, 6), 'Config': (5,), 'ConfigPixelSize': (5,), 'PixelSize_um': (3,),
    'PixelSizeAffine': (8,), 'PixelSizeAngle_dxdz': (3,), 'PixelSizeAngle_dydz': (3,),
    'PixelSizeOptimalZ_Um': (3,), 'Parent': (3,),
}

#: Device types whose startup settings are allowed without ``allowStartupMotion``: an image
#: processor only changes pixels; a camera only for :data:`CAMERA_ALLOWED_PROPERTIES`.
INERT_TYPES: Tuple[str, ...] = ('ImageProcessor', 'Camera')

#: The only ``Camera`` properties whose startup setting is let through without ``allowStartupMotion``: they
#: set what the sensor does with light, and cannot move anything or emit. Exact names (MMCore's are case
#: sensitive). Everything else on a camera (trigger and strobe outputs, sync, shutter or light
#: lines, a bare ``Mode``, vendor properties) is refused: camera outputs and triggers can drive light sources.
CAMERA_ALLOWED_PROPERTIES: Tuple[str, ...] = (
    'Exposure', 'Binning', 'PixelType', 'Gain', 'Offset', 'ReadoutMode', 'ReadoutTime', 'BitDepth')

#: Why a type is refused, for the message. Anything not named here gets the generic reason.
_WHY: Dict[str, str] = {
    'Stage': 'a stage would move',
    'XYStage': 'an XY stage would move',
    'Shutter': 'a shutter would open or close',
    'State': 'a filter wheel, turret or light path would turn',
    'SignalIO': 'an analog or digital output would change',
    'Galvo': 'a scanner would move',
    'SLM': 'a light modulator would change',
    'Generic': 'Micro-Manager laser and controller adapters are often Generic, so this may switch a light '
               'source or drive a device',
    'Hub': 'a hub may drive the devices behind it',
    'AutoFocus': 'an autofocus may move the focus stage',
    'PressurePump': 'a pump would run',
    'VolumetricPump': 'a pump would run',
}
_UNKNOWN_WHY = 'its type is unknown, so it is treated as one that moves'
_GENERIC_WHY = 'only Core, ImageProcessor and a few Camera sensor settings are known to act on nothing'

CORE_LABEL = 'Core'


#: MMCore 12.5.1 stops reading a ``.cfg`` at the first line of this many bytes or more (the bytes before
#: the ``\\n``, a trailing CR included), silently: everything after it is never executed. Measured on
#: the real core: 4099 bytes are read, 4100 are not (a CRLF line of 4099 text bytes is 4100 and is cut).
MMCORE_LINE_LIMIT = 4100


@dataclass(frozen=True)
class CfgLine:
    """One command line of a ``.cfg`` as MMCore tokenizes it."""

    number: int                      # 1-based line number
    fields: Tuple[str, ...]          # tokens, empty ones dropped, nothing trimmed
    text: str                        # the line as MMCore sees it (cut at CR / NUL)

    def __str__(self) -> str:
        return f'line {self.number}: {self.text}'


@dataclass(frozen=True)
class StartupLine:
    """One ``.cfg`` line that acts on a device when the file is loaded."""

    number: int            # 1-based line number in the file
    source: str            # 'Startup preset' or 'post-init property'
    device: str
    prop: str
    value: str
    text: str              # the line as MMCore sees it
    #: ``(library, device name)`` of the ``Device`` line in force for ``device`` at this line, or ``None``
    declared: Optional[Tuple[str, str]] = None

    def __str__(self) -> str:
        return f'line {self.number}: {self.text}'


def parse(text: str) -> List[CfgLine]:
    """The command lines of ``text`` exactly as MMCore's loader reads them.

    Lines end at ``\n``; a line is cut at its first ``\r`` or NUL; it is a comment only when its
    *first character* is ``#`` (a leading space is not a comment and inline ``#`` is not either);
    fields split on ``,`` with no quoting, no trimming, and **empty fields dropped** (so
    ``ConfigGroup,System,,Startup,...`` and a trailing comma are the same command as without them).
    A line of nothing but whitespace is blank: no command can be made of it.
    """
    lines: List[CfgLine] = []
    for number, raw in enumerate(text.split('\n'), start=1):
        for stop in ('\r', '\0'):
            raw = raw.split(stop, 1)[0]
        if raw[:1] == '#' or not raw.strip():
            continue
        fields = tuple(f for f in raw.split(',') if f)
        if fields:
            lines.append(CfgLine(number, fields, raw))
    return lines


def unreadable_lines(text: str) -> List[Tuple[CfgLine, str]]:
    """``(line, reason)`` for every line MMCore would not take as a known command with a fitting count.

    MMCore ignores some of these and fails on others; this reader cannot tell which a future
    MMCore does, so none is waved through.
    """
    bad: List[Tuple[CfgLine, str]] = []
    for line in parse(text):
        command, count = line.fields[0], len(line.fields)
        counts = KNOWN_COMMANDS.get(command)
        if counts is None:
            bad.append((line, f'{command!r} is not a command this reader knows'))
        elif count not in counts:
            bad.append((line, f'{command} takes {" or ".join(str(c) for c in counts)} fields, this line has {count}'))
    return bad


def long_lines(data: bytes) -> List[Tuple[int, int]]:
    """``(line number, byte length)`` of every line MMCore would stop reading at (:data:`MMCORE_LINE_LIMIT`).

    Comments and blank lines count: MMCore reads a line before it looks at what it is.
    """
    return [(number, len(raw)) for number, raw in enumerate(data.split(b'\n'), start=1)
            if len(raw) >= MMCORE_LINE_LIMIT]


def long_line_message(config: str, found: Sequence[Tuple[int, int]], hub_name: str) -> str:
    """The refusal for a file with a line MMCore would stop reading at."""
    shown = '; '.join(f'line {n} has {size} bytes' for n, size in found[:6])
    more = f' and {len(found) - 6} more' if len(found) > 6 else ''
    return (
        f'Micro-Manager configuration {config} refused: MMCore stops reading a .cfg silently at the first line of '
        f'{MMCORE_LINE_LIMIT} bytes or more, so every line after it would never run, while ImSwitch2 would '
        f'still have read them ({shown}{more}). Shorten or remove those lines.')


def structure_problems(text: str) -> List[Tuple[CfgLine, str]]:
    """``(line, reason)`` for lines that make the file mean something other than it reads.

    - a label declared by more than one ``Device`` line anywhere in the file (compared without regard to
      case): the declaration MMCore acts on is the one in force, and a checker cannot be sure which, and
    - ``Property,Core,Initialize,0`` after an ``Initialize`` that was not 0: that unloads every device and
      lets the file declare them again. No lab cfg needs it.
    """
    bad: List[Tuple[CfgLine, str]] = []
    declared: Dict[str, int] = {}
    initialised = False
    for line in parse(text):
        fields = line.fields
        if fields[0] == 'Device' and len(fields) == 4:
            key = fields[1].casefold()
            if key in declared:
                bad.append((line, f'{fields[1]!r} is already declared on line {declared[key]}'))
            else:
                declared[key] = line.number
        elif fields[0] == 'Property' and len(fields) in (3, 4) and fields[1] == CORE_LABEL and fields[2] == 'Initialize':
            value = fields[3] if len(fields) == 4 else ''
            if value == '0':
                if initialised:
                    bad.append((line, 'Initialize,0 after Initialize,1 unloads the devices and lets the file '
                                      'declare them again; no lab configuration needs that'))
            else:
                initialised = True
    return bad


def structure_message(config: str, bad: Sequence[Tuple[CfgLine, str]], hub_name: str) -> str:
    """The refusal for a file that re-declares a device label or unloads the devices."""
    shown = '; '.join(f'{line} ({reason})' for line, reason in bad[:6])
    more = f' and {len(bad) - 6} more' if len(bad) > 6 else ''
    return (
        f'Micro-Manager configuration {config} refused: the device a label means would depend on the line '
        f'MMCore is at, so ImSwitch2 cannot say what its startup settings act on: {shown}{more}. '
        f'Declare each label once and do not set Core Initialize to 0 after initialising.')


def device_libraries(text: str) -> Dict[str, Tuple[str, str]]:
    """``{label: (library, device name)}`` from the ``Device,<label>,<library>,<name>`` lines (first line wins)."""
    found: Dict[str, Tuple[str, str]] = {}
    for line in parse(text):
        if line.fields[0] == 'Device' and len(line.fields) == 4:
            found.setdefault(line.fields[1], (line.fields[2], line.fields[3]))
    return found


def _declarations_in_force(text: str) -> Dict[int, Dict[str, Tuple[str, str]]]:
    """For every command line number, the ``{label: (library, name)}`` in force when MMCore reaches it."""
    force: Dict[str, Tuple[str, str]] = {}
    initialised = False
    snapshots: Dict[int, Dict[str, Tuple[str, str]]] = {}
    for line in parse(text):
        fields = line.fields
        if fields[0] == 'Device' and len(fields) == 4:
            force[fields[1]] = (fields[2], fields[3])
        elif fields[0] == 'Property' and len(fields) in (3, 4) and fields[1] == CORE_LABEL and fields[2] == 'Initialize':
            value = fields[3] if len(fields) == 4 else ''
            if value == '0' and initialised:
                force = {}                                    # MMCore unloads everything
            elif value != '0':
                initialised = True
        snapshots[line.number] = dict(force)
    return snapshots


def startup_lines(text: str) -> List[StartupLine]:
    """Every line of ``text`` that sets a device property when MMCore loads the file.

    - the ``System`` / ``Startup`` preset (``ConfigGroup`` lines; group and preset are matched
      without regard to case, the safe direction), and
    - ``Property,<device>,<property>,<value>`` lines after ``Property,Core,Initialize,<anything but 0>``
      (the pre-init block only declares what the device is created with, it moves nothing).

    Lines on the pseudo-device ``Core`` are not returned: they pick roles (current camera,
    shutter, focus stage) and never drive a device by themselves.
    """
    found: List[StartupLine] = []
    initialised = False
    force = _declarations_in_force(text)
    for line in parse(text):
        fields = line.fields
        command = fields[0]
        if command == 'ConfigGroup' and len(fields) in (5, 6):
            group, preset, device, prop = fields[1:5]
            value = fields[5] if len(fields) == 6 else ''
            if (group.casefold() == STARTUP_GROUP.casefold() and preset.casefold() == STARTUP_PRESET.casefold()
                    and device != CORE_LABEL):
                found.append(StartupLine(line.number, 'Startup preset', device, prop, value, line.text,
                                         force[line.number].get(device)))
        elif command == 'Property' and len(fields) in (3, 4):
            device, prop = fields[1], fields[2]
            value = fields[3] if len(fields) == 4 else ''
            if device == CORE_LABEL:
                if prop == 'Initialize':
                    initialised = value != '0'            # anything but a plain 0 may initialise
            elif initialised:
                found.append(StartupLine(line.number, 'post-init property', device, prop, value, line.text,
                                         force[line.number].get(device)))
    return found


def startup_refusal(type_name: Optional[str], prop: str) -> Optional[str]:
    """Why a startup setting of ``prop`` on a device of ``type_name`` is not allowed by default, or ``None``.

    Deny by default: only an ``ImageProcessor`` and a ``Camera`` property of
    :data:`CAMERA_ALLOWED_PROPERTIES` are let through.
    """
    if type_name is None:
        return _UNKNOWN_WHY
    if type_name == 'ImageProcessor':
        return None
    if type_name == 'Camera':
        if prop in CAMERA_ALLOWED_PROPERTIES:
            return None
        return (f'a Camera device, but {prop!r} is not a plain sensor setting '
                f'({", ".join(CAMERA_ALLOWED_PROPERTIES)}): camera outputs and triggers can drive light sources')
    return f'a {type_name} device: {_WHY.get(type_name, _GENERIC_WHY)}'


def risky_lines(lines: Iterable[StartupLine], types: Mapping[str, Optional[str]],
                declared_types: Optional[Mapping[Tuple[str, str], Optional[str]]] = None
                ) -> List[Tuple[StartupLine, str]]:
    """``(line, reason)`` for the lines :func:`startup_refusal` does not let through.

    ``types`` maps a device label to its Micro-Manager type name (``'Stage'``, ``'State'`` ...), or
    ``None`` when it could not be determined. A label no ``Device`` line declares is unknown too:
    MMCore would refuse the line, but the safe reading is that it moves something. When
    ``declared_types`` (``{(library, name): type}``, :func:`declaration_types`) is given, a line is
    typed by the declaration in force at that line, not by the label alone.
    """
    risky: List[Tuple[StartupLine, str]] = []
    for line in lines:
        if declared_types is not None and line.declared is not None:
            type_name = declared_types.get(line.declared)
        else:
            type_name = types.get(line.device)
        reason = startup_refusal(type_name, line.prop)
        if reason is not None:
            risky.append((line, f'{line.device!r}: {reason}' if type_name is None else f'{line.device!r} is {reason}'))
    return risky


def declaration_types(pairs: Iterable[Tuple[str, str]], core) -> Dict[Tuple[str, str], Optional[str]]:
    """Type name of each ``(library, device name)``, read from the adapter libraries alone.

    ``core`` is a ``CMMCorePlus`` that knows the adapter search paths; nothing is loaded into it
    or initialised (``getAvailableDevices`` only opens the library). A device whose library or
    device name cannot be read maps to ``None``.
    """
    from pymmcore_plus import DeviceType

    by_library: Dict[str, Optional[Dict[str, str]]] = {}
    result: Dict[Tuple[str, str], Optional[str]] = {}
    for library, name in pairs:
        if library not in by_library:
            try:
                names = list(core.getAvailableDevices(library))
                kinds = list(core.getAvailableDeviceTypes(library))
                by_library[library] = {
                    n: DeviceType(int(k)).name.removesuffix('Device') for n, k in zip(names, kinds)}
            except Exception:                                   # noqa: BLE001 - unreadable library: unknown type
                by_library[library] = None
        known = by_library[library]
        result[(library, name)] = None if known is None else known.get(name)
    return result


def device_types(text: str, core) -> Dict[str, Optional[str]]:
    """Type name of every device the ``.cfg`` declares (the first ``Device`` line of a label), see :func:`declaration_types`."""
    libraries = device_libraries(text)
    known = declaration_types(libraries.values(), core)
    return {label: known[pair] for label, pair in libraries.items()}


def refusal_message(config: str, risky: Sequence[Tuple[StartupLine, str]], hub_name: str) -> str:
    """The text of the refusal: which file, which lines, why, and the way out."""
    shown = '; '.join(f'{line} ({reason})' for line, reason in risky[:6])
    more = (f' and {len(risky) - 6} more ({len(risky)} lines in all; the full list is in the ImSwitch2 log of '
            f'the Micro-Manager core {hub_name!r}, at ERROR level)') if len(risky) > 6 else ''
    return (
        f'Micro-Manager configuration {config} refused: it acts on hardware when MMCore loads it, at every '
        f'start and reconnect, before ImSwitch2 can bound or check anything: {shown}{more}. '
        f'Remove those lines from the .cfg, or, if the lab wants this, set managerProperties.allowStartupMotion '
        f'to true on the hub {hub_name!r} in rs232devices.')


def unreadable_message(config: str, bad: Sequence[Tuple[CfgLine, str]], hub_name: str) -> str:
    """The refusal for a file this reader cannot read as MMCore does (fail closed)."""
    shown = '; '.join(f'{line} ({reason})' for line, reason in bad[:6])
    more = f' and {len(bad) - 6} more' if len(bad) > 6 else ''
    return (
        f'Micro-Manager configuration {config} refused: ImSwitch2 cannot be sure what MMCore would do with '
        f'{len(bad)} line(s), and MMCore ignores some lines it does not know: {shown}{more}. '
        f'Fix or remove those lines in the .cfg (indented lines and comments that do not start in column 1 '
        f'count: a comment is a line whose first character is #).')
