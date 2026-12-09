"""``--scale`` on the launchers other than ``imswitch`` itself."""
import inspect

import pytest

from imswitch.imcontrol.view.configeditor import editor


@pytest.mark.parametrize("argv, scale, left", [
    (["prog"], None, ["prog"]),
    (["prog", "folder"], None, ["prog", "folder"]),
    (["prog", "--scale", "0.8", "folder"], "0.8", ["prog", "folder"]),
    (["prog", "folder", "--scale=1.25"], "1.25", ["prog", "folder"]),
])
def test_the_config_studio_takes_scale_and_keeps_the_folder_first(argv, scale, left):
    assert editor._take_scale_argument(argv) == scale
    assert argv == left


def test_the_config_studio_scale_sets_the_qt_factor(monkeypatch):
    monkeypatch.delenv("QT_SCALE_FACTOR", raising=False)
    monkeypatch.delenv("IMSWITCH_UI_SCALE", raising=False)
    editor._apply_ui_scale(None)
    assert "QT_SCALE_FACTOR" not in __import__("os").environ
    editor._apply_ui_scale("nonsense")
    assert "QT_SCALE_FACTOR" not in __import__("os").environ
    monkeypatch.setenv("IMSWITCH_UI_SCALE", "0.9")
    editor._apply_ui_scale(None)
    assert float(__import__("os").environ["QT_SCALE_FACTOR"]) == 0.9
    editor._apply_ui_scale("0.8")                      # the argument wins
    assert float(__import__("os").environ["QT_SCALE_FACTOR"]) == 0.8


@pytest.mark.parametrize("module", ["imswitch.improcess.__main__", "imswitch.imcontrol.__main__"])
def test_the_module_launchers_pass_scale_on(module, monkeypatch):
    import importlib
    import sys

    launcher = importlib.import_module(module)
    seen = {}

    class _Stop(Exception):
        pass

    def fakePrepareApp(scale=None, identity=None):
        seen["scale"] = scale
        raise _Stop

    monkeypatch.setattr(launcher, "prepareApp", fakePrepareApp)
    monkeypatch.setattr(sys, "argv", ["prog", "--scale", "0.8"])
    with pytest.raises(_Stop):
        launcher.main()
    assert seen["scale"] == 0.8
    assert "--scale" in inspect.getsource(launcher.main)
