"""A wavelength's colour without colour-science: the CIE 1931 table and sRGB
give what colour-science gave, within 1/255 per channel."""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcommon.view.guitools.colorutils import WHITE, wavelengthToHex

REFERENCE = json.loads((Path(__file__).parent / 'data' / 'wavelength_hex_reference.json')
                       .read_text(encoding='utf-8'))


def _rgb(hexColour):
    return np.array([int(hexColour[i:i + 2], 16) for i in (1, 3, 5)])


@pytest.mark.parametrize('gamma', ['2.4', '6.0'])
def test_the_colours_are_colour_sciences_within_one_level(gamma):
    worst = 0
    for nm, expected in REFERENCE['hex'][gamma].items():
        got = wavelengthToHex(float(nm), gamma=float(gamma))
        assert got.startswith('#') and len(got) == 7
        worst = max(worst, int(np.abs(_rgb(got) - _rgb(expected)).max()))
    assert worst <= 1, worst


@pytest.mark.parametrize('value', [300, 359.9, 780.1, 785, 808, 830, 1064, float('nan'),
                                   float('inf'), None, 'x'])
def test_outside_the_table_or_not_a_number_is_white_as_a_string(value):
    assert wavelengthToHex(value) == WHITE


def test_the_ends_of_the_visible_range_have_a_colour():
    # colour-science accepted 360-780 nm; above it the old code gave white
    assert wavelengthToHex(360) != WHITE and wavelengthToHex(780) != WHITE


def test_a_comment_line_more_in_the_table_changes_nothing(tmp_path, monkeypatch):
    from imswitch.imcommon.model import dirtools
    from imswitch.imcommon.view.guitools import colorutils
    original = (Path(dirtools.DataFileDirs.Root) / 'cie1931_2deg_cmf.csv').read_text(encoding='utf-8')
    (tmp_path / 'cie1931_2deg_cmf.csv').write_text('# one more note\n' + original, encoding='utf-8')
    before = wavelengthToHex(550)
    monkeypatch.setattr(dirtools.DataFileDirs, 'Root', str(tmp_path))
    colorutils._cmfs.cache_clear()
    try:
        assert wavelengthToHex(550) == before
    finally:
        colorutils._cmfs.cache_clear()


def test_the_spectrum_runs_from_blue_to_red():
    hue = {nm: _rgb(wavelengthToHex(nm)) for nm in (450, 530, 580, 650)}
    assert hue[450].argmax() == 2           # blue
    assert hue[530].argmax() == 1           # green
    assert hue[580][0] > hue[580][2] and hue[580][1] > hue[580][2]   # yellow
    assert hue[650].argmax() == 0           # red
