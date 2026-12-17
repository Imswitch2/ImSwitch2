*****************************
ImProcess Session
*****************************

A **Session** ties a folder of recordings to a folder of results.  ImProcess
lists the recordings it finds (HDF5, Zarr and TIFF, a timelapse written as one
file per timepoint, and a tiling run as one dataset), remembers which ones you
marked, and saves what you derive from each one next to the others, so a
day's work on a microscope can be left and picked up again.  The Session
panel is one of the ImProcess panels (see :doc:`improcess`).

The Session does not load pixels by itself.  It records which acquisitions
exist on disk and which saved results belong to each; data is opened only when
you ask for it.

Starting a Session
==================

**Start session…** in the Session panel asks for:

* **Raw data**: the folder to list.
* **Results**: the folder where results are saved.  The Session keeps its
  state in ``session.improcess.json`` in this folder.
* **Auto-save new results** and the **Result format** (OME-TIFF, HDF5 or
  OME-Zarr).  A result that cannot be a TIFF (a localization table, points, a
  measurement) is saved as HDF5, or as Zarr when the Session saves Zarr; see
  :ref:`improcess-saving-non-images`.

If the results folder already holds a Session, the dialog says so (*Existing
Session found*, with its datasets, saved results and favorites) and offers
**Resume session**.  **On resume** chooses whether saved results are added to
the results list again: none, those of the favorite datasets, or all.  While a
folder is scanned a progress bar and **Cancel** show in the panel; the
Session that is open stays usable until the new one is ready.  **Rescan
folder** (in *Actions*) looks again.

The Session panel
=================

*Actions* holds **Follow active reconstruction** (selects the source dataset when the active
reconstruction changes), **Rescan folder**,
**Close session results**, **Clean up non-favorites…**, **Close Session…**,
**Empty Session trash…**, **Reveal raw folder** and **Reveal results
folder**; the cog next to it changes the Session's settings (**Apply**).

* The dataset list can be filtered by name, by acquisition type and by result
  status, ordered, and narrowed to **favorites** with the star above the list
  (an outline while every dataset shows, a filled amber star while only
  favorites do; when nothing matches, the list says why).
* **Reconstruct** takes the selected datasets next or puts them at the end of
  the queue; **+ Multi-data** adds them to Multi-data; **Auto-reconstruct**
  runs new datasets as they arrive, with **Pause** and **Skip current**.
  **Auto here** redirects the automatic reconstruction to the folder you are
  looking at.
* Select datasets and use **Favorite** to mark them.  Favorites and
  exclusions are kept in the Session file.  The Sorter can star datasets too
  (*Last category stars in the Session*).

Deleting is never immediate.  A deleted result moves to the *Session trash*
and **Clean up non-favorites…** offers *Results only* or *Raw data +
results*; favorites are never touched.  **Empty Session trash…** removes the
trash for good.

What can go wrong
=================

**A file that cannot be read** stays in the list as *Unreadable*, with the
reason in the row's tooltip.  It cannot be processed (by hand or by Auto) but
can still be favorited or excluded.  A file that is empty or was written in
the last few seconds is not flagged, because it may still be being written.

**A Session file that cannot be used is kept.** A ``session.improcess.json``
that cannot be read, is not valid JSON, or declares a schema that is missing
or newer than this version's, is renamed next to itself to
``session.improcess.json.<timestamp>.unreadable`` before a fresh one is
written, and the status line and the log name both files.  Nothing is written
over a file that cannot be renamed.

**Moving the raw folder detaches saved results (known limit).** A saved result
is matched to its dataset by the absolute path of its source, stored in the
result's provenance.  If you move the raw folder, or the raw folder and the
results together, or delete a raw file outside ImSwitch2, the saved results
are no longer found for that dataset and are not listed.  Keep the raw folder
where it was recorded until the Session is finished.  A fix that also matches
on the path relative to the Session, and shows such results as *source not
found*, is proposed but not built, because it changes the Session file
format.

Batches and workflows
=====================

The results of a batch over files carry the name of their input, for example
``w:p.out (a0.tif)``; a failed input of a batch is named on the status line
and in the log.  The automatic save name drops only a whole leading source
name.  See :doc:`improcess-workflows`.
