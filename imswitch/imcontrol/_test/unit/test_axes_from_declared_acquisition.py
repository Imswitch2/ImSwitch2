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
import pytest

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


def test_a_layout_that_cannot_name_the_array_locates_it_without_axes_and_says_unresolved(monkeypatch):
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
    writer = _writer(assembled, 1, scan_dims=(1, 1, 4))

    locator = _locator(writer, (1, 2, 3, 4), wrapper=True)

    assert locator.axes == '' and locator.stored_axes == ''     # no guess
    assert locator.stored_shape == (1, 2, 3, 4)                  # still located
    assert len(lines) == 1 and 'cannot name' in lines[0]
    assert writer._attrs['Cam']['Axes:source'] == 'unresolved'


def test_a_malformed_layout_does_not_stop_the_locator(monkeypatch):
    monkeypatch.setattr(writer_module, 'logger',
                        SimpleNamespace(info=lambda *_: None, warning=lambda *_: None))
    writer = _writer(None, 3)
    writer._declared_layout = lambda name: _stream(
        AcquisitionLoop('scan_z', 'scan_z', 'many'))      # cannot even be encoded

    locator = _locator(writer, (3, 8, 8))

    assert locator.axes == '' and locator.stored_shape == (3, 8, 8)


def test_a_payload_whose_guess_raises_is_located_without_axes(monkeypatch):
    monkeypatch.setattr(writer_module, 'logger',
                        SimpleNamespace(info=lambda *_: None, warning=lambda *_: None))
    writer = _writer(None, 3)
    writer._logical_axes = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('no'))

    locator = _locator(writer, (3, 8, 8))

    assert locator.axes == '' and locator.stored_shape == (3, 8, 8)


# ---------------------------------------------------------------------------
# What the layout does not declare is unknown, and the file says so
# ---------------------------------------------------------------------------

def _z_stack(count=5, **loop):
    return _stream(AcquisitionLoop('scan_z', 'scan_z', count, **loop))


def test_a_z_step_the_layout_does_not_declare_is_left_out_not_written_as_one_micrometre():
    meta = _meta(_z_stack(), 5, (1, 1, 5))
    md = meta.tiff_metadata()

    assert meta.axes_string == 'ZYX' and not meta.z_step_known
    assert 'PhysicalSizeZ' not in md and 'PhysicalSizeY' in md
    assert meta.annotations['Axes:z_step_source'] == 'unknown'
    assert 'unit' not in meta.ngff_ome_metadata(ndim=3)['multiscales'][0]['axes'][0]
    assert meta.ngff_ome_metadata(ndim=3)['multiscales'][0]['datasets'][0][
        'coordinateTransformations'][0]['scale'][0] == 1.0          # NGFF's placeholder


def test_a_declared_z_step_is_written_and_its_source_named():
    meta = _meta(_z_stack(step=100.0, unit='nm'), 5, (1, 1, 5))

    assert meta.z_step_known and meta.tiff_metadata()['PhysicalSizeZ'] == 0.1
    assert meta.annotations['Axes:z_step_source'] == 'layout:scan_z.step'


def test_every_third_position_of_a_z_scan_claims_three_times_the_step():
    layout = _z_stack(10, step=2.0, unit='um')
    layout = AcquisitionLayout(
        schema=layout.schema, payload_kind=layout.payload_kind, detector='Cam',
        storage_axes=layout.storage_axes, event_loops=layout.event_loops,
        recorded_event_spans=(RecordedEventSpan(0, 3, stride=3),))
    assert _meta(layout, 3, (1, 1, 3)).tiff_metadata()['PhysicalSizeZ'] == 6.0


def test_an_irregular_selection_of_z_positions_claims_no_step():
    layout = _z_stack(10, step=2.0, unit='um')
    layout = AcquisitionLayout(
        schema=layout.schema, payload_kind=layout.payload_kind, detector='Cam',
        storage_axes=layout.storage_axes, event_loops=layout.event_loops,
        recorded_event_spans=(RecordedEventSpan(0, 2), RecordedEventSpan(5, 2)))
    meta = _meta(layout, 4, (1, 1, 4))
    assert 'PhysicalSizeZ' not in meta.tiff_metadata()
    assert meta.annotations['Axes:z_step_source'] == 'unknown'


def test_an_assembled_images_pixel_size_is_the_layouts_scan_step_where_declared():
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_ASSEMBLED_IMAGE,
        detector='Cam', storage_axes=('frame', 'scan_y', 'scan_x'),
        event_loops=(AcquisitionLoop('scan_y', 'scan_y', 4, step=0.5, unit='um',
                                     storage_axis='scan_y'),
                     AcquisitionLoop('scan_x', 'scan_x', 6, step=250.0, unit='nm',
                                     storage_axis='scan_x')))
    meta = _meta(layout, 2, (6, 4, 1))             # the scan controller says 0.1 um
    by_axis = dict(zip(meta.axes_string, meta.scale))

    assert by_axis['Y'] == 0.5 and by_axis['X'] == 0.25
    assert meta.annotations['Axes:x_step_source'] == 'layout:scan_x.step'


def test_a_recording_without_a_layout_says_frame_count_and_a_layout_that_cannot_says_unresolved():
    manager = RecordingManager(_Detectors())
    assert _meta(None, 4, (1, 1, 4)).annotations['Axes:source'] == 'frame-count'
    bad = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector='Cam', storage_axes=('frame', 'tile', 'detector_y', 'detector_x'),
        event_loops=(AcquisitionLoop('c', 'cycle', 3),))
    assert manager.buildOmeMeta('Cam', MODE_SCAN, 3, layout=bad).annotations[
        'Axes:source'] == 'unresolved'
    assert _meta(_Z_PIEZO, 10, (10, 0, 0)).annotations['Axes:source'] == 'layout'


def test_a_snap_says_its_axes_came_from_the_frame_count():
    from imswitch.imcontrol.model.managers.RecordingManager import withAxesAttrs
    manager = RecordingManager(_Detectors())
    meta = {'Cam': manager.buildOmeMeta('Cam', 'snap', 1)}

    merged = withAxesAttrs({'Cam': {'x': 1}}, meta)

    assert merged['Cam']['Axes:source'] == 'frame-count' and merged['Cam']['x'] == 1
    assert withAxesAttrs(None, meta)['Cam']['Axes:source'] == 'frame-count'


def test_a_saved_acquisition_names_its_axes_from_its_layout():
    from imswitch.imcontrol.model.workflows.acquisition_output import acquisition_description
    xml = acquisition_description(np.zeros((10, 8, 8), np.uint16), layout=_Z_PIEZO, name='a')

    assert 'DimensionOrder' in xml and 'SizeZ="10"' in xml
    assert 'layout' in xml and 'layout:scan_z.step' in xml


def test_the_metadata_a_layout_gives_is_valid_ome_xml_and_ome_zarr():
    ome_types = pytest.importorskip('ome_types')
    yaozarrs = pytest.importorskip('yaozarrs')
    from imswitch.imcontrol.model.managers import recording_metadata as rmd

    for layout, shape in ((_Z_PIEZO, (10, 8, 8)), (_z_stack(), (5, 8, 8)),
                          (_stream(AcquisitionLoop('c', 'condition', 3)), (3, 8, 8))):
        meta = _meta(layout, shape[0], (1, 1, shape[0]))
        ome_types.from_xml(rmd.build_ome_xml(meta, shape))
        ngff = meta.ngff_ome_metadata(path='0', ndim=3)
        yaozarrs.validate_ome_object({'version': '0.5', **ngff} if 'multiscales' in ngff
                                     else ngff)
