"""Coarse Setup Mode snapshots, separate from ordinary scan persistence.

Only controllers with the standard geometry/timing dictionaries opt in. The
native scan payload remains authoritative; derived pixel counts are rebuilt
when combining geometry with a pulse program from another snapshot.
"""
from copy import deepcopy

from imswitch.imcontrol.model.scan_parameters import pixels_for_length_step

GEOMETRY = 'scan/geometry'
PULSES = 'scan/pulses'
MODE = 'scan/mode'
GROUPS = {
    GEOMETRY: 'Scan geometry',
    PULSES: 'Pulse sequence and timing',
    MODE: 'Scan mode',
}
MARKER = 'scanSetupGroups'
_GEOMETRY_KEYS = frozenset((
    'target_device', 'scan_dim_target_device', 'axis_length', 'axis_step_size',
    'axis_centerpos', 'axis_startpos', 'axis_order',
))
_PIXEL_KEYS = frozenset(('Nx', 'Ny'))


def _require_groups(items):
    unknown = set(items) - GROUPS.keys()
    if unknown:
        raise ValueError('Obsolete or unsupported Scan controls: '
                         + ', '.join(sorted(unknown)) + '; recreate the controls.')


def group_values(state):
    """Semantic values, excluding derived counts and Simple provenance."""
    state = state or {}
    if MARKER in state:
        _validate_metadata(state)
    allowed = state.get(MARKER, GROUPS)
    analog = state.get('analogParameterDict') or {}
    digital = state.get('digitalParameterDict') or {}
    geometry = {k: v for k, v in analog.items() if k in _GEOMETRY_KEYS}
    timing = {k: v for k, v in analog.items() if k not in _GEOMETRY_KEYS}
    pulses = {k: v for k, v in digital.items() if k not in _PIXEL_KEYS}
    values = {}
    # Legacy per-field payloads must not be mistaken for complete groups.
    complete_geometry = all(k in geometry for k in _GEOMETRY_KEYS - {'scan_dim_target_device', 'axis_order'})
    if GEOMETRY in allowed and complete_geometry and ('positionersScan' in state or 'scan_dim_target_device' in geometry):
        values[GEOMETRY] = {'analogParameterDict': geometry}
        if 'positionersScan' in state:
            values[GEOMETRY]['positionersScan'] = state['positionersScan']
    if (PULSES in allowed and 'sequence_time' in timing and
            'sequence_time' in pulses and 'target_device' in pulses):
        values[PULSES] = {'analogParameterDict': timing, 'digitalParameterDict': pulses}
    if MODE in allowed and 'repeatEnabled' in (state.get('mode') or {}):
        values[MODE] = {'mode': state['mode']}
    return deepcopy(values)


def _validate_metadata(state):
    if not isinstance(state, dict):
        raise ValueError('Saved Scan state is not a dictionary.')
    required = state.get('requiredFeatures', {})
    if not isinstance(required, dict) or required:
        raise ValueError('Grouped Scan controls cannot restore additional required features; use All settings.')
    if 'timingPolicy' in state:
        from imswitch.imcontrol.model.scan_program import resolve_policy
        resolve_policy(state['timingPolicy'])


def project(state, items):
    items = list(items)
    _require_groups(items)
    state = state or {}
    _validate_metadata(state)
    values = group_values(state)
    result = {k: deepcopy(state[k]) for k in ('controller', 'scanWidgetType', 'timingPolicy') if k in state}
    result[MARKER] = [item for item in GROUPS if item in items and item in values]
    result['analogParameterDict'] = {}
    result['digitalParameterDict'] = {}
    for item in result[MARKER]:
        for key, value in values[item].items():
            if key == 'analogParameterDict':
                result[key].update(value)
            else:
                result[key] = value
    # A pulse program may carry a Simple MoNaLISA profile identity. It is
    # provenance, not a request to follow a profile or restore its geometry.
    if PULSES in result[MARKER] and 'cloak' in state:
        result['cloak'] = deepcopy(state['cloak'])
    return result


def _rebuild_pixels(state):
    analog = state['analogParameterDict']
    digital = state['digitalParameterDict']
    axes = analog.get('scan_dim_target_device', state.get('positionersScan', []))
    devices = analog.get('target_device', [])
    for index, key in enumerate(('Nx', 'Ny')):
        if key not in digital:
            continue
        axis = axes[index] if index < len(axes) else None
        if axis in (None, 'None'):
            digital[key] = 1
        elif axis in devices:
            i = devices.index(axis)
            digital[key] = pixels_for_length_step(analog['axis_length'][i], analog['axis_step_size'][i])
        else:
            raise ValueError(f'Scan dimension {axis!r} is missing from the geometry')


def merge(base, source, items, *, for_apply=False):
    """Replace whole selected groups, never individual dependent fields."""
    items = list(items)
    _require_groups(items)
    base, source = deepcopy(base or {}), source or {}
    _validate_metadata(base)
    _validate_metadata(source)
    values = group_values(source)
    missing = set(items) - values.keys()
    if missing:
        raise ValueError('Missing saved Scan controls: ' + ', '.join(sorted(missing)))
    if for_apply:
        for key in ('controller', 'scanWidgetType'):
            if source.get(key) and base.get(key) and source[key] != base[key]:
                raise ValueError('Grouped Scan controls require the same scan controller/widget type.')
    else:
        for key in ('controller', 'scanWidgetType'):
            if key in source:
                base.setdefault(key, deepcopy(source[key]))
        # Preserve validated provenance in sparse drafts. It will be
        # recomputed from the combined native parameters at application.
        if 'timingPolicy' in source:
            base['timingPolicy'] = deepcopy(source['timingPolicy'])
    analog = base.setdefault('analogParameterDict', {})
    digital = base.setdefault('digitalParameterDict', {})
    if GEOMETRY in items:
        for key in _GEOMETRY_KEYS:
            analog.pop(key, None)
        analog.update(values[GEOMETRY]['analogParameterDict'])
        if 'positionersScan' in values[GEOMETRY]:
            base['positionersScan'] = values[GEOMETRY]['positionersScan']
        else:
            base.pop('positionersScan', None)
    if PULSES in items:
        for key in list(analog):
            if key not in _GEOMETRY_KEYS:
                del analog[key]
        analog.update(values[PULSES]['analogParameterDict'])
        # Nx/Ny belong to the combined geometry, not the captured pulse program.
        pixel_counts = {k: v for k, v in digital.items() if k in _PIXEL_KEYS}
        digital.clear()
        digital.update(values[PULSES]['digitalParameterDict'])
        digital.update(pixel_counts)
        # The saved pulse program supplies the profile/mode provenance when
        # present. The existing Simple loader verifies an exact round trip.
        # Never retain unrelated Simple provenance when the program had none.
        if 'cloak' in source:
            base['cloak'] = deepcopy(source['cloak'])
        else:
            base.pop('cloak', None)
    if MODE in items:
        base['mode'] = values[MODE]['mode']
    if for_apply:
        base.pop(MARKER, None)
        if 'timingPolicy' in source:
            base.setdefault('timingPolicy', deepcopy(source['timingPolicy']))
        if GEOMETRY in items or PULSES in items:
            devices = analog.get('target_device', [])
            if any(len(analog.get(key, [])) != len(devices) for key in
                   ('axis_length', 'axis_step_size', 'axis_centerpos', 'axis_startpos')):
                raise ValueError('Inconsistent scan geometry arrays')
            if 'axis_order' in analog and (not isinstance(analog['axis_order'], (list, tuple))
                                           or len(analog['axis_order']) != len(devices)):
                raise ValueError('Inconsistent scan axis traversal orders')
            if analog.get('sequence_time') != digital.get('sequence_time'):
                raise ValueError('Analog and digital sequence times disagree')
            _rebuild_pixels(base)
    else:
        owned = set(base.get(MARKER, group_values(base))) | set(items)
        base[MARKER] = [item for item in GROUPS if item in owned]
        # Saved grouped states never carry redundant derived counts.
        for key in _PIXEL_KEYS:
            digital.pop(key, None)
    return base
