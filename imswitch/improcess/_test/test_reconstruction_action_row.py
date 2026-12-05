"""The Actions row: what is left takes the row, and a one-entry menu is a button."""
from imswitch.improcess.view.ImProcessMainView import BtnFrame


def _frame(qtbot, **arrangement):
    frame = BtnFrame()
    qtbot.addWidget(frame)
    frame.reconCurrBtn.setVisible(arrangement["current"])
    frame.arrangeActionRow(**arrangement)
    frame.resize(360, 120)
    frame.show()
    qtbot.waitExposed(frame)
    return frame


def test_a_pass_through_reconstructor_gets_one_full_width_button_that_acts(qtbot):
    frame = _frame(qtbot, current=False, multi=True, single_action=True)
    # It used to sit alone in the right half of the row, with a one-line menu.
    assert abs(frame.reconMultiBtn.width() - frame.quickLoadDataBtn.width()) <= 2
    assert frame.reconMultiBtn.x() == frame.quickLoadDataBtn.x()
    assert frame.reconMultiBtn.height() == frame.quickLoadDataBtn.height()
    assert frame.reconMultiBtn.menu() is None
    with qtbot.waitSignal(frame.sigReconstructMultiIndividual, timeout=1000):
        frame.reconMultiBtn.click()


def test_a_reconstructor_with_both_actions_keeps_them_side_by_side_with_the_menu(qtbot):
    frame = _frame(qtbot, current=True, multi=True, single_action=False)
    assert frame.reconCurrBtn.y() == frame.reconMultiBtn.y()
    assert frame.reconCurrBtn.x() < frame.reconMultiBtn.x()
    assert frame.reconMultiBtn.menu() is frame.reconMultiMenu
    assert frame.reconMultiBtn.height() == frame.reconCurrBtn.height()


def test_switching_back_restores_the_menu(qtbot):
    frame = _frame(qtbot, current=False, multi=True, single_action=True)
    frame.reconCurrBtn.setVisible(True)
    frame.arrangeActionRow(current=True, multi=True, single_action=False)
    assert frame.reconMultiBtn.menu() is frame.reconMultiMenu
    signals = []
    frame.sigReconstructMultiIndividual.connect(lambda: signals.append(1))
    frame._onMultiClicked()
    assert signals == []        # with a menu, a click only opens it
