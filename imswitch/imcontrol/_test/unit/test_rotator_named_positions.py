"""Named rotator calibration and verified movement, independent of setup modes."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.model.SetupInfo import RotatorInfo, RotatorNamedPositionInfo, SetupInfo
from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities, RotatorManager
from imswitch.imcontrol.model.resources import ResourceRegistry, ResourceReservedError, rotator_key, set_resource_registry
from imswitch.imcontrol.model.workflows.facade import RotatorFacade, RotatorPresets


def position(label, angle):
    return RotatorNamedPositionInfo(label=label, angleDeg=angle)


class FakeMount(RotatorManager):
    capabilities = RotatorCapabilities(positionReadback=True, setZero=True)

    def __init__(self, info=None, name='HWP'):
        super().__init__(info or RotatorInfo(managerName='Fake'), name)
        self.measured = 0.0
        self.simulated = False
        self.fallback = False
        self.moves = []

    @property
    def isSimulated(self):
        return self.simulated

    def readPosition(self):
        return self.measured

    def move_abs(self, angle):
        self.moves.append(angle)
        self.measured = angle
        if self.fallback:
            self.simulated = True

    def move_rel(self, delta):
        self.move_abs(self.measured + delta)


@pytest.fixture
def registry():
    current = ResourceRegistry()
    previous = set_resource_registry(current)
    try:
        yield current
    finally:
        set_resource_registry(previous)


def test_typed_config_round_trip_and_order():
    setup = SetupInfo.from_dict({'rotators': {'HWP': {'managerName': 'Fake',
        'namedPositions': {'a': {'label': 'A', 'angleDeg': -20.0},
                           'b': {'label': 'B', 'angleDeg': 450.0}}}}}, infer_missing=True)
    info = setup.rotators['HWP']
    assert isinstance(info, RotatorInfo)
    assert list(info.namedPositions) == ['a', 'b']
    assert info.namedPositions['b'] == position('B', 450)
    assert info.positionToleranceDeg == 0.1
    assert SetupInfo.from_json(setup.to_json(), infer_missing=True).rotators == setup.rotators


@pytest.mark.parametrize('angle', [float('nan'), float('inf'), -float('inf')])
def test_invalid_angles(angle):
    with pytest.raises(ValueError):
        position('A', angle)


def test_invalid_tolerance_and_overlaps():
    with pytest.raises(ValueError):
        RotatorInfo(managerName='Fake', positionToleranceDeg=0)
    with pytest.raises(ValueError, match='overlap'):
        RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 0), 'b': position('B', 0.15)})
    with pytest.raises(ValueError, match='unique'):
        RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 0), 'b': position('a', 20)})


def test_unique_match_fresh_angle_and_copy(registry):
    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 370)}))
    mount.getNamedPositions().clear()
    mount.measured = 370.1
    assert mount.getCurrentNamedPosition() == 'a'
    mount.measured = 10
    assert mount.getCurrentNamedPosition() is None  # no modulo 360
    mount.measured = 370.11
    assert mount.getCurrentNamedPosition() is None
    mount.simulated = True
    mount.measured = 370
    assert mount.getCurrentNamedPosition() is None


def test_named_move_reservations_and_mid_move_fallback(registry):
    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 42)}))
    reservation = registry.reserve([rotator_key('HWP')], 'measurement')
    with pytest.raises(ResourceReservedError):
        mount.moveToNamedPosition('a')
    with pytest.raises(ResourceReservedError):
        mount.setNamedPositions({})
    assert mount.moves == []
    assert mount.moveToNamedPosition('a', owner=reservation.token) == 42
    assert registry.is_active(reservation.token)
    registry.release(reservation.token)
    mount.fallback = True
    with pytest.raises(RuntimeError, match='real hardware unavailable'):
        mount.moveToNamedPosition('a')
    assert registry.holder(rotator_key('HWP')) is None
    with pytest.raises(RuntimeError, match='real hardware unavailable'):
        mount.readCalibrationAngle()


def test_legacy_partial_map_dynamic_aliases_and_override(registry):
    mount = FakeMount(RotatorInfo(managerName='Fake', managerProperties={'workflow_presets': {'h': 12.5}}))
    facade = RotatorFacade(mount)
    assert mount.getNamedPositions() == {}
    assert facade.presets == RotatorPresets(12.5, 90)
    facade.move_to_h()
    facade.move_to_v()
    assert mount.moves == [12.5, 90]
    # Creating arbitrary widget positions must not disable legacy workflows.
    mount.setNamedPositions({'a': position('A', 40)})
    assert facade.presets == RotatorPresets(12.5, 90)
    mount.setNamedPositions({'h': position('Renamed', 13)})
    facade.move_to_h()
    assert mount.moves[-1] == 13
    facade.move_to_v()
    assert mount.moves[-1] == 90
    mount.setNamedPositions({})
    assert mount.getNamedPositions() == {}
    # A generic named-ID move never falls back to legacy workflow angles.
    with pytest.raises(KeyError):
        facade.move_to_position('h')
    facade.move_to_h()
    assert mount.moves[-1] == 12.5
    override = RotatorFacade(mount, RotatorPresets(15, 105))
    override.move_to_h()
    assert mount.moves[-1] == 15


def test_legacy_presets_never_create_named_positions(registry):
    mount = FakeMount(RotatorInfo(managerName='Fake', managerProperties={'workflowPresets': {'h_deg': 0, 'v_deg': 90}}))
    mount.measured = 0.0
    assert mount.getNamedPositions() == {}
    assert mount.getCurrentNamedPosition() is None
    assert mount.matchNamedPosition(90) is None
    assert RotatorFacade(mount).presets == RotatorPresets(0, 90)
    assert FakeMount().getNamedPositions() == {}


def test_explicit_named_map_without_legacy_does_not_guess_missing_alias(registry):
    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'h': position('H', 13)}))
    facade = RotatorFacade(mount)
    facade.move_to_h()
    with pytest.raises(ValueError, match='no named position'):
        facade.move_to_v()
    mount.setNamedPositions({})
    with pytest.raises(ValueError, match='no named position'):
        facade.move_to_h()


def test_failed_setup_save_leaves_runtime_and_disk_unchanged(tmp_path, monkeypatch, registry):
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController

    info = RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 10)})
    setup = SetupInfo(rotators={'HWP': info})
    mount = FakeMount(info)
    controller = RotatorController.__new__(RotatorController)
    controller._setupInfo = setup
    controller._widget = Mock()
    controller._calibrationSetupFile = (tmp_path / 'test.json').resolve()
    options = SimpleNamespace(setupFileName='test.json')
    monkeypatch.setattr(configfiletools, 'loadOptions', lambda: (options, False))
    monkeypatch.setattr(configfiletools, 'getSetupFilesDir', lambda options=None: str(tmp_path))
    target = tmp_path / 'test.json'
    configfiletools.saveSetupInfo(options, setup)
    old_bytes = target.read_bytes()
    monkeypatch.setattr(configfiletools.os, 'replace', Mock(side_effect=OSError('disk error')))
    with mount.namedPositionTransaction():
        with pytest.raises(OSError, match='disk error'):
            controller._saveNamedPositions('HWP', mount, {'a': position('New', 12)})
    assert mount._rotatorInfo is setup.rotators['HWP'] is info
    assert target.read_bytes() == old_bytes
    assert list(tmp_path.iterdir()) == [target]
    controller._widget.setNamedPositions.assert_not_called()
    assert mount.moves == []


def test_named_position_save_refuses_same_filename_in_new_setup_folder(tmp_path, monkeypatch):
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController

    controller = RotatorController.__new__(RotatorController)
    controller._calibrationSetupFile = (tmp_path / 'original' / 'test.json').resolve()
    options = SimpleNamespace(setupFileName='test.json', setupFolder=str(tmp_path / 'other'))
    monkeypatch.setattr(configfiletools, 'loadOptions', lambda: (options, False))
    save = Mock()
    monkeypatch.setattr(configfiletools, 'saveSetupInfo', save)
    with pytest.raises(RuntimeError, match='Active hardware setup changed'):
        controller._saveNamedPositions('HWP', Mock(), {})
    save.assert_not_called()


def test_selected_and_reached_are_independent(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('HWP', FakeMount.capabilities)
    widget.setNamedPositions('HWP', {'a': position('A', 1), 'b': position('B', 10)})
    widget.setReachedPosition('HWP', 'b', physical=True)
    row = widget.rows['HWP']
    with qtbot.waitSignal(widget.sigNamedPositionClicked) as signal:
        row._buttons['a'].click()
    assert signal.args == ['HWP', 'a']
    assert row._selected == 'a' and row._reached == 'b'
    widget.setReachedPosition('HWP', None, physical=True)
    assert row._selected == 'a' and row._reached is None
    widget.setNamedPositions('HWP', {'b': position('B', 10)})
    assert row._selected is None
    widget.setNamedPositions('HWP', {})
    assert row.positionPanel.isHidden()


def test_zero_confirmation_is_cancelable_and_never_changes_calibration(registry):
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController
    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 1)}))
    controller = RotatorController.__new__(RotatorController)
    controller._master = SimpleNamespace(rotatorsManager={'HWP': mount})
    controller._confirm = Mock(return_value=False)
    controller.setZeroPos = Mock()
    controller._zeroFromWidget('HWP')
    controller.setZeroPos.assert_not_called()
    controller._confirm.return_value = True
    controller._zeroFromWidget('HWP')
    controller.setZeroPos.assert_called_once_with('HWP')
    assert mount.getNamedPositions() == {'a': position('A', 1)}


def test_focused_and_full_views_preserve_controls_and_emit_no_commands(qtbot):
    from qtpy import QtCore
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('HWP', FakeMount.capabilities)
    widget.addRotator('Manual', FakeMount.capabilities)
    row, manual = widget.rows['HWP'], widget.rows['Manual']
    widget.setRelStepSize('HWP', 0.25)
    widget.setAbsPos('HWP', 17.5)
    assert widget.viewButton.text() == 'Focused View'
    assert not row.manualPanel.isHidden() and not row.menuButton.isHidden()
    widget.setNamedPositions('HWP', {'a': position('A', 1), 'b': position('B', 10)})
    widget.finishInitialization()
    widget.setReachedPosition('HWP', 'a', physical=True)
    row._selected = 'b'
    row._refreshPositions()
    buttons = dict(row._buttons)
    assert row.manualPanel.isHidden() and row.menuButton.isHidden()
    assert row.readButton.isHidden() and row.controls['Position'].isHidden()
    assert not manual.readButton.isHidden() and not manual.controls['Position'].isHidden()
    assert not row.positionPanel.isHidden()
    assert buttons['a'].contextMenuPolicy() == QtCore.Qt.NoContextMenu
    assert not manual.manualPanel.isHidden() and not manual.menuButton.isHidden()
    commands = Mock()
    for signal in (widget.sigReadPositionClicked, widget.sigMoveAbsClicked, widget.sigMoveRelClicked,
                   widget.sigNamedPositionClicked, widget.sigNamedPositionEdit,
                   widget.sigSetZeroClicked, widget.sigSetSpeedClicked,
                   widget.sigStartContMovClicked, widget.sigStopContMovClicked):
        signal.connect(commands)
    widget.viewButton.click()
    assert widget.viewButton.text() == 'Focused View'
    assert not row.manualPanel.isHidden() and not row.menuButton.isHidden()
    assert not row.readButton.isHidden() and not row.controls['Position'].isHidden()
    assert buttons['a'].contextMenuPolicy() == QtCore.Qt.CustomContextMenu
    widget.viewButton.click()
    assert row.manualPanel.isHidden() and row.menuButton.isHidden()
    assert row._buttons == buttons
    assert row._selected == 'b' and row._reached == 'a'
    assert widget.getRelStepSize('HWP') == 0.25
    assert widget.getAbsPos('HWP') == 17.5
    commands.assert_not_called()
    # Removing the last position forces Full View and explains why.
    widget.setNamedPositions('HWP', {})
    assert not row.manualPanel.isHidden() and not row.menuButton.isHidden()
    assert row.positionPanel.isHidden()
    assert widget.viewButton.text() == 'Focused View'
    assert not widget.viewWarning.isHidden()


def test_continuous_rotation_keeps_stop_accessible_in_focused_view(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', RotatorCapabilities(positionReadback=True, continuousRotation=True))
    widget.setNamedPositions('R', {'a': position('A', 1)})
    widget.finishInitialization()
    row = widget.rows['R']
    assert row.manualPanel.isHidden()
    widget.updatePosition('R', None, moving=True)
    assert not row.manualPanel.isHidden()
    assert row.controls['StopMoveButton'].isEnabled()
    assert not row.controls['StartMoveButton'].isEnabled()
    widget.updatePosition('R', 1, moving=False)
    assert row.manualPanel.isHidden()


def test_named_position_rows_fill_width_and_wrap(qtbot):
    from qtpy import QtCore
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', FakeMount.capabilities)
    widget.setNamedPositions('R', {str(i): position('Position ' + str(i), 10 * i) for i in range(5)})
    widget.show()
    layout = widget.rows['R'].positionLayout
    # Exercise layout geometry independently of the outer dock's minimum size.
    hint = max(layout.itemAt(i).sizeHint().width() for i in range(layout.count()))
    width = 2 * hint + layout.spacing() + 7
    height = layout.heightForWidth(width)
    layout.setGeometry(QtCore.QRect(0, 0, width, height))
    rows = {}
    for i in range(layout.count()):
        rect = layout.itemAt(i).geometry()
        rows.setdefault(rect.y(), []).append(rect)
    assert [len(items) for items in rows.values()] == [2, 2, 1]
    for items in rows.values():
        assert items[0].x() == 0 and items[-1].right() == width - 1
        assert max(r.width() for r in items) - min(r.width() for r in items) <= 1
        assert all(r.height() == layout.itemAt(0).sizeHint().height() for r in items)
        for left, right in zip(items, items[1:]):
            assert right.x() - left.right() - 1 == layout.spacing()
    width = 5 * hint + 4 * layout.spacing() + 13
    layout.setGeometry(QtCore.QRect(0, 0, width, layout.heightForWidth(width)))
    assert len({layout.itemAt(i).geometry().y() for i in range(5)}) == 1
    assert layout.itemAt(4).geometry().right() == width - 1



def test_focused_view_requires_at_least_one_configured_position(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', FakeMount.capabilities)
    widget.finishInitialization()
    assert widget.viewButton.text() == 'Focused View'
    assert widget.viewWarning.isHidden()
    widget.viewButton.click()
    assert widget.viewButton.text() == 'Focused View'
    assert not widget.viewWarning.isHidden()
    assert not widget.rows['R'].manualPanel.isHidden()
    widget.setNamedPositions('R', {'a': position('A', 1)})
    assert widget.viewWarning.isHidden()
    assert not widget.rows['R'].manualPanel.isHidden()  # creating first position keeps Full
    widget.viewButton.click()
    assert widget.rows['R'].manualPanel.isHidden()
    widget.setNamedPositions('R', {})
    assert not widget.rows['R'].manualPanel.isHidden()
    assert not widget.viewWarning.isHidden()


def test_refresh_icon_matches_setup_mode_and_does_not_emit_movement(qtbot):
    from qtpy import QtWidgets
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget
    from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', FakeMount.capabilities)
    widget.addRotator('Unsupported', RotatorCapabilities())
    widget.setNamedPositions('R', {'a': position('A', 1)})
    widget.finishInitialization()
    row = widget.rows['R']
    refresh = row.readButton
    assert isinstance(refresh, QtWidgets.QToolButton)
    assert refresh.autoRaise() and not refresh.icon().isNull()
    assert refresh.width() == refresh.height() == 22
    assert refresh.styleSheet() == SetupModesWidget._transparentToolButtonStyle
    assert refresh.isHidden() and refresh.isEnabled()
    assert not widget.rows['Unsupported'].readButton.isEnabled()
    assert row.controls['Position'].font().bold()
    assert row.controls['Position'].font().pointSizeF() >= row.controls['Label'].font().pointSizeF()
    widget.setFullView(True)
    assert not refresh.isHidden()
    assert row.readbackPanel.width() == widget.rows['Unsupported'].readbackPanel.width()
    movement = Mock()
    for signal in (widget.sigMoveAbsClicked, widget.sigMoveRelClicked, widget.sigNamedPositionClicked):
        signal.connect(movement)
    with qtbot.waitSignal(widget.sigReadPositionClicked) as signal:
        refresh.click()
    assert signal.args == ['R']
    movement.assert_not_called()
    widget.setRotatorUsable('R', False, 'Disconnected')
    assert not refresh.isEnabled()
    widget.setRotatorUsable('R', True)
    widget.updatePosition('R', None, moving=True)
    assert not refresh.isEnabled()
    widget.updatePosition('R', 1.0)
    assert refresh.isEnabled()


def test_read_refreshes_actual_position_without_moving(qtbot, registry):
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 12)}))
    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', mount.capabilities)
    widget.setNamedPositions('R', mount.getNamedPositions())
    widget.finishInitialization()
    widget.setFullView(True)
    widget.setAbsPos('R', 22.5)
    widget.setRelStepSize('R', 0.2)
    ctrl = RotatorController.__new__(RotatorController)
    ctrl._master = SimpleNamespace(rotatorsManager={'R': mount})
    ctrl._widget = widget
    ctrl._RotatorController__logger = Mock()
    ctrl._refreshRotatorUsability = Mock()
    # Keep the lightweight controller separate from Qt's QObject receiver machinery.
    widget.sigReadPositionClicked.connect(lambda name: ctrl._readFromWidget(name))
    mount.measured = 12
    widget.rows['R'].readButton.click()
    assert widget.rows['R'].controls['Position'].text() == '12.00°'
    assert widget.rows['R']._reached == 'a'
    assert widget.rows['R']._selected is None
    assert widget.getAbsPos('R') == 22.5 and widget.getRelStepSize('R') == 0.2
    assert mount.moves == []
    mount.measured = 14
    widget.rows['R'].readButton.click()
    assert widget.rows['R']._reached is None
    assert mount.moves == []


def test_spinboxes_preserve_manual_values_and_reject_out_of_range(qtbot):
    from qtpy import QtWidgets
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', RotatorCapabilities(positionReadback=True, setSpeed=True))
    row = widget.rows['R']
    step, target, speed = (row.controls[key] for key in ('RelStepEdit', 'AbsPosEdit', 'SpeedEdit'))
    assert isinstance(step, QtWidgets.QDoubleSpinBox)
    assert isinstance(target, QtWidgets.QDoubleSpinBox)
    assert step.suffix() == target.suffix() == '°'
    assert isinstance(speed, QtWidgets.QSpinBox) and speed.suffix() == ' mrpm'
    widget.setRelStepSize('R', 0.000012345)
    widget.setAbsPos('R', -721.5)
    widget.setSpeed('R', 120)
    assert widget.getRelStepSize('R') == pytest.approx(0.000012345)
    assert widget.getAbsPos('R') == -721.5
    assert widget.getSpeed('R') == 120
    with pytest.raises(ValueError):
        widget.setRelStepSize('R', -1)
    with pytest.raises(ValueError):
        widget.setAbsPos('R', 2e9)
    with pytest.raises(ValueError):
        widget.setSpeed('R', -1)
    assert widget.getAbsPos('R') == -721.5
    assert widget.getSpeed('R') == 120


def test_manual_control_groups_wrap_as_width_changes(qtbot):
    from qtpy import QtCore
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', FakeMount.capabilities)
    widget.show()
    flow = widget.rows['R'].manualGroupsLayout
    widest = max(flow.itemAt(i).sizeHint().width() for i in range(flow.count()))
    for width, count_rows in ((2 * widest + flow.spacing() + 4, 1), (widest, 2)):
        flow.setGeometry(QtCore.QRect(0, 0, width, flow.heightForWidth(width)))
        assert len({flow.itemAt(i).geometry().y() for i in range(flow.count())}) == count_rows



def test_focused_readback_stays_name_only_during_resize(qtbot):
    from qtpy import QtCore, QtWidgets
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('HWP', FakeMount.capabilities)
    widget.setNamedPositions('HWP', {str(i): position('Position ' + str(i), i)
                                     for i in range(4)})
    widget.finishInitialization()
    widget.updatePosition('HWP', 1)
    widget.setReachedPosition('HWP', '1', physical=True)
    row = widget.rows['HWP']
    buttons = dict(row._buttons)
    controls = dict(row.controls)
    commands = Mock()
    for signal in (widget.sigReadPositionClicked, widget.sigMoveAbsClicked,
                   widget.sigMoveRelClicked, widget.sigNamedPositionClicked,
                   widget.sigNamedPositionEdit):
        signal.connect(commands)
    widget.show()
    qtbot.waitUntil(lambda: row.isVisible())

    flow = row.positionLayout
    widest = max(flow.itemAt(i).sizeHint().expandedTo(flow.itemAt(i).minimumSize()).width()
                 for i in range(flow.count()))
    focused_width = controls['Label'].sizeHint().width()
    assert row.readbackPanel.width() == focused_width
    # The outer window may be clamped by Qt/style/screen minimum sizes.
    # Exercise the actual dock resize independently of precise wrap thresholds.
    wide = 4 * widest + 3 * flow.spacing() + focused_width + 100
    medium = 2 * widest + flow.spacing() + focused_width + 100
    for width in (wide, medium, wide):
        widget.resize(width, 400)
        QtWidgets.QApplication.processEvents()
        assert row.readbackPanel.layout().direction() == QtWidgets.QBoxLayout.TopToBottom
        assert row.readButton.isHidden() and controls['Position'].isHidden()
        assert row.readbackPanel.width() == focused_width
    for width, expected_rows in ((4 * widest + 3 * flow.spacing(), 1),
                                 (2 * widest + flow.spacing(), 2)):
        flow.setGeometry(QtCore.QRect(0, 0, width, flow.heightForWidth(width)))
        # Fixed-height buttons may be vertically centered within the same row
        # at different y coordinates. A new flow row starts when x resets.
        geometries = [flow.itemAt(i).geometry() for i in range(flow.count())]
        row_count = 1 + sum(current.x() <= previous.x()
                            for previous, current in zip(geometries, geometries[1:]))
        assert row_count == expected_rows
    widget.setFullView(True)
    assert not row.readButton.isHidden() and not controls['Position'].isHidden()
    assert row.readbackPanel.layout().direction() == QtWidgets.QBoxLayout.TopToBottom
    assert row.readbackPanel.width() > focused_width
    widget.setFullView(False)
    assert row.readbackPanel.width() == focused_width
    assert row._buttons == buttons and row.controls == controls
    assert row._reached == '1'
    commands.assert_not_called()


def test_hidden_readback_updates_without_changing_focused_width(qtbot):
    from imswitch.imcontrol.view.widgets.RotatorWidget import RotatorWidget

    widget = RotatorWidget(None)
    qtbot.addWidget(widget)
    widget.addRotator('R', RotatorCapabilities(positionReadback=True, continuousRotation=True))
    widget.setNamedPositions('R', {'a': position('A', 1)})
    widget.finishInitialization()
    row = widget.rows['R']
    width = row.readbackPanel.width()
    widget.updatePosition('R', -123456.78, verified=False)
    assert row.controls['Position'].text() == '-123456.78° (cached)'
    assert row.readbackPanel.width() == width
    assert row.readButton.isHidden() and row.controls['Position'].isHidden()
    widget.updatePosition('R', None, moving=True)
    assert row.readButton.isHidden() and row.controls['Position'].isHidden()
    assert not row.manualPanel.isHidden() and row.controls['StopMoveButton'].isEnabled()
    widget.updatePosition('R', 1)
    assert row.manualPanel.isHidden()
    widget.setFullView(True)
    assert row.controls['Position'].text() == '1.00°'
    assert not row.controls['Position'].isHidden()
    widget.setFullView(False)
    widget.setNamedPositions('R', {})
    assert not row.readButton.isHidden() and not row.controls['Position'].isHidden()
    assert not row.manualPanel.isHidden()


# Setup Mode integration uses actual controller/manager methods, without Qt I/O.
def _setup_mode_rotators():
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController
    mount = FakeMount(RotatorInfo(managerName='Fake', namedPositions={'a': position('A', 10)}))
    manual = FakeMount(name='Manual')
    ctrl = RotatorController.__new__(RotatorController)
    ctrl._master = SimpleNamespace(rotatorsManager=[('HWP', mount), ('Manual', manual)])
    ctrl._widget = Mock()
    ctrl._widget.getRelStepSize.return_value = 0.1
    ctrl._RotatorController__logger = Mock()
    ctrl.updatePosition = Mock()
    ctrl._refreshRotatorUsability = Mock()
    return ctrl, mount, manual


def test_setup_mode_rotator_capture_and_update(registry):
    ctrl, mount, manual = _setup_mode_rotators()
    mount.measured = 10.05
    manual.measured = -450.25
    raw = ctrl.getComponentState()
    assert raw['rotators']['HWP']['angleDeg'] == 10.05
    captured, warnings = ctrl.prepareScopedSetupModeState(raw)
    assert not warnings
    assert captured['rotators']['HWP']['position_source'] == {'kind': 'fixed', 'value': 10.05}
    assert captured['rotators']['Manual']['position_source'] == {'kind': 'fixed', 'value': -450.25}
    assert all('angleDeg' not in row for row in captured['rotators'].values())
    mount.measured = 20
    manual.setNamedPositions({'b': position('B', 30)})
    manual.measured = 30
    updated, warnings = ctrl.prepareScopedSetupModeState(ctrl.getComponentState(), previousState=captured)
    assert not warnings
    assert updated['rotators']['HWP']['position_source'] == {'kind': 'fixed', 'value': 20}
    assert updated['rotators']['Manual']['position_source'] == {'kind': 'fixed', 'value': 30}
    assert not mount.moves and not manual.moves


def test_setup_mode_rotator_missing_readback_capture_scope(registry):
    ctrl, mount, manual = _setup_mode_rotators()
    mount.simulated = True
    raw = ctrl.getComponentState()
    assert 'angleDeg' not in raw['rotators']['HWP']
    state, warnings = ctrl.prepareScopedSetupModeState(raw, selectedItems=['rotator/HWP/step'])
    assert not warnings and state == {'rotators': {'HWP': {'step': 0.1}}}
    with pytest.raises(ValueError, match='No captured value'):
        ctrl.prepareScopedSetupModeState(raw, selectedItems=['rotator/HWP/position'])
    state, warnings = ctrl.prepareScopedSetupModeState(raw)
    assert warnings and 'position_source' not in state['rotators']['HWP']
    previous = {'rotators': {'HWP': {'position_source': {'kind': 'fixed', 'angleDeg': 20}}}}
    updated, warnings = ctrl.prepareScopedSetupModeState(raw, previousState=previous)
    assert warnings and updated['rotators']['HWP']['position_source'] == previous['rotators']['HWP']['position_source']


def test_setup_mode_rotator_bindings_apply_and_compare(registry):
    from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode as Mode
    ctrl, mount, manual = _setup_mode_rotators()
    state = ctrl.patchSetupModeStateItemValues({}, {
        'rotator/HWP/position': {'kind': 'follow', 'positionId': 'a'},
        'rotator/Manual/position': {'kind': 'fixed', 'angleDeg': -450.25},
        'rotator/HWP/step': 1.5,
    })
    assert not ctrl.applyComponentState(state, applyMode=Mode.STARTUP_RESTORE)
    assert not mount.moves and not manual.moves
    # A raw observation (legacy/startup payload) is never a command either.
    assert not ctrl.applyComponentState(ctrl.getComponentState(), applyMode=Mode.SETUP_MODE_APPLY)
    assert not mount.moves and not manual.moves
    assert not ctrl.applySetupModeState(state, applyMode=Mode.SETUP_MODE_APPLY,
                                        selectedItems=['rotator/HWP/position'])
    assert mount.moves == [10] and not manual.moves
    mount.measured = 10.09
    wanted, actual = ctrl.getSetupModeComparisonValues(state, ctrl.getComponentState())
    assert wanted['rotator/HWP/position'] == actual['rotator/HWP/position']
    mount.setNamedPositions({'a': position('Renamed', 11)})
    wanted, actual = ctrl.getSetupModeComparisonValues(state, ctrl.getComponentState())
    assert wanted['rotator/HWP/position'] != actual['rotator/HWP/position']
    assert not ctrl.applyComponentState(state, applyMode=Mode.SETUP_MODE_APPLY)
    assert mount.moves[-1] == 11 and manual.moves == [-450.25]
    mount.setNamedPositions({})
    warnings = ctrl.applyComponentState(state, applyMode=Mode.SETUP_MODE_APPLY)
    assert len(warnings) == 1 and 'unavailable' in warnings[0]
    assert mount.moves[-1] == 10 and manual.moves == [-450.25, -450.25]
    wanted, actual = ctrl.getSetupModeComparisonValues(state, ctrl.getComponentState())
    assert 'rotator/HWP/position' in wanted and 'rotator/HWP/position' not in actual


def test_setup_mode_rotator_offline_edits_and_dormant_bindings(registry):
    from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode as Mode
    ctrl, mount, manual = _setup_mode_rotators()
    mount.simulated = True
    state = ctrl.patchSetupModeStateItemValues({}, {
        'rotator/HWP/position': {'kind': 'follow', 'positionId': 'a'},
        'rotator/Manual/position': {'kind': 'fixed', 'angleDeg': 12},
    })
    changed = ctrl.patchSetupModeStateItemValues(state, {
        'rotator/HWP/position': {'kind': 'fixed', 'angleDeg': 3.25},
    })
    assert changed['rotators']['HWP']['position_source'] == {'kind': 'fixed', 'value': 3.25}
    assert state['rotators']['HWP']['position_source']['kind'] == 'follow'
    merged = ctrl.mergeSetupModeState(state, changed, selectedParts=['rotator/HWP/position'])
    assert merged['rotators']['Manual'] == state['rotators']['Manual']
    assert not ctrl.applySetupModeState(merged, applyMode=Mode.SETUP_MODE_APPLY, selectedItems=[])
    assert not mount.moves and not manual.moves
    for invalid in (True, float('nan'), float('inf'), '12'):
        with pytest.raises(ValueError):
            ctrl.patchSetupModeStateItemValues({}, {'rotator/HWP/position': {'kind': 'fixed', 'angleDeg': invalid}})
    with pytest.raises(ValueError, match='unavailable'):
        ctrl.patchSetupModeStateItemValues({}, {'rotator/Manual/position': {'kind': 'follow', 'positionId': 'missing'}})
    warnings = ctrl.applyComponentState(merged, applyMode=Mode.SETUP_MODE_APPLY)
    assert len(warnings) == 1 and not mount.moves and manual.moves == [12]
    assert ctrl.requiresSetupModeRevalidation(merged, selectedItems=['rotator/HWP/position'])
    assert not ctrl.requiresSetupModeRevalidation(merged, selectedItems=['rotator/HWP/step'])


def test_fixed_verified_move_reservation_and_fallback(registry):
    mount = FakeMount()
    assert mount.moveToVerifiedAngle(-450) == -450
    assert mount.readVerifiedAngle() == -450
    reservation = registry.reserve([rotator_key(mount.name)], 'other owner')
    try:
        with pytest.raises(ResourceReservedError):
            mount.moveToVerifiedAngle(10)
    finally:
        registry.release(reservation.token)
    mount.fallback = True
    with pytest.raises(RuntimeError, match='real hardware unavailable'):
        mount.moveToVerifiedAngle(10)


def test_setup_mode_rotator_explicit_follow_and_fallback_lifecycle(registry):
    from imswitch.imcontrol.controller.setup_mode_bindings import compareBinding, ComparisonStatus
    ctrl, mount, _ = _setup_mode_rotators()
    mount.measured = 35
    item = 'rotator/HWP/position'
    state, warnings = ctrl.prepareScopedSetupModeState(ctrl.getComponentState(),
        selectedItems=[item], captureOptions={'bindings': {item: {'kind': 'follow', 'reference': 'a'}}})
    assert not warnings
    assert state['rotators']['HWP']['position_source'] == {'kind': 'follow', 'reference': 'a', 'fallback': 10}
    mount.setNamedPositions({'a': position('A', 12)})
    updated, warnings = ctrl.prepareScopedSetupModeState(ctrl.getComponentState(),
        previousState=state, selectedItems=[item])
    assert not warnings
    assert updated['rotators']['HWP']['position_source']['fallback'] == 12
    mount.setNamedPositions({})
    again, warnings = ctrl.prepareScopedSetupModeState(ctrl.getComponentState(),
        previousState=updated, selectedItems=[item])
    assert warnings and again == updated
    entry = ctrl.getSetupModeBindingItems(again)[item]
    assert compareBinding(entry.binding, 12, entry.spec).status == ComparisonStatus.UNVERIFIED


def test_command_only_positions_may_share_an_angle_and_are_never_read_back(registry):
    from imswitch.imcontrol.model.SetupInfo import RotatorNamedPositionInfo
    cmd = lambda label, angle: RotatorNamedPositionInfo(label=label, angleDeg=angle,
                                                        matchByAngle=False)
    positions = {'a': cmd('A', 10.0), 'b': cmd('B', 10.0), 'c': position('C', 10.05)}
    info = RotatorInfo(managerName='Fake', namedPositions=positions)    # no overlap error
    mount = FakeMount(info)
    mount.measured = 10.0
    assert mount.getCurrentNamedPosition() == 'c'       # only the recognised one matches
    with pytest.raises(ValueError, match='unique'):
        RotatorInfo(managerName='Fake', namedPositions={'a': cmd('A', 1), 'b': cmd('a', 2)})
