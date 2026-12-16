"""The inside of a virtual-rig run: this module is the child process.

It starts ImSwitch the way a user does -- ``imswitch.__main__.main()`` with
``--setup``/``--demo`` and ``--modules`` -- and takes over at the one point
where the real program would hand the window to the user (``launchApp``).
There it runs the script on ImScripting's executor with the scope the
Scripting tab gives, plus ``rig`` (:class:`Rig`), then closes the window and
shuts the modules down the way the real exit does, and writes what happened
as JSON. Use it through :func:`imswitch.testing.run`; nothing here is meant to
be imported by a test.
"""
import faulthandler
import json
import logging
import os
import re
import sys
import threading
import time
import traceback


class _ErrorLog(logging.Handler):
    """Every record at ERROR or above, with the logger that wrote it."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.records = []

    def emit(self, record):
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        self.records.append({'logger': record.name, 'level': record.levelname,
                             'message': message, 'phase': _state['phase']})


_state = {'phase': 'boot'}


class Rig:
    """What a rig script gets as ``rig``, beside the Scripting tab's own scope.

    A script runs on the script thread, like one started in the Scripting
    tab: it may call ``api`` and the actions freely, and reaches anything
    else in the application through :meth:`onGui`.
    """

    def __init__(self, app, window, controllers, views, folder):
        self._app = app
        self._window = window
        self._expectedErrors = []
        self._dialogAnswers = []
        self._reported = {}
        self._screenshots = []
        self._calls = _GuiCalls()
        #: Main controller of each loaded module, by module id.
        self.controllers = controllers
        #: Main view of each loaded module, by module id.
        self.views = views
        #: A folder of this run's own, for files the script makes. It is kept
        #: after the run (``RigResult.folder``).
        self.folder = folder
        #: Dialogs that opened so far: ``{'title', 'text', 'answer'}``.
        self.dialogs = []

    # -- reaching the application ------------------------------------------

    def onGui(self, function, *args, **kwargs):
        """Call ``function`` on the GUI thread and return what it returns.

        Anything that touches widgets, viewers or controllers that are not
        behind ``api`` goes through here. An exception is raised in the script.
        """
        return self._calls.call(function, *args, **kwargs)

    def waitUntil(self, condition, timeout=30.0, what=None, gui=True):
        """Wait until ``condition()`` is true; AssertionError after ``timeout`` s.

        The condition is evaluated on the GUI thread unless ``gui`` is False.
        """
        deadline = time.monotonic() + timeout
        while True:
            value = self.onGui(condition) if gui else condition()
            if value:
                return value
            if time.monotonic() > deadline:
                raise AssertionError(
                    f'not reached within {timeout:g} s: {what or condition}')
            time.sleep(0.05)

    def settle(self, seconds=0.3):
        """Let queued signals and timers of the application run."""
        time.sleep(seconds)
        self.onGui(lambda: None)

    # -- what the run expects ----------------------------------------------

    def expectError(self, pattern):
        """Declare an error log line this script causes on purpose.

        Every other record at ERROR or above fails the run. ``pattern`` is a
        regular expression searched in ``"<logger>: <message>"``.
        """
        self._expectedErrors.append(re.compile(pattern, re.DOTALL))

    def answerDialog(self, pattern, button=None):
        """Say how to answer a modal dialog whose title or text matches.

        ``button`` is the text of the button to press (``'Yes'``, ``'OK'``,
        ``'&Save'`` without the ``&``), or None to dismiss the dialog. A
        dialog nobody declared is dismissed, recorded, and fails the run:
        offscreen nobody could have answered it.
        """
        self._dialogAnswers.append((re.compile(pattern, re.DOTALL), button))

    def errors(self):
        """The error log records so far that were not declared with expectError."""
        return [record for record in _errorLog.records if not self._isExpected(record)]

    # -- what the run hands back -------------------------------------------

    def report(self, **values):
        """Hand JSON-serialisable values to the test (``RigResult.reported``)."""
        json.dumps(values)  # fail here, in the script, not when the result is written
        self._reported.update(values)
        _writePartial(self._reported)

    def screenshot(self, name='window', widget=None):
        """Save a PNG of the whole window (or of ``widget``) into ``folder``.

        Returns the path. With the stub viewer the image canvas is empty.
        """
        path = os.path.join(self.folder, f'{name}.png')

        def grab():
            target = widget if widget is not None else self._window
            if not target.grab().save(path):
                raise RuntimeError(f'could not save {path}')

        self.onGui(grab)
        self._screenshots.append(path)
        return path

    # -- internals -----------------------------------------------------------

    def _isExpected(self, record):
        text = f"{record['logger']}: {record['message']}"
        return any(pattern.search(text) for pattern in self._expectedErrors)

    def _watchDialogs(self):
        """Answer the modal dialog that is open, if any (GUI thread, by timer)."""
        from qtpy import QtWidgets

        dialog = self._app.activeModalWidget()
        if dialog is None or getattr(dialog, '_rigSeen', False):
            return
        dialog._rigSeen = True
        title = dialog.windowTitle()
        text = dialog.text() if isinstance(dialog, QtWidgets.QMessageBox) else ''
        entry = {'title': title, 'text': text, 'type': type(dialog).__name__,
                 'answer': None, 'declared': False, 'phase': _state['phase']}
        self.dialogs.append(entry)
        for pattern, button in self._dialogAnswers:
            if not (pattern.search(title) or pattern.search(text)):
                continue
            entry['declared'] = True
            if button is not None:
                wanted = button.replace('&', '').strip().lower()
                for candidate in dialog.findChildren(QtWidgets.QAbstractButton):
                    if candidate.text().replace('&', '').strip().lower() == wanted:
                        entry['answer'] = candidate.text()
                        candidate.click()
                        return
                entry['answer'] = f'no button "{button}"'
                entry['declared'] = False
            break
        if isinstance(dialog, QtWidgets.QDialog):
            dialog.reject()
        else:
            dialog.close()


class _GuiCalls:
    """Runs callables of the script thread on the GUI thread."""

    def __init__(self):
        from qtpy import QtCore

        class _Bridge(QtCore.QObject):
            sigCall = QtCore.Signal(object)

            def __init__(self):
                super().__init__()
                self.sigCall.connect(self._run, QtCore.Qt.QueuedConnection)

            def _run(self, job):
                function, args, kwargs, box, done = job
                try:
                    box['value'] = function(*args, **kwargs)
                except BaseException as error:  # handed to the caller, whatever it is
                    box['error'] = error
                finally:
                    done.set()

        self._bridge = _Bridge()
        self._guiThread = threading.current_thread()

    def call(self, function, *args, **kwargs):
        if threading.current_thread() is self._guiThread:
            return function(*args, **kwargs)
        box, done = {}, threading.Event()
        self._bridge.sigCall.emit((function, args, kwargs, box, done))
        while not done.wait(0.05):
            from imswitch.imcommon.model.cancellation import checkpoint
            checkpoint()  # Stop / the run's timeout reach a script waiting here
        if 'error' in box:
            raise box['error']
        return box.get('value')


_errorLog = _ErrorLog()


def _moduleId(controller):
    parts = type(controller).__module__.split('.')
    return parts[1] if len(parts) > 1 and parts[0] == 'imswitch' else type(controller).__name__


def _pump(app, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


def _run(args):
    import imswitch.__main__ as launcher

    started = time.monotonic()
    result = {
        'status': 'boot-failed', 'error': None, 'stdout': '', 'modules': [],
        'missingModules': [], 'reported': {}, 'screenshots': [], 'dialogs': [],
        'errors': [], 'expectedErrors': [], 'seconds': {}, 'viewer': args['viewer'],
        'folder': args['folder'],
    }
    captured = {}
    _partial.update(args=args, result=result)
    realCreate = launcher.MultiModuleWindowController.create

    class _WindowControllerFactory:
        @staticmethod
        def create(*a, **k):
            captured['windowController'] = realCreate(*a, **k)
            captured['moduleCommChannel'] = a[1] if len(a) > 1 else None
            return captured['windowController']

    class _Window(launcher.MultiModuleWindow):
        def addModule(self, moduleId, moduleName, moduleWidget):
            captured.setdefault('views', {})[moduleId] = moduleWidget
            super().addModule(moduleId, moduleName, moduleWidget)

    def launch(app, window, moduleMainControllers):
        controllers = {_moduleId(c): c for c in moduleMainControllers}
        _finish(app, window, controllers, captured, args, result, started)

    launcher.MultiModuleWindowController = _WindowControllerFactory
    launcher.MultiModuleWindow = _Window
    launcher.launchApp = launch
    logging.getLogger().addHandler(_errorLog)

    def threadHook(hookArgs):
        """An exception that ends a worker thread is an error of the run: the
        default hook only prints it, and recording, scan and processor
        workers are where such exceptions happen."""
        _errorLog.records.append({
            'logger': 'thread', 'level': 'ERROR', 'phase': _state['phase'],
            'message': f"unhandled exception in thread {getattr(hookArgs.thread, 'name', '?')}:\n"
                       + ''.join(traceback.format_exception(
                           hookArgs.exc_type, hookArgs.exc_value, hookArgs.exc_traceback))})

    threading.excepthook = threadHook

    argv = ['imswitch', '--modules', ','.join(args['modules'])]
    if args.get('demo'):
        argv += ['--demo', args['demo']]
    elif args.get('setup'):
        argv += ['--setup', args['setup']]
    sys.argv = argv
    try:
        launcher.main()
        result['error'] = 'imswitch.__main__.main() returned without launching the window'
    except SystemExit as exit_:
        result['error'] = f'ImSwitch exited before the window was up (exit {exit_.code})'
    except BaseException:
        result['error'] = traceback.format_exc()
    result['errors'] = list(_errorLog.records)
    _write(args, result)
    return 1


def _finish(app, window, controllers, captured, args, result, started):
    """Everything after the window is up. Does not return."""
    from qtpy import QtCore
    from imswitch.imcommon import applaunch
    from imswitch.imcommon.model import generateAPI, modulesconfigtools, pythontools

    views = {moduleId: view for moduleId, view in captured.get('views', {}).items()
             if moduleId in controllers}
    os.makedirs(args['folder'], exist_ok=True)
    rig = Rig(app, window, controllers, views, args['folder'])
    watchdog = QtCore.QTimer()
    watchdog.timeout.connect(rig._watchDialogs)
    watchdog.start(100)

    if 'imcontrol' in controllers:
        # "Save the current widget state?" on close: nobody is there to answer.
        type(controllers['imcontrol'])._shouldSaveWidgetStateOnClose = lambda self: False

    window.show()
    _pump(app, 0.5)
    result['modules'] = list(controllers)
    result['missingModules'] = [m for m in modulesconfigtools.getEnabledModuleIds()
                                if m not in controllers]
    result['seconds']['boot'] = round(time.monotonic() - started, 2)
    _state['phase'] = 'script'

    status, error, stdout = 'succeeded', None, ''
    if result['missingModules']:
        status = 'boot-failed'
        error = 'module(s) failed to load: ' + ', '.join(result['missingModules'])
    elif args.get('script'):
        status, error, stdout = _runScript(app, rig, controllers, captured, args,
                                           generateAPI, pythontools)
    result['seconds']['script'] = round(
        time.monotonic() - started - result['seconds']['boot'], 2)

    if args.get('screenshot'):
        try:
            rig.screenshot('final')
        except Exception as problem:
            _errorLog.records.append({'logger': 'rig', 'level': 'ERROR', 'phase': 'script',
                                      'message': f'final screenshot failed: {problem!r}'})

    _state['phase'] = 'shutdown'
    closing = time.monotonic()
    try:
        window.close()
        _pump(app, 0.2)
        applaunch.shutdownModules(controllers.values())
        _pump(app, 0.2)
    except BaseException:
        _errorLog.records.append({'logger': 'rig', 'level': 'ERROR', 'phase': 'shutdown',
                                  'message': 'shutdown raised:\n' + traceback.format_exc()})
    watchdog.stop()
    result['seconds']['shutdown'] = round(time.monotonic() - closing, 2)

    unexpected = rig.errors()
    result['errors'] = unexpected
    result['expectedErrors'] = [r for r in _errorLog.records if rig._isExpected(r)]
    result['dialogs'] = rig.dialogs
    result['reported'] = rig._reported
    result['screenshots'] = rig._screenshots
    result['stdout'] = stdout
    undeclared = [d for d in rig.dialogs if not d['declared']]
    if status == 'succeeded' and unexpected and not args.get('allowErrors'):
        status = 'errors-logged'
        error = 'the application logged errors the script did not expect'
    if status == 'succeeded' and undeclared and not args.get('allowDialogs'):
        status = 'dialog'
        error = 'a modal dialog opened that the script did not declare: ' + '; '.join(
            f"{d['title']!r} {d['text']!r}" for d in undeclared)
    result['status'], result['error'] = status, error
    _write(args, result)
    sys.stdout.flush()
    sys.stderr.flush()
    # os._exit: worker threads of the application can keep a normal exit waiting,
    # and PyQt's teardown order after a shutdown is not ours to test here.
    os._exit(0 if status == 'succeeded' else 1)


def _runScript(app, rig, controllers, captured, args, generateAPI, pythontools):
    from imswitch.imscripting.model.ScriptExecutor import ScriptExecutor
    from imswitch.imscripting.model.actions import getActionsScope

    # The scope ImScrMainController._createScriptScope builds, plus ``rig``.
    scope = {
        'moduleCommChannel': captured.get('moduleCommChannel'),
        'mainWindow': generateAPI([captured['windowController']]),
        'controllers': pythontools.dictToROClass(controllers),
        'api': pythontools.dictToROClass(
            {key: controller.api for key, controller in controllers.items()
             if hasattr(controller, 'api')}),
    }
    scope.update(getActionsScope(scope.copy()))
    scope['rig'] = rig

    path = os.path.abspath(args['script'])
    with open(path, encoding='utf-8') as file:
        code = file.read()
    # A script that calls sys.exit() would end the script thread without a
    # word (a thread ignores SystemExit) and the run would wait for its timeout:
    # it is a failure of the script, said so.
    scope['_rigSource'], scope['_rigPath'] = code, path
    code = ('try:\n    exec(compile(_rigSource, _rigPath, "exec"), globals())\n'
            'except SystemExit as _exit:\n'
            '    raise RuntimeError("the script called sys.exit(%r)" % (_exit.code,)) from None\n')
    executor = ScriptExecutor(scope)
    started = time.monotonic()
    run = executor.execute(path, code)
    while run.status.value == 'running' and time.monotonic() - started < args['timeout']:
        app.processEvents()
        time.sleep(0.005)
    timedOut = run.status.value == 'running'
    if timedOut:
        executor.cancel()
        deadline = time.monotonic() + 10
        while run.status.value == 'running' and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    _pump(app, 0.3)  # queued cross-thread work (writer terminals, UI resets) lands
    status = 'timeout' if timedOut else run.status.value
    error = run.error
    if timedOut:
        error = f"the script did not finish within {args['timeout']:g} s\n{error or ''}"
    try:
        executor.shutdown(3000)
    except Exception:
        pass
    return status, error, run.stdout


_partial = {}


def _writePartial(reported):
    """Keep what the script reported so far on disk: a hang that ends the
    process (faulthandler) or a crash after it still hands the test the facts
    of the phases that finished."""
    args = _partial.get('args')
    if args is None:
        return
    data = dict(_partial['result'], status='interrupted', reported=reported,
                error='the run ended before it could write its result (hang or crash)')
    temporary = args['result'] + '.partial'
    try:
        with open(temporary, 'w', encoding='utf-8') as file:
            json.dump(data, file, indent=1, default=repr)
        os.replace(temporary, args['result'])
    except OSError:
        pass


def _write(args, result):
    result['seconds']['total'] = round(time.monotonic() - _t0, 2)
    with open(args['result'], 'w', encoding='utf-8') as file:
        json.dump(result, file, indent=1, default=repr)


_t0 = time.monotonic()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    with open(argv[0], encoding='utf-8') as file:
        args = json.load(file)
    if os.name == 'nt':
        # dirtools asks Windows for the Documents folder; HOME cannot move it.
        sys.exit('imswitch.testing: not supported on Windows -- a run cannot be kept '
                 'away from the real Documents\\ImSwitchConfig there.')
    # Before anything imports imswitch: the user folder is fixed at import.
    os.environ['HOME'] = args['home']
    os.environ['USERPROFILE'] = args['home']
    # A wedged run must still end, with the stacks of all threads to read.
    faulthandler.dump_traceback_later(args['timeout'] + 180, exit=True)
    if args['viewer'] == 'stub':
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        from imswitch.testing.viewer_stub import install_viewer_stubs
        install_viewer_stubs(matplotlib=False)
    code = _run(args)
    sys.stdout.flush()
    os._exit(code)


if __name__ == '__main__':
    main()
