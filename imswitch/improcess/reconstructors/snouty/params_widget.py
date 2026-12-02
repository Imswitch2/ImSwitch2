"""SNOUTY deskew parameter widget."""

from pyqtgraph.parametertree import Parameter, ParameterTree
from qtpy import QtWidgets

from imswitch.improcess.reconstructors.follow_input import FollowsInput

from .metadata import DEFAULT_PARAMS, snouty_file_values

# The parameters the file can determine: key -> (group, label, unit).
_FILE_FIELDS = {
    'c_px': ('Geometry', 'Camera pixel size', 'nm'),
    'dy': ('Geometry', 'Scan step', 'nm'),
    'cycles': ('Acquisition', 'Cycles', ''),
    'planes_in_cycle': ('Acquisition', 'Planes per cycle', ''),
}
USE_FILE_ACTION = "Use the file's values"


class SnoutyParamsWidget(QtWidgets.QWidget):
    """
    Parameter tree for SNOUTY lightsheet deskew.
    
    Manages:
    - Geometry: camera pixel size, tilt angle, scan step, output voxel size
    - Acquisition: camera offset, flip data, cycles, planes per cycle, restack
    - Device: CPU/GPU selection
    - Timelapse: number of timepoints
    """
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        # Create parameter tree with ImProcess defaults
        params = [
            {'name': 'Device', 'type': 'list', 'values': ['CPU', 'GPU'], 'value': 'CPU'},
            {'name': 'Timepoints', 'type': 'int', 'value': 1, 'limits': (1, 9999)},
            {'name': 'Geometry', 'type': 'group', 'children': [
                {'name': 'Camera pixel size', 'type': 'float', 'value': DEFAULT_PARAMS['c_px'], 
                 'suffix': 'nm', 'limits': (1, 10000)},
                {'name': 'Tilt angle', 'type': 'float', 'value': DEFAULT_PARAMS['alpha_deg'],
                 'suffix': '°', 'limits': (0, 90)},
                {'name': 'Scan step', 'type': 'float', 'value': DEFAULT_PARAMS['dy'],
                 'suffix': 'nm', 'limits': (1, 10000)},
                {'name': 'Output voxel size', 'type': 'float', 'value': DEFAULT_PARAMS['sample_vx_size'],
                 'suffix': 'nm', 'limits': (1, 10000)}]},
            {'name': 'Acquisition', 'type': 'group', 'children': [
                {'name': 'Camera offset', 'type': 'float', 'value': DEFAULT_PARAMS['camera_offset'],
                 'suffix': 'ADU', 'limits': (0, 65535)},
                {'name': 'Flip data', 'type': 'bool', 'value': DEFAULT_PARAMS['flip_data']},
                {'name': 'Cycles', 'type': 'int', 'value': DEFAULT_PARAMS['cycles'], 'limits': (1, 9999)},
                {'name': 'Planes per cycle', 'type': 'int', 'value': DEFAULT_PARAMS['planes_in_cycle'],
                 'limits': (1, 9999)},
                {'name': 'Restack', 'type': 'bool', 'value': DEFAULT_PARAMS['restack']}]},
            {'name': USE_FILE_ACTION, 'type': 'action'},
        ]
        
        self.p = Parameter.create(name='params', type='group', children=params)
        self.tree = ParameterTree(showHeader=False)
        self.tree.setParameters(self.p, showTop=False)

        # The file-determined values follow each selected file until edited.
        self._following = {key: FollowsInput(DEFAULT_PARAMS[key], label=label, unit=unit)
                           for key, (_group, label, unit) in _FILE_FIELDS.items()}
        self._setting = False
        for key in _FILE_FIELDS:
            self._field(key).sigValueChanged.connect(lambda *_, key=key: self._edited(key))
        self.p.param(USE_FILE_ACTION).sigActivated.connect(lambda *_: self.use_file_values())
        for key in _FILE_FIELDS:
            self._show(key)
        
        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(self.tree)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)
    
    def get_values(self) -> dict:
        """
        Get all parameter values as a flat dict for use in reconstruction.
        
        Returns:
            Dict with keys:
                - device: str ('CPU' or 'GPU')
                - n_timepoints: int
                - c_px: float (nm)
                - alpha_deg: float (degrees)
                - dy: float (nm)
                - sample_vx_size: float (nm)
                - camera_offset: float (ADU)
                - flip_data: bool
                - cycles: int
                - planes_in_cycle: int
                - restack: bool
        """
        geom = self.p.param('Geometry')
        acq = self.p.param('Acquisition')
        
        return {
            'device': self.p.param('Device').value(),
            'n_timepoints': self.p.param('Timepoints').value(),
            'c_px': geom.param('Camera pixel size').value(),
            'alpha_deg': geom.param('Tilt angle').value(),
            'dy': geom.param('Scan step').value(),
            'sample_vx_size': geom.param('Output voxel size').value(),
            'camera_offset': acq.param('Camera offset').value(),
            'flip_data': acq.param('Flip data').value(),
            'cycles': acq.param('Cycles').value(),
            'planes_in_cycle': acq.param('Planes per cycle').value(),
            'restack': acq.param('Restack').value()
        }
    
    def load_from_attrs(self, attrs: dict, data_obj=None) -> None:
        """
        Load parameters from dataset metadata (auto-detection).

        Called automatically by ImProcessMainViewController.currentDataChanged
        whenever a new data file is selected.

        Args:
            attrs: DataObj.attrs dict (merged root + dataset HDF5 attributes),
                used for the optical geometry, which is instrument calibration
                rather than acquisition structure.
            data_obj: Optional source. When given, the cycle/plane counts come
                from its resolved acquisition layout instead of a second parse
                of the same ``MS-RESOLFT_Scan`` attributes.
        """
        found = snouty_file_values(attrs, data_obj)
        for key, follower in self._following.items():
            value, source = found.get(key, (None, ""))
            shown = follower.follow(value, source)
            if shown is not None:        # not edited: the file's value, or the default when it gives none
                self._set(key, shown)
            self._show(key)

    # -- what each file-determined value is: from the file, the default, or yours --------------
    def _field(self, key: str):
        group, label, _unit = _FILE_FIELDS[key]
        return self.p.param(group).param(label)

    def _set(self, key: str, value) -> None:
        self._setting = True
        try:
            self._field(key).setValue(value)
        finally:
            self._setting = False

    def _edited(self, key: str) -> None:
        if not self._setting:
            self._following[key].mark_edited()
            self._show(key)

    def _show(self, key: str) -> None:
        """The marker in the label and the full hint in the tooltip."""
        follower, field = self._following[key], self._field(key)
        label = _FILE_FIELDS[key][1]
        field.setOpts(title=f"{label} ({follower.marker()})",
                      tip=follower.hint(field.value(), reset_hint=f"'{USE_FILE_ACTION}' hands it back."))

    def hint_text(self, key: str) -> str:
        """Where a file-determined value comes from (``c_px``, ``dy``, ``cycles``, ``planes_in_cycle``)."""
        return self._following[key].hint(self._field(key).value())

    def value_is_edited(self, key: str) -> bool:
        return self._following[key].edited

    def use_file_values(self) -> None:
        """Hand every file-determined value back to the file (the default where it gives none)."""
        for key, follower in self._following.items():
            self._set(key, follower.reset())
            self._show(key)

    # Backward-compatible alias used by unit tests and any direct callers.
    set_from_attrs = load_from_attrs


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
