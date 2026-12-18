"""The Simple point scan page's wording and the reason on every greyed-out
control (view only: the controller is not involved)."""
import pytest

from imswitch.imcontrol.model.simple_scan import SimpleScanPlan
from .test_simple_point_scan_controller import Rig

V405, V488 = '405 (ON)', '488 (EXC)'


@pytest.fixture
def rig(qtbot):
    rig = Rig()
    yield rig
    rig.close()


def test_the_header_buttons_say_they_open_and_save_scan_files(rig):
    assert rig.panel.loadButton.text() == 'Open scan…'
    assert rig.panel.saveButton.text() == 'Save scan…'
    assert 'not images' in rig.panel.loadButton.toolTip()


def test_the_rectangle_button_says_hide_not_roi(rig):
    assert rig.widget.acceptRegionButton.text() == 'Hide rectangle'
    assert 'ROI' not in rig.widget.acceptRegionButton.text()


def test_the_overview_channel_names_its_lasers(rig):
    plan = rig.scan._simple()['acquisition']
    rig.widget.sigAcquisitionEdited.emit(SimpleScanPlan(
        dims=plan.dims, regions=plan.regions, dwell_s=plan.dwell_s,
        channels=((V405,), (V405, V488)), park=plan.park))
    combo = rig.widget.overviewChannelCombo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        f'Channel 1: {V405}', f'Channel 2: {V405} + {V488}']


def test_mode_buttons_and_live_say_why_they_are_greyed_while_running(rig):
    widget = rig.widget
    widget.setRunning(True)
    for button in (widget.overviewButton, widget.acquisitionButton):
        assert not button.isEnabled()
        assert 'press Stop first' in button.toolTip()
    assert 'press Stop first' in widget.liveBox.toolTip()
    assert 'press Stop first' in widget.messageLabel.text()
    widget.setRunning(False)
    assert widget.overviewButton.isEnabled()
    assert 'press Stop first' not in widget.overviewButton.toolTip()
    assert widget.messageLabel.text() == ''


def test_the_running_reason_does_not_replace_what_the_controller_said(rig):
    rig.widget.showMessage('Region set. Stop the overview, then Start to acquire it.')
    rig.widget.setRunning(True)
    assert rig.widget.messageLabel.text().startswith('Region set.')
    rig.widget.setRunning(False)
    assert rig.widget.messageLabel.text().startswith('Region set.')


def test_live_in_overview_says_the_overview_always_repeats(rig):
    assert rig.widget.overviewButton.isChecked()
    assert not rig.widget.liveBox.isEnabled()
    assert 'always repeats' in rig.widget.liveBox.toolTip()
    rig.scan.setSimpleScanMode('acquisition')
    assert rig.widget.liveBox.isEnabled()
    assert rig.widget.liveBox.toolTip() == 'Repeat the scan until Stop.'


def test_a_lateral_step_is_set_by_pixel_size_and_says_so(rig):
    rig.scan.setSimpleScanMode('acquisition')
    plan = rig.scan._simple()['acquisition']
    rows = rig.widget._dimRows
    for index, name in enumerate(plan.dims):
        step = rows[index][3]
        if name in rig.widget._overviewAxes:
            assert not step.isEnabled() and 'Set by Pixel size' in step.toolTip()
        else:
            assert step.isEnabled() and 'Set by' not in step.toolTip()
