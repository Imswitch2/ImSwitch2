"""No-hardware coverage for the Positioner legacy-feature port."""
import pytest

from imswitch.imcontrol.view.widgets import PositionerWidget

pytestmark = pytest.mark.nohardware


def test_coarse_mode_preserves_fine_step_and_units(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X'], speed=False, joystick=False, unit='mm')

    widget.setStepSize('Stage', 'X', 2.5)
    widget.setCoarseStepMultiplier(4)
    widget.setStepMode(True)

    assert widget.getStepSize('Stage', 'X') == 2.5
    assert widget.pars['CoarseStepPreviewStage--X'].text() == 'Coarse: 10'
    assert 'mm' in widget.pars['PositionStage--X'].text()
    assert widget.pars['StepUnitStage--X'].text().strip() == 'mm'


def test_step_mode_signal_and_global_step_entry_point_remain_compatible(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X'], speed=False, joystick=False)

    modes = []
    moves = []
    widget.sigStepModeChanged.connect(modes.append)
    widget.sigStepUpClicked.connect(lambda positioner, axis: moves.append((positioner, axis)))

    widget.pars['CoarseModeButton'].click()
    widget.stepAxis('Stage', 'X', 'plus')

    assert modes == [True]
    assert moves == [('Stage', 'X')]

    layout = widget.pars['StepModeWidget'].layout()
    assert layout.indexOf(widget.pars['FineModeButton']) < layout.indexOf(
        widget.pars['CoarseModeButton']
    )


def test_settings_button_is_present_without_private_shortcut_editor(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)

    assert 'SettingsButton' in widget.pars
    # Legacy QKeySequenceEdit-based shortcut configuration must not be reintroduced.
    assert not any('Shortcut' in key for key in widget.pars)


def _columns(widget, key):
    grid = widget.grid
    return grid.getItemPosition(grid.indexOf(widget.pars[key]))


def test_unit_is_a_suffix_not_a_column_of_its_own(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X', 'Y'], speed=True, joystick=False, unit='mm')
    widget.updatePosition('Stage', 'X', 12.5)

    assert widget.pars['PositionStage--X'].text() == '<strong>12.50 mm</strong>'
    for axis in 'XY':
        # The step unit lives inside the step field's cell ...
        host = widget.pars[f'StepValuesWidgetStage--{axis}']
        assert widget.pars[f'StepUnitStage--{axis}'].parent() is host
        assert widget.grid.indexOf(widget.pars[f'StepUnitStage--{axis}']) == -1
    assert widget.pars['SpeedUnit'].parent() is widget.pars['SpeedHost']
    assert widget.grid.indexOf(widget.pars['SpeedUnit']) == -1
    # ... so the grid has no cell holding only a unit.
    used = {widget.grid.getItemPosition(i)[1] for i in range(widget.grid.count())}
    assert max(used) <= 8


def test_fine_and_coarse_are_separate_buttons_over_their_own_columns(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X'], speed=False, joystick=False)
    fine, coarse = widget.pars['FineModeButton'], widget.pars['CoarseModeButton']
    assert fine.icon() is not None and not fine.icon().isNull()
    assert not coarse.icon().isNull()
    # Header toggle spans the step and coarse-preview columns, no longer one cell.
    row, col, rowSpan, colSpan = _columns(widget, 'StepModeContainer')
    stepCol = _columns(widget, 'StepValuesWidgetStage--X')[1]
    previewCol = _columns(widget, 'CoarseStepPreviewStage--X')[1]
    assert col <= stepCol and col + colSpan - 1 >= previewCol and stepCol != previewCol
    assert fine.isChecked() and not coarse.isChecked()
    coarse.click()
    assert coarse.isChecked() and not fine.isChecked()
    fine.click()
    assert fine.isChecked() and not coarse.isChecked()
    # What the positioner.toggleCoarseFine shortcut does (controller.toggleStepMode
    # -> widget.setStepMode) moves the same two buttons.
    widget.setStepMode(True)
    assert coarse.isChecked() and not fine.isChecked()
    widget.setStepMode(False)
    assert fine.isChecked() and not coarse.isChecked()


def test_rows_are_aligned_across_positioners(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X', 'Y'], speed=False, joystick=False)
    widget.addPositioner('Piezo', ['Z'], speed=False, joystick=False)
    for key in ('Label', 'Position', 'UpButton', 'DownButton', 'StepValuesWidget', 'CoarseStepPreview'):
        cols = {_columns(widget, f'{key}{name}')[1] for name in ('Stage--X', 'Stage--Y', 'Piezo--Z')}
        assert len(cols) == 1, key
    rows = [_columns(widget, f'Label{name}')[0] for name in ('Stage--X', 'Stage--Y', 'Piezo--Z')]
    assert rows == sorted(set(rows))


def test_every_row_attribute_still_exists(qtbot):
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addPositioner('Stage', ['X'], speed=True, joystick=False)
    for key in ('Label', 'Position', 'UpButton', 'DownButton', 'FineStepLabel', 'StepEdit',
                'StepValuesWidget', 'CoarseStepPreview', 'StepUnit'):
        assert f'{key}Stage--X' in widget.pars, key
    for key in ('Speed', 'ButtonSpeedEnter', 'SpeedEdit', 'SpeedUnit', 'StepModeContainer',
                'StepModeWidget', 'CoarseModeButton', 'FineModeButton', 'ReferenceButton',
                'SettingsButton'):
        assert key in widget.pars, key


def test_panel_uses_fewer_columns_than_before(qtbot):
    """The old row spread over 13 grid columns (a unit column among them, a
    speed block at columns 10-12); a screenshot with the app style measured the
    scroll content at 684 -> 651 px (XY + Z) and 1002 -> 852 px (three axes,
    one with speed). Pixel widths depend on the style, so the test pins the
    column count."""
    widget = PositionerWidget({})
    qtbot.addWidget(widget)
    widget.addJoystick('Stage')
    widget.addPositioner('Stage', ['X', 'Y'], speed=False, joystick=False)
    widget.addPositioner('Piezo', ['Z'], speed=True, joystick=False)
    widget.setReferenceAxesStatus([{'positionerName': 'Stage', 'axis': 'X', 'referenced': False}])
    assert widget.grid.columnCount() <= 9
