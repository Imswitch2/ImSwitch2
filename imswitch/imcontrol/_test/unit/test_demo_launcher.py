""" ``python -m imswitch.demo``: the simulated microscopes by name. """
import json
import os

import pytest

from imswitch import demo
from imswitch.imcontrol.model import configfiletools, setupfolder


def test_every_offered_demo_names_a_shipped_setup_that_parses():
    offered = demo.availableDemos()
    assert {'widefield', 'monalisa', 'sted'} <= {d.name for d in offered}
    for d in offered:
        relName, path = demo.shippedSetupOf(d)
        assert relName.replace('\\', '/').startswith('mock/'), relName
        with open(path, encoding='utf-8') as f:
            assert isinstance(json.load(f), dict)


def test_the_point_scanning_and_monalisa_demos_scan_a_virtual_sample():
    for name in ('sted', 'monalisa'):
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


def test_demo_is_replaced_by_setup_for_a_restart():
    assert demo.withSetupInsteadOfDemo(['--debug', '--demo', 'sted', '--scale', '1'], 'mock/x.json') \
        == ['--debug', '--setup', 'mock/x.json', '--scale', '1']
    assert demo.withSetupInsteadOfDemo(['--demo=sted'], 'mock/x.json') == ['--setup', 'mock/x.json']


def test_a_setup_folder_without_the_file_gets_a_copy_and_an_existing_one_is_kept(
        tmp_path, monkeypatch):
    monkeypatch.setattr(configfiletools, 'getSetupFilePath',
                        lambda name, options=None: os.path.join(str(tmp_path), name))
    relName = demo.placeSetup('monalisa')
    target = tmp_path / relName
    shipped = setupfolder.shippedSetupPath(os.path.basename(relName))
    assert target.read_bytes() == shipped.read_bytes()

    target.write_text('{"edited": true}', encoding='utf-8')
    assert demo.placeSetup('monalisa') == relName
    assert target.read_text(encoding='utf-8') == '{"edited": true}'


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
