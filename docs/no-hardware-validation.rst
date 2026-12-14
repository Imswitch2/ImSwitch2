No-Hardware Validation
======================

ImSwitch2 includes a no-hardware validation profile for testing configuration
parsing, manager construction, controller contracts, and pure model logic
without connected microscope hardware.

.. important::

   No-hardware validation is not hardware safety validation. It must not enable
   lasers, move stages, start DAQ tasks, or communicate with physical devices.

Run the suite
-------------

CI runs the no-hardware tests on every pull request in five lanes
(``.github/workflows/ci.yml``):

* ``unit``: ``imswitch/test_no_hardware_profile.py``,
  ``imswitch/imcontrol/_test/unit`` and
  ``imswitch/imcontrol/controller/_test``;
* ``improcess``: ``imswitch/improcess/_test``, without
  ``imswitch/improcess/_test/test_snouty.py``;
* ``core``: ``imswitch/imcommon/_test`` and ``imswitch/imscripting/_test``;
* ``bundle-python``: the core paths on Python 3.12, the installer interpreter;
* ``slm``: the SLM-specific ImControl unit tests, shared runtime-panel tests
  and scripting API documentation tests, with the released optional SLMCore
  package installed (see `SLMCore integration lane`_).

To run the three base lanes without SLMCore, from the repository root after
``pip install -e ".[test]"``:

.. code-block:: bash

   QT_QPA_PLATFORM=offscreen MPLBACKEND=Agg PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
   python -m pytest -p xdist.plugin -p pytestqt.plugin -p pytest_timeout -n auto --timeout=180 \
       imswitch/test_no_hardware_profile.py imswitch/imcontrol/_test/unit \
       imswitch/imcontrol/controller/_test imswitch/improcess/_test \
       imswitch/imcommon/_test imswitch/imscripting/_test \
       --ignore=imswitch/improcess/_test/test_snouty.py

``QT_QPA_PLATFORM=offscreen`` keeps Qt headless, and ``MPLBACKEND=Agg`` keeps
matplotlib from loading an interactive backend. This is required for CI and
for local runs where no display server should be used.

``PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`` prevents unrelated third-party pytest
plugins from changing collection or Qt fixture behavior. ``pytest-xdist``,
``pytest-qt`` and ``pytest-timeout`` are then loaded explicitly with the three
``-p`` options; ``-n auto`` spreads the tests over all CPU cores and
``--timeout=180`` stops a hung test.

``imswitch/test_no_hardware_ui_smoke.py`` (see below) and the UI tests in
``imswitch/imcontrol/_test/ui`` are in none of these lanes. They run only in
the manually started ``imswitch-test`` workflow, which runs the whole package
on a virtual display, or when you run them yourself.

SLMCore integration lane
------------------------

SLMCore is an optional hardware dependency, not a requirement for using
ImSwitch2 on a microscope without SLMs. The ``unit``, ``improcess`` and
``core`` lanes install only the existing ``test`` extra. In those lanes,
SLMCore-dependent tests may skip, while dependency-free tests still check
configuration parsing, controller discovery, API documentation and graceful
handling of unavailable panels. This also detects accidental hard dependencies
on SLMCore.

The fourth lane runs concurrently in the same workflow and uses the same
Python version, headless Qt environment, pytest plugins, worker isolation and
180-second test timeout. It installs the released
``slmcore-microscopy[qt]==0.2.0`` wheel on top of ``.[test]``, not the complete
``hardware`` extra or an editable SLMCore checkout. The dependency pin in
``ci.yml`` must match the one in ``setup.cfg``. Before pytest starts, CI runs
``pip check``, prints the installed version and import path and checks the
public host and Qt imports,
including ``create_image_measurement``. A missing or incompatible release is
a CI failure, not a reason to skip the integration lane.

The lane intentionally overlaps the base lanes. It exercises the ImSwitch
adapter against the real package using mock devices and temporary workspaces:
configuration authoring, migration/backup/restoration, device adapters and
host bridge, embedded panel lifecycle and dependency failures, Setup Mode
configuration selection, Fixed/Follow focal bindings, observation plane,
Editor/Fast Config transitions, and scripting calls and documentation. It does
not run SLMCore's upstream regression suite or require a vendor SDK or a
physical SLM.

To reproduce the SLM lane locally, use a separate Python 3.10 environment
with no editable SLMCore checkout on the import path. From the repository root
(Bash):

.. code-block:: bash

   python -m pip install -e ".[test]"
   python -m pip install --only-binary=slmcore-microscopy "slmcore-microscopy[qt]==0.2.0"
   python -m pip check
   python -c "import slmcore; from slmcore.host import create_image_measurement; print(slmcore.__version__, slmcore.__file__)"
   QT_QPA_PLATFORM=offscreen MPLBACKEND=Agg PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONFAULTHANDLER=1 \
   python -m pytest -p xdist.plugin -p pytestqt.plugin -p pytest_timeout \
       imswitch/imcontrol/_test/unit/test_*slm*.py \
       imswitch/imcontrol/_test/unit/test_runtime_panels.py \
       imswitch/imscripting/_test/test_scripting_api_docs.py \
       -n auto --timeout=180 -v -rs

On Windows, Git Bash can run the same commands in the activated environment.
Alternatively, after installing the dependencies, run the tests in PowerShell
with an explicitly expanded file list:

.. code-block:: powershell

   $env:QT_QPA_PLATFORM = 'offscreen'
   $env:MPLBACKEND = 'Agg'
   $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
   $env:PYTHONFAULTHANDLER = '1'
   $slmTests = @(Get-ChildItem imswitch/imcontrol/_test/unit/test_*slm*.py | ForEach-Object { $_.FullName })
   python -m pytest -p xdist.plugin -p pytestqt.plugin -p pytest_timeout @slmTests `
       imswitch/imcontrol/_test/unit/test_runtime_panels.py `
       imswitch/imscripting/_test/test_scripting_api_docs.py `
       -n auto --timeout=180 -v -rs

``-rs`` reports skipped-test reasons. When adding SLM-specific unit tests, use a filename matching ``test_*slm*.py``
in the existing ImControl unit directory; tests outside that pattern that
require the released package must be added explicitly to the SLM lane.

For debugging a failure, run the failing test alone with ``-n 0``. Keep the
base lanes free of SLMCore; do not fix optional-dependency regressions by
installing the package into every lane. For actual migration and microscope
acceptance checks, see :doc:`slmcore-migration`. These remain required outside
CI; passing this lane does not validate physical pattern upload, optical
alignment, feedback acquisition or microscope safety.

Scope
-----

No-hardware tests may:

* parse setup/configuration files,
* instantiate managers with mock devices or simulation mode,
* test controller logic through mock signals,
* test pure model functions and state persistence,
* verify source-level contracts such as signal names and method existence.

No-hardware tests must not:

* enable lasers,
* move stages or positioners,
* start DAQ acquisition or generate physical pulses,
* require RS232, USB, NI-DAQ, camera, or other physical devices,
* depend on hardware timing or synchronization,
* modify real user hardware configuration outside the test environment.

Configuration profile
---------------------

The baseline profile is:

``imswitch/_data/user_defaults/imcontrol_setups/example_no_hardware.json``

It uses mock/simulated devices and must remain free of physical IO channels.

``simulation: true`` is intentional software scan simulation, not just a
startup fallback. A setup with ``simulation: false`` can still open when
``nidaqmx`` is missing, but its NI-DAQ backend is marked unavailable and
NI-DAQ scans and writes are refused. Hardware-free validation profiles should
therefore keep ``simulation: true`` when they need simulated scan timing or
detector data.

The corresponding validation entry point is:

``imswitch/test_no_hardware_profile.py``

``imswitch/test_no_hardware_ui_smoke.py`` constructs the ImControl
view/controller graph with the no-hardware setup. It stubs heavy GUI rendering
dependencies at the test boundary so the smoke test validates ImSwitch2 startup
without requiring a compatible local napari/vispy/matplotlib stack. When it
closes the window, ImControl asks the modal *Save Widget State* question.
The test stubs the question out: left unanswered, the box answers *No* by
itself, but only after 30 seconds, which would hold every run that long.

Adding tests
------------

When adding new no-hardware tests:

* keep imports narrow and avoid importing the full GUI stack during collection,
* prefer pure model tests or source-level contract tests where possible,
* use mock widgets/controllers/managers for controller behavior,
* isolate temporary files with ``tmp_path`` or monkeypatched state directories,
* add explicit assertions that no physical channel or hardware action is used.

For an inventory of the mock
managers/classes themselves (what exists per device family, and their known
limitations), see :doc:`mock-infrastructure`.
