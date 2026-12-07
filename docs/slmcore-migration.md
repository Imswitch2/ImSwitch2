# Migrating legacy multiple-SLM setups to SLMCore v0.2.0

The new SLM implementation uses `slmcore-microscopy[qt]==0.2.0`. Existing
pre-SLMCore multiple-SLM setups require a one-time offline migration. The old
single-SLM implementation, active CGH configurations and experimental SLMCore
formats are outside the scope of this tool. Already canonical SLMCore setup
entries are skipped.

## Procedure

Close ImSwitch before running any migration or restoration. From the ImSwitch
repository root, in its Python environment:

```bash
python -m pip install "slmcore-microscopy[qt]==0.2.0"
python tools/migrate_slmcore.py --dry-run
python tools/migrate_slmcore.py --apply
```

The default workspace is the normal `ImSwitchConfig` directory. Add
`--workspace "<path>"` to any command to select another workspace. The script
examines all setup JSON files (including disabled SLM devices) in the default
setup tree and the configured setup folder inside the workspace. An external
setup folder must first be copied into the workspace and selected in ImSwitch.
External manufacturer correction resources can be read and copied, but are
never modified in place.

The conversion preserves hardware bindings, SLM identity, pixel pitch and
section geometry, startup selections, analytical patterns, aberrations and
correction options. Manufacturer BMPs and wavelength tables are copied into the
SLMCore correction structure. Other unrelated workspace files are untouched.
Legacy HDF5 configuration filenames are retained; recognized JSON optical
configurations are converted to HDF5 and their startup and Setup Mode references
updated. Legacy UI widget layout options and inactive CGH settings are not
transferred. The original files remain available in the backup.

The dry run stages and validates the whole conversion without writing to the
workspace. Converted HDF5 files are reloaded strictly and their output frames
compared against the stored legacy frames. Active CGH, unsupported optical
parameters, missing explicitly configured resources and inconsistent shared SLM
settings block migration. The legacy and current engines can differ in 8-bit
rounding and correction defaults; the tool reports differences, not an assumed
optical equivalence. JSON configurations without saved frames also require
review. `--apply` refuses these cases unless you explicitly accept the reported
results using `--accept-frame-differences`. Validate the resulting pattern on the
microscope before acquisition, especially if this option was necessary.

## Backup and reversal

Before changing any workspace file, `--apply` creates a unique backup under
`.slmcore-migration-backups/` with original file contents and a manifest of
original and migrated checksums. The path is printed on completion. To reverse:

```bash
python tools/migrate_slmcore.py --restore "<backup path>"
```

Restoration verifies the original copies, restores overwritten/deleted files
and removes files introduced by migration. It refuses to overwrite subsequent
edits; save such changes separately first. Restoration is independent of
SLMCore and hardware. Return to the corresponding pre-SLMCore ImSwitch version
after restoring. Backups are retained. The migration also attempts rollback on
ordinary write failures; if interrupted, use the saved manifest to restore.
This is not a filesystem-wide atomic transaction. Keep a separate workspace
backup as an additional precaution.

Re-running migration after a successful conversion is a no-op. No hardware
connection or ImSwitch startup is required for conversion. Separate resources
in unsupported formats are not automatically converted; inspect the dry-run
report and retain your original files.
