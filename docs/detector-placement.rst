******************
Detector placement
******************

Where is pixel (120, 340) of the camera on the sample, and which pixel of the
point scan sees the same spot? *Detector placement* answers this for every
detector of a setup, at whatever ROI, binning or scan it runs right now.

Two parts
=========

A detector's **placement** maps the pixels of the frame it delivers to the
**sample frame**, one coordinate system per microscope in micrometres, as
(y, x). It is made of two parts that change at different rates:

The grid
    How this frame's pixels sit on the detector itself. For a camera, the ROI
    offset and binning put each pixel on the chip; for a point detector
    (APD, PMT, time tagger), the scan geometry of the frame puts each pixel at
    a scanner position in µm. A display rotation or flip is one more step.
    The grid follows every setting and needs no calibration.

The calibration
    How the detector's chip, or the scanner, sits relative to the **reference
    detector**, whose own frame *is* the sample frame (a scanner: its µm; a
    camera: its chip times its pixel size). It is measured once with the
    Transform Calibration panel and only changes when the optics do.

Changing a camera's ROI or binning, or a scan's centre or range, changes only
the grid, so the placement stays right. A detector without a calibration is
placed by its pixel size alone and is marked *uncalibrated*: its size is
right, its position is not.

Setting it up
=============

1. Make a calibration between each detector and the reference with the
   Transform Calibration panel (**Transforms > Transform calibration panel**),
   or from two bead recordings, and save it under an id.
2. Open **Transforms > Detector placement…**, choose the reference detector
   and, for every other detector, the calibration that connects it to the
   reference. **Save**.
3. Scanner axes: the scanner frame is two scan devices, as (Y device, X
   device). Left empty, they are found from the first scan of the reference,
   by the axis each scanning positioner declares in the setup (``axes``:
   ``["Y"]``, ``["X"]``). If the positioners do not say, name the two devices
   in the window; until then nothing that involves the scanner is placed.

A calibration re-saved under the same id is read again with **Reload**.

The choice is saved in the user folder, ``calibrations/placement/<setup>.json``
(see :doc:`user-folder`), not in the setup file: the setup file's hash
identifies the rig in recordings, and choosing a calibration must not make the
same rig look new.

The window lists every detector with its status (reference, calibrated,
uncalibrated, or not placed and why) and how sure the use of its calibration
is:

exact
    The calibration states the ROI, binning and orientation of the image it was
    measured on (every calibration made with this version, and one made from
    recordings that carry the camera's ROI and binning).
assumed
    A calibration snapped from the live view by an earlier version states no
    ROI or binning. If its image has the size of the full chip it is taken as
    uncropped and unbinned; that is right unless the camera was binned and
    cropped to exactly that size. Recalibrate to be sure.
refused
    The same, but on a cropped image, or a point detector's image without its
    scan geometry: there is no way to know where its pixels were.
    Recalibrate.

Live overlay
============

**Transforms > Overlay detectors on the reference** draws every placed
detector's live image over the reference detector's, and keeps it there when
either detector's ROI, binning or scan changes. The reference's view keeps its
own coordinates, so the viewer's tools work as before. A detector that cannot
be overlaid is listed in the placement window with the reason.

The Transform Calibration panel's own *Apply* also draws a detector over
another. Only one of the two draws a given detector: when the panel applies
its own, the overlay steps back for that detector and says so.

Recordings
==========

Every recording carries, per detector, where its pixels were (under the
``Placement`` category of its metadata, ``Placement:<detector>:<key>``):

``native_to_sample``
    3 x 3 affine, the detector's own frame (a camera's chip in unbinned
    pixels; the scanner in µm, in ``sample_axes`` order) -> sample
    ``(y, x)`` µm: the calibration part, for every detector.
``pixel_to_sample``
    3 x 3 affine, ``(row, col, 1)`` of the pixels as saved -> sample
    ``(y, x)`` µm. **Cameras only**, whose ROI and binning are set before a
    recording starts. For a point detector it is empty: its grid is the
    recording's own scan geometry (``ScanStage:*``), to be combined with
    ``native_to_sample``; the live frame shown before recording may be of
    another scan.
``grid``
    A camera's grid part alone (pixels -> chip).
``sample_axes``
    ``[Y device, X device]`` when the reference is the scanner.
``status``, ``reference``, ``calibration``, ``conversion``, ``notes``, ``error``
    What the placement was made from, as in the placement window; ``error``
    says why a detector's pixels are not placed.

Scripting
=========

``getDetectorPlacement(detectorName)`` gives the placement as above;
``mapDetectorPoints(points, fromDetector, toDetector)`` maps ``(row, col)``
pixels of one detector to another's, or to sample µm when ``toDetector`` is
empty; ``setDetectorOverlay(enabled)`` turns the live overlay on or off. See
:doc:`scripting`.

Limits
======

- Point detectors are placed only on scan panels that publish their frame
  geometry (Simple point scan, Advanced scan, event-triggered scans). Expert,
  SimpleMoNaLISA and TriggerScope scans do not yet; their detectors are
  listed as not placed.
- A scan of two devices defines the scanner frame; a scan of other devices
  (an XZ scan, a piezo instead of the galvos) is not placed in it, and a
  virtual (``mock``) axis is re-zeroed for every scan and cannot be placed. A calibration holds while
  its premises do: which way a scan device counts positive, its µm per volt,
  and the lag of a swept axis (a changed dwell time may move the image).
- The smart pipeline still refuses to run a calibration on another camera
  grid than it was measured on; it does not use placements yet.
- ImProcess does not read the placements of recordings yet.

Simulated only; not yet tried on a rig.
