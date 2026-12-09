"""The virtual microscope: a specimen, and the modalities that image it.

ImSwitch simulates hardware so that scans, cameras, lasers and processing
can be developed and tested without an instrument. This package is what the
simulated detectors look at: a specimen (:mod:`.specimen`) -- procedural
(:mod:`.presets`) or from images (:mod:`.images`) -- stained by fluorophores
with their spectra and photophysics (:mod:`.fluorophores`,
:mod:`.photophysics`), lit by the lasers as the experiment switches them
(:mod:`.illumination`), imaged by a modality (:mod:`.psf` and the modules
below) and read by a detector with its noise (:mod:`.detection`).

Modalities:

* point scanning, confocal and STED (:mod:`.pointscan`): an APD or PMT
  reads the specimen where the scan's galvo waveforms put the beam;
* MoNaLISA / parallel RESOLFT (:mod:`.lattice`): a camera reads a lattice
  of foci over a stage-scanned, reversibly switchable specimen;
* widefield, structured illumination (SIM), single-molecule localisation
  (SMLM) and light sheet (:mod:`.camera`): a camera reads the specimen
  where the stage puts it.

Everything is plain numpy/scipy, with no Qt and no device managers, so it
can be used from scripts and tests as well (:func:`.camera.render`). The
detector managers attach it through their ``mockSample`` manager property;
see ``docs/virtual-microscope.rst``.
"""

from .illumination import (
    Laser, LaserState, LaserStates, PositionerStates, Stage, axis_um, laser_light, parse_lasers,
)
from .sample import MockSample
from .specimen import (
    BACKGROUND, FIELD_HALF_UM, FWHM_PER_SIGMA, PRESETS, PSF_SIGMA_UM, TEXEL_UM, Channel, Kernel,
    Specimen, View, preset_specimen,
)

__all__ = ['BACKGROUND', 'Channel', 'FIELD_HALF_UM', 'FWHM_PER_SIGMA', 'Kernel', 'Laser',
           'LaserState', 'LaserStates', 'MockSample', 'PRESETS', 'PSF_SIGMA_UM',
           'PositionerStates', 'Specimen', 'Stage', 'TEXEL_UM', 'View', 'axis_um',
           'laser_light', 'parse_lasers', 'preset_specimen']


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
