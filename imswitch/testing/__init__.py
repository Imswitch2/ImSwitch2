"""Run the real ImSwitch on a simulated microscope and drive it with a script.

This is how a change is tried "for real" without hardware. One call starts
the whole program in a process of its own -- the same ``main()`` a user
starts, on a shipped mock setup, with the modules asked for -- runs a script
in it the way the Scripting tab would, closes the program the way the user
would, and reports what happened::

    from imswitch.testing import run

    def test_a_snap_shows_the_cell(tmp_path):
        result = run('''
            api.imcontrol.setLaserActive('640', True)
            api.imcontrol.setLaserValue('640', 5)
            frame = api.imcontrol.snapImage(...)
            rig.report(brightest=int(frame.max()))
        ''', demo='widefield', home=tmp_path)
        result.check()
        assert result.reported['brightest'] > 1000

or from a shell, to look at something yourself::

    python -m imswitch.testing --demo sted my_script.py --screenshot

What a run checks without being asked: every module loads; the script ends
without an exception; nothing is logged at ERROR; no modal dialog opens that
the script did not declare; the window closes and the modules shut down.
``result.check()`` fails with the whole story when any of these does not hold.

The script's scope is the Scripting tab's (``api``, ``controllers``,
``mainWindow``, the actions) plus ``rig`` (:class:`imswitch.testing._child.Rig`):
``rig.onGui`` to reach what has no script API (all of ImProcess, today),
``rig.waitUntil``, ``rig.report``, ``rig.screenshot``, ``rig.expectError``,
``rig.answerDialog``, ``rig.folder``.

The image viewer. napari needs OpenGL. ``viewer='real'`` runs under a display:
the one in ``DISPLAY``, else an ``Xvfb`` of the run's own (``apt install xvfb``;
software GL is enough). ``viewer='stub'`` needs nothing but can only load
ImControl, with an Image panel that draws nothing. ``viewer='auto'`` (default)
is ``real`` when a display or Xvfb is to be had, else ``stub``.

Everything runs in a throwaway ``HOME``: the user folder, the recordings and
the log are under ``home`` and nothing of the developer's is read or written.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ['run', 'RigResult', 'realViewerAvailable', 'DEFAULT_MODULES']

DEFAULT_MODULES = ('imcontrol', 'improcess')


@dataclass
class RigResult:
    """What a run did. ``ok`` is the verdict; ``check()`` asserts it."""
    status: str
    error: str = None
    stdout: str = ''
    modules: list = field(default_factory=list)
    reported: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    expectedErrors: list = field(default_factory=list)
    dialogs: list = field(default_factory=list)
    screenshots: list = field(default_factory=list)
    seconds: dict = field(default_factory=dict)
    viewer: str = ''
    folder: str = ''
    home: str = ''
    returncode: int = None
    processOutput: str = ''

    @property
    def ok(self):
        return self.status == 'succeeded'

    @property
    def logFile(self):
        return os.path.join(self.home, 'ImSwitchConfig', 'logs', 'imswitch.log')

    def explain(self):
        """The whole story of the run, for a failure message."""
        lines = [f'virtual rig run: {self.status} (viewer: {self.viewer}, '
                 f'modules: {", ".join(self.modules) or "none"}, seconds: {self.seconds})']
        if self.error:
            lines += ['--- error ---', str(self.error).rstrip()]
        if self.errors:
            lines.append('--- logged at ERROR, not expected by the script ---')
            lines += [f"[{e['phase']}] {e['logger']}: {e['message']}" for e in self.errors]
        if self.dialogs:
            lines.append('--- dialogs ---')
            lines += [f"[{d['phase']}] {d['type']} {d['title']!r}: {d['text']!r} "
                      f"-> {d['answer'] or 'dismissed'}"
                      + ('' if d['declared'] else '  (not declared)')
                      for d in self.dialogs]
        if self.stdout.strip():
            lines += ['--- script output (tail) ---', self.stdout[-3000:].rstrip()]
        if not self.ok and self.processOutput.strip():
            lines += ['--- process output (tail) ---', self.processOutput[-4000:].rstrip()]
        lines.append(f'log file: {self.logFile}')
        return '\n'.join(lines)

    def check(self):
        """AssertionError with :meth:`explain` unless the run succeeded."""
        assert self.ok, self.explain()
        return self


def realViewerAvailable():
    """Whether a run can have the real napari viewer here."""
    if sys.platform == 'darwin':
        return True
    return bool(os.environ.get('DISPLAY')) or shutil.which('Xvfb') is not None


class _Xvfb:
    """An X server of this run's own, on a display number the server picks."""

    def __init__(self, screen='1920x1200x24'):
        read, write = os.pipe()
        self.process = subprocess.Popen(
            ['Xvfb', '-displayfd', str(write), '-screen', '0', screen, '-nolisten', 'tcp'],
            pass_fds=(write,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(write)
        with os.fdopen(read) as pipe:
            number = pipe.readline().strip()
        if not number:
            self.process.kill()
            raise RuntimeError('Xvfb did not start')
        self.display = f':{number}'

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()


def run(script=None, *, setup=None, demo=None, modules=DEFAULT_MODULES, home=None,
        timeout=120.0, viewer='auto', screenshot=False, allowErrors=False,
        allowDialogs=False):
    """Start ImSwitch on a simulated microscope, run ``script`` in it, close it.

    Args:
        script: Python source, or the path of a ``.py`` file; None only boots
            and closes the program.
        setup: a shipped setup by file name (``'sted_mock_setup.json'``, with
            or without ``.json``, as for ``imswitch --setup``).
        demo: a demo name instead (``python -m imswitch.demo`` lists them).
            With neither, the setup ImSwitch starts with on a new computer.
        modules: module ids to load, as for ``imswitch --modules``. ImScripting
            need not be listed for the script to run.
        home: the throwaway ``HOME`` (e.g. pytest's ``tmp_path``); a new
            temporary folder when None.
        timeout: seconds the script may take, boot not included.
        viewer: ``'auto'``, ``'real'`` or ``'stub'`` (see the module text).
        screenshot: save ``final.png`` of the window when the script is done.
        allowErrors / allowDialogs: do not fail the run on unexpected error
            log lines / undeclared modal dialogs (they are still reported).

    Returns:
        RigResult
    """
    if os.name == 'nt':
        # dirtools asks Windows for the Documents folder; HOME cannot move it, so a
        # run could not be kept away from the real ImSwitchConfig there.
        raise RuntimeError('imswitch.testing is not supported on Windows: a run cannot be '
                           'kept away from the real Documents\\ImSwitchConfig there')
    if setup is not None and demo is not None:
        raise ValueError('give setup or demo, not both')
    modules = [modules] if isinstance(modules, str) else list(modules)
    if viewer not in ('auto', 'real', 'stub'):
        raise ValueError(f'viewer: {viewer!r}')
    if viewer == 'auto':
        viewer = 'real' if realViewerAvailable() else 'stub'
    if viewer == 'stub' and 'improcess' in modules:
        if modules != list(DEFAULT_MODULES):
            raise RuntimeError(
                'ImProcess needs the real napari viewer, and there is no display here: '
                'install Xvfb (apt install xvfb) or set DISPLAY.')
        modules = ['imcontrol']  # the default asked for both; say so in the result
    if (setup is not None or demo is not None) and 'imcontrol' not in modules:
        raise ValueError('setup and demo choose a hardware setup, which only imcontrol loads')

    home = Path(tempfile.mkdtemp(prefix='imswitch-rig-') if home is None else home)
    home.mkdir(parents=True, exist_ok=True)
    folder = home / 'rig'
    folder.mkdir(exist_ok=True)
    scriptPath = None
    if script is not None:
        asPath = Path(str(script)) if '\n' not in str(script) else None
        if asPath is not None and asPath.suffix == '.py' and asPath.is_file():
            scriptPath = asPath.resolve()
        else:
            scriptPath = folder / 'script.py'
            scriptPath.write_text(textwrap.dedent(str(script)), encoding='utf-8')
    if setup is not None and not os.path.isabs(str(setup)):
        setup = str(setup)[:-5] if str(setup).endswith('.json') else str(setup)

    arguments = {
        'home': str(home), 'folder': str(folder), 'modules': modules, 'setup': setup,
        'demo': demo, 'script': None if scriptPath is None else str(scriptPath),
        'timeout': float(timeout), 'viewer': viewer, 'screenshot': bool(screenshot),
        'allowErrors': bool(allowErrors), 'allowDialogs': bool(allowDialogs),
        'result': str(folder / 'result.json'),
    }
    argumentsPath = folder / 'arguments.json'
    argumentsPath.write_text(json.dumps(arguments, indent=1), encoding='utf-8')
    (folder / 'result.json').unlink(missing_ok=True)

    environment = dict(os.environ, MPLBACKEND='Agg', HOME=str(home), USERPROFILE=str(home),
                       IMSWITCH_ALLOW_SECOND_INSTANCE='1')
    # pytest-qt and friends are not wanted in the child; neither is a worker id.
    environment.pop('PYTEST_XDIST_WORKER', None)
    environment.pop('IMSWITCH_TEST_KEEP_HOME', None)
    server = None
    if viewer == 'stub':
        environment['QT_QPA_PLATFORM'] = 'offscreen'
    else:
        environment.pop('QT_QPA_PLATFORM', None)
        if sys.platform.startswith('linux'):
            environment['QT_QPA_PLATFORM'] = 'xcb'
            environment.setdefault('LIBGL_ALWAYS_SOFTWARE', '1')
            if not os.environ.get('DISPLAY') or os.environ.get('IMSWITCH_RIG_OWN_DISPLAY'):
                server = _Xvfb()
                environment['DISPLAY'] = server.display
    try:
        try:
            completed = subprocess.run(
                [sys.executable, '-m', 'imswitch.testing._child', str(argumentsPath)],
                env=environment, capture_output=True, text=True, errors='replace',
                timeout=timeout + 240)
            returncode, output = completed.returncode, completed.stdout + completed.stderr
        except subprocess.TimeoutExpired as expired:
            returncode = None
            output = ''.join(
                part.decode(errors='replace') if isinstance(part, bytes) else (part or '')
                for part in (expired.stdout, expired.stderr))
    finally:
        if server is not None:
            server.stop()

    try:
        data = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {'status': 'crashed' if returncode is not None else 'hung',
                'error': 'the process ended without a result' if returncode is not None
                else 'the process did not end; it was killed'}
    known = {name for name in RigResult.__dataclass_fields__}
    result = RigResult(**{key: value for key, value in data.items() if key in known})
    result.home, result.folder = str(home), str(folder)
    result.viewer = result.viewer or viewer
    result.returncode, result.processOutput = returncode, output
    return result
