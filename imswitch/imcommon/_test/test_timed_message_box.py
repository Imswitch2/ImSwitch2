"""A message box that answers itself when nobody is there.

The startup restore warning and the shutdown "save widget state?" question
are both modal, and both used to wait forever.  These pin the three
behaviours that make the timed box safe: it takes the *unattended* answer,
not the keyboard default, when the countdown runs out; activity inside the
box restarts the countdown; and the label says which button will be pressed.
"""

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.guitools import TimedMessageBox, askYesNoQuestion, showWarning

pytestmark = [pytest.mark.nohardware, pytest.mark.ui]


def _box(qtbot, unattendedAfterS=2):
    box = TimedMessageBox(
        QtWidgets.QMessageBox.Question, 'Title', 'Text',
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        defaultButton=QtWidgets.QMessageBox.Yes,
        unattendedButton=QtWidgets.QMessageBox.No,
        unattendedAfterS=unattendedAfterS,
    )
    qtbot.addWidget(box)
    return box


def test_countdown_label_names_the_button_that_will_be_pressed(qtbot):
    box = _box(qtbot, unattendedAfterS=30)
    noButton = box.button(QtWidgets.QMessageBox.No)
    yesButton = box.button(QtWidgets.QMessageBox.Yes)

    assert noButton.text().endswith('(30 s)')
    assert '(' not in yesButton.text()
    assert box.defaultButton() is yesButton


def test_unattended_answer_is_taken_when_the_countdown_runs_out(qtbot):
    box = _box(qtbot, unattendedAfterS=1)
    box.show()

    with qtbot.waitSignal(box.finished, timeout=5000):
        pass

    assert box.clickedStandardButton() == QtWidgets.QMessageBox.No


def test_activity_inside_the_box_restarts_the_countdown(qtbot):
    # Nothing here is measured in wall time: the countdown is long enough
    # that the box cannot answer itself however slow the machine is, the
    # test waits for the first tick itself (not for "about a second"), and
    # the mouse move is delivered synchronously, so no tick can fall between
    # it and the assertions. With a 3 s countdown and a fixed 1.1 s wait this
    # failed under load.
    box = _box(qtbot, unattendedAfterS=60)
    box.show()
    qtbot.waitUntil(lambda: box.remainingSeconds() < 60, timeout=30000)
    counted = box.remainingSeconds()
    assert 0 < counted < 60
    assert box.button(QtWidgets.QMessageBox.No).text().endswith(f'({counted} s)')

    qtbot.mouseMove(box.button(QtWidgets.QMessageBox.Yes))

    assert box.remainingSeconds() == 60
    assert box.button(QtWidgets.QMessageBox.No).text().endswith('(60 s)')
    assert box.isVisible()
    box.reject()


def test_activity_outside_the_box_does_not_restart_the_countdown(qtbot):
    other = QtWidgets.QPushButton('elsewhere')
    qtbot.addWidget(other)
    other.show()
    box = _box(qtbot, unattendedAfterS=60)
    box.show()
    qtbot.waitUntil(lambda: box.remainingSeconds() < 60, timeout=30000)
    counted = box.remainingSeconds()

    qtbot.mouseMove(other)

    assert box.remainingSeconds() <= counted
    box.reject()


def test_clicking_the_other_button_wins(qtbot):
    box = _box(qtbot, unattendedAfterS=30)
    box.show()

    qtbot.mouseClick(box.button(QtWidgets.QMessageBox.Yes), QtCore.Qt.LeftButton)

    assert box.clickedStandardButton() == QtWidgets.QMessageBox.Yes
    assert not box.isVisible()


def test_ask_yes_no_question_unattended_answers_no(qtbot):
    assert askYesNoQuestion(None, 'T', 'Q', unattendedAnswer=False,
                            unattendedAfterS=1) is False


def test_ask_yes_no_question_unattended_can_answer_yes(qtbot):
    assert askYesNoQuestion(None, 'T', 'Q', unattendedAnswer=True,
                            unattendedAfterS=1) is True


def test_show_warning_closes_by_itself(qtbot):
    # Returning at all is the assertion: an untimed warning would block here.
    showWarning(None, 'T', 'Something was not applied', unattendedAfterS=1)
