# Installer build tooling

Scripts that turn a checkout into a standalone ImSwitch2 bundle. The full
procedure, the limits of a frozen build, and the code-signing situation are
documented in [`docs/packaging.rst`](../docs/packaging.rst) — this directory is
just the moving parts.

Publishing a GitHub release runs all of this in CI and attaches the installers
to the release, so these scripts are for local testing and for building off a
branch.

| Path | What it is |
|---|---|
| `pyinstaller/imswitch_bundle_entry.py` | Bundle-only entry point. Sets `IMSWITCH_IS_BUNDLE`, adds `--bundle-selftest`, and starts the application its executable's name (or `--config-studio`) asks for. |
| `windows/create_installer_windows.bat` | Windows: clean venv → wheel → PyInstaller (three executables, one `_internal`) → self-test of each → Inno Setup `.exe`. |
| `windows/imswitch_innoinstaller.iss` | Inno Setup script: Start Menu entries for ImSwitch2, ImSwitch2 ImProcess and ImSwitch2 Config Studio, optional desktop shortcuts. Driven by the `.bat`, not run directly. |
| `macos/create_macos_dmg.sh` | macOS: clean venv → wheel → PyInstaller → launcher apps → ad-hoc sign → self-test → `.dmg` with all three apps. |
| `macos/make_launcher_app.sh` | Makes the small `ImSwitch2 ImProcess.app` / `ImSwitch2 Config Studio.app` that start `ImSwitch2.app` in their mode. |
| `macos/ImSwitch2.icns` | App icon, generated from `imswitch/_data/icon.png`. |
| `macos/ImSwitch2-ImProcess.icns`, `macos/ImSwitch2-ConfigStudio.icns` | Launcher icons, from `imswitch/_data/improcess_icon.png` and `config_editor_icon.png`. |

All three build with **Python 3.12** (see *Python version* in the docs).

The PyInstaller spec itself is [`imswitch.spec`](../imswitch.spec) at the repo
root, shared by both platforms.

```bash
bash release/macos/create_macos_dmg.sh            # macOS
release\windows\create_installer_windows.bat      # Windows
```

Both build a throwaway virtualenv and install a freshly built wheel into it,
rather than using your development environment — without real `.dist-info`
metadata the bundle's update check and device plugin registry come up empty.
See *Why the scripts build a wheel* in the docs.

Outputs land in `build/windows/` and `build/macos/`, both gitignored.
