"""The camera rule of the napari viewers (ImControl live view, ImProcess viewer).

Qt-free: everything here works on a napari ``ViewerModel`` (or the embedded
viewer, which is one), so it is tested without a canvas.

The rule, in one place so both viewers follow it:

* **Entering 3D** (``dims.ndisplay`` 2 -> 3) puts the camera in a defined
  state: looking down z, with the in-plane orientation the 2D view has.
  napari itself keeps whatever angles an earlier 3D visit left behind.
* **While in 3D** the user's rotations are kept.
* **A programmatic reset** (a new frame size, a first frame, a new result)
  re-centres and zooms but keeps the angles in 3D (:meth:`Viewer3D.reset_view`);
  in 2D it is ``viewer.reset_view()`` as before. The user's own reset (napari's
  button, the right-click menu) is napari's and resets everything.
"""
from __future__ import annotations

from typing import Callable, Optional

#: How the camera looks down z: depth towards the viewer, which with napari's
#: default in-plane orientation (y down, x right) is the 2D image orientation.
DEPTH_TOWARDS = 'towards'


def _orientation_with_depth(camera, depth=DEPTH_TOWARDS):
    """``camera.orientation`` with the depth axis set and the in-plane
    (vertical, horizontal) entries kept; None when napari has no such property."""
    if not hasattr(camera, 'orientation'):
        return None
    current = tuple(camera.orientation)
    return (depth,) + current[1:]


def look_down_z(viewer) -> None:
    """The defined 3D camera: no rotation, looking down z, 2D in-plane orientation.

    ``camera.orientation`` is set explicitly (napari >= 0.5.4); on a napari
    without it the zero angles alone are the default view.
    """
    camera = viewer.camera
    orientation = _orientation_with_depth(camera)
    if orientation is not None:
        try:
            camera.orientation = orientation
        except (TypeError, ValueError):
            pass
    camera.angles = (0.0, 0.0, 0.0)


def reset_view_keeping_angles(viewer) -> None:
    """``viewer.reset_view()`` that leaves the 3D camera angles alone."""
    camera = viewer.camera
    try:
        viewer.reset_view(reset_camera_angle=False)
        return
    except TypeError:
        pass                    # a napari without the keyword
    angles = tuple(camera.angles)
    viewer.reset_view()
    camera.angles = angles


def is_3d(viewer) -> bool:
    try:
        return int(viewer.dims.ndisplay) == 3
    except (AttributeError, TypeError, ValueError):
        return False


class Viewer3D:
    """The 3D behaviour of one viewer: the camera rule above, applied when the
    viewer's ``ndisplay`` changes and by :meth:`reset_view`.

    One instance per viewer, made by the widget that owns it.
    """

    def __init__(self, viewer):
        self.viewer = viewer
        self._was3d = is_3d(viewer)
        viewer.dims.events.ndisplay.connect(self._onNdisplay)

    @property
    def in3d(self) -> bool:
        return is_3d(self.viewer)

    def _onNdisplay(self, event=None) -> None:
        now3d = self.in3d
        if now3d == self._was3d:
            return
        self._was3d = now3d
        if now3d:
            self.enter3d()
        else:
            self.leave3d()

    def enter3d(self) -> None:
        look_down_z(self.viewer)

    def leave3d(self) -> None:
        pass

    def reset_view(self) -> None:
        """Fit the view to the layers; in 3D without turning the volume."""
        if self.in3d:
            reset_view_keeping_angles(self.viewer)
        else:
            self.viewer.reset_view()
