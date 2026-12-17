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

import re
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
#: processor only changes pixels; a camera only unless the property looks like an output.
INERT_TYPES: Tuple[str, ...] = ('ImageProcessor', 'Camera')

#: A camera property that may drive something besides the sensor (trigger and strobe outputs,
#: sync, lights, lasers, shutters, fans, cooling, pumps).
_CAMERA_OUTPUT = re.compile(r'trigger|output|strobe|sync|light|led|laser|shutter|fan|cool|pump', re.IGNORECASE)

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
_GENERIC_WHY = 'only Core, ImageProcessor and (non-output) Camera settings are known to act on nothing'

CORE_LABEL = 'Core'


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


def device_libraries(text: str) -> Dict[str, Tuple[str, str]]:
    """``{label: (library, device name)}`` from the ``Device,<label>,<library>,<name>`` lines."""
    found: Dict[str, Tuple[str, str]] = {}
    for line in parse(text):
        if line.fields[0] == 'Device' and len(line.fields) == 4:
            found[line.fields[1]] = (line.fields[2], line.fields[3])
    return found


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
    for line in parse(text):
        fields = line.fields
        command = fields[0]
        if command == 'ConfigGroup' and len(fields) in (5, 6):
            group, preset, device, prop = fields[1:5]
            value = fields[5] if len(fields) == 6 else ''
            if (group.casefold() == STARTUP_GROUP.casefold() and preset.casefold() == STARTUP_PRESET.casefold()
                    and device != CORE_LABEL):
                found.append(StartupLine(line.number, 'Startup preset', device, prop, value, line.text))
        elif command == 'Property' and len(fields) in (3, 4):
            device, prop = fields[1], fields[2]
            value = fields[3] if len(fields) == 4 else ''
            if device == CORE_LABEL:
                if prop == 'Initialize':
                    initialised = value != '0'            # anything but a plain 0 may initialise
            elif initialised:
                found.append(StartupLine(line.number, 'post-init property', device, prop, value, line.text))
    return found


def startup_refusal(type_name: Optional[str], prop: str) -> Optional[str]:
    """Why a startup setting of ``prop`` on a device of ``type_name`` is not allowed by default, or ``None``.

    Deny by default: only an ``ImageProcessor`` and a ``Camera`` whose property does not look like
    a trigger / output / light / cooling control are let through.
    """
    if type_name is None:
        return _UNKNOWN_WHY
    if type_name == 'ImageProcessor':
        return None
    if type_name == 'Camera':
        if _CAMERA_OUTPUT.search(prop):
            return f'a Camera device, but {prop!r} looks like a trigger, output, light or cooling control'
        return None
    return f'a {type_name} device: {_WHY.get(type_name, _GENERIC_WHY)}'


def risky_lines(lines: Iterable[StartupLine], types: Mapping[str, Optional[str]]) -> List[Tuple[StartupLine, str]]:
    """``(line, reason)`` for the lines :func:`startup_refusal` does not let through.

    ``types`` maps a device label to its Micro-Manager type name (``'Stage'``, ``'State'`` ...), or
    ``None`` when it could not be determined. A label no ``Device`` line declares is unknown too:
    MMCore would refuse the line, but the safe reading is that it moves something.
    """
    risky: List[Tuple[StartupLine, str]] = []
    for line in lines:
        type_name = types.get(line.device)
        reason = startup_refusal(type_name, line.prop)
        if reason is not None:
            risky.append((line, f'{line.device!r}: {reason}' if type_name is None else f'{line.device!r} is {reason}'))
    return risky


def device_types(text: str, core) -> Dict[str, Optional[str]]:
    """Type name of every device the ``.cfg`` declares, read from the adapter libraries alone.

    ``core`` is a ``CMMCorePlus`` that knows the adapter search paths; nothing is loaded into it
    or initialised (``getAvailableDevices`` only opens the library). A device whose library or
    device name cannot be read maps to ``None``.
    """
    from pymmcore_plus import DeviceType

    by_library: Dict[str, Optional[Dict[str, str]]] = {}
    result: Dict[str, Optional[str]] = {}
    for label, (library, name) in device_libraries(text).items():
        if library not in by_library:
            try:
                names = list(core.getAvailableDevices(library))
                kinds = list(core.getAvailableDeviceTypes(library))
                by_library[library] = {
                    n: DeviceType(int(k)).name.removesuffix('Device') for n, k in zip(names, kinds)}
            except Exception:                                   # noqa: BLE001 - unreadable library: unknown type
                by_library[library] = None
        known = by_library[library]
        result[label] = None if known is None else known.get(name)
    return result


def refusal_message(config: str, risky: Sequence[Tuple[StartupLine, str]], hub_name: str) -> str:
    """The text of the refusal: which file, which lines, why, and the way out."""
    shown = '; '.join(f'{line} ({reason})' for line, reason in risky[:6])
    more = f' and {len(risky) - 6} more' if len(risky) > 6 else ''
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
