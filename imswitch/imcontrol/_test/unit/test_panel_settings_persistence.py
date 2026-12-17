"""Tiling and Timelapse remember their settings (they were lost at every restart)."""
from imswitch.imcommon.model.WidgetStatePersistence import WidgetStatePersistence
from imswitch.imcontrol.controller._panel_settings import PanelSettingsAdapter


def test_round_trip_through_the_registry_and_a_bad_field_does_not_stop_the_rest(tmp_path):
    values = {'a': 1, 'b': 'x', 'c': 3}

    def bad(_value):
        raise ValueError('nope')

    adapter = PanelSettingsAdapter('Demo', {
        'a': (lambda: values['a'], lambda v: values.__setitem__('a', v)),
        'b': (lambda: values['b'], bad),
        'c': (lambda: values['c'], lambda v: values.__setitem__('c', v)),
    })
    persistence = WidgetStatePersistence()
    persistence._WidgetStatePersistence__stateDirOverride = str(tmp_path)
    persistence.register('Demo', adapter)
    assert persistence.saveWidgetState('Demo', 'default')
    values.update(a=0, c=0)
    persistence.loadWidgetState('Demo', 'default')
    assert values == {'a': 1, 'b': 'x', 'c': 3}
    assert adapter.applyComponentState({'b': 1}, applyMode=None)[0].startswith('Demo: could not restore b')
