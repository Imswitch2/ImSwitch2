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
configurations are converted to HDF5 and their startup, Setup Mode and saved
SLM widget-state references updated. All named snapshots in
`imcontrol_widget_states/SLMs/` are included, with metadata preserved; other
widgets are untouched. Explicit SLM item ownership in
`imcontrol_setup_mode_groups.json` is converted to the same canonical device
keys as the presets, even for groups with no presets. Whole-component and
inferred ownership remain unchanged. Ambiguous legacy item identifiers stop
migration; ownership unrelated to migrated devices is left unchanged.
Empty legacy configuration references are removed from presets and snapshots
(they did not request a configuration load). Their selected preset items are
removed without revoking group permissions. A whole-component or implicitly
scoped preset with empty references is narrowed to the actual saved SLM
configuration items. If no selected SLM item remains,
the preset's SLM component is excluded from application while its metadata
is retained. These JSON changes are included in backup and restoration. Ambiguous or missing references for migrated SLMs stop
the migration before any writes, including in saved widget states. Legacy UI
widget layout options and inactive CGH settings are not
transferred. The original files remain available in the backup.

The dry run stages and validates the whole conversion without writing to the
workspace. Converted HDF5 files are reloaded strictly and their output frames
compared against the stored legacy frames. Active CGH, unsupported optical
parameters, missing explicitly configured resources and inconsistent shared SLM
settings block migration. The legacy and current engines intentionally differ in
8-bit quantization and Zernike pupil-radius normalization. Differences in saved
frames and configurations without a reference frame are reported as warnings
in both `--dry-run` and `--apply`; they do not prevent migration. Warnings are
also retained in the backup manifest. Numerical differences do not imply optical
equivalence: validate the resulting pattern on the microscope before acquisition.
Strict validation of the converted configuration and backup safeguards remain
mandatory.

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

## After migration: validation before acquisition

Test the converted workspace on a copy first. With the released package installed,
confirm that the selected setup opens and each SLM has its expected identity,
section geometry, correction resources and startup configuration. A clean
HDF5 reload and a matching numerical frame are not proof of optical equivalence
on physical hardware (in particular, check the selected DVI monitor and its
actual resolution; the DVI manager retains its existing resizing behavior).

Before returning the microscope to routine use:

- Check Hardware Status, actual pattern upload, USB disconnect/reconnect, and
  DVI display availability. Explicit mock operation does not upload to hardware.
- Load representative migrated analytical configurations in Editor and Fast
  Config; compare the preview and displayed pattern with the original rig.
- Verify save/reload and startup selection, including corrections and calibrations.
- Verify Setup Modes that select SLM configurations. Where used, verify shared
  observation planes and authorized focal overrides, including Follow
  Configuration and a rejected write in Fast Config. Confirm that a focal-only
  preset does not reload or overwrite the optical configuration.
- For the existing SLMCore development microscope, additionally check CGH
  freshness, FOV/position correction restoration and feedback acquisition context
  with multiple sessions; exercise a representative MoNaLISA acquisition. This
  setup does not require the legacy migration tool.

## Developer checks (no physical microscope)

From the repository root in an ImSwitch test environment (`pip install -e ".[test]"`), run the schema check and the focused regressions:

```bash
python tools/extract_manager_schemas.py --check
python -m pytest imswitch/imcontrol/_test/unit -k "slm or setup_mode or configeditor"
```

Run once without SLMCore, then install `slmcore-microscopy[qt]==0.2.0` and
repeat. Tests requiring SLMCore skip when the package is absent; the remaining
checks should still pass. Verify the imported package version and location:

```bash
python -c "import slmcore; print(slmcore.__version__, slmcore.__file__)"
```

Use a clean Python environment for release validation to rule out an editable
SLMCore checkout shadowing the wheel. The dedicated alignment workflows and
full upstream Qt regression suite are separate follow-up work. The dedicated
`slm` lane in the existing CI matrix tests the released wheel and mock-based
integration, without installing other hardware extras. See
[No-Hardware Validation](no-hardware-validation.rst) for the exact lane
command, required public import checks and how to reproduce it locally.
CI does not replace the microscope acceptance checks above.
