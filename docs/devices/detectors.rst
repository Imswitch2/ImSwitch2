***********************
Detectors — reference
***********************

This page documents every ``DetectorManager`` implementation that ships
with ImSwitch2.  For each manager you get the setup-file JSON it expects,
field-by-field, plus any required low-level managers and vendor
libraries.  Detectors that come from plugin packages — the Zurich
Instruments lock-in (``zhinst.lockin-demod``), the Thorlabs TSI camera
(``thorlabs.tsi-camera``) and The Imaging Source IC4 camera
(``tis.camera-ic4``) — are described in :doc:`plugins`.

**Simulation.**  Every device takes one setting beside ``managerName``:
``"simulate": "off"`` (the hardware or nothing: a device that cannot be
reached is shown as not connected, its commands are refused, and Reconnect
in Hardware status brings it back), ``"onFailure"`` (the hardware, and a
simulation when it cannot be reached, reported as such) or ``"always"`` (the
simulation; no hardware is touched). Leaving it out means ``"off"``, except for the cameras that need their sensor size when they are built (``AVManager``, ``HamamatsuManager``, ``PhotometricsManager``, ``PiCamManager``, ``TISManager``, ``ThorCamTSIManager``): their default is ``"onFailure"``, so a camera that cannot be opened is replaced by its mock until Reconnect finds it. For the APD and PMT counters ``"always"`` runs the mock counter even when a DAQ is present; with a simulated NI-DAQ they simulate anyway.
Setup files written for ImSwitch2 0.4.0 or earlier spelled this per manager
(``useMockOnFailure``, ``simulation``, ``simulation_mode``, ``mockermode``, a
``MOCK_`` serial or port, a ``"mock"`` camera index); those files are read
as before and converted when they are loaded, see :doc:`/setup-format`.

For the manager-writing-side perspective see
:doc:`/adding-device-support`; to wrap a driver from another project see
:doc:`/how-to/port-from-third-party`.

**Vendor libraries.**  The ``hardware`` extra (``pip install -e
".[hardware]"``, see :doc:`../installation`) installs ``nidaqmx``,
``pylablib``, ``pyvisa`` / ``pyvisa-py`` and ``microscope``.  No camera SDK
is in it: ``pyvcam`` (Photometrics), the Swabian ``TimeTagger`` package,
``thorlabs_tsi_sdk`` and the Hamamatsu DCAM and TIS drivers come from the
vendors' installers (see *Vendor SDKs (not installed by pip)* in
:doc:`../installation`).  What a manager does when its library is missing
is given in its **Vendor library** section.


How detectors are configured
============================

Detectors live under the top-level ``"detectors"`` dict in your setup
JSON.  Each entry uses the
``DetectorInfo`` shape (``imswitch.imcontrol.model.SetupInfo``), which
extends the generic ``DeviceInfo`` with two role flags.  Across every
manager in this category the consumed ``DetectorInfo`` fields are:

* ``managerName`` — selects which class below to instantiate.
* ``managerProperties`` — the per-manager kwargs documented below.
* ``forAcquisition`` (default ``false``) — read by the base
  ``DetectorManager`` and used by controllers (Image, Recording,
  Settings, View, Tiling, BFTimelapse and the event-triggered EtMonalisa,
  EtSTED and EtSnouty) to decide whether this detector participates in
  normal acquisition / recording.
* ``forFocusLock`` (default ``false``) — read by the base
  ``DetectorManager``; flags the detector as the focus-lock camera.

* ``colormap`` (default ``null``) — read by the Image controller: the napari
  colormap the detector's live layer starts with (``"red"``, ``"hot"``, …).
  ``null`` is ``grayclip`` whatever the detector is called.

* ``displayRotation`` (``0``/``90``/``180``/``270``), ``displayFlipX``,
  ``displayFlipY`` (default ``null``: no rotation, no flip) — the orientation of
  the live image, read by the Image controller (and the controllers that map
  display coordinates back to camera pixels). Top-level fields of the detector
  entry, for every detector kind, not manager properties; display only.
  Format 1 files kept them in ``managerProperties`` and are upgraded on load.

At least one of ``forAcquisition`` / ``forFocusLock`` MUST be ``true``,
otherwise the base class raises ``ValueError`` at construction time.

The ``analogChannel`` and ``digitalLine`` fields inherited from
``DeviceInfo`` exist in the dataclass but no detector manager reads
them — leave them out (or ``null``).

.. code-block:: json

    "detectors": {
        "<your_detector_name>": {
            "managerName": "<one of the classes below>",
            "managerProperties": { "...": "..." },
            "forAcquisition": true,
            "forFocusLock": false
        }
    }


Camera pixel size
-----------------

Every camera manager accepts ``cameraPixelSizeUm`` in its
``managerProperties``.  This is the *optically effective* pixel size at
the sample plane — the physical sensor pitch divided by the total
magnification — in micrometers, **not** the sensor pitch itself.  It is
exposed at runtime as the ``Camera pixel size`` detector parameter and is
what calibrates recorded files (OME ``PhysicalSize``, Fiji
``element_size_um``), the napari layer scale, scale bars, tiling and
stitching.  Scan-driven detectors (APD, PMT, TimeTagger) ignore it and
derive their pixel size from the scan step instead.

.. code-block:: json

    "managerProperties": { "cameraPixelSizeUm": 0.082 }

Omitting the key falls back to 0.15 µm, and a warning at startup says
that this placeholder will go into recordings.  A misspelled key
(``camerapixelsizeum``) or an unparseable value (``"0,082"`` — a decimal
comma) also falls back to 0.15 µm, with a warning naming the mistake.  A
read-only ``Camera pixel size source`` parameter next to the pixel size
records where the value came from: ``setup file``, ``assumed default``, or
``user`` once the value has been edited at runtime.

**The setup file wins over saved widget state.**  When
``cameraPixelSizeUm`` is set, the parameter is treated as instrument
calibration owned by the config: it is neither written into
``imcontrol_widget_states`` nor restored from it, so editing the setup
file takes effect on the next start.  Without the key the value is an
editable runtime setting like any other and does round-trip through
state persistence.


APDManager
==========

Avalanche photodiode wired to a counter input on a National
Instruments DAQ card.  Image is built up sample-by-sample during a
scan driven by ``NidaqManager``.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "APD": {
            "managerName": "APDManager",
            "managerProperties": {
                "terminal": "PFI0",
                "ctrInputLine": 0,
                "deviceName": "Dev1"
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 20 12 18 50
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``terminal``
     - str
     - **required**
     - Physical input terminal on the NI DAQ that the APD pulse train is wired to (e.g. ``"PFI0"``).
   * - ``ctrInputLine``
     - str or int
     - **required**
     - Counter that the physical terminal is connected to.  If an int ``N`` is given it is expanded to ``"<deviceName>/ctr<N>"``; otherwise the string is used verbatim.
   * - ``deviceName``
     - str
     - ``"Dev1"``
     - NI-DAQ device prefix used when ``ctrInputLine`` is given as an int.
   * - ``liveUpdateIntervalMs``
     - float
     - ``50.0``
     - Minimum wall-clock gap between live-preview redraws during a scan (50 ms = 20 Hz).  The image is filled in line by line, but pushing every line to the viewer floods the GUI on fast scans; this bounds the redraw rate independently of line rate and image size.  Raise it if the GUI still lags on a very fast rig, lower it for a more fluid preview on slow scans.  It is also the least a driver read fetches: the counter is read in chunks of one interval of samples, not line by line (a 1 µs pixel makes lines of half a millisecond); ``0`` reads line by line.  Does not affect acquired or recorded data: the counts are the same either way.
   * - ``mockPhotonCountMean``
     - float
     - ``800.0``
     - Mean photon count of a pixel at a 10 µs dwell generated by the mock counter: a count rate (800 is 80 counts per µs), so a longer dwell counts proportionally more.
   * - ``mockPhotonCountMax``
     - int
     - ``5000``
     - Upper clip of the mock photon count, a pixel at a 10 µs dwell (at least 1): a count rate as well, so it does not flatten a long dwell's counts.
   * - ``mockRandomSeed``
     - int or null
     - ``None``
     - Seed of the mock counter's random generator, for reproducible mock scans.
   * - ``mockSample``
     - object or null
     - ``None``
     - Simulation only: image a virtual sample instead of uniform noise. ``{"axes": {"<x device>": <µm per V>, "<y device>": <µm per V>}, "seed": 0}`` names the scanners whose waveforms move the beam across the sample's x and y, each with its positioner's ``conversionFactor``. On a simulated Time Tagger rig, ``"timeTaggerSample": "<preset>"`` images the card's own sample instead (its ``timeTagger.mockSample`` preset, drawn on the scan's pixel grid): the same structure, in the same pixels, as the FLIM image of the scan. The mean count is ``mockPhotonCountMean`` times the brightness under the beam, at a 10 µs dwell and in proportion to the dwell. An axis the scan does not sweep reads as 0 µm. Optional: ``preset`` (``cells``, ``filaments``, ``beads``, ``resolution``), ``psfFwhmUm``, ``zAxis``/``focusUm``/``rayleighRangeUm`` (defocus), ``excitation`` (lasers whose TTL or on/off state and power light the sample), ``saturationPower``/``scatterBackground`` (how the fluorophores and background answer the power), ``bleachHalfLifeS`` and ``darkCountRate``; ``image`` (a shipped or user virtual sample instead of the preset), ``modality`` (``confocal`` or ``sted``, with ``depletion`` lasers and the STED keys), ``fluorophore``, ``detectionBandNm`` and ``deadTimeNs``; see :doc:`../virtual-microscope`.

**Low-level dependencies**

* ``nidaqManager`` — required.  The manager connects to its
  ``sigScanBuilt`` and ``sigScanStarted`` signals to drive image
  acquisition during scans.

**Line-step scans**

When the Advanced scanning widget runs a scan with more than one line step,
each physical line is scanned once per step and the manager keeps the steps
as a separate axis: the frame handed to the recording is
``(1, S, Ny, Nx)`` — saved as ``(T, C, Y, X)``, one channel per line step.
``PMTManager`` records line steps the same way; only its live view sums
them.

**Vendor library**

None directly imported by this module.  All NI-DAQ traffic flows
through ``nidaqManager``.  ``matplotlib.pyplot`` is imported at module
top for the debug-plot path.

**Source**

`APDManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/APDManager.py>`_


AVManager
=========

The no-hardware camera. It serves synthetic frames from ``MockCameraTIS``:
no video driver is bundled (the Allied Vision interface this manager once
wrapped was removed upstream in 2022), so every ``index`` loads the
mock. The shipped no-hardware setups use it, and its model name says *mock*
so that a recording made from it cannot be mistaken for a real camera's.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "AVCam": {
            "managerName": "AVManager",
            "managerProperties": {
                "index": 0,
                "cameraSettings": {
                    "exposure": 10000,
                    "gain": 1
                }
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 64
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``index``
     - int or str
     - Accepted for compatibility (default ``0``); no Allied Vision driver is bundled, so every value opens the mock. Format 1 files wrote ``"mock"`` here; that is read as ``"simulate": "always"``.
   * - ``cameraSettings``
     - dict
     - Dictionary of camera property name → value pairs applied via ``setPropertyValue`` at startup; the mock accepts and ignores them.
   * - ``mockSample``
     - dict or null
     - Simulation only: the mock camera images a virtual sample (a preset or a shipped or user ``image``) through a camera modality -- ``widefield`` (default), ``sim``, ``smlm`` or ``lightsheet`` -- its field moved by the ``stage`` positioners and lit by the ``excitation`` lasers as the Laser widget sets them, with the camera's noise. See :doc:`../virtual-microscope`. ``None`` serves synthetic noise.
   * - ``mockRandomSeed``
     - int or null
     - Simulation only: seed of the ``mockSample`` frames' camera noise and blinking, for reproducible mock recordings. ``None`` draws fresh noise every run.
   * - ``mockSensorSizePx``
     - [int, int]
     - Simulation only: the mock camera's full chip, ``[width, height]`` in pixels (the field of view is this times ``cameraPixelSizeUm``). Default ``[800, 800]``; the widefield demo uses ``[1024, 1024]``.

``cameraSettings`` is **required**; ``mockSample`` and ``mockRandomSeed`` default to ``null``, ``mockSensorSizePx`` to ``[800, 800]``.

**Low-level dependencies**

None.

**Vendor library**

None. ``imswitch.imcontrol.model.interfaces.tiscamera_mock.MockCameraTIS``
is the only camera this manager can construct.

**Source**

`AVManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/AVManager.py>`_


.. _hamamatsu-manager:

HamamatsuManager
================

Hamamatsu sCMOS cameras driven through the DCAM API.  The Settings widget
gets an **Advanced** tab with editable DCAM properties, described under
:ref:`Advanced Properties tab <advanced-properties-tab>`.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "OrcaFlash": {
            "managerName": "HamamatsuManager",
            "managerProperties": {
                "index": 0,
                "cameraSettings": {
                    "exposure_time": 0.01,
                    "readout_speed": 2
                }
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 64
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``index``
     - int or str
     - Index of the camera in the DCAM-enumerated list (0-based). Used directly when no identity is supplied, or as a fallback when identity matching fails. ``"simulate": "always"`` uses the mock even when an identity is supplied; format 1 files that wrote ``"mock"`` / ``"mock-512"`` here are upgraded to ``"simulate": "always"`` and the index removed (exactly ``"mock"`` becomes ``"mockSensorSizePx": [2048, 2048]``, other ``"mock-..."`` values size the mock from ``cameraSettings``).
   * - ``cameraModel``
     - str
     - Optional exact DCAM model name, e.g. ``"C13440-20CU"``.
   * - ``serial``
     - str
     - Optional DCAM camera ID/serial number, e.g. ``"001234"`` or ``"S/N: 001234"``. Use a string to preserve leading zeros.
   * - ``cameraSettings``
     - dict
     - Dictionary of DCAM API property name → value pairs applied via ``setPropertyValue`` at startup.
   * - ``mockSensorSizePx``
     - [int, int]
     - Simulation only: ``[width, height]`` of the mock camera's sensor in pixels. Absent: sized from ``cameraSettings`` (``image_width``/``image_height`` or the ``subarray_*`` extent), else 2048 x 2048.
   * - ``mockSample``
     - object or null
     - Simulation only (mock camera on a simulated NI-DAQ): the frames show the virtual sample under a square MoNaLISA foci lattice fixed on the camera, the sample moved by the stage position the scan waveforms give at each camera trigger. ``{"axes": {"<x device>": <µm per V>, "<y device>": <µm per V>}, "latticePeriodUm": 0.72, "seed": 0}``; each axis carries its positioner's ``conversionFactor``. Optional: the point-scan keys (``preset``, ``image``, ``zAxis``, ``bleachHalfLifeS``), ``excitation`` (readout lasers, with ``saturationPower``/``scatterBackground``), ``switching`` (ON/OFF lasers, RESOLFT), ``excitationFwhmUm``, ``spotSigmaUm``, ``peakCounts``, ``offsetCounts``, ``readNoiseCounts`` and ``electronsPerCount`` (photoelectrons per count), ``fatigueCycles`` and ``fatigueOnDose`` (RSFP fatigue per cycle and per ON e-fold); ``image`` (a shipped or user virtual sample, such as ``omp25``) and ``axialFwhmUm`` (the axial response for a sample in planes); see :doc:`../virtual-microscope`. With a camera ``modality`` (``widefield``, ``sim``, ``smlm``, ``lightsheet``) the frames instead show the sample as a camera images it, with the camera keys of the virtual microscope (``excitation``, ``peakCounts``, ``detectionBandNm``, ``fieldRotationDeg``, ``fieldOffsetUm``, ``events`` -- transient spots, as in the etSTED demo). Without it the mock frames are uniform noise.
   * - ``mockRandomSeed``
     - int or null
     - Simulation only: seed of the ``mockSample`` frames' camera noise, for reproducible mock recordings.  ``None`` draws fresh noise every run.

``cameraSettings`` is **required**, along with at least one nonempty selector:
``index``, ``cameraModel`` or ``serial``.
The index can be omitted or left blank for identity-only selection;
``mockSample`` and ``mockRandomSeed`` default to ``null``.
Both identity fields default to an empty string (disabled). At startup and
reconnect, ImSwitch reads the current DCAM inventory before opening the camera.
If one or both identity fields are set, it requires a unique match of all
supplied fields (case-insensitive, with surrounding whitespace ignored).
What happens when the identity does not match:

.. list-table::
   :widths: 34 66
   :header-rows: 1

   * - Configured
     - If no single camera matches
   * - ``cameraModel`` and/or ``serial``, with ``index``
     - The camera at the list index is opened (*Camera list index
       (fallback)*). A model-only selection logs one warning and shows the
       fallback in Hardware Status. When a **serial number** was configured,
       the camera at the index may be a different physical camera than the
       one the setup describes, so ImSwitch warns loudly, see below. The
       same holds when the driver reports no camera IDs at all: the serial
       cannot be checked, and the camera at the index is opened with the same
       warning.
   * - ``cameraModel`` and/or ``serial``, no index
     - The usual mock fallback.

If opening the selected camera fails, the usual mock fallback applies. DCAM
may expose a bus-specific ID rather than a serial on some models; the
configured value is compared with whatever the camera reports, with or without
the ``S/N:`` prefix. These rules apply to startup, to individual reconnects
and to the shared reconnect of several cameras.
``scripts/diagnostics/hamamatsu_cam_order.py`` (Windows, with ImSwitch closed)
prints each connected camera's list index, model and camera ID, which is what
to put in these fields.

**Warning when the configured serial number is not found.** The detector runs
(it is neither an error nor a mock), but frames recorded from it may come from
another physical camera than the one the setup names. This is shown in three
places:

- The log: one ``WARNING`` line per detector, at start-up and at every
  reconnect that falls back, naming the detector, the serial (and model) the
  setup asked for, that it was not found (or that the driver reports no camera
  IDs, so it could not be checked), the camera opened instead (list index,
  model and serial as the driver reports them, or "not reported by the
  driver"), that its frames are recorded under the detector's name, and what to
  do (check power and cable, or correct ``serial``).
- Hardware status and the start-up notice: the detector is listed as
  *Connected, with a warning* (orange) with the same text, separate from
  "mock" and "not connected". It stays usable.
- The recording metadata: ``Detector:<name>:Camera serial`` holds the serial
  of the camera that was actually opened, ``Configured serial`` the one the
  setup names, and ``Serial mismatch`` is ``True`` when they differ. See
  :doc:`../Hdf5datafile`.

With multiple real-intended Hamamatsu detectors configured, Reconnect in
Hardware Status asks for confirmation and then closes all of their backends,
resets DCAM once and restores the current runtime camera settings. Stop live
acquisition, scans and recording before doing this. Explicit mock cameras are
excluded. Cameras are assigned uniquely: configured identity first (serial
before model-only), then the last successfully connected serial remembered
in memory, then an unclaimed configured index only when no reliable previous
serial exists. A model-only match must not substitute a different known serial.
Missing cameras or unresolved conflicts fall back to mock; successful peers
remain connected. No configuration is written, and acquisition remains stopped.
Single-real-camera recovery retains the existing individual reconnect path.
Hardware Status shows the actual connection method, resolved index, model and
DCAM camera ID (when available), including warnings for index fallback. The
information is cached on connection/reconnection, not queried by the status UI.

When Config Studio is opened from a running ImSwitch, select the Hamamatsu
camera in the setup actually loaded by that session. **Use detected identity**
can populate its model and serial number from the cached connected-camera
identity. The action retains the list index, asks before replacing nonempty
identity fields, and does not change the running camera or write to disk.
Review the fields, use Apply Changes, then Save as usual. Only an explicitly
serial-labelled DCAM camera ID (``S/N: ...``) is imported as a serial number;
other camera IDs remain visible in Hardware Status. No unavailable field is
cleared by the import.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.hamamatsu.HamamatsuCameraMR`` is
lazy-imported inside ``_getCameraObj``.  On failure the manager
substitutes ``MockHamamatsu`` from
``imswitch.imcontrol.model.interfaces.hamamatsu_mock``.

**Source**

`HamamatsuManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/HamamatsuManager.py>`_


PMTManager
==========

Photomultiplier tube on an analog input of a National Instruments DAQ
card.  Image is built during a scan driven by ``NidaqManager``.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "PMT": {
            "managerName": "PMTManager",
            "managerProperties": {
                "analogInputLine": 0,
                "deviceName": "Dev1",
                "offsetV": 0.0
            },
            "forAcquisition": true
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
   * - ``analogInputLine``
     - str or int
     - ``None``
     - NI-DAQ analog input line the PMT is wired to.  If an int ``N`` is given it is expanded to ``"<deviceName>/ai<N>"``; otherwise the string is used verbatim.
   * - ``deviceName``
     - str
     - ``"Dev1"``
     - NI-DAQ device prefix used when ``analogInputLine`` is given as an int.
   * - ``aiVoltageMin``
     - float
     - ``-5.0``
     - Lower end of the analog-input range handed to the driver, in volts. Declare the preamp's real swing: a small signal on a wide range wastes ADC resolution. The card coerces the pair up to the nearest range it has.
   * - ``aiVoltageMax``
     - float
     - ``5.0``
     - Upper end of the analog-input range, in volts. A signal above it is clipped flat by the card with no error.
   * - ``offsetV``
     - float
     - ``0.0``
     - Voltage offset subtracted from each sample before being treated as signal.
   * - ``liveUpdateIntervalMs``
     - float
     - ``50.0``
     - Minimum wall-clock gap between live-preview redraws during a scan (50 ms = 20 Hz).  Same meaning as for ``APDManager``, the least a driver read fetches included; never changes acquired data.
   * - ``mockVoltageMin``
     - float
     - ``-5.0``
     - Lower bound of the mock voltage signal; swapped with the maximum if given the wrong way round.
   * - ``mockVoltageMax``
     - float
     - ``5.0``
     - Upper bound of the mock voltage signal.
   * - ``mockVoltageMean``
     - float
     - ``0.0``
     - Mean of the mock voltage signal.
   * - ``mockVoltageNoiseStd``
     - float
     - ``0.5``
     - Standard deviation of the mock signal's noise (clamped at 0).
   * - ``mockRandomSeed``
     - int or null
     - ``None``
     - Seed of the mock source's random generator, for reproducible mock scans.
   * - ``mockSample``
     - object or null
     - ``None``
     - Simulation only: the voltage also follows the virtual sample under the beam, as for ``APDManager`` (same keys, see :doc:`../mock-infrastructure`): ``photonsPerSample`` photons per detector sample at brightness 1 (default ``20``), Poisson-distributed, each adding ``signalVolts / photonsPerSample`` volts (``signalVolts`` default ``1.0``) on top of the noise above.

**Low-level dependencies**

* ``nidaqManager`` — required.  The manager connects to its
  ``sigScanBuilt`` and ``sigScanStarted`` signals to drive image
  acquisition during scans.

**Line-step scans**

As with ``APDManager``, the line steps stay a separate axis in what the
manager hands to a recording: the raw frame is the unsummed
``(1, S, Ny, Nx)`` volume, published once the scan is complete and saved
with one channel per line step.  Only the live view differs: it shows the
steps **summed** into one 2D image.

**Vendor library**

None directly imported by this module.  All NI-DAQ traffic flows
through ``nidaqManager``.  ``matplotlib.pyplot`` is imported at module
top for the debug-plot path.

**Source**

`PMTManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/PMTManager.py>`_


PhotometricsManager
===================

Photometrics cameras driven via the ``pyvcam`` (PVCAM) SDK.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "PhotometricsCam": {
            "managerName": "PhotometricsManager",
            "managerProperties": {
                "index": 0,
                "cameraSettings": {
                    "Set exposure time": 10
                }
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 64
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``index``
     - int
     - Index of the camera in the PVCAM enumeration (read but not used to address the device — the manager opens the first detected camera).
       The string ``"mock"`` selects ``MockPhotometrics`` without trying the SDK.
   * - ``cameraSettings``
     - dict (optional)
     - Dictionary of detector-parameter names (e.g. ``"Set exposure time"``) → values applied via ``setParameter`` after the camera is opened.  If the key is absent no defaults are pushed.

``index`` is **required**; ``cameraSettings`` is optional and
the code checks ``if 'Photometrics' in detectorInfo.managerProperties``
before reading it.

**Low-level dependencies**

None.

**Vendor library**

``pyvcam.pvc`` and ``pyvcam.camera.Camera`` are lazy-imported inside
``_getCameraObj``.  On failure the manager logs a warning and substitutes
``MockPhotometrics`` from
``imswitch.imcontrol.model.interfaces.photometrics_mock``;
``"index": "mock"`` selects that mock directly.

**Source**

`PhotometricsManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/PhotometricsManager.py>`_


PiCamManager
============

Raspberry-Pi camera reached over a network socket (host/port).

**Setup JSON**

.. code-block:: json

    "detectors": {
        "PiCam": {
            "managerName": "PiCamManager",
            "managerProperties": {
                "host": "192.168.1.50",
                "port": 8000,
                "cameraSettings": {
                    "exposure": 10000,
                    "gain": 1
                }
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 64
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``host``
     - str
     - Hostname / IP address of the Pi-camera bridge server.
   * - ``port``
     - int
     - TCP port the bridge is listening on.
   * - ``cameraSettings``
     - dict
     - Dictionary of camera property name → value pairs applied via ``setPropertyValue`` at startup.

``host``, ``port`` and ``cameraSettings`` are **required**; no defaults.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.picamera.CameraPiCam`` is
lazy-imported inside ``_getPiCamObj``.  On failure the manager
substitutes ``MockCameraTIS`` from
``imswitch.imcontrol.model.interfaces.tiscamera_mock``.

**Source**

`PiCamManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/PiCamManager.py>`_


.. _swabian-detector:

SwabianTimeTaggerManager
========================

One detector on a Swabian Instruments Time Tagger card: the pulses of one
card input, imaged pixel by pixel during an NI-DAQ-driven scan. Its
``measurement`` says what it makes of them:

* ``flim`` (default) -- TCSPC against a laser sync, a ``Flim`` histogram
  cube per frame and a lifetime fitted per pixel (the image);
* ``counting`` -- photons per pixel, with no laser sync and no fit (a
  ``CountBetweenMarkers`` between the scan's pixel markers); the image is
  the counts. It has no time axis, so no time-resolved products, and the
  Lifetime widget does not offer it.

The card itself is described once, in the setup's top-level ``timeTagger``
block (see :doc:`../setupinfo-reference`): its inputs -- detectors, laser
sync, the scan's line and frame clocks -- with their trigger levels, edge
signs, dead times and delays. The block is loaded into one shared
``TimeTaggerManager`` that every detector on the card and the scripting
facade use. A detector only names the inputs it reads, by name or by role.
**Several detectors on one card** each name their own ``photon_input``:
they share the sync (when FLIM), the scan clocks, one pair of pixel markers
and one measurement lifecycle per scan (the card's *scan session*: the card
is held until the last of them has drained its final frame), and each has
its own measurement, worker, image, final-frame acknowledgement and
recording. :doc:`../timetagger/index` has the details and two shipped mock
setups (two counting APDs; two-colour FLIM).

**Setup JSON**

.. code-block:: json

    "timeTagger": {
        "photonsChannel": -1,
        "photonsTriggerV": -0.25,
        "laserSyncChannel": 2,
        "laserSyncTriggerV": 0.5,
        "lineClockChannel": 3,
        "lineClockTriggerV": 0.5
    },
    "detectors": {
        "FLIM": {
            "managerName": "SwabianTimeTaggerManager",
            "managerProperties": {
                "click_role": "photons",
                "start_role": "laser_sync",
                "line_role": "line_clock",
                "binwidth_ps": 32,
                "t0_ps": 0,
                "min_counts_per_pixel": 20,
                "fit_method": "moment",
                "laser_rep_rate_mhz": 80.0,
                "enabled": true
            },
            "forAcquisition": true
        }
    }

A setup **without** a ``timeTagger`` block has no card. The detector still
starts, so the rest of ImControl does, but every scan with it is refused,
and the startup log prints the block to add. The detector-level
``click_channel`` / ``start_channel`` / ``line_channel`` / ``*_trigger`` /
``trigger_levels`` properties that described the card before the block
existed are retired: they are not read, except that the printed block is
built from them when a detector still has them. Remove them once the block
is in; with the block present, a warning names any that are left.

A value that is blank, unreadable or out of range (``"n_bins": ""``,
``"binwidth_ps": "fast"``, ``"laser_rep_rate_mhz": 0``) is dropped with a
warning naming it and takes its default, and a role the card does not have
falls back to the default role: a slip in the setup file never stops
ImControl.

**managerProperties**

.. list-table::
   :widths: 24 14 18 44
   :header-rows: 1

   * - Field
     - Type
     - Default
     - Meaning
   * - ``measurement``
     - str
     - ``"flim"``
     - ``"flim"`` or ``"counting"`` (see above). Shown as a read-only parameter.
   * - ``photon_input``
     - str
     - ``"photons"``
     - The input this detector images: an input name of the ``timeTagger`` block's ``inputs`` map, or a role. ``click_role`` is its older spelling (``photon_input`` wins when both are given). On a card with several detector inputs it must be given (the ``photons`` role is then ambiguous; the error lists the inputs). Two FLIM detectors on one input are refused at startup, naming both; a counting detector may share any detector's input. The resolved input shows as the read-only ``click_role`` parameter, its channel as ``click_channel``, and its dead time and delay as ``click_deadtime_ps`` / ``click_delay_ps``: every recording stores these per detector, so a file says which card input it came from and how that input was conditioned.
   * - ``start_role``
     - str
     - ``"laser_sync"``
     - Input or role that receives the TCSPC start (laser sync). FLIM only; a FLIM detector on a card without a sync is refused at startup (use ``measurement: "counting"``).
   * - ``line_role``
     - str
     - ``"line_clock"``
     - Role whose input receives the scan's line clock; the pixel markers are generated from its edges, starting ``pixelPatternOffsetPs`` (block field, default 10 ns) plus a positive ``lineClockDelayPs`` after each edge.
   * - ``frame_role``
     - str
     - ``"auto"``
     - Role whose input receives the scan's frame-start clock: ``"auto"`` uses ``frame_clock`` when the block configures it, ``"none"`` never. With it the card re-syncs its pixel index on every frame edge, so a lost line marker costs one frame, not the rest of the scan. The resolved channel shows as the read-only ``frame_channel`` parameter (``0`` when none).
   * - ``live_fit_period_s``
     - float
     - ``1.0``
     - How often, during a scan, a preview with per-pixel lifetimes is fitted and emitted; ``0`` emits intensity-only previews (``preview: "intensity"`` in their metadata) and fits the final frame only.
   * - ``n_bins``
     - int
     - one laser period
     - Number of TCSPC histogram bins per pixel. Omitted, it spans one period of ``laser_rep_rate_mhz`` at ``binwidth_ps`` (391 bins at 80 MHz / 32 ps). A declared window shorter than 80 % of the period is warned about at startup: the ``moment`` and ``phasor`` fits read a truncated decay as a short lifetime, plausibly and without any other sign.
   * - ``binwidth_ps``
     - int
     - ``32``
     - Histogram bin width in picoseconds.
   * - ``t0_ps``
     - int
     - ``0``
     - The IRF peak's position, in picoseconds, measured with the card's configured conditioning (tutorial 06): an absolute number. Forward mode applies it as ``-t0_ps`` on top of the photon input's configured delay for the scan and restores the input afterwards; reverse mode applies it as a circular roll.
   * - ``min_counts_per_pixel``
     - int
     - ``20``
     - Minimum photon count for a pixel's fit to be considered valid; below this the lifetime is treated as NaN.
   * - ``fit_method``
     - str
     - ``"moment"``
     - Lifetime fit method; one of ``"moment"``, ``"phasor"``, ``"exp1"``.  All three apply automatic IRF-peak compensation (see "Lifetime fitting" below); ``exp1`` is the most accurate for clean mono-exponential decays.
   * - ``laser_rep_rate_mhz``
     - float
     - ``80.0``
     - Laser repetition rate in MHz.  Used by the phasor fit to set ω = 2π·f_rep.  The Swabian ``Flim`` API does not expose the rate, so it must be supplied here; measure it once with ``scripts/diagnostics/measure_laser_rep_rate.py`` if unsure.
   * - ``background_rate_hz``
     - float
     - ``0.0``
     - Dark counts plus afterpulsing of the photon detector, in Hz, measured with the laser blocked. Flat over the laser period, it is subtracted from every pixel's histogram before fitting or gating (it pulls the moment towards half the period and the phasor towards the origin). ``0`` = no subtraction. Also a runtime parameter.
   * - ``enabled``
     - bool
     - ``true``
     - Whether the detector takes part in scans; also a runtime parameter (``'True'`` / ``'False'``). Off, the manager is constructed but ``initiateScan`` is a no-op, so another detector images while the card is not held and a calibration can run during the scan (tutorials 07 to 09).

The three ``*_trigger`` detector *parameters* show the card's current
trigger levels for the chosen inputs and write a new value through to the
card (a detector's ``click_trigger`` is its own input's level;
``start_trigger`` is the shared sync's, so it changes the sync for every
detector on the card). A write is refused, with a
log line, while a scan holds the card, and the parameter then shows the
card's real value again.

**TCSPC direction**

With ``filterSyncByPhotons`` off in the ``timeTagger`` block (the default)
the histogram runs *forward*: the laser sync starts it and the photon stops
it, and ``t0_ps`` is applied as a delay on the photon channel. With the
card's conditional filter on, only the first sync after each photon reaches
the PC, so the histogram must run in *reverse*: the photon starts it and
the sync stops it. The detector swaps the ``Flim`` channels, mirrors the
time axis on the laser period so every fit, gate and plot still reads
forward time, applies ``t0_ps`` as a circular roll (a delay on the photon
channel would drop the earliest photons here), and refuses to prepare a
scan whose window is shorter than one laser period, because in reverse
mode a short window cuts the *peak* off, not the tail. Reverse mode is
pending an acceptance test on a real card (the Lifetime 2.0 plan, §3.2):
the vendor documents that filtered and compensated timestamps can be
reordered on some models, which the mock does not reproduce.

**Live products and frame validity**

Every frame the worker publishes (a preview each second, then the final
one) is also emitted as a ``LiveProducts`` on the detector's
``sigTimeResolvedProducts`` signal: intensity, lifetime, the aggregated
decay in forward time, the gate images of the open product session, the
peak position, the background per bin, the worst per-pixel pile-up
fraction, and metadata. It never carries the per-pixel cube. The pile-up
fraction (photons per excitation pulse, from the *configured* rep rate) is
warned about above 5 %. USB overflows are counted by the card manager
against a baseline taken when the scan was prepared; a frame read after
the count moved carries ``overflows`` and ``frame_valid: false`` in its
metadata, with an error in the log, and its lifetimes are not to be
trusted.

**The final frame.** The card closes a frame once it has counted the last
pixel end, and the worker reads it through ``getReadyFrameEx`` when the
card's frame count has moved past the count taken at arming -- whether
that happens before or after the scan reports done. A frame the card has
not closed within a grace period after scan-done is read as it stands,
with ``frame_closed_by_card: false`` in the metadata and a warning naming
the likely cause (a missing marker, or the frame edge arriving after
pixel 0); tutorial 08 checks this. Scans with more than one linestep are
refused until the FLIM image has a line-step axis: the line clock already
fires once per line step, so each step would be taken as an image line.

**Lifetime fitting**

The worker fits a lifetime per pixel using the selected ``fit_method``.
Before any fit runs, the aggregated TCSPC decay over valid pixels
(``intensity ≥ min_counts_per_pixel``) is summed and the IRF peak bin is
located by ``argmax``.  Each fit then compensates for the resulting
``t_peak`` offset:

* ``moment`` — reports ``mean − t_peak``.  Simple and fast, but biased
  low when τ approaches the histogram window (tail truncation).
* ``exp1`` — weighted log-linear fit restricted to bins ≥ peak with the
  time axis shifted so the peak is at ``t=0``.  Removes the IRF rising
  edge from the fit; most accurate of the three for clean
  single-exponential decays.
* ``phasor`` — computes the first-harmonic phasor ``(g, s)`` at
  ω = 2π · ``laser_rep_rate_mhz``, then rotates by ``−ω·t_peak`` to
  undo the time-shift's phase contribution.  Close to the true τ when
  τ ≪ T_rep; residual underestimate grows as τ approaches T_rep.

In addition to the per-pixel lifetime image, the worker also emits the
aggregated decay and a global τ fit (using the same method) for the
Lifetime widget's decay view (:doc:`../gui`).

**Time-resolved workflow products**

The manager implements the generic time-resolved detector contract used
by the headless workflows.  Normal LiveView, ``getLatestFrame()``, and
recording behavior stay unchanged: the detector stream still exposes a
2D lifetime image.  Advanced products are opt-in through
``facade.time_resolved``:

* binned per-pixel photon-arrival cube, ``cube_counts`` with axes
  ``("y", "x", "tcspc_bin")``;
* software gate images computed from configurable nanosecond windows;
* intensity, lifetime image, aggregated decay, and global τ metadata.

Scripts typically build the facade with:

.. code-block:: python

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_name="FLIM",
   )

and then run one of ``BinnedPhotonArrivalWorkflow``,
``GatedSTEDWorkflow``, or ``TauSTEDWorkflow``.  See
:doc:`../scripting-time-resolved-workflows` for examples and the HDF5
schema.

The current Swabian product side-channel supports 2D ``x/y`` scans.  If
explicit product capture is enabled for a scan with active outer axes
such as ``z`` or time, the manager raises a clear error until
multidimensional output support is implemented.

**The Lifetime widget**

``Lifetime`` in ``availableWidgets`` (``FLIMHist`` in an older setup file is
renamed to it at load)
shows this detector's products live: the aggregated decay with the IRF
peak and background, the histogram of the per-pixel lifetimes, the phasor,
the lifetime or intensity image or an intensity-weighted overlay as a
viewer layer, the pile-up map, and the shared card's signals; its Run and
Live buttons run the Scan widget's scan through the same workflow the
scripts use. See :doc:`../gui`.

**Low-level dependencies**

* ``nidaqManager`` — required.  The manager connects to its
  ``sigScanBuilt``, ``sigScanStarted`` and ``sigScanDone`` signals to
  align FLIM acquisition with the scan timeline.
* ``timeTaggerManager`` — the shared card, built from the setup's
  ``timeTagger`` block; ``None`` without the block, in which case the
  detector builds a private one (see above). From scan preparation until
  the final frame has landed the detector *holds* the card: trigger-level,
  delay and dead-time changes from any consumer are refused meanwhile.

**Vendor library and mock**

The Swabian ``TimeTagger`` Python package comes from the vendor installer
and is imported by ``TimeTaggerManager``, not by this detector. Without it,
or with no card on the USB, the card manager logs an error at startup and
the application starts; with ``enabled: true``, preparing a scan then
raises ``RuntimeError``, the failure is reported to the NI-DAQ manager and
the whole scan is rolled back before it starts. To keep the detector in a
setup that has no FLIM hardware, set ``"enabled": false`` — or, on a
simulated rig (``nidaq.simulation`` true), set ``"simulation": true`` in
the ``timeTagger`` block to use the in-process mock card
(``imswitch.imcontrol.model.interfaces.timetagger_mock``). The mock card
images a synthetic sample (``timeTagger.mockSample``) through a Poisson
TCSPC model with an IRF, dark counts and afterpulsing, takes its line and
frame edges from the scan designer's own TTL waveforms, and reproduces
trigger levels, dead time, the card's tag budget (overflows) and the
conditional filter; ``timeTagger.mockFaults`` breaks the signal on purpose
for the debugging tutorials. ``useMockOnFailure`` falls back to the mock when
the card cannot be opened, but only while the NI-DAQ is simulated too: a
rig never images a missing card as zeros.

**Source**

`SwabianTimeTaggerManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/SwabianTimeTaggerManager.py>`_


ThorCamTSIManager
=================

Thorlabs Scientific Cameras (TSI SDK) — Zelux, Kiralux, Quantalux.

The ``imswitch-device-thorlabs`` example plugin ships this manager too, as
``thorlabs.tsi-camera`` with the alias ``ThorCamTSIManager``.  When that
plugin is installed, a setup naming ``ThorCamTSIManager`` loads the
plugin's class instead of this one, and a warning in the log says so; see
:doc:`plugins`.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "Zelux": {
            "managerName": "ThorCamTSIManager",
            "managerProperties": {
                "serial": "12345",
                "dllLocation": "dlls/64_lib",
                "cameraSettings": {
                    "exposureUs": 50000,
                    "gain": 0,
                    "operationMode": "Software",
                    "triggerPolarity": "Active High",
                    "frameRateHz": 30
                }
            },
            "forAcquisition": true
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
     - str or null
     - ``None``
     - Camera serial number.  If ``null`` the SDK opens the first available camera.  Any value starting with ``"MOCK_"`` forces the mock fallback for headless testing.
   * - ``dllLocation``
     - str
     - ``"dlls/64_lib"``
     - Path (relative to the working directory on Windows) to the Thorlabs TSI DLLs.
   * - ``frameBufferDepth``
     - int
     - ``4``
     - Frames the SDK ring buffer holds between the camera and the acquisition loop. What the depth buys is tolerance to latency spikes (a GC pause, an HDF5 resize, a writer block) of up to ``depth / framerate`` seconds; the camera is re-armed at this depth on every trigger-mode change.
   * - ``flushFrameLimit``
     - int
     - ``256``
     - Most frames drained from the SDK's queue in one flush before acquisition restarts; raise it if stale frames survive a restart on a fast camera.
   * - ``cameraSettings``
     - dict
     - ``{}``
     - Optional sub-dict of default parameter values; see below.

The ``cameraSettings`` sub-dict supports the following keys, each looked up
with ``.get(...)`` against the literal default shown:

.. list-table::
   :widths: 26 14 18 42
   :header-rows: 1

   * - Key
     - Type
     - Default
     - Meaning
   * - ``exposureUs``
     - int
     - ``50000``
     - Initial exposure time in microseconds.
   * - ``gain``
     - int
     - ``0``
     - Initial camera gain (dB).
   * - ``operationMode``
     - str
     - ``"Software"``
     - One of ``"Software"``, ``"Hardware"``, ``"Bulb"``.
   * - ``triggerPolarity``
     - str
     - ``"Active High"``
     - One of ``"Active High"``, ``"Active Low"``.
   * - ``frameRateHz``
     - int
     - ``30``
     - Initial frame rate in Hz when frame-rate control is enabled.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.thorcamera_tsi.ThorTSICamera``
is lazy-imported inside ``_initCamera``.  On ``ImportError``,
``RuntimeError``, or ``ValueError`` (or if ``serial`` starts with
``"MOCK_"``) the manager substitutes ``MockThorTSICamera`` from the
same interface module.

**Source**

`ThorCamTSIManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/ThorCamTSIManager.py>`_


TISManager
==========

The Imaging Source (TIS) cameras through IC Imaging Control 3.  The
bundled ``pyicic`` wrapper loads the TISGrabber C DLL
(``tisgrabber_x64.dll``) with ``ctypes.windll``, so the real camera works
on Windows only; elsewhere the manager falls back to the mock.  Installing
the driver and the DLL is described in :doc:`../TISCamera`.

For IC Imaging Control 4 (Linux and Windows) there is a separate plugin
manager, ``tis.camera-ic4``; see :doc:`plugins`.  It has a different id, so
setups naming ``TISManager`` keep using this manager.

**Setup JSON**

.. code-block:: json

    "detectors": {
        "TISCam": {
            "managerName": "TISManager",
            "managerProperties": {
                "index": 0,
                "cameraSettings": {
                    "image_width": 1280,
                    "image_height": 1024
                }
            },
            "forAcquisition": true
        }
    }

**managerProperties**

.. list-table::
   :widths: 22 14 64
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``index``
     - int or str
     - Index of the camera in the enumerated TIS camera list (0-based).  Set to an invalid value (e.g. ``"mock"``) to force the mock fallback.
   * - ``cameraSettings``
     - dict
     - Camera properties. ``image_width`` and ``image_height`` (pixels) set the full-chip size the manager reports. ``exposure``, ``gain`` and ``brightness`` are accepted but not applied at startup: the camera keeps its own settings, the detector parameters show what it reports, and edits there (exposure in ms, gain/brightness in device units) are written to the camera.

Both fields are **required**; no defaults.

**Low-level dependencies**

None.

**Vendor library**

``imswitch.imcontrol.model.interfaces.tiscamera.CameraTIS`` (built on
the bundled ``pyicic`` wrapper) is lazy-imported inside ``_getTISObj``.
On failure the manager substitutes
``MockCameraTIS`` from
``imswitch.imcontrol.model.interfaces.tiscamera_mock``.

**Source**

`TISManager.py <https://github.com/Imswitch2/ImSwitch2/blob/main/imswitch/imcontrol/model/managers/detectors/TISManager.py>`_
