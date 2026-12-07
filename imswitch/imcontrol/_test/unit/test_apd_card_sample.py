"""The APD on the simulated Time Tagger rig images the card's own sample.

The FLIM demo's APD showed detector noise beside the card's beads (reported
2026-12-01). With ``mockSample`` ``timeTaggerSample`` it reads the card's
photon rate at the pixel the galvos are in: the same beads, in the same
pixels, as the FLIM image of the same scan.
"""
import json
from pathlib import Path

import numpy as np

from imswitch.imcontrol.model.interfaces.timetagger_mock import SAMPLE_PRESETS
from imswitch.imcontrol.model.managers.detectors._card_sample import (
    CardSampleSignal, card_sample_preset,
)
from imswitch.imcontrol.model.scan_frame import FRAME_GEOMETRY_KEY

SETUP = (Path(__file__).resolve().parents[3] / '_data' / 'user_defaults' / 'imcontrol_setups'
         / 'mock' / 'time_tagger' / 'galvo_flim_mock_scan_setup.json')
BLOCK = {'axes': {'X': 1.75, 'Y': 1.75}, 'timeTaggerSample': 'beads_two_lifetimes'}


def _raster(nx, ny, step_um, per=3):
    """A raster's galvo waveforms (volts) and its scan info, X fast."""
    cols, rows = np.meshgrid(np.arange(nx), np.arange(ny))
    x_um = (cols - (nx - 1) / 2) * step_um
    y_um = (rows - (ny - 1) / 2) * step_um
    signals = {'scanSignalsDict': {'X': np.repeat(x_um.ravel(), per) / 1.75,
                                   'Y': np.repeat(y_um.ravel(), per) / 1.75},
               'TTLCycleSignalsDict': {}}
    geometry = {'axes': [
        {'device': 'X', 'step_um': step_um, 'count': nx, 'first_um': -(nx - 1) / 2 * step_um},
        {'device': 'Y', 'step_um': step_um, 'count': ny, 'first_um': -(ny - 1) / 2 * step_um}]}
    return signals, {'img_dims': [nx, ny], FRAME_GEOMETRY_KEY: geometry}


def test_every_pixel_reads_the_cards_rate_there():
    nx, ny, per = 40, 24, 3
    signals, info = _raster(nx, ny, 0.2, per)
    signal = CardSampleSignal(BLOCK, signals, info, samples_per_scan_sample=2)
    values = signal(0, nx * ny * per * 2)
    image = values.reshape(ny, nx, per * 2).mean(axis=2)
    rate = SAMPLE_PRESETS['beads_two_lifetimes']().rate_map(ny, nx)
    np.testing.assert_allclose(image, rate / rate.max(), rtol=1e-9)
    # Without the controller's geometry the scan's own range is the image.
    del info[FRAME_GEOMETRY_KEY]
    again = CardSampleSignal(BLOCK, signals, info, 2)(0, nx * ny * per * 2)
    np.testing.assert_allclose(again, values, rtol=1e-9)


def test_the_flim_demos_apd_names_the_cards_sample():
    setup = json.loads(SETUP.read_text(encoding='utf-8'))
    block = setup['detectors']['APD']['managerProperties']['mockSample']
    assert card_sample_preset(block) == setup['timeTagger']['mockSample']
    assert card_sample_preset({'preset': 'beads'}) is None


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
