# ruff: noqa: F821  (api, rig, waitUntil, ... are the script scope of a rig run)
"""The script ``test_every_shipped_setup.py`` runs inside the real application.

Not a test module and not importable: ``imswitch.testing.run`` executes it on
the script thread of a running ImSwitch, once per shipped mock setup. It works
from what the application reports about itself (device names, ranges, scan
settings), does every part in a *phase* of its own, and hands the facts of each
phase to the test with ``rig.report``. It decides nothing: every assertion is
in the test file, so a failure there names the setup and the expectation.

A phase that raises is recorded with its traceback and the next one still
runs; error log lines are attributed to the phase in which they appeared.
"""
import glob
import json
import os
import time
import traceback

import numpy as np

with open(os.path.join(rig.folder, 'every_setup_spec.json'), encoding='utf-8') as _file:
    SPEC = json.load(_file)

for _key in SPEC['missingOptionalPanels']:
    # Logged at start, before this line ran; the declaration covers the whole run.
    rig.expectError(rf'Panel {_key} could not be built')

main = rig.controllers['imcontrol']
view = rig.views['imcontrol']
master = main._ImConMainController__masterController
signals = api.imcontrol.signals()
PHASES = {}


def phase(name):
    """Run the decorated function as phase ``name`` and keep what it returns."""
    def register(function):
        before = len(rig.errors())
        started = time.monotonic()
        entry = {'ran': True, 'error': None, 'facts': {}}
        try:
            entry['facts'] = function() or {}
        except Exception:
            entry['error'] = traceback.format_exc()
        rig.settle(0.2)
        entry['errorsLogged'] = [f"{e['logger']}: {e['message']}" for e in rig.errors()[before:]]
        entry['seconds'] = round(time.monotonic() - started, 2)
        PHASES[name] = entry
        rig.report(phases=PHASES)      # after every phase: a later hang loses nothing
        return function
    return register


def has(name):
    return hasattr(api.imcontrol, name)


def stats(image):
    """Numbers that tell an image with structure from noise or darkness."""
    image = np.asarray(image, dtype=float)
    return {'shape': list(image.shape), 'min': float(image.min()), 'max': float(image.max()),
            'mean': float(image.mean()), 'std': float(image.std()),
            'p01': float(np.percentile(image, 1)), 'p50': float(np.percentile(image, 50)),
            'p999': float(np.percentile(image, 99.9))}


# ---------------------------------------------------------------------------
# 1. What was built: panels and their controllers
# ---------------------------------------------------------------------------

@phase('panels')
def _panels():
    def read():
        return {
            'widgets': sorted(view.widgets),
            'docks': sorted(view.docks),
            'controllers': sorted(main.controllers),
            'failedPanels': {k: str(v) for k, v in main.failedPanels.items()},
            'panelBuildErrors': dict(getattr(view, 'panelBuildErrors', {})),
            'widgetTypes': {k: type(w).__name__ for k, w in view.widgets.items()},
            'controllerTypes': {k: type(c).__name__ for k, c in main.controllers.items()},
        }
    return rig.onGui(read)


# ---------------------------------------------------------------------------
# 2. What the devices say about themselves
# ---------------------------------------------------------------------------

@phase('devices')
def _devices():
    from imswitch.imcontrol.model.devices import formatStartupReport, startupIssues

    def read():
        statuses = master.deviceSupervisor.getHardwareStatuses()
        issues = startupIssues(statuses)
        return {
            'statuses': [{
                'name': s.name, 'category': str(getattr(s.category, 'value', s.category)),
                'connection': str(getattr(s.connection, 'value', s.connection)),
                'mode': str(getattr(s.mode, 'value', s.mode)),
                'summary': s.summary, 'warning': s.warning,
            } for s in statuses],
            'startupIssues': [f'{i.name} ({i.category}): {i.state} - {i.summary}' for i in issues],
            'startupReport': formatStartupReport(issues) if issues else '',
            'startupFailures': {k: repr(v) for k, v in
                                dict(getattr(master, 'startupFailures', {}) or {}).items()},
        }
    facts = rig.onGui(read)
    facts['detectors'] = api.imcontrol.getDetectorNames() if has('getDetectorNames') else None
    facts['lasers'] = api.imcontrol.getLaserNames() if has('getLaserNames') else None
    facts['positioners'] = (api.imcontrol.getPositionerNames()
                            if has('getPositionerNames') else None)
    facts['rotators'] = api.imcontrol.getRotatorNames() if has('getRotatorNames') else None
    return facts


# ---------------------------------------------------------------------------
# 3. Stages, lasers, rotators, instruments: command, then read back
# ---------------------------------------------------------------------------

def lasersOff():
    if not has('getLaserNames'):
        return
    for laser in api.imcontrol.getLaserNames():
        api.imcontrol.setLaserActive(laser, False)


def lasersOn(names, fraction=1.0):
    """Switch ``names`` on at ``fraction`` of their range; returns the values."""
    values = {}
    for laser in names:
        info = api.imcontrol.getLaserInfo(laser)
        if not info.get('binary'):
            values[laser] = info['min'] + fraction * (info['max'] - info['min'])
            api.imcontrol.setLaserValue(laser, values[laser])
        api.imcontrol.setLaserActive(laser, True)
    return values


if has('getPositionerNames'):
    @phase('positioners')
    def _positioners():
        moves = []
        for name in api.imcontrol.getPositionerNames():
            for axis in api.imcontrol.getPositionerAxes(name):
                start = api.imcontrol.getPositionerPosition(name, axis)
                step = 1.5
                api.imcontrol.movePositioner(name, axis, step)
                reached = start + step
                waitUntil(lambda: abs(api.imcontrol.getPositionerPosition(name, axis)
                                      - reached) < 0.01, timeout=10)
                afterRelative = api.imcontrol.getPositionerPosition(name, axis)
                # The panel shows what the device says.
                api.imcontrol.setPositioner(name, axis, start + 0.5)
                waitUntil(lambda: abs(api.imcontrol.getPositionerPosition(name, axis)
                                      - (start + 0.5)) < 0.01, timeout=10)
                afterAbsolute = api.imcontrol.getPositionerPosition(name, axis)
                everything = api.imcontrol.getPositionerPositions()[name][axis]
                api.imcontrol.setPositioner(name, axis, start)
                waitUntil(lambda: abs(api.imcontrol.getPositionerPosition(name, axis)
                                      - start) < 0.01, timeout=10)
                moves.append({'positioner': name, 'axis': axis, 'start': start,
                              'afterRelative': afterRelative, 'afterAbsolute': afterAbsolute,
                              'inAllPositions': everything,
                              'back': api.imcontrol.getPositionerPosition(name, axis)})
        return {'moves': moves}


if has('getLaserNames'):
    @phase('lasers')
    def _lasers():
        lasers = []
        for name in api.imcontrol.getLaserNames():
            info = api.imcontrol.getLaserInfo(name)
            entry = {'laser': name, 'info': info,
                     'activeAtStart': bool(api.imcontrol.getLaserActive(name))}
            if not info.get('binary'):
                wanted = info['min'] + 0.4 * (info['max'] - info['min'])
                entry['wanted'] = wanted
                entry['accepted'] = api.imcontrol.setLaserValue(name, wanted)
                entry['value'] = api.imcontrol.getLaserValue(name)
            api.imcontrol.setLaserActive(name, True)
            entry['activeAfterOn'] = bool(api.imcontrol.getLaserActive(name))
            api.imcontrol.setLaserActive(name, False)
            entry['activeAfterOff'] = bool(api.imcontrol.getLaserActive(name))
            if not info.get('binary'):
                api.imcontrol.setLaserValue(name, info['min'])
                entry['valueAfterReset'] = api.imcontrol.getLaserValue(name)
            lasers.append(entry)
        return {'lasers': lasers}


if has('getRotatorNames') and SPEC['setup'].get('rotators'):
    @phase('rotators')
    def _rotators():
        rotators = []
        for name in api.imcontrol.getRotatorNames():
            start = api.imcontrol.getRotatorPosition(name)
            target = (start + 20.0) % 360.0
            api.imcontrol.setRotatorPosition(name, target)
            waitUntil(lambda: abs(api.imcontrol.getRotatorPosition(name) - target) < 0.5,
                      timeout=20)
            reached = api.imcontrol.getRotatorPosition(name)
            api.imcontrol.setRotatorPosition(name, start)
            waitUntil(lambda: abs(api.imcontrol.getRotatorPosition(name) - start) < 0.5,
                      timeout=20)
            rotators.append({'rotator': name, 'start': start, 'target': target,
                             'reached': reached, 'back': api.imcontrol.getRotatorPosition(name)})
        return {'rotators': rotators}


if has('getInstruments') and SPEC['setup'].get('instruments'):
    @phase('instruments')
    def _instruments():
        instruments = []
        for listed in api.imcontrol.getInstruments():
            name = listed['name']
            connected = api.imcontrol.connectInstrument(name)
            samples = api.imcontrol.readInstrument(name, n=3)
            after = api.imcontrol.disconnectInstrument(name)
            instruments.append({
                'instrument': name, 'before': listed['state'],
                'connected': json.loads(json.dumps(connected, default=repr)),
                'samples': json.loads(json.dumps(samples, default=repr)),
                'after': json.loads(json.dumps(after, default=repr)),
            })
        return {'instruments': instruments}


# ---------------------------------------------------------------------------
# 4. Cameras: a snap into memory, a snap to a file, a recording
# ---------------------------------------------------------------------------

def cameras():
    """The detectors that deliver frames on their own: they have a pixel size
    in their settings. Point detectors (APD, time tagger) do not."""
    return [name for name in api.imcontrol.getDetectorNames()
            if 'Camera pixel size' in api.imcontrol.getDetectorParameters(name)]


#: What a camera needs to run free, by the setting that says so.
FREE_RUNNING = {'Trigger source': 'Internal trigger', 'Operation Mode': 'Software'}


class freeRunning:
    """A camera that waits for a scan's pulses is put on its own clock."""

    def __init__(self, camera):
        self.camera = camera
        self.previous = {}

    def __enter__(self):
        parameters = api.imcontrol.getDetectorParameters(self.camera)
        for name, value in FREE_RUNNING.items():
            if name in parameters:
                self.previous[name] = api.imcontrol.getDetectorParameter(self.camera, name)
                api.imcontrol.setDetectorParameter(self.camera, name, value)
        return self

    def __exit__(self, *exc):
        for name, value in self.previous.items():
            api.imcontrol.setDetectorParameter(self.camera, name, value)


def snap(camera):
    api.imcontrol.setDetectorToRecord(camera)
    return np.asarray(api.imcontrol.snapImage(True)[camera])


def newFiles(folder, before):
    return sorted(set(glob.glob(os.path.join(folder, '*'))) - before)


def describeHdf5(path):
    """Datasets (shape, dtype, attribute names) and the root's attribute names."""
    import h5py
    found = {'datasets': {}, 'groups': {}}
    with h5py.File(path, 'r') as file:
        found['rootAttrs'] = sorted(file.attrs)

        def visit(name, node):
            if isinstance(node, h5py.Dataset):
                entry = {'shape': list(node.shape), 'dtype': str(node.dtype),
                         'attrs': sorted(node.attrs)}
                if node.ndim >= 2 and node.size and node.dtype.kind in 'uif':
                    entry['stats'] = stats(node[()])
                for key in ('element_size_um', 'axes', 'detector_pixel_size_um'):
                    if key in node.attrs:
                        entry[key] = json.loads(json.dumps(
                            np.asarray(node.attrs[key]).tolist(), default=repr))
                found['datasets'][name] = entry
            else:
                found['groups'][name] = sorted(node.attrs)
        file.visititems(visit)
    return found


if cameras():
    @phase('snap')
    def _snap():
        facts = {'cameras': {}}
        for camera in cameras():
            sample = (SPEC['setup']['detectors'][camera].get('managerProperties') or {}
                      ).get('mockSample') or {}
            excitation = sample.get('excitation') if isinstance(sample, dict) else None
            excitation = list(excitation or [])
            entry = {'excitation': excitation, 'hasSample': bool(sample),
                     'modality': sample.get('modality') if isinstance(sample, dict) else None}
            with freeRunning(camera):
                lasersOff()
                rig.settle(0.3)
                dark = snap(camera)
                entry['dark'] = stats(dark)
                entry['dtype'] = str(dark.dtype)
                entry['parameters'] = {
                    key: api.imcontrol.getDetectorParameter(camera, key)
                    for key in ('image_width', 'image_height')
                    if key in api.imcontrol.getDetectorParameters(camera)}
                if excitation and has('getLaserNames'):
                    entry['laserValues'] = lasersOn(excitation)
                    rig.settle(0.5)
                    entry['lit'] = stats(snap(camera))
                    entry['second'] = stats(snap(camera))
                    lasersOff()
                    rig.settle(0.3)
                    entry['darkAgain'] = stats(snap(camera))
            facts['cameras'][camera] = entry
        return facts

    @phase('snapToFile')
    def _snapToFile():
        camera = cameras()[0]
        folder = api.imcontrol.getRecFolder()
        before = set(glob.glob(os.path.join(folder, '*')))
        api.imcontrol.setDetectorToRecord(camera)
        api.imcontrol.setSnapModeSave('HDF5')
        with freeRunning(camera):
            api.imcontrol.snapImage()
            waitUntil(lambda: newFiles(folder, before), timeout=20)
            rig.settle(0.5)
        files = newFiles(folder, before)
        return {'camera': camera, 'files': [os.path.basename(f) for f in files],
                'content': {os.path.basename(f): describeHdf5(f)
                            for f in files if f.endswith(('.hdf5', '.h5'))}}

    @phase('record')
    def _record():
        camera = cameras()[0]
        frames = 5
        folder = api.imcontrol.getRecFolder()
        before = set(glob.glob(os.path.join(folder, '*')))
        api.imcontrol.setDetectorToRecord(camera)
        api.imcontrol.setRecFileFormat('HDF5')
        api.imcontrol.setRecModeSpecFrames(frames)
        api.imcontrol.setRecFilename('every_setup_frames')
        try:
            with freeRunning(camera):
                callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording,
                                     timeout=60)
        finally:
            api.imcontrol.setRecFilename(None)
        files = newFiles(folder, before)
        return {'camera': camera, 'frames': frames, 'recordingAfter': api.imcontrol.isRecording(),
                'files': [os.path.basename(f) for f in files],
                'content': {os.path.basename(f): describeHdf5(f)
                            for f in files if f.endswith(('.hdf5', '.h5'))}}


# ---------------------------------------------------------------------------
# 5. The scan: run it as the panel opens, then record one
# ---------------------------------------------------------------------------

def scanDetector():
    """The detector a recorded scan is asked of: a point detector where the
    setup has one (the scan samples it), else the camera the scan triggers."""
    names = api.imcontrol.getDetectorNames()
    points = [name for name in names if name not in cameras()]
    return (points or names)[0]


SCAN_TYPE = (SPEC['setup'].get('scan') or {}).get('scanWidgetType')

# An Expert scan starts empty by design (the user builds it from a template),
# so there is nothing to run before somebody does: see the test file.
if ('Scan' in SPEC['setup'].get('availableWidgets', []) and has('runScan')
        and SCAN_TYPE != 'Expert'):
    @phase('scan')
    def _scan():
        lasersOff()
        started = time.monotonic()
        runScanAndWait(timeout=60)
        return {'seconds': round(time.monotonic() - started, 2)}

    # A camera without a trigger line is not gated by the scan, and the
    # application refuses to record it as one (rightly): nothing to record.
    _detector = SPEC['setup']['detectors'][scanDetector()]
    _gated = scanDetector() not in cameras() or _detector.get('digitalLine') is not None

    # Known and reported, not yet fixed: on the MoNaLISA demo a recorded scan
    # with the panel's default profile takes minutes and several GB, and the
    # virtual camera hands the recording hundreds of frames beyond the 324
    # planned ("delivered N frame(s) beyond the 324 planned"). The scan alone
    # runs (phase "scan"); recording it is left to the reconstruction story
    # in test_acquire_then_process_monalisa.py, which chooses a small scan.
    _heavy = SPEC['name'] == 'simple_monalisa_mock_scan_setup.json'

    if has('setRecModeScanOnce') and _gated and not _heavy:
        @phase('scanRecording')
        def _scanRecording():
            folder = api.imcontrol.getRecFolder()
            before = set(glob.glob(os.path.join(folder, '*')))
            detector = scanDetector()
            api.imcontrol.setDetectorToRecord(detector)
            api.imcontrol.setRecFileFormat('HDF5')
            api.imcontrol.setRecModeScanOnce()
            api.imcontrol.setRecFilename('every_setup_scan')
            errorsBefore = len(rig.errors())
            started = time.monotonic()
            try:
                api.imcontrol.startRecording()
                # recordingEnded does not come when the start is refused; the
                # refusal is an error log line, and waiting for the signal
                # alone would wait out its whole timeout.
                while True:
                    done = [f for f in newFiles(folder, before) if not f.endswith('.tmp')]
                    if done and not api.imcontrol.isRecording():
                        break
                    refused = rig.errors()[errorsBefore:]
                    if refused:
                        raise RuntimeError('the scan recording did not run: '
                                           + refused[0]['message'])
                    if time.monotonic() - started > 200:
                        raise TimeoutError('the scan recording did not end within 200 s')
                    sleep(0.05)
            finally:
                api.imcontrol.setRecFilename(None)
                api.imcontrol.setDetectorToRecord(-1)
            rig.settle(0.5)
            files = newFiles(folder, before)
            return {'seconds': round(time.monotonic() - started, 2), 'detector': detector,
                    'recordingAfter': api.imcontrol.isRecording(),
                    'files': [os.path.basename(f) for f in files],
                    'content': {os.path.basename(f): describeHdf5(f)
                                for f in files if f.endswith(('.hdf5', '.h5'))}}
