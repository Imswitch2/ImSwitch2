import importlib.util
import json
from pathlib import Path
from types import ModuleType

import numpy as np
from scipy.optimize import least_squares


#: A coefficient choice naming a calibration saved by the Transform
#: Calibration panel (``calibrations/transforms/<id>.json``) instead of a
#: coefficient file.
CALIBRATION_PREFIX = 'calibration:'

#: The analysis pipelines report a pixel's centre with the first pixel's
#: centre at 0.5 (``dff_event``); a saved calibration puts it at 0, as the
#: smart pipeline's etSTED step does (its ``coord_offset_px``).
PIPELINE_PIXEL_CENTRE = 0.5


def _check_camera_grid(calibration_id, context, camera_grid) -> None:
    """Refuse a calibration whose camera pixels are not the pipeline's."""
    if context is None:
        return
    shown = dict((context.extra or {}).get('display_transform') or {})
    if int(shown.get('rotation') or 0) % 360 or shown.get('flip_x') or shown.get('flip_y'):
        raise ValueError(
            f"calibration '{calibration_id}' was measured on the camera's rotated or flipped display "
            f'(rotation {int(shown.get("rotation") or 0)}, flip x {bool(shown.get("flip_x"))}, '
            f'flip y {bool(shown.get("flip_y"))}); etSTED detects on the raw frames, so it would '
            'scan elsewhere. Calibrate from a camera recording instead')
    if not camera_grid:
        return
    for key, then in (('roi', context.roi), ('binning', context.binning)):
        now = camera_grid.get(key)
        if then is None or now is None:
            continue
        same = (tuple(int(v) for v in then) == tuple(int(v) for v in now)) if key == 'roi' \
            else int(then) == int(now)
        if not same:
            raise ValueError(
                f"calibration '{calibration_id}' was measured at camera {key} {then}, the camera is at "
                f'{now} now; set it back or calibrate again')


class EtSTEDTransformService:
    """Load, validate, calibrate, and apply etSTED coordinate transforms.

    Two kinds: a transform pipeline (``poly3.py``) with a coefficient file,
    or a calibration saved by the Transform Calibration panel (a coefficient
    choice ``calibration:<id>``): the same camera -> scan calibration the
    smart pipeline, the detector placement and the panel's *Apply* use."""

    expected_coefficients = 20

    def __init__(self) -> None:
        self.name: str | None = None
        self.function = None
        self.coefficients = np.zeros(self.expected_coefficients)
        self.calibration = None
        self.calibration_axes: tuple = ()

    def load(self, transform_dir: str, transform_name: str, coefficients_name: str,
             detector: str | None = None, camera_grid: dict | None = None) -> None:
        """Load a transform function and coefficient file from the transform
        directory, or, for ``calibration:<id>``, that saved calibration
        (``detector``: the widefield detector it must start from)."""
        if str(coefficients_name).startswith(CALIBRATION_PREFIX):
            self.load_calibration(str(coefficients_name)[len(CALIBRATION_PREFIX):], detector,
                                  camera_grid=camera_grid)
            return
        self.calibration = None
        self.calibration_axes = ()
        self.name = transform_name
        self.function = self._load_transform_function(Path(transform_dir), transform_name)
        self.coefficients = self.load_coefficients(Path(transform_dir) / f'{coefficients_name}.csv')

    def load_calibration(self, calibration_id: str, detector: str | None = None, folder=None,
                         camera_grid: dict | None = None) -> None:
        """A saved camera <-> scan calibration, oriented camera -> scan µm.

        Refused, with the reason, when it does not connect a detector to the
        scanner in µm (a calibration made against a scan's pixels), starts
        from another detector than ``detector``, or was measured on camera
        pixels other than the ones the analysis pipeline gets: the camera's
        raw frames at its ROI and binning now (``camera_grid``: ``{"roi":
        (x0, y0, w, h), "binning": b}``). A calibration made on a rotated or
        flipped display, or at another ROI or binning, would centre the scan
        elsewhere without a word; it is refused instead."""
        from imswitch.imcontrol.model import transform_store

        record = transform_store.load_record(calibration_id, folder)
        frames = (str(record.source_frame), str(record.target_frame))
        scanners = [frame for frame in frames if frame.startswith('scanner:')]
        if len(scanners) != 1:
            raise ValueError(
                f"calibration '{calibration_id}' connects {frames[0]} ⇄ {frames[1]}; etSTED needs one between "
                'the widefield camera and the scanner in µm (calibrate against a scan recording or a live '
                'snap of the scan detector)')
        camera = frames[0] if frames[1] == scanners[0] else frames[1]
        if detector and camera != f'detector:{detector}':
            raise ValueError(f"calibration '{calibration_id}' starts from {camera}, "
                             f'the widefield detector is {detector}')
        oriented = record.oriented(from_frame=camera)
        _check_camera_grid(calibration_id, oriented.source_context, camera_grid)
        axes = tuple(str(a) for a in (oriented.target_context.extra or {}).get('axes') or ())
        if len(axes) != 2:
            raise ValueError(f"calibration '{calibration_id}' does not say which scan devices its µm are")
        self.calibration = oriented
        self.calibration_axes = axes
        self.name = f'{CALIBRATION_PREFIX}{calibration_id}'
        self.function = None

    def apply(self, coords, etsted_info=None, scan_devices=None) -> np.ndarray:
        """Apply the loaded transform to one coordinate pair (the pipeline's
        ``(column, row)``). A saved calibration gives µm for each scan
        device; ``scan_devices`` (the triggered scan's first two scanned
        devices, in its order) orders them as a coefficient file's two
        outputs are: first and second scan axis. The setup's swap/invert
        flags belong to coefficient files and are not applied to it."""
        if self.calibration is not None:
            c1, c2 = (float(v) for v in np.asarray(coords, dtype=float).ravel()[:2])
            point = self.calibration.map_points(
                np.array([[c2 - PIPELINE_PIXEL_CENTRE, c1 - PIPELINE_PIXEL_CENTRE]]))[0]
            by_device = dict(zip(self.calibration_axes, (float(v) for v in point)))
            order = list(scan_devices or self.calibration_axes)[:2]
            missing = [device for device in order if device not in by_device]
            if missing:
                raise ValueError(f'the calibration gives µm for {list(self.calibration_axes)}, '
                                 f'the triggered scan moves {order}')
            return np.array([by_device[device] for device in order])
        self._ensure_loaded()
        coords = self.prepare_input_coords(coords, etsted_info)
        return np.asarray(self.function(coords, self.coefficients))

    def set_coefficients(self, coefficients) -> None:
        """Set active transform coefficients after validation."""
        self.coefficients = self.validate_coefficients(coefficients)

    def prepare_input_coords(self, coords, etsted_info=None) -> np.ndarray:
        """Apply setup-level coordinate flags before transform application."""
        coords = np.asarray(coords, dtype=float).copy()
        if coords.size < 2:
            raise ValueError('etSTED coordinate transforms require at least two coordinate values.')

        if etsted_info is not None:
            if getattr(etsted_info, 'swapXY', False):
                coords[[0, 1]] = coords[[1, 0]]
            if getattr(etsted_info, 'invertX', False):
                coords[0] = -coords[0]
            if getattr(etsted_info, 'invertY', False):
                coords[1] = -coords[1]
        return coords

    def calibrate(self, low_res_coords, high_res_coords) -> np.ndarray:
        """Fit third-order polynomial coefficients from paired coordinates."""
        xdata = np.asarray(low_res_coords, dtype=np.float32)
        ydata = np.asarray(high_res_coords, dtype=np.float32)
        if xdata.shape != ydata.shape:
            raise ValueError('Low- and high-resolution coordinate arrays must have the same shape.')
        if xdata.ndim != 2 or xdata.shape[1] != 2:
            raise ValueError('Calibration coordinates must have shape (n, 2).')

        initguess = np.zeros(self.expected_coefficients, dtype=np.float32)
        res_lsq = least_squares(self.poly_thirdorder_residuals, initguess, args=(xdata, ydata), method='lm')
        self.coefficients = self.validate_coefficients(res_lsq.x)
        return self.coefficients

    def save_calibration_metadata(
        self,
        path: str | Path,
        low_res_coords,
        high_res_coords,
        coefficients=None,
    ) -> None:
        """Persist calibration inputs and resulting coefficients as JSON metadata."""
        coefficients = self.coefficients if coefficients is None else coefficients
        metadata = {
            'model': 'third_order_polynomial',
            'coefficient_count': self.expected_coefficients,
            'low_res_coords': np.asarray(low_res_coords, dtype=float).tolist(),
            'high_res_coords': np.asarray(high_res_coords, dtype=float).tolist(),
            'coefficients': self.validate_coefficients(coefficients).tolist(),
        }
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(metadata, indent=2))

    @classmethod
    def coefficients_from_affine(cls, matrix, input_order: str = 'row_col') -> np.ndarray:
        """The 20 poly3 coefficients of an affine map camera pixels -> scan um.

        ``matrix`` is 2x3 (or 3x3, last row ignored): ``[scan_1, scan_2] =
        matrix @ [p, q, 1]`` where ``(p, q)`` is the camera pixel in
        ``input_order``: ``'row_col'`` (``p`` = row, index along axis 0; ``q``
        = column; the order a bead registration on image arrays gives) or
        ``'col_row'`` (``p`` = column, ``q`` = row). ``scan_1`` / ``scan_2``
        are the centres of the first / second active scan axis in um.

        The transform's inputs are ``(c1, c2) = (column, row)`` -- what the
        ``dff_event`` pipeline returns and what the Transform calibration
        window fits (see that pipeline's header) -- so the 'row_col' matrix
        columns are swapped here, and nowhere else.
        """
        if input_order not in ('row_col', 'col_row'):
            raise ValueError("input_order is 'row_col' or 'col_row'.")
        matrix = np.asarray(matrix, dtype=float)
        if matrix.shape == (3, 3):
            matrix = matrix[:2]
        if matrix.shape != (2, 3):
            raise ValueError(f'An affine map is 2x3 (or 3x3); got {matrix.shape}.')
        if input_order == 'row_col':
            matrix = matrix[:, [1, 0, 2]]       # columns are now (col, row, 1)
        coefficients = np.zeros(cls.expected_coefficients)
        coefficients[[7, 8, 9]] = matrix[0]     # out1 = a7*c1 + a8*c2 + a9
        coefficients[[17, 18, 19]] = matrix[1]  # out2 = a17*c1 + a18*c2 + a19
        return coefficients

    @staticmethod
    def save_coefficients(path, coefficients) -> None:
        """Write a coefficient file the panel lists: one number per line."""
        coefficients = EtSTEDTransformService.validate_coefficients(coefficients)
        Path(path).write_text(''.join(f'{repr(float(c))}\n' for c in coefficients))

    @classmethod
    def load_coefficients(cls, path: Path) -> np.ndarray:
        """Load and validate one third-order transform coefficient vector."""
        try:
            coefficients = np.loadtxt(path, dtype=float)
        except OSError as e:
            raise FileNotFoundError(f'Transform coefficient file not found: {path}') from e
        except ValueError as e:
            raise ValueError(f'Transform coefficient file is not numeric: {path}') from e
        return cls.validate_coefficients(coefficients)

    @classmethod
    def validate_coefficients(cls, coefficients) -> np.ndarray:
        """Validate that coefficients are a flat third-order transform vector."""
        coefficients = np.asarray(coefficients, dtype=float).reshape(-1)
        if coefficients.size != cls.expected_coefficients:
            raise ValueError(
                f'etSTED coordinate transforms require {cls.expected_coefficients} coefficients; '
                f'got {coefficients.size}.'
            )
        return coefficients

    @staticmethod
    def poly_thirdorder_residuals(a, x, y) -> list[float]:
        """Residuals for third-order polynomial coordinate transform fitting."""
        res = []
        for i in range(0, len(x)):
            transformed = EtSTEDTransformService.poly_thirdorder_transform(a, x[i])
            res.append(transformed[0] - y[i, 0])
            res.append(transformed[1] - y[i, 1])
        return res

    @staticmethod
    def poly_thirdorder_transform(a, x) -> tuple[float, float]:
        """Apply third-order polynomial coefficients to one coordinate pair."""
        c1 = x[0]
        c2 = x[1]
        x_i1 = (
            a[0]*c1**3 + a[1]*c2**3 + a[2]*c2*c1**2 + a[3]*c1*c2**2
            + a[4]*c1**2 + a[5]*c2**2 + a[6]*c1*c2 + a[7]*c1 + a[8]*c2 + a[9]
        )
        x_i2 = (
            a[10]*c1**3 + a[11]*c2**3 + a[12]*c2*c1**2 + a[13]*c1*c2**2
            + a[14]*c1**2 + a[15]*c2**2 + a[16]*c1*c2 + a[17]*c1 + a[18]*c2 + a[19]
        )
        return (x_i1, x_i2)

    def _load_transform_function(self, transform_dir: Path, transform_name: str):
        path = transform_dir / f'{transform_name}.py'
        module = self._load_module_from_path(transform_name, path)
        try:
            return getattr(module, transform_name)
        except AttributeError as e:
            raise RuntimeError(f'Transform module {path} does not define {transform_name}().') from e

    def _load_module_from_path(self, module_name: str, path: Path) -> ModuleType:
        if not path.is_file():
            raise FileNotFoundError(f'Transform module not found: {path}')
        spec = importlib.util.spec_from_file_location(f'imswitch_etsted_transform_{module_name}', path)
        if spec is None or spec.loader is None:
            raise ImportError(f'Could not load transform module from {path}')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _ensure_loaded(self) -> None:
        if self.function is None:
            raise RuntimeError('No etSTED coordinate transform is loaded.')
