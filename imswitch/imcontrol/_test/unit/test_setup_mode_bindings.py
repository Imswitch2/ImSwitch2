"""Pure binding semantics; no component hardware or Qt calls."""
import math

import pytest

from imswitch.imcontrol.controller.setup_mode_bindings import (
    BindingSpec, ComparisonStatus, ReferenceUnavailable, aggregateComparisons,
    captureBinding, compareBinding, compareBindings, normalizeBinding, resolveBinding,
)


def resolver(presets):
    def resolve(name):
        if name not in presets:
            raise ReferenceUnavailable(f'{name} is unavailable')
        return presets[name]
    return resolve


def test_fixed_default_and_explicit_follow_capture():
    presets = {'A': 45, 'B': 90}
    spec = BindingSpec(resolver(presets))
    assert captureBinding(45, spec) == {'kind': 'fixed', 'value': 45}
    followed = captureBinding(30, spec, kind='follow', reference='A')
    assert followed == {'kind': 'follow', 'reference': 'A', 'fallback': 45}
    presets['A'] = 50
    assert resolveBinding(followed, spec).value == 50
    assert followed['fallback'] == 45
    assert captureBinding(30, spec, previousBinding=followed)['fallback'] == 50
    assert captureBinding(30, spec, previousBinding=followed, kind='fixed') == {
        'kind': 'fixed', 'value': 30}
    assert captureBinding(30, spec, previousBinding=followed, reference='B') == {
        'kind': 'follow', 'reference': 'B', 'fallback': 90}


def test_missing_reference_preserves_fallback_and_recovery():
    presets = {'A': {'488': 50}}
    spec = BindingSpec(resolver(presets))
    binding = captureBinding({}, spec, kind='follow', reference='A')
    presets['A']['488'] = 70
    assert binding['fallback'] == {'488': 50}
    del presets['A']
    result = resolveBinding(binding, spec)
    assert result.available and result.warnings and result.value == {'488': 50}
    result.value['488'] = 100
    assert binding['fallback'] == {'488': 50}
    assert captureBinding({'488': 20}, spec, previousBinding=binding) == binding
    assert compareBinding(binding, {'488': 50}, spec).status == ComparisonStatus.UNVERIFIED
    assert compareBindings(binding, {'kind': 'fixed', 'value': {'488': 60}}, spec).status == ComparisonStatus.MISMATCH
    presets['A'] = {'488': 80}
    assert compareBinding(binding, {'488': 80}, spec).status == ComparisonStatus.MATCH


def test_missing_legacy_fallback_and_invalid_reference_do_not_invent_values():
    spec = BindingSpec(resolver({}))
    old = {'kind': 'follow', 'reference': 'A'}
    assert not resolveBinding(old, spec).available
    assert captureBinding(5, spec, previousBinding=old) == old
    with pytest.raises(ReferenceUnavailable):
        captureBinding(5, spec, kind='follow', reference='A')
    with pytest.raises(ValueError):
        normalizeBinding({'kind': 'fixed', 'value': 1, 'fallback': 2})
    def invalid(_):
        raise ValueError('Invalid preset')
    assert not resolveBinding({**old, 'fallback': 5}, BindingSpec(invalid)).available
    def positive(value):
        if value <= 0:
            raise ValueError('unsafe value')
        return value
    assert not resolveBinding({**old, 'fallback': -1}, BindingSpec(resolver({}), positive)).available


def test_comparison_tolerance_context_and_aggregation():
    spec = BindingSpec(resolver({'A': 45}), float,
                       lambda a, b: math.isclose(a, b, abs_tol=0.1))
    other = BindingSpec(resolver({'A': 90}), float, spec.valuesEqual)
    follow = {'kind': 'follow', 'reference': 'A', 'fallback': 30}
    fixed = {'kind': 'fixed', 'value': 45.05}
    assert compareBindings(follow, fixed, spec).status == ComparisonStatus.MATCH
    assert compareBindings(follow, follow, spec, secondSpec=other).status == ComparisonStatus.MISMATCH
    match = compareBinding(follow, 45.05, spec)
    mismatch = compareBinding(follow, 46, spec)
    unknown = compareBinding(follow, 'invalid', spec)
    assert aggregateComparisons([match]) == 'applied'
    assert aggregateComparisons([match, unknown]) == 'unverified'
    assert aggregateComparisons([mismatch, unknown]) == 'modified'
    assert aggregateComparisons([]) == 'unverified'


def test_shared_capture_metadata_and_ownership_filtering():
    from types import SimpleNamespace
    from imswitch.imcontrol.controller.setup_mode_bindings import (
        BindingItem, bindingCaptureOptions, scopeCaptureOptions,
    )
    specs = [SimpleNamespace(id='roi', label='ROI', section='CAM', editor={
        'binding': True, 'choices': [{'label': 'Small', 'value': 'small'}]}),
        SimpleNamespace(id='angle', label='Angle', section=None,
                        editor={'binding': True, 'choices': []}),
        SimpleNamespace(id='exposure', label='Exposure', section='CAM', editor={'kind': 'float'})]
    new = bindingCaptureOptions(specs)
    assert [(i['id'], i['kind']) for i in new['items']] == [('roi', 'fixed'), ('angle', 'fixed')]
    old = {'roi': BindingItem({'kind': 'follow', 'reference': 'deleted', 'fallback': [0, 0, 64, 64]},
                              BindingSpec(resolver({})))}
    update = bindingCaptureOptions(specs, old)
    assert update['items'][0]['reference'] == 'deleted'
    assert update['items'][0]['kind'] == 'follow'
    assert scopeCaptureOptions(update, {'kind': 'items', 'items': ['exposure']}) is None
    allowed = scopeCaptureOptions(update, {'kind': 'items', 'items': ['roi', 'angle']}, presentItems={'roi'})
    assert [i['id'] for i in allowed['items']] == ['roi']
    assert scopeCaptureOptions({'kind': 'power_bindings'}, {'kind': 'items', 'items': ['laser/488/live_power']}) is None
    assert scopeCaptureOptions({'kind': 'power_bindings'}, {'kind': 'all'}) == {'kind': 'power_bindings'}


def test_snapshot_group_capture_options_respect_scope():
    from imswitch.imcontrol.controller.setup_mode_bindings import scopeCaptureOptions
    options = {'kind': 'snapshot_groups', 'allowAll': True, 'items': [
        {'id': 'scan/geometry', 'label': 'Geometry'}, {'id': 'scan/pulses', 'label': 'Pulses'}]}
    assert scopeCaptureOptions(options, {'kind': 'all'}) == options
    scoped = scopeCaptureOptions(options, {'kind': 'items', 'items': ['scan/pulses']})
    assert scoped['allowAll'] is False
    assert [row['id'] for row in scoped['items']] == ['scan/pulses']
    assert scopeCaptureOptions(options, {'kind': 'items', 'items': ['obsolete']}) is None
    assert options['allowAll'] is True
