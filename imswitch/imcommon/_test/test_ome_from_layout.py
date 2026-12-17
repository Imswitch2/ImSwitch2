"""The axes and scales of a recording follow from its declared acquisition."""
from __future__ import annotations

import pytest

from imswitch.imcommon.model.acquisition_layout import (
    ACQUISITION_LAYOUT_SCHEMA,
    PAYLOAD_ASSEMBLED_IMAGE,
    PAYLOAD_DETECTOR_FRAME_STREAM,
    AcquisitionLayout,
    AcquisitionLoop,
    RecordedEventSpan,
)
from imswitch.imcommon.model.ome_from_layout import axes_from_layout, layout_stored_rank

_FRAME_STORAGE = ('frame', 'detector_y', 'detector_x')


def _stream(*loops, spans=None, storage=_FRAME_STORAGE):
    return AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector='Cam', storage_axes=storage, event_loops=tuple(loops),
        recorded_event_spans=spans,
    )


def _assembled(storage, *loops):
    return AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA, payload_kind=PAYLOAD_ASSEMBLED_IMAGE,
        detector='APD', storage_axes=storage, event_loops=tuple(loops),
    )


def test_a_z_piezo_on_the_first_designer_axis_names_its_frames_z_with_the_declared_step():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.5, unit='um'))
    axes = axes_from_layout(layout, 10, 3)
    assert axes.letters == 'ZYX'
    assert axes.steps == (2.5,) and axes.sources == ('layout:scan_z.step',)


def test_an_expert_program_with_one_scan_z_loop_names_its_frames_z_not_t():
    layout = _stream(AcquisitionLoop('z', 'scan_z', 10, step=0.5, unit='um',
                                     device='Piezo'))
    axes = axes_from_layout(layout, 10, 3)
    assert axes.letters == 'ZYX' and axes.steps == (0.5,)


def test_a_scan_driven_expert_program_over_time_and_a_raster_is_a_sequence_of_frames():
    layout = _stream(AcquisitionLoop('time', 'time', 5),
                     AcquisitionLoop('scan_y', 'scan_y', 8, step=1.0, unit='um'),
                     AcquisitionLoop('scan_x', 'scan_x', 8, step=1.0, unit='um'))
    axes = axes_from_layout(layout, 320, 3)
    assert axes.letters == 'TYX'
    assert axes.steps == (None,) and axes.sources == ('unknown',)
    assert axes.frame_loops == ('time', 'scan_y', 'scan_x')


def test_a_camera_z_stack_stopped_after_one_frame_drops_the_wrapper_and_keeps_z_when_stored():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.0, unit='um'))
    assert axes_from_layout(layout, 1, 2).letters == 'YX'
    stored = axes_from_layout(layout, 2, 3)         # the container's view of the wrapper
    assert stored.letters == 'ZYX' and stored.steps == (2.0,)


def test_a_sparse_selection_of_positions_does_not_claim_a_regular_z_step():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.0, unit='um'),
                     spans=(RecordedEventSpan(start=0, count=3, stride=3),))
    axes = axes_from_layout(layout, 3, 3)
    assert axes.letters == 'ZYX'
    assert axes.steps == (None,) and axes.sources == ('unknown',)


def test_nine_recorded_frames_of_three_z_times_three_x_are_not_named_a_z_stack():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.0, unit='um'),
                     AcquisitionLoop('scan_x', 'scan_x', 3, step=1.0, unit='um'),
                     spans=(RecordedEventSpan(start=0, count=9),))
    axes = axes_from_layout(layout, 9, 3)
    assert axes.letters == 'TYX' and axes.steps == (None,)
    assert axes.frame_loops == ('scan_z', 'scan_x')


def test_a_camera_triggered_at_every_position_of_a_3d_scan_is_a_sequence_never_z():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 3, step=2.0, unit='um'),
                     AcquisitionLoop('scan_y', 'scan_y', 4, step=1.0, unit='um'),
                     AcquisitionLoop('scan_x', 'scan_x', 5, step=1.0, unit='um'))
    axes = axes_from_layout(layout, 60, 3)
    assert axes.letters == 'TYX' and axes.steps == (None,)
    assert axes.frame_loops == ('scan_z', 'scan_y', 'scan_x')


@pytest.mark.parametrize('kind', ['repeat', 'cycle', 'tcspc_bin'])
def test_a_frame_axis_that_only_repeats_is_a_sequence_with_no_interval(kind):
    layout = _stream(AcquisitionLoop('r', kind, 4, step=1.0, unit='s'))
    axes = axes_from_layout(layout, 4, 3)
    assert axes.letters == 'TYX' and axes.steps == (None,)
    assert axes.frame_loops == ('r',)


def test_a_time_loop_declares_an_interval_only_when_its_step_is_in_seconds():
    seconds = _stream(AcquisitionLoop('time', 'time', 6, step=0.5, unit='s'))
    millis = _stream(AcquisitionLoop('time', 'time', 6, step=250.0, unit='ms'))
    undeclared = _stream(AcquisitionLoop('time', 'time', 6, step=3.0, unit='um'))
    assert axes_from_layout(seconds, 6, 3).steps == (0.5,)
    assert axes_from_layout(millis, 6, 3).steps == (0.25,)
    assert axes_from_layout(undeclared, 6, 3).steps == (None,)


def test_a_condition_loop_over_frames_is_a_channel_axis_without_a_step():
    layout = _stream(AcquisitionLoop('c', 'condition', 3, labels=('a', 'b', 'c')))
    axes = axes_from_layout(layout, 3, 3)
    assert axes.letters == 'CYX' and axes.steps == (None,)


def test_a_point_detectors_assembled_volume_takes_its_z_step_and_a_sequence_wrapper():
    layout = _assembled(
        ('frame', 'scan_z', 'scan_y', 'scan_x'),
        AcquisitionLoop('scan_z', 'scan_z', 5, step=1.5, unit='um', storage_axis='scan_z'),
        AcquisitionLoop('scan_y', 'scan_y', 16, step=0.1, unit='um', storage_axis='scan_y'),
        AcquisitionLoop('scan_x', 'scan_x', 16, step=0.1, unit='um', storage_axis='scan_x'))
    one_frame = axes_from_layout(layout, 1, 3)
    assert one_frame.letters == 'ZYX' and one_frame.steps == (1.5,)
    stored = axes_from_layout(layout, 2, 4)
    assert stored.letters == 'TZYX' and stored.steps == (None, 1.5)
    assert layout_stored_rank(layout, 1) == 3 and layout_stored_rank(layout, 2) == 4


def test_a_storage_axis_without_an_ome_letter_leaves_the_naming_to_the_caller():
    layout = _assembled(('frame', 'time', 'cycle', 'plane'),
                        AcquisitionLoop('time', 'time', 2, storage_axis='time'),
                        AcquisitionLoop('cycle', 'cycle', 3, storage_axis='cycle'),
                        AcquisitionLoop('plane', 'plane', 4, storage_axis='plane'))
    assert axes_from_layout(layout, 1, 3) is None
    assert axes_from_layout(None, 1, 2) is None


def test_a_rank_the_layout_does_not_account_for_gives_no_axes():
    layout = _stream(AcquisitionLoop('scan_z', 'scan_z', 10, step=2.0, unit='um'))
    assert axes_from_layout(layout, 10, 4) is None
