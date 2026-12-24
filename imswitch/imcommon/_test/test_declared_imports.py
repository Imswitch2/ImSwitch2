"""Every third-party package imported at module level is in install_requires
(tools/check_declared_imports.py): one that arrives only through another
package (napari brought pandas) would vanish from an install the day that
package drops it."""
import importlib.util
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[3] / 'tools' / 'check_declared_imports.py'


def _tool():
    spec = importlib.util.spec_from_file_location('check_declared_imports', TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not TOOL.is_file(), reason='a source checkout only')
def test_every_module_level_import_is_declared():
    assert _tool().missing() == {}


@pytest.mark.skipif(not TOOL.is_file(), reason='a source checkout only')
def test_the_declared_names_are_read_from_setup_cfg():
    declared = _tool().declared()
    assert {'napari', 'numpy', 'pandas', 'imageio', 'scikit-image'} <= declared
    assert 'colour-science' not in declared and 'pint' not in declared


@pytest.mark.skipif(not TOOL.is_file(), reason='a source checkout only')
def test_every_optional_exemption_is_still_needed():
    assert _tool().unneeded_exemptions() == []


@pytest.mark.skipif(not TOOL.is_file(), reason='a source checkout only')
def test_an_exemption_covers_only_its_own_files(monkeypatch):
    tool = _tool()
    monkeypatch.setattr(tool, 'module_level_imports', lambda: {
        'torch': {'imswitch/improcess/model/UNet.py'},                  # exempt there
        'slmcore': {'imswitch/imcontrol/controller/controllers/slm_host_bridge.py',
                    'imswitch/imcontrol/model/new_core_file.py'},      # not there
        'numpy': {'imswitch/a.py'},                                     # declared
    })
    assert set(tool.missing()) == {'slmcore'}
    assert tool.missing()['slmcore'][1] == 'imswitch/imcontrol/model/new_core_file.py'
