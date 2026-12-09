"""Pure grouped scan snapshots, including geometry-dependent digital counts."""
from copy import deepcopy

import pytest
from imswitch.imcontrol.controller import scan_setup_groups as groups


def snapshot(step=1., dwell=.01, targets=None):
    return {
        'controller': 'ScanControllerSimpleMoNaLISA', 'scanWidgetType': 'ScanWidgetAdvanced',
        'analogParameterDict': {
            'target_device': ['X', 'Y'], 'axis_length': [10., 20.],
            'axis_step_size': [step, step], 'axis_centerpos': [0., 0.],
            'axis_startpos': [[0.], [0.]], 'scan_dim_target_device': ['X', 'Y'],
            'sequence_time': dwell, 'phase_delay': 0., 'd3step_delay': .002,
        },
        'digitalParameterDict': {
            'target_device': targets or ['405'], 'sequence_time': dwell,
            'Nx': round(10 / step), 'Ny': round(20 / step), 'n_linesteps': 2,
            'pulse_starts_s': {'405': [[.001], []]},
            'pulse_ends_s': {'405': [[.002], []]},
            'linestep_enable': {'405': [True, False]}, 'advanced_mode': True,
            'advanced_sequence_rows': [[], []],
        },
        'positionersScan': ['X', 'Y'], 'mode': {'repeatEnabled': False, 'scanMode': True},
        'cloak': {'page': 'simple', 'monalisa': {'profileId': 'profile'}},
    }


def test_pulse_only_replaces_complete_timing_preserving_geometry():
    saved, live = snapshot(.5, .02), snapshot(2., .01)
    before = deepcopy(live)
    saved['digitalParameterDict']['advanced_sequence_rows'] = [[{'new': True}]]
    saved['cloak']['monalisa']['profileId'] = 'another'
    pulse = groups.project(saved, [groups.PULSES])
    assert 'Nx' not in pulse['digitalParameterDict']
    assert 'positionersScan' not in pulse
    merged = groups.merge(live, pulse, [groups.PULSES], for_apply=True)
    assert merged['analogParameterDict']['axis_step_size'] == [2., 2.]
    assert merged['digitalParameterDict']['Nx'] == 5
    assert merged['digitalParameterDict']['Ny'] == 10
    assert merged['analogParameterDict']['sequence_time'] == .02
    assert merged['digitalParameterDict']['sequence_time'] == .02
    assert merged['digitalParameterDict']['advanced_sequence_rows'] == [[{'new': True}]]
    assert merged['cloak'] == saved['cloak']
    assert live == before
    assert groups.MARKER not in merged


def test_geometry_only_rebuilds_counts_but_keeps_current_pulses_and_profile():
    saved, live = snapshot(.5, .02), snapshot(2., .01)
    saved['cloak']['monalisa']['profileId'] = 'another'
    geometry = groups.project(saved, [groups.GEOMETRY])
    merged = groups.merge(live, geometry, [groups.GEOMETRY], for_apply=True)
    assert merged['digitalParameterDict']['Nx'] == 20
    assert merged['digitalParameterDict']['Ny'] == 40
    assert groups.group_values(merged)[groups.PULSES] == groups.group_values(live)[groups.PULSES]
    assert merged['cloak'] == live['cloak']


def test_different_geometry_does_not_change_pulse_comparison():
    assert groups.group_values(snapshot(.5))[groups.PULSES] == groups.group_values(snapshot(2.))[groups.PULSES]


def test_manager_add_remove_and_update_keep_explicit_scope():
    saved, live = snapshot(.5, .02), snapshot(2., .01)
    only_geometry = groups.project(saved, [groups.GEOMETRY])
    only_pulses = groups.project(live, [groups.PULSES])
    both = groups.merge(only_geometry, only_pulses, [groups.PULSES])
    assert both[groups.MARKER] == [groups.GEOMETRY, groups.PULSES]
    assert groups.group_values(both)[groups.GEOMETRY] == groups.group_values(saved)[groups.GEOMETRY]
    assert groups.project(both, [groups.PULSES]) == only_pulses


def test_mode_only_preserves_program_geometry_and_provenance():
    saved, live = snapshot(.5, .02), snapshot(2., .01)
    saved['mode']['repeatEnabled'] = True
    merged = groups.merge(live, groups.project(saved, [groups.MODE]), [groups.MODE], for_apply=True)
    assert merged == {**live, 'mode': saved['mode']}


def test_incompatible_controller_and_missing_group_refused():
    state = snapshot()
    source = groups.project(state, [groups.PULSES])
    with pytest.raises(ValueError, match='same scan'):
        groups.merge({**state, 'controller': 'Other'}, source, [groups.PULSES], for_apply=True)
    with pytest.raises(ValueError, match='Missing saved'):
        groups.merge(state, source, [groups.MODE], for_apply=True)
    with pytest.raises(ValueError, match='recreate'):
        groups.project(state, ['axis/X/axis_length'])


def test_axis_traversal_orders_are_optional_geometry_and_reset_with_forward_geometry():
    ordered, forward = snapshot(), snapshot()
    ordered['analogParameterDict']['axis_order'] = ['serpentine', 'interleave:2']
    geometry = groups.project(ordered, [groups.GEOMETRY])
    pulses = groups.project(ordered, [groups.PULSES])
    assert geometry['analogParameterDict']['axis_order'] == ['serpentine', 'interleave:2']
    assert 'axis_order' not in pulses['analogParameterDict']
    assert groups.group_values(ordered)[groups.PULSES] == groups.group_values(forward)[groups.PULSES]
    result = groups.merge(forward, geometry, [groups.GEOMETRY], for_apply=True)
    assert result['analogParameterDict']['axis_order'] == ['serpentine', 'interleave:2']
    result = groups.merge(ordered, groups.project(forward, [groups.GEOMETRY]),
                          [groups.GEOMETRY], for_apply=True)
    assert 'axis_order' not in result['analogParameterDict']
    geometry['analogParameterDict']['axis_order'] = ['serpentine']
    with pytest.raises(ValueError, match='traversal orders'):
        groups.merge(forward, geometry, [groups.GEOMETRY], for_apply=True)


@pytest.mark.parametrize('metadata', [
    {'requiredFeatures': {'tFrames': '10 T frames'}},
    {'requiredFeatures': ['tFrames']},
    {'requiredFeatures': None},
    {'timingPolicy': 'unrecognized-policy'},
])
def test_grouped_capture_and_application_refuse_invalid_metadata(metadata):
    state = snapshot()
    with pytest.raises(ValueError):
        groups.project({**state, **metadata}, [groups.MODE])
    source = groups.project(state, [groups.MODE])
    before = deepcopy(state)
    with pytest.raises(ValueError):
        groups.merge(state, {**source, **metadata}, [groups.MODE], for_apply=True)
    with pytest.raises(ValueError):
        groups.merge({**state, **metadata}, source, [groups.MODE], for_apply=True)
    with pytest.raises(ValueError):
        groups.merge(source, {**source, **metadata}, [groups.MODE])
    assert state == before


def test_grouped_drafts_preserve_valid_timing_metadata_until_native_application():
    saved = {**snapshot(), 'timingPolicy': 'strict-v1'}
    current = {**snapshot(), 'timingPolicy': 'advanced-compatible-v1'}
    geometry = groups.project(saved, [groups.GEOMETRY])
    assert geometry['timingPolicy'] == 'strict-v1'
    pulses = groups.project(current, [groups.PULSES])
    draft = groups.merge(geometry, pulses, [groups.PULSES])
    assert draft['timingPolicy'] == 'advanced-compatible-v1'
    assert groups.project(draft, [groups.GEOMETRY])['timingPolicy'] == draft['timingPolicy']
