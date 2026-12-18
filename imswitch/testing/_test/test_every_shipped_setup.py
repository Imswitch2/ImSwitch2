"""Every shipped virtual microscope, started for real and used.

Each mock setup under ``imcontrol_setups/mock/`` (and ``example_no_hardware.json``)
is started once in the real application (``imswitch.testing.run``: the real
``main()``, ImControl, a throwaway HOME) and driven by
``_every_setup_script.py``, which uses the script API the way a user's script
does and reports what it saw. The tests below assert on that report. The
setups are found on disk, and what is asked of each one follows from what its
file declares (its panels, detectors, lasers, stages, scan block), so a new
mock setup is covered the day it is added.

One run per setup serves all its tests (it is cached on disk, also across
xdist workers). ``IMSWITCH_EVERY_SETUP_KEEP=<folder>`` keeps the runs there.
"""
import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

import imswitch
from imswitch.testing import RigResult, run

pytestmark = [
    pytest.mark.nohardware,
    pytest.mark.skipif(os.name == 'nt', reason='imswitch.testing cannot isolate the user '
                                               'folder on Windows'),
]

SETUP_ROOT = Path(imswitch.__file__).parent / '_data' / 'user_defaults' / 'imcontrol_setups'
SCRIPT = Path(__file__).with_name('_every_setup_script.py')

#: Panels whose widget needs a package ImSwitch does not require. Without it
#: the application says so in the panel and logs one error; the rest of the
#: setup must work all the same, and that is what is tested then.
OPTIONAL_PANEL_PACKAGES = {'SLMs': 'slmcore'}


def shippedMockSetups():
    """Every shipped setup that claims to run without hardware, from disk."""
    paths = sorted((SETUP_ROOT / 'mock').rglob('*.json'))
    paths.append(SETUP_ROOT / 'example_no_hardware.json')
    return paths


SETUPS = {path.name: path for path in shippedMockSetups()}
SPECS = {name: json.loads(path.read_text(encoding='utf-8')) for name, path in SETUPS.items()}


def _missingOptionalPanels(spec):
    import importlib.util
    return {key: package for key, package in OPTIONAL_PANEL_PACKAGES.items()
            if key in spec.get('availableWidgets', [])
            and importlib.util.find_spec(package) is None}


# ---------------------------------------------------------------------------
# One run per setup
# ---------------------------------------------------------------------------

_RUNS = {}
_FRESH = set()


def _sharedFolder(tmp_path_factory):
    keep = os.environ.get('IMSWITCH_EVERY_SETUP_KEEP')
    if keep:
        folder = Path(keep)
    else:
        base = tmp_path_factory.getbasetemp()
        # Under xdist each worker has a folder of its own below the session's.
        folder = (base.parent if os.environ.get('PYTEST_XDIST_WORKER') else base) / 'every_setup'
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _runSetup(name, folder):
    home = folder / Path(name).stem
    (home / 'rig').mkdir(parents=True, exist_ok=True)
    spec = SPECS[name]
    (home / 'rig' / 'every_setup_spec.json').write_text(json.dumps({
        'name': name, 'setup': spec,
        'missingOptionalPanels': _missingOptionalPanels(spec),
    }), encoding='utf-8')
    return run(SCRIPT, setup=name, modules=['imcontrol'], viewer='stub', home=home,
               timeout=240)


@pytest.fixture
def rigRun(request, tmp_path_factory):
    """The finished run of the setup this test is parametrized with."""
    import fcntl

    name = request.param
    if name in _RUNS:
        return _RUNS[name]
    folder = _sharedFolder(tmp_path_factory)
    cache = folder / f'{Path(name).stem}.result.json'
    if os.environ.get('IMSWITCH_EVERY_SETUP_KEEP') and name not in _FRESH:
        # A kept folder is for looking at the runs: this session starts them again.
        _FRESH.add(name)
        cache.unlink(missing_ok=True)
    with open(folder / f'{Path(name).stem}.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)      # another worker may be running this setup
        if cache.exists():
            result = RigResult(**json.loads(cache.read_text(encoding='utf-8')))
        else:
            result = _runSetup(name, folder)
            cache.write_text(json.dumps(dataclasses.asdict(result), default=repr),
                             encoding='utf-8')
    _RUNS[name] = result
    return result


def setups(having=lambda spec: True):
    """Parametrize a test over the setups whose file satisfies ``having``."""
    names = [name for name in SETUPS if having(SPECS[name])]
    return pytest.mark.parametrize('rigRun', names, indirect=True, ids=[n[:-5] for n in names])


def phaseOf(result, name):
    """The facts of one phase of the script; fails with the run's story when
    the phase did not run, raised, or logged an error."""
    phases = result.reported.get('phases', {})
    assert name in phases, f'phase "{name}" did not run\n{result.explain()}'
    entry = phases[name]
    assert entry['error'] is None, f'phase "{name}" raised:\n{entry["error"]}\n{result.explain()}'
    assert not entry['errorsLogged'], (
        f'phase "{name}" logged errors: {entry["errorsLogged"]}\n{result.explain()}')
    return entry['facts']


def specOf(result):
    return SPECS[Path(result.home).name + '.json']


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def test_the_shipped_mock_setups_are_found():
    assert len(SETUPS) >= 21, sorted(SETUPS)
    assert 'example_no_hardware.json' in SETUPS and 'simple_mock_setup.json' in SETUPS
    assert len(SETUPS) == len(shippedMockSetups()), 'two shipped mock setups share a file name'


# ---------------------------------------------------------------------------
# Boot, panels, devices
# ---------------------------------------------------------------------------

@setups()
def test_it_starts_without_an_error_or_a_dialog(rigRun):
    result = rigRun
    assert result.status not in ('boot-failed', 'crashed', 'hung'), result.explain()
    assert result.modules == ['imcontrol'], result.explain()
    atBoot = [e for e in result.errors if e['phase'] == 'boot']
    assert not atBoot, result.explain()
    assert not [d for d in result.dialogs if d['phase'] == 'boot'], result.explain()
    # An optional package that is missing is the one error a start may log.
    missing = _missingOptionalPanels(specOf(result))
    expected = [e for e in result.expectedErrors if e['phase'] == 'boot']
    assert len(expected) == len(missing), result.explain()


@setups()
def test_every_panel_of_the_setup_is_built_and_has_its_controller(rigRun):
    result = rigRun
    spec = specOf(result)
    facts = phaseOf(result, 'panels')
    wanted = set(spec['availableWidgets'])
    missing = set(_missingOptionalPanels(spec))
    assert wanted - missing <= set(facts['widgets']), (
        f'no widget for: {sorted(wanted - missing - set(facts["widgets"]))}')
    assert wanted - missing <= set(facts['controllers']), (
        f'no controller for: {sorted(wanted - missing - set(facts["controllers"]))}')
    assert wanted <= set(facts['docks'])
    assert set(facts['failedPanels']) == missing, facts['failedPanels']
    assert set(facts['panelBuildErrors']) == missing, facts['panelBuildErrors']
    # A panel has its own classes, not a placeholder (Scan: the cloak's, if any).
    for key in wanted - missing - {'Scan'}:
        assert facts['widgetTypes'][key] == f'{key}Widget', facts['widgetTypes']
        assert facts['controllerTypes'][key] == f'{key}Controller', facts['controllerTypes']
    if 'Scan' in wanted:
        frontend = spec['scan'].get('cloak') or spec['scan']['scanWidgetType']
        assert facts['widgetTypes']['Scan'] == f'ScanWidget{frontend}', facts['widgetTypes']
        assert facts['controllerTypes']['Scan'] == f'ScanController{frontend}'


@setups()
def test_every_device_started_as_configured(rigRun):
    result = rigRun
    spec = specOf(result)
    facts = phaseOf(result, 'devices')
    assert facts['startupIssues'] == [], facts['startupReport']
    assert facts['startupFailures'] == {}
    for status in facts['statuses']:
        if status['category'] == 'instrument':
            # Instruments are connected on demand (the Instruments panel);
            # the "instruments" test connects each one.
            assert status['connection'] != 'error', status
            continue
        assert status['connection'] not in ('error', 'disconnected'), status
        assert status['mode'] != 'absent', status
        assert not status['warning'], status
    # Every device of the file is there by name, through the script API.
    for kind, reported in (('detectors', 'detectors'), ('lasers', 'lasers'),
                           ('positioners', 'positioners'), ('rotators', 'rotators')):
        declared = sorted(spec.get(kind) or {})
        if facts[reported] is None:
            # The API of a device kind exists only with its panel.
            continue
        assert sorted(facts[reported]) == declared, (kind, facts[reported], declared)


# ---------------------------------------------------------------------------
# Stages, lasers, rotators, instruments
# ---------------------------------------------------------------------------

@setups(lambda spec: 'Positioner' in spec.get('availableWidgets', []) and spec.get('positioners'))
def test_every_stage_axis_moves_and_reads_back(rigRun):
    moves = phaseOf(rigRun, 'positioners')['moves']
    spec = specOf(rigRun)
    declared = {(name, axis) for name, info in spec['positioners'].items()
                for axis in info['axes']}
    assert {(m['positioner'], m['axis']) for m in moves} == declared
    for move in moves:
        assert move['afterRelative'] == pytest.approx(move['start'] + 1.5, abs=0.01), move
        assert move['afterAbsolute'] == pytest.approx(move['start'] + 0.5, abs=0.01), move
        assert move['inAllPositions'] == pytest.approx(move['afterAbsolute'], abs=0.01), move
        assert move['back'] == pytest.approx(move['start'], abs=0.01), move


@setups(lambda spec: 'Laser' in spec.get('availableWidgets', []) and spec.get('lasers'))
def test_every_laser_is_off_at_start_takes_a_value_and_switches(rigRun):
    lasers = phaseOf(rigRun, 'lasers')['lasers']
    assert sorted(entry['laser'] for entry in lasers) == sorted(specOf(rigRun)['lasers'])
    for entry in lasers:
        assert entry['activeAtStart'] is False, entry      # nothing emits at start-up
        assert entry['activeAfterOn'] is True and entry['activeAfterOff'] is False, entry
        if not entry['info'].get('binary'):
            assert entry['value'] == pytest.approx(entry['wanted']), entry
            assert entry['valueAfterReset'] == pytest.approx(entry['info']['min']), entry


@setups(lambda spec: 'Rotator' in spec.get('availableWidgets', []) and spec.get('rotators'))
def test_every_rotator_turns_and_reads_back(rigRun):
    rotators = phaseOf(rigRun, 'rotators')['rotators']
    assert sorted(entry['rotator'] for entry in rotators) == sorted(specOf(rigRun)['rotators'])
    for entry in rotators:
        assert entry['reached'] == pytest.approx(entry['target'], abs=0.5), entry
        assert entry['back'] == pytest.approx(entry['start'], abs=0.5), entry


@setups(lambda spec: bool(spec.get('instruments')))
def test_every_instrument_connects_and_measures(rigRun):
    instruments = phaseOf(rigRun, 'instruments')['instruments']
    assert sorted(e['instrument'] for e in instruments) == sorted(specOf(rigRun)['instruments'])
    for entry in instruments:
        assert entry['before'] == 'disconnected', entry     # not touched at start-up
        assert 'connected' in entry['connected']['summary'], entry
        assert len(entry['samples']) == 3 and all(entry['samples']), entry


# ---------------------------------------------------------------------------
# Cameras
# ---------------------------------------------------------------------------

def _cameraSetups(spec):
    return bool(spec.get('detectors')) and 'Recording' in spec.get('availableWidgets', [])


#: Detector managers that count photons at a scan position; the others are cameras.
POINT_DETECTORS = ('APDManager', 'TimeTaggerManager', 'SwabianTimeTaggerManager')


def _withSample(spec):
    return any(isinstance((d.get('managerProperties') or {}).get('mockSample'), dict)
               and (d['managerProperties']['mockSample'].get('excitation'))
               and d['managerName'] not in POINT_DETECTORS
               and 'Laser' in spec.get('availableWidgets', [])
               for d in (spec.get('detectors') or {}).values())


@setups(_withSample)
def test_a_camera_on_a_virtual_sample_is_dark_until_its_laser_is_on(rigRun):
    cameras = phaseOf(rigRun, 'snap')['cameras']
    checked = 0
    for camera, entry in cameras.items():
        if not entry['excitation']:
            continue
        checked += 1
        dark, lit, again = entry['dark'], entry['lit'], entry['darkAgain']
        # Dark is the camera's offset and its noise; lit shows structure, not
        # a uniform glow: the brightest pixels stand far out of the median.
        assert lit['p999'] - lit['p50'] > 10 * max(dark['std'], 1.0), (camera, dark, lit)
        assert lit['std'] > 3 * dark['std'], (camera, dark, lit)
        assert dark['p999'] - dark['p50'] < 10 * max(dark['std'], 1.0), (camera, dark)
        # The second snap is a new frame of the same scene, and the light is
        # gone again once the laser is off. Not for single molecules: at full
        # power the readout switches most of them off after the first frame,
        # as Alexa 647 does (a calibrated laser's full range is 100 % since
        # getLaserInfo says so; it was 5 %).
        if entry.get('modality') != 'smlm':
            assert entry['second']['mean'] == pytest.approx(lit['mean'], rel=0.2), (
                camera, entry)
        else:
            assert entry['second']['mean'] < lit['mean'], (camera, entry)
        assert again['mean'] == pytest.approx(dark['mean'], rel=0.05), (camera, dark, again)
    assert checked


def _onlyDataset(content, suffix='/data'):
    datasets = {name: entry for file in content.values()
                for name, entry in file['datasets'].items() if name.endswith(suffix)}
    assert len(datasets) == 1, sorted(datasets)
    return next(iter(datasets.items()))


@setups(_cameraSetups)
def test_a_snap_and_a_recording_of_the_camera_are_files_that_describe_themselves(rigRun):
    phases = rigRun.reported.get('phases', {})
    spec = specOf(rigRun)
    hasCamera = any(d['managerName'] not in POINT_DETECTORS
                    for d in (spec.get('detectors') or {}).values())
    if not hasCamera:
        # Point detectors only: the scan tests cover them, and the scan must have run.
        assert 'snap' not in phases
        phaseOf(rigRun, 'scan') if _scans(spec) else None
        return
    # A camera setup must have been found to have a camera: a change that
    # stops the script finding cameras must not turn every check into a pass.
    assert 'snap' in phases and 'record' in phases, sorted(phases)
    snap = phaseOf(rigRun, 'snapToFile')
    assert len(snap['files']) == 1 and snap['files'][0].endswith('.h5'), snap['files']
    name, data = _onlyDataset(snap['content'])
    assert name == f"{snap['camera']}/data"
    assert data['shape'][0] == 1 and len(data['shape']) == 3

    record = phaseOf(rigRun, 'record')
    assert record['recordingAfter'] is False
    assert len(record['files']) == 1, record['files']
    name, data = _onlyDataset(record['content'])
    assert name == f"{record['camera']}/data"
    assert data['shape'][0] == record['frames'], data['shape']
    assert data['shape'][1:] == phaseOf(rigRun, 'snap')['cameras'][record['camera']]['dark'][
        'shape'], data['shape']
    assert data['axes'] == 'TYX'
    assert len(data['element_size_um']) == 3 and data['element_size_um'][1] > 0
    assert data['element_size_um'][1] == data['element_size_um'][2]
    for attribute in ('recording:actual_frames', 'recording:planned_frames',
                      'recording:completion_outcome', 'recording:detector_simulated'):
        assert attribute in data['attrs'], data['attrs']
    assert data['stats']['max'] > 0


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------

def _scans(spec):
    return ('Scan' in spec.get('availableWidgets', [])
            and (spec.get('scan') or {}).get('scanWidgetType') != 'Expert')


@setups(_scans)
def test_the_scan_the_panel_opens_with_runs_to_its_end_within_a_minute(rigRun):
    """A virtual microscope whose Run does nothing useful out of the box
    (refused as too long, or minutes of waiting) cannot be tested on."""
    facts = phaseOf(rigRun, 'scan')
    assert facts['seconds'] < 60


@setups(_scans)
def test_a_recorded_scan_is_one_file_with_the_scan_in_it(rigRun):
    phases = rigRun.reported.get('phases', {})
    if 'scanRecording' not in phases:
        # Only where the scan does not gate the camera (no trigger line), and
        # on the one setup whose default recorded scan is too heavy (see
        # _every_setup_script.py).
        spec = specOf(rigRun)
        if Path(rigRun.home).name != 'simple_monalisa_mock_scan_setup':
            assert all(d.get('digitalLine') is None for d in spec['detectors'].values()), spec[
                'detectors']
        return
    facts = phaseOf(rigRun, 'scanRecording')
    assert facts['recordingAfter'] is False
    assert len(facts['files']) == 1, facts['files']
    name, data = _onlyDataset(facts['content'])
    assert name == f"{facts['detector']}/data"
    assert data['axes'].endswith('YX') and len(data['axes']) == len(data['shape'])
    assert len(data['element_size_um']) == 3
    assert min(data['shape'][-2:]) > 1
    assert 'recording:completion_outcome' in data['attrs']


# ---------------------------------------------------------------------------
# The whole run
# ---------------------------------------------------------------------------

@setups()
def test_the_whole_run_is_clean_and_it_shuts_down(rigRun):
    result = rigRun
    assert not [e for e in result.errors if e['phase'] == 'shutdown'], result.explain()
    result.check()
    assert result.returncode == 0, result.explain()


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
