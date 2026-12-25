*********
ImProcess
*********

``ImProcess`` is ImSwitch2's post-acquisition processing module.  It is the
generalized successor of the older ``ImReconstruct`` module: where
``ImReconstruct`` was hard-wired to MoNaLISA SIM reconstruction,
``ImProcess`` exposes a small plugin system so that every acquisition
ImSwitch2 can produce — MoNaLISA, STED, FLIM, confocal, widefield,
WidefieldSTARSS, SNOUTY lightsheet — can be opened, viewed and
post-processed with the same shell.

.. image:: ./images/improcess-window.png
   :alt: The ImProcess module of ImSwitch2 showing a MoNaLISA reconstruction
         of OMP25 on the outer mitochondrial membrane, with a line profile
         fitted by two Gaussians
   :align: center

The ImProcess window after a MoNaLISA reconstruction of OMP25, a protein of
the outer mitochondrial membrane: the active reconstructor's parameters (here
*MoNaLISA*), the loaded data and the raw frames on the left, a line profile
across the reconstruction with a two-Gaussian fit in the middle, the
reconstructed image on the right, and the results table below.

.. toctree::
    :hidden:

    improcess-workflows
    improcess-napari-plugins
    improcess-fiji

Launching ImProcess
===================

ImProcess can run in three modes:

1. **As an ImSwitch2 module** — alongside ``imcontrol``, started by the
   main ImSwitch2 launcher.  This is the default when ``modules.json``
   lists ``"improcess"`` in the ``enabled`` array.
2. **Stand-alone** — direct entry point, useful when you only want a
   viewer / post-processor on your laptop with no microscope attached::

       python -m imswitch.improcess

   It still reads the ``processing`` block of the setup file selected in
   ``imcontrol_options.json``, so the same setup decides which plugins are
   loaded.  Only when no setup file can be read, or the block lists no
   ``reconstructors``/``processors``, does the registry fall back to the
   ``view-only`` reconstructor + the ``drift-correct`` processor.
3. **With a processing-only setup** — either way, selecting one of the
   processing-only setup files in ``imcontrol_options.json`` makes ImProcess
   load exactly the plugins you want (e.g. MoNaLISA).  See
   :ref:`improcess-processing-presets` below.

Data ingest
===========

Any file ImSwitch2 / ImControl can write is native to ImProcess:

* **HDF5** (``.h5``, ``.hdf5``) — the default ImSwitch2 recording format
* **Zarr** (``.zarr`` directories)
* **TIFF** (``.tif``, ``.tiff``)

There are three ways to open data:

* **Drag and drop.** Drag one or more ``.h5``/``.hdf5``/``.hdf``,
  ``.tif``/``.tiff`` or ``.zarr`` files onto the main window; other files
  are rejected with a status-bar message.  Files with multiple datasets
  prompt a dataset picker.
* **Directory watcher.** Point the watcher pane at a root folder and
  tick *"Start monitoring"* — new timelapse sub-folders are picked up as
  they appear and streamed through the active reconstructor.
* **Manual load.** *File → Quick load data…* (also on the File toolbar and
  as the *Quick load data* button in the Actions dock) opens a file as the
  current data; *Virtual load data…* opens it lazily.  *Add data* in the
  Multidata dock adds files to the multidata list.  Localization tables
  (CSV/TSV, see `Importing localization tables`_) and tiling manifests open
  only through *Quick load data…*, not by drag and drop.

With the **Time lapse** reconstructor active, opening any one file or group
of a time lapse opens the whole lapse as one stack (see `Time lapses`_).

A recording ImControl saves with **Save in memory for reconstruction**
(HDF5) or **Save on disk and keep in memory** (HDF5 or Zarr) reaches
ImProcess the moment it is finished.  The **In-memory recordings** setting in the Multidata dock
decides what happens then: *List only* adds a row marked ``(MEMORY)`` to
open by hand, *Open as current data* opens it at once, and *Open and
reconstruct* opens it and runs the active reconstructor on it, so the result
is in the results list before you look.  The setting is kept per computer in
``improcess_options.json``.  A recording kept in memory only is saved to its
planned path with the dock's *Save* action; until then a result made from it
records a source that was not persisted.

A reconstruction ImControl's live reconstruction tool made (see :doc:`gui`,
*Live reconstruction tool*) arrives the same way when its **Send to
ImProcess** button is pressed: it joins the reconstruction list as the
current result, with the provenance the live run recorded, and the status
bar says where it came from.

When a recording is opened, ImProcess works out its **acquisition layout**
— which frame belongs to which scan position, time point or condition.  A
user override stored beside the file as ``<file>.imswitch-layout.json``
wins (it is tied to the file's fingerprint, and there is no GUI to write
one yet); otherwise the layout the recording itself declares is used, and an
invalid declared layout is an error rather than a reason to guess.  Only a
file that declares none falls back to reading older metadata (advanced scan,
SNOUTY, MoNaLISA, TriggerScope raster, stage positions), then OME axis
labels, then the array shape.  Whatever the active reconstructor finds
wrong with the source — a scan stopped early, a loop it cannot place — is
shown as a warning in the Parameters dock.

Plugin architecture
===================

ImProcess defines two plugin shapes:

* ``Reconstructor`` (``imswitch.improcess.reconstructors.base``)
  Turns a ``DataObj`` into a ``ProcessingResult``: a recording, or any image
  result of another step handed over as one (a reshape, a crop, another
  reconstruction -- see :ref:`improcess-input-contract`).  Examples: ``monalisa``, ``view-only`` (the no-op
  pass-through), ``widefield-starss`` and the SNOUTY reconstructors.
* ``Processor`` (``imswitch.improcess.processors.base``)
  Operates on a ``ProcessingResult`` and returns one or more new results.
  Stackable.
  Modality-agnostic by design — a single ``drift-correct`` works for
  any plugin output that has a time axis, and ``frc`` works on 2D image
  planes.  ``projection`` collapses any selected axis with max / mean /
  sum / median / standard-deviation modes.  ``stack-split`` and
  ``channel-split`` can publish several results from one source result.
  ``segmentation`` thresholds a
  2D plane and extracts connected regions.  Future processors include lifetime
  overlays.

Both shapes are registered with a ``PluginRegistry``.  The
registry is populated at startup, either from a config block or from
standalone defaults.

Menus and toolbars
==================

The main window has the menus **File**, **Image**, **Operations**,
**Tools**, **Plugins**, **Shortcuts**, **View** and **Preferences**, and
five always-visible toolbars — *File tools*, *Image*, *Image operations*,
*Tools* and *Plugins* — for operations that should be available regardless
of the active reconstructor.

.. figure:: images/improcess-controls.png
   :alt: ImProcess controls for files, reconstruction, display, image operations and measurement

   The split and merge arrows show the direction channels travel. Separate
   colored layers represent an editable composite, while a single frame
   with three bands represents an RGB image.

The **File** menu loads data (*Quick load data…*, *Virtual load data…*),
saves results (see :ref:`improcess-saving`), exports the displayed image as a
figure (*Export figure…*, see :ref:`improcess-figures`), and exports and runs workflows
(*Export workflow of current result…*, *Run workflow…*, *Run workflow on
selected results…*, *Run workflow over files…*; see
:doc:`improcess-workflows`).  **Preferences → Default folders…** sets
where the open and save dialogs start (see :ref:`improcess-saving`).  The
*File tools*
toolbar carries quick load, virtual load, *Save result…* and *Export figure…*. When the Graph panel is loaded, *Export graph…* saves its current plot as PNG or SVG.
*Virtual load data* opens the selected TIFF/OME-TIFF, HDF5 or Zarr dataset
as a lazy current-data source so the raw-data panel can show the mean image
and individual frames without materializing the whole stack first.  Normal
*Quick load data* keeps the eager behaviour.

The *Image* toolbar and the matching **Image** menu change only how the
active result is displayed:

* *Auto contrast* — percentile-based display-level stretch on the active image
  layer.
* *Brightness/Contrast...* — a modeless histogram dialog with numeric minimum
  and maximum controls, sliders, saturated-pixel auto contrast and whole-stack
  versus current-view histogram scope.
* *Reset contrast* — reset the active layer to the finite data range.
* *LUT* — set the colormap, including ``hot``, for the active image layer and
  persist it on the active result or display-layer component.
* *Channels...* — show display-layer channel controls with per-layer
  visibility and LUT settings.
* *Reset view* — restore the reconstruction viewer camera.
* *Gallery* — show the slice on screen and the next ones beside it: 2 (2×1),
  3 (3×1), 4 (2×2), 6 (3×2), 8 (4×2), 12 (4×3), 16 (4×4) or 25 (5×5) tiles,
  left to right and top to bottom, each with its plane number. Tile 1, framed
  in green, is always the slice on screen: moving the slider (or the Sorter
  going to the next plane) moves the whole gallery by one, and past the end
  of the stack the tiles stay empty. The gallery runs along the axis last
  moved and shows the active image layer, with its contrast, LUT and gamma,
  in place of the image layers (several channels: the active one only). Tile
  1 is exactly where the image is, so the cursor coordinates, ROIs,
  annotations and other overlays are right on it and only on it. Only the
  shown planes are read, so a large lazy stack stays lazy; nothing about the
  result changes. *Off* restores the single slice and the camera. It replaces
  napari's grid button (which puts layers, not slices, side by side) and is
  not available with separate image windows or in a 3-D or transposed view.
  The gallery goes away when the viewer turns to 3D (the setting stays) and is
  drawn again, fitted, when it returns to 2D.

**The 3D view.**  napari's 3D button shows the result as a volume.  The viewer
follows the rules of the live view's 3D view (see "The 3D view" in
:doc:`gui`):

* The three displayed axes are always z, y, x (found by the axis labels), in that
  order.  A view mode that transposes the data for 2D (*Bottom side*,
  ``(y, z, x)``; *Left side*, ``(x, z, y)``) would otherwise draw a mirrored or
  turned volume; in 3D it instead **aims the camera**: *Standard* looks along z,
  *Bottom* along y (the z-x plane in front) and *Left* along x (the z-y plane in
  front), with the handedness of the default view.  Rotate freely afterwards;
  the camera is aimed again only when the plane changes (a result without
  spatial labels, or ``Y`` for ``y``, does not turn it).  The remembered
  per-result axis order is for 2D only and is put back when the viewer returns
  to 2D.
* Entering 3D looks down z; rotations are kept while in 3D, and re-fitting the
  view (a new result, *Reset view*) re-centres and zooms without turning the
  volume.  napari's own reset button resets the angles too.
* The **3D rendering** box under *Choose view* sets how volumes are drawn in
  3D: *Attenuated MIP* (the default), *MIP*, *Iso*, *Translucent*, *Average*,
  plus a movable *Slice plane*, *Perspective*, *Axes*, *Scale bar* and **Focus**
  (fade what lies further than a radius from the view's centre; double-click a
  structure to centre on it; see "The 3D view" in :doc:`gui`).  It applies
  in 3D only and is kept for the session (not saved with the setup).  *Axes* and
  *Scale bar* are set only when you change them there; entering 3D leaves the
  overlays as you had them.
* A result that is 3D geometry (a localization cloud in 3D, the Poincaré
  sphere of a polarisation map) takes the 3D canvas and gives it back when the
  next result is not one; a viewer you turned to 3D yourself stays 3D.
* For orthogonal slices the napari plugin
  `napari-orthogonal-views <https://github.com/andy-sweet/napari-orthogonal-views>`_
  can be installed next to ImSwitch2 (not bundled or tested with it).

The *Image operations* toolbar and the matching **Operations** menu publish
new results:

* *Duplicate* — create a new array-backed result from each selected result.
* *Crop/Substack...* — create a ranged subset with first/last/step controls for
  every result axis.  *Crop from* fills the Y and X ranges from the bounding
  box of an area ROI in the ROI manager (clipped to the image); the ranges
  stay editable, and editing one returns the chooser to *Manual*.  The same
  table appears in the ``stack-subset`` processor panel.
* *Max projection* — create a max projection using the projection processor's
  default stack-axis choice.  The **Projection** panel exposes the rest of
  ImageJ's *Z Project*: the axis, the statistic (max / mean / sum / median /
  standard deviation) and a *First slice* / *Last slice* range, 1-based and
  inclusive, defaulting to the whole axis.  Projecting one axis of a
  hyperstack keeps the others, so a ``TZYX`` stack projected on ``Z`` stays a
  ``T`` series.
* *Split stack* — split each selected stack into one result per plane along the
  selected stack axis.
* *Split channels* — split a ``C``, ``Channel`` or ``Base`` axis into one
  result per channel.
* *Merge channels...* — merge loaded results into a new ``C``-axis channel
  stack. The dialog lists every loaded result (and the components of
  multi-layer results), pre-checks the reconstruction-list selection, and
  merges in the listed order, which is the channel order. *Create composite*
  publishes the merge as coloured display layers instead of a greyscale stack
  with a channel slider. Inputs are whole results or named components, so the
  channels of one multi-layer result can be merged among themselves; the
  planes of a plain stack are not listed individually — split it first with
  *Split stack*, which the dialog says when a single stack is checked.
* *Stack/Combine...* — combine the selected results into one: stack them
  along a new axis, concatenate them along an existing axis, or (the dialog's
  default, *Automatic*) do whichever fits. Axis labels, pixel scales and scale
  units must agree, so physically different arrays never silently become one
  calibrated stack. Two differences are forgiven because they are not
  differences in the pixels: singleton axes one input has and another lacks
  (a ``(1, 1, 1, 1, Y, X)`` MoNaLISA result combines with a ``(Y, X)`` image;
  the combined result keeps only the axes they share, the join axis
  included), and a length unit stated differently (``nm`` against ``um``,
  converted before the scales are compared; the output takes the first
  input's unit). The same applies to *Merge channels* and to the
  compatibility check of the *Image calculator*.

  The dialog offers, rather than only refuses. It says in words what the
  current settings will do and the shape and axes of the result, and it
  updates as the options change. *Automatic* stacks equal-rank inputs on a new
  axis and appends lower-rank data to the axis it lacks: a ``Y, X`` plane to
  a ``Z, Y, X`` stack, a stack to a ``T, Z, Y, X`` series, several planes and
  a stack in any order. The planes come in the order listed and the result's
  axis labels and scales are the higher-rank input's. When the labels do not
  say which axis is missing, an *Append along* chooser appears, filled in with
  the likeliest axis. *Pad to a common size* handles inputs that agree in
  everything but the size of the Y/X plane: each is padded to the largest
  size, centred or at the origin (top-left corner), with zeros, NaN (float
  data) or the edge pixels. Only the plane is padded, never the number of Z,
  T or C planes, and never to more than 2 times an input's size along an axis
  unless *Allow padding beyond 2x* is ticked, so a 64 px image is not buried
  in a 4096 px one by mistake; the share of padding is shown, with a warning
  from a quarter of the result. What was padded, per input and axis, is kept
  in the result's ``metadata["padding"]``. Padding is not resampling: inputs
  whose pixel scales differ are still refused, with a pointer to
  *Scale/Resize*, and mismatched axis labels or order point to *Swap /
  Relabel Axes*. When the inputs differ only by size, rank, or both, the
  dialog shows the one-click option (*Pad to common size*, *Append to axis
  Z*, or both) together with the resulting shape. The result always has a
  pixel grid of its own, as before. Workflows and scripts that give
  ``mode: stack`` or ``concatenate`` and no padding parameters behave exactly
  as they always did.
* *Image calculator...* — combine exactly two loaded results with pixel-wise
  add, subtract, multiply, divide, minimum, maximum, average or absolute
  difference operations.  A label mask published by the ROI manager's
  *Create Mask* can be one of the two, so a mask can be applied to the image
  it was drawn on.
* *Make composite* — create a composite result that renders a channel-like axis
  as independently-scaled colored display layers.
* *Make RGB* — bake a channel-like axis into a channel-last RGB visualization
  result for display/export.

The contrast, LUT and channel-visibility operations are display-only: they
update the Napari image layer and the active ``ProcessingResult`` display
settings, including per-display-layer settings for composite outputs, but do
not alter pixel data.  Duplicate, crop/substack, max projection, merge
channels, stack/combine, image calculator, make composite and make RGB
publish new ``ProcessingResult`` objects into the reconstruction list. Split
stack and split channels publish multiple ``ProcessingResult`` objects and
make the final split result current.

The *Tools* toolbar and **Tools** menu hold Fiji-like panel buttons for
Graph, Profile, ROI manager, ROI stats, Projection, Segmentation, Metadata
and Results.  The toolbar's **Tools ▾** button (also **Tools → Analysis
tools**) lists every built-in analysis tool the way Fiji's menus do: clicking
it shows the categories, hovering a category shows its tools — FRC, PSF
resolution, Colocalization, Multicolor, Drift correction, Denoise and a
generic parameter panel for each remaining processor.  A tool whose panel is
open is ticked.  Picking a tool registers its processor when needed, opens its
panel — or raises it when it is already open — and keeps the panel in the
saved dock layout; hovering one shows what it does.  **Every analysis panel
described on this page can be opened this way at any time** (the SMLM render
controls excepted); the ``…Panel`` keys of the setup file (see `Config
schema`_) only decide which ones are open at startup.

The categories, in menu order, are *Dimensions and channels*, *Transform*,
*Filters*, *Math*, *Restoration*, *Registration*, *Segmentation*,
*Measurement*, *Resolution and PSF*, *Spots and points*, *SMLM*,
*Visualization*, *ROI*, *Exploration* and *Scripting*
(``imswitch/improcess/processors/categories.py``); the workflow editor's
palette uses the same order.  A built-in processor must name one of them in
its ``category`` attribute (a test checks it).  A drop-in plugin may name its
own category: it is shown after the listed ones, and *Other* always comes
last.

Each analysis tool runs one processor at a time and publishes its output
back to the reconstruction list.  To keep a sequence of steps and run it
again — on the same data or on other files — export it with *File → Export
workflow of current result…* and run it from the File menu or with
``python -m imswitch.improcess.workflows`` (see :doc:`improcess-workflows`).

A reconstructor's parameter panel follows one rule for every value the
selected input determines (MoNaLISA's pixel size; SNOUTY's camera pixel,
scan step, cycles and planes per cycle; SMLM's pixel size): **the panel shows
what the selected file says; what you edit stays and wins; the hint says
which** (from the file and the key it came from, the plugin default because
the file gives none, or set by you with what the file says).  An unedited value
follows each newly selected file and goes back to the default when the next
file gives none, never keeping the previous file's value.  A headless run of
the same input without that parameter written takes the same value, because
panel and run call one lookup.  A written parameter always wins in both.

Reconstructors have the same runtime path.  The reconstructor picker at the
top of the Parameters dock offers only the reconstructors that are registered,
and the setup file's ``processing.reconstructors`` list decides which
built-ins those are — so a setup that names only MoNaLISA never shows the
others.  **Tools → Load reconstructor** lists every reconstructor ImProcess
knows about but has not loaded (in practice the built-ins the setup file did
not name, since drop-ins are registered whenever they are present) with a
one-line description; picking one registers it for the session, adds it to
the picker and makes it active.  Nothing is written to the setup file: to
keep a reconstructor across sessions, add it to ``processing.reconstructors``
(the config editor offers every known id, drop-ins included).

The *Plugins* toolbar's **Plugins ▾** button (also **Plugins → Analysis
plugins**) does for drop-in processors what **Tools ▾** does for built-ins,
grouped by the categories the plugins declare, with *Browse online
plugins...* at the bottom (see `Drop-in analysis plugins`_).  The
**Plugins** menu has *Browse online plugins...*, *Open plugins folder...*,
*Add plugin file...*, *Reload plugins* and a *napari plugins* submenu, which
sends the current result to installed napari plugins and takes their layers
back (see :doc:`improcess-napari-plugins`).

The **View** menu shows or hides each dock, shows or hides the
*Reconstructions list* pane, and *Reset layout* restores the default dock
arrangement: *Parameters*, *Actions* and the *Current data* / *Multidata
management* / *Directory watcher* tabs in a column left of the viewer, and
the *Results* table in a strip under it.  A tool opened from **Tools ▾** or
**Plugins ▾** becomes a tab of a column right of the viewer (about 380 px
wide at 1920 × 1080); *Profile* and *Graph* become tabs under those tools in
the same column, where a plot has height without taking it from the image.
**View → Layouts** keeps arrangements under a name, with the tools that were
open, as in ImControl (see "Named layouts" in :doc:`gui`).
A layout you arranged is saved and restored as it was; a tool it does not
mention is placed by the same rule.  Moving, floating and hiding docks works
as in ImControl (see "Moving panels" in :doc:`imcontrol-setups`).

The viewer can be made as small as about 200 px high: the *layer controls*,
*update levels* and *layer list* beside its canvas scroll when the viewer
has less height than they need, the layer controls keeping theirs longest.
The *Choose view* options are at the top of the *Reconstructions list*
pane.

The **Shortcuts** menu lists the current key bindings and opens the editor
(*Configure shortcuts…*).  The defaults follow Fiji: ``Ctrl+O`` quick load,
``Ctrl+Shift+O`` virtual load, ``Ctrl+S`` save result,
``Ctrl+Shift+S`` save all results, ``Ctrl+Shift+C``
brightness/contrast, ``Ctrl+Shift+Z`` channels, ``Ctrl+Shift+D`` duplicate,
``Ctrl+Shift+X`` crop/substack, ``Ctrl+H`` graph, ``Ctrl+K`` profile,
``Ctrl+T`` ROI manager and ``Ctrl+M`` ROI stats; the ROI manager adds its
own (see `ROI manager panel`_).  Every other action is unbound but can be
bound.  Changes are saved to ``improcess_shortcuts.json`` in the
``ImSwitchConfig`` folder; see :doc:`working-in-imswitch2` for the editor.

Toolbar icons are selected through ImProcess semantic action IDs and rendered
with QtAwesome when available, with Qt standard icons as a fallback.  This
keeps icon choices centralized while allowing each action to retain its
existing text, tooltip and menu entry.

.. _improcess-multi-result-operations:

Operating on several reconstructions
------------------------------------

Two different things are meant by "several results", and ImProcess offers
both:

* **One operation consuming several results.** Merge channels, Stack/Combine
  and the Image calculator take two or more results and produce one output.
  They are enabled whenever at least two results are loaded — not only when a
  compatible multi-selection exists — and open a picker over everything
  loaded, with the reconstruction-list selection pre-checked. Inputs that
  cannot be combined disable OK and name the reason (differing shape, axis
  labels, pixel scales or scale unit) instead of leaving a silently dead
  button. Two-image FRC works the same way and can compare two separate
  reconstructions.
* **One operation applied to each of several results.** Duplicate, max
  projection, split stack, split channels and make composite run over every
  selected result, skipping the ones the operation does not apply to.
  Processor panels offer the same thing through their *Apply to* selector
  (*Current result* / *Selected results* / *All results*), so a denoise or a
  drift correction can sweep a whole session's reconstructions in one run.
  One input failing does not discard the outputs of the others; the panel
  reports how many failed and why. Crop/Substack and Make RGB stay
  single-result, because their dialogs are parameterised by one result's axes.

Both paths publish through the usual result pipeline, so the bulk-publish
confirmation still guards against flooding napari with layers.

.. _improcess-saving:

Saving results
==============

*File → Save result…* (``Ctrl+S``) saves the active result; right-clicking an
entry of the result list and choosing *Save result…* saves that entry.  The
dialog offers the formats of that result and no others, the usual one first:

* an image offers OME-TIFF (``.ome.tif``), then HDF5 (``.h5``) and OME-Zarr
  (``.ome.zarr``); pixel size, axis labels and units are written with the
  pixels;
* a localization table offers Picasso HDF5, CSV, ThunderSTORM CSV and
  ImSwitch2 HDF5 (see :ref:`improcess-saving-localizations`);
* a result that is not an image (a curve, a table, points, a single value,
  an FRC, colocalization or PSF measurement) offers HDF5 (``.h5``) first,
  then Zarr (a plain ``.zarr``) and CSV; see :ref:`improcess-saving-non-images`;
* masks offer what their kind can be written as (HDF5, TIFF).

**The entry selected in the dialog decides the format**, not the suffix of the
name typed: two entries can share a suffix.  A name typed without a fitting
suffix gets the entry's suffix appended.  When the save succeeds the status bar
names every file written; when it fails a message says why, and nothing is
left half-written.

*Save all results…* writes every result in the list into one chosen folder,
each in the first format of its kind, as ``<name>.reconstruction<suffix>``
(``.ome.tif`` for an image, ``.hdf5`` for a localization table), numbering a
name that already exists.  A result that cannot be saved does not stop the
others: the status bar says how many were saved and a message names the ones
that failed.  *Save coefficients of reconstruction…* and *Save all
coefficients…* apply to MoNaLISA results only.

**Preferences → Default folders…** chooses where the dialogs start.
*Open data from* sets the folder for *Quick load*, *Virtual load* and
adding data.  *Save results to* sets the folder for the save dialogs; left
empty, they start in the data folder.  Either can be cleared to have no
default.  The folders are kept between sessions in
``improcess_options.json`` in the ``config`` folder of ``ImSwitchConfig``,
next to ImControl's ``imcontrol_options.json``.

A save is planned before anything is written: every file is written beside
the target first and then moved into place, the main file last, so a failed
save leaves the folder as it was.

Every result carries its **provenance**: the source file and its
fingerprint, the reconstruction and every processing step with their
parameters, and the ROI set (and its revision) of a run restricted to a
region.  A saved file keeps it — in the OME-XML description of an OME-TIFF,
in the attributes of an HDF5 file or Zarr group, and in a
``<name>.provenance.json`` companion for formats with no metadata slot, such
as CSV.  The Metadata panel shows it for the selected result, including the
step list recorded as ``processing_history``, and ``python -m
imswitch.improcess.workflows replay`` turns a saved file's record back into
a workflow (see :doc:`improcess-workflows`).  A step that ran once per
timepoint is still one step in the record, with ``iterated_over`` saying
over what (:ref:`improcess-provenance-loops`).


.. _improcess-saving-non-images:

Results that are not images
---------------------------

A curve, a table of measurements, a set of points or a single number is saved
as **HDF5** or **Zarr** with the same content in both, or as **CSV**.  HDF5
and Zarr hold everything the result has; a CSV holds one table and puts the
provenance in a ``.provenance.json`` beside it.  None of them can be a TIFF,
so a Session whose save format is OME-TIFF writes these results as HDF5
(as Zarr when the Session saves Zarr) instead of leaving them unsaved.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Result
     - In the HDF5 file or Zarr store
   * - Points, point tables (spot detection, bead FWHM, napari points)
     - ``coordinates`` (N × D), one array per column under ``properties``;
       attributes ``axis_names``, ``coordinate_scale``, ``scale_unit`` and
       ``metadata`` (with the points' ``frame``).
   * - A value, an event
     - attributes ``value`` and ``unit``, or ``fired`` and ``payload``; the
       same row as a table under ``table``.
   * - A curve (a per-frame or per-plane measurement)
     - the values as a one-axis array (``data`` in HDF5, ``0`` in Zarr) with
       the axis label and scale.
   * - FRC, colocalization, PSF measurement
     - the arrays and attributes each has always written to HDF5, now also in
       Zarr, plus the graphs under ``plots`` and the Results rows under
       ``table``.
   * - A measurement (below)
     - ``plots``, ``table`` and ``arrays``.

Three pieces are shared.  A **table** is a group with one array per column
(numbers as float64 with empty cells as NaN, whole numbers as int64, yes/no as
bool, anything else as UTF-8 text) and the column order in its ``columns``
attribute.  **Plots** are a group per graph (``plots/0``, ``plots/1``, …) with
``title``, ``x_label``, ``y_label`` and ``metadata`` attributes, and a group
per series (``series/0/x``, ``series/0/y``) with its ``name``, ``kind`` and
``style``; a series drawn against the sample index has no ``x``.  The root
attribute ``imswitch_result`` names the result type, its kind and its layout.
Text is UTF-8 in both containers; an attribute that is not a number (NaN,
infinity) is the text ``"NaN"``, ``"Infinity"`` or ``"-Infinity"`` in Zarr.
With ``h5py``::

    with h5py.File("cells_spots.h5") as f:
        yx = f["coordinates"][:]                # (N, 2)
        area = f["properties/area"][:]
        frame = json.loads(f.attrs["metadata"])["frame"]

**Reopening.**  A saved result that is not an image opens as what it was: from
the Session's result list, *File → Quick load data…* or a dropped file,
points come back as points in their frame with
their columns, a value as a value, a curve in the Graph panel and not as a
one-pixel-high image.  An FRC, colocalization or PSF file comes back as a
*measurement*: its graphs and its table, without the analysis panel that
produced them.  HDF5 point tables written by 0.4.0 open too.

**A measurement from a script.**  A Python step whose answer is curves and
numbers makes a *measurement* with ``make_measurement``; it is drawn in the
Graph panel, its rows go to the Results dock, and it saves as above::

    out = make_measurement(
        {"raw": (t, counts), "fit": (t, fit)},
        table={"tau_s": 1.2, "r2": 0.98},
        x_label="t (s)", y_label="counts",
        residuals=counts - fit,
    )

(``MeasurementResult`` in ``imswitch.improcess.model.measurement_result`` is
the class behind it, for a plugin.)

As CSV a measurement writes its table; one without a table writes its curves
side by side, an x and a y column per series.

Localization tables have their own formats
(:ref:`improcess-saving-localizations`) and are not written to Zarr.

.. _improcess-saved-result-contents:

What a saved result contains
----------------------------

A saved result holds:

* its **pixels**;
* its **axes, scales and units** (OME metadata, ``element_size_um``, NGFF
  ``multiscales``);
* the **provenance of every step** that made it, as above;
* the **complete metadata of each original recording** it was made from.

The last one means a result keeps its recording's settings — the
``ScanStage:*`` step sizes and lengths, ``Laser:*``, ``Detector:*``, the
acquisition layout, every attribute ImControl wrote (see
:doc:`Hdf5datafile`) — even when the recording itself is moved or deleted.
They sit in the provenance's *source* record, one per recording, so a
result made from two recordings carries both, separately, and a chain of
steps on one recording carries it once:

* ``attrs`` — the attributes as ImProcess reads them (for HDF5 and Zarr the
  file's root attributes overlaid by the dataset's, with a detector group's
  ``metadata/`` flattened in; for a TIFF its OME pixel and annotation
  attributes), complete and with their types: arrays keep their dtype and
  shape, bytes stay bytes, numpy scalars stay numpy scalars. Their digest is
  the fingerprint's ``attrs_digest``, so the stored copy can be checked
  against it;
* ``file_attrs`` — HDF5/Zarr root attributes that a dataset attribute of
  the same name hides in ``attrs``; for a TIFF the first page's text tags
  (``ImageDescription`` holds the OME-XML or ImageJ header);
* ``group_attrs`` — the attributes of the groups above the array (a
  detector group's ``ome_xml``/``ome``, a ``scanN`` group);
* ``lapse`` — a time lapse opened as one source: the opened point's
  metadata and every point the run read, each as what differs from it;
* ``manifest_document`` — a tiling run: its ``tiles.json`` manifest (the
  tiles' own files are named there, their attributes are not copied).

A series run (``_series``, a timelapse stored one source per timepoint; see
:ref:`improcess-series`) records the timepoint the step was bound to as its
source, in full, and each other timepoint it opened in the run's own record,
as what its attributes say differently; ``source_metadata`` lists them under
``series``, attributes rebuilt. A timepoint the run did not open (left out,
missing) is listed by path and time only. An in-memory or live source (no
file) records its attributes as well, with no path. A result taken back from
Fiji or a napari plugin is not a recording: it records no metadata of its
own; when the image was sent from ImProcess, the recordings behind it are
still found through its inputs. A workflow input left unbound for such a result (an
exported workflow's ``from_fiji``) is filled with that result, so the same
applies.

They travel wherever the provenance does: the OME-XML description of an
OME-TIFF, the ``provenance`` attribute of an HDF5 file or Zarr group, the
``<name>.provenance.json`` companion for CSV and other formats without a
metadata slot. Nothing is truncated or summarised; a recording with an
attribute of 10\ :sup:`5` values adds a few megabytes to each file, an
ordinary ImControl recording some 10 KB. When a saved result is loaded
back into ImProcess, processed and saved again, the first file's record
(with the recording's metadata in it) is part of the new source's
attributes, so nothing is lost across save and reload either.  It is kept
as structure, not as text inside text: an attribute holding JSON (the
``provenance`` and ``processing_history`` of a saved result) is stored as
the JSON it holds whenever that writes back to exactly the same text, and
an OME-XML description as the XML around it plus the JSON inside it.  The
recording's metadata is therefore stored once, unescaped, however many
times a result is saved and reloaded, and each cycle adds only its own
steps and the saved file's own small record (about 4 KB).  Decoding gives
back the exact original text: ``attrs`` is checked against the
fingerprint's digest, and an OME-XML description, which no digest covers,
against the length and SHA-256 recorded with it (``attrs_verified``,
``file_attrs_verified``).  A Zarr result stores its provenance as JSON
text, like HDF5; files that stored it as an object read as before.

To read it, select the result and open the Metadata panel: **Provenance →
Recording metadata** lists each recording with its attributes (it says
when a file was written before ImSwitch kept them). From Python:

.. code-block:: python

   from imswitch.improcess.model.provenance import source_metadata
   from imswitch.improcess.model.provenance_io import read_provenance

   for node_id, recording in source_metadata(read_provenance("cell_3_blur.ome.tif")).items():
       print(recording["path"], recording["attrs"]["ScanStage:axis_step_size"])

``source_metadata`` takes a result, a graph or a document and returns the
original values (arrays as arrays, bytes as bytes); a recording reached
through a saved file that was loaded back says so in ``via``.

These keys are deliberately **not** copied onto the result's own
attributes or metadata. They describe the recording; after a crop, a
projection, a deskew or a merge they no longer describe the result, and a
reader that found ``ScanStage:axis_length`` on a cropped image would take
it at its word.

.. _improcess-image-windows:

Separate image windows (Fiji-style)
===================================

By default a result is shown in the napari viewer inside the main window.
**Preferences → Image display → Separate windows (Fiji-style)** shows each
result in a window of its own instead, like ImageJ, so several images can sit
side by side.  The choice is kept per computer in ``improcess_options.json``
(key ``imageDisplay``: ``"napari"``, the default, or ``"windows"``) and is
read when ImProcess starts: after changing it, restart ImProcess.  There is no
live switch.

In window mode:

* Selecting a result in the reconstruction list opens its window (created the
  first time) and brings it forward; double-clicking a row reopens a window
  you closed.  Closing a window only hides it, the result stays in the list.
  Removing a result from the list closes its window.  The list pane stays in
  the main window; only the napari canvas next to it is hidden (the viewer
  itself still exists for napari plugins).
* A window is minimal: the image, one slider per axis that is not on screen
  (T, Z, Dataset, Base, ...), and a status line giving the calibrated cursor
  position, the value under the cursor (per visible channel for a composite)
  and the slider indices.  A scale bar appears when the pixel size is
  calibrated.  A result with several view modes gets a mode selector.  The
  **Home** button at the right of the status line (or the Home key with the
  image selected) shows the whole image again after zooming and panning.
* A window has **no contrast controls of its own**.  The image toolbar
  (*Auto contrast*, *Brightness/Contrast…*, *Reset contrast*, the LUT
  selector, *Channels…* and *Reset view*) acts on the **active window**, the
  one you clicked last.  Clicking another window makes its result the current
  one in the list.  Levels, LUT and channel visibility are stored on the result,
  so it keeps its look in either display and when its window is reopened.
* A composite (made by *Make composite*) is drawn as channels added together,
  each with its own LUT; any other result with a channel axis gets a slider
  for it.  Only the plane on screen is read, so large HDF5 and Zarr results
  open without being loaded.
* The **Window** menu (shown only in window mode) lists the open windows
  (choosing one brings it forward) and offers **Tile** and **Cascade**, which
  arrange them within the screen.
* The windows are *tool windows* owned by the main ImSwitch window, which is
  what keeps a click on the image toolbar from burying the image it acts on.
  They therefore stay above **every** ImSwitch tab (ImControl as well as
  ImProcess), cannot be minimized on their own, and do not appear in the Dock's
  window list or the Windows taskbar.  They stay visible while you work in
  another application such as Fiji.  This on-screen behaviour on macOS and
  Windows has not been confirmed on a rig yet.

Other layers
------------

A result's other display layers are drawn read-only over its image, on the same
sliders: **labels** (a segmentation mask) as a semi-transparent layer with a
distinct colour per label id, **points** as a scatter of the points that lie on
the plane on screen, and **shapes** as outlines.  Layers that ask for the 3D
canvas (the Poincaré sphere of a polarisation map) need the embedded viewer;
the status line says so.

Drawing ROIs in a window
------------------------

The **ROI manager**, **ROI stats** and **Profile** panels work on the active
window: they measure its image, at the plane its sliders show, and follow you
when you click another window.

* **ROI manager.** Choose a shape and press **Draw**: *Rectangle*, *Ellipse*
  and *Line* are drawn by dragging on the image, *Polygon* by clicking each
  vertex and double-clicking to close it, *Points* by clicking.  The shape stays
  editable (drag it, or its handles, to move or resize it) until you press
  **Add Shape**.  The list, rename, delete, **Measure** (on the plane on
  screen), the measurements, the sets and saving or loading ROIs (``.json``,
  and ImageJ ``.roi`` with the optional ``imagej`` extra) behave as in the
  embedded viewer.  The ROIs are outlined on the window they are measured on;
  selecting a row turns its outline white, and clicking an outline (in a mode
  that is not drawing) selects its row.
* **ROI stats.** *Full image* or the *Rectangle ROI* you draw, on the plane on
  screen.
* **Profile.** *Line* (the intensity along a drawn line), *Rectangle* and
  *Z profile*, on the plane on screen.
* **Crop/Substack**, from the Image toolbar or from Tools.  The range table and
  the *Crop from* ROI chooser work as with napari; only the yellow outline that
  previews the crop on the image is not drawn.

Inside these panels the controls that need the napari viewer stay visible but
disabled, with the tooltip *Not yet supported with separate windows*: the ROI
manager's **Freehand** shape, and Profile's layer chooser (a window has one
image, so there is nothing to choose between).  While a drawing mode is on the
left button draws; the middle button still pans, the right button and the wheel
still zoom, and **Pan** in Profile (or *Full image* in ROI stats) hands the left
button back to panning.

Not yet supported
-----------------

These draw on or read the napari viewer's layers and are disabled in window
mode, with the tooltip *Not yet supported with separate windows (Preferences →
Image display)* on the panel, its dock title, its View-menu entry and its Tools
action.  They work as before with the embedded viewer.

* The panels **Segmentation** (preview), **PSF resolution**,
  **Colocalization** and **Multicolor** (previews).
* **Plugins → napari plugins** (sending a result to a napari plugin and
  importing a napari layer).
* RGB images and 3D layers cannot be measured or drawn with the ROI tools in a
  window.  Localization (point cloud) results have no image window.

Results list vs. napari layers
===============================

The reconstruction viewer has two visible lists — the **reconstruction list** (right
pane) and the **napari layer list** (napari's built-in layer controls, shown by
default and hidden by setting ``"napariLayerControls": false`` in the
``processing:`` config block).  They serve complementary purposes:

* The **reconstruction list** is the *registry* of processing results.  Each
  entry holds:
  
  - The result data and metadata (axis labels, scales, units)
  - Per-result display settings (contrast levels, colormap)
  - The result's view modes (standard / bottom side / left side / custom XY/XZ/YZ)
  
  These settings are persisted when you adjust contrast or LUT, and restored
  when you click back to that result.

  Every entry shows, under its name, an icon and a line saying what it holds,
  so the list can be read without selecting each entry: an image
  (``image · 2048 × 2048 · uint16``), a Z-stack (``Z-stack · Z 121 · 512 ×
  512``), a time series (an axis labelled ``T``/``Frame``), channels (``C``),
  a label image, a curve (``curve · 128 points along frequency``), a table
  (``table · 42 rows``), localizations (``12,345 localizations``), a single
  value, an RGB or composite image.  A result can describe itself instead
  (``list_icon`` and ``list_summary()`` on the result class): a PSF
  measurement says ``PSF · 12/15 beads · lateral 231 nm``.  Hovering an entry
  shows the full line.  The Data dock's file list does the same for its
  files (``file · not opened`` until a file is opened; then its axes and
  sizes, and whether it is on disk or in memory).

* The **napari layer list** is the *presentation* of the currently selected
  result.  It contains:
  
  - The main image layer, now named after the selected result (not the generic
    ``Reconstruction``)
  - Derived overlays: per-component display layers (composite results with
    independent channel scaling), segmentation mask layers, multicolor preview
    layers, and so on

**Single source of truth: the active napari layer.** Tool panels (Profile, ROI
Manager, FRC, etc.) operate on the *active* (highlighted) napari layer.  When
you select a result from the reconstruction list, the viewer automatically:

1. Loads the result's data into the main image layer
2. Renames the layer to match the result's name
3. Re-activates the main layer so it becomes the target for tool operations

This keeps "which image am I processing?" unambiguous: it's always the active
napari layer, and the reconstruction list keeps that layer aligned with your
selection.

**The producer/tool rule.** Every panel is one of two things:

* *Producing panels* create new ``ProcessingResult`` entries in the
  reconstruction list, never floating napari layers.  Projection, FRC,
  Segmentation, PSF resolution and Colocalization run through the generic
  run→publish pipeline (``sigRunRequested`` →
  ``ResultProcessorController`` → ``sigResultProduced``), operating on the
  *selected result*; Multicolor's Register/Apply publish
  registration/aligned results through its own producing-panel bridge.
* *Interacting/measuring tools* (ROI Manager, ROI stats, Profile) operate on
  the *active napari layer* and display their measurements in place; they do
  not create results.  All of them resolve their source layer through the
  shared ``imswitch.imcommon.algorithms.layer_selection`` helper, so what counts as an
  image source cannot drift between tools.  They also re-measure when the
  selected result changes: the ROI stays where it is and the numbers follow
  the result now under it, rather than lingering from the previous one.

The Profile tool can draw line and rectangle ROIs, plot the sampled profile,
and optionally overlay fitted curves.  Available profile fits are no fit,
single Gaussian, two independent Gaussians with center-distance reporting,
a single exponential decay/rise model, a cubic spline and a custom formula
(see :ref:`Profile fits <profile-fits>`).  Fit metrics are included when the
profile is pushed to the results table or saved with *Save summary…*; *Save
data…* writes the plotted curves themselves as CSV.

.. _profile-fits:

**Profile fits.**  *Custom formula* fits what you type after ``y =``, for
example ``a*sin(b*x+c)``.  ``x`` is the position along the profile, in the
units of the plot's horizontal axis; every other name is a fit parameter, so
this formula has ``a``, ``b`` and ``c``.  Press Enter to fit; the field's list
holds examples (line, parabola, sine, exponential, Gaussian, Lorentzian,
edge).  A formula is arithmetic only:

* numbers, ``+ - * / %``, ``**`` for powers (``x**2``, not ``x^2``) and
  parentheses;
* ``pi``.  ``e`` is an ordinary parameter name; write ``exp(1)`` for Euler's
  number;
* ``sin cos tan``, ``arcsin arccos arctan`` (also ``asin acos atan``),
  ``sinh cosh tanh``, ``exp``, ``log`` (also ``ln``), ``log10``, ``log2``,
  ``sqrt``, ``abs``, ``sign``, ``sinc``, ``erf``, ``minimum``, ``maximum``.

Anything else (attributes, indexing, comparisons, other functions) is refused
with a message under the plot, so a formula can compute a curve and nothing
more.  Start values are optional.  Parameters the formula is linear in
(amplitudes, offsets, slopes) are solved for exactly; for the others the fit
scores up to a few thousand values built from the profile itself (its length,
the positions of its peaks, the width of the highest, its strongest period),
runs from the best few and keeps the best result.  That finds the usual
models, two Gaussians typed by hand included (56 of 60 simulated profiles);
with three Gaussians it is about one in two.  If it lands on the wrong
solution, give *start values* as
``name=number`` separated by commas (``b=0.3``, or all of them); parameters
with a start value start there, and when every parameter has one that is the
only start.  A curve that matches the samples only by oscillating between
them (on whole-pixel positions ``sin(b*x)`` fits equally well with ``b``
raised by 2π per pixel) is not accepted.  Reported are each parameter
(``fit_a`` ...), its standard error (``fit_a_err``), ``fit_r2`` and the
formula (``fit_model``).  Equivalent solutions are not normalised: a sine may
come back with a negative amplitude and a shifted phase.  A live profile is
refitted from where the previous fit ended.

The formulas fitted last are remembered between sessions (ten of them, in
``config/profile_fit_formulas.json`` of the user folder, shared by ImProcess
and imcontrol): the panel opens with the last one, and the list offers the
others above the examples, each with the start values it was used with.

*Cubic spline* is not a model.  It draws a smooth curve through the samples
and measures on it: the position and value of the highest point at
sub-sample precision, and the full width at half maximum (height taken from
the curve's minimum; not reported when the curve does not fall to half height
on both sides of the peak within the profile).  *Smoothing* is off by default:
the curve passes through every sample.  Above 0 the spline may miss the
samples by that multiple of the profile's noise, estimated from its
sample-to-sample jitter; 1 removes about the noise.  On a peak only a few
samples wide the estimate takes the peak itself for noise, so check the curve
against the data before trusting a smoothed width.

*Layer* says which image is profiled, and the plot title names it.  *Active*
is the layer selected in napari's layer list, kept while you draw (drawing
selects the *Viewer Tools* layer rather than an image); choosing a layer by
name keeps profiling it whatever is selected, and *All visible layers* plots
one curve per visible image layer, each sampled in its own pixel size and
offset.  The panel is shared with imcontrol's *Line Profile* panel — one
widget, ``imswitch.imcommon.view.guitools.ProfileWidget`` — so a fix to one is
a fix to both; imcontrol adds live redrawing and an *Intensity vs T* trace (see
:doc:`gui`).

The *Source* list chooses between the shape drawn in the panel (*Drawn*) and
a named ROI from the ROI manager, which is re-plotted when the selected
result changes, so one region can be compared across reconstructions.  A
line ROI plots along the line; an ROI with an interior offers *Outline*
(intensity round its edge), *Mean along X* or *Mean along Y*, taken over the
ROI's own pixels.  An ROI that misses the image is reported rather than
plotted as zeros.

*Z profile* answers the other question a stack raises — how intensity varies
*through* it rather than across the field, ImageJ's *Plot Z-axis Profile*.  It
plots mean intensity over a drawn rectangle against the stack axis, or over
the whole frame when no rectangle is drawn.  The axis is chosen from the
result's own labels (``Z``, else ``T``, else the first non-spatial axis with
more than one plane) and is plotted in that axis' physical units when it has a
scale, falling back to slice number.  On a hyperstack the other axes stay
where the viewer is, so profiling ``Z`` on a ``TZYX`` result profiles the
timepoint on screen.  Fits, *Measure Δx*, *Push to table* and *Push to graph*
all work on it exactly as they do on the in-plane profiles — an exponential
fit over a ``T`` profile is a bleaching curve.

*Push to graph* sends the profile and its fit to the Graph panel, opening it
if needed.  Pushed plots are **pinned**: they stay when the selected result
changes, where the Graph's own content is replaced by each result's plots.
That is what makes two profiles comparable — measure one reconstruction, push,
select the next, measure, push — and the Graph's *Overlay* button then draws
every plot it holds in one set of axes.  *Clear pushed* forgets them again.
Rows pushed to the Results table carry a ``source`` column naming the result
they were measured on, since that table accumulates across results.

Ephemeral preview layers (the segmentation preview, multicolor's
split-boundary and detected-bead overlays) are the exception: they are
tuning/diagnostic overlays, restore the previously active layer and are
excluded from tool source resolution, so a preview can never become its own
input.

To see which result produced the current image, check the main layer's name or
the highlighted item in the reconstruction list — after clicking a result, those
two always agree.

Built-in plugins
----------------

======================= ============== ====================================================
ID                      Type           Purpose
======================= ============== ====================================================
monalisa                Reconstructor  MoNaLISA point-scanning SIM (the full method needs Windows + CUDA DLL)
view-only               Reconstructor  Pass-through; raw frames wrapped as a result
widefield-starss        Reconstructor  H/V WidefieldSTARSS anisotropy maps and region metrics
snouty                  Reconstructor  SNOUTY / OPM / MS-RESOLFT lightsheet deskew
snouty-projections      Reconstructor  Fast SNOUTY projection-preview stack
smlm-localizer          Reconstructor  SMLM localization table from camera frame stacks
beadrec                 Reconstructor  Raster bead reconstruction from a camera frame stream
tiling-mosaic           Reconstructor  Offline assembly and refinement of saved tiling datasets
time-lapse              Reconstructor  A saved camera or scan time lapse as one lazy T-stack
linestep-sum            Reconstructor  Advanced Scan line steps summed per laser combination (e.g. two-colour STED)
trajectory-regrid       Reconstructor  Free-trajectory point scan re-binned from its recorded windows, with a galvo lag and a gap fill
drift-correct           Processor      FFT cross-correlation drift correction with drift trace plots
dynamic-contrast        Processor      Temporal-fluctuation maps and the D-FFOCT colour map from a T stack
projection              Processor      Generic max/mean/sum/median/std axis projections
stack-subset            Processor      Crop/substack by labeled axis ranges
axis-swap               Processor      Swap or reorder axes, and rename them
stack-split             Processor      Split a stack axis into one result per plane
stack-combine           Processor      Stack results on a new axis or concatenate an existing axis
channel-split           Processor      Split a channel-like C/Channel/Base axis into one result per channel
channel-merge           Processor      Merge compatible grayscale results into a C-axis channel stack
make-composite          Processor      Render a channel-like axis as colored display layers
make-rgb                Processor      Bake a channel-like axis into channel-last RGB visualization data
resize                  Processor      Resize Y/X while preserving calibrated physical extent
convert-type            Processor      Convert to 8-bit, 16-bit or 32-bit float, optionally rescaled
transform               Processor      Rotate or flip every Y/X plane
filter                  Processor      Gaussian, median, mean and unsharp spatial filtering
subtract-background     Processor      Rolling-ball background removal, optionally returning the background
math                    Processor      Constant arithmetic and unary transforms on one image
image-calculator        Processor      Pixel-wise arithmetic between two compatible results
segmentation            Processor      Threshold + connected-component labels and ROI export
label-morphology        Processor      Fill, erode, dilate, open, close or watershed 2D label masks
threshold               Processor      Otsu or absolute threshold to connected-component labels, per plane
regionprops             Processor      Centroid, area and intensity of every labelled region as ``points``
pick                    Processor      One point out of many: largest, brightest, first, nearest or max-column (by a named column, optionally only where another is true)
roi-dff                 Processor      dF/F per ROI of a frozen cell mask with per-ROI baseline and trigger flag, as ``points``
in-mask                 Processor      The points on the cell a scan recording shows (segmented once: smoothed, thresholded, holes filled, small regions dropped), placed by its scan geometry
etsted-pipeline         Processor      An etSTED analysis pipeline file run on each frame of a smart pipeline (previous frames, state, mask as etSTED passes them): its detections as ``points``, its analysis image as a second output
spot-count              Processor      Diffraction-limited spots per frame (SMLM net-gradient detection): ``points`` with an image overlay and a count graph
tile-spots              Processor      Spots per tile of a tiling run; tiles ranked by count with their stage targets
psf-resolution          Processor      Bead PSF FWHM statistics (2D/3D), averaged PSF, optional Zernike aberrations
psf-bead-select         Processor      Re-select the beads of a psf-resolution measurement (FWHM range, ellipticity, R²)
bead-fwhm               Processor      Threshold-found beads fitted with 2D Gaussians; FWHM and SNR per stack plane
colocalization          Processor      Pearson, Manders and overlap channel colocalization metrics
frc                     Processor      Fourier ring correlation and single-image FRC resolution estimates
multicolor-registration Processor      Three-color X-strip bead calibration and alignment HDF5 export
multicolor-apply        Processor      Apply saved three-color X-strip alignment to deskewed sample volumes
denoise                 Processor      UNet / UNet+RCAN neural-network denoising (experimental: requires torch and a model you trained; none is shipped)
deconvolve-rl           Processor      2D Richardson-Lucy deconvolution with a theoretical (Airy or Gaussian) PSF
smlm-render             Processor      Render a localization table into a super-resolved image/volume
smlm-filter             Processor      Keep or drop the localizations inside a band of one property (histogram-guided)
smlm-drift              Processor      Segment cross-correlation drift correction with drift trace plots
smlm-drift-comet        Processor      COMET all-pairs drift correction in x, y and z, GPU-optional (needs comet-smlm)
smlm-drift-apply        Processor      Apply a drift from a drift file or from another drift-corrected result
smlm-group              Processor      Link blinking repeats into photon-weighted merged localizations
table-to-localizations  Processor      Promote a points table to localizations with an explicit column mapping
======================= ============== ====================================================

The former ``monalisa-lattice`` and ``monalisa-legacy`` reconstructors are
retired: ``monalisa`` is the only MoNaLISA reconstructor. A setup that still
names the old ids loads without them (a warning is logged), and Config Studio
shows a warning, not an error, for them.

Processor categories and compatibility
======================================

Built-in processors carry a category label that places them in the **Tools ▾**
menu (see above for the list and its order),
and compatibility is decided by ``Processor.accepts(result)``, which checks
two things in order:

1. **Semantic kind.** Every ``ProcessingResult`` declares a ``kind`` — one of
   ``image`` (the default), ``labels``, ``table``, ``curve``,
   ``localization``, ``rgb`` or ``composite`` — and every processor declares
   the ``kinds`` it accepts (default ``("image",)``).  This is what keeps a
   colocalization *table* (a 2D array of metric values) from being offered to
   the segmentation processor just because its shape fits.  Component inputs
   derived from display layers inherit the layer's semantics: a
   segmentation's labels layer is a ``labels`` input, a composite's channel
   is an ``image`` input.
2. **Shape/axis contract**, encoded in each processor's ``applies_to()``.

UI code (the image toolbar, the generic result-processor panels) must gate on
``accepts()``; ``applies_to()`` alone cannot tell a metrics table from an
image.  The table below documents the shape/axis contracts as implemented by
``applies_to()`` and ``apply()``.  "Image-like" means a
``ProcessingResult.data`` array whose last two axes are treated as spatial
``Y, X`` unless the processor documents a stricter axis contract.  Processors
accept kind ``image`` unless noted; ``stack-subset``, ``projection``,
``stack-split``, ``channel-split``, ``make-rgb``, ``drift-correct`` and
``colocalization`` also accept ``composite`` (composite data is the source
intensity stack), and the SMLM processors (``smlm-render``, ``smlm-filter``,
``smlm-drift``, ``smlm-group``) accept only ``localization``.
``label-morphology`` accepts only ``labels``, ``image-calculator`` accepts
``image`` and ``labels``, ``python`` (the :ref:`Python step
<improcess-python-step>`) accepts ``image``, ``labels`` and ``composite``, and
``table-to-localizations`` accepts only ``table``. ``threshold`` accepts
``image``, ``regionprops`` accepts ``labels`` (and an optional ``image`` as
its second input), and ``pick`` accepts only ``points``.

.. list-table::
   :header-rows: 1
   :widths: 18 18 30 34

   * - Processor
     - Category
     - Accepts
     - Output and chaining notes
   * - ``stack-subset``
     - Dimensions and channels
     - Any rank >= 2 result; ranges are addressed by axis label or index.
     - ``ArrayProcessingResult`` with the same rank and sliced data.  Lazy
       sources stay lazy when possible; stepped axes get scaled axis spacing.
   * - ``axis-swap``
     - Dimensions and channels
     - Any rank >= 2 image.
     - *Order* moves the array's axes, by label or 0-based index: two axes
       to swap (``Z,T``) or every axis in its new order (``Z,X,Y``); each
       axis keeps its label and scale. *Keep labels in place* leaves the
       labels and scales where they are instead, so the data changes meaning
       (``X,Y`` then transposes the image). *Labels* renames axes without
       touching the array: all of them (``X,Y,T``) or pairs (``Z=T``).
       *Scales* sets axis spacing (pixel size) in the metadata only, after
       the reordering and relabelling, so axes are named as they are then:
       pairs (``Z=0.25, T=2``) or one value per axis; values must be finite
       and greater than zero. An
       in-memory array is reordered as a view; a lazy source is read.
   * - ``projection``
     - Dimensions and channels
     - A stack: rank >= 3, as ImageJ's *Z Project* requires.  Auto prefers
       ``Z``, then ``T``, then ``C``.
     - ``ProjectionResult`` with the projected axis removed and a histogram
       plot payload.
   * - ``stack-split``
     - Dimensions and channels
     - Rank > 2 image-like stacks; auto prefers ``Z``, then ``T``, then a
       remaining non-spatial axis.
     - Multiple ``ArrayProcessingResult`` objects, one per plane, with the
       split axis removed.
   * - ``channel-split``
     - Dimensions and channels
     - Rank >= 3 result with a ``C``, ``Channel``, ``Channels`` or ``Base``
       axis containing more than one plane.
     - Multiple ``ArrayProcessingResult`` objects, one per channel/base, with
       the channel-like axis removed.
   * - ``channel-merge``
     - Dimensions and channels
     - Two or more selected rank >= 2 results with identical shape, axis
       labels and compatible axis scales (singleton axes and nm/um
       differences forgiven, see *Stack/Combine* above).
     - ``ArrayProcessingResult`` with a new leading channel axis, default
       label ``C``.
   * - ``stack-combine``
     - Dimensions and channels
     - Two or more rank >= 2 results. By default stacking requires identical
       shape; concatenation permits different lengths only on the chosen join
       axis. ``mode: auto`` also appends lower-rank data to the one axis it
       lacks, and ``pad: pad`` (with ``pad_anchor`` ``centre``/``origin``,
       ``pad_value`` ``0``/``nan``/``edge``, ``pad_max_ratio`` default 2, 0 =
       no limit) pads the Y/X plane to the largest size; ``append_axis``
       settles an ambiguous append. Axis labels, pixel scales and scale units
       must always agree.
     - ``ArrayProcessingResult`` with either a new leading axis or an enlarged
       existing axis. A new axis label may not duplicate an existing label.
       What was padded is recorded in ``metadata["padding"]``.
   * - ``make-composite``
     - Visualization
     - Rank >= 3 result with a multi-plane ``C``, ``Channel``, ``Channels``
       or ``Base`` axis.
     - ``CompositeResult`` retaining source data but exposing one independently
       scaled display layer per channel.  Component layers can be selected as
       explicit processor inputs.
   * - ``make-rgb``
     - Visualization
     - Rank >= 3 result with a multi-plane channel-like axis.  More than three
       channels require explicit channel selection.
     - ``RGBResult`` with channel-last ``uint8`` RGB visualization data.  This
       is a display/export product, not a quantitative intensity result.
   * - ``dynamic-contrast``
     - Visualization
     - A ``T, Y, X`` stack of at least 4 frames.
     - ``RGBResult`` (the colour map) or, with *Output*, one ``ArrayProcessingResult``
       map; see :ref:`improcess-dynamic-contrast`.
   * - ``resize``
     - Transform
     - Any rank >= 2 image-like result.
     - ``ArrayProcessingResult`` with every Y/X plane resized by nearest,
       bilinear or cubic interpolation. Pixel scales change inversely so the
       calibrated physical extent remains constant.
   * - ``convert-type``
     - Transform
     - Any rank >= 2 image-like result.
     - ``ArrayProcessingResult`` stored as 8-bit, 16-bit or 32-bit float.
       Integer conversion can rescale the finite data range or clip it.
   * - ``transform``
     - Transform
     - Any rank >= 2 image-like result.
     - ``ArrayProcessingResult`` rotated 90 degrees or flipped in Y/X. A
       rotation also swaps the Y/X pixel scales.
   * - ``filter``
     - Filters
     - Any rank >= 2 image-like result.
     - ``ArrayProcessingResult`` after Gaussian, median, mean or unsharp
       filtering in each Y/X plane; leading stack axes are not blurred.
   * - ``subtract-background``
     - Filters
     - Any rank >= 2 image-like result.
     - One background-subtracted ``ArrayProcessingResult`` and, optionally, a
       second result containing the rolling-ball background estimate.
   * - ``math``
     - Math
     - Any rank >= 2 image-like result.
     - Float32 ``ArrayProcessingResult`` after constant add/subtract/multiply/
       divide/gamma or invert/log/exp/square-root.
   * - ``image-calculator``
     - Math
     - Exactly two ``image`` or ``labels`` results that line up element-wise
       (numpy broadcasting, as long as the output has the shape of one of the
       inputs).  Axis labels and pixel scales must agree on the axes both
       have; a ``px`` result combines with a calibrated one.
     - ``ArrayProcessingResult`` from pixel-wise arithmetic; division by zero
       yields zero. The toolbar dialog is the normal two-input entry point.
   * - ``python``
     - Scripting
     - Any ``image``, ``labels`` or ``composite`` result, one or several; the
       code decides what the axes mean.
     - One result per output port the step declares (``out`` by default),
       named in ``ports``; see :ref:`improcess-python-step`.
   * - ``drift-correct``
     - Registration
     - Any result whose ``axis_labels`` contain ``T``.
     - ``DriftCorrectedResult`` with the same shape and axes plus drift trace
       plots.  Shift estimation uses a 2D ``Y, X`` plane and first index of
       intermediate axes, then applies the same shift to every slice.
   * - ``denoise``
     - Restoration
     - Any rank >= 2 image-like result; requires torch/torchvision and a
       denoising model.  Experimental: ImSwitch2 ships no model and cannot
       download one.  Put the folder of a model you trained, with its
       ``config_train.json`` and ``model_best_state_dict.pt``, under
       ``ImSwitchConfig/denoising_models`` in your user folder and give its
       name as *Model name*.
     - ``DenoisedResult``.  With padding enabled the original shape is
       preserved; without padding the output can become a cropped plane or
       frame stack depending on the selected frame-like axis.
   * - ``deconvolve-rl``
     - Restoration
     - Any rank >= 2 image-like result with a calibrated Y/X pixel size, or an
       explicit *Pixel size (nm)*.
     - Float32 ``ArrayProcessingResult`` of the same shape: each Y/X plane
       deconvolved by the chosen number of Richardson-Lucy iterations with an
       in-focus widefield PSF (Airy from emission wavelength and NA, or a
       Gaussian of a measured FWHM / the Zhang 2007 fit), reflective edges.
       Leading Z/T/C planes are deconvolved independently with one PSF.
       *Run on* (``device``: ``auto``/``cpu``/``gpu``) runs it on a GPU
       through PyTorch, several planes at a time, when one passes its
       self-check (:ref:`gpu-processing`); the metadata records ``device``,
       ``device_choice`` and ``device_reason``.
   * - ``segmentation``
     - Segmentation
     - Any rank >= 2 image-like result.  Extra axes are collapsed to selected
       indices or ``0``.
     - ``SegmentationResult`` with ``Y, X`` integer labels, a context source
       image layer, and region-area plot payload.
   * - ``label-morphology``
     - Segmentation
     - A 2D ``labels``-kind result.
     - Relabelled ``LabelsResult`` after fill holes, erosion, dilation,
       opening, closing or watershed splitting.
   * - ``threshold``
     - Segmentation
     - A ``Y, X`` or ``T, Y, X`` image-like result; each plane is thresholded
       on its own (Otsu or ``value``), 8-connected components below
       ``min_area`` are dropped.
     - ``LabelsResult`` with labels ``1..N`` per plane; the input's
       ``frame_index`` metadata is carried.
   * - ``regionprops``
     - Measurement
     - A ``labels`` result (2D or ``T, Y, X``), optionally the intensity image
       of the same shape as a second input.
     - ``PointsResult`` (kind ``points``): the ``(y, x)`` centroid of every
       region with ``label``, ``area`` and, with an image, ``mean_intensity``
       / ``max_intensity`` columns (``t`` on a stack); tagged with the
       ``frame`` parameter, e.g. ``detector:Camera``, and the source frame
       index.
   * - ``pick``
     - Spots and points
     - A ``points`` result.
     - The same kind of result with at most one row: the ``largest`` (area),
       ``brightest`` (mean then max intensity), ``first`` or ``nearest`` to
       ``x, y``; zero rows in when nothing was found, zero out.
   * - ``psf-resolution``
     - Resolution and PSF
     - Any rank >= 2 image-like result.  A ``Z`` axis with more than one
       plane makes it a 3-D analysis; every other extra axis collapses to
       index ``0``.
     - Port ``psf``: the measurement (``PSFMeasurementResult``, one entry
       holding every bead candidate, the statistics and, when requested on
       calibrated 3-D data, the Zernike aberrations); port ``average_psf``:
       the averaged bead as an ordinary image, when averaging is on and a
       bead qualifies.
   * - ``psf-bead-select``
     - Resolution and PSF
     - A measurement from ``psf-resolution``.
     - Ports ``psf`` and ``average_psf`` with the new selection; no refitting
       (the average and the aberrations are recomputed).  A preset that lists
       ``psf-resolution`` gets this one with it.
   * - ``bead-fwhm``
     - Resolution and PSF
     - Any rank >= 2 image-like result.  Every leading axis is analysed plane
       by plane.
     - ``BeadFwhmResult`` points table, one row per kept bead (FWHM x/y/mean,
       SNR, fit R²), the image with kept and rejected beads marked, and for a
       stack two graphs: mean FWHM and mean SNR per plane.
   * - ``colocalization``
     - Measurement
     - Rank >= 3 image-like result with a compare axis containing at least two
       planes; auto prefers ``C``, then ``T``, then ``Z``.
     - ``ColocalizationResult`` table with axes ``ROI, Metric`` and intensity
       scatter plot payload.
   * - ``frc``
     - Resolution and PSF
     - Rank >= 2 image-like result for single-image FRC; two-image mode also
       needs a compare axis with at least two planes.
     - ``FRCResult`` curve data with axes ``C, Frequency`` and graph payload.
       This is a curve/table result, not an image-stack input. The resolution
       is in the input's calibrated unit unless a pixel size is set.
   * - ``multicolor-registration``
     - Registration
     - Strictly ``["Z", "Y", "X"]`` or ``["T", "Z", "Y", "X"]`` deskewed
       volumes containing color strips along the configured split axis.
     - ``MulticolorRegistrationResult`` with aligned ``C, Z, Y, X`` preview
       data plus a reusable alignment transform, optionally saved to HDF5.
   * - ``multicolor-apply``
     - Registration
     - Strictly ``["Z", "Y", "X"]`` or ``["T", "Z", "Y", "X"]`` deskewed
       sample volumes and a saved multicolor alignment HDF5.
     - ``MulticolorApplyResult`` with ``C, Z, Y, X`` or ``T, C, Z, Y, X`` data.
   * - ``smlm-render``
     - SMLM
     - ``LocalizationResult`` only.
     - ``ArrayProcessingResult`` render with ``Y, X`` or ``Z, Y, X`` axes,
       nanometer axis scales and image display levels.
   * - ``smlm-filter``
     - SMLM
     - ``LocalizationResult`` only.  One property at a time (``property``),
       a band on it (``lower``/``upper``, either side open when unset) and a
       ``mode``: ``bandpass`` keeps the rows inside the band, ``bandstop``
       drops them; a band-stop with neither side set is refused, since the
       whole range would be the band.  The panel shows the property's
       histogram with the band drawn on it.  Its bins are derived from the
       data (the narrower of the Freedman-Diaconis and Sturges rules, never
       more than the plot has pixels), and a column of whole numbers such as
       the frame gets one bin per number.
     - ``LocalizationResult`` with the rows the band keeps; property and
       kept/total counts recorded in name and metadata.  **Apply filter** again
       to filter a second property: with *Copy* on (the default) the first
       filter makes a new result and the panel follows it; the box then turns
       itself off and the next filters replace that copy in place, so a table
       refined step by step stays one entry.  It turns back on when another
       result is selected.  Chains with
       ``smlm-drift``/``smlm-group``/``smlm-render``.
   * - ``smlm-drift``
     - SMLM
     - ``LocalizationResult`` only; needs a frame span of at least the
       segment count and 2+ non-empty temporal segments.
     - ``DriftCorrectedLocalizationResult`` with positions minus the
       estimated per-frame drift, plus an X/Y drift-trace graph payload.
   * - ``smlm-drift-comet``
     - SMLM
     - ``LocalizationResult`` only; needs the optional ``comet-smlm``
       package and a chosen window size (COMET has no default for it).
     - ``DriftCorrectedLocalizationResult`` with x, y and z corrected by
       COMET's all-pairs estimate; the drift trace gains a Z series on a 3D
       table.  See :ref:`improcess-comet-drift`.
   * - ``smlm-drift-apply``
     - SMLM
     - ``LocalizationResult``, and either a drift file (napari-storm drift
       HDF5, Picasso drift text) or a second, drift-corrected, result checked
       with it; the frames must overlap the range the drift covers.
     - ``DriftCorrectedLocalizationResult`` with that drift subtracted, and
       its trace over the table's own frames.  See
       :ref:`improcess-apply-drift`.
   * - ``smlm-group``
     - SMLM
     - ``LocalizationResult`` only.
     - ``LocalizationResult`` with blinking repeats within the link radius
       merged: photon-weighted mean position/sigmas, summed photons, first
       frame; optional dark-frame gap tolerance.
   * - ``table-to-localizations``
     - SMLM
     - Any ``table`` result with named columns (a ``PointsTableResult``
       imported from a napari Points layer, a CSV). The x/y (optionally
       z, frame, photons, sigma) columns and their unit are given
       explicitly; a missing column is an error, never a guess.
     - ``LocalizationResult`` in nanometres, per-axis converted (``px``:
       lateral pixel size and Z step; ``table``: the table's own per-axis
       scale and unit). The only path from a points table to emitters.

.. _improcess-dynamic-contrast:

Dynamic contrast (temporal fluctuations)
----------------------------------------

The ``dynamic-contrast`` processor turns a ``T, Y, X`` stack into maps of how
each pixel fluctuates in time. Its colour map follows the convention of
dynamic full-field OCT (D-FFOCT; Scholler et al., Light Sci. Appl. 9, 140
(2020), doi:10.1038/s41377-020-00375-8; Apelian et al., Biomed. Opt. Express
7, 1511 (2016), doi:10.1364/BOE.7.001511): hue is the mean frequency of the
fluctuations (blue slow, red fast), saturation how narrow their spectrum is,
brightness how strong they are.

**What it is, and what it is not.** On fluorescence, brightfield or DPC frames
this is a map of *intensity fluctuations* (blinking, motion, transport,
flicker). It is not full-field OCT's interferometric signal and must not be
read as tissue metabolism or any other OCT-specific contrast; only the way
the result is displayed is borrowed.

**Method.** Per pixel the temporal mean is removed, and with *Detrend* =
``linear`` (default) a straight line too, so slow bleaching does not read as
dynamics. The power spectral density along time is Welch's (Hann window,
segments of ``min(T, Segment length)`` frames, 50 % overlap); the zero
frequency bin is dropped. With ``f`` the frequencies and ``P`` the spectrum:

- *mean frequency* ``f_mean = sum(f P) / sum(P)``, in Hz;
- *bandwidth* ``sigma = sqrt(sum(P (f - f_mean)^2) / sum(P))``, in Hz;
- *saturation* ``1 - sigma / (fs/2 / sqrt(12))``, clipped to 0..1: a flat
  (white noise) spectrum has ``sigma = fs/2 / sqrt(12)`` and gives 0, a single
  tone gives close to 1;
- *value*: the standard deviation, divided by its *Brightness percentile*
  (99.5 by default) and clipped;
- *hue*: ``0.66 (1 - (f_mean - f_low) / (f_high - f_low))`` clipped, so
  *Hue: lowest frequency* (default 0) is blue and *Hue: highest frequency*
  (default 0 = half the frame rate) is red.

**Output.** *Colour map (D-FFOCT)* is a display product (``RGBResult``, uint8),
not a quantitative result. The maps behind it are separate runs of the same
processor with *Output* set to: *Standard deviation* (of the detrended
signal); *Mean frequency (Hz)*; *Bandwidth (Hz)*; *SOFI2 (lag 1)*, the
second-order SOFI auto-cumulant ``mean_t(dI(t) dI(t+1))`` (Dertinger et al.,
PNAS 106, 22287 (2009), doi:10.1073/pnas.0907866106), signed, which
suppresses shot and read noise because they are uncorrelated from frame to
frame; and *Speckle contrast*, the standard deviation of the detrended
signal over the mean of the raw one (speckle
variance, Mariampillai et al., Opt. Lett. 33, 1530 (2008),
doi:10.1364/OL.33.001530). A processor returns one result per run, so these
are chosen one at a time.

**Frame rate and length.** With *Frame rate from* set to *The recording,
else the parameter* (the default), the frame rate is taken from the stack's
metadata (``frame_interval_s`` or ``frame_rate_hz``), else from the scale of
an axis labelled T, in seconds (a scale of exactly 1 is taken as a plain
frame index), else from the *Frame rate* parameter; *The parameter* always
uses the parameter. An unlabelled first axis is taken as time but its scale
is never read as seconds, and a stack whose axes are labelled Z, Y, X is
not offered (a Z stack is not a time series). The result records the frame
rate, where it came from and the frequency resolution. Frequencies up to ``fs/2``
(Nyquist) can be seen, and the resolution is ``fs / Segment length``: at
100 Hz with 64-frame segments, 1.6 Hz. Slower dynamics than that need a
longer segment and a stack to match; a few segments (a stack of a few times
the segment length) are needed for a steady estimate. The stack is processed
in blocks of rows, so a 512 x 512 x 512 stack needs well under 2 GB on top
of the stack; a lazy recording with time first is read one block at a time
and can be cancelled between blocks. Stacks
with more than three axes are not taken: project or split them first.

Tracks
------

A tracker's output (the napari plugin ultrack, a script, a napari ``Tracks``
layer taken back through *Import layer*) is a ``TracksResult``, kind
``tracks``. It is not a points table, because its rows are linked through
time, and it is not a localization result. It holds:

- ``tracks``: an ``(N, 2 + D)`` float64 array in napari's column order,
  ``[track_id, t, (z), y, x]`` with ``D`` = 2 or 3. ``track_id`` and ``t``
  are integer-valued, every value is finite.
- ``graph``: ``{track_id: [parent_track_id, ...]}`` for divisions and
  merges; every id must be a track in the rows.
- ``properties``: one value per row (score, label, ...).
- ``coordinate_scale`` (one value per spatial axis, in ``scale_unit``) and
  ``time_step`` (per frame, in ``time_unit``); the rows themselves stay in
  index units.

The results list shows ``12 tracks, 340 points, 2 divisions``; the Results
table lists the rows. The result opens in napari as a ``Tracks`` layer and
saves as **HDF5** (datasets ``tracks`` and ``properties/*``, the rest as JSON
attributes) or **CSV** (rows, plus ``<name>.tracks.json`` for the graph and
scales and ``<name>.provenance.json``); both carry the provenance graph, and
``TracksResult.load(path)`` reads either back unchanged. Provenance hashes the
rows (``digest_payload``).

Kinds the axis processors do not take
-------------------------------------

Cropping or splitting a result does not carry its kind over, so a ``labels``
or ``rgb`` result would come out as a plain ``image``.  The axis processors
are therefore not offered for those two kinds.  RGB results are
visualization and export artifacts (autoscaled ``uint8`` display values, not
calibrated intensities), so no analysis processor accepts them either.

.. _improcess-result-graph:

Result graph panel
==================

ImProcess can show a generic graph panel below the reconstruction viewer.  It
opens from **Tools → Graph** (``Ctrl+H``), or at startup when
``"graphPanel": true`` is set.  It renders optional plot payloads
exposed by the currently selected ``ProcessingResult``.

Use *Measure Δx* to place a draggable horizontal interval between two graph
features.  The live readout reports both marker positions and their distance.
*Push to table* appends what the plot says to the shared Results dock: the
payload's own parameters (a fit's coefficients travel in
``PlotPayload.metadata``) with one row per curve, plus the Δx row when markers
are shown.  It no longer requires a measurement to exist — pressing it on a
plot of fitted data reports the fit.  The Profile panel offers the same
*Measure Δx* interaction; its *Push to table* and *Save CSV...* actions include
the manual distance together with the profile statistics and optional fit
results.

The Graph panel's buttons are icons, so the panel fits a docked width of 340 px;
hover one for its name.  In order: *Overlay*, *Clear pushed*, *Measure Δx*,
*Push to table*, **log Y** (the vertical axis on a logarithmic scale; values at
or below zero are not drawn), *Save data…*, *Export image…* and *Export on
white*.  With *Export on white* on, *Export image…* writes a white background
with dark axes, text and legend; the panel on screen is not changed.

*Save data…* writes the numbers behind the plot shown, or behind every plot
when *Overlay* is on: a pushed line profile and its fit, an FRC curve, a
table plot.  HDF5 and Zarr hold each curve's x and y with its name, the axis
labels and the plot's parameters (:ref:`improcess-saving-non-images`), and
such a file reopens in ImProcess as a measurement; CSV holds the curves side
by side, an x and a y column each.

The Results table has the same compact toolbar: the filter, then *Copy*, *Save
CSV…* and *Load CSV…* as icons.  *Copy* (also Ctrl+C) puts the selected cells,
or the whole table with its header when none are selected, on the clipboard as
tab-separated text, ready to paste into a spreadsheet; rows hidden by the
filter are left out.  A click on a column header sorts by it (numbers by value).
The plot row (type, columns and the plot button) appears once the table has
columns.

.. _improcess-result-parameters:

Curves and their parameters
---------------------------

An analysis that fits something produces two outputs — the curve, and the
parameters of the fit — and the parameters are usually the answer.  A
``ProcessingResult`` can therefore render into more than one panel at once:
``plot_payloads()`` draws the curve in this panel while
``table_columns()``/``table_records()`` contribute rows to the Results dock.

Rows are published automatically for ``kind == "table"`` results.  Any other
kind opts in by setting ``publishes_table_rows = True``, which keeps bulk rows
out of the dock by default — a ``localization`` result's ``table_records()``
can run to six figures.  ``frc`` results publish their resolution and cutoff
frequency this way, and the photophysics drop-in publishes its fitted
amplitudes, time constants and R².  Without the opt-in the numbers exist only
inside the result, drawn but unreadable.

Built-in graph producers include ``drift-correct`` and ``widefield-starss``.
Drift-corrected results expose Y and X drift traces over frame number (and
Z, from ``smlm-drift-comet`` on a 3D table, or from ``smlm-drift-apply``
when the applied drift has a z component).
WidefieldSTARSS results expose an anisotropy histogram and region
area-vs-anisotropy scatter plot.  ``frc`` results expose the FRC curve,
threshold curve and cutoff marker.  The same graph contract is intended for
future processing units such as batch summaries, FLIM traces and line-profile
tools.

Log panel
=========

Toggle the log panel at any time from **View > Log**, or set
``"logPanel": true`` in the ``processing`` block to have it open at startup.  It
is the same log, the
same buffer and the same panel ImControl uses, so the two are two views of one
thing — see :ref:`the Log panel <log-panel>` in :doc:`gui` for what the
controls do.

Worth enabling for a standalone bundle, which has no console behind it on
macOS.  The log is also written to ``ImSwitchConfig/logs/imswitch.log``
regardless of whether the panel is open.

Metadata panel
==============

Set ``"metadataPanel": true`` in the ``processing`` block to show the
metadata panel, or open it at any time from the **Tools** toolbar / menu
(``panel.metadata``, unbound by default).  It follows the current data item
and the selection in the reconstruction list, and has two tabs: **Summary**,
which answers questions about a measurement, and **All metadata**, the complete
raw hierarchy.  *Open file...* reads the metadata of any supported file without
loading its pixels, and *Reload* re-reads the current one (useful while a
recording is still being written) or rebuilds a result's view after further
processing.

Summary
-------

.. image:: ./images/improcess-metadata-summary.png
   :alt: The Summary tab of a point-scan recording: Acquisition, Image, Lasers,
         Scan, Detectors, Stage and Recording cards in two columns

For a file ImSwitch wrote, and for a result ImProcess made, the panel opens on
the Summary: the file's name and what it is (*ImSwitch recording*, *ImProcess
result*), then cards.  A card with nothing to show is left out, so an older
file simply has fewer cards.

**Acquisition**
    What kind of measurement it was, said only from what the file records
    (the scan panel that ran it, a time lapse and its timepoint, a snapshot, a
    plain recording), when it was recorded (compact; the full recorded value is
    in the tooltip), the ImSwitch version, the detector, the shape and dtype,
    the outcome -- *complete (20 of 20 frames)* in green, *stopped early after
    12 of 20 frames* in amber -- and the session notes.
**Image**
    The data itself: one row per axis with its pixels, pixel size and extent,
    and the field of view.  A pixel size the camera only assumed is marked
    *assumed* in amber.  A time axis shows no duration unless the file records
    one: the one-frame ``T`` around a scan volume reads *one frame*, and a
    frame axis whose interval the file marks unknown (``time_interval_known``
    false) reads *no interval*.
**Scan**
    One row per scanned axis (fast or slow, device, length, step, centre,
    pixels; an axis scanned in the negative direction is marked *reversed*),
    the scan panel, the dwell (the one that played, and the one asked for
    when they differ), the phase delay and other timing, and the TTL lines the
    scan switched.  A small drawing shows the scanned field to scale, drawn
    from the recorded lengths and pixel counts.
**Took part**
    Only for a recording that carries a participants block
    (``Participants:json``, see :ref:`recording-participants`): the detector,
    whether a scan ran and which devices it fired, one line per laser that took
    part (on or off, wavelength, power, how the scan set it), the lasers the
    scan gated that were off at zero power and so emitted nothing (*Gated, no
    light*, not a laser row), and the positioners the scan moved against the
    ones that were only positioned.
**Lasers**
    One row per laser: on or off, its Live power and, when the file records
    it, its Scan power (*follows Live* when the scan used the Live power), how
    the scan controlled it (``direct`` or ``ao``) and its modulation.  A colour
    dot shows the wavelength when it is recorded or plainly in the laser's name
    (``488``, ``640nm``, ``Cobolt 561 nm``; not ``Laser 2`` or ``405on``); the
    tooltip says which.  When the file has a participants block, only the lasers
    that took part are rows; one field, *Not part of this recording*, names the
    rest, with their raw keys behind it.  Files without the block list every
    laser, as before.
**Detectors**, **Stage and positioners**
    Model, pixel size (``y × x`` in µm), binning, region of interest
    (``x0, y0 · width × height``) and the detector's own parameters; the stage
    positions at the start of the recording.  With a participants block the
    Detectors card shows the file's detector and names the others in *Not part
    of this recording*.
**SLM**, **Focus lock**, **Setup mode**
    Shown only when the recording has the ``SLM:*``, ``FocusLock:*`` or
    ``SetupMode:*`` keys.  The SLM: control mode, loaded configuration, focal
    lengths, observation plane and a short line per section of what it
    displayed (switched-on patterns, hologram target, aberration terms,
    corrections; *not recorded for this mode* in Fast Config).  The focus lock:
    state, locked yes or no, set point with its unit.  The setup mode: the mode
    last applied in each group (a control changed by hand afterwards does not
    clear it).
**Recording**
    Recording mode, planned and written frames, time-lapse timepoint and
    interval, file format and the rest of the ``Rec:*`` and ``recording:*``
    keys.
**Processing** (a result)
    The steps in order with their key parameters and plugin version, and the
    recording it was made from, with *metadata verified* (the recorded
    attributes match their digest), *not verified* or *not recorded*.
**Other**
    Every key no card used, with its value, folded to a count until opened, so
    nothing is hidden.

Values say *not recorded* when the file does not have them, never a blank or
a guess.  A unit is shown when the file records it or when ImSwitch always
writes that key in one (pixel sizes in µm, scan times in seconds and the phase
delay in µs, which the Summary shows as ``20 µs`` or ``1 ms``); otherwise the
bare number is shown and its tooltip says that no unit is recorded.  Numbers
line up down their column with the unit in a lighter tone, and colour only
ever means something: green for complete or verified, amber for stopped early,
assumed or not verified, grey for *not recorded*, always beside a symbol or a
word.  The cards use two columns in a wide panel and one in a narrow one;
a table too wide for its card folds its last columns under each row instead of
scrolling sideways.

.. image:: ./images/improcess-metadata-narrow.png
   :alt: The Summary of a camera time lapse in a narrow panel

**From a value to its key.**  Every value's tooltip names the raw key(s) it was
read from.  Right-click a value for *Copy value*, *Copy key* and **Show in All
metadata**, which switches to the raw tree with that attribute expanded and
selected.  The filter box filters both tabs at once and matches the Summary's
labels and values as well as the raw key names behind them.  *Copy summary*
(the copy button while the Summary is shown) puts the Summary on the
clipboard as aligned plain text for a lab notebook, and *Export...* adds it to
the JSON export (as a ``summary`` section beside the tree) or writes it as
text.

**A processed result.**  The Image and Processing cards describe the result.
Below them, under the heading **Original recording: <name>**, the Acquisition,
Scan, Lasers, Detectors, Stage and Recording cards describe the recording it
was made from, from the metadata its provenance kept -- because a filtered or
cropped result has no laser powers or scan of its own, and those are what you
want to know about it.  There is no Image card there: the result's array is
what the Image card above describes, and the original's size and pixel size
may no longer apply.  When a result was made from a saved result, the
original recording (the one reached through the most saved files) is shown,
and when it was made from several recordings a *Recording* selector switches
between them; in a file holding several detectors a *Detector* selector does
the same, opening on the detector being shown.  *Show in All metadata* on one
of these values selects it under **Provenance → Recording metadata**.  A saved
result (HDF5, Zarr, OME-TIFF with embedded provenance, or a CSV table with its
companion ``.provenance.json``) gets the same Summary.

.. image:: ./images/improcess-metadata-result.png
   :alt: The Summary of a filtered result: its Image and Processing, then the
         original recording's cards

An OME-TIFF recording gets the same Summary: ImSwitch writes its attributes as
one OME map annotation of flat ``Category:key`` entries, which the Summary reads
(axes from the series, pixel sizes from the OME ``Pixels``).

A file the Summary does not recognise -- written by another program, or with no
ImSwitch keys -- gets the raw tree only, exactly as before, without tabs.  The
Summary is read from the tree the panel already holds (no file is opened
twice); a value it cannot parse is shown as raw text, and a card that fails says
so and leaves its keys to *Other*.

All metadata
------------

The raw tree shows the complete metadata hierarchy as a collapsible tree with
*Name*, *Value* and *Type* columns.  Its reader is deliberately
**layout-agnostic**: it walks whatever hierarchy the container actually has and
reports every attribute it finds on the way down.  Nothing in it encodes the
ImSwitch2 recording layout, so files written by a future storer -- or by
another program entirely -- display without any code change:

* **HDF5** — every group and dataset is descended recursively; group and
  dataset attributes appear as leaves, arrays additionally show shape and
  dtype.
* **Zarr / OME-NGFF** — the same walk over Zarr groups and arrays, including
  ``.zattrs`` content such as ``multiscales``, and the ``.xml`` / ``.json``
  files a group holds beside its members (the collection's
  ``OME/METADATA.ome.xml``, shown as a parsed tree; files over 4 MB are
  reported, not read).
* **TIFF / OME-TIFF** — the format flags tifffile detected, every
  ``*_metadata`` block it exposes (OME, ImageJ, ScanImage, and any vendor
  block a newer tifffile learns about), plus per-series axes/shape/dtype and
  the TIFF tags of each series' first page.

Structured values are opened up rather than shown as one unreadable line:
nested dicts and lists become subtrees, and string attributes that actually
carry a JSON document (also the ``__imswitch_json__:`` text HDF5 holds a
mapping as, such as ``Participants:json`` or ``SLM:*:Patterns``) or an XML
document (OME-XML, for example) are parsed and
expanded, with the raw string kept on the parent node.  A result made in the
session (a duplicate, a crop, a processor's output) shows its identity, its
metadata and its provenance -- every step done to it so far, and the source
file it came from -- in the same tree.

The filter box matches names, values and types, keeping the ancestors of each
match visible so a hit deep in the hierarchy stays readable in context.
*Copy* and the right-click menu copy a row, a value, a path or a whole subtree
as JSON; *Export...* writes the tree as JSON or as a flat
``path``/``value``/``type`` CSV; *To Results* sends the currently visible
entries to the shared Results dock, where they can be accumulated across files.

Pathological containers cannot freeze the GUI: depth, per-node child count and
total node count are bounded, and every limit that trips inserts a visible
"… not shown" marker instead of silently dropping content.  Attribute values
are materialized during the walk, so the tree stays readable after the file is
closed.

Projection panel
================

Set ``"projectionPanel": true`` in the ``processing`` block to show an
interactive projection panel below the reconstruction viewer.  It operates on the
currently selected reconstruction result and produces a new projection result in
the reconstruction list.  The panel supports projection along ``T``, ``Z``, ``C``
or another selected axis using max, mean, sum, median or standard-deviation modes.
The projection panel uses the generic result-processor infrastructure — committed
projections are published as ``ProcessingResult`` entries in the reconstruction
list, not floating napari layers.  Like ImageJ's *Z Project*, it needs a
stack: a 2D image is not offered.  If the panel is enabled at startup,
ImProcess auto-registers the ``projection`` processor when it is not already
listed under ``processing.processors``.

FRC panel
=========

Set ``"frcPanel": true`` in the ``processing`` block to show a Fourier ring
correlation panel below the reconstruction viewer.  The panel is the generic
result-processor panel for the ``frc`` processor: it runs on the currently
selected reconstruction result and publishes an ``FRCResult`` into the
reconstruction list.  Two-image FRC across an image axis and single-image FRC
with checkerboard / odd-even splitting are both supported; selecting the
result shows the FRC curve, threshold curve and cutoff marker in the graph
panel.  (The former custom FRC panel duplicated the processor's parameters
and plotted only locally; it was retired in the result-unification tool
audit.)  If the panel is enabled at startup, ImProcess auto-registers the
``frc`` processor when it is not already listed under ``processing.processors``.

The resolution comes out in the image's own unit: *Pixel size* 0 (shown as
*From image*) takes the calibrated Y/X pixel size, and *Resolution unit*
``auto`` keeps the image's unit, so a 65 nm-pixel image is measured in nm and
an uncalibrated one in px.  Choosing ``nm`` or ``um`` converts the
calibration; ``px`` reports pixels whatever the calibration.  A pixel size
typed in wins over the calibration and is taken in the chosen unit (the
image's own with ``auto``).  FRC needs square pixels and, for two inputs, one
grid: Y and X sizes that differ, or two inputs calibrated differently, are
refused unless a pixel size is set, and an uncalibrated image needs one to be
reported in nm or µm.  Recorded runs from before this (``params_version`` 1)
replay with the 1 px they meant.

ROI statistics panel
====================

Set ``"roiStatsPanel": true`` in the ``processing`` block to show a compact
ROI statistics panel at startup, or open it with **Tools → ROI stats**
(``Ctrl+M``).  It reports area, finite-pixel count, mean, median,
standard deviation, min, max and sum for either the full active image layer or
a rectangle ROI drawn in the reconstruction viewer.  The standard deviation
here and in the ROI manager is the sample standard deviation (``n - 1``), as
in ImageJ, so a single-pixel ROI reports ``NaN``.  The toolbar is the mode
choice and three icon buttons (hover for names): *Update* measures again,
*Clear ROI* removes the rectangle drawn for this panel, and *Push to table*
appends the numbers as one row to the Results table.

ROI manager panel
=================

The ROI manager follows ImageJ's ROI Manager: ROIs are drawn in the viewer,
kept in a named list, measured on the image on screen and saved between
sessions.  Open it with **Tools → ROI manager** (``Ctrl+T``), or at startup
with ``"roiManagerPanel": true``.  The ROI statistics panel above remains a
single-rectangle quick view.

Captured ROIs are drawn in a read-only overlay, and clicking one there
selects its row.  Actions apply to the selected ROIs; with nothing selected,
*Measure* and *Create Mask* use every visible ROI.

The toolbar above the table wraps onto a second or third line in a narrow
dock instead of making the panel wider.  The everyday actions are icon
buttons (hover one for its name): **Draw**, **Add Shape**, **Update**,
**Delete**, **Undo**, **Redo**, **Measure**, **Show All** and **Labels**
(the last two are toggles), plus **Cancel** while a measurement runs.  The
rest are in four menus: **Edit**, **Measure**, **File** and **Sets**.
Right-click the table header to hide or show columns; hover a narrow
column's header for its full name.

**Drawing and editing**

* Pick a shape — Rectangle, Ellipse, Polygon, Freehand, Line or Points — and
  press **Draw**; **Add Shape** (``T``) adds everything drawn on the layer.
  Points drawn together become one multipoint ROI.
* **Update** replaces the selected ROI's geometry with the shape now drawn,
  keeping its identity; **Specify…** creates an ROI at exact coordinates,
  optionally centred; **Properties…** sets name, group and style for one ROI
  or a whole selection, and has no geometry fields.
* **Delete** (``Del``) and the name filter work as in ImageJ, and so do
  **Rename…** (``F2``), **Duplicate**, **Clear**, **Sort** (by name) and
  **Deselect** (``Ctrl+D``) in the Edit menu, where **Specify…** and
  **Properties…** are too.  The right-click menu offers Rename…,
  Properties…, Duplicate, Delete, Measure and Deselect.
* **Undo** and **Redo** (``Ctrl+Z``, ``Ctrl+Y``) cover every edit; an import
  counts as one step.  Switching to another set clears the history.
* **Show All** draws every visible ROI, **Labels** names them.  **Edit →
  Associate with slices** records the slice each new ROI is drawn on (off by
  default, so an ROI applies to every slice, as in ImageJ); **Edit → Remove
  Slice Info** detaches them again.

**Measuring**

* The table shows the measurements chosen in **Measure → Measurements…**
  (ImageJ's *Set Measurements*) for each ROI on the plane on screen, and
  follows slice and result changes; **Measure → Refresh Stats** recomputes
  it.  Point ROIs report count, coordinates and nearest-neighbour distances;
  the intensity at a point is the pixel it lands in, and area-like values are
  left blank.
* The **Measure** button pushes rows to the Results dock.  **Measure →
  Multi Measure** measures every ROI on every slice of a stack axis, and
  **Multi Plot** draws that run as one curve per ROI in the Graph panel.
* **Measure → Across Results** measures the set on every loaded result.  An
  ROI is measured on another result only when that result's pixel grid
  matches the one it was drawn on; an ROI that would be clipped is measured
  only after you confirm it, and everything else is refused.  **Edit → Shape
  operations → Rescale to this result…** maps ROIs into the result on screen
  first.  Long runs show progress and can be cancelled.
* **File → Export CSV…** and **File → Export JSON…** write the ROI and
  statistics table.

**Sets** (the set chooser and the **Sets** menu)

A panel holds several named ROI sets, each with its own image frames and
measurement choices, so regions drawn on two results do not mix.  The menu
offers **New set…**, **Duplicate set** (the copy keeps ROI identities, so the
two can be compared), **Rename set…**, **Delete set**, **Merge from…** (asks
for a policy only when the same ROI was edited two ways), **Compare with…**
and **Default appearance…**, the style for ROIs that have none of their own.

**Shape operations** (**Edit → Shape operations**)

AND (intersection), OR (union), XOR, Subtract, Split, Enlarge…, Make Band…,
To Bounding Box, Convex Hull, Make Inverse, Translate… and Rescale to this
result… act on the selected ROIs.  **Create Selection from labels** turns the
label image on screen into ROIs; **Create Mask** publishes the ROIs as a
label result in the reconstruction list, where the Image calculator can apply
it to its image.

**Files** (the **File** menu)

* **Save ROI set…** and **Open ROI set…** write and read the manager's own
  versioned JSON format; an opened file becomes a new set.  A file written by
  a newer ImSwitch2 is refused.
* **Import ImageJ ROIs…** and **Export ImageJ ROIs…** read and write
  ImageJ/Fiji ``.roi`` and ``RoiSet.zip`` files.  They need the optional
  ``roifile`` package (``pip install "imswitch2[imagej]"``); without it both
  entries are disabled.  Each conversion reports what it could not carry
  across (styles, extra properties, positions on axes other than C/Z/T), and
  imported names that collide are renamed.

The sets are kept between sessions and autosaved a few seconds after each
edit.  They live in the saved widget state; very large sets (over about
2000 ROIs or 1 MB) are written to ``improcess_roi_sets.json`` in the
``ImSwitchConfig`` folder instead.

.. _improcess-region:

Restricting a processor to a region
===================================

The Filter, Denoise, Subtract background, Math and Segmentation panels have
a *Region* chooser fed by the ROI manager's active set: *Whole image*, all
ROIs, or one named ROI.  **Crop to the region** gives a smaller result on a
pixel grid of its own; **Mask outside the region** keeps the frame, so the
output stays pixel-aligned with the input, and sets the pixels outside to
*not a number* rather than zero.  The result records which ROI set, at which
revision, it was restricted to.  PSF resolution and Colocalization take ROIs
their own way (below).

.. _improcess-processor-preview:

Previewing a processor on one plane
===================================

The Filter, Threshold, Subtract background and Deconvolve (Richardson-Lucy)
panels have a **Preview** / **Clear** / *Live* row under their settings, the
same row as the Segmentation panel's.  **Preview** runs the processor on the
plane the viewer shows now -- the current slider positions, so for a stack
the slice on screen and for multi-channel data the channel on screen -- and
draws the output over the image as a temporary layer named ``Preview:
<processor>`` (``Preview: Filter``).  An image output is drawn opaque on top,
so hiding the layer (its eye in the layer list) compares it with the
original; a mask or labels output (Threshold) is drawn as a half-transparent
overlay.  The status line says which plane was previewed.

The preview is computed in the background: the window stays responsive, the
status line says *Computing preview…*, and only the newest request is drawn.
Nothing recomputes until **Preview** is pressed again, unless *Live* (off to
start) is ticked: the preview then follows each change of a setting, the
input or the plane, once you have stopped typing for a moment.  The preview
layer is removed by **Clear** (which also turns *Live* off), when the
selected result or the plane on screen changes, and when you run the
processor for real.

A preview is never a result: it is not added to the results list, cannot be
saved, records no provenance and leaves the panel's settings as they were.
It covers the whole plane (the *Region* chooser applies to runs only) and
works on the Y-X view; for another view the status line says so.

Which processors offer it: those whose output sits on the input's pixel grid
and that work plane by plane, so the preview of a plane has the numbers a full
run gives for that plane, and that are quick on one plane.  Denoise does not
(it loads a neural network for every run, which is anything but quick), nor
do the processors that change the grid (crop, resize, projection, channel
operations) or combine several inputs.  A processor plugin opts in with one
class attribute (see `What a plugin gets for free, and what it must
declare`_).

Segmentation panel
==================

Set ``"segmentationPanel": true`` in the ``processing`` block to show a
threshold and connected-component segmentation panel at startup, or open it
from **Tools → Segmentation**.  It operates on the currently selected
reconstruction result and produces a new ``SegmentationResult`` in the
reconstruction list when you click **Segment**.

The panel is laid out for a narrow dock and reads top to bottom:

* *Method*: ``Otsu``, ``Triangle``, ``Yen``, ``Manual``, ``Local
  (adaptive)`` or ``Watershed`` (an Otsu threshold whose touching objects
  are split).  Only the selected method's own settings are shown: *Threshold*
  for Manual, *Block* and *Offset* for Local, *Seed gap* (the smallest
  distance between two object centres) for Watershed.
* *Min area* drops objects smaller than that many pixels.
* *Region* restricts the run to an ROI from the ROI manager (see
  :ref:`improcess-region`); the threshold is then computed from that region's
  pixels alone, so a bright structure elsewhere cannot set the level.
  *Outside* (mask or crop) appears once a region is chosen.
* *Clean-up* (collapsed; its header says how many steps are on): Gaussian
  *Smooth*, top-hat *Background* subtraction, morphological *Open/close*,
  *Fill holes* and *Clear border*.

Sizes and radii are in pixels, shown in the spin boxes; each label's tooltip
says what it does.

**Preview** segments the active layer with the current settings and shows
the result as an ephemeral layer, either as *Labels* or as a green *Mask* of
the thresholded pixels (*Show*), at the *Opacity* chosen next to it (50 % to
start; changing it restyles the overlay on screen).  An intensity histogram of
the pixels it considered appears under the buttons with a marker at the
threshold found, and the line under it gives the number of regions, the
threshold and, for a mask, the foreground share.  Nothing recomputes until
**Preview** is pressed again, unless *Live* is ticked: the preview then
follows each change of a setting, the slice or the layer, once you have
stopped typing for a moment.  Without *Live*, changing the slice or the
active layer removes the preview with a note instead of leaving it over the
wrong image; **Clear** removes it (and turns *Live* off).

The preview is computed in the background, on the plane shown when
**Preview** was pressed (or *Live* asked again): the window stays responsive,
the status line says *Computing preview…* until it is ready, and only the
newest request is drawn. A preview for settings or a plane you have already
moved on from is dropped rather than drawn; an error is shown in the status
line.  The same row and the same background computation serve the processor
panels' preview (:ref:`improcess-processor-preview`).

Clicking **Segment** commits the final segmentation as a reconstruction-list
result (not a floating napari layer), allowing you to save, reload, and
reprocess segmentations alongside other processing results.  The last
committed segmentation feeds the bottom row: **Add N ROIs** pushes the exact
segmented component masks into the ROI manager, named with the *Name* prefix,
and **Export** saves the region table as CSV, or the labels and table as
JSON.  Both are greyed until a segmentation is selected.

PSF resolution panel
====================

Set ``"psfResolutionPanel": true`` in the ``processing`` block to show a
bead/PSF resolution panel.  With an image selected it runs ``psf-resolution``.
The panel shows what it will analyse (``3-D stack 114 × 408 × 776 (Z, Y, X);
voxel 200 × 200 × 200 nm (from metadata)``); only *Beads*, *Optics* and
*Outputs* are open, while *Calibration override* and *Advanced* are
collapsed.  The data line is one line (a warning about missing calibration
is orange): the full text is its tooltip, and a click shows all of it.  The panel
reads top to bottom in the order of the work: setup,
**Preview beads**, the bead selection, **Fit**.

**Preview beads** runs the detection, the fits and the selection without
publishing anything.  It runs on the same thread as a fit, so the window
stays alive and **Cancel** stops it (between beads).  Every candidate is
marked in the viewer (a points layer
named *PSF bead preview*, drawn in 3-D so it follows the z slider and the
XZ / YZ views): green beads are selected, grey ones sit at the image or data
edge, orange ones are too close to another bead, violet ones are too bright
or saturated, red ones failed the fit or the selection.  *Bead selection*
then shows the histogram of the fitted lateral FWHMs with the range in use
shaded: dragging it, or editing the *Selection bounds*, re-selects at once
(no refitting) and updates the markers, the count and the list.
*Automatic range* returns to median ± k MAD.  The list of candidates,
selected first, gives each bead's state and widths; clicking a row centres
the viewer on that bead.

**Fit** measures with that selection and publishes two results:

* the **measurement**, ``<image> — PSF``: one entry for everything the
  analysis found.  Selected, it shows the analysed image with a marker per
  candidate in the viewer, the FWHM histograms, the lateral FWHM across the
  field and the Zernike coefficients in the Graph, and adds **one row** to
  the Results table (source, beads used and found, the half-maximum widths
  with their MAD, the Gaussian lateral width, the ratio to the diffraction
  limit and, when fitted, the aberration RMS and Strehl ratio), so repeated
  measurements line up for comparison.  Saved as HDF5 it holds the beads
  (every candidate, with its state), the summary, the averaged PSF and the
  aberrations (Zernike table, wavefront, data and model); as CSV, the bead
  table with ``_summary`` and ``_zernike`` CSVs beside it;
* the **averaged PSF**, ``<image> — averaged PSF``: the aligned mean of the
  selected beads as an ordinary image (XY / XZ / YZ views), for further
  processing or comparison.

The measurement is selected after a fit, and the panel shows its card: the
lateral and axial FWHM in large type with the per-axis breakdown and the
diffraction limit, the aberration total, thumbnails of the averaged PSF (XY,
XZ), the wavefront and the aberration fit (data | model), the remaining
details and warnings, and the statistics in *Summary* / *Aberrations* tabs.
Its bead selection stays editable: changing it enables **Re-select**, which
runs ``psf-bead-select`` and publishes a new measurement,
``<image> — PSF (re-selected)``, with the average and the aberrations
recomputed (the range is recorded in the provenance like any parameter).

* **Beads from** — *Auto-detect beads* (LoG detection in the image or the
  stack itself), *ROI Manager* (one bead per ROI, forwarded through the
  ``rois`` parameter) or *Whole image* (one PSF for the frame, the behaviour
  of the first version).
* A stack is analysed in 3-D when its axis is labelled ``Z``. A stack over
  any other axis (frames, time, an unlabelled axis) is never cut to its
  first plane: the beads are found on its maximum projection and each is
  fitted in the plane where it is brightest (lateral widths only; the panel
  suggests labelling the axis ``Z`` for axial widths and aberrations).
* The detection scale is estimated from the beads unless *Expected lateral
  FWHM* (Advanced) is set: a first pass (from NA and wavelength, or a 1.5 px
  guess) is fitted and its median widths start the next.
* Solid regions of exact zeros — the padding of a deskewed or registered
  volume — carry no data (*Zero = no data*, Advanced): beads whose core
  touches them are *edge* beads, and the rest of a crop is fitted without
  them.
* Candidates too close to a neighbour (in expected FWHMs, axially by the
  axial width), saturated or abnormally bright (aggregates: brighter than
  1.8× the median, or more when the beads' brightness varies anyway, as
  under a light sheet) are flagged and kept out of the fits; side lobes and
  defocus rings of brighter beads, and faint peaks, are discarded.
* Each bead is fitted with an axis-aligned Gaussian (2-D), or separably
  (lateral fit in the brightest plane, axial profile through its centre) or
  as a full 3-D Gaussian.  Each width is also measured directly, at half
  maximum of the profile through the bead: for an aberrated PSF the Gaussian
  follows the wings and reads wider than the core, so both are reported.
  Widths are in nm when the data carry a physical scale (or the *Calibration
  override* is set), otherwise in px.
* Selection keeps beads whose Gaussian fit is good (R² ≥ 0.8), whose
  ellipticity is not an outlier (automatic: median + 3 MAD of the beads, at
  least 1.3, so an astigmatic system keeps its uniformly elliptical beads
  while doublets still stand out) and whose widths are within median ± 3 MAD
  of the beads passing those cuts.
* With a **bead diameter**, widths are corrected for the bead's own extent
  by subtracting variances: ``sigma_psf² = sigma_meas² − d²/20`` for
  volume-labelled and ``d²/12`` for shell-labelled beads.  A warning is
  issued when the correction exceeds 30 % of the measured width.
* With **NA and wavelength**, the summary compares the result with the
  widefield diffraction limit (0.51 λ/NA laterally, 0.88 λ/(n − √(n² − NA²))
  axially).
* The **summary** reports mean, std, SEM, median and MAD of the selected beads for both
  width measures, the averaged-bead value, how many candidates were rejected
  and why, the detection scale, the lateral FWHM trend across the field and,
  for 3-D stacks whose beads lie on one surface, the focal-plane tilt and
  field curvature.
* **Estimate aberrations** (3-D, calibrated, NA and wavelength set) fits
  Zernike modes 5-11 (astigmatism, coma, trefoil, primary spherical; Noll
  indexing, nm RMS) to the averaged bead by model-based phase retrieval with
  a scalar PSF model, plus an extra Gaussian blur (sampling, interpolation)
  fitted as a nuisance.  It needs a through-focus stack, the pixel size and
  z step, the **NA** and the **emission wavelength**; while the box is
  ticked, the panel says which of these is still missing and outlines the
  empty fields, and a fit that could not be estimated says why in the
  report.  **Illumination** *Auto* (the default) fits the widefield model
  and, unless that already fits well, the light-sheet model too, keeping
  the one that describes the PSF; *Widefield* or *Light sheet* force one.
  For light-sheet data the PSF is the detection PSF times the excitation
  sheet, whose thickness and tilt are fitted with the aberrations (an oblique plane microscope's sheet is tilted; its tilt
  and a coma along the same direction look alike, so the coma's magnitude is
  the reliable part).  A widefield model fits light-sheet data badly, and the
  report says so.  The Zernike table, the data and the model side by side
  and the wavefront over the pupil are part of the measurement (the card's
  thumbnails and *Aberrations* tab, the saved HDF5).  Signs and
  angles depend on the z direction (*Flip z*) and image orientation;
  magnitudes do not.  The SLM pattern designer defines Noll modes 2/3, 7/8
  and 11 differently, so those coefficients cannot be applied there one to
  one.

Recorded first-version runs migrate to *Whole image* or *ROI Manager* with their pixel size in nm.

Colocalization panel
====================

Set ``"colocalizationPanel": true`` in the ``processing`` block to show a
channel colocalization panel.  It compares two planes from a selected stack
axis of the currently selected reconstruction result — full-image or ROI
Manager batched — and publishes a ``ColocalizationResult`` into the
reconstruction list.  Selecting the result shows Pearson correlation, Manders
M1/M2, overlap coefficient and mean intensities in the results table (with
CSV export) and the intensity scatter in the graph panel.  The panel's ROI
Manager sourcing is forwarded to the ``colocalization`` processor via the
``rois`` parameter.  The panel is laid out like the other processor panels:
the inputs on top (greyed out until a compatible result is selected), the
status line, and **Run colocalization** across the full width at the bottom.
With *Compare axis* on *Auto* a line under it says which axis is used and how
many planes it has; *Index A* and *Index B* pick the two planes along it
(counting from 0), and *Threshold A* and *Threshold B* are intensities in the
image's own units, below or at which a pixel does not count as signal.

Multicolor panel
================

Set ``"multicolorPanel": true`` in the ``processing`` block to show a
three-color strip registration panel.  It is intended for SNOUTY / OPM /
MS-RESOLFT measurements where a deskewed bead volume contains three color
channels as adjacent X-axis strips.  The panel operates on the currently
selected ``ZYX`` or ``TZYX`` reconstruction result (falling back to the active
image layer in standalone use), splits it into channel ROIs, estimates
transforms in ``maxproj``, ``volume`` or ``descriptor_3d`` mode, and saves the
calibration as an HDF5 alignment file.  **Register** publishes the aligned
calibration preview and **Apply** publishes the aligned sample stack as
results in the reconstruction list (the same result types the
``multicolor-registration`` / ``multicolor-apply`` processors return).  The
split-boundary rectangles and detected-bead markers are ephemeral
tuning/diagnostic overlays, like the segmentation preview.  The panel fits a
narrow dock: the bead sigma, minimum distance, threshold, match distance and
RANSAC settings are in an *Advanced* section that starts closed (their values
are used whether or not it is open), and the action buttons wrap onto a second
row.

The usual workflow is:

1. Deskew a bead sample that contains signal in all three color strips.
2. Run ``multicolor-registration`` from the panel and save the alignment HDF5.
3. Deskew a sample acquisition with the same optical/channel layout.
4. Load the alignment HDF5 and run ``multicolor-apply`` to produce a
   ``CZYX`` or ``TCZYX`` aligned color result.

The same functionality is available as registered processors:
``multicolor-registration`` extracts and optionally saves the transform, while
``multicolor-apply`` applies a saved HDF5 transform to later data.

.. _improcess-figures:

Annotations and figure export
=============================

Two tools turn the displayed result into a figure: the **Annotations**
panel adds text, arrows, shapes and scale bars, and the **Export figure**
dialog writes what the viewer shows — with its overlays and annotations — as
SVG, PDF, PNG or TIFF.

Exporting a figure
------------------

*File → Export figure…* (also on the *File tools* toolbar, and as the last
button of the Annotations panel) opens a small dialog with a live preview:

- **Format** — *SVG* and *PDF* are vector figures: the image is embedded as a
  bitmap with one bitmap pixel per image pixel (no resampling), and text,
  shapes, the scale bar, channel names and the colour bar are vector
  elements; text stays text, with its size in points. *PNG* and *TIFF* are
  images at the chosen resolution.
- **Size** — *Width* is the printed width of the image in mm (85 mm, a
  journal column, by default) at the given **Resolution** (DPI); *Pixel
  scale* makes each image pixel N output pixels at that DPI. Font sizes and
  line widths are in points, so they keep their printed size whatever the
  image size.
- **Area** — the whole image or only the part visible in the viewer.
- **Background** — black, white or transparent, behind the colour bar and
  its labels (the image itself is drawn on black, as in the viewer).
- **Include** — overlays (visible label masks, ROI outlines, points layers),
  annotations, a scale bar, the channel names in their colours, and a colour
  bar (for a single-channel image).
- **Scale bar** — automatic (the largest 1-2-5 length up to a fifth of the
  image width) or a given length, its corner, colour, thickness and font
  size, with or without its label.

The figure's scale bar is its own; napari's scale bar toggle in the viewer is
not changed by it.

What the figure shows is read from the viewer: for every visible image layer
the plane on screen (the current slider positions), its colormap, contrast
limits, gamma, opacity and blending. The colours are those of the viewer —
napari's colormaps are copied exactly and channels blended with *additive*
blending are summed and clipped as on screen. The first visible image is the
reference grid; a layer on another grid is resampled onto it (nearest
pixel), and rotated or sheared layers are not supported. The dialog works on
a 2-D view; switch a 3-D view back to 2-D to export.

Annotating
----------

*Tools → Visualization → Annotations* opens the panel for the selected
result. Its toolbar holds the tools: **Select** (move, resize and select with
napari's own tools), **Text** (adds a label in the middle of the view;
type its text in the *Text* box below the list; dragging a corner of a
selected text changes its font size), **Arrow** (drag from the
tail to the tip), **Line**, **Rectangle**, **Ellipse**, **Freehand** (hold
the mouse button and drag) and **Scale bar** (places a bar of a round length
at the bottom right of the view; type another length in the box below the
list, or drag its end), then **Undo** and **Redo**.

The style bar sets the colour, line width and font size (both in points of
the exported figure, to a hundredth of a point), the size of arrowheads
(*Head*: length from tip to base, then width across the base, in points), the
thickness of scale bars (*Bar*, also in points: it
changes the selected scale bar and is the thickness of the next one), fill and
fill opacity, and whether new items are shown
on **all planes** of a stack (the default, so nothing disappears when a
slider moves) or on **this plane** only. A change applies to the next item
and to the items selected in the list. Selecting one item shows its style in
the bar, which is then also the style of the next item drawn.

An arrowhead box that says **Auto** (type 0 to get back to it) leaves that
size to ImSwitch: the length is four times the line width and at least 4 pt,
the width 0.8 times the length. Any size you set is used as it is, however
small; the arrows in the box start from the automatic size.

The list shows every item, the one drawn on top first, with its colour and
the planes it is shown on (*All planes* or e.g. *Z=3*). Tick or untick an item
to show or hide it; selecting rows selects the shapes in the viewer and the
other way round. Below the list are *Duplicate*, *Move up* / *Move down*
(drawing order), *Plane* (switch between this plane and all planes),
*Delete*, *Clear all* (Undo brings the items back), *Save annotations…* and
*Load annotations…* (a JSON file, to reuse a set on another image) and
*Export figure…*.

Annotations are positioned in the **physical units** of the result (its
``scale_unit``, e.g. µm), or in pixels when the result has no calibration;
the status line says which. A set loaded onto another image is converted:
exactly between metric units (nm, µm, mm), and through the pixel size when
one side is in pixels. Annotations belong to the two axes they were drawn on
(normally Y and X); in a side view they are hidden until the view is back.

Annotations are not ROIs. They live on their own *Annotations* layer (and a
locked *Annotation details* layer for arrowheads and scale-bar labels), never
on the ROI tool layer; the ROI manager does not list them and no measurement
sees them.

Where annotations are kept
--------------------------

Annotations belong to a result. Saving the result writes them beside the
pixels (an ``improcess_annotations`` attribute of HDF5 and Zarr files, and
in the description of a TIFF), and opening the file again brings them back.
A TIFF from another program has none, and a TIFF whose annotation block is
damaged opens without them (the log says so once); the image always loads.
They are not recorded
in the result's provenance, since they do not change the data. A result made
by a processor does not inherit them; when another loaded result on the same
pixel grid has annotations and the selected one has none, the panel offers to
copy them.

Exact in the export, approximate on screen
------------------------------------------

The export is exact: positions, lengths (the scale bar is drawn at exactly
its length), line widths and font sizes in points, arrowheads, fills and
colours are computed from the annotation model. The on-screen view is an
editing aid and approximates some of it, because napari's Shapes layer cannot
draw it exactly:

- line widths, arrowheads, scale-bar thickness and font sizes are shown as if
  the image were printed 85 mm wide, so they look thinner or thicker than in
  a figure of another size; they grow and shrink with the zoom, as the image
  does;
- a line is never drawn thinner than one screen pixel, so a hairline stays
  visible when zoomed out and looks heavier there than it will print;
- napari draws all text of a layer at one size (the largest text
  annotation's) and in its own font. A text has no frame: you drag it by the
  area around its letters, which napari outlines only while the text is
  selected or under the mouse with the Select tool;
- arrowheads and scale-bar labels are drawn on the locked *Annotation
  details* layer;
- napari's own scale bar and the placed or exported scale bars are separate.

.. _improcess-tags:

Finding recordings by tag
-------------------------

Write ``#mitochondria`` (any ``#word``) in **File → Session notes…** in ImControl
and every recording made afterwards carries that tag (see :ref:`session-notes`).
The Session panel reads the tags from each recording and offers them:

* Type ``#mitochondria`` in the filter box of the Session list.  A tag in the
  box searches **every subfolder** of the Session, not only the folder you are
  looking at; each row then shows its folder in front of the name.  Several
  tags must all be present (``#mito #drug``); words without ``#`` still narrow
  the list by name, and the other filters (favorites, dimension, state) apply
  as usual.  Clear the box to go back to browsing folders.
* The **#** button next to the box lists the tags found in the Session, with
  how many recordings carry each, and ticks them in and out of the filter.

Tags are lower case and match by prefix, so ``#cells`` also finds
``#cells/hela``.  A recording made before its note had tags, or a TIFF whose
description is not a plain note, has none.

.. _improcess-sorter:

Grouping the results list
=========================

Most processors add a result of their own, so the results list fills quickly.
The **Group** box under the list folds it:

- **By source** groups the results made from the same recording. The group of
  the current result shows every entry; each other source shows one entry,
  its newest result, with ``▸ 4 from this source`` on its second line.
  Selecting that entry unfolds its source and folds the one left. A result
  made from several recordings groups only with results of the same
  recordings, and a result with no recorded source always shows.
- **By sort category** groups by the category a Sorter pass filed the results
  under (below), in the same way. Results never sorted always show.

While grouping is on, the entries of a group stand together in the list, the
groups in the order of their oldest result; a new result joins its group
instead of going to the end. **Group: off** puts the list back in the order
the results arrived.

Folding hides entries; it removes nothing. Select All and the actions that
work on the selection only reach the entries that show.

Sorter panel
============

*Tools → Exploration → Sorter* goes through items one at a time and files each
under a category with one key press, for a quick clean-up or split.

- **Sort: Data objects** shows the results of the list one after another.
  **Sort: Current stack** steps through the planes of the result on screen
  along a stack axis (the first one that is not Y/X; the *Axis* box picks
  another when there are several).
- **Categories** (2 to 9). Two are *Remove* (Left arrow or 1) and *Keep*
  (Right arrow or 2); more are *Category 1..N* on the keys 1..N, with Left
  and Right for the first and last. The names can be edited before Start.
- **Start** shows the first item. Each key (or category button) records the
  decision and shows the next item; **Back** (Backspace) steps back one so
  its decision can be changed. The panel shows the progress (``12 / 80``) and
  how many items each category has.
- After the last item the pass stops at *All sorted*: the category keys do
  nothing more, **Back** (Backspace) still changes the last decision, and
  **Apply** (or Enter) carries the decisions out. Apply works at any time
  before that too; **Cancel** forgets every decision. Nothing changes before
  Apply. Items not yet sorted go to no category, and the line under the panel
  says how many.

What Apply does:

- *Data objects*, with **First category removes** (on by default for two
  categories): the first category's results leave the list, after one
  confirmation for all of them, exactly as *Remove current* takes them out.
  Files on disk are never touched. The results of the other categories (all
  of them when the option is off) get their category after their name in the
  list (``cells.0 [Category 2]``) and in their metadata (``sort_category``).
- *Data objects*, with a Session open and **Last category stars in the
  Session** ticked: the last category is named *Favorite*, and Apply marks the
  dataset of each result filed under it as a favorite, which is the star in the
  Session panel. Those results keep their names. A result that belongs to no
  dataset of the Session cannot be starred; the line under the panel says how
  many. With three categories and *First category removes* this gives
  Remove / keep / Favorite in one pass. The option is not shown without a
  Session, nor for *Current stack*.
- *Current stack*: every category that received planes becomes a new result,
  ``<source> – <category>``, holding those planes in their original order,
  with the axis labels, the calibration and the pixel grid of the source.
  With **First category removes** its planes go to no substack (two
  categories: only *Keep* is made). The source stays as it was. A lazily
  loaded stack is read only where it is shown, and on Apply only the planes
  that go into a substack are read.

With the toolbar's *Gallery* on, the next planes are shown beside the one
being sorted, which is always the first tile; a decision applies to that one
only.

The keys belong to the panel only while a pass runs, and only when the panel,
the reconstruction viewer (docked or floated) or, with separate image windows,
a window showing the data being sorted has the keyboard focus: then they sort
and never also move a slider. Keys typed into a text field, a spin box or a
combo box, in a dialog, or in any other panel or window do what they always
do, as do all keys before Start and after the pass. A held key sorts one item.

.. _improcess-python-step:

Python step
===========

The Python step is the built-in processor ``python`` (category *Scripting*): a
few lines of Python that turn the selected result, or several, into new
results.  It is the escape hatch for the one-off transformation no processor
covers — three slices at a time alternating between two outputs, say — where
writing a drop-in plugin (*Drop-in analysis plugins*, below) would be more
work than the job.  Open it from **Tools → Python step**.

The code is an ordinary parameter of the step (next to the output port names),
so everything a processor gets comes with it: the result's provenance records
the whole code, **File → Export workflow of current result…** writes it into a
workflow file, *Run workflow over files…* applies it to a folder, and replay
reproduces it.  For exploring before recording, **Tools → Console** runs the
same kind of code over the results list (:ref:`below <improcess-console>`).

Which tool for which job
------------------------

.. list-table::
   :header-rows: 1
   :widths: 46 54

   * - You want to
     - Use
   * - Try something on the results you have open, look at it, adjust
     - The :ref:`console <improcess-console>`: nothing is recorded until you
       say so, and ``data`` follows the selection.
   * - Do it again on other files, in a workflow, with the code recorded and
       replayable
     - The **Python step**: the code is a parameter, so it travels with the
       result and with a workflow file.
   * - Use it often, with its own name and a form of widgets, or hand it to
       someone
     - A drop-in plugin (*Drop-in analysis plugins*, below).  A snippet that
       earns it becomes one.
   * - Drive the hardware, a scan or an acquisition, or automate across modules
     - ImScripting (:doc:`scripting`).
   * - Use a tool from an installed napari plugin
     - :doc:`improcess-napari-plugins`.

When a built-in processor does the job, use that: it has a form, validation of
its parameters and a name in the provenance.  The :ref:`recipes
<improcess-recipes>` below are jobs none of them does.

The panel
---------

The panel is a code editor (ImScripting's Python editor when QScintilla is
installed, a plain monospaced box otherwise), an **Output ports** line, and a
read-only **Output** pane.  Like every processor that takes several results,
it runs once over the inputs checked in the list, in the order listed.
**Load snippet…** and **Save as snippet…** (below) keep code between sessions.
**Run** starts the code on a thread of its own, so the window stays alive; while
it runs, **Cancel** replaces **Run** (:ref:`below <improcess-runs>`).

The *Output ports* line names the results the code will produce, separated by
commas; it defaults to ``out``.  Names use letters, digits, ``_`` and ``-``,
the same as a step reference, and a later step in a workflow refers to them as
``step.port`` (``split.a``), checked before the run.

What the code sees
------------------

The code starts with these names, and no others:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Name
     - What it is
   * - ``np``
     - numpy.
   * - ``data``
     - The first input's array.  A lazily loaded result is read into memory.
       It is **read-only**: the input is a result in the list, recorded as it
       is, so a write into it (``data[0] = 0``, ``data *= 2``) is an error at
       that line.  Change a copy instead (``work = data.copy()``).
   * - ``inputs``
     - The array of every input, in the order listed; read-only like ``data``.
       ``inputs[0]`` is ``data``, ``inputs[1]`` the second input, and so on
       (the workflow editor shows each input's name beside it).
   * - ``axes``, ``scales``, ``unit``
     - The first input's axis labels, pixel scales and scale unit.
   * - ``axis(label_or_index)``
     - The index of an axis: ``axis("Z")`` (any capitalisation), or the index
       itself when given a number.  An unknown axis is an error listing the
       labels.
   * - ``results``
     - The input result objects themselves, for their metadata, in the same
       order (``results[1]`` is the second input's).  Read them; do not
       change them.
   * - ``make_result(array, *, axes=None, scales=None, name=None)``
     - An output with axes you name, for an array whose number of dimensions
       differs from the input's.
   * - ``make_labels(array, *, axes=None, scales=None, name=None)``
     - The same for a label image (``labels`` kind, as segmentation makes):
       integers, or floats holding whole numbers.
   * - ``outputs``, ``out``
     - What the code sets, below.

Outputs
-------

Set ``outputs`` to a dict from port name to array, with one entry for every
declared port and no others.  With a single port, ``out = array`` is enough,
and so is ``outputs = array`` for the default port ``out``.  The run checks
this and says which ports are
missing and which are not declared, with the declared list.  Each entry is a
numeric array (boolean, integer or float) or the result of ``make_result`` /
``make_labels``:

* an array with the **same number of dimensions** as the first input inherits
  its axis labels, scales and unit, whatever its shape;
* any other array must come through ``make_result(array, axes=["Y", "X"])``;
  the scales of axes it shares with the input come along (``scales=`` sets
  them), and the error otherwise names the port and both dimensionalities;
* a **one-dimensional** array is a *curve*, not an image: it comes through
  ``make_result(values, axes=["Frame"])`` (naming the axis; ``scales=[0.5]``
  calibrates it) unless the input is one-dimensional itself, and it is drawn in
  the :ref:`Graph panel <improcess-graph-curves>`;
* an output is named ``<input name> (<port>)`` unless ``name=`` says
  otherwise;
* an output that is an input, or a slice of one (``out = data``,
  ``out = data[::2]``), is copied, so a new result never shares its pixels
  with an existing one.

A NumPy scalar or 0-d array is refused as "a single number": output it with
``make_value`` (below), or as a plain Python ``int``/``float``.
An empty array is refused too, naming the port and its shape: it nearly always
means a selection picked nothing, such as the wrong axis or a stack shorter than
the code assumed.

Things to know
--------------

* **Integer data wraps around.**  ``data`` has the recording's own type, and
  numpy does not widen it: on a 16-bit stack, ``data - 200`` turns a pixel of
  100 into 65436, with no error.  Convert first (``data.astype(np.float32)``);
  every shipped recipe does.
* **Every run starts fresh.**  Names one run sets are not there in the next, and
  the code is the whole record of what was done; only ``state`` (below) can
  carry something over.  (The console is the opposite: its namespace
  persists.)
* **Axis names.**  ``axes`` lists them in the order of ``data``.  A recording
  that does not name its axes reads as ``Frame, Y, X``, so ``axis("Z")`` on it
  raises an error that lists the names; ``print(axes)`` once, or use the index.
* **Only numeric arrays come out.**  A step makes arrays, not tables.  One with
  two or more dimensions is an image (or labels); a one-dimensional one is a
  curve, shown in the **Graph** panel, which opens when the run ends, instead of
  the image viewer, which has nothing to draw for it (see
  :ref:`improcess-graph-curves`).  Several numbers that belong together as rows
  of a table are still ``print()`` territory, which the **Output** pane shows.
* **Imports.**  ``import scipy.ndimage`` works (scipy ships with ImSwitch).  The
  provenance records the code and ImSwitch's version, not the versions of the
  modules it imported, so a replay on another installation can differ if they do.
* **Memory.**  The inputs are in memory, and a conversion to float makes a
  second copy: a stack that barely fits will not fit in a step that converts it.

.. _improcess-graph-curves:

One-dimensional outputs: curves
-------------------------------

A measurement per frame, per plane or per time point is one-dimensional, and its
place is the :ref:`Graph panel <improcess-result-graph>`, not the image viewer.  A
step (or the console) that outputs a one-dimensional array makes a *curve* result,
the kind FRC makes:

* the Graph panel plots it against its axis, at ``index × scale`` along it
  (``scales=[0.5]`` for a frame every half second), and opens when the run ends;
  the viewer clears, since it has no pixels to show;
* the axis is captioned with its unit only when it has one: a calibrated ``Z``,
  ``Y`` or ``X`` axis takes the pixel unit, a ``T`` axis is in seconds, and an
  uncalibrated axis, or one called ``Frame`` or ``Index``, has none;
* **Push to table** in the Graph panel puts one summary row (points, range, mean)
  in the Results dock; **Measure Δx** works on it as on any graph;
* it saves as **HDF5**, **Zarr** or **CSV** (two columns, the axis then the
  values, with a ``.provenance.json`` beside it), and not as TIFF: asking for
  TIFF is refused before anything is written, and a workflow's ``save`` step
  for a curve says ``fmt: hdf5``, ``zarr`` or ``csv``.  A saved curve reopens
  as a curve;
* no processor takes a curve as input (as for FRC's), so a curve is where a
  chain of steps ends.  A later step given one stops the run with ``'python'
  does not accept result … (kind 'curve' …)``; the workflow's validation cannot
  see that beforehand, because it does not know what a script will output.  The
  console can read a selected curve (``data`` is its values), to post-process it
  by hand.

The sampling is even, by construction: ``x`` is the index times one scale.  A
measurement against an irregular axis (stage positions, say) is a table, not a
curve.

Numbers, points and events out; state between runs
---------------------------------------------------

A smart pipeline is made of small things a script computes -- a focus score,
"was something detected", where -- and the step can output them as results of
the kinds ``points``, ``value`` and ``event``:

* ``make_points(coordinates, frame="unknown", frame_index=None, **properties)``
  makes a points result, ``make_value(x, unit="")`` a value and
  ``make_event(fired, **payload)`` an event.  A port set to one of them is
  passed on as it is, named after the port (``"<input> (<port>)"``) unless the
  code gave ``name=``.  A plain Python ``int``/``float`` on a port is a value
  result, a ``bool`` an event; an unwrapped one-dimensional array is still a
  curve.  A result of any other kind set on a port (``out = results[0]``) is
  refused: the code outputs arrays or what ``make_*`` made, never an input.
* ``make_measurement(curves, table, x_label="", y_label="", **arrays)`` makes
  one result out of curves, a table and arrays, for an answer that is not an
  image: ``make_measurement({"raw": (t, counts), "fit": (t, model)},
  table={"tau_s": tau}, x_label="t (s)", residuals=counts - model)``.  A curve
  is its values or ``(x, y)``; the table is one row (a dict) or a list of
  rows.  The curves are drawn in the Graph panel, the rows go to the Results
  dock, and the result saves as HDF5, Zarr or CSV
  (:ref:`improcess-saving-non-images`).  With curves its kind is ``curve``,
  otherwise ``table``.
* The ports line (and the step's *Output ports* field, the same text) may
  declare a kind per port: ``# ports: spots:points, score:value``.  The run
  checks each port's result against its declared kind; the step promises a
  kind to the workflow editor only when every port declares the same one.
* ``state`` is a dict the code sees, the same object across runs of the same
  step in one editor session.  It is dropped when the step's own parameters or
  what feeds it change, when the step leaves the document and when the session
  closes; it follows a rename and survives *Re-run from here*.  A headless or
  batch run starts from ``{}``.  ``state`` is not a parameter and is not
  recorded in the provenance.

Errors and printed output
-------------------------

An error in the code is reported as one line with the line of *your* code it
came from — ``line 3: NameError: name 'x' is not defined`` — in the panel's
status line and the **Output** pane, and in a workflow run's error next to the
step's id; the log has the full traceback, in which your code's frames are the
ones in ``<python step>``.  A syntax error reports its own line.  Nothing is
published when a run fails.

What the code prints (and writes to ``stderr``) appears in the **Output** pane
*as it prints*, while the run is still going, and stays there when the run
fails (the error is added below it) or is cancelled.  Only this run's own
output is captured: what the rest of the application prints meanwhile is not.  Up
to 4000 characters of it are also kept in each output's metadata under
``python_step``.

Snippets
--------

**Save as snippet…** writes the code and the ports line to
``~/ImSwitchConfig/improcess_snippets/<name>.py`` (asking before it replaces
one); **Load snippet…** puts a saved one back into the editor.  A snippet is a
plain Python file whose first line may name the ports::

    # ports: a, b
    ax = 0
    ...

That line is the only part that is not the code, and it is removed on load.  A
comment line ``# curves: level, area`` among the first comments says which of
those ports are curves (one-dimensional outputs); it stays in the code as a
note, and a workflow built around the snippet saves those ports as CSV, since
a curve cannot be written as TIFF.  A
snippet that turns out to be useful beyond one session can become a drop-in
plugin by the template in *Drop-in analysis plugins*; nothing forces that step.

Trust
-----

The code runs in-process with full Python: like a drop-in plugin or an
ImScripting script, **not sandboxed**, with the same access as ImSwitch.  A
workflow file can therefore carry code that runs when it is run:
**File → Run workflow…** (and the variants that run a file) asks once, naming
the Python steps, before it runs a file that contains any; the workflow
editor, which hands over a workflow it is showing you, does not ask, and shows
a step's code in its form.  Only run files you trust.

The code runs where processors run: on a worker thread from this panel and from
the toolbar, and on the workflow worker thread from the editor and the File
menu; :ref:`it can be cancelled <improcess-runs>`.

.. _improcess-runs:

Runs, Cancel and live output
----------------------------

A processor run from a panel (this one, and every other processor panel,
Segmentation, PSF resolution and Colocalization included; the Multicolor panel,
which does its own computing, is the exception) and from the image toolbar
(project, split, merge, combine, calculator, composite, RGB, crop) happens
on a thread of its own, so a slow one no longer freezes the window.  The results
are published, on the GUI thread, when the run ends.  One run at a time per panel;
a second request is refused with a message, not queued.  The toolbar takes one
operation at a time as well.

While a panel runs, **Run** is off (however the selection changes meanwhile) and
**Cancel** is on.  Cancelling discards everything the run had made: nothing
half-finished reaches the results list.  It works in steps:

#. **Cancel** asks.  A processor that calls
   ``imswitch.imcommon.model.checkpoint()`` (in a loop, say) stops at its next one.
#. One that does not is **interrupted**: after a second and a half an
   ``OperationCancelled`` is raised inside its thread, and again every second if
   the code caught it.  It is a ``BaseException``, so an ``except Exception`` in a
   script cannot swallow it; a bare ``except:`` can, and is asked again.  The
   interruption lands at the next line of Python, so a long call into compiled code
   (a large numpy operation) finishes first.
#. At application exit a run that is still going is stopped the same way, and a
   thread that will not stop is left alone rather than destroyed while running.

A Python step is interrupted like any other processor; a script that never
looks at the clock is stopped within about two seconds.  A workflow run can be
cancelled *inside* a step the same way (the editor's **Cancel run**, and quitting
the application): only while a **processor** step is running.  A save, a
reconstruction or a source being opened finishes first and the run stops after
it, so no file is left half published.  The command line is cancelled with
Ctrl+C, as before.

.. _improcess-console:

The console
-----------

**Tools → Console** opens a dock with a code editor above the Python console (the
same one ImScripting has): one-line commands with history below, code of more than
a line above.  Both run in one namespace, on the GUI thread, like every console
command: a long script freezes the window until it returns, which is what the
Python step is for.

The namespace is the step's (``np``, ``data``, ``inputs``, ``axes``, ``scales``,
``unit``, ``axis()``, ``results``, ``make_result()``, ``make_labels()``) bound to
what is selected in the results list, or to the current result when nothing is;
``outputs`` and ``out`` are not there, since nothing reads them.  A result that is
not loaded into memory stays the lazy array it is (``np.asarray(data)`` reads it),
so following the selection never reads a whole recording; one that is in memory is
read-only, as in the step, and a published array never shares its pixels with
a result in the list.  These names are rebound
when the selection *changes* and before a command runs, and only then: what you
assigned to another name is never touched, and neither is ``data`` while the
selection stays the same, so ``data = data[0]`` survives until you select something
else.  Three functions reach the list itself:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Name
     - What it does
   * - ``current()``
     - The result shown now, or ``None``.
   * - ``selected()``
     - The results selected in the list, in list order.
   * - ``publish(array_or_result, *, name=None, axes=None, scales=None, like=None)``
     - Adds a result to the list and returns it.  An array of the dimensionality of
       ``like`` (by default the first result ``data`` is bound to) inherits its axes,
       scales and unit; any other says its ``axes`` (``make_result`` and
       ``make_labels`` work too), by the same rules as a step's outputs.

**Run** (Ctrl+Enter) runs the selected lines, or all of the code, with what it
prints and any error (with its line in the editor) shown in the console pane.

A result made with ``publish`` records an **opaque** provenance node, "made in the
console", with no inputs and no replay: the console cannot know which of the lines
typed into it made the array, and claiming a lineage would be a guess.  What was
selected when it was published is kept as a label, which is context, not a claim.
A step run on such a result chains on that node and cannot be replayed either, and
the error says why.  The recorded form is the Python step:
**Send to Python step** puts the editor's text in the step's code field (opening the
panel) and runs nothing, so you choose its inputs and output ports.  There,
``outputs = {...}`` replaces ``publish(...)``, and the panel says so when the code
contains ``publish(``.

A first example
---------------

Three slices at a time along the first axis, alternating between outputs ``a``
and ``b`` (ports ``a, b``)::

    ax = 0
    group = (np.arange(data.shape[ax]) // 3) % 2
    outputs = {
        "a": np.take(data, np.flatnonzero(group == 0), axis=ax),
        "b": np.take(data, np.flatnonzero(group == 1), axis=ax),
    }

On a 12-slice stack ``a`` holds slices 0–2 and 6–8 and ``b`` the rest, each
with the input's axes.  Use ``axis("Z")`` instead of ``0`` when the file names
its axes.  As a workflow step, with a filter on ``split.a`` and saves of both
branches, it is ``examples/improcess_workflows/python_step_interleave.yaml``
(see :doc:`improcess-workflows`).

.. _improcess-recipes:

Recipes
-------

ImSwitch ships a handful of jobs that no processor does and a short script does
well.  Each is a **snippet**: ImSwitch copies them into
``~/ImSwitchConfig/improcess_snippets`` the first time it starts after you update,
so **Load snippet…** lists them, in the panel and for the console's editor (copy
the text across).  A copy you have edited is kept; delete the file and restart to
get the current one back.  The same code is also a workflow file in
``examples/improcess_workflows/``, ``python_step_<recipe>.yaml``, to run over a
folder with ``python -m imswitch.improcess.workflows run``; it is generated from
the snippet (``tools/make_python_recipe_workflows.py``), and a test fails if the
two disagree.  Each opens with what it does and why a script, has its settings
at the top, and checks its input and says what is wrong when it does not fit.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Recipe
     - What it does
     - Why not a processor
   * - ``normalize_frames``
     - Flatten brightness changes between frames.  Lamp flicker or bleaching: every plane is divided by its own median.
     - Math applies one constant to the whole result.
   * - ``temporal_bin``
     - Average every n frames.  Temporal binning, with the frame spacing stretched to match.
     - Resize works on Y/X; Projection collapses an axis to one image.
   * - ``best_focus``
     - Pick the sharpest plane of a focus stack.  By the variance of each plane's Laplacian; a second output is the score of every plane, a curve in the Graph panel.
     - No processor chooses a plane by looking at the data.
   * - ``signal_trace``
     - Follow the bright signal through a recording.  Per frame: the mean signal above its own background, relative to the first frame, and how many pixels are signal: two curves.
     - Multi Measure reads one fixed region; the signal moves and grows.
   * - ``snake_mosaic``
     - Assemble a tile scan into one image.  Puts the tiles of a serpentine scan back in grid order; butt-joined, no blending.
     - Stack combine joins stacks along an axis, not in a grid.
   * - ``ratio_mask``
     - Ratio of two channels, empty where the denominator is dim.  A ratio image and a ``labels`` mask of the pixels used: two outputs.
     - Image calculator writes 0 where it cannot divide.
   * - ``despeckle``
     - Replace hot pixels and touch nothing else.  Only outliers become the local median; every other pixel is bit-identical.
     - Filter's median blurs every pixel.
   * - ``autocrop``
     - Crop to the bright region, plus a margin.  The ranges come from the data, so a batch crops each file to its own region.
     - Stack subset needs the ranges typed in.
   * - ``crosstalk``
     - Remove bleed-through between channels.  A measured mixing matrix, inverted and applied across all channels at once.
     - No processor mixes channels.

``normalize_frames``
~~~~~~~~~~~~~~~~~~~~

Flatten brightness changes between frames.  Lamp flicker or bleaching: every plane is divided by its own median.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/normalize_frames.py
   :language: python

``temporal_bin``
~~~~~~~~~~~~~~~~

Average every n frames.  Temporal binning, with the frame spacing stretched to match.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/temporal_bin.py
   :language: python

``best_focus``
~~~~~~~~~~~~~~

Pick the sharpest plane of a focus stack.  By the variance of each plane's Laplacian; a second output, ``sharpness``, is the score of every plane along the stack, drawn in the Graph panel with its peak at the focus.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/best_focus.py
   :language: python

``signal_trace``
~~~~~~~~~~~~~~~~

Follow the bright signal through a recording.  Each frame's background is its median and signal is what lies more than ``k`` robust standard deviations above it.  ``level`` is the mean signal above background relative to the first frame (1.0 is unchanged, 0.5 is bleached to half) and ``area`` is how many pixels count as signal; both are curves along the frame axis.  A frame that loses all its signal is a gap in ``level``, not a made-up number.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/signal_trace.py
   :language: python

``snake_mosaic``
~~~~~~~~~~~~~~~~

Assemble a tile scan into one image.  Puts the tiles of a serpentine scan back in grid order; butt-joined, no blending.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/snake_mosaic.py
   :language: python

``ratio_mask``
~~~~~~~~~~~~~~

Ratio of two channels, empty where the denominator is dim.  A ratio image and a ``labels`` mask of the pixels used: two outputs.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/ratio_mask.py
   :language: python

``despeckle``
~~~~~~~~~~~~~

Replace hot pixels and touch nothing else.  Only outliers become the local median; every other pixel is bit-identical.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/despeckle.py
   :language: python

``autocrop``
~~~~~~~~~~~~

Crop to the bright region, plus a margin.  The ranges come from the data, so a batch crops each file to its own region.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/autocrop.py
   :language: python

``crosstalk``
~~~~~~~~~~~~~

Remove bleed-through between channels.  A measured mixing matrix, inverted and applied across all channels at once.

.. literalinclude:: ../imswitch/_data/user_defaults/improcess_snippets/crosstalk.py
   :language: python

Write your own the same way: start from the recipe closest to the job, keep the
settings at the top, and convert to float before doing arithmetic.  A recipe that
you use every day belongs in a drop-in plugin; one that is a one-off belongs in
**Save as snippet…**.

Active reconstructor
====================

A combo box at the top of the Parameters dock lists the registered
reconstructors that can open the current data, and shows which one will run
when *Reconstruct current* fires (a tiling manifest, for instance, is not
image data, and only ``tiling-mosaic`` reads it).  Picking a different
entry swaps the parameter widget below the picker (with the dock title
following along: ``Parameters — WidefieldSTARSS analysis``) and — for
pass-through plugins — re-renders the currently loaded ``DataObj`` in the
viewer immediately.

Which built-ins are registered comes from the ``processing:`` config block
at startup; if you list ``["view-only", "widefield-starss"]`` under
``reconstructors``, those are the two built-ins the combo can offer.
Drop-in reconstructors from the plugins folder are always registered, and
*Tools → Load reconstructor* adds any other built-in for the session.

.. _improcess-beadrec:

Bead-scan reconstruction
========================

The ``beadrec`` reconstructor turns a recorded camera frame stream into a
raster image or volume. Each input frame represents one scan position; the
reconstructed pixel value is the mean intensity inside the selected camera
ROI. It accepts HDF5, TIFF/OME-TIFF and Zarr input.

A recording that carries its acquisition layout (see `Data ingest`_)
defines the raster: its scan size and step sizes are used, and a scan with
condition loops (line steps, for example) gives one image per condition.
Any two scan axes give an image -- ``Y, X`` for an XY scan, ``Z, X`` for XZ,
``Z, Y`` for YZ, with the higher axis down the rows -- and all three a
``Z, Y, X`` volume. Frames are placed by their recorded coordinates, so the
order the axes were stepped in does not matter. A scan axis with a single
step (one Z plane in an XY scan) is dropped rather than kept as a third
dimension. The Z loop, like X and Y, must record its step: it is the axial
pixel size, and a coarser Z step is resampled to the lateral pixel size as
an anisotropic XY scan is.
Leave **Scan X pixels (0=auto)** and **Scan Y pixels (0=auto)** at ``0`` for
such a file; a manual size that disagrees with the recorded one is refused
rather than applied.  For a source without a recorded layout, enter the
raster size: one of the two is enough, the other is derived from the frame
count, but with both at ``0`` BeadRec refuses instead of guessing.
**Full frame** uses the entire camera image as the detection ROI; untick it
to enter ``x0, y0, x1, y1`` bounds. **Step X** and **Step Y** (used when the
recording declares no steps) correct anisotropic scan sampling by rescaling
the reconstructed image to equal pixel spacing.

**Fit model** can be left at ``none`` or set to one of ``gaussian2d``,
``donut_r2_gaussian``, ``exponential2d`` (an isotropic 2D exponential
decay), ``sine1d`` (a one-dimensional sine with fitted wavelength, phase and
angle) and ``sine2d``. A successful fit is stored in the result metadata with
the model, centre, fitted parameters and :math:`R^2`; a fit failure is
reported in the metadata without discarding the reconstructed image. The
fit's ``axes`` name the image's rows and columns: ``x0`` and ``sigma_x``
follow the columns, ``y0`` and ``sigma_y`` the rows, so an XZ image reports
its axial width as ``sigma_y``. The models are 2D, so a volume is fitted as
its XY, XZ and YZ sections through the bead's intensity centroid, stored
under ``fit_sections`` with the plane each was cut at.

For saved tiling folders, use the separate ``tiling-mosaic`` reconstructor
described in :doc:`tiling`.

.. _improcess-trajectory-regrid:

Re-grid trajectory
==================

A trajectory scan (circle, spiral, Lissajous, serpentine, a list of points)
is gridded by the recorder at the commanded centre of every measurement
window. A galvo follows its command some tens of microseconds late, so a
window was really measured where the path was a little earlier, and passes
in opposite directions land shifted against each other (a ghosted, doubled
image). The ``trajectory-regrid`` reconstructor bins the recorded windows
again:

* **Galvo lag** -- *None* bins at the commanded centre, as recorded (the
  recording keeps the command even where the setup's ``trajectoryLagUs``
  shifted the live image; ``position_lag_s`` in its reduction says by how
  much, the value to give *Fixed*). *Fixed*
  places each window at the commanded path ``lag`` earlier, per axis (the
  first and second device of the trajectory; µs). *Fit* finds the lag per
  axis from the recording: the image of the windows moving in the ``+``
  direction along an axis must equal the image of those moving in the ``-``
  direction, and the lag that makes them agree is the galvo's (windows slower
  than half the top speed are left out; the search runs over *Largest lag to
  try* in both signs). It needs bidirectional motion that revisits its
  pixels, and is refused with the reason otherwise (a serpentine with
  separate rows, a spiral without return): for a trajectory that cannot be
  fitted on one axis, that axis keeps lag 0 and the reason is shown; if no axis
  can be fitted the run is refused and nothing is silently set to zero.
* **Fill holes up to** (0-3 px) -- closes NaN holes at most that thick in a
  row or column that are enclosed by measured pixels, by normalized
  convolution (neighbours weighted by their integration time). It never
  reaches into unscanned areas or past an edge. Filled pixels are
  **interpolated, not measured**: they are kept in a separate *interpolated*
  layer and counted in the result.
* **Frame** -- one recorded frame, or the mean of all.

The recording must have *Record measurements* on in the trajectory settings
(then ``measurements``, ``measurement_seconds`` and ``measurement_centre_um``
are stored beside the image); without them the reconstructor says so and
does nothing. Windows outside the recording's ``active_windows`` (turnarounds
and jumps) are never binned. The output is the image in the recorder's units
(counts/s or V), NaN where no window was binned, the coverage (seconds per
pixel) and the mask of filled pixels as further layers, and a Results row
with the lag used (fitted lag, pixels compared and residual) and the counts
of measured and filled pixels. Only the image is written when the result is
saved; the Results row carries the rest. The lag is a rigid time shift of the
commanded path, a first-order model of the galvo: it does not correct a
frequency-dependent amplitude loss. Simulated only: not yet tried on a rig.

.. _improcess-time-lapse:

Time lapses
===========

A camera time lapse or scan time lapse is recorded one item per timepoint:
a file each (``<name>_time07_Camera.hdf5``, ``<name>_scan0007_APD.zarr``), or
with *single file* storage a group each inside one HDF5 or Zarr file
(``scan0/Camera``, ``scan1/Camera``, ...). The ``time-lapse`` reconstructor
puts them back together as one ``(T, ...)`` stack. Load it for the session from **Tools → Load
reconstructor**, or add it to ``processing.reconstructors`` in the setup file
to keep it.

With **Time lapse** active, open any one item of the lapse -- the first, the
last, or any in between -- and the whole lapse becomes the current source. A
single-file lapse opens without the dataset picker, unless the file holds more
than one lapse: then the picker asks for an item, and the lapse of the item
picked is opened. A path picked inside a Zarr lapse (``lapse.zarr/scan4``)
names its item directly. *Reconstruct current*
then returns the stack. It is lazy: a timepoint is read when the viewer shows
it, so a 2000-point lapse appears at once instead of after loading every point,
and the viewer holds only a few of its files open at a time.

The lapse is found from what every item records, not from its file name
alone: ``recording:lapse_index`` (which point it is),
``recording:num_timepoints`` (how many were planned) and
``recording:single_lapse_file``. A file that belongs to another lapse but
happens to share the name pattern is left out, and the log says why. In a
single file, the ``scanN`` group number is only the next free slot, so a file
that received two lapses is split where the recorded index starts again.

Only real time is stacked:

* a scan lapse whose points were positioned by a workflow records them as
  ``tile`` or ``position`` points, and is refused -- a tiling run belongs to
  :doc:`tiling`;
* an older tiling run, whose payloads were still labelled as time, is
  recognised by the ``tiles.json`` beside it;
* a single recording (``recording:num_timepoints`` of 1) is not a lapse.

A file that is not a lapse opens as the image it is, with the reason in the
Parameters dock.

**Detector** chooses which detector's lapse to stack when several were
recorded.

**Time axis** chooses how T is spaced. *Planned interval* spaces it evenly at
the ``recording:lapse_interval_s`` the lapse was set up with. *Actual start
times* follows each point's recorded ``acquisition:start_time``; the viewer
spaces planes by the typical step between them, and an export keeps every
plane's own time. Both times are kept for every point in either case. A point
that started more than 10% of the interval after its scheduled time is listed
in the Results table with its delay. A scan lapse records no interval -- it
waits a set delay after each scan finishes rather than keeping a schedule --
so it always uses the actual times.

**Incomplete points** decides what happens to a point that was stopped early
(``recording:completion_outcome`` is ``stopped_early``), never finalized, or
holds no frames. *Mark in place* keeps it: frames it never recorded are blank,
and it is listed in the Results table. *Skip at the end* leaves incomplete
points off the end of the stack. A point missing or incomplete in the middle
of the lapse is always kept and marked, because every point sits at its
recorded index: leaving one out would move every later point onto the wrong
time. The stack ends at the last point recorded; points planned after a lapse
was stopped are not in it. A lapse stopped gracefully by the user
(``recording:lapse_completion_outcome`` ``stopped_early`` with
``recording:stop_kind`` ``graceful``) is read as the
``recording:actual_timepoints`` it recorded -- all complete, no warning about
missing points; the Results say it was stopped after *M* of *N*.

Points that disagree on shape or data type -- an ROI or binning changed
part-way -- are refused with a message naming the point, rather than stacked.
An incomplete point may be shorter along its frame axis and nothing else.

**Save** streams the stack one timepoint at a time into OME-TIFF, HDF5 or
OME-Zarr. OME-TIFF gets the T spacing as ``TimeIncrement`` and each plane's
time as ``DeltaT``. HDF5 and Zarr add a ``t_seconds`` list, and every format
records each point's state, planned and actual time in the result
annotations.

The discovery, the header pass and the lazy stack live in the data layer
(``imswitch.improcess.model.lapse_source``), not in the reconstructor.
A reconstructor that wants to process a lapse one point at a time --
MoNaLISA or BeadRec per timepoint -- can accept the ``time-lapse`` source kind
and read ``open_time_lapse(...).timepoint(t)`` without redoing any of it.

MoNaLISA fast-Gauss mode
========================

The public config-editor and setup-file ID for MoNaLISA is still
``monalisa``. There is no separate ``gauss-monalisa`` plugin ID to list in
``processing.reconstructors``. The same registered ``MonalisaReconstructor``
(``imswitch.improcess.reconstructors.monalisa.reconstructor``) handles both
paths:

* *Reconstruct current* uses the parameter widget's ``Reconstruction method``
  selector. ``Fast Gauss MoNaLISA``, the default, runs the low-latency
  Gaussian reassignment algorithm of the live path on the loaded stack;
  ``MoNaLISA`` runs the full coefficient-based post-acquisition pipeline,
  which calls ``GPU_acc_recon.dll``, as do the *Legacy DLL* preset and the
  ``monalisa-legacy`` reconstructor: Windows only, and the DLLs are an
  optional download, ``imswitch-monalisa-dlls fetch`` (see
  :ref:`the optional DLLs <monalisa-dlls>`). Without them these stop before
  any work, with a message that says how to get them.
* Live reconstruction always calls ``MonalisaReconstructor.make_session()``
  and uses the fast-Gauss streaming session under
  ``imswitch/improcess/reconstructors/monalisa/live_session.py`` regardless
  of the offline selector.

**The illumination grid.** A live run localizes the pattern afresh at the
start of every run, on the sum of its own first stack: the sample is scanned
under a fixed pattern, so the sum shows the grid with the sample averaged
out.  It never reuses the ``Pattern`` values of the parameter widget or a
previous run's grid, and the status bar says which grid it found.  The
offline paths (*Reconstruct current*) use the ``Pattern`` values, which
*Find pattern* fills from the mean of the loaded data.

The MoNaLISA parameter widget's ``Bleaching correction`` checkbox applies to
the full offline path, the fast-Gauss offline path, and live fast-Gauss. When
enabled, each raw frame is scaled by the frame-energy ratio ``E_0 / E_i`` (the
first frame's total intensity over this frame's) before reconstruction. The
option is off by default.

Fast-Gauss uses a Gaussian footprint: concentric rectangular shells
around each localized focus, followed by a least-squares
fit of Gaussian amplitude plus optional constant background. The parameter
widget exposes the fit and footprint options that used to be hard-coded:
``Fast Gauss options -> Footprint rectangles`` defaults to ``3`` shells,
``Fast Gauss options -> Gaussian sigma`` defaults to ``2.0`` pixels, and
``Fast Gauss options -> Pinhole radius`` defaults to ``1.5`` times sigma.
``Fast Gauss options -> Footprint mode`` controls which footprint is active:
``Rectangular shells`` keeps the shell footprint described above, while
``Circular pinhole`` replaces it with a circular detection footprint using the
pinhole radius.
The shared ``BG modelling`` option controls whether the fast path fits a
constant background term; ``No background`` uses a pure Gaussian matched
filter.
Automatic scan-orientation detection is also used for fast-Gauss by trying
the eight possible fast/slow-axis and direction combinations and choosing the
one with the lowest total variation.

The fast-Gauss offline mode intentionally has the same geometry scope as the
live path: a 2D Right-Left / Up-Down scan, one Z slice, and optional
timepoints. Use the ``MoNaLISA`` method for the full coefficient-based
pipeline.

.. admonition:: Documentation TODO — scrub the remaining external references
   :class: danger

   These pages no longer name the private post-processing program that the
   fast-Gauss footprint and the SNOUTY deskew were originally ported from, but
   the application still does.  Two parameter tooltips of the MoNaLISA
   parameter panel name it — *Footprint mode* under *Fast Gauss options*
   (in both copies of the panel) and *Auto-detect scan orientation* — and so
   do attribution headers in the SNOUTY deskew and restack modules, a handful
   of source comments, and one test name.  The tooltips are the urgent ones:
   users read those.

   The name is deliberately not repeated here, since keeping it out of the
   published pages is the point.  ``git grep`` in the repository finds it.

Pass-through reconstructors
===========================

Some reconstructors don't actually run any signal processing — they wrap raw
frames as a ``ProcessingResult`` so
the viewer and the analysis panels can work with the data uniformly.  These
plugins set ``is_pass_through = True`` on the class (``view-only`` is the
canonical example).

When a pass-through plugin is active:

* dropping a single file with one dataset goes **straight to the napari
  viewer** — no need to click *Set as current data* and then *Reconstruct
  current*;
* loading via *Quick load* or *Set as current data* in the Multidata dock
  routes through the auto-render path the moment ``sigCurrentDataChanged``
  fires;
* the *Reconstruct current* button is hidden, since the result is the data
  itself.

To opt a plugin into pass-through routing, just set the class attribute::

    class MyPassThroughReconstructor(Reconstructor):
        id = "my-pass-through"
        name = "My pass-through"
        is_pass_through = True

A contract test (``test_pass_through_contract.py``) keeps every modality
reconstructor in the built-in registry at ``is_pass_through = False`` so a
real-compute plugin can't silently trigger the auto-route on every dataset
load.

SMLM localization
=================

The SMLM localizer reconstructor (id ``smlm-localizer``) performs
single-molecule localization microscopy (SMLM) on raw data. It detects and
fits bright spots in each frame, outputting a table of localizations with
sub-pixel coordinates, photon counts, and fit widths.

The SMLM parameter widget exposes:

* **Detection** threshold, smoothing sigma, and ROI size for the net-gradient
  spot detection algorithm.
* **Fitting** method — ``gausslq`` (centroid + Gaussian moments) or ``mle``
  (Poisson Gaussian maximum-likelihood).
* **Calibration → Pixel size**, which converts pixel coordinates to
  nanometres.  The default, *From the recording*, uses the recording's own
  calibration; *Enter below* with **Pixel size (nm)** supplies a value, which
  is used as entered (a pixel size written in a workflow step is too), the
  recording's own being noted in the result's metadata
  (``pixel_size_nm_file``).  Under the choice, **Pixel size used** shows the
  value a run on the selected recording will localize with and where it comes
  from (the recording's calibration, set by you, or assumed: a recording with
  neither gets 1 nm pixels and ``pixel_size_assumed`` in the result's
  metadata).  The panel and the run ask the same function
  (``resolve_pixel_size_nm``).  A recording calibrated differently along Y
  and X is refused unless a pixel size is entered.
* **Rendering → Preview pixel size (nm)**, the bin size of the histogram the
  localizations are first shown as (10 nm by default; your setting, not the
  recording's).  The result's own
  payload is the table; this only sets how finely that first rendering bins
  it, and it holds one float per bin over the whole field.  The size you
  chose is kept through the filter, drift-correction and group processors, so
  a result does not change scale from one step to the next.  A size whose
  image would exceed the processing working set
  (``memory.processingWorkingSetMB``, 1 GiB by default) is raised to the
  smallest that fits, with a warning in the log and the adjustment recorded in
  the result's metadata (``preview_pixel_size_adjusted``); a 10 nm bin that is
  fine over a 20 µm field would be 1.5 GiB over a 200 µm one.  The
  ``smlm-render`` processor makes the publication render, with its own pixel
  size and blur.
* **Preview detection** toggle (the MoNaLISA lattice reconstructor's
  *Show found foci* is the same overlay, drawing the foci it reads from the
  recording; any reconstructor whose widget has a ``previewCheckbox`` and a
  ``sigPreviewToggled`` signal and that answers ``detection_preview`` gets
  it) — when enabled, candidate spots from the
  detection step (before fitting) appear as a live scatter overlay on the
  raw-data frame viewer. The overlay updates automatically whenever detection
  parameters change or when the displayed frame changes (via the frame slider
  or "show mean"). This preview is essential for tuning the detection threshold
  before running the full reconstruction stack, since an incorrect threshold
  often results in zero localizations.

The preview uses only the detection step (no fitting) to stay responsive, and
recomputes with a short debounce (~250 ms). The scatter markers appear as open
red circles on the pyqtgraph frame viewer, distinct from the MoNaLISA pattern
overlay.

If the reconstructor returns zero localizations, it logs a warning suggesting
that the user tune the detection threshold using the preview toggle. The
warning message directs users to enable the preview checkbox to visualize
which pixels meet the detection criteria before running the full processing
pipeline.

The SMLM localizer is **streaming-capable**: during a live recording,
localizations accumulate incrementally as frames arrive, and the preview
histogram in the viewer updates in real time to show the growing point cloud.
Live localization does not read the recording's calibration: it uses the
value entered under *Enter below*, and with *From the recording* it works in
1 nm pixels.  Enter the pixel size for live runs, or re-run the batch
reconstruction on the saved data afterwards.

.. _improcess-importing-localizations:

Importing localization tables
=============================

Coordinate tables written by other SMLM software open straight into the
reconstruction list.  A localization table is a *result*, not raw data to
reconstruct, so it bypasses the data loader and is published the same way a
reconstructor publishes its output: filter, drift-correct, group, render and
view it exactly as if the ``smlm-localizer`` had produced it -- including its
first rendering, which is binned at the localizer panel's *Rendering → Preview
pixel size* (10 nm unless changed), the same as for a table localized here.

Two formats are recognised by content and need no interaction:

* **ThunderSTORM CSV** — units are read from the ``name [unit]`` header
  rather than assumed, and the 1-based frame numbers become 0-based to match
  Picasso and ImProcess.  A file whose positions are in pixels cannot be
  converted without a pixel size and says so instead of guessing.
* **Picasso HDF5** — recognised by its ``locs`` dataset, so it opens even
  though it shares the ``.hdf5`` suffix with image stacks.  The pixel size is
  taken from the ``.yaml`` sidecar Picasso writes next to it.

Any other ``.csv``/``.tsv`` is offered as a localization table only while the
``smlm-localizer`` reconstructor is active (its accepted sources include
``localizations``), because a generic table could be anything.  A column
mapping dialog then asks what each column means, with the mapping pre-filled
from the header names, plus the position unit, the camera pixel size and the
first frame number.  X and Y are mandatory; everything else is optional and
left empty when the file has nothing to put there.

Files that declare no pixel size fall back to an assumed 100 nm, which is
recorded in ``metadata["pixel_size_assumed"]`` and logged.  The coordinates
themselves are exact either way — the pixel size only sets the scale of a
later Picasso export, and the preview histogram's bin floor when no preview
pixel size was chosen — but nothing downstream should report the assumed
value as measured.

.. _improcess-saving-localizations:

Saving localization tables
--------------------------

*File → Save result…* (or *Save result…* on the entry in the result list)
with a localization table active offers four formats.  Which to pick:

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - To open the table in
     - Pick
   * - Picasso, napari-storm
     - **Picasso HDF5** (``.hdf5``), the first entry.  A ``locs`` dataset
       with positions in camera pixels (z in nm) and a ``.yaml`` beside it
       that carries the pixel size; keep the two files together.
   * - ThunderSTORM, and tools that read its tables
     - **ThunderSTORM CSV** (``.csv``).  The header ThunderSTORM writes
       (``"frame","x [nm]","y [nm]"``, ``"sigma [nm]"``,
       ``"intensity [photon]"``, ``"uncertainty [nm]"``, ...), everything in
       nanometres and frames counted from 1.
   * - A spreadsheet, pandas, MATLAB
     - **CSV** (``.csv``).  The table as it is held: one column per field
       (``frame``, ``x_nm``, ``y_nm``, ...), frames counted from 0.
   * - ImSwitch2 again, with nothing lost
     - **ImSwitch2 HDF5** (``.h5``).  The table in nanometres under
       ``localizations``, with the pixel size and the processing history.

Picasso HDF5 and ImSwitch2 HDF5 are both HDF5 files with different contents,
and the two CSV entries share ``.csv``, which is why the entry picked in the
dialog decides and not the suffix.  ThunderSTORM has one lateral uncertainty
and no axial PSF width: where the x and y precisions of a row differ, their
root mean square is written, and ``sigma_z_nm`` is not written.  The Picasso
and ThunderSTORM files open again through
:ref:`Importing localization tables <improcess-importing-localizations>`.
In a workflow the same formats are the ``save`` step's ``fmt``: ``picasso``,
``thunderstorm``, ``csv`` and ``hdf5``.

.. _improcess-comet-drift:

COMET drift correction
----------------------

Two drift corrections take a localization table.  ``smlm-drift`` is built
in: it renders temporal segments and cross-correlates each against the
first, which is quick and needs nothing installed, but resolves only lateral
drift at the render pixel and only as well as the first segment represents
the sample.  ``smlm-drift-comet`` runs `COMET
<https://github.com/gpufit/Comet>`_ (Cost-function Optimized Maximal Overlap
Drift EsTimation; `preprint <https://doi.org/10.64898/2026.03.27.714864>`_)
through the optional ``comet-smlm`` package::

    pip install comet-smlm

(the ``comet`` extra, ``pip install "imswitch2[comet]"`` or ``pip install -e
".[comet]"`` in a checkout, installs the same thing; an editable install
made before the extra existed does not know it until it is reinstalled,
which is why the panel names the package itself).

COMET estimates one drift vector per time window by maximising the overlap
of every pair of localizations closer than *Max drift* across windows,
refining its kernel from a coarse width down to *Target sigma*, and
interpolating the window drifts to a per-frame curve that it subtracts from
x, y **and z**.  It runs on numba-cuda (an NVIDIA GPU), on PyTorch (its own
``comet-smlm[torch]`` extra; CUDA or Apple MPS) or on a numba-compiled CPU
kernel, and *Backend* ``auto`` takes the fastest COMET finds on the machine;
a backend asked for by name that is not available is refused with the ones
that are.  The first CPU run compiles the kernel, which takes a moment.

The panel's button does two things in turn.  It first says **Estimate
pairs**: that run is COMET's own safety check, the exact number of
localization pairs within *Max drift*, which is what decides how long the
correction takes and whether it fits in memory; it publishes nothing and
leaves the count in the panel, with the **memory** the run needs on top of
what ImSwitch2 holds now, in GB, held against the machine's physical memory.
*Within budget* means current use, the run and a reserve (a tenth of the
memory, at least 1 GiB) fit.  *Over the comfortable memory budget* means
they do not, although the run alone would fit: **Run COMET** then asks
before going ahead, because the system may stop ImSwitch2 if memory runs
out, and the panel says what share of the localizations should fit.  More
than the machine has is said as that, and asked about in the same way.
Nothing is refused outright in the panel; a workflow or a script, with
nobody to ask, is refused with the same sentence unless it sets
``allow_over_budget``.  (Without ``psutil`` there is no verdict and nothing
is refused.)  Above 500 million pairs the panel also warns (and the log
records it) that the run will be slow, in which case COMET caps the
localizations per window by itself if it runs out of memory and starts
again.  The button then says **Run COMET**, and that run reuses the count;
changing the table, *Max drift* or anything that decides which rows the
drift is estimated from puts the button back to the estimate.  (A workflow
runs in one go: the ``stage`` parameter is ``run`` unless it says
``estimate``.)

While the correction runs a **progress bar** says ``Step 3 of ~7 (≤ 13) · σ
44.4 nm · ETA 12 s``: the optimizer step, how many are expected for this
*Max drift* (and how many there can be at the most), the kernel width, and
the time left, estimated from the steps done so far.  Below it the log shows
the windows and the localizations they hold, the pairs found, each optimizer
step with its kernel width, every 25th cost-function evaluation with its
cost, whether the step was accepted, the interpolation and the correction.
The estimate is recorded in the result's metadata
(``drift_pairs_estimated``, ``drift_memory_gb``, ``drift_memory_verdict``)
beside the pairs actually found.
**Cancel** in the panel lands at COMET's next progress report, after any
cost-function evaluation, and leaves the input untouched.

**What the drift is estimated from** is the panel's other half, and none of
it changes what is corrected: the drift, once estimated, is subtracted from
*every* localization of the table.

* **Input** is *Localizations* (all of them) or *Group means*: one
  photon-weighted mean position per linked emitter, at its first frame,
  linked as *SMLM group/link* does (*Group radius*, 50 nm, and *dark
  frames*, 0, appear beside it).  An emitter seen in ten consecutive frames
  then counts once instead of ten times, which is what makes a dense, slowly
  blinking sample manageable.
* **Keep localizations** (1–100 %) estimates from a random share of the
  input.  The pairs, and with them memory and time, fall with the square of
  the share, so 50 % needs a quarter.  The share is reproducible: the same
  rows are drawn every time (seed 0, or ``seed`` from a workflow), and the
  seed is in the result's metadata (``drift_seed``, ``drift_keep_percent``,
  ``drift_input_rows``).
* **Fiducials** (folded away until clicked) finds fiducial beads, which
  dominate the pair count and can bias the estimate towards themselves.
  **Detect** runs COMET's fiducial finder (``comet_fiducials``) on the whole
  table at *Max drift*, as a run of its own that publishes nothing, and
  lists each candidate with its centre, radius and localization count;
  confident ones are ticked, the ones marked *review* are not.  Ticked
  candidates are left out of the estimate as discs (the bead cloud's
  99th-percentile radius), and their localizations are corrected like all
  others.  The discs travel as the ``exclude_discs_nm`` parameter (``[[x_nm,
  y_nm, radius_nm], ...]``), so a workflow replays the same exclusion
  without detecting again.  The discs are not drawn over the image.

Rows inside excluded discs are dropped first, the rest is grouped, and the
share is drawn from what is left.

The panel asks for four more things.  The **window** — localizations per window
(the default, 500), frames per window or the number of windows, by *Window
mode* — cuts the acquisition into the pieces COMET estimates one drift
vector for; the right size depends on how many localizations each frame
holds and how fast the sample drifts: enough windows to resolve the drift,
enough localizations per window to constrain it.  A window too coarse for
the movie is reported in COMET's words.  **Max drift** (COMET's default,
300 nm) is the largest drift expected over the acquisition and the
neighbour-search radius; the refinement starts from a kernel a third as
wide, COMET's own rule.  **Backend** is described above.  The kernel width
the refinement stops at is fixed at 10 nm for every run from this panel
(COMET's own default is 1 nm), and the remaining ``comet_run_kd`` settings
stay at COMET's defaults — no boxcar smoothing between optimizer steps,
cubic interpolation — and are not offered.  A workflow or a script may
additionally pass ``max_locs_per_window``, a random cap on localizations per
window to bound memory and time (COMET lowers it by itself if the pair
search runs out of memory), and ``seed``, which makes a capped run repeat
exactly and picks the share *Keep localizations* draws.  napari-storm, which
offers the same correction, defaults to 60 localizations per window where
this panel defaults to 500.

The result is the same ``DriftCorrectedLocalizationResult`` the built-in
correction produces, so everything downstream (render, filter, group, export)
is unchanged.  Its drift trace is referenced to the acquisition's centre,
where ``smlm-drift``'s is referenced to its first segment.  The result's
metadata records the backend that ran, the number of windows and pairs, the
kernel width the estimate was accepted at, whether the cap was lowered,
COMET's per-stage timings and the package version, and the panel shows the
summary line after each run.

**Save drift…** writes the drift of the selected drift-corrected result (or
of the run just made) to a file, for another table or another program:

* **napari-storm drift HDF5** (``.h5`` / ``.hdf5``): the window drifts with
  their interpolation and frame range, in napari-storm's own layout
  (``napari_storm_drift_schema`` 2), so a drift saved here loads in
  napari-storm's post-processing tab and one saved there loads here.
* **Picasso drift text** (``.txt``): one row per frame from frame 0, x and y
  in camera pixels (the result's pixel size) and z in nm for a 3D table,
  as Picasso's own ``_drift.txt``.

The button works on any drift-corrected result, the built-in correction's
included (its per-frame trace is the drift, linear between frames).
:ref:`improcess-apply-drift` applies a saved drift.  The drift lives on the
result in the session; a result reloaded from disk no longer carries it, so
save the drift while the result is in the list.

The package is looked for the moment the panel is built, by importing it:
without it (or with an installation that does not import) the panel says so
in bold, shows the install line ready to copy, keeps its controls and the
Run button off, and offers **Check again**, which finds a package installed
in the meantime without a restart.  The processor's own ``check_inputs``
gate gives the same reason, so a workflow step is refused before the run
starts, and a headless ``apply`` without the package fails with the same
message; nothing else notices.  If you use COMET in published work, cite
its preprint.

.. _improcess-apply-drift:

Apply drift from…
-----------------

``smlm-drift-apply`` subtracts a drift that was estimated elsewhere.  Two
colour channels of one acquisition drift together, and so do a sparse
structure and the bead channel recorded with it: estimate the drift once,
where there is most to estimate it from, and apply it to the rest.  The
drift comes from one of two places.

* **A drift file**, named in the panel (**Browse…**): napari-storm's drift
  HDF5 (what **Save drift…** in the COMET panel and napari-storm's
  post-processing tab write) or Picasso's drift text file.  A Picasso file
  is in camera pixels and is converted with the pixel size of the table
  being corrected.
* **Another result in the list**: check the table to correct *and* one
  drift-corrected result (from ``smlm-drift-comet``, ``smlm-drift`` or an
  earlier *Apply drift*).  Of the two checked results the one that carries a
  drift is the source, whichever was checked first; if both carry one, the
  second is.  A checked source is used even if a file is also named, and the
  run says so.

A drift is a function of the frame number, so both tables must count frames
on the same clock: recorded simultaneously, or cut from the same movie.
Nothing in the files can prove that; what is checked is the overlap.  A
table whose frames lie entirely outside the range the drift was estimated
over is refused, and when only some do, those localizations take the drift
at the nearer end of the range and the run says how many
(``drift_rows_outside_range`` in the metadata).  *Correct z* (on by default)
also subtracts the drift's z component when it has one; a lateral-only
drift never touches z.

The result is a ``DriftCorrectedLocalizationResult`` like the other two
corrections': the input stays in the list, the drift trace is drawn over the
table's own frames, and the metadata names where the drift came from
(``drift_source``, ``drift_source_kind``, ``drift_source_method``).  In a
workflow the step takes ``drift_file``, or two inputs.

Cell tracking with ultrack
--------------------------

**Track cells (ultrack)** (``track-ultrack``) links a labels result over time
(axes ``T, Y, X`` or ``T, Z, Y, X``) into tracks with `ultrack
<https://github.com/royerlab/ultrack>`_, the napari plugin, run by ImSwitch
itself instead of through the plugin's dock widget. It returns two results:
the **tracks** (a ``TracksResult``) and the **segments**, relabelled by track
id on the input's grid. ultrack is optional, needs Python 3.11 or newer and a
pip installation (``pip install 'imswitch2[ultrack]'``); without it the panel
says so.

It is the model for running another package reproducibly, so what the step
records is part of its contract:

- the parameters of the panel, and on the tracks (``ultrack_config``) the
  **complete** ultrack configuration of the run, every default included, in
  ultrack's own section names. Before ultrack runs, the configuration it
  actually holds is compared with the intended one and the run is refused on
  any difference: ultrack ignores an unknown setting without a word.
  Settings the panel does not show are given in a workflow or script as
  ``overrides`` (``{"tracking": {"power": 3}}``); a misspelt one is refused.
- the **solver**, always named (*Solver*, CBC by default). Left empty,
  ultrack picks Gurobi when it is installed and CBC when not, so the same
  parameters would give different tracks on two computers. The solver runs
  on one thread with a time limit (*Time limit*, 600 s by default).
- the **software** -- ultrack, mip (CBC), gurobipy and Python versions -- and
  the **digests** of the labels in and the tracks and segments out, on the
  provenance node; a workflow replay warns when the software changed.
- a **fresh database** for every run, in a temporary folder deleted
  afterwards, so an earlier run's state never reaches a result.

ultrack runs in a child process: *Cancel* stops it at once (its solver
cannot be interrupted otherwise) and keeps nothing. ultrack's per-stage times
and the end of its log are on the tracks (``ultrack_stages_s``,
``ultrack_log_tail``). A script that calls the step directly must guard its
top level with ``if __name__ == "__main__":``, as any Python program that
starts a child process this way.

Fiji macro as a step
--------------------

**Fiji macro** (``fiji-macro``) runs an ImageJ1 macro on an image in a
headless Fiji that ImProcess starts for its steps (never in your own Fiji),
and returns the image the macro leaves current. It is to the Fiji link what
*Track cells (ultrack)* is to napari plugins: the macro text and its
arguments are the step's parameters (replayable), and the provenance node
records the software (ImageJ, Java, the bridge packages, the update sites,
the sha256 of ij.jar, all from the host that ran it) and the digests of the
image in and out; a replay warns when the software changed (Fiji's own
versions only while a headless host is running, see :doc:`improcess-fiji`). The output keeps the input's grid only when
every statement of the macro is known to keep every pixel where it was.
Parameters: *Macro* (the panel's default is the role-model example: median,
fixed threshold, mask), *Arguments* (what ``getArgument()`` returns) and
*Time limit* (600 s). It needs the ``fiji`` extra and a Fiji folder, as the
Fiji link; without them the panel says how to configure it. Details,
guarantees and limits: :doc:`improcess-fiji`, *Reproducible Fiji steps*.

Localization precision versus PSF width
---------------------------------------

The localization table carries two different widths on purpose, because they
are different physical quantities:

* ``sigma_x_nm`` / ``sigma_y_nm`` / ``sigma_z_nm`` — the **PSF width**, how
  broad the spot was on the camera.  Useful for rejecting bad fits.  Picasso
  calls these ``sx``/``sy``, ThunderSTORM ``sigma``.
* ``lp_x_nm`` / ``lp_y_nm`` / ``lp_z_nm`` — the **localization precision**,
  how well the emitter's position is known.  Picasso calls these
  ``lpx``/``lpy``, ThunderSTORM ``uncertainty``.

Precision is what an SMLM reconstruction should be rendered with; drawing
every molecule at its PSF width merely reproduces a diffraction-limited image.
Import keeps both columns apart, and the ``smlm-localizer`` fills the precision
columns itself from the Thompson/Larson/Webb closed form with Mortensen's
correction, using the fitted width, photons, background and pixel size.  Note
that ImProcess does not yet apply camera gain and offset, so for a camera
without unit gain that estimate is correct in shape but scaled: good for
filtering localizations against each other, not for quoting an absolute
nanometre precision.

.. _improcess-napari-storm:

Localization point clouds (napari-storm)
========================================

A ``LocalizationResult`` displays by default as a low-resolution histogram
preview.  Set ``"napariStormViewer": true`` in the ``processing`` block to draw
localization results instead as GPU-rendered summed Gaussians through the
optional `napari-storm <https://pypi.org/project/napari-storm/>`_ package,
which is installed by the ``storm`` extra::

    pip install "imswitch2[storm]"

Everything about this backend is best-effort.  Without the package, on a GL
session without instancing support, or for a table napari-storm refuses, the
flag does nothing and the result keeps its preview; nothing else in the viewer
changes.  napari-storm pins ``zarr<3`` for its own MINFLUX reader, so
resolving the extra moves an environment onto zarr 2.x.  ImSwitch2 runs on
either zarr major; to stay on zarr 3, install the package itself with
``pip install --no-deps napari-storm`` instead of the extra.

The viewer reads the result's nanometre table in place, without a copy or unit
conversion, and declares the columns to napari-storm rather than renaming
them.  Each molecule is drawn as a Gaussian of its localization precision
where the table has one (variable-width mode); a table without usable
precision falls back to the fitted PSF width, and one with neither to a fixed
20 nm width.  A 2D result is drawn on the 2D canvas and a 3D one switches the
canvas to 3D, framed on the cloud.

Point clouds are *retained*: a result is opened in the renderer once, updated
in place when its settings change, hidden while another kind of result is
selected, and closed only when it leaves the reconstruction list.  This is
deliberately not the stateless rebuild-on-click path the other display layers
take, because opening and closing GPU datasets on every selection is the churn
napari-storm's architecture exists to avoid.  The remaining napari layers work
as before; the contrast and layer-control widgets skip point-cloud layers,
which hold geometry rather than an intensity array.

Render controls
---------------

Set ``"smlmRenderPanel": true`` in the ``processing`` block to show a panel
driving the point-cloud renderer for the selected localization result.  It is
only useful together with ``napariStormViewer``: where no point cloud is drawn
(the flag is off, or napari-storm is not installed) the controls are disabled
and the panel says which.  There is no *Apply* button; every change is drawn
at once.

* **Gaussian** — *Width mode* chooses between the precision of each
  localization (variable, available only when the table has one) and a fixed
  sigma; the fixed XY and Z sigmas (shown only in fixed mode) are entered in
  nanometres with the corresponding FWHM shown alongside, since papers quote
  FWHM while the renderer takes sigma.  *Colour by depth* encodes Z on a hue-sweeping
  colormap and is available for 3D results in fixed-width mode.
* **Crop range** — one row per axis (X, Y, Z) with a lower and an upper bound,
  as percentages of the dataset extent, restricting the drawn sub-volume
  without copying the data; *Show all* clears it.
* **Appearance** — colormap and opacity, which recolour the cloud without
  rebuilding any geometry.

Until a control is touched the renderer decides from the data, so an untouched
panel never overrides what a result would draw on its own.

Open in napari-storm
--------------------

The embedded point cloud uses napari-storm's renderer only.  napari-storm's
own dock (filters, channels, colour coding, scenes, image export) is a
separate thing with its own dataset list, and the **Open in napari-storm**
button at the top of the render panel loads the selected localization result
into it; **Plugins → napari plugins → Send current result to → Open in
napari-storm** does the same.  The dock opens in ImProcess's viewer and
lists the result as a dataset named after it, with the pixel size, z,
localization precision and frame numbers of the table, and without asking for
anything.

The button works with ``napariStormViewer`` off as well: it needs
napari-storm, not the embedded point cloud.  Without napari-storm it is
disabled and its tooltip gives the install line.  While the result is open in
the dock its embedded point cloud is hidden, so the same molecules are not
drawn twice; closing the endpoint session (**Plugins → napari plugins →
Endpoint sessions**) or unloading the dataset in napari-storm gives it back.
How the data gets there, and what a session owns, is described in
:doc:`improcess-napari-plugins` (worked example 2).

Directory watcher
=================

The watcher pane reconstructs timelapse folders as they appear on disk.
Point it at a **root folder** — one level above the ``.zarr`` stores
themselves — and tick **Start monitoring**.  Each new immediate
sub-directory is treated as one timelapse and streamed through the active
reconstructor, one run at a time.

The panel is offered only while the active reconstructor can stream (a
``StreamingReconstructor``, which MoNaLISA is).  Switching to one that
cannot hides the panel and stops a watch that is running;
``"fileWatcherPanel": false`` in the setup file hides it for every
reconstructor.

Discovery is two steps (``improcess/live/discovery.py``):
``DirectoryWatcher`` reports each new sub-directory of the root, and
``JobQueue`` waits until that folder's timepoint-0 store appears before
queueing it.  Whether a store is ready to open is not decided in advance —
the stream worker opens it with bounded retry, and following the later
timepoints inside a folder is the ``LiveSource``'s job.

Before a reader is built the recording is classified
(``improcess/live/source_type.py``): its container format, on-disk layout
and shape decide which ``LiveSource`` to use, and whether the selected
reconstructor can work on that shape at all.  MoNaLISA needs stacks of
frames per timepoint; a pass-through viewer does not.  Classification is
deliberately separate from construction, so the compatibility gate can be
consulted without building a reader first.

Controls
--------

**Save reconstruction(s) (.tif)**
    Off by default.  When on, a finished or skipped timelapse is written to
    ``<watched folder>_recon/<name>_recon.tif`` — a *sibling* of the
    watched folder, not a subdirectory of it.

**Skip directory**
    Stop reconstructing the current timelapse and move on to the next.
    What has already been reconstructed is kept, and the timepoint in
    progress is finished first.

**Reset**
    Forget which folders have been processed, so the root is reconstructed
    again from the start.  Re-runs are indexed, and the two spellings
    differ deliberately::

        run 0:  timelapse_00      ->  timelapse_00_recon.tif
        run 1:  timelapse_00.1    ->  timelapse_00_recon_1.tif

    The results list keeps the folder name with a ``.1`` suffix; the file
    puts the index last, which reads better as a filename.

Turning monitoring off and on again for the *same* root keeps its seen-set,
so nothing is reprocessed.  Choosing a different root starts fresh.

.. note::

   The panel is called **Directory watcher** in the interface, but the
   setup-file key that shows or hides it is still ``fileWatcherPanel``.

Result flow
===========

Producers of processing results — the classic MoNaLISA reconstruct path,
the plugin reconstruct path, the processor panels and workflows run from the
File menu — publish their output via the
``sigResultProduced(result, displayName)`` signal on ImProcess's
``CommunicationChannel`` (``imswitch.improcess.controller``).  The canonical
listener, ``ReconstructionViewController.resultProduced``, folds the result
into the reconstruction list and updates the napari layer.

Producers therefore don't need to know which widget holds the napari list;
emit the signal and forget.

WidefieldSTARSS pairing
=======================

The ``widefield-starss`` reconstructor analyzes one H/V TIFF pair.  When the
current file name ends in ``_h.tif`` or ``_v.tif`` it auto-loads the matching
counterpart next to it.  Otherwise, set the current file role and select the
counterpart path in the parameter panel.  The parameter panel includes presets
for standard widefield-cell analysis and line-PSF split-detection analysis.

In standard four-pixel polarization-mosaic mode, anisotropy can be computed
two ways.  The default ``stokes`` mode uses all four analyzer pixels:
``S0`` is estimated from both ``I0 + I90`` and ``I45 + I135``, ``S1`` is
``I0 - I90``, and virtual H/V detection intensities are constructed as
``IH = (S0 + S1) / 2`` and ``IV = (S0 - S1) / 2``.  The alternative
``direct_0_90`` mode uses only the raw ``I0`` and ``I90`` analyzer pixels for
H/V detection.  ``stokes`` is the default because it keeps the current behavior
and uses the full four-pixel measurement; ``direct_0_90`` is available as an
explicit comparison path.

For segmentation, WFS ``otsu`` uses the same shared ImProcess segmentation
kernel as the ``segmentation`` processor.  WFS-specific controls such as
threshold scaling and bounded hole filling are passed into that shared helper
instead of being implemented separately.  Older saved parameters that contain
``generic_otsu`` are still accepted as a compatibility alias for ``otsu``, but
new UI presets expose only the single ``otsu`` mode.

WidefieldSTARSS batch helpers
=============================

The WFS analysis package also includes backend helpers for folder-scale
processing.  ``discover_widefield_starss_pairs_in_folder`` matches
``*_h.tif[f]`` and ``*_v.tif[f]`` files, and
``run_widefield_starss_batch_from_folder`` runs the same single-pair analysis
on every matched pair with one shared parameter set.  The batch result exposes
two consolidated tables:

* ``regions`` — one row per segmented nucleus/region, including sample ID,
  source H/V paths, anisotropy values, area, centroid, bounding box,
  ellipticity, channel means and signal variances.
* ``summary`` — one row per H/V pair, including region count, total area,
  mean/median anisotropy and mean intensity summaries.

The backend can export ``batch_regions.csv``, ``batch_summary.csv`` and a
combined HDF5 file.  The WidefieldSTARSS parameter widget exposes a first
batch UI pass with input/output folder fields, a *Run WFS batch* button,
progress reporting and cancellation between file pairs.  Batch execution runs
in a Qt worker thread so the ImProcess UI remains responsive while the
consolidated CSV/HDF5 exports are written.  Completed runs populate in-panel
summary and capped region-preview tables, plus an unmatched-file list.  A
shared filter field searches the visible batch tables and unmatched paths, and
the widget can open the selected output folder directly.  When the graph panel
is enabled, completed batches also publish aggregate plots for region
anisotropy, area-vs-anisotropy and per-sample summaries.

.. _improcess-memory-limits:

Memory limits
=============

How much RAM ImSwitch2 may spend on buffering and on automatic work is a
property of the computer, so it lives in the per-machine options file
``imcontrol_options.json`` (under the user config directory) rather than in
the setup file, which travels between machines. The ``memory`` group holds
five limits in MiB, each named for the one thing it bounds (a sixth,
``memoryRecordingMB``, is set in the file only; see below); the values
shown are the defaults. Edit them in ImControl under **Preferences → Memory
limits…**, which saves this file and applies the new limits at once, or edit
the file by hand and restart::

    {
        "setupFileName": "example_sted.json",
        "memory": {
            "writerQueueMB": 512,
            "perDetectorQueueMB": 256,
            "processingWorkingSetMB": 1024,
            "workflowCacheMB": 4096,
            "keptHistogramsMB": 2048
        }
    }

``writerQueueMB``
    The backlog the recording writer may hold before the acquisition loop
    blocks. Blocking is graceful backpressure: frames wait in the detector's
    chunk queue meanwhile, and the log says the moment it starts.

``perDetectorQueueMB``
    The backlog any one *(detector, consumer)* chunk queue may hold before
    that consumer's stream is declared incomplete -- for a recording, the
    point at which it fails. It is per queue: a rig with several detectors
    and several consumers (the recording, BeadRec, a workflow) can hold this
    much in each. A recording's stall tolerance is roughly the two numbers
    added: a smaller writer queue backed by a larger detector queue absorbs a
    short stall as well, but only the writer's share is graceful.

    One delivery larger than this -- a scan-driven detector's whole volume,
    or a burst of camera frames after a late poll -- is still admitted when
    the queue is empty, and warned about once, because refusing it would
    refuse the measurement rather than bound a backlog; nothing further fits
    behind it until it is read.

``processingWorkingSetMB``
    The working set ImProcess may spend on work nobody asked for: contrast
    sampling (the sample size follows it) and the mean preview computed when
    data is loaded. It defaults to 1 GiB, a transient working set sized for
    a typical workstation; lower it on a small machine. Above it, the current-data panel shows the first plane
    instead of the mean and says so; *Show mean* still computes the mean on
    request. Opening a dataset whose decoded size exceeds it is announced in
    the status bar before decoding starts, naming the size and whether
    *Open virtual* offers a lazy path for that source. Nothing is refused.

``memoryRecordingMB`` (not set by default, not in the dialog)
    How much recordings kept only in memory (*Save in memory for
    reconstruction*) may hold, the ones still listed in ImProcess included
    (removing one from the list frees it). Unset, a recording may fill half
    of the memory available when it starts, at least 512 MiB (or 90 % of
    what is available, if that is less), and 2 GiB when the available memory
    cannot be read. Unlike the other limits this one is hard: a recording
    whose planned size (frames x frame size x detectors, for a lapse its
    remaining timepoints) does not fit is refused before it starts, saying
    the size and the limit; one of unknown length (*Run until STOP*, a time)
    stops when it reaches the limit and keeps its frames, marked
    ``stopped_early`` with the reason. Both show in the Recording panel's
    status line. *Save on disk and keep in memory* is not limited: its
    frames are in the file, and memory gets a handle onto it.

``workflowCacheMB``
    The results the workflow editor keeps between interactive runs, so that
    changing one step re-runs only what follows it (see
    :ref:`workflows-editor-runs`). Above it, outdated results go first, then
    the least recently used; a dropped result is recomputed when needed. It
    is not a hard cap: the selected step's results and pinned ones are kept,
    and a result that reads lazily from its file counts only what it holds
    in memory.

``keptHistogramsMB``
    The per-pixel TCSPC histograms (cubes) the ImControl Lifetime panel keeps
    from its last run when **Keep histograms (per-pixel)** is ticked, all
    detectors together (see :ref:`Keep histograms <lifetime-keep-histograms>`). A run whose
    histograms would exceed it is refused before it starts, with the size
    and this limit in the message.

None of these is a process limit and ImSwitch2 claims none: camera drivers
allocate their own buffers, datasets and results are as large as the data.
A value that is not a positive whole number is reported at startup and the
default stands; the dialog shows such a value as the default in force and
replaces it when saved. Every message that quotes a limit names the setting
that moves it, so the line in the log is the line to act on. Saving is
refused while a recording runs: every queue check reads the limit in force,
so a smaller queue would fail the recording in progress.

.. _improcess-config-schema:

Config schema
=============

To configure which plugins ImProcess loads, add a ``processing`` block
to your ImControl setup file (the same JSON you select via
``imcontrol_options.json``)::

    {
        "processing": {
            "parameterPanel": true,
            "napariLayerControls": true,
            "reconstructionPanel": true,
            "actionsPanel": true,
            "fileWatcherPanel": true,
            "multiDataPanel": true,
            "currentDataPanel": true,
            "resultsPanel": true,
            "graphPanel": true,
            "profilePanel": true,
            "metadataPanel": true,
            "projectionPanel": true,
            "segmentationPanel": true,
            "psfResolutionPanel": true,
            "colocalizationPanel": true,
            "multicolorPanel": true,
            "frcPanel": true,
            "roiManagerPanel": true,
            "roiStatsPanel": true,
            "smlmRenderPanel": true,
            "napariStormViewer": true,
            "reconstructors": ["monalisa", "smlm-localizer", "view-only"],
            "processors":     ["drift-correct", "projection", "segmentation", "psf-resolution", "psf-bead-select", "colocalization", "frc", "multicolor-registration", "multicolor-apply"]
        }
    }

MoNaLISA reconstruction defaults
--------------------------------

MoNaLISA calibration preferences are **ImProcess settings**, not detector
hardware settings. The existing setup JSON can hold independent defaults for
named detectors under ``processing.monalisa.detectorDefaults``::

    {
        "detectors": {
            "CAM": {"managerName": "HamamatsuManager", "managerProperties": {}}
        },
        "processing": {
            "reconstructors": ["monalisa"],
            "monalisa": {
                "detectorDefaults": {
                    "CAM": {
                        "spotFwhmNm": 215.0,
                        "scanOrientation": "-y+x",
                        "estimator": "local",
                        "footprint": {
                            "shape": "circle",
                            "mode": "from_lattice",
                            "sizePx": 9.0,
                            "sigmaFactor": 2.5
                        }
                    }
                }
            }
        }
    }

The MoNaLISA reconstruction panel's explicit *Save default* actions update
only the corresponding ImProcess preference for the selected detector. The
ImControl Config Editor also exposes the ``monalisa`` JSON object in the
ImProcess section. Other processing keys and all detector hardware properties
are preserved. Preferences are optional; when unavailable, the reconstructor
uses its existing built-in defaults. Explicit user choices and saved result
parameters retain precedence for reconstruction and replay.

For older microscope setups, ImProcess **reads** the historical MoNaLISA
properties in ``detectors.<name>.managerProperties`` as a fallback for values
not present in the new processing block. On the next explicit Save, valid old
preferences are copied to the new processing section without deleting or
modifying the original hardware entries. New saves **never** write MoNaLISA
preferences into hardware properties. ImControl does not inject these defaults
into raw recording metadata; older recordings containing
``monalisa:spot_fwhm_nm`` or ``monalisa:scan_orientation`` remain readable.
The effective reconstruction calibration is retained with processing results
for reproducibility.

The block is optional.  When it is absent, names neither ``reconstructors``
nor ``processors``, or no setup file can be read at all, the registry falls
back to::

    reconstructors: ["view-only"]
    processors:     ["drift-correct"]

A setup that supplies only one side of the plugin list keeps the standalone
default for the other side: an omitted ``reconstructors`` key is
``["view-only"]`` and an omitted ``processors`` key is ``["drift-correct"]``,
exactly as when the whole block is absent. Use an explicit empty list when that
side should load nothing (for processors; the config editor's check asks for at
least one reconstructor).

**The reconstructor ImProcess starts with is the first one listed.**  The
reconstructors are registered in the order of the ``reconstructors`` list, the
registry keeps that order, ImProcess makes the first registered one the active
reconstructor at startup, and the Parameters-dock picker opens on it; the others
stay available in the picker.  So ``["monalisa", "view-only"]`` opens on
MoNaLISA and ``["view-only", "monalisa"]`` on View only.  An unknown first id is
skipped (see below), so the first one this computer has starts.  There is no
separate key for this; the config editor's **Starts with** choice
(:ref:`config-editor-improcess`) writes the chosen reconstructor first.

Of the built-ins, only the IDs you list are instantiated during initial
registry setup; drop-in plugins from the plugins folder are always
registered, so do not list them.  An ID this computer does not have is
skipped at startup with one logged warning naming the key and the available
IDs, and ImProcess starts with the rest; if none of the listed reconstructors
is known, it registers the standalone default (``view-only``).  The config
editor flags such an ID as an error, and a drop-in ID listed in the setup as
a warning (the setup then fails to find it on a computer without the file).
Runtime-loaded tools, and
registry-backed startup panels such as ``projectionPanel`` and ``frcPanel``,
may register their required processors later.  List processor IDs explicitly
when you want them preloaded without opening the corresponding panel.

The analysis-panel keys — ``graphPanel``, ``profilePanel``,
``metadataPanel``, ``projectionPanel``, ``segmentationPanel``,
``psfResolutionPanel``, ``colocalizationPanel``, ``multicolorPanel``,
``frcPanel``, ``roiManagerPanel`` and ``roiStatsPanel`` — default to
``false`` and only decide which panels are open at startup; each panel can
still be opened later from the Tools menu or toolbar (see `Menus and
toolbars`_).  ``smlmRenderPanel`` is the exception: that panel exists only
when the key is set.

The core GUI layout can also be made more minimal from the same block.
``"parameterPanel": false``, ``"actionsPanel": false``,
``"fileWatcherPanel": false``, ``"multiDataPanel": false``,
``"currentDataPanel": false`` and ``"resultsPanel": false`` hide the
corresponding startup docks.  ``"napariLayerControls": false`` hides napari's
built-in layer-controls dock, and ``"reconstructionPanel": false`` hides the
Reconstruction dock until the first result is displayed.  These keys default to
``true`` so existing setups keep the full ImProcess window.

.. _improcess-processing-presets:

Processing-only setup presets
=============================

Ready-to-use minimal configs ship under
``imswitch/_data/user_defaults/imcontrol_setups/``.  Each has a title, which is
what the config editor's picker shows, and a one-paragraph description:

.. list-table::
   :header-rows: 1
   :widths: 24 28 48

   * - Title
     - Setup file
     - Intended use
   * - Bead scans and PSF measurement
     - ``bead_psf_processor.json``
     - Rebuild a recorded bead scan (``beadrec``) and measure the PSF width with the PSF resolution processor, line profiles and projections
   * - Deconvolution and clean-up
     - ``restoration_processor.json``
     - Richardson-Lucy deconvolution, background subtraction, spatial filters and drift correction of widefield or confocal images, checked with projections, profiles and an FRC estimate
   * - Fiji-like image processing
     - ``fiji_processor.json``
     - Ultimate minimal Fiji/ImageJ-like processor: view-only loading, no startup docks, no napari layer controls and no Reconstruction dock until data is loaded
   * - General image analysis
     - ``general_image_processing.json``
     - View-only display, drift correction, projections, segmentation, PSF, colocalization, FRC and ROI tools, with the multicolor processors registered (the Multicolor panel opens from **Tools ▾ → Registration**)
   * - MoNaLISA reconstruction
     - ``monalisa_processor.json``
     - MoNaLISA reconstruction plus view-only fallback, with the analysis panels
   * - Single-molecule localization
     - ``smlm_processor.json``
     - Localize blinking data (``smlm-localizer``), then drift correction, filtering, grouping and rendering of the localizations, with point-cloud display when the ``storm`` extra is installed
   * - SNOUTY / OPM light-sheet
     - ``snouty_processor.json``
     - SNOUTY deskew, SNOUTY projection previews and multicolor strip alignment
   * - Tiling mosaics
     - ``tiling_mosaic_processor.json``
     - Reassemble a saved tiling run (``tiling-mosaic``) and project, resize or convert the type of the mosaic
   * - Time-lapse analysis
     - ``timelapse_processor.json``
     - A saved time lapse as one stack along time (``time-lapse``), with drift correction, background subtraction, cropping in time, projection and ROI measurements
   * - WidefieldSTARSS anisotropy
     - ``widefieldstarss_processor.json``
     - WidefieldSTARSS H/V-pair analysis

A preset selects ids and switches only: no numeric setting, so a number always
comes from a processor's own default or from you.  The first reconstructor of
each preset is the one ImProcess starts with (see `Config schema`_).  To use one
as a stand-alone setup, also set ``enabled`` to ``["improcess"]`` in
``modules.json``.

The config editor's **Start from preset…** button (see
:ref:`config-editor-improcess`) offers exactly the shipped setups that contain
only a ``processing`` block, ignoring comment keys (``//`` ...) and reserved
keys (``__`` ...): a setup file is a preset because of what it holds, not
because it is on a list, so a new processor-only setup shows up by being added
to the package data.  To add a preset, put a JSON file whose only key is
``processing`` into that folder, give it a ``"// title"`` (the name the picker
lists; the file name is used without one) and a ``"// description"`` (what it is
for, in a sentence or two) and list the reconstructor it should start with first.
Add a row to the table above and a line to the folder's ``README.txt``.  The
file is a shipped default, so run ``python tools/update_user_defaults_history.py``
and commit the result, or the user-defaults sync test fails.  One test names
today's ten presets, so a new one is a deliberate edit there.  It reads them from the package, never from your
``ImSwitchConfig`` copy, lists them by their ``// title``, and shows the
selected one's ``// description`` and what its block sets, read in words and
not as JSON (:ref:`config-editor-improcess`); **Use preset** copies the block into the setup you are
editing.  Every key of the block is listed in
:ref:`the processing key reference <setupinfo-processing>`.

The Fiji preset is intentionally sparse: it starts with ``view-only`` and no
registered processors, then lets the *Image operations* and *Tools* toolbars register
processor-backed tools only when the user opens them.

The single-molecule preset switches on ``napariStormViewer`` and
``smlmRenderPanel``.  Both need the optional ``storm`` extra to have any
effect (:ref:`improcess-napari-storm`); without it the localizations keep
their histogram preview and the render panel is disabled and says why.

The MoNaLISA preset's block, as shipped in ``monalisa_processor.json``::

    {
        "processing": {
            "graphPanel": true,
            "profilePanel": true,
            "projectionPanel": true,
            "segmentationPanel": true,
            "psfResolutionPanel": true,
            "colocalizationPanel": true,
            "frcPanel": true,
            "roiManagerPanel": true,
            "roiStatsPanel": true,
            "reconstructors": ["monalisa", "view-only"],
            "processors": ["drift-correct", "projection", "segmentation", "psf-resolution", "psf-bead-select", "colocalization", "frc"]
        }
    }

The ``processing:`` block also accepts:

* **liveStallTimeoutS** (numeric, optional) — timeout in seconds for detecting
  crashed recording writers during live reconstruction. When a live-reconstruction
  reader waits this long without receiving new frames and without seeing a
  completion marker, it assumes the writer has crashed and finalizes the session
  with the partial data received so far. Defaults to 300 seconds (5 minutes).
  Set to ``0``, ``null`` or ``false`` to disable the watchdog. Timelapse
  sources — both single-file (``scan{N}`` groups in one store) and per-file
  (one store per timepoint) — legitimately idle between timepoints while the
  recorder prepares the next one; the reader automatically disables the
  watchdog for these lapse sources unless you explicitly set a value in this
  config key (an explicit value then applies everywhere).
* **liveViewerUpdateIntervalS** (numeric, optional) — the minimum time in
  seconds between live-viewer refreshes.  In the GPU streaming path it is also
  the cadence at which the reconstruction is copied from the GPU back to the
  host.  Defaults to 0.2 seconds (5 Hz); ``0`` refreshes on every frame, and a
  negative or non-numeric value falls back to the default.
* **live_display_in_imcontrol** (bool, default ``false``) — when ImControl runs
  in the same session, also show live reconstruction results in ImControl's
  image viewer.  The key keeps its snake_case spelling.
* **napariEndpoints** (list of objects, default none) — napari plugin adapters
  that results can be sent to, each entry with at least an ``id``; see
  :doc:`improcess-napari-plugins`.  The config editor edits the list on its
  napari plugins page and checks each entry.
* **napariStormViewer** (bool, default ``false``) — draw localization results
  as GPU point clouds through the optional napari-storm package instead of
  their histogram preview.  Needs the ``storm`` extra; without it the key has
  no effect.  See :ref:`improcess-napari-storm`.
* **smlmRenderPanel** (bool, default ``false``) — show the panel controlling
  the point-cloud renderer (Gaussian width, colour by depth, render range,
  appearance).  Only useful together with ``napariStormViewer``.

The remaining keys, with their defaults, are in :ref:`the processing key
reference <setupinfo-processing>`.  An ID in ``reconstructors`` or
``processors`` that this computer does not have is skipped at startup with a
logged warning (and if none of the reconstructors is known, ``view-only`` is
registered), as described under `Config schema`_.

To launch ImSwitch2 with *only* ImProcess (no ImControl GUI) and *only*
the plugins from one of these setup presets:

1. Set ``modules.json`` to::

       {"enabled": ["improcess"]}

2. Set ``imcontrol_options.json`` to::

       {"setupFileName": "fiji_processor.json"}

3. Launch the app normally.  At startup the registry is populated with
   the reconstructors and processors listed in the selected setup file;
   the corresponding plugin objects are reachable from the controllers
   and can be inspected programmatically.

.. note::

   The reconstructor picker UI is now wired into the Parameters dock and
   the live reconstruction button dispatches through the registry. For
   ``monalisa``, live mode uses the fast-Gauss streaming session described
   above. The ``processing:`` block continues to control which plugins are
   *registered and offered in the picker*.

These are the recommended setups for users who treat ImSwitch2 as a
post-processing tool only — e.g. opening acquisitions taken on a different
machine for reconstruction, preview, or quantitative analysis.

Writing a new plugin
====================

A minimal ``Reconstructor`` looks like this::

    from imswitch.improcess.reconstructors.base import Reconstructor
    from imswitch.improcess.model.array_result import ArrayProcessingResult

    class MyReconstructor(Reconstructor):
        name = "My modality"
        id = "my-modality"
        file_extensions = ["hdf5", "tiff"]

        @classmethod
        def default_params(cls):
            return {"iterations": 10}   # what a fresh widget hands process()

        def make_param_widget(self, parent):
            ...  # return a QWidget exposing get_values() -> dict (same keys/defaults)

        def make_metadata_dialog(self, parent):
            return None  # or a QDialog for acquisition metadata

        def process(self, data_obj, params, context=None):
            data_obj.checkAndLoadData()
            ...
            return ArrayProcessingResult(name=data_obj.name, data=..., axis_labels=[...])

Return one of the existing result classes (``ArrayProcessingResult``,
``LabelsResult``, ``LocalizationResult``, …) unless the modality really
needs its own on-disk layout; the existing classes come with saving,
provenance embedding and napari conversion already done.  Register the
reconstructor by adding the class to ``_AVAILABLE_RECONSTRUCTOR_CLASSES``
in ``imswitch/improcess/reconstructors/__init__.py``.  Processors use the
analogous ``_AVAILABLE_PROCESSOR_CLASSES`` map in
``imswitch/improcess/processors/__init__.py``.  Or skip the source tree
altogether: a ``.py`` file in the plugins folder defining the class is a
drop-in plugin (below), for reconstructors and processors alike.

.. _improcess-headless-contract:

What a plugin gets for free, and what it must declare
-----------------------------------------------------

Every plugin that goes through the shared run path — the GUI, a workflow, a
batch, live streaming — gets without any hook of its own: a provenance graph
on each result it produces, a version stamp (the ImSwitch2 version for
built-ins, a digest of the file for drop-ins), the staged save protocol with
the provenance carried in the file, napari endpoints for every layerable
result kind, batch runs, the command line, and replay.  Those live in the
run path and the result classes, not in the plugin.

What the run path cannot invent is the plugin's **parameter contract**:

``default_params()`` (required)
    A class method returning exactly what a freshly opened parameter widget
    hands ``apply``/``process``: the same keys, the same defaults.  It is the
    root of everything headless — the keys a workflow may set, the values a
    headless run starts from, and what the provenance records as the
    effective parameters.  Declare it even when it returns ``{}``: a plugin
    that only *inherits* the empty framework default has declared nothing
    and is treated as **GUI-only** — workflow validation refuses it,
    ``python -m imswitch.improcess.workflows list`` marks it, and the
    provenance of results made with it in the GUI says the step cannot be
    replayed and why.  Declaring it on an intermediate base class of your
    own is fine; any override above the framework base counts.
    A fallback ``apply`` reads (``params.get("tail", 500)``) *is* a
    parameter: put it in the defaults (and return it from ``get_values``),
    or the recorded parameters are not the effective ones.

Widget agreement (checked)
    When the GUI builds the widget it compares ``get_values()`` with
    ``default_params()`` — identical key sets, identical non-volatile
    values, and a lossless codec round trip.  A mismatch is logged as a
    warning and remembered on the class: results made with the plugin from
    then on are recorded non-replayable with the reason, and workflows
    refuse it.  Built-ins and the shipped examples are pinned by a test; for
    your own plugin's tests use the helper::

        from imswitch.improcess.model.plugin_contract import check_plugin_contract

        def test_contract(qapp):
            assert check_plugin_contract(MyProcessor) == []

    Machine-dependent widget defaults (a model path found at import time)
    go in ``default_params_volatile`` so the value comparison skips them.

Widget hooks (optional)
    Methods the processor panel calls on the widget ``make_param_widget``
    returns, when it declares them.  ``setResult(result, rois)`` is called
    whenever the selected result changes, for a widget whose parameters
    depend on its input (a row per axis, say).  ``set_values(dict)`` lets
    another part of the application fill the widget in (the console hands
    code to the Python step this way); it takes the keys it is given and
    leaves the rest.  Around a run: ``before_run()`` when it starts;
    ``output_appended(text)`` with what the processor prints, as it prints it
    (declaring it is what asks for the output to be streamed); and
    ``after_run(results, failures)`` once it has ended, with the results it
    produced and the ``(input, message)`` pairs of the inputs it failed on
    (one saying ``"Cancelled."`` when it was cancelled).  An exception raised in
    any of them is logged and does not stop the run or the results being
    published.

Running and cancelling
    ``apply`` is run on a worker thread by every panel, the toolbar and the
    workflow runner: no Qt objects, and nothing that must run on the GUI thread.
    A loop that may run long can call ``imswitch.imcommon.model.checkpoint()``
    to stop at a point of its choosing when the person cancels; without it the
    run is interrupted after a moment, which lands at the next line of Python, so
    clean up in ``finally`` and let ``OperationCancelled`` (a ``BaseException``)
    pass.  What a cancelled run made is discarded.

``extra_param_keys`` (optional)
    Keys a workflow may set beyond the defaults, for a setting no widget
    default names (MoNaLISA's ``scan_params``).  It only *permits* a key; it
    injects and records nothing.

``param_spec()`` (optional)
    A class method returning one
    :class:`~imswitch.improcess.model.param_spec.ParamField` per key of
    ``default_params()``: its type (``int``, ``float``, ``bool``, ``text``,
    ``code``, ``select``, ``multiselect``, ``path``, ``json``; a ``code`` field
    is multi-line text that a form shows in a code editor), the choices behind a
    combo box, the bounds, step and unit of a spin box, a label, a tooltip,
    a group, and whether ``None`` is a value ("from the recording").  It is
    what the workflow editor builds a step's form from, what
    ``python -m imswitch.improcess.workflows list --json`` prints as
    ``fields``, and what the LLM prompt in :doc:`improcess-workflows` can
    be given.  The framework default derives one plain field per key from
    the default value's type, so a plugin that declares nothing still gets a
    working form; declare it to say what the widget knows.  The same keys and
    the same defaults are required, and each default must be a value of its
    own field (a ``select`` default among its options, a bounded number
    within its bounds); ``check_plugin_contract`` reports any disagreement
    and the built-ins are pinned by a test.  Every built-in declares one,
    and a second test reads each built-in's widget back (the choices in
    its combo boxes, the bounds and units of its spin boxes) and holds the
    declaration to it.  ``python tools/draft_improcess_param_specs.py
    my.plugin-id`` drafts the declaration for your own plugin from its
    widget the same way; ``examples/improcess_plugins/gaussian_blur.py``
    shows the result.

``output_spec()`` (optional)
    One port ``out`` unless you say otherwise: named ports when ``apply``
    returns a ``ProcessorOutput`` with ``keys``, a pattern when the ports
    depend on the data.  The full signature is ``output_spec(params,
    input_specs=None)``, where ``input_specs`` are the inputs' kinds in input
    order (``None`` when not known); an override written as
    ``output_spec(params)`` keeps working, because the framework leaves the
    argument out for it.  Return the spec with ``kind=self.output_kind``.

``output_kind`` (optional, recommended)
    The kind of result ``apply`` returns: ``"image"``, ``"labels"``,
    ``"table"``, ``"curve"``, ``"localization"``, ``"rgb"`` or
    ``"composite"``; ``"any"`` when it depends on the run.  The workflow
    editor colours a port by it, and a workflow is refused before it runs
    when a declared kind meets a step that does not accept it.  Without it the
    kind is ``"unknown"`` and nothing is checked against it.  Every built-in
    declares one, and a test holds each declaration to what ``apply``
    returns.  Reconstructors declare ``output_kind`` too.

``deterministic`` (optional)
    ``True`` by default: the same inputs and parameters give the same
    result.  Set it to ``False`` when a run may differ from the last one (the
    Python step does), so a cache of results never mixes outputs of two runs.

``params_version`` / ``migrate_params`` / ``encode_params`` / ``decode_params`` (optional)
    Only when the parameter schema changes over time, or parameters carry
    objects rather than JSON scalars.

``prepare_params(data_obj, params)`` (reconstructors, optional)
    Complete parameters from the file before a headless run, as the GUI does
    behind the user's back.

Beyond parameters, the checklist an author should walk through:

* **Inputs**: ``min_inputs``/``max_inputs`` and ``check_inputs`` for a
  processor that consumes several results (see the next section).
* **ROIs are opt-in**: ``accepts_roi = True`` (and ``roi_modes``) lets the
  region chooser restrict a run (:ref:`improcess-region`);
  ``preserves_grid = True`` says the output is
  pixel-aligned with its input, which is what lets ROIs and imported napari
  layers share its coordinate space.
* **Preview is opt-in**: ``supports_preview = True`` (together with
  ``preserves_grid = True``) gives the processor's panel the **Preview** /
  **Clear** / *Live* row (:ref:`improcess-processor-preview`).  ``apply`` is
  then also called with a 2-D result holding just the plane on screen (its
  ``axis_labels`` are the plane's, usually ``["Y", "X"]``, with the scales
  and unit of the input), on a worker thread, on a fresh instance of the
  class, with a copy of the parameters; the first result it returns is
  drawn over the image, and nothing is recorded.  Opt in only when one plane
  gives the numbers a full run gives for that plane (the processor works
  plane by plane, not over the stack) and is quick to compute.
* **Custom result types**: never override ``save()`` — that is the protocol
  itself, and overriding it skips staging, the provenance companion and the
  receipt.  Set ``kind``, ``supported_formats``, and implement ``plan_save``
  (name every file, companions included) and ``write_files`` (write them
  into the staging paths given, embedding the document where the container
  allows).  The photophysics example does this for a CSV curve with a
  ``.provenance.json`` companion.  napari conversion is automatic only for
  the known layerable kinds (``image``, ``composite``, ``rgb``, ``labels``,
  ``localization``); a new kind needs its own adapter.
* **Registration**: built-ins go in the class maps above; drop-ins
  (processors and reconstructors) are discovered from the plugins folder.

Two optional class attributes refine the UX without any extra method:

* ``is_pass_through = True`` opts the plugin into the auto-render path
  (see *Pass-through reconstructors* above).  Use only when
  ``process()`` performs no real signal processing — otherwise every
  dataset load would silently trigger your compute step.
* ``default_save_subdir = "deskew"`` (or another short folder name) is
  declared by ``Reconstructor`` and overridden by a few built-ins, but see
  the note below before relying on it.

.. admonition:: Documentation TODO — ``default_save_subdir`` is unused
   :class: danger

   Nothing reads ``default_save_subdir``.  It is declared on
   ``Reconstructor`` (default ``"rec"``) and overridden by ``beadrec``,
   ``smlm-localizer`` (``smlm``) and ``tiling-mosaic`` (``mosaic``), and
   contract tests pin those values — but no controller consults it.  The
   directory watcher writes to ``<watched folder>_recon/`` regardless of
   which reconstructor ran.

   Either the save path should honour it again or the attribute and its
   tests should go.  Until then, setting it in a new plugin has no effect.

A ``Processor`` follows the same pattern but its ``apply(result, params)``
takes a ``ProcessingResult`` and returns a new one — see
``imswitch.improcess.processors.drift_correct`` as a reference.
Declare the semantic result kinds your processor handles with the ``kinds``
class attribute (default ``("image",)``), and keep ``applies_to()`` about
shapes and axis labels — UI compatibility is decided by ``accepts()``, which
checks both.  Likewise, if your result subclass is not a calibrated intensity
image, set its ``kind`` class attribute (``labels``, ``table``, ``curve``,
``localization``, ``rgb`` or ``composite``) so image processors are not
offered on it.

To publish plots in the graph panel, implement ``plot_payloads()`` on the
returned ``ProcessingResult`` and return ``PlotPayload`` objects from
``imswitch.improcess.model``.

.. _improcess-input-contract:

The input contract: what one call consumes
------------------------------------------

Every reconstructor states how it takes its input, and **every reconstructor
is treated the same way** on that basis -- in the GUI, a workflow, a map, a
replay.  Two class attributes say it; ``test_reconstructor_contract`` runs
over the whole registry, so a reconstructor added later is held to the same
rules without a test of its own.

``core_dims_in`` (required for new reconstructors)
    What one call of ``process`` consumes, as one of:

    * **a tuple of axes** -- the trailing axes of the input, in order.  An
      entry is a label (``"Y"``), alternatives (``"Z|Frame|Plane"``: the
      plane axis has several names) or ``"*"`` (any axis).  Given an input
      with *more* axes than these, ``process`` is called once per index of
      the extra leading axes -- T, C, a position -- and the outputs are
      stacked with those axes in front: **auto-indexing**.  An input of
      exactly this rank is passed as it is.
    * ``WHOLE_INPUT`` (from ``imswitch.improcess.model.core_dims``) -- one
      call with the whole input, never looped.  For a plugin whose leading
      axes are not independent repeats (BeadRec folds scan axes into a frame
      list), or whose output cannot be stacked (the SMLM localizer makes one
      table), or that reads a file.
    * ``None`` -- not declared.  Only third-party plugins written before
      this contract should still have it; they are treated as
      ``WHOLE_INPUT`` and keep working.

``reads_recording_file`` (default ``False``)
    ``True`` when ``process`` needs the recording *file* itself -- a path,
    sibling files, a manifest, a measurement-run file -- rather than the
    pixels (``data``, ``data_handle``), ``axis_labels`` and ``attrs``.  Such
    a reconstructor takes only a source.  Handed a result, it is refused
    with one message, in the same words everywhere: ``check_input`` before a
    run, workflow validation (a map's ``$item`` included), the editor's
    cables and its quick-add list.  Leave it ``False`` and the plugin takes a
    recording and any image result alike.

The built-ins:

.. list-table::
   :header-rows: 1
   :widths: 26 30 44

   * - Reconstructor
     - ``core_dims_in``
     - Takes a result of another step?
   * - ``snouty``
     - ``(Z|Frame|Plane, Y, X)``
     - yes; loops over T, C, …
   * - ``snouty-projections``
     - ``(Z|Frame|Plane, Y, X)``
     - yes; loops over T, C, …
   * - ``monalisa``
     - ``(*, Y, X)``
     - yes; loops over T, C, …
   * - ``beadrec``
     - ``WHOLE_INPUT``
     - yes; never loops
   * - ``view-only``
     - ``WHOLE_INPUT``
     - yes; never loops
   * - ``smlm-localizer``
     - ``WHOLE_INPUT``
     - yes; never loops
   * - ``tiling-mosaic``
     - ``WHOLE_INPUT``
     - no -- reads its file
   * - ``time-lapse``
     - ``WHOLE_INPUT``
     - no -- reads its file
   * - ``polarisation-map``
     - ``WHOLE_INPUT``
     - no -- reads its file
   * - ``trajectory-regrid``
     - ``WHOLE_INPUT``
     - no -- reads its file
   * - ``widefield-starss``
     - ``WHOLE_INPUT``
     - no -- reads its file

Rules that hold for all of them:

* **Only declared axes are looped.**  A raw file that names no axes gets
  labels from its rank alone (``T, Z, C, Y, X`` from the right); such a guess
  never decides which axis is time and which a scan axis, so that input is
  handed over whole, exactly as before auto-indexing existed.  Results, and
  files that name their axes (an ``axes`` attribute, OME metadata), are
  looped.
* **The axes a plugin needs must be last.**  Otherwise the input is refused
  before any pixel is processed, with the axes it has and the ones it
  needs; reorder or relabel them in a Python step.
* ``_iterate: false`` in a step's parameters hands the plugin the whole
  stack instead (recorded as ``iterate: false``, replayed the same way).
* **Parameters are prepared once.**  ``prepare_params`` sees the whole
  input; every index runs with the same parameters, and those are the ones
  recorded.  (A ``map`` prepares them per index -- see
  :doc:`improcess-workflows`.)
* **One run path.**  Every reconstruction, looped or not, goes through
  ``run_reconstruction`` (``imswitch.improcess.reconstructors.run``), which
  checks the input, loops, and records one provenance node.  Nothing in the
  source calls ``process`` around it; a test fails if something does.

Optional, for what the declaration cannot say:

``check_input(data_obj, params) -> list[str]``
    Every reason the input cannot be reconstructed, as messages, before any
    pixel is processed.  The default checks ``core_dims_in``,
    ``required_attrs`` and ``reads_recording_file``; extend it with
    ``super().check_input(...) + [...]``.  SNOUTY adds that ``n_timepoints``
    must be 1 when the runner already loops over time.
``required_attrs``
    Attribute keys the input must carry unless a parameter of that name
    gives the value.
``params_from_attrs(self, data_obj, params, keys)`` (``reconstructors.base``)
    For ``prepare_params``: fills each of ``keys`` from the input's
    attributes when the user did not write it (MoNaLISA and the lattice
    reconstructor take ``pixel_size_nm`` from a deskewed input this way). The
    workflow runner hands ``prepare_params`` an ``ExplicitParams`` (a ``dict``
    that also carries ``.explicit``, the keys the step wrote, including
    controls and ``--set``): a written key always wins, even when it equals
    the default. Without that information (a plain ``dict``, or a call that copied
    the params first) the rule is the older one: a value equal to the
    default counts as left out. The GUI never calls ``prepare_params``: its
    parameter panel returns every value and the value on screen is used, so a
    panel that has a parameter its input determines should show it itself in
    ``load_from_attrs(attrs, data_obj)`` (shared lookup:
    ``reconstructors.input_metadata.pixel_size_from_attrs``): follow each
    selected input until the user types a value, keep the typed value, and say
    which of the two is shown (``reconstructors.follow_input.FollowsInput`` holds
    that state and the hint text). The MoNaLISA panels do this for the pixel
    size, the SNOUTY panel for ``c_px``, ``dy``, ``cycles`` and
    ``planes_in_cycle``, the SMLM panel shows its resolved pixel size, and
    each plugin's ``prepare_params`` uses the same lookup
    (``params_from_attrs(..., lookup=...)``), so a panel and a headless run agree. The ``prepare_params(data_obj, params)``
    signature is unchanged.
``stack_results(results, match, *, loop_scales=None)``
    Builds the stacked result of a loop.  The default makes a generic image
    (or labels) result; override it to keep your own result class (SNOUTY
    returns a 4D ``SnoutyResult``).  Keep only attributes every index agrees
    on (``iteration.common_attrs``) -- one that differs describes one index,
    not the stack.
``core_dims_out``
    The axes one call produces, for documentation; the stacked result takes
    its axes from what the calls returned.

A minimal looping reconstructor::

    from imswitch.improcess.reconstructors.base import Reconstructor

    class MyDeconvolution(Reconstructor):
        name = "My deconvolution"
        id = "my-deconv"
        core_dims_in = ("Z", "Y", "X")        # one volume per call
        core_dims_out = ("Z", "Y", "X")
        ...

        def process(self, data_obj, params, context=None):
            volume = data_obj.data              # always (Z, Y, X) here
            ...

Handed ``(T, Z, Y, X)``, it is called once per timepoint and the result is
``(T, Z, Y, X)``; the provenance has one node with ``iterated_over: {T: n}``.

Processors may declare ``core_dims_in``/``core_dims_out`` the same way and
are auto-indexed by the same code (``processors/run.run_batch``); for them
it stays optional, since most processors already work on any rank.

.. _improcess-series:

Series: a timelapse stored one source per timepoint
---------------------------------------------------

Auto-indexing loops an array that has a ``T`` axis in front of the plugin's
core dims. A timelapse is often stored the other way: **one source per
timepoint**. Three layouts exist today, and all of them are *series*:

``recording-lapse``, one file per timepoint
    The Recording controller's camera or scan lapse: ``<name>_time07_Camera.h5``,
    ``<name>_scan0007_APD.zarr``. Each file says which lapse it is part of
    (``recording:lapse_index``, ``recording:num_timepoints``).
``recording-lapse``, one group per timepoint
    A scan lapse in one file: ``scan0/Camera``, ``scan1/Camera``...
``tiling-timelapse``
    The Timelapse panel's tiling kind: ``timelapse_<date>/timelapse.json`` and
    one tiling folder ``t0/ t1/ ...`` per timepoint (see :doc:`tiling`).

(A timelapse in one array with a ``T`` axis is not a series: it is auto-indexed.)

``imswitch.improcess.model.series.discover_series(source)`` -- Qt-free, for a
path or an opened ``DataObj`` -- answers whether a source is one timepoint of a
series and returns the members in order with their state (``complete``,
``incomplete``, ``missing``), their time stamps (recorded start, else planned)
and which one was opened; ``None`` for anything else. It reads the lapse
attributes and directory listings the Time lapse reconstructor already reads
(``model/lapse_source``) and the small tiling manifests; the Time lapse
reconstructor and this layer share that one implementation. A result, a plain
recording and a plain tiling are never series.

**Every reconstructor takes it, by default.** For a source in a series the
reconstruction panel shows a *Timepoints* box under the plugin's own
parameters, and a workflow step takes the same options as reserved parameters
(like ``_iterate``; they are *not* in ``default_params()``, so a plugin that
has never heard of series keeps passing the parameter-contract tests, and
``param_keys()`` lets a step set them):

``_series``
    ``auto`` (default), ``this``, ``all`` or ``range``. ``auto`` is the
    reconstructor's ``series_default`` -- ``this`` for every built-in except the
    tiling mosaic, which says ``all`` -- or ``all`` when the series itself (its
    manifest) was opened. So nothing changes for an existing step or file
    unless it asks.
``_series_first`` / ``_series_last`` / ``_series_step``
    The range, numbered as the acquisition numbered the timepoints (``last``
    inclusive, empty for the last one).
``_series_missing``
    ``skip`` (default), ``zeros`` or ``nan``: what a missing or incomplete
    timepoint becomes. It is reported either way; filling keeps ``T`` regular
    so plane *n* stays timepoint *n*.
``_series_shapes``
    ``refuse`` (default), ``pad_origin`` or ``pad_center``: what to do when the
    per-timepoint outputs differ in size.

The default run opens each member as a source, runs the plugin's ordinary
single-source path on it (``check_input``, auto-indexing over *its own*
leading axes, ``process``), and stacks the outputs with a leading ``T`` axis
(the same stacking auto-indexing uses; a member output that has its own ``T``
makes the series axis ``T_loop``). The ``T`` scale is the typical step between
recorded start times in seconds and every plane's real time is in
``result.metadata["series"]["times_s"]`` (written as ``DeltaT`` in OME-TIFF and
``t_seconds`` in HDF5/Zarr); ``t_regular`` says whether the steps agree to 5 %.
Different sizes are **never cropped**. The default is *refuse*, with every size
and the timepoints that have it named: padding invents where a smaller image
sits on a larger canvas (its origin, its centre?), which is a choice about the
data, so it is the user's, not a silent default. A reconstructor that can place
every timepoint on one canvas itself -- the tiling mosaic -- does not need it.
The memory for the stacked output is checked after the first timepoint.
Progress reads ``T=3/12`` and Cancel is asked before each timepoint; a
cancelled run leaves nothing. The provenance is **one node** with a ``series``
record -- the series manifest and its fingerprint, every member used with its
path, state, time and fingerprint, what was left out and why, and the request
as the explicit parameters above -- and a replay asks for the same members.

**Composition.** A series is the outermost loop and exists only across
*sources*. Each member goes through the single-source path, so a member whose
recording is ``(T, Z, Y, X)`` is auto-indexed over its own ``T`` and nothing is
looped twice. A *result* (the input of a chained step, the item a ``map``
binds) is never a series -- there is no file to find siblings of -- so a
``map`` body does not expand one, and a ``map`` over the ``T`` axis of a
series result iterates it like any other array.

**Declaring it.** Three class attributes on a ``Reconstructor``:

``series_policy = "default"``
    The base class does it (above). Nothing to write.
``series_policy = "own"``
    The reconstructor handles the whole series itself: implement
    ``process_series(selection, data_obj, params, context=None, *, progress=None,
    cancel=None)``, which gets the members to process (a ``SeriesSelection``),
    and return one result; the runner records the provenance node. The tiling
    mosaic does, to give every timepoint one layout and one canvas.
``series_policy = "none"``
    A series is not meaningful (the plugin already takes a whole lapse, or
    its results cannot be stacked): the series options are ignored, are not
    offered, and the plugin behaves exactly as before. The Time lapse, MoNaLISA
    (all three) and SMLM localizer reconstructors do; MoNaLISA's several
    recordings of one lapse are still combined by *Consolidate*.
``series_default = "this"`` or ``"all"``
    What ``_series: auto`` means for a source that is one timepoint of a series.

.. _improcess-provenance-loops:

Loops and maps in the provenance
--------------------------------

A looped step is **one node**, never one per index:

``iterated_over: {"T": 120}``
    On a reconstruct or process node that was auto-indexed: the loop axes and
    their lengths.  Replay does not copy it; it loops again from the data's
    axes, and in replay mode the source fingerprint (shape included) is
    checked first, so the same loop is found.
``iterate: false``
    The step was asked for the whole stack (``_iterate: false``); replay asks
    the same.
A reconstruct node whose input is a result
    Its input reference points at that result's output node, and the
    result's whole graph is carried along: the chain from the recording
    through every step is unbroken (the bridge is
    ``model/result_source.data_obj_from_result``).
``op: map``
    One node for a whole map: ``body`` (the steps as written, ``$item``
    included), ``body_steps`` (each body step's own node as it would be
    recorded standalone -- plugin, plugin version, parameter version, its
    parameters encoded by the plugin's own codec, ``replayable``),
    ``iterated_over``, ``broadcast`` (where the body's reads of outer steps
    sit in the node's inputs), and ``body_params_by_index`` when a body step's
    parameters differed between indices.  If any body step is not
    replayable, the map is not either, with that step's reason.
``op: fold``
    The same record for a fold (:ref:`workflows-fold`), with two outputs,
    ``out`` and ``carry``, and ``carry: {init, next}`` as written; an
    ``init`` read from an earlier step is also the node's last input, at
    ``carry.init_input``.  Replay rebuilds the fold and reproduces it bit for
    bit.

A stacked result is named after its input (not the first slice's
``[T=1/n]``), and keeps only the attributes every index agrees on.
``test_provenance_chaining_integrity`` checks all of this end to end,
including that the graph read back from an OME-TIFF or HDF5 file equals the
one in memory and that a replay reproduces the pixels bit for bit.

Drop-in analysis plugins
========================

Adding a plugin by editing the ImProcess source tree is fine for built-ins,
but ImProcess also supports **Picasso-style drop-in plugins**: a single ``.py``
file dropped into a user folder is discovered at startup and becomes a fully
integrated plugin with no packaging and no UI code.  A ``Processor`` in the
file becomes an analysis tool — parameter panel, result-kind gating and
results-table / graph integration; a ``Reconstructor`` appears in the
reconstructor picker of the Parameters dock, with its parameter widget,
multidata runs and workflows behind it (and the Directory watcher, if it
is a ``StreamingReconstructor``).

This is deliberately separate from the *device* plugin system
(:doc:`devices/plugins`), which uses pip-installed packages and entry points for
hardware.  Analysis processors are the low-friction case and get a low-friction
path.

Using a plugin
--------------

#. In any ImProcess window, choose **Plugins → Add plugin file...** and pick
   the ``.py`` file: it is copied into the plugins folder and the plugins are
   reloaded in one step.  Or choose **Plugins → Open plugins folder...** and
   drop the file in yourself.  The folder is ``improcess_plugins`` in the
   ``ImSwitchConfig`` folder — ``~/ImSwitchConfig/improcess_plugins/`` on
   macOS and Linux, ``Documents\ImSwitchConfig\improcess_plugins`` on
   Windows — and is created on first use with an inert
   ``_example_plugin.py`` template (underscore-prefixed files are ignored by
   discovery).  Ready-to-copy examples live in
   ``examples/improcess_plugins/`` (``invert.py``, ``gaussian_blur.py``, the
   photophysics analysis ``photophysics_suite.py``, the reconstructor
   ``frame_average.py``, and ``lisai_restore.py``, see
   `LISAI restoration`_).
#. If you copied the file by hand, choose **Plugins → Reload plugins** (or
   restart ImProcess).
#. A processor appears under the Plugins toolbar's **Plugins ▾** button, in
   the submenu of its ``category``; open it, select a compatible result and
   run it.  A reconstructor appears in
   the reconstructor picker at the top of the Parameters dock; pick it and use
   *Reconstruct current* (or the multidata actions) as with any built-in.

Reloading re-scans the folder, so newly added or removed plugins take effect
immediately.  An edited processor's new code is used the next time its panel
is opened (an already-open panel keeps the version it was built with until it
is closed and reopened).  An edited reconstructor takes effect at once: if it
is the active one it is swapped in and its parameter widget rebuilt; a plugin
whose file did not change keeps its instance and its widget state; a removed
active reconstructor hands over to the first registered one.  While a
reconstruction is running the reconstructors are left untouched and the
status bar says so — reload again when it has finished — so a running job
never straddles two versions of one plugin.

LISAI restoration
-----------------

``examples/improcess_plugins/lisai_restore.py`` runs a trained
`LISAI <https://github.com/GuillaumeMinet/LISAI-resolft>`_ model (denoising
and sub-sampled-image restoration for RESOLFT / MoNaLISA) on the selected
result.  It is also listed in **Plugins → Browse online plugins...**.  It
needs LISAI installed in the same Python environment as ImSwitch2 (with
``torch``, ``torchvision`` and, for the HDN denoising models,
``scikit-learn``), LISAI's one-time setup done from a terminal (any ``lisai`` command
asks for a data root and writes ``configs/local_config.yml``; the plugin
refuses to run until that file exists rather than trigger the prompt inside
ImProcess), and at least one promoted model (``lisai models download <name>
--install``).  The panel lists the installed promoted models; an
up-sampling model's output gets correspondingly smaller pixel scales.  A
multi-frame model predicts each frame from its neighbours, so the first and
last frames of a time series are dropped unless *Pad edge frames* is ticked.

Installing from the online store
--------------------------------

**Plugins → Browse online plugins...** opens a store that lists
plugins from the ImProcess plugin registry, the public
`Improcess-plugins <https://github.com/Imswitch2/Improcess-plugins>`_
repository (its ``index.json``).  Each entry can be
installed, updated (when the registry offers a newer version) or uninstalled;
installing downloads the plugin's ``.py`` into the plugins folder and records
the version in a hidden ``.installed.json`` sidecar.  A one-time confirmation
precedes the first install, because installed plugins run arbitrary Python at
ImProcess startup — install only plugins you trust.  Plugins that require a
newer ImProcess than you are running are shown but not installable.  The store
re-scans the folder after any change, so an installed plugin is available
immediately.

Writing a plugin
----------------

A plugin file defines an ordinary ``Processor`` subclass:

.. code-block:: python

    import numpy as np

    from imswitch.improcess.processors.base import Processor
    from imswitch.improcess.model.array_result import ArrayProcessingResult


    class InvertProcessor(Processor):
        name = "Invert"
        id = "example.invert"        # unique, dotted, user-namespaced
        category = "User"
        kinds = ("image",)           # result kinds this accepts

        @classmethod
        def default_params(cls):
            return {}                # what a fresh widget hands apply(); see below

        @property
        def applies_to(self):
            return lambda result: getattr(result.data, "ndim", 0) >= 2

        def make_param_widget(self, parent):
            from qtpy import QtWidgets

            widget = QtWidgets.QWidget(parent)
            widget.get_values = lambda: {}       # -> params passed to apply()
            return widget

        def apply(self, result, params):
            data = np.asarray(result.data)       # may be a lazy view over the file
            return ArrayProcessingResult(
                name=f"{result.name} (inverted)",
                data=data.max() - data,
                axis_labels=list(result.axis_labels),
            )

The contract is the same as a built-in processor: a unique dotted ``id``,
``kinds`` (one or more of ``image``, ``labels``, ``table``, ``curve``,
``localization``, ``rgb``, ``composite``), an ``applies_to`` shape/axis gate,
``make_param_widget`` returning a widget with ``get_values() -> dict``, a
pure ``apply(result, params)`` returning a new ``ProcessingResult``, and
``default_params()`` declaring the parameters (see
:ref:`improcess-headless-contract`).  Built-in ids always win a collision,
so a stray file cannot shadow a core processor.

A drop-in reconstructor is the same file shape around a ``Reconstructor``
subclass, with the contract of *Writing a new plugin* above: ``name``, ``id``,
``file_extensions``, ``default_params()``, ``make_param_widget``,
``make_metadata_dialog`` (``None`` when there is no acquisition metadata to
ask for) and ``process(data_obj, params, context=None)`` turning the raw
``DataObj`` into a result.  ``examples/improcess_plugins/frame_average.py``
is a complete one, with a parameter.  One file may define both kinds.

Processors that consume several results
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``Processor`` declares how many results one run consumes:

.. code-block:: python

    class BlendProcessor(Processor):
        min_inputs = 2
        max_inputs = None            # None = unbounded; the default is 1..1

        def check_inputs(self, results):
            """(ok, reason) — the reason is shown to the user."""
            ok, reason = super().check_inputs(results)   # count + accepts()
            if not ok:
                return ok, reason
            return combine_compatibility(results, mode="stack")

        def apply(self, result, params):
            inputs = params["results"]   # ordered, as picked in the UI
            ...

When ``max_inputs != 1`` the UI hands the ordered inputs to ``apply`` as
``params["results"]`` (with ``result`` being ``results[0]``), and the generic
processor panel shows the multi-result picker instead of a single input combo.
``check_inputs`` is what the picker calls to decide whether *Run* is enabled;
returning a reason is how the panel explains a refusal, so return one instead
of a bare ``False``.  Keep the check metadata-only — it runs on every
selection change, and materializing a lazily-backed result would read it from
disk.

Single-input processors need no opt-in to run over several reconstructions:
because ``apply`` is a pure function of one result, the panel's *Apply to*
scope simply calls it once per result.

.. warning::

   Drop-in plugins run arbitrary Python at ImProcess startup.  Only add files
   from sources you trust.  Loading is tolerant — a broken plugin is logged and
   skipped, never blocking startup — but a malicious plugin has full access to
   your machine, exactly as any Python you run.

See also
========

* :doc:`improcess-napari-plugins` — sending results to installed napari
  plugins (dock widgets and readers), and taking layers back
* :doc:`improcess-fiji` — sending results to Fiji and importing its images
* :doc:`improcess-workflows` — reconstructing and processing without the
  GUI: batch workflows, ports, saves, binding, replay
* :doc:`imcontrol` — the ImControl module (hardware control)
* :doc:`modules` — list of ImSwitch2 modules
