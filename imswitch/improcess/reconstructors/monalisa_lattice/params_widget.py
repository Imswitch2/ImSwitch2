"""Parameter panel of the MoNaLISA lattice reconstructor."""

from __future__ import annotations

import numpy as np
from pyqtgraph.parametertree import Parameter, ParameterTree
from qtpy import QtCore, QtWidgets

from ..monalisa.scan_frame import ORIENTATIONS
from .scan import describe_recording

AUTO = "from the frames"

DEFAULT_PARAMS = {
    "scan_steps_x": 0,
    "scan_steps_y": 0,
    "scan_steps_fast": 0,  # Legacy chronological counts; retained for replay.
    "scan_steps_slow": 0,
    "scan_steps_z": 0,
    "scan_step_nm": 0.0,
    "scan_step_x_nm": 0.0,
    "scan_step_y_nm": 0.0,
    "scan_step_z_nm": 0.0,
    "pixel_size_nm": 0.0,
    "orientation": AUTO,
    "reuse_localization": False,
    "background": "constant",
    "frame_gain": True,
    "cell_offsets": True,
    "reassignment": "auto",
    "shift_factor": 0.0,
    "sharpen": False,
    "sharpen_sigma_px": 1.5,
    "sharpen_regularization": 0.1,
    "pinhole_stack": False,
}


class MonalisaLatticeParamsWidget(QtWidgets.QWidget):
    """What is left to choose once the geometry is read from the frames.

    A 0 in the *Scan* group leaves the value to the recording: the steps and
    the step size to its metadata, the pixel size to the lattice (a scan that
    covers the cell once has the step that follows from the cell).

    *Show found foci* draws the foci the pipeline reads from the frames on
    the raw-data viewer, with a line saying where they came from: the sanity
    check before a reconstruction, like the localizer's preview.
    """

    sigPreviewToggled = QtCore.Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        tip_zero = "0: taken from the recording"
        params = [
            {"name": "Recording", "type": "str", "value": "no recording", "readonly": True},
            {"name": "Output pixel", "type": "str", "value": "", "readonly": True},
            {"name": "Scan", "type": "group", "children": [
                *({"name": axis.upper() + " positions", "type": "int", "limits": (0, 10000),
                   "value": DEFAULT_PARAMS["scan_steps_" + axis], "tip": tip_zero}
                  for axis in "xy"),
                {"name": "Z planes", "type": "int", "limits": (0, 10000),
                 "value": DEFAULT_PARAMS["scan_steps_z"], "tip": tip_zero},
                {"name": "Step", "type": "float", "suffix": "nm", "limits": (0, 10000),
                 "value": DEFAULT_PARAMS["scan_step_nm"], "tip": tip_zero},
                *({"name": axis.upper() + " step", "type": "float", "suffix": "nm",
                   "limits": (0, 10000), "value": DEFAULT_PARAMS["scan_step_" + axis + "_nm"],
                   "tip": tip_zero} for axis in "xyz"),
                {"name": "Camera pixel", "type": "float", "suffix": "nm",
                 "limits": (0, 10000), "value": DEFAULT_PARAMS["pixel_size_nm"],
                 "tip": "0: the scan is taken to cover the cell of the lattice once"},
                {"name": "Orientation", "type": "list",
                 "limits": [AUTO, *ORIENTATIONS], "value": DEFAULT_PARAMS["orientation"],
                 "tip": "Fast axis first: -x+y scans x backwards within a line. "
                        "A recording with an acquisition layout places its "
                        "frames by the layout; this is for recordings without one"},
            ]},
            {"name": "Estimator", "type": "group", "children": [
                {"name": "Reuse last localization", "type": "bool",
                 "value": DEFAULT_PARAMS["reuse_localization"],
                 "tip": "Reuse the lattice/spot geometry from the last successful "
                        "reconstruction done with this option off. Reconstruct one "
                        "good recording first, then enable this for frames where "
                        "localization fails."},
                {"name": "Background", "type": "list",
                 "limits": ["constant", "none", "auto"],
                 "value": DEFAULT_PARAMS["background"],
                 "tip": "auto: a haze term where the mean frame calls for one"},
            ]},
            {"name": "Corrections", "type": "group", "children": [
                {"name": "Frame gain", "type": "bool", "value": DEFAULT_PARAMS["frame_gain"],
                 "tip": "Divide out the brightness of the frames over the scan"},
                {"name": "Cell offsets", "type": "bool",
                 "value": DEFAULT_PARAMS["cell_offsets"],
                 "tip": "Take the offset of every focus off, read from the cell borders"},
                {"name": "Reassignment", "type": "list",
                 "limits": ["auto", "off", "fixed"],
                 "value": DEFAULT_PARAMS["reassignment"],
                 "tip": "auto: measure the shift factor and reassign when foci are wide"},
                {"name": "Shift factor", "type": "float", "limits": (0.0, 1.0),
                 "step": 0.05, "value": DEFAULT_PARAMS["shift_factor"],
                 "tip": "Used when Reassignment is fixed"},
            ]},
            {"name": "Outputs", "type": "group", "children": [
                {"name": "Sharpened image", "type": "bool",
                 "value": DEFAULT_PARAMS["sharpen"]},
                {"name": "Sharpening blur", "type": "float", "suffix": "px",
                 "limits": (0.1, 10.0), "step": 0.25,
                 "value": DEFAULT_PARAMS["sharpen_sigma_px"],
                 "tip": "Width of the blur the filter undoes, output pixels"},
                {"name": "Sharpening regularization", "type": "float",
                 "limits": (0.001, 10.0), "step": 0.01,
                 "value": DEFAULT_PARAMS["sharpen_regularization"],
                 "tip": "Smaller sharpens more and amplifies more noise"},
                {"name": "Pinhole stack (sanity check)", "type": "bool",
                 "value": DEFAULT_PARAMS["pinhole_stack"],
                 "tip": "The raw frames as one image per pixel of the footprint"},
            ]},
        ]
        self.p = Parameter.create(name="params", type="group", children=params)
        # The camera pixel follows each selected input until the user types one.
        self._pixel_tip = self.p.param("Scan").param("Camera pixel").opts.get("tip", "")
        self._pixel_override = False
        self._setting_pixel = False
        self._pixel_file_nm = None
        self.p.param("Scan").param("Camera pixel").sigValueChanged.connect(self._pixel_edited)
        self.tree = ParameterTree(showHeader=False)
        self.tree.setParameters(self.p, showTop=False)

        self.previewCheckbox = QtWidgets.QCheckBox("Show found foci")
        self.previewCheckbox.setToolTip(
            "Draw the foci read from the frames on the raw-data viewer, and "
            "say which frame they were read from and how clearly"
        )
        self.previewCheckbox.toggled.connect(self.sigPreviewToggled)
        self.previewStatusLabel = QtWidgets.QLabel("")
        self.previewStatusLabel.setStyleSheet(
            "color: palette(mid); font-size: 9pt; padding: 0px 4px;"
        )
        self.previewStatusLabel.setWordWrap(True)

        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(self.tree)
        layout.addWidget(self.previewCheckbox)
        layout.addWidget(self.previewStatusLabel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

    def get_values(self) -> dict:
        scan = self.p.param("Scan")
        estimator = self.p.param("Estimator")
        corrections = self.p.param("Corrections")
        outputs = self.p.param("Outputs")
        return {
            **{f"scan_steps_{axis}": int(scan.param(axis.upper() + " positions").value())
               for axis in "xy"},
            "scan_steps_fast": 0,
            "scan_steps_slow": 0,
            "scan_steps_z": int(scan.param("Z planes").value()),
            "scan_step_nm": float(scan.param("Step").value()),
            **{f"scan_step_{axis}_nm": float(scan.param(axis.upper() + " step").value())
               for axis in "xyz"},
            "pixel_size_nm": float(scan.param("Camera pixel").value()),
            "orientation": str(scan.param("Orientation").value()),
            "reuse_localization": bool(estimator.param("Reuse last localization").value()),
            "background": str(estimator.param("Background").value()),
            "frame_gain": bool(corrections.param("Frame gain").value()),
            "cell_offsets": bool(corrections.param("Cell offsets").value()),
            "reassignment": str(corrections.param("Reassignment").value()),
            "shift_factor": float(corrections.param("Shift factor").value()),
            "sharpen": bool(outputs.param("Sharpened image").value()),
            "sharpen_sigma_px": float(outputs.param("Sharpening blur").value()),
            "sharpen_regularization": float(
                outputs.param("Sharpening regularization").value()
            ),
            "pinhole_stack": bool(outputs.param("Pinhole stack (sanity check)").value()),
        }

    def _pixel_edited(self, *_):
        if not self._setting_pixel:
            self._pixel_override = True
            self._show_pixel_hint()

    def _show_pixel_hint(self) -> None:
        param = self.p.param("Scan").param("Camera pixel")
        if self._pixel_override:
            note = (f"Set by you; the file says {self._pixel_file_nm:g} nm." if self._pixel_file_nm is not None
                    else "Set by you; the file gives none.")
        elif self._pixel_file_nm is not None:
            note = f"From the file: {self._pixel_file_nm:g} nm."
        else:
            note = "The file gives none: " + self._pixel_tip
        param.setOpts(tip=f"{note}\n{self._pixel_tip}")

    def pixel_size_is_edited(self) -> bool:
        """True when the user typed the camera pixel: it stays when another
        recording is selected and is what the run uses."""
        return self._pixel_override

    def reset_pixel_size_to_file(self) -> None:
        self._pixel_override = False
        self._apply_pixel_from_file()

    def _apply_pixel_from_file(self) -> None:
        self._setting_pixel = True
        try:
            self.p.param("Scan").param("Camera pixel").setValue(
                self._pixel_file_nm if self._pixel_file_nm is not None else DEFAULT_PARAMS["pixel_size_nm"])
        finally:
            self._setting_pixel = False
        self._show_pixel_hint()

    def load_from_attrs(self, attrs: dict, data_obj=None) -> None:
        """Show what the selected recording says about itself.

        Called by the main view when a recording is selected. The camera pixel
        follows the input's ``pixel_size_nm`` (what an earlier step such as a
        deskew wrote; a recording's nominal pixel is not used) until the user
        types one; 0 remains "from the lattice" when the input gives none.
        Nothing else is changed: what the user has set
        stays set.
        """
        from imswitch.improcess.reconstructors.input_metadata import pixel_size_from_attrs

        self.p.param("Recording").setValue(describe_recording(attrs, data_obj))
        self._pixel_file_nm, _source = pixel_size_from_attrs(attrs, result_only=True)
        if not self._pixel_override:
            self._apply_pixel_from_file()
        else:
            self._show_pixel_hint()

    def setPreviewStatus(self, text: str) -> None:
        """Say what the preview found, or why it shows nothing."""
        self.previewStatusLabel.setText(str(text))

    def setOutputPixelSize(self, pixel_size_nm) -> None:
        """Show the pixel of the last reconstruction, in um (called by the manager).

        Takes the size in nm as the result carries it, one number or the
        ``(y_nm, x_nm)`` pair of the MoNaLISA result.
        """
        sizes = np.atleast_1d(np.asarray(pixel_size_nm or 0.0, dtype=float))
        if not sizes.size or not np.all(sizes > 0):
            self.p.param("Output pixel").setValue("")
            return
        if sizes.size > 1 and abs(sizes[0] - sizes[-1]) >= 0.01:
            text = f"Y {sizes[0] / 1000:.4g} / X {sizes[-1] / 1000:.4g} µm"
        else:
            text = f"{sizes[0] / 1000:.4g} µm"
        self.p.param("Output pixel").setValue(text)


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
