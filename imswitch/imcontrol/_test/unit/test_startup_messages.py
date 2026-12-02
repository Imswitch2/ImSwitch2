"""Start-up messages: one Qt-free list of what the user should know about how
ImControl started (errors in red, warnings in orange), fed by the devices, the
panels, the laser calibrations and the producers of "not applied" items, and
shown on the viewer's welcome background, in the notice and in Hardware status
instead of informational message boxes."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from imswitch.imcommon.model.state_contracts import RestoreWarning
from imswitch.imcontrol.model.calibrations import CalibrationResolution
from imswitch.imcontrol.model.devices import (
    DeviceConnectionState, DeviceRuntimeMode, StartupMessages, formatStartupMessages,
    startupHeading, startupIssues, startupMessagesNoticeText,
)
from imswitch.imcontrol.model.devices.startup_messages import (
    ERROR, SOURCE_DEVICES, SOURCE_PANELS, WARNING, deviceMessages,
    laserCalibrationMessages, panelMessages,
)


def _status(name, connection, mode, category="detector", summary="", details=None, **extra):
    return SimpleNamespace(name=name, category=category, connection=connection,
                           mode=mode, summary=summary, details=details, **extra)


_STAGE_DOWN = _status("Stage", DeviceConnectionState.ERROR, DeviceRuntimeMode.REAL,
                      "positioner", summary="Stage not connected", details="USB gone")
_CAMERA_MOCKED = _status("Cam", DeviceConnectionState.ERROR, DeviceRuntimeMode.MOCK,
                         summary="camera 3 failed")
_FINE = _status("Fine", DeviceConnectionState.CONNECTED, DeviceRuntimeMode.REAL)


# ------------------------------------------------------------------ sources
def test_devices_that_failed_are_errors_and_a_status_warning_is_a_warning():
    fallback = _status("Cam2", DeviceConnectionState.CONNECTED, DeviceRuntimeMode.REAL,
                       warning="serial 123 not found; opened camera 0 by list index")
    messages = deviceMessages([_STAGE_DOWN, _CAMERA_MOCKED, _FINE, fallback])
    byName = {m.title: m for m in messages}
    assert byName["Stage"].level == ERROR and byName["Stage"].text == "not connected"
    assert "USB gone" in byName["Stage"].detail
    assert byName["Cam"].level == ERROR
    assert byName["Cam"].text == "running on a MOCK instead of the real device - camera 3 failed"
    assert byName["Cam2"].level == WARNING and "list index" in byName["Cam2"].text
    assert "Fine" not in byName


def test_a_status_without_a_warning_attribute_or_with_an_empty_one_adds_nothing():
    assert deviceMessages([_FINE]) == ()
    assert deviceMessages([_status("X", DeviceConnectionState.CONNECTED,
                                   DeviceRuntimeMode.REAL, warning="  ")]) == ()


def test_a_panel_that_could_not_start_is_an_error_named_for_the_user():
    [message] = panelMessages({"FFT": "RuntimeError: boom"}, lambda key: "Fourier")
    assert (message.level, message.title) == (ERROR, "Fourier panel")
    assert "RuntimeError: boom" in message.detail


def test_a_laser_calibration_that_is_not_applied_is_a_warning():
    class Laser:
        rawValueUnits = "mW"

        def __init__(self, resolution):
            self._resolution = resolution

        def powerCalibrationResolution(self):
            return self._resolution

    lasers = [("488", Laser(CalibrationResolution(
                  "failed", requested="calibration cal-1", error="no calibration 'cal-1'"))),
              ("640", Laser(CalibrationResolution("raw")))]
    [message] = laserCalibrationMessages(lasers)
    assert (message.level, message.title) == (WARNING, "Laser 488")
    assert "not applied" in message.text and "mW" in message.text
    assert "cal-1" in message.detail
    assert laserCalibrationMessages(None) == ()


# ---------------------------------------------------------------- collector
def test_errors_come_first_and_nothing_is_listed_twice():
    collector = StartupMessages()
    collector.report(WARNING, "Not applied", "Trigger source", source="settings")
    collector.setSource(SOURCE_DEVICES, deviceMessages([_STAGE_DOWN]))
    collector.report(WARNING, "Not applied", "Trigger source", source="settings")  # again
    collector.setSource(SOURCE_PANELS, panelMessages({"FFT": "x"}))
    assert [m.level for m in collector.messages()] == [ERROR, ERROR, WARNING]
    assert [m.title for m in collector.messages()] == ["Stage", "FFT panel", "Not applied"]
    assert (collector.count(ERROR), collector.count(WARNING)) == (2, 1)
    assert startupHeading(collector.messages()) == "Start-up: 2 errors, 1 warning"
    assert startupHeading(()) == ""
    with pytest.raises(ValueError):
        collector.report("info", "x", "y")


def test_a_reconnect_that_succeeds_removes_its_error_and_a_later_failure_adds_one():
    collector = StartupMessages()
    changes = []
    collector.addListener(lambda c: changes.append([m.title for m in c.messages()]))
    collector.setSource(SOURCE_DEVICES, deviceMessages([_STAGE_DOWN]))
    assert changes == [["Stage"]]
    collector.setSource(SOURCE_DEVICES, deviceMessages([_STAGE_DOWN]))     # unchanged
    assert len(changes) == 1
    collector.setSource(SOURCE_DEVICES, deviceMessages([_FINE]))           # reconnected
    assert changes[-1] == [] and collector.messages() == ()
    collector.setSource(SOURCE_DEVICES, deviceMessages([_CAMERA_MOCKED]))  # fails later
    assert changes[-1] == ["Cam"]


def test_the_notice_counts_devices_panels_and_warnings():
    issues = startupIssues([_STAGE_DOWN, _status("L", DeviceConnectionState.DISCONNECTED,
                                                 DeviceRuntimeMode.REAL, "laser")])
    text = startupMessagesNoticeText(issues, {"FFT": "x"}, warnings=1)
    assert "2 devices not connected" in text
    assert "1 panel could not start (FFT)" in text
    assert "1 warning" in text
    assert startupMessagesNoticeText((), (), 2) == \
        "Start-up: 2 warnings (not as configured); see Hardware \u2192 Hardware status."
    assert startupMessagesNoticeText((), (), 0) == ""
    collector = StartupMessages()
    collector.report(WARNING, "Default scan", "'x' not found", "looked in a, b")
    assert formatStartupMessages(collector.messages()) == \
        "Warning - Default scan: 'x' not found [looked in a, b]"


# ----------------------------------------- the controller's start-up messages
def _controller(view=None):
    from imswitch.imcontrol.controller.ImConMainController import ImConMainController
    controller = ImConMainController.__new__(ImConMainController)
    controller._ImConMainController__logger = Mock()
    controller._ImConMainController__mainView = view if view is not None else Mock()
    controller._ImConMainController__masterController = SimpleNamespace(lasersManager=None)
    return controller


class _ViewWithoutNotice:
    """A window that cannot show start-up messages (no notice)."""


def test_not_applied_settings_at_startup_are_warnings_not_a_dialog():
    view = Mock()
    controller = _controller(view)
    with patch('imswitch.imcontrol.view.guitools.showWarning') as dialog:
        shown = controller._showWidgetStateRestoreWarnings(
            'Some settings could not be restored',
            [RestoreWarning('Settings: Could not restore Trigger source for Camera1'),
             RestoreWarning('Settings: a detector this setup lacks', critical=False)],
            atStartup=True)
    assert shown and not dialog.called
    [message] = controller.startupMessages.messages()
    assert (message.level, message.title) == (WARNING, 'Not applied')
    assert 'Trigger source' in message.text
    text, detail = view.setHardwareNotice.call_args.args
    assert '1 warning' in text and 'Trigger source' in detail
    rows = view.setStartupMessages.call_args.args[0]
    assert rows[0][:2] == ('warning', 'Not applied')
    controller._ImConMainController__logger.warning.assert_called()   # still logged


def test_not_applied_settings_open_the_dialog_where_nothing_else_can_show_them():
    controller = _controller(_ViewWithoutNotice())
    with patch('imswitch.imcontrol.view.guitools.showWarning') as dialog:
        controller._showWidgetStateRestoreWarnings(
            'Some settings could not be restored',
            [RestoreWarning('Settings: Could not restore Trigger source for Camera1')],
            atStartup=True)
    dialog.assert_called_once()
    assert 'Trigger source' in dialog.call_args.args[2]


def test_loading_settings_from_the_menu_still_answers_with_a_dialog():
    controller = _controller()
    with patch('imswitch.imcontrol.view.guitools.showWarning') as dialog:
        controller._showWidgetStateRestoreWarnings(
            'Settings loaded with warnings', [RestoreWarning('Settings: Trigger source')])
    dialog.assert_called_once()


def test_a_status_refresh_updates_the_notice_and_the_welcome():
    view = Mock()
    controller = _controller(view)
    controller._updateHardwareNotice([_STAGE_DOWN])
    assert '1 device not connected' in view.setHardwareNotice.call_args.args[0]
    assert [row[1] for row in view.setStartupMessages.call_args.args[0]] == ['Stage']
    controller._updateHardwareNotice([_FINE])
    assert view.setHardwareNotice.call_args.args[0] == ''
    assert view.setStartupMessages.call_args.args[0] == []
    calls = view.setStartupMessages.call_count
    controller._updateHardwareNotice([_FINE])                   # nothing changed
    assert view.setStartupMessages.call_count == calls


def test_the_reference_axes_prompt_still_opens_at_startup(qtbot):
    """A decision (reference the axes or not) stays a dialog."""
    positioner = Mock()
    positioner.hasUnreferencedReferenceAxes.return_value = True
    view = SimpleNamespace(isVisible=lambda: True)
    controller = _controller(view)
    controller.controllers = {'Positioner': positioner}
    controller._armStartupReferenceDialog()
    qtbot.waitUntil(lambda: positioner.openStartupReferenceDialogIfNeeded.called, timeout=2000)


# ------------------------------------------------------------------ the views
def test_hardware_status_lists_every_startup_message(qtbot):
    from qtpy import QtCore
    from imswitch.imcontrol.view.widgets.HardwareStatusWidget import HardwareStatusWidget

    widget = HardwareStatusWidget(None)
    qtbot.addWidget(widget)
    assert widget.startupGroup.isHidden()
    widget.setStartupMessages([
        ('error', 'FFT panel', 'could not start; left out', 'FFT panel: RuntimeError: boom'),
        ('warning', 'Not applied', 'Trigger source for Camera1', 'Check it'),
    ])
    assert not widget.startupGroup.isHidden()
    assert widget.startupGroup.title() == 'Start-up messages (2)'
    items = [widget.startupList.item(i) for i in range(widget.startupList.count())]
    assert [item.data(QtCore.Qt.UserRole) for item in items] == ['error', 'warning']
    assert items[0].text().startswith('✕ Error') and 'FFT panel' in items[0].text()
    assert items[1].text().startswith('⚠ Warning')
    assert items[0].foreground().color().name().upper() == '#F09595'
    assert items[1].foreground().color().name().upper() == '#EF9F27'
    assert 'RuntimeError: boom' in items[0].toolTip()
    widget.setStartupMessages([])
    assert widget.startupGroup.isHidden() and widget.startupList.count() == 0


def test_the_main_view_feeds_the_image_viewer_and_hardware_status(qtbot):
    from qtpy import QtWidgets
    from imswitch.imcontrol.view.ImConMainView import ImConMainView

    class _View(QtWidgets.QMainWindow):
        setStartupMessages = ImConMainView.setStartupMessages

        def showHardwareStatus(self):
            pass

    rows = [('error', 'Stage', 'not connected', '')]
    view = _View()
    qtbot.addWidget(view)
    view._ImConMainView__logger = Mock()
    view.hardwareStatusWidget = Mock()
    view.widgets = {}
    assert view.setStartupMessages(rows) is False            # no Image panel
    view.hardwareStatusWidget.setStartupMessages.assert_called_with(rows)

    viewer = Mock()
    viewer.setStartupMessages.return_value = True
    view.widgets = {'Image': SimpleNamespace(napariViewer=viewer)}
    assert view.setStartupMessages(rows) is True
    assert viewer.setStartupMessages.call_args.args == (rows, view.showHardwareStatus)
    viewer.setStartupMessages.return_value = False            # napari < 0.7.1
    assert view.setStartupMessages(rows) is False


def test_a_setup_file_value_replaced_by_its_default_is_a_warning(tmp_path):
    import json
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.model.SetupInfo import SetupInfo

    path = tmp_path / 'rig.json'
    path.write_text(json.dumps({'nidaq': {'simulation': 'maybe'}}))
    options = SimpleNamespace(setupFileName=str(path), setupFolder='')
    setupInfo = configfiletools.loadSetupInfo(options, SetupInfo)
    [fix] = setupInfo.setupFileFixes
    assert 'nidaq.simulation' in fix
    assert 'setupFileFixes' not in setupInfo.to_dict()       # never written back

    controller = _controller()
    controller._ImConMainController__setupInfo = setupInfo
    controller._ImConMainController__options = options
    controller._reportSetupFileFixes()
    [message] = controller.startupMessages.messages()
    assert (message.level, message.title, message.text) == (WARNING, 'Setup file', fix)
    assert str(path) in message.detail


def test_a_default_scan_that_is_not_found_is_a_warning():
    controller = _controller()
    controller._ImConMainController__setupInfo = SimpleNamespace(
        scan=SimpleNamespace(defaultScan='no_such_scan_anywhere'))
    controller.controllers = {'Scan': SimpleNamespace(loadScanParamsFromFile=Mock())}
    controller._applyDefaultScan()
    [message] = controller.startupMessages.messages()
    assert (message.level, message.title) == (WARNING, 'Default scan')
    assert "'no_such_scan_anywhere' not found" in message.text
    controller._ImConMainController__logger.warning.assert_called_once()
