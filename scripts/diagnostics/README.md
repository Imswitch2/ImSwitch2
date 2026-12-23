# Hardware diagnostic scripts

One-off probes that need physical hardware. They are not part of the automated
test suite, have no assertions, and are run by hand on the rig, in the
ImSwitch2 environment, from the repository root.

| Script | Purpose |
|---|---|
| `ai_nidaq_tests.py` | NI-DAQ analog input check: continuously reads voltage from `Dev1/ai1`. |
| `benchmark_storage_profiles.py` | No hardware: writes synthetic frames with each storage profile (HDF5 and TIFF, one thread like the recorder's writer) and prints frames/s, run-to-run range and compression ratio, to remeasure the table in the Recording chapter (`--size`, `--frames`, `--repeats`). |
| `bsc203_diag.py` | Talks to a Thorlabs BSC203 directly (no ImSwitch) to dump status, home, move, and measure true steps/mm and direction (`status`, `monitor`, `home`, `calibrate`, `moveabs`). |
| `diagnose_tis_camera.py` | Checks The Imaging Source camera at system level (driver, USB, process lock) to tell hardware problems from ImSwitch problems. |
| `fiji_macro_roundtrip.py` | Checks the `fiji-macro` step against your own Fiji (no microscope): starts a headless Fiji host, prints the environment manifest the step records, runs the role-model macro on a synthetic image and reports PASS/FAIL against numpy (`--fiji <folder> [--python <fijiPython>]`). |
| `gpu_check.py` | No microscope: says what *Auto* chooses on this computer (PyTorch on CUDA or Apple MPS, or the CPU, and why), the FFT self-check, and times Richardson-Lucy and the FFT panel on CPU and GPU with how far the results differ (`--size`, `--planes`, `--iterations`). |
| `ic4_cam.py` | Standalone IC4 probe: verifies one distinct frame per software or hardware trigger via a `QueueSink`. |
| `measure_laser_rep_rate.py` | Measures the laser repetition rate and period jitter on a Swabian Time Tagger without the GUI: the same measurement `facade.time_tagger.rep_rate()` makes from a script (sync divided, conditional filter off, card restored afterwards). The result feeds the FLIM detector's `laser_rep_rate_mhz`; `--simulation` runs it on the mock card. |
| `repro-single-axis-scan.py` | Demonstrator that single-axis and degenerate galvo/piezo scan designs generate (historical crash repro). |
| `smaract_stage_check.py` | SmarACT stage through ImSwitch's manager and the setup's `SmarACT` positioner: reads the position, moves each axis once, moves every axis to 0. Asks before the stage moves. |

For automated tests that run in CI see `imswitch/imcontrol/_test/`. Operator
tools live in `scripts/utilities/`; developer generators in `tools/`.
