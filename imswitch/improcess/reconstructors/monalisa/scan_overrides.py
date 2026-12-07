"""Resolve optional scan-step overrides, preserving the old shared-step key.

Zero means use the recording.  Historical ``scan_step_nm`` values apply to
both lateral axes; new X/Y/Z fields override only their respective axes.
"""

from __future__ import annotations


def scan_step_overrides(params: dict) -> tuple[float, float, float]:
    shared = float(params.get("scan_step_nm", 0.0) or 0.0)
    return (
        float(params.get("scan_step_x_nm", 0.0) or 0.0) or shared,
        float(params.get("scan_step_y_nm", 0.0) or 0.0) or shared,
        float(params.get("scan_step_z_nm", 0.0) or 0.0),
    )


def apply_scan_step_overrides(scan, params: dict):
    """Apply main's independent XYZ pitch policy to any recorded LayoutScan.

    Shared by finite and streaming geometry; preserve the recorded pitch for
    every axis not overridden and never invent a pitch for an unscanned axis.
    """
    from dataclasses import replace

    x, y, z = scan_step_overrides(params)
    if not any(value > 0 for value in (x, y, z)):
        return scan
    return replace(
        scan,
        step_nm=tuple((override or recorded) if count > 1 else None
                      for override, recorded, count in zip((x, y), scan.step_nm, scan.counts)),
        plane_step_nm=(z or scan.plane_step_nm) if scan.num_planes > 1 else None,
        source=f"{scan.source}, step from the panel",
    )
