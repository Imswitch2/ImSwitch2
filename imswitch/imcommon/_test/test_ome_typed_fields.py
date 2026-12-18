"""The typed OME fields of a recorded image: acquisition date, image name,
instrument (detector, lasers) and the channel's references to them.

Qt-free: plain attribute dicts in, OME-XML out. Schema validation runs where
``ome_types`` is installed and is skipped otherwise."""

import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from imswitch.imcommon.model.ome_metadata import (
    CONTAINER_HDF5,
    CONTAINER_ZARR,
    OmeAxis,
    OmeImageMeta,
    OmeInstrument,
    OmeLaser,
    build_ome_xml,
    merge_ome_xml,
    ome_xml_image_count,
    typed_ome_fields,
    xsd_datetime,
)

NS = {'ome': 'http://www.openmicroscopy.org/Schemas/OME/2016-06'}
START = '2026-12-16T10:11:12.123456+00:00'


def _attrs(**extra):
    attrs = {
        'acquisition:start_time': START,
        'Detector:APD:Model': 'Mock APD',
        'Detector:Camera:Model': 'Mock camera',
        'Laser:488:Enabled': True,
        'Laser:561:Enabled': False,
        'setup:inventory': json.dumps({
            'lasers': {'488': {'wavelength': 488}, '561': {'wavelength': 561.5},
                       'LED': {'wavelength': None}},
            'detectors': {'APD': {'model': 'inventory APD'},
                          'PMT': {'model': 'inventory PMT'}},
        }),
    }
    attrs.update(extra)
    return attrs


def _participants(*lasers):
    return {'schema': 'imswitch.recording-participants/1', 'detector': 'APD',
            'lasers': [{'name': name, 'enabled': True} for name in lasers]}


def _meta(fields=None, **kwargs):
    fields = fields or {}
    return OmeImageMeta(
        'APD',
        [OmeAxis('z', 'space', 'µm'), OmeAxis('y', 'space', 'µm'),
         OmeAxis('x', 'space', 'µm')],
        [0.5, 0.1, 0.1], dtype=np.dtype('uint16'),
        acquisition_time=fields.get('acquisition_time'),
        instrument=fields.get('instrument'), **kwargs)


def _root(xml):
    return ET.fromstring(xml)


def _validate(xml):
    ome_types = pytest.importorskip(
        'ome_types', reason='ome-types is needed to validate OME-XML')
    ome_types.validate_xml(xml)
    return ome_types.from_xml(xml)


# ---- typed_ome_fields ------------------------------------------------------

def test_the_start_time_of_the_recording_becomes_the_acquisition_time():
    assert typed_ome_fields('APD', _attrs())['acquisition_time'] == START


def test_a_start_time_that_is_not_a_date_gives_no_acquisition_time():
    fields = typed_ome_fields('APD', _attrs(**{'acquisition:start_time': 'soon'}))
    assert fields['acquisition_time'] is None
    assert xsd_datetime(None) is None and xsd_datetime('') is None
    assert xsd_datetime(START.encode()) == START


def test_the_detector_model_is_the_one_the_detector_published():
    fields = typed_ome_fields('APD', _attrs(), _participants())
    assert fields['instrument'].detector_model == 'Mock APD'


def test_the_detector_model_falls_back_to_the_setup_inventory():
    fields = typed_ome_fields('PMT', _attrs(), _participants())
    assert fields['instrument'].detector_model == 'inventory PMT'


def test_only_the_lasers_of_the_participants_block_are_listed_in_its_order():
    fields = typed_ome_fields('APD', _attrs(), _participants('561', '488'))
    assert fields['instrument'].lasers == (
        OmeLaser('561', 561.5), OmeLaser('488', 488.0))


def _gated_participants():
    return {'schema': 'imswitch.recording-participants/1', 'detector': 'APD',
            'lasers': [
                {'name': '488', 'enabled': True, 'power_device': 'AOTF'},
                {'name': 'AOTF', 'enabled': True, 'power_for': ['488']}]}


def test_a_gated_laser_and_its_power_device_are_one_laser_the_power_device():
    attrs = _attrs(**{'setup:inventory': json.dumps({
        'lasers': {'488': {'wavelength': 488}, 'AOTF': {'wavelength': None}}})})
    fields = typed_ome_fields('APD', attrs, _gated_participants())
    assert fields['instrument'].lasers == (OmeLaser('AOTF', 488.0),)

    attrs = _attrs(**{'setup:inventory': json.dumps({
        'lasers': {'488': {'wavelength': 488}, 'AOTF': {'wavelength': 490}}})})
    assert typed_ome_fields('APD', attrs, _gated_participants())[
        'instrument'].lasers == (OmeLaser('AOTF', 490.0),)


def test_a_gate_whose_power_device_is_not_listed_stays_a_laser():
    block = _gated_participants()
    block['lasers'] = block['lasers'][:1]
    assert typed_ome_fields('APD', _attrs(), block)['instrument'].lasers == (
        OmeLaser('488', 488.0),)


def test_a_gated_beam_alone_gets_light_source_settings():
    fields = typed_ome_fields('APD', _attrs(), _gated_participants())
    xml = build_ome_xml(_meta(fields), (3, 4, 5), container=CONTAINER_HDF5)
    root = _root(xml)
    assert len(root.findall('.//ome:Laser', NS)) == 1
    assert len(root.findall('.//ome:LightSourceSettings', NS)) == 1


def test_a_laser_without_a_declared_wavelength_is_listed_without_one():
    fields = typed_ome_fields('APD', _attrs(), _participants('LED', 'unknown'))
    assert fields['instrument'].lasers == (
        OmeLaser('LED', None), OmeLaser('unknown', None))


def test_without_a_participants_block_no_laser_is_listed():
    """``Laser:488:Enabled`` alone does not say the laser took part in this
    file: only the block does. The detector is still known."""
    fields = typed_ome_fields('APD', _attrs(), None)
    assert fields['instrument'] == OmeInstrument('Mock APD', ())


def test_nothing_known_gives_no_instrument():
    assert typed_ome_fields('APD', {}, None) == {
        'acquisition_time': None, 'instrument': None}
    assert typed_ome_fields('APD', None)['instrument'] is None


def test_the_inventory_is_read_as_hdf5_stores_it():
    stored = '__imswitch_json__:' + json.dumps(
        {'lasers': {'488': {'wavelength': 488}}})
    fields = typed_ome_fields(
        'APD', {'setup:inventory': stored.encode()}, _participants('488'))
    assert fields['instrument'].lasers == (OmeLaser('488', 488.0),)


# ---- OME-XML ---------------------------------------------------------------

def test_the_image_carries_its_name_and_acquisition_date():
    xml = build_ome_xml(_meta(typed_ome_fields('APD', _attrs())), (5, 20, 20))
    image = _root(xml).find('ome:Image', NS)
    assert image.get('Name') == 'APD'
    assert image.find('ome:AcquisitionDate', NS).text == START
    _validate(xml)


def test_an_image_without_a_known_time_has_no_acquisition_date():
    xml = build_ome_xml(_meta(), (5, 20, 20))
    assert _root(xml).find('ome:Image/ome:AcquisitionDate', NS) is None
    assert _root(xml).find('ome:Instrument', NS) is None
    _validate(xml)


def test_one_laser_is_listed_with_its_wavelength_and_referenced_by_the_channel():
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    xml = build_ome_xml(_meta(fields), (5, 20, 20))
    root = _root(xml)
    lasers = root.findall('ome:Instrument/ome:Laser', NS)
    assert [(laser.get('Wavelength'), laser.get('WavelengthUnit'))
            for laser in lasers] == [('488.0', 'nm')]
    detector = root.find('ome:Instrument/ome:Detector', NS)
    assert detector.get('Model') == 'Mock APD'
    channel = root.find('ome:Image/ome:Pixels/ome:Channel', NS)
    assert channel.find('ome:DetectorSettings', NS).get('ID') == detector.get('ID')
    assert channel.find('ome:LightSourceSettings', NS).get('ID') == lasers[0].get('ID')
    assert root.find('ome:Image/ome:InstrumentRef', NS).get('ID') == 'Instrument:0'

    document = _validate(xml)
    assert document.instruments[0].lasers[0].wavelength == 488.0
    assert document.images[0].instrument_ref.id == document.instruments[0].id


def test_several_lasers_stay_in_the_instrument_and_no_channel_picks_one():
    """OME allows one light source per channel, so none is chosen."""
    fields = typed_ome_fields('APD', _attrs(), _participants('488', '561', 'LED'))
    xml = build_ome_xml(_meta(fields), (5, 20, 20))
    root = _root(xml)
    assert [laser.get('Wavelength') for laser in root.findall(
        'ome:Instrument/ome:Laser', NS)] == ['488.0', '561.5', None]
    channel = root.find('ome:Image/ome:Pixels/ome:Channel', NS)
    assert channel.find('ome:LightSourceSettings', NS) is None
    assert channel.find('ome:DetectorSettings', NS) is not None
    _validate(xml)


def test_no_objective_is_written():
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    xml = build_ome_xml(_meta(fields), (5, 20, 20))
    assert 'Objective' not in xml


def test_every_channel_of_a_line_step_stack_refers_to_the_detector():
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    meta = OmeImageMeta(
        'APD',
        [OmeAxis('t', 'time', 's'), OmeAxis('c', 'channel'),
         OmeAxis('y', 'space', 'µm'), OmeAxis('x', 'space', 'µm')],
        [1.0, 1.0, 0.1, 0.1], dtype=np.dtype('uint16'),
        channels=[{'name': 'APD'}], instrument=fields['instrument'],
        time_interval_known=False)
    xml = build_ome_xml(meta, (1, 3, 8, 8))
    channels = _root(xml).findall('ome:Image/ome:Pixels/ome:Channel', NS)
    assert len(channels) == 3
    assert all(channel.find('ome:DetectorSettings', NS) is not None
               for channel in channels)
    _validate(xml)


def test_padding_the_axes_keeps_the_instrument():
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    assert _meta(fields).padded_to(4).instrument == fields['instrument']


def test_the_annotations_and_stage_position_survive_the_typed_fields():
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    meta = _meta(fields, annotations={'setup:name': 'rig', 'note': 'a note'},
                 stage_position_um=(1.0, 2.0, 3.0))
    document = _validate(build_ome_xml(meta, (5, 20, 20)))
    image = document.images[0]
    assert image.description == 'a note'
    assert len(image.pixels.planes) == 5 and image.pixels.planes[0].position_x == 1.0
    pairs = {m.k: m.value for m in document.structured_annotations[0].value.ms}
    assert pairs == {'setup:name': 'rig'}


# ---- containers other than TIFF --------------------------------------------

@pytest.mark.parametrize('container', [CONTAINER_HDF5, CONTAINER_ZARR])
def test_xml_for_another_container_does_not_describe_a_tiff(container):
    fields = typed_ome_fields('APD', _attrs(), _participants('488'))
    xml = build_ome_xml(_meta(fields, stage_position_um=(1.0, 2.0, 3.0)),
                        (5, 20, 20), container=container)
    root = _root(xml)
    assert 'TiffData' not in xml and 'tifffile' not in xml
    assert root.get('Creator').startswith('ImSwitch2')
    pixels = root.find('ome:Image/ome:Pixels', NS)
    assert pixels.find('ome:MetadataOnly', NS) is not None
    # Schema order: channels, then the pixel source, then the planes.
    tags = [child.tag.split('}')[1] for child in pixels]
    assert tags == ['Channel', 'MetadataOnly'] + ['Plane'] * 5
    _validate(xml)


def test_xml_for_a_tiff_still_describes_its_planes():
    xml = build_ome_xml(_meta(), (5, 20, 20))
    assert '<TiffData' in xml and 'MetadataOnly' not in xml


def test_the_xml_is_ascii_whatever_the_units_and_names():
    meta = OmeImageMeta('Kamera µ', [OmeAxis('y', 'space', 'µm'),
                                    OmeAxis('x', 'space', 'µm')], [0.1, 0.1])
    build_ome_xml(meta, (4, 4), container=CONTAINER_HDF5).encode('ascii')


# ---- one document for several images ---------------------------------------

def test_merged_documents_keep_every_image_with_unique_ids():
    documents = []
    for name, lasers in (('APD', ('488',)), ('Camera', ('488', '561'))):
        fields = typed_ome_fields(name, _attrs(), _participants(*lasers))
        meta = OmeImageMeta(
            name, [OmeAxis('y', 'space', 'µm'), OmeAxis('x', 'space', 'µm')],
            [0.1, 0.1], instrument=fields['instrument'],
            acquisition_time=fields['acquisition_time'],
            annotations={'recording:detector': name})
        documents.append(build_ome_xml(meta, (8, 8), container=CONTAINER_ZARR))

    merged = merge_ome_xml(documents)
    assert ome_xml_image_count(merged) == 2
    root = _root(merged)
    assert [image.get('Name') for image in root.findall('ome:Image', NS)] == [
        'APD', 'Camera']
    ids = [element.get('ID') for element in root.iter()
           if element.get('ID') and not element.tag.endswith(
               ('Ref', 'Settings'))]
    assert len(ids) == len(set(ids))

    document = _validate(merged)
    assert [len(instrument.lasers) for instrument in document.instruments] == [1, 2]
    assert [image.instrument_ref.id for image in document.images] == [
        'Instrument:0', 'Instrument:1']
    assert [image.pixels.channels[0].detector_settings.id
            for image in document.images] == ['Detector:0:0', 'Detector:1:0']
    notes = {image.name: image.annotation_refs[0].id for image in document.images}
    by_id = {annotation.id: annotation.value.ms[0].value
             for annotation in document.structured_annotations}
    assert {name: by_id[ref] for name, ref in notes.items()} == {
        'APD': 'APD', 'Camera': 'Camera'}


def test_merging_one_document_gives_that_document_back():
    xml = build_ome_xml(_meta(), (5, 20, 20), container=CONTAINER_ZARR)
    assert ome_xml_image_count(merge_ome_xml([xml])) == 1
    with pytest.raises(ValueError):
        merge_ome_xml([])
