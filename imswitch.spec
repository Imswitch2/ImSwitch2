# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the standalone ImSwitch2 bundles (Windows and macOS).

Build it through the wrapper scripts, which set up a clean environment first:

    release/windows/create_installer_windows.bat   -> dist/ImSwitch2/ + Setup .exe
    release/macos/create_macos_dmg.sh              -> dist/ImSwitch2.app + .dmg

or directly, from an environment with ImSwitch2 installed as a built wheel
(``python -m build`` then ``pip install dist/*.whl``; NOT ``pip install -e .``, an
editable install breaks the bundle's distribution metadata):

    pyinstaller imswitch.spec --noconfirm

See ``docs/packaging.rst`` for the full procedure and for what a bundle can and
cannot do (a frozen app has no site-packages: pip-installed device plugins and
arbitrary imports in user scripts are available only through the folder
ImSwitchConfig/python_packages, which the bundle appends to its import path).

The installed artifacts are named ``ImSwitch2``, not ``ImSwitch``, so they can
sit beside a bundle of the upstream project without fighting it over the
install directory, the Start Menu entry or the macOS bundle identifier.  The
console script and the in-app window title are still ``imswitch``/``ImSwitch``.

Notes on the differences from the ImSwitch 1.x spec this replaces:

* ``matplotlib`` is no longer excluded.  ``imcommon/view/guitools/naparitools``
  imports it at module scope and ~15 widgets import naparitools, so the old
  exclusion would abort the bundle on the first widget import.
* napari's plugin engine (npe2) discovers contributions from *distribution
  metadata*, which PyInstaller drops by default.  Without the ``copy_metadata``
  calls below the viewer starts but registers no plugins, which shows up as
  missing layer controls and a dead console rather than as an error.
* The Windows CRT DLLs (``api-ms-*``, ``vcruntime*``, ``msvcp*``, ...) are no
  longer stripped.  Stripping them saves ~2 MB and makes the bundle depend on
  the target machine having a matching VC++ redistributable -- a bad trade for
  rig PCs that are often freshly imaged.
* UPX is off.  It corrupts Qt plugin DLLs often enough to be a known support
  burden, and UPX-packed executables are a common antivirus false positive.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

# Analysis, PYZ, EXE, COLLECT and BUNDLE are injected into the spec namespace by
# PyInstaller itself; importing them from PyInstaller.building.* is what broke
# the 1.x spec across PyInstaller majors, so don't.

IS_WINDOWS = sys.platform == 'win32'
IS_MACOS = sys.platform == 'darwin'

APP_NAME = 'ImSwitch2'
# Reverse-DNS, and stable across releases: macOS keys window state, permissions
# and Launch Services entries off it.  github.io form rather than a bare domain
# because the project does not own imswitch2.org.
BUNDLE_ID = 'io.github.imswitch2.imswitch2'

PROJECT_ROOT = Path(SPECPATH).resolve()  # noqa: F821  (SPECPATH is injected)
ENTRY_SCRIPT = str(PROJECT_ROOT / 'release' / 'pyinstaller' / 'imswitch_bundle_entry.py')

# Read straight from the source tree so the bundle cannot drift from the
# checkout it was built out of.  Same trick the publish workflow uses, and for
# the same reason: these are needed before the package is importable.
_ns = {}
exec((PROJECT_ROOT / 'imswitch' / '__init__.py').read_text(encoding='utf-8'), _ns)
VERSION = _ns['__version__']
DISTNAME = _ns['__distname__']  # `imswitch2`; the import package is `imswitch`

# A console window is genuinely useful on a rig: ImSwitch2 logs hardware faults
# there, and "read me the last line in the black window" is a workable remote
# support step.  Override with IMSWITCH_BUNDLE_CONSOLE=0 for a silent build.
CONSOLE = os.environ.get('IMSWITCH_BUNDLE_CONSOLE', '1') != '0' and not IS_MACOS


def _optional(collector, package, **kwargs):
    """Run a PyInstaller collector, tolerating a package that isn't installed.

    Optional extras (opencv, napari-storm, vendor SDKs) legitimately vary
    between build machines; a missing one should shrink the bundle, not fail
    the build.
    """
    try:
        return collector(package, **kwargs)
    except Exception as exc:  # pragma: no cover - build-time only
        print(f'[imswitch.spec] skipping {package}: {exc}')
        return []


# ---------------------------------------------------------------------------
# Data files
# ---------------------------------------------------------------------------
# Packages with no hook in PyInstaller or pyinstaller-hooks-contrib, whose data
# files therefore have to be asked for by name.  (napari and vispy are the
# important ones: neither ships a hook, and both are pure breakage without
# their resources.)
DATA_PACKAGES = [
    'imswitch',
    'napari',
    # The "napari" distribution's own npe2 manifest lives in a *separate*
    # top-level package: its napari.manifest entry point resolves to
    # napari_builtins:builtins.yaml.  Collecting napari alone leaves npe2
    # unable to read it, which costs every built-in reader and writer.
    'napari_builtins',
    'napari_console',
    'napari_svg',
    'napari_storm',   # the optional `storm` extra; absent unless installed
    'npe2',
    'vispy',
    'magicgui',
    'app_model',
    'superqt',
    'qtawesome',    # icon fonts
    'qdarkstyle',   # .qss stylesheets and rc resources
    'ome_zarr',
]

datas = []
for package in DATA_PACKAGES:
    datas += _optional(collect_data_files, package)

# The Hamamatsu SLM DLLs under imcontrol/model/interfaces are Windows-only
# native libraries: a .dll cannot be loaded on macOS or Linux under any
# circumstances, so they are left out there.
#
# The classic MoNaLISA reconstruction's five DLLs (68 MB) are no longer in
# the source tree or the wheel (imswitch-monalisa-dlls fetches them). A
# Windows bundle must carry them, as it always did: MONALISA_DLL_DIR names
# the folder that holds them (the bundle workflow and the .bat fetch them
# there first), and the bundle's self-test checks them. native_libs is loaded
# by its path, like __init__.py above, so the spec imports no imswitch code.
if IS_WINDOWS:
    import importlib.util as _ilu
    _nl_spec = _ilu.spec_from_file_location('_monalisa_native_libs', str(
        PROJECT_ROOT / 'imswitch' / 'improcess' / 'reconstructors' / 'monalisa'
        / 'native_libs.py'))
    _nl = _ilu.module_from_spec(_nl_spec)
    _nl_spec.loader.exec_module(_nl)
    _monalisa = os.environ.get('MONALISA_DLL_DIR')
    if not _monalisa:
        raise SystemExit('[imswitch.spec] set MONALISA_DLL_DIR to a folder that holds the '
                         'MoNaLISA DLLs: imswitch-monalisa-dlls fetch --to <folder>')
    if not _nl.complete(Path(_monalisa)):
        raise SystemExit(f'[imswitch.spec] MONALISA_DLL_DIR={_monalisa} does not hold all '
                         f'of {sorted(_nl.FILES)} at their sizes')
    datas += [(os.path.join(_monalisa, n), os.path.join('imswitch', '_data', 'libs'))
              for n in _nl.FILES]
    print(f'[imswitch.spec] bundling the {len(_nl.FILES)} MoNaLISA DLLs from {_monalisa}')
if not IS_WINDOWS:
    _kept, _dropped = [], []
    for entry in datas:
        (_dropped if entry[0].lower().endswith('.dll') else _kept).append(entry)
    datas = _kept
    _mb = sum(os.path.getsize(entry[0]) for entry in _dropped) / 1e6
    print(f'[imswitch.spec] excluded {len(_dropped)} Windows-only DLLs ({_mb:.0f} MB)')

# ---------------------------------------------------------------------------
# Distribution metadata
# ---------------------------------------------------------------------------
# npe2 enumerates entry points in group "napari.manifest"; ImSwitch2's own
# device plugin discovery does the same for "imswitch.manifest".  Both read
# importlib.metadata, which needs the .dist-info directories copied in.
METADATA_PACKAGES = [
    DISTNAME,
    'napari',
    'npe2',
    'napari-console',
    'napari-svg',
    'napari-plugin-engine',
    'napari-storm',
    'magicgui',
    'app-model',
    'superqt',
    'vispy',
    'imageio',
]
for package in METADATA_PACKAGES:
    datas += _optional(copy_metadata, package)

# ---------------------------------------------------------------------------
# Hidden imports
# ---------------------------------------------------------------------------
# ImSwitch2 resolves managers, widgets and controllers by name at runtime, so
# static analysis sees almost none of imcontrol's model layer.
hiddenimports = collect_submodules('imswitch')

# napari leans on lazy_loader and deferred imports throughout; the module graph
# that PyInstaller can see statically is a small fraction of what it uses.
for package in ('napari', 'napari_builtins', 'napari_console', 'napari_svg',
                'napari_storm', 'npe2', 'magicgui', 'app_model'):
    hiddenimports += _optional(collect_submodules, package)

# vispy picks its backend at runtime by trying imports in order, so none of them
# are reachable statically.  (The 1.x spec also listed vispy.ext._bundled.six,
# which vispy dropped years ago; PyInstaller reports it as a missing hidden
# import, which is noise in an already noisy build log.)
try:
    from vispy.app.backends import CORE_BACKENDS

    hiddenimports += ['vispy.app.backends.' + backend[1] for backend in CORE_BACKENDS]
    hiddenimports += ['vispy.app.backends._test']
except Exception as exc:  # pragma: no cover - build-time only
    print(f'[imswitch.spec] could not enumerate vispy backends: {exc}')

hiddenimports += collect_submodules('pyqtgraph.console')

# ---------------------------------------------------------------------------
# The `hardware` extra
# ---------------------------------------------------------------------------
# The build scripts install the wheel with its `hardware` extra (setup.cfg:
# nidaqmx, pylablib, pyvisa, pyvisa-py, microscope, thorlabs-apt-device).  Everything here goes
# through _optional, so a build environment without the extra still builds --
# a bundle without hardware support, as before.  Vendor drivers (NI-DAQmx,
# NI-VISA, Thorlabs Kinesis/FTDI, DCAM, ...) are NOT bundled: every package
# below loads its native library at first use, not at import.
#
# Metadata: these read their own version through importlib.metadata at import.
# For nidaqmx and nitypes (which nidaqmx.task imports) that call has no
# fallback, so without the .dist-info `import nidaqmx` raises
# PackageNotFoundError -- and NidaqManager would report NI-DAQ as missing.
# pyvisa, pyvisa-py and pylablib fall back to "unknown"/None.
for package in ('nidaqmx', 'nitypes', 'pyvisa', 'PyVISA-py', 'pylablib', 'microscope'):
    datas += _optional(copy_metadata, package)

# pyvisa loads a backend by name, import_module('pyvisa_' + backend), so the
# pure-Python '@py' backend is invisible to static analysis.  Its sessions
# (serial, tcpip, usb, gpib) are imported in try blocks and need no help.
hiddenimports += _optional(collect_submodules, 'pyvisa_py',
                           filter=lambda name: '.testsuite' not in name)
# PyMicroscopeLaserManager imports 'microscope.lights.<driver>' by name from
# the setup file; take every driver module (pure Python, small) so any of
# them works.  Not the test suite, and not microscope.gui, which wants PySide2.
hiddenimports += _optional(collect_submodules, 'microscope',
                           filter=lambda name: not name.startswith(
                               ('microscope.testsuite', 'microscope.gui')))
# imswitch imports pylablib.devices.Thorlabs (Kinesis, Elliptec, MFF) inside
# functions, which static analysis follows; the rest of pylablib's device
# modules are collected so scripts can use them too (a few MB of Python and
# nine small extension modules).  Not pylablib.legacy, the pre-1.0 API.
# pylablib.devices.Thorlabs imports numba at module level (through its camera
# colour utilities), so numba and llvmlite come along -- their hooks in
# pyinstaller-hooks-contrib collect llvmlite's shared library.
hiddenimports += _optional(collect_submodules, 'pylablib',
                           filter=lambda name: not name.startswith('pylablib.legacy'))
# nidaqmx picks its interpreter (the C library or gRPC) inside a function;
# both are visible statically.  Skip the gRPC side: grpcio is not installed
# (it is nidaqmx's own `grpc` extra) and its stubs would only add warnings.
hiddenimports += _optional(collect_submodules, 'nidaqmx',
                           filter=lambda name: '_grpc' not in name and '._stubs' not in name)
# thorlabs_apt_device (KDC101, BSC203, flip mirrors) is imported inside
# functions and try blocks; its device modules are small and pure Python.
hiddenimports += _optional(collect_submodules, 'thorlabs_apt_device')
datas += _optional(copy_metadata, 'thorlabs-apt-device')

# ---------------------------------------------------------------------------
# Bundled device plugins
# ---------------------------------------------------------------------------
# Device plugins of examples/plugins that the build scripts install beside the
# wheel (distribution name, import package).  A plugin is found through its
# `imswitch.manifest` entry point, so its .dist-info has to come along, and
# its manifest, schemas and setup templates are data files.  Only plugins that
# take no manager name from an in-tree manager belong here: a bundled plugin
# with aliases would change which code drives a device of an existing setup.
# The vendor SDK a plugin drives is not bundled (imagingcontrol4 is
# proprietary); it goes into ImSwitchConfig/python_packages.
BUNDLED_DEVICE_PLUGINS = [
    ('imswitch-device-tis', 'imswitch_device_tis'),
]
for _distribution, _package in BUNDLED_DEVICE_PLUGINS:
    hiddenimports += _optional(collect_submodules, _package)
    datas += _optional(collect_data_files, _package)
    datas += _optional(copy_metadata, _distribution)

# ---------------------------------------------------------------------------
# Device plugins the device store offers
# ---------------------------------------------------------------------------
# Not part of the bundle's code: wheels the device store of ImControl
# (Hardware > Install device packages…) unpacks into
# ImSwitchConfig/python_packages when the user asks for one.  Built here from
# the checkout, so the store offers the plugins of the commit the installer
# was built from, with no network and no release assets.  The names are those
# of imcontrol/model/plugins/store_catalog.py (`shipped`); a test keeps the two
# lists equal.  pip is there: the build scripts install the wheel with it.
STORE_DEVICE_PLUGINS = [
    'imswitch-device-thorlabs',
    'imswitch-zhinst-devices',
]
_store_wheels = PROJECT_ROOT / 'build' / 'device_plugin_wheels'
if _store_wheels.exists():
    shutil.rmtree(_store_wheels)
for _distribution in STORE_DEVICE_PLUGINS:
    subprocess.check_call([
        sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--quiet',
        '--wheel-dir', str(_store_wheels),
        str(PROJECT_ROOT / 'examples' / 'plugins' / _distribution),
    ])
for _wheel in sorted(_store_wheels.glob('*.whl')):
    datas.append((str(_wheel), os.path.join('imswitch', '_data', 'device_plugins')))
print(f'[imswitch.spec] device store wheels: '
      f'{", ".join(path.name for path in sorted(_store_wheels.glob("*.whl")))}')
# packaging reads wheel tags and requirement markers for the store; its
# modules are imported inside functions, which static analysis follows, but
# name them so a refactoring cannot drop them from the bundle unnoticed.
hiddenimports += ['packaging.tags', 'packaging.utils', 'packaging.requirements',
                  'packaging.markers', 'packaging.version', 'packaging.specifiers']

hiddenimports += [
    'matplotlib.backends.backend_qt5agg',
    'PyQt5.Qsci',          # imscripting's editor; imported through qtpy
    'Pyro5.serializers',   # picked by name from the Pyro5 config
    # imcommon/model/userpackages adds ImSwitchConfig/python_packages with
    # site.addsitedir, for its .pth handling; it imports `site` lazily.
    'site',
]

# ---------------------------------------------------------------------------
# Exclusions
# ---------------------------------------------------------------------------
# Development-only packages that are commonly present in a working environment.
# Deliberately conservative: anything napari's console needs (IPython, jedi,
# qtconsole, pygments) has to stay.
excludes = [
    'pytest',
    '_pytest',
    'debugpy',
    'cmake',
    'sphinx',
    'sphinx_rtd_theme',
]

a = Analysis(
    [ENTRY_SCRIPT],
    # No `pathex=[PROJECT_ROOT]`.  It would put the source checkout ahead of
    # site-packages in PyInstaller's search path, so the bundle would contain
    # the working tree rather than the wheel that was just installed -- and
    # which half it got would depend on where the build was invoked from.
    # PROJECT_ROOT is still used above, but only to *read* files.
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)  # noqa: F821

# ---------------------------------------------------------------------------
# Executables: one per application
# ---------------------------------------------------------------------------
# The installation offers three applications: ImSwitch2, ImSwitch2 ImProcess
# (ImProcess alone, no hardware control) and ImSwitch2 Config Studio.  They are
# the same program: one Analysis, one PYZ, one set of binaries and data files,
# and on Windows three EXEs built from the same entry script into the one
# COLLECT -- a single install folder with three executables sharing one
# _internal.  The entry script starts the application its executable's file
# name names (imswitch.imcommon.model.launchmodes.BUNDLE_EXECUTABLES), so the
# names below must match that table.
#
# This is PyInstaller's own multi-executable onedir layout (several EXEs in one
# COLLECT), without a second Analysis: a second Analysis of a near-identical
# script would double the build time and could resolve a different module
# graph.  What it costs: each EXE embeds its own copy of the PYZ (the pure
# Python modules), so the two extra executables add roughly the size of the
# main one each.  The installer's solid LZMA compression stores the repeated
# bytes nearly for free, so the download hardly grows; the installed folder
# does.
#
# macOS gets one executable in ImSwitch2.app: a .app has one main executable,
# and the other two applications are small launcher apps beside it that start
# this one in their mode (release/macos/make_launcher_app.sh).
_DATA = PROJECT_ROOT / 'imswitch' / '_data'
APPLICATIONS = [
    # (executable name, Windows icon, console window)
    (APP_NAME, _DATA / 'icon.ico', CONSOLE),
    (f'{APP_NAME}-ImProcess', _DATA / 'improcess_icon.ico', CONSOLE),
    # The Config Studio is an editor: it drives no hardware, so there is no
    # log worth a second window.
    (f'{APP_NAME}-ConfigStudio', _DATA / 'config_editor_icon.ico', False),
]
if IS_MACOS:
    APPLICATIONS = APPLICATIONS[:1]

executables = [
    EXE(  # noqa: F821
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=name,
        icon=str(icon) if IS_WINDOWS else None,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=console,
    )
    for name, icon, console in APPLICATIONS
]

coll = COLLECT(  # noqa: F821
    *executables,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

if IS_MACOS:
    _icns = PROJECT_ROOT / 'release' / 'macos' / 'ImSwitch2.icns'

    # A reverse-DNS bundle identifier is not cosmetic: Qt asks CoreFoundation
    # for the main bundle during static initialisation, and a bundle that does
    # not present a well-formed identifier can hand back NULL and take the
    # process down before any ImSwitch2 code runs.  The 1.x spec passed None
    # here, which is exactly that failure mode.
    app = BUNDLE(  # noqa: F821
        coll,
        name=f'{APP_NAME}.app',
        icon=str(_icns) if _icns.is_file() else None,
        bundle_identifier=BUNDLE_ID,
        version=VERSION,
        info_plist={
            'CFBundleShortVersionString': VERSION,
            'CFBundleVersion': VERSION,
            'NSPrincipalClass': 'NSApplication',
            'NSHighResolutionCapable': True,
            'LSMinimumSystemVersion': '14.0',
            # Suppresses "Python" in the menu bar and the dock.
            'CFBundleName': APP_NAME,
            'CFBundleDisplayName': APP_NAME,
        },
    )
