"""Auto-screenshot every ImSwitch2 widget for the docs.

Runs a headless (offscreen) Qt application, walks
``imswitch.imcontrol.view.widgets`` for every ``Widget`` subclass, tries
to instantiate it with stub arguments, and writes a PNG to
``docs/images/auto/<WidgetName>.png``.

Usage
-----

Regenerate every widget screenshot::

    python tools/screenshot_widgets.py

Regenerate one widget only::

    python tools/screenshot_widgets.py LaserWidget

Pass ``--show`` to render to the real desktop instead of offscreen (use
when you want to capture a tooltip, menu, or other transient UI).

Captures use ImSwitch2's own dark style sheet, so they look like the
running application; ``--light`` captures in the plain Qt style instead.
Offscreen captures are rendered at twice the pixel density (``--scale 2``, the
default), so they stay sharp on high-resolution screens; the docs show them at
half their pixel width. With ``--show`` the density is the screen's own.
``--out DIR`` writes somewhere other than ``docs/images/auto`` (to compare
a run before replacing the committed images).

Notes
-----

* Widgets are constructed *standalone*, with no controller, no
  hardware, and no signals wired up.  That means they render their
  static layout (buttons, sliders, headers) but the live elements that
  controllers add at runtime (one row per laser, plots, populated
  combo boxes) will be empty.  This is intentional: the goal is to
  keep the layouts in the docs in sync with the code without depending
  on a particular setup file.
* Widgets that need constructor arguments are skipped with a logged
  reason.  When you add a new widget that needs arguments, add a stub
  entry to ``WIDGET_STUBS`` below.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import os
import pkgutil
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The offscreen platform has no OpenGL surface; force the software path so
# QOpenGLWidget-based pages (vispy / pyqtgraph GL) don't print warnings.
os.environ.setdefault("QT_OPENGL", "software")
os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
# Quiet Qt's category logger – we'll surface real errors via our own prints.
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")
# Tell NapariHybridWidget we're in the full-app context, so it renders an
# error frame instead of raising when a napariViewer isn't supplied.
os.environ.setdefault("IMSWITCH_FULL_APP", "1")

ROOT = Path(__file__).resolve().parent.parent
# Set by --out; an environment variable so the per-widget child processes
# write to the same place.
OUT_DIR = Path(os.environ.get("IMSWITCH_SCREENSHOT_OUT") or ROOT / "docs" / "images" / "auto")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _style_app(app) -> None:
    """Style the capture the way ImSwitch2 styles itself.

    The application applies this sheet in ``prepareApp``; a bare
    ``QApplication`` would render the standalone widgets in the platform's
    light style, unlike anything a user sees.  ``--light`` (via
    ``IMSWITCH_SCREENSHOT_LIGHT``, which the child processes inherit) keeps
    the plain style.
    """
    if os.environ.get("IMSWITCH_SCREENSHOT_LIGHT"):
        return
    from imswitch.imcommon.view.guitools.stylesheet import applyApplicationStyle
    applyApplicationStyle(app)


def _import_widget_module(modname: str):
    try:
        return importlib.import_module(modname)
    except Exception as exc:  # noqa: BLE001 - we want any import failure logged
        print(f"  skip {modname}: import failed ({exc})")
        return None


def _discover_widget_classes():
    from imswitch.imcontrol.view.widgets.basewidgets import Widget

    pkg = importlib.import_module("imswitch.imcontrol.view.widgets")
    for _finder, modname, _ispkg in pkgutil.iter_modules(pkg.__path__):
        full = f"{pkg.__name__}.{modname}"
        mod = _import_widget_module(full)
        if mod is None:
            continue
        for name, obj in inspect.getmembers(mod, inspect.isclass):
            if obj.__module__ != full:
                continue
            if not issubclass(obj, Widget) or obj is Widget:
                continue
            if inspect.isabstract(obj):
                continue
            yield name, obj


# Constructor stubs for widgets that need positional args beyond `options`.
# Map: WidgetClassName -> dict of kwargs. The stub is materialized lazily so
# we can build heavyweight objects (mock napariViewers, …) only when needed.
def _stub_napari_viewer():
    """A duck-typed napari viewer good enough for __post_init__ paths.

    Real napari init crashes in offscreen mode; a Mock with the right
    attribute graph is enough for widgets that only call
    ``self.addItemToViewer(...)``, which is itself wrapped in a try-except.
    """
    from unittest.mock import MagicMock
    return MagicMock(name="napariViewerStub")


def _widget_stub_kwargs(name: str) -> dict:
    if name == "ULensesWidget":
        return {"napariViewer": _stub_napari_viewer()}
    return {}


WIDGET_STUBS = ("ULensesWidget",)  # widgets that need extra kwargs; see _widget_stub_kwargs


# ---------------------------------------------------------------------------
# Populators
#
# After a widget is constructed standalone, the screenshot would otherwise
# show an empty frame: the controller (which lives in
# imswitch.imcontrol.controller.controllers) is what normally calls
# `addLaser(...)`, `initControls(...)`, etc. to give the widget content.
#
# Each populator below mimics what the corresponding controller does on
# init, with a small set of fake devices so the screenshot is realistic
# but self-contained.  Register more by adding `"ClassName": _populate_X`
# to POPULATORS.  Populator failures are caught and logged but don't fail
# the capture — an empty layout still beats no screenshot.
# ---------------------------------------------------------------------------


def _populate_laser(w) -> None:
    """Mimic LaserController init: add a few representative laser rows."""
    w.addLaser(
        laserName="405 nm", valueUnits="mW", valueDecimals=1,
        wavelength=405, valueRange=(0, 200), valueRangeStep=1,
    )
    w.addLaser(
        laserName="488 nm", valueUnits="mW", valueDecimals=1,
        wavelength=488, valueRange=(0, 100), valueRangeStep=1,
    )
    w.addLaser(
        laserName="561 nm", valueUnits="mW", valueDecimals=1,
        wavelength=561, valueRange=(0, 150), valueRangeStep=1,
        frequencyRange=(1, 1000, 50),  # modulation-capable laser
    )
    w.addLaser(
        laserName="640 nm", valueUnits="mW", valueDecimals=1,
        wavelength=640, valueRange=(0, 200), valueRangeStep=1,
    )


def _populate_positioner(w) -> None:
    """Mimic PositionerController init: add X/Y/Z axes and a stage."""
    w.addPositioner("X", ["X"], speed=None, joystick=None)
    w.addPositioner("Y", ["Y"], speed=None, joystick=None)
    w.addPositioner("Z", ["Z"], speed=None, joystick=None)


def _populate_scan(w) -> None:
    """Mimic ScanController init for the concrete scan widgets.

    Calls `initControls(positionerNames, TTLDeviceNames, ...)` with a
    representative setup so the scan-parameter grid populates.
    """
    positioners = ["X", "Y", "Z"]
    ttl_devices = ["405 nm", "488 nm", "561 nm", "640 nm"]
    # Different concrete subclasses have slightly different signatures.
    try:
        w.initControls(positioners, ttl_devices, "ms")
    except TypeError:
        # ScanWidgetPointScan.initControls(positionerNames, TTLDeviceNames)
        w.initControls(positioners, ttl_devices)


def _populate_recording(w) -> None:
    # {detectorName: detectorModel}, as RecordingController passes it.
    w.setDetectorList({"Camera0": "Hamamatsu Orca-Flash 4.0",
                       "APD1": "APD-PMT counter"})


def _populate_settings(w) -> None:
    """Add a fake camera with a small set of viewable parameters."""
    from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
        DetectorNumberParameter, DetectorListParameter,
    )
    params = {
        "Exposure": DetectorNumberParameter(
            group="Misc", value=10.0, editable=True, valueUnits="ms"),
        "Gain": DetectorNumberParameter(
            group="Misc", value=1.0, editable=True, valueUnits=""),
        "Image height": DetectorNumberParameter(
            group="Image", value=2048, editable=True, valueUnits="px"),
        "Image width": DetectorNumberParameter(
            group="Image", value=2048, editable=True, valueUnits="px"),
        "Trigger source": DetectorListParameter(
            group="Acquisition", value="Internal", editable=True,
            options=["Internal", "External", "Software"]),
    }
    w.addDetector(
        detectorName="Camera0",
        detectorModel="Hamamatsu Orca-Flash 4.0",
        detectorParameters=params,
        detectorActions={},
        supportedBinnings=[1, 2, 4],
        roiInfos={},
    )


def _populate_focuslock(w) -> None:
    """Set proportional/integral gains; mimic FocusLockController init."""
    w.setKp(0.05)
    w.setKi(0.01)


def _populate_rotator(w) -> None:
    w.addRotator("Half-wave plate")
    w.addRotator("Quarter-wave plate")


def _populate_fft(w) -> None:
    """Render a synthetic FFT-looking image so the widget isn't empty."""
    import numpy as np
    n = 256
    yy, xx = np.mgrid[-n//2:n//2, -n//2:n//2].astype(np.float32)
    r = np.hypot(xx, yy)
    # Bright DC + a couple of ring features → looks like a real FFT magnitude.
    img = (
        np.exp(-(r / 4) ** 2) * 6
        + np.exp(-((r - 40) / 6) ** 2) * 2
        + np.exp(-((r - 80) / 8) ** 2) * 1
    )
    rng = np.random.default_rng(0)
    img += rng.standard_normal(img.shape) * 0.05
    w.setImage(img.astype(np.float32))
    w.updateImageLimits(n, n)
    w.updatePosLines(0.5, n, n)


def _populate_lifetime(w) -> None:
    """A decay, a bimodal lifetime distribution and the card's roles."""
    import numpy as np
    rng = np.random.default_rng(0)
    t = (np.arange(391) + 0.5) * 0.032
    decay = 4000 * np.exp(-np.clip(t - 0.5, 0, None) / 2.5) * (t > 0.5) + 2.0
    w.updateDecay(t, rng.poisson(decay), peak_ns=0.5, background_per_bin=2.0,
                  direction='forward', tau_ns=2.5, binwidth_ps=32)
    # Bimodal: a slow (~3.5 ns) and a fast (~1.2 ns) population.
    sample = np.concatenate([rng.normal(3.5, 0.4, 4000), rng.normal(1.2, 0.2, 2000)])
    w.updateLifetimeHistogram(sample[sample > 0].astype(np.float32))
    w.updatePhasor(0.42, 0.47)
    for key, value in dict(fit_method='moment', min_counts=20, rep_rate_mhz=80.0, binwidth_ps=32,
                           n_bins=391, t0_ps=1300, background_hz=2000.0, tau_min_ns=0.5,
                           tau_max_ns=5.0).items():
        w.setSetting(key, value)
    w.updateLifetimeHistogram(sample[sample > 0].astype(np.float32))
    w.setDetectors(['FLIM'], 'FLIM')
    w.setRoles(['photons', 'laser_sync', 'line_clock', 'frame_clock'])
    w.updateRates({'photons': 1.2e6, 'laser_sync': 80e6, 'line_clock': 0.0, 'frame_clock': 0.0})
    w.setStatusStrip('● photons 1.20 Mcps   ● laser_sync 80.00 Mcps   ● line_clock 0 cps   '
                     '● frame_clock 0 cps   pile-up max 2 %   overflows 0   [mock]')


def _lifetime_variant_gated(w) -> None:
    """The Gated STED view with the shipped preset loaded as regions."""
    w.setMode('Gated STED')
    w.setGates([dict(name='early', start_ns=0.5, stop_ns=2.5, reference='peak'),
                dict(name='late', start_ns=2.5, stop_ns=8.0, reference='peak')])
    w.setPresets(['sted_early_late', 'detection_window'])
    w.ratioCheck.setChecked(True)
    w.setStedMarker(0.8)
    w.setGateStatus('preset sted_early_late: 2 gate(s), applied on the next Run.')


def _lifetime_variant_tau(w) -> None:
    import numpy as np
    rng = np.random.default_rng(1)
    w.setMode('Tau STED')
    intensity = rng.gamma(4.0, 60.0, 3000)
    tau = np.where(rng.random(3000) < 0.6, rng.normal(2.5, 0.25, 3000), rng.normal(1.0, 0.15, 3000))
    w.updateScatter(intensity, tau)
    w.pileupMapCheck.setChecked(True)


def _lifetime_variant_signals(w) -> None:
    w.setMode('Signals')
    w.setTriggerLevel('photons', -0.25)
    w.setTriggerLevel('laser_sync', 0.5)
    w.setTriggerLevel('line_clock', 0.5)
    w.setTriggerLevel('frame_clock', 0.5)
    w.updateRates({'photons': 1.2e6, 'laser_sync': 80e6, 'line_clock': 0.0, 'frame_clock': 0.0},
                  direction='forward', filter_on=False, overflows=0)
    w.setPreflight([
        ('ok', 'FLIM pre-flight: green with warnings'),
        ('ok', '[ok]   card connected: Time Tagger X (mock), MOCK-000001'),
        ('ok', '[ok]   laser sync rate matches laser_rep_rate_mhz: 80.0000 MHz'),
        ('ok', '[ok]   TCSPC window spans the laser period: 391 x 32 ps = 12.51 ns'),
        ('warn', '[WARN] background_rate_hz is 0: measure it (tutorial 03)'),
        ('ok', '[ok]   photon rate 1.20 Mcps, pile-up 1.5 % at 100 us dwell'),
        ('skipped', '[skip] line clock edges: needs a scan (tutorial 07)'),
        ('skipped', '[skip] last frame closes: needs a scan (tutorial 08)'),
    ])


#: Extra captures per widget: ``<WidgetName>-<variant>.png`` after the base
#: image, each applied on top of the populated widget.
_VARIANTS = {
    "LifetimeWidget": (
        ("gated", _lifetime_variant_gated),
        ("tau", _lifetime_variant_tau),
        ("signals", _lifetime_variant_signals),
    ),
}


def _populate_beadrec(w) -> None:
    """Drop a synthetic bead reconstruction image into the viewport."""
    import numpy as np
    rng = np.random.default_rng(42)
    img = np.zeros((128, 128), dtype=np.float32)
    # Sprinkle gaussian beads.
    yy, xx = np.mgrid[:128, :128]
    for _ in range(15):
        cy, cx = rng.integers(10, 118, size=2)
        sigma = rng.uniform(1.5, 3.5)
        amp = rng.uniform(0.6, 1.0)
        img += amp * np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * sigma ** 2)))
    img += rng.standard_normal(img.shape) * 0.02
    w.updateImage(img)


def _populate_alignment_line(w) -> None:
    w.setLineAngle(30)
    w.setLineVisibility(True)


def _populate_align_average(w) -> None:
    """Push a synthetic time-series into the average-over-ROI plot."""
    import numpy as np
    t = np.linspace(0, 6 * np.pi, 200)
    series = 50 + 8 * np.sin(t) + np.random.default_rng(1).standard_normal(200)
    for v in series:
        w.updateGraph(float(v))


def _populate_align_xy(w) -> None:
    """Show a synthetic ROI projection: a spot on a noisy background.

    ``ProjectionGraph.updateGraph`` takes the whole profile at once, as
    ``AlignXYController`` passes it.
    """
    import numpy as np
    x = np.arange(200)
    profile = (100 + 800 * np.exp(-((x - 110) / 12.0) ** 2)
               + np.random.default_rng(2).standard_normal(200) * 15)
    w.updateGraph(profile)


def _populate_tiling(w) -> None:
    w.setLabel("Idle")
    w.setProgress(0, 9)
    w.setRunning(False)


def _populate_leicastand(w) -> None:
    w.setCubeChoices(["DAPI", "GFP", "RFP", "Cy5", "Empty"])
    w.setCurrentCube("GFP")
    w.setMode("Manual")
    w.setCurrentPortSide("Right")
    w.setConnected(True)


def _populate_bftimelapse(w) -> None:
    # {detectorName: detectorManager}; only the names are used.
    w.setDetectorList({"Camera0": None, "APD1": None})


def _populate_rotation_scan(w) -> None:
    w.initControls()
    try:
        w.setPolPositionText("0.0°")
    except Exception:
        pass


def _populate_watcher(w) -> None:
    """Best-effort: trigger a file-list refresh so the empty state renders."""
    try:
        w.updateFileList()
    except Exception:
        pass


def _populate_ulenses(w) -> None:
    """Drop a fake lens-grid onto the (mock) scatter visual."""
    import numpy as np
    xs, ys = np.meshgrid(np.arange(0, 1000, 100), np.arange(0, 1000, 100))
    w.setData(xs.flatten(), ys.flatten())


POPULATORS = {
    "FlipMirrorWidget": lambda widget: widget.addFlipMirror("Detection path", {0: "Bypass", 1: "Mirror"}),
    "WellPlateWidget": lambda widget: widget.add_plate_view("Mock stage"),
    "LaserWidget": _populate_laser,
    "PositionerWidget": _populate_positioner,
    "ScanWidgetBase": _populate_scan,
    "ScanWidgetAdvanced": _populate_scan,
    "ScanWidgetMoNaLISA": _populate_scan,
    "ScanWidgetPointScan": _populate_scan,
    "RecordingWidget": _populate_recording,
    "SettingsWidget": _populate_settings,
    "FocusLockWidget": _populate_focuslock,
    "RotatorWidget": _populate_rotator,
    "FFTWidget": _populate_fft,
    "LifetimeWidget": _populate_lifetime,
    "BeadRecWidget": _populate_beadrec,
    "AlignmentLineWidget": _populate_alignment_line,
    "AlignAverageWidget": _populate_align_average,
    "AlignXYWidget": _populate_align_xy,
    "TilingWidget": _populate_tiling,
    "LeicaStandWidget": _populate_leicastand,
    "BFTimelapseWidget": _populate_bftimelapse,
    "RotationScanWidget": _populate_rotation_scan,
    "WatcherWidget": _populate_watcher,
    "ULensesWidget": _populate_ulenses,
}


def _populate(widget, name: str) -> None:
    populator = POPULATORS.get(name)
    if populator is None:
        return
    try:
        populator(widget)
    except Exception as exc:  # noqa: BLE001
        print(f"    populate({name}) skipped: {type(exc).__name__}: {exc}")
        if os.environ.get("IMSWITCH_SCREENSHOT_DEBUG"):
            traceback.print_exc(limit=2)


def _get_options():
    """Return a real ``Options`` dataclass for widget construction.

    Several widgets read ``self._options.recording.outputFolder`` /
    ``self._options.watcher.outputFolder`` at __init__ time, so a bare
    dict won't do.  ``optionsBasic`` is a fully populated test fixture.
    """
    from imswitch.imcontrol._test import optionsBasic
    # WatcherWidget lists this folder when it is built; in a fresh HOME it
    # does not exist yet.
    os.makedirs(optionsBasic.watcher.outputFolder, exist_ok=True)
    return optionsBasic


def _instantiate(cls):
    """Try increasingly forgiving constructor signatures.

    Construction errors other than a signature mismatch (e.g. a widget
    calling a deprecated pyqtgraph API at __init__ time) are raised to
    the caller so they show up in the summary and the widget is skipped.
    """
    options = _get_options()
    if cls.__name__ in WIDGET_STUBS:
        return cls(options, **_widget_stub_kwargs(cls.__name__))
    # Most widgets: Widget.__init__(self, options, *args, **kwargs)
    try:
        return cls(options)
    except TypeError as exc:
        # Distinguish "wrong number of args" (try the no-arg form) from a
        # TypeError raised deeper inside the constructor (propagate it).
        if "argument" not in str(exc) and "positional" not in str(exc):
            raise
    # Some subclasses use *args/**kwargs and don't forward options
    return cls()


def _grab(widget, path: Path) -> None:
    widget.adjustSize()
    size = widget.sizeHint()
    if size.isValid() and size.width() > 0 and size.height() > 0:
        widget.resize(size)
    else:
        widget.resize(480, 320)
    widget.show()
    # Force a render pass without entering the event loop
    from qtpy import QtCore
    QtCore.QCoreApplication.processEvents(
        QtCore.QEventLoop.AllEvents, 200
    )
    pixmap = widget.grab()
    widget.hide()
    # Logical size: at --scale 2 an empty 22x22 frame is 44x44 pixels.
    ratio = pixmap.devicePixelRatio() or 1
    width, height = pixmap.width() / ratio, pixmap.height() / ratio
    if width < 32 or height < 32 or _is_blank(pixmap):
        # A widget whose content its controller adds renders as an empty
        # frame; a blank image is worse than none.
        raise RuntimeError(
            f"empty capture ({width:g}x{height:g}): its content is "
            "added by the controller; use --mock-setup for a populated one"
        )
    pixmap.save(str(path), "PNG")


def _is_blank(pixmap) -> bool:
    """True when everything inside the frame's border is one flat colour.

    An empty panel (``ScanWidgetExpert``, ``SLMsWidget`` before their
    controllers fill them) grabs as a rounded frame around nothing; its
    border is anti-aliased, so only the inside is checked.
    """
    from qtpy import QtGui

    image = pixmap.toImage().convertToFormat(QtGui.QImage.Format_RGB32)
    w, h = image.width(), image.height()
    mx, my = max(4, w // 16), max(4, h // 16)
    colours = set()
    for y in range(my, h - my, max(1, (h - 2 * my) // 64)):
        for x in range(mx, w - mx, max(1, (w - 2 * mx) // 64)):
            colours.add(image.pixel(x, y))
            if len(colours) > 2:
                return False
    return True


# ---------------------------------------------------------------------------
# Dialogs
#
# Start-up dialogs that are not ``Widget`` subclasses, built as the
# application builds them and saved as ``<name>.png``.
# ---------------------------------------------------------------------------


def _dialog_setup_picker():
    """The setup picker of a first start, as ``imcontrol.getMainViewAndController`` shows it."""
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.view.PickSetupDialog import PickSetupDialog

    dialog = PickSetupDialog()
    # The setups shipped in the package, which a first start copies into
    # ImSwitchConfig/imcontrol_setups; written as the user's own folder.
    from imswitch.imcommon.model.dirtools import DataFileDirs
    shipped = Path(DataFileDirs.UserDefaults) / "imcontrol_setups"
    setups = configfiletools.getSetupList(str(shipped))
    dialog.setFolder(os.path.join("~", "ImSwitchConfig", "imcontrol_setups"))
    dialog.setSetups(setups)
    dialog.setSelectedSetup(configfiletools._defaultSetupFileName(setups))
    return dialog


def _dialog_module_selection():
    """Preferences -> Set active modules..., with every module of a new installation enabled."""
    from imswitch.imcommon.model import modulesconfigtools
    from imswitch.imcommon.view.PickModulesDialog import PickModulesDialog

    dialog = PickModulesDialog()
    modules = modulesconfigtools.getAvailableModules()
    dialog.setModules(modules)
    dialog.setSelectedModules(list(modules))
    return dialog


#: Output name (without ``.png``) -> builder of the dialog to capture.
DIALOGS = {
    "setup-picker": _dialog_setup_picker,
    "module-selection": _dialog_module_selection,
}


def _capture_mock_setup(setup_name: str) -> int:
    """Spin up the full ImSwitch2 main view with a mock setup and grab every dock.

    Uses the same ``prepareUI`` helper as the UI tests, so each widget is
    constructed with its controller wired up: laser rows are populated
    from the setup's ``lasers`` dict, positioner axes from ``positioners``,
    etc.  Output filenames are prefixed with ``mock-<dockKey>.png``.
    """
    from qtpy import QtCore, QtWidgets

    from imswitch.imcommon.model.dirtools import DataFileDirs
    from imswitch.imcontrol.view import ViewSetupInfo
    from imswitch.imcontrol._test import optionsBasic
    from imswitch.imcontrol._test.ui import getApp, prepareUI

    setup_path = Path(DataFileDirs.UserDefaults) / "imcontrol_setups" / setup_name
    if not setup_path.exists():
        print(f"  ERROR: setup not found: {setup_path}")
        return 2
    setup = ViewSetupInfo.from_json(setup_path.read_text())

    app = getApp()
    # Nobody is there to answer a modal: a restore warning at start-up or the
    # "save widget state?" question on close would stall the pass until its
    # timeout. Answer No, which also keeps the mock session out of the saved
    # state.
    def _no(*_args, **_kwargs):
        return QtWidgets.QMessageBox.No

    for dialog in ("question", "warning", "information", "critical"):
        setattr(QtWidgets.QMessageBox, dialog, staticmethod(_no))
    main_view = prepareUI(optionsBasic, setup)

    # A common full-HD screen, so the docks get the room they would have in use.
    main_view.resize(1920, 1080)
    main_view.show()
    QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 500)
    # Let any deferred painting / napari init settle.
    QtCore.QThread.msleep(200)
    QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 500)
    # Size the panels for what they now hold, as Tools -> Reset panel layout
    # does: before the window was shown they were empty and asked for little.
    if hasattr(main_view, "resetDockLayout"):
        main_view.resetDockLayout()
        QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 500)

    successes = failures = 0

    # 1) the whole window
    try:
        main_view.grab().save(str(OUT_DIR / "mock-main-window.png"), "PNG")
        print(f"  wrote {_display_path(OUT_DIR / 'mock-main-window.png')}")
        successes += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  skip mock-main-window: {type(exc).__name__}: {exc}")
        failures += 1

    # 2) each dock individually
    for key, widget in getattr(main_view, "widgets", {}).items():
        path = OUT_DIR / f"mock-{key}.png"
        try:
            widget.adjustSize()
            QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 100)
            pix = widget.grab()
            if pix.isNull() or pix.width() < 4 or pix.height() < 4:
                raise RuntimeError("empty pixmap (widget may be hidden inside a tab)")
            pix.save(str(path), "PNG")
            print(f"  wrote {_display_path(path)}")
            successes += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  skip mock-{key}: {type(exc).__name__}: {exc}")
            if os.environ.get("IMSWITCH_SCREENSHOT_DEBUG"):
                traceback.print_exc(limit=3)
            failures += 1

    main_view.close()
    app.processEvents()
    print(f"\nMock-setup done: {successes} written, {failures} skipped → {_display_path(OUT_DIR)}")
    return 0 if failures == 0 else 1


def _capture_one(name: str) -> int:
    """Render a single widget by class name (called in a child process)."""
    # Qt imports must follow the env-var setup at module top.
    from qtpy import QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    _style_app(app)
    # In the application ImConMainView has imported this submodule before any
    # widget is built, and SLMWidget relies on that (it uses pg.dockarea
    # after importing only pyqtgraph); import it here to match.
    import pyqtgraph.dockarea  # noqa: F401

    if name in DIALOGS:
        out = OUT_DIR / f"{name}.png"
        try:
            dialog = DIALOGS[name]()
            _grab(dialog, out)
            dialog.deleteLater()
            app.processEvents()
            print(f"  wrote {_display_path(out)}")
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"  skip {name}: {type(exc).__name__}: {exc}")
            if os.environ.get("IMSWITCH_SCREENSHOT_DEBUG"):
                traceback.print_exc(limit=3)
            return 1

    target = None
    for cand_name, cls in _discover_widget_classes():
        if cand_name == name:
            target = cls
            break
    if target is None:
        print(f"  skip {name}: not found in widgets package")
        return 2

    out = OUT_DIR / f"{name}.png"
    try:
        widget = _instantiate(target)
        _populate(widget, name)
        _grab(widget, out)
        for variant, apply in _VARIANTS.get(name, ()):
            try:
                apply(widget)
                app.processEvents()
                _grab(widget, OUT_DIR / f"{name}-{variant}.png")
                print(f"  wrote {_display_path(OUT_DIR / f'{name}-{variant}.png')}")
            except Exception as exc:  # noqa: BLE001
                print(f"  skip {name}-{variant}: {type(exc).__name__}: {exc}")
        widget.deleteLater()
        app.processEvents()
        print(f"  wrote {_display_path(out)}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"  skip {name}: {type(exc).__name__}: {exc}")
        if os.environ.get("IMSWITCH_SCREENSHOT_DEBUG"):
            traceback.print_exc(limit=3)
        return 1


def _enumerate_names() -> list[str]:
    return [name for name, _cls in _discover_widget_classes()] + list(DIALOGS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "only",
        nargs="*",
        help="Widget class names to screenshot (default: all).",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Render on the real display instead of offscreen.",
    )
    parser.add_argument(
        "--no-subprocess",
        action="store_true",
        help=(
            "Render every widget in the current process.  Faster, but a "
            "single C-level crash (e.g. SIGSEGV from an OpenGL widget) "
            "kills the whole run.  Default is one subprocess per widget."
        ),
    )
    parser.add_argument(
        "--single",
        metavar="WIDGET",
        help="Internal: render exactly one widget then exit (used by subprocess mode).",
    )
    parser.add_argument(
        "--single-mock",
        metavar="SETUP_JSON",
        help="Internal: run the mock-setup capture once in this process and exit.",
    )
    parser.add_argument(
        "--mock-setup",
        metavar="SETUP_JSON",
        nargs="?",
        const="example_no_hardware.json",
        help=(
            "Also launch ImSwitch2 with the given mock setup file "
            "(default: example_no_hardware.json) and screenshot every "
            "populated dock as docs/images/auto/mock-<dock>.png."
        ),
    )
    parser.add_argument(
        "--mock-only",
        action="store_true",
        help="Skip per-widget capture; only run --mock-setup.",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=2.0,
        metavar="FACTOR",
        help="Pixel density of offscreen captures (default 2: sharp on "
             "high-resolution screens). Ignored with --show, which uses the "
             "screen's own density.",
    )
    parser.add_argument(
        "--light",
        action="store_true",
        help="Capture in the plain Qt style instead of ImSwitch2's dark style sheet.",
    )
    parser.add_argument(
        "--out",
        metavar="DIR",
        help="Write the images to DIR instead of docs/images/auto.",
    )
    args = parser.parse_args()

    if args.show:
        os.environ.pop("QT_QPA_PLATFORM", None)
    elif args.scale and args.scale != 1 and not (args.single or args.single_mock):
        # Before any QApplication exists; the child processes inherit it.
        os.environ["QT_SCALE_FACTOR"] = f"{args.scale:g}"
    if args.light:
        os.environ["IMSWITCH_SCREENSHOT_LIGHT"] = "1"
    if args.out:
        global OUT_DIR
        OUT_DIR = Path(args.out).resolve()
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        os.environ["IMSWITCH_SCREENSHOT_OUT"] = str(OUT_DIR)

    if args.single:
        return _capture_one(args.single)
    if args.single_mock:
        rc = _capture_mock_setup(args.single_mock)
        # Every image is on disk. napari/vispy teardown at interpreter exit
        # can segfault, which would turn a good pass into a failed one, so
        # leave without it.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)

    mock_rc = 0
    if args.mock_setup or args.mock_only:
        setup_name = args.mock_setup or "example_no_hardware.json"
        # Run the full-app pass in a subprocess too: napari/vispy teardown
        # leaks resources on exit and can taint a follow-up Qt run.
        cmd = [sys.executable, str(Path(__file__).resolve()), "--single-mock", setup_name]
        if args.show:
            cmd.append("--show")
        env = os.environ.copy()
        # A throwaway ImSwitchConfig, so the capture does not depend on (or
        # restore) the widget state saved on this computer. Windows resolves
        # the folder from Documents, not HOME, and keeps the real one.
        scratch_home = None
        if os.name != "nt":
            scratch_home = tempfile.mkdtemp(prefix="imswitch-screenshots-")
            env["HOME"] = scratch_home
        try:
            proc = subprocess.run(cmd, env=env, timeout=120)
            mock_rc = proc.returncode if proc.returncode >= 0 else 1
            if proc.returncode < 0:
                print(f"  mock setup: child killed by signal {-proc.returncode}")
        except subprocess.TimeoutExpired:
            print("  mock setup: timeout after 120s")
            mock_rc = 1
        finally:
            if scratch_home:
                shutil.rmtree(scratch_home, ignore_errors=True)
        if args.mock_only:
            return mock_rc

    selected = set(args.only) if args.only else None
    names = [n for n in _enumerate_names() if not selected or n in selected]

    if args.no_subprocess:
        from qtpy import QtWidgets

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        _style_app(app)
        successes = failures = 0
        for name in names:
            rc = _capture_one(name)
            if rc == 0:
                successes += 1
            else:
                failures += 1
        app.processEvents()
        print(f"\nDone: {successes} written, {failures} skipped → {_display_path(OUT_DIR)}")
        return 0 if failures == 0 else 1

    # Subprocess-per-widget: isolates crashes (SIGSEGV from OpenGL contexts
    # in headless mode, vispy/napari teardown, …) so one bad widget never
    # stops the rest.
    successes = failures = 0
    for name in names:
        try:
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--single", name]
                + (["--show"] if args.show else []),
                env=os.environ.copy(),
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            print(f"  skip {name}: timeout after 60s")
            failures += 1
            continue
        if proc.returncode == 0:
            successes += 1
        elif proc.returncode < 0:
            # Negative on POSIX = killed by signal (e.g. -11 == SIGSEGV).
            print(f"  skip {name}: child killed by signal {-proc.returncode}")
            failures += 1
        else:
            failures += 1

    print(f"\nDone: {successes} written, {failures} skipped → {_display_path(OUT_DIR)}")
    return 0 if (failures == 0 and mock_rc == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
