from pathlib import Path
import os
import subprocess
import sys

import pytest


pytestmark = [pytest.mark.nohardware, pytest.mark.ui]


PROFILE_PATH = (
    Path(__file__).resolve().parent
    / "_data"
    / "user_defaults"
    / "imcontrol_setups"
    / "example_no_hardware.json"
)


from imswitch.testing.viewer_stub import install_viewer_stubs as _install_gui_dependency_stubs  # noqa: E402,F401


def test_no_hardware_profile_constructs_imcontrol_ui(tmp_path):
    """Build the no-hardware ImControl UI in a fresh interpreter.

    The stubs :func:`_install_gui_dependency_stubs` installs must be in place
    before any ImSwitch GUI module is imported: ``EmbeddedNapari`` derives
    from ``napari.Viewer`` at import time, and a class already bound to the
    real napari runs the real viewer against the stubbed package and fails.
    A shared pytest process cannot promise that order once any other test
    has imported the real napari, so the construction runs in a child
    interpreter of its own.
    """
    home = tmp_path / "home"
    script = (
        "from imswitch.test_no_hardware_ui_smoke import _construct_imcontrol_ui\n"
        f"_construct_imcontrol_ui({str(home)!r})\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", MPLBACKEND="Agg")
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=str(Path(__file__).resolve().parents[1]),
        env=env, capture_output=True, text=True, timeout=600,
    )
    assert completed.returncode == 0, (
        f"the ImControl UI did not construct (exit {completed.returncode}):\n"
        f"{completed.stdout[-2000:]}\n{completed.stderr[-6000:]}"
    )


def _construct_imcontrol_ui(home: str) -> None:
    """The smoke check proper; runs in a fresh interpreter (see the test above)."""
    os.environ["HOME"] = str(home)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _install_gui_dependency_stubs()

    from imswitch import imcontrol
    from imswitch.imcommon import prepareApp
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.model import Options
    from imswitch.imcontrol.view import ViewSetupInfo

    user_root = Path(home) / "ImSwitchConfig"
    dirtools._baseUserFilesDir = user_root
    dirtools.UserFileDirs.Root = str(user_root)
    dirtools.UserFileDirs.Config = str(user_root / "config")
    assert Path(dirtools.UserFileDirs.Root).is_relative_to(Path(home))

    from imswitch.imcommon.controller import ModuleCommunicationChannel
    from imswitch.imcontrol.controller.ImConMainController import ImConMainController

    # view.close() below asks "Save the current widget state?" in a modal box
    # that nobody answers offscreen; the test hung there after passing.
    ImConMainController._shouldSaveWidgetStateOnClose = lambda self: False

    view_setup_info = ViewSetupInfo.from_json(PROFILE_PATH.read_text(), infer_missing=True)
    options = Options(setupFileName=PROFILE_PATH.name)
    module_comm_channel = ModuleCommunicationChannel()
    module_comm_channel.register(imcontrol)

    app = prepareApp()
    view = None
    controller = None

    try:
        view, controller = imcontrol.getMainViewAndController(
            module_comm_channel,
            overrideSetupInfo=view_setup_info,
            overrideOptions=options,
        )
        app.processEvents()

        expected_widgets = {
            "Settings",
            "View",
            "Recording",
            "Image",
            "Positioner",
            "ViewerTools",
            "LineProfile",
        }
        assert expected_widgets.issubset(view.widgets.keys())
        assert expected_widgets.issubset(controller.controllers.keys())
        assert view.centralWidget() is not None
        assert view.centralWidget().layout().count() == 1
        assert view.docks
    finally:
        if view is not None:
            view.close()
            app.processEvents()
