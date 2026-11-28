"""Focus Lock panel: hold/relock controls, live confidence and failed test."""
import dataclasses

import numpy as np

from imswitch.imcontrol.model import focus_lock_quality as flq
from imswitch.imcontrol.view.widgets.FocusLockWidget import FocusLockWidget


def test_panel_shows_state_reason_and_edits_settings(qtbot):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    emitted = []
    widget.sigRobustnessSettingsChanged.connect(emitted.append)
    widget.setRobustnessSettings(dataclasses.asdict(flq.SupervisorSettings()),
                                 dataclasses.asdict(flq.RelockLimits()), storedAvailable=False)
    assert emitted == [], 'showing the controller values does not echo them back'
    assert not widget.reengageButton.isEnabled()
    widget.relockStepEdit.setValue(0.25)
    assert emitted and emitted[-1]['maxStepUm'] == 0.25
    widget.setLockState('holding')
    widget.setLockQuality({'state': 'holding', 'confidence': 0.91, 'reasons': ['agreement'],
                           'heldFor': ['jump']})
    assert 'Holding' in widget.lockStateLabel.text()
    assert '0.910' in widget.confidenceLabel.text()
    assert 'jump' in widget.reasonLabel.text()
    assert widget.relockButton.isEnabled()
    widget.setLockState('lost')
    widget.setLockQuality({'state': 'lost', 'confidence': None, 'reasons': [],
                           'lostReason': 'relock failed: excursion limit reached'})
    assert 'excursion' in widget.reasonLabel.text()
    widget.setLockQuality({'state': 'locked', 'confidence': 0.999, 'reasons': []})
    assert not widget.relockButton.isEnabled()


# ---- layout: collapsed hold/relock section, image below the graph -----------

from qtpy import QtCore, QtWidgets


def _shown(qtbot, width=560, height=700):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


def _settingsWidgets(widget):
    return (widget.goodFramesEdit, widget.holdTimeoutEdit, widget.relockStepEdit,
            widget.relockExcursionEdit, widget.relockTolEdit, widget.relockTimeoutEdit,
            widget.searchBox, widget.searchRangeEdit, widget.reengageButton)


def test_hold_and_relock_settings_are_collapsed_by_default(qtbot):
    widget = _shown(qtbot)
    assert not widget.robustnessToggle.isChecked()
    assert widget.robustnessToggle.arrowType() == QtCore.Qt.RightArrow
    for control in _settingsWidgets(widget):
        assert not control.isVisible()
    # What the operator needs at a glance stays.
    for control in (widget.lockButton, widget.lockStateLabel, widget.confidenceLabel,
                    widget.relockButton, widget.robustnessToggle):
        assert control.isVisible()


def test_toggle_shows_and_hides_the_settings(qtbot):
    widget = _shown(qtbot)
    widget.robustnessToggle.click()
    assert widget.robustnessExpanded()
    assert widget.robustnessToggle.arrowType() == QtCore.Qt.DownArrow
    for control in _settingsWidgets(widget):
        assert control.isVisible()
    widget.robustnessToggle.click()
    assert not widget.robustnessExpanded()
    for control in _settingsWidgets(widget):
        assert not control.isVisible()


def test_relock_and_reason_visible_when_lost_or_holding_while_collapsed(qtbot):
    widget = _shown(qtbot)
    assert widget.reasonLabel.text() == ''
    widget.setLockState('holding')
    widget.setLockQuality({'state': 'holding', 'confidence': 0.4, 'reasons': ['jump']})
    assert not widget.robustnessExpanded()
    assert widget.relockButton.isVisible() and widget.relockButton.isEnabled()
    assert widget.reasonLabel.isVisible() and 'jump' in widget.reasonLabel.text()
    widget.setLockState('lost')
    widget.setLockQuality({'state': 'lost', 'confidence': None, 'reasons': [],
                           'lostReason': 'relock failed'})
    assert widget.relockButton.isVisible() and widget.relockButton.isEnabled()
    assert widget.reasonLabel.isVisible() and 'relock failed' in widget.reasonLabel.text()
    assert widget.lockStateLabel.isVisible() and 'Lost' in widget.lockStateLabel.text()


def test_image_is_below_the_graph_in_a_resizable_vertical_splitter(qtbot):
    widget = _shown(qtbot)
    splitter = widget.plotSplitter
    assert splitter.orientation() == QtCore.Qt.Vertical
    assert splitter.widget(1) is widget.webcamGraph
    assert splitter.widget(0).isAncestorOf(widget.focusLockGraph)
    graphBottom = widget.focusLockGraph.mapTo(widget, QtCore.QPoint(0, widget.focusLockGraph.height())).y()
    imageTop = widget.webcamGraph.mapTo(widget, QtCore.QPoint(0, 0)).y()
    assert graphBottom <= imageTop
    # Both use the full width of the panel (not a strip beside each other).
    assert widget.webcamGraph.width() >= widget.width() * 0.9
    assert widget.focusLockGraph.width() >= widget.width() * 0.9
    # Both can be dragged, and neither can be squeezed away.
    assert not splitter.childrenCollapsible()
    top, bottom = splitter.sizes()
    splitter.setSizes([top + 40, bottom - 40])
    assert splitter.sizes()[1] == bottom - 40
    splitter.setSizes([10, 10000])
    assert widget.focusLockGraph.height() >= widget.focusLockGraph.minimumHeight()
    splitter.setSizes([10000, 10])
    assert widget.webcamGraph.height() >= widget.webcamGraph.minimumHeight()


def test_panel_fits_a_narrow_dock_without_horizontal_scrolling(qtbot):
    widget = _shown(qtbot, 420, 900)
    assert widget.minimumSizeHint().width() <= 420
    assert not [bar for bar in widget.findChildren(QtWidgets.QScrollBar)
                if bar.isVisible()]
    widget.robustnessToggle.click()
    assert widget.minimumSizeHint().width() <= 420


def test_image_keeps_aspect_and_fills_its_area(qtbot):
    widget = _shown(qtbot, 420, 900)
    widget.camImg.setImage(np.random.rand(640, 480))   # 640 wide, 480 high frame
    qtbot.wait(50)
    rect = widget.vb.viewRect()
    assert rect.width() > 0 and rect.height() > 0
    # Aspect locked: view rect has the shape of the widget area it is drawn in.
    area = widget.vb.screenGeometry()
    assert abs(rect.width() / rect.height() - area.width() / area.height()) < 0.05
    # No large empty margin: the frame covers most of the view along its limiting axis.
    assert rect.width() <= 640 * 1.1 or rect.height() <= 480 * 1.1
