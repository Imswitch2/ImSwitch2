"""
Root conftest.py: stub optional GUI/hardware packages so unit tests can be
collected and run without a full ImSwitch installation.

napari and vispy are only needed for the live-view widgets; the storers,
signal designers, and other unit-tested components do not use them at runtime.

It also puts the repository root on ``sys.path`` so tests can import top-level
modules that ship in the repo but are not part of the installed distribution --
``scripts/utilities`` (via ``sys.path``) above all. ``python -m pytest`` adds the working directory
implicitly, which is why this is invisible locally, but the ``pytest`` console
script used in CI does not. Without it, a test importing one of those modules
fails to collect at all, taking its whole lane down with it.
"""
import os
import sys
from unittest.mock import MagicMock


def _give_this_process_its_own_home():
    """Point ``HOME`` at a folder of this process's own, before anything imports imswitch.

    ImSwitch writes to the user folder when it is *imported* (the shipped
    defaults are copied there, ``modules.json`` and the options are written),
    and reads those files back at the same moment. With one ``HOME`` shared by
    the workers of a parallel run -- which is every run, on CI -- a worker that
    imports while another is writing reads half a file (a ``JSONDecodeError``
    during collection, for one). It also kept the tests writing to the
    developer's real ``~/ImSwitchConfig``. ``IMSWITCH_TEST_KEEP_HOME=1`` leaves
    ``HOME`` alone.
    """
    if os.environ.get("IMSWITCH_TEST_KEEP_HOME"):
        return
    import atexit
    import shutil
    import tempfile

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    home = tempfile.mkdtemp(prefix=f"imswitch-test-home-{worker}-")
    os.environ["HOME"] = home
    os.environ["USERPROFILE"] = home
    atexit.register(shutil.rmtree, home, ignore_errors=True)


_give_this_process_its_own_home()

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Operator scripts under scripts/utilities are not a package; tests import them
# by module name (aa_aotf_calibration).
_UTILITIES = os.path.join(_REPO_ROOT, "scripts", "utilities")
if _UTILITIES not in sys.path:
    sys.path.insert(0, _UTILITIES)


def _stub_if_missing(pkg_root, submodules=()):
    """Register MagicMock stubs when optional packages are missing or broken."""
    try:
        __import__(pkg_root)
    except Exception:
        sys.modules[pkg_root] = MagicMock()
    for sub in submodules:
        module_name = f"{pkg_root}.{sub}"
        try:
            __import__(module_name)
        except Exception:
            sys.modules[module_name] = MagicMock()


_stub_if_missing("napari", [
    "utils",
    "utils.translations",
    "utils.colormaps",
    "utils.events",
])

_stub_if_missing("vispy", [
    "color",
    "scene",
    "scene.visuals",
    "visuals",
    "visuals.transforms",
])

_stub_if_missing("matplotlib", [
    "backends",
    "backends.backend_qt5agg",
    "figure",
    "pyplot",
])


import pytest


@pytest.fixture(autouse=True)
def _memory_limits_start_from_the_literals():
    """Every test sees the built-in memory limits unless it configures its own.

    ``memory_limits.configure`` is process-global (the limits are per machine),
    so a test that boots a module would otherwise leave its options in force
    for every later test in the worker, and a test that patches one of the
    literals would then be testing nothing.
    """
    from imswitch.imcommon.model import memory_limits
    memory_limits.reset()
    yield
    memory_limits.reset()


# ---------------------------------------------------------------------------
# Qt hygiene shared by every GUI test
# ---------------------------------------------------------------------------
#
# Many tests build widgets (pyqtgraph plots above all) without ``qtbot.addWidget``
# and without a parent, so they sit in reference cycles until the garbage
# collector gets to them, and dozens of modules make their own module-scoped
# ``qapp`` that creates the ``QApplication`` and does not keep it, so it is
# destroyed when its module ends and the next module makes another one. The
# leftovers are then destroyed whenever the collector next runs -- in the middle
# of an unrelated test, against an application they were not made under, piece
# by piece in whatever order it finds them (a pyqtgraph ``LabelItem`` whose
# ``QGraphicsTextItem`` was already gone) while that test's event loop delivers
# the survivor a resize. The result is a segfault in pytest-qt's
# ``processEvents`` after a test, in one worker of a parallel run, with a
# different victim each time -- and it depends on how many objects every earlier
# test allocated (that is when the collector runs), so whether it happens
# changes with the order and with unrelated fixtures.
#
# So: the process holds one ``QApplication`` for its whole life (a module's own
# ``QApplication.instance() or QApplication([])`` finds it), and a test that
# leaves new top-level widgets behind has them collected, and the events they
# queued delivered, before the next test starts -- at a point of our choosing
# instead of the collector's. Everything imported by the time the first test
# runs is frozen first (``gc.freeze``), which is what keeps that collection
# from costing the 60-130 ms a full pass over a GUI process's heap takes.

_QT_APPLICATION = None


@pytest.fixture(scope="session", autouse=True)
def _one_qapplication_for_the_whole_session():
    """Create the ``QApplication`` once and keep it until the interpreter exits."""
    global _QT_APPLICATION
    import gc
    gc.collect()
    gc.freeze()         # the imported world is not what the per-test collections look for
    try:
        from qtpy import QtWidgets
    except Exception:  # no Qt in this environment: nothing to hold
        yield
        return
    _QT_APPLICATION = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield
    # not released here: dropping the last reference would delete it under
    # every widget that is still alive


@pytest.fixture(autouse=True)
def _collect_what_a_gui_test_leaves_behind():
    try:
        from qtpy import QtWidgets
    except Exception:
        yield
        return
    app = QtWidgets.QApplication.instance()
    before = list(QtWidgets.QApplication.topLevelWidgets()) if app is not None else []
    yield
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    after = QtWidgets.QApplication.topLevelWidgets()
    if len(after) == len(before) and all(a is b for a, b in zip(after, before)):
        return              # nothing new: nothing to collect
    import gc
    gc.collect()
    app.processEvents()


# ---------------------------------------------------------------------------
# The acquisition gate must be empty when a test ends
# ---------------------------------------------------------------------------
#
# ``get_acquisition_gate()`` is one object per process, and every scan run,
# run-less scan iteration and recording holds a ticket in it until it has
# ended. A test that arms a scan or starts a recording and never ends it leaves
# the ticket behind for every later test in the same worker, and the one that
# then asks for maintenance (a device reconnect) fails with
# ``MaintenanceBlockedError: ... blocked while acquisitions run`` -- in a
# parallel run, depending on which tests share a worker. So the leaking test is
# the one that fails, naming what it left, and the gate is cleared so nobody
# else is blamed. A recording releases its ticket from its worker thread a
# moment after the signal a test waits for, hence the short grace period.

_GATE_DRAIN_GRACE_S = 3.0


@pytest.fixture(autouse=True)
def _a_test_leaves_no_acquisition_ticket_behind():
    yield
    try:
        from imswitch.imcontrol.model.devices.acquisition_gate import get_acquisition_gate
    except Exception:  # imcontrol not importable here: nothing can hold a ticket
        return
    import time
    gate = get_acquisition_gate()
    deadline = time.monotonic() + _GATE_DRAIN_GRACE_S
    while gate.active() and time.monotonic() < deadline:
        time.sleep(0.02)
    left = gate.active()
    if not left:
        return
    with gate._lock:
        gate._tickets.clear()
    pytest.fail(
        "this test left acquisition tickets in the process-wide gate: "
        + ", ".join(left)
        + " (end the scan it armed / stop the recording it started, or release "
        "the tickets in its teardown)",
        pytrace=False,
    )
