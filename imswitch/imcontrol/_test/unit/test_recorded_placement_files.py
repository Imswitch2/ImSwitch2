"""Recordings on disk, as ImProcess opens them: each detector its own grid, placed where it was.

Real HDF5 files written by ImControl's storer, read through ImProcess's
DataObj and view-only reconstructor, against the live placement service.
"""

from types import SimpleNamespace

import numpy as np

from imswitch.imcontrol._test.unit.test_recorded_placement_roundtrip import (  # noqa: F401 - fixture
    GEOMETRY,
    SCAN_STAGE,
    _file_attrs,
    rig,
)
from imswitch.imcontrol.model.scan_frame import DisplayedScanGeometry


def _write_recording(path, rig, shapes):
    import h5py

    from imswitch.imcontrol.model.managers.RecordingManager import HDF5Storer

    manager = SimpleNamespace(pixelSizeUm=[1.0, 0.1, 0.1], dtype=np.uint16, shape=(512, 512))
    storer = HDF5Storer(str(path), {name: manager for name in shapes})
    with h5py.File(path, "w") as handle:
        for detector, shape in shapes.items():
            attrs = _file_attrs(rig.attrs, detector, **SCAN_STAGE)
            storer._createDetectorGroup(handle, detector, np.uint16, attrs, data=np.zeros((2, *shape), np.uint16))


def _load(path, detector):
    from imswitch.improcess.model.DataObj import DataObj
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    return ViewOnlyReconstructor().process(DataObj(path.name, detector, path=str(path)), {})


def test_two_detectors_of_one_real_file_are_two_grids_placed_where_they_were(rig, tmp_path):
    from imswitch.improcess.model import result_placement as rp

    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.service.frameShown("Camera", (30, 40), None)
    path = tmp_path / "rec.h5"
    _write_recording(path, rig, {"Camera": (30, 40), "APD": (30, 40)})
    camera, apd = _load(path, "Camera"), _load(path, "APD")
    assert camera.coordinate_space_uid != apd.coordinate_space_uid and camera.result_uid != apd.result_uid
    assert camera.dataset_uid == apd.dataset_uid                     # one acquisition
    edge = rp.PlacementTransforms([camera, apd]).edge(camera.coordinate_space_uid, apd.coordinate_space_uid)
    live = rig.service.mapPoints([[7, 11]], "Camera", "APD")[0]
    assert np.allclose(np.reshape(edge.affine, (3, 3)) @ [7, 11, 1], [*live, 1.0])


def test_a_single_detector_file_keeps_the_grid_identity_it_always_had(rig, tmp_path):
    from imswitch.imcommon.algorithms.spatial_frame import content_digest_uid
    from imswitch.improcess.reconstructors.view_only.reconstructor import _source_identity

    rig.service.frameShown("Camera", (30, 40), None)
    path = tmp_path / "cam.h5"
    _write_recording(path, rig, {"Camera": (30, 40)})
    camera = _load(path, "Camera")
    dataset = _source_identity(SimpleNamespace(dataPath=str(path)))
    assert camera.coordinate_space_uid == content_digest_uid("space", dataset, (30, 40))


def test_data_handed_back_from_a_result_is_not_placed_from_its_recordings_attributes(rig):
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.model.result_source import ResultDataObj
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    rig.service.frameShown("Camera", (512, 512), None)
    parent = ArrayProcessingResult("cam", np.zeros((502, 504), np.float32), ["Y", "X"])
    parent.attrs = _file_attrs(rig.attrs, "Camera")
    result = ViewOnlyReconstructor().process(ResultDataObj(parent), {})
    assert result.sample_placement is None and "handed over" in result.sample_placement_problem
