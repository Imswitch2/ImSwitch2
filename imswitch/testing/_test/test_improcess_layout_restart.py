"""ImProcess brings its window back as the user left it.

The dock layout and the runtime-loaded tool panels are saved when ImProcess closes
and restored when it starts. They were silently not: the persistence registry
refused the layout and ROI adapters (they lacked the unified state contract) and
only a debug line said so. Two runs of the real program on one HOME.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

FIRST = '''
from imswitch.testing.improcess import ImProcess
ip = ImProcess(rig)
ip.openTool('psf-resolution')
ip.openTool('roi-manager')
rig.report(loaded=ip._gui(lambda: ip._view.runtimeAnalysisToolIdsLoaded()))
'''

SECOND = '''
from imswitch.testing.improcess import ImProcess
ip = ImProcess(rig)
rig.settle(1)
rig.report(loaded=ip._gui(lambda: ip._view.runtimeAnalysisToolIdsLoaded()))
'''


def test_tool_panels_opened_in_one_session_are_back_in_the_next(tmp_path):
    first = story(FIRST, tmp_path, modules=['improcess'])
    assert sorted(first['loaded']) == ['psf-resolution', 'roi-manager']
    second = story(SECOND, tmp_path, modules=['improcess'])
    assert sorted(second['loaded']) == ['psf-resolution', 'roi-manager']
