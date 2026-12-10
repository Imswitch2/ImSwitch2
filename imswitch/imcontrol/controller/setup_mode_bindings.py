"""Opt-in Setup Mode binding semantics, independent of Qt and hardware.

Component adapters supply reference resolution (in the relevant application or
comparison context), normalization, and equality. Startup state is not a binding
payload. Only explicit capture/editor operations write definitions or fallbacks.
"""
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from operator import eq
from typing import Callable


def _identity(value):
    return value


class ReferenceUnavailable(ValueError):
    """The referenced value is missing; a saved fallback may be used.

    Do not raise this for malformed or unsafe values: those must not silently
    fall back. Component application must still validate and enforce safety.
    """


@dataclass(frozen=True)
class BindingSpec:
    resolveReference: Callable[[str], object]
    normalizeValue: Callable[[object], object] = _identity
    valuesEqual: Callable[[object, object], bool] = eq


@dataclass(frozen=True)
class BindingItem:
    """One saved semantic item and its context-specific adapter."""
    binding: dict
    spec: BindingSpec


@dataclass(frozen=True)
class EffectiveValue:
    value: object = None
    available: bool = True
    warnings: tuple[str, ...] = ()
    reason: str = ''


class ComparisonStatus(str, Enum):
    MATCH = 'match'
    MISMATCH = 'mismatch'
    UNVERIFIED = 'unverified'


@dataclass(frozen=True)
class ComparisonResult:
    status: ComparisonStatus
    expected: EffectiveValue
    actual: EffectiveValue
    reason: str = ''


def normalizeBinding(binding):
    """Validate the canonical envelope and detach it from caller-owned data.

    A missing fallback is accepted only for reading adapted legacy definitions.
    Native legacy schemas are translated by their component adapters.
    """
    if not isinstance(binding, dict):
        raise ValueError('Expected a binding dictionary')
    kind = binding.get('kind')
    if kind == 'fixed' and set(binding) == {'kind', 'value'}:
        return deepcopy(binding)
    if (kind == 'follow' and set(binding) in (
            {'kind', 'reference'}, {'kind', 'reference', 'fallback'})
            and isinstance(binding['reference'], str) and binding['reference'].strip()):
        return deepcopy(binding)
    raise ValueError('Expected a fixed value or a Follow reference with optional legacy fallback')


def resolveBinding(binding, spec):
    """Resolve without changing the binding; warn explicitly on fallback use."""
    try:
        binding = normalizeBinding(binding)
        if binding['kind'] == 'fixed':
            return EffectiveValue(spec.normalizeValue(binding['value']))
        reference = binding['reference']
        try:
            value = spec.resolveReference(reference)
        except ReferenceUnavailable as exc:
            reason = str(exc) or f'Reference "{reference}" is unavailable'
            if 'fallback' not in binding:
                return EffectiveValue(available=False, reason=f'{reason}; no saved fallback')
            value = spec.normalizeValue(binding['fallback'])
            return EffectiveValue(value, warnings=(f'{reason}; using saved fallback value.',))
        return EffectiveValue(spec.normalizeValue(deepcopy(value)))
    except Exception as exc:
        return EffectiveValue(available=False, reason=str(exc) or type(exc).__name__)


def captureBinding(currentValue, spec, *, previousBinding=None, kind=None, reference=None):
    """New defaults to Fixed; Update defaults to the previous binding.

    Following captures the *reference* value, not the live value. An existing
    missing reference retains its fallback (or its unresolved legacy envelope).
    Choosing a new missing reference fails instead of inventing a fallback.
    """
    previous = normalizeBinding(previousBinding) if previousBinding is not None else None
    kind = kind if kind is not None else (previous['kind'] if previous else 'fixed')
    if kind == 'fixed':
        if reference is not None:
            raise ValueError('Fixed binding cannot have a reference')
        return {'kind': 'fixed', 'value': deepcopy(spec.normalizeValue(deepcopy(currentValue)))}
    if kind != 'follow':
        raise ValueError(f'Unknown binding kind: {kind}')
    if reference is None and previous and previous['kind'] == 'follow':
        reference = previous['reference']
    binding = normalizeBinding({'kind': 'follow', 'reference': reference})
    try:
        value = spec.resolveReference(reference)
    except ReferenceUnavailable:
        if previous and previous['kind'] == 'follow' and previous['reference'] == reference:
            return previous
        raise
    binding['fallback'] = deepcopy(spec.normalizeValue(deepcopy(value)))
    return binding


def compareEffectiveValues(expected, actual, *, valuesEqual=eq, allowFallback=False):
    """Compare known effective values; fallbacks cannot certify live status.

    Conflict detection may compare known fallback targets since they are what
    would be applied. Unknown targets never create definite conflicts.
    """
    if not expected.available or not actual.available:
        return ComparisonResult(ComparisonStatus.UNVERIFIED, expected, actual,
                                expected.reason or actual.reason)
    if not allowFallback and (expected.warnings or actual.warnings):
        return ComparisonResult(ComparisonStatus.UNVERIFIED, expected, actual,
                                '; '.join(expected.warnings + actual.warnings))
    try:
        status = (ComparisonStatus.MATCH if valuesEqual(expected.value, actual.value)
                  else ComparisonStatus.MISMATCH)
    except Exception as exc:
        return ComparisonResult(ComparisonStatus.UNVERIFIED, expected, actual, str(exc))
    return ComparisonResult(status, expected, actual)


def observeValue(value, spec=None):
    """Normalize raw readback without interpreting it as a saved binding."""
    try:
        value = deepcopy(value)
        return EffectiveValue(spec.normalizeValue(value) if spec else value)
    except Exception as exc:
        return EffectiveValue(available=False, reason=str(exc))


def compareBinding(binding, actualValue, spec):
    return compareEffectiveValues(resolveBinding(binding, spec),
                                  observeValue(actualValue, spec),
                                  valuesEqual=spec.valuesEqual)


def compareBindings(first, second, spec, *, secondSpec=None):
    """Compare independently resolved targets (potentially different contexts)."""
    other = secondSpec if secondSpec is not None else spec
    return compareEffectiveValues(resolveBinding(first, spec), resolveBinding(second, other),
                                  valuesEqual=other.valuesEqual, allowFallback=True)


def aggregateComparisons(results):
    """A verified mismatch takes precedence over unavailable observations."""
    statuses = {result.status for result in results}
    if ComparisonStatus.MISMATCH in statuses:
        return 'modified'
    if not statuses or ComparisonStatus.UNVERIFIED in statuses:
        return 'unverified'
    return 'applied'


def legacyBinding(binding, *, valueKey, referenceKey):
    """Translate the old per-component envelopes at the persistence boundary."""
    if not isinstance(binding, dict):
        raise ValueError('Expected a binding dictionary')
    if binding.get('kind') == 'fixed' and valueKey in binding:
        return normalizeBinding({'kind': 'fixed', 'value': binding[valueKey]})
    if binding.get('kind') == 'follow' and referenceKey in binding:
        result = {'kind': 'follow', 'reference': binding[referenceKey]}
        if 'fallback' in binding:
            result['fallback'] = binding['fallback']
        return normalizeBinding(result)
    return normalizeBinding(binding)


def legacyBindingView(binding, *, valueKey, referenceKey):
    """Temporary projection for the existing Manager editors (Patch 3)."""
    binding = normalizeBinding(binding)
    if binding['kind'] == 'fixed':
        return {'kind': 'fixed', valueKey: binding['value']}
    return {'kind': 'follow', referenceKey: binding['reference']}


def editBinding(binding, spec, *, previousBinding=None):
    """Explicit editor action: validate and snapshot the selected reference."""
    binding = normalizeBinding(binding)
    if binding['kind'] == 'fixed':
        return captureBinding(binding['value'], spec, kind='fixed')
    return captureBinding(None, spec, previousBinding=previousBinding,
                          kind='follow', reference=binding['reference'])


def comparisonValues(items, observed, plain):
    """Compatibility view for the old component comparison hook. New status
    orchestration consumes BindingItems and observations directly."""
    wanted, actual = dict(plain), dict(observed)
    for key, entry in items.items():
        if key not in observed:
            continue
        result = compareBinding(entry.binding, observed[key], entry.spec)
        if result.status == ComparisonStatus.UNVERIFIED:
            actual.pop(key, None)
        else:
            wanted[key] = result.expected.value
            actual[key] = (result.expected.value if result.status == ComparisonStatus.MATCH
                           else result.actual.value)
    return wanted, actual


def unavailableBindingSpec(reason):
    """An adapter for a saved control whose device is no longer available."""
    def unavailable(_value):
        raise ValueError(reason)
    return BindingSpec(unavailable, unavailable)


def bindingCaptureOptions(items, previousBindings=None):
    """Describe explicit capture choices without reading live hardware.

    Only descriptors opting in with editor.binding participate. Binding items
    use their semantic item ID; the UI need not know the component's schema.
    """
    previousBindings = previousBindings or {}
    rows = []
    for item in items:
        editor = item.editor or {}
        if not editor.get('binding'):
            continue
        prior = previousBindings.get(item.id)
        binding = prior.binding if prior is not None else {'kind': 'fixed'}
        rows.append({
            'id': item.id,
            'label': ' — '.join(filter(None, (item.section, item.label))),
            'choices': deepcopy(editor.get('choices') or []),
            'kind': binding['kind'],
            'reference': binding.get('reference'),
        })
    return {'kind': 'bindings', 'items': rows} if rows else None


def scopeCaptureOptions(options, scope, *, presentItems=None):
    """Filter choices for a group/preset, never expand its ownership.

    Section-based capture descriptors may opt into semantic item scoping.
    """
    if not options or not scope:
        return None
    if options.get('kind') == 'snapshot_groups':
        result = deepcopy(options)
        allowed = None if scope.get('kind') == 'all' else set(scope.get('items') or [])
        result['allowAll'] = bool(result.get('allowAll') and allowed is None)
        result['items'] = [row for row in result.get('items', [])
                           if (allowed is None or row['id'] in allowed)
                           and (presentItems is None or row['id'] in presentItems)]
        return result if result['items'] else None
    if options.get('kind') == 'power_bindings':
        if not options.get('itemScoped'):
            return deepcopy(options) if scope.get('kind') == 'all' else None
        allowed = None if scope.get('kind') == 'all' else set(scope.get('items') or [])
        result = deepcopy(options)
        result['sections'] = [row for row in result.get('sections', [])
                              if (allowed is None or row['id'] in allowed)
                              and (presentItems is None or row['id'] in presentItems)]
        return result if result['sections'] else None
    if options.get('kind') != 'bindings':
        return deepcopy(options)
    allowed = None if scope.get('kind') == 'all' else set(scope.get('items') or [])
    rows = [row for row in options.get('items', [])
            if (allowed is None or row['id'] in allowed)
            and (presentItems is None or row['id'] in presentItems)]
    return {'kind': 'bindings', 'items': deepcopy(rows)} if rows else None
