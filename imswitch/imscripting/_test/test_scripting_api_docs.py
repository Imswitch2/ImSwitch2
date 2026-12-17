"""docs/api, the scripting API reference, is generated from the
``@APIExport`` methods by tools/generateapidocs.py and committed (Read the
Docs does not run the generator). This fails when a page is older than the
code, and when a function a script can call has no docstring."""
import os
import site
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.nohardware

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('forbid_slmcore', [False, True])
def test_the_reference_is_current_and_every_export_is_documented(forbid_slmcore):
    with tempfile.TemporaryDirectory() as home:
        _check_reference(home, forbid_slmcore)


def _check_reference(home, forbid_slmcore):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONPATH=str(REPO),
               HOME=home, USERPROFILE=home)
    # A throwaway HOME also hides the user site-packages (pip install --user),
    # so the child could not import e.g. colorama; point it at this process's.
    env.setdefault('PYTHONUSERBASE', site.getuserbase())
    script = str(REPO / 'tools' / 'generateapidocs.py')
    command = [sys.executable, script, '--check']
    if forbid_slmcore:
        # Fail on any attempted import, not only on a missing dependency. This
        # models both absent and broken installations and also detects swallowed
        # import errors that could otherwise keep the reference check green.
        command = [sys.executable, '-c', """
import builtins
import importlib.abc
import runpy
import sys

attempts = []
original_import = builtins.__import__

def check(name):
    if name == 'slmcore' or name.startswith('slmcore.'):
        attempts.append(name)
        raise ImportError('API discovery must not import SLMCore: ' + name)

def guarded_import(name, *args, **kwargs):
    check(name)
    return original_import(name, *args, **kwargs)

class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        check(fullname)
        return None

builtins.__import__ = guarded_import
sys.meta_path.insert(0, Guard())
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
assert not attempts, attempts
""", script, '--check']
    completed = subprocess.run(
        command,
        capture_output=True, text=True, env=env, timeout=300, cwd=str(REPO),
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
