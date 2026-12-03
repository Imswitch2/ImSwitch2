"""The time-resolved workflows on several detectors of one Time Tagger, on
the shipped two-colour FLIM mock setup (the real mock card and the real
SwabianTimeTaggerManager, the scan driven through the detectors' own
workers): every detector gets its own product session, the scan runs once,
each detector's products are returned and saved under its own name with a
common run id, every session is cleared whatever happens, and one
detector's failure does not lose the others'. A single detector behaves
exactly as before."""

from __future__ import annotations

import re
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.imcontrol._test.unit.test_lifetime_mock_setup_smoke import (
    DWELL,
    NX,
    NY,
    SAMPLE_RATE,
    TWO_COLOUR_SETUP,
    _Nidaq,
    _ttl,
)
from imswitch.imcontrol.model.managers._scan_execution import PARTICIPANTS_KEY
from imswitch.imcontrol.model.managers.detectors.SwabianTimeTaggerManager import (
    SwabianTimeTaggerManager,
    _TTFlimWorker,
)
from imswitch.imcontrol.model.managers.TimeTaggerManager import TimeTaggerManager
from imswitch.imcontrol.model.SetupInfo import SetupInfo
from imswitch.imcontrol.model.timeresolved import (
    GateSpec,
    TimeResolvedScanConfig,
    compute_gate_images,
    load_products,
    load_run,
)
from imswitch.imcontrol.model.workflows import (
    BinnedPhotonArrivalParams,
    BinnedPhotonArrivalWorkflow,
    GatedSTEDParams,
    GatedSTEDWorkflow,
    TauSTEDParams,
    TauSTEDWorkflow,
    TimeResolvedScanWorkflow,
    TimeResolvedWorkflowParams,
)
from imswitch.imcontrol.model.workflows.facade import (
    MicroscopeFacade,
    TimeResolvedDetectorFacade,
    build_facade_from_master,
)

pytestmark = pytest.mark.nohardware

NAMES = ['FLIM_green', 'FLIM_red']


class _Detectors:
    """The detectors manager slice the facade uses (lookup and leases)."""

    def __init__(self, items):
        self._items = dict(items)
        self.leases = []

    def getAllDeviceNames(self, condition=None):
        return list(self._items)

    def __getitem__(self, name):
        return self._items[name]

    def acquire(self, names, purpose):
        self.leases.extend(names)
        return tuple(names)

    def release(self, handle):
        for name in handle:
            self.leases.remove(name)


@pytest.fixture
def rig(qapp):
    setup = SetupInfo.from_json(TWO_COLOUR_SETUP.read_text(encoding='utf-8'), infer_missing=True)
    nidaq = _Nidaq()
    card = TimeTaggerManager(setup.timeTagger, setup, nidaq)
    detectors = {name: SwabianTimeTaggerManager(setup.detectors[name], name, nidaq,
                                                timeTaggerManager=card) for name in NAMES}
    manager = _Detectors(detectors)
    scans = []

    def scan(names=NAMES):
        """One scan of the participating detectors, through their workers."""
        scans.append(tuple(names))
        info = {PARTICIPANTS_KEY: list(names), 'img_dims': [NX, NY],
                'img_axes_phys': ['x', 'y'], 'pixel_sizes': [0.1, 0.1],
                'dwell_time': DWELL / SAMPLE_RATE, 'n_linesteps': 1, 'tot_scan_time_s': 1.0}
        nidaq.sigScanBuilt.emit(info, {'TTLCycleSignalsDict': _ttl()}, [])
        for name in names:
            detector = detectors[name]
            assert detector._preparedScanGeneration is not None, nidaq.scanBuildFailures
            detector._activeScanGeneration = detector._preparedScanGeneration
            worker = _TTFlimWorker(detector, detector._preparedScanGeneration)
            worker.sigFrameReady.connect(detector._on_frame_ready)
            worker.signal_done()
            worker.run()

    master = SimpleNamespace(detectorsManager=manager)
    yield SimpleNamespace(detectors=detectors, manager=manager, master=master, card=card,
                          scan=scan, scans=scans)
    for detector in detectors.values():
        detector.clearTimeResolvedProducts()


def _facade(rig, names=NAMES):
    return build_facade_from_master(rig.master, time_resolved_detector_names=list(names),
                                    hwp_name=None, qwp_name=None)


def _owners(rig):
    return {name: d.timeResolvedSessionOwner() for name, d in rig.detectors.items()}


def _params(tmp_path, cls=BinnedPhotonArrivalParams, **kwargs):
    kwargs.setdefault('measurement_name', 'two_cubes')
    return cls(save_folder=tmp_path, timeout_s=5.0, **kwargs)


class _Wrapped:
    """A detector facade whose ``clear`` / ``wait_for_final`` can fail."""

    def __init__(self, inner, clear_error=None, wait_error=None):
        self._inner = inner
        self.clear_error = clear_error
        self.wait_error = wait_error
        self.name = inner.name

    def acquisition_lease(self):
        return self._inner.acquisition_lease()

    def configure(self, config, owner=None):
        return self._inner.configure(config, owner)

    def wait_for_final(self, timeout_s=None, owner=None):
        if self.wait_error is not None:
            raise self.wait_error
        return self._inner.wait_for_final(timeout_s, owner)

    def clear(self, owner=None):
        if owner is not None and self.clear_error is not None:
            raise self.clear_error
        return self._inner.clear(owner)


# --------------------------------------------------------------------------- #
# The facade                                                                   #
# --------------------------------------------------------------------------- #


def test_the_facade_exposes_every_detector_by_name_and_the_first_as_time_resolved(rig):
    facade = _facade(rig)
    assert list(facade.time_resolved_detectors) == NAMES
    assert facade.time_resolved is facade.time_resolved_detectors['FLIM_green']
    assert facade.time_resolved_detectors['FLIM_red'].name == 'FLIM_red'
    # The single-name argument keeps working and comes first.
    one = build_facade_from_master(rig.master, time_resolved_detector_name='FLIM_red',
                                   hwp_name=None, qwp_name=None)
    assert list(one.time_resolved_detectors) == ['FLIM_red'] and one.time_resolved.name == 'FLIM_red'
    both = build_facade_from_master(rig.master, time_resolved_detector_name='FLIM_red',
                                    time_resolved_detector_names=NAMES,
                                    hwp_name=None, qwp_name=None)
    assert list(both.time_resolved_detectors) == ['FLIM_red', 'FLIM_green']


def test_the_scripting_api_builds_a_facade_of_several_detectors(rig, tmp_path):
    from unittest.mock import MagicMock

    from imswitch.imcontrol.controller.controllers.WorkflowFacadeController import (
        WorkflowFacadeController,
    )
    controller = WorkflowFacadeController(
        setupInfo=MagicMock(), commChannel=MagicMock(), master=rig.master, widget=MagicMock(),
        factory=MagicMock(), moduleCommChannel=MagicMock())
    facade = controller.buildWorkflowFacade(time_resolved_detector_names=NAMES,
                                            hwp_name=None, qwp_name=None)
    assert list(facade.time_resolved_detectors) == NAMES
    result = BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert set(result.products_by_detector) == set(NAMES) and len(rig.scans) == 1


# --------------------------------------------------------------------------- #
# Two detectors, one scan                                                      #
# --------------------------------------------------------------------------- #


def test_two_detectors_one_scan_both_cubes_saved_with_a_common_run(rig, tmp_path):
    result = BinnedPhotonArrivalWorkflow(_facade(rig), _params(tmp_path)).run(acquisition=rig.scan)

    assert rig.scans == [tuple(NAMES)], 'the scan ran once'
    assert list(result.products_by_detector) == NAMES and result.errors_by_detector == {}
    assert _owners(rig) == {name: None for name in NAMES}, 'no session stays armed'
    assert rig.manager.leases == [], 'every lease is released'
    assert not rig.card.scanHeld
    # The first detector is the result's products / output_paths.
    assert result.detector_name == 'FLIM_green'
    assert result.products is result.products_by_detector['FLIM_green']
    assert result.output_paths == result.output_paths_by_detector['FLIM_green']
    cubes = {name: p.cube_counts for name, p in result.products_by_detector.items()}
    for name, cube in cubes.items():
        assert cube is not None and cube.shape == (NY, NX, 391) and cube.sum() > 0, name
    a, b = (c.sum(axis=(0, 1)).astype(float) for c in cubes.values())
    assert not np.allclose(a / a.sum(), b / b.sum()), 'two inputs, two decays'

    # One set of files per detector, its name in it, one time stamp.
    h5 = {name: paths['h5'] for name, paths in result.output_paths_by_detector.items()}
    stamps = set()
    for name, path in h5.items():
        match = re.fullmatch(rf'two_cubes_{name}_(\d{{6}})\.h5', path.name)
        assert match, path.name
        stamps.add(match.group(1))
        assert path.with_name(path.stem + '_intensity.tif').is_file()
    assert len(stamps) == 1

    # The run id and the siblings in every file; read back alone and as a set.
    for name, path in h5.items():
        with h5py.File(path, 'r') as f:
            assert f.attrs['run_id'] == result.run_id
        products = load_products(path)
        run = products.metadata['run']
        assert run == {'run_id': result.run_id, 'detector': name, 'detectors': NAMES,
                       'files': {n: p.name for n, p in h5.items()}}
        np.testing.assert_array_equal(products.cube_counts, cubes[name])
    loaded = load_run(h5['FLIM_red'])
    assert list(loaded) == NAMES
    for name in NAMES:
        np.testing.assert_array_equal(loaded[name].cube_counts, cubes[name])


def test_a_single_detector_run_is_unchanged(rig, tmp_path):
    facade = build_facade_from_master(rig.master, time_resolved_detector_name='FLIM_green',
                                      hwp_name=None, qwp_name=None)
    result = BinnedPhotonArrivalWorkflow(facade, _params(tmp_path, measurement_name='one')).run(
        acquisition=lambda: rig.scan(['FLIM_green']))
    assert list(result.products_by_detector) == ['FLIM_green']
    assert result.products is result.products_by_detector['FLIM_green']
    assert result.output_paths is result.output_paths_by_detector['FLIM_green']
    assert re.fullmatch(r'one_\d{6}\.h5', result.output_paths['h5'].name), 'no detector in the name'
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        p.name for p in result.output_paths.values())
    assert load_products(result.output_paths['h5']).cube_counts.shape == (NY, NX, 391)
    assert list(load_run(result.output_paths['h5'])) == ['FLIM_green']


def test_a_facade_without_names_runs_its_time_resolved_detector_alone(rig, tmp_path):
    """A facade built by hand (``time_resolved`` only) works as before."""
    detector = rig.detectors['FLIM_green']
    facade = MicroscopeFacade(time_resolved=TimeResolvedDetectorFacade(detector))
    result = TimeResolvedScanWorkflow(facade, _params(tmp_path, cls=TimeResolvedWorkflowParams,
                                                      measurement_name='bare')).run(
        acquisition=lambda: rig.scan(['FLIM_green']))
    assert result.products.intensity.shape == (NY, NX)
    assert result.products.cube_counts is None
    assert re.fullmatch(r'bare_\d{6}\.h5', result.output_paths['h5'].name)


def test_a_refused_session_leaves_none_armed_and_names_the_detector(rig, tmp_path):
    red = rig.detectors['FLIM_red']
    red.configureTimeResolvedProducts(TimeResolvedScanConfig(), owner='script-1')
    with pytest.raises(RuntimeError, match='FLIM_red') as raised:
        BinnedPhotonArrivalWorkflow(_facade(rig), _params(tmp_path)).run(acquisition=rig.scan)
    assert 'no detector stays armed' in str(raised.value)
    assert rig.scans == [], 'refused before the scan'
    assert _owners(rig) == {'FLIM_green': None, 'FLIM_red': 'script-1'}, \
        "the green session was cleared, the script's untouched"
    assert rig.manager.leases == []
    assert list(tmp_path.iterdir()) == []


def test_a_clear_that_raises_does_not_keep_the_others_armed(rig, tmp_path):
    facade = _facade(rig)
    green = _Wrapped(facade.time_resolved_detectors['FLIM_green'],
                     clear_error=RuntimeError('card gone'))
    facade.time_resolved_detectors['FLIM_green'] = green
    facade.time_resolved = green
    with pytest.raises(RuntimeError, match=r'FLIM_green \(card gone\)'):
        BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert rig.detectors['FLIM_red'].timeResolvedSessionOwner() is None, 'red was cleared'
    assert rig.manager.leases == []


def test_one_detector_failing_still_returns_and_saves_the_other(rig, tmp_path):
    facade = _facade(rig)
    facade.time_resolved_detectors['FLIM_red'] = _Wrapped(
        facade.time_resolved_detectors['FLIM_red'], wait_error=TimeoutError('no final frame'))
    result = BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert list(result.products_by_detector) == ['FLIM_green']
    assert isinstance(result.errors_by_detector['FLIM_red'], TimeoutError)
    assert _owners(rig) == {name: None for name in NAMES}, 'the failed one is cleared too'
    path = result.output_paths_by_detector['FLIM_green']['h5']
    assert re.fullmatch(r'two_cubes_FLIM_green_\d{6}\.h5', path.name), 'named as one of several'
    run = load_products(path).metadata['run']
    assert run['detectors'] == NAMES and list(run['files']) == ['FLIM_green']
    assert list(load_run(path)) == ['FLIM_green']


def test_the_first_detector_failing_makes_the_second_the_result(rig, tmp_path):
    facade = _facade(rig)
    facade.time_resolved_detectors['FLIM_green'] = _Wrapped(
        facade.time_resolved_detectors['FLIM_green'], wait_error=TimeoutError('late'))
    result = BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert result.detector_name == 'FLIM_red'
    assert result.products is result.products_by_detector['FLIM_red']
    assert result.output_paths == result.output_paths_by_detector['FLIM_red']


def test_strict_raises_after_saving_the_others(rig, tmp_path):
    facade = _facade(rig)
    facade.time_resolved_detectors['FLIM_red'] = _Wrapped(
        facade.time_resolved_detectors['FLIM_red'], wait_error=TimeoutError('no final frame'))
    with pytest.raises(RuntimeError, match='strict run: FLIM_red'):
        BinnedPhotonArrivalWorkflow(facade, _params(tmp_path, strict=True)).run(acquisition=rig.scan)
    assert [p.name for p in tmp_path.glob('*.h5')][0].startswith('two_cubes_FLIM_green_')
    assert _owners(rig) == {name: None for name in NAMES}


def test_all_detectors_failing_raises_and_saves_nothing(rig, tmp_path):
    facade = _facade(rig)
    for name in NAMES:
        facade.time_resolved_detectors[name] = _Wrapped(
            facade.time_resolved_detectors[name], wait_error=TimeoutError(f'{name} late'))
    with pytest.raises(RuntimeError, match='no detector returned') as raised:
        BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert 'FLIM_green late' in str(raised.value) and 'FLIM_red late' in str(raised.value)
    assert list(tmp_path.iterdir()) == []
    assert _owners(rig) == {name: None for name in NAMES}


def test_a_single_detector_timeout_still_raises_as_before(rig, tmp_path):
    facade = build_facade_from_master(rig.master, time_resolved_detector_name='FLIM_green',
                                      hwp_name=None, qwp_name=None)
    facade.time_resolved_detectors['FLIM_green'] = facade.time_resolved = _Wrapped(
        facade.time_resolved, wait_error=TimeoutError('late'))
    with pytest.raises(TimeoutError, match='late'):
        BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(acquisition=rig.scan)
    assert rig.detectors['FLIM_green'].timeResolvedSessionOwner() is None


# --------------------------------------------------------------------------- #
# Per-detector settings and the Gated / Tau workflows                          #
# --------------------------------------------------------------------------- #


def test_each_detector_uses_its_own_binwidth_t0_and_peak_for_gates(rig, tmp_path):
    red = rig.detectors['FLIM_red']
    red.setParameter('binwidth_ps', 64)
    red.setParameter('t0_ps', 2000)
    gates = (GateSpec('early', 0.0, 1.0, reference='peak'),
             GateSpec('late', 2.0, 6.0, reference='peak'))
    params = _params(tmp_path, cls=GatedSTEDParams, gates=gates, capture_cube=True)
    result = GatedSTEDWorkflow(_facade(rig), params).run(acquisition=rig.scan)
    products = result.products_by_detector
    assert products['FLIM_green'].metadata['binwidth_ps'] == 32
    assert products['FLIM_red'].metadata['binwidth_ps'] == 64
    peaks = {name: p.metadata['peak_time_ns'] for name, p in products.items()}
    assert abs(peaks['FLIM_green'] - peaks['FLIM_red']) > 0.5, peaks
    for name, p in products.items():
        expected = compute_gate_images(p.cube_counts, p.t_axis_ns, gates, peaks[name])
        for gate in gates:
            np.testing.assert_array_equal(p.gate_images[gate.name], expected[gate.name])
            # ...and NOT what the other detector's peak would give.
        other = peaks['FLIM_red' if name == 'FLIM_green' else 'FLIM_green']
        wrong = compute_gate_images(p.cube_counts, p.t_axis_ns, gates, other)
        assert not np.array_equal(p.gate_images['early'], wrong['early']), name
    assert _owners(rig) == {name: None for name in NAMES}


def test_fit_by_detector_gives_one_detector_its_own_fit(rig, tmp_path):
    from imswitch.imcontrol.model.timeresolved import LifetimeFitConfig
    params = _params(tmp_path, cls=TimeResolvedWorkflowParams,
                     fit=LifetimeFitConfig(method='moment'),
                     fit_by_detector={'FLIM_red': LifetimeFitConfig(method='phasor')})
    assert params.to_scan_config('FLIM_green').fit.method == 'moment'
    assert params.to_scan_config('FLIM_red').fit.method == 'phasor'
    assert params.to_scan_config().fit.method == 'moment'


def test_tau_sted_on_two_detectors(rig, tmp_path):
    result = TauSTEDWorkflow(_facade(rig), _params(tmp_path, cls=TauSTEDParams)).run(
        acquisition=rig.scan)
    assert rig.scans == [tuple(NAMES)]
    for name in NAMES:
        lifetime = result.products_by_detector[name].lifetime_ns
        assert lifetime is not None and lifetime.shape == (NY, NX)
        assert result.output_paths_by_detector[name]['h5'].is_file()
    assert _owners(rig) == {name: None for name in NAMES}


def test_gated_sted_names_the_detector_missing_a_gate(rig, tmp_path):
    facade = _facade(rig)
    inner = facade.time_resolved_detectors['FLIM_red']

    class _DropsGate(_Wrapped):
        def wait_for_final(self, timeout_s=None, owner=None):
            products = inner.wait_for_final(timeout_s, owner)
            products.gate_images = {}
            return products
    facade.time_resolved_detectors['FLIM_red'] = _DropsGate(inner)
    gates = (GateSpec('early', 0.0, 1.0, reference='peak'),)
    with pytest.raises(RuntimeError, match='FLIM_red: early'):
        GatedSTEDWorkflow(facade, _params(tmp_path, cls=GatedSTEDParams, gates=gates)).run(
            acquisition=rig.scan)


def test_a_lease_per_detector_is_held_through_the_run(rig, tmp_path):
    seen = []
    facade = _facade(rig)
    BinnedPhotonArrivalWorkflow(facade, _params(tmp_path)).run(
        acquisition=lambda: (seen.append(sorted(rig.manager.leases)), rig.scan()))
    assert seen == [sorted(NAMES)] and rig.manager.leases == []


def test_save_run_products_can_force_or_suppress_the_detector_in_the_name(tmp_path):
    from imswitch.imcontrol.model.timeresolved import TimeResolvedScanProducts
    from imswitch.imcontrol.model.workflows.time_resolved import save_run_products
    products = TimeResolvedScanProducts(
        cube_counts=np.ones((2, 3, 4), dtype=np.uint32), cube_axes=('y', 'x', 'tcspc_bin'),
        t_axis_ns=np.arange(4, dtype=float), intensity=np.ones((2, 3), np.float32),
        lifetime_ns=None, gate_images={}, decay_counts=np.ones(4, np.float32),
        global_tau_ns=2.0, metadata={}, is_final=True)
    params = TimeResolvedWorkflowParams(save_folder=tmp_path, measurement_name='m', save_tiff=False)
    forced = save_run_products({'A': products}, params, name_by_detector=True)
    assert re.fullmatch(r'm_A_\d{6}\.h5', forced['A']['h5'].name)
    plain = save_run_products({'A': products}, params, detector_names=['A', 'B'],
                              name_by_detector=False, run_id='abc')
    assert re.fullmatch(r'm_\d{6}\.h5', plain['A']['h5'].name)
    assert load_products(plain['A']['h5']).metadata['run']['detectors'] == ['A', 'B']
    assert load_products(forced['A']['h5']).metadata['run']['detector'] == 'A'
    none = save_run_products({'A': products}, TimeResolvedWorkflowParams(
        save_folder=tmp_path, save_h5=False, save_tiff=False))
    assert none == {'A': {}}
