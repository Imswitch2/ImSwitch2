"""Tests for the public plugin API surface."""

import pytest


def test_public_api_imports():
    """Test that all public API symbols can be imported."""
    from imswitch.pluginapi import (
        DeviceInfo,
        DetectorInfo,
        LaserInfo,
        PositionerInfo,
        RS232Info,
        DetectorManager,
        DetectorAction,
        DetectorNumberParameter,
        DetectorListParameter,
        LaserManager,
        PositionerManager,
        RotatorManager,
    )
    
    # Verify they are classes (or in the case of DetectorAction, likely an Enum)
    assert DeviceInfo is not None
    assert DetectorInfo is not None
    assert LaserInfo is not None
    assert PositionerInfo is not None
    assert RS232Info is not None
    assert DetectorManager is not None
    assert DetectorAction is not None
    assert DetectorNumberParameter is not None
    assert DetectorListParameter is not None
    assert LaserManager is not None
    assert PositionerManager is not None
    assert RotatorManager is not None


def test_public_api_all_list():
    """Test that __all__ is correctly defined."""
    import imswitch.pluginapi as pluginapi
    
    assert hasattr(pluginapi, "__all__")
    expected = {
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
        # added for the Micro-Manager bridge: re-exports only
        "CAMERA_PIXEL_SIZE_PARAM",
        "CAMERA_PIXEL_SIZE_SOURCE_PARAM",
        "PIXEL_SIZE_SOURCE_DEFAULT",
        "PIXEL_SIZE_SOURCE_SETUP",
        "QUEUED_FRAME_OVERHEAD_BYTES",
        "ChunkKind",
        "RawFrameUnavailableError",
        "configuredCameraPixelSize",
        "queueBudgetBytes",
        "RawDriveError",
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
    }
    assert set(pluginapi.__all__) == expected
    for name in pluginapi.__all__:
        assert getattr(pluginapi, name) is not None, name


def test_the_reexports_are_the_internal_objects_not_copies():
    """``pluginapi.X is internal.X``: a plugin that checks identity or subclasses gets the real thing."""
    from imswitch import pluginapi
    from imswitch.imcontrol.model.devices import graph, status
    from imswitch.imcontrol.model.managers.detectors import DetectorManager as detector_module
    from imswitch.imcontrol.model.managers.lasers import LaserManager as laser_module

    sources = {
        detector_module: ["CAMERA_PIXEL_SIZE_PARAM", "CAMERA_PIXEL_SIZE_SOURCE_PARAM", "PIXEL_SIZE_SOURCE_DEFAULT",
                          "PIXEL_SIZE_SOURCE_SETUP", "QUEUED_FRAME_OVERHEAD_BYTES", "ChunkKind",
                          "RawFrameUnavailableError", "configuredCameraPixelSize", "queueBudgetBytes"],
        laser_module: ["RawDriveError"],
        status: ["DeviceConnectionState", "DeviceFailureKind", "DeviceManagerStatusMixin", "DeviceNotConnectedError",
                 "DeviceRuntimeMode", "backend_attribute"],
        graph: ["DeviceDescriptorSpec", "DeviceRelationKind", "DeviceRole", "rs232BackedPrimarySpec"],
    }
    for module, names in sources.items():
        for name in names:
            assert getattr(pluginapi, name) is getattr(module, name), name
    assert detector_module._queueBudgetBytes is detector_module.queueBudgetBytes     # the private alias is kept
