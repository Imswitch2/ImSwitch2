"""Tutorial timetagger 15 -- Two FLIM detectors, one scan: both cubes saved.

You will learn
  * ``buildWorkflowFacade(time_resolved_detector_names=[...])``: one facade
    for every FLIM detector of the setup, by name in
    ``facade.time_resolved_detectors``
  * that the time-resolved workflows (here ``BinnedPhotonArrivalWorkflow``)
    then arm every detector, run the scan ONCE, collect each detector's
    final frame and disarm them all again, whatever happens
  * the files of such a run: one set per detector, named
    ``<measurement>_<detector>_<HHMMSS>.h5`` with the same time stamp, and a
    common run id in each file -- ``load_run()`` reads the set back from any
    one of them
  * ``result.products_by_detector`` / ``output_paths_by_detector`` /
    ``errors_by_detector``: a detector that fails does not take the others'
    results with it

Setup
  Mock setup:   galvo_two_colour_flim_mock_setup.json
  It simulates: the 64 x 64 pixel FLIM scan of tutorial 11 with two FLIM
                detectors on one simulated Time Tagger (FLIM_green on
                apd_green, FLIM_red on apd_red) against one laser sync; the
                two inputs see different lifetimes. Each cube is
                64 x 64 x 391 bins (6 MB).
  Your own microscope: two (or more) SwabianTimeTaggerManager detectors
                with measurement "flim", each with its own photon_input.
                Each keeps its own binwidth, t0 and rep rate; peak-relative
                gates resolve against each detector's own peak. A 512 x 512
                cube at 391 bins is 400 MB PER detector.

Next: the Lifetime widget does the same with "Keep histograms (per-pixel)"
      ticked: Run once keeps every detector's cube for Save.
"""

import os

from imswitch.imcontrol.model.timeresolved import load_gate_preset, load_run
from imswitch.imcontrol.model.workflows import (
    BinnedPhotonArrivalParams,
    BinnedPhotonArrivalWorkflow,
)

helpers = importScript('timetagger_helpers.py')
tt = helpers.findTimeTagger()
PARAMS = os.path.join(getScriptDirPath(), 'scan_params', 'flim_scan_64px.json')
PRESET = os.path.join(getScriptDirPath(), 'gate_presets', 'sted_early_late.json')

# Every FLIM detector of the setup (helpers.findFlimDetector() returns the
# first one; a counting detector has no time axis and is left out).
DETECTORS = [name for name in api.imcontrol.getDetectorNames()
             if api.imcontrol.getDetectorParameters(name).get('measurement', {}).get('value') == 'flim']
if len(DETECTORS) < 2:
    raise RuntimeError('This tutorial needs two FLIM detectors; the setup has '
                       f'{", ".join(DETECTORS) or "none"}.')
print('FLIM detectors:', ', '.join(DETECTORS))

backup, design = helpers.loadScanParams(PARAMS)
# Every detector takes part in the scan.
enabledWas = {name: helpers.setFlimEnabled(name, True) for name in DETECTORS}
try:
    facade = api.imcontrol.buildWorkflowFacade(time_resolved_detector_names=DETECTORS)
    print('facade.time_resolved_detectors:', ', '.join(facade.time_resolved_detectors))
    gates = load_gate_preset(PRESET)['gates']

    params = BinnedPhotonArrivalParams(
        gates=gates,
        save_folder=api.imcontrol.getRecFolder(),
        measurement_name='tutorial15_two_cubes',
        save_h5=True, save_npz=False, save_tiff=True,
        timeout_s=120.0,
    )
    result = BinnedPhotonArrivalWorkflow(facade, params).run()
    print(f'run {result.run_id}: one scan, {len(result.products_by_detector)} detectors')
    for name, products in result.products_by_detector.items():
        meta = products.metadata
        print(f'  {name}: cube {products.cube_counts.shape} {products.cube_counts.dtype}, '
              f'{int(products.decay_counts.sum()):,} photons, global tau '
              f'{products.global_tau_ns:.2f} ns, binwidth {meta["binwidth_ps"]} ps, '
              f'peak at {meta["peak_time_ns"]:.2f} ns')
        print(f'      {result.output_paths_by_detector[name]["h5"].name}')
    for name, error in result.errors_by_detector.items():
        print(f'  {name}: FAILED -- {error}')
    print()

    # Any one file of the run finds the others.
    first = result.output_paths_by_detector[DETECTORS[0]]['h5']
    loaded = load_run(first)
    print(f'load_run({first.name}): ' + ', '.join(
        f'{name} {p.cube_counts.shape}' for name, p in loaded.items()))
    for name, products in loaded.items():
        same = int(products.cube_counts.sum()) == int(
            result.products_by_detector[name].cube_counts.sum())
        if not same:
            raise RuntimeError(f'{name}: the saved cube is not what was measured')
        run = products.metadata['run']
        assert run['run_id'] == result.run_id and run['detector'] == name
    print('read back: every cube matches, and every file names the run and its siblings')

    shapes = {name: p.cube_counts.shape[:2] for name, p in loaded.items()}
    if len(set(shapes.values())) > 1:
        print('WARNING: the detectors returned different image sizes:', shapes)
finally:
    for name, previous in enabledWas.items():
        helpers.restoreFlimEnabled(name, previous)
    api.imcontrol.loadScanParamsFromFile(backup)
