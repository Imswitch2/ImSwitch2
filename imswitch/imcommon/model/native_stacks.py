"""Native (C-level) stacks of every thread of a process, for a GUI stall.

The GUI stall dumps (gui_diagnostics) show Python frames only. On the rig
the GUI thread sat for 4-6 s in calls that are not Python at all -- the start
of a thread, an NI-DAQmx stop, an OpenGL draw -- with every other Python
thread idle, and nothing said which DLL each thread was in, or who held the
loader lock. This module captures exactly that, from *another* process, so a
capture works whatever this one is stuck on:

``capture``  (Windows, run by :class:`~.gui_diagnostics.GuiStallWatchdog` as
    ``python -I native_stacks.py capture <pid> <folder> <names.json>``):
    writes ``<stamp>.json`` -- each thread's native frames as
    ``module!nearest-export+offset`` (each thread is suspended only for the
    instant it takes to read its registers, then walked while it runs on),
    the owner of the loader lock, the thread names ImSwitch knows -- then
    ``<stamp>.txt``, the same as text, and ``<stamp>.dmp``, a small minidump
    (stacks and module list, a few MB) for WinDbg.

``report <file.json|file.dmp> ...``  (any platform): prints the text report.
    For a minidump without its JSON it lists, per thread, the DLLs whose
    addresses are on its stack -- a heuristic (stale return addresses show up
    too), but enough to see who is in nicaiu.dll, in ntdll's loader or in a
    driver.

Only the standard library is used, and nothing is imported from ImSwitch, so
the capture starts fast and in isolation (``-I``). Every Windows call is
guarded: on other platforms, or when a call fails, the capture writes what it
has and says what failed; it never raises into the caller.
"""
import ctypes
import datetime
import json
import os
import struct
import sys
import time

#: Thread frames whose nearest exports point at the loader or a critical
#: section: such a thread is waiting in, or holding, the loader.
_LOADER_HINTS = ('Ldr', 'RtlEnterCriticalSection', 'RtlpWaitOnCriticalSection',
                 'RtlpEnterCriticalSectionContended', 'LdrpAcquireLoaderLock',
                 'LdrpInitializeThread', 'LdrShutdownThread', 'LdrpLoadDll',
                 'LdrLoadDll')

MAX_FRAMES = 64


# --------------------------------------------------------------------------- #
# The text report (pure Python, any platform)                                 #
# --------------------------------------------------------------------------- #

def moduleChain(frames):
    """The DLLs of ``frames`` (innermost first), consecutive repeats merged."""
    chain = []
    for frame in frames:
        module = frame.get('module') or '?'
        if not chain or chain[-1] != module:
            chain.append(module)
    return chain


def _frameText(frame):
    module = frame.get('module') or '?'
    symbol = frame.get('symbol')
    if symbol:
        return f'{module}!{symbol}+0x{int(frame.get("offset", 0)):x}'
    return f'{module}+0x{int(frame.get("address", 0)) - int(frame.get("base", 0)):x}'


def _inLoader(frames):
    return any(any(hint in (frame.get('symbol') or '') for hint in _LOADER_HINTS)
               for frame in frames)


def formatReport(capture):
    """Text of one capture (the JSON ``capture`` writes, or what
    :func:`readMinidump` returns)."""
    lines = []
    when = capture.get('time', '?')
    lines.append(f'Native stacks of process {capture.get("pid", "?")} at {when}'
                 + (f' (GUI stalled {capture["stalledS"]:.1f} s)'
                    if capture.get('stalledS') is not None else ''))
    if capture.get('heuristic'):
        lines.append('From a minidump without its capture: the DLLs whose '
                     'addresses are on each stack, innermost first -- a '
                     'heuristic (stale return addresses appear too).')
    lock = capture.get('loaderLock')
    names = {int(k): v for k, v in (capture.get('threadNames') or {}).items()}
    threads = capture.get('threads') or []
    if lock is None:
        lines.append('Loader lock: not determined.')
    elif lock.get('ownerTid'):
        owner = int(lock['ownerTid'])
        lines.append(f'Loader lock: HELD by thread {owner} '
                     f'{names.get(owner, "")!s} (recursion {lock.get("recursion", "?")}, '
                     f'lock count {lock.get("lockCount", "?")}).'.replace('  ', ' '))
    else:
        lines.append('Loader lock: free.')
    inLoader = [t['tid'] for t in threads if _inLoader(t.get('frames') or [])]
    if inLoader:
        lines.append('Threads in the loader or a critical section: '
                     + ', '.join(str(tid) for tid in inLoader))
    for error in capture.get('errors') or []:
        lines.append(f'(capture: {error})')
    lines.append('')
    ownerTid = int((lock or {}).get('ownerTid') or 0)
    for thread in threads:
        tid = int(thread.get('tid', 0))
        name = thread.get('name') or names.get(tid) or ''
        marks = []
        if tid == ownerTid:
            marks.append('HOLDS THE LOADER LOCK')
        if tid in inLoader:
            marks.append('in the loader')
        if thread.get('error'):
            marks.append(thread['error'])
        header = f'Thread {tid}' + (f' "{name}"' if name else '')
        if marks:
            header += '  [' + '; '.join(marks) + ']'
        lines.append(header)
        frames = thread.get('frames') or []
        lines.append('  DLLs: ' + (' <- '.join(moduleChain(frames)) or '(none)'))
        if not capture.get('heuristic'):
            for frame in frames:
                lines.append('    ' + _frameText(frame))
        lines.append('')
    return '\n'.join(lines)


# --------------------------------------------------------------------------- #
# Minidump reading (pure Python, any platform)                                #
# --------------------------------------------------------------------------- #

_MDMP = 0x504D444D
_THREAD_LIST, _MODULE_LIST, _MEMORY_LIST, _MEMORY64_LIST, _THREAD_NAMES = 3, 4, 5, 9, 24
_RIP, _RSP = 0xF8, 0x98       # in an AMD64 CONTEXT


def _string(data, rva):
    length, = struct.unpack_from('<I', data, rva)
    return data[rva + 4: rva + 4 + length].decode('utf-16-le', 'replace')


def readMinidump(path, *, maxModulesPerThread=MAX_FRAMES):
    """Threads, modules and, per thread, the DLLs on its stack, from an
    AMD64 minidump. Returns a capture for :func:`formatReport`."""
    with open(path, 'rb') as handle:
        data = handle.read()
    signature, _version, count, directory = struct.unpack_from('<IIII', data, 0)
    if signature != _MDMP:
        raise ValueError(f'{path} is not a minidump')
    streams = {}
    for index in range(count):
        kind, size, rva = struct.unpack_from('<III', data, directory + 12 * index)
        streams.setdefault(kind, (size, rva))

    modules = []
    if _MODULE_LIST in streams:
        _size, rva = streams[_MODULE_LIST]
        number, = struct.unpack_from('<I', data, rva)
        for index in range(number):
            offset = rva + 4 + 108 * index
            base, size = struct.unpack_from('<QI', data, offset)
            nameRva, = struct.unpack_from('<I', data, offset + 20)
            modules.append((base, base + size, os.path.basename(
                _string(data, nameRva).replace('\\', '/'))))
    modules.sort()

    def moduleOf(address):
        for start, end, name in modules:
            if start <= address < end:
                return name, start
        return None, None

    names = {}
    if _THREAD_NAMES in streams:
        _size, rva = streams[_THREAD_NAMES]
        number, = struct.unpack_from('<I', data, rva)
        for index in range(number):
            tid, nameRva = struct.unpack_from('<IQ', data, rva + 4 + 12 * index)
            names[tid] = _string(data, nameRva)

    threads = []
    if _THREAD_LIST in streams:
        _size, rva = streams[_THREAD_LIST]
        number, = struct.unpack_from('<I', data, rva)
        for index in range(number):
            offset = rva + 4 + 48 * index
            tid, = struct.unpack_from('<I', data, offset)
            stackStart, stackSize, stackRva = struct.unpack_from('<QII', data, offset + 24)
            contextSize, contextRva = struct.unpack_from('<II', data, offset + 40)
            frames = []
            if contextSize > _RIP + 8:
                rip, = struct.unpack_from('<Q', data, contextRva + _RIP)
                rsp, = struct.unpack_from('<Q', data, contextRva + _RSP)
                addresses = [rip]
                first = max(0, rsp - stackStart) if stackStart <= rsp else 0
                first -= first % 8
                for position in range(first, stackSize - 7, 8):
                    addresses.append(struct.unpack_from('<Q', data, stackRva + position)[0])
                for address in addresses:
                    module, base = moduleOf(address)
                    if module is not None:
                        frames.append({'address': address, 'base': base, 'module': module})
                    if len(moduleChain(frames)) >= maxModulesPerThread:
                        break
            threads.append({'tid': tid, 'name': names.get(tid, ''), 'frames': frames})
    return {'pid': None, 'time': datetime.datetime.fromtimestamp(
        os.path.getmtime(path)).isoformat(timespec='seconds'),
        'heuristic': True, 'loaderLock': None, 'threads': threads,
        'modules': [name for _s, _e, name in modules]}


def report(paths):
    """The text report of each capture (``.json``) or minidump (``.dmp``)."""
    texts = []
    for path in paths:
        if path.lower().endswith('.dmp'):
            capture = readMinidump(path)
        else:
            with open(path, encoding='utf-8') as handle:
                capture = json.load(handle)
        texts.append(f'===== {os.path.basename(path)} =====\n' + formatReport(capture))
    return '\n'.join(texts)


# --------------------------------------------------------------------------- #
# The capture (Windows x64, in a helper process)                              #
# --------------------------------------------------------------------------- #

def captureSupported():
    return sys.platform == 'win32' and struct.calcsize('P') == 8


def _windowsApi():
    from ctypes import wintypes as w

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    dbghelp = ctypes.WinDLL('dbghelp', use_last_error=True)
    ntdll = ctypes.WinDLL('ntdll')

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('th32ThreadID', w.DWORD),
                    ('th32OwnerProcessID', w.DWORD), ('tpBasePri', w.LONG),
                    ('tpDeltaPri', w.LONG), ('dwFlags', w.DWORD)]

    class ADDRESS64(ctypes.Structure):
        _fields_ = [('Offset', ctypes.c_uint64), ('Segment', w.WORD), ('Mode', w.DWORD)]

    class STACKFRAME64(ctypes.Structure):
        _fields_ = [('AddrPC', ADDRESS64), ('AddrReturn', ADDRESS64),
                    ('AddrFrame', ADDRESS64), ('AddrStack', ADDRESS64),
                    ('AddrBStore', ADDRESS64), ('FuncTableEntry', ctypes.c_void_p),
                    ('Params', ctypes.c_uint64 * 4), ('Far', w.BOOL), ('Virtual', w.BOOL),
                    ('Reserved', ctypes.c_uint64 * 3),
                    ('KdHelp', ctypes.c_uint64 * 64)]   # larger than any KDHELP64

    class SYMBOL_INFO(ctypes.Structure):
        _fields_ = [('SizeOfStruct', w.ULONG), ('TypeIndex', w.ULONG),
                    ('Reserved', ctypes.c_uint64 * 2), ('Index', w.ULONG), ('Size', w.ULONG),
                    ('ModBase', ctypes.c_uint64), ('Flags', w.ULONG),
                    ('Value', ctypes.c_uint64), ('Address', ctypes.c_uint64),
                    ('Register', w.ULONG), ('Scope', w.ULONG), ('Tag', w.ULONG),
                    ('NameLen', w.ULONG), ('MaxNameLen', w.ULONG),
                    ('Name', ctypes.c_char * 512)]

    class MODULEINFO(ctypes.Structure):
        _fields_ = [('lpBaseOfDll', ctypes.c_void_p), ('SizeOfImage', w.DWORD),
                    ('EntryPoint', ctypes.c_void_p)]

    class PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [('ExitStatus', ctypes.c_void_p), ('PebBaseAddress', ctypes.c_void_p),
                    ('AffinityMask', ctypes.c_void_p), ('BasePriority', ctypes.c_void_p),
                    ('UniqueProcessId', ctypes.c_void_p),
                    ('InheritedFromUniqueProcessId', ctypes.c_void_p)]

    def sig(fn, restype, *argtypes):
        fn.restype, fn.argtypes = restype, list(argtypes)
        return fn

    H, P = w.HANDLE, ctypes.c_void_p
    api = {
        'OpenProcess': sig(kernel32.OpenProcess, H, w.DWORD, w.BOOL, w.DWORD),
        'OpenThread': sig(kernel32.OpenThread, H, w.DWORD, w.BOOL, w.DWORD),
        'CloseHandle': sig(kernel32.CloseHandle, w.BOOL, H),
        'SuspendThread': sig(kernel32.SuspendThread, w.DWORD, H),
        'ResumeThread': sig(kernel32.ResumeThread, w.DWORD, H),
        'GetThreadContext': sig(kernel32.GetThreadContext, w.BOOL, H, P),
        'CreateToolhelp32Snapshot': sig(kernel32.CreateToolhelp32Snapshot, H, w.DWORD, w.DWORD),
        'Thread32First': sig(kernel32.Thread32First, w.BOOL, H, ctypes.POINTER(THREADENTRY32)),
        'Thread32Next': sig(kernel32.Thread32Next, w.BOOL, H, ctypes.POINTER(THREADENTRY32)),
        'ReadProcessMemory': sig(kernel32.ReadProcessMemory, w.BOOL, H, P, P,
                                 ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)),
        'EnumProcessModulesEx': sig(kernel32.K32EnumProcessModulesEx, w.BOOL, H,
                                    ctypes.POINTER(P), w.DWORD, ctypes.POINTER(w.DWORD), w.DWORD),
        'GetModuleInformation': sig(kernel32.K32GetModuleInformation, w.BOOL, H, P,
                                    ctypes.POINTER(MODULEINFO), w.DWORD),
        'GetModuleBaseNameW': sig(kernel32.K32GetModuleBaseNameW, w.DWORD, H, P,
                                  w.LPWSTR, w.DWORD),
        'SymSetOptions': sig(dbghelp.SymSetOptions, w.DWORD, w.DWORD),
        'SymInitializeW': sig(dbghelp.SymInitializeW, w.BOOL, H, w.LPCWSTR, w.BOOL),
        'SymCleanup': sig(dbghelp.SymCleanup, w.BOOL, H),
        'SymFromAddr': sig(dbghelp.SymFromAddr, w.BOOL, H, ctypes.c_uint64,
                           ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(SYMBOL_INFO)),
        'StackWalk64': sig(dbghelp.StackWalk64, w.BOOL, w.DWORD, H, H,
                           ctypes.POINTER(STACKFRAME64), P, P, P, P, P),
        'MiniDumpWriteDump': sig(dbghelp.MiniDumpWriteDump, w.BOOL, H, w.DWORD, H,
                                 w.DWORD, P, P, P),
        'NtQueryInformationProcess': sig(ntdll.NtQueryInformationProcess, w.LONG, H,
                                         ctypes.c_int, P, w.ULONG, ctypes.POINTER(w.ULONG)),
        'FunctionTableAccess': ctypes.cast(dbghelp.SymFunctionTableAccess64, P),
        'GetModuleBase': ctypes.cast(dbghelp.SymGetModuleBase64, P),
        'kernel32': kernel32,
        'types': (THREADENTRY32, ADDRESS64, STACKFRAME64, SYMBOL_INFO, MODULEINFO,
                  PROCESS_BASIC_INFORMATION),
    }
    try:
        api['GetThreadDescription'] = sig(kernel32.GetThreadDescription, ctypes.c_long, H,
                                          ctypes.POINTER(w.LPWSTR))
        api['LocalFree'] = sig(kernel32.LocalFree, P, P)
    except AttributeError:       # before Windows 10 1607
        pass
    return api


_PROCESS_ACCESS = 0x0400 | 0x0010 | 0x0040   # QUERY_INFORMATION | VM_READ | DUP_HANDLE
_THREAD_ACCESS = 0x0002 | 0x0008 | 0x0040 | 0x0800   # SUSPEND_RESUME | GET_CONTEXT
                                                    # | QUERY_INFORMATION | QUERY_LIMITED
_CONTEXT_FULL_AMD64 = 0x10000B
_CONTEXT_SIZE = 1232
_MACHINE_AMD64 = 0x8664
_ADDR_MODE_FLAT = 3
#: MiniDumpNormal | WithUnloadedModules | WithThreadInfo: stacks, modules,
#: thread times -- a few MB, no heap.
_MINIDUMP_TYPE = 0x0000 | 0x0020 | 0x1000


def _modules(api, process):
    P = ctypes.c_void_p
    handles = (P * 2048)()
    needed = ctypes.c_ulong()
    if not api['EnumProcessModulesEx'](process, handles, ctypes.sizeof(handles),
                                       ctypes.byref(needed), 3):
        raise OSError(ctypes.get_last_error(), 'EnumProcessModulesEx failed')
    MODULEINFO = api['types'][4]
    modules = []
    for handle in handles[:min(2048, needed.value // ctypes.sizeof(P))]:
        info = MODULEINFO()
        if not api['GetModuleInformation'](process, handle, ctypes.byref(info),
                                           ctypes.sizeof(info)):
            continue
        name = ctypes.create_unicode_buffer(260)
        api['GetModuleBaseNameW'](process, handle, name, 260)
        base = info.lpBaseOfDll or 0
        modules.append((base, base + info.SizeOfImage, name.value))
    modules.sort()
    return modules


def _threadIds(api, pid):
    THREADENTRY32 = api['types'][0]
    snapshot = api['CreateToolhelp32Snapshot'](0x4, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), 'CreateToolhelp32Snapshot failed')
    tids = []
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        more = api['Thread32First'](snapshot, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                tids.append(entry.th32ThreadID)
            more = api['Thread32Next'](snapshot, ctypes.byref(entry))
    finally:
        api['CloseHandle'](snapshot)
    return tids


def _loaderLock(api, process):
    """Owner of the PEB's loader lock (an RTL_CRITICAL_SECTION): x64 PEB
    +0x110 is its address; the section's OwningThread is at +0x10."""
    PBI = api['types'][5]
    info = PBI()
    status = api['NtQueryInformationProcess'](process, 0, ctypes.byref(info),
                                              ctypes.sizeof(info), None)
    if status != 0 or not info.PebBaseAddress:
        raise OSError(status, 'NtQueryInformationProcess failed')

    def read(address, size):
        buffer = ctypes.create_string_buffer(size)
        done = ctypes.c_size_t()
        if not api['ReadProcessMemory'](process, ctypes.c_void_p(address), buffer, size,
                                        ctypes.byref(done)) or done.value != size:
            raise OSError(ctypes.get_last_error(), f'cannot read 0x{address:x}')
        return buffer.raw
    lockAddress, = struct.unpack('<Q', read(info.PebBaseAddress + 0x110, 8))
    _debug, lockCount, recursion, owner = struct.unpack('<QiiQ', read(lockAddress, 24))
    return {'address': lockAddress, 'ownerTid': owner, 'lockCount': lockCount,
            'recursion': recursion}


def _walk(api, process, thread, modules):
    """Native frames of one thread: suspended only to read its registers."""
    _THREADENTRY32, ADDRESS64, STACKFRAME64, SYMBOL_INFO, _MI, _PBI = api['types']
    raw = ctypes.create_string_buffer(_CONTEXT_SIZE + 16)
    aligned = (ctypes.addressof(raw) + 15) & ~15
    struct.pack_into('<I', (ctypes.c_char * _CONTEXT_SIZE).from_address(aligned), 0x30,
                     _CONTEXT_FULL_AMD64)
    if api['SuspendThread'](thread) == 0xFFFFFFFF:
        raise OSError(ctypes.get_last_error(), 'SuspendThread failed')
    try:
        got = api['GetThreadContext'](thread, ctypes.c_void_p(aligned))
    finally:
        api['ResumeThread'](thread)
    if not got:
        raise OSError(ctypes.get_last_error(), 'GetThreadContext failed')
    context = (ctypes.c_char * _CONTEXT_SIZE).from_address(aligned)
    rip, = struct.unpack_from('<Q', context, _RIP)
    rsp, = struct.unpack_from('<Q', context, _RSP)
    rbp, = struct.unpack_from('<Q', context, 0xA0)
    frame = STACKFRAME64()
    for field, value in (('AddrPC', rip), ('AddrFrame', rbp), ('AddrStack', rsp)):
        address = getattr(frame, field)
        address.Offset, address.Mode = value, _ADDR_MODE_FLAT
    frames = []
    symbol = SYMBOL_INFO()
    displacement = ctypes.c_uint64()
    while len(frames) < MAX_FRAMES:
        if not api['StackWalk64'](_MACHINE_AMD64, process, thread, ctypes.byref(frame),
                                  ctypes.c_void_p(aligned), None, api['FunctionTableAccess'],
                                  api['GetModuleBase'], None):
            break
        pc = frame.AddrPC.Offset
        if not pc:
            break
        entry = {'address': pc}
        for start, end, name in modules:
            if start <= pc < end:
                entry.update(module=name, base=start)
                break
        symbol.SizeOfStruct = 88
        symbol.MaxNameLen = 511
        if api['SymFromAddr'](process, pc, ctypes.byref(displacement), ctypes.byref(symbol)):
            entry.update(symbol=symbol.Name.decode('ascii', 'replace'),
                         offset=displacement.value)
        frames.append(entry)
    return frames


def _threadDescription(api, thread):
    getter = api.get('GetThreadDescription')
    if getter is None:
        return ''
    text = ctypes.c_wchar_p()
    if getter(thread, ctypes.byref(text)) < 0:
        return ''
    try:
        return text.value or ''
    finally:
        api['LocalFree'](text)


def capture(pid, folder, namesPath=None, stalledS=None):
    """Capture process ``pid`` into ``folder``; returns the JSON's path.
    Never raises: what fails is recorded in the capture's ``errors``."""
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    base = os.path.join(folder, f'native-{stamp}-{pid}')
    result = {'pid': pid, 'time': datetime.datetime.now().isoformat(timespec='milliseconds'),
              'stalledS': stalledS, 'threads': [], 'errors': [], 'loaderLock': None,
              'threadNames': {}}
    if namesPath:
        try:
            with open(namesPath, encoding='utf-8') as handle:
                result['threadNames'] = json.load(handle)
        except (OSError, ValueError) as error:
            result['errors'].append(f'thread names: {error}')
    if not captureSupported():
        result['errors'].append('native capture needs 64-bit Windows')
    else:
        _captureWindows(pid, base, result)
    try:
        with open(base + '.json', 'w', encoding='utf-8') as handle:
            json.dump(result, handle, indent=1)
        with open(base + '.txt', 'w', encoding='utf-8') as handle:
            handle.write(formatReport(result))
    except OSError:
        return None
    return base + '.json'


def _captureWindows(pid, base, result):
    started = time.monotonic()
    try:
        api = _windowsApi()
    except Exception as error:
        result['errors'].append(f'Windows API: {error!r}')
        return
    process = api['OpenProcess'](_PROCESS_ACCESS, False, pid)
    if not process:
        result['errors'].append(f'OpenProcess: error {ctypes.get_last_error()}')
        return
    try:
        try:
            result['loaderLock'] = _loaderLock(api, process)
        except Exception as error:
            result['errors'].append(f'loader lock: {error!r}')
        try:
            modules = _modules(api, process)
            result['modules'] = [name for _s, _e, name in modules]
        except Exception as error:
            modules = []
            result['errors'].append(f'modules: {error!r}')
        symbols = False
        try:
            # undecorated names, deferred loads, no prompts, no symbol server:
            # export names only, and nothing that can wait on the network.
            api['SymSetOptions'](0x2 | 0x4 | 0x200 | 0x80000)
            symbols = bool(api['SymInitializeW'](process, os.environ.get('TEMP', '.'), True))
        except Exception as error:
            result['errors'].append(f'symbols: {error!r}')
        try:
            tids = _threadIds(api, pid)
        except Exception as error:
            tids = []
            result['errors'].append(f'threads: {error!r}')
        for tid in tids:
            entry = {'tid': tid, 'name': result['threadNames'].get(str(tid), '')}
            thread = api['OpenThread'](_THREAD_ACCESS, False, tid)
            if not thread:
                entry['error'] = f'OpenThread: error {ctypes.get_last_error()}'
                result['threads'].append(entry)
                continue
            try:
                entry['name'] = entry['name'] or _threadDescription(api, thread)
                entry['frames'] = _walk(api, process, thread, modules) if symbols else []
            except Exception as error:
                entry['error'] = repr(error)
            finally:
                api['CloseHandle'](thread)
            result['threads'].append(entry)
        if symbols:
            api['SymCleanup'](process)
        try:
            with open(base + '.dmp', 'wb') as handle:
                msvcrt = __import__('msvcrt')
                if not api['MiniDumpWriteDump'](process, pid, msvcrt.get_osfhandle(handle.fileno()),
                                                _MINIDUMP_TYPE, None, None, None):
                    result['errors'].append(f'MiniDumpWriteDump: error {ctypes.get_last_error()}')
        except Exception as error:
            result['errors'].append(f'minidump: {error!r}')
    finally:
        api['CloseHandle'](process)
        result['captureS'] = round(time.monotonic() - started, 3)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['capture'] and len(argv) >= 3:
        stalled = float(argv[4]) if len(argv) > 4 else None
        path = capture(int(argv[1]), argv[2], argv[3] if len(argv) > 3 else None, stalled)
        return 0 if path else 1
    if argv[:1] == ['report'] and len(argv) >= 2:
        print(report(argv[1:]))
        return 0
    print('usage: native_stacks.py capture <pid> <folder> [<names.json> [<stalled s>]]\n'
          '       native_stacks.py report <capture.json | dump.dmp> ...')
    return 2


if __name__ == '__main__':
    sys.exit(main())
