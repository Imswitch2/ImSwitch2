*********
Packaging
*********

ImSwitch2 ships through two channels:

* the **Python package** on PyPI (``pip install imswitch2``), which is the
  supported path for rigs and for anyone who needs vendor SDKs, and
* **standalone bundles** for Windows and macOS, built with PyInstaller, for
  people who should not have to own a Python environment.

This page covers the second.  For installing ImSwitch2 normally, see
:doc:`installation`; for publishing to PyPI, see the header comment of
``.github/workflows/imswitch-pypi.yml``.

Publishing a GitHub release builds both bundles and attaches them to it, in
parallel with the PyPI upload.  Nothing extra to run by hand.

.. note::

   The macOS bundle is built and verified end to end on Apple Silicon (see
   `Verifying a bundle`_).  The Windows path shares the same spec and the same
   self-test but has not yet been run on a Windows machine.

   Two changes in 0.4.0 -- Python 3.12 as the bundled interpreter, and the
   three applications (Windows: three executables; macOS: two launcher apps)
   -- build and pass the self-test on both runners, but have not yet been
   installed and started by a person.  See `Not yet verified by hand`_.


Python version
==============

The bundles are built with **Python 3.12**: ``imswitch-bundle.yml`` and both
build scripts, which refuse anything older than 3.11 and warn on anything but
3.12.  The package itself still supports 3.10 (``python_requires >= 3.10``)
for pip installs.

Why not 3.10 any longer: the newest SciPy for 3.10 is 1.15, whose
``_spropack`` extension the loader of the newest macOS refuses, so the macOS
app failed at start.  SciPy 1.16 fixes it and needs Python 3.11 or later;
``setup.cfg`` requires ``scipy>=1.16`` on Python >= 3.11 (and ``scipy>=1.7`` on
3.10), and the self-test imports ``scipy.sparse.linalg`` -- the import that
failed -- and fails a macOS bundle carrying an older SciPy.  3.12 rather than
3.13: every dependency has had 3.12 wheels for Windows x64 and macOS arm64 for
a long time.

CI tests the bundled version on every pull request: the ``bundle-python`` lane
of ``ci.yml`` runs the ``core`` paths on 3.12 beside the 3.10 lanes.  Change
the version in ``imswitch-bundle.yml`` and that lane together.


Three applications
==================

An installation offers three applications, all the same program:

==========================  ==============================  ==================================
Application                 Starts                          Windows / macOS
==========================  ==============================  ==================================
ImSwitch2                   the modules ``modules.json``    ``ImSwitch2.exe`` / ``ImSwitch2.app``
                            names (normally all)
ImSwitch2 ImProcess         ``--modules improcess``:        ``ImSwitch2-ImProcess.exe`` /
                            ImProcess alone, no hardware    ``ImSwitch2 ImProcess.app``
                            setup
ImSwitch2 Config Studio     the setup editor alone          ``ImSwitch2-ConfigStudio.exe`` /
                                                            ``ImSwitch2 Config Studio.app``
==========================  ==============================  ==================================

A pip install has the same three as ``imswitch``, ``imswitch-improcess`` and
``imswitch-config-studio``.  Each has its own icon and Windows taskbar identity
(``imswitch/imcommon/model/launchmodes.py``): ``ImSwitch2.ImSwitch2``,
``ImSwitch2.ImProcess``, ``ImSwitch2.ConfigStudio``.  Icons:
``imswitch/_data/icon``, ``improcess_icon`` and ``config_editor_icon``
(``.ico`` and ``.png``), and for macOS ``release/macos/ImSwitch2.icns``,
``ImSwitch2-ImProcess.icns`` and ``ImSwitch2-ConfigStudio.icns``.

**Windows: three executables, one** ``_internal``.  ``imswitch.spec`` makes
three ``EXE`` targets from the one ``Analysis`` and its ``PYZ`` and collects
them into the one ``COLLECT`` -- PyInstaller's multi-executable onedir layout,
without a second analysis that would double the build time.  All three run
the same entry script, which starts the application its own file name names
(``launchmodes.BUNDLE_EXECUTABLES``; rename one and it starts ImSwitch2).  The
cost: each executable embeds its own copy of the PYZ (the pure-Python
modules), so the two extra ones each add about the size of ``ImSwitch2.exe``
to the installed folder.  The installer compresses with ``lzma2/ultra64``, a
dictionary large enough to store the repeats nearly for free, so the download
hardly grows.  The installer creates a Start Menu entry for each, carrying the
matching AppUserModelID, and one optional task for the three desktop
shortcuts; the uninstaller removes all of it.

**macOS: one app, two launchers.**  A ``.app`` has one main executable, so a
second application would be a second ~400 MB copy.  Instead
``release/macos/make_launcher_app.sh`` makes ``ImSwitch2 ImProcess.app`` and
``ImSwitch2 Config Studio.app``: a few hundred kB each, with their own name,
icon and bundle identifier (``io.github.imswitch2.improcess`` /
``.configstudio``), whose executable is a shell script that runs ``open -n``
on ``ImSwitch2.app`` with ``--modules improcess`` or ``--config-studio``.  It
looks for ``ImSwitch2.app`` in its own folder first, then by bundle
identifier through Launch Services, so it works wherever the user put it, and
shows a dialog saying what to do when it is found nowhere.  ``-n`` matters:
without it, ``open`` would bring a running ImSwitch2 to the front and drop the
arguments.  Trade-offs:

* the running process is ``ImSwitch2.app``'s.  The Dock shows the ImProcess
  icon once the window is up (Qt sets the Dock icon from the application
  icon), but its name in the Dock and the menu bar is *ImSwitch2*, from that
  bundle's ``Info.plist``;
* the launchers are ``LSUIElement`` apps (no Dock icon of their own; they exit
  once ImSwitch2 is started).  Keeping one in the Dock is done by dragging it
  there from *Applications*;
* each of the three apps needs the Gatekeeper first-launch *Open* once (see
  `Code signing`_);
* a launcher without ``ImSwitch2.app`` does nothing but say so.

The simpler alternative, if the launchers prove troublesome, needs no build
change at all: ``open -n -a ImSwitch2 --args --modules improcess`` from a
terminal.


Naming
======

The installed artifacts are called **ImSwitch2** -- ``ImSwitch2.exe`` (and
``ImSwitch2-ImProcess.exe``, ``ImSwitch2-ConfigStudio.exe``),
``ImSwitch2.app``, ``Program Files\\ImSwitch2`` -- with their own Inno Setup
``AppId`` and their own macOS bundle identifier
(``io.github.imswitch2.imswitch2``).

That is deliberate.  Users of this fork may well also have a bundle of the
upstream ImSwitch installed, and sharing an install directory, a Start Menu
entry, an uninstaller registration or a bundle identifier with it would make
the two fight.  The console script (``imswitch``) and the in-app window title
are unchanged.


What a bundle can and cannot do
===============================

A frozen application has no ``site-packages`` and no ``pip``.  Everything it
can ever import was decided at build time.  That has consequences worth being
explicit about, because each one looks like a bug when you hit it:

**Device plugins installed with pip are invisible.**
    :func:`~imswitch.imcontrol.model.plugins.discovery.discover_contributions`
    enumerates the ``imswitch.manifest`` entry point group through
    ``importlib.metadata``.  In a bundle, only distributions whose metadata was
    copied in at build time exist -- plus those installed into the user
    packages folder (`Adding Python packages to a bundle`_).

**Scripts can only import what was bundled.**
    ``imscripting`` executes arbitrary user Python.  In a source install a user
    can ``pip install`` anything and use it from a script; in a bundle the
    module set is fixed, except for the user packages folder.

**The hardware Python packages are bundled; vendor drivers are not.**
    See `Hardware support`_.  The bundle carries the ``hardware`` extra
    (``nidaqmx``, ``pylablib``, ``pyvisa``, ``pyvisa-py``, ``microscope``,
    ``thorlabs-apt-device``), pyserial and the device plugin
    ``imswitch-device-tis`` (`Bundled device plugins`_), but not the drivers
    and SDKs those talk to (NI-DAQmx, NI-VISA, Hamamatsu DCAM, the Thorlabs
    ThorCam / Kinesis software, ...), nor vendor Python packages that are not
    on PyPI (``thorlabs_tsi_sdk``) or are proprietary (``imagingcontrol4``).
    A bundled ImSwitch2 drives hardware on a machine whose drivers are
    already in place.

**ImProcess drop-in plugins still work.**
    Those are loaded by file path out of ``ImSwitchConfig/improcess_plugins``,
    not through entry points, so they behave the same way frozen.  They can
    only import modules the bundle already contains.

User configuration is unaffected: it lives in
``%USERPROFILE%\\Documents\\ImSwitchConfig`` (Windows) or ``~/ImSwitchConfig``,
never inside the installation directory, so a bundle installs cleanly into
``Program Files`` or ``/Applications`` and an uninstall leaves setup files
alone.


Hardware support
================

The build installs the wheel **with its** ``hardware`` **extra**
(``pip install "<wheel>[hardware]"`` in ``imswitch-bundle.yml`` and both build
scripts), so ``setup.cfg`` stays the one list of what that means.
``imswitch.spec`` then collects what static analysis cannot see, each through
``_optional``, so a build environment without the extra still builds (a bundle
without hardware support, which the self-test then fails):

==============  ==========================================================
Package         What the spec adds, and why
==============  ==========================================================
nidaqmx         Its ``.dist-info``: ``import nidaqmx`` reads its version
                through ``importlib.metadata`` with no fallback, and so does
                ``nitypes``, which ``nidaqmx.task`` imports.  Without them
                NidaqManager would report NI-DAQ as missing.  Its submodules,
                minus the gRPC interpreter (``grpcio`` is not installed).
pyvisa-py       Its submodules: pyvisa imports a backend by name
                (``"pyvisa_" + backend``), so the ``@py`` backend -- the one
                that needs no NI-VISA -- is invisible to static analysis.
microscope      Its submodules (not the test suite, not ``microscope.gui``):
                ``PyMicroscopeLaserManager`` imports
                ``microscope.lights.<driver>`` by the name in the setup file.
pylablib        Its submodules but ``pylablib.legacy``, so scripts can use
                any pylablib device; ImSwitch2 itself uses
                ``pylablib.devices.Thorlabs`` (Kinesis, Elliptec, MFF).
thorlabs-apt-   Its submodules: ``KDC101PositionerManager``,
device          ``BSC203StageManager`` and the flip mirrors import
                ``thorlabs_apt_device.devices.<controller>`` inside functions
                and try blocks.  Pure Python on pyserial.
==============  ==========================================================

None of them loads a driver at import: nidaqmx loads the NI-DAQmx C library
at the first call that needs it, pyvisa the VISA library when a resource
manager asks for one, pylablib and microscope their SDKs when a device opens.
A missing driver therefore shows up where it did in a pip install -- the
device's manager reports it -- and not at start-up.

Two of the packages pulled in are sdists without wheels, ``microscope`` and
pylablib's dependency ``pyft232``; both are pure Python and build on both
runners.  The heavy one is **numba** with **llvmlite**:
``pylablib.devices.Thorlabs`` imports numba at module level (its camera
colour utilities), so they cannot be left out while the Thorlabs devices are
in.  See `Size`_.

Still installed separately, on the machine that runs the bundle: the vendor
drivers and SDKs -- NI-DAQmx, NI-VISA (or use ``visaBackend: "@py"``),
Hamamatsu DCAM, the Thorlabs Kinesis / ThorCam software and FTDI driver, The
Imaging Source's IC4 runtime, ... -- and the vendor Python packages that are
not on PyPI (``thorlabs_tsi_sdk``) or that their licence keeps out of a GPL
installer (``imagingcontrol4``, which is on PyPI).  NI-DAQmx has no
macOS driver at all, so on macOS ``nidaqmx`` imports but cannot open a device.


Bundled device plugins
======================

The installers carry the device plugin ``imswitch-device-tis`` (The Imaging
Source cameras on IC Imaging Control 4, manager ``tis.camera-ic4``) from
``examples/plugins``.  ``imswitch-bundle.yml`` and both build scripts install
it from the checkout beside the wheel (``pip install --no-deps
./examples/plugins/imswitch-device-tis``, not editable), so a release ships the
plugin of its own commit, and ``BUNDLED_DEVICE_PLUGINS`` in ``imswitch.spec``
collects its modules, its data files (manifest, schema, setup template) and its
``.dist-info``, through which the plugin registry finds it.

What it means on a rig:

* A setup that names ``tis.camera-ic4`` loads in an installed ImSwitch2 with
  nothing added.  A real camera still needs the vendor's Python package, which
  is proprietary and not bundled, in the user packages folder (``pip install
  --target "<ImSwitchConfig>/python_packages" --python-version 3.12
  --only-binary=:all: imagingcontrol4``), and the IC4 GenTL producer from The
  Imaging Source's installer.  Without them the detector starts on its mock
  camera and says why.
* The plugin is updated with ImSwitch2.  A copy of ``imswitch_device_tis``
  left in ``ImSwitchConfig/python_packages`` by an earlier manual install is
  no longer used -- the bundle's own modules always win -- and the start-up
  log names it as duplicating a bundled package.  It can be deleted;
  ``imagingcontrol4`` beside it must stay.

Only a plugin that takes no manager name from an in-tree manager is bundled.
``imswitch-device-thorlabs`` declares the aliases ``ThorCamTSIManager`` and
``KinesisStageManager``; bundled, it would replace the in-tree managers of
existing setups, so it stays an install from a source checkout.


Adding Python packages to a bundle
==================================

A bundle adds one folder to its import path at start-up:
``ImSwitchConfig/python_packages`` (``%USERPROFILE%\Documents\ImSwitchConfig``
on Windows, ``~/ImSwitchConfig`` elsewhere).  It is for what the bundle does
not contain -- vendor wrappers (``thorlabs_tsi_sdk``, ``imagingcontrol4``),
a device plugin that is not bundled, a module a script needs -- and it needs
no rebuild.  The device store fills it from the GUI (`The device store`_);
by hand, fill it from any Python on the machine, which only downloads and
unpacks:

.. code-block:: bash

   pip install --target "<ImSwitchConfig>/python_packages" --python-version 3.12 --only-binary=:all: <package>

and for an SDK's local wheel or source folder (as the vendor's instructions
name it, e.g. the ``thorlabs_tsi_camera_python_sdk_package.zip`` of ThorCam):

.. code-block:: bash

   pip install --target "<ImSwitchConfig>/python_packages" --python-version 3.12 --only-binary=:all: --no-deps path/to/sdk.whl
   pip install --target "<ImSwitchConfig>/python_packages" --no-deps path/to/sdk_folder_or.zip

The second form builds a pure-Python source package with the Python that runs
pip, which is fine for pure Python; a compiled one must come as a wheel for
3.12.  ``--no-deps`` keeps pip from putting a second numpy and friends into
the folder; leave it out when the package needs dependencies the bundle does
not have.  Then restart ImSwitch2.

How it behaves (``imswitch/imcommon/model/userpackages.py``, called by
``release/pyinstaller/imswitch_bundle_entry.py`` before anything else of
ImSwitch2 is loaded, for all three applications; a pip or source install
ignores the folder):

* **The bundle wins.**  The folder is appended to ``sys.path``, after the
  bundle's own entries, so a package the bundle contains is always the
  bundle's; one that the folder holds too is named in a warning in the log.
  A package the bundle carries only part of is not completed from the folder.
* ``.pth`` files are processed (the folder is added with
  ``site.addsitedir``), as in a site-packages: some packages need them.  A
  broken one is reported on the console and skipped.
* Packages there carry their ``.dist-info``, so device plugins installed there
  are discovered through their entry points like pip-installed ones.
* On Windows the folder is also a DLL directory, for wrappers whose DLLs sit
  at its top level.
* The log says at start-up which folder was added and what it holds
  (``User packages folder ...: N top-level package(s) ... (Python 3.12, ...)``,
  or that it is not present); the ``Python 3.12.x, Qt ...`` line after
  ``Starting ImSwitch`` gives the bundle's full Python version.  Both are in
  **View > Log** and ``ImSwitchConfig/logs/imswitch.log``.

Limits: packages must be built for the bundle's Python (3.12) and platform
(``win_amd64`` or ``macosx_*_arm64``); a compiled package built against
another numpy than the bundled one may fail to import; and vendor drivers
still have to be installed as usual.


The device store
================

**Hardware > Install device packages…** in ImControl fills the user packages
folder without a Python on the machine.  The same entry is in the window that
appears when a setup fails to load, which is where a setup naming a plugin that
is not installed ends up.  It lists:

* **The catalog** (``imswitch/imcontrol/model/plugins/store_catalog.py``):

  - *IC Imaging Control 4* -- ``imagingcontrol4`` from PyPI, the vendor package
    the bundled ``tis.camera-ic4`` plugin needs for a real camera.  It is
    proprietary; the dialog says so and asks before downloading.
  - *Thorlabs device plugin* and *Zurich Instruments lock-in plugin* -- wheels
    of ``examples/plugins`` that the installer carries
    (``imswitch/_data/device_plugins``, built by ``imswitch.spec`` from the
    checkout), so they install without network and are those of the installed
    ImSwitch2.  The Thorlabs plugin takes over the names ``ThorCamTSIManager``
    and ``KinesisStageManager`` of existing setups; the dialog says so before
    installing it.  The Zurich Instruments one also fetches ``zhinst-toolkit``.

* **Everything else in the folder**, whoever put it there, with *Remove*.

**Install from PyPI…** takes any package name (``name``, ``name>=1.2``,
``name[extra]``), and **Install from file…** takes wheel files: a vendor's
``.whl``, or one fetched elsewhere for a computer without internet.
**Check for updates** asks PyPI for newer versions.  A shipped plugin shows
*Update available* when the installed copy is not the one this ImSwitch2 came
with -- after an ImSwitch2 update that changed the plugin, or for a copy once
installed by hand.

What it does (``imswitch/imcommon/model/packagestore.py``; no pip is involved):

* It picks the wheel for the bundle's Python and platform, checks the download
  against the SHA-256 PyPI lists, and unpacks it with its ``.dist-info``.
* Requirements are followed.  One that ImSwitch2 already contains is left
  alone, whatever version was asked for, since the bundled copy is the one
  that is imported; the dialog names what it left alone.
* A package the bundle contains is refused, as is a wheel for another Python,
  and a wheel that would overwrite a file of another package.
* Removing goes by the package's ``RECORD``, so it also works for what ``pip
  install --target`` put there.
* **Nothing takes effect before a restart**, which the dialog offers.  The work
  runs beside the running session; files that have to go are moved to
  ``.trash`` in the folder (Windows does not delete a DLL that is loaded) and
  deleted at the next start.

What it cannot do: build a package that PyPI has as source only (it says so;
use the pip command above with a Python 3.12), run a package's install
scripts, or install a vendor driver.  In a pip or source installation the
dialog opens but installs nothing: such an installation does not read the
folder, and ``pip install`` is the way there.

Not yet tried from a standalone bundle on a rig; the bundle self-test
(``device store``) installs the shipped wheels into a scratch folder on the
build runners.


Building on Windows
===================

Requirements: 64-bit Python 3.12 on ``PATH`` (or named with ``set PYTHON=py
-3.12``) and `Inno Setup 6
<https://jrsoftware.org/isdl.php>`_ at its default location.  Both are checked
before the build starts.

.. code-block:: bat

   release\windows\create_installer_windows.bat

Outputs:

* ``build\windows\dist\ImSwitch2\`` -- the unpacked bundle, with
  ``ImSwitch2.exe``, ``ImSwitch2-ImProcess.exe`` and
  ``ImSwitch2-ConfigStudio.exe``
* ``build\windows\ImSwitch2-<version>-win64-setup.exe`` -- the installer


Building on macOS
=================

Requirements: macOS 14+ (what the NumPy and SciPy wheels for Apple Silicon
need; the applications state it, so an older Mac says so instead of crashing) and Python 3.12 (3.11 at the least; see `Python
version`_).  Nothing else -- the image is built
with ``hdiutil`` from the base system.  Installing ``create-dmg``
(``brew install create-dmg``) is optional and only buys a laid-out window with
an *Applications* drop target.

.. code-block:: bash

   bash release/macos/create_macos_dmg.sh

Outputs ``build/macos/dist/ImSwitch2.app``, the two launcher apps beside it
(``ImSwitch2 ImProcess.app``, ``ImSwitch2 Config Studio.app``) and
``build/macos/ImSwitch2-<version>-macOS-<arch>.dmg`` holding all three and the
*Applications* link.

The build is **not universal** -- it produces a bundle for the architecture of
the machine that built it.  Build on Apple Silicon unless you specifically need
an Intel bundle.

Two knobs:

``PYTHON=/path/to/python3.12``
    Which interpreter the build environment is created from (default
    ``python3.12`` if there is one, else ``python3``).  Worth setting: it
    decides the Python the bundle ships.

``IMSWITCH_SKIP_DMG=1``
    Stop after the ``.app``, skip imaging it.


Why the scripts build a wheel
=============================

Both scripts create a throwaway virtualenv, build a wheel and install *that*,
rather than running PyInstaller in your development environment.  Three
reasons, in order of how much trouble they cause:

#. **Distribution metadata.**  An editable install registers itself through an
   import hook, and PyInstaller's ``copy_metadata`` cannot collect what is not
   a real ``.dist-info``.  Without it the bundle has no ``imswitch2`` metadata,
   so the update check and the device plugin registry both come up empty.
#. **Module graph.**  PyInstaller resolves imports by inspection, and the
   editable-install finder is one more indirection it handles poorly.
#. **Size.**  PyInstaller collects what it finds.  A development environment
   carries pytest, sphinx, debugpy, jupyter and whatever a past experiment left
   behind.

They build it with plain ``python -m build`` rather than ``python -m build
--wheel``, which matters more than it looks.  ``--wheel`` builds in-tree and
reuses ``<repo>/build/lib``, so **a module deleted since the last in-tree build
comes back from the dead** -- a stale ``build/lib`` here resurrected five
managers and a controller that no longer exist.  Plain ``python -m build``
makes an sdist first and builds the wheel from that, unpacked in a temp
directory.  ``imswitch-pypi.yml`` does the same, which is why what ships to
PyPI is a faithful snapshot of its tagged commit.

.. warning::

   Those resurrected modules do not break the build -- PyInstaller logs them as
   unresolvable hidden imports among thousands of lines of output and carries
   on.  If you ever build a wheel by hand to inspect or ship, use
   ``python -m build``, or delete ``build/lib`` first.

To build by hand anyway, from an environment with ImSwitch2 and PyInstaller
installed:

.. code-block:: bash

   pyinstaller imswitch.spec --noconfirm --clean

``IMSWITCH_BUNDLE_CONSOLE=0`` builds without a console window on Windows.  The
default keeps it, because "read me the last line in the black window" is a
workable remote support step for a rig, and ImSwitch2 logs hardware faults
there.  The Config Studio executable never has one: it is an editor and drives
no hardware.

.. note::

   ``.gitignore`` carries a blanket ``*.spec`` from the standard Python
   template.  ``imswitch.spec`` is tracked and so unaffected, but a *new* spec
   file will be silently ignored until you ``git add -f`` it.


Verifying a bundle
==================

Building successfully proves very little -- the interesting failures are the
quiet ones, where the app starts but napari has no plugins.  Every bundle
carries a self-test, and both build scripts and CI run it:

.. code-block:: bash

   ./dist/ImSwitch2/ImSwitch2 --bundle-selftest        # macOS / Linux
   dist\ImSwitch2\ImSwitch2.exe --bundle-selftest      # Windows
   dist\ImSwitch2\ImSwitch2-ImProcess.exe --bundle-selftest --expect-mode improcess

``--expect-mode`` fails the run when the executable's name does not start the
application named (``imswitch``, ``improcess``, ``config-studio``); the Windows
build runs it for each of the three executables, the macOS build runs the app
with ``--config-studio`` as its launcher does and checks the launchers find
``ImSwitch2.app`` (``IMSWITCH_LAUNCHER_DRY_RUN=1`` prints the command a launcher
would run).

A passing run::

   ImSwitch2 0.2.0 bundle self-test
     frozen=True  prefix=.../dist/ImSwitch2/_internal
   ok    bundle flag
   ok    own distribution metadata (imswitch2 0.2.0)
   ok    data files (18 default setups)
   ok    module packages (imcontrol, improcess, imscripting)
   ok    scipy.sparse.linalg (SciPy 1.18.1, Python 3.12.x)
   ok    hardware packages (nidaqmx 1.7.0, pyvisa 1.16.2 with @py, pylablib 1.4.5, microscope, numba 0.68.1)
   ok    bundled device plugins (tis.camera-ic4 (imswitch-device-tis 0.1.0))
   ok    device store (2 shipped wheel(s) install, Python 3.12 on Windows AMD64)
   ok    user packages folder (.../ImSwitchConfig/python_packages: not added, no such folder)
   ok    launch mode (ImSwitch2 -> imswitch)
   ok    ImProcess application (ImSwitch2.ImProcess, standalone defaults)
   ok    Config Studio application (ImSwitch Config Studio — [new])
   ok    npe2 plugin discovery (napari, napari-console, napari-svg)
   ok    vispy backend (PyQt5)
   ok    napari viewer (1 layer)
   ok    no self-respawn (1 child process(es) after forcing a tracker spawn, stable)

   all checks passed

Every check runs; the process exits non-zero if any failed.

``hardware packages`` imports the ``hardware`` extra and pyserial as the
device managers do (``nidaqmx``, ``nidaqmx.system``, ``pyvisa``,
``pyvisa_py``, ``pylablib.devices.Thorlabs``, ``microscope.lights.cobolt``,
``serial.tools.list_ports``, ``thorlabs_apt_device.devices.kdc101``, ...), checks that NidaqManager accepts nidaqmx,
creates and closes a pyvisa ``@py`` resource manager, and has numba compile a
one-line function (llvmlite's library loads).  None of that needs a driver,
which is why it can run on the CI runners; it fails on a bundle built without
the extra.

The viewer check needs a real GL context.  Under ``QT_QPA_PLATFORM=offscreen``
Qt cannot provide one and the process segfaults, so the self-test reports that
check as skipped instead of attempting it -- which is why CI verifies
everything *except* the viewer.  To cover it, run the self-test on a machine
with a display and no ``QT_QPA_PLATFORM`` override.

The flag is defined in ``release/pyinstaller/imswitch_bundle_entry.py``, which
is only part of the bundle -- ``pip install imswitch2`` does not grow a
``--bundle-selftest`` option.


Reading the log from a bundle
=============================

A bundle has nowhere obvious to print.  The Windows build keeps a console window
behind the application (``IMSWITCH_BUNDLE_CONSOLE=0`` turns it off), but the
macOS ``.app`` has no console at all -- anything written to stderr there is
simply gone.

So there are two ways in, and neither needs a terminal:

* **View > Log**, in both ImControl and ImProcess.  Records are buffered from
  startup at Debug level, so the panel shows what happened before it was
  opened, and its **Copy** / **Save…** buttons produce something to attach to a
  bug report.  See :doc:`gui`.
* ``ImSwitchConfig/logs/imswitch.log``, rotating at 5 MB over four files.  This
  is the one that survives a crash or a startup that never reached a window --
  the failures a panel cannot help with.  Ask for this file first.

Both are populated whether or not anyone opens a panel, and on a source install
as well as a bundle.

The frozen-multiprocessing trap
===============================

A frozen build **must** call ``multiprocessing.freeze_support()`` before it does
anything else.  ``release/pyinstaller/imswitch_bundle_entry.py`` does, as its
first statement, and it has to stay there.

Why it matters here, concretely.  ``multiprocessing`` starts its resource
tracker by spawning ``sys.executable -c "from multiprocessing.resource_tracker
import main..."``.  In a frozen app ``sys.executable`` *is* the app, and the
PyInstaller bootloader ignores ``-c`` -- so that spawn starts a second
ImSwitch2.  The second copy imports zarr, hence ``numcodecs``, which creates a
``multiprocessing.Lock()`` at import time; registering that semaphore starts a
resource tracker, which spawns a third ImSwitch2.  A new window every couple of
seconds, each process parented by the last, until they are killed by hand.

PyInstaller's own multiprocessing runtime hook already knows how to divert that
child -- it recognises the command, ``exec()``\ s it and exits.  But it does so
from inside ``multiprocessing.freeze_support()``, which the hook *replaces* and
which somebody still has to call.  Leave the call out and the hook never runs.

Two things worth knowing if you meet this again:

* CPython's own ``freeze_support()`` is a no-op off Windows, so the name
  suggests it is not needed on macOS or Linux.  It is: what does the work in a
  frozen build is PyInstaller's replacement, on every platform.
* The trigger is a *transitive* dependency.  Nothing in ImSwitch calls
  ``multiprocessing``; ``numcodecs`` does, at import, and ``zarr`` needs
  ``numcodecs``.  Auditing our own code for ``multiprocessing`` use would not
  have found it.

The ``no self-respawn`` self-test check exists for exactly this: it counts child
processes, waits, and counts again, failing on growth or on more than the one
legitimate resource tracker.  The ``module packages`` check sits before it to
make sure the imports that trigger the spawn have actually happened --
``imswitch.__main__`` alone does not reach zarr, which is how this got past the
self-test the first time.


Size
====

An Apple Silicon bundle measured about **380 MB** unpacked without the
hardware packages.  PyQt5, scipy, scikit-image and napari account for most of
it; there is no meaningful trimming left that does not cost a feature.

The ``hardware`` extra adds roughly **150 MB** unpacked, about 45 MB to the
download: llvmlite's LLVM library alone is 120 MB (Windows) to 130 MB (macOS),
numba about 12 MB, pylablib 9 MB, nidaqmx 6 MB and the rest a few MB together
(estimated from the wheels, not yet measured on a bundle).  llvmlite comes in
only because ``pylablib.devices.Thorlabs`` imports numba.

The spec drops every ``.dll`` from non-Windows builds (the Hamamatsu SLM
libraries; none can load outside Windows). The classic MoNaLISA
reconstruction's five DLLs (68 MB: ``GPU_acc_recon``, its CUDA 9 runtime and
OpenCV 3.4) are in neither the source tree nor the wheel any more: the
Windows build fetches them (``imswitch-monalisa-dlls fetch --to <dir>``),
``MONALISA_DLL_DIR`` names that folder, the spec bundles it into
``imswitch/_data/libs``, and ``--bundle-selftest`` fails without them. The
workflow (which caches them by the pinned table) and
``create_installer_windows.bat`` do this; on Windows the spec stops when
``MONALISA_DLL_DIR`` is not set or does not hold all five. Copies kept in a
checkout's ``imswitch/_data/libs`` stay out of the sdist and wheel
(``MANIFEST.in``).


Not yet verified by hand
========================

Python 3.12 and the three applications are checked by the test suite (launch
modes, console scripts) and by ``imswitch-bundle.yml``, which builds both
bundles and runs the self-test of every executable: every dependency
resolves on Python 3.12 on both runners, the bundled SciPy is 1.16 or later,
the three Windows executables exist and start the application their name
names, ISCC accepts the installer script, and the macOS launchers sign, pass
``codesign --verify`` and ``plutil -lint`` and find ``ImSwitch2.app``.

By hand, on real machines: that a Start Menu entry and a pinned taskbar
button of each application stay separate; that a launcher started from
*Applications* (and from the mounted image) starts ImSwitch2 in its mode,
also while ImSwitch2 is already running; Gatekeeper's first-launch prompt for
a launcher; and the start-up on the newest macOS that 3.12 is for.

The hardware packages (`Hardware support`_) are checked by the self-test's
imports only.  Not yet tried from a bundle: an NI-DAQ, VISA, Kinesis or
python-microscope device on a rig with its driver installed.  Nor the user
packages folder (`Adding Python packages to a bundle`_), whose hook is unit
tested with the frozen flag simulated: a package installed there with ``pip
install --target`` imported from a script, and a device plugin installed there
found by a setup.


Code signing
============

Neither bundle is signed today.

**Windows.**  The installer is unsigned, so SmartScreen shows an
"unrecognized app" warning on download; users click *More info* then *Run
anyway*.  Removing that needs an OV code-signing certificate (roughly
EUR 300-500/year), which since 2023 has to live on a hardware token or a cloud
HSM -- which in turn means signing cannot happen on a plain CI runner without
extra setup.

**macOS.**  The ``.app`` is ad-hoc signed (``codesign --sign -``).  That is
enough for the loader to accept the binary on Apple Silicon, but not for
Gatekeeper: on first launch users must right-click the app and choose *Open*,
or run

.. code-block:: bash

   xattr -dr com.apple.quarantine /Applications/ImSwitch2*.app

That goes for each of the three apps; the launchers are ad-hoc signed too.

Removing that needs an Apple Developer Program membership (USD 99/year), a
Developer ID certificate, and notarisation of every build.

Both are money-and-process decisions rather than technical ones.  Picasso, the
closest comparable project, ships unsigned on Windows and ad-hoc signed on
macOS, and documents the bypass.


Continuous integration
======================

``.github/workflows/imswitch-bundle.yml`` builds both bundles with Python 3.12
on ``windows-latest`` and ``macos-15``, runs the self-test (of each of the three
Windows executables, and of the macOS launchers), and on a published
release attaches the ``.exe`` and ``.dmg`` to it with the run's own
``GITHUB_TOKEN``.  ``workflow_dispatch`` builds without touching any release,
which is how to test a change to the spec or to either build script.

It is a separate workflow from ``imswitch-pypi.yml`` on purpose: the two fail
for unrelated reasons, and a broken bundle should not block a PyPI upload or
the reverse.

Like the publish workflow, a release runs this file **as it exists at the
tagged commit** -- so changes here have to be merged before tagging.
