*****************************
SetupInfo Configuration Guide
*****************************

This page is a **quick reference** for the top-level sections and common
fields in ImSwitch2 hardware configuration JSON files.  For comprehensive
per-manager documentation (``managerName`` + ``managerProperties``), see
the device-specific pages: :doc:`devices/detectors`, :doc:`devices/lasers`,
:doc:`devices/positioners`, :doc:`devices/rotators`.

For a gentle introduction to the config system, see
:doc:`imcontrol-setups`.


Configuration file location
===========================

Setup files live in the ``imcontrol_setups`` directory inside your user
config directory:

* **Windows**: ``%USERPROFILE%\Documents\ImSwitchConfig\imcontrol_setups\``
* **macOS / Linux**: ``~/ImSwitchConfig/imcontrol_setups/``

The directory is created automatically on first launch and pre-populated
with example configurations.


Configuration structure overview
================================

Hardware configs are JSON files deserialized into a
:class:`ViewSetupInfo`
Python object.  Each device category (detectors, lasers, positioners, etc.)
is a JSON object mapping **unique device names** to device-info objects.

Example skeleton:

.. code-block:: json

   {
       "detectors": {
           "Camera": { /* DetectorInfo fields */ }
       },
       "lasers": {
           "Laser405": { /* LaserInfo fields */ },
           "Laser488": { /* LaserInfo fields */ }
       },
       "positioners": {
           "Stage": { /* PositionerInfo fields */ }
       },
       "scan": { /* ScanInfo fields */ },
       "focusLock": { /* FocusLockInfo fields */ },
       "tiling": { /* TilingInfo fields */ },
       "etSTED": { /* EtSTEDInfo fields */ },
       "nidaq": { /* NidaqInfo fields */ },
       "availableWidgets": [
           "Settings", "View", "Recording", "Image", "Laser"
       ]
   }

Every section is optional and depends on what hardware you have.  A
microscope setup lists its panels in ``availableWidgets`` (a list, ``true``
for all widgets, or ``false`` for none); left out, it defaults to an empty
list and ImControl loads no panels, which is what the processing-only
ImProcess presets rely on.


Top-level sections
==================

detectors
---------

Map of detector (camera) names to :class:`DetectorInfo` objects.

Each detector takes:

* ``managerName`` (required): Manager class (e.g., ``"HamamatsuManager"``, ``"AVManager"``)
* ``managerProperties``: Manager-specific parameters (see :doc:`devices/detectors`); empty when omitted
* ``analogChannel`` / ``digitalLine``: NI-DAQ channels if applicable (default ``null``)
* ``ttlActiveLevel`` (``"high"`` or ``"low"``, default ``"high"``): the
  level of the ``digitalLine`` that means *on*. ``"low"`` is for an inverted
  input; a scan, the Laser panel's on/off and cleanup all drive it low for on.
* ``preparation`` (optional): the time, from the request of the device's state
  until it is ready (a shutter fully open, a laser at its set level), that a
  scan program waits for after a trigger wait: ``"notRequired"``,
  ``{"durationS": <seconds>}`` or ``"unknown"`` (a program that needs it is
  refused). Absent is not zero; see :doc:`devices/scan_engines`.
* ``transient`` / ``connectOnStartup``: a device plugged in only when needed. ``transient: true`` leaves it absent at startup (not an error, no mock) until connected from **Hardware → Hardware status** or a script; ``connectOnStartup: true`` still tries at startup, a failure leaving it absent with the error shown. Default ``false`` for both.
* ``forAcquisition``: ``true`` if used for live imaging (default ``false``)
* ``forFocusLock``: ``true`` if used for focus lock (default ``false``)
* ``displayRotation`` / ``displayFlipX`` / ``displayFlipY``: the orientation of
  the live image, a property of every detector, not of its manager: rotation
  clockwise in degrees (``0``, ``90``, ``180``, ``270``; default ``null`` = 0),
  then a mirror left-right and top-bottom (default ``null`` = no). Display
  only; recorded frames are as the camera delivers them. Format 1 kept them
  in ``managerProperties`` (also as strings, or as a nested
  ``displayTransform: {rotation, flipX, flipY}``); the upgrade moves them.
* ``colormap``: the colormap the detector's live image starts with in the viewer
  (default ``null``, which is ``grayclip``: gray, saturated pixels red). One of
  ``grayclip``, ``gray``, ``red``, ``green``, ``blue``, ``cyan``, ``magenta``,
  ``yellow``, ``hot``, ``hotcyan``, ``hotmagenta``, ``viridis``, ``magma``,
  ``bipolarblack``, ``bipolarwhite``, or another napari colormap name.
  An unknown name is logged and ``grayclip`` used. It applies to every detector
  type, is set in the config editor's detector form, and is only the initial
  colormap: a colormap changed in the viewer is kept. The detector's *name* no
  longer picks a colormap.

**Example** (mock camera):

.. code-block:: json

   "detectors": {
       "Camera": {
           "analogChannel": null,
           "digitalLine": null,
           "managerName": "AVManager",
           "simulate": "always",
           "managerProperties": {
               "cameraSettings": {
                   "exposure": 100,
                   "gain": 1
               }
           },
           "forAcquisition": true,
           "forFocusLock": false
       }
   }

**See also**: :class:`DetectorInfo`,
:doc:`devices/detectors`


lasers
------

Map of laser names to :class:`LaserInfo` objects.

Each laser requires (these have no default):

* ``managerName``: Manager class (e.g., ``"Cobolt0601LaserManager"``)
* ``wavelength``: Wavelength in nanometers (e.g., ``405``)
* ``valueRangeMin`` / ``valueRangeMax``: Power/intensity range

Optional:

* ``managerProperties``: Manager-specific parameters (see :doc:`devices/lasers`); empty when omitted.
  For ``NidaqLaserManager`` and ``AAAOTFLaserManager`` this includes the power
  calibration: ``calibrationId`` (a calibration in the global store
  ``ImSwitchConfig/calibrations``, or ``"raw"``) takes precedence over
  ``calibCsvPath`` (a file, used as it is); see *Power calibrations* in
  :doc:`devices/lasers`
* ``analogChannel`` / ``digitalLine``: NI-DAQ channels if applicable (default ``null``)
* ``ttlActiveLevel`` (``"high"`` or ``"low"``, default ``"high"``): the
  level of the ``digitalLine`` that means *on*. ``"low"`` is for an inverted
  input; a scan, the Laser panel's on/off and cleanup all drive it low for on.
* ``preparation`` (optional): the time, from the request of the device's state
  until it is ready (a shutter fully open, a laser at its set level), that a
  scan program waits for after a trigger wait: ``"notRequired"``,
  ``{"durationS": <seconds>}`` or ``"unknown"`` (a program that needs it is
  refused). Absent is not zero; see :doc:`devices/scan_engines`.
* ``transient`` / ``connectOnStartup``: a device plugged in only when needed. ``transient: true`` leaves it absent at startup (not an error, no mock) until connected from **Hardware → Hardware status** or a script; ``connectOnStartup: true`` still tries at startup, a failure leaving it absent with the error shown. Default ``false`` for both.
* ``valueRangeStep`` (default ``1.0``): step of the power control in the
  **Laser** panel
* ``freqRangeMin`` / ``freqRangeMax`` / ``freqRangeInit`` (default ``0``):
  frequency-modulation range and start value; read only by managers whose
  laser supports modulation
* ``powerDevice``: name of another laser entry that sets this one's emission
  power, when gate and power are separate hardware (see below)

**Split gate and power devices**

Some beam paths spread one physical laser line across two entries: one owns
the digital line a scan gates (often a bare placeholder with no power of its
own), while an attenuator such as an AOTF channel sets the power over a serial
link.  Naming the partner in ``powerDevice`` lets a scan switch the power
device on for the duration of the scan, instead of the laser emitting only
when the user happens to have enabled it by hand:

.. code-block:: json

   "lasers": {
       "561": {
           "analogChannel": null,
           "digitalLine": "Dev1/port0/line1",
           "managerName": "NidaqLaserManager",
           "managerProperties": {},
           "valueRangeMin": 0,
           "valueRangeMax": 1,
           "wavelength": 561,
           "powerDevice": "561AOTF"
       },
       "561AOTF": {
           "analogChannel": null,
           "digitalLine": null,
           "managerName": "AAAOTFLaserManager",
           "managerProperties": {"rs232device": "aaaotf", "channel": 1},
           "valueRangeMin": 0,
           "valueRangeMax": 1023,
           "wavelength": 561
       }
   }

(The gate/AOTF pairing above is the layout shipped in
``example_sted.json``; ``powerDevice`` is what links the two.)

Leave it ``null`` (the default) when one entry owns both gate and power — an
AOM with its own analog channel and digital line, for instance.

**Example** (Cobolt laser on COM11):

.. code-block:: json

   "lasers": {
       "Cobolt405nm": {
           "analogChannel": null,
           "digitalLine": 3,
           "managerName": "Cobolt0601LaserManager",
           "managerProperties": {
               "ports": ["COM11"]
           },
           "valueRangeMin": 0,
           "valueRangeMax": 200,
           "wavelength": 405
       }
   }

**See also**: :class:`LaserInfo`,
:doc:`devices/lasers`


positioners
-----------

Map of positioner (stage) names to :class:`PositionerInfo` objects.

Each positioner requires:

* ``managerName``: Manager class (e.g., ``"PiezoconceptZManager"``)
* ``axes``: List of axis names (e.g., ``["X", "Y"]`` or ``["Z"]``)
* ``forPositioning`` / ``forScanning`` (default ``false``): ``true`` if used
  for manual positioning / for scanning.  At least one of the two must be
  ``true``, or ImControl fails to start.

Optional:

* ``managerProperties``: Manager-specific parameters (see :doc:`devices/positioners`); empty when omitted
* ``analogChannel`` / ``digitalLine``: NI-DAQ channels if applicable (default ``null``)
* ``transient`` / ``connectOnStartup``: a device plugged in only when needed. ``transient: true`` leaves it absent at startup (not an error, no mock) until connected from **Hardware → Hardware status** or a script; ``connectOnStartup: true`` still tries at startup, a failure leaving it absent with the error shown. Default ``false`` for both.
* ``resetOnClose`` (default ``false``): set it to ``true`` to have this
  positioner moved to ``0`` on every axis when ImSwitch2 closes with the
  **Positioner** panel loaded.  Otherwise a stage stays where it is on exit.
* ``isPositiveDirection`` (default ``true``): the positioner's direction
  sign.  Scans record it in their metadata so the data can be oriented.
* ``joystick`` (default ``false``): the positioner has a joystick; the
  **Positioner** panel shows a joystick checkbox for it.
* ``liveUpdate`` (default ``false``): the **Positioner** panel polls the
  hardware position continuously.
* ``hide`` (default ``false``): leave this positioner out of the
  **Positioner** panel.
* ``shortcutModifier`` (optional): default keyboard-jog group for this
  positioner — ``"ctrl"`` (``Ctrl+`` arrows / ``Ctrl+Y`` / ``Ctrl+A``) or
  ``"ctrl-shift"`` (``Ctrl+Shift+`` equivalents). Omit to claim the ``Ctrl+`` set
  on a first-come basis per axis. This only sets the *defaults*; individual jog
  actions (``positioner.<name>.<axis>.plus`` / ``.minus``) can be rebound to any
  key via the ``shortcuts`` section below.
* ``physicalActuator`` (optional str): identity of the physical device this
  positioner drives. Two positioners with the same non-null value are declared
  to be *one piece of hardware reached two ways* — the STED example addresses a
  single piezo as the analog ``ND-PiezoZ`` and as the serial ``PiezoZ``. The
  focus lock uses this to decide whether a scan conflicts with it; see
  :ref:`focuslock-scan-arbitration`. The identifier is arbitrary, only equality
  between positioners matters, and giving two same-axis positioners *different*
  ids is how you declare that they really are independent stages.

**Example** (mock XY stage):

.. code-block:: json

   "positioners": {
       "Mock XY Stage": {
           "analogChannel": null,
           "digitalLine": null,
           "managerName": "KinesisStageManager",
           "managerProperties": {
               "snr": "MOCK_MLS203",
               "homeOnInit": false
           },
           "axes": ["X", "Y"],
           "forPositioning": true,
           "forScanning": false
       }
   }

**See also**: :class:`PositionerInfo`,
:doc:`devices/positioners`


rotators
--------

Optional map of rotator mount names to :class:`RotatorInfo` objects, for
motorized rotation mounts (Standa, Thorlabs Kinesis and Thorlabs Elliptec
managers).  Required by the ``Rotator`` and ``RotationScan`` panels.

**Example** (a Standa mount, the ``HWP`` entry of ``example_sted.json``):

.. code-block:: json

   "rotators": {
       "HWP": {
           "managerName": "StandaRotatorManager",
           "managerProperties": {
               "index": 0,
               "ximcLibLocation": "T:\\RedSTED\\Standa\\Standa\\ximc-2.13.6\\ximc",
               "stepsPerTurn": 200,
               "microstepsPerStep": 255
           }
       }
   }

All four ``StandaRotatorManager`` properties are required.
Optional top-level per-rotator fields ``namedPositions`` (stable IDs mapped
to ``{label, angleDeg}``) and ``positionToleranceDeg`` (default 0.1) support
calibrated optical states.

**See also**: :doc:`devices/rotators`


shortcuts
---------

Optional map overriding keyboard-shortcut bindings by **action ID**. Every
shortcut-able action has a stable ID (e.g. ``recording.toggleRecord``,
``view.toggleLiveView``, ``settings.nextDetector``, ``app.saveWidgetStates``,
``positioner.<name>.<axis>.plus``). Without this section, code defaults apply
(see :doc:`working-in-imswitch2`).

Each entry maps an action ID to:

* a **string** — a single key sequence (e.g. ``"Ctrl+Shift+R"``),
* a **list of strings** — multiple sequences that all trigger the action, or
* ``null`` — explicitly **disable** the action's binding.

Effective binding order is ``code defaults < setup config shortcuts``. Unknown
action IDs and invalid key sequences are logged and ignored; if two actions
resolve to the same key, the conflict is reported and the lower-priority one is
disabled (Qt's native "ambiguous shortcut" behaviour is never triggered). Bindings
can also be edited interactively via *Shortcuts → Configure Shortcuts…*, which
writes back to this section.

Mode-switch shortcuts are stored per-mode (in the Setup Modes data), **not** here.

**Example**:

.. code-block:: json

   "shortcuts": {
       "recording.toggleRecord": "Ctrl+Shift+R",
       "view.toggleLiveView": ["Ctrl+L", "F5"],
       "positioner.MotorizedStage.X.plus": "Alt+Right",
       "image.updateLevels": null
   }


.. _setupinfo-scan:

scan
----

Optional :class:`ScanInfo` object.
Required if you want to use the ``Scan`` widget.

Key fields:

* ``scanWidgetType``: Real scan backend/widget — one of ``"Base"``,
  ``"Advanced"``, ``"Expert"`` or ``"TriggerScope"`` (the retired
  ``"PointScan"`` and ``"MoNaLISA"`` stop the setup with a message naming the
  replacement). ``"Expert"`` edits scan programs and compiles them on the scan
  engine (:doc:`expert-scanning`); it uses no signal designers, so
  ``scanDesigner`` and ``TTLCycleDesigner`` can be ``null``.
  ``"TriggerScope"`` runs scans on the TriggerScope board (see `triggerScope`_)
  from the ``TriggerScope*`` panels; there is no ``Scan`` panel for it.
* ``cloak``: Optional simplified frontend over that backend. ``"SimplePointScan"``
  and ``"SimpleMoNaLISA"`` are registered for ``"Advanced"``. SimplePointScan has
  overview and acquisition scan modes; SimpleMoNaLISA keeps one acquisition scan
  plan and adds a non-scan Live screening workflow.
  Old setups that used ``scanWidgetType: "SimplePointScan"`` are still accepted
  while they migrate.
* ``scanDesigner``: Scan trajectory class (e.g., ``"GalvoScanDesigner"``)
* ``scanDesignerParams``: Parameters for the scan designer.
  ``BetaScanDesigner`` reads ``return_time`` (seconds between lines) and
  ``move_time`` / ``settle_time`` (seconds, the fast-axis ramp and rest
  inside each pixel dwell). They are properties of the stage, so declare
  them: without them the designer uses 2 ms each -- the MoNaLISA stage's
  values -- and logs a warning. A dwell not longer than
  ``move_time + settle_time`` is refused. The scan panels also read
  ``phase_delay`` (µs; the galvo's response lag, a time that holds for every
  pixel size and dwell -- 0 until measured, see
  :ref:`measuring the lag <scan-phase-delay-calibration>`; the value saved with a scan panel
  takes precedence) and ``dwell_ms``, the dwell they
  open with when their own default does not suit the rig (the Advanced panel
  opens at 0.02 ms, made for galvos; a stepped stage needs more).
  ``d3step_delay`` (µs) still counts: the pause before every slice of a 3-D
  galvo scan is the longest of it, a per-scan ``d3step_delay`` and the slice
  positioners' ``settleTimeS`` (in their ``managerProperties``, seconds) --
  declare it there -- and a 2-D scan starts after a ``d3step_delay``, as it
  did before the panel's D3 field went. A stepped fast axis plays no such
  pause; the timing note says so.
* ``TTLCycleDesigner``: TTL signal generator class (e.g., ``"BetaTTLCycleDesigner"``, ``"AdvancedScanTTLCycleDesigner"``)
* ``TTLCycleDesignerParams``: Parameters merged into the TTL designer's
  input; the shipped setups leave it ``{}``
* ``sampleRate``: The waveform sample rate in Hz: the analog and digital
  waveforms are built and played at it, and it is the Expert panel's timing
  grid. Every dwell is a whole number of its samples; the pixel rate is
  ``sampleRate`` divided by the samples per pixel. ``100000`` is what every
  setup ran at. The analog output is clocked from the board's 100 MHz
  timebase divided down at every rate, 100 kHz included, so its first sample
  comes a fixed time after the scan's start, which the detectors' timer
  starts on too; the digital output follows its clock. Each task is checked as the driver configured it: the rate
  must be within what the driver reports for that task and its channels
  (four analog outputs update slower than one), the rate the driver
  configured is read back and a mismatch refuses the scan, and a check the
  driver does not answer refuses it too. It must divide
  ``nidaq.detectionRateHz`` exactly. A 1 µs pixel on a PCIe-6363 is
  ``1000000``.
* ``maxScanTimeMin``: Optional scan-duration guard in minutes; ``null``,
  ``0`` or omission disables it.  ``GalvoScanDesigner`` also refuses scans
  above 10 million spatial positions.
* ``lineClockLine``: NI-DAQ port line for line clock output (integer or ``"Dev1/port0/line{N}"`` string; ``null`` if not used)
* ``frameStartClockLine`` / ``frameEndClockLine``: Frame clock outputs (same format as ``lineClockLine``)
* ``engine``: the scan engine the ``Scan`` panel runs on, a name from
  `scanEngines`_; omitted, the NI-DAQ. The Advanced and SimplePointScan panels
  build sampled waveforms and need a streaming engine; a name the setup does
  not have stops the setup from loading.
* ``defaultScan``: a saved scan (a file the Scan panel's **Save** writes) the
  Scan panel opens with when it has no scan of its own saved for this setup:
  a file name in the user's ``imcontrol_scans`` folder (then the shipped
  one), or a path; omitted, the panel's own defaults. A scan saved for the
  setup wins over it. The etSTED demo opens on ``etsted_demo_overview.json``.
* ``simplePointScan``: Optional options for the ``SimplePointScan`` panel; every key is optional:

  * ``objectiveNA``: sets the pixel slider's finest end to the confocal Nyquist pixel, shortest selected wavelength / (8 · NA);
  * ``nyquistPixelSizeUm``: sets that end directly; STED setups need this;
  * ``overviewAxes``: the two positioners the overview scans (default: the first two scanning positioners);
  * ``overviewFieldUm``: the overview's size (both axes) until the panel's **Size** slider changes it (default 60 µm; a point detector has no field of view of its own, so this is a choice). It is kept within what the scanners reach;
  * ``overviewMinFieldUm``: the smallest size the slider offers (default 2 µm); the largest is what the scanners reach;
  * ``overviewMinPixels`` / ``overviewMaxPixels``: the overview's pixel-count range (default 64 / 512);
  * ``overviewFrameTimeS``: the overview's frame-time target (default 1 s);
  * ``minSamplesPerPixel``: the shortest dwell in samples (default 2);
  * ``maxDwellMs``: the dwell slider's longest value (default 10 ms).

  Other scan panels ignore the ``simplePointScan`` block.

* ``simpleMoNaLISA``: Setup facts and profile definitions for the
  ``SimpleMoNaLISA`` cloak. FOV has an explicit source: ``fovSource`` is
  ``"detector"`` (default) or ``"manual"``; detector mode derives FOV from the
  active profile camera ROI while ``fovUm`` remains the persisted fallback.

  Camera readout timing is inherited rather than continuously automatic.
  ``defaultCameraReadoutTimeMs`` is the setup default and a profile may define
  ``cameraReadoutTimeMs`` to override it. The active camera's reported Readout
  time is diagnostic only: the Simple panel compares the effective profile
  timing against ``detector readout + cameraReadoutSafetyMarginMs`` (default
  0.1 ms). Differences smaller than ``cameraReadoutToleranceMs`` (default
  0.1 ms) are ignored; a safe value is only flagged as slower than needed when
  it exceeds the recommendation by more than
  ``cameraReadoutUnoptimizedThresholdMs`` (default 0.3 ms). **Auto** explicitly
  writes the current safe recommendation into the active profile; it is not a
  persistent automatic mode. Older ``cameraReadoutTimeMs`` setup values are
  accepted as compatibility fallbacks for ``defaultCameraReadoutTimeMs``.
  **Setup…** edits these defaults/margins and saves them into the active setup
  file. Inter-pulse delay is likewise setup-only and is not exposed as a run
  control.
  ``readoutPulseTimeMs`` is also setup-owned: it sets the duration of every
  semantic ``READOUT`` illumination step, is clamped to a minimum of 1 ms, and
  is edited from **Setup…** rather than from the profile or run controls.

  ``laserPower`` says where a scan's laser power comes from: ``"full"`` (the
  default) drives a laser on an analog channel at the top of its range during
  the scan; ``"widget"`` leaves every laser at the power the Laser widget sets
  and only switches it -- as a laser set over its own interface (a Cobolt) is
  anyway. With ``deviceCategorySettings.lasers.powerMode: "separated"`` that
  is the laser's Scan power, written before the scan and replaced by its Live
  power after it (the MoNaLISA demo's setting).

  ``ulensPeriodPolicy`` is ``"fixed"`` or ``"per_profile"``. Fixed setups use
  the setup-level ``ulensPeriodUm``. Per-profile setups require each usable
  profile to define ``ulensPeriodUm``. Modes never redefine the period. Lateral
  scan extent is a separate profile property: ``scanExtentSource: "ulens"``
  keeps the normal one-period acquisition, while ``"manual"`` uses
  ``scanExtentUm`` as the profile default and permits the live scan length to be
  edited (for example for alignment acquisitions).

  ``sliderRanges`` optionally configures the visual slider endpoints without
  restricting exact spin-box entry. Supported keys are ``pixelSizeNm``,
  ``lateralScanLengthUm``, ``zStepNm``, ``zScanLengthUm`` and
  ``stepDurationMs``. They are editable from **Setup…**.

  ``profiles`` is a map of named MoNaLISA profiles and ``defaultProfile`` selects
  the startup one. Each profile contains an ordered ``steps`` list. Every step
  has a required ``role`` (``on``, ``off``, ``readout`` or ``custom``), one or
  more synchronized ``ttlDevices``, ``defaultDurationMs`` and
  ``durationEditable``. For ``readout`` steps the setup-level
  ``readoutPulseTimeMs`` overrides the profile duration fields. Roles may repeat.
  ``modes`` select subsets of those steps
  while keeping profile order; optional ``enabledDevices`` can select only some
  devices inside an enabled step. There is no implicit/legacy profile mapping:
  if ``profiles`` is omitted or empty, SimpleMoNaLISA remains restricted until
  the user creates a profile.

  Profiles can be created, duplicated, edited, renamed and deleted live and are
  persisted into the active setup. Normal run edits (pixel size, manual scan
  length, Z range/step and editable sequence durations) remain transient
  acquisition state. Advanced edits are parsed only against the selected
  profile/mode; incompatible edits return Simple to ``Advanced / custom`` rather
  than silently choosing another profile.

  With ``laserPowerMode: "separated"``, Live screening uses role checkboxes to
  enable profile laser paths at their existing Live powers. **Live** keeps the
  existing camera acquisition running but switches the Readout camera to
  internal trigger, **Stop** darkens only Simple-owned screening lasers, and
  **Acquire** uses external frame trigger plus normal Scan powers before
  restoring the preceding trigger state. Coupled power mode disables this Live
  action.

The widget type and the two designers have to match, because each panel
hands its designers a fixed set of parameters.  The shipped setups use:

* ``"Base"``: ``BetaScanDesigner`` + ``BetaTTLCycleDesigner``
* ``"Advanced"``: normally ``GalvoScanDesigner`` +
  ``AdvancedScanTTLCycleDesigner`` (``galvo_apd_mock_scan_setup.json``); the
  ``SimpleMoNaLISA`` cloak uses the same Advanced frontend/backend with
  ``BetaScanDesigner`` + ``AdvancedScanTTLCycleDesigner``.

**Example** (Base scan, as the old ``example_no_hardware.json`` had it):

.. code-block:: json

   "scan": {
       "scanWidgetType": "Base",
       "scanDesigner": "BetaScanDesigner",
       "scanDesignerParams": {"return_time": 0.01,
                              "move_time": 0.002,
                              "settle_time": 0.002},
       "TTLCycleDesigner": "BetaTTLCycleDesigner",
       "TTLCycleDesignerParams": {},
       "sampleRate": 100000,
       "maxScanTimeMin": 1,
       "lineClockLine": null,
       "frameStartClockLine": null,
       "frameEndClockLine": null
   }

**Example** (Advanced scan with line clock):

.. code-block:: json

   "scan": {
       "scanWidgetType": "Advanced",
       "scanDesigner": "GalvoScanDesigner",
       "scanDesignerParams": {},
       "TTLCycleDesigner": "AdvancedScanTTLCycleDesigner",
       "TTLCycleDesignerParams": {},
       "sampleRate": 100000,
       "lineClockLine": "Dev1/port0/line6",
       "frameStartClockLine": null,
       "frameEndClockLine": null
   }

**Required devices**: At least one positioner with ``forScanning: true``.  For
galvo-based scans, the positioners' ``analogChannel`` fields must reference
valid NI-DAQ analog output channels. Positioners that are *swept smoothly*
by ``GalvoScanDesigner`` must also define realistic ``maxVelocityUmPerUs`` (µm/µs) and
``maxAccelerationUmPerUs2`` (µm/µs²) values in ``managerProperties``; optional
``maxJerkUmPerUs3`` is expressed in µm/µs³. Missing velocity or acceleration
limits stop signal generation with a configuration error rather than producing
an unsafe or degenerate trajectory.

Whether a positioner is swept smoothly or *stepped* is the boolean
``managerProperties.smoothScan``. Smooth (the default for real devices) means
the galvo-like profile on the fast axis: a continuous constant-velocity sweep
with spline turnarounds. Stepped means the device is held at each position
for the dwell time — the right profile for a piezo or stage, which cannot
follow a galvo flyback; stepped devices need no ``maxVelocityUmPerUs``/``maxAccelerationUmPerUs2``. Set
``"smoothScan": false`` on piezo/stage axes (``example_sted.json`` does so
for ``ND-PiezoZ``), which also makes single-axis scans over that device —
e.g. a Z-only axial profile — run as a step-and-dwell staircase. When the
key is absent, devices with ``mock`` in their name are stepped and everything
else is assumed a sweepable galvo.

A scanned positioner's ``minVolt`` / ``maxVolt`` (in ``managerProperties``)
bound its waveform: a scan whose signal would leave that range is refused
before it starts, including TriggerScope firmware scans.  A positioner with
``"returnToCenterAfterScan": true`` is parked at its scan centre when the scan
ends, whether it completed, failed or was aborted, on the axis named by
``returnToCenterAfterScanAxis`` (default: its first axis).

The TTL rows of the scan panel are built from every laser and detector that
has a ``digitalLine``; a device without one gets no TTL row.

**See also**: :class:`ScanInfo`,
:ref:`Signal designers <signal-designers>`, :doc:`advanced-scanning`


nidaq
-----

Optional :class:`NidaqInfo` object.
Controls NI-DAQ card behavior.

Key fields:

* ``timerCounterChannel``: Counter that generates the pulse train the point detectors (APD, PMT) sample on (``nidaq.detectionRateHz``, 1 MHz by default) (e.g. ``"Dev1/ctr2"``; an integer ``N`` means ``"Dev1/ctr{N}"``). Choose a counter no detector's ``ctrInputLine`` uses. Required on any rig with a point detector: without it the detectors have no sample clock and a scan is refused at start with a message naming this setting.
* ``startTrigger``: Start the digital output on the analog output's start
  trigger (``true`` / ``false``). The point detectors and their timer start
  on it whenever the scan has analog output, whatever this says.
* ``simulation``: Select software NI-DAQ/scan simulation (``true`` / ``false``).
  With ``true``, ImSwitch deliberately runs the software scan simulator instead
  of opening NI-DAQmx tasks. With ``false``, ImSwitch expects real NI-DAQ
  hardware. If the ``nidaqmx`` backend is unavailable, Hardware Control still
  starts in a degraded state, but NI-DAQ writes and scans are refused; it does
  **not** silently switch to simulated acquisition. Install the hardware extra
  (``pip install "imswitch2[hardware]"``) to restore real NI-DAQ operation.
* ``detectionRateHz``: Rate of the timer's pulse train the point detectors
  sample on, in Hz; absent, ``1000000`` as it always was. Must be a whole
  multiple of ``scan.sampleRate`` (the detectors bin a whole number of timer
  samples per scan sample); a setup that is not is refused at start, naming
  both numbers. When a scan is armed the timer is read back from the
  driver: its timebase must divide the rate, its frequency must be the rate
  and its first pulse must come within one period of the scan's start. What
  it realized is logged (*Detector timer: … Hz from a … Hz timebase, first
  pulse … s after the scan starts*).

**Example** (simulation mode, no physical DAQ):

.. code-block:: json

   "nidaq": {
       "timerCounterChannel": null,
       "startTrigger": false,
       "simulation": true
   }

**See also**: :class:`NidaqInfo`


rs232devices
------------

Optional map of RS232 connection names to :class:`RS232Info` objects.

Some detector/laser/positioner managers require a corresponding RS232
connection to be referenced in their ``managerProperties``.

``RS232Manager`` reads ``port`` (required) and six optional properties:
``baudrate`` (9600), ``parity`` (``"none"``), ``stopbits`` (1),
``encoding`` (``"ascii"``), ``sendTermination`` and ``receiveTermination``
(both ``"\n"``).  ``port`` takes a plain name (``"COM3"``,
``"/dev/ttyUSB0"``) or a VISA resource (``"ASRL5::INSTR"``).  An invalid
property is an error.  What happens when the port cannot be opened is set by
the entry's ``simulate`` (a sibling of ``managerName``, not a property):
``"onFailure"`` (the default) replaces the connection by a mock port and logs
a warning, so every query returns nothing; ``"always"`` uses the mock without
opening the port; ``"off"`` leaves the connection not connected, every use
refused, until it is reconnected from Hardware status.  Write the
terminations as real line endings (``"\n"`` in JSON); an escaped backslash
(``"\\n"``) is decoded, with a warning asking you to fix the file.

Setup files written before format 2 used ``send_termination`` and
``recv_termination``, and could carry ``bytesize``, ``rtscts``, ``dsrdtr`` and
``xonxoff``; the upgrade renames the first two and drops the others (the
manager never passed them to the port).

**Example** (the ``pczpiezo`` entry of ``example_sted.json``):

.. code-block:: json

   "rs232devices": {
       "pczpiezo": {
           "managerName": "RS232Manager",
           "simulate": "onFailure",
           "managerProperties": {
               "port": "ASRL5::INSTR",
               "encoding": "ascii",
               "receiveTermination": "\n",
               "sendTermination": "\n",
               "baudrate": 115200,
               "parity": "none",
               "stopbits": 1
           }
       }
   }


availableWidgets
----------------

List of widget names to load, ``true`` for all, or ``false`` for none.
Defaults to an empty list, which loads no panels.

Available widget names (case-sensitive):

* Core: ``Settings``, ``View``, ``Recording``, ``Image``
* Viewer tools: ``ViewerTools``, ``LineProfile``
* Hardware control: ``Laser``, ``Positioner``, ``Rotator``, ``RotationScan``,
  ``FlipMirror``, ``BSC203``, ``SLMs``
* Stand integration (need `microscopeStand`_): ``LeicaStand``, ``MotCorr``
  (Leica motorized correction collar)
* Scanning and acquisition: ``Scan``, ``Tiling``,
  ``LightSheetMulticolor``, and the TriggerScope panels
  ``TriggerScopeRaster``, ``TriggerScopePLSR``, ``TriggerScopeGalvoDetection``,
  ``TriggerScopePLSRMulticolor``, ``TriggerScopeScan``, ``TriggerScopeLSXYR``
* Focus: ``FocusLock``, ``Autofocus``
* Event-triggered and smart microscopy: ``EtSTED``, ``EtMonalisa``,
  ``EtSnouty``, ``SetupModes``, ``SetupStatus``
* Analysis tools: ``BeadRec``, ``LiveRecon``, ``AlignAverage``, ``AlignXY``,
  ``AlignmentLine``, ``ULenses``, ``FFT``, ``Lifetime`` (``FLIMHist``, its
  old key, is renamed to it at load)
* Scripting: ``Console``, ``Watcher``

``BFTimelapse`` has no default dock position: it appears only
when `widgetLayout`_ places it. Without a ``widgetLayout`` entry it is
skipped without a message, as is any name not in the list above.

**Example**:

.. code-block:: json

   "availableWidgets": [
       "Settings",
       "View",
       "Recording",
       "Image",
       "Laser",
       "Positioner"
   ]

**See also**: :attr:`ViewSetupInfo.availableWidgets <imswitch.imcontrol.view.guitools.ViewSetupInfo.ViewSetupInfo.availableWidgets>`


widgetLayout
------------

Optional :class:`WidgetLayoutInfo` object.

Overrides the default dock layout (see "Where panels go" in
:doc:`imcontrol-setups`).  Each inner list is a *tab group* (widgets share
one dock row and appear as tabs).  Successive inner lists are stacked
vertically.  A panel still has to be named in ``availableWidgets`` to load.
An enabled panel this layout does not place becomes a tab next to a panel
of its own group if the layout placed one (Timelapse next to
``Recording``, wherever that is), and otherwise takes its default place:
a tab in the left or right column, or the strip under the image.

**Example**:

.. code-block:: json

   "widgetLayout": {
       "right": [
           ["Positioner", "Laser"],
           ["Scan"],
           ["Tiling", "BeadRec"]
       ],
       "left": [
           ["Settings"],
           ["View"],
           ["Recording"]
       ]
   }

**See also**: :class:`WidgetLayoutInfo`


Additional sections
===================

The following sections support specialized hardware or workflows.  Each is
documented below with full field lists and examples:

* `focusLock`_
* `autofocus`_
* `tiling configuration`_
* `etSTED`_
* `microscopeStand`_
* `slms`_ (modern multi-SLM support)
* `flipMirrors`_
* `triggerScope`_
* `teensyPulse`_
* `pulseGenerators`_
* `scanEngines`_
* `timeTagger`_
* `pyroServerInfo`_
* `smartMicroscopyModes`_ (and its two companion sections)
* `processing`_ (ImProcess)
* `rois`_
* `laserPresets`_

**Legacy / deprecated sections**:

* `slm (singular)`_ — removed; no longer read
* `pulseStreamer`_ — no effect; a Pulse Streamer is a `pulseGenerators`_ entry


focusLock
---------

Optional :class:`FocusLockInfo` object.
**Required if you use the FocusLock widget** or want focus-lock functionality.

Key fields:

* ``camera`` (str): Detector name (must match a detector with ``forFocusLock: true``)
* ``positioner`` (str): Positioner name (typically a Z-axis piezo)
* ``positionerAxis`` (str or int, optional): Axis of that positioner the lock
  moves; defaults to ``"Z"`` when the positioner has one, otherwise ``0``
* ``updateFreq`` (int): Focus-estimate update rate in **hertz** (must be positive; rates above 1000 are floored to a 1 ms timer)
* ``frameCropx`` / ``frameCropy`` (int): Starting X/Y position of camera frame crop in pixels
* ``frameCropw`` / ``frameCroph`` (int): Width/height of camera frame crop in pixels
* ``swapImageAxes`` (bool): Swap camera image axes when grabbing frame
* ``piKp`` (float): Default kp (proportional gain) of feedback loop
* ``piKi`` (float): Default ki (integral gain) of feedback loop
* ``reacquireTimeoutS`` (float, default ``1.0``): Settle allowance for the actuator
  after a scan released it. The reacquisition deadline is this **plus** the sample
  window, ``reacquireSamples / updateFreq``, so a slow focus camera cannot make the
  deadline structurally impossible
* ``reacquireTolerancePx`` (float, default ``0.5``): How close the signal must
  return to its pre-scan setpoint before the lock re-engages, in camera pixels
* ``reacquireSamples`` (int, default ``5``): Consecutive estimates averaged
  before deciding the signal has settled; must be at least ``2``

A non-positive ``updateFreq``, a negative ``reacquireTimeoutS`` or a
``reacquireSamples`` below ``2`` stops the setup file from loading.

.. _focuslock-scan-arbitration:

Scan arbitration
^^^^^^^^^^^^^^^^

The focus lock and a hardware Z scan can drive the *same physical actuator*.
The STED example reaches one piezo twice: as the analog scanner ``ND-PiezoZ``
and as the serial positioner ``PiezoZ``. An actively correcting lock will
oppose the intentional Z waveform.

ImSwitch2 therefore suspends focus actuation for the duration of any scan that
can reach the lock's axis, and does not resume the instant the scan ends: it
first waits for the signal to settle *and* to return within
``reacquireTolerancePx`` of the setpoint it was holding. On timeout the lock is
left off and a warning is logged, rather than correcting against a signal that
never came back. The **Pause during scans** checkbox opts out of this.

Whether a scan conflicts is decided automatically:

#. the lock's own positioner is among the scan's positioners, or
#. both positioners declare the same ``physicalActuator``, or
#. a scanned positioner carries the lock's axis.

Rule 3 covers the STED case with no configuration at all. Where two Z
positioners really are separate devices, give them **different**
``physicalActuator`` ids to say so — that suppresses rule 3 and keeps the lock
running through those scans.

Triggered tiling holds each tile until the lock is holding again before firing
the next scan. Without that gate the loop would cancel its own reacquisition:
at ``updateFreq: 10`` a five-sample window needs ~0.5 s, against a default
0.15 s tile settle.

.. note::

   Scan controllers that do not populate ``target_device`` publish no actuator
   list, so the lock treats their scans as conflicting and suspends around each
   one. Among the TriggerScope family only the raster controller publishes;
   pLS-RESOLFT, LSXYR, galvo-detection and multicolor scans therefore always
   suspend the lock. This is safe but pessimistic.

.. warning::

   ``reacquireTolerancePx`` ships with a placeholder default that has not been
   measured on hardware. Its meaningful value depends on your rig's pixel-to-µm
   calibration: too loose re-engages against a defocused sample, too tight
   times out on every tile. Calibrate it before relying on 3D tiling.

**Example**:

.. code-block:: json

   "focusLock": {
       "camera": "FocusLockCamera",
       "positioner": "PiezoZ",
       "updateFreq": 10,
       "frameCropx": 544,
       "frameCropy": 462,
       "frameCropw": 600,
       "frameCroph": 210,
       "swapImageAxes": true,
       "piKp": 25.0,
       "piKi": 0.1
   }

**Required devices**: One detector with ``forFocusLock: true``, one positioner
(typically Z-axis).

**See also**: :class:`FocusLockInfo`


autofocus
---------

Optional :class:`AutofocusInfo` object.
**Required if you use the Autofocus widget** or want autofocus functionality.

Key fields:

* ``camera`` (str): Detector name
* ``positioner`` (str): Positioner name (typically Z-axis)
* ``updateFreq`` (int): Update rate of the autofocus plot, in hertz
* ``settleTimeMs`` (float, default ``150``): Wait after each Z move before the focus metric's frame is taken. The frame is taken through the same fresh-frame handshake as tiling, so a camera slower than this still yields a frame that started exposing after the move
* ``frameCropx`` / ``frameCropy`` (int): Starting X/Y position of frame crop in pixels
* ``frameCropw`` / ``frameCroph`` (int): Width/height of frame crop in pixels

**Example**:

.. code-block:: json

   "autofocus": {
       "camera": "Camera",
       "positioner": "PiezoZ",
       "updateFreq": 100,
       "frameCropx": 0,
       "frameCropy": 0,
       "frameCropw": 512,
       "frameCroph": 512
   }

**Required devices**: One detector, one positioner (typically Z-axis).

**See also**: :class:`AutofocusInfo`


tiling configuration
--------------------

Optional :class:`TilingInfo` object.
**Required if you use the Tiling widget** for spiral tiling scans.

See :doc:`tiling` for what these do in practice.

Devices:

* ``xyPositioner`` (str): Name of the XY positioner (must match a positioner in the setup)
* ``zPositioner`` (str, optional): Reserved compatibility field. The built-in
  Tiling controller and ``TilingWorkflow`` do **not** perform per-tile
  autofocus from this value. Leave it empty unless a site-specific extension
  consumes it; use the scripted Z-stack/multi-well workflows when autofocus is
  required between positions.
* ``camera`` (str, optional): Detector used to build and align the mosaic (empty
  string = first ``forAcquisition`` detector). This is the default, not a fixed
  choice: on a rig with more than one acquisition detector the widget shows an
  **Align on** combo that overrides it for the session. The override is not
  persisted, so this field stays the value every session starts from. Switching
  it discards the current overview because the mosaic geometry comes from that
  detector's pixel size.

Geometry:

* ``defaultTileStepUm`` (float): Default stage step between tile centres in micrometres. Must be smaller than the field of view or the tiles cannot overlap.
* ``defaultTilesX`` (int, default ``3``) and ``defaultTilesY`` (int, default ``3``): Opening grid size. Equal values start the widget with its ``Square`` lock engaged; unequal ones start it unlocked, so a rig that normally surveys a rectangle opens ready for one.
* ``defaultPattern`` (str, default ``"spiral"``): ``"spiral"`` grows outward from the current position and can be stopped early with a filled, centred mosaic; ``"serpentine"`` rasters from the current position in +X and +Y with no move longer than one tile step. Any other value is ignored and the widget opens on ``"spiral"``.
* ``settleTimeMs`` (float, default ``150``): Wait after each stage move before the tile is acquired. The first thing to increase when a mosaic does not line up.
* ``flipTileAxisX`` / ``flipTileAxisY`` (bool, default ``false``): Mirror the mosaic left/right or up/down.
* ``swapTileAxes`` (bool, default ``false``): Exchange the mosaic axes, for a camera mounted at 90° to the stage. Applied **before** the flips. These three enumerate all eight ways a camera can sit relative to the stage.

Acquisition:

* ``mode`` (str, default ``"free-running"``): ``"free-running"`` grabs frames from a continuously running camera; ``"triggered"`` runs one scan per tile, which is required for scan-driven detectors (APD/PMT) and used for cameras clocked by the scan trigger.
* ``scanSource`` (str, optional): Which scan controller triggered mode drives. Only meaningful on rigs with more than one.
* ``scanTimeoutS`` (float, default ``300``): How long to wait for one tile's scan before giving up.

Triggered mode refuses a scan source that drives the same XY positioner used
by tiling. Use a galvo/beam scan for each tile or a different positioner for the
between-tile motion.

Alignment:

* ``registerTiles`` (bool, default ``false``): Measure where each tile really belongs instead of trusting the commanded stage position. Each tile is correlated against every already-placed neighbour it overlaps, and the whole layout is solved again once the run ends.
* ``registrationMaxShiftFraction`` (float, default ``0.5``): Reject corrections larger than this fraction of the tile step, guarding against false matches on repeating structure.
* ``detectorTransforms`` (object, default ``{}``): How each additionally-saved detector's pixels relate to the one tiling aligns on, as ``{"Camera": "identity"}``. A tiling run saves whatever the Recording widget is set to capture, at every tile position — but sharing a stage position establishes only the *tile grid*, not pixel-level agreement between detectors: sensor origin, ROI, orientation, rotation and optical-path offsets all differ independently, so this is declared rather than inferred, and ``"identity"`` is a statement about the rig that whoever writes it owns. Only ``"identity"`` is accepted so far. This is optional: a detector with no entry is still saved, with its transform recorded as ``unknown`` so a reader knows nobody stated one, rather than being dropped — the relationship can be established offline, but a tile never acquired cannot. The detector tiling aligns on needs no entry — it is the reference.

Saving:

* ``saveTiles`` (bool, default ``false``): Write each tile as it is acquired, plus the mosaic and the sidecar files.
* ``saveFormat`` (str, default ``"TIFF"``): Container for the saved tiles.
* ``measurementsRoot`` (str, optional): Where run folders are written. Empty takes the Recording widget's output folder, which is normally what you want.

**Example**:

.. code-block:: json

   "tiling": {
       "xyPositioner": "StageXY",
       "zPositioner": "",
       "camera": "Camera",
       "defaultTileStepUm": 100.0,
       "settleTimeMs": 150.0,
       "registerTiles": true,
       "saveTiles": true,
       "swapTileAxes": false
   }

**Required devices**: One XY positioner. A camera is optional only when another
acquisition detector can supply the tiles. ``zPositioner`` is not used by the
built-in tiling workflow.

**See also**: :doc:`tiling`, :class:`TilingInfo`


etSTED
------

Optional :class:`EtSTEDInfo` object for the EtSTED widget (event-triggered
STED, see :doc:`gui`): it flips or swaps the coordinates of a detected event
before a coefficient file transforms them into scan coordinates (a saved
calibration is applied as fitted), and can name the scan each event gets.
Without it, no flip or swap is applied and the panel has no scan until one
is loaded; the fast detector and laser are chosen in the widget.

Key fields:

* ``swapXY`` (bool): Swap X and Y axes before transforming coordinates of a detected event (default ``false``)
* ``invertX`` (bool): Invert X value before transforming coordinates (default ``false``)
* ``invertY`` (bool): Invert Y value before transforming coordinates (default ``false``)
* ``triggeredScan`` (str): A saved scan file the EtSTED panel starts with as
  the scan each event gets (a STED close-up, say), so the Scan panel keeps its
  own (an overview): a file name in the user's ``imcontrol_scans`` folder (then
  the shipped one), or a path (default ``null``: none until **Load scan
  parameters** or **Load scan file…**)

**Example**:

.. code-block:: json

   "etSTED": {
       "swapXY": true,
       "invertX": true,
       "invertY": true
   }

**Required devices**: Typically paired with a scanning setup (see ``scan``
section) and a STED-capable laser.

**See also**: :class:`EtSTEDInfo`


microscopeStand
---------------

Optional :class:`MicroscopeStandInfo` object.
**Required if you use the MotCorr, LeicaStand, EtMonalisa or BFTimelapse
widgets**, which all talk to the stand, or other microscope stand
integration.  See :doc:`devices/stands`.

Key fields:

* ``managerName`` (str): Manager class (e.g., ``"LeicaDMIStandManager"``)
* ``rs232device`` (str): Name of the RS232 device to use (must match an entry in ``rs232devices``)
* ``managerProperties`` (dict, optional): Manager-specific settings (e.g., available cube slot names)

**Example**:

.. code-block:: json

   "microscopeStand": {
       "managerName": "LeicaDMIStandManager",
       "rs232device": "LeicaStand",
       "managerProperties": {
           "availableCubes": {
               "1": "BF",
               "2": "GFP",
               "3": "RFP"
           }
       }
   }

**Required devices**: One RS232 connection.

Use ``LeicaDMIZPositionerManager`` in ``positioners`` when the Leica DMI Z
focus drive should also be exposed as a positioner.

**See also**: :class:`MicroscopeStandInfo`


slms
----

Map of setup-local SLM names to :class:`SLMsInfo` objects. The ``SLMs``
panel embeds SLMCore; install the optional hardware extra or
``slmcore-microscopy[qt]==0.2.0``. The setup key is the logical SLM key,
while the physical serial number identifies persistent workspace resources.

Key fields (per SLM):

* ``managerName``: ImSwitch hardware manager class (USB or DVI).
* ``managerProperties``: host-specific hardware settings, such as the USB
  DLL name or explicit ``mockermode``.
* ``monitorIdx``: host-specific monitor index for DVI, starting at zero.
* ``definition``: SLMCore identity, geometry (including ``pixel_size_um``
  in micrometres), and section layout.
* ``startup_preferences``: SLMCore session preferences, including optional
  ``startup_config``. Optical pattern parameters belong in the saved
  SLMCore configuration, not in this hardware setup.

**Example** (illustrative, explicitly mocked DVI SLM):

.. code-block:: json

   "slms": {
       "Pupil SLM": {
           "managerName": "HamamatsuSLMdviManager",
           "managerProperties": {"mockermode": true},
           "monitorIdx": 2,
           "definition": {
               "identity": {"serial_number": "MOCK-SLM"},
               "geometry": {"width": 1920, "height": 1152, "pixel_size_um": 9.2},
               "sections": {
                   "layout": {"n_sections": 2, "axis": "x", "mode": "even"},
                   "customizable": false
               }
           },
           "startup_preferences": {}
       }
   }

The Config Editor uses SLMCore's own definition and preference schemas when
SLMCore is installed. Without it, generic JSON editing remains available.
Old fields such as ``pixelSize``, ``nSections``, ``widgetOptions`` and
``managerProperties.startConfig`` are retained only to recognize and migrate
legacy setups. Do not mix them into new definitions. See
:doc:`slmcore-migration` for the offline conversion and restoration procedure;
its conversion preserves legacy numerical conventions rather than assuming
the old pixel-size documentation was correct.

**See also**: :class:`SLMsInfo`, `SLMCore public API
<https://github.com/Imswitch2/slmcore/blob/v0.2.0/PUBLIC_API.md>`_


flipMirrors
-----------

Optional map of motorized flip mirror names to :class:`FlipMirrorInfo`
objects.  Required by the ``FlipMirror`` panel.

Key fields (per mirror):

* ``managerName`` (str): ``"ThorlabsMFFManager"`` for Thorlabs MFF101/MFF102
  mounts, ``"ThorlabsMFF_mock"`` for a simulated one
* ``serial`` (str): Serial number the manager uses to find the device
  (format 1: ``serial_number``)
* ``invert`` (bool, default ``false``): Swap logical states 0 and 1
* ``initialState`` (int, optional): State to move to at startup; omit to
  leave the mirror where it is (format 1: ``initial_state``)
* ``stateNames`` (dict, optional): Display names for states ``"0"`` and ``"1"``
  (format 1: ``state_names``)
* ``managerProperties`` (dict, optional): Manager-specific settings. The
  Thorlabs managers read none: the four keys above are top-level only, and a
  format 1 file that kept them in ``managerProperties`` is upgraded on load.

**Example** (from ``example_snouty_smart_modes.json``):

.. code-block:: json

   "flipMirrors": {
       "Illumination": {
           "managerName": "ThorlabsMFF_mock",
           "initialState": 0,
           "stateNames": {
               "0": "Widefield",
               "1": "Light sheet"
           }
       }
   }


triggerScope
------------

Optional :class:`TriggerScopeInfo` object.  Required to use TriggerScope
hardware and ``"scanWidgetType": "TriggerScope"``.

* ``rs232device`` (str): Name of the ``rs232devices`` entry that connects to
  the board

The board drives every laser, detector and positioner whose
``analogChannel`` is ``"Triggerscope/DAC<n>"`` or whose ``digitalLine`` is
``"Triggerscope/TTL<n>"``.  Each analog device's ``minVolt`` / ``maxVolt``
in ``managerProperties`` (default ±10 V) bounds the voltages it is sent.
Switching a device on or off by hand honours its ``ttlActiveLevel``; the
board's built-in scan routines drive their lines active-high regardless.

.. code-block:: json

   "triggerScope": {
       "rs232device": "triggerscope"
   }


scanEngines
-----------

Optional map from an engine name to ``ScanEngineInfo``: ``managerName`` (a
registered ``scan_engine``) and ``managerProperties``. Every setup also has
the NI-DAQ engine, ``nidaq``; ``scan.engine`` chooses the engine the Advanced
and SimplePointScan panels run on and the one that leads; the Expert panel
runs a program on the engine its devices are on. A channel two engines claim
stops the setup from loading.
The engines, their properties and channel ownership are documented in
:doc:`devices/scan_engines`; a board joins without Python by speaking the
step-engine protocol (:doc:`devices/step-engine-protocol`). An engine's
optional ``triggerInput`` -- the line of ``scan.engine`` its trigger input is
wired to -- has it follow that engine step by step in a program that uses
both engines' devices.

.. code-block:: json

   "scanEngines": {
       "board": {
           "managerName": "SimulatedStepEngine",
           "managerProperties": {"timingGridS": 1e-05, "digitalLines": ["Sim/TTL0"]}
       }
   }


teensyPulse
-----------

Optional :class:`TeensyPulseInfo` object.
**Required if you want to use a Teensy/Arduino pulse generator** (ImSwitch v4
firmware with v3 fallback).  See :doc:`how-to/wire-teensy` for wiring guide and
:doc:`how-to/add-pulse-generator-backend` for backend details.

Key fields:

* ``port`` (str or null): Serial port (e.g., ``"COM7"`` or ``"/dev/ttyACM0"``).  ``null`` means no device: with ``useMockOnFailure`` on, the manager runs on the in-process mock; with it off, it is a configuration error.  To have no pulse generator, leave the ``teensyPulse`` section out
* ``baud`` (int): Baud rate (default 115200)
* ``pinMap`` (dict, optional): Name-to-channel mapping for convenience (e.g., ``{"laser488": 3}``)
* ``useMockOnFailure`` (bool): Fall back to in-process mock if port can't be opened (default ``false``: a missing device is then a hard failure; the example below turns the fallback on)
* ``mockNChannels`` / ``mockMinPulseUs`` / ``mockMaxSteps`` (int): Mock capabilities when real device unavailable

**Example**:

.. code-block:: json

   "teensyPulse": {
       "port": "COM7",
       "baud": 115200,
       "pinMap": {
           "laser405": 1,
           "laser488": 2,
           "camera_trigger": 3
       },
       "useMockOnFailure": true
   }

**Required devices**: None (standalone serial device).

**See also**: :class:`TeensyPulseInfo`,
:doc:`how-to/wire-teensy`


pulseGenerators
---------------

Optional map from a generator name to ``PulseGeneratorInfo``:
``managerName`` (a registered ``pulse_generator``: ``TeensyPulseManager``,
``PulseStreamerManager`` or a plugin's) and ``managerProperties``. A setup
may have several. A ``PulseGeneratorScanEngine`` or
``PulseGeneratorLaserManager`` names the one it drives in its
``managerProperties.pulseGenerator``; one that names none drives the
``teensyPulse`` section's generator, ``pulseGeneratorManager`` -- a name
``pulseGenerators`` cannot reuse. See :doc:`devices/pulse_generators`.

.. code-block:: json

   "pulseGenerators": {
       "widefield": {
           "managerName": "TeensyPulseManager",
           "managerProperties": {"port": "COM7"}
       }
   }

timeTagger
----------

Optional :class:`TimeTaggerInfo` object. **Required to use a Swabian Time
Tagger** (``SwabianTimeTaggerManager`` detectors -- FLIM or photon counting,
one or several on the card -- and the Time Tagger diagnostics from
scripts). One block describes the one card, and every consumer refers to
its inputs by name or by role, so re-cabling the card is one edit here. The
inputs are declared either in an ``inputs`` map (any number of named
inputs, each with its kind) or, the older form, with one field set per role
(``photonsChannel``, ``laserSyncChannel``, ...). A negative channel number
selects the falling edge of that input (a SPAD's NIM pulse: ``-1``). Inputs
are 50 Ω, trigger range ±2.5 V; an NI DO line drives about 1–1.5 V into
50 Ω, so keep the clock thresholds well below that.

Key fields:

* ``serial`` (str or null): the card to open; ``null`` = the first card found
* ``simulation`` (bool): use the in-process mock instead of a card (default ``false``)
* ``useMockOnFailure`` (bool): fall back to the mock when the library is missing or the card cannot be opened — honoured **only while** ``nidaq.simulation`` **is also true**; on a rig a missing card stays a hard error that rolls the scan back (default ``false``, unlike ``teensyPulse``)
* ``inputs`` (dict of name → input): the card's inputs by name (default empty: the role fields below describe the card). Each input has ``channel`` (required, signed), ``kind`` — ``"detector"`` (default; photon pulses, each can be its own detector), ``"laser_sync"``, ``"line_clock"``, ``"frame_clock"`` or ``"marker"`` (any other pulse source) — ``triggerV`` (default ``0.5``), ``deadtimePs`` and ``delayPs`` (default ``0``), and ``mockSample`` (simulation only: what that detector input images; default the block's ``mockSample``, varied per input). A role resolves to the input named like it, else to the only input of its kind (``photons``: the only ``detector`` input; ``sted_pulse`` only by name). With an ``inputs`` map, role fields left at their defaults are ignored (a saved setup file carries them whether or not anything is cabled there); one set to another value adds that role's input. Refused, with what to change: two inputs on one physical input (either edge), two line or two frame clocks, a role declared both in the map and by a role field with other values, a role's trigger level, dead time or delay field set while its channel field is not, an input named after a role with another kind (``"line_clock"`` must be a ``line_clock`` input).
* ``photonsChannel`` / ``photonsTriggerV`` / ``photonsDeadtimePs``: the single-photon detector input (defaults ``1`` / ``0.5`` / ``0``)
* ``laserSyncChannel`` / ``laserSyncTriggerV``: the laser sync, the TCSPC reference (defaults ``2`` / ``0.5``; ``null`` = no sync cabled, for a card that only counts photons and has no time-resolved detector on it)
* ``lineClockChannel`` / ``lineClockTriggerV`` / ``lineClockDelayPs``: the scan's ``scan.lineClockLine`` (defaults ``3`` / ``0.5`` / ``0``; ``null`` = not cabled). The NI-DAQ already plays the line and frame clocks the scan's phase delay (D2) later, so they follow the beam as the APD readout does; this delay is for what remains: positive when the clock still fires *early* (the detector delays its marker pattern by it), negative when it arrives *late* (a long cable; the card moves the line timestamps earlier). The frame clock takes the same delay on the card. Tutorial 09 measures it; a value measured before the clocks followed the beam holds the galvo's lag and must be measured again.
* ``lineClockDeadtimePs`` (int): dead time on the line clock (and frame clock) inputs, in picoseconds (default ``0`` = the card's minimum). A DAQ line's falling edge bounces back through the threshold and each bounce counts as another line start, which re-triggers the FLIM pixel pattern mid-line; a dead time longer than the clock pulse (10 DAQ samples, 100 µs at 100 kS/s) and far below the line period swallows the bounces. Tutorial 07 shows the bounce and suggests the value.
* ``pixelPatternOffsetPs`` (int): where the FLIM detector's first pixel marker sits after a line edge, so the frame edge leads pixel 0 whatever the cable skew (default ``10000``; raise it above a measured frame-to-line skew, tutorial 08)
* ``frameClockChannel`` / ``frameClockTriggerV``: the scan's frame-start clock, if cabled (default ``null`` = not cabled)
* ``stedPulseChannel`` / ``stedPulseTriggerV``: a photodiode on the STED beam, if cabled (default ``null``)
* ``filterSyncByPhotons`` (bool): enable the card's conditional filter so only the first sync after each photon is transmitted — needed on a Time Tagger 20 or Ultra with a sync at tens of MHz; the TCSPC direction then reverses (default ``false``). The photons that trigger it are those of the inputs FLIM detectors image (during a scan, the participating ones); counting-only inputs never trigger it
* ``mockSample`` (str): what the mock card images with ``simulation`` on — ``"beads_two_lifetimes"`` (default), ``"uniform"`` or ``"gradient"``
* ``mockFaults`` (dict): faults the mock reproduces for the debugging tutorials, e.g. ``{"missing_line_clock": true}``, ``{"line_delay_ps": 1200}``, ``{"wrong_sync_polarity": true}``, ``{"dead_photons": true}``, ``{"laser_rep_rate_mhz": 40}``, ``{"model": "Time Tagger 20"}``

**Example**:

.. code-block:: json

   "timeTagger": {
       "photonsChannel": -1,
       "photonsTriggerV": -0.25,
       "photonsDeadtimePs": 50000,
       "laserSyncChannel": 2,
       "lineClockChannel": 3,
       "lineClockTriggerV": 0.5
   }

The same card with two detectors and no laser sync (a two-colour confocal
counting photons), in the ``inputs`` form:

.. code-block:: json

   "timeTagger": {
       "inputs": {
           "apd_green":   {"channel": -1, "triggerV": -0.25, "deadtimePs": 50000},
           "apd_red":     {"channel": -2, "triggerV": -0.25, "deadtimePs": 50000},
           "line_clock":  {"channel": 3, "kind": "line_clock", "triggerV": 0.5},
           "frame_clock": {"channel": 4, "kind": "frame_clock", "triggerV": 0.5}
       }
   }

**Required devices**: ``SwabianTimeTaggerManager`` detectors that name their
inputs (``photon_input``, ``start_role``, ``line_role``) and their
``measurement`` (``flim`` or ``counting``), see :doc:`devices/detectors`.
Without this block such a detector has no card: it starts, refuses every
scan, and logs the block to add, built from its retired ``click_channel`` /
``start_channel`` / ``line_channel`` properties when it still has them.

**See also**: :class:`TimeTaggerInfo`


pyroServerInfo
--------------

Optional :class:`PyroServerInfo` object.
Controls the Pyro remote control server for scripting access.

.. note::

   The remote server is experimental in 0.4.0: no authentication, no client
   package and every REST route a GET.  See "What 0.4.0 Does Not Do" in
   :doc:`current-state-and-known-issues`.

Key fields:

* ``name`` (str): Server name (default ``"ImSwitchServer"``)
* ``host`` (str): Host address (default ``"127.0.0.1"``)
* ``port`` (int): Port number (default ``54333``)
* ``active`` (bool): Enable server at startup (default ``false``)

**Example**:

.. code-block:: json

   "pyroServerInfo": {
       "name": "ImSwitchServer",
       "host": "127.0.0.1",
       "port": 54333,
       "active": false
   }

**See also**: :class:`PyroServerInfo`


smartMicroscopyModes
--------------------

Three optional maps that let an event-triggered workflow (for example
``EtSnouty``) switch the microscope between setup modes (see
:doc:`working-in-imswitch2`) as it runs:

* ``smartMicroscopyModes``: ``workflowName → {role: setupModeName}``.  The
  roles are ``scouting``, ``event``, ``resume``, ``idle`` and ``validation``;
  each names an existing setup mode.
* ``smartMicroscopyModePolicies``: ``workflowName → policy``, one of
  ``allow``, ``warnOnly`` or ``blockOnHazard``.  A missing or unknown policy
  means ``blockOnHazard``, which refuses to arm when a pre-flight check finds a
  hazard or a missing role mode.
* ``smartMicroscopyModeSwitchingEnabled``: ``workflowName → bool``.  ``false``
  or absent keeps the workflow's own, older mode switching.

**Example** (from ``example_snouty_smart_modes.json``):

.. code-block:: json

   "smartMicroscopyModes": {
       "EtSnouty": {
           "scouting": "Snouty widefield scouting",
           "event": "Snouty light-sheet event scan",
           "resume": "Snouty widefield scouting",
           "idle": "Snouty safe idle"
       }
   },
   "smartMicroscopyModePolicies": {"EtSnouty": "blockOnHazard"},
   "smartMicroscopyModeSwitchingEnabled": {"EtSnouty": true}


.. _setupinfo-processing:

processing
----------

Optional object read by ImProcess, not by ImControl: which ImProcess panels
open at startup, the live-mode settings, and which ``reconstructors`` and
``processors`` (and napari plugin endpoints) it offers.  The processing-only
presets (``*_processor.json``, ``general_image_processing.json``) consist of
little else.  The keys are listed in the order of the config editor's dialog
pages, with the reconstructors and processors first.  See
:ref:`improcess-processing-presets`; the config editor edits the block as
:ref:`its own section <config-editor-improcess>`.

Every key is optional; a key that is absent has the default below.  A
``reconstructors`` or ``processors`` key that names only one side of the
plugin list leaves the other side at its default.  Keys not listed here are
kept as they are and ignored by ImProcess.  Settings that belong to a computer
rather than to a setup (the Fiji location, the image display, the default
data and save folders) are not part of this block; they are kept in
``ImSwitchConfig/config/improcess_options.json`` and set from ImProcess's
**Plugins** and **Preferences** menus.

.. rubric:: Reconstructors

Which reconstructors ImProcess registers, and which one it starts with; see :ref:`improcess-config-schema` for how the list is read.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``reconstructors``
     - list of ids
     - ``["view-only"]``
     - The built-in reconstructors to register.  The first one listed is the one ImProcess has selected at startup (its Parameters-dock picker opens on it; the others stay in the picker); the config editor's **Starts with** choice writes it first.  Ids this computer does not have are skipped at startup with a warning, and if none is known ``view-only`` is registered.  Drop-in plugins are active on their own and should not be listed.

.. rubric:: Processors

Which processors ImProcess registers.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``processors``
     - list of ids
     - ``["drift-correct"]``
     - The built-in processors to register; ``[]`` registers none.  Unknown ids are skipped with a warning.  Others can be loaded at runtime from the Tools toolbar.

.. rubric:: Startup layout

Which ImProcess docks are open at startup.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``parameterPanel``
     - bool
     - ``true``
     - The Parameters dock.  Hidden, the reconstructor parameters stay available internally.
   * - ``napariLayerControls``
     - bool
     - ``true``
     - napari's built-in layer-controls dock inside the reconstruction viewer.
   * - ``reconstructionPanel``
     - bool
     - ``true``
     - The Reconstruction viewer dock.  Hidden, it opens when the first result is displayed.
   * - ``actionsPanel``
     - bool
     - ``true``
     - The Actions dock.
   * - ``fileWatcherPanel``
     - bool
     - ``true``
     - The Directory watcher dock (the key keeps its old name).
   * - ``multiDataPanel``
     - bool
     - ``true``
     - The Multidata dock.
   * - ``currentDataPanel``
     - bool
     - ``true``
     - The Current data dock.
   * - ``resultsPanel``
     - bool
     - ``true``
     - The Results table dock.
   * - ``logPanel``
     - bool
     - ``false``
     - The Log dock starts open.  It is always available under **View → Log**; the key only decides whether it starts open.

.. rubric:: Analysis panels

Optional panels, closed unless switched on.  Each can still be opened later from the Tools menu or toolbar.  ``projectionPanel`` and ``frcPanel`` also register their processor at startup, even when it is not under ``processors``.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``graphPanel``
     - bool
     - ``false``
     - The plot/graph panel.
   * - ``profilePanel``
     - bool
     - ``false``
     - The line/rectangle profile and fitting panel.
   * - ``frcPanel``
     - bool
     - ``false``
     - The Fourier ring correlation panel.
   * - ``projectionPanel``
     - bool
     - ``false``
     - The axis projection panel.
   * - ``roiStatsPanel``
     - bool
     - ``false``
     - The ROI statistics panel.
   * - ``roiManagerPanel``
     - bool
     - ``false``
     - The multi-ROI manager and per-ROI statistics panel.
   * - ``segmentationPanel``
     - bool
     - ``false``
     - The threshold and connected-component segmentation panel.
   * - ``psfResolutionPanel``
     - bool
     - ``false``
     - The bead/PSF Gaussian fitting panel.
   * - ``colocalizationPanel``
     - bool
     - ``false``
     - The channel colocalization panel.
   * - ``multicolorPanel``
     - bool
     - ``false``
     - The three-color strip registration and alignment panel.
   * - ``metadataPanel``
     - bool
     - ``false``
     - The HDF5/Zarr/TIFF metadata tree panel.

.. rubric:: Localization viewer

See :ref:`improcess-napari-storm`.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``napariStormViewer``
     - bool
     - ``false``
     - Draw localization results as GPU-rendered point clouds through the optional napari-storm package instead of their histogram preview.  Needs the ``storm`` extra; without it the key has no effect.
   * - ``smlmRenderPanel``
     - bool
     - ``false``
     - The panel that controls the point-cloud renderer.  That panel exists only when the key is set; useful together with ``napariStormViewer``.

.. rubric:: Live mode

Live reconstruction while a recording is written.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``liveStallTimeoutS``
     - number (seconds)
     - absent = automatic
     - How long a live reconstruction waits without a new frame and without a completion marker before it assumes the recording writer crashed and finalizes with the data received so far.  Absent: 300 seconds, except for time-lapse sources, which idle between timepoints and have the watchdog switched off.  A positive number: that many seconds, time-lapse included.  ``0``, ``null`` or ``false``: no watchdog.  A negative number: no watchdog; a value that is not a number: 300 seconds.
   * - ``liveViewerUpdateIntervalS``
     - number (seconds)
     - ``0.2``
     - Minimum time between live-viewer refreshes; in the GPU path also how often the reconstruction is copied back from the GPU.  ``0`` refreshes on every frame; a negative or non-numeric value gives ``0.2``.
   * - ``live_display_in_imcontrol``
     - bool
     - ``false``
     - When ImControl runs in the same session, also show live results in ImControl's image viewer (the key keeps its snake_case spelling).

.. rubric:: napari plugins

napari plugin adapters that results can be sent to; see :doc:`improcess-napari-plugins`.

.. list-table::
   :header-rows: 1
   :widths: 22 10 14 54

   * - Key
     - Type
     - Default
     - Meaning
   * - ``napariEndpoints``
     - list of objects
     - ``[]``
     - napari plugin adapters that results can be sent to, each with at least an ``id``; see :doc:`improcess-napari-plugins`.  ``napari_endpoints`` is read as an alias when ``napariEndpoints`` is absent or empty.  An entry that cannot be read is skipped; the config editor checks every entry when you apply.


rois
----

Optional map of frame preset names to :class:`ROIInfo` objects: frame modes
the setup itself offers in Image frame (and, read-only, in the focus lock's
camera settings), under these names.

Frame modes saved in ImControl (*Add frame mode*) no longer go here: they go
to the register on this computer, ``config/camera_roi_presets.json`` (see
:doc:`user-folder`), so that saving one changes neither the setup nor its
hash, nor stops a shipped demo from being updated. The presets here are
offered beside the register's; where a camera has a register preset of the
same name, that one. *Delete* removes a register preset only (a setup preset
of the same name is offered again); a preset only the setup holds is removed
from the setup file, and the dialog says so. A register that cannot be read,
or is of a newer version, is not used and never overwritten.

Each camera is offered the presets that fit its chip (``x + w`` and
``y + h`` within the full frame), and of the register's those saved from it
(overwriting a setup preset makes one for every camera). A mode a camera is
not offered shows as *Custom*.
``Full chip`` and ``Custom`` are the built-in modes and name no preset (one
here of that name is skipped, with a warning in the log).

Key fields (per ROI):

* ``x`` (int): Starting X position in pixels
* ``y`` (int): Starting Y position in pixels
* ``w`` (int): Width in pixels
* ``h`` (int): Height in pixels

**Example**:

.. code-block:: json

   "rois": {
       "Center 200x200": {
           "x": 1124,
           "y": 924,
           "w": 200,
           "h": 200
       }
   }

**See also**: :class:`ROIInfo`


laserPresets
------------

Optional Live/Scan laser power preset system.  All presets share one name
space under ``laserPresets``; each entry has one of two shapes:

* **Historical** ``{laserName: LaserPresetInfo}`` -- context-unspecified.
  Files written before Live/Scan contexts load unchanged and are saved back
  unchanged.
* **Contextual** ``{"context": "live" | "scan", "powers": {laserName:
  LaserPresetInfo}}``.  Scan presets store acquisition power only; loading one
  does not itself emit light or change Live ON/OFF state.

**LaserPresetInfo fields** (per laser, per preset):

* ``value`` (float): Laser power or intensity value

**Example**:

.. code-block:: json

   "laserPresets": {
       "Screening": {
           "Laser405": {"value": 200.0},
           "Laser488": {"value": 150.0}
       },
       "Acquisition": {
           "context": "scan",
           "powers": {
               "Laser405": {"value": 50.0},
               "Laser488": {"value": 30.0}
           }
       }
   }

**See also**: :class:`LaserPresetInfo`


deviceCategorySettings
----------------------

Optional settings that apply to a whole device category rather than to one
device, keyed by category name (``lasers``, ``positioners``, ...).  The config
editor edits them with the **Settings** button in a category header, shown
for a category ImSwitch reads settings of (``lasers``) or where the setup
already holds keys for it.

* ``lasers.powerMode`` (``"coupled"`` | ``"separated"``, default
  ``"coupled"``): ``coupled`` uses the current Live power during scans;
  ``separated`` keeps independent Live and Scan power settings.

ImSwitch reads only the keys documented here. Any other key is kept as
written but does nothing: the validator warns about it
(``category.unread-key``), the category header counts it as "not read by
ImSwitch", and the dialog lists it so it can be removed.

**Example**:

.. code-block:: json

   "deviceCategorySettings": {
       "lasers": {"powerMode": "separated"}
   }


slm (singular)
--------------

.. deprecated:: ImSwitch2
   Removed.  The single-SLM panel (``SLM`` in ``availableWidgets``) and its
   ``slm`` section no longer exist; an ``slm`` key in an old setup file is
   ignored (``validate-setup`` notes it) and dropped the next time ImSwitch2
   rewrites the file.  Configure the device in ``slms`` and use the ``SLMs``
   panel.

**See also**: `slms`_


pulseStreamer
-------------

.. deprecated:: ImSwitch2
   **No runtime effect.**  ``MasterController`` does not build a
   ``PulseStreamerManager`` from this section; a Pulse Streamer is a
   `pulseGenerators`_ entry (``"managerName": "PulseStreamerManager"``,
   ``"managerProperties": {"host": ...}``).  This field remains so that
   old configs still load.

Optional :class:`PulseStreamerInfo` object.

Key fields:

* ``ipAddress`` (str or null): IP address of PulseStreamer hardware

**See also**: :class:`PulseStreamerInfo`,
`teensyPulse`_


Cross-references between sections and devices
=============================================

This table explains which sections depend on which device flags or device
references, and what fails silently if references are missing or incorrect.

.. list-table::
   :header-rows: 1
   :widths: 20 30 30 20

   * - Section
     - Device flags / managers required
     - Device fields referenced by name
     - Failure mode if missing/wrong
   * - ``focusLock``
     - One detector with ``forFocusLock: true``
     - ``camera``, ``positioner``
     - Widget fails to initialize
   * - ``autofocus``
     - One detector, one positioner
     - ``camera``, ``positioner``
     - Widget fails to initialize
   * - ``tiling``
     - One XY positioner
     - ``xyPositioner``, optional ``zPositioner``, ``camera`` and
       ``detectorTransforms`` entries
     - Widget fails if XY positioner is missing; ``zPositioner`` is validated
       when supplied but is not consumed by built-in tiling
   * - ``scan``
     - Positioners with ``forScanning: true``; lasers and detectors with ``digitalLine`` set (for TTL targets)
     - None by name: every laser and detector with a ``digitalLine`` becomes a TTL row; ``lineClockLine`` references NI-DAQ port
     - Widget fails if no forScanning positioners; a device without ``digitalLine`` gets no TTL row
   * - ``etSTED``
     - Paired with ``scan`` + STED laser
     - None (coordinate transform only)
     - No immediate failure; incorrect transforms applied
   * - ``microscopeStand``
     - One RS232 connection
     - ``rs232device``
     - Widget fails if RS232 device missing
   * - ``teensyPulse``
     - None (standalone serial device)
     - None
     - Falls back to mock if ``useMockOnFailure: true``; hard failure otherwise
   * - ``timeTagger``
     - A ``SwabianTimeTaggerManager`` detector (names the roles)
     - None by name: the detector's ``click_role`` / ``start_role`` / ``line_role`` must be roles the block configures
     - A missing card logs an error at startup and rolls every FLIM scan back; the mock only with ``simulation: true`` or (``useMockOnFailure`` and ``nidaq.simulation``)
   * - ``slms``
     - None (manager constructs per device)
     - None by device name; sessions share control mode and observation plane
     - Missing SLMCore or invalid definitions are reported by the SLM panel
   * - ``nidaq``
     - NI-DAQ hardware (or ``simulation: true``)
     - ``timerCounterChannel`` references counter channel
     - Silent failure if simulation disabled + no hardware
   * - ``laserPresets``
     - Lasers in setup
     - Laser names in preset map
     - Preset silently skips unknown lasers


Complete examples
=================

See the bundled example configurations in
``~/ImSwitchConfig/imcontrol_setups/`` (created on first launch):

* ``example_no_hardware.json`` — the default: mock cameras, rotators and
  stages plus a simulated galvo/APD point scanner on the ``Advanced`` panel
  (``Galvo X``/``Galvo Y``, ``Mock point detector`` with a ``mockSample``, ``Mock 488 laser``);
  no physical hardware
* ``widefield_mock_setup.json`` — complete hardware-free widefield microscope
  (camera, laser, XY stage, focus drive; Tiling, Autofocus, Timelapse)
* ``example_mock.json`` — minimal mock camera + positioner
* ``example_monalisa.json`` — MoNaLISA (parallelized RESOLFT) microscope:
  two Hamamatsu cameras, stage scanning with ``BetaScanDesigner`` on the
  ``Advanced`` panel
* ``example_sted.json`` — STED microscope with galvo scanning on the
  ``Advanced`` panel
* ``example_coolLED.json`` — CoolLED illumination system, LEDs gated by the
  NI-DAQ during stepped scans on the ``Advanced`` panel
* ``example_kiralux_teensy.json`` — Thorlabs Kiralux camera + Teensy pulse generator
* ``example_snouty_smart_modes.json`` — mock flip-mirror beam path with setup
  modes and `smartMicroscopyModes`_; no hardware

Hardware-free scan setups (simulated NI-DAQ, see :doc:`mock-infrastructure`):

* ``mock_scan_setup.json`` — mock camera, Base scan panel, for the
  record-and-reconstruct loop
* ``galvo_apd_mock_scan_setup.json`` — APD with an Advanced galvo scan
* ``confocal_mock_setup.json`` — the confocal demo: one APD, 405 and 488 nm,
  SimplePointScan panel, Z from -10 to +10 µm around the focus
* ``galvo_flim_mock_scan_setup.json`` — the same plus a simulated Swabian
  Time Tagger and a FLIM detector (see `timeTagger`_)
* ``hamamatsu_mock_scan_setup.json`` — mock Hamamatsu camera triggered by a
  Base scan
* ``mixed_hamamatsu_apd_mock_scan_setup.json`` — mock Hamamatsu camera and
  APD in one Base scan

ImProcess-only presets, with no hardware: ``bead_psf_processor.json``,
``fiji_processor.json``, ``general_image_processing.json``,
``monalisa_processor.json``, ``restoration_processor.json``,
``smlm_processor.json``, ``snouty_processor.json``,
``tiling_mosaic_processor.json``, ``timelapse_processor.json``,
``widefieldstarss_processor.json`` (see :ref:`improcess-processing-presets`).

Or use the **visual config editor** (Config Studio), which shows typed fields
for every manager's ``managerProperties``.  In a running ImSwitch2 it is
**Hardware → Edit hardware configuration…**.  Without starting the microscope,
run it from a source checkout with:

.. code-block:: bash

   python scripts/utilities/imswitch_config_editor.py

or, from an installed copy:

.. code-block:: bash

   python -c "from imswitch.imcontrol.view.configeditor import main; main()"

To check a setup file without starting ImSwitch2 (unknown managers,
deprecated sections):

.. code-block:: bash

   python -m imswitch.imcontrol.model.plugins validate-setup my_setup.json


API reference
=============

Full class hierarchy:

.. autoclassconheader:: imswitch.imcontrol.view.guitools.ViewSetupInfo.ViewSetupInfo
   :members:
   :inherited-members:
   :member-order: bysource

.. autoclassconheader:: imswitch.imcontrol.model.SetupInfo.SetupInfo
   :members:
   :inherited-members:
   :member-order: bysource
