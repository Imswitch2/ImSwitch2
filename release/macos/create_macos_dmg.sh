#!/usr/bin/env bash
# Build ImSwitch2.app and its two launcher apps, and wrap them in a .dmg.
#
# The disk image holds three applications and the Applications link:
#   ImSwitch2.app                 everything (the ~400 MB bundle)
#   ImSwitch2 ImProcess.app       launcher: ImSwitch2.app --modules improcess
#   ImSwitch2 Config Studio.app   launcher: ImSwitch2.app --config-studio
# See make_launcher_app.sh for why launchers rather than three app copies.
#
#   bash release/macos/create_macos_dmg.sh
#
# Requirements:
#   * macOS 14+.  The build is not universal: it produces a bundle for the
#     architecture of the machine that builds it.
#   * Python 3.12, the version the release bundles are built with (3.11 at
#     the least: SciPy >= 1.16, which current macOS needs, has no wheels for
#     3.10).  Set PYTHON=/path/to/python3.12 to choose it; the default is
#     python3.12 when there is one, python3 otherwise.
#   * Nothing else.  `create-dmg` (brew install create-dmg) is used for a nicer
#     window layout when present, and `hdiutil` from the base system otherwise.
#
# Knobs:
#   PYTHON=...            interpreter to build the venv from (default python3.12)
#   IMSWITCH_SKIP_DMG=1   stop after the .app, skip imaging it
#
# The resulting .dmg is ad-hoc signed only, so Gatekeeper refuses it on first
# launch.  See docs/packaging.rst for what users have to do and for what
# notarising it properly would take.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BUILD_ROOT="$REPO_ROOT/build/macos"
VENV_DIR="$BUILD_ROOT/venv"
DIST_DIR="$BUILD_ROOT/dist"
WORK_DIR="$BUILD_ROOT/work"
STAGING_DIR="$BUILD_ROOT/staging"

APP_NAME="ImSwitch2"
APP_PATH="$DIST_DIR/$APP_NAME.app"
if [ -z "${PYTHON:-}" ]; then
    if command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON=python3; fi
fi

# ---------------------------------------------------------------------------
# Step 0: check everything up front.
# ---------------------------------------------------------------------------
# A missing prerequisite that only surfaces after a ten-minute PyInstaller run
# is a bad way to learn about it.
if [ "$(uname -s)" != "Darwin" ]; then
    echo "ERROR: this script builds a macOS bundle; run it on macOS." >&2
    exit 1
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "ERROR: $PYTHON not found.  Set PYTHON=/path/to/python3." >&2
    exit 1
fi
"$PYTHON" - <<'EOF' || exit 1
import sys
if sys.version_info < (3, 11):
    sys.exit(f'ERROR: Python 3.11+ required (3.12 recommended), got '
             f'{sys.version.split()[0]}: SciPy for 3.10 stops at 1.15, whose '
             f'_spropack current macOS refuses to load. Set PYTHON=...')
if sys.version_info[:2] != (3, 12):
    print('WARNING: the release bundles are built with Python 3.12')
print(f'>>> Building with Python {sys.version.split()[0]}')
EOF

VERSION="$("$PYTHON" -c "
import pathlib
ns = {}
exec(pathlib.Path('$REPO_ROOT/imswitch/__init__.py').read_text(), ns)
print(ns['__version__'])
")"
DMG_BASENAME="$APP_NAME-$VERSION-macOS-$(uname -m)"

echo ">>> Building $APP_NAME $VERSION for $(uname -m)"

# ---------------------------------------------------------------------------
# Step 1: a throwaway build environment.
# ---------------------------------------------------------------------------
# Deliberately NOT the development environment.  A dev env carries pytest,
# sphinx, debugpy, jupyter and whatever a past experiment left behind, and
# PyInstaller will happily pull a good deal of it into the bundle.  Installing
# the built wheel (not `pip install -e .`) also avoids the editable-install
# import hook, which PyInstaller's module graph handles poorly, and it is the
# only way the bundle ends up with correct `imswitch2` distribution metadata.
echo ">>> Creating clean build environment in $VENV_DIR"
rm -rf "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT"
"$PYTHON" -m venv "$VENV_DIR"
# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"
python -m pip install --upgrade pip build "pyinstaller>=6.11"

echo ">>> Building wheel"
# setuptools keeps intermediates in <repo>/build/lib and reuses them, so a file
# deleted since the last in-tree build comes back from the dead.  Plain
# `python -m build` (no --wheel) sidesteps that: it makes an sdist first and
# builds the wheel from *that*, unpacked in a temp dir.  Same as the PyPI
# workflow, which is why what ships to PyPI is clean.  The removal below is
# belt and braces for whatever else may be sitting in there.
rm -rf "$REPO_ROOT/build/lib" "$REPO_ROOT"/build/bdist.*
python -m build --outdir "$BUILD_ROOT/wheel" "$REPO_ROOT"
# With the `hardware` extra (NI-DAQ, pylablib, pyVISA, python-microscope):
# setup.cfg says what it holds, imswitch.spec collects what is installed.
WHEEL="$(ls "$BUILD_ROOT/wheel/"*.whl)"
python -m pip install "${WHEEL}[hardware,storm]"
# The device plugins the bundle carries (imswitch.spec,
# BUNDLED_DEVICE_PLUGINS), built from this checkout.  Not editable.
python -m pip install --no-deps "$REPO_ROOT/examples/plugins/imswitch-device-tis"

# ---------------------------------------------------------------------------
# Step 2: freeze.
# ---------------------------------------------------------------------------
echo ">>> Running PyInstaller"
pyinstaller "$REPO_ROOT/imswitch.spec" \
    --noconfirm --clean \
    --distpath "$DIST_DIR" \
    --workpath "$WORK_DIR"

if [ ! -d "$APP_PATH" ]; then
    echo "ERROR: PyInstaller did not produce $APP_PATH" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Step 3: qt.conf.
# ---------------------------------------------------------------------------
# Pins Qt's plugin/library lookup to the bundle's own Resources directory
# instead of letting it ask CoreFoundation at load time.  Qt's static
# initialisers run before any of our code does, and when that lookup returns
# something unexpected the process dies with no traceback to work from.
cat > "$APP_PATH/Contents/Resources/qt.conf" <<'EOF'
[Paths]
Prefix = .
EOF
echo ">>> Wrote qt.conf"

# ---------------------------------------------------------------------------
# Step 4: HDF5 library collision.
# ---------------------------------------------------------------------------
# h5py ships its own libhdf5 dylibs.  If any other wheel in the environment
# ships a different HDF5 build, PyInstaller keeps whichever it collected first,
# and h5py then loads against the wrong ABI -- which surfaces much later as a
# corrupt-file error when someone opens a recording.  Force h5py's copies to win.
H5PY_DYLIBS="$(python -c "import h5py, os; print(os.path.join(os.path.dirname(h5py.__file__), '.dylibs'))" 2>/dev/null || true)"
if [ -n "$H5PY_DYLIBS" ] && [ -d "$H5PY_DYLIBS" ]; then
    FRAMEWORKS_DIR="$APP_PATH/Contents/Frameworks"
    [ -d "$FRAMEWORKS_DIR" ] || FRAMEWORKS_DIR="$APP_PATH/Contents/MacOS/_internal"
    if [ -d "$FRAMEWORKS_DIR" ]; then
        echo ">>> Forcing h5py's HDF5 dylibs into the bundle"
        cp -f "$H5PY_DYLIBS"/libhdf5*.dylib "$FRAMEWORKS_DIR/" 2>/dev/null || true
    fi
fi

# ---------------------------------------------------------------------------
# Step 4b: launcher apps.
# ---------------------------------------------------------------------------
IMPROCESS_APP="$DIST_DIR/$APP_NAME ImProcess.app"
CONFIG_STUDIO_APP="$DIST_DIR/$APP_NAME Config Studio.app"
bash "$SCRIPT_DIR/make_launcher_app.sh" "$DIST_DIR" "$APP_NAME ImProcess" \
    "$APP_NAME-ImProcess" io.github.imswitch2.improcess \
    "$SCRIPT_DIR/$APP_NAME-ImProcess.icns" "$VERSION" -- --modules improcess
bash "$SCRIPT_DIR/make_launcher_app.sh" "$DIST_DIR" "$APP_NAME Config Studio" \
    "$APP_NAME-ConfigStudio" io.github.imswitch2.configstudio \
    "$SCRIPT_DIR/$APP_NAME-ConfigStudio.icns" "$VERSION" -- --config-studio

# ---------------------------------------------------------------------------
# Step 5: re-sign.
# ---------------------------------------------------------------------------
# PyInstaller signs the bundle as it builds it; the two steps above invalidate
# that signature.  On Apple Silicon an invalid signature is not a warning -- the
# loader refuses the binary -- so this has to happen after every mutation.
echo ">>> Re-signing (ad-hoc)"
codesign --force --deep --sign - "$APP_PATH"
codesign --force --deep --sign - "$IMPROCESS_APP"
codesign --force --deep --sign - "$CONFIG_STUDIO_APP"

# ---------------------------------------------------------------------------
# Step 6: self-test.
# ---------------------------------------------------------------------------
# Catches the quiet failures -- above all napari plugin metadata that did not
# make it into the bundle.  The viewer check needs a GL context, so it reports
# itself skipped when this runs without a display.
echo ">>> Self-testing the bundle"
"$APP_PATH/Contents/MacOS/$APP_NAME" --bundle-selftest
# The launchers only start ImSwitch2.app; check that they find it beside them.
for launcher in "$IMPROCESS_APP/Contents/MacOS/$APP_NAME-ImProcess" \
                "$CONFIG_STUDIO_APP/Contents/MacOS/$APP_NAME-ConfigStudio"; do
    command="$(IMSWITCH_LAUNCHER_DRY_RUN=1 "$launcher")"
    echo "    $(basename "$launcher") would run: $command"
    case "$command" in
        *"open -n -a "*"$APP_NAME.app --args"*) ;;
        *) echo "ERROR: $launcher does not find $APP_PATH beside it" >&2; exit 1 ;;
    esac
done

if [ "${IMSWITCH_SKIP_DMG:-0}" = "1" ]; then
    echo
    echo ">>> IMSWITCH_SKIP_DMG=1, stopping after the .app"
    echo "    App: $APP_PATH"
    exit 0
fi

# ---------------------------------------------------------------------------
# Step 7: DMG.
# ---------------------------------------------------------------------------
echo ">>> Building $DMG_BASENAME.dmg"
DMG_PATH="$BUILD_ROOT/$DMG_BASENAME.dmg"
rm -rf "$STAGING_DIR" "$DMG_PATH"
mkdir -p "$STAGING_DIR"
cp -R "$APP_PATH" "$STAGING_DIR/$APP_NAME.app"
cp -R "$IMPROCESS_APP" "$CONFIG_STUDIO_APP" "$STAGING_DIR/"

if command -v create-dmg >/dev/null 2>&1; then
    # Nicer: a sized window with the app and an Applications drop target.
    create-dmg \
        --volname "$APP_NAME $VERSION" \
        --volicon "$SCRIPT_DIR/$APP_NAME.icns" \
        --window-pos 200 120 \
        --window-size 720 460 \
        --icon-size 96 \
        --icon "$APP_NAME.app" 140 150 \
        --icon "$APP_NAME ImProcess.app" 140 320 \
        --icon "$APP_NAME Config Studio.app" 320 320 \
        --app-drop-link 540 150 \
        --no-internet-enable \
        "$DMG_PATH" \
        "$STAGING_DIR"
else
    # hdiutil ships with macOS, so the build needs no Homebrew.  The image is a
    # plain compressed one: no custom window layout and no Applications alias,
    # which costs presentation but nothing functional.
    echo ">>> create-dmg not found, using hdiutil (plain image)."
    echo "    For the laid-out window instead: brew install create-dmg"
    ln -s /Applications "$STAGING_DIR/Applications"
    hdiutil create \
        -volname "$APP_NAME $VERSION" \
        -srcfolder "$STAGING_DIR" \
        -ov -format UDZO \
        "$DMG_PATH"
fi

rm -rf "$STAGING_DIR"
deactivate

echo
echo "============================================="
echo " Build complete"
echo " Apps: $APP_PATH"
echo "       $IMPROCESS_APP"
echo "       $CONFIG_STUDIO_APP"
echo " DMG:  $DMG_PATH"
echo
echo " The DMG is ad-hoc signed, not notarised.  On first launch users must"
echo " right-click each app -> Open, or run:"
echo "   xattr -dr com.apple.quarantine /Applications/$APP_NAME*.app"
echo "============================================="
