"""The contextual Data footer keeps main's direct single-action menu behavior."""
from imswitch.improcess.view.ImProcessMainView import BtnFrame


def _frame(qtbot, *, single_action):
    frame = BtnFrame()
    qtbot.addWidget(frame)
    frame.setContext('multidata')
    frame.setMultiDataCount(2)
    frame.setSingleMultiAction(single_action)
    frame.resize(360, 120)
    frame.show()
    return frame


def test_a_pass_through_reconstructor_gets_one_direct_action(qtbot):
    frame = _frame(qtbot, single_action=True)
    assert not frame.reconCurrBtn.isVisible()
    assert not frame.quickLoadDataBtn.isVisible()
    assert frame.reconMultiBtn.isVisible()
    assert frame.reconMultiBtn.menu() is None
    with qtbot.waitSignal(frame.sigReconstructMultiIndividual, timeout=1000):
        frame.reconMultiBtn.click()


def test_the_reconstruction_menu_is_only_visible_in_multidata_context(qtbot):
    frame = _frame(qtbot, single_action=False)
    assert frame.reconMultiBtn.menu() is frame.reconMultiMenu
    assert frame.reconMultiBtn.isVisible()
    frame.setContext('session')
    assert not frame.reconMultiBtn.isVisible()
    assert frame.processSelectedBtn.isVisible()


def test_switching_back_restores_the_menu(qtbot):
    frame = _frame(qtbot, single_action=True)
    frame.setSingleMultiAction(False)
    assert frame.reconMultiBtn.menu() is frame.reconMultiMenu
    signals = []
    frame.sigReconstructMultiIndividual.connect(lambda: signals.append(1))
    frame._onMultiClicked()
    assert signals == []
