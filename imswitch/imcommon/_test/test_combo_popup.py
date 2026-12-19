"""Combo-box lists widen to their longest entry (imcommon/view/guitools/combo_popup.py).

Under the app's stylesheet Qt opened a combo box's list exactly as wide as the
closed box, so entries of a narrow box were cut off (the Line Profile panel's
*Fit* choices). The application-wide filter widens every list when it opens.
"""
import pytest
from qtpy import QtWidgets

from imswitch.imcommon.view.guitools.combo_popup import installComboPopupWidening, popupWidthNeeded

LONG = 'Gaussian with offset and a long name'


@pytest.fixture
def narrowCombo(qtbot):
    app = QtWidgets.QApplication.instance()
    previous = app.styleSheet()
    app.setStyleSheet('QComboBox { padding-right: 4px; }')   # any stylesheet: the case that cropped
    installComboPopupWidening(app)
    holder = QtWidgets.QWidget()
    qtbot.addWidget(holder)
    combo = QtWidgets.QComboBox(holder)
    combo.addItems([LONG, 'Lorentzian'])
    combo.setFixedWidth(60)
    holder.resize(800, 400)
    holder.show()
    yield combo
    combo.hidePopup()
    app.setStyleSheet(previous)


def test_an_opened_list_is_as_wide_as_its_longest_entry(narrowCombo, qtbot):
    narrowCombo.showPopup()
    container = narrowCombo.view().parentWidget()
    qtbot.waitUntil(container.isVisible, timeout=2000)
    assert container.width() >= popupWidthNeeded(narrowCombo) > narrowCombo.width()
    assert narrowCombo.view().fontMetrics().horizontalAdvance(LONG) < container.width()
    assert narrowCombo.width() == 60                       # the closed box keeps its size


def test_a_list_already_wide_enough_is_left_alone(qtbot):
    holder = QtWidgets.QWidget()
    qtbot.addWidget(holder)
    combo = QtWidgets.QComboBox(holder)
    combo.addItems(['a', 'b'])
    combo.setFixedWidth(300)
    holder.show()
    installComboPopupWidening()
    combo.showPopup()
    container = combo.view().parentWidget()
    qtbot.waitUntil(container.isVisible, timeout=2000)
    assert container.width() >= 300
    combo.hidePopup()


def test_installing_twice_keeps_one_filter():
    assert installComboPopupWidening() is installComboPopupWidening()
