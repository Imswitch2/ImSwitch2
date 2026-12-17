"""File I/O helpers for config editor.

This module provides Qt-free functions for loading and saving configuration files.
The save preparation step ensures clean JSON output while preserving all user data.
"""

import json
import copy
from pathlib import Path


def load_config_file(path: str) -> dict:
    """Load a configuration file and return its data as a dict.
    
    Args:
        path: Path to the JSON configuration file
    
    Returns:
        The parsed configuration data
    
    Raises:
        FileNotFoundError: If the file doesn't exist
        ValueError: If the file is not valid JSON, or not a JSON object;
            the message names the file and where the problem is
        Exception: For other I/O errors
    """
    with open(path, encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}, "
                f"column {exc.colno}. Fix the file in a text editor, or restore "
                f"a copy of it."
            ) from exc
    if not isinstance(data, dict):
        raise ValueError(
            f"{path} does not hold a setup: a setup file is a JSON object "
            f"({{...}}), this one holds {type(data).__name__}."
        )
    return data


def prepare_for_save(data: dict) -> dict:
    """Prepare configuration data for saving.
    
    This function deep-copies the data and applies the minimal transformations
    needed for clean JSON output:
    - Removes empty "others" dict (cosmetic cleanup only)
    - Preserves ALL other keys, including unknown sections and fields
    
    Args:
        data: The configuration data dict
    
    Returns:
        A deep copy of the data with empty "others" removed if present.
    """
    result = copy.deepcopy(data)
    
    # Strip empty "others" dict to keep saved JSON clean
    # Non-empty "others" is preserved (it contains real devices)
    if "others" in result and not result["others"]:
        del result["others"]

    # Keep the editor-owned disabled-device store tidy.  Non-empty entries are
    # preserved verbatim; empty category maps/root are just implementation
    # residue after devices have been re-enabled.
    disabled = result.get("disabledDevices")
    if isinstance(disabled, dict):
        for category in list(disabled):
            if isinstance(disabled.get(category), dict) and not disabled[category]:
                del disabled[category]
        if not disabled:
            del result["disabledDevices"]
    
    return result


def upgrade_for_editing(data: dict) -> tuple:
    """``data`` in the current setup format, and what the upgrade did.

    Returns ``(upgraded, changes, from_format)``: ``changes`` is the list of
    ``setup_migration.SetupChange`` (empty when nothing was renamed), and
    ``from_format`` the format the file was written in. A file already in
    a newer format comes back unchanged; a current-format file gets what was
    added to the format since it was saved (usually nothing). Devices the editor
    keeps under ``disabledDevices`` are upgraded like the active ones, so
    enabling one later gives a format 2 entry. ``data`` is not modified.
    """
    from imswitch.imcontrol.model import setup_migration as sm

    from_format = sm.setupFormatOf(data)
    upgraded, changes = sm.upgradeSetupData(data)
    if from_format > sm.CURRENT_SETUP_FORMAT:
        return upgraded, [], from_format
    # The format first, where a reader of the file looks for it.
    upgraded = {sm.FORMAT_KEY: upgraded.pop(sm.FORMAT_KEY), **upgraded}
    disabled = upgraded.get("disabledDevices")
    if isinstance(disabled, dict):
        for category, devices in disabled.items():
            if not isinstance(devices, dict):
                continue
            for name, entry in list(devices.items()):
                if isinstance(entry, dict):
                    devices[name], entry_changes = sm.upgradeDeviceEntry(entry, category)
                    changes.extend(sm.SetupChange(("disabledDevices", category, str(name)), old, new)
                                   for old, new in entry_changes)
    return upgraded, changes, from_format


def format_backup_path(path: str, from_format: int, original: bytes | None = None) -> Path:
    """Where the original of an upgraded file is kept: ``<name>.v<format>.json``.

    With ``original`` (the file's bytes): a backup that already holds other
    bytes is never overwritten; the next free ``<name>.v<format>-2.json``,
    ``-3`` ... is used instead, and an identical backup is reused."""
    p = Path(path)
    suffix = p.suffix or ".json"
    candidate = p.with_name(f"{p.stem}.v{from_format}{suffix}")
    n = 2
    while original is not None and candidate.exists() and candidate.read_bytes() != original:
        candidate = p.with_name(f"{p.stem}.v{from_format}-{n}{suffix}")
        n += 1
    return candidate


def is_format_backup(name: str) -> bool:
    """Whether ``name`` is a backup :func:`format_backup_path` makes."""
    import re
    return re.search(r"\.v\d+(-\d+)?\.json$", str(name), re.IGNORECASE) is not None
