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

In the Config Studio
--------------------

A format 1 file that uses any of the old names opens converted, with a bar
above the devices that says how many settings were renamed or moved (the
list is in its tooltip). The file is unchanged until you save. Saving it
asks once, then keeps the original beside it as ``<name>.v1.json`` (an
existing backup is never overwritten) and writes format 2. **Save As** to
another name leaves the original as it is and does not ask. A format 1 file
with nothing to rename is left as it is: it reads the same in both
versions. A new file starts in format 2.

Every device whose manager reads it shows **Simulate** on its *Basic* tab:
*default (...)*, which names that manager's own default, ``off``,
``onFailure`` or ``always``. Devices whose manager has no simulation do not
offer it.

What changed in format 2
========================

**One simulation setting.**  Format 1 switched simulation per manager. In
format 2 every device has one setting beside ``managerName``:

.. code-block:: json

    "488": {
        "managerName": "Cobolt0601NewLaserManager",
        "simulate": "always",
        "managerProperties": {"ports": ["COM4"]},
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

**One name for the same thing.**  Format 1 named the same setting
differently on different devices. Format 2 uses one name, camelCase, with
the unit in the name where there is one:

- which device: ``index`` (its place in the driver's list), ``serial``,
  ``host``, ``port`` / ``ports``, ``baudrate``;
- a camera's own settings block: ``cameraSettings``;
- units: ``...Um``, ``...Ms``, ``...S``, ``...Volt``, ``countsPer...``.

Kept on purpose: ``conversionFactor`` (the same name on every analog stage,
read by the scan code) and the time tagger's settings (one block shared
with the lifetime pipeline and the tutorial scripts).

The renames, per manager:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Manager
     - Format 1 → format 2
   * - ``APDManager``
     - ``mock_photon_count_max`` → ``mockPhotonCountMax``, ``mock_photon_count_mean`` → ``mockPhotonCountMean``, ``mock_random_seed`` → ``mockRandomSeed``
   * - ``AVManager``
     - ``cameraListIndex`` → ``index``, ``avcam`` → ``cameraSettings``
   * - ``BSC203StageManager``
     - ``home`` → ``homeOnInit``
   * - ``Cobolt0601LaserManager``
     - ``digitalPorts`` → ``ports``
   * - ``Cobolt0601NewLaserManager``
     - ``digitalPorts`` → ``ports``
   * - ``CoboltLaserManager``
     - ``digitalPorts`` → ``ports``
   * - ``CoolLEDLaserManager``
     - ``channel_index`` → ``channel``
   * - ``ESP32LEDLaserManager``
     - ``channel_index`` → ``channel``
   * - ``ESP32LEDMatrixManager``
     - ``n_leds`` → ``nLeds``
   * - ``ESP32Manager``
     - ``serialport`` → ``port``
   * - ``ESP32StageManager``
     - ``PHYS_FACTOR`` → ``physFactor``, ``SPEED`` → ``speed``
   * - ``GRBLManager``
     - ``is_home`` → ``homeOnInit``
   * - ``GRBLStageManager``
     - ``PHYS_TO_GRBL_FAC`` → ``physToGrblFactor``, ``PHYS_TO_GRBL_FAC_Z`` → ``physToGrblFactorZ``
   * - ``HamamatsuManager``
     - ``cameraListIndex`` → ``index``, ``cameraSerialNumber`` → ``serial``, ``hamamatsu`` → ``cameraSettings``
   * - ``HamamatsuSLMusbManager``
     - ``dll_base_directory`` → ``dllBaseDirectory``
   * - ``KDC101PositionerManager``
     - ``posConvFac`` → ``countsPerUnit``, ``velConvFac`` → ``velocityCountsPerUnit``, ``accConvFac`` → ``accelerationCountsPerUnit``, ``unit`` → ``positionUnit``
   * - ``KinesisRotatorManager``
     - ``snr`` → ``serial``, ``unitsPerDegree`` → ``countsPerDeg``
   * - ``KinesisStageManager``
     - ``snr`` → ``serial``, ``unitsPerUm`` → ``driverUnitsPerPositionUnit``
   * - ``LantzLaserManager``
     - ``digitalPorts`` → ``ports``
   * - ``PIStageManager``
     - ``runtime_timeout_ms`` → ``runtimeTimeoutMs``, ``usb_description`` → ``usbDescription``
   * - ``PMTManager``
     - ``mock_random_seed`` → ``mockRandomSeed``, ``mock_voltage_max`` → ``mockVoltageMax``, ``mock_voltage_mean`` → ``mockVoltageMean``, ``mock_voltage_min`` → ``mockVoltageMin``, ``mock_voltage_noise_std`` → ``mockVoltageNoiseStd``, ``offset_v`` → ``offsetV``
   * - ``PhotometricsManager``
     - ``cameraListIndex`` → ``index``, ``Photometrics`` → ``cameraSettings``
   * - ``PiCamManager``
     - ``cameraHost`` → ``host``, ``picam`` → ``cameraSettings``
   * - ``PiezoconceptZManager2``
     - ``range_um`` → ``rangeUm``
   * - ``PulseStreamerManager``
     - ``ipAddress`` → ``host``
   * - ``PyMicroscopeLaserManager``
     - ``digitalPorts`` → ``port``
   * - ``SQUIDManager``
     - ``serialport`` → ``port``
   * - ``SerialDacZManager``
     - ``clamp_voltage`` → ``clampVoltage``, ``command_timeout`` → ``commandTimeoutS``, ``dac_command`` → ``dacCommand``, ``initial_position`` → ``initialPosition``, ``max_voltage`` → ``maxVolt``, ``min_voltage`` → ``minVolt``, ``offset_voltage`` → ``offsetVolt``, ``safe_voltage_on_close`` → ``safeVoltOnClose``, ``volts_per_um`` → ``voltsPerUm``, ``timeout`` → ``timeoutS``
   * - ``SmarACTPositionerManager``
     - ``axis_lookup_table`` → ``axisLookupTable``, ``holdTime`` → ``holdTimeMs``
   * - ``StandaRotatorManager``
     - ``motorListIndex`` → ``index``
   * - ``TISManager``
     - ``cameraListIndex`` → ``index``, ``tis`` → ``cameraSettings``
   * - ``TeensyPulseManager``
     - ``baud`` → ``baudrate``
   * - ``ThorCamTSIManager``
     - ``cameraSerial`` → ``serial``, ``defaults`` → ``cameraSettings``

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
