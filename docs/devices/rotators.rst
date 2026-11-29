**********************
Rotators — reference
**********************

This page documents every ``RotatorManager`` implementation in
ImSwitch2.  For each manager you get the setup-file JSON it expects,
field-by-field, plus any required low-level managers and vendor
libraries.

For the manager-writing-side perspective see
:doc:`/adding-device-support`; to wrap a driver from another project see
:doc:`/how-to/port-from-third-party`.

**Vendor libraries.**  The ``hardware`` extra (``pip install -e
".[hardware]"``, see :doc:`../installation`) installs ``pylablib``, which
the Kinesis and Elliptec rotators use.  The Standa XIMC library comes from
the vendor's installer.


How rotators are configured
===========================

Rotators live under the top-level ``"rotators"`` dict in your setup
JSON. Each entry uses ``RotatorInfo`` (a subtype of ``DeviceInfo``).
The vendor-specific fields are ``managerName`` and ``managerProperties``.
Optional named positions and tolerance are shared by all rotators.  ``analogChannel`` and
``digitalLine`` are present in the dataclass but ignored — leave them
out (or ``null``) for rotators.

.. code-block:: json

    "rotators": {
        "<your_rotator_name>": {
            "managerName": "<one of the classes below>",
            "managerProperties": { "...": "..." }
        }
    }


Named positions
===============

Optional ``namedPositions`` maps stable IDs to labels and angles in native
hardware degrees. ``positionToleranceDeg`` defaults to 0.1. Angles must be
finite, labels unique and tolerance intervals non-overlapping. Example only
(not measured calibration):

.. code-block:: json

    "positionToleranceDeg": 0.1,
    "namedPositions": {
        "h": {"label": "Horizontal", "angleDeg": 12.5},
        "v": {"label": "Vertical", "angleDeg": 102.5}
    }

Use the Rotator header menu to save a fresh physical angle, update, rename
or delete the selected position. Buttons distinguish the last selected ID
from the position actually reached. Right-click a button to select it without
movement. Edits are stored in the active setup file without restarting.
Mock readback cannot be used to calibrate or verify physical positions.
Set Zero may change the angular reference; the GUI warns before proceeding,
and saved angles are not automatically modified.

The widget starts in Focused View when at least one named position is
configured. Focused View shows the device name and normal-height named-position
buttons that wrap as the dock narrows. The measured angle and refresh icon
(fresh read only) are shown in Full View, in a fixed two-line arrangement.
Devices without positions retain their readback, manual controls and calibration
menu in either view. Full View exposes manual controls for all devices, with step and
target angle spin boxes and capability-dependent advanced controls. If no
named positions exist, Focused View is unavailable and attempting to enter
it displays an explanatory warning. Switching views never moves hardware
or changes entry values. Stop remains accessible during continuous rotation.

Legacy ``managerProperties.workflowPresets`` (or ``workflow_presets``) with
``h_deg``/``v_deg`` or ``h``/``v`` entries remain workflow-only and never
create named-position buttons. If an explicit named ID ``h`` or ``v`` exists,
the corresponding workflow alias uses that calibration; otherwise it uses
configured legacy angles (including legacy defaults for missing entries).
Without legacy settings, old 0/90-degree defaults apply only when the named
map is absent; explicit maps missing an alias fail. Generic named-ID moves
never fall back to legacy angles.
Workflow overrides remain independent. The facade also provides
``move_to_position(position_id)``; scripts can use
``getRotatorNamedPositions``, ``getCurrentRotatorNamedPosition`` and
``setRotatorNamedPosition``. Named moves require real hardware and readback.


Setup Modes
===========

Use Customize in the Setup Mode Manager to select each rotator's Position,
Step and (where supported) Speed independently. Step and Speed restore manual
entry values only. Position is a single control with two binding types:

* **Follow preset** stores a stable named-position ID and resolves its latest
  calibrated angle when applied. Renaming or recalibrating that ID does not
  require editing the setup mode.
* **Fixed angle** stores an absolute angle in the rotator's native coordinate
  system, independent of named-position calibration. Rotators without named
  positions can use this binding too.

Capture current uses physical readback: a unique named match defaults to
Follow preset, otherwise the measured angle is stored as Fixed. Updating a
saved Follow binding preserves its ID; updating a Fixed binding captures the
current measured angle. If the measurement is unavailable, an existing binding
is retained with a warning. Editing a saved binding does not move hardware.

Only explicit Setup Mode application moves rotators; startup restoration and
legacy step/speed-only modes remain passive. Position moves are verified using
``positionToleranceDeg``. Missing named positions, unavailable devices or
unverified movement produce warnings without substituting another target or
blocking later components. The normal Setup Mode warning suppression affects
presentation only. Smart microscopy still treats hardware-critical warnings as
failures and rechecks physical state before skipping a repeated position mode.

Rotators are applied in the beam-path priority band, before excitation settings.
Existing illumination may remain active during rotation: this ordering is not
an optical interlock. Use appropriate physical operating conditions.


StandaRotatorManager
====================

Standa-branded motorized rotation mounts (e.g. 8SMC5 controller).

**Setup JSON**

.. code-block:: json

    "rotators": {
        "myRotator": {
            "managerName": "StandaRotatorManager",
            "managerProperties": {
                "motorListIndex": 0,
                "ximcLibLocation": "C:/Program Files/XIMC/ximc",
                "stepsPerTurn": 200,
                "microstepsPerStep": 256
            }
        }
    }

**managerProperties**

.. list-table::
   :widths: 25 12 63
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``motorListIndex``
     - int
     - Index of the device in the XIMC-enumerated motor list.  ``0`` for the first detected device.
   * - ``ximcLibLocation``
     - str
     - Filesystem path to the bundled XIMC vendor library.  Often a network drive — if the path becomes unreachable the manager falls back to the mock.
   * - ``stepsPerTurn``
     - int
     - Full motor steps per 360° (e.g. 200 for a 1.8°/step motor).
   * - ``microstepsPerStep``
     - int
     - Microstep subdivision.  Total counts per turn = ``stepsPerTurn × microstepsPerStep``.
   * - ``useMockOnFailure``
     - bool
     - Optional, default ``false``: install a simulation when the library or controller cannot be opened, instead of leaving the mount not connected (the default: the error shows in Hardware status, Reconnect brings it back). libximc's own virtual controller (opened when no controller is found) counts as not connected.

The first four fields are **required**; no defaults.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.standamotor.StandaMotor`` (bundled
ImSwitch2 wrapper around XIMC).  Lazy-imported.  If the import or
``StandaMotor`` construction fails (commonly: ``ximcLibLocation``
unreachable network drive), the manager falls back to
``MockStandaMotor`` for headless operation.

**Source**

`StandaRotatorManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/rotators/StandaRotatorManager.py>`_


KinesisRotatorManager
=====================

Thorlabs K10CR1 motorized rotation mounts driven via the Kinesis stack.

**Setup JSON**

.. code-block:: json

    "rotators": {
        "K10CR1": {
            "managerName": "KinesisRotatorManager",
            "managerProperties": {
                "snr": "55000194",
                "unitsPerDegree": 136533.33,
                "homeOnInit": false
            }
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 12 14 52
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``snr``
     - str
     - **required**
     - Kinesis serial number printed on the device (e.g. ``"55000194"``).
   * - ``unitsPerDegree``
     - float
     - ``136533.33``
     - Encoder counts per degree.  Override only if your firmware revision drifts from the stock K10CR1 value.
   * - ``homeOnInit``
     - bool
     - ``false``
     - If true, home the motor at startup before reading the initial position.
   * - ``useMockOnFailure``
     - bool
     - ``false``
     - When the hardware cannot be opened, install a simulation instead of leaving the device not connected (the default: the error shows in Hardware status, commands are refused, Reconnect brings it back).

**Low-level dependencies**

None.

**Vendor library**

``pylablib.devices.Thorlabs.KinesisMotor`` (lazy via the
``imswitch.imcontrol.model.interfaces.kinesisrotator`` wrapper).  On
import failure or hardware connect failure, the manager substitutes
``MockKinesisMotor`` — a stateful in-process mock that supports the
same ``move_to`` / ``move_by`` / ``get_position`` API.

**Source**

`KinesisRotatorManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/rotators/KinesisRotatorManager.py>`_


ElliptecRotatorManager
======================

Thorlabs ELL14 / ELL14K Elliptec rotation mounts.

The Elliptec wire protocol is **multidrop** — multiple rotators share
one COM port distinguished by ``address``.  The manager uses a
refcounted, per-port shared-bus singleton so multiple
``ElliptecRotatorManager`` instances on the same ``port`` cooperate
safely.  When the last instance is finalized the bus is closed.

**Setup JSON (two rotators on one port)**

.. code-block:: json

    "rotators": {
        "HWP": {
            "managerName": "ElliptecRotatorManager",
            "managerProperties": {
                "port": "COM20",
                "address": 0,
                "homeOnInit": false
            }
        },
        "QWP": {
            "managerName": "ElliptecRotatorManager",
            "managerProperties": {
                "port": "COM20",
                "address": 1,
                "homeOnInit": false
            }
        }
    }

**managerProperties**

.. list-table::
   :widths: 18 18 14 50
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``port``
     - str
     - **required**
     - Serial port (e.g. ``"COM20"`` on Windows, ``"/dev/ttyUSB0"`` on Linux).
   * - ``address``
     - int
     - **required**
     - Elliptec bus address.  Each device on the same ``port`` MUST have a unique address.
   * - ``scale``
     - str or float
     - ``"stage"``
     - ``pylablib`` scale parameter.  Leave at ``"stage"`` unless you're driving a non-standard device.
   * - ``homeOnInit``
     - bool
     - ``false``
     - If true, home this rotator at startup when it answers (uses the bus lock; safe to set on multiple devices). A reconnect never homes.
   * - ``useMockOnFailure``
     - bool
     - ``false``
     - A mount that does not answer is reported **not connected**: moves are refused with its name and a reconnect from Hardware status re-reads the positions without moving anything. ``true`` runs a reported mock that moves virtually.

**Low-level dependencies**

None.  The shared bus is internal to the manager — no
``lowLevelManagers`` entry needed.

**Vendor library**

``pylablib.devices.Thorlabs.ElliptecMotor`` (lazy via the
``imswitch.imcontrol.model.interfaces.elliptecbus`` wrapper).  If the
real bus fails to open, the mounts are reported not connected and refuse
moves; with ``useMockOnFailure`` the shared bus keeps virtual per-address
positions instead — a stateful simulator suitable for headless / CI use,
reported as a mock.

**Gotchas**

* Per-address moves are serialized through the bus lock — concurrent
  ``move_abs`` calls on different addresses will queue, not parallelize.
* Elliptec NAKs under bus contention; the manager retries up to 5 times
  per move before raising.  If you see frequent retries in the logs,
  reduce concurrent traffic on the bus.

**Source**

`ElliptecRotatorManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/rotators/ElliptecRotatorManager.py>`_
