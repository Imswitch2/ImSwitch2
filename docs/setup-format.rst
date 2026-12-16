*******************
Setup file format
*******************

A setup file says which format it is written in with ``"setupFormat"``. A
file without it is format 1, the format of ImSwitch2 0.4.0 and earlier. This
version reads format 2.

Old files keep working
======================

A format 1 file is upgraded in memory every time it is loaded, before
anything else reads it. The file on disk is not changed: Hardware Control
logs one line per change (``Setup file ... is in setup format 1; read as
format 2``), and the Config Studio can save the upgraded file. An
ImSwitch2 0.4.0 installed on the same computer shares the setup folder and
cannot read format 2, which is why nothing is rewritten without asking.

The upgrade only renames and moves settings. It never changes a number, so
every device behaves exactly as it did. The same upgrade runs when a device
entry is made in a script or a test with the old names.

A file written by a newer ImSwitch2 (a higher ``setupFormat``) is read as it
is, with a warning; settings this version does not know are ignored.

What changed in format 2
========================

**One simulation setting.**  Format 1 switched simulation per manager. In
format 2 every device has one setting beside ``managerName``:

.. code-block:: json

    "488": {
        "managerName": "Cobolt0601NewLaserManager",
        "simulate": "always",
        "managerProperties": {"digitalPorts": ["COM4"]},
        "wavelength": 488, "valueRangeMin": 0, "valueRangeMax": 100
    }

- ``"off"``: the hardware or nothing. A device that cannot be reached is
  shown as not connected, its commands are refused, and Reconnect in
  Hardware status brings it back.
- ``"onFailure"``: the hardware, and a simulation when it cannot be reached,
  reported as such in Hardware status.
- ``"always"``: the simulation. No hardware is touched.

Leaving it out means the manager's default: ``"off"``, except for the
cameras that need their sensor size when they are built (``AVManager``,
``HamamatsuManager``, ``PhotometricsManager``, ``PiCamManager``,
``TISManager``, ``ThorCamTSIManager``), whose default is ``"onFailure"``.
Each device page under *Configure your microscope* says what simulation
means for its devices.

The rig-wide ``nidaq.simulation`` stays: it simulates the NI-DAQ card itself,
and with it every device the card drives.

How format 1 settings are read:

.. list-table::
   :widths: 45 25 30
   :header-rows: 1

   * - Format 1
     - Format 2
     - Managers
   * - ``"useMockOnFailure": true`` / ``false``
     - ``"simulate": "onFailure"`` / ``"off"``
     - all that had it
   * - ``"simulation": true``
     - ``"simulate": "always"``
     - ``Cobolt0601NewLaserManager``
   * - ``"simulation_mode": true``
     - ``"simulate": "always"``
     - ``APDManager``, ``PMTManager``
   * - ``"mockermode": true``
     - ``"simulate": "always"``
     - Hamamatsu SLMs
   * - a ``"MOCK_"`` port, serial or ``snr``
     - ``"simulate": "always"``, the rest of the value kept
     - KDC101, Kinesis stage and rotator, Elliptec (the ThorCam serial is kept whole)
   * - ``"cameraListIndex": "mock"``, ``"cameraHost": "mock..."``
     - ``"simulate": "always"``, the index removed
     - AV, Photometrics, TIS, PiCam (Hamamatsu keeps its index, which sizes its mock sensor)
   * - ``"port": "simulated"``
     - ``"simulate": "always"``
     - ``StepProtocolScanEngine``

When a file has both an old switch and ``simulate``, ``simulate`` wins.

For developers
==============

The upgrade is ``imswitch.imcontrol.model.setup_migration``: one rule per
manager in ``DEVICE_RULES``, applied by ``upgradeDeviceEntry`` (a device
entry) and ``upgradeSetupData`` (a whole file). A manager reads its
simulation choice with ``simulationOf(info, default)``; a manager that opens
its hardware through ``_installBackend`` passes it on as ``simulate=``.
``test_setup_format.py`` keeps the table and the managers in step: a manager
listed there must read ``simulationOf``, and no manager may read a format 1
switch from its ``managerProperties``.
