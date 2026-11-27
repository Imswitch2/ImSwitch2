"""User-editable, per-setup Leica stand settling policy.

These are runtime preferences, deliberately not part of named Setup Mode state.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from imswitch.imcommon.model import dirtools


@dataclass(frozen=True)
class LeicaSettlingPreferences:
    method: str = 'delay'                 # delay | readback
    delay_ms: int = 800
    readback_timeout_ms: int = 3000
    poll_interval_ms: int = 50
    stable_ms: int = 150

    def validated(self) -> 'LeicaSettlingPreferences':
        if self.method not in ('delay', 'readback'):
            raise ValueError('Unknown Leica settling method')
        for field, low, high in (
            ('delay_ms', 0, 10000),
            ('readback_timeout_ms', 100, 30000),
            ('poll_interval_ms', 20, 1000),
            ('stable_ms', 0, 5000),
        ):
            value = getattr(self, field)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'Invalid Leica {field} ({low}–{high} ms)')
        if self.poll_interval_ms > self.readback_timeout_ms:
            raise ValueError('Leica polling interval exceeds timeout')
        return self


def preferences_path() -> Path:
    return Path(dirtools.UserFileDirs.Config) / 'leica_stand_settling.json'


def load_preferences(setup_name: str, *, path: Path | None = None) -> LeicaSettlingPreferences:
    path = path or preferences_path()
    try:
        root = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return LeicaSettlingPreferences()
    if not isinstance(root, dict) or root.get('schemaVersion') != 1:
        raise ValueError(f'Invalid Leica settling preferences: {path}')
    setups = root.get('setups', {})
    if not isinstance(setups, dict):
        raise ValueError('Invalid Leica setup preference map')
    data = setups.get(setup_name, {})
    if not isinstance(data, dict):
        raise ValueError('Invalid Leica settling preferences for setup')
    allowed = set(LeicaSettlingPreferences.__dataclass_fields__)
    if set(data) - allowed:
        raise ValueError('Unknown Leica settling preference')
    return LeicaSettlingPreferences(**data).validated()


def save_preferences(setup_name: str, preferences: LeicaSettlingPreferences,
                     *, path: Path | None = None) -> None:
    preferences.validated()
    path = path or preferences_path()
    try:
        root = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        root = {'schemaVersion': 1, 'setups': {}}
    if not isinstance(root, dict) or root.get('schemaVersion') != 1 or not isinstance(root.get('setups'), dict):
        raise ValueError('Refusing to overwrite invalid Leica settling preferences')
    root['setups'][str(setup_name)] = asdict(preferences)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                         prefix='.leica_', suffix='.tmp', delete=False) as handle:
            temp_name = handle.name
            json.dump(root, handle, indent=2)
            handle.write('\n')
        os.replace(temp_name, path)
        temp_name = None
    finally:
        if temp_name is not None and os.path.exists(temp_name):
            os.unlink(temp_name)
