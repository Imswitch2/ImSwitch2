"""Widefield demo: the Setup Modes panel and the Autofocus panel on the virtual
cell, driven through the script API -- one run of the real program.

Setup Modes. A mode stores the state of chosen panels and applying it drives the
hardware to match: here the Laser, Settings (camera) and Positioner panels. What a
mode names is the ground truth: after applying it the laser is on or off with the
stored power, the camera has the stored exposure, the stage jog steps are the stored
ones, and the stage itself has not moved (a mode never moves a stage). Nothing emits
until a mode that switches the laser on is applied: the first frame of the run is the
camera's dark level (offset 100 counts) and so is the frame after the mode that
stores the laser off.

Autofocus. The mock cell lies in focus at the Focus Z drive's z = 0 (``focusUm`` of
the camera's ``mockSample`` is 0 and the tubulin image sits at plane 0,
docs/virtual-microscope.rst): a plane ``dz`` away is blurred with the sigma
``sqrt(sigma0^2 + (0.5 dz tan(alpha))^2)``, its photons spread, so the gradient
variance the autofocus maximises peaks sharply at 0. The reference here is a sweep of
the same sharpness measure, one snap per micrometre, taken independently of the panel.
"""
import pytest

from ._acquire_then_process import story

pytestmark = pytest.mark.nohardware

SCRIPT = '''
import numpy as np

CAMERA, LASER, STAGE, FOCUS = 'Camera', '640', 'Stage XY', 'Focus Z'
controllers = rig.controllers['imcontrol'].controllers
afocus = controllers['Autofocus']
positioner = controllers['Positioner']


def snap():
    return np.asarray(api.imcontrol.snapImage(True)[CAMERA], dtype=float)


def sharpness(image):
    image = image[:512, :512]       # the panel's frame crop of the setup
    return float(np.var(np.diff(image, axis=1)) + np.var(np.diff(image, axis=0)))


def z():
    return float(api.imcontrol.getPositionerPosition(FOCUS, 'Z'))


def positions():
    # a copy: the call may hand out the positioners' own dictionaries
    return {name: dict(axes) for name, axes in api.imcontrol.getPositionerPositions().items()}


def jogSteps():
    return positioner.getComponentState()['step_sizes']


# -- Setup modes ---------------------------------------------------------------
boot = dict(active=bool(api.imcontrol.getLaserActive(LASER)),
            exposure=float(api.imcontrol.getDetectorParameter(CAMERA, 'exposure')),
            darkMean=float(snap().mean()))
api.imcontrol.movePositioner(STAGE, 'X', 4.0)
api.imcontrol.movePositioner(STAGE, 'Y', 2.0)
rig.waitUntil(lambda: positions()[STAGE] == {'X': 4.0, 'Y': 2.0},
              timeout=30, what='the stage to arrive')
positionsBefore = positions()

PANELS = ['Laser', 'Settings', 'Positioner']
# "imaging": laser on at 3 V, 25 ms, 0.5 um jog steps.
api.imcontrol.setLaserValue(LASER, 3)
api.imcontrol.setLaserActive(LASER, True)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 25)
api.imcontrol.setPositionerStepSize(STAGE, 0.5)
api.imcontrol.saveSetupMode('imaging', PANELS, description='laser on')
# "standby": laser power chosen but off, 40 ms, 0.2 um jog steps.
api.imcontrol.setLaserActive(LASER, False)
api.imcontrol.setLaserValue(LASER, 2)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 40)
api.imcontrol.setPositionerStepSize(STAGE, 0.2)
api.imcontrol.saveSetupMode('standby', PANELS, description='laser off')
modes = api.imcontrol.listSetupModes()


def state():
    return dict(active=bool(api.imcontrol.getLaserActive(LASER)),
                value=float(api.imcontrol.getLaserValue(LASER)),
                exposure=float(api.imcontrol.getDetectorParameter(CAMERA, 'exposure')),
                steps=dict(jogSteps()[STAGE]), positions=positions(),
                mean=float(snap().mean()))


# Scramble everything the modes name, then apply them one after the other.
api.imcontrol.setLaserValue(LASER, 0.5)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 100)
api.imcontrol.setPositionerStepSize(STAGE, 0.05)
scrambled = state()
api.imcontrol.loadSetupMode('imaging')
sleep(0.5)
imaging, imagingResult = state(), api.imcontrol.getLastSetupModeLoadResult()
api.imcontrol.loadSetupMode('standby')
sleep(0.5)
standby, standbyResult = state(), api.imcontrol.getLastSetupModeLoadResult()
api.imcontrol.setPositioner(STAGE, 'X', 0.0)
api.imcontrol.setPositioner(STAGE, 'Y', 0.0)
rig.waitUntil(lambda: positions()[STAGE] == {'X': 0.0, 'Y': 0.0},
              timeout=30, what='the stage to return')

# -- Autofocus -----------------------------------------------------------------
api.imcontrol.setLaserValue(LASER, 5)
api.imcontrol.setLaserActive(LASER, True)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)
reference = {}
for um in range(-4, 5):                                   # an independent sweep
    api.imcontrol.setPositioner(FOCUS, 'Z', float(um))
    sleep(0.4)
    reference[um] = sharpness(snap())


def autofocus(start, rangeUm, stepUm):
    api.imcontrol.setPositioner(FOCUS, 'Z', float(start))
    sleep(0.5)
    atStart = sharpness(snap())
    api.imcontrol.autoFocus(float(rangeUm), float(stepUm))
    sleep(0.5)
    rig.waitUntil(lambda: afocus._widget.focusButton.isEnabled(), timeout=60,
                  what='the autofocus search to end')
    found = z()
    zs, values = afocus._widget.focusPlotCurve.getData()
    sleep(0.3)
    return dict(start=start, rangeUm=rangeUm, stepUm=stepUm, found=found, atStart=atStart,
                atFound=sharpness(snap()), curveZ=[float(v) for v in zs],
                curve=[float(v) for v in values],
                stageAfter=positions()[STAGE])


near = autofocus(2, 10, 1)       # a start within a few um: the common case
far = autofocus(6, 20, 2)        # focus well off the centre of the search window
api.imcontrol.setLaserActive(LASER, False)
rig.screenshot('autofocus_and_setup_modes')

rig.report(boot=boot, positionsBefore=positionsBefore, modes=modes, scrambled=scrambled,
           imaging=imaging, imagingResult=imagingResult, standby=standby,
           standbyResult=standbyResult, reference={str(k): v for k, v in reference.items()},
           near=near, far=far)
'''


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('autofocus'), demo='widefield',
                 modules=('imcontrol',))


def test_nothing_emits_until_a_mode_switches_the_laser_on(r):
    dark = r['boot']['darkMean']
    assert r['boot']['active'] is False
    assert dark == pytest.approx(100.0, abs=1.0)          # the camera's offset counts
    assert r['modes'] == ['imaging', 'standby']
    # The mode with the laser stored off leaves it off: still the dark level.
    assert r['standby']['active'] is False
    assert r['standby']['mean'] == pytest.approx(dark, abs=1.0)
    # The mode with the laser on lights the cell.
    assert r['imaging']['active'] is True
    assert r['imaging']['mean'] > dark + 30


def test_applying_a_mode_sets_the_lasers_the_camera_and_the_jog_steps_it_names(r):
    scrambled = r['scrambled']
    assert (scrambled['active'], scrambled['value'], scrambled['exposure']) == (False, 0.5, 100.0)
    assert scrambled['steps'] == {'X': 0.05, 'Y': 0.05}

    imaging, standby = r['imaging'], r['standby']
    assert imaging['value'] == 3 and imaging['exposure'] == 25.0
    assert imaging['steps'] == {'X': 0.5, 'Y': 0.5}
    # The stored power is applied even when the mode leaves the laser off.
    assert standby['value'] == 2 and standby['exposure'] == 40.0
    assert standby['steps'] == {'X': 0.2, 'Y': 0.2}
    for result in (r['imagingResult'], r['standbyResult']):
        assert result['requestedSucceeded'] and not result['failures'] and not result['blocked']


def test_a_mode_never_moves_a_stage(r):
    before = r['positionsBefore']
    assert before['Stage XY'] == {'X': 4.0, 'Y': 2.0}
    assert r['scrambled']['positions'] == before
    assert r['imaging']['positions'] == before
    assert r['standby']['positions'] == before


def test_the_mock_cell_is_in_focus_at_z_zero(r):
    reference = {int(k): v for k, v in r['reference'].items()}
    assert max(reference, key=reference.get) == 0
    # A sharp peak: one micrometre off loses a quarter or more of the sharpness.
    assert reference[1] < 0.8 * reference[0] and reference[-1] < 0.8 * reference[0]
    assert reference[4] < 0.7 * reference[0]


def test_autofocus_finds_the_focal_plane_from_a_start_a_few_micrometres_off(r):
    near = r['near']
    # Measured: 0.04 um from z = 0 (starts of -2, 0, 2 um all within 0.13 um).
    assert near['found'] == pytest.approx(0.0, abs=0.5)
    # The search window is the one asked for: +-5 um around the start, in 1 um steps.
    assert near['curveZ'] == pytest.approx([-3 + i for i in range(11)])
    # The sharpness the panel plotted peaks at the plane it went to.
    assert near['curveZ'][near['curve'].index(max(near['curve']))] == pytest.approx(0.0, abs=1.0)
    # The image is sharper where it ended than where it began (measured 555 against
    # 483), and about as sharp as the best plane of the independent sweep.
    reference = max(r['reference'].values())
    assert near['atFound'] > 1.1 * near['atStart']
    assert near['atFound'] > 0.85 * reference
    # Only the focus drive moved.
    assert near['stageAfter'] == {'X': 0.0, 'Y': 0.0}


@pytest.mark.xfail(strict=False, reason=(
    'Autofocus fits one parabola to the whole sharpness curve and clips its apex to the '
    'swept window. The curve is a spike on a long tail, not a parabola: from z = 6 um with '
    'range 20 / step 2 the sweep is -4..16 um and holds the true peak (z = 0, 573) inside, '
    'but the fitted apex is at -6.9 um, clipped to -4.0, where the sharpness is 376 (the '
    'start, z = 6, has 330). Fixed on branch claude/project-thread-r5w4fm (estimateFocus: the '
    'best sampled plane, refined by its two neighbours); not strict so it passes once that '
    'branch is merged here.'))
def test_autofocus_with_the_focus_off_centre_of_the_search_window_still_finds_it(r):
    far = r['far']
    assert far['found'] == pytest.approx(0.0, abs=1.0), far
