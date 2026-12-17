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

In ImProcess
============

A recording opened in ImProcess knows where its pixels are in the sample:
the placement its file states (a camera's ``pixel_to_sample`` as recorded; a
point scan's rebuilt from the recording's own ``ScanStage:*`` scan; a camera
without a recorded matrix from its ROI and binning). The placement belongs to
the pixel grid: a step that keeps the grid (a filter, a threshold, a
projection) keeps it, a step that makes a new grid (a crop, a resize) does not,
and a result saved as HDF5 or Zarr reopens with it (a TIFF save keeps neither
the grid identity nor the placement). Two recordings are related only when they
were placed in the same **sample frame**: the same setup (``setup:hash``; the
setup's name is not enough, many rigs share one) and reference detector. A
point scan is rebuilt from the recording's own scan, with the scanner axes and
whether each scan device sweeps as the setup declared them when it was
recorded; a camera's recorded matrix is used only for an image of the frame
size it was written for. The sample frame is the microscope's field, so recordings
made at different stage positions are related as if the stage had not moved.

**Overlay by placement** (*Tools > Registration*) puts recordings of different
detectors on one grid. Select the result whose grid you want first, then the
others:

- *Overlay (channels)*: every input as a channel on the first one's grid, ready
  for *Make composite*: a camera image over a point scan, say;
- *Second input on the first's grid*: only the second input, resampled, to
  compare, subtract or measure pixel by pixel.

The output is on the first input's grid, so ROIs drawn on it measure the same
pixels. Where an input has no pixels the output is NaN (or 0, as chosen), and
the result's metadata says how much of the grid each input covered. Inputs
without a placement, from another setup or that do not overlap are refused
with the reason. Labels keep their ids (nearest neighbour). The step is
replayable like any other.

**ROIs across detectors.** An ROI drawn on one detector's recording is shown as
*registered* on another detector's recording of the same setup. Measuring
through a transform is never done silently: select the ROIs, show the other
result and use *Rescale to this result…* in the ROI manager; the ROIs are then
rewritten in its pixels, exactly for rectangles and polygons.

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
- ImProcess overlays by resampling into one result; the viewer does not yet
  show several results placed in the sample at once.
- A recording whose placement was a polynomial calibration has no placement in
  ImProcess (only affine placements are recorded).

Simulated only; not yet tried on a rig.
