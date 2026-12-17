"""What a Micro-Manager ``.cfg`` does to the hardware the moment MMCore loads it.

``loadSystemConfiguration`` does more than declare devices. After the devices are
initialised it applies the configuration preset ``System`` / ``Startup`` (and any
``Property`` line that follows ``Property,Core,Initialize,1``), and it does so at
every start **and on every reconnect**. Such a preset can move a stage, open a
shutter, switch a light source or turn a filter wheel before any ImSwitch2 manager
has looked at the device, and before any range or "off" check of the bridge exists.

This module reads the file as text, before MMCore does, and says which lines would
act on a device whose type moves or emits. :class:`~._core.MMCoreHost` refuses to load
such a file unless the setup says ``allowStartupMotion: true``. Qt-free and free of
MMCore except for the one function that asks the adapter libraries for a type.

The grammar is MMCore's: one command per line, fields split on ``,`` with no quoting,
``#`` starts a comment. ``ConfigGroup,<group>,<preset>,<device>,<property>,<value>`` is
the current form of a preset line; ``Config,...`` is the older spelling of the same
command and is read the same way.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

#: The preset MMCore applies by itself when a configuration is loaded.
STARTUP_GROUP = 'System'
STARTUP_PRESET = 'Startup'

#: Commands that carry a ``group,preset,device,property[,value]`` setting.
_PRESET_COMMANDS = ('ConfigGroup', 'Config')

#: ``pymmcore_plus.DeviceType`` member names (without ``Device``) whose properties can move
#: something or emit light. A line touching one of these is a startup action.
#: Stage / XYStage: motion. Shutter: lets light through. State: filter wheels, turrets, light
#: paths. SignalIO, Galvo, SLM: analog / TTL outputs, scanners and light modulators, which a
#: setup may wire to a light source.
RISKY_TYPES: Tuple[str, ...] = ('Stage', 'XYStage', 'Shutter', 'State', 'SignalIO', 'Galvo', 'SLM')

#: Why each type matters, for the refusal message.
_WHY: Dict[str, str] = {
    'Stage': 'a stage would move',
    'XYStage': 'an XY stage would move',
    'Shutter': 'a shutter would open or close',
    'State': 'a filter wheel, turret or light path would turn',
    'SignalIO': 'an analog or digital output would change',
    'Galvo': 'a scanner would move',
    'SLM': 'a light modulator would change',
}
_UNKNOWN_WHY = 'its type is unknown, so it is treated as one that moves'

CORE_LABEL = 'Core'


@dataclass(frozen=True)
class StartupLine:
    """One ``.cfg`` line that acts on a device when the file is loaded."""

    number: int            # 1-based line number in the file
    source: str            # 'Startup preset' or 'post-init property'
    device: str
    prop: str
    value: str
    text: str              # the line as written (stripped)

    def __str__(self) -> str:
        return f'line {self.number}: {self.text}'


def _fields(raw: str) -> Optional[List[str]]:
    line = raw.strip()
    if not line or line.startswith('#'):
        return None
    return [f.strip() for f in line.split(',')]


def device_libraries(text: str) -> Dict[str, Tuple[str, str]]:
    """``{label: (library, device name)}`` from the ``Device,<label>,<library>,<name>`` lines."""
    found: Dict[str, Tuple[str, str]] = {}
    for raw in text.splitlines():
        fields = _fields(raw)
        if fields and fields[0] == 'Device' and len(fields) == 4:
            found[fields[1]] = (fields[2], fields[3])
    return found


def startup_lines(text: str) -> List[StartupLine]:
    """Every line of ``text`` that sets a device property when MMCore loads the file.

    - the ``System`` / ``Startup`` preset (``ConfigGroup`` or ``Config`` lines; group and preset
      are matched without regard to case, the safe direction), and
    - ``Property,<device>,<property>,<value>`` lines after ``Property,Core,Initialize,1`` (the
      pre-init block only declares what the device is created with, it moves nothing).

    Lines on the pseudo-device ``Core`` are not returned: they pick roles (current camera,
    shutter, focus stage) and never drive a device by themselves.
    """
    found: List[StartupLine] = []
    initialised = False
    for number, raw in enumerate(text.splitlines(), start=1):
        fields = _fields(raw)
        if not fields:
            continue
        command = fields[0]
        if command in _PRESET_COMMANDS and len(fields) in (5, 6):
            group, preset, device, prop = fields[1:5]
            value = fields[5] if len(fields) == 6 else ''
            if (group.casefold() == STARTUP_GROUP.casefold() and preset.casefold() == STARTUP_PRESET.casefold()
                    and device != CORE_LABEL):
                found.append(StartupLine(number, 'Startup preset', device, prop, value, raw.strip()))
        elif command == 'Property' and len(fields) in (3, 4):
            device, prop = fields[1], fields[2]
            if device == CORE_LABEL:
                if prop == 'Initialize':
                    initialised = (fields[3] if len(fields) == 4 else '') not in ('0', '')
            elif initialised:
                found.append(StartupLine(number, 'post-init property', device, prop,
                                         fields[3] if len(fields) == 4 else '', raw.strip()))
    return found


def risky_lines(lines: Iterable[StartupLine], types: Mapping[str, Optional[str]]) -> List[Tuple[StartupLine, str]]:
    """``(line, reason)`` for the lines whose device is of a risky type or of unknown type.

    ``types`` maps a device label to its Micro-Manager type name (``'Stage'``, ``'State'`` ...), or
    ``None`` when it could not be determined. A label no ``Device`` line declares is unknown too:
    MMCore would refuse the line, but the safe reading is that it moves something.
    """
    risky: List[Tuple[StartupLine, str]] = []
    for line in lines:
        type_name = types.get(line.device)
        if type_name is None:
            risky.append((line, f'{line.device!r}: {_UNKNOWN_WHY}'))
        elif type_name in RISKY_TYPES:
            risky.append((line, f'{line.device!r} is a {type_name} device: {_WHY[type_name]}'))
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
