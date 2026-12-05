"""The toolbar tooltips show the live keyboard shortcuts."""

import numpy as np
import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget  # noqa: E402

from .test_roi_manager_widget_p0 import _Viewer  # noqa: E402

@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def _panel():
    return ROIManagerWidget(_Viewer(np.ones((16, 16), dtype=float)))


def test_tooltips_show_the_live_keys(qapp):
    panel = _panel()
    base = panel.deleteButton.toolTip()
    panel.setShortcutKeys({"roi.delete": "Del", "roi.undo": ["Ctrl+Z"], "roi.add": None})
    assert panel.deleteButton.toolTip() == f"{base} (Del)"
    assert panel.undoButton.toolTip().endswith("(Ctrl+Z)")
    assert not panel.captureButton.toolTip().endswith(")")
    # A rebound key replaces the old one, and unbinding removes it.
    panel.setShortcutKeys({"roi.delete": "Ctrl+Backspace"})
    assert panel.deleteButton.toolTip() == f"{base} (Ctrl+Backspace)"
    assert not panel.undoButton.toolTip().endswith(")")
    panel.setShortcutKeys({})
    assert panel.deleteButton.toolTip() == base


def test_undo_tooltip_keeps_the_key_as_the_history_changes(qapp):
    from imswitch.imcommon.algorithms.roi import ROIRecord

    panel = _panel()
    panel.setShortcutKeys({"roi.undo": "Ctrl+Z"})
    panel.add_rois([ROIRecord("a", "rectangle", (0, 2, 0, 2), uid="a")])
    assert panel.undoButton.toolTip().startswith("Undo")
    assert panel.undoButton.toolTip().endswith("(Ctrl+Z)")


def test_a_rebound_key_reaches_the_tooltip_through_the_manager(qapp):
    from types import SimpleNamespace

    from imswitch.imcommon.controller.ShortcutManager import ShortcutManager
    from imswitch.improcess.controller.ImProcessMainController import (
        ImProcessMainController,
    )
    from imswitch.improcess.controller.shortcuts import (
        register_roi_manager_shortcuts,
    )

    panel = _panel()
    manager = ShortcutManager()
    register_roi_manager_shortcuts(manager, panel)
    # The part of the controller under test needs only these two attributes.
    import weakref

    stub = SimpleNamespace(
        _shortcutManager=manager, _roiManagerWidgets=[weakref.ref(panel)]
    )
    show = ImProcessMainController._showROIShortcutKeys
    show(stub)
    assert panel.deleteButton.toolTip().endswith("(Del)")
    manager.rebind("roi.delete", "Ctrl+Backspace")
    show(stub)
    assert panel.deleteButton.toolTip().endswith("(Ctrl+Backspace)")
