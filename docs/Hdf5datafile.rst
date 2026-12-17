***********************
HDF5 and Zarr datafiles
***********************

ImSwitch2 saves images as `HDF5
<https://www.hdfgroup.org/solutions/hdf5/>`_, `Zarr
<https://zarr.readthedocs.io/>`_ or OME-TIFF files (the **File format**
choice in the Recording panel).  HDF5 is the default and the right choice
for single-file portability; Zarr is the right choice for long timelapses
or distributed reading (each chunk is a separate file on disk).  OME-TIFF
is what stitching tools read natively; it carries the same metadata as an
OME annotation instead of the attribute tree described here.

HDF5 and Zarr share **the same logical layout** so downstream tools —
ImProcess in particular — see the same data and metadata regardless of
how the recording was saved.  The differences are listed where they
occur below.

Snapshot layout
===============

A snap (single shot, no streaming) lays out as follows:

.. code-block:: text

    <name>_<detector>.h5         # HDF5: one file per detector
    <name>.zarr/                 # Zarr: one store for all snapped detectors
        @timestamp
        @rec_mode = "snap"
        @ome                     # Zarr: {version, bioformats2raw.layout: 3}
        OME/                     # Zarr: the list of images, see "OME metadata"
            @ome                 # {version, series: ["<detectorName>", ...]}
            METADATA.ome.xml     # OME-XML, one Image per series entry
        <detectorName>/
            @ome_xml             # HDF5: OME-XML of the image
            @ome                 # Zarr: OME-NGFF 0.5 multiscales metadata
            data                 # (1, Y, X) for one frame; dtype of the frame
                @detector_name
                @element_size_um # [z, y, x] in µm
                @axes            # HDF5: a string such as "TYX"; Zarr: a list
                @writing = False
                @recording:*     # see "Recording attributes"
            metadata/
                @key = value     # uncategorised flat attrs
                <Category>/      # e.g. "Detector", "Laser", "Positioner"
                    @key = value # the rest of each Category:... key

Key properties:

* **Dtype is preserved** from the frame array — ``uint16`` stays
  ``uint16``.  There is no hard-coded ``i2`` cast.  Recordings use the
  dtype the detector declares; frames of another dtype are cast, with a
  warning logged once per detector.
* **There is always a leading frame axis.**  A single 2-D frame is stored
  as ``(1, Y, X)``.  The axes are named from the OME metadata, and the
  file's ``Axes:source`` attribute (``metadata/Axes@source``; a map
  annotation in OME-TIFF) says what decided them: ``layout`` (declared by
  the acquisition layout), ``frame-count`` (no layout, guessed) or
  ``unresolved`` (a layout exists but cannot name the array).  **With an
  acquisition layout** (every scan recording has one) the axes and their
  scales are *declared* by it, never guessed from the number of frames:

  * a frame axis that unfolds exactly one counted loop takes that loop's
    letter (``Z`` for a Z scan or plane loop, ``C`` for a condition loop,
    ``T`` for a time loop);
  * a frame axis that unfolds several loops (a camera triggered at every
    position of a 3D scan, or a time loop over a raster), or only a repeat,
    cycle or lateral scan loop, is a *sequence*: ``T``, with no interval and
    no spacing claimed;
  * a scan-driven detector (APD, PMT) stores an assembled image per frame.
    Its leading frame axis is the writer's one-frame wrapper, not a loop:
    every declared loop keeps its own letter (a time loop stays ``T``, a Z
    scan ``Z``) and the wrapper takes a letter no declared axis uses (``T``
    where that keeps OME order, otherwise ``C`` or ``Z``).  A 3D scan is
    stored ``(1, Z, Y, X)`` as ``TZYX``; line-step planes that are kept add a
    ``C`` axis;
  * the letters must be in OME order (``T``, ``C``, ``Z``, ``Y``, ``X``).
    A layout in another order (a condition loop stored before a time loop,
    ``Z`` before ``C``), with a loop that has no OME letter (``cycle``,
    ``tile``) or that is malformed, is **unresolved**: nothing is reordered
    or guessed for it.  The container keeps its frame-count naming, the
    payload locator is written without ``axes``/``stored_axes``, a warning
    is logged and ``Axes:source`` = ``unresolved``.  The recording is never
    lost over its metadata.

  Known limit: where the wrapper has to stand in front of a declared ``T`` (or
  ``C``), its letter is out of the order OME-Zarr 0.5 requires (time, channel,
  space), so the OME-Zarr axes of such a store (for example ``C, T, Y, X``)
  name the data honestly but are rejected by a strict OME-Zarr validator;
  OME-TIFF and HDF5 are not affected.

  The container and the payload locator (``axes``, ``stored_axes``) are
  named by the same function from the same layout, so they cannot disagree.
  **Without a layout** (a snap, a camera time lapse, a tile; ``Axes:source``
  = ``frame-count``) the frame count guesses: ``T`` for a time series, for a
  single frame and for a stack with more frames than the scan has Z planes;
  ``Z`` for a stack of at most one frame per Z plane.  Axes are not
  reversed.  HDF5 writes ``axes`` only when OME metadata is available.
* **What is declared and what is unknown.**  A step is written only where
  somebody declared it; an unknown value is left out where OME allows it and
  marked where it does not.  Every step has a source, written as the
  annotations ``Axes:x_step_source``, ``Axes:y_step_source``,
  ``Axes:z_step_source`` and ``Axes:t_step_source`` (for the axes present;
  HDF5 ``metadata/Axes@..._step_source``, a map annotation in OME-TIFF):
  ``layout:<loop kind>.step`` (the step of the layout's loop), ``scan-step-sizes``
  (the scan controller's), ``detector`` (the detector's pixel size or declared
  ``Internal frame interval``/``Frame interval``), ``lapse-interval`` (a camera
  time lapse) or ``unknown``.

  * **Z.**  ``PhysicalSizeZ`` is the layout's Z step, converted to
    micrometres from nm, um or mm.  Where the layout declares none (or in a
    unit that is not a length), the step is ``unknown``: ``PhysicalSizeZ`` is
    left out of the OME-XML (it would read as one micrometre), and OME-Zarr,
    which needs a number per axis, gets the placeholder 1.0 without a unit.
    A regular stride through the positions (every third plane) claims the
    step times the stride; an irregular selection of positions claims none.
  * **X and Y.**  A point detector's assembled image takes its pixel size from
    the layout's ``scan_x``/``scan_y`` steps where declared (converted to
    micrometres), otherwise from the scan controller, otherwise from the
    detector; the source key says which.
  * **T.**  See the next item.
* **Time increment.**  The OME-XML carries ``TimeIncrement`` only when
  ``T`` is a time series with a known interval: the step a layout's time
  loop declares (seconds, converted from us, ms, min or h), a frame interval
  the camera declares in its parameters (``Internal frame interval``,
  ``Frame interval``), or the lapse interval of a camera timelapse.  In
  timelapse mode an undeclared ``T`` of a layout takes that camera interval.
  An exposure time is never an interval: it says how long a frame
  integrates, not how far apart frames are, so a camera that declares only
  an exposure gets no ``TimeIncrement``.  It is left out for a one-frame
  ``T``, for a frame axis that unfolds several loops (a sequence), for a time
  loop that declares no step and for a camera that declares no interval.
  OME-Zarr needs a scale for every axis, so there such a ``T`` has scale 1
  but keeps no unit (it is of type ``time`` and does not claim seconds), and
  the detector group has the attribute ``time_interval_known`` = ``false``.
  ImProcess keeps this when it saves a result again.  While the ``T`` scale
  is still the default 1.0, a file stating ``time_interval_known`` = ``false``
  wins over the look of the scale: such a ``T`` is written without
  ``TimeIncrement`` and without ``time_increment_s`` (HDF5), and with
  ``time_interval_known`` = ``false`` in Zarr.  A scale that is not 1.0 was set
  by someone (a processed result may carry a real interval) and is always
  written.  A foreign OME-Zarr without the attribute is taken at its word
  (one second).
* **Pixel size.**  HDF5's ``element_size_um`` takes the calibrated sizes
  from the OME metadata, including the scan Z step of a z-stack.  Zarr's
  ``element_size_um`` is the detector's static pixel size; OME-Zarr readers
  take the calibrated scale from the ``ome`` metadata instead.
* **Metadata is grouped by category.**  An attribute whose key follows the
  ``Category:Subkey`` convention is placed in a ``metadata/Category``
  subgroup, keyed by the rest of its name.  Uncategorised keys land
  directly on ``metadata/``.  Readers can flatten this back into the
  legacy ``Category:Subkey`` form — ImProcess's ``DataObj`` does this
  automatically.  In a Zarr snapshot the ``recording:*`` attributes also
  go this way, into ``metadata/recording/``, instead of onto ``data``.

Streaming (recording) layout
============================

For continuous recording the layout is the same, except:

* Recording files are named ``.hdf5`` (snapshots ``.h5``) and ``.zarr``.
* A Zarr store gets ``@rec_mode = "recording"`` and ``@timestamp`` on the
  root.  An HDF5 recording file has no root attributes.
* The ``data`` array is created when the first frames arrive, with an
  initial shape of ``(0, Y, X)``, and is resized as frames arrive (no
  ``append``-style writes — works on Zarr v3).
* Each detector's ``data/@writing`` is ``True`` while the recording is
  active and flips to ``False`` on finalise.
* A recording can be read while it is being written.  HDF5 files on disk
  are written in SWMR mode, with two small datasets next to ``data``:
  ``frames_committed`` (how many frames are guaranteed to be on disk) and
  ``stream_complete`` (set to ``1`` when the recording ends).  Zarr keeps
  the count in ``data/@recording:frames_committed``.  In HDF5 the final
  ``writing = False``, ``recording:*`` values and ``ome_xml`` are written
  after the file is closed; if a live reader still holds it open that step
  is skipped with a warning, and ``stream_complete`` still marks the end.
* For *Timelapse scan* and *Camera timelapse* recordings with *Save all
  timepoints in a single file* checked, each timepoint gets its own
  ``scan0/``, ``scan1/`` … subgroup inside the file, holding the
  per-detector groups.  HDF5 and Zarr only.
* HDF5 datasets are gzip-compressed with the shuffle filter.  Recordings
  kept only in memory are written uncompressed.

Multi-detector behaviour
========================

Recordings with more than one detector can be saved two ways:

Single-file mode (*Save recordings in a single file*)
    One file/store with one top-level detector group per detector
    (``<name>.hdf5``, ``<name>.zarr``).  Useful when all detectors run on
    the same clock and you want a single file per acquisition.

Per-detector mode (default)
    One file/store per detector.  The filename gets a ``_<detector>``
    suffix.  Useful when detectors have different framerates or you
    want to load only one detector downstream.

OME-TIFF recordings are always saved per detector.  Snapshots ignore the
setting: HDF5 writes one ``<name>_<detector>.h5`` per detector and Zarr
one ``<name>.zarr`` holding every detector.

Metadata categories
===================

Recording attributes are emitted by the various managers and follow
these category conventions:

Detectors
    ``Detector:<DetectorName>:<Property>`` — ``Model``, ``Pixel size``,
    ``Binning`` and ``ROI``, plus the properties listed by the relevant
    ``DetectorManager`` as ``Detector:<DetectorName>:Param:<Name>``
    (e.g. readout time for ``HamamatsuManager``).

    ``HamamatsuManager`` also records the camera it actually opened, as the
    DCAM driver reports it: ``Detector:<DetectorName>:Camera serial`` (the
    camera ID, e.g. ``S/N: 002``; empty when the driver reports none, and
    ``mock`` for a simulated camera) and ``Camera list index``. When the setup
    names a ``cameraSerialNumber`` it adds ``Configured serial`` and
    ``Serial mismatch`` (boolean), which is ``True`` when the opened camera is
    not the configured one, i.e. ImSwitch fell back to the camera at
    ``cameraListIndex`` (see :doc:`devices/detectors`). Check it before
    trusting which physical camera produced a file.

Lasers
    Per laser:

    * ``Laser:<LaserName>:Enabled`` (boolean)
    * ``Laser:<LaserName>:Value`` (power)
    * ``Laser:<LaserName>:Units``, ``:RangeMin`` and ``:RangeMax``: what
      ``Value`` means on that laser (``%`` and 0–100 under a power
      calibration, the laser's own unit and range otherwise), so a value can
      be checked against another laser's range when the file is loaded on a
      different setup
    * ``Laser:<LaserName>:Calibration``: the power calibration behind the
      value, ``{"id", "contentHash", "driveValue"}`` (the drive the value
      gave), or ``null`` once a laser that had one runs on raw units; absent
      for a laser never calibrated in the session.  Loading the file checks
      it against the calibration in force (see :doc:`gui`, *Loading settings
      from a recording*, and :doc:`devices/lasers`, *Power calibrations*)
    * ``Laser:<LaserName>:ScanValue`` (power), ``:ScanValueFollowsLive``
      (boolean) and ``:ScanPowerControl`` (``direct`` or ``ao``) for lasers
      with a power setpoint (not binary ones). ``Value`` is the Live
      setpoint; a scan runs at ``ScanValue``, which is the Scan power set in
      the Laser panel, or the Live power while ``ScanValueFollowsLive`` is
      true. Both are in the unit of the laser's panel. ``ScanPowerControl``
      says whether the panel writes the Scan power before the scan
      (``direct``) or the scan waveform carries it (``ao``). A laser gate
      whose power is held by a separate power device has no
      ``ScanPowerControl``; read it under the power device.
    * ``Laser:<LaserName>:ModulationEnabled``, ``:Frequency`` and
      ``:DutyCycle`` for lasers that support modulation

Positioners
    Per-axis stage position at acquisition time:

    * ``Positioner:<PositionerName>:<Axis>:Position``

Rotators, flip mirrors and the pulse generator
    * ``Rotator:<RotatorName>:Position`` — angle in degrees
    * ``FlipMirror:<MirrorName>:State`` — 0 or 1
    * ``PulseGenerator:<Name>:Backend`` and ``:Connected`` — the pulse
      generator's backend and whether it was connected (its sequence is
      programmed by the scan when it runs; its channel map is in the
      inventory below)

SLMs, focus lock and setup modes
    Written by the panels when their state changes, so a recording holds the
    state at its start. A panel that is not in the setup writes nothing.
    Mappings and unknown values (``None``) are stored as JSON text prefixed
    with ``__imswitch_json__:`` in HDF5, which ImSwitch2's readers decode;
    Zarr stores them natively; OME-TIFF holds mappings as plain JSON text and leaves an unknown value
    out.

    * ``SLM:<SLMName>:ControlMode`` — ``editor`` or ``fast_config``
      (shared by all SLMs of the panel)
    * ``SLM:<SLMName>:ConfigName`` and ``:ConfigPath`` — the loaded SLM
      configuration file, ``None`` when none is loaded
    * ``SLM:<SLMName>:FocalLengths`` — mapping section -> lens focal length
      in mm, for sections whose focal length is exposed to ImSwitch
    * ``SLM:<SLMName>:ObservationPlane`` — the measurement plane selected in
      the panel
    * ``SLM:<SLMName>:Patterns`` — mapping section -> what the section
      displays: ``patterns`` (the group's ``active`` switch and the
      switched-on patterns with their parameters), ``cgh`` (``active``,
      ``target`` and the target's ``params``), ``aberrations`` (``active``
      and, while on, the terms) and ``corrections``. ``None`` in Fast Config,
      where a compiled frame is displayed that the editable state does not
      describe; ``ConfigName`` identifies it. A ``:`` in an SLM name is
      written as ``_``.

      A change on the SLM panel is in these keys on the next turn of the
      event loop, so a recording started after the change holds it. While
      changes keep coming (dragging a parameter) the keys are updated at
      most every 250 ms: a recording started in the middle of a drag can
      hold a state up to 250 ms older than the frame on the SLM. If the
      panel's change notification cannot be connected at start-up, no
      ``SLM:*`` key is written at all and the log has one warning: a state
      that could not be kept current is not claimed.
    * ``FocusLock:State`` — ``unlocked``, ``locked``, ``holding``,
      ``paused``, ``relocking``, ``suspended``, ``lost``, ``reacquiring``
      or ``reacquire-failed``
    * ``FocusLock:Locked`` — True only while the loop is correcting
      (``State`` is ``locked``)
    * ``FocusLock:SetPoint`` and ``:SetPointUnit`` — the loop's set point
      on the focus camera in ``px``; ``None`` while no lock is held
    * ``SetupMode:LastApplied`` — mapping mode group -> name of the mode
      last applied cleanly in that group; empty when none. It is "last
      applied", not "active": a control changed by hand afterwards does not
      clear it.

Recording and scanning
    All parameters from the Recording and Scan panels: pulse scheme,
    stage positions, step sizes, recording mode, frame count.
    Setup-dependent, but the prefixes are stable:

    * ``Rec:Property``
    * ``ScanStage:Property``
    * ``ScanTTL:Property``
    * ``MS-RESOLFT_Scan:Property`` and ``MS-RESOLFT_Dev:Property`` from
      the TriggerScope and light-sheet multicolor panels

Setup identity (metadata schema 1)
    Which setup a file was recorded on, without the setup file itself
    (which holds serial numbers and ports):

    * ``metadata:schema_version`` — ``1``; files without it predate this
      metadata and are matched by device names only when loaded
    * ``setup:name`` — the setup file name
    * ``setup:hash`` — ``sha256:`` of the setup file's canonical JSON
      (keyboard shortcuts excluded); equal hashes mean the same setup
    * ``setup:inventory`` — per kind (``lasers``, ``positioners``,
      ``detectors``, ``rotators``, ``flipMirrors``, ``pulseGenerators``,
      ``scan``), each device's manager class and what remapping needs:
      wavelength, value units and range as the Laser panel shows them, the
      raw drive unit and range, ``valueIs`` (``percent`` or ``raw``) and the
      calibration in force as id and content hash only, binary/modulated
      (lasers); axes and
      the travel range where the setup declares one (positioners); model,
      full frame, binnings and the parameters with their units, options and
      editability (detectors); scan panel type, scan positioners, TTL lines
      and parameter names (scan); channel map (pulse generator).  Serial
      numbers, ports, addresses and paths are never written.  A few
      kilobytes per detector group.

Replay provenance
    Written once settings have been loaded from a recording
    (:ref:`load-settings-from-recording`), and carried by every later
    recording of the session:

    * ``replay:source_file`` (file name only), ``replay:source_dataset``,
      ``replay:source_format``
    * ``replay:source_software_version``, ``replay:source_setup_name``,
      ``replay:source_setup_hash``, ``replay:source_start_time``
    * ``replay:applied_at``, ``replay:mode`` (``interactive`` or
      ``unattended``)
    * ``replay:mapping`` — JSON: per recorded device, the device it was
      applied to, and which values were applied, skipped or failed and why

    OME-TIFF files carry the ``setup:``, ``metadata:`` and ``replay:`` keys
    as OME annotations.

Acquisition and notes
    * ``acquisition:software_version``, ``acquisition:start_time`` and
      ``acquisition:exposure_time_ms``, on recordings
    * ``notes:session``: the text from **File → Session notes…**, stored
      as ``metadata/notes/@session``

Values HDF5 cannot store natively (a dict, a ragged list) are saved as
JSON text prefixed with ``__imswitch_json__:``; ImSwitch2's readers decode
them back.

.. _recording-ome-metadata:

OME metadata: what the standard fields hold
===========================================

Every format carries an OME-XML document for each image: an OME-TIFF in
its image description, HDF5 in the ``ome_xml`` attribute of the detector
group, a Zarr store in ``OME/METADATA.ome.xml``.  The three hold the same
typed fields, so a reader that knows OME but not ImSwitch finds them:

.. list-table::
   :widths: 34 66
   :header-rows: 1

   * - OME field
     - Content
   * - ``Image/@Name``
     - The detector name (before: ``Image0``).  In an OME-TIFF this is also
       the series name, and so the dataset name ImProcess shows.
   * - ``Image/AcquisitionDate``
     - ``acquisition:start_time`` of the recording; for a snap, the time it
       was saved.
   * - ``Pixels``
     - Sizes, ``PhysicalSizeX/Y/Z`` and, for a time series with a known
       interval, ``TimeIncrement`` (as before).
   * - ``Instrument/Detector``
     - The file's detector, with ``Model`` from ``Detector:<name>:Model``
       (else from the setup inventory).
   * - ``Instrument/Laser``
     - One per beam of the participants block
       (:ref:`recording-participants`), in the order of the block, with
       ``Wavelength`` in nm where the setup declares one.  A gated laser and
       its ``powerDevice`` are one beam: the power device is the ``Laser``
       (with the gate's wavelength when it declares none) and the gate is
       not listed, as OME's ``Laser`` has no name to carry it; the block
       still lists both.  A laser that did not take part is not listed; a
       file without the block lists none.  OME's ``Laser`` has no name: the
       n-th ``Laser`` is the n-th beam of the block.
   * - ``Image/InstrumentRef``, ``Channel/DetectorSettings``
     - References to the instrument and the detector.
   * - ``Channel/LightSourceSettings``
     - A reference to the laser, **only when exactly one beam took part**.
       OME allows one light source per channel, so with several lasers none
       is picked; they are all in the ``Instrument``.
   * - ``Plane/@PositionX/Y/Z``
     - Only for tiles saved with a stage position (as before).

Nothing is guessed.  There is no ``Objective``: the setup file has no
field that declares one.  There are no per-plane times or exposure times.
Laser powers, the pulse scheme and everything else stay ImSwitch
attributes.

**What stays in the ImSwitch map annotation.**  OME has no typed place for
most of what a recording knows, so one ``MapAnnotation`` (namespace
``https://imswitch.readthedocs.io/ome/annotations``) carries it as
key/value text, unchanged:

* in an OME-TIFF, every attribute of the file (``Laser:*``,
  ``Detector:*``, ``ScanStage:*``, ``setup:*``, ``Participants:*``,
  ``AcquisitionLayout:*``, ``recording:*``, ...): the annotation is the
  only place a TIFF has for them;
* in the OME-XML of HDF5 and Zarr, only the acquisition layout, the
  recording outcome, the notes and the setup and replay provenance.  The
  attribute tree described above is the complete record there, and
  attributes added to a finished Zarr item later (the outcome of a stopped
  lapse) are not copied into ``METADATA.ome.xml``.

**HDF5.**  The ``ome_xml`` attribute describes the HDF5 dataset: its
``Pixels`` holds ``MetadataOnly`` (no ``TiffData`` block) and its
``Creator`` is ``ImSwitch2 <version>``.  HDF5 has no OME container
standard, so no reader finds it by itself.

**Zarr.**  A store is an OME-Zarr 0.5 collection in the specification's
transitional *bioformats2raw* layout, so a standard reader finds its
images:

.. code-block:: text

    <name>.zarr/
        zarr.json            # attributes.ome = {"version": "0.5",
                             #                   "bioformats2raw.layout": 3}
        OME/
            zarr.json        # attributes.ome = {"version": "0.5",
                             #                   "series": ["Camera", "APD"]}
            METADATA.ome.xml # one OME-XML Image per series entry, same order
        Camera/              # an OME-Zarr 0.5 image (attributes.ome.multiscales)
            data
        APD/
            data

The image groups keep their detector names; ``series`` lists their paths
as strings, which is what tells a reader not to look for ``0``, ``1``, ....
A single-file lapse lists ``scan0/Camera``, ``scan1/Camera``, ..., and each
timepoint adds its image to the document.  ``OME`` is not a detector,
and a detector must not be named ``OME`` (in any letter case): recording it to
Zarr is refused when the recording opens, with a message naming the detector
(HDF5 and OME-TIFF are not affected; a single-file lapse is, as its images
live under ``scanN/``, not affected either).  ImSwitch2's readers leave it out when they list a store.  An ImSwitch2 0.4.0
install does not know the group and sees a second detector in a new store:
*Load settings from Zarr* offers a pick dialog with ``[<detector>, OME]``,
reading the attributes without naming a dataset and bead calibration refuse
("holds 2 detectors (..., OME); name the one to use"), while 0.4.0 ImProcess lists
the right datasets.  On 0.4.0 name the detector.  The collection
metadata is written when an image is complete, so a store that is still
being recorded, an aborted timepoint and a recording whose finalisation
failed are not listed.  When an image of the store has no OME metadata the
store has no ``METADATA.ome.xml``.

``METADATA.ome.xml`` is rewritten, whole, whenever an image is added (0.09 s
at 500 images, 0.43 s at 2000, on the writer thread of the recording).  So
that a long single-file lapse is not slowed down, a store of more than 200
images (``ZarrStorer.OME_XML_MAX_IMAGES``) stops rewriting it: the document
keeps the first 200 images, one warning is logged, and ``OME/ome.series`` and
the ``ome`` attributes of every image group keep being written.

Stores recorded before this layout have ``ome.series`` on the root as a
list of ``{"path": ...}`` objects and no ``OME`` group.  They are read as
before (ImSwitch2 never read that list), and are not rewritten.

The ``ome_xml`` that ImProcess writes into its own HDF5 *result* files is
not changed by this and still carries a ``TiffData`` block.

Simulated only; not yet tried on a rig.

.. _recording-participants:

Participants: what took part in a file
======================================

The metadata of a file is a copy of the whole shared attribute table: every
laser (also the ones that were off), every detector (also the ones that are
not in the file) and the scan panel's settings (also for a camera snap).
Each file therefore also says, in one block, what took part in it:

* ``Participants:schema`` = ``imswitch.recording-participants/1``
* ``Participants:json``: plain JSON text (no ``__imswitch_json__:`` prefix)

In HDF5 and Zarr both are attributes of the ``metadata/Participants`` group
of the detector; in an OME-TIFF they are two entries of the ImSwitch
``MapAnnotation``.  An example, shortened, for a point detector under a
scan of X and Y that fires one laser:

.. code-block:: json

   {"schema": "imswitch.recording-participants/1",
    "detector": "APD",
    "rec_mode": "ScanOnce",
    "lasers": [
      {"name": "488 (EXC)", "enabled": false, "fired_by_scan": true,
       "value": 1.5, "scan_value": 1.5, "scan_power_control": "direct",
       "scan_value_follows_live": true, "units": "V"}],
    "positioners": [
      {"name": "X", "axis": "X", "position": 0, "scanned": true},
      {"name": "Z", "axis": "Z", "position": 0, "scanned": false}],
    "scan": {"took_part": true, "fired_devices": ["488 (EXC)"],
             "gated_without_power": [],
             "scanned_positioners": ["X", "Y"]},
    "state": {}}

``detector``
    The detector whose frames the file holds.
``lasers``
    A laser is listed when it was enabled at the start of the recording
    (also at zero power) or when the scan fires it; **a laser that is not
    listed did not take part**.  One exception keeps a default scan, which
    gates every laser, from listing them all: a laser the scan gates is
    left out, and named in ``scan.gated_without_power``, when all of these
    hold at the start of the recording: it is not enabled (``Enabled`` is
    false, not merely missing); its ``ScanPowerControl`` is
    present in the recording's attributes and is ``direct`` (only the
    Advanced scan publishes it; absent means unknown and the laser stays
    listed); its ``ScanValue`` is the number 0 and its ``Value`` is the
    number 0 (the two powers a scan can apply); it has no ``power_device``
    and is not the power device of a laser the scan fires.  Anything else
    stays listed: an enabled laser, ``ao`` control, a laser without these
    attributes (a binary laser), a value that is not a number, a non-zero
    value.  ``value`` is the Live power set in the Laser
    panel and ``scan_value`` the Scan power, where the laser publishes one
    (the same number while ``scan_value_follows_live`` is ``true``).  Which
    of the two a scan applies follows the Laser panel's power mode, which is
    not recorded: ``scan_value`` with separate Live and Scan powers,
    ``value`` with coupled powers.  ``scan_power_control`` is ``direct``
    when that setpoint is the scan's power and ``ao`` when an analog
    waveform sets it per line step (then neither number is the scan's
    power); a laser without power control and a gate with a
    ``power_device`` have no such field.  ``fired_by_scan`` is ``null`` when a scan ran but its pulse scheme
    is not in the attributes (the TriggerScope sequence scans): the laser is
    then listed and marked unknown rather than guessed.  A line step that is
    enabled without pulse windows counts as fired, since it is played as "on
    for the whole line".  A device is not fired when, with the pulse
    programme on (``ScanTTL:advanced_mode``), every one of its enabled line
    steps has pulse windows and each window lacks a start or an end: the
    TTL designer skips such windows and the line stays low.  Windows of
    numbers always count as fired.
    Where the setup gives a gated laser a ``powerDevice`` (a digital line
    that gates, an AOTF channel that holds the power), the power device of
    every laser the scan fires is listed too: its entry has ``power_for``
    with the gates it serves, and the gate's entry names it as
    ``power_device``.  The power device has no line of its own, so its
    ``fired_by_scan`` is ``false`` and it is not in ``scan.fired_devices``.
``positioners``
    Every positioner axis with its position at the start of the recording;
    ``scanned`` says whether the scan moves it, ``unit`` is present where the
    positioner declares one.
``scan``
    ``took_part`` is ``false`` for a snap or a camera recording, whatever the
    scan panel holds; then there is nothing else in it.  For a scan,
    ``fired_devices`` and ``scanned_positioners`` (``null`` when unknown),
    and ``gated_without_power``: the lasers the scan gates that are left
    out of ``lasers`` by the exception above.  ``fired_devices`` means light:
    a gate line that was driven for such a laser is named only under
    ``gated_without_power``.  The exception applies where the scheme states
    the laser power (Base and Advanced pulse schemes).  An Expert program
    (``ScanStage:scan_program``) can set a laser's level itself, so every laser
    its timeline drives with a ``ttl``, ``level`` or ``offset`` event is
    listed and fired, and a laser it does not drive and that was off is not.
``state``
    The ``SLM:*``, ``FocusLock:*`` and ``SetupMode:*`` attributes, under
    their full names.

The block is taken when the file's attributes are: at the start of a
recording, and for every timepoint of a lapse.  Read it with
``imswitch.imcontrol.model.recording_participants.decode_participants``,
which takes the attributes as ``SharedAttributes.fromHDF5File`` /
``fromZarrStore`` return them and gives ``None`` for a file without the
block.

**Leaving out what did not take part.**  The block is added to the
attributes; nothing else changes unless ``recording.writeLegacyMetadata`` is
set to ``false`` in ``imcontrol_options.json`` (default ``true``; it has no
dialog).  A file then leaves out the ``Detector:*`` attributes of other
detectors, the ``Laser:<name>:*`` attributes of lasers that are not in the
block and the ``Rec:*`` attributes that are unset (``null``).  The
``ScanStage:*`` and ``ScanTTL:*`` attributes always keep their full device
lists, and everything else stays: replay and ImProcess read them.  Replay,
bead calibration and the ImProcess metadata summary read ``Laser:*`` and
``Detector:*`` of every device, so keep the default until those read the
block.

The block is not written by the Tiling panel or Live reconstruction when
the shared attributes could not be read at all (nothing can then be said
about who took part).  Simulated only; not yet tried on a rig.

Recording attributes
====================

These sit on the ``data`` array as ``recording:<name>`` and describe the
acquisition itself:

* ``detector_name``, ``dataset_path`` and ``source_format`` (``HDF5`` or
  ``ZARR``)
* ``planned_frames`` (also ``expected_frames`` and ``frames_per_stack``)
  and ``actual_frames``; ``planned_partitions`` and ``actual_partitions``
* ``completion_outcome``: ``complete``, or ``stopped_early`` when fewer
  frames were written than planned — a recording stopped before its end
* ``stop_reason``: present when the recording ended before its end for a
  reason other than Stop — a write error such as a full disk, a stalled
  detector, a changed ROI or binning — and says which
* ``discarded_frames``: frames the detector delivered beyond the plan
  (a free-running camera, extra trigger pulses) that were not written
* ``num_timepoints``, ``lapse_index``, ``single_lapse_file`` and, where
  set, ``lapse_interval_s`` and ``planned_start_time``, for lapses; ImProcess
  uses them to put a lapse back together (:ref:`improcess-time-lapse`)
* for a lapse that a graceful Stop (:ref:`common-stop`) ended before its last
  timepoint, every item it recorded also carries the lapse's own outcome in
  the same vocabulary: ``lapse_completion_outcome = "stopped_early"``,
  ``actual_timepoints`` (how many it recorded, beside the planned
  ``num_timepoints``) and ``stop_kind = "graceful"``.  Each of those items is
  complete -- its ``completion_outcome`` stays ``complete`` -- so the lapse is
  valid, only shorter.  A lapse stopped now, aborted or failed carries no
  lapse outcome: its last item says ``stopped_early`` itself, or the recording
  failed.  Zarr stores the same attributes; an OME-TIFF item carries them in
  its ImSwitch ``MapAnnotation``.

A detector that delivered no frame at all leaves a file or store without
``data``; its root then carries ``recording:detector_name``,
``recording:completion_outcome = "stopped_early"`` and
``recording:actual_frames = 0``.

A recording that *fails* after frames were written (a write error such as a
full disk, a stalled detector, a failed finalisation) keeps its file: what
was written is finalised, marked ``stopped_early`` with a
``recording:stop_reason`` naming the failure, and the failure message says
where the file is.  The recording is still reported as failed.  If even that
finalisation fails, the file is closed and left as written (for HDF5 with
``frames_committed`` and ``stream_complete`` set, so a reader sees the frames
written).  A recording that fails before writing any frame leaves no file.
In a single-lapse file the timepoints recorded before a failing one are
never removed.

When the recording was started with an acquisition layout (scan
recordings, when the scan panel supplies one), ``data`` also carries
``AcquisitionLayout:schema`` and ``AcquisitionLayout:json``, which map each
stored frame to its scan coordinates; see :ref:`acquisition-layout` below.
To see what a file's layout says without loading any pixels, run from a
source checkout:

.. code-block:: bash

   python tools/inspect_acquisition_layout.py <path> [detector]

.. _acquisition-layout:

Acquisition layout
==================

The layout is the contract between the scan that produced a recording and
every reader that has to put its frames back in place.  It describes the
*chronological event lattice* of the producer, independently of the array axes
of the container, so HDF5, Zarr and OME-TIFF files carry the same content.  The
model, serialisation and coordinate arithmetic live in
``imswitch/imcommon/model/acquisition_layout.py``; reconstructors must use its
helpers instead of repeating the index or serpentine arithmetic.

**Stored keys.**  Written per detector, with the detector's array metadata
(HDF5 and Zarr attributes on ``data``; an OME structured annotation in
OME-TIFF, restored by the TIFF reader to ordinary attributes):

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Key
     - Content
   * - ``AcquisitionLayout:schema``
     - ``imswitch.acquisition-layout/1``.  A different version is refused with
       ``UNSUPPORTED_SCHEMA_VERSION``.
   * - ``AcquisitionLayout:json``
     - The canonical layout as deterministic JSON (sorted keys, no spaces),
       at most ``MAX_INLINE_LAYOUT_BYTES`` (1 MiB) of UTF-8.  A larger layout
       fails the recording preflight with ``LAYOUT_METADATA_TOO_LARGE``.
   * - ``recording:completion_outcome``, ``recording:planned_frames``,
       ``recording:actual_frames``, ``recording:planned_partitions``,
       ``recording:actual_partitions``
     - The outcome of the recording, kept apart from the plan (see
       `Recording attributes`_).  ``planned_*`` may be absent for an
       until-stop recording.
   * - ``recording:frames_committed``, ``writing``, ``stream_complete``
     - Writer-liveness markers (below).

The pre-layout ``ScanStage:*``, ``ScanTTL:*`` and ``recording:*`` attributes are
still written for compatibility.

**Layout fields.**  The JSON object has:

.. list-table::
   :widths: 24 76
   :header-rows: 1

   * - Field
     - Meaning
   * - ``schema``
     - As above.
   * - ``payload_kind``
     - An open string.  Registered: ``detector-frame-stream`` (stored frames
       are the producer's events), ``assembled-image`` and
       ``reconstructed-image`` (loops map to array axes).
   * - ``detector``
     - The detector the layout belongs to.
   * - ``storage_axes``
     - The role of each array dimension, e.g. ``["frame", "detector_y",
       "detector_x"]``.  Independent of the OME/NGFF axes, which remain an
       interoperability projection (an OME ``T`` on a frame axis does not make
       it time).
   * - ``event_loops``
     - The producer's loops, outermost first.  Each has ``id``, ``kind``,
       ``count`` and optionally ``step``, ``unit``, ``direction`` (+1 or -1),
       ``labels``, ``storage_axis`` and ``device`` (the positioner that drove
       it).
   * - ``traversal``
     - Rules ``{loop_id, order, parity_loops}`` with ``order`` one of
       ``forward``, ``reverse`` or ``serpentine``.
   * - ``recorded_event_spans``
     - ``null`` when the detector recorded every producer event, otherwise
       the selection described below.
   * - ``partitions``
     - Splits across files, groups, timepoints, positions or tiles:
       ``{kind, index, planned_count, storage}``.
   * - ``modality``, ``scan_source``
     - Optional.  ``modality`` is set only when the workflow selected one; the
       scan does not infer it.
   * - ``provenance``
     - How the layout was obtained: ``recorded``, ``user-override``,
       ``legacy-adapter``, ``ome-ngff``, ``shape-inference`` or
       ``generic-fallback``.

Registered loop kinds are ``scan_x``, ``scan_y``, ``scan_z`` (producers may
also generate ``scan_axis_<n>``), ``condition``, ``time``, ``cycle``,
``plane``, ``repeat``, ``tile``, ``position`` and ``tcspc_bin``; unknown kinds
round-trip unchanged.  A repeated camera pulse is an explicit ``repeat`` loop.

**Event ordinals and spans.**  A stored frame obtains its coordinates by
mapping its position to a producer event ordinal and unfolding that ordinal
through ``event_loops`` (the last loop varies fastest), then applying
``traversal``.  Ordinals are zero-based and restart in every partition.  One
``recorded_event_spans`` entry ``{start, count, stride, period, repeats}``
selects ordinals ``start + repetition * period + item * stride`` for
``0 <= item < count`` and ``0 <= repetition < repeats``; ``period`` is
required exactly when ``repeats > 1``.  Spans are listed in stored-frame
order and are canonicalised on decode (an ordered selection that equals every
event becomes ``null``; equal consecutive runs merge into one periodic span),
so equal selections always serialise identically.  This is how a second
detector gated to one line-step condition, or an Advanced Scan row mask, is
described per detector.

**Traversal and direction.**  A ``serpentine`` rule reverses its loop when the
row-major flattened counter of its ``parity_loops`` (an ordered, contiguous
suffix of the loops immediately outside it, the last varying fastest) is odd.
Parity is evaluated over all producer events before detector selection, so an
unrecorded traversal still counts.  ``direction`` is the orientation of the
loop's logical index axis against the physical axis, not a traversal order; a
producer that stepped an axis monotonically emits ``forward`` whatever its
direction, and ``reverse`` is reserved for a genuine retrace.  Only ``scan_*``
loops carry a direction (``DIRECTION_ON_NON_SPATIAL_LOOP`` otherwise).
Consumers take physical placement from ``iter_physical_coordinates`` /
``physical_frame_coordinates`` and chronology from ``iter_recorded_coordinates``,
and never read ``direction`` themselves.

**Validation.**  ``validate_acquisition_layout(layout, shape=None)`` returns
``LayoutIssue`` records (``severity``, ``code``, ``message``, ``field``,
``loop_id``) with stable codes.  It rejects, among others: non-positive loop,
span or partition counts, duplicate loop or storage-axis names, labels that do
not match the loop count, traversal rules that target one loop twice or name a
missing loop, a serpentine rule without a valid parity suffix, spans that
address an event outside the loop product or the same event twice, a storage
rank that does not match the array, and (for ``detector-frame-stream``) a frame
count that differs from the loop product or the sum of the spans' counts.
``assembled-image`` and ``reconstructed-image`` forbid spans and require each
loop to map to a distinct storage axis of equal length.  An unknown payload
kind passes structural validation but a strict reconstructor refuses it until a
validator is registered; view-only may show it with a warning.  A reader skips
fields it does not know and reports each as an ``UNKNOWN_LAYOUT_FIELD``
warning.

**Completeness.**  A completed detector-frame recording whose frame count
differs from the plan is invalid; a ``stopped_early`` or still-writing source
returns an incompleteness issue instead.  The writer state is normalised from
the markers: the HDF5 side dataset ``stream_complete[0] == 1`` means finalised
even when the ``writing`` attribute could not be rewritten; otherwise
``writing`` false means finalised; ``writing`` true counts as active only for a
live source that follows the current writer, and is *unknown completeness* when
a file is opened later.  ``recording:frames_committed`` (HDF5: the side dataset
``frames_committed[0]``) is the readable-prefix barrier: frames
``[0, frames_committed)`` are safe to read while writing.
``recording:completion_outcome`` is written only at finalisation; a recording
that failed after writing frames is finalised as ``stopped_early`` with a
``recording:stop_reason``, which stands in for a shortfall against the plan.

**Resolution in ImProcess.**  A reader resolves a layout in a fixed order
(``imswitch/improcess/model/acquisition_layout_resolver.py``):

#. a validated user override: passed in, or an adjacent sidecar
   ``<source>.imswitch-layout.json`` keyed by a fingerprint of the source and
   the detector or dataset path (a mismatched fingerprint invalidates it);
#. valid ``AcquisitionLayout:*`` metadata;
#. a legacy adapter for a known producer (Advanced Scan, SNOUTY, MoNaLISA,
   TriggerScope raster, or plain ``ScanStage:*`` stage geometry);
#. OME/NGFF axes, when the container declares them explicitly;
#. shape arithmetic, or failing that a low-confidence generic frame stream.

An explicit layout that is invalid is an error and never falls through to the
later steps; only a valid override recovers it, and the rejected layout and its
issues stay in the result's provenance.  The result carries a confidence
(``certain`` for recorded and override, ``high`` for legacy adapters, ``medium``
for OME/NGFF and shape inference, ``low`` for the generic fallback) and is
exposed as ``DataObj.acquisition_layout``.  The raw source file is never
modified.

Reading back
============

In ImSwitch2 itself
    **File → Load parameters from saved HDF5 file…** (``*.h5`` /
    ``*.hdf5``) and **File → Load parameters from saved Zarr store…**
    read the attributes and offer them for the running setup in a
    confirmation dialog, device by device (see
    :ref:`load-settings-from-recording`).

In ImProcess
    Drop a file onto the main window or open it with **File → Quick load
    data…** (or **Virtual load data…** for a lazy stack).  ``DataObj``
    recognises the structured layout for both HDF5 and Zarr and exposes
    ``DataObj.attrs`` as a flat dict in the legacy ``Category:Subkey``
    form so existing reconstructor metadata adapters work unchanged.
    Every result reconstructed from the recording carries these
    attributes, complete, in its provenance, into every format it is
    saved in, so they survive the recording being moved or deleted (see
    :ref:`improcess-saved-result-contents`).

In ImageJ
    HDF5 files open with the *HDF5* plugin, which reads
    ``element_size_um`` for the voxel size.  Zarr files open via the
    `n5-ij <https://github.com/saalfeldlab/n5-ij>`_ plugin; OME-Zarr
    readers take axes and pixel size from the ``ome`` metadata.

In other tools
    Standard HDF5 / Zarr readers (``h5py``, ``zarr``, ``HDFView``)
    work directly.  The on-disk structure is plain-vanilla — no
    ImSwitch2-specific decoding required.

Known limitation
================

Only HDF5 can be kept in memory alone.  *Save in memory for
reconstruction* is refused before the recording starts for the Zarr and
TIFF formats, and *Save on disk and keep in memory* for TIFF: Zarr has no
memory store yet, and a TIFF recording is never handed over.  *Save on disk
and keep in memory* works for HDF5 and Zarr.  Use HDF5 for memory-only
recording until a ``MemoryStore`` policy is added.
