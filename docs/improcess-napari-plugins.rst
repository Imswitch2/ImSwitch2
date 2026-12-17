***********************************************
ImProcess results in napari plugins (endpoints)
***********************************************

ImProcess's viewer *is* a napari viewer, embedded in the ImProcess window.
That makes any installed napari plugin a possible **endpoint** for a result:
a reconstruction, a filtered stack, a label mask or a localization table can
be handed to the plugin and the plugin does what it does. This page says
exactly what is supported, how a result is handed over, how (and whether)
something comes back, and how to add an adapter for a plugin of your own.

The direction is deliberate. **ImProcess → plugin is the street.** ImProcess
provides layers or a file; it never drives the plugin, never reads its
widgets, and takes a layer back only when you explicitly ask for it.

Scope: what "any installed plugin" means here
=============================================

napari plugins declare *contributions*. Two kinds are endpoints; the rest are
not, and no amount of adapter code makes them one.

.. list-table::
   :header-rows: 1
   :widths: 28 18 54

   * - npe2 contribution
     - Lane
     - Support
   * - ``widgets`` (dock widget, magicgui)
     - ``dock``
     - Yes. Discovered on the installed plugins and offered as **unverified**;
       an adapter that declares the result kinds makes it **verified**.
   * - ``readers``
     - ``reader`` / ``detached``
     - Only through a **verified adapter** naming which of ImProcess's export
       formats the reader understands. A filename pattern match is not proof
       that a reader understands a file.
   * - ``writers``
     - export format
     - Offered as extra formats when saving a session's layers.
   * - commands without a widget, sample data, themes, menu entries
     - —
     - Not endpoints. Plugins built on ``napari-tools-menu`` (for example
       ``napari-skimage-regionprops``) register their entries in napari's own
       *Tools* menu at import time; they may still appear there in the
       embedded viewer, but ImProcess does not manage them.

Opening a dock widget hands the plugin ImProcess's layers. It does not run
anything: you operate the plugin as you would in napari.

Sending a result
================

**Plugins → napari plugins → Send current result to → …** lists the endpoints
that accept the *current* result. The list depends on the result's kind and
on what is installed; an endpoint whose plugin is missing is shown disabled
with the ``pip install`` hint.

What the plugin receives, by result kind:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Result kind
     - napari layers
   * - image, composite, rgb
     - Image layer(s): the result's display layers when it has them,
       otherwise the primary array. Scale, units (``micrometer`` /
       ``nanometer``), contrast limits and a portable colormap come along.
       Layer metadata carries the result uid, the axis labels and the
       provenance graph.
   * - labels
     - One Labels layer (integer values).
   * - localization
     - One **Points** layer built from the localization *table*, not from
       the histogram preview. Coordinates are in pixel-index units of the
       source grid (``nm / pixel_size_nm``) and the layer ``scale`` restores
       nanometres, so the points land on the same world coordinates as an
       image of the same field. Axis order is napari's: ``(y, x)`` in 2D,
       ``(z, y, x)`` in 3D, where ``z`` is divided by ``z_step_nm``. When a 3D
       table has no axial step the lateral pixel size is used and the layer
       metadata carries ``z_scale_assumed: true``. Every other table column
       (frame, photons, sigma, uncertainties) becomes a point property. The
       preview histogram is added as a context layer only when the endpoint
       asks for it (``includePreview``), translated to the table's minimum coordinate because
       that is where the preview was binned.
   * - tracks
     - One **Tracks** layer: the ``[track_id, t, (z), y, x]`` rows, the
       division/merge graph and the per-row properties. The layer ``scale``
       is ``[time_step or 1, *coordinate_scale]`` and the units follow
       ``time_unit`` and ``scale_unit``.
   * - table, curve
     - No layer form. These results reach no endpoint; save them to a file
       instead.

The three lanes
---------------

``dock``
   The layers are added to ImProcess's own viewer and the plugin's dock
   widget is opened in the same window. Nothing is written to disk.

``reader``
   The result is exported to a temporary file in the format the adapter
   names, then opened *in ImProcess's viewer* with ``viewer.open(path,
   plugin=<reader>)``. Export runs off the GUI thread; opening runs on it.
   ``napari-storm`` is the exception: its file is handed to its dock
   directly, which lists it as a dataset (worked example 2).

``detached``
   Same export, opened in a separate napari window. For plugins that insist
   on owning a top-level napari window.

Sessions
--------

Every send creates an **endpoint session** that owns what the send created:
the exact layer objects it added, the dock widget, the exported files and
their temporary directory, and the detached viewer if any. A session closes
when you close it from **Plugins → napari plugins → Endpoint sessions**,
when every layer it added has been removed from the viewer, when its
detached window is closed, or when ImProcess exits. Temporary files live
until then, so a reader that memory-maps its file keeps working. A failed
export or a reader error is reported in the status bar and the session is
cleaned up at once.

Taking a layer back
===================

**Plugins → napari plugins → Import layer from napari as result…** asks for
two things: *which layer* and *which result it was derived from*. Both are
your choice; ImProcess does not guess from which layers appeared when,
because a plugin can add anything and the session only knows what ImProcess
added. When a verified adapter declared an *output mapping* for the layer,
the dialog pre-selects the source and says what the plugin calls the layer.

.. list-table::
   :header-rows: 1
   :widths: 18 30 52

   * - napari layer
     - Becomes
     - Notes
   * - Image
     - image result
     - fresh coordinate space by default (see below)
   * - Labels
     - labels result
     - fresh coordinate space by default
   * - Points
     - table result (coordinates + properties)
     - **never** a localization result; convert explicitly with the
       *table → localizations* processor, which asks for the column mapping
   * - Shapes
     - ROIs in the ROI manager
     - rectangles, ellipses, polygons, paths, lines
   * - Tracks
     - tracks result
     - rows, graph and properties as napari holds them; the layer's scale
       becomes ``time_step`` (axis 0) and ``coordinate_scale``; the
       translation is folded into the rows like a Points layer's (a rotated,
       sheared or affine layer is refused); recorded as an
       ``external-import`` step with the digest of the rows. This is how the
       output of a tracker such as ultrack comes back
   * - Surface, Vectors
     - refused
     -

**Grid identity.** An imported image or mask gets its own coordinate space
unless the endpoint adapter declares ``preserves_grid`` for that output
*and* the layer's transform is the identity: same dimensionality and axis
order as the source, equal scale, zero translation, identity rotation and
affine, zero shear, and the same shape. ImProcess results store a scale and
nothing else, so any other transform cannot be represented and is not
claimed. Two arrays of the same shape are not the same grid, and the same
numbers in another unit are not either: a layer whose unit differs from
the source's gets a fresh grid even when the adapter vouches for it.

**Units.** napari carries a unit per axis; a result carries one unit for
all axes. Length units that differ between axes (micrometre Y, nanometre X)
are converted onto one unit, with the per-axis scales converted along, so
each scale keeps meaning what it meant. Axes whose units are not all
lengths and not all the same are refused; set one unit per layer in napari
first. A Points layer that is rotated, sheared or carries an affine is
refused whether or not it is also translated; each transform component is
checked on its own.

**Attribution.** A name pattern cannot say which plugin made a layer, and
neither can "it appeared after the session opened": an unrelated layer
added later would inherit the session's grid. A mapping is therefore
*pre-selected* in the import dialog only when napari's own record of where
the layer came from (``layer.source``) points at the session — the dock
widget the session opened produced it, or its parent layer is one the
session added — and exactly one open session's adapter claims it. Every
other mapping an open session could offer is listed under *Adapter mapping*
for you to choose explicitly; the default is none, a fresh coordinate space.
Changing the source result away from the mapping's session drops the
mapping rather than carrying it over, and a mapping whose session result
is no longer loaded is not offered at all.

**Lifetime of what a session shows.** A session's layers read the result's
data, which may be a lazy view over the file it came from. While a session
is open on a result (or on any result derived from it), the workflow
controller keeps that file handle open even after the result leaves the
reconstruction list; the handle is released as soon as no session and no
loaded result still needs it, which the endpoint controller announces
whenever a session opens or closes. A cancelled export keeps its lease
until its worker has reported back. At application shutdown the loaded
results no longer count (the list goes away with the window), but a
session's lease still does, and a lease that cannot be checked keeps
every handle open; a workflow that finishes after shutdown began is
discarded rather than published. Closing a session whose export is still writing
cancels it: the export finishes on its own, its files are discarded when
it reports back, and at shutdown ImProcess waits a bounded time for such
exports and keeps a reference to any that outlive the wait rather than
destroying a running thread.

**Points → localizations.** The ``table-to-localizations`` processor is the
explicit promotion: it asks which columns are ``x`` and ``y`` (optionally
``z``, ``frame``, ``photons``, ``sigma``), the coordinate unit and the pixel
size, and refuses a column it cannot find. Units are per axis: with
``unit: px`` the lateral columns are camera pixels (``pixel_size_nm`` each)
and a ``z`` column is in Z steps (``z_step_nm`` each, required); ``nm`` and
``um`` take every column as physical; ``table`` uses the table's own
per-axis ``coordinate_scale`` and ``scale_unit``, which is what an imported
Points layer carries. An imported Points layer has its translation folded
into the coordinates (``translate / scale``, so ``coordinates × scale`` is
again the world position); a rotated, sheared or affine-transformed Points
layer is refused, because a per-axis scale cannot represent it. Nothing
else turns a points table into emitters.

**Writers.** Plugins that contribute writers appear under **Plugins → napari
plugins → Endpoint sessions** as *Save layers of … with <writer>*; only that
session's layers are handed to the writer, never the whole viewer. A writer
is offered only when its npe2 layer-type constraints (``image``, ``image+``,
``image?``, ``image{2}``, ``image{1,3}`` …) accept exactly the session's
layers by type *and count*, and the writer command you picked is the one
dispatched, not the plugin's first compatible writer.

Every import records an ``external-import`` step (``tool: napari``) in the
result's provenance (files written earlier may carry the older name
``napari-import``), naming the plugin, the widget, the layer and the grid
decision, and with them what makes it checkable later: the plugin's
distribution and version, the npe2 command of the widget, napari's and npe2's
versions, the endpoint (and whether its adapter is verified), the session the
data were sent in, the digest of the imported data, and any translation,
rotation, shear or affine of the layer that the result cannot keep (it is also
in the result's metadata, ``layer_transform``). Such a step
is not replayable by definition. Exporting the workflow of a result that went
through one does not refuse any more: the step becomes an input called
``from_napari`` that you bind when running, what was sent to the plugin is
saved as ``..._for_napari``, and a message says what was left out (see
*Results with an interactive step* in :doc:`improcess-workflows`).

Reproducible results from a plugin's algorithm
==============================================

Working a plugin's dock widget by hand is exploration: ImProcess sees only the
layer you take back, so the step cannot be run again. When a plugin's
algorithm should give a result you can reproduce, ImSwitch runs it itself, as
a **processor**: parameters in the panel, a worker thread, progress and
Cancel, a provenance step that replays in a workflow. Such a processor
declares the packages it hands the work to (``tool_packages``); its step then
carries their versions (with Python's and any tool-specific extras such as a
solver) and the digests of its inputs and outputs, and a replay warns when the
software changed.

**Track cells (ultrack)** is the model (see *Cell tracking with ultrack* in
:doc:`improcess`): the complete configuration of the run with every default,
checked against what the plugin actually held; the solver named instead of
left to the plugin's choice; one thread and a time limit; a fresh database
for every run; the plugin in a child process so Cancel stops it. A wrapper for
another plugin should answer the same questions: which of its settings can
change the result without being shown, does it pick anything by itself
(solver, device, thread count, random seed), does it keep state between runs,
and can it be stopped.

Plugin functions as steps
=========================

Most plugin "widgets" are plain functions that napari wraps in a form. Those
need no napari window, so **napari plugin function** (``napari-function``,
Tools > Scripting) runs one of them as a step: you pick it from the installed
plugins, set its parameters in a form built from its signature, and the result
has a provenance step that replays like any processor's. Anything else stays in
the napari panel (*The three lanes*).

**What qualifies.** An npe2 widget contribution that is

- an ``autogenerate`` command whose callable is a function, or
- a ``magic_factory`` object (the function and its ``param_options`` are read
  from it),

and whose function takes one or more image or labels layers (a napari layer
object, or the array: ``napari.types.ImageData``, ``LabelsData``) and returns
an image, labels or points: as an array by its return annotation, a
``LayerDataTuple`` or a list of them, or a napari layer. Its other parameters
become form fields: ``int``, ``float``, ``bool``, ``str``, ``Literal``, an
``Enum`` (recorded by member name) or ``choices`` from ``param_options``, with
``min``, ``max`` and ``step`` where the plugin gives them. An ``int``
parameter whose default is a whole float (``ksize: int = 3.0``) is an int field, as
napari makes it, and a set of choices is listed sorted. A parameter of any
other type that has a default stays at it and is listed as *kept at its
default*. Layer parameters are bound to the selected results in order; one
annotated ``Optional[...] = None`` may be left out (the last ones only).

**What is refused, and why.** The panel lists every widget of every installed
plugin; the ones that cannot run as a step are greyed out with the reason
(*Check all* reads the installed plugins again and loads every one to grey them
out at once; choosing one loads only that plugin). The installed plugins are
read once per process, and every plugin import runs on a worker thread, never
the one that draws the panel; an import that takes longer than 30 s, or that
exits, is a refused entry with that reason and the panel stays usable.

- a ``QWidget`` or ``Container`` class, a ``FunctionGui`` instance, or a
  function that needs the ``napari.Viewer``: an interactive widget, use it from
  the napari panel;
- a parameter of another type without a default, a points, shapes or generic
  ``Layer`` input, a function with ``*args`` or ``**kwargs``, a function that does
  not say what it returns, or a return that is none of the above;
- a plugin whose module cannot be imported (the error is the reason), and a
  command that no installed plugin provides (the message names the plugin to
  install).

A plugin that fails to import never stops discovery: it is one refused entry.

**What is recorded.** The step's parameters are ``{"command": ..., "kwargs":
{...}}``: the npe2 command id and *every* exposed parameter with the value used,
defaults included, so a replay does not depend on what a later version of the
plugin defaults to. The parameters the form cannot show (the *kept at their
default* ones) are recorded too, as ``"fixed": {name: repr(default)}``, and a
replay is refused, naming the parameter, when the installed plugin's default
for one of them is not what was recorded (delete the ``fixed`` entry to accept
the new default). The environment adds, next to napari, npe2 and magicgui:

- ``napari_plugin.distribution``, ``napari_plugin.version``,
  ``napari_plugin.command`` and ``napari_plugin.python_name``, and
- ``napari_plugin.dep.<package>``: the installed versions of the packages the
  plugin requires (the scikit-image behind a skimage filter, for one), because
  the plugin's version alone does not fix what its function computes.

The digests of every output, and of every input that is in memory, are recorded as for any tool step (an input read from a file or a lazy array is noted as ``not digested (lazy)``, not read in full). A
replay warns, one line per thing, when the plugin or one of those packages is
another version.

**Grids.** An output sits on the first input's grid only when its shape, axes
and scale match and the plugin set no translate, rotation, shear or affine on
it; otherwise it gets a grid of its own and the step says why (the same rule as
when you take a layer back). A function that changes its input array in place
fails: it is given a read-only array, and the stored result is never touched.

**Replay and verify.** Replay a saved result from its provenance (or rerun it to check with
*Workflows > Methods and reproducibility of current result*) on a computer with the same plugin installed;
without it the step is refused and the message names the plugin to install. The
function runs on the worker thread with no viewer and no Qt widget; a plugin
function that opens a window of its own will not work as a step.

Adapters
========

An adapter is a ``NapariEndpoint`` (``imswitch.improcess.model.napari_endpoints``).
The built-in ones live in that module; yours go in the setup file or in a
drop-in plugin.

The config editor edits the ``napariEndpoints`` list on the **napari plugins** page
of its ImProcess dialog (:ref:`config-editor-improcess`) and, when you apply,
checks each entry the way ImProcess reads it.

.. code-block:: json

   "processing": {
       "napariEndpoints": [
           {
               "id": "napari-skimage:threshold",
               "label": "napari-skimage: Automated threshold",
               "lane": "dock",
               "plugin": "napari-skimage",
               "widget": "Automated Threshold",
               "kinds": ["image"],
               "outputMappings": [
                   {"pattern": "*", "layerType": "labels", "kind": "labels", "preservesGrid": true}
               ]
           },
           {
               "id": "napari-storm:reader",
               "label": "Open in napari-storm",
               "lane": "reader",
               "plugin": "napari-storm",
               "widget": "Napari STORM",
               "reader": "napari-storm",
               "export": "picasso-hdf5",
               "kinds": ["localization"]
           }
       ]
   }

The second entry is the built-in napari-storm adapter written out; it is
there without being listed, and listing it only changes its label.

Fields:

``id``, ``label``
   Menu identity. A config entry with a built-in id replaces the built-in
   (a line in the log says so). An id that no longer exists is not an error:
   ``napari-storm:dock`` is read as the built-in ``napari-storm:reader``,
   and so is any ``dock`` entry for ``napari-storm`` (see worked example 2),
   again with a line in the log.
``lane``
   ``dock``, ``reader`` or ``detached``.
``plugin``
   The npe2 manifest name (what ``npe2 list`` prints, usually the
   distribution name).
``widget``
   Dock lane: the widget's display name, or an ``fnmatch`` pattern such as
   ``"Gaussian*"`` resolved against the installed plugin.
``reader``, ``export``
   Reader lanes: the reader plugin, and the export format it understands.
   Formats: ``ome-tiff``, ``hdf5``, ``ome-zarr`` (image kinds), ``labels-tiff``,
   ``hdf5`` (labels), ``picasso-hdf5``, ``localizations-csv`` (localization).
``kinds``
   Result kinds the endpoint accepts. Required for verified endpoints.
``verified``
   Optional, default ``true``: a config entry is an adapter. ``false``
   lists a dock endpoint as unverified; reader lanes must stay verified.
``includePreview``
   Optional, default ``false``: for a localization result, also send the
   histogram preview as a context layer.
``description``
   Optional tooltip for the menu entry.
``outputMappings``
   Dock lane, optional: how layers the plugin creates map back
   (``pattern`` against the layer name, ``layerType``, ``kind``,
   ``preservesGrid``).

Worked example 1: a dock widget (``napari-skimage``)
------------------------------------------------------

``napari-skimage`` is a pure npe2 plugin from the napari organisation with
one dock widget per scikit-image operation. Install it into the ImSwitch2
environment::

   pip install napari-skimage

Open a reconstruction in ImProcess, then **Plugins → napari plugins → Send
current result to → napari-skimage: Automated threshold**. The result's
image layer is added to the viewer and the threshold widget opens beside
it; pick the layer in the widget and run it. The plugin adds a Labels layer.
**Import layer from napari as result…** pre-selects that layer (the built-in
adapter declares the mapping), and because a threshold is pixel-aligned with
its input and the layer transform is the identity, the imported labels
result inherits the reconstruction's grid, so ROIs drawn on one measure the
other correctly.

Three built-in adapters cover ``napari-skimage`` (Gaussian filter, Automated
Threshold, Label connected components); its other widgets are offered as
unverified.

Worked example 2: a file-based plugin (``napari-storm``)
----------------------------------------------------------

``napari-storm`` renders SMLM data in a dock of its own, with filters,
channels, scenes and image export. That dock keeps its **own dataset list**
and does not read the viewer's layers, so a Points layer beside it shows
nothing in it. There is therefore one built-in adapter,
**Open in napari-storm** (``napari-storm:reader``), and it loads the
localization result into the dock as a dataset. It is offered in **Send
current result to** and as the **Open in napari-storm** button of the SMLM
render panel (:ref:`improcess-napari-storm`); both do the same thing.

What happens:

1. napari-storm's dock is opened in ImProcess's viewer, or brought forward
   when it is already open.
2. The result is exported to a temporary directory as a Picasso HDF5
   (``locs``: ``frame``, ``x``/``y`` in camera pixels, ``z`` in nanometres
   for 3D data, ``photons``, ``sx``/``sy``, ``lpx``/``lpy``/``lpz``) with its
   YAML info file (``Width``, ``Height``, ``Frames``, ``Pixelsize``). The
   YAML is always written, with or without PyYAML, and carries the pixel
   size, so napari-storm asks nothing. ``Width`` and ``Height`` are the
   camera frame when the result knows it and otherwise the smallest frame
   that holds every localization.
3. The dock's own importer reads the file and lists the dataset, named after
   the result (``<result name>.hdf5``; characters a file name cannot hold
   become ``_``). A dataset already in the dock stays: the new one is added
   beside it. napari-storm cannot show 2D and 3D data together; when the
   dock holds only datasets ImProcess put there they are closed to make
   room, and when it holds data you loaded in napari-storm yourself the
   send is refused with that reason.

The endpoint session owns the dataset and the files, not the dock. Closing
the session (**Endpoint sessions**, or leaving ImProcess) unloads the
dataset from napari-storm and deletes the temporary files; unloading the
dataset inside napari-storm closes the session. The files stay until then
because napari-storm reads them again when a saved scene is reopened. A
napari-storm too old to unload a single dataset keeps it, and the status
bar says so. Sending a result that is already open brings the dock forward
instead of loading it twice; the dataset is a copy taken at the time of the
send, so close the session and send again after changing the result.

With ``napariStormViewer`` on, ImProcess already draws the selected
localization result as a point cloud on the same canvas. While a session
has the result open in napari-storm's dock that embedded cloud is hidden,
so the molecules are not drawn twice, and it comes back when the session
closes.

**In memory, when napari-storm can.** The file is the route napari-storm
3.1 to 3.3 offer. If the installed napari-storm's dock has an
``add_localizations`` method, ImProcess calls that instead with the
nanometre columns (``name``, ``x_nm``, ``y_nm``, ``z_nm``, ``frame``,
``photons``, ``lp_x_nm``, ``lp_y_nm``, ``lp_z_nm``, ``pixelsize_nm``,
``merge``; a column the result does not have is left out) and writes no
file; if the call fails, the file route is used. The status bar says which
route was taken.

A setup file written for an earlier version may name ``napari-storm:dock``
(the Points layer beside an empty dock) or define a ``dock`` entry for
``napari-storm``. Both are read as **Open in napari-storm**.

Adding an adapter for another plugin (recipe)
---------------------------------------------

This recipe is written so that it can be handed, together with this page,
to a coding agent.

1. **Identify the plugin's contributions.** ``npe2 list`` after
   ``pip install <plugin>``; or read its ``napari.yaml``. Note the manifest
   ``name`` and the ``display_name`` of each widget, and whether it has
   readers. A plugin with no widget and no reader is not an endpoint.
2. **Choose the lane.** Widget → ``dock``. Reader only → ``reader``; use
   ``detached`` only if the plugin fails inside an embedded viewer.
3. **Decide the kinds.** Which ImProcess result kinds make sense (image,
   composite, rgb, labels, localization, tracks). For a reader, pick the export
   format the reader actually parses; verify by opening an exported file in
   plain napari first.
4. **Declare output mappings** if the plugin creates layers worth taking
   back, and set ``preservesGrid`` only for operations that are pixel-aligned
   with their input (filters, thresholds, labelling), never for anything
   that crops, resamples or registers.
5. **Write the entry**: a ``napariEndpoints`` item in the setup file (the
   config editor's ImProcess dialog validates it when you apply), or a
   Python ``NapariEndpoint`` in a drop-in plugin (see
   ``examples/improcess_napari_endpoints/``).
6. **Test without the real plugin** using npe2's ``DynamicPlugin`` to
   register a fake widget or reader under the same manifest name, and the
   stubbed controller fixtures in
   ``imswitch/improcess/_test/test_napari_endpoint_controller.py``.
7. **Run the native smoke test once** on a workstation
   (``IMSWITCH_NATIVE_GUI_TESTS=1``) to see the dock in the embedded window.
8. **Document** the adapter in this page's list.

Built-in adapters
-----------------

.. list-table::
   :header-rows: 1
   :widths: 30 14 18 38

   * - id
     - Lane
     - Result kinds
     - What it does
   * - ``napari-storm:reader``
     - ``reader``
     - localization
     - **Open in napari-storm**: loads the result into napari-storm's dock
       as a dataset (worked example 2).
   * - ``napari-skimage:gaussian``, ``napari-skimage:threshold``,
       ``napari-skimage:label``
     - ``dock``
     - image
     - Gaussian filter, Automated Threshold, Label connected components
       (worked example 1).

``napari-storm:dock`` was removed in 0.4.1; a setup that names it gets
``napari-storm:reader``.

Troubleshooting
===============

The widget does not receive the viewer
   napari injects the viewer only into a *class* ``__init__`` whose
   parameter is named ``napari_viewer`` (or annotated ``napari.Viewer``), or
   into a magicgui factory. A bare function is instantiated with no
   arguments. This is the plugin's contract, not ImProcess's.

The plugin wants its own window
   Use the ``detached`` lane. ``napari.current_viewer()`` returns
   ImProcess's embedded viewer while no detached viewer exists.

Qt binding mismatch
   ImProcess runs on PyQt5. A plugin that pins PyQt6 or PySide6 cannot load
   in the same process; this is documented, not worked around.

Layers appear at the wrong scale
   The layers carry ``scale`` and ``units`` from the result. A plugin that
   ignores units and assumes pixels will display them at the numeric scale;
   check the plugin, not the result.

Installing plugins
   **Plugins → napari plugins → Install napari plugins…** opens napari's own
   plugin manager if ``napari-plugin-manager`` is installed; otherwise
   ``pip install <plugin>`` into the ImSwitch2 environment, then **Rescan
   installed napari plugins**.

Testing tiers
=============

Endpoint code is tested at three levels, and the names mean what they say:

* **GUI-independent unit tests**: layer conversion by kind (including the
  2D/3D/anisotropic/assumed-z localization transforms and the translated
  preview), endpoint discovery and gating, import rules, sessions.
* **Stubbed controller tests** (offscreen Qt, stub viewer): the viewer calls
  made by each lane, ownership, cleanup on every exit path, the menu. For
  napari-storm, stub docks with and without the in-memory import.
* **Real-package tests** (skipped without napari-storm): the exported file
  read back by napari-storm's own importer, and a real dock in an offscreen
  viewer in a child process.
* **Native smoke test** (``IMSWITCH_NATIVE_GUI_TESTS=1``): the only test that
  builds the embedded viewer and observes a plugin dock inside it. It is
  skipped everywhere else because the offscreen Qt platform has no OpenGL.
