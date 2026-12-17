*************************
The ImSwitchConfig folder
*************************

Everything ImSwitch2 keeps on a computer lives in one folder, the *user
folder* ``ImSwitchConfig``: in ``Documents`` on Windows, in the home folder
elsewhere. **Preferences > Open user files folder** opens it. This page says
what each entry is, so that a file can be found, backed up or carried to
another computer. The folder grew feature by feature, and the names are not
all of one pattern; the last section says what is being done about that.

.. contents::
   :local:
   :depth: 1


Where the calibrations are
==========================

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Path
     - What
   * - ``calibrations/*.calib.json``
     - Calibration records of the global store (laser power), shared by
       every setup on the computer. ``calibrations/sim/`` holds the ones
       shipped for the simulated lasers.
   * - ``calibrations/*.json``
     - Transforms a smart pipeline can name.
   * - ``calibrations/transforms/``
     - Records saved by the Transform Calibration panel (camera to scan
       coordinates, bead calibration).
   * - ``calibrations/tilt/``
     - Stage tilt calibrations of the Tiling panel, one folder per
       calibration. Before 0.4.0 was released these were written to
       ``imcontrol/tilt_calibrations/``; calibrations there keep working
       where they are, and the Tiling panel's load dialog opens that folder as long as
       the new one is empty.
   * - ``imcontrol_slm/``
     - Everything of the SLMs panel. ImSwitch2 only chooses this folder; the
       layout below it (``configs/``, ``corrections/``, ``calibrations/``)
       belongs to SLMCore. See :doc:`slmcore-migration`.
   * - ``calibrations/etsted/``
     - Coordinate transforms of the EtSTED panel: the transform functions
       (``poly3.py``) and the coefficient files a calibration saves. Up to
       0.3.0 this was ``imcontrol_etsted/transform_pipelines/``.
       ``calibrations/etmonalisa/`` and ``calibrations/etsnouty/`` are the
       same for those panels (an EtSNOUTY working directory set with
       ``IMSWITCH_ETSNOUTY_ROOT`` keeps its own ``transform_pipelines``).
   * - ``calibrations/rotation_scan/``
     - Polarization calibrations of the Rotation Scan panel. Up to 0.3.0
       this was ``imcontrol_rotscan/``.
   * - ``sessions/``
     - Journals of the MoNaLISA calibration locked during an ImProcess
       session, for recovery after a crash.

New calibrations of ImControl go under ``calibrations/``, in a subfolder
named after their kind.

The event-triggered panels' and the Rotation Scan folders are taken over the first time the panel
is opened in 0.4.0: files in the old folder are moved to the new one, a file
that differs from one already there is left where it is with a warning in
the log, and the old folder is removed once empty. An ImSwitch2 0.3.0
installed beside 0.4.0 no longer finds them in its own folder.


Settings and remembered state
=============================

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Path
     - What
   * - ``config/``
     - Per-computer options and remembered choices, one JSON file each:
       ``imcontrol_options.json`` (setup file, recordings folder),
       ``improcess_options.json``, ``modules.json``, the default tilt
       calibration per setup, focus lock state, positioner positions,
       approved scan scripts, replay device choices, the Profile panel's
       custom fit formulas and others.
   * - ``imcontrol_widget_states/``
     - The panel settings restored at start, per setup.  This includes the
       Tiling panel (grid, step, options, orientation) and the Timelapse panel
       (timepoints, interval), and which detectors are ticked under *Acquire
       with* in the View panel.
   * - ``imcontrol_setup_modes/``
     - Named setup modes. Their settings and groups are the two
       ``imcontrol_setup_mode_*.json`` files beside the folder.
   * - ``improcess_shortcuts.json``, ``improcess_roi_sets.json``
     - ImProcess keyboard shortcuts and large ROI sets.
   * - ``viewer_actions.json``
     - Right-click menu: hidden entries, their order and the direct
       (no menu) gestures. See :doc:`viewer-actions`.
   * - ``viewer_actions/*.py``
     - Your own right-click menu entries, one Python file each.
   * - ``logs/``
     - ``imswitch.log`` and stall reports.
   * - ``.lock``
     - Held by the running ImSwitch2 so that two instances do not share the
       folder; see below.

New settings files go into ``config/``.

One ImSwitch2 per user folder
-----------------------------

Two instances on the same folder would share the log, the options and the
saved state, and compete for the hardware.  The first one holds a lock on
``.lock`` (the system releases it when the program ends, so a crash leaves
nothing stale).  A second one says which process has the folder and quits
unless you choose *Start anyway*; unattended, it quits by itself after 60 s.
Setting ``IMSWITCH_ALLOW_SECOND_INSTANCE=1`` starts without asking (the
:doc:`virtual-rig` does).  A lock that cannot be taken is only a warning.

If the user folder cannot be created, or exists but cannot be written
(permissions, a read-only mount, a full disk), ImSwitch2 stops with one line
that says so instead of a traceback.


What you write or collect
=========================

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Path
     - What
   * - ``imcontrol_setups/``
     - Setup files, with the shipped examples in ``mock/``, ``real/`` and
       ``processing/``. Another folder can be chosen in **Preferences**
       (:doc:`imcontrol-setups`).
   * - ``imcontrol_scans/``
     - Saved scan parameter sets.
   * - ``scan_patterns/``
     - Scan pattern plugins.
   * - ``scripts/``
     - Scripts, with the tutorials in ``scripts/tutorial/``.
   * - ``smart_pipelines/``
     - Smart pipelines; ``smart_pipelines/rois/`` holds their ROI files.
   * - ``imcontrol_etsted/analysis_pipelines/``
     - Analysis pipelines of the event-triggered panels
       (``imcontrol_etsnouty/`` and ``imcontrol_etmonalisa/`` likewise).
   * - ``workflows/``, ``improcess_workflows/``
     - Workflows of the workflow editors.
   * - ``improcess_snippets/``, ``improcess_plugins/``
     - ImProcess code snippets and user plugins.
   * - ``virtual_samples/``
     - Images for the virtual microscope (:doc:`virtual-microscope`).
   * - ``recordings/``
     - The default recordings folder.
   * - ``measurement_runs/``
     - Runs saved by the Instruments panel.

Shipped examples are copied in at start and kept up to date as long as you
have not edited them; a file you changed is yours and is never replaced.


Why it is not tidier
====================

A rig's options and setup modes name files in this folder, and two ImSwitch2
versions installed side by side share it. A file that moves is a file an
older version, or a saved path, no longer finds. So only locations that no
release has shipped were changed freely for 0.4.0 (the tilt calibrations
and the replay device choices), each with the old location still read. The
calibration folders of the event-triggered panels and of Rotation Scan,
which no rig was known to rely on, were moved with their files. Gathering
the remaining entries (the settings files loose in the folder, the mixed
folder names) is planned for a later version.
