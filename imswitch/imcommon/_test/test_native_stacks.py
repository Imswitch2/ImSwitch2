"""Native stacks for a GUI stall (imcommon.model.native_stacks), and the
watchdog that starts their capture. The capture itself needs 64-bit Windows;
what turns it into text, the minidump reader and the watchdog's limits are
checked here on synthetic captures."""
import json
import os
import struct
import subprocess
import sys
import time

from qtpy import QtTest

from imswitch.imcommon.model import gui_diagnostics as gd
from imswitch.imcommon.model import native_stacks as ns

NI, NTDLL, KB, PY = 0x7FF8_1000_0000, 0x7FF9_0000_0000, 0x7FF9_2000_0000, 0x7FF7_0000_0000


def _frame(module, base, symbol, offset):
    return {'address': base + 0x1000 + offset, 'base': base, 'module': module,
            'symbol': symbol, 'offset': offset}


def _capture():
    """The rig's 10:34 stall as a capture would show it, if the loader lock
    were the cause: the GUI thread waits for a new thread that waits for the
    loader lock, which a thread inside nicaiu.dll holds."""
    return {
        'pid': 4242, 'time': '2026-12-08T10:34:39.000', 'stalledS': 2.1,
        'loaderLock': {'ownerTid': 5784, 'lockCount': -6, 'recursion': 1},
        'threadNames': {'100': 'MainThread (GUI)', '5784': 'Thread-12'},
        'errors': [],
        'threads': [
            {'tid': 100, 'name': '', 'frames': [
                _frame('ntdll.dll', NTDLL, 'NtWaitForSingleObject', 0x14),
                _frame('KERNELBASE.dll', KB, 'WaitForSingleObjectEx', 0x9e),
                _frame('python310.dll', PY, 'PyThread_acquire_lock_timed', 0x55),
                _frame('python310.dll', PY, 'PyEval_EvalFrameDefault', 0x10)]},
            {'tid': 7001, 'name': '', 'frames': [
                _frame('ntdll.dll', NTDLL, 'NtWaitForAlertByThreadId', 0x14),
                _frame('ntdll.dll', NTDLL, 'RtlEnterCriticalSection', 0x2c),
                _frame('ntdll.dll', NTDLL, 'LdrpInitializeThread', 0x80)]},
            {'tid': 5784, 'name': '', 'frames': [
                _frame('ntdll.dll', NTDLL, 'NtDeviceIoControlFile', 0x14),
                _frame('KERNELBASE.dll', KB, 'DeviceIoControl', 0x6b),
                _frame('nicaiu.dll', NI, 'DAQmxWaitUntilTaskDone', 0x2a1),
                _frame('python310.dll', PY, 'PyEval_EvalFrameDefault', 0x10)]},
        ],
    }


def test_the_report_names_each_threads_dlls_and_who_holds_the_loader_lock():
    text = ns.formatReport(_capture())
    assert 'Loader lock: HELD by thread 5784 Thread-12' in text
    assert 'Thread 5784 "Thread-12"  [HOLDS THE LOADER LOCK]' in text
    assert ('DLLs: ntdll.dll <- KERNELBASE.dll <- nicaiu.dll <- python310.dll' in text)
    assert 'nicaiu.dll!DAQmxWaitUntilTaskDone+0x2a1' in text
    assert 'Thread 7001  [in the loader]' in text
    assert 'Threads in the loader or a critical section: 7001' in text
    assert 'Thread 100 "MainThread (GUI)"' in text


def _minidump(path):
    """An AMD64 minidump with one module list, two threads (one named) and
    their stacks, laid out as MiniDumpWriteDump does."""
    modules = [(NTDLL, 0x200000, 'C:\\Windows\\System32\\ntdll.dll'),
               (NI, 0x900000, 'C:\\Windows\\System32\\nicaiu.dll'),
               (PY, 0x600000, 'C:\\envs\\python310.dll')]
    blob = bytearray(32)                    # header, filled in at the end
    directory = []

    def put(data):
        rva = len(blob)
        blob.extend(data)
        return rva

    def string(text):
        raw = text.encode('utf-16-le')
        return put(struct.pack('<I', len(raw)) + raw + b'\0\0')

    names = [string(name) for _b, _s, name in modules]
    moduleList = struct.pack('<I', len(modules))
    for (base, size, _name), nameRva in zip(modules, names):
        moduleList += struct.pack('<QIIII', base, size, 0, 0, nameRva) + bytes(52 + 32)
    directory.append((ns._MODULE_LIST, len(moduleList), put(moduleList)))

    threads = []
    for tid, rip, stack in ((100, NTDLL + 0x10, [PY + 0x500, 0x1234, NTDLL + 0x40, PY + 0x800]),
                            (5784, NTDLL + 0x20, [NI + 0x2000, NI + 0x2100, PY + 0x300])):
        stackStart = 0x0000_00AA_0000_0000 + tid * 0x10000
        stackRva = put(b''.join(struct.pack('<Q', value) for value in stack))
        context = bytearray(1232)
        struct.pack_into('<Q', context, ns._RIP, rip)
        struct.pack_into('<Q', context, ns._RSP, stackStart)
        threads.append((tid, stackStart, 8 * len(stack), stackRva, put(bytes(context))))
    threadList = struct.pack('<I', len(threads))
    for tid, stackStart, stackSize, stackRva, contextRva in threads:
        threadList += struct.pack('<IIIIQ', tid, 0, 0, 0, 0)
        threadList += struct.pack('<QII', stackStart, stackSize, stackRva)
        threadList += struct.pack('<II', 1232, contextRva)
    directory.append((ns._THREAD_LIST, len(threadList), put(threadList)))

    threadNames = struct.pack('<I', 1) + struct.pack('<IQ', 5784, string('NidaqWaiter'))
    directory.append((ns._THREAD_NAMES, len(threadNames), put(threadNames)))

    directoryRva = put(b''.join(struct.pack('<III', *entry) for entry in directory))
    struct.pack_into('<IIIIIIQ', blob, 0, ns._MDMP, 0xA793, len(directory),
                     directoryRva, 0, 0, 0)
    path.write_bytes(bytes(blob))
    return path


def test_a_minidump_alone_gives_each_thread_the_dlls_on_its_stack(tmp_path):
    capture = ns.readMinidump(str(_minidump(tmp_path / 'stall.dmp')))
    assert sorted(capture['modules']) == ['nicaiu.dll', 'ntdll.dll', 'python310.dll']
    chains = {t['tid']: ns.moduleChain(t['frames']) for t in capture['threads']}
    assert chains[100] == ['ntdll.dll', 'python310.dll', 'ntdll.dll', 'python310.dll']
    assert chains[5784] == ['ntdll.dll', 'nicaiu.dll', 'python310.dll']
    text = ns.report([str(tmp_path / 'stall.dmp')])
    assert 'Thread 5784 "NidaqWaiter"' in text and 'heuristic' in text
    assert 'Loader lock: not determined.' in text


def test_the_report_tool_runs_on_its_own_from_a_capture_file(tmp_path):
    path = tmp_path / 'native.json'
    path.write_text(json.dumps(_capture()))
    result = subprocess.run([sys.executable, '-I', gd._NATIVE_STACKS_SCRIPT, 'report', str(path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert 'HOLDS THE LOADER LOCK' in result.stdout


def test_a_capture_off_windows_writes_what_it_could_and_never_raises(tmp_path):
    names = tmp_path / 'names.json'
    names.write_text(json.dumps({'1': 'MainThread (GUI)'}))
    path = ns.capture(os.getpid(), str(tmp_path / 'native'), str(names), 2.5)
    capture = json.loads(open(path).read())
    if not ns.captureSupported():
        assert capture['errors'] == ['native capture needs 64-bit Windows']
    assert capture['threadNames'] == {'1': 'MainThread (GUI)'}
    assert os.path.exists(path[:-5] + '.txt')


def _watchdog(tmp_path, launched, **kwargs):
    watchdog = gd.GuiStallWatchdog(0.3, str(tmp_path / gd.STALL_LOG_NAME),
                                   launcher=launched.append, **kwargs)
    watchdog.nativeSupported = True          # as on 64-bit Windows
    return watchdog


def test_a_long_stall_starts_one_native_capture_in_a_separate_process(qtbot, tmp_path):
    launched = []
    watchdog = _watchdog(tmp_path, launched, nativeAfterS=0.5).start()
    try:
        QtTest.QTest.qWait(100)
        time.sleep(1.2)                       # the GUI thread is stuck
        QtTest.QTest.qWait(400)
        time.sleep(1.2)                       # again, within the rate limit
        QtTest.QTest.qWait(400)
    finally:
        watchdog.stop()
    assert len(launched) == 1
    command = launched[0]
    assert command[:4] == [sys.executable, '-I', gd._NATIVE_STACKS_SCRIPT, 'capture']
    assert command[4] == str(os.getpid())
    assert command[5] == str(tmp_path / gd.NATIVE_FOLDER_NAME)
    names = json.loads(open(command[6]).read())
    assert 'MainThread (GUI)' in names.values()


def test_the_native_capture_is_capped_and_can_be_turned_off(tmp_path):
    launched = []
    watchdog = _watchdog(tmp_path, launched, nativeAfterS=0.5)
    watchdog.nativeMinIntervalS = 0
    watchdog.nativeMaxCount = 2
    for _ in range(4):
        watchdog._captureNative(3.0)
    assert len(launched) == 2                          # count cap
    watchdog.nativeMaxCount = 10
    watchdog.nativeMaxBytes = 1                        # the folder already holds more
    assert watchdog._captureNative(3.0) is None and len(launched) == 2
    watchdog.stop()

    assert gd.nativeAfterFromEnvironment({}) == gd.NATIVE_AFTER_S
    assert gd.nativeAfterFromEnvironment({gd.ENV_NATIVE_SECONDS: '0'}) is None
    assert gd.nativeAfterFromEnvironment({gd.ENV_NATIVE_SECONDS: '3.5'}) == 3.5
    off = gd.GuiStallWatchdog(0.3, str(tmp_path / 'x.log'), launcher=launched.append)
    if sys.platform != 'win32':
        assert off._captureNative(3.0) is None         # nothing to capture with
    off.stop()


def test_no_native_capture_is_spent_on_start_up(qtbot, tmp_path):
    launched = []
    watchdog = gd.startGuiStallWatchdog(0.3, str(tmp_path))
    try:
        watchdog.nativeSupported = True
        watchdog._launch = launched.append
        assert watchdog._captureNative(7.6) is None and launched == []
        gd.armNativeCaptureOnceRunning()
        assert watchdog._captureNative(7.6) is None     # the loop has not run yet
        QtTest.QTest.qWait(50)
        assert watchdog._captureNative(5.6) is not None and len(launched) == 1
    finally:
        watchdog.stop()


def test_a_failing_launch_is_logged_not_raised(tmp_path):
    def fail(_command):
        raise OSError('no such interpreter')
    watchdog = gd.GuiStallWatchdog(0.3, str(tmp_path / 'x.log'), launcher=fail,
                                   nativeAfterS=0.5)
    watchdog.nativeSupported = True
    assert watchdog._captureNative(3.0) is None
    watchdog.stop()
