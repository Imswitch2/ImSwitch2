"""Recordings written the way ImControl writes them, for the Summary tests.

The pixels and the attribute placement go through the production storers
(``HDF5Storer``/``ZarrStorer``: ``recording:*`` on ``data``, the rest in
``metadata/<Category>/``, the lifecycle markers). The attributes are those the
mock setup publishes: an Advanced scan's ``ScanStage``/``ScanTTL`` keys as the
mock setup's Advanced scan controller published them (captured from the rig of
``test_scan_controller_advanced_orders`` into ``_summary_advanced_scan.json``);
detector, laser, positioner and ``Rec`` keys under the names their controllers
publish them; the acquisition
layout as the Advanced scan builds it; ``acquisition:*`` and ``recording:*``
as ``RecordingWorker._augment_attrs_with_recording_metadata`` adds them.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from imswitch.imcommon.model.acquisition_layout import ACQUISITION_LAYOUT_SCHEMA, encode_acquisition_layout
from imswitch.imcontrol.model.managers.RecordingManager import HDF5Storer, SaveMode, TiffStorer, ZarrStorer
from imswitch.imcontrol.model.managers.recording_metadata import MODE_SCAN, MODE_TIMELAPSE, build_ome_image_meta

STORERS = {"hdf5": HDF5Storer, "zarr": ZarrStorer, "tiff": TiffStorer}
SCAN_SHAPE = (15, 20)          # y, x: a 2 x 1.5 um field at 0.1 um


#: ``ScanStage:*``/``ScanTTL:*`` exactly as the mock setup's Advanced scan
#: controller publishes them for a 2 x 1.5 um field at 0.1 um with TTL lines
#: (the rig of ``imcontrol/_test/unit/test_scan_controller_advanced_orders``:
#: ``rig.load(lengths=[2.0, 1.5, 0.0], steps=[0.1, 0.1, 1.0], ttl=True)``,
#: ``rig.scan._buildScanSignals()``, ``rig.channel.sharedAttrs.getHDF5Attributes()``).
#: Kept as data: building the rig inside ImProcess's suite made these tests
#: depend on the module state other tests leave behind.
_ADVANCED_SCAN_KEYS = Path(__file__).with_name("_summary_advanced_scan.json")


@lru_cache(maxsize=1)
def _advanced_scan_keys() -> dict:
    """ScanStage/ScanTTL as the mock setup's Advanced scan publishes them."""
    return json.loads(_ADVANCED_SCAN_KEYS.read_text(encoding="utf-8"))


def _advanced_layout(detector: str):
    from imswitch.imcontrol.controller.controllers._acquisition_layout_source import build_advanced_scan_layouts

    return build_advanced_scan_layouts(
        {"img_dims": [SCAN_SHAPE[1], SCAN_SHAPE[0]], "img_axes_phys": ["x", "y"], "pixel_sizes": [0.1, 0.1],
         "n_linesteps": 1},
        (detector,), scan_source="ScanControllerAdvanced",
        detector_masks={detector: [True]}, pulse_counts_by_condition={detector: [1]})[detector]


def laser_keys(names=("405 (ON)", "488 (EXC)", "561 (EXC)"), *, scan_power=True, units="mW") -> dict:
    keys = {}
    for index, name in enumerate(names):
        keys[f"Laser:{name}:Enabled"] = index != 2
        keys[f"Laser:{name}:Value"] = 12.5 + index
        if units is not None:
            keys.update({f"Laser:{name}:Units": units, f"Laser:{name}:RangeMin": 0, f"Laser:{name}:RangeMax": 100})
        if scan_power:
            keys.update({f"Laser:{name}:ScanValue": 30.0 + index,
                         f"Laser:{name}:ScanValueFollowsLive": index == 1,
                         f"Laser:{name}:ScanPowerControl": "ao" if index == 0 else "direct"})
    return keys


def scan_attrs(detector: str = "APD") -> dict:
    attrs = json.loads(json.dumps(_advanced_scan_keys()))     # a fresh copy
    attrs.update(laser_keys())
    for axis in "XYZ":
        attrs[f"Positioner:{axis}:{axis}:Position"] = 1.5 if axis == "Z" else 0.0
    for name in ("APD", "APD 2"):
        attrs.update({f"Detector:{name}:Model": "APD", f"Detector:{name}:Pixel size": [1.0, 1.0, 1.0],
                      f"Detector:{name}:Binning": 1, f"Detector:{name}:ROI": [0, 0, 100, 100]})
    attrs.update({"Rec:Mode": "SpecFrames", "Rec:Frames": 1, "Rec:Time": "null",
                  "notes:session": "beads, slide 3"})
    layout = _advanced_layout(detector)
    attrs.update({"AcquisitionLayout:schema": ACQUISITION_LAYOUT_SCHEMA,
                  "AcquisitionLayout:json": encode_acquisition_layout(layout)})
    return attrs


def camera_attrs(detector: str = "Camera", *, assumed=True) -> dict:
    """A camera recording: no scan; the camera's parameters as
    ``SettingsController.updateSharedAttrs`` publishes them."""
    attrs = laser_keys(("488", "640nm"), scan_power=False)
    attrs.update({
        f"Detector:{detector}:Model": "C13440-20CU",
        f"Detector:{detector}:Pixel size": [1.0, 6.5, 6.5],
        f"Detector:{detector}:Binning": 2,
        f"Detector:{detector}:ROI": [0, 0, 2048, 2048],
        f"Detector:{detector}:Param:Set exposure time": 0.01,
        f"Detector:{detector}:Param:Real exposure time": 0.0100013,
        f"Detector:{detector}:Param:Readout time": 0.0049,
        f"Detector:{detector}:Param:Trigger source": "Internal trigger",
        f"Detector:{detector}:Param:Camera pixel size": 6.5,
        f"Detector:{detector}:Param:Camera pixel size source": "assumed default" if assumed else "setup file",
        "Positioner:Stage:X:Position": 120.25, "Positioner:Stage:Y:Position": -40.0,
        "Rec:Mode": "SpecFrames", "Rec:Frames": 5,
    })
    return attrs


def record(path, detectors: dict, *, fmt="hdf5", frames=4, written=None, shape=SCAN_SHAPE,
           single_file=False, mode=MODE_SCAN, pixel_size_yx_um=(0.1, 0.1)) -> Path:
    """Write ``detectors`` ({name: attrs}) through the production storer."""
    path = Path(path)
    written = frames if written is None else written

    class _Detector:
        dtype = np.dtype(np.uint16)
        pixelSizeUm = [1.0, *pixel_size_yx_um]

    class _Detectors:
        def __getitem__(self, name):
            return _Detector()

    names = list(detectors)
    attrs = {}
    for name, own in detectors.items():
        attrs[name] = {
            **own,
            "acquisition:software_version": "2.9.0",
            "acquisition:start_time": "2026-11-30T14:22:05+00:00",
            "recording:detector_name": name,
            "recording:source_format": fmt.upper(),
            "recording:expected_frames": frames,
            "recording:planned_frames": frames,
            "recording:frames_per_stack": frames,
            "recording:planned_partitions": 1,
        }
    storer = STORERS[fmt](str(path.with_suffix("")), _Detectors())
    storer.omeMeta = {name: build_ome_image_meta(name, mode, frames, pixel_size_yx_um=pixel_size_yx_um,
                                                 dtype=np.uint16) for name in names}
    storer.openStream({name: str(path) for name in names}, names, {name: tuple(shape) for name in names}, attrs,
                      singleMultiDetectorFile=single_file, singleLapseFile=False, saveMode=SaveMode.Disk)
    if written:
        for index, name in enumerate(names):
            storer.writeFrames(name, np.full((written, *shape), index + 1, dtype=np.uint16))
    storer.finalizeStream({name: written for name in names}, {name: str(path) for name in names}, None,
                          SaveMode.Disk)
    return path


def scan_recording(path, *, fmt="hdf5", **kwargs) -> Path:
    return record(path, {"APD": scan_attrs("APD")}, fmt=fmt, **kwargs)


def camera_recording(path, *, fmt="hdf5", frames=5, written=None, assumed=True) -> Path:
    return record(path, {"Camera": camera_attrs(assumed=assumed)}, fmt=fmt, frames=frames, written=written,
                  shape=(32, 48), mode=MODE_TIMELAPSE, pixel_size_yx_um=(6.5, 6.5))


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.


def participants_block(detector: str = "APD") -> dict:
    """A participants block as ``select_participants`` builds it for
    ``scan_attrs``: 405 on and fired at a scan power, 488 on with analog
    power; 561 off and not fired (so it is not listed); a gated 640 that
    emitted nothing; X and Y scanned, Z only positioned."""
    return {
        "schema": "imswitch.recording-participants/1", "detector": detector, "rec_mode": "ScanOnce",
        "lasers": [
            {"name": "405 (ON)", "enabled": True, "fired_by_scan": True, "value": 12.5, "scan_value": 30.0,
             "units": "mW", "scan_power_control": "ao", "scan_value_follows_live": False},
            {"name": "488 (EXC)", "enabled": True, "fired_by_scan": False, "value": 13.5, "scan_value": 31.0,
             "units": "mW", "scan_power_control": "direct", "scan_value_follows_live": True},
        ],
        "positioners": [
            {"name": "X", "axis": "X", "position": 0.0, "unit": "um", "scanned": True},
            {"name": "Y", "axis": "Y", "position": 0.0, "unit": "um", "scanned": True},
            {"name": "Z", "axis": "Z", "position": 1.5, "unit": "um", "scanned": False},
        ],
        "scan": {"took_part": True, "fired_devices": ["405 (ON)", "640 (EXC)"],
                 "gated_without_power": ["640 (EXC)"], "scanned_positioners": ["X", "Y"]},
        "state": {},
    }


def participants_attrs(detector: str = "APD", block: dict | None = None) -> dict:
    """``scan_attrs`` plus the participants block, as the recorder copies it."""
    attrs = scan_attrs(detector)
    attrs["Participants:schema"] = "imswitch.recording-participants/1"
    attrs["Participants:json"] = json.dumps(block or participants_block(detector), separators=(",", ":"))
    return attrs


def device_state_attrs() -> dict:
    """``SLM:*``, ``FocusLock:*`` and ``SetupMode:*`` as the panels publish them."""
    return {
        "SLM:SLM 1:ControlMode": "editor", "SLM:SLM 1:ConfigName": "lattice", "SLM:SLM 1:ConfigPath": "/cfg/lattice.json",
        "SLM:SLM 1:FocalLengths": {"main": 200.0}, "SLM:SLM 1:ObservationPlane": "image",
        "SLM:SLM 1:Patterns": {"main": {"patterns": {"active": True, "items": {"grating": {"period": 8}}},
                                        "cgh": {"active": False, "target": None},
                                        "aberrations": {"active": True, "items": {"defocus": {"value": 0.1}}},
                                        "corrections": {"flat": True, "tilt": False}}},
        "FocusLock:State": "locked", "FocusLock:Locked": True, "FocusLock:SetPoint": 412.5, "FocusLock:SetPointUnit": "px",
        "SetupMode:LastApplied": {"illumination": "widefield", "detection": "camera"},
    }
