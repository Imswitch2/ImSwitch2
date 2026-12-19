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
     - AV, Photometrics, TIS, PiCam, Hamamatsu (``"mock"`` exactly: ``mockSensorSizePx: [2048, 2048]``)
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
- units in the name: ``...Um``, ``...Ms`` or ``...S``, ``...Hz``, ``...Volt``,
  ``...Deg``, ``countsPer...``, rates as ``...UmPerUs``;
- a travel range: ``rangeUm: [min, max]``;
- booleans and numbers as JSON booleans and numbers, never as text;
- a setting that is not the manager's (a detector's display orientation, a
  flip mirror's serial number) at the top level of the entry, beside
  ``managerName``, not in ``managerProperties``.

Kept on purpose: ``conversionFactor`` (the same name on every analog stage,
read by the scan code) and the time tagger's settings (one block shared
with the lifetime pipeline and the tutorial scripts). Scale factors of
stages with their own driver units (``countsPerUnit``, ``physFactor``,
``physToGrblFactor``, ``driverUnitsPerPositionUnit``) keep their names:
they convert to different units and are not one setting.

The upgrade also removes settings nothing reads (listed below), so a file
says only what the program uses.

Every device of a section:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Section
     - Format 1 → format 2
   * - ``detectors``
     - ``managerProperties.displayRotation`` → top-level ``displayRotation``

       ``managerProperties.displayFlipX`` → top-level ``displayFlipX``

       ``managerProperties.displayFlipY`` → top-level ``displayFlipY``

       top-level ``displayRotation``: a number written as text is written as the number

       top-level ``displayFlipX``: ``"true"``/``"false"`` written as a boolean

       top-level ``displayFlipY``: ``"true"``/``"false"`` written as a boolean

       The nested ``displayTransform: {rotation, flipX, flipY}`` spelling of the detector display orientation, as the three top-level keys.
   * - ``flipMirrors``
     - ``managerProperties.serial_number`` → top-level ``serial_number``

       ``managerProperties.initial_state`` → top-level ``initial_state``

       ``managerProperties.state_names`` → top-level ``state_names``

       ``managerProperties.invert`` → top-level ``invert``

       top-level ``serial_number`` → ``serial``

       top-level ``initial_state`` → ``initialState``

       top-level ``state_names`` → ``stateNames``

       top-level ``invert``: ``"true"``/``"false"`` written as a boolean

       top-level ``initialState``: a number written as text is written as the number

Per manager:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Manager
     - Format 1 → format 2
   * - ``APDManager``
     - ``mock_photon_count_max`` → ``mockPhotonCountMax``, ``mock_photon_count_mean`` → ``mockPhotonCountMean``, ``mock_random_seed`` → ``mockRandomSeed``
   * - ``AVManager``
     - ``cameraListIndex`` → ``index``, ``avcam`` → ``cameraSettings``, ``mockSensorSize`` → ``mockSensorSizePx``
   * - ``BSC203StageManager``
     - ``home`` → ``homeOnInit``, ``travelRangeUm`` → ``rangeUm``, ``rangeUm``: a single number x is written as [0, x]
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
     - ``cameraListIndex`` → ``index``

       ``cameraSerialNumber`` → ``serial``

       ``hamamatsu`` → ``cameraSettings``

       Format 1 wrote ``index: "mock"`` / ``"mock-512"`` to simulate a Hamamatsu camera; the upgrade turned that into ``simulate: "always"`` and this removes the sentinel value. The mock sensor was 2048 x 2048 for exactly ``"mock"`` (any case) and sized from ``cameraSettings`` for any other ``"mock..."`` value: the first becomes an explicit ``mockSensorSizePx``, the second needs nothing. Only when the device is simulated ``"always"`` (otherwise the value was a plain, wrong index).
   * - ``HamamatsuSLMusbManager``
     - ``dll_base_directory`` → ``dllBaseDirectory``
   * - ``JenaPiezoZManager``
     - ``posRangeUm`` → ``rangeUm``, ``rangeUm``: a single number x is written as [0, x]
   * - ``KDC101PositionerManager``
     - ``posConvFac`` → ``countsPerUnit``

       ``velConvFac`` → ``velocityCountsPerUnit``

       ``accConvFac`` → ``accelerationCountsPerUnit``

       ``unit`` → ``positionUnit``
   * - ``KinesisRotatorManager``
     - ``snr`` → ``serial``, ``unitsPerDegree`` → ``countsPerDeg``
   * - ``KinesisStageManager``
     - ``snr`` → ``serial``, ``unitsPerUm`` → ``driverUnitsPerPositionUnit``
   * - ``LantzLaserManager``
     - ``digitalPorts`` → ``ports``
   * - ``MockPositionerManager``
     - ``vel_max`` → ``maxVelocityUmPerUs``, ``acc_max`` → ``maxAccelerationUmPerUs2``, ``jerk_max`` → ``maxJerkUmPerUs3``
   * - ``NidaqPositionerManager``
     - ``vel_max`` → ``maxVelocityUmPerUs``, ``acc_max`` → ``maxAccelerationUmPerUs2``, ``jerk_max`` → ``maxJerkUmPerUs3``
   * - ``PIStageManager``
     - ``runtime_timeout_ms`` → ``runtimeTimeoutMs``, ``usb_description`` → ``usbDescription``
   * - ``PMTManager``
     - ``mock_random_seed`` → ``mockRandomSeed``

       ``mock_voltage_max`` → ``mockVoltageMax``

       ``mock_voltage_mean`` → ``mockVoltageMean``

       ``mock_voltage_min`` → ``mockVoltageMin``

       ``mock_voltage_noise_std`` → ``mockVoltageNoiseStd``

       ``offset_v`` → ``offsetV``
   * - ``PhotometricsManager``
     - ``cameraListIndex`` → ``index``, ``Photometrics`` → ``cameraSettings``
   * - ``PiCamManager``
     - ``cameraHost`` → ``host``, ``cameraPort`` → ``port``, ``picam`` → ``cameraSettings``
   * - ``PiezoconceptZManager2``
     - ``range_um`` → ``rangeUm``, ``rangeUm``: a single number x is written as [0, x]
   * - ``PulseStreamerManager``
     - ``ipAddress`` → ``host``
   * - ``PyMicroscopeLaserManager``
     - ``digitalPorts`` → ``port``
   * - ``RS232Manager``
     - ``send_termination`` → ``sendTermination``

       ``recv_termination`` → ``receiveTermination``

       ``rtscts`` removed (nothing read it)

       ``dsrdtr`` removed (nothing read it)

       ``xonxoff`` removed (nothing read it)

       ``bytesize`` removed (nothing read it)
   * - ``SQUIDManager``
     - ``serialport`` → ``port``
   * - ``SerialDacZManager``
     - ``clamp_voltage`` → ``clampVoltage``

       ``command_timeout`` → ``commandTimeoutS``

       ``dac_command`` → ``dacCommand``

       ``initial_position`` → ``initialPosition``

       ``max_voltage`` → ``maxVolt``

       ``min_voltage`` → ``minVolt``

       ``offset_voltage`` → ``offsetVolt``

       ``safe_voltage_on_close`` → ``safeVoltOnClose``

       ``volts_per_um`` → ``voltsPerUm``

       ``timeout`` → ``timeoutS``
   * - ``SmarACTPositionerManager``
     - ``axis_lookup_table`` → ``axisLookupTable``, ``holdTime`` → ``holdTimeMs``
   * - ``StandaRotatorManager``
     - ``motorListIndex`` → ``index``
   * - ``StepBoardPositionerManager``
     - ``vel_max`` → ``maxVelocityUmPerUs``, ``acc_max`` → ``maxAccelerationUmPerUs2``, ``jerk_max`` → ``maxJerkUmPerUs3``
   * - ``StepProtocolScanEngine``
     - ``simulatedBoard.gridNs`` → ``simulatedBoard.timingGridNs``, ``simulatedBoard.ttlLines`` → ``simulatedBoard.digitalLineCount``, ``simulatedBoard.clockPpm`` → ``simulatedBoard.clockAccuracyPpm``
   * - ``TISManager``
     - ``cameraListIndex`` → ``index``, ``tis`` → ``cameraSettings``
   * - ``TeensyPulseManager``
     - ``baud`` → ``baudrate``
   * - ``ThorCamTSIManager``
     - ``cameraSerial`` → ``serial``

       ``defaults`` → ``cameraSettings``

       ``cameraSettings.exposure_us`` → ``cameraSettings.exposureUs``

       ``cameraSettings.operation_mode`` → ``cameraSettings.operationMode``

       ``cameraSettings.trigger_polarity`` → ``cameraSettings.triggerPolarity``

       ``cameraSettings.frame_rate`` → ``cameraSettings.frameRateHz``
   * - ``TriggerScopePositionerManager``
     - ``vel_max`` → ``maxVelocityUmPerUs``, ``acc_max`` → ``maxAccelerationUmPerUs2``, ``jerk_max`` → ``maxJerkUmPerUs3``

The file itself: a top-level ``"__comment__"`` (shown nowhere) becomes
``"// description"``, which the setup picker shows.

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
