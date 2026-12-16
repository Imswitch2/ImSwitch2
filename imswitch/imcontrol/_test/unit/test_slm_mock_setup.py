"""The shipped STED mock with an SLM (``sted_slm_mock_setup.json``): the STED
demo plus one DVI SLM in mock mode and the SLMs panel, so that the SLMCore
panel can be tried and scripted without hardware."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch import imcontrol
from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.model import setupfolder
from imswitch.imcontrol.view import ViewSetupInfo

pytestmark = pytest.mark.nohardware

SETUP = 'sted_slm_mock_setup.json'
BASE = 'sted_mock_setup.json'
SLM = 'STED SLM'


class _Main:
    def __init__(self):
        self.controllers = {}
        self._moduleCommChannel = ModuleCommunicationChannel()
        self._moduleCommChannel.register(imcontrol)


def _data(name=SETUP):
    return json.loads(Path(setupfolder.shippedSetupPath(name)).read_text(encoding='utf-8'))


def test_it_is_the_sted_mock_plus_one_mock_slm_and_its_panel():
    data, base = _data(), _data(BASE)
    for key in ('detectors', 'lasers', 'positioners', 'scan', 'nidaq', 'processing'):
        assert data[key] == base[key], key
    assert set(data['availableWidgets']) - set(base['availableWidgets']) == {'SLMs', 'SetupModes'}

    assert list(data['slms']) == [SLM]
    slm = data['slms'][SLM]
    assert slm['managerName'] == 'HamamatsuSLMdviManager'
    assert slm['managerProperties'] == {}
    assert slm['simulate'] == 'always'
    # The new format only: nothing the SLMCore migration would have to convert.
    assert set(slm) == {'managerName', 'managerProperties', 'simulate', 'monitorIdx',
                        'definition', 'startup_preferences'}
    assert slm['definition']['identity']['serial_number'].startswith('MOCK')


def test_the_slm_manager_is_a_configured_mock_that_opens_no_display(qapp):
    setup = ViewSetupInfo.from_dict(_data(), infer_missing=True)
    main = _Main()
    master = MasterController(setup, CommunicationChannel(main, setup), main._moduleCommChannel)
    try:
        managers = dict(iter(master.slmsManager))
        assert list(managers) == [SLM]
        manager = managers[SLM]
        assert manager.mockermode is True
        assert manager._windowShown is False
        assert (manager.width, manager.height) == (1272, 1024)
    finally:
        master.closeEvent()


def test_the_slmcore_panel_builds_on_it_with_two_sections_and_uploads_nothing(
        qapp, tmp_path, monkeypatch):
    pytest.importorskip('slmcore.qt')
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.controller.controllers.SLMsController import SLMsController
    from imswitch.imcontrol.view.widgets.SLMsWidget import SLMsWidget

    module = importlib.import_module(SLMsController.__module__)
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    monkeypatch.setattr(module, 'getWidgetStatePersistence', lambda: Mock())

    setup = ViewSetupInfo.from_dict(_data(), infer_missing=True)
    main = _Main()
    master = MasterController(setup, CommunicationChannel(main, setup), main._moduleCommChannel)
    manager = dict(iter(master.slmsManager))[SLM]
    monkeypatch.setattr(manager, 'upload_pattern', Mock())
    widget = SLMsWidget(SimpleNamespace())
    monkeypatch.setattr(widget, 'show_error',
                        lambda title, message: pytest.fail(f'{title}: {message}'))
    controller = None
    try:
        controller = SLMsController(setup, SimpleNamespace(), master,
                                    widget=widget, factory=None, moduleCommChannel=None)
        assert controller.getSLMNames() == [SLM]
        assert controller.getSLMControlMode() == 'editor'
        assert widget.get_panel(SLM) is not None
        assert len(controller.slm_host_bridge.section_addresses()) == 2
        manager.upload_pattern.assert_not_called()
    finally:
        if controller is not None:
            controller.closeEvent()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()
        master.closeEvent()
