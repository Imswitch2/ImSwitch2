"""The Recording panel's Open button must not raise when the machine has no
file manager (headless Linux without xdg-open): it logs a warning instead."""
from types import SimpleNamespace

from imswitch.imcommon.model import ostools
from imswitch.imcontrol.controller.controllers.RecordingController import RecordingController


def test_open_folder_without_file_manager_only_warns(tmp_path, monkeypatch):
    warnings = []
    ctrl = RecordingController.__new__(RecordingController)
    ctrl._RecordingController__logger = SimpleNamespace(warning=warnings.append)
    ctrl._widget = SimpleNamespace(getRecFolder=lambda: str(tmp_path / 'rec'))

    def fail(_folder):
        raise ostools.OSToolsError('no xdg-open')
    monkeypatch.setattr(ostools, 'openFolderInOS', fail)

    ctrl.openFolder()

    assert (tmp_path / 'rec').is_dir()
    assert len(warnings) == 1 and 'no xdg-open' in warnings[0]
