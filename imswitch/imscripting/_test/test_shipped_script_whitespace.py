"""Every script ImSwitch ships (scripting tutorials, workflows, ImProcess
snippets) compiles and is indented with spaces only: an editor that keeps
the file's style must not be led into mixing in tabs."""
from pathlib import Path

import pytest

from imswitch.imcommon.model import dirtools
from imswitch.imcommon.model.sourcetext import NON_BREAKING_SPACES, analyseIndentation

pytestmark = pytest.mark.nohardware

SHIPPED = Path(dirtools.DataFileDirs.Root) / 'user_defaults'
SCRIPTS = sorted(SHIPPED.rglob('*.py'))


def test_scripts_are_shipped():
    assert len(SCRIPTS) > 10


@pytest.mark.parametrize('path', SCRIPTS, ids=lambda p: p.relative_to(SHIPPED).as_posix())
def test_shipped_script_compiles_and_indents_with_spaces(path):
    data = path.read_bytes()
    assert b'\r' not in data, 'Windows line ends'
    text = data.decode('utf-8')
    compile(text, str(path), 'exec')
    tabbed = [n for n, line in enumerate(text.split('\n'), start=1)
              if '\t' in line[:len(line) - len(line.lstrip())]]
    assert not tabbed, f'tabs in the indentation of lines {tabbed}'
    assert not analyseIndentation(text).usesTabs
    assert not any(c in text for c in NON_BREAKING_SPACES), 'non-breaking spaces'
