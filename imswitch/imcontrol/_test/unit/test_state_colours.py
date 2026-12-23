"""States shown in colour: the focus lock's state chip and REC while
recording."""

import pytest

from imswitch.imcommon.view.guitools import theme_tokens as tokens
from imswitch.imcommon.view.guitools.stylesheet import getBaseStyleSheet
from imswitch.imcontrol.view.widgets.FocusLockWidget import FocusLockWidget


@pytest.mark.parametrize('state, kind, fill', [
    ('unlocked', 'neutral', tokens.NEUTRAL_FILL),
    ('locked', 'ok', tokens.OK_FILL),
    ('suspended', 'warn', tokens.WARN_FILL),
    ('holding', 'warn', tokens.WARN_FILL),
    ('lost', 'danger', tokens.DANGER_FILL),
    ('reacquire-failed', 'danger', tokens.DANGER_FILL),
])
def test_focus_lock_state_is_a_coloured_chip(qtbot, state, kind, fill):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    widget.setLockState(state)
    assert widget.lockStateLabel.property('lockState') == kind
    assert fill in widget.lockStateLabel.styleSheet()


def test_every_lock_state_has_a_chip():
    kinds = {kind for _, kind in FocusLockWidget._LOCK_STATE_DISPLAY.values()}
    assert kinds <= set(FocusLockWidget._LOCK_STATE_CHIP)


def test_rec_has_a_recording_fill_in_the_theme():
    sheet = getBaseStyleSheet()
    assert 'QPushButton[recordAction="rec"]:checked' in sheet
    rule = sheet.split('QPushButton[recordAction="rec"]:checked {', 1)[1].split('}', 1)[0]
    assert tokens.DANGER_FILL in rule


def test_rec_button_carries_the_record_property(qtbot):
    from imswitch.imcontrol.model import Options
    from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget
    widget = RecordingWidget(options=Options(setupFileName='mock.json'))
    qtbot.addWidget(widget)
    assert widget.recButton.property('recordAction') == 'rec'
