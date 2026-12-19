************************
Positioners — reference
************************

This page documents the ``PositionerManager`` implementations in
ImSwitch2.  For each manager you get the setup-file JSON it expects,
field-by-field, plus any required low-level managers and vendor
libraries.  Four managers have no card here yet:
``ESP32StageManager``, ``GRBLStageManager``, ``SerialDacZManager`` and
``TriggerScopePositionerManager``.

``ESP32StageManager`` and ``GRBLStageManager`` move relative only, like
``SQUIDStageManager``: an absolute move (``setPosition``) is sent as a
non-blocking relative move by the difference to the tracked position.

**Simulation.**  Every device takes one setting beside ``managerName``:
``"simulate": "off"`` (the hardware or nothing: a device that cannot be
reached is shown as not connected, its commands are refused, and Reconnect
in Hardware status brings it back), ``"onFailure"`` (the hardware, and a
simulation when it cannot be reached, reported as such) or ``"always"`` (the
simulation; no hardware is touched). Leaving it out means ``"off"``. A stage is never silently simulated, so a move cannot be believed to have happened.
Setup files written for ImSwitch2 0.4.0 or earlier spelled this per manager
(``useMockOnFailure``, ``simulation``, ``simulation_mode``, ``mockermode``, a
``MOCK_`` serial or port, a ``"mock"`` camera index); those files are read
as before and converted when they are loaded, see :doc:`/setup-format`.

For the manager-writing-side perspective see
:doc:`/adding-device-support`; to wrap a driver from another project see
:doc:`/how-to/port-from-third-party`.

**Vendor libraries.**  The ``hardware`` extra (``pip install -e
".[hardware]"``, see :doc:`../installation`) installs ``pylablib``
(Kinesis), ``nidaqmx``, ``pyvisa`` / ``pyvisa-py`` (RS-232 devices) and
``thorlabs_apt_device``, which ``BSC203StageManager`` and
``KDC101PositionerManager`` need; the standalone installers carry them
too.  The PI wrapper is bundled; the SmarACT
``MCSControl`` library comes from the vendor's installer.


How positioners are configured
==============================

Positioners live under the top-level ``"positioners"`` dict in your
setup JSON.  Each entry extends the generic ``DeviceInfo`` shape with
the ``PositionerInfo`` fields (both in ``imswitch.imcontrol.model.SetupInfo``)
``axes`` (required), ``isPositiveDirection``, ``forPositioning``,
``forScanning``, ``resetOnClose``, ``joystick``, ``liveUpdate``, ``hide``,
``shortcutModifier`` and ``physicalActuator``.
The abstract base requires that at least one of ``forPositioning`` or
``forScanning`` be ``true``; otherwise construction raises
``ValueError``.  Some of the fields need a word:

* ``resetOnClose`` defaults to ``false``.  Set it to ``true`` to have every
  axis of the positioner driven to position 0 on shutdown; leave it off for
  motorised XY stages and focus drives, which must not move on their own.
* ``hide`` keeps the positioner out of the manual Positioner widget.
* ``shortcutModifier`` picks the keyboard jog set in the Positioner
  widget: ``"ctrl"`` (Ctrl+Arrow) or ``"ctrl-shift"`` (Ctrl+Shift+Arrow).
  With ``null`` (the default) the first positioner that declares an axis
  claims Ctrl+Arrow.
* ``physicalActuator`` declares that two entries drive one piece of
  hardware, such as a piezo reached both as an analog scanner and over
  RS-232.  Entries with the same non-null value are treated as one device
  (the focus lock uses this to avoid driving it during a scan).  Left
  unset, entries that share an axis name are assumed to be the same
  device, so give two same-axis stages different values to declare them
  independent.

.. code-block:: json

    "positioners": {
        "<your_positioner_name>": {
            "managerName": "<one of the classes below>",
            "managerProperties": { "...": "..." },
            "axes": ["X", "Y"],
            "forPositioning": true,
            "forScanning": false,
            "resetOnClose": false
        }
    }

The abstract base class
:class:`~imswitch.imcontrol.model.managers.positioners.PositionerManager.PositionerManager`
defines ``move`` and ``setPosition`` as abstract, plus a no-op
``finalize``.  It does **not** define ``jog_start`` / ``jog_stop`` —
those are an optional extension implemented by individual managers.

Travel range
------------

Every positioner that enforces a travel range names it ``rangeUm``,
``[minUm, maxUm]`` (a single number ``x`` is read as ``[0, x]``): Jena,
BSC203 and Piezoconcept2.  The manager exposes it as the ``rangeUm``
property of ``PositionerManager`` (``None`` for a manager without one), which
the z-stack and defocus workflows (clamping, 0-100 µm when there is none) and
the recording inventory read.

Choosing between Piezoconcept variants
--------------------------------------

``PiezoconceptZManager`` and ``PiezoconceptZManager2`` drive the same
Piezoconcept Z-piezo over RS-232 using the identical command set
(``MOVRZ`` / ``MOVEZ`` / ``GET_Z``) and identical reply parsing.  The
only behavioural differences in the source are at construction time:
``PiezoconceptZManager2`` reads an additional ``rangeUm``
``managerProperty`` (``[minUm, maxUm]``) and centers the stage to
``(min + max) // 2`` on startup; ``PiezoconceptZManager`` does not.  ``PiezoconceptZManager2``'s
docstring describes it as "Adapted to new Firmware as of 2026."


BSC203StageManager
==================

Thorlabs BSC203 three-channel benchtop stepper controller (driving a
3-axis stage via APT).

**Setup JSON**

.. code-block:: json

    "positioners": {
        "BSC203": {
            "managerName": "BSC203StageManager",
            "managerProperties": {
                "port": "COM9",
                "homeOnInit": false,
                "rangeUm": [0, 8000]
            },
            "axes": ["X", "Y", "Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 18 48
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``port``
     - str
     - ``"COM9"``
     - Serial port of the BSC203 controller.
   * - ``homeOnInit``
     - bool
     - ``false``
     - When ``true``, perform an APT homing operation on startup.  Homing parks each axis at its end-stop (position 0).
   * - ``rangeUm``
     - list[float]
     - ``[0, 8000]``
     - Travel per axis in µm, ``[min, max]`` (``[0, 8000]`` for DRV208 8 mm actuators; a single number ``x`` means ``[0, x]``).  Absolute coordinates run ``0..max`` and every move is clamped to that range (the minimum is always 0: the firmware's position field is unsigned).  Format 1 called it ``travelRangeUm``.
   * - ``invertJogAxes``
     - list[str]
     - ``[]``
     - Axis labels whose jog direction should be flipped; see **Movement model** below.

**Movement model**

Both absolute (``setPosition``) and relative (``move``) moves are
issued as a bounded **jog**: a positive step size of ``|target - current|``
encoder counts plus a direction flag.  ``move_absolute`` / ``move_relative``
are **never** used.

This is essential, not stylistic.  The BSC203 firmware mishandles a move whose
*displacement* is negative — i.e. any move to a position **below** the current
one — reading the signed displacement as unsigned and driving the motor to the
end-stop at full speed ("the negative direction runs away").  This fires for
*any* downward move, even to a perfectly valid positive target, so clamping the
target alone never fixed it.  The jog command takes a positive size and an
explicit direction, which the firmware handles correctly both ways.

The target is pre-clamped to ``[0, rangeUm[1]]`` so a jog can never drive
past an end-stop, and the displacement is taken from the *live* encoder so
repeated moves self-correct.  A forward jog is assumed to increase the encoder
(so ``+target`` increases the displayed position); if an axis moves the wrong
way on your rig, list it in ``invertJogAxes``.

* ``invertJogAxes`` — axis labels whose jog direction should be flipped
  (default ``[]``).  Use ``scripts/diagnostics/bsc203_diag.py calibrate`` to confirm
  direction empirically.

**PositionerInfo fields used**

* ``axes`` — used to seed the initial-position dict; axis labels
  ``"X"`` / ``"Y"`` / ``"Z"`` are mapped to BSC bays 0 / 1 / 2 inside
  ``move`` and ``setPosition``.

**Axes**

Multi-axis (three channels).  No ``len(axes)`` validation; axis labels
are matched by string against ``"X"``, ``"Y"``, ``"Z"``.

**Jog API**

Not supported: no ``jog_start`` / ``jog_stop``.  Absolute and relative
moves both go through the private ``_jogToSteps(targetSteps, channel,
axis)`` described above; ``stopAxis(axis)`` and ``stopAll()`` are public.

**Low-level dependencies**

None.

**Vendor library**

``thorlabs_apt_device.devices.bsc.BSC`` (and ``serial.serialutil``),
lazy-imported inside ``__init__``.  On ``ImportError`` the manager
logs an install hint (``pip install thorlabs_apt_device``) and sets
``self.dev = None``; any other exception during construction is
caught and also leaves ``self.dev = None``.  There is no functional
mock fallback — calls into the manager will fail if ``self.dev`` is
``None``.

**Source**

`BSC203StageManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/BSC203StageManager.py>`_


JenaPiezoZManager
=================

Jena piezo Z-stage driven over RS-232.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "JenaZ": {
            "managerName": "JenaPiezoZManager",
            "managerProperties": {
                "rs232device": "JenaCOM",
                "rangeUm": [0, 100],
                "waitForSettle": true,
                "settleToleranceUm": 0.1,
                "settleTimeoutS": 1.0
            },
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 18 46
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``rs232device``
     - str
     - **required**
     - Name of the RS-232 channel registered in ``rs232sManager``.
   * - ``rangeUm``
     - list[float]
     - ``[0, 100]``
     - Allowed position range in µm, ``[min, max]``.  ``setPosition``
       refuses values outside this range.  Format 1 called it ``posRangeUm``.
   * - ``waitForSettle``
     - bool
     - ``true``
     - If true, poll the device after each move until the readback is
       within ``settleToleranceUm`` of target.
   * - ``settleToleranceUm``
     - float
     - ``0.1``
     - Maximum deviation in µm to consider the stage settled.
   * - ``settleTimeoutS``
     - float
     - ``1.0``
     - Maximum time in seconds to wait for settling before raising
       ``TimeoutError``.  A retry of the write command is issued at
       roughly half this timeout.

**PositionerInfo fields used**

* ``axes`` — must have length 1 (otherwise ``RuntimeError``).
* ``managerProperties`` — for all settings listed above.

**Axes**

Single-axis only.  The constructor raises ``RuntimeError`` if
``len(positionerInfo.axes) != 1``.

**Jog API**

Not supported (inherits abstract base; the base does not define
jog methods).

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` — provides the ``query()`` channel
  used for all device I/O.

**Vendor library**

None directly.  All hardware access goes through the configured
RS-232 manager.  No mock fallback in this manager.

**Source**

`JenaPiezoZManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/JenaPiezoZManager.py>`_


KDC101PositionerManager
=======================

Thorlabs KDC101 single-axis motor controller exposed through the
generic Positioner widget.  Use this for KDC-driven linear stages,
rotation stages, sliders, or other single-axis actuators where the
KDC is the general-purpose motion controller rather than a semantic
rotator.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "Rotation stage": {
            "managerName": "KDC101PositionerManager",
            "managerProperties": {
                "port": "COM15",
                "countsPerUnit": 1919.6418578623391,
                "positionUnit": "deg",
                "homeOnInit": false
            },
            "axes": ["R"],
            "forPositioning": true,
            "forScanning": false,
            "resetOnClose": false,
            "liveUpdate": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 18 48
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``port``
     - str
     - **required**
     - Serial port for the KDC101 controller.
   * - ``countsPerUnit``
     - float
     - **required**
     - Encoder counts per ImSwitch position unit.
   * - ``velocityCountsPerUnit``
     - float
     - optional
     - Encoder velocity conversion factor.  Only the jog/move velocity
       setters (``setJogVelocityInUnits``, ``setMoveVelocityInUnits``) use
       it; without it they raise ``ValueError``.  Positioning does not need it.
   * - ``accelerationCountsPerUnit``
     - float
     - optional
     - Encoder acceleration conversion factor.  Only the acceleration setters
       use it; without it they raise ``ValueError``.
   * - ``positionUnit``
     - str
     - ``"um"``
     - Unit label passed to the Positioner widget, for example ``"deg"`` for
       a KDC-driven rotation stage.
   * - ``homeOnInit``
     - bool
     - ``false``
     - If true, home the device during construction.

**PositionerInfo fields used**

* ``axes`` — must contain exactly one axis label.  The label is used
  by the Positioner widget and API calls.
* ``liveUpdate`` — useful for a KDC because moves may be asynchronous;
  when true, the Positioner controller periodically refreshes the
  displayed position.

**Jog API**

Supported.  ``jog_start(axis, sign)`` starts a continuous move in the
direction of ``sign``; ``jog_stop(axis)`` stops it and refreshes the
cached position.

**Vendor library**

``thorlabs_apt_device.devices.kdc101.KDC101`` from
``thorlabs-apt-device``.  If the package or device is unavailable the stage
is left absent: reported not connected, every command refused with its name
(nothing is silently ignored), and reconnectable from Hardware status. A
reconnect re-reads the position and never homes or moves.

**Source**

`KDC101PositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/KDC101PositionerManager.py>`_


KinesisStageManager
===================

Thorlabs MLS203 two-axis motorized stage driven via the Kinesis stack.

The ``imswitch-device-thorlabs`` example plugin ships this manager too, as
``thorlabs.kinesis-stage`` with the alias ``KinesisStageManager``.  When
that plugin is installed, a setup naming ``KinesisStageManager`` loads the
plugin's class instead of this one, and a warning in the log says so; see
:doc:`plugins`.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "MLS203": {
            "managerName": "KinesisStageManager",
            "managerProperties": {
                "serial": "12345678",
                "scale": "MLS203",
                "isRackSystem": true,
                "homeOnInit": false,
                "driverUnitsPerPositionUnit": 1.0
            },
            "axes": ["X", "Y"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 18 48
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``serial``
     - str
     - **required**
     - Kinesis serial number of the device.
   * - ``scale``
     - str
     - ``"MLS203"``
     - Stage scale identifier passed to the pylablib driver.
   * - ``isRackSystem``
     - bool
     - ``true``
     - Whether the device is rack-mounted.
   * - ``homeOnInit``
     - bool
     - ``false``
     - If true, home both axes during construction.
   * - ``driverUnitsPerPositionUnit``
     - float
     - ``1.0``
     - Conversion factor between ImSwitch position units and the raw values
       accepted/reported by the pylablib driver. Keep at ``1.0`` when pylablib
       recognizes the stage scale. Set only when pylablib falls back to raw
       internal units.

**PositionerInfo fields used**

* ``axes`` — used to seed initial positions and to iterate at homing
  time.  Axis labels must be ``"X"`` or ``"Y"``; mapped to channels
  1 and 2 by ``_axis_to_channel`` (otherwise ``ValueError``).

**Axes**

Two-axis (X/Y).  Axis labels are validated at use time by
``_axis_to_channel``; ``len(axes)`` is not validated explicitly.

**Jog API**

Supported.  Defines ``jog_start(axis, sign)`` and ``jog_stop(axis)``;
both delegate to the pylablib continuous-jog API.

**Shutdown behavior**

Leave ``resetOnClose`` off (the default) for Kinesis stages unless the setup
explicitly requires returning both axes to zero during shutdown. The generic
positioner controller resets the positioners with ``resetOnClose=true`` by
calling ``setPosition(0, axis)`` for every axis before the manager connection
is closed.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.kinesisstage.KinesisStage``
(wrapper around ``pylablib``), lazy-imported inside ``_getStageObj``.
On any exception the manager logs a warning and substitutes
``MockKinesisStage`` from the same module for headless operation.

**Source**

`KinesisStageManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/KinesisStageManager.py>`_


LeicaDMIZPositionerManager
==========================

Leica DMI objective Z focus drive exposed as a single-axis positioner over
the shared Leica DMI RS-232 hardware interface.  Stand and accessory controls
use ``LeicaDMIStandManager`` through the ``microscopeStand`` setup section.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "LeicaDMI-Z": {
            "managerName": "LeicaDMIZPositionerManager",
            "managerProperties": {
                "rs232device": "LeicaCOM",
                "calibCsvPath": "C:/calib/leica_z.csv"
            },
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 18 48
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``rs232device``
     - str
     - **required**
     - Name of the RS-232 channel registered in ``rs232sManager``.
       Subscripted via ``managerProperties['rs232device']``.
   * - ``calibCsvPath``
     - str
     - *(optional)*
     - Path to a calibration CSV used by the shared Leica DMI hardware
       interface to build look-up tables.  The positioner requires a usable
       micrometre conversion, either from calibration or from the stand's
       hardware-reported conversion factor.

**PositionerInfo fields used**

* ``managerProperties['rs232device']`` and (optionally)
  ``managerProperties['calibCsvPath']``.
* ``axes`` must contain exactly one axis.  The example uses ``"Z"``.
* Standard ``PositionerManager`` fields such as ``forPositioning`` and
  ``forScanning`` are initialised by the base class.

**Axes**

Exactly one axis.  ``move``, ``setPosition`` and ``get_abs`` accept
``None``, axis index ``0`` or the configured axis label.

**Jog API**

Not supported.

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` - used to create or reuse the shared
  Leica DMI hardware interface.
* ``imswitch.imcontrol.model.interfaces.LeicaDMICommands_private`` - private
  command definitions loaded by ``createLeicaDMIHardware``.  If the
  private command file, RS-232 channel or Z conversion is unavailable, the
  manager remains unavailable and reports ``connectionError``.

**Vendor library**

None in the public manager.  Leica DMI transport details live behind the
shared hardware interface.

**Gotchas**

The manager reports positions in micrometres and deliberately leaves
``resetOnClose`` disabled, so shutdown does not return the microscope focus
drive to zero.

**Source**

`LeicaDMIZPositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/LeicaDMIZPositionerManager.py>`_


MHXYStageManager
================

Marzhauser XY stage driven over RS-232.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "MHXY": {
            "managerName": "MHXYStageManager",
            "managerProperties": {
                "rs232device": "MHCOM"
            },
            "axes": ["X", "Y"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``rs232device``
     - str
     - Name of the RS-232 channel registered in ``rs232sManager``.
       Required (subscripted, no default).

**PositionerInfo fields used**

* ``axes`` — must be exactly ``["X", "Y"]`` (or any 2-element list
  containing both labels); otherwise ``RuntimeError``.

**Axes**

Two-axis only.  Validated in the constructor:
``len(positionerInfo.axes) != 2`` or missing ``"X"``/``"Y"`` raises
``RuntimeError``.

**Jog API**

Not supported.

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` — used for all stage I/O.  If the
  lookup fails the stage raises an error naming the device, unless
  ``useMockOnFailure`` is true (then ``MockRS232Driver`` stands in and
  the status is a reported mock).

**Vendor library**

None — plain-text protocol over RS-232.

**Source**

`MHXYStageManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/MHXYStageManager.py>`_


MockPositionerManager
=====================

In-process mock positioner with no hardware backing.  Useful for
repeating measurements, timelapses, and headless tests.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "MockPos": {
            "managerName": "MockPositionerManager",
            "managerProperties": {},
            "axes": ["X"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

This manager reads no entries from ``managerProperties``.

**PositionerInfo fields used**

* ``axes`` — must have length 1 (otherwise ``RuntimeError``).

**Axes**

Single-axis only.

**Jog API**

Not supported.

**Low-level dependencies**

None.

**Vendor library**

None.

**Source**

`MockPositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/MockPositionerManager.py>`_


NidaqPositionerManager
======================

Analog-controlled positioner driven via NI-DAQ analog out.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "NidaqZ": {
            "managerName": "NidaqPositionerManager",
            "managerProperties": {
                "conversionFactor": 10.0,
                "minVolt": -10.0,
                "maxVolt": 10.0,
                "defaultReferenceVoltage": 0.0
            },
            "analogChannel": 0,
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``conversionFactor``
     - float
     - µm-per-volt scaling.  Voltage written =
       ``position / conversionFactor``.
   * - ``minVolt``
     - float
     - Minimum allowed analog voltage.
   * - ``maxVolt``
     - float
     - Maximum allowed analog voltage.
   * - ``defaultReferenceVoltage``
     - float or null
     - Optional analog voltage used by the explicit open-loop reference
       workflow. If omitted, no default reference target is configured.

``conversionFactor``, ``minVolt`` and ``maxVolt`` are **required**
(subscripted, no defaults); ``defaultReferenceVoltage`` is optional. The Galvo and
Beta scan designers also read ``minVolt`` / ``maxVolt`` of each scanned
positioner and refuse a scan whose signal would leave that range
(*Signal voltages outside scanner ranges*).

The scan layer reads these optional keys from the same ``managerProperties``
(this manager ignores them; they are documented by their readers, not in the
table above):

- ``maxVelocityUmPerUs``, ``maxAccelerationUmPerUs2`` (float): axis limits in
  µm/µs and µm/µs².  Required on an axis that ``GalvoScanDesigner`` sweeps
  smoothly; they also bound the scan-stop ramp and expert scan paths.  Format 1
  called them ``vel_max`` / ``acc_max``.
- ``maxJerkUmPerUs3`` (float): optional jerk limit in µm/µs³ (format 1:
  ``jerk_max``).
- ``smoothScan`` (bool): sweep the axis smoothly (galvo) or step it (``false``
  for a piezo or stage).  Absent: swept unless the device name contains
  ``mock``.
- ``settleTimeS`` (float): seconds the axis needs to settle; every slice of a
  3-D scan starts after it (the longest declaration wins;
  :doc:`../setupinfo-reference`).  Absent, no slice pause.
- ``returnToCenterAfterScan`` (bool), ``returnToCenterAfterScanAxis`` (str):
  move the axis back to its centre when a scan ends (default ``false``; axis
  default: the positioner's first axis).

**PositionerInfo fields used**

* ``axes`` — must have length 1 (otherwise ``RuntimeError``).
* ``analogChannel`` is consumed indirectly via the NI-DAQ manager
  (this manager itself only reads ``managerProperties`` and ``axes``).

**Axes**

Single-axis only.

**Jog API**

Not supported.

**Low-level dependencies**

* ``nidaqManager`` — used via ``setAnalog`` to drive the analog
  output for this positioner (channel target identified by
  ``self.name``).

**Vendor library**

None directly; all hardware access goes through the NI-DAQ manager.

**Source**

`NidaqPositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/NidaqPositionerManager.py>`_


PIStageManager
==============

Physik Instrumente C-663 XY-stage over USB (daisy-chained), with
optional analog joystick (e.g. C-819.20).

**Setup JSON**

.. code-block:: json

    "positioners": {
        "PIStage": {
            "managerName": "PIStageManager",
            "managerProperties": {
                "device": "C-663.11",
                "usbDescription": null,
                "runtimeTimeoutMs": 500
            },
            "axes": ["X", "Y"],
            "forPositioning": true,
            "forScanning": false,
            "joystick": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 18 48
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``device``
     - str
     - **required**
     - PI controller model identifier (e.g. ``"C-663.11"``).  If
       missing the manager raises ``ValueError``.
   * - ``usbDescription``
     - str or null
     - *(none — auto-detected)*
     - Optional explicit USB description string.  If omitted the
       manager calls ``EnumerateUSB`` and picks the first device
       whose description matches ``device`` (or its prefix before
       the dot).
   * - ``runtimeTimeoutMs``
     - int
     - ``500``
     - Positive runtime command timeout in milliseconds, applied to both
       daisy-chain axes after PI startup completes.

**PositionerInfo fields used**

* ``axes`` — must be exactly two axes named ``"X"`` and ``"Y"``
  (otherwise ``RuntimeError``).
* ``managerProperties`` — for the fields above.

**Axes**

Two-axis only.  Validated in the constructor.

**Jog API**

Not supported (no ``jog_start`` / ``jog_stop``).  The class exposes
its own ``activate_joystick`` / ``deactivate_joystick`` methods plus
a Qt timer that polls joystick buttons for fast/slow speed toggling
and joystick enable/disable.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.pipython.pidevice.GCSDevice``
and ``pidevice.gcs2.gcs2pitools`` (PI Python wrapper bundled with
ImSwitch2), imported at module top.  If USB enumeration or connection fails the stage
is reported not connected: ``move`` / ``setPosition`` raise
``PIStageUnavailableError`` naming the stage until it is reconnected in
Hardware status (a reported mock only with ``useMockOnFailure``).

**Source**

`PIStageManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/PIStageManager.py>`_


PiezoconceptZManager
====================

Piezoconcept Z-piezo over RS-232 (original firmware).

**Setup JSON**

.. code-block:: json

    "positioners": {
        "PiezoZ": {
            "managerName": "PiezoconceptZManager",
            "managerProperties": {
                "rs232device": "PiezoCOM"
            },
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``rs232device``
     - str
     - Name of the RS-232 channel registered in ``rs232sManager``.
       Required.

**PositionerInfo fields used**

* ``axes`` — must have length 1 (otherwise ``RuntimeError``).
* ``managerProperties['rs232device']``.

**Axes**

Single-axis only.

**Jog API**

Not supported.

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` — used for all device I/O via
  ``query()``.  If the lookup fails the manager raises an error naming
  the device, unless ``useMockOnFailure`` is true (then it continues on a
  ``MockRS232Driver``, reported as a mock).

**Vendor library**

None — plain-text protocol (``MOVRZ``, ``MOVEZ``, ``GET_Z``) over
RS-232.

**Source**

`PiezoconceptZManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/PiezoconceptZManager.py>`_


PiezoconceptZManager2
=====================

Piezoconcept Z-piezo over RS-232 (variant the docstring describes as
"Adapted to new Firmware as of 2026").  Same command set as
``PiezoconceptZManager``; differs only in init-time behaviour.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "PiezoZ": {
            "managerName": "PiezoconceptZManager2",
            "managerProperties": {
                "rs232device": "PiezoCOM",
                "rangeUm": [0, 300]
            },
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``rs232device``
     - str
     - Name of the RS-232 channel registered in ``rs232sManager``.
       Required.
   * - ``rangeUm``
     - list[float]
     - Travel range in µm, ``[min, max]``; a single number ``x`` means
       ``[0, x]``.  Moves outside it are refused.  Required for the
       auto-centering step on init, which moves once to
       ``(min + max) // 2``; if missing or if the centering write fails the
       manager logs a warning and continues without centering.

**PositionerInfo fields used**

* ``axes`` — must have length 1 (otherwise ``RuntimeError``).
* ``managerProperties['rs232device']`` and
  ``managerProperties['rangeUm']``.

**Axes**

Single-axis only.

**Jog API**

Not supported.

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` — used for all device I/O via
  ``query()``.  If the lookup fails the manager raises an error naming
  the device, unless ``useMockOnFailure`` is true (then it continues on a
  ``MockRS232Driver``, reported as a mock).

**Vendor library**

None — plain-text protocol over RS-232.

**Source**

`PiezoconceptZManager2.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/PiezoconceptZManager2.py>`_


SQUIDStageManager
=================

SQUID microscope XYZ stage, driven via a SQUID-aware RS-232 manager
that exposes a ``_squid`` attribute with ``move_x_usteps`` /
``move_y_usteps`` / ``move_z_usteps`` methods.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "SQUID": {
            "managerName": "SQUIDStageManager",
            "managerProperties": {
                "rs232device": "SquidCOM"
            },
            "axes": ["X", "Y", "Z"],
            "forPositioning": true,
            "forScanning": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``rs232device``
     - str
     - Name of the RS-232 channel registered in ``rs232sManager``.
       Required.

**PositionerInfo fields used**

* ``axes`` — used to seed the initial-position dict; axis labels
  must be ``"X"``, ``"Y"`` or ``"Z"`` to dispatch in ``move``.

**Axes**

Three-axis (X/Y/Z).  Not validated by length; axis labels are
checked at use time.

**Absolute moves**

The board moves relative only: ``setPosition`` sends the difference to the
tracked position as a relative move (whole microsteps, like ``move``), and
sends nothing when the stage is already there.

**Jog API**

Not supported.

**Low-level dependencies**

* ``rs232sManager[<rs232device>]`` — must expose a ``_squid``
  attribute providing the microstep-move API.  If the lookup fails the
  manager raises an error naming the device, unless ``useMockOnFailure``
  is true (then a ``MockRS232Driver`` carrying a small mock board stands
  in; moves are accepted and logged, and the status is a reported mock).

**Vendor library**

None directly — the SQUID driver lives behind the configured RS-232
manager.

**Source**

`SQUIDStageManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/SQUIDStageManager.py>`_


SmarACTPositionerManager
========================

SmarACT MCS / MCS2 piezo XYZ stage driven via the bundled ``SmarACT``
ctypes wrapper.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "SmarACT": {
            "managerName": "SmarACTPositionerManager",
            "managerProperties": {
                "holdTimeMs": 60000,
                "axisLookupTable": { "X": 0, "Y": 2, "Z": 1 }
            },
            "axes": ["X", "Y", "Z"],
            "forPositioning": true,
            "forScanning": false,
            "resetOnClose": false
        }
    }

**managerProperties**

.. list-table::
   :widths: 24 14 18 44
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``holdTimeMs``
     - int
     - ``60000``
     - Closed-loop hold time in milliseconds after each move, passed
       as the ``holdTime`` argument to ``SA_GotoPositionAbsolute_S``.
   * - ``axisLookupTable``
     - dict[str, int]
     - ``{"X": 0, "Y": 2, "Z": 1}``
     - Mapping from axis label to MCS channel index.

Both are sourced via ``in`` checks on ``managerProperties`` rather
than ``.get(...)``, but they behave as optional with the class-level
defaults shown above.

**PositionerInfo fields used**

* ``managerProperties`` — for ``holdTimeMs`` and ``axisLookupTable``.
* The class hard-codes initial positions to ``{'X': 0, 'Y': 0, 'Z': 0}``
  rather than deriving them from ``positionerInfo.axes``.

**Axes**

Three-axis (X/Y/Z), fixed by the class.

**Jog API**

Not supported.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.SmarACT`` (ctypes wrapper
around the vendor MCS DLL), imported at module top inside
``try/except ImportError: raise`` — meaning the manager module
itself fails to import if the wrapper is unavailable.  The wrapper calls
``ctypes.cdll.LoadLibrary("MCSControl")`` as it is imported; when the
library is not found that raises ``OSError``, which the manager loader
does not catch, so a setup naming this manager fails to start.  No mock
fallback.

**Gotchas**

The class docstring notes: *"The stage will not gracefully exit
when resetOnClose is set to True."*

**Source**

`SmarACTPositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/SmarACTPositionerManager.py>`_


StepBoardPositionerManager
==========================

A positioner on a step board's DAC: a board that speaks the step-engine
protocol (:doc:`step-engine-protocol`), such as the TriggerScope once its
firmware is rewritten to it. In a scan the board's engine
(``StepProtocolScanEngine``, :doc:`scan_engines`) drives it; by hand this
manager sets it through the protocol's ``SET``, between runs.

**Setup JSON**

.. code-block:: json

    "positioners": {
        "Z": {
            "managerName": "StepBoardPositionerManager",
            "managerProperties": {"conversionFactor": 10.0, "minVolt": 0, "maxVolt": 10},
            "analogChannel": "triggerscope/dac0",
            "axes": ["Z"],
            "forPositioning": true,
            "forScanning": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 60
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``conversionFactor``
     - float
     - µm per volt. The engine converts a scan's positions with it too.
   * - ``minVolt``
     - float
     - The lowest voltage a move may command (optional): a move below it
       stops there.
   * - ``maxVolt``
     - float
     - The highest voltage a move may command (optional).

**PositionerInfo fields used**

* ``axes`` -- must have length 1 (otherwise ``RuntimeError``).
* ``analogChannel`` -- the board's ``<engine>/dac<i>``.

**Axes**

Single-axis only. The DAC holds what it was last set to and has no readback:
the tracked position is the one commanded. A board that refuses (it runs a
program, the value is outside its DAC) leaves it unchanged and logs why.

**Low-level dependencies**

* ``scanEngineNamed`` -- the setup's scan engines, looked up when the
  positioner moves (the engines are built after the devices).

**Source**

`StepBoardPositionerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/positioners/StepBoardPositionerManager.py>`_
