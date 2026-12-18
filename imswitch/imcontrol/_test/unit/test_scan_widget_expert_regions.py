"""A planned ``regions`` path in the Expert panel: a read-only summary of its
plan, no form to edit, and no "regions" in the Trajectory menu."""
import pytest

from imswitch.imcontrol.model.scan_program import presets
from imswitch.imcontrol.model.scan_program.serialize import program_to_dict
from imswitch.imcontrol.model.scan_program.trajectory import PATTERNS
from imswitch.imcontrol.view.widgets._expert_scan_parts import regions_summary_text

from .test_scan_controller_expert import ExpertRig, _spiral
from .test_scan_program_regions import LASER, _plan, _program

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qtbot):
    rig = ExpertRig()
    yield rig
    rig.close()


def _regions_program():
    return _program(_plan(), laser=LASER)


def test_regions_is_a_pattern_without_a_form_and_not_in_the_trajectory_menu(rig):
    assert PATTERNS['regions'].made_by_form is False
    assert 'trajectory-regions' not in presets.PRESETS
    assert 'trajectory-spiral' in presets.PRESETS
    offered = list(rig.widget._presets)
    assert not any('regions' in preset for preset in offered)
    assert any(preset.startswith('trajectory-') for preset in offered)
    menu = rig.widget.templateButton.menu()
    submenus = [action.menu() for action in menu.actions() if action.menu() is not None]
    texts = [action.text().lower() for sub in submenus for action in sub.actions()]
    assert texts and not any('region' in text for text in texts)


def test_a_regions_program_shows_its_plan_read_only(rig):
    program = _regions_program()
    summary = program.trajectory.params['summary']
    rig.scan.setProgram(program)
    card = rig.widget.trajectoryCard
    assert rig.widget.mode() == 'trajectory'
    assert not card.isHidden()
    assert not card.summary.isHidden() and card.editButton.isHidden()
    text = card.summary.text()
    assert f'{summary["regions"]} region(s)' in text and f'{summary["lines"]} line(s)' in text
    assert f'{summary["pixels_scanned"]} pixels scanned of {summary["field_pixels"]}' in text
    assert f'{100 * summary["scan_fraction"]:.3g} % of the field' in text
    assert 'Fast axes:' in text and 'Path reaches X' in text and 'Read-only' in text
    assert card.editButton.isEnabled() is False


def test_loading_a_regions_program_through_the_scripting_api_does_not_crash(rig):
    rig.scan.setScanParameters({'program': program_to_dict(_regions_program())})
    assert rig.scan.program().trajectory.pattern == 'regions'
    assert rig.widget.trajectoryCard.editButton.isHidden()
    assert 'region(s)' in rig.widget.trajectoryCard.summary.text()
    # editing a table keeps the plan; the path is not rebuilt from a form
    rig.scan.getParameters()
    assert rig.scan.program().trajectory.params['summary']['regions'] >= 1


def test_another_trajectory_keeps_its_edit_button_and_loses_the_summary(rig):
    rig.scan.setProgram(_regions_program())
    rig.scan.setProgram(_spiral(rig, duration_s=0.2, turns=10, pixel_um=0.5))
    card = rig.widget.trajectoryCard
    assert card.summary.isHidden() and not card.editButton.isHidden()
    assert card.editButton.isEnabled()


def test_the_summary_text_leaves_out_what_the_plan_does_not_say():
    assert regions_summary_text({}) == ''
    assert regions_summary_text(None) == ''
    text = regions_summary_text({'regions': 2, 'lines': 7, 'duration_s': 0.5})
    assert text.splitlines() == ['2 region(s), 7 line(s).', 'Duration 500 ms.']
