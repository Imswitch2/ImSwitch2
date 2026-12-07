"""saveScanParamsToFile / loadScanParamsFromFile tell a script when they did
not do what it asked: a script that loads a scan and runs it must not run
whatever scan the panel held before."""

import json
from unittest import mock

import numpy as np
import pytest

from imswitch.imcontrol.controller.basecontrollers import SuperScanController


def _controller(state=None, applyWarnings=()):
    class Controller:
        pass

    for name in ("saveScanParamsToFile", "loadScanParamsFromFile", "_read_scan_file"):
        setattr(Controller, name, SuperScanController.__dict__[name])
    controller = Controller()
    controller._logger = mock.Mock()
    controller.getComponentState = mock.Mock(return_value=state or {})
    controller.applyComponentState = mock.Mock(return_value=list(applyWarnings))
    return controller


def test_loading_a_missing_file_raises(tmp_path):
    controller = _controller()
    with pytest.raises(OSError):
        controller.loadScanParamsFromFile(str(tmp_path / "typo_scan.json"))
    controller.applyComponentState.assert_not_called()


def test_loading_a_file_that_is_not_json_raises_naming_it(tmp_path):
    path = tmp_path / "scan.json"
    path.write_text("{not json")
    with pytest.raises(ValueError, match="scan.json"):
        _controller().loadScanParamsFromFile(str(path))


def test_loading_a_scan_the_setup_cannot_take_raises_with_the_reason(tmp_path):
    path = tmp_path / "scan.json"
    path.write_text(json.dumps({"analogParameterDict": {"target_device": ["GalvoX"]}}))
    controller = _controller(applyWarnings=["Missing scan positioner(s): GalvoX."])
    with pytest.raises(ValueError, match="GalvoX"):
        controller.loadScanParamsFromFile(str(path))


def test_a_failed_save_raises_and_keeps_the_previous_file(tmp_path):
    path = tmp_path / "backup.json"
    path.write_text(json.dumps({"previous": "scan"}))
    controller = _controller(state={"analogParameterDict": {"axis_length": [object()]}})
    with pytest.raises(TypeError):
        controller.saveScanParamsToFile(str(path))
    assert json.loads(path.read_text()) == {"previous": "scan"}
    assert [p.name for p in tmp_path.iterdir()] == ["backup.json"]


def test_a_save_into_a_missing_folder_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    with pytest.raises(OSError):
        _controller().saveScanParamsToFile(str(blocker / "scan.json"))


def test_numpy_numbers_in_a_scan_are_saved_and_load_back(tmp_path):
    path = tmp_path / "scan.json"
    state = {"analogParameterDict": {"axis_length": [np.int64(10), np.float32(2.5)]}}
    controller = _controller(state=state)
    controller.saveScanParamsToFile(str(path))
    assert json.loads(path.read_text()) == {"analogParameterDict": {"axis_length": [10, 2.5]}}

    controller.loadScanParamsFromFile(str(path))
    controller.applyComponentState.assert_called_once()


def test_a_note_on_a_scan_that_was_applied_is_logged_not_raised(tmp_path):
    from imswitch.imcommon.model.state_contracts import RestoreWarning

    path = tmp_path / "scan.json"
    path.write_text(json.dumps({"analogParameterDict": {}}))
    note = RestoreWarning("It is shown on the Advanced page.", critical=False)
    controller = _controller(applyWarnings=[note])

    controller.loadScanParamsFromFile(str(path))

    controller._logger.warning.assert_called_once_with(note)
