"""ImProcess View > Layouts and the demos' ImProcess panels, in the real program.

* View > Layouts in ImProcess (as in ImControl): a layout saved with FRC and
  Graph open and the Log shown brings all three back after *Reset layout*,
  from its own file, ``config/improcess_layouts.json``.
* The STORM demo starts ImProcess with the core panels and the SMLM render
  panel only; FRC, Graph and the ROI tools are one menu away.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

LAYOUTS = r'''
import json, os
from imswitch.imcommon.model import dirtools
ip = rig.controllers['improcess']
v = rig.views['improcess']
def shown():
    return sorted(t for t, d in v.docks.items() if not d.isHidden())
out = {'start': rig.onGui(shown)}
def open_tools():
    ip._load_runtime_processor('frc')
    ip._load_runtime_processor('graph')
    from imswitch.imcommon.view.guitools.dockarea import setDockVisible
    setDockVisible(v.docks['Log'], True, raiseTab=False)
    return shown()
out['opened'] = rig.onGui(open_tools)
def save():
    v.askLayoutName = lambda message='': 'Analysis'
    ip.saveLayoutAs()
    return [a.text() for a in v.layoutsMenu.actions() if not a.isSeparator()]
out['menu'] = rig.onGui(save)
path = os.path.join(dirtools.UserFileDirs.Config, 'improcess_layouts.json')
saved = json.load(open(path))
out['file'] = sorted(saved['setups'])
out['saved'] = sorted(list(saved['setups'].values())[0]['layouts']['Analysis'])
def reset_and_close():
    v.resetLayout()
    from imswitch.imcommon.view.guitools.dockarea import setDockVisible
    for title in ('FRC', 'Graph'):          # hidden as View > FRC / Graph does
        if title in v.docks:
            setDockVisible(v.docks[title], False, raiseTab=False)
    return shown()
out['after_reset'] = rig.onGui(reset_and_close)
def switch():
    [a for a in v.layoutsMenu.actions() if a.text() == 'Analysis'][0].trigger()
    return shown()
out['switched'] = rig.onGui(switch)
rig.report(**out)
'''

DOCKS = r'''
v = rig.views['improcess']
rig.report(shown=rig.onGui(lambda: sorted(t for t, d in v.docks.items() if not d.isHidden())),
           processors=rig.onGui(lambda: sorted(rig.controllers['improcess']._ImProcessMainController__processingConfig.get('processors', [])))
           if hasattr(rig.controllers['improcess'], '_ImProcessMainController__processingConfig') else None)
'''


@pytest.fixture(scope='module')
def layouts(tmp_path_factory):
    return story(LAYOUTS, tmp_path_factory.mktemp('layouts'), demo='widefield', timeout=240.0)


def test_a_named_layout_brings_back_the_tools_and_panels_it_had(layouts):
    assert {'FRC', 'Graph', 'Log'} <= set(layouts['opened'])
    assert 'Analysis' in layouts['menu']
    assert layouts['file'] == ['.demo/mock/widefield/widefield_mock_setup.json']
    assert layouts['saved'] == ['dock_area', 'runtime_analysis_tool_ids', 'shown']
    assert not {'FRC', 'Graph', 'Log'} & set(layouts['after_reset'])
    assert {'FRC', 'Graph', 'Log'} <= set(layouts['switched'])


def test_the_storm_demo_starts_without_the_optional_tools(tmp_path):
    r = story(DOCKS, tmp_path, demo='storm', timeout=240.0)
    assert 'SMLM render' in r['shown']
    assert not {'Graph', 'ROI manager', 'ROI stats', 'FRC'} & set(r['shown'])
