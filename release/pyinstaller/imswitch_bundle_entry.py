"""Entry point used *only* by the PyInstaller bundles.

Kept as a tracked file rather than generated into a temp directory at build
time (which is what the ImSwitch 1.x spec did): PyInstaller's module graph is
easier to reason about when its root script is a real, reviewable file, and a
build failure points at a path that still exists afterwards.

Three things this adds over ``imswitch.__main__``:

* the ``IMSWITCH_IS_BUNDLE`` marker, which tells the update check to look at
  GitHub releases instead of PyPI (see ``CheckUpdatesController``);
* ``--bundle-selftest``, which checks the handful of things that freezing
  silently breaks.  It lives here rather than in ``imswitch.__main__`` because
  it is build tooling, not a product feature -- the wheel has no use for it;
* the choice of application.  The Windows bundle has three executables built
  from this one script -- ``ImSwitch2.exe``, ``ImSwitch2-ImProcess.exe`` and
  ``ImSwitch2-ConfigStudio.exe`` -- and each starts the application its own
  file name names (``launchmodes.BUNDLE_EXECUTABLES``).  The macOS app has
  one executable; its launcher apps start it with ``--modules improcess`` or
  ``--config-studio`` instead.
"""

import multiprocessing
import os
import sys

# FIRST, before ImSwitch is imported and before anything else runs.
#
# multiprocessing starts its resource tracker by spawning
# ``sys.executable -c "from multiprocessing.resource_tracker import main..."``.
# In a frozen app ``sys.executable`` *is* the app and the bootloader ignores
# ``-c``, so that spawn starts a second ImSwitch2 -- which imports zarr, hence
# numcodecs, which creates a ``multiprocessing.Lock()`` at import time, which
# starts a resource tracker, which spawns a third ImSwitch2.  The result is a
# new window every couple of seconds, each process parented by the last, until
# the user kills them all by hand.
#
# PyInstaller's multiprocessing runtime hook already knows how to divert that
# child: it recognises the command, exec()s it and exits.  But it does so from
# inside ``multiprocessing.freeze_support()``, which the hook *replaces* and
# which somebody still has to call.  This is that call.
#
# Nothing here is macOS-specific.  CPython's own ``freeze_support()`` is a no-op
# off Windows, so the name is misleading: what makes this work is PyInstaller's
# replacement, and a frozen build needs it on every platform.
multiprocessing.freeze_support()

# An executable built without a console window (the Config Studio on Windows)
# starts with no stdout and stderr at all, and the first print or traceback
# would take it down.  Give it somewhere to write: the file named by
# IMSWITCH_BUNDLE_OUTPUT (the build's self-test reads its report from there),
# or nowhere.
if sys.stdout is None or sys.stderr is None:
    _sink = open(os.environ.get('IMSWITCH_BUNDLE_OUTPUT') or os.devnull, 'w',
                 encoding='utf-8', errors='replace', buffering=1)
    if sys.stdout is None:
        sys.stdout = _sink
    if sys.stderr is None:
        sys.stderr = _sink

os.environ['IMSWITCH_IS_BUNDLE'] = '1'

import imswitch  # noqa: E402  (must follow the env var)

# Before the application is imported, so that packages a user installed into
# ImSwitchConfig/python_packages are on the path before any module, device
# plugin or script is loaded -- for all three applications, which all start
# here.  Appended: bundled modules always win.  Never raises.
from imswitch.imcommon.model.userpackages import addUserPackagesFolder  # noqa: E402

_USER_PACKAGES = addUserPackagesFolder()

import imswitch.__main__  # noqa: E402
from imswitch.imcommon.model import launchmodes, modulesconfigtools  # noqa: E402

#: Bundle-only option: start the Config Studio (what the macOS launcher app
#: passes; on Windows ImSwitch2-ConfigStudio.exe is the same thing).
CONFIG_STUDIO_ARGUMENT = '--config-studio'

#: Set once this process tree has applied the executable's launch mode.  A
#: restart re-execs the same executable with the environment it had, so a
#: restart that dropped --modules (a module choice made in the ImProcess
#: application) starts the chosen modules instead of ImProcess alone again.
_LAUNCH_MODE_APPLIED = 'IMSWITCH_LAUNCH_MODE_APPLIED'

#: npe2 plugins that ship as hard dependencies of napari.  If these are missing
#: from a bundle, napari's metadata was not collected and the viewer comes up
#: with no layer controls and a dead console -- a failure that looks like a UI
#: bug rather than a packaging one.
_REQUIRED_NPE2_PLUGINS = {'napari', 'napari-console', 'napari-svg'}

#: What the self-test imports from the `hardware` extra (and pyserial): the
#: modules device managers import, including the ones they import by name.
_HARDWARE_MODULES = (
    'serial', 'serial.tools.list_ports',
    'nidaqmx', 'nidaqmx._lib', 'nidaqmx.constants', 'nidaqmx.system',
    'nidaqmx.stream_readers',
    'pyvisa', 'pyvisa_py',
    'pylablib', 'pylablib.devices.Thorlabs',
    'microscope', 'microscope.abc', 'microscope.lights.cobolt',
    'thorlabs_apt_device', 'thorlabs_apt_device.devices.kdc101',
    'thorlabs_apt_device.devices.bsc',
)

# Device plugins the bundle carries (imswitch.spec, BUNDLED_DEVICE_PLUGINS),
# as (kind, manager id) the plugin registry must resolve, and the class too.
_BUNDLED_DEVICE_MANAGERS = (
    ('detector', 'tis.camera-ic4'),
)


def _launchModeOf(argv):
    """The application this process starts: the Config Studio when asked
    for by option, otherwise the one the executable's file name names."""
    if CONFIG_STUDIO_ARGUMENT in argv[1:]:
        return launchmodes.MODE_CONFIG_STUDIO
    return launchmodes.launchModeForExecutable(sys.executable)


def _hasModulesArgument(argv):
    option = modulesconfigtools.MODULES_ARGUMENT
    return any(a == option or a.startswith(option + '=') for a in argv[1:])


def _launch():
    mode = _launchModeOf(sys.argv)
    if mode == launchmodes.MODE_CONFIG_STUDIO:
        # The editor takes its folder from sys.argv[1].
        # (Finder on older macOS adds a -psn_ process serial number.)
        sys.argv[1:] = [a for a in sys.argv[1:]
                        if a != CONFIG_STUDIO_ARGUMENT and not a.startswith('-psn_')]
        from imswitch.imcontrol.view.configeditor.editor import main as configStudio
        configStudio()
        return
    if (mode == launchmodes.MODE_IMPROCESS and not os.environ.get(_LAUNCH_MODE_APPLIED)
            and not _hasModulesArgument(sys.argv)):
        # On the command line, so that an ordinary restart keeps it.
        sys.argv[1:1] = [modulesconfigtools.MODULES_ARGUMENT,
                         ','.join(launchmodes.IMPROCESS_MODULES)]
    os.environ[_LAUNCH_MODE_APPLIED] = '1'
    imswitch.__main__.main()


def _selftest(expected_mode=None):
    """Check what freezing typically breaks.  Returns a process exit code.

    ``expected_mode``: the launch mode this executable must start in
    (``--expect-mode improcess``), so CI checks each executable's name.

    Importing this module has already exercised the heavy part: ``__main__``
    pulls in the whole Qt/napari/vispy GUI stack at module scope, so a bundle
    with a missing hidden import never gets this far.  What is left to check is
    the things that fail *quietly*.
    """

    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    headless = os.environ['QT_QPA_PLATFORM'] in ('offscreen', 'minimal')
    failures = []

    def say(line):
        # Unbuffered: a check that takes the process down with it (an OpenGL
        # one can) would otherwise lose the whole report, which is precisely
        # the moment you need to know how far it got.
        print(line, flush=True)

    def check(label, fn, needs_gl=False):
        if needs_gl and headless:
            say(f'skip  {label} (needs a display; QT_QPA_PLATFORM='
                f'{os.environ["QT_QPA_PLATFORM"]})')
            return
        try:
            detail = fn()
        except Exception as exc:
            failures.append(f'{label}: {type(exc).__name__}: {exc}')
            say(f'FAIL  {label}: {type(exc).__name__}: {exc}')
        else:
            say(f'ok    {label}{f" ({detail})" if detail else ""}')

    def _bundle_flag():
        from imswitch.imcommon.model.dirtools import isBundle

        if not isBundle():
            raise RuntimeError('isBundle() is False inside a bundle')
        return None

    def _own_metadata():
        # The update check asks PyPI about __distname__ and the device plugin
        # registry enumerates the `imswitch.manifest` entry point group; both
        # go through importlib.metadata, which only sees distributions whose
        # .dist-info the spec copied in.  A bundle built from an *editable*
        # install silently lacks this, which is why the build scripts install
        # a wheel instead.
        import importlib.metadata as md

        version = md.version(imswitch.__distname__)
        if version != imswitch.__version__:
            raise RuntimeError(
                f'metadata says {imswitch.__distname__} {version}, '
                f'but imswitch.__version__ is {imswitch.__version__}'
            )
        return f'{imswitch.__distname__} {version}'

    def _data_files():
        from imswitch.imcommon.model.dirtools import DataFileDirs

        setups = os.path.join(DataFileDirs.UserDefaults, 'imcontrol_setups')
        # Sorted into subfolders (mock/, real/, processing/): count the files.
        count = sum(name.endswith('.json')
                    for _root, _dirs, names in os.walk(setups) for name in names)
        if count == 0:
            raise RuntimeError(f'no default setups under {setups}')
        return f'{count} default setups'

    def _monalisa_dlls():
        # Windows bundles carry the optional MoNaLISA DLLs (MONALISA_DLL_DIR
        # at build time); elsewhere they cannot load and are not shipped.
        if os.name != 'nt':
            return 'not applicable (Windows only)'
        from imswitch.improcess.reconstructors.monalisa import native_libs
        if not native_libs.complete(native_libs.packaged_dir()):
            raise RuntimeError(f'not in {native_libs.packaged_dir()} (build with '
                               'MONALISA_DLL_DIR set)')
        return f'in {native_libs.packaged_dir()}'

    def _module_packages():
        # main() imports the enabled module packages by name.  Doing the same
        # here reaches the real manager and widget trees -- and through the
        # recording managers, zarr and numcodecs.  Importing only
        # imswitch.__main__, which this module does at the top, does not: that
        # is how a fork bomb triggered by numcodecs at startup got past this
        # self-test once already.
        import importlib

        for module_id in ('imcontrol', 'improcess', 'imscripting'):
            importlib.import_module(f'imswitch.{module_id}')
        return 'imcontrol, improcess, imscripting'

    def _no_self_respawn():
        # The failure this guards against: multiprocessing starts a helper by
        # re-running the frozen executable, the bootloader ignores the -c it was
        # handed and starts the whole application instead, that copy imports
        # numcodecs and spawns another helper, and so on.  One legitimate
        # resource-tracker child is expected; growth is not.
        import time

        import psutil

        # Force the spawn rather than hoping something above caused it.
        # numcodecs creates a multiprocessing.Lock() at import time; registering
        # that semaphore is what starts the resource tracker.  zarr needs
        # numcodecs, which is why every ImSwitch2 build has it -- but none of the
        # module packages imported above pull it in, so without this line the
        # check watches an idle process and proves nothing.  (Measured: that is
        # exactly what it did on the first attempt.)
        import numcodecs  # noqa: F401

        me = psutil.Process()

        def describe(procs):
            out = []
            for proc in procs:
                try:
                    out.append(' '.join(proc.cmdline()[:4]) or proc.name())
                except psutil.Error:
                    out.append(f'pid {proc.pid} (gone)')
            return '; '.join(out) or 'none'

        before = me.children(recursive=True)
        time.sleep(2.0)
        after = me.children(recursive=True)
        if len(after) > len(before) or len(after) > 1:
            # Don't leave a bomb running behind a failed check.
            for proc in after:
                try:
                    proc.kill()
                except psutil.Error:
                    pass
            raise RuntimeError(
                f'child processes {len(before)} -> {len(after)}, expected at most one '
                f'resource tracker and no growth: {describe(after)}'
            )
        return f'{len(after)} child process(es) after forcing a tracker spawn, stable'

    def _npe2_plugins():
        # Entry-point discovery reads distribution metadata, which PyInstaller
        # drops by default.  This is the single most likely bundle-only defect.
        from npe2 import PluginManager

        pm = PluginManager.instance()
        pm.discover()
        found = {manifest.name for manifest in pm.iter_manifests()}
        missing = _REQUIRED_NPE2_PLUGINS - found
        if missing:
            raise RuntimeError(f'npe2 discovered {sorted(found)}, missing {sorted(missing)}')
        return ', '.join(sorted(found))

    def _scipy():
        # The import that failed at start on the newest macOS: SciPy 1.15's
        # _spropack extension is refused by its loader, and 1.15 is the last
        # SciPy for Python 3.10.  The bundle is built with Python 3.12 so that
        # pip resolves SciPy >= 1.16; this keeps an old one from slipping in.
        import scipy
        import scipy.sparse.linalg  # noqa: F401

        version = scipy.__version__
        if sys.platform == 'darwin':
            major, minor = (int(part) for part in version.split('.')[:2])
            if (major, minor) < (1, 16):
                raise RuntimeError(f'SciPy {version} in a macOS bundle; its '
                                   f'_spropack fails to load on current macOS, '
                                   f'need >= 1.16 (build with Python >= 3.11)')
        return f'SciPy {version}, Python {sys.version.split()[0]}'

    def _hardware_packages():
        # The `hardware` extra, which the build installs, and pyserial (a base
        # dependency most serial device managers use).  None of these may need
        # a vendor driver to import: nidaqmx loads NI-DAQmx's C library at the
        # first call that needs it (nidaqmx._lib.DaqLibImporter), pyvisa the
        # VISA library when a ResourceManager asks for it, pylablib and
        # microscope their SDKs when a device opens.  So this runs on a CI
        # runner with no driver at all, and a FAIL here is a packaging defect.
        import importlib

        for module in _HARDWARE_MODULES:
            try:
                importlib.import_module(module)
            except ImportError as exc:
                raise RuntimeError(f'cannot import {module} ({exc}); was the bundle '
                                   f'built with the `hardware` extra?') from exc

        # What ImSwitch itself concludes: NidaqManager catches a failed import
        # and reports NI-DAQ as missing, which would hide a packaging defect
        # (nidaqmx reads its version from its .dist-info at import) as a
        # missing driver.
        nidaq = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')
        if not nidaq._NIDAQMX_AVAILABLE:
            raise RuntimeError(f'NidaqManager cannot use nidaqmx: {nidaq._NIDAQMX_IMPORT_ERROR!r}')

        # pyvisa finds a backend by importing 'pyvisa_' + its name; '@py' is
        # the one that needs no NI-VISA.  Creating the manager opens nothing.
        import pyvisa

        manager = pyvisa.ResourceManager('@py')
        manager.close()

        # pylablib's Thorlabs devices import numba; compiling something proves
        # llvmlite's shared library made it into the bundle and loads.
        import numba

        @numba.njit
        def _increment(value):
            return value + 1

        if _increment(1) != 2:
            raise RuntimeError('numba compiled a wrong result')

        import nidaqmx
        import pylablib

        return (f'nidaqmx {nidaqmx.__version__}, pyvisa {pyvisa.__version__} with @py, '
                f'pylablib {pylablib.__version__}, microscope, numba {numba.__version__}')

    def _device_plugins():
        # A bundled plugin is found through its `imswitch.manifest` entry
        # point (its .dist-info), read from its manifest (a data file) and
        # loaded by name: three things static analysis sees none of.  Loading
        # the class needs no vendor SDK; a plugin imports that when a device
        # opens.
        from imswitch.imcontrol.model.plugins.registry import build_default_registry

        registry = build_default_registry(discover=True)
        found = []
        for kind, managerId in _BUNDLED_DEVICE_MANAGERS:
            contribution = registry.resolve(kind, managerId)
            if contribution is None:
                raise RuntimeError(f'{kind} manager {managerId} is not registered; was '
                                   f'its plugin installed before the bundle was built?')
            registry.load_manager_class(kind, managerId)
            found.append(f'{managerId} ({contribution.plugin_name} '
                         f'{contribution.plugin_version})')
        return ', '.join(found)

    def _device_store():
        # The store unpacks wheels into the user packages folder.  What a
        # bundle can get wrong: the wheels it offers were not collected, or
        # `packaging` cannot tell what this interpreter loads.  Installing one
        # into a scratch folder exercises both, and the unpacking.
        import tempfile

        from imswitch.imcommon.model import packagestore
        from imswitch.imcontrol.model.plugins import store_catalog

        if not packagestore.supportedTags():
            raise RuntimeError('packaging reports no wheel tags for this interpreter')
        shipped = [entry for entry in store_catalog.CATALOG if entry.shipped]
        with tempfile.TemporaryDirectory() as folder:
            for entry in shipped:
                if store_catalog.shippedWheel(entry.shipped) is None:
                    raise RuntimeError(f'no wheel of {entry.shipped} in '
                                       f'{store_catalog.shippedWheelsFolder()}')
                store_catalog.installEntry(
                    store_catalog.CatalogEntry(entry.id, entry.name, '', shipped=entry.shipped),
                    folder)
                state = store_catalog.statusOf(entry, folder).state
                if state != store_catalog.INSTALLED:
                    raise RuntimeError(f'{entry.shipped} installed, but shows as {state}')
        return f'{len(shipped)} shipped wheel(s) install, {packagestore.describePython()}'

    def _user_packages():
        # The hook ran at import of this script.  Absent on a build machine:
        # that is fine, and what is reported.  A bundle that left out `site`
        # would add the folder without processing .pth files; catch that.
        import site  # noqa: F401

        report = _USER_PACKAGES
        if report.added:
            return f'{report.folder}: {len(report.packages)} package(s)'
        return f'{report.folder}: not added, {report.reason}'

    def _launch_mode():
        mode = _launchModeOf(sys.argv)
        if expected_mode is not None and mode != expected_mode:
            raise RuntimeError(f'{os.path.basename(sys.executable)} starts '
                               f'"{mode}", expected "{expected_mode}"')
        return f'{os.path.basename(sys.executable)} -> {mode}'

    def _improcess_application():
        # What `--modules improcess` does before any window: resolve the
        # module, adopt it for the run, and come up without a hardware setup.
        from imswitch.imcommon.model.dirtools import DataFileDirs
        from imswitch.improcess.model import processing_config

        moduleIds = modulesconfigtools.resolveModulesArgument(
            ','.join(launchmodes.IMPROCESS_MODULES))
        identity = launchmodes.identityForModules(moduleIds)
        if identity != launchmodes.IMPROCESS:
            raise RuntimeError(f'{moduleIds} start as {identity}')
        for extension in ('ico', 'png'):
            path = os.path.join(DataFileDirs.Root, f'{identity.iconName}.{extension}')
            if not os.path.isfile(path):
                raise RuntimeError(f'missing {path}')
        modulesconfigtools.useModulesForThisRun(moduleIds)
        try:
            config, summary = processing_config.load_processing_setup()
            if config != {} or summary is not None:
                raise RuntimeError('ImProcess alone read a hardware setup')
        finally:
            modulesconfigtools.useModulesForThisRun(None)
        return f'{identity.appUserModelId}, standalone defaults'

    def _config_studio():
        # Headless: the editor's window has no GL in it, so it can be built
        # under the offscreen platform.
        import tempfile

        from qtpy import QtWidgets

        from imswitch.imcontrol.view.configeditor.editor import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            window = MainWindow(start_folder=folder)
            title = window.windowTitle()
            window.close()
            window.deleteLater()
            app.processEvents()
        return title

    def _vispy_backend():
        import vispy.app

        return vispy.app.use_app().backend_name

    def _napari_viewer():
        from imswitch.imcommon.view.guitools.naparitools import EmbeddedNapari

        viewer = EmbeddedNapari()
        try:
            import numpy as np

            viewer.add_image(np.zeros((8, 8), dtype='uint16'), name='selftest')
            return f'{len(viewer.layers)} layer'
        finally:
            viewer.close()

    say(f'ImSwitch2 {imswitch.__version__} bundle self-test')
    say(f'  frozen={getattr(sys, "frozen", False)}  prefix={sys.prefix}')
    check('bundle flag', _bundle_flag)
    check('own distribution metadata', _own_metadata)
    check('data files', _data_files)
    check('MoNaLISA DLLs', _monalisa_dlls)
    check('module packages', _module_packages)
    check('scipy.sparse.linalg', _scipy)
    check('hardware packages', _hardware_packages)
    check('bundled device plugins', _device_plugins)
    check('device store', _device_store)
    check('user packages folder', _user_packages)
    check('launch mode', _launch_mode)
    check('ImProcess application', _improcess_application)
    check('Config Studio application', _config_studio)
    check('npe2 plugin discovery', _npe2_plugins)
    check('vispy backend', _vispy_backend)
    # Building a viewer needs a real GL context.  Under the offscreen platform
    # Qt reports "QOpenGLWidget is not supported on this platform" and the
    # process segfaults -- not a bundle defect, so don't attempt it there.
    # Run with QT_QPA_PLATFORM=cocoa (or windows) on a machine with a display
    # to exercise it.
    check('napari viewer', _napari_viewer, needs_gl=True)
    # Last, so every import above has had its chance to spawn something.
    check('no self-respawn', _no_self_respawn)

    if failures:
        say(f'\n{len(failures)} check(s) failed')
        return 1
    say('\nall checks passed')
    return 0


if __name__ == '__main__':
    if '--bundle-selftest' in sys.argv:
        _expected = None
        if '--expect-mode' in sys.argv[:-1]:
            _expected = sys.argv[sys.argv.index('--expect-mode') + 1]
        sys.exit(_selftest(_expected))
    _launch()
