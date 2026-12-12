""" ``python -m imswitch.demo``: the simulated microscopes by name. """
import json
import os

import pytest

from imswitch import demo
from imswitch.imcontrol.model import configfiletools, setupfolder


def test_every_offered_demo_names_a_shipped_setup_that_parses():
    offered = demo.availableDemos()
    assert {'widefield', 'monalisa', 'sted', 'storm'} <= {d.name for d in offered}
    for d in offered:
        relName, path = demo.shippedSetupOf(d)
        assert relName.replace('\\', '/').startswith('mock/'), relName
        with open(path, encoding='utf-8') as f:
            assert isinstance(json.load(f), dict)


def test_the_point_scanning_and_monalisa_demos_scan_a_virtual_sample():
    for name in ('sted', 'monalisa', 'storm'):
        _relName, path = demo.shippedSetupOf(demo.findDemo(name))
        with open(path, encoding='utf-8') as f:
            assert 'mockSample' in f.read(), name


def test_a_demo_whose_setup_is_not_shipped_is_not_offered(monkeypatch):
    ghost = demo.Demo('ghost', 'not there', ('no_such_setup_file.json',))
    monkeypatch.setattr(demo, 'DEMOS', demo.DEMOS + (ghost,))
    assert 'ghost' not in {d.name for d in demo.availableDemos()}
    assert 'ghost' not in demo.describeDemos()
    with pytest.raises(ValueError, match='there is no demo "ghost"'):
        demo.placeSetup('ghost')


@pytest.mark.parametrize('argv, expected', [
    (['monalisa'], ('monalisa', [])),
    (['--monalisa'], ('monalisa', [])),
    (['MoNaLISA', '--debug'], ('monalisa', ['--debug'])),
    (['--scale', '0.8', 'sted'], ('sted', ['--scale', '0.8'])),
    (['sted', '--scale', '0.8', '--debug'], ('sted', ['--scale', '0.8', '--debug'])),
    (['--debug'], (None, ['--debug'])),
    ([], (None, [])),
])
def test_the_name_is_told_apart_from_the_options_of_imswitch(argv, expected):
    assert demo.splitArguments(argv) == expected


def test_a_demo_runs_the_shipped_setup_not_a_same_named_one_the_user_edited(tmp_path, monkeypatch):
    folder = tmp_path / 'setups'
    monkeypatch.setattr(configfiletools, 'getSetupFilesDir', lambda options=None: str(folder))
    relName, shippedPath = demo.shippedSetupOf(demo.findDemo('monalisa'))
    users = folder / relName
    users.parent.mkdir(parents=True)
    users.write_text('{"edited": true, "names": "a physical laser"}', encoding='utf-8')
    shipped = open(shippedPath, 'rb').read()

    name = demo.placeSetup('monalisa')
    placed = configfiletools.getSetupFilePath(name)
    assert open(placed, 'rb').read() == shipped
    assert users.read_text(encoding='utf-8').startswith('{"edited": true')   # left alone
    assert name not in configfiletools.getSetupList(str(folder))            # not offered as a setup

    with open(placed, 'w', encoding='utf-8') as f:                           # saved during a demo
        f.write('{"saved": "during the last demo"}')
    assert demo.placeSetup('monalisa') == name
    assert open(placed, 'rb').read() == shipped                              # every launch afresh


def test_a_demo_run_leaves_the_usual_setup_and_a_setup_choice_restarts_without_it(monkeypatch):
    import sys
    monkeypatch.setattr(configfiletools, '_setupForThisRun', None)
    saved = []
    monkeypatch.setattr(configfiletools, '_writeOptionsFile', saved.append)
    monkeypatch.setattr(demo, 'placeSetup', lambda name: '.demo/mock/x.json')
    usual = configfiletools.loadOptions()[0].setupFileName

    demo.useForThisRun('sted')
    options = configfiletools.loadOptions()[0]
    assert options.setupFileName == '.demo/mock/x.json'
    configfiletools.saveOptions(options)
    assert [o.setupFileName for o in saved] == [usual]

    monkeypatch.setattr(sys, 'argv', ['imswitch', '--debug', '--demo', 'sted', '--scale', '1'])
    assert configfiletools.restartArgumentsForSetupChoice() == ['--debug', '--scale', '1']
    monkeypatch.setattr(sys, 'argv', ['imswitch', '--demo=sted'])
    assert configfiletools.restartArgumentsForSetupChoice() == []


def test_no_name_lists_the_demos_and_an_unknown_one_is_refused_before_anything_starts(
        capsys, monkeypatch):
    import imswitch.__main__ as launcher
    monkeypatch.setattr(launcher, 'main', lambda: pytest.fail('ImSwitch was started'))
    assert demo.main([]) == 0
    assert 'monalisa' in capsys.readouterr().out
    assert demo.main(['nope']) == 2
    assert 'There is no demo "nope"' in capsys.readouterr().err
    assert demo.main(['sted', '--setup', 'x']) == 2


def test_a_named_demo_starts_imswitch_with_the_demo_argument(monkeypatch):
    import sys
    import imswitch.__main__ as launcher
    seen = []
    monkeypatch.setattr(launcher, 'main', lambda: seen.append(list(sys.argv[1:])))
    monkeypatch.setattr(sys, 'argv', ['imswitch-demo'])
    assert demo.main(['--monalisa', '--debug']) == 0
    assert seen == [['--demo', 'monalisa', '--debug']]
