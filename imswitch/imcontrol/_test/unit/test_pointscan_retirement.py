"""The retired PointScan scan panel: a clear error naming its replacement."""

from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.SetupInfo import retiredScanWidgetTypeError
from imswitch.imcontrol.model.signaldesigners.basesignaldesigners import (
    SignalDesignerFactory,
)
from imswitch.imcontrol.view.ImConMainView import ImConMainView


@pytest.mark.parametrize('current', ['Base', 'Advanced', 'Expert', 'TriggerScope'])
def test_current_scan_widget_types_are_not_retired(current):
    assert retiredScanWidgetTypeError(current) is None


def test_pointscan_error_names_the_advanced_panel():
    error = retiredScanWidgetTypeError('PointScan')
    assert isinstance(error, ValueError)
    assert '"Advanced"' in str(error)
    assert 'AdvancedScanTTLCycleDesigner' in str(error)
    assert 'SimplePointScan' in str(error)


def test_the_removed_ttl_designer_is_refused_with_its_replacement():
    # The config editor's scan template defaulted to it, also for Base.
    with pytest.raises(ValueError, match='AdvancedScanTTLCycleDesigner'):
        SignalDesignerFactory('PointScanTTLCycleDesigner')


def test_main_view_refuses_a_pointscan_setup_before_building_widgets():
    view = ImConMainView.__new__(ImConMainView)
    view.viewSetupInfo = SimpleNamespace(scan=SimpleNamespace(scanWidgetType='PointScan'))
    view.widgets = {}
    with pytest.raises(ValueError, match='Advanced'):
        view._buildPanelDocks({'Scan': SimpleNamespace(name='Scan')})
    assert view.widgets == {}


def test_main_view_skips_a_layout_key_that_names_no_widget():
    """A widgetLayout naming a removed panel (the single-SLM "SLM") is skipped
    with a warning instead of stopping ImControl, as availableWidgets does."""
    warnings = []
    view = ImConMainView.__new__(ImConMainView)
    view.viewSetupInfo = SimpleNamespace(scan=SimpleNamespace(scanWidgetType='Base'))
    view.widgets = {}
    view.docks = {}
    view._ImConMainView__logger = SimpleNamespace(warning=warnings.append)

    built = view._buildPanelDocks({'SLM': SimpleNamespace(name='SLM')})

    assert built == []
    assert view.widgets == {}
    assert len(warnings) == 1 and '"SLM"' in warnings[0]


def test_the_removed_d3_script_call_says_where_the_slice_pause_comes_from_now():
    """Old scripts call api.imcontrol.changed3StepDelayPar: it stops them with
    what replaced the D3 field instead of an unknown name, and sets nothing."""
    from imswitch.imcontrol.controller.controllers.ScanControllerAdvanced import (
        ScanControllerAdvanced,
    )

    method = ScanControllerAdvanced.__dict__['changed3StepDelayPar']
    # Exported as before, and run on the script's own thread so that the
    # error reaches the script.
    assert method._APIExport is True and method._APIRunOnUIThread is False
    controller = SimpleNamespace(_widget=SimpleNamespace())  # nothing to set

    with pytest.raises(RuntimeError) as raised:
        method(controller, 25)

    message = str(raised.value)
    assert 'changed3StepDelayPar was removed' in message
    assert 'settleTimeS' in message
    assert 'd3step_delay' in message
