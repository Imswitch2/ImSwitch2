"""Axes of a point detector's recording, from layouts the Expert program builds.

The layouts here are not hand-made: they come from
``build_program_layouts`` for a real program, so what the recorder names is
what a real scan declares. A time loop must stay ``T`` -- never ``C`` or ``Z``
-- in the container and in the payload locator, the writer's one-frame wrapper
must never take a declared letter, and what the layout does not declare is
written as unknown.
"""
from __future__ import annotations

import importlib
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.model.acquisition_layout import encode_acquisition_layout
from imswitch.imcommon.model.ome_from_layout import axes_from_layout
from imswitch.imcontrol.controller.controllers._acquisition_layout_source import (
    build_program_layouts,
)
from imswitch.imcontrol.model.scan_program import DeviceDrive, Loop, Motion
from imswitch.imcontrol.model.scan_program import presets

from .test_scan_program_expert_model import CHANNELS, NIDAQ, RASTER

RM = importlib.import_module('imswitch.imcontrol.model.managers.RecordingManager')

_RASTER = presets.make('raster', RASTER)
_Y, _X = _RASTER.loops


def _layout(loops, extra_drives=()):
    program = replace(_RASTER, loops=loops, drives=_RASTER.drives + tuple(extra_drives))
    compiled = NIDAQ.compile(program, CHANNELS)
    return build_program_layouts(program, compiled.schedule, ['APD'], scan_source='x',
                                 scan_driven_detectors=['APD'])['APD']


_Z_DRIVE = DeviceDrive('RO', weights_um={'z': 1.5},
                       motion=Motion(origin='absolute', restore='first'))


class _Detector:
    dtype = np.dtype(np.uint16)
    pixelSizeUm = [9.9, 0.2, 0.2]
    parameters = {}
    isScanDriven = True


class _Detectors:
    def __getitem__(self, name):
        return _Detector()

    def execOnAll(self, func, *, condition=None):
        return {}


def _container(layout, scan_dims):
    meta = RM.RecordingManager(_Detectors()).buildOmeMeta(
        'APD', 'scan', 2, scanDims=scan_dims, scanStepSizes=(0.5, 0.25, 0), layout=layout)
    return meta, meta.padded_to(len(layout.storage_axes))


def _locator(layout, stored_shape, meta):
    writer = RM.WriterThread.__new__(RM.WriterThread)
    writer._attrs = {'APD': {'AcquisitionLayout:json': encode_acquisition_layout(layout)}}
    writer._storer = SimpleNamespace(omeMeta={'APD': meta})
    writer._currentFrames = {'APD': 1}
    writer._recordingMode = 'scan'
    writer._scanDims = (4, 3, 1)
    writer._scanDrivenDetectors = {'APD': True}
    writer._publicPaths = {'APD': 'rec_APD.h5'}
    writer._plannedFrames = {'APD': 1}
    info = SimpleNamespace(stored_shape=stored_shape, frame_axis_stored=True, group='APD')
    return writer._final_payload_locators({'APD': info})['APD'], writer


def test_a_time_loop_over_a_raster_stays_t_in_the_container_and_the_locator():
    layout = _layout((Loop('t', 'time', 3), _Y, _X))
    assert layout.storage_axes == ('frame', 'time', 'scan_y', 'scan_x')

    meta, container = _container(layout, (4, 3, 1))
    locator, _ = _locator(layout, (1, 3, 3, 4), meta)

    assert 'TYX' in container.axes_string and container.axes_string.count('T') == 1
    assert container.axes_string[1:] == 'TYX'          # the wrapper leads, never renames
    assert locator.axes == 'TYX' and locator.stored_axes == container.axes_string
    assert meta.annotations['Axes:source'] == 'layout'
    assert not meta.time_interval_known                # the program declares no interval
    assert meta.annotations['Axes:t_step_source'] == 'unknown'
    assert container.scale[-2:] == [0.25, 0.5]           # the raster's own steps


def test_a_time_loop_over_a_raster_with_a_z_scan_keeps_t_and_z_and_the_declared_z_step():
    layout = _layout((Loop('t', 'time', 2), Loop('z', 'scan_z', 3), _Y, _X), [_Z_DRIVE])
    assert layout.storage_axes == ('frame', 'time', 'scan_z', 'scan_y', 'scan_x')

    meta, container = _container(layout, (4, 3, 3))
    locator, _ = _locator(layout, (1, 2, 3, 3, 4), meta)

    assert container.axes_string[1:] == 'TZYX' and locator.axes == 'TZYX'
    assert container.scale[container.axes_string.index('Z')] == 1.5
    assert meta.annotations['Axes:z_step_source'] == 'layout:scan_z.step'
    assert meta.z_step_known


def test_a_z_loop_without_a_declared_step_writes_no_z_size_and_says_unknown():
    layout = _layout((Loop('z', 'scan_z', 3), _Y, _X))

    meta, container = _container(layout, (4, 3, 3))

    assert container.axes_string == 'TZYX'
    assert not meta.z_step_known and 'PhysicalSizeZ' not in container.tiff_metadata()
    assert meta.annotations['Axes:z_step_source'] == 'unknown'
    assert 'unit' not in container.ngff_ome_metadata(ndim=4)['multiscales'][0]['axes'][1]


def test_a_condition_loop_over_a_raster_is_c_after_the_wrapper():
    layout = _layout((Loop('ph', 'condition', 2), _Y, _X))
    assert layout.storage_axes == ('frame', 'condition', 'scan_y', 'scan_x')

    meta, container = _container(layout, (4, 3, 1))
    locator, _ = _locator(layout, (1, 2, 3, 4), meta)

    assert container.axes_string == 'TCYX' and locator.axes == 'CYX'


def test_a_time_loop_with_a_condition_loop_is_unresolved_never_c_or_z_for_time(caplog):
    layout = _layout((Loop('t', 'time', 3), Loop('ph', 'condition', 2), _Y, _X))
    assert layout.storage_axes == ('frame', 'condition', 'time', 'scan_y', 'scan_x')
    assert axes_from_layout(layout, 2) is None          # C before T is not OME order

    meta, _ = _container(layout, (4, 3, 1))
    locator, writer = _locator(layout, (1, 2, 3, 3, 4), meta)

    assert meta.annotations['Axes:source'] == 'unresolved'
    assert locator.axes == '' and locator.stored_shape == (1, 2, 3, 3, 4)
    assert writer._attrs['APD']['Axes:source'] == 'unresolved'


@pytest.mark.parametrize('storage', [
    ('frame', 'scan_z', 'condition', 'scan_y', 'scan_x'),
])
def test_axes_out_of_ome_order_are_not_reordered(storage):
    layout = _layout((Loop('ph', 'condition', 2), Loop('z', 'scan_z', 2), _Y, _X))
    out_of_order = replace(layout, storage_axes=storage, event_loops=tuple(
        replace(loop, storage_axis=loop.kind) for loop in layout.event_loops))
    assert axes_from_layout(out_of_order, 2) is None
