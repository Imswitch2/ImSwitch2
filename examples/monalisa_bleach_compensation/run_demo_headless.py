"""Run a Script Runner script in the MoNaLISA demo, headless, with a cropped camera.

    python run_demo_headless.py SCRIPT [--setup SETUP] [--roi 256] [--timeout S] [--home DIR]

Builds ImControl offscreen the way imswitch.imscripting._test.tutorial_runner
does (the same script scope: api, getLogger, show, sleep, ...) on the demo
setup (default: the shipped simple_monalisa_mock_scan_setup.json, the setup
`python -m imswitch.demo monalisa` starts), crops the camera to a centred
ROI x ROI region and runs SCRIPT. Prints the script's output and a JSON
summary; exit code 0 only when the script succeeded.

The crop is for speed: the mock camera renders a full 2048 x 2048 frame
slower than the scan triggers frames, so a full-frame scan takes about two
minutes and the next scan can start before the last frames of the previous
one arrived. At 256 x 256 a 324-frame scan takes about 4 s, with the same
virtual sample, optics and photophysics.

Needs a checkout whose demo has the rsEGFP2 virtual sample and
DetectorResult.openRecording() (branch feat/virtual-sample-improvements at
the time of writing): run it with that checkout first on PYTHONPATH.
HOME is set to a scratch directory (--home, or a new temporary one), so the
user's own ImSwitchConfig is never read or written; recordings land in
HOME/ImSwitchConfig/recordings.
"""
import argparse
import faulthandler
import json
import os
import sys
import tempfile
import time
from pathlib import Path


class _MainWindowStub:
    def __init__(self):
        self.currentModule = None

    def setCurrentModule(self, moduleId):
        self.currentModule = moduleId


def run(setup, script, timeout, roi):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from imswitch.test_no_hardware_ui_smoke import _install_gui_dependency_stubs

    _install_gui_dependency_stubs(matplotlib=False)

    from imswitch import imcontrol
    from imswitch.imcommon import prepareApp
    from imswitch.imcommon.controller import ModuleCommunicationChannel
    from imswitch.imcommon.model import pythontools
    from imswitch.imcontrol.controller.ImConMainController import ImConMainController
    from imswitch.imcontrol.model import Options
    from imswitch.imcontrol.model.setupfolder import shippedSetupPath
    from imswitch.imcontrol.view import ViewSetupInfo
    from imswitch.imscripting.model.ScriptExecutor import ScriptExecutor

    # Modal boxes nobody can answer offscreen.
    ImConMainController._shouldSaveWidgetStateOnClose = lambda self: False
    ImConMainController._showWidgetStateRestoreWarnings = lambda self, *a, **k: None

    setupPath = Path(setup)
    if not setupPath.exists():
        setupPath = Path(shippedSetupPath(setup))
    scriptPath = Path(script).resolve()
    app = prepareApp()
    moduleCommChannel = ModuleCommunicationChannel()
    moduleCommChannel.register(imcontrol)
    setupInfo = ViewSetupInfo.from_json(setupPath.read_text(encoding='utf-8'), infer_missing=True)
    view, controller = imcontrol.getMainViewAndController(
        moduleCommChannel, overrideSetupInfo=setupInfo,
        overrideOptions=Options(setupFileName=setupPath.name))
    app.processEvents()

    if roi:
        camera = controller.api.getDetectorNames()[0]
        width, height = (int(v) for v in controller.controllers['Settings']._master
                         .detectorsManager[camera].fullShape)
        controller.api.setDetectorROI(camera, ((width - roi) // 2, (height - roi) // 2),
                                      (roi, roi))
        app.processEvents()

    scope = {
        'moduleCommChannel': moduleCommChannel,
        'mainWindow': _MainWindowStub(),
        'controllers': pythontools.dictToROClass({'imcontrol': controller}),
        'api': pythontools.dictToROClass({'imcontrol': controller.api}),
    }
    executor = ScriptExecutor(scope)
    started = time.monotonic()
    result = executor.execute(str(scriptPath), scriptPath.read_text(encoding='utf-8'))
    while result.status.value == 'running' and time.monotonic() - started < timeout:
        app.processEvents()
        time.sleep(0.01)
    timedOut = result.status.value == 'running'
    if timedOut:
        executor.cancel()
        deadline = time.monotonic() + 10
        while result.status.value == 'running' and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.01)
    summary = {'status': 'timeout' if timedOut else result.status.value,
               'seconds': round(time.monotonic() - started, 2), 'error': result.error,
               'home': os.environ['HOME']}
    try:
        executor.shutdown(3000)
        view.close()
        app.processEvents()
    except Exception as error:  # a teardown hiccup must not hide the result
        summary['teardownError'] = repr(error)
    return summary, result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('script')
    parser.add_argument('--setup', default='simple_monalisa_mock_scan_setup.json')
    parser.add_argument('--roi', type=int, default=256, help='0 = the full frame')
    parser.add_argument('--timeout', type=float, default=3600.0)
    parser.add_argument('--home', help='scratch HOME (default: a new temporary one)')
    args = parser.parse_args()
    # Before anything imports imswitch: its user-files path is fixed at import.
    os.environ['HOME'] = args.home or tempfile.mkdtemp(prefix='imswitch-demo-')
    faulthandler.dump_traceback_later(args.timeout + 120, exit=True)
    summary, stdout = run(args.setup, args.script, args.timeout, args.roi)
    print('----- script output -----')
    print(stdout)
    print(json.dumps(summary))
    sys.stdout.flush()
    os._exit(0 if summary['status'] == 'succeeded' else 1)  # worker threads must not hold the exit


if __name__ == '__main__':
    main()
