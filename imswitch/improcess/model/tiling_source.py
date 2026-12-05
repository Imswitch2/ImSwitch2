"""Shared manifest-only source opening for Quick Load and Session."""
from pathlib import Path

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
