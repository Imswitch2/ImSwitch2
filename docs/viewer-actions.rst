Right-click actions in the image viewers
========================================

The napari viewers of ImControl and ImProcess use the **right mouse button**
(the left button keeps its tools):

* **Right-click** opens a menu for that point.
* **Right-drag** draws a rectangle; on release the menu offers what applies to it.
* **Shift + right-drag** draws a line.

napari's own zoom on a right-drag is switched off in the 2D view for this; zoom
with the mouse wheel. The 3D view keeps napari's mouse controls.

In ImControl the menu offers, depending on what the setup has: *Move stage here*,
*Copy position*, *Set camera ROI to this rectangle*, *Reset camera ROI*, the scan
entries below (simple point scan), *Add smart-pipeline ROI*, *Line profile along
this line*, *Measure distance*, *Reset view*. An entry that cannot
work is greyed, and its tooltip says why (for example: the pixel size or the
stage orientation is not known). *Move stage here* refuses a target outside the
stage limits or more than 2000 µm away and moves only when you pick it from the
menu. In ImProcess the menu offers *Process with* (the processors that accept the
image under the pointer, the last used first; it opens the processor's panel and
never runs it), ROIs, crop, duplicate and line profile.

Scan entries (simple point scan)
--------------------------------

These work on the image of the panel's *reference detector* (the one its rectangle
is drawn on) while that image shows a scan.

* *Centre scan region here* (click): the acquisition region keeps its size and
  is centred on the clicked point. Refused, with the reason, if it would leave
  the scanners' reach.
* *Set scan region to this rectangle* (drag): as drawing the rectangle with the
  panel's *Draw in viewer*.
* *Zoom scan region to this rectangle* (drag): the region becomes the rectangle
  and keeps its number of pixels: the pixel size is the rectangle's longer side
  divided by the pixels the region's longer axis has now, on the panel's 1 nm
  grid, but never finer than the panel's Nyquist pixel (the message then says
  it was limited to Nyquist). Each axis takes the whole pixels that cover its
  side of the rectangle, so the region always contains the rectangle.
* *Acquire this rectangle* (drag): sets the region, then starts the acquisition,
  so lasers and scanners run on that menu choice. It is greyed ("stop the
  overview first") while a scan runs, and also if the rectangle reaches beyond
  the scanners instead of being cut there.
* The ``Overview (frozen)`` layer of the panel (the last overview, kept under the
  acquisition) counts as its detector's image for all of these.
* *Use <detector> as the scan reference* (click or drag): on a detector other
  than the reference, every scan entry above is refused and names the reference;
  this entry makes the clicked detector the reference.

Customize
---------

*Shortcuts > Configure* has a **Right-click actions** tab: hide entries, move them
up or down, and bind a gesture straight to one action ("Menu" shows the menu).
The result is ``viewer_actions.json`` in the ImSwitchConfig folder::

    {"hidden": ["measure.distance"],
     "order": ["camera.roiFromRect"],
     "direct": {"rect": "camera.roiFromRect"}}

Your own menu entries
---------------------

A Python file in ``ImSwitchConfig/viewer_actions/`` is one menu entry. The folder is
read again each time a menu opens, so an edit applies at once; a file with an error
is logged and skipped. The ``api`` argument is the one ImScripting scripts get
(``api.imcontrol...``), so an entry can do what a script can, and no more. A file
runs with your rights, like a script: only put files there that you wrote or read.

.. code-block:: python

    """Log where the click was and the stage position."""
    LABEL = "Log stage position here"      # the menu text (required)
    GESTURES = ["point"]                   # any of "point", "rect", "line"
    GROUP = "Mine"                         # menu section (default "Custom")
    MODULES = ["imcontrol"]                # optional: only in this module's viewer

    def enabled(context, api):             # optional: True, False or (False, "why")
        return True

    def run(context, api):
        row, col = context.center          # world coordinates of the viewer
        print(row, col, api.imcontrol.getPositionerPositions())

``context.points`` are the click or the two corners, ``context.layer`` the image
under the pointer and ``context.toData(point)`` converts a world point into pixels
of that layer. The id of the entry is ``user.<file name>`` (use it in
``viewer_actions.json``). ImProcess has no scripting API yet: its entries get an
empty ``api`` and work on ``context`` alone.
