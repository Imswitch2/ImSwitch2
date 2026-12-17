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
