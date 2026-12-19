"""Apply one device setting to every local setup that has the same device.

A COM port, a serial number or a calibration factor usually belongs to the
physical device, not to one setup file: when it changes, every setup on this
computer that drives that device should change with it. Config Studio offers
that on a field's right-click menu; this module is the Qt-free part.

* :func:`find_candidates` looks through a setup folder for the same device:
  same category and manager, and the same device name, or the same identity
  (``serial``, ``host``, ``index``), or -- listed but not ticked -- the same
  old value of the setting being changed.
* :func:`apply_setting` writes the value into one file. It edits only that
  device's entry, keeps the rest of the file as its owner wrote it
  (:mod:`textpatch`), and checks after the edit that the file, loaded as
  ImSwitch loads it, gives the device the new value.

Files are compared in setup format 2 (a format 1 file is upgraded in memory
to find the device and read its value). A format 1 entry that already uses
the format 2 spelling of everything is written in place; one that still uses
old names is rewritten in format 2 (that one device only), as ImSwitch would
read it, and the candidate says so beforehand.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Tuple

from imswitch.imcontrol.model import setup_migration as _migration
from imswitch.imcontrol.model import setupfolder as _setupfolder
from imswitch.imcontrol.model.configeditor import disabled_devices as _disabled
from imswitch.imcontrol.model.configeditor import io as _io
from imswitch.imcontrol.model.configeditor import textpatch as _textpatch

__all__ = [
    "MISSING", "IDENTITY_KEYS", "SettingPath", "Candidate",
    "read_setting", "find_candidates", "apply_setting",
]

#: An absent setting (distinct from ``null``).
MISSING = object()

#: Properties that name one physical device (setup format 2 names).
IDENTITY_KEYS = ("serial", "host", "index")

MATCH_NAME = "name"
MATCH_IDENTITY = "identity"
MATCH_OLD_VALUE = "old value"


@dataclass(frozen=True)
class SettingPath:
    """Where a setting lives in a format 2 device entry: ``section`` is
    ``"top"`` (beside ``managerName``), ``"props"`` (``managerProperties``)
    or ``"nested:<key>"`` (inside the object ``managerProperties[<key>]``)."""
    section: str
    key: str

    def label(self) -> str:
        if self.section == "top":
            return self.key
        if self.section == "props":
            return f"managerProperties.{self.key}"
        return f"managerProperties.{self.section.split(':', 1)[1]}.{self.key}"


@dataclass
class Candidate:
    """A device in another setup file that may take the setting."""
    path: Path
    relative: str
    device: str
    match: str                 # MATCH_NAME, MATCH_IDENTITY or MATCH_OLD_VALUE
    current: Any = MISSING     # the value it has now (format 2), or MISSING
    enabled: bool = True       # False: listed under disabledDevices
    upgrades_entry: bool = False
    problem: str = ""          # set when the file cannot be written
    #: Why this is probably another physical device although it matched
    #: (another serial/host/index, or simulated where the source is not):
    #: listed, never ticked by default.
    conflict: str = ""

    @property
    def already_set(self) -> bool:
        return self.problem == "" and self.current is not MISSING and self.current == self._new

    @property
    def suggested(self) -> bool:
        """Ticked by default: a name or identity match that needs the change,
        is not probably another device, and is already in setup format 2
        (rewriting an old entry is a choice: ImSwitch2 0.4.0 reads it
        differently)."""
        return (not self.problem and not self.already_set and not self.conflict
                and not self.upgrades_entry and self.match != MATCH_OLD_VALUE)

    _new: Any = field(default=MISSING, repr=False)


def read_setting(entry: Any, setting: SettingPath) -> Any:
    """The value at ``setting`` in a format 2 device ``entry``, or MISSING."""
    if not isinstance(entry, dict):
        return MISSING
    if setting.section == "top":
        return entry.get(setting.key, MISSING)
    props = entry.get("managerProperties")
    if not isinstance(props, dict):
        return MISSING
    if setting.section == "props":
        return props.get(setting.key, MISSING)
    container = props.get(setting.section.split(":", 1)[1])
    if not isinstance(container, dict):
        return MISSING
    return container.get(setting.key, MISSING)


def _write_setting(entry: dict, setting: SettingPath, value: Any) -> None:
    if setting.section == "top":
        entry[setting.key] = value
        return
    props = entry.get("managerProperties")
    if not isinstance(props, dict):
        props = entry["managerProperties"] = {}
    if setting.section == "props":
        props[setting.key] = value
        return
    nest = setting.section.split(":", 1)[1]
    container = props.get(nest)
    if not isinstance(container, dict):
        container = props[nest] = {}
    container[setting.key] = value


def _canonical_manager(name: Any) -> str:
    name = str(name or "")
    return _migration._ruleAliases().get(name, name)


def _identity(entry: dict) -> dict:
    props = entry.get("managerProperties") if isinstance(entry, dict) else None
    if not isinstance(props, dict):
        return {}
    found = {}
    for key in IDENTITY_KEYS:
        value = props.get(key)
        if value is not None and str(value).strip():
            found[key] = value
    return found


def _always_simulated(entry: dict) -> bool:
    return isinstance(entry, dict) and str(entry.get("simulate", "")).lower() == "always"


def _conflict(source: dict, source_identity: dict, entry: dict) -> str:
    """Why ``entry`` is probably not the same physical device as ``source``."""
    other = _identity(entry)
    for key, value in source_identity.items():
        if key in other and str(other[key]) != str(value):
            return f"another {key} ({other[key]})"
    if _always_simulated(entry) != _always_simulated(source):
        return ("a simulated device (simulate: always)" if _always_simulated(entry)
                else "a real device; this one is simulated")
    return ""


def _devices(data: dict, category: str):
    """``(name, entry, enabled)`` of every device of ``category`` in ``data``."""
    if category in _migration.SINGLE_DEVICE_SECTIONS:
        entry = data.get(category)
        if isinstance(entry, dict):
            yield None, entry, True
        return
    for enabled in (True, False):
        section = _disabled.device_section(data, category, enabled=enabled)
        for name, entry in section.items():
            if isinstance(entry, dict):
                yield name, entry, enabled


def _load(path: Path) -> Tuple[Optional[str], Optional[dict], str]:
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return None, None, f"cannot be read: {error}"
    if not isinstance(data, dict):
        return None, None, "is not a setup file"
    if _migration.setupFormatOf(data) > _migration.CURRENT_SETUP_FORMAT:
        return text, data, "uses a newer setup format"
    return text, data, ""


def find_candidates(folder, category: str, device_name: Optional[str], device: dict,
                    setting: SettingPath, new_value: Any, *, old_value: Any = MISSING,
                    exclude=None) -> List[Candidate]:
    """The devices in the setups of ``folder`` that are the device
    ``device_name`` of ``category`` (format 2 ``device``), with ``setting``'s
    value in each. ``exclude`` (the open file) is left out.

    A device matches when its manager is the same and either its name is the
    same, or it has the same ``serial``/``host``/``index``, or ``setting``
    holds ``old_value`` there (the value before the change: listed, not
    suggested). The identity used is the one from before the change.
    """
    manager = _canonical_manager(device.get("managerName"))
    identity = _identity(device)
    if setting.section == "props" and setting.key in identity and old_value is not MISSING:
        identity[setting.key] = old_value  # the identity being changed: match the old one
    excluded = Path(exclude).resolve() if exclude else None
    found: List[Candidate] = []
    root = Path(folder)
    for relative in _setupfolder.listSetupFiles(root):
        path = root / relative
        try:
            if excluded is not None and path.resolve() == excluded:
                continue
        except OSError:
            continue
        text, raw, problem = _load(path)
        if raw is None:
            continue
        upgraded = _io.upgrade_for_editing(raw)[0]
        for name, entry, enabled in _devices(upgraded, category):
            if _canonical_manager(entry.get("managerName")) != manager:
                continue
            current = read_setting(entry, setting)
            if category in _migration.SINGLE_DEVICE_SECTIONS or name == device_name:
                match = MATCH_NAME
            elif identity and any(_identity(entry).get(k) == v for k, v in identity.items()):
                match = MATCH_IDENTITY
            elif old_value is not MISSING and current is not MISSING and current == old_value:
                match = MATCH_OLD_VALUE
            else:
                continue
            raw_entry = _raw_entry(raw, category, name)
            upgrades = False
            if raw_entry is not None:
                upgrades = _migration.upgradeDeviceEntry(raw_entry, category)[0] != raw_entry
            candidate = Candidate(path=path, relative=relative, device=name if name is not None else category,
                                  match=match, current=current, enabled=enabled,
                                  upgrades_entry=upgrades, problem=problem,
                                  conflict=_conflict(device, identity, entry))
            candidate._new = new_value
            found.append(candidate)
    order = {MATCH_NAME: 0, MATCH_IDENTITY: 1, MATCH_OLD_VALUE: 2}
    found.sort(key=lambda c: (order[c.match], c.relative.lower(), c.device))
    return found


def _raw_entry(raw: dict, category: str, name: Optional[str]) -> Optional[dict]:
    if category in _migration.SINGLE_DEVICE_SECTIONS:
        entry = raw.get(category)
        return entry if isinstance(entry, dict) else None
    entry, _enabled = _disabled.locate_device(raw, category, name)
    return entry if isinstance(entry, dict) else None


def apply_setting(candidate: Candidate, category: str, setting: SettingPath, value: Any) -> None:
    """Write ``value`` at ``setting`` into ``candidate``'s device in its file.

    Only that entry changes; the rest of the file keeps its text. Raises
    ``ValueError`` (file untouched) when the device is gone, the file changed
    in a way that breaks the edit, or the file as ImSwitch loads it would not
    give the device ``value``.
    """
    text, raw, problem = _load(candidate.path)
    if raw is None or problem:
        raise ValueError(f"{candidate.relative} {problem or 'cannot be read'}")
    name = None if category in _migration.SINGLE_DEVICE_SECTIONS else candidate.device
    entry = _raw_entry(raw, category, name)
    if entry is None:
        raise ValueError(f"{candidate.relative} no longer has {candidate.device}")
    new_raw = copy.deepcopy(raw)
    new_entry = _raw_entry(new_raw, category, name)
    upgraded_entry, _ = _migration.upgradeDeviceEntry(new_entry, category)
    if upgraded_entry != new_entry:
        # Old names in this entry: write the entry as ImSwitch reads it, so
        # the old spelling cannot shadow or contradict the new value.
        new_entry.clear()
        new_entry.update(copy.deepcopy(upgraded_entry))
    _write_setting(new_entry, setting, copy.deepcopy(value))
    loaded = _io.upgrade_for_editing(new_raw)[0]
    check = next((e for n, e, _en in _devices(loaded, category) if n == name), None)
    if read_setting(check, setting) != value:
        raise ValueError(f"{candidate.relative}: the value would not load as written")
    new_text = _textpatch.rewrite(text, new_raw)
    if not new_text.endswith("\n") and text.endswith("\n"):
        new_text += "\n"
    from_format = _migration.setupFormatOf(raw)
    if from_format < _migration.CURRENT_SETUP_FORMAT:
        # An older-format file: keep the original beside it, as saving it in
        # the editor does. ImSwitch2 0.4.0 reads the rewritten entry
        # differently (it does not know ``simulate``).
        original = candidate.path.read_bytes()
        backup = _io.format_backup_path(str(candidate.path), from_format, original)
        if not backup.exists():
            backup.write_bytes(original)
    temporary = candidate.path.with_name(candidate.path.name + ".tmp")
    temporary.write_text(new_text, encoding="utf-8")
    temporary.replace(candidate.path)
