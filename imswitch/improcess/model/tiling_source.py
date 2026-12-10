"""Shared manifest-only source opening for Quick Load and Session."""
from pathlib import Path
import json

from imswitch.imcommon.algorithms.tile_mosaic import inspect_dataset, manifest_fingerprint
from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.model.dataset_sources import TILING_MANIFEST_SPEC


def open_tiling_source(manifest, *, original_path=None):
    manifest = Path(manifest).resolve()
    # Fingerprint both sides of inspection so an index cannot describe a
    # different manifest version from the fingerprint used by the worker.
    fingerprint = manifest_fingerprint(manifest)
    index, completeness = inspect_dataset(manifest)
    if manifest_fingerprint(manifest) != fingerprint:
        raise ValueError(f"Tiling manifest changed during inspection: {manifest}")
    obj = DataObj.fromMetadataSource(
        manifest.parent.name, manifest, TILING_MANIFEST_SPEC.id, index,
        originalPath=original_path if original_path is not None else manifest,
    )
    obj.sourceSummary = completeness
    obj.sourceFingerprint = fingerprint
    return obj


def tiling_completion_state(manifest, index, summary) -> tuple[str, str]:
    """Explicit producer completion plus all declared payloads (no pixel IO)."""
    payload = json.loads(Path(manifest).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Manifest must be an object")
    if payload.get("completed") is False:
        return "incomplete", "Acquisition interrupted; manual reconstruction only"
    if not index.tiles:
        return "incomplete", "Manifest contains no tiles"
    if not all(summary.payloads_complete.get(name, 0) == summary.total_tiles
               for name in summary.payloads_declared):
        return "incomplete", "Incomplete tiling payload declarations; manual reconstruction subject to preflight"
    if summary.missing_paths or summary.alignment_files_present != summary.total_tiles:
        if payload.get("completed") is True:
            # The producer declared success and all payloads complete, but
            # filesystem publication/visibility can lag behind the manifest.
            return "pending", "Waiting for declared tiling payload files"
        return "incomplete", "Incomplete tiling payloads; manual reconstruction subject to preflight"
    if payload.get("completed") is True:
        return "ready", "Completed tiling"
    return "unverified", "Completion not declared; manual reconstruction only"
