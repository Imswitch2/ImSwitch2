"""A tilt calibration from manually focused points: fit, gates, file, panel."""

import csv
import json
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.controller.controllers.TilingController import TilingController
from imswitch.imcontrol.model.workflows.manual_tilt_calibration import (
    ManualTiltPoints, plane_z, points_and_plane_png,
)
from imswitch.imcontrol.model.workflows.stage_tilt_compensation import (
    TiltSafetyLimits, load_tilt_plane, plan_compensation,
)
from imswitch.imcontrol.model.workflows.spiral import SERPENTINE, tile_moves

SLOPE_X, SLOPE_Y = 0.004, -0.002   # µm of Z per µm of stage travel

#: Four corners and the centre of a 400 µm square whose corner is at (1000, 2000).
FIVE = [(1000., 2000.), (1400., 2000.), (1400., 2400.), (1000., 2400.), (1200., 2200.)]


def _z(x, y):
    return 50.0 + SLOPE_X * (x - 1000.) + SLOPE_Y * (y - 2000.)


def _five_points(noise=(0., 0., 0., 0., 0.)):
    points = ManualTiltPoints()
    for (x, y), dz in zip(FIVE, noise):
        points.add(x, y, _z(x, y) + dz)
    return points


def test_five_points_on_a_plane_give_its_slopes_in_stage_coordinates():
    points = _five_points()
    model = points.fit()
    assert model['slope_x_um_per_um'] == pytest.approx(SLOPE_X, abs=1e-12)
    assert model['slope_y_um_per_um'] == pytest.approx(SLOPE_Y, abs=1e-12)
    assert model['n_fit_points'] == 5
    assert points.problem() == ''
    assert max(map(abs, points.residuals_um())) < 1e-9
    assert plane_z(model, 1400., 2400.) == pytest.approx(_z(1400., 2400.))


def test_too_few_points_cannot_be_saved_and_say_how_many_are_needed(tmp_path):
    points = ManualTiltPoints()
    for x, y in FIVE[:3]:
        points.add(x, y, _z(x, y))
    assert 'at least 4' in points.problem()
    with pytest.raises(ValueError, match='at least 4'):
        points.save(tmp_path / 'cal', focus_positioner='Z', xy_positioner='Stage')
    assert not (tmp_path / 'cal').exists()


def test_points_on_one_line_are_refused_with_the_reason():
    points = ManualTiltPoints()
    for x in (0., 100., 200., 300., 400.):
        points.add(x, 2 * x, 1.0)
    assert points.fit() is None
    assert 'one line' in points.problem()


def test_a_second_point_at_the_same_xy_is_refused_and_changes_nothing():
    points = _five_points()
    with pytest.raises(ValueError, match='already at this XY'):
        points.add(1000.2, 2000.1, 3.0)
    assert len(points) == 5


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), None, 'x'])
def test_a_nonfinite_reading_is_refused(bad):
    points = ManualTiltPoints()
    with pytest.raises(ValueError):
        points.add(0., 0., bad)
    assert len(points) == 0


def test_points_far_from_any_plane_fail_the_quality_gate():
    points = _five_points(noise=(4., -4., 4., -4., 0.))
    assert 'do not lie on a plane' in points.problem()


def test_remove_and_clear():
    points = _five_points()
    points.remove(4)
    assert [(p.x_um, p.y_um) for p in points.points] == FIVE[:4]
    with pytest.raises(IndexError):
        points.remove(7)
    points.clear()
    assert len(points) == 0


def test_saved_calibration_is_accepted_by_apply_and_plans_the_same_slopes(tmp_path):
    path = _five_points(noise=(.02, -.02, .01, -.01, 0.)).save(
        tmp_path / 'cal', focus_positioner='Z', xy_positioner='Stage',
        setup_file_name='rig.json')
    document = json.loads(path.read_text())
    assert document['source'] == 'manual_points'
    assert [p['point'] for p in document['points']] == [1, 2, 3, 4, 5]
    with (path.parent / 'tilt_measurements.csv').open(newline='') as handle:
        rows = list(csv.DictReader(handle))
    assert [float(r['stage_x_um']) for r in rows] == [x for x, _ in FIVE]

    plane = load_tilt_plane(path, xy_positioner='Stage')
    assert plane.focus_positioner == 'Z'
    assert plane.setup_file_name == 'rig.json'
    assert plane.slope_x == pytest.approx(SLOPE_X, abs=2e-4)
    assert plane.x_bounds == (1000., 1400.) and plane.y_bounds == (2000., 2400.)
    # A 5 x 5 grid of 100 µm steps from the first recorded corner stays inside.
    plan = plan_compensation(plane, moves=tile_moves(5, 5, SERPENTINE), step_um=100.,
                             limits=TiltSafetyLimits(), origin_xy=(1000., 2000.))
    assert plan.max_excursion_um == pytest.approx(
        max(abs(SLOPE_X * 400), abs(SLOPE_Y * 400), abs((SLOPE_X + SLOPE_Y) * 400)),
        abs=0.1)
    # ...and one that leaves the recorded area is refused, not extrapolated.
    with pytest.raises(ValueError):
        plan_compensation(plane, moves=tile_moves(7, 7, SERPENTINE), step_um=100.,
                          limits=TiltSafetyLimits(), origin_xy=(1000., 2000.))


def test_saved_calibration_names_another_xy_positioner_is_refused_by_apply(tmp_path):
    path = _five_points().save(tmp_path / 'cal', focus_positioner='Z',
                               xy_positioner='Stage')
    with pytest.raises(ValueError, match='XY positioner'):
        load_tilt_plane(path, xy_positioner='OtherStage')


def test_picture_of_points_and_plane_is_a_png(tmp_path):
    pytest.importorskip('mpl_toolkits.mplot3d')
    points = _five_points(noise=(.02, -.02, .01, -.01, 0.))
    for model in (None, points.fit()):
        assert points_and_plane_png(points.points, model).startswith(b'\x89PNG')
    assert points_and_plane_png([], None).startswith(b'\x89PNG')
    path = points.save(tmp_path / 'cal', focus_positioner='Z', xy_positioner='Stage')
    assert (path.parent / 'tilt_fit.png').read_bytes().startswith(b'\x89PNG')
    assert 'plot_error' not in json.loads(path.read_text())


# -- Tiling controller ------------------------------------------------------

class _Stage:
    def __init__(self):
        self.position = {'X': 0., 'Y': 0.}
        self.moves = []

    def move(self, value, axis):
        self.moves.append((value, axis))


class _Z:
    isAvailable = True

    def __init__(self):
        self.z = 0.
        self.moves = []

    def get_abs(self, axis):
        assert axis == 'Z'
        return self.z

    def move(self, value, axis):
        self.moves.append((value, axis))


class _Logger:
    def warning(self, *args, **kwargs):
        pass

    info = error = warning


@pytest.fixture
def panel(qtbot, tmp_path, monkeypatch):
    import imswitch.imcontrol.controller.controllers.TilingController as module
    folders = iter(tmp_path / f'calibration_{i}' for i in range(10))
    monkeypatch.setattr(module, 'new_tilt_calibration_folder', lambda name='': next(folders))
    warnings = []
    monkeypatch.setattr(module.QtWidgets.QMessageBox, 'warning',
                        lambda parent, title, text, *a, **k: warnings.append(text))
    controller = TilingController.__new__(TilingController)
    stage, z, fine = _Stage(), _Z(), _Z()
    controller._master = SimpleNamespace(
        positionersManager={'Stage': stage, 'Z': z, 'Fine': fine})
    controller._setupInfo = SimpleNamespace(
        tiling=SimpleNamespace(xyPositioner='Stage'),
        positioners={
            'Stage': SimpleNamespace(axes=['X', 'Y'], forPositioning=True),
            'Z': SimpleNamespace(axes=['Z'], forPositioning=True),
            'Fine': SimpleNamespace(axes=['Z'], forPositioning=True),
            'ScanZ': SimpleNamespace(axes=['Z'], forPositioning=False),
        })
    controller._commChannel = SimpleNamespace(_focusLock=SimpleNamespace(positioner='Fine'))
    controller._widget = None
    controller._scanning = False
    controller._logger = _Logger()
    controller._setupNameForTilt = 'rig.json'
    controller._syncPositionerFromHardware = lambda positioner: None
    created = []
    controller._onTiltCalibrationCreated = created.append
    controller._openManualTiltCalibration()
    qtbot.addWidget(controller._manualTiltDialog)
    return SimpleNamespace(controller=controller, dialog=controller._manualTiltDialog,
                           stage=stage, z=z, fine=fine, created=created,
                           warnings=warnings, folder=tmp_path)


def _record(panel, places=FIVE):
    for x, y in places:
        panel.stage.position = {'X': x, 'Y': y}
        panel.z.z = _z(x, y)
        panel.controller._addManualTiltPoint()


def test_dialog_offers_positioning_z_actuators_and_starts_on_focus_locks(panel):
    combo = panel.dialog.zActuatorCombo
    assert [combo.itemText(i) for i in range(combo.count())] == ['Z', 'Fine']
    assert panel.dialog.getZActuator() == 'Fine'
    assert not panel.dialog.saveButton.isEnabled()


def test_recording_five_points_reads_positions_without_moving_anything(panel):
    panel.dialog.zActuatorCombo.setCurrentText('Z')
    _record(panel)
    assert panel.dialog.table.rowCount() == 5
    assert panel.dialog.table.item(1, 0).text() == '1400.00'
    assert panel.dialog.table.item(1, 2).text() == f'{_z(1400., 2000.):.3f}'
    assert '+4.00' in panel.dialog.statusLabel.text()
    assert '-2.00' in panel.dialog.statusLabel.text()
    assert panel.dialog.saveButton.isEnabled()
    assert not panel.dialog.zActuatorCombo.isEnabled()
    assert not panel.stage.moves and not panel.z.moves and not panel.fine.moves
    assert not panel.warnings


def test_save_writes_a_calibration_for_the_chosen_actuator_and_selects_it(panel):
    panel.dialog.zActuatorCombo.setCurrentText('Z')
    panel.dialog.nameEdit.setText('coverslip A')
    _record(panel)
    panel.controller._saveManualTiltCalibration()
    assert not panel.warnings
    path = panel.folder / 'calibration_0' / 'tilt_fit.json'
    assert panel.created == [str(path)]
    plane = load_tilt_plane(path, xy_positioner='Stage')
    assert plane.focus_positioner == 'Z' and plane.setup_file_name == 'rig.json'
    assert json.loads((path.parent / 'tilt_metadata.json').read_text()) == {
        'name': 'coverslip A'}
    assert 'Saved' in panel.dialog.savedLabel.text()


def test_dialog_buttons_emit_the_signals_the_controller_listens_to(panel, qtbot):
    # The controller here is built without QObject.__init__, so its slots are
    # called directly above; this pins the dialog's half of the wiring.
    dialog = panel.dialog
    _record(panel)
    with qtbot.waitSignal(dialog.sigAddPoint, timeout=500):
        dialog.addButton.click()
    dialog.table.selectRow(2)
    with qtbot.waitSignal(dialog.sigRemovePoint, timeout=500) as removed:
        dialog.removeButton.click()
    assert removed.args == [2]
    with qtbot.waitSignal(dialog.sigSave, timeout=500):
        dialog.saveButton.click()
    with qtbot.waitSignal(dialog.sigClearPoints, timeout=500):
        dialog.clearButton.click()


def test_tiling_panel_has_a_manual_points_button_that_is_off_during_a_run(qtbot):
    from imswitch.imcontrol._test import optionsBasic
    from imswitch.imcontrol.view.widgets.TilingWidget import TilingWidget
    widget = TilingWidget(optionsBasic)
    qtbot.addWidget(widget)
    with qtbot.waitSignal(widget.sigManualTiltCalibration, timeout=500):
        widget.tiltManualButton.click()
    widget.setRunning(True)
    assert not widget.tiltManualButton.isEnabled()
    widget.setRunning(False)
    assert widget.tiltManualButton.isEnabled()


def test_no_point_is_recorded_while_tiling_runs(panel):
    panel.controller._scanning = True
    _record(panel, FIVE[:1])
    assert panel.dialog.table.rowCount() == 0
    assert 'Tiling is running' in panel.warnings[0]


def test_an_unavailable_z_actuator_records_nothing_and_is_named(panel):
    panel.dialog.zActuatorCombo.setCurrentText('Z')
    panel.z.isAvailable = False
    _record(panel, FIVE[:1])
    assert panel.dialog.table.rowCount() == 0
    assert "'Z'" in panel.warnings[0]


def test_removing_a_point_refits_and_clearing_unlocks_the_actuator_choice(panel):
    panel.dialog.zActuatorCombo.setCurrentText('Z')
    _record(panel)
    panel.controller._removeManualTiltPoint(4)
    assert panel.dialog.table.rowCount() == 4
    assert panel.dialog.saveButton.isEnabled()
    panel.controller._removeManualTiltPoint(0)
    assert not panel.dialog.saveButton.isEnabled()
    assert 'at least 4' in panel.dialog.statusLabel.text()
    panel.controller._clearManualTiltPoints()
    assert panel.dialog.table.rowCount() == 0
    assert panel.dialog.zActuatorCombo.isEnabled()
