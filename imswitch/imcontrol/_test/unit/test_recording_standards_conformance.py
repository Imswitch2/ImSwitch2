"""Recordings conform to the standards they claim, and say the same thing in
every format.

One snap, one time series and one scan-driven volume are written through the
real storers as HDF5, Zarr and OME-TIFF, with the attributes a recording
carries (start time, detector, lasers, setup inventory, participants block).
Then:

- the OME-XML of each file validates against the OME 2016-06 schema
  (``ome-types``);
- the Zarr store and each of its image groups validate as OME-Zarr 0.5
  (``yaozarrs``);
- the three formats decode to the same axes, pixel sizes, acquisition date,
  instrument and participants block.

The validators are optional packages: a test that needs a missing one is
skipped with the reason, the comparison of the formats always runs.
"""
import json
import os
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import tifffile
import zarr

from imswitch.imcommon.model import SharedAttributes
from imswitch.imcontrol.model.managers.RecordingManager import (
    HDF5Storer, SaveMode, TiffStorer, ZarrStorer, annotationsFromAttrs,
)
from imswitch.imcontrol.model.managers.recording_metadata import (
    MODE_SCAN, MODE_SNAP, MODE_TIMELAPSE, build_ome_image_meta,
)
from imswitch.imcontrol.model.recording_participants import (
    decode_participants, recording_attrs_for,
)

NS = {'ome': 'http://www.openmicroscopy.org/Schemas/OME/2016-06'}
START = '2026-12-16T10:11:12.250000+00:00'
FORMATS = ('hdf5', 'zarr', 'tiff')
KINDS = ('snap', 'time series', 'scan volume')

INVENTORY = {
    'schema': 1,
    'lasers': {'488': {'managerClass': 'MockLaser', 'wavelength': 488},
               '561': {'managerClass': 'MockLaser', 'wavelength': 561},
               '640': {'managerClass': 'MockLaser', 'wavelength': 640}},
    'detectors': {'Cam': {'model': 'Mock camera'}, 'APD': {'model': 'Mock APD'}},
    'positioners': {}, 'rotators': {}, 'flipMirrors': {}, 'pulseGenerators': {},
    'scan': None,
}

#: What each recording is: its detector, the lasers that are on, the frames
#: handed to the storer and the arguments of its OME metadata.
CASES = {
    'snap': dict(
        detector='Cam', lasers=('488', '561'), rec_mode='Snap',
        frames=(12, 10), pixel_yx=(0.2, 0.1),
        meta=dict(mode=MODE_SNAP, n_frames=1)),
    'time series': dict(
        detector='Cam', lasers=('488',), rec_mode='SpecFrames',
        frames=(4, 12, 10), pixel_yx=(0.2, 0.1),
        meta=dict(mode=MODE_TIMELAPSE, n_frames=4, t_interval_s=0.05)),
    # A point detector delivers a 3D scan as one frame that holds the volume.
    # No laser is switched on in the panel: the scan's pulse scheme fires one.
    'scan volume': dict(
        detector='APD', lasers=(), fired=('640',), rec_mode='ScanOnce',
        frames=(1, 5, 12, 10), pixel_yx=(0.08, 0.06),
        meta=dict(mode=MODE_SCAN, n_frames=2, scan_dims=(10, 12, 5),
                  z_step_um=0.5, scan_driven=True)),
}


class _Detectors:
    def __getitem__(self, name):
        return SimpleNamespace(dtype=np.dtype(np.uint16), pixelSizeUm=[1.0, 0.2, 0.1])


def _attrs(case):
    """The attributes a file of ``case`` is written with: the shared table of
    every device, and the participants block for this detector."""
    shared = {
        'acquisition:start_time': START,
        'acquisition:software_version': 'test',
        'metadata:schema_version': 1,
        'setup:name': 'mock.json', 'setup:hash': 'sha256:abc',
        'setup:inventory': INVENTORY,
        'Detector:Cam:Model': 'Mock camera', 'Detector:APD:Model': 'Mock APD',
    }
    for laser in INVENTORY['lasers']:
        shared[f'Laser:{laser}:Enabled'] = laser in case['lasers']
        shared[f'Laser:{laser}:Value'] = 5.0 if laser in case['lasers'] else 0.0
        shared[f'Laser:{laser}:Units'] = 'mW'
    if case['rec_mode'] == 'ScanOnce':
        shared['ScanTTL:target_device'] = list(INVENTORY['lasers'])
        shared['ScanTTL:linestep_enable'] = {
            laser: [laser in case.get('fired', ())] for laser in INVENTORY['lasers']}
    return recording_attrs_for(shared, case['detector'], rec_mode=case['rec_mode'],
                               scan_ran=case['rec_mode'] == 'ScanOnce')


def _record(folder, kind, fmt):
    """Write ``kind`` as ``fmt`` through the real storer; returns the path."""
    case = CASES[kind]
    detector = case['detector']
    attrs = _attrs(case)
    frames = np.arange(int(np.prod(case['frames'])), dtype=np.uint16).reshape(
        case['frames'])
    storerClass, snapName, streamName = {
        'hdf5': (HDF5Storer, f'rec_{detector}.h5', 'rec.hdf5'),
        'zarr': (ZarrStorer, 'rec.zarr', 'rec.zarr'),
        'tiff': (TiffStorer, f'rec_{detector}.ome.tiff', f'rec_{detector}.ome.tiff'),
    }[fmt]
    storer = storerClass(str(folder / 'rec'), _Detectors())
    storer.omeMeta = {detector: build_ome_image_meta(
        detector, pixel_size_yx_um=case['pixel_yx'], dtype=np.uint16,
        annotations=annotationsFromAttrs(attrs), **case['meta'])}

    if kind == 'snap':
        storer.snap({detector: frames}, {detector: dict(attrs)})
        return str(folder / snapName)

    path = str(folder / streamName)
    storer.openStream({detector: path}, [detector], {detector: frames.shape[1:]},
                      {detector: dict(attrs)}, singleMultiDetectorFile=False,
                      singleLapseFile=False, saveMode=SaveMode.Disk)
    storer.writeFrames(detector, frames)
    storer.finalizeStream({detector: len(frames)}, {detector: path}, None,
                          SaveMode.Disk)
    return path


@pytest.fixture(scope='module')
def recorded(tmp_path_factory):
    """``{(kind, format): path}`` of the nine recordings."""
    paths = {}
    for kind in KINDS:
        for fmt in FORMATS:
            folder = tmp_path_factory.mktemp(f'{kind.replace(" ", "_")}_{fmt}')
            paths[kind, fmt] = _record(folder, kind, fmt)
    return paths


# ---- reading a file back ---------------------------------------------------

def _ome_xml(path, fmt, detector):
    if fmt == 'tiff':
        with tifffile.TiffFile(path) as file:
            return file.ome_metadata
    if fmt == 'hdf5':
        with h5py.File(path, 'r') as file:
            return file[detector].attrs['ome_xml']
    with open(os.path.join(path, 'OME', 'METADATA.ome.xml'), encoding='utf-8') as file:
        return file.read()


def _logical(axes, shape, scales):
    """Axes and sizes without the one-position axes a container adds (HDF5
    and Zarr always store a leading frame axis, an OME-TIFF does not), and
    the scale of each axis that is left."""
    kept = [(str(axis).upper(), int(size)) for axis, size in zip(axes, shape)
            if int(size) > 1]
    return (dict(kept),
            {axis: round(float(scales[axis]), 9) for axis, _size in kept
             if axis in scales})


def _typed_fields(xml):
    """The typed OME fields of the one image of ``xml``."""
    root = ET.fromstring(xml)
    image = root.find('ome:Image', NS)
    pixels = image.find('ome:Pixels', NS)
    instrument = root.find('ome:Instrument', NS)
    lasers = [] if instrument is None else instrument.findall('ome:Laser', NS)
    detector = None if instrument is None else instrument.find('ome:Detector', NS)
    channel = pixels.find('ome:Channel', NS)
    source = channel.find('ome:LightSourceSettings', NS)
    settings = channel.find('ome:DetectorSettings', NS)
    reference = image.find('ome:InstrumentRef', NS)
    date = image.find('ome:AcquisitionDate', NS)
    return {
        'name': image.get('Name'),
        'acquisition_date': None if date is None else date.text,
        'instrument': {
            'referenced_by_image': (
                reference is not None and instrument is not None
                and reference.get('ID') == instrument.get('ID')),
            'detector_model': None if detector is None else detector.get('Model'),
            'channel_refers_to_detector': (
                settings is not None and detector is not None
                and settings.get('ID') == detector.get('ID')),
            'laser_wavelengths_nm': [
                (float(laser.get('Wavelength')), laser.get('WavelengthUnit'))
                for laser in lasers],
            'channel_laser': None if source is None else [
                laser.get('ID') for laser in lasers].index(source.get('ID')),
        },
        'physical': {
            'X': float(pixels.get('PhysicalSizeX')), 'Y': float(pixels.get('PhysicalSizeY')),
            'Z': (float(pixels.get('PhysicalSizeZ'))
                  if pixels.get('PhysicalSizeZ') else None),
            'T': (float(pixels.get('TimeIncrement'))
                  if pixels.get('TimeIncrement') else None),
        },
        'sizes': {axis: int(pixels.get(f'Size{axis}')) for axis in 'XYZCT'},
        'map': {m.get('K'): m.text for m in root.iterfind('.//ome:MapAnnotation//ome:M', NS)},
    }


def _decode(path, fmt, detector):
    """What a reader of ``fmt`` learns about the recording, from the
    format's own metadata and from its OME-XML."""
    typed = _typed_fields(_ome_xml(path, fmt, detector))
    xmlScales = {axis: value for axis, value in typed['physical'].items()
                 if value is not None}
    if fmt == 'hdf5':
        with h5py.File(path, 'r') as file:
            data = file[detector]['data']
            z, y, x = (float(v) for v in data.attrs['element_size_um'])
            # HDF5 has no time scale of its own: that one is in its OME-XML.
            axes, scales = _logical(
                data.attrs['axes'], data.shape,
                {**xmlScales, 'Z': z, 'Y': y, 'X': x})
            participants = decode_participants(
                SharedAttributes.fromHDF5File(file, detector))
    elif fmt == 'zarr':
        root = zarr.open(path, mode='r')
        image = dict(root[detector].attrs)['ome']['multiscales'][0]
        names = [axis['name'].upper() for axis in image['axes']]
        scale = image['datasets'][0]['coordinateTransformations'][0]['scale']
        axes, scales = _logical(names, root[detector]['data'].shape,
                                dict(zip(names, scale)))
        participants = decode_participants(
            SharedAttributes.fromZarrStore(root, detector))
    else:
        with tifffile.TiffFile(path) as file:
            series = file.series[0]
            axes, scales = _logical(series.axes, series.shape, xmlScales)
        participants = decode_participants(typed['map'])
    return {
        'axes': axes,
        'scales': scales,
        'ome sizes': {axis: size for axis, size in typed['sizes'].items() if size > 1},
        'ome scales': {axis: round(value, 9) for axis, value in xmlScales.items()},
        'name': typed['name'],
        'acquisition_date': typed['acquisition_date'],
        'instrument': typed['instrument'],
        'participants': participants,
    }


# ---- the standards ---------------------------------------------------------

@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('kind', KINDS)
def test_the_ome_xml_of_a_recording_validates_against_the_ome_schema(
        recorded, kind, fmt):
    ome_types = pytest.importorskip(
        'ome_types',
        reason='ome-types is not installed: the OME-XML cannot be validated')
    xml = _ome_xml(recorded[kind, fmt], fmt, CASES[kind]['detector'])
    ome_types.validate_xml(xml)
    document = ome_types.from_xml(xml)
    assert [image.name for image in document.images] == [CASES[kind]['detector']]


@pytest.mark.parametrize('kind', KINDS)
def test_a_zarr_store_and_each_image_group_validate_as_ome_zarr_0_5(recorded, kind):
    yaozarrs = pytest.importorskip(
        'yaozarrs',
        reason='yaozarrs is not installed: the OME-Zarr store cannot be validated')
    path = recorded[kind, 'zarr']
    detector = CASES[kind]['detector']
    yaozarrs.validate_zarr_store(path)
    yaozarrs.validate_zarr_store(os.path.join(path, detector))

    root = zarr.open(path, mode='r')
    assert dict(root.attrs)['ome'] == {'version': '0.5', 'bioformats2raw.layout': 3}
    assert dict(root['OME'].attrs)['ome'] == {'version': '0.5', 'series': [detector]}
    assert dict(root[detector].attrs)['ome']['version'] == '0.5'


@pytest.mark.parametrize('fmt', ('hdf5', 'zarr'))
@pytest.mark.parametrize('kind', KINDS)
def test_only_an_ome_tiff_describes_tiff_planes(recorded, kind, fmt):
    detector = CASES[kind]['detector']
    xml = _ome_xml(recorded[kind, fmt], fmt, detector)
    assert 'TiffData' not in xml and 'tifffile' not in xml
    assert '<MetadataOnly' in xml
    assert '<TiffData' in _ome_xml(recorded[kind, 'tiff'], 'tiff', detector)


# ---- the same content in every format --------------------------------------

@pytest.mark.parametrize('kind', KINDS)
def test_all_three_formats_decode_to_the_same_axes_sizes_date_instrument_and_participants(
        recorded, kind):
    detector = CASES[kind]['detector']
    decoded = {fmt: _decode(recorded[kind, fmt], fmt, detector) for fmt in FORMATS}
    for field in decoded['hdf5']:
        assert decoded['zarr'][field] == decoded['hdf5'][field], (field, 'zarr')
        assert decoded['tiff'][field] == decoded['hdf5'][field], (field, 'tiff')


EXPECTED = {
    'snap': dict(
        axes={'Y': 12, 'X': 10}, scales={'Y': 0.2, 'X': 0.1},
        lasers=[(488.0, 'nm'), (561.0, 'nm')], channel_laser=None,
        model='Mock camera', participants=['488', '561']),
    'time series': dict(
        axes={'T': 4, 'Y': 12, 'X': 10}, scales={'T': 0.05, 'Y': 0.2, 'X': 0.1},
        lasers=[(488.0, 'nm')], channel_laser=0,
        model='Mock camera', participants=['488']),
    'scan volume': dict(
        axes={'Z': 5, 'Y': 12, 'X': 10}, scales={'Z': 0.5, 'Y': 0.08, 'X': 0.06},
        lasers=[(640.0, 'nm')], channel_laser=0,
        model='Mock APD', participants=['640']),
}


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('kind', KINDS)
def test_a_recording_decodes_to_what_was_recorded(recorded, kind, fmt):
    """The formats agreeing is not enough: they must agree on the truth."""
    expected = EXPECTED[kind]
    detector = CASES[kind]['detector']
    decoded = _decode(recorded[kind, fmt], fmt, detector)

    assert decoded['axes'] == expected['axes']
    assert decoded['ome sizes'] == expected['axes']
    assert decoded['scales'] == expected['scales']
    assert {axis: decoded['ome scales'][axis] for axis in expected['scales']} == (
        expected['scales'])
    assert decoded['name'] == detector
    assert decoded['acquisition_date'] == START
    assert decoded['instrument'] == {
        'referenced_by_image': True,
        'detector_model': expected['model'],
        'channel_refers_to_detector': True,
        # Only the lasers of the participants block, with the wavelength the
        # setup declares; the lasers that were off are not listed.
        'laser_wavelengths_nm': expected['lasers'],
        # One light source per channel in OME: none is picked among several.
        'channel_laser': expected['channel_laser'],
    }
    participants = decoded['participants']
    assert participants['schema'] == 'imswitch.recording-participants/1'
    assert participants['detector'] == detector
    assert [laser['name'] for laser in participants['lasers']] == expected['participants']


@pytest.mark.parametrize('fmt', FORMATS)
def test_a_one_frame_axis_carries_no_time_increment(recorded, fmt):
    """The frame axis around a scan volume or a snap is not a time series."""
    for kind in ('snap', 'scan volume'):
        xml = _ome_xml(recorded[kind, fmt], fmt, CASES[kind]['detector'])
        assert 'TimeIncrement' not in xml


def test_the_untyped_map_annotation_of_an_ome_tiff_still_holds_every_attribute(recorded):
    typed = _typed_fields(_ome_xml(recorded['time series', 'tiff'], 'tiff', 'Cam'))
    pairs = typed['map']
    assert pairs['acquisition:start_time'] == START
    assert pairs['Laser:561:Enabled'] == 'false'
    assert json.loads(pairs['setup:inventory'])['lasers']['488']['wavelength'] == 488
    assert pairs['Participants:schema'] == 'imswitch.recording-participants/1'
