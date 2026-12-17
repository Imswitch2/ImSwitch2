"""The render panel's *Open in napari-storm* button.

It needs neither napari-storm nor a viewer: the panel only asks the channel
whether the result can be opened (and why not), and emits a request the
endpoint controller acts on. That the request then loads a dataset is
``test_napari_storm_handoff.py``'s subject.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("qtpy.QtWidgets")

from imswitch.improcess.controller.SmlmRenderController import SmlmRenderController  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.localization_result import LocalizationResult  # noqa: E402
from imswitch.improcess.model.localization_schema import localizations_from_columns  # noqa: E402
from imswitch.improcess.view.SmlmRenderWidget import SmlmRenderWidget  # noqa: E402

INSTALL_HINT = 'napari-storm is not installed. Install it with pip install "imswitch2[storm]"'


def _result(name="locs"):
    locs = localizations_from_columns({
        "frame": np.arange(5), "x_nm": np.linspace(0, 400, 5), "y_nm": np.linspace(0, 200, 5),
        "photons": np.full(5, 900.0),
    })
    return LocalizationResult(name, locs, pixel_size_nm=100.0)


class _Signal:
    def __init__(self):
        self.slots = []
        self.emitted = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        self.emitted.append(args)
        for slot in list(self.slots):
            slot(*args)


class _Channel:
    def __init__(self, storm_problem="", viewer_problem=""):
        self.stormProblem = storm_problem
        self.viewerProblem = viewer_problem
        self.sigOpenInNapariStormRequested = _Signal()
        self.sigNapariStormAvailabilityChanged = _Signal()

    def getNapariStormProblem(self):
        return self.stormProblem

    def getPointCloudViewerProblem(self):
        return self.viewerProblem


def _controller(qtbot, channel):
    widget = SmlmRenderWidget()
    qtbot.addWidget(widget)
    controller = SmlmRenderController.__new__(SmlmRenderController)
    controller._widget = widget
    controller._commChannel = channel
    controller._result = None
    controller._stormResult = None
    # A lambda: the controller is built without QObject.__init__, and Qt does
    # not deliver to a bound slot of such an object.
    widget.sigOpenInNapariStormRequested.connect(lambda: controller._onOpenInNapariStorm())
    channel.sigNapariStormAvailabilityChanged.connect(controller._refreshNapariStormContext)
    return widget, controller


def test_the_button_is_there_and_disabled_until_a_localization_result_is_selected(qtbot):
    widget = SmlmRenderWidget()
    qtbot.addWidget(widget)

    assert widget._openInStorm.text() == "Open in napari-storm"
    assert not widget._openInStorm.isEnabled()
    assert "localization result" in widget._openInStorm.toolTip()


def test_the_button_is_enabled_for_a_localization_result_and_sends_that_result(qtbot):
    channel = _Channel()
    widget, controller = _controller(qtbot, channel)
    result = _result()

    controller.setResult(result)

    assert widget._openInStorm.isEnabled()
    assert "napari-storm's dock" in widget._openInStorm.toolTip()
    widget._openInStorm.click()
    assert channel.sigOpenInNapariStormRequested.emitted == [(result,)]


def test_the_button_is_disabled_with_the_install_line_when_napari_storm_is_missing(qtbot):
    channel = _Channel(storm_problem=INSTALL_HINT + " (or pip install --no-deps napari-storm).")
    widget, controller = _controller(qtbot, channel)

    controller.setResult(_result())

    assert not widget._openInStorm.isEnabled()
    assert 'pip install "imswitch2[storm]"' in widget._openInStorm.toolTip()
    widget._openInStorm.click()                      # a disabled button sends nothing
    assert channel.sigOpenInNapariStormRequested.emitted == []


def test_the_button_does_not_depend_on_the_embedded_point_cloud_viewer(qtbot):
    channel = _Channel(viewer_problem="The point-cloud viewer is switched off in this setup")
    widget, controller = _controller(qtbot, channel)
    result = _result()

    controller.setResult(result)

    assert not widget.controlsEnabled()              # nothing would draw a render change
    assert "switched off" in widget._status.text()
    assert widget.isEnabled() and widget._openInStorm.isEnabled()
    widget._openInStorm.click()
    assert channel.sigOpenInNapariStormRequested.emitted == [(result,)]


def test_the_button_is_disabled_again_for_a_result_that_is_not_a_localization_table(qtbot):
    channel = _Channel()
    widget, controller = _controller(qtbot, channel)
    controller.setResult(_result())
    assert widget._openInStorm.isEnabled()

    controller.setResult(ArrayProcessingResult("img", np.zeros((4, 4), dtype=np.float32), ["Y", "X"]))

    assert not widget._openInStorm.isEnabled()
    assert "localization result" in widget._openInStorm.toolTip()
    widget._openInStorm.click()
    assert channel.sigOpenInNapariStormRequested.emitted == []


def test_installing_napari_storm_and_rescanning_enables_the_button_without_reselecting(qtbot):
    channel = _Channel(storm_problem=INSTALL_HINT)
    widget, controller = _controller(qtbot, channel)
    controller.setResult(_result())
    assert not widget._openInStorm.isEnabled()

    channel.stormProblem = ""
    channel.sigNapariStormAvailabilityChanged.emit()

    assert widget._openInStorm.isEnabled()


def test_a_session_without_the_endpoint_controller_says_so_instead_of_offering_a_dead_button(qtbot):
    from imswitch.improcess.controller.CommunicationChannel import CommunicationChannel

    channel = CommunicationChannel(None)
    assert "not available" in channel.getNapariStormProblem()

    channel.setNapariStormOpener(type("Opener", (), {"napariStormProblem": lambda self: ""})())
    assert channel.getNapariStormProblem() == ""
    channel.setNapariStormOpener(type("Opener", (), {"napariStormProblem": lambda self: "why not"})())
    assert channel.getNapariStormProblem() == "why not"


class _SuppressingChannel(_Channel):
    """A channel whose embedded viewer has handed ``held`` to napari-storm."""

    def __init__(self):
        super().__init__()
        self.held = set()
        self.sigPointCloudSuppressionChanged = _Signal()

    def getPointCloudViewerProblem(self, result=None):
        if result is not None and id(result) in self.held:
            return "This result is shown in napari-storm's dock; use the controls there."
        return ""


def test_the_controls_step_aside_while_the_result_is_in_napari_storms_dock(qtbot):
    channel = _SuppressingChannel()
    widget, controller = _controller(qtbot, channel)
    channel.sigPointCloudSuppressionChanged.connect(controller._onPointCloudSuppressionChanged)
    result = _result()
    controller.setResult(result)
    assert widget.controlsEnabled()

    channel.held.add(id(result))
    channel.sigPointCloudSuppressionChanged.emit(result)
    assert not widget.controlsEnabled()
    assert "napari-storm's dock" in widget._status.text()
    # The settings would change a hidden cloud: nothing is sent.
    assert controller._result is None

    channel.held.discard(id(result))
    channel.sigPointCloudSuppressionChanged.emit(result)
    assert widget.controlsEnabled()


def test_the_viewer_names_a_result_it_handed_to_napari_storm():
    from imswitch.improcess.controller.CommunicationChannel import CommunicationChannel
    from imswitch.improcess.controller.ReconstructionViewController import (
        ReconstructionViewController,
    )

    result = _result()
    display = type("Display", (), {
        "problem": "", "is_suppressed": lambda self, r: r is result,
    })()
    provider = ReconstructionViewController.__new__(ReconstructionViewController)
    provider._widget = type("W", (), {"napariStormDisplay": display})()
    channel = CommunicationChannel(None)
    channel.setResultProvider(provider)

    assert "napari-storm's dock" in channel.getPointCloudViewerProblem(result)
    assert channel.getPointCloudViewerProblem(_result("other")) == ""
    assert channel.getPointCloudViewerProblem() == ""


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
