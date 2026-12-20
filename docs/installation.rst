************
Installation
************

ImSwitch2 is a Python application.  Install it with ``pip`` from PyPI, or
from a source checkout.

Standalone **installers** are attached to each release for people who would
rather not own a Python environment.  Both links always point at the newest one:

* Windows (64-bit): `ImSwitch2-win64-setup.exe
  <https://github.com/Imswitch2/Imswitch2/releases/latest/download/ImSwitch2-win64-setup.exe>`_
* macOS (Apple Silicon): `ImSwitch2-macOS-arm64.dmg
  <https://github.com/Imswitch2/Imswitch2/releases/latest/download/ImSwitch2-macOS-arm64.dmg>`_

Each installs three applications: **ImSwitch2** (everything), **ImSwitch2
ImProcess** (image processing alone, no hardware control and no hardware setup)
and **ImSwitch2 Config Studio** (the setup editor alone).  On Windows they are
Start Menu entries (desktop shortcuts are an option in the installer); on macOS
drag all three apps from the disk image into *Applications* -- the ImProcess
and Config Studio apps are small launchers that start ``ImSwitch2.app``.

They are unsigned, so Windows SmartScreen and macOS Gatekeeper both complain on
first launch.  They include the Python packages of the ``hardware`` extra
(NI-DAQ, pylablib, pyVISA, python-microscope, thorlabs-apt-device), pyserial
and the device plugin for The Imaging Source cameras on IC4
(``tis.camera-ic4``; its vendor package ``imagingcontrol4`` is not included),
but not vendor
drivers and SDKs: install NI-DAQmx, NI-VISA, DCAM, the Thorlabs or TIS software
and so on as for a pip install (see `Vendor SDKs (not installed by pip)`_).
Python packages the bundle lacks -- a vendor wrapper such as
``thorlabs_tsi_sdk`` or ``imagingcontrol4``, another device plugin, a module
a script needs -- go into
``ImSwitchConfig/python_packages``, which the installed applications add to
their import path at start-up.  **Hardware > Install device packages…** does
that from the GUI (the vendor package for The Imaging Source cameras, the
Thorlabs and Zurich Instruments plugins, any package on PyPI, or a wheel
file).  By hand:

.. code-block:: bash

   pip install --target "<ImSwitchConfig>/python_packages" --python-version 3.12 --only-binary=:all: <package>

from any Python on the machine; packages must be built for Python 3.12 and the
bundle's platform, and the bundle's own copy of a package always wins.  A
``pip`` install remains the simpler choice for a rig with many extra packages.
See "Adding Python packages to a bundle" in :doc:`packaging`.

Requirements
============

* **Python 3.10 or later** (CPython, 64-bit).  The standalone installers are
  built with Python 3.12, and 3.12 is the recommended version.  On the newest
  macOS use Python 3.11 or later: SciPy for Python 3.10 stops at 1.15, which
  that macOS refuses to load.
* **PyQt5** (installed automatically as a dependency).
* Windows, macOS, or Linux.  A few optional components (the MoNaLISA
  reconstruction DLLs, TIS cameras) are Windows-only — the generic
  ImProcess shell and most plugins run on all three platforms.

.. note::

   Microscope *control* is in practice a Windows story: NI-DAQmx has no
   macOS support at all, and the Thorlabs TSI and TIS camera SDKs are
   Windows/Linux only.  On macOS, ImSwitch2 runs the analysis modules
   (ImProcess, imscripting) and the mock setups.


Option A: Install from PyPI
===========================

.. code-block:: bash

   pip install imswitch2

Then launch:

.. code-block:: bash

   imswitch                          # ImSwitch2: the modules modules.json names
   imswitch-improcess                # ImProcess alone, no hardware control
   imswitch-config-studio [FOLDER]   # the Config Studio alone, on FOLDER or the setup folder
   python -m imswitch.config [FOLDER] # the same, without the installed command

.. note::

   PyPI releases trail the ``main`` branch.  For the latest fixes,
   prefer the source install below.

.. warning::

   The PyPI name is ``imswitch2``.  ``ImSwitch`` on PyPI is the original
   project, and it installs the same ``imswitch`` package, so asking pip
   for ``imswitch`` -- or installing a device plugin that requires it --
   replaces ImSwitch2 with it.  Only the distribution is renamed: the
   command is still ``imswitch`` and scripts still ``import imswitch``.


Option B: Install from source (recommended for developers)
==========================================================

.. code-block:: bash

   git clone https://github.com/Imswitch2/ImSwitch2.git
   cd ImSwitch2
   pip install -e .

   # Optional extras
   pip install -e ".[hardware]"   # NI-DAQ, pyVISA, vendor drivers, SLMCore
   pip install -e ".[imagej]"     # ImageJ/Fiji .roi and RoiSet.zip import/export in the ROI manager
   pip install -e ".[full]"       # OpenCV, plus what [imagej] installs
   pip install -e ".[storm]"      # napari-storm GPU point-cloud viewer for SMLM results
   pip install -e ".[comet]"      # COMET all-pairs drift correction for SMLM localization results
   pip install -e ".[fiji]"       # the Fiji link in ImProcess (also needs Fiji Latest; see improcess-fiji)
   pip install -e ".[gpu]"        # GPU processing through PyTorch (NVIDIA or Apple silicon); see below
   pip install -e ".[gpu-cupy]"   # CuPy for MoNaLISA's and SNOUTY's CUDA paths

   # Developer toolchain: the test suite as CI runs it, the linter, the docs build
   pip install -e ".[test]" ruff
   pip install -r docs/requirements-readthedocs.txt

SLM support uses the separately released SLMCore package. The hardware
extra installs the pinned Qt-enabled release. To add only SLMCore to an
existing ImSwitch environment:

.. code-block:: bash

   python -m pip install "slmcore-microscopy[qt]==0.2.0"

No local SLMCore checkout is needed for normal use. Setups without the
SLMs panel can run without this extra. Existing pre-SLMCore users should
follow :doc:`slmcore-migration` before loading their legacy SLM setups.
For SLMCore development only, an editable checkout of the matching release
can be installed in a dedicated environment; verify the imported package
with ``python -c "import slmcore; print(slmcore.__version__, slmcore.__file__)"``.

Launch:

.. code-block:: bash

   python -m imswitch

``--debug`` turns on DEBUG-level logging from every manager, and
``--scale 0.8`` draws the whole interface at 80 % (the
``IMSWITCH_UI_SCALE`` environment variable does the same; the flag wins).
``--scale`` is also taken by ``imswitch-improcess``, ``imswitch-config-studio``,
``python -m imswitch.config``, ``python -m imswitch.improcess`` and
``python -m imswitch.imcontrol``.
``--setup simple_mock_setup.json`` starts with that hardware setup for this run
only: the setup ImSwitch normally starts with stays as it is. The setup is a
file in the setup folder (``ImSwitchConfig/imcontrol_setups`` unless
*Preferences > Setup folder...* points elsewhere); ``.json`` may be left off.
A setup in a subfolder is ``sub/name``, and a bare ``name`` finds the setup of
that name in the one subfolder that holds it; if several do, ImSwitch refuses
and lists them (``x/dup``, ``y/dup``). A path to a file inside the setup folder
works too, but one that leads outside it (``../x``, or a file elsewhere) is
refused: copy the setup into the folder first. ``--setup choose`` asks for it in
the setup dialog instead.

``--modules improcess`` starts with those modules for this run only, the
modules ImSwitch normally starts with (``ImSwitchConfig/config/modules.json``)
stay as they are.  It is a comma-separated list of module ids: ``imcontrol``
(Hardware Control), ``improcess`` and ``imscripting``.  Without ``imcontrol``
no hardware setup is asked for or loaded -- ImProcess uses its standalone
defaults -- and ``--setup`` / ``--demo`` are refused.  ImProcess alone has its
own window title, icon and Windows taskbar button; ``imswitch-improcess`` is
``imswitch --modules improcess``.  Choosing modules in the window while such a
run is open saves the choice, and the restart comes up with it.

Try it without a microscope
---------------------------

ImSwitch2 ships simulated microscopes. ``python -m imswitch.demo`` lists them:

.. code-block:: bash

   python -m imswitch.demo             # the list
   python -m imswitch.demo monalisa    # start one (--monalisa works too)
   python -m imswitch.demo sted --debug

A demo is ``python -m imswitch --demo <name>``, which is ``--setup`` with the
shipped mock setup of that microscope: nothing is connected, it holds for this
run only, and the setup ImSwitch normally starts with stays as it is. The
installed command is ``imswitch-demo``. The demo always runs the shipped
setup: it is copied afresh at every launch into the hidden ``.demo`` folder of
your setup folder, so a file of the same name you edited (``mock/...``) is
neither used nor changed, and what a demo saves to its setup lasts until the
next launch.

On first launch ImSwitch2 creates ``~/ImSwitchConfig/`` (or
``%USERPROFILE%\Documents\ImSwitchConfig\`` on Windows) and opens a
setup-picker dialog with ``example_no_hardware.json`` preselected.
``simple_mock_setup.json`` is a point-scanning microscope with one camera
and one APD, all simulated, so the UI can be explored without any device
connected. Choose your own setup there, or later with
**Pick hardware setup…**.


.. _monalisa-dlls:

The classic MoNaLISA DLLs (Windows, optional)
=============================================

The classic MoNaLISA reconstruction calls five Windows DLLs (68 MB:
``GPU_acc_recon``, the CUDA 9 runtime, OpenCV 3.4): the *Legacy DLL* preset,
the *Reconstruction method* ``MoNaLISA`` of older saved settings, and the
``monalisa-legacy`` reconstructor. Nothing else needs them; the default
reconstruction and its ``dll_python`` port are Python.

The Windows installer carries them. A pip or source install does not; it
gets them once with

.. code-block:: bash

   imswitch-monalisa-dlls fetch                  # downloads and checks them
   imswitch-monalisa-dlls install --from <folder or .zip>   # without internet
   imswitch-monalisa-dlls status

which puts them in ``ImSwitchConfig/libs/monalisa``. ``fetch`` takes them
from the original ImSwitch repository at a pinned commit and refuses any
file whose SHA-256 differs; behind a proxy it uses ``HTTPS_PROXY``. To
install on a computer without internet, run ``fetch --to <folder>``
elsewhere and copy that folder over. ``IMSWITCH_MONALISA_DLL_DIR`` points to
another folder that holds them. Updating a source checkout removes the DLLs
that used to be tracked in ``imswitch/_data/libs``: run ``fetch`` once after
the update if you use the classic reconstruction.


.. _gpu-processing:

GPU processing (optional)
=========================

Some steps run on a GPU when one is there: Richardson-Lucy deconvolution
(its *Run on* setting) and the FFT panel. They use PyTorch, which drives
NVIDIA GPUs through CUDA and Apple-silicon Macs through MPS:

.. code-block:: bash

   pip install "imswitch2[gpu]"       # or, from source: pip install -e ".[gpu]"

On Windows pip's default PyTorch is CPU-only: install the CUDA build first
with the command the selector on https://pytorch.org gives, then the extra.
On a Mac the default PyTorch already has MPS (macOS 14 or later).

*Auto* uses the GPU only after it passes a self-check on first use (a real
FFT and its inverse must match NumPy), and otherwise runs on the CPU and
says why; *gpu* reports why it cannot run instead. The result records where
it ran. GPU work is float32 (Apple's GPU has no float64), so CPU and GPU
results agree to float32 rounding. Each step also checks its own GPU code
once against the CPU on a small input, and a GPU run whose result fails a
sanity check (deconvolution keeps the total intensity) is redone on the CPU.
``IMSWITCH_COMPUTE_DEVICE=cpu`` makes *Auto* use the CPU everywhere (the FFT
panel included); ``=gpu`` makes it insist on the GPU. A workflow saved with
*gpu* stops with the reason on a computer without a usable GPU; one saved
with *Auto* runs anywhere. On a Mac, GPU steps take turns (PyTorch's MPS
backend is used from one thread at a time).

MoNaLISA's device solve and SNOUTY deskew use CuPy instead, on NVIDIA only:
``pip install "imswitch2[gpu-cupy]"`` (``cupy-cuda11x`` for CUDA 11).

``python scripts/diagnostics/gpu_check.py`` shows what *Auto* picks on a
computer, and times deconvolution and the FFT panel on its CPU and GPU.


Vendor SDKs (not installed by pip)
==================================

Some device managers depend on vendor-supplied Python packages that are
**not on PyPI**.  They are not declared as project dependencies — if a
manager needs one, install it manually following the vendor's procedure.
When the SDK is missing, most managers log a warning and fall back to a
mock device, so ImSwitch2 will still start; a few refuse instead (the
Swabian Time Tagger stops the scan that needs it, for example).  Each
device's page under *Hardware reference* says which it does.

The pattern below is illustrative; the same approach applies to other
vendor SDKs (Hamamatsu DCAM, Andor SDK3, Basler pylon, etc.).


Thorlabs Scientific Cameras (Kiralux / Zelux / Quantalux)
---------------------------------------------------------

Used by :class:`~imswitch.imcontrol.model.managers.detectors.ThorCamTSIManager.ThorCamTSIManager`.

**1. Download the SDK.**  Get *ThorCam* from
https://www.thorlabs.com/software-pages/ThorCam
and install it.  Inside the install folder, find
``Scientific Camera Interfaces.zip`` and unzip it somewhere writable
(not inside ``Program Files`` — see troubleshooting below).

**2. Install the Python package.**  Recent SDK releases ship as a source
tree (no ``.whl``).  From a writable copy of the Python Toolkit folder:

.. code-block:: text

   cd C:\dev\thorlabs_tsi_sdk_src    # your writable copy
   pip install .

Verify the import works in your ImSwitch2 env:

.. code-block:: bash

   python -c "from thorlabs_tsi_sdk.tl_camera import TLCameraSDK; print('ok')"

**3. Place the native DLLs.**  The Python package is a thin ctypes wrapper
and needs Thorlabs' native C SDK DLLs at runtime.  Copy the *entire*
``Native_64_lib`` folder from
``Scientific Camera Interfaces\SDK\Native Toolkit\dlls\Native_64_lib\`` to
a folder of your choice, then point the manager at it via the detector's
``dllLocation`` property:

.. code-block:: json

   "detectors": {
       "Kiralux": {
           "managerName": "ThorCamTSIManager",
           "managerProperties": {
               "cameraSerial": "29718",
               "dllLocation": "C:/Thorlabs/Native_64_lib"
           }
       }
   }

Use an absolute path with forward slashes — relative paths are resolved
against ImSwitch2's current working directory at launch time, which is
easy to get wrong.

**4. Test without hardware.**  Set ``cameraSerial`` to any string starting
with ``MOCK_`` (e.g. ``"MOCK_29718"``) and the manager will load a mock
camera regardless of whether the SDK or driver is installed.


Troubleshooting
---------------

``Could not find a version that satisfies the requirement thorlabs_tsi_sdk``
    You ran ``pip install thorlabs_tsi_sdk`` (or an extras group that
    referenced it).  The SDK is not on PyPI; install it from the Thorlabs
    ThorCam download as described above.

``cannot update time stamp of directory 'thorlabs_tsi_sdk.egg-info'``
    Setuptools can't write inside the SDK source tree.  The source is in
    a read-only or sync'd location (``Program Files``, OneDrive, network
    drive), or a stale ``.egg-info`` from a previous install is locked.
    Fix: copy the source out to a normal user directory, delete any
    existing ``build/``, ``dist/``, and ``*.egg-info`` folders, then
    re-run ``pip install .``.

``Could not find thorlabs_tsi_camera_sdk.dll or one of its dependencies``
    The Python wrapper found, but the native DLLs aren't on the search
    path.  Either ``dllLocation`` in the JSON is wrong (try an absolute
    path), the ``Native_64_lib`` folder is incomplete (copy the *whole*
    folder, the DLLs depend on each other), or the Thorlabs Unified USB
    Camera Driver isn't installed (re-run the ThorCam installer; check
    that the camera shows up correctly in Windows Device Manager).

``'int' object has no attribute 'startswith'`` (any manager)
    A property in your setup JSON is typed as an integer where the
    manager expects a string.  For ``cameraSerial`` specifically, wrap
    the number in quotes: ``"cameraSerial": "29718"`` (not ``29718``).
