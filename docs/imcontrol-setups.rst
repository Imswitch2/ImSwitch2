*******************************
Hardware control configurations
*******************************

ImSwitch2's hardware control module is designed to be flexible and
usable in a wide variety of microscopy setups.  In order to provide
this flexibility, hardware configurations are defined in JSON files
that are loaded when the hardware control module starts.

Setup files are loaded from the *setup folder*, by default the
``imcontrol_setups`` directory created inside your user config directory the
first time the hardware control module starts.  The user directory is:

* ``%USERPROFILE%\Documents\ImSwitchConfig\`` on Windows
* ``~/ImSwitchConfig/`` on macOS / Linux

Setups may be sorted into subfolders of the setup folder; the setup list
shows them by their path relative to it, e.g.
``mock/point_scanning/simple_mock_setup.json``.  The default folder is
pre-populated with the example setups, sorted the same way:

* ``example_no_hardware.json`` at the top: the default, and the only one there.
  Two mock cameras, mock rotators and stages, and a simulated point scanner
  (``Galvo X``/``Galvo Y`` on the simulated NI-DAQ, the ``Mock point detector`` imaging a
  virtual sample, the ``Mock 488 laser``). Its Scan panel is the Advanced one
  and opens with a 5 x 5 µm scan at 0.1 µm pixels and 20 µs dwell: press
  **Run** and an image appears, with no hardware
* ``mock/<modality>/``: hardware-free setups (``widefield``,
  ``point_scanning``, ``monalisa``, ``lightsheet``)
* ``real/<modality>/``: setups of real microscopes to adapt (``widefield``,
  ``widefieldstarss``, ``monalisa``, ``sted``)
* ``processing/``: ImProcess on its own, without hardware

To take setups from another folder -- a lab share, a git checkout of your
rigs' configurations -- use **Preferences → Setup folder…**, in ImSwitch or
in the Config Studio.  It lists the setups the folder holds and asks which
one to use; ImSwitch restarts with it (the Config Studio switches its list
at once, and ImSwitch uses the folder from its next start).  The examples
stay in the default folder.  If the chosen folder holds no setup when
ImSwitch starts, for instance a share that is not mounted, the setup picker
offers the default folder's setups instead.

The first time you start the hardware control module you will be
prompted to select a setup file; ``example_no_hardware.json`` is
preselected. ``mock/point_scanning/simple_mock_setup.json`` is a
hardware-free point-scanning microscope (one mock camera, one simulated APD,
the SimplePointScan panel).  To switch later, use **Hardware → Pick hardware
setup…** in the menu bar.

.. image:: ./images/auto/setup-picker.png
   :alt: The dialog that asks which hardware setup file to load
   :align: center
   :width: 364px

The choice is stored as ``setupFileName`` in
``ImSwitchConfig/config/imcontrol_options.json``, relative to the setup
folder (``/`` separators) or, for a file outside it, as its full path; the
prompt appears when that file does not exist yet, or when the setup it names
is missing.  A shipped example setup that an ImSwitch update sorted into a
subfolder of the default folder is followed there.  Any other missing setup
brings up the setup picker; when exactly one setup of that file name is in a
subfolder (a backup, an archived copy), the picker says so and preselects it,
e.g. ``archive_2024/rig.json``, and the options name it once you confirm.
With ``--setup`` naming a setup that does not exist, ImSwitch stops with an
error instead.  The same file
holds the per-computer settings that are not part of any setup:

* ``setupFolder``: the setup folder, empty for the default one, editable
  with **Preferences → Setup folder…**

* ``recording.outputFolder`` and ``recording.includeDateInOutputFolder``:
  where recordings are saved, and whether a dated subfolder is added
  (default ``ImSwitchConfig/recordings``, with date), editable with
  **Preferences → Recordings folder…**
* ``watcher.outputFolder``: the folder the **Watcher** panel starts on
  (default ``ImSwitchConfig/scripts``)
* ``memory.writerQueueMB`` (512), ``memory.perDetectorQueueMB`` (256),
  ``memory.processingWorkingSetMB`` (1024) and ``memory.workflowCacheMB``
  (4096): memory limits in MiB, editable with **Preferences → Memory
  limits…** (see :ref:`improcess-memory-limits`)
* ``memory.memoryRecordingMB`` (unset: half of the memory available when a
  recording starts): the hard limit for recordings kept only in memory, in
  MiB; set it in the file (see :ref:`improcess-memory-limits`)

.. tip::

   Don't want to hand-edit JSON?  Use the bundled visual setup editor.
   It shows typed fields for every manager's ``managerProperties``.

   From a running ImSwitch2, open it with
   **Hardware → Edit hardware configuration…**.  It opens on the setup file
   this session is running and does not block the rest of the GUI, so the
   microscope stays usable while you edit.

   Without starting the microscope, from a source checkout:

   .. code-block:: bash

      python scripts/utilities/imswitch_config_editor.py

   or from an installed copy:

   .. code-block:: bash

      python -c "from imswitch.imcontrol.view.configeditor import main; main()"

   To check a setup file for unknown managers and deprecated sections
   without starting anything:

   .. code-block:: bash

      python -m imswitch.imcontrol.model.plugins validate-setup my_setup.json

.. note::

   The hardware configuration is read once, when ImSwitch2 starts; there is
   no way to apply a changed setup file to a running session.  When you
   close the editor after saving changes to the setup this session is
   running — or after pressing **Set as Active Config** — ImSwitch2 offers
   to restart.  Accepting shuts the session down normally (widget states
   saved, hardware finalized) and then comes back up on the new
   configuration; it is not a forced relaunch that leaves devices as they
   stood.

   Editing some *other* setup file changes nothing about the running
   session, so nothing is asked.

   The one thing a running session can take on is another *panel*; see
   :ref:`adding-panels`.


.. _default-panel-placement:

Where panels go
===============

Unless the setup's ``widgetLayout`` places them (see
:doc:`setupinfo-reference`), ImControl arranges its panels around the image,
which keeps the centre and the most room:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Where
     - Panels, as tabs of one dock per row, the most used tab in front
   * - Left column
     - The hardware: *Detector Settings*; *Image Controls*; the lasers (Laser,
       SLMs, Flip Mirrors, Instruments); the stages (Positioner, BSC203,
       Rotator, Motorized Correction Collar, Leica stand, Well plate); focus
       (Focus Lock, Autofocus).
   * - Right column
     - The workflow panels as tabs: Recording, Scan, Tiling, File Watcher,
       Rotation Scan and the TriggerScope panels; under them the Lifetime
       plots; then Viewer Tools and Line Profile; then the analysis tools
       (etSTED, alignment, uLenses, FFT, Bead Rec, Setup Modes, …).
   * - Under the image
     - Console, and the Log when shown, in a strip only as wide as the
       image.

A panel ImControl does not know -- a plugin's -- becomes a tab of the tools
stack in the right column.  A panel a ``widgetLayout`` leaves out joins the
tabs of its relatives wherever the layout put them (File Watcher next
to Recording), or else goes where the table above puts it; it never lands in a
full-width row under everything.

The arrangement you make by dragging docks is saved when ImSwitch closes and
comes back as it was; a panel that layout does not mention (one added to
the setup since) is placed by the same rule without moving anything else.
**View → Reset panel layout** goes back to the default arrangement.


.. _adding-panels:

Adding a panel while ImSwitch2 runs
===================================

**View → Add panel…** lists every ImControl panel, grouped as the Config
Studio groups them.  A panel that is already open is shown and brought to the
front.  The others fall into three kinds:

Added as they are
   Console, Line Profile, Viewer Tools, Alignment Tool, Axial Alignment Tool,
   Rotational Alignment Tool, uLenses Tool, FFT Tool, FLIM Lifetime Histogram,
   File Watcher and Setup Modes.  Viewer Tools and the alignment and uLenses
   tools draw on the image, so they need the Image Display panel.  Viewer
   Tools drives a Line Profile panel only if that panel was there first.

Added once configured
   Tiling and Autofocus read a section of the setup file (``tiling``,
   ``autofocus``).  When the setup has none, adding the panel -- or
   **Configure…** in a dock that reads "*Tiling is not configured*" -- opens
   the same form the Config Studio shows for that section, filled in from
   the running microscope: the one stage with at least two axes (with a ``Z``
   axis for Autofocus), the one detector that acquires, and for Tiling a tile
   step that leaves 10 % overlap on that detector's field of view (its frame
   size times its pixel size, binning included; not derived when the pixel
   size is only an assumed default).  The form says what it proposed and
   why.  **Apply** checks the section against the hardware -- the devices
   exist and are connected, the tiling stage has two axes, the alignment
   detector acquires, the autofocus stage has ``Z`` -- and keeps the form
   open with the reasons when it does not fit.  A section the setup file
   already has is used as it is; you are asked whether to add the panel
   with it or review it first.

Only at startup
   Greyed, with the reason as tooltip: hardware panels (Laser, Positioner,
   Rotator, Flip Mirrors, Focus Lock, SLM, the TriggerScope panels, …) whose
   devices are set up when ImSwitch starts, the Scan panel, whose kind is
   decided by the scan type, the core panels, and a few that do something to
   hardware merely by being built or closed.  Add these to
   ``availableWidgets`` (Hardware → Edit hardware configuration…) and
   restart.

An added panel docks where it would at startup (see
:ref:`default-panel-placement`): File Watcher as a tab next to Recording, a
tool as a tab of the tools stack, the Console under the image.  The other
docks keep their place and size.

An added panel belongs to this session.  ImSwitch then asks:

* **Keep for this session only** (the default): nothing is written; the
  panel is gone at the next start.
* **Save to current setup**: the setup file this session runs on gets the
  panel in ``availableWidgets`` and, for a panel you configured, its section.
  Nothing else in the file changes -- key order, keys ImSwitch does not know,
  laser presets and other unsaved changes of the session are left as they
  are -- and the file is replaced in one step, never left half-written.  In a
  run started with ``--setup x`` this is ``x``; the setup ImSwitch normally
  starts with stays the same.
* **Save as new setup…**: the current setup file, plus the panel, is written
  under a new name in the setup folder (``lab/my_setup`` puts it in a
  subfolder); an existing file is never overwritten.  ImSwitch then offers
  to start with the new setup next time; this session keeps running the setup
  it runs.

ImSwitch says which file it wrote and what changed.

.. note::

   A panel added this way works in the window at once, but its functions in
   the scripting and REST API (``api.imcontrol.startTiling`` and the like)
   appear only after ImSwitch is restarted with the panel in its setup file:
   the API is built once, at startup.  The save question names those
   functions.

Panels cannot be removed from a running session; close ImSwitch, or keep
the panel for this session only.

If a panel fails to build -- at startup or when added -- ImSwitch carries on
without it and says which and why; the log has the details.  Image Display,
Detector Settings, Image Controls and Recording are the exception at
startup: the rest of ImControl relies on them, so a failure there still stops
Hardware Control.


How configurations are defined
==============================

Configurations are JSON.  Internally they are deserialized into Python
class instances (one per device type) when loaded.

A central concept in ImSwitch2 is the **device manager**.  A device
manager defines what kind of device you have and how ImSwitch2
communicates with it.  For example, to control a Hamamatsu camera you
declare a detector whose ``managerName`` is ``"HamamatsuManager"`` and
fill in its ``managerProperties``.  Each device must have a unique
name, given by its key in the JSON object.

The **complete per-manager reference** — every field, every default,
every required low-level dependency — lives in the per-category pages
under :doc:`devices/ <devices/detectors>`:

* :doc:`devices/detectors` — every ``DetectorManager``.
* :doc:`devices/lasers` — every ``LaserManager``.
* :doc:`devices/positioners` — every ``PositionerManager``.
* :doc:`devices/rotators` — every ``RotatorManager``.
* :doc:`devices/stands` — microscope stand integrations configured through ``microscopeStand``.

Some managers are not built in but come from separately installed device
plugins, and are named by an id such as ``"tis.camera-ic4"`` or
``"zhinst.lockin-demod"``; see :doc:`devices/plugins`.

For adding a *new* manager class (i.e. implementing one yourself), see
:doc:`adding-device-support`.

**Signal designers** — used when you build a scan — are similar.  In a
point-scanning setup, for example, you might select
``AdvancedScanTTLCycleDesigner`` to generate the TTL signals for your
scan.  They are documented :ref:`below <signal-designers>`.

Minimal example: a single Cobolt 06-01 laser on COM11:

.. code-block:: json

   {
       "lasers": {
           "Cobolt405nm": {
               "managerName": "Cobolt0601LaserManager",
               "managerProperties": {
                   "digitalPorts": ["COM11"]
               },
               "valueRangeMin": 0,
               "valueRangeMax": 200,
               "wavelength": 405
           }
       },
       "availableWidgets": [
           "Laser"
       ]
   }

``digitalPorts`` is a property specific to ``Cobolt0601LaserManager``
— each manager defines its own keys.


Setup file specification
========================

Top-level shape:

.. autoclassconheader:: imswitch.imcontrol.view.guitools.ViewSetupInfo.ViewSetupInfo
   :no-index:
   :members:
   :inherited-members:


Per-device info classes
=======================

These ``Info`` classes describe the *generic* fields every entry in
the corresponding top-level dict accepts.  Manager-specific keys go
inside ``managerProperties`` and are documented in the per-category
pages linked above.

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.DeviceInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.DetectorInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.LaserInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.PositionerInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.RS232Info
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.FocusLockInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.ScanInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.NidaqInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.SLMsInfo
   :members:
   :inherited-members:
   :exclude-members: wavelengthTableFile

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.AutofocusInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.TilingInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.EtSTEDInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.MicroscopeStandInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.FlipMirrorInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.TriggerScopeInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.TeensyPulseInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.PyroServerInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.PulseStreamerInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.view.guitools.ViewSetupInfo.WidgetLayoutInfo
   :members:

.. autoclassconheader:: imswitch.imcontrol.view.guitools.ViewSetupInfo.ROIInfo
   :members:
   :inherited-members:

.. autoclassconheader:: imswitch.imcontrol.view.guitools.ViewSetupInfo.LaserPresetInfo
   :members:
   :inherited-members:


.. _Signal designers:

.. _signal-designers:

Signal designers
================

Signal designers translate high-level scan settings into the
analog/digital waveforms that drive scanners and modulate lasers.
They are selected via the ``scanDesigner`` / ``TTLCycleDesigner`` fields
of the ``scan`` section in your setup file, and each pair has to match the
``scanWidgetType`` (see :ref:`setupinfo-scan`).

Scan designers
--------------

.. autoclassconheader:: imswitch.imcontrol.model.signaldesigners.BetaScanDesigner.BetaScanDesigner

.. autoclassconheader:: imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner.GalvoScanDesigner


TTL cycle designers
-------------------

.. autoclassconheader:: imswitch.imcontrol.model.signaldesigners.BetaTTLCycleDesigner.BetaTTLCycleDesigner

.. autoclassconheader:: imswitch.imcontrol.model.signaldesigners.AdvancedScanTTLCycleDesigner.AdvancedScanTTLCycleDesigner
