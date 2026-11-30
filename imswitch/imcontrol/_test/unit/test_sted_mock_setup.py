"""The shipped STED mock (``sted_mock_setup.json``) in the running stack:
an overview scan through the SimplePointScan panel images the vimentin cell
on the simulated APD in STED mode, and the mock camera's live view shows the
same cell."""
import json

import numpy as np

from imswitch.imcontrol.model.scan_frame import frame_geometry_of
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from .test_simple_point_scan_controller import Rig

SETUP = 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/sted_mock_setup.json'


def test_the_sted_overview_images_the_cell_and_the_camera_sees_it(qtbot):
    text = open(SETUP, encoding='utf-8').read()
    setup = json.loads(text)
    rig = Rig(text)
    try:
        apd = rig.master.detectorsManager['APD']
        assert apd._mock_optics.modality == 'sted'
        frames = []
        apd.sigImageUpdated.connect(lambda im, init, scale: frames.append(im))
        rig.widget.startButton.click()
        qtbot.waitUntil(lambda: rig.count('iteration') >= 1, timeout=30000)
        rig.widget.stopButton.click()
        assert rig.waitForEnd()
        frame = next(f for f in reversed(frames) if frame_geometry_of(f) is not None)
        x, y = frame_geometry_of(frame).axes
        xx, yy = np.meshgrid(x.first_um + np.arange(x.count) * x.step_um,
                             y.first_um + np.arange(y.count) * y.step_um)
        sample = MockSample.from_property(setup['detectors']['APD']['managerProperties']
                                          ['mockSample'])
        expected = sample.brightness(xx, yy, sigma_um=max(x.step_um, 0.1))
        image = np.asarray(frame, float)
        assert image.std() > 0
        assert np.corrcoef(image.ravel(), expected.ravel())[0, 1] > 0.5

        camera = rig.master.detectorsManager['Camera']
        assert camera.imagesVirtualSample
        live = camera.getLatestFrame().astype(float)
        assert live.std() > 3 and live.max() > live.mean() + 5 * live.std() ** 0.5
    finally:
        rig.close()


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
