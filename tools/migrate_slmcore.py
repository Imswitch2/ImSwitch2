#!/usr/bin/env python3
"""One-time, offline migration of pre-SLMCore multiple-SLM ImSwitch workspaces.

Run with ImSwitch closed. See docs/slmcore-migration.md. No ImSwitch imports or
hardware initialization; restoration does not require the SLMCore dependency.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from uuid import uuid4


LEGACY_FIELDS = {
    'serial_number', 'width', 'height', 'pixelSize', 'wavelength', 'nSections',
    'correctionPatternsDir', 'wavelengthTableFile', 'widgetOptions',
}
BACKUPS = '.slmcore-migration-backups'
CONFIG_SUFFIXES = {'.h5', '.hdf5', '.json'}


def default_workspace():
    home = Path.home()
    if os.name == 'nt':
        import ctypes
        buffer = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(0, 5, 0, 0, buffer) == 0:
            home = Path(buffer.value)
    return home / 'ImSwitchConfig'


def read_json(path):
    with path.open(encoding='utf-8-sig') as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected a JSON object')
    return data


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def digest(path):
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f'Expected a file: {path}')
    h = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def safe_path(root, relative):
    """Never traverse outside the backup/workspace or follow symlinked entries."""
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError(f'Unsafe relative path: {relative}')
    result = root / relative
    if not result.resolve().is_relative_to(root.resolve()):
        raise ValueError(f'Path outside {root}: {result}')
    if any((root / Path(*relative.parts[:i])).is_symlink()
           for i in range(1, len(relative.parts) + 1)):
        raise ValueError(f'Symlinked migration path: {result}')
    return result


def atomic_copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.slm-migration-', dir=destination.parent)
    os.close(fd)
    try:
        shutil.copy2(source, name)
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)


def replace_file(source, destination):
    if source is None:
        destination.unlink(missing_ok=True)
    else:
        atomic_copy(source, destination)


class Plan:
    def __init__(self, workspace, stage):
        self.workspace = workspace
        self.stage = stage
        self.files = {}  # relative path -> (before hash, after hash, staged file)
        self.messages = []
        self.has_frame_warnings = False

    def note(self, message, *, frame_warning=False):
        self.messages.append(message)
        self.has_frame_warnings |= frame_warning

    def add(self, target, source):
        rel = target.relative_to(self.workspace).as_posix()
        target = safe_path(self.workspace, rel)
        before, after = digest(target), digest(source) if source is not None else None
        if rel in self.files:
            if self.files[rel][1] != after:
                raise ValueError(f'Conflicting migration outputs: {target}')
            return
        if before != after:
            self.files[rel] = (before, after, source)

    def json(self, target, data):
        staged = self.stage / 'json' / target.relative_to(self.workspace)
        write_json(staged, data)
        self.add(target, staged)

    def show(self):
        for message in self.messages:
            print(message)
        for rel, (before, after, _) in sorted(self.files.items()):
            action = 'CREATE' if before is None else 'REMOVE' if after is None else 'UPDATE'
            print(f'{action}: {rel}')
        print(f'{len(self.files)} file(s) to change.')


def _manifest_write(backup, manifest):
    path = backup / 'manifest.json'
    temporary = backup / '.manifest.tmp'
    write_json(temporary, manifest)
    os.replace(temporary, path)


def apply_plan(plan):
    if not plan.files:
        return None
    root = plan.workspace
    backup_root = safe_path(root, BACKUPS)
    backup = backup_root / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
    backup.mkdir(parents=True, exist_ok=False)
    manifest = {'version': 1, 'status': 'preparing', 'files': [], 'report': plan.messages}
    # Copy and verify every original before touching the workspace.
    for rel, (before, after, source) in sorted(plan.files.items()):
        target = safe_path(root, rel)
        if digest(target) != before or (source is not None and digest(source) != after):
            raise RuntimeError(f'File changed during preparation: {rel}')
        if before is not None:
            original = safe_path(backup, 'original/' + rel)
            atomic_copy(target, original)
            if digest(original) != before:
                raise RuntimeError(f'Backup verification failed: {rel}')
        manifest['files'].append({'path': rel, 'before': before, 'after': after})
    manifest['status'] = 'prepared'
    _manifest_write(backup, manifest)
    touched = []
    try:
        for rel, (before, after, source) in sorted(plan.files.items()):
            target = safe_path(root, rel)
            if digest(target) != before:
                raise RuntimeError(f'Workspace changed during migration: {rel}')
            touched.append(rel)
            replace_file(source, target)
            if digest(target) != after:
                raise RuntimeError(f'Installation verification failed: {rel}')
        manifest['status'] = 'applied'
        _manifest_write(backup, manifest)
    except BaseException:
        # Also recover from Ctrl-C. The prepared manifest allows an explicit
        # retry after a process crash or failed automatic restoration.
        try:
            for rel in reversed(touched):
                before, after, _ = plan.files[rel]
                target = safe_path(root, rel)
                if digest(target) not in (before, after):
                    raise RuntimeError(f'Unexpected file state during rollback: {rel}')
                original = safe_path(backup, 'original/' + rel) if before is not None else None
                replace_file(original, target)
                if digest(target) != before:
                    raise RuntimeError(f'Rollback verification failed: {rel}')
            manifest['status'] = 'rolled_back'
            _manifest_write(backup, manifest)
        except BaseException as error:
            print(f'Automatic rollback incomplete: {error}. Backup: {backup}', file=sys.stderr)
        raise
    return backup


def restore_backup(root, backup, *, status='restored'):
    backup = backup.resolve()
    if not backup.is_relative_to(safe_path(root, BACKUPS)):
        raise ValueError('Select a backup inside this workspace migration-backup directory.')
    manifest = read_json(backup / 'manifest.json')
    if manifest.get('version') != 1 or manifest.get('status') not in {
        'prepared', 'applied', 'restored', 'rolled_back',
    }:
        raise ValueError('Not a complete, supported migration backup.')
    entries = manifest['files']
    seen = set()
    # All checks before any writes: refuse to erase post-migration edits.
    for entry in entries:
        rel = entry['path']
        if rel in seen or Path(rel).parts[0] == BACKUPS:
            raise ValueError(f'Invalid manifest path: {rel}')
        seen.add(rel)
        target = safe_path(root, rel)
        before, after = entry['before'], entry['after']
        if digest(target) not in (before, after):
            raise RuntimeError(f'Post-migration modification detected: {rel}. Preserve your edits before restoring.')
        if before is not None and digest(safe_path(backup, 'original/' + rel)) != before:
            raise RuntimeError(f'Backup verification failed: {rel}')
    # Idempotent; if interrupted, rerunning resumes from the remaining files.
    for entry in entries:
        target = safe_path(root, entry['path'])
        before = entry['before']
        if digest(target) == before:
            continue
        original = safe_path(backup, 'original/' + entry['path']) if before is not None else None
        replace_file(original, target)
        if digest(target) != before:
            raise RuntimeError(f'Restore verification failed: {entry["path"]}')
    manifest['status'] = status
    _manifest_write(backup, manifest)


def setup_paths(workspace):
    # Discover both the default setup tree and the currently configured folder.
    # External setups are deliberately not silently modified by a workspace tool.
    folders = {workspace / 'imcontrol_setups'}
    paths = set()
    options_path = workspace / 'config' / 'imcontrol_options.json'
    if options_path.is_file():
        options = read_json(options_path)
        configured = options.get('setupFolder')
        if configured:
            folder = Path(configured).expanduser().resolve()
            if not folder.is_relative_to(workspace):
                raise ValueError(f'Configured setup folder is outside the workspace: {folder}. '
                                 'Copy it into the workspace and select it before migration.')
            folders.add(folder)
        selected = options.get('setupFileName') or options.get('setupFile')
        if selected and Path(selected).is_absolute():
            selected_path = Path(selected).resolve()
            if not selected_path.is_relative_to(workspace):
                raise ValueError(f'Active setup is outside the workspace: {selected}')
            if selected_path.is_file():
                paths.add(safe_path(workspace, selected_path.relative_to(workspace)))
    for folder in folders:
        if folder.is_dir():
            for path in folder.rglob('*.json'):
                if not any(part.startswith('.') for part in path.relative_to(folder).parts):
                    paths.add(safe_path(workspace, path.relative_to(workspace)))
    return sorted(paths)


def _basename(value):
    # Startup paths from Windows may be read on another OS.
    return str(value).replace('\\', '/').rsplit('/', 1)[-1]


def _safe_name(name):
    if not name or name in ('.', '..') or _basename(name) != name or ':' in name:
        raise ValueError(f'Invalid SLM resource name: {name!r}')
    return name


def convert_device(key, entry):
    from slmcore import validate_slm_definition, validate_slm_startup_preferences
    if not isinstance(entry, dict):
        raise ValueError(f'{key}: expected an SLM object')
    if entry.get('definition'):
        return None  # canonical SLMCore setups are out of scope
    if not LEGACY_FIELDS.intersection(entry):
        raise ValueError(f'{key}: not a recognized legacy SLM definition')
    serial = _safe_name(str(entry.get('serial_number') or '').strip())
    width, height = int(entry['width']), int(entry['height'])
    count = int(entry.get('nSections') or 1)
    if not 1 <= count <= width or height <= 0:
        raise ValueError(f'{key}: invalid legacy geometry')
    # Legacy engine passed pixelSize directly as pixel_size_um, and gave the
    # entire split remainder to the last section (SLMCore even mode differs).
    base, rem = divmod(width, count)
    layout = {'n_sections': count, 'axis': 'x', 'mode': 'even', 'key_prefix': 'sec_'}
    if rem:
        layout.update(mode='manual', sizes=[base] * (count - 1) + [base + rem])
    definition = {
        'identity': {'serial_number': serial},
        'geometry': {'width': width, 'height': height, 'pixel_size_um': float(entry['pixelSize'])},
        'sections': {'layout': layout, 'customizable': False},
    }
    parsed = validate_slm_definition(definition, key=key)
    result = {k: copy.deepcopy(v) for k, v in entry.items() if k not in LEGACY_FIELDS}
    props = result.setdefault('managerProperties', {})
    startup = props.pop('startConfig', None)
    if startup:
        startup = _basename(startup)
    preferences = dict(result.get('startup_preferences') or {})
    if preferences.get('startup_config') not in (None, '', startup):
        raise ValueError(f'{key}: conflicting startup configuration fields')
    if startup:
        preferences['startup_config'] = startup
    validate_slm_startup_preferences(preferences)
    result.update(definition=definition, startup_preferences=preferences)
    return result, parsed


def _correction_sources(workspace, definition, legacy):
    """Resolve the same source directory as legacy ImSwitch, not its fallback math."""
    serial = definition.identity.serial_number
    root = workspace / 'imcontrol_slm'
    explicit = legacy.get('correctionPatternsDir')
    candidates = ([Path(explicit).expanduser()] if explicit else []) + [root / 'Corrections' / serial]
    source = next((p for p in candidates if p.is_dir()), None)
    if source is None:
        if legacy.get('wavelengthTableFile') not in (None, '', 'none'):
            raise ValueError(f'{serial}: cannot resolve configured wavelength table')
        if explicit and str(explicit).lower() != 'none':
            raise ValueError(f'{serial}: correction directory unavailable: {explicit}')
        return {}
    files = {p.name: p for p in source.iterdir()
             if p.is_file() and p.suffix.lower() == '.bmp'
             and p.name.lower().startswith(f'cal_{serial}_'.lower())}
    table = legacy.get('wavelengthTableFile')
    if table and str(table).lower() != 'none':
        path = source / _safe_name(str(table))
        if not path.is_file():
            raise ValueError(f'{serial}: wavelength table missing: {path}')
        read_json(path)
        files['wavelength.json'] = path
    return files


def stage_corrections(plan, definition, sources):
    from slmcore import SLMCorrectionStore
    serial = definition.identity.serial_number
    directory = plan.workspace / 'imcontrol_slm' / 'corrections' / serial
    staged_dir = plan.stage / 'corrections' / serial
    staged_dir.mkdir(parents=True, exist_ok=True)
    # Do not silently mix resources with different sources or overwrite a
    # current table/pattern. On Windows Corrections and corrections coincide.
    for filename, source in sources.items():
        target = safe_path(plan.workspace, (directory / filename).relative_to(plan.workspace))
        staged = staged_dir / filename
        if target.exists() and digest(target) != digest(source):
            raise ValueError(f'Conflicting correction resource: {target}')
        atomic_copy(source, staged)
        plan.add(target, staged)
    # Existing canonical resources not selected by the legacy configuration
    # could alter the optical result. Fail rather than pick one silently.
    if directory.is_dir():
        for path in directory.iterdir():
            if path.name.lower() in ('wavelength.json', 'wavelength_table.json') or (
                path.suffix.lower() == '.bmp' and path.name.lower().startswith(f'cal_{serial}_'.lower())
            ):
                if path.name not in sources:
                    # The old table may already have the accepted legacy name.
                    if path.name == 'wavelength_table.json' and 'wavelength.json' in sources and digest(path) == digest(sources['wavelength.json']):
                        continue
                    raise ValueError(f'Unselected existing correction resource: {path}')
    store = SLMCorrectionStore(definition.identity, staged_dir, wavelength_table_file='wavelength.json')

    class Provider:
        def resolve(self, wavelength_nm, geometry):
            # Persist final workspace provenance, not the ephemeral staging path.
            return replace(store.resolve(wavelength_nm, geometry), source_directory=str(directory.resolve()))

    return Provider()


def _hdf_group(group):
    """Decode the exact pre-SLMCore write_params_to_hdf5 representation."""
    import h5py
    import numpy as np
    result = {}
    for key, value in group.attrs.items():
        if isinstance(value, np.generic):
            value = value.item()
        if isinstance(value, bytes):
            value = value.decode('utf-8')
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        result[key] = value
    for key, child in group.items():
        if not isinstance(child, h5py.Group):
            raise ValueError(f'Unexpected legacy parameter dataset: {child.name}')
        result[key] = _hdf_group(child)
    return result


def read_legacy_config(path, definition):
    import h5py
    import numpy as np
    if path.suffix.lower() == '.json':
        data = read_json(path)
        if not any(k.startswith('sec_') for k in data):
            return None  # e.g. separately saved aberrations, not an operating config
        return data, None, ''
    with h5py.File(path, 'r') as file:
        if file.attrs.get('file_type') in ('slm_config', b'slm_config'):
            raise ValueError(f'{path}: already a SLMCore configuration in a legacy setup; out of scope')
        if 'parameters' not in file:
            raise ValueError(f'{path}: missing legacy /parameters group')
        serial = file.attrs.get('slm_id')
        if isinstance(serial, bytes):
            serial = serial.decode('utf-8')
        if serial is not None and str(serial) != definition.identity.serial_number:
            raise ValueError(f'{path}: physical SLM identity does not match the setup')
        frame = file.get('images/final/full_slm')
        frame = np.array(frame) if frame is not None else None
        if frame is not None and (frame.shape != definition.geometry.shape or frame.dtype != np.uint8):
            raise ValueError(f'{path}: invalid legacy frame geometry or dtype')
        info = file.attrs.get('info', '')
        if isinstance(info, bytes):
            info = info.decode('utf-8')
        return _hdf_group(file['parameters']), frame, str(info)


def convert_config(plan, source, definition, provider, destination):
    import numpy as np
    from slmcore import (DEFAULT_REGISTRIES, GroupTopology, SectionPresentation,
                         SLMConfigStore, SLMRuntime)
    record = read_legacy_config(source, definition)
    if record is None:
        plan.note(f'Preserving non-config JSON resource: {source}')
        return False
    params, old_frame, info = record
    sections = definition.section_geometries
    if {key for key in params if key.startswith('sec_')} != set(sections):
        raise ValueError(f'{source}: legacy section keys do not match setup')
    runtime = SLMRuntime(identity=definition.identity, geometry=definition.geometry,
                         section_geometries=sections, registries=DEFAULT_REGISTRIES,
                         correction_provider=provider)
    for key in sections:
        section = params[key]
        general = section['general']
        allowed_general = {'wavelength_nm', 'pupil_radius_px', 'center_offset_x_px', 'center_offset_y_px'}
        if 'wavelength_nm' not in general or set(general) - allowed_general:
            raise ValueError(f'{source}: unsupported or incomplete optics in {key}: {general}')
        if (section.get('cgh') or {}).get('cgh_general', {}).get('active', False):
            raise ValueError(f'{source}: active CGH is outside the agreed migration scope')
        if section.get('cgh'):
            plan.note(f'{source}: {key}: inactive CGH settings not migrated.')
        unknown_groups = set(section) - {'general', 'patterns', 'aberrations', 'correction_options', 'cgh'}
        if unknown_groups:
            raise ValueError(f'{source}: unsupported section groups: {unknown_groups}')
        changes = {('optics', name): value for name, value in general.items()}
        patterns = []
        for name, values in (section.get('patterns') or {}).items():
            registration = DEFAULT_REGISTRIES.patterns.get(name)
            if registration is None:
                if values.get('active'):
                    raise ValueError(f'{source}: unsupported active pattern {name}')
                plan.note(f'{source}: inactive unsupported pattern {name} not migrated')
                continue
            values = dict(values)
            if name == 'lens_phase':
                for field, expected in (('wavelength_nm', general['wavelength_nm']),
                                        ('pixel_size_um', definition.geometry.pixel_size_um)):
                    if field in values and values.pop(field) != expected:
                        raise ValueError(f'{source}: conflicting lens {field}')
            unknown = set(values) - set(registration.params) - {'active'}
            if unknown:
                raise ValueError(f'{source}: unsupported {name} parameters: {unknown}')
            patterns.append(name)
            changes[('patterns', name, 'params', 'active')] = bool(values.get('active', False))
            changes.update({('patterns', name, 'params', p): v for p, v in values.items() if p != 'active'})
        changes[('patterns', 'active')] = bool(patterns)
        aberrations = dict(section.get('aberrations') or {})
        active = aberrations.pop('aberrations_active', True)
        unknown = set(aberrations) - set(DEFAULT_REGISTRIES.aberrations['zernike'].params)
        if unknown:
            raise ValueError(f'{source}: unsupported aberration coefficients: {unknown}')
        changes[('aberrations', 'active')] = bool(active and aberrations)
        changes.update({('aberrations', 'zernike', 'params', p): v for p, v in aberrations.items()})
        corrections = section.get('correction_options') or {}
        if set(corrections) - {'apply_correction_pattern', 'apply_twopi_value'}:
            raise ValueError(f'{source}: unsupported correction options')
        changes[('corrections', 'active')] = True
        for name in ('apply_correction_pattern', 'apply_twopi_value'):
            changes[('corrections', name)] = corrections.get(name, True)
        changes[('cgh', 'active')] = False
        runtime.apply_section_topology(key, {
            'patterns': GroupTopology(enabled=True, item_keys=tuple(patterns)),
            'aberrations': GroupTopology(enabled=True, item_keys=('zernike',)),
            'cgh': GroupTopology(enabled=True, item_keys=()),
        })
        runtime.apply_section_patch(key, changes, use_workspace_corrections=True)
        title = (params.get('tab_names') or {}).get(key)
        if title:
            runtime.set_section_presentation(key, SectionPresentation(title=str(title)))
    config = runtime.create_config()
    if old_frame is None:
        plan.note(f'WARNING: {source}: no saved legacy frame to verify.', frame_warning=True)
    elif not np.array_equal(old_frame, config.final_eightbit):
        delta = np.abs(old_frame.astype(np.int16) - config.final_eightbit.astype(np.int16))
        plan.note(f'WARNING: {source}: {np.count_nonzero(delta)}/{delta.size} pixels changed; '
                  f'max absolute difference {delta.max()} gray levels.', frame_warning=True)
    else:
        plan.note(f'Frame identical: {source}')
    staged = plan.stage / 'configs' / definition.identity.serial_number / destination.name
    store = SLMConfigStore(staged.parent, DEFAULT_REGISTRIES)
    saved = store.save(staged, config, info=f'Migrated from pre-SLMCore ImSwitch\n\n{info}')
    loaded, warnings = store.load(saved.path)
    if warnings or not np.array_equal(loaded.final_eightbit, config.final_eightbit):
        raise RuntimeError(f'{source}: SLMCore reload failed validation: {warnings}')
    if loaded.identity != config.identity or loaded.geometry != config.geometry:
        raise RuntimeError(f'{source}: identity/geometry changed on reload')
    # Strictly reconstruct editable state using the same workspace correction
    # provider; the compiled frame alone is not evidence of a complete load.
    verifier = SLMRuntime(identity=definition.identity, geometry=definition.geometry,
                          section_geometries=sections, registries=DEFAULT_REGISTRIES,
                          correction_provider=provider)
    report = verifier.load_config(loaded, require_complete=True)
    if report.failed_sections or not np.array_equal(verifier.create_config().final_eightbit, config.final_eightbit):
        raise RuntimeError(f'{source}: strict runtime reload changed the configuration')
    plan.add(destination, staged)
    if destination != source:
        plan.add(source, None)
    return True


def build_plan(workspace, stage):
    plan = Plan(workspace, stage)
    devices = {}  # serial -> definition, correction source paths
    documents = {}
    entries = []
    for path in setup_paths(workspace):
        data = read_json(path)
        for block in (data.get('slms') or {}, (data.get('disabledDevices') or {}).get('slms') or {}):
            for key, legacy in block.items():
                converted = convert_device(key, legacy)
                if converted is None:
                    continue
                result, definition = converted
                serial = definition.identity.serial_number
                old_startup = (legacy.get('managerProperties') or {}).get('startConfig')
                if old_startup and _basename(old_startup) != old_startup:
                    expected = workspace / 'imcontrol_slm' / 'configs' / serial / _basename(old_startup)
                    if Path(old_startup).resolve() != expected.resolve():
                        raise ValueError(f'{key}: startup config outside managed folder: {old_startup}')
                sources = _correction_sources(workspace, definition, legacy)
                signature = (definition.identity.key, definition.geometry, dict(definition.section_geometries),
                             {name: digest(file) for name, file in sources.items()})
                if serial in devices and devices[serial][2] != signature:
                    raise ValueError(f'{serial}: setups disagree on SLM name, geometry or correction resources')
                devices.setdefault(serial, (definition, sources, signature))
                if legacy.get('widgetOptions'):
                    plan.note(f'{path}: {key}: legacy widgetOptions UI layout retired; preserved in backup.')
                block[key] = result
                entries.append((key, serial, result))
                documents[path] = data
    config_names = {}
    for serial, (definition, sources, _) in devices.items():
        provider = stage_corrections(plan, definition, sources)
        directory = workspace / 'imcontrol_slm' / 'configs' / serial
        names = {}
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if not path.is_file() or path.suffix.lower() not in CONFIG_SUFFIXES:
                    continue
                safe_path(workspace, path.relative_to(workspace))
                destination = path.with_suffix('.h5') if path.suffix.lower() == '.json' else path
                if destination != path and destination.exists():
                    raise ValueError(f'Legacy JSON destination collision: {destination}')
                if convert_config(plan, path, definition, provider, destination):
                    names[path.name] = destination.name
        config_names[serial] = names
    by_key = {}
    for key, serial, entry in entries:
        by_key.setdefault(key, set()).add(serial)
        startup = entry['startup_preferences'].get('startup_config')
        if startup:
            if startup not in config_names[serial]:
                raise ValueError(f'{key}: startup configuration not migrated: {startup}')
            entry['startup_preferences']['startup_config'] = config_names[serial][startup]
    for path, data in documents.items():
        plan.json(path, data)
    # Setup Modes store names/paths plus synthetic legacy widget keys. Rewrite
    # only the SLM component and its item scopes; preserve all other components.
    if devices:
        # The old widget used cleaned device names for its semantic IDs. Seed
        # this mapping even for groups that do not yet contain any presets.
        aliases = {}
        for key in by_key:
            cleaned = re.sub(r'_+', '_', re.sub(r'[^0-9a-zA-Z_ \-]', '', key)
                             .replace(' ', '_').replace('-', '_')).lower()
            aliases.setdefault(f'slm/{cleaned}/config', set()).add(f'slm/{key}/config')
            aliases.setdefault(f'slm/{key}/config', set()).add(f'slm/{key}/config')
        directory = workspace / 'imcontrol_setup_modes'
        if directory.is_dir():
            for path in sorted(directory.glob('*.json')):
                data = read_json(path)
                if migrate_mode(data, by_key, config_names, workspace, aliases=aliases):
                    plan.json(path, data)
        # WidgetStatePersistence saves each named snapshot in a component-specific
        # directory, with the SLM component directly under the envelope's state.
        directory = workspace / 'imcontrol_widget_states' / 'SLMs'
        if directory.is_dir():
            for path in sorted(directory.glob('*.json')):
                safe_path(workspace, path.relative_to(workspace))
                data = read_json(path)
                changed, _ = migrate_slm_references(
                    data.get('state'), by_key, config_names, workspace,
                    label=f'SLM widget state {path.name}', aliases=aliases,
                )
                if changed:
                    plan.json(path, data)
        path = workspace / 'imcontrol_setup_mode_groups.json'
        if path.is_file():
            safe_path(workspace, path.relative_to(workspace))
            data = read_json(path)
            if migrate_group_ownership(data, aliases):
                plan.json(path, data)
    return plan


def migrate_group_ownership(data, aliases):
    """Keep group permissions aligned with the canonical preset item IDs."""
    changed = False
    for group in data.get('groups', []):
        scope = (group.get('ownedState') or {}).get('SLMs')
        if not isinstance(scope, dict) or scope.get('kind') != 'items':
            continue
        items = scope.get('items')
        if not isinstance(items, list):
            continue
        converted = []
        for item in items:
            candidates = aliases.get(item, {item})
            if len(candidates) != 1:
                raise ValueError(f'Setup Mode group {group.get("id")}: '
                                 f'ambiguous SLM item {item}: {sorted(candidates)}')
            converted.append(next(iter(candidates)))
        if converted != items:
            scope['items'] = list(dict.fromkeys(converted))
            changed = True
    return changed


def migrate_slm_references(component, by_key, config_names, workspace, *, label, aliases=None):
    """Convert legacy references; map empty configuration items to None."""
    if not isinstance(component, dict) or not isinstance(component.get('slms'), dict):
        return False, {}
    changed = False
    entries = component['slms']
    remap = {}
    for old_key, entry in list(entries.items()):
        if not isinstance(entry, dict):
            continue
        key = entry.get('slmName') or old_key
        if key not in by_key:
            continue
        name = entry.get('configName') or _basename(entry.get('configPath') or '')
        old_item = f'slm/{old_key}/config'
        new_item = f'slm/{key}/config'
        if aliases is not None:
            aliases.setdefault(old_item, set()).add(new_item)
        if name:
            matches = [serial for serial in by_key[key] if name in config_names[serial]]
            if len(matches) != 1:
                raise ValueError(f'{label}: ambiguous or missing SLM config for {key}/{name}')
            serial = matches[0]
            old_path = entry.get('configPath')
            expected = workspace / 'imcontrol_slm' / 'configs' / serial / name
            if old_path and (_basename(old_path) != name or
                             (Path(old_path).is_file() and Path(old_path).resolve() != expected.resolve())):
                raise ValueError(f'{label}: conflicting config reference {old_path}')
            new_name = config_names[serial][name]
            new_path = str(workspace / 'imcontrol_slm' / 'configs' / serial / new_name)
            if entry.get('configName') != new_name or entry.get('configPath') != new_path:
                entry.update(configName=new_name, configPath=new_path)
                changed = True
        elif 'configName' in entry or 'configPath' in entry:
            # The legacy Setup Mode treated a null reference as a no-op. The
            # new controller interprets the presence of either key as a load.
            entry.pop('configName', None)
            entry.pop('configPath', None)
            remap[old_item] = None
            remap[new_item] = None
            changed = True
        if old_key != key:
            if key in entries:
                raise ValueError(f'{label}: conflicting SLM key {key}')
            entries[key] = entries.pop(old_key)
            remap.setdefault(old_item, new_item)
            changed = True
    return changed, remap


def migrate_mode(data, by_key, config_names, workspace, *, aliases=None):
    component = (data.get('state') or {}).get('SLMs')
    changed, remap = migrate_slm_references(
        component, by_key, config_names, workspace,
        label=f'Setup Mode {data.get("name")}', aliases=aliases,
    )
    if remap:
        scopes = data.get('controlScopes') or {}
        scope = scopes.get('SLMs')
        if isinstance(scope, dict) and scope.get('kind') == 'items' and isinstance(scope.get('items'), list):
            items = [remap.get(item, item) for item in scope['items']]
        elif None in remap.values():
            # Whole-component presets inherit explicit group permissions. A
            # null reference must not turn into a missing selected value when
            # the group owns that SLM. Pre-SLMCore only captured config items.
            items = [f'slm/{key}/config' for key, entry in component['slms'].items()
                     if isinstance(entry, dict) and (entry.get('configName') or entry.get('configPath'))]
        else:
            return changed
        items = list(dict.fromkeys(item for item in items if item is not None))
        if items:
            scopes['SLMs'] = {**(scope or {}), 'kind': 'items', 'items': items}
            data['controlScopes'] = scopes
        else:
            # No selected SLM control remains. Keep dormant payload metadata,
            # but do not fall back to group-wide ownership.
            included = data.get('includedComponents', list((data.get('state') or {})))
            data['includedComponents'] = [name for name in included or [] if name != 'SLMs']
            scopes.pop('SLMs', None)
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=default_workspace())
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--dry-run', action='store_true')
    operation.add_argument('--apply', action='store_true')
    operation.add_argument('--restore', type=Path, metavar='BACKUP')
    args = parser.parse_args(argv)
    try:
        workspace = args.workspace.expanduser().resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError(f'Not a workspace directory: {workspace}')
        if args.restore:
            restore_backup(workspace, args.restore.expanduser())
            print(f'Restored: {args.restore}. Use the pre-SLMCore ImSwitch version.')
            return 0
        try:
            import slmcore  # noqa: F401
        except ImportError as error:
            raise RuntimeError('Install slmcore-microscopy[qt]==0.2.0 in this environment first.') from error
        with tempfile.TemporaryDirectory(prefix='imswitch-slmcore-migration-') as temporary:
            plan = build_plan(workspace, Path(temporary))
            plan.show()
            if plan.has_frame_warnings:
                print('WARNING: Legacy frame differences or missing reference frames do not block '
                      'migration. Verify the migrated optical patterns before acquisition.')
            if args.dry_run:
                print('Dry run: workspace unchanged.')
                return 0
            backup = apply_plan(plan)
            print(f'Migration complete. Backup: {backup}' if backup else 'Nothing to migrate.')
        return 0
    except Exception as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
