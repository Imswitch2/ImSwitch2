"""Buttons say what they do and states say what is true."""

from qtpy import QtWidgets

from imswitch.imcontrol.model import Options
from imswitch.imcontrol.view.PickSetupDialog import PickSetupDialog
from imswitch.imcontrol.view.widgets.LaserWidget import LaserWidget
from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget


def test_setup_picker_button_says_open_setup(qtbot):
    dialog = PickSetupDialog()
    qtbot.addWidget(dialog)
    assert dialog.buttons.button(QtWidgets.QDialogButtonBox.Ok).text() == 'Open setup'


def test_modulation_button_shows_its_state(qtbot):
    widget = LaserWidget(options=Options(setupFileName='mock.json'))
    qtbot.addWidget(widget)
    widget.addLaser('561', 'mW', 1, 561, valueRange=(0, 150), frequencyRange=(1, 1000, 50))
    button = widget.laserModules['561'].modulationEnable
    assert button.text() == 'Off' and not button.isChecked()
    button.setChecked(True)
    assert button.text() == 'On'
    widget.setModulationEnabled('561', False, emitSignal=False)
    assert button.text() == 'Off'


def test_only_the_chosen_recording_mode_shows_its_progress(qtbot):
    widget = RecordingWidget(options=Options(setupFileName='mock.json'))
    qtbot.addWidget(widget)
    counters = {widget.specifyFrames: widget.currentFrame,
                widget.specifyTime: widget.currentTime,
                widget.recTimelapseBtn: widget.currentTimelapseFrame,
                widget.recScanLapseBtn: widget.currentLapse}
    for radio, counter in counters.items():
        radio.setChecked(True)
        assert not counter.isHidden()
        assert all(c.isHidden() for r, c in counters.items() if r is not radio)
