"""Dependency-free regression tests for fallback setup-mode state differences."""

from imswitch.imcontrol.controller.setup_mode_diff import describe_state_changes


def test_fallback_reveals_change_hidden_by_component_summary():
    old = {"detectors": {"Cam": {"parameters": {"TriggerMode": "Internal"}}}}
    new = {"detectors": {"Cam": {"parameters": {"TriggerMode": "External"}}}}
    lines = describe_state_changes(old, new)
    assert lines == [
        "detectors.Cam.parameters.TriggerMode: 'Internal' → 'External'"
    ]


def test_fallback_shows_added_removed_fields_and_list_positions():
    lines = describe_state_changes(
        {"roi": [0, 0, 256, 256], "obsolete": True},
        {"roi": [0, 0, 512, 256], "fresh": 1},
    )
    assert any("roi[2]: 256 → 512" in line for line in lines)
    assert any("obsolete: True → (absent)" in line for line in lines)
    assert any("fresh: (absent) → 1" in line for line in lines)


def test_fallback_limits_bulky_snapshots():
    lines = describe_state_changes(
        {str(i): 0 for i in range(25)},
        {str(i): 1 for i in range(25)},
        limit=4,
    )
    assert len(lines) == 5
    assert 'additional changed field(s)' in lines[-1]
    assert describe_state_changes({"unchanged": 1}, {"unchanged": 1}) == []
