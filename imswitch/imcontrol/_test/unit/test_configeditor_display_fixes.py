"""Config Studio shows what a setup holds without misleading the eye.

Four display faults found by opening the shipped STED example: a ticked box
that looked unticked, a validation panel full of notes about every built-in
manager, device cards whose third line was drawn through the second, and
category names run together ("Flipmirrors").
"""

import re
from pathlib import Path

from imswitch.imcontrol.model.plugins.validation import SetupDiagnostic
from imswitch.imcontrol.view.configeditor import editor


def test_a_ticked_box_draws_a_tick_that_exists():
    rule = re.search(r'QCheckBox::indicator:checked\s*\{([^}]*)\}', editor._DARK_STYLESHEET)
    assert rule is not None
    image = re.search(r'image:\s*url\("([^"]+)"\)', rule.group(1))
    assert image is not None, 'a ticked box differs from an empty one only by its fill'
    assert '@symbols' not in image.group(1)
    assert Path(image.group(1)).is_file()


def test_a_builtin_manager_is_not_reported_as_a_legacy_fallback(qapp):
    panel = editor.ValidationPanel()
    note = SetupDiagnostic(
        severity='note', code='manager.legacy-fallback',
        message="Manager 'APDManager' resolved via legacy fallback.",
        path=('detectors', 'APD', 'managerName'),
    )
    panel._render_diagnostics([note], {'detectors': {'APD': {'managerName': 'APDManager'}}})
    text = panel._text.text()
    assert 'legacy fallback' not in text
    assert 'No issues' in text


def test_other_notes_are_still_shown(qapp):
    panel = editor.ValidationPanel()
    note = SetupDiagnostic(severity='note', code='something.else', message='Keep this one.', path=())
    panel._render_diagnostics([note], {})
    assert 'Keep this one.' in panel._text.text()


def test_a_card_whose_summary_wraps_gets_the_height_it_needs(qapp):
    canvas = editor.DeviceCanvas()
    canvas.resize(900, 600)
    device = {
        'managerName': 'AAAOTFLaserManager',
        'wavelength': 561, 'valueRangeMin': 0, 'valueRangeMax': 1023,
        'managerProperties': {'rs232device': 'aaaotf', 'channel': 1},
    }
    canvas.load({'lasers': {'561AOTF': device}})
    canvas.show()
    qapp.processEvents()
    card = canvas._cards[('lasers', '561AOTF')]
    assert card.hasHeightForWidth()
    assert card.height() >= card.heightForWidth(card.width())


def test_category_names_keep_their_word_breaks():
    assert editor.CAT_LABEL['flipMirrors'] == 'Flip Mirrors'
    assert editor.CAT_LABEL['pulseGenerators'] == 'Pulse Generators'
    assert editor.CAT_LABEL['scanEngines'] == 'Scan Engines'
