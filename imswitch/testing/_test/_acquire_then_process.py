"""Shared by the ``test_acquire_then_process_*`` stories.

Two halves. :func:`story` runs on the pytest side: it starts the real program
on a shipped mock setup with ImControl and ImProcess, runs the script and
hands back what the script reported. Everything else runs *inside* the
program, imported by the scripts::

    from imswitch.testing._test._acquire_then_process import newestRecording

A story is one run of the program: acquire through ``api.imcontrol``, open
what was acquired in the ImProcess window (``imswitch.testing.improcess``),
reconstruct, process, and ``rig.report`` numbers the test asserts on.
"""
import glob
import json
import os

import pytest

from imswitch.testing import realViewerAvailable, run

#: ImProcess needs the real napari viewer. Without a display and without Xvfb
#: the stories cannot run; that is said, not hidden.
needsRealViewer = pytest.mark.skipif(
    not realViewerAvailable(),
    reason='ImProcess needs the real napari viewer: no DISPLAY and no Xvfb here '
           '(apt install xvfb)')


def story(script, home, *, demo=None, setup=None, modules=('imcontrol', 'improcess'),
          timeout=240.0):
    """Run ``script`` in the real program and return ``RigResult.reported``.

    Fails with the whole story of the run (script traceback, error log lines,
    dialogs) when the run did not succeed. While writing a story, set
    ``IMSWITCH_STORY_PRINT=1`` and run pytest with ``-s`` to see what the
    script reported and where its screenshots are.
    """
    result = run(script, demo=demo, setup=setup, modules=modules, home=home,
                 timeout=timeout, viewer='real')
    result.check()
    reported = dict(result.reported)
    if os.environ.get('IMSWITCH_STORY_PRINT'):  # while writing a story: pytest -s
        print(json.dumps(reported, indent=1, default=repr)[:20000])
        print('folder:', result.folder, 'seconds:', result.seconds)
    reported['_seconds'] = result.seconds
    return reported


# -- inside the program -------------------------------------------------------

def newestRecording(api, name, detector=None):
    """Path of the newest file the Recording widget wrote for ``name``
    (``<name>_rec_<detector>.<format>``, numbered when it existed)."""
    pattern = f'{name}_rec_{detector}*' if detector else f'{name}_rec_*'
    found = glob.glob(os.path.join(api.imcontrol.getRecFolder(), pattern))
    if not found:
        raise AssertionError(
            f'no recording {pattern} in {api.imcontrol.getRecFolder()}: '
            f'{os.listdir(api.imcontrol.getRecFolder())}')
    return max(found, key=os.path.getmtime)


def correlation(a, b):
    """Pearson correlation of two images."""
    import numpy as np

    a = np.asarray(a, dtype=float).ravel()
    b = np.asarray(b, dtype=float).ravel()
    a = a - a.mean()
    b = b - b.mean()
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) or 1.0))
