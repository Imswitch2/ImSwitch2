"""etSTED with the calibration saved by the Transform Calibration panel.

The EtSTED panel used to scan only through its own coefficient files; a
camera -> scan calibration made in the Transform Calibration panel (the one
the smart pipeline, the detector placement and *Apply* use) could not drive
it. These pin the transform service's side of that, the event file's scan
metadata when the triggered scan is not the Scan panel's, the scan-file
loader behind **Load scan file…**, and the smart pipeline's refusal to arm a
cell filter that has no overview recording.
"""
import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcontrol.model import transform_store
from imswitch.imcontrol.model.EtSTEDTransformService import CALIBRATION_PREFIX, EtSTEDTransformService

#: Camera (row, col) -> scan (Y, X) µm: 0.05 µm pixels about the frame's centre,
#: Y also shifted by -0.4 µm and X by +0.6 µm.
CAMERA_TO_SCAN = np.array([[0.05, 0.0, -0.05 * 255.5 - 0.4],
                           [0.0, 0.05, -0.05 * 255.5 + 0.6],
                           [0.0, 0.0, 1.0]])


def _save(folder, calibration_id='cam_to_scan', *, target_frame='scanner:galvo', camera_first=True):
    record = SpatialTransform(
        model=AffineTransform(CAMERA_TO_SCAN), source_frame='detector:Camera', target_frame=target_frame,
        units='um' if target_frame.startswith('scanner:') else 'px',
        source_context=AcquisitionContext(detector='Camera', image_shape=(512, 512)),
        target_context=AcquisitionContext(detector='APD', extra={'axes': ['Y', 'X']}))
    if not camera_first:
        record = record.inverse()
    transform_store.save_record(record, calibration_id, folder)


def test_a_saved_calibration_scans_where_the_event_is(tmp_path):
    _save(tmp_path)
    service = EtSTEDTransformService()
    service.load_calibration('cam_to_scan', detector='Camera', folder=tmp_path)
    # dff_event reports (column, row) with the first pixel's centre at 0.5
    centre = service.apply([300.5, 200.5], scan_devices=['X', 'Y'])
    np.testing.assert_allclose(centre, [0.05 * (300 - 255.5) + 0.6, 0.05 * (200 - 255.5) - 0.4], atol=1e-9)
    # the order is the triggered scan's, whatever the calibration's
    np.testing.assert_allclose(service.apply([300.5, 200.5], scan_devices=['Y', 'X']), centre[::-1], atol=1e-9)
    assert service.name == f'{CALIBRATION_PREFIX}cam_to_scan'


def test_a_calibration_fitted_scan_first_is_used_the_right_way_round(tmp_path):
    _save(tmp_path, camera_first=False)
    service = EtSTEDTransformService()
    service.load_calibration('cam_to_scan', detector='Camera', folder=tmp_path)
    np.testing.assert_allclose(service.apply([256.0, 256.0], scan_devices=['Y', 'X']), [-0.4, 0.6], atol=1e-9)


def test_a_calibration_in_scan_pixels_is_refused_with_the_reason(tmp_path):
    _save(tmp_path, target_frame='detector:APD')
    with pytest.raises(ValueError, match='scanner in µm'):
        EtSTEDTransformService().load_calibration('cam_to_scan', detector='Camera', folder=tmp_path)


def test_a_calibration_of_another_detector_is_refused(tmp_path):
    _save(tmp_path)
    with pytest.raises(ValueError, match='starts from detector:Camera'):
        EtSTEDTransformService().load_calibration('cam_to_scan', detector='Camera2', folder=tmp_path)


def test_a_scan_moving_other_devices_is_refused(tmp_path):
    _save(tmp_path)
    service = EtSTEDTransformService()
    service.load_calibration('cam_to_scan', folder=tmp_path)
    with pytest.raises(ValueError, match='moves'):
        service.apply([10.0, 10.0], scan_devices=['GalvoX', 'GalvoY'])


def test_a_coefficient_file_still_loads_as_before(tmp_path):
    (tmp_path / 'poly3.py').write_text('def poly3(coords, a):\n    return [a[9] + coords[0], a[19] + coords[1]]\n')
    coefficients = np.zeros(20)
    coefficients[[9, 19]] = [1.0, 2.0]
    EtSTEDTransformService.save_coefficients(tmp_path / 'c.csv', coefficients)
    service = EtSTEDTransformService()
    service.load(str(tmp_path), 'poly3', 'c')
    assert service.calibration is None
    np.testing.assert_allclose(service.apply([3.0, 4.0]), [4.0, 6.0])


# ---- the event file describes the scan that ran ---------------------------------

def _controller(panel_attrs, analog, digital):
    from types import SimpleNamespace
    from imswitch.imcontrol.controller.controllers.EventTriggeredBaseController import EventTriggeredControllerBase

    controller = EventTriggeredControllerBase.__new__(EventTriggeredControllerBase)
    controller._commChannel = SimpleNamespace(sharedAttrs=SimpleNamespace(getHDF5Attributes=lambda: dict(panel_attrs)))
    controller._analogParameterDict = analog
    controller._digitalParameterDict = digital
    return controller


def test_an_event_file_from_a_scan_file_states_that_scan_not_the_panels():
    panel = {'ScanStage:axis_length': [40.0, 40.0, 1.0], 'ScanStage:axis_step_size': [0.1, 0.1, 1.0],
             'ScanStage:axis_centerpos': [0.0, 0.0, 0.0], 'ScanTTL:Nx': 400}
    analog = {'target_device': ['X', 'Y', 'Z'], 'axis_length': [2.0, 2.0, 1.0],
              'axis_step_size': [0.02, 0.02, 1.0], 'axis_centerpos': [-4.4, -12.4, 0.0]}
    attrs = _controller(panel, analog, {'Nx': 100})._eventFileAttributes({'attrs': {}})
    assert attrs['ScanStage:axis_length'] == [2.0, 2.0, 1.0]
    assert attrs['ScanStage:axis_step_size'] == [0.02, 0.02, 1.0]
    assert attrs['ScanStage:axis_centerpos'] == [-4.4, -12.4, 0.0]
    assert attrs['ScanTTL:Nx'] == 100


def test_an_event_file_from_the_panels_scan_moves_its_start_with_the_centre():
    panel = {'ScanStage:axis_length': [2.0, 2.0], 'ScanStage:axis_centerpos': [0.0, 0.0],
             'ScanStage:axis_startpos': [[-1.0], [-1.0]]}
    analog = {'axis_length': [2.0, 2.0], 'axis_centerpos': [3.0, 4.0], 'axis_startpos': [[-1.0], [-1.0]]}
    attrs = _controller(panel, analog, {})._eventFileAttributes({'attrs': {}})
    np.testing.assert_allclose(attrs['ScanStage:axis_startpos'], [[2.0], [3.0]])
    np.testing.assert_allclose(attrs['ScanStage:axis_centerpos'], [3.0, 4.0])


# ---- Load scan file… leaves the Scan panel as it was -----------------------------

class _ScanPanel:
    def __init__(self):
        self.state = {'analogParameterDict': {'axis_length': [40.0, 40.0]}}
        self.loaded = []

    def getScanParameters(self):
        return {'analogParameterDict': dict(self.state['analogParameterDict'])}

    def setScanParameters(self, parameters):
        self.state = parameters

    def loadScanParamsFromFile(self, path):
        self.loaded.append(path)
        self.state = {'analogParameterDict': {'axis_length': [2.0, 2.0]}}

    def getScanParametersSnapshot(self):
        return self.state['analogParameterDict'], {'Nx': 100}, ['X', 'Y']


def _workflow(panel):
    from types import SimpleNamespace
    from imswitch.imcontrol.controller.WorkflowServices import ScanWorkflowService

    channel = SimpleNamespace(getActiveScanSource=lambda: panel, controllerRegistry=lambda: {'Scan': panel})
    service = ScanWorkflowService.__new__(ScanWorkflowService)
    service._comm_channel = channel
    return service


def test_a_scan_file_is_read_through_the_panel_and_the_panel_keeps_its_scan():
    panel = _ScanPanel()
    analog, digital, positioners = _workflow(panel).scan_parameters_from_file('closeup.json')
    assert analog == {'axis_length': [2.0, 2.0]} and digital == {'Nx': 100} and positioners == ['X', 'Y']
    assert panel.loaded == ['closeup.json']
    assert panel.state == {'analogParameterDict': {'axis_length': [40.0, 40.0]}}


def test_a_scan_file_the_panel_refuses_leaves_the_panel_as_it_was():
    panel = _ScanPanel()

    def refuse(path):
        panel.state = {'analogParameterDict': {'half': 'applied'}}
        raise ValueError('not a scan file')
    panel.loadScanParamsFromFile = refuse
    with pytest.raises(ValueError, match='not a scan file'):
        _workflow(panel).scan_parameters_from_file('bad.json')
    assert panel.state == {'analogParameterDict': {'axis_length': [40.0, 40.0]}}


# ---- a cell filter without its overview is refused at arm ------------------------

def test_a_cell_filter_without_an_overview_recording_is_refused_at_arm():
    from types import SimpleNamespace
    from imswitch.imcontrol.model.smartpipeline.engine import _masks_without_recording

    def workflow(**params):
        return SimpleNamespace(steps=[SimpleNamespace(id='cell', processor='in-mask', params=params),
                                      SimpleNamespace(id='other', processor='pick', params={})])

    [problem] = _masks_without_recording(workflow(recording=''))
    assert problem.startswith('cell: no overview recording is set')
    assert _masks_without_recording(workflow(recording='/data/overview.hdf5')) == []
    assert _masks_without_recording(workflow(recording='', missing='keep')) == []


# ---- review fixes ------------------------------------------------------------------

def _saveWith(folder, **camera):
    record = SpatialTransform(
        model=AffineTransform(CAMERA_TO_SCAN), source_frame='detector:Camera', target_frame='scanner:galvo',
        units='um', source_context=AcquisitionContext(detector='Camera', image_shape=(512, 512), **camera),
        target_context=AcquisitionContext(detector='APD', extra={'axes': ['Y', 'X']}))
    transform_store.save_record(record, 'cam_to_scan', folder)


def test_a_calibration_from_a_rotated_display_is_refused(tmp_path):
    _saveWith(tmp_path, extra={'display_transform': {'rotation': 90, 'flip_x': False, 'flip_y': False}})
    with pytest.raises(ValueError, match='rotated or flipped display'):
        EtSTEDTransformService().load_calibration('cam_to_scan', detector='Camera', folder=tmp_path)


def test_a_calibration_from_another_roi_or_binning_is_refused(tmp_path):
    _saveWith(tmp_path, roi=(0, 0, 512, 512), binning=1)
    service = EtSTEDTransformService()
    service.load_calibration('cam_to_scan', 'Camera', tmp_path, camera_grid={'roi': (0, 0, 512, 512), 'binning': 1})
    with pytest.raises(ValueError, match='camera roi'):
        service.load_calibration('cam_to_scan', 'Camera', tmp_path, camera_grid={'roi': (64, 0, 256, 256), 'binning': 1})
    with pytest.raises(ValueError, match='camera binning'):
        service.load_calibration('cam_to_scan', 'Camera', tmp_path, camera_grid={'roi': (0, 0, 512, 512), 'binning': 2})


def test_an_unscanned_axis_of_a_scan_file_stays_where_it_is():
    from types import SimpleNamespace
    from imswitch.imcontrol.controller.controllers.EventTriggeredBaseController import EventTriggeredControllerBase

    controller = EventTriggeredControllerBase.__new__(EventTriggeredControllerBase)
    z = SimpleNamespace(axes=['Z'], position={'Z': 1.5})
    controller._master = SimpleNamespace(positionersManager={'Z': z})
    controller._logger = SimpleNamespace(warning=lambda *a: None, info=lambda *a: None)
    analog = {'target_device': ['X', 'Y', 'Z'], 'axis_centerpos': [0.0, 0.0, 7.0]}
    assert controller._holdUnscannedAxes(analog, ['X', 'Y', None]) == ['Z at 1.5']
    assert analog['axis_centerpos'] == [0.0, 0.0, 1.5]


def test_an_event_file_from_a_scan_file_moves_its_start_with_the_event():
    panel = {'ScanStage:target_device': ['X', 'Y'], 'ScanStage:axis_length': [40.0, 40.0],
             'ScanStage:scan_axis_devices': ['X', 'Y'], 'ScanTTL:panel_only': 1}
    analog = {'target_device': ['GX', 'GY'], 'axis_length': [2.0, 2.0], 'axis_centerpos': [3.0, 4.0],
              'axis_startpos': [[-1.0], [-1.0]]}
    controller = _controller(panel, analog, {'Nx': 100})
    controller._scanFileCentres = [0.0, 0.0]
    attrs = controller._eventFileAttributes({'attrs': {}})
    np.testing.assert_allclose(attrs['ScanStage:axis_startpos'], [[2.0], [3.0]])
    assert 'ScanStage:scan_axis_devices' not in attrs        # the panel's devices, not this scan's
    assert 'ScanTTL:panel_only' not in attrs and attrs['ScanTTL:Nx'] == 100


def test_a_scan_panel_that_cannot_be_put_back_is_said():
    panel = _ScanPanel()

    def refuse(_state):
        raise ValueError('warning: something')
    panel.setScanParameters = refuse
    with pytest.raises(RuntimeError, match='could not be put back'):
        _workflow(panel).scan_parameters_from_file('closeup.json')


def test_an_etmonalisa_save_selects_the_file_it_wrote(qtbot, tmp_path):
    from imswitch.imcontrol.view.widgets.EtMonalisaWidget import EtMonalisaWidget

    widget = EtMonalisaWidget.__new__(EtMonalisaWidget)
    from qtpy import QtWidgets
    widget.transformDir = str(tmp_path)
    widget.transformCoefsPar = QtWidgets.QComboBox()
    qtbot.addWidget(widget.transformCoefsPar)
    for name in ('a', 'b', 'c'):
        (tmp_path / f'{name}.csv').write_text('0')
    widget.updateCoordTransformCoeffPar(select='b')
    assert widget.transformCoefs[widget.transformCoefsPar.currentIndex()] == 'b'
