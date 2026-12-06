"""A scan section that names an unknown scanWidgetType, or a cloak that cannot
cloak it, stops startup with a message naming the problem -- as a retired
scan type does -- after closing what was already built. It must not leave a
half-built MasterController (no device supervisor, detector frames never
reaching the image view) that starts as if nothing were wrong."""
import json

import pytest

from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.view import ViewSetupInfo

from .test_simple_point_scan_controller import SETUP, _Main


def _build(**scanChanges):
    data = json.load(open(SETUP))
    data['scan'] = {**data['scan'], **scanChanges}
    setup = ViewSetupInfo.from_json(json.dumps(data), infer_missing=True)
    main = _Main()
    return MasterController(setup, CommunicationChannel(main, setup), main._moduleCommChannel)


@pytest.mark.parametrize('changes, message', [
    ({'scanWidgetType': 'Advnced', 'cloak': None}, "scanWidgetType 'Advnced' is not recognized"),
    ({'scanWidgetType': 'Expert', 'cloak': 'SimplePointScan'}, 'cannot cloak'),
    ({'scanWidgetType': 'Advanced', 'cloak': 'NoSuchCloak'}, 'Unknown scan cloak'),
])
def test_an_unreadable_scan_section_stops_startup_and_closes_what_was_built(
        monkeypatch, changes, message):
    closed = []
    original = MasterController.closeEvent

    def closeEvent(self):
        closed.append(True)
        return original(self)
    monkeypatch.setattr(MasterController, 'closeEvent', closeEvent)

    with pytest.raises(ValueError, match=message) as raised:
        _build(**changes)
    assert 'scan section' in str(raised.value)
    assert closed == [True]


def test_a_valid_scan_section_still_builds_and_wires_the_managers():
    master = _build()
    try:
        assert master.scanManager is not None
        assert master.deviceSupervisor is not None
    finally:
        master.closeEvent()
