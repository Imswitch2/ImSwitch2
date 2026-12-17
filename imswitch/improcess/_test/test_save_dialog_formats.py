"""File > Save offers a result only the formats it can be written as, and a
``.csv`` name means CSV: a localization table saved as ``.csv`` used to be
sent to the TIFF writer and fail with a traceback in the Qt slot."""
import logging

import numpy as np

from imswitch.improcess.controller.FileIOController import FileIOController
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.array_result import ArrayProcessingResult


def _controller():
    controller = FileIOController.__new__(FileIOController)
    controller._logger = logging.getLogger('test')
    controller._commChannel = object()
    return controller


def _locs():
    from imswitch.improcess.model.localization_result import LOCALIZATION_COLUMNS
    rows = np.zeros(3, dtype=[(c, 'f8') for c in LOCALIZATION_COLUMNS])
    rows['x_nm'] = [10, 20, 30]
    return LocalizationResult(name='locs', locs=rows, pixel_size_nm=100.0)


def test_a_localization_table_is_offered_csv_and_hdf5_not_tiff():
    controller = _controller()
    filters = controller._saveFilterFor(_locs())
    assert 'CSV (*.csv)' in filters and 'HDF5' in filters
    assert 'OME-TIFF' not in filters and 'Zarr' not in filters


def test_an_image_is_still_offered_the_image_formats():
    image = ArrayProcessingResult('img', np.zeros((4, 4), np.uint8), ['Y', 'X'])
    filters = _controller()._saveFilterFor(image)
    assert 'OME-TIFF' in filters and 'CSV' not in filters


def test_saving_a_localization_table_as_csv_writes_the_csv(tmp_path):
    controller = _controller()
    path = tmp_path / 'locs.csv'
    controller.saveReconstruction(_locs(), str(path))
    assert path.exists()
    assert path.read_text().splitlines()[0].startswith('frame')


def test_an_unsupported_format_is_reported_not_raised(tmp_path, caplog):
    controller = _controller()
    with caplog.at_level(logging.ERROR, logger='test'):
        assert controller.saveReconstruction(_locs(), str(tmp_path / 'locs.tiff')) is None
    assert 'Could not save locs as locs.tiff' in caplog.text
    assert not (tmp_path / 'locs.tiff').exists()
