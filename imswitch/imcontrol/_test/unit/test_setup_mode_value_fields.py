"""Pure compact/detail presentation for compound Setup Mode values."""
from imswitch.imcontrol.controller.setup_mode_value_fields import formatCompoundValue


def test_enable_summary_and_details():
    spec = {'summary': 'on_off', 'fields': [{'key': 'a', 'label': 'Laser A', 'kind': 'bool'}]}
    value = {'a': True, 'b': False}
    assert formatCompoundValue(value, spec, compact=True) == '1 ON · 1 OFF'
    assert formatCompoundValue(value, spec) == 'Laser A: ON, b: OFF'


def test_compound_numeric_units_and_unknown_keys():
    spec = {'countLabel': 'lasers', 'fields': [{'key': 'a', 'label': 'A', 'unit': ' mW'}]}
    value = {'a': 12.345678901, 'retired': 3}
    assert formatCompoundValue(value, spec, compact=True) == '2 lasers'
    assert formatCompoundValue(value, spec) == 'A: 12.345678901 mW, retired: 3'


def test_generic_fields_support_mixed_scan_parameters():
    spec = {'fields': [{'key': 'step', 'label': 'Step', 'unit': ' nm'},
                       {'key': 'mode', 'choices': [{'value': 'xy', 'label': 'XY scan'}]}]}
    assert formatCompoundValue({'step': 35, 'mode': 'xy', 'save': True}, spec) == 'Step: 35 nm, mode: XY scan, save: ON'
    assert formatCompoundValue(None, spec) == '—'
