"""Stable plugin API for ImSwitch device managers.

This module re-exports the public surface that plugin authors should use.
Do not import deep internal paths; use only imswitch.pluginapi imports.
"""

from imswitch.imcontrol.model.SetupInfo import (
    DeviceInfo,
    DetectorInfo,
    LaserInfo,
    PositionerInfo,
    RS232Info,
)
from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
    DetectorManager,
    DetectorAction,
    DetectorParameter,
    DetectorNumberParameter,
    DetectorListParameter,
    CAMERA_PIXEL_SIZE_PARAM,
    CAMERA_PIXEL_SIZE_SOURCE_PARAM,
    PIXEL_SIZE_SOURCE_DEFAULT,
    PIXEL_SIZE_SOURCE_SETUP,
    QUEUED_FRAME_OVERHEAD_BYTES,
    ChunkKind,
    RawFrameUnavailableError,
    configuredCameraPixelSize,
    _queueBudgetBytes as queueBudgetBytes,
)
from imswitch.imcontrol.model.managers.lasers.LaserManager import LaserManager, RawDriveError
from imswitch.imcontrol.model.devices.status import (
    DeviceConnectionState,
    DeviceFailureKind,
    DeviceManagerStatusMixin,
    DeviceNotConnectedError,
    DeviceRuntimeMode,
    backend_attribute,
)
from imswitch.imcontrol.model.devices.graph import (
    DeviceDescriptorSpec,
    DeviceRelationKind,
    DeviceRole,
    rs232BackedPrimarySpec,
)
from imswitch.imcontrol.model.managers.positioners.PositionerManager import PositionerManager
from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorManager

__all__ = [
    "DeviceInfo",
    "DetectorInfo",
    "LaserInfo",
    "PositionerInfo",
    "RS232Info",
    "DetectorManager",
    "DetectorAction",
    "DetectorParameter",
    "DetectorNumberParameter",
    "DetectorListParameter",
    "LaserManager",
    "PositionerManager",
    "RotatorManager",
    # detector helpers (frame queues, camera pixel size)
    "CAMERA_PIXEL_SIZE_PARAM",
    "CAMERA_PIXEL_SIZE_SOURCE_PARAM",
    "PIXEL_SIZE_SOURCE_DEFAULT",
    "PIXEL_SIZE_SOURCE_SETUP",
    "QUEUED_FRAME_OVERHEAD_BYTES",
    "ChunkKind",
    "RawFrameUnavailableError",
    "configuredCameraPixelSize",
    "queueBudgetBytes",
    # laser
    "RawDriveError",
    # device status and the device graph
    "DeviceConnectionState",
    "DeviceFailureKind",
    "DeviceManagerStatusMixin",
    "DeviceNotConnectedError",
    "DeviceRuntimeMode",
    "backend_attribute",
    "DeviceDescriptorSpec",
    "DeviceRelationKind",
    "DeviceRole",
    "rs232BackedPrimarySpec",
]
