"""``validate-setup`` reports what the Config Studio reports.

The command used to validate without the editor's context (which widget needs
which section, which ImProcess ids exist), so a setup with a widget missing its
section or an unknown reconstructor id passed on the command line and failed in
the editor.
"""

import json

import pytest

from imswitch.imcontrol.model.plugins.__main__ import main
from imswitch.imcontrol.model.plugins.validation import default_validation_context


def _run(tmp_path, capsys, data):
    path = tmp_path / "setup.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    code = main(["validate-setup", str(path)])
    return code, capsys.readouterr().out


def test_widget_without_its_section_is_reported_by_the_command(tmp_path, capsys):
    _code, out = _run(tmp_path, capsys, {"availableWidgets": ["Tiling"]})
    assert "widget.missing-section" in out


def test_unknown_improcess_reconstructor_id_fails_the_command(tmp_path, capsys):
    code, out = _run(
        tmp_path, capsys,
        {"availableWidgets": [], "processing": {"reconstructors": ["no-such-plugin"]}},
    )
    assert code == 1
    assert "xref.processing.unknown-reconstructor" in out


def test_command_context_matches_the_editors():
    pytest.importorskip("PyQt5")
    from imswitch.imcontrol.view.configeditor import editor

    context = default_validation_context()
    assert context.widget_requires_section == editor._WIDGET_REQUIRES_SECTION
    assert set(context.known_reconstructor_ids) == set(
        editor._section_option_values("processing", "reconstructors"))
    assert set(context.known_processor_ids) == set(
        editor._section_option_values("processing", "processors"))
