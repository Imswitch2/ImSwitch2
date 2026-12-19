"""joinModulePath guards the dynamic imports of device managers and modules:
letters, digits, '_' and '.' only, never '..'; a namespaced plugin id
("vendor.device-name") raises ValueError, which the managers take as "not a
module, look among the plugins"."""
import re
from pathlib import Path

import pytest

import imswitch
from imswitch.imcommon.model.pythontools import joinModulePath

REPO = Path(imswitch.__file__).resolve().parent.parent


def _old_rule(segment1, segment2):
    """The rule before 2026-12-20, for comparison."""
    segment1 = segment1 if segment1.endswith('.') else segment1 + '.'
    joined = segment1 + segment2
    return not ('..' in joined or re.search('[^A-z0-9.]', joined))


def _manager_names():
    names = set()
    for path in [*(REPO / 'imswitch' / '_data' / 'user_defaults').rglob('*.json'),
                 *(REPO / 'examples').rglob('*.json')]:
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        names.update(re.findall(r'"managerName"\s*:\s*"([^"]+)"', text))
    return sorted(names)


def test_a_module_path_joins():
    assert joinModulePath('imswitch.imcontrol', 'model') == 'imswitch.imcontrol.model'
    assert joinModulePath('pkg.', 'Some_Manager2') == 'pkg.Some_Manager2'


@pytest.mark.parametrize('segment', ['a-b', 'a b', 'a[0]', 'a\\b', 'a^b', 'a`b', '..x', 'a/b',
                                     'thorlabs.kinesis-stage', 'tis.camera-ic4', ''])
def test_anything_but_a_module_name_is_refused_with_value_error(segment):
    if segment == '':
        assert joinModulePath('pkg', segment) == 'pkg.'      # as before: the caller's to refuse
        return
    with pytest.raises(ValueError):
        joinModulePath('pkg', segment)


@pytest.mark.parametrize('bad', [None, 3, b'x'])
def test_a_segment_that_is_not_a_string_is_a_type_error_naming_both(bad):
    with pytest.raises(TypeError, match='must be strings'):
        joinModulePath('pkg', bad)


def test_every_shipped_manager_name_gets_the_answer_it_got_before():
    names = _manager_names()
    assert len(names) > 30          # 37 on 2026-12-20
    for name in names:
        try:
            joinModulePath('imswitch.imcontrol.model.managers', name)
            accepted = True
        except ValueError:
            accepted = False
        assert accepted == _old_rule('imswitch.imcontrol.model.managers', name), name
