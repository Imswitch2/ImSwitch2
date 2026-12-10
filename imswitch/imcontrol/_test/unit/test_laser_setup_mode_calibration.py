"""Saved-power parity across manual presets and Setup Mode binding sources."""
from copy import deepcopy
from dataclasses import replace

import pytest

from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.setup_mode_bindings import compareBinding, ComparisonStatus
from imswitch.imcontrol.model import LaserPowerMode, LaserPowerContext
from imswitch.imcontrol.model.calibrations import (
    CalibrationResolution, LaserPowerTable, parse_legacy_csv,
)
from .test_laser_setup_mode_v2 import _controller, _Laser


class CalibratedLaser(_Laser):
    supportsPowerCalibration = True
    rawValueUnits = 'V'

    def __init__(self, table=None, *, failed=False):
        super().__init__(units='%' if table is not None else 'V')
        self.valueRangeMax = 5
        self.powerCalibration = table
        self.failed = failed

    def usesCalibrationLookup(self):
        return self.powerCalibration is not None

    def powerCalibrationResolution(self):
        return CalibrationResolution('failed' if self.failed else
                                     'calibrated' if self.powerCalibration is not None else 'raw',
                                     self.powerCalibration)

    def driveForValue(self, value):
        return self.powerCalibration.drive_for_percent(value) if self.powerCalibration is not None else value


def _table(name, top):
    record = parse_legacy_csv(f'# setting unit: V\n# columns: setting power_W\n0 0\n{top} 1\n')
    return LaserPowerTable(replace(record, id=name), drive_unit='V')


def _state(controller, item, binding, *, enabled=False):
    state = controller._emptyGroupedLaserState()
    state['items'][item] = binding
    if enabled:
        state['items']['laser/enabled'] = {'488': True}
        state['binaryCapabilities'] = {'488': False}
    return state


@pytest.mark.parametrize('mode,context,item', [
    (LaserPowerMode.COUPLED, LaserPowerContext.LIVE, 'laser/scan'),
    (LaserPowerMode.SEPARATED, LaserPowerContext.LIVE, 'laser/live'),
    (LaserPowerMode.SEPARATED, LaserPowerContext.SCAN, 'laser/scan'),
])
@pytest.mark.parametrize('change', ['same', 'new_curve', 'removed', 'new_calibration', 'unreachable', 'failed'])
def test_saved_power_resolution_parity(mode, context, item, change):
    controller = _controller(mode)
    controller._setLaserValue = controller.setLaserValue  # mock only the actual hardware write
    controller._master.lasersManager._items = {'488': CalibratedLaser(
        None if change == 'new_calibration' else _table('A', 4))}
    old_value = 2 if change == 'new_calibration' else 50
    controller._livePowerValues['488'] = old_value
    controller._scanPowerValues['488'] = old_value
    payload = controller._serializePresetPowers(controller.makePreset(context))
    fixed = controller.prepareSetupModeState(controller.getComponentState(), selectedItems=[item])
    controller._setupInfo.laserPresets = {'P': {'context': context.value, 'powers': payload}}
    follow = controller.prepareSetupModeState(controller.getComponentState(), captureOptions={
        'sections': [{'id': item, 'bindingKind': 'preset', 'presetName': 'P'}]}, selectedItems=[item])
    assert fixed['items'][item]['value'] == payload
    assert follow['items'][item]['fallback'] == payload
    before = deepcopy((fixed, follow, payload))
    expected = {'same': 50, 'new_curve': 100 * 2 / 3, 'removed': 2,
                'new_calibration': 50, 'unreachable': None, 'failed': 2}[change]
    current = {'same': _table('A', 4), 'new_curve': _table('B', 3), 'removed': None,
               'new_calibration': _table('B', 4), 'unreachable': _table('B', 1), 'failed': None}[change]
    controller._master.lasersManager._items['488'] = CalibratedLaser(current, failed=change == 'failed')
    controller._livePowerValues['488'] = 0
    controller._scanPowerValues['488'] = 0
    action = 'value' if context is LaserPowerContext.LIVE else 'scan'
    controller._testCalls.clear()
    controller.applyPreset(controller._normalizePresetPowers(payload), context)
    manual = [c[2] for c in controller._testCalls if c[0] == action]
    assert manual == ([] if expected is None else pytest.approx([expected]))
    for saved in (fixed, follow, follow):
        controller._testCalls.clear()
        controller._livePowerValues['488'] = 0
        controller._scanPowerValues['488'] = 0
        warnings = controller.applyComponentState(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
        applied = [c[2] for c in controller._testCalls if c[0] == action]
        assert applied == pytest.approx(manual)
        assert not any(c[0] == 'active' and c[2] for c in controller._testCalls)
        if expected is not None:
            entry = controller.getSetupModeBindingItems(saved)[item]
            observed = controller.getSetupModeObservedItemValues(controller.getComponentState())[item]
            assert compareBinding(entry.binding, observed, entry.spec).status == (
                ComparisonStatus.MATCH if controller._setupInfo.laserPresets or saved is fixed
                else ComparisonStatus.UNVERIFIED)
        if saved is follow:
            controller._setupInfo.laserPresets.clear()  # second pass exercises fallback
    assert (fixed, follow, payload) == before


def test_invalid_present_reference_never_uses_valid_fallback_and_stays_dark():
    controller = _controller()
    controller._master.lasersManager._items = {'488': CalibratedLaser(_table('B', 1))}
    bad = {'value': 50, 'valueUnits': '%', 'calibration': _table('A', 4).identity(2)}
    controller._setupInfo.laserPresets = {'P': {'context': 'live', 'powers': {'488': bad}}}
    state = _state(controller, 'laser/live', {'kind': 'follow', 'reference': 'P', 'fallback': {'488': 10}}, enabled=True)
    warnings = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('outside the current calibration' in w for w in warnings)
    assert not any('using saved fallback' in w for w in warnings)
    assert not any(c[0] == 'value' or c == ('active', '488', True) for c in controller._testCalls)


def test_scan_provenance_and_fixed_edit_use_the_correct_saved_entry():
    controller = _controller()
    controller._master.lasersManager._items['488'] = CalibratedLaser(_table('A', 4))
    controller._livePowerValues['488'] = 25
    controller._scanPowerValues['488'] = 50
    raw = controller.getComponentState()
    assert raw['lasers']['488']['calibration']['driveValue'] == pytest.approx(1)
    assert raw['scanPowerProvenance']['488']['calibration']['driveValue'] == pytest.approx(2)
    saved = controller.prepareSetupModeState(raw, selectedItems=['laser/scan'])
    controller._master.lasersManager._items['488'] = CalibratedLaser(_table('B', 4))
    binding = saved['items']['laser/scan']
    edited = controller.patchSetupModeStateItemValues(saved, {'laser/scan': {'kind': 'fixed',
        'value': {'405': 2, '488': 50}}})
    assert edited['items']['laser/scan']['value']['488'] == binding['value']['488']
    assert edited['items']['laser/scan']['value']['405']['value'] == 2
    changed = controller.patchSetupModeStateItemValues(saved, {'laser/scan': {'kind': 'fixed',
        'value': {'405': 1, '488': 25}}})
    assert changed['items']['laser/scan']['value']['488']['calibration']['id'] == 'B'
    assert changed['items']['laser/scan']['value']['488']['calibration']['driveValue'] == pytest.approx(1)
