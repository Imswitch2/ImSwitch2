"""A recording's axes and scales are the declared acquisition's, in every place.

The container metadata (OME-XML, OME-NGFF) was built at recording start from
the mode, the frame count and the scan dimensions read by position, while the
payload locator was named at finalize, partly from the layout. Where those
two disagreed the layout was ignored or a ``ValueError`` threw away the
locator. With a layout present both now come from it; the frame-count guess
is the fallback of a recording that has none.
"""
from __future__ import annotations

import importlib
from types import SimpleNamespace

import numpy as np

from imswitch.imcommon.model.acquisition_layout import (
    ACQUISITION_LAYOUT_SCHEMA,
    PAYLOAD_ASSEMBLED_IMAGE,
    PAYLOAD_DETECTOR_FRAME_STREAM,
    AcquisitionLayout,
    AcquisitionLoop,
    RecordedEventSpan,
    encode_acquisition_layout,
)
from imswitch.imcontrol.model.managers.recording_metadata import MODE_SCAN

writer_module = importlib.import_module('imswitch.imcontrol.model.managers.RecordingManager')
RecordingManager = writer_module.RecordingManager
WriterThread = writer_module.WriterThread


class _Detector:
    dtype = np.dtype(np.uint16)
    pixelSizeUm = [9.9, 0.2, 0.1]
    parameters = {}
    isScanDriven = False


class _Detectors:
    def __getitem__(self, name):
        return _Detector()

    def execOnAll(self, func, *, condition=None):
        return {}


def _stream(*loops, spans=None):
    return AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector='Cam', storage_axes=('frame', 'detector_y', 'detector_x'),
        event_loops=tuple(loops), recorded_event_spans=spans,
    )


_Z_PIEZO = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.5, unit='um'))
_EXPERT_RASTER = _stream(AcquisitionLoop('time', 'time', 5),
                         AcquisitionLoop('scan_y', 'scan_y', 8, step=1.0, unit='um'),
                         AcquisitionLoop('scan_x', 'scan_x', 8, step=1.0, unit='um'))
_CAMERA_3D = _stream(AcquisitionLoop('scan_z', 'scan_z', 3, step=2.0, unit='um'),
                     AcquisitionLoop('scan_y', 'scan_y', 4, step=1.0, unit='um'),
                     AcquisitionLoop('scan_x', 'scan_x', 5, step=1.0, unit='um'))


def _meta(layout, n_frames, scan_dims):
    return RecordingManager(_Detectors()).buildOmeMeta(
        'Cam', MODE_SCAN, n_frames, scanDims=scan_dims,
        scanStepSizes=(0.1, 0.1, 9.0), layout=layout)


def _writer(layout, n_frames, mode='scan', scan_dims=(10, 0, 0)):
    writer = WriterThread.__new__(WriterThread)
    writer._attrs = {'Cam': ({'AcquisitionLayout:json': encode_acquisition_layout(layout)}
                             if layout is not None else {})}
    writer._currentFrames = {'Cam': n_frames}
    writer._recordingMode = mode
    writer._scanDims = scan_dims
    writer._scanDrivenDetectors = {'Cam': False}
    writer._filePaths = {'Cam': 'rec_Cam.h5'}
    writer._publicPaths = dict(writer._filePaths)
    return writer


def _locator(writer, stored_shape, wrapper=False):
    info = SimpleNamespace(stored_shape=stored_shape, frame_axis_stored=wrapper, group='Cam')
    return writer._final_payload_locators({'Cam': info})['Cam']


def test_a_z_piezo_on_the_first_designer_axis_is_z_in_the_container_and_the_locator():
    """Scan dims (10, 0, 0) put the 10 positions in Nx, which the frame-count
    guess reads as 'not a Z stack'; the layout says they are Z."""
    meta = _meta(_Z_PIEZO, 10, (10, 0, 0))
    locator = _locator(_writer(_Z_PIEZO, 10), (10, 20, 20))

    assert meta.axes_string == 'ZYX' and locator.axes == 'ZYX'
    assert meta.scale[0] == 2.5                 # the declared step, not the stage's 9.0 or a default


def test_an_expert_camera_program_with_one_scan_z_loop_is_z_not_a_time_series():
    meta = _meta(_Z_PIEZO, 10, (10,))
    assert meta.axes_string == 'ZYX'
    assert _locator(_writer(_Z_PIEZO, 10, scan_dims=(10,)), (10, 20, 20)).axes == 'ZYX'


def test_a_scan_driven_expert_program_over_time_and_a_raster_has_one_name_everywhere():
    """The container said ZYX and the locator TYX, and finalising raised."""
    meta = _meta(_EXPERT_RASTER, 320, (8, 8, 5))
    locator = _locator(_writer(_EXPERT_RASTER, 320, scan_dims=(8, 8, 5)), (320, 20, 20))

    assert meta.axes_string == 'TYX' and locator.axes == 'TYX'
    assert not meta.time_interval_known and meta.scale[0] == 1.0


def test_a_camera_z_stack_stopped_after_one_frame_keeps_z_for_its_stored_frame_axis():
    meta = _meta(_Z_PIEZO, 10, (10, 0, 0))
    locator = _locator(_writer(_Z_PIEZO, 1), (1, 20, 20), wrapper=True)

    assert meta.axes_string == 'ZYX'
    assert locator.axes == 'YX' and locator.stored_axes == 'ZYX'
    assert locator.stored_axes == meta.axes_string      # the container names the wrapper too


def test_sparse_recorded_spans_are_not_named_a_z_stack_with_a_z_step():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.0, unit='um'),
                     AcquisitionLoop('scan_x', 'scan_x', 3, step=1.0, unit='um'),
                     spans=(RecordedEventSpan(start=0, count=9),))
    meta = _meta(layout, 9, (3, 0, 10))
    locator = _locator(_writer(layout, 9, scan_dims=(3, 0, 10)), (9, 20, 20))

    assert meta.axes_string == 'TYX' and locator.axes == 'TYX'
    assert not meta.time_interval_known


def test_a_camera_triggered_at_every_position_of_a_3d_scan_does_not_claim_seconds():
    meta = _meta(_CAMERA_3D, 60, (5, 4, 3))
    locator = _locator(_writer(_CAMERA_3D, 60, scan_dims=(5, 4, 3)), (60, 20, 20))
    ngff = meta.ngff_ome_metadata(ndim=3)['multiscales'][0]['axes'][0]

    assert meta.axes_string == 'TYX' and locator.axes == 'TYX'
    assert ngff['name'] == 't' and ngff['type'] == 'time'
    assert 'unit' not in ngff                    # a sequence is not a clock
    assert not meta.time_interval_known
    assert 'TimeIncrement' not in meta.tiff_metadata()


def test_a_declared_time_interval_stays_a_measured_second_count_in_ngff():
    layout = _stream(AcquisitionLoop('time', 'time', 6, step=0.5, unit='s'))
    meta = _meta(layout, 6, (1, 1, 1))
    ngff = meta.ngff_ome_metadata(ndim=3)['multiscales'][0]

    assert meta.time_interval_known and meta.scale[0] == 0.5
    assert ngff['axes'][0]['unit'] == 'second'


def test_without_a_layout_the_frame_count_still_names_the_axes():
    meta = _meta(None, 10, (1, 1, 10))
    locator = _locator(_writer(None, 10, scan_dims=(1, 1, 10)), (10, 20, 20))

    assert meta.axes_string == 'ZYX' and locator.axes == 'ZYX'


def test_a_layout_that_cannot_name_the_array_falls_back_with_a_warning_and_keeps_the_locator(monkeypatch):
    lines = []
    monkeypatch.setattr(writer_module, 'logger',
                        SimpleNamespace(info=lines.append, warning=lines.append))
    assembled = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_ASSEMBLED_IMAGE,
        detector='Cam', storage_axes=('frame', 'time', 'cycle', 'plane'),
        event_loops=(AcquisitionLoop('time', 'time', 2, storage_axis='time'),
                     AcquisitionLoop('cycle', 'cycle', 3, storage_axis='cycle'),
                     AcquisitionLoop('plane', 'plane', 4, storage_axis='plane')),
    )

    locator = _locator(_writer(assembled, 1, scan_dims=(1, 1, 4)), (1, 2, 3, 4), wrapper=True)

    assert locator.axes and len(locator.axes) == 3
    assert len(lines) == 1 and 'cannot name' in lines[0] and locator.axes in lines[0]
