# The ImControl window picture in the docs

Since 0.4.0 `docs/images/imcontrol-window.png` is a screenshot taken by hand
on a MoNaLISA microscope (live imaging of OMP25), so these scripts no longer
produce the picture the docs show. They made the earlier one and are kept for
a hardware-free full-window picture: ImControl on a two-colour confocal
setup, after a real scan of a simulated tubulin + vimentin sample, grabbed
with real OpenGL rendering.

Files:

- `make_setup.py` writes the setup `confocal_two_colour.json` into
  `$HOME/ImSwitchConfig/imcontrol_setups/`. Every name the GUI shows is a
  plain instrument name ("488 nm", "APD green", "Galvo X").
- `cell_tubulin_vimentin.json` is the sample: the shipped `tubulin` and
  `vimentin` phantoms as two stains of one field (AF488 and ATTO 647N).
- `shoot_imcontrol.py` starts ImSwitch, sets the lasers, runs the scan from
  the scan panel, applies auto levels and saves the window as a PNG. It also
  walks every visible text and reports any that contains "mock".

Run, from the repository root, with a private home so no saved layout
interferes:

```bash
export HOME=/some/empty/folder QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 PYTHONPATH=$PWD
python -c "import imswitch.imcommon.model.modulesconfigtools"   # creates ImSwitchConfig
V=$HOME/ImSwitchConfig/virtual_samples; mkdir -p $V/cell_tubulin_vimentin
cp tools/docs_screenshots/imcontrol_window/cell_tubulin_vimentin.json $V/
cp imswitch/_data/virtual_samples/tubulin/centerlines.npz  $V/cell_tubulin_vimentin/tubulin_centerlines.npz
cp imswitch/_data/virtual_samples/vimentin/centerlines.npz $V/cell_tubulin_vimentin/vimentin_centerlines.npz
cp imswitch/_data/virtual_samples/vimentin/compartments.png $V/cell_tubulin_vimentin/compartments.png
python tools/docs_screenshots/imcontrol_window/make_setup.py

# 3840x2160, as committed (on a machine with a display, drop xvfb-run)
QT_SCALE_FACTOR=2 xvfb-run -a -s "-screen 0 3840x2160x24" \
  python tools/docs_screenshots/imcontrol_window/shoot_imcontrol.py out.png \
  --power 0.4 0.5 --dwell 20e-6 --step 0.04 --size 24 21 --centre -3 -1 --page advanced
```

Under Xvfb, Qt's xcb platform needs the libxcb helper libraries
(`libxcb-icccm4`, `-image0`, `-keysyms1`, `-render-util0`, `-xinerama0`,
`-xkb1`, `libxkbcommon-x11-0`, `libxcb-util1`).

`--page simple` (the default) shows the Simple scan panel; `--size`, `--step`
and `--centre` choose the region.
