"""SNOUTY lightsheet projections reconstructor plugin (fast preview path)."""

from typing import TYPE_CHECKING

import numpy as np
from qtpy import QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.reconstructors.base import Reconstructor
from imswitch.improcess.reconstructors.snouty._pipeline import load_restack_deskew_timelapse
from imswitch.improcess.reconstructors.snouty.params_widget import SnoutyParamsWidget
from imswitch.improcess.reconstructors.snouty.metadata import snouty_prepare_params
from .result import SnoutyProjectionsResult

if TYPE_CHECKING:
    from imswitch.improcess.model import DataObj


class SnoutyProjectionsReconstructor(Reconstructor):
    """
    SNOUTY lightsheet projections-only reconstructor (fast preview).
    
    Computes max-projections (xy, xz, yz) of the deskewed canvas without
    smoothing. Much faster than full volume reconstruction, ideal for
    previewing large or multi-timepoint datasets.
    
    Shares the same parameter widget, metadata adapter, and deskew processors
    as the full-volume SNOUTY plugin. Only the process() body differs.
    
    Output:
        - 3D: (3, H, W) — three projections padded to common canvas
        - 4D: (T, 3, H, W) — multi-timepoint projections
    """
    
    name = "SNOUTY projections"
    id = "snouty-projections"

    #: As SNOUTY deskew: one skewed stack per call; a (T, Z, Y, X) input is
    #: auto-indexed over T.
    core_dims_in = ("Z|Frame|Plane", "Y", "X")
    core_dims_out = ("View", "Y", "X")

    def check_input(self, data_obj, params: dict | None) -> list[str]:
        from imswitch.improcess.reconstructors.snouty.reconstructor import double_time_split

        return super().check_input(data_obj, params) + double_time_split(self, data_obj, params)
    output_kind = "image"
    file_extensions = ["hdf5", "h5", "tiff"]
    description = "Fast projection-only preview for SNOUTY/OPM/MS-RESOLFT data"
    
    @classmethod
    def default_params(cls) -> dict:
        return {   'device': 'CPU',
        'n_timepoints': 1,
        'c_px': 100.0,
        'alpha_deg': 30.0,
        'dy': 210.0,
        'sample_vx_size': 200.0,
        'camera_offset': 100.0,
        'flip_data': False,
        'cycles': 1,
        'planes_in_cycle': 1,
        'restack': True}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField('device', 'select', 'CPU', label='Device', options=('CPU', 'GPU')),
            ParamField('n_timepoints', 'int', 1, label='Timepoints', min=1, max=9999),
            ParamField(
                'c_px', 'float', 100.0, label='Camera pixel size', min=1, max=10000, suffix='nm',
                group='Geometry',
            ),
            ParamField(
                'alpha_deg', 'float', 30.0, label='Tilt angle', min=0, max=90, suffix='°',
                group='Geometry',
            ),
            ParamField(
                'dy', 'float', 210.0, label='Scan step', min=1, max=10000, suffix='nm',
                group='Geometry',
            ),
            ParamField(
                'sample_vx_size', 'float', 200.0, label='Output voxel size', min=1, max=10000,
                suffix='nm', group='Geometry',
            ),
            ParamField(
                'camera_offset', 'float', 100.0, label='Camera offset', min=0, max=65535,
                suffix='ADU', group='Acquisition',
            ),
            ParamField('flip_data', 'bool', False, label='Flip data', group='Acquisition'),
            ParamField('cycles', 'int', 1, label='Cycles', min=1, max=9999, group='Acquisition'),
            ParamField(
                'planes_in_cycle', 'int', 1, label='Planes per cycle', min=1, max=9999,
                group='Acquisition',
            ),
            ParamField('restack', 'bool', True, label='Restack', group='Acquisition'),
        )

    def __init__(self):
        self._logger = initLogger('SnoutyProjectionsReconstructor')
    
    def prepare_params(self, data_obj, params: dict | None) -> dict:
        """The camera pixel, scan step, cycles and planes the input declares,
        for the parameters the step did not write (what the panel shows)."""
        return snouty_prepare_params(self, data_obj, params)

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """Create and return the SNOUTY parameter widget (shared with full-volume plugin)."""
        return SnoutyParamsWidget(parent)
    
    def make_metadata_dialog(self, parent: QtWidgets.QWidget) -> QtWidgets.QDialog | None:
        """
        No separate metadata dialog needed.
        
        Geometry parameters are in the param widget and auto-detected from
        HDF5 attributes when available.
        """
        return None
    
    def process(
        self, data_obj: 'DataObj', params: dict, context=None
    ) -> SnoutyProjectionsResult:
        """
        Run SNOUTY projections reconstruction.
        
        Args:
            data_obj: DataObj containing raw scan data (3D: planes, cam_y, cam_x)
            params: Parameter dict from SnoutyParamsWidget.get_values() with keys:
                - device: str ('CPU' or 'GPU')
                - n_timepoints: int (≥1)
                - c_px, alpha_deg, dy, sample_vx_size: float (geometry)
                - camera_offset: float (ADU)
                - flip_data: bool
                - cycles, planes_in_cycle: int (MS-RESOLFT)
                - restack: bool
        
        Returns:
            SnoutyProjectionsResult containing three padded projections (3D or 4D)
        """
        def per_timepoint(processor, tp_stack, use_gpu, cp):
            if use_gpu:
                projections = processor.process_projections(cp.asarray(tp_stack))
            else:
                projections = processor.process_projections(tp_stack)
            # Pad and stack the three projections onto a common canvas
            return self._pad_and_stack_projections(projections)

        projection_timepoints = load_restack_deskew_timelapse(
            data_obj, params,
            per_timepoint_fn=per_timepoint,
            logger=self._logger,
        )

        # The pipeline may take the timepoint count from the recording rather
        # than the widget, so what was actually reconstructed decides the rank.
        if len(projection_timepoints) > 1:
            # Stack into 4D: (T, 3, H, W)
            result_data = np.stack(projection_timepoints, axis=0)
        else:
            result_data = projection_timepoints[0]
        self._logger.info(f'Projections complete: {result_data.shape}')

        # Compute display levels
        data_min = float(np.percentile(result_data, 1))
        data_max = float(np.percentile(result_data, 99.9))
        
        # Create result
        return SnoutyProjectionsResult(
            name=f"{data_obj.name}_projections",
            data=result_data,
            params=params,
            display_levels=(data_min, data_max)
        )
    
    def _pad_and_stack_projections(self, projections: dict) -> np.ndarray:
        """
        Pad the three projections to a common canvas and stack.
        
        Args:
            projections: Dict with keys "xy", "xz", "yz", each a 2D float32 array
                - xy: (Sy, Sx)
                - xz: (Sz, Sx)
                - yz: (Sz, Sy)
        
        Returns:
            Padded stack (3, H, W) where H = max(Sy, Sz), W = max(Sx, Sy)
        """
        xy = projections["xy"]  # (Sy, Sx)
        xz = projections["xz"]  # (Sz, Sx)
        yz = projections["yz"]  # (Sz, Sy)
        
        # Determine common canvas size
        Sy, Sx = xy.shape
        Sz_xz, Sx_xz = xz.shape  # Sz, Sx
        Sz_yz, Sy_yz = yz.shape  # Sz, Sy
        
        Sz = Sz_xz  # or Sz_yz, should be the same
        H = max(Sy, Sz)
        W = max(Sx, Sy)
        
        # Pad each projection to (H, W)
        xy_padded = self._pad_to_shape(xy, (H, W))
        xz_padded = self._pad_to_shape(xz, (H, W))
        yz_padded = self._pad_to_shape(yz, (H, W))
        
        # Stack along new axis: (3, H, W)
        return np.stack([xy_padded, xz_padded, yz_padded], axis=0)
    
    def _pad_to_shape(self, array: np.ndarray, target_shape: tuple) -> np.ndarray:
        """
        Pad a 2D array to target shape with zeros.
        
        Args:
            array: 2D array to pad
            target_shape: (H, W) target shape
        
        Returns:
            Padded array of shape target_shape
        """
        H, W = target_shape
        h, w = array.shape
        
        if h > H or w > W:
            raise ValueError(
                f"Array shape {array.shape} exceeds target shape {target_shape}"
            )
        
        # Pad to target shape (pad on right/bottom only)
        pad_h = H - h
        pad_w = W - w
        return np.pad(array, ((0, pad_h), (0, pad_w)), mode='constant', constant_values=0)
    
    def _to_numpy(self, array):
        """Convert CuPy array to NumPy array if needed."""
        if hasattr(array, 'get'):
            return array.get()
        return array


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
