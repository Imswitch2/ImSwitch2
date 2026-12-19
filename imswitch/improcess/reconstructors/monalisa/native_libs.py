"""The MoNaLISA reconstruction DLLs, an optional download.

The classic ("Legacy DLL") MoNaLISA reconstruction calls ``GPU_acc_recon.dll``
with the CUDA 9 runtime and OpenCV 3.4 beside it: five Windows DLLs, 68 MB,
which used to ship in every ImSwitch2 wheel. They are now fetched on demand.
Everything else in MoNaLISA, the default reconstruction and its
``dll_python`` port included, is Python and needs none of them.

Where they are looked for, first complete folder wins:

1. ``IMSWITCH_MONALISA_DLL_DIR``;
2. ``ImSwitchConfig/libs/monalisa`` in the user folder (where ``fetch`` and
   ``install`` put them);
3. the packaged ``imswitch/_data/libs`` (a Windows bundle that carries them,
   or an older install).

They are the files ImSwitch has always used, byte for byte: those of the
upstream ImSwitch repository (GPL-3.0) at commit ``94dddff1`` (2021-06-30),
``imswitch/_data/libs``. ``fetch`` downloads them from there, file by file,
and refuses any whose SHA-256 differs. Nothing is ever downloaded without
being asked::

    imswitch-monalisa-dlls status
    imswitch-monalisa-dlls fetch                   # from upstream ImSwitch
    imswitch-monalisa-dlls install --from <folder or .zip>   # offline rigs
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

#: The upstream copy: ImSwitch/ImSwitch at the commit that last changed them.
UPSTREAM_COMMIT = '94dddff10c5a68a5e0492b506650bfc2b0aa4ed2'
UPSTREAM_URL = ('https://raw.githubusercontent.com/ImSwitch/ImSwitch/'
                f'{UPSTREAM_COMMIT}/imswitch/_data/libs/{{name}}')

#: name -> (SHA-256, bytes). Load order is the CUDA runtime, then the DLL.
FILES: Dict[str, tuple] = {
    'cudart64_90.dll': ('5422e3e68fa1899cc3c7c398c2591859e90cc05f3fb09057a8faea84d14fd875', 373760),
    'opencv_core340.dll': ('6cceb89ec70d4469d04fba925b03830f6346d9c1de0ac3c6fdb505a9bc8e8d73', 22033408),
    'opencv_imgproc340.dll': ('e2ee60c5b2c30f01148d0d4cee5468fd945746c2b62fbed8d86e2ab895161143', 42527232),
    'opencv_imgcodecs340.dll': ('3d9a62d5b72c230f6dc560fdc4bd2b4aa72b21cb11c8f2dee04ac554e939415f', 2920448),
    'GPU_acc_recon.dll': ('44f0add0d78593147fa41595171672fedb924e870da6ee320122784147035b93', 46080),
}
ENV_VAR = 'IMSWITCH_MONALISA_DLL_DIR'
COMMAND = 'imswitch-monalisa-dlls'


class MissingNativeLibs(RuntimeError):
    """The DLLs are not where ImSwitch looks; the message says what to do."""


def user_dir() -> Path:
    from imswitch.imcommon.model import dirtools
    return Path(dirtools.UserFileDirs.Root) / 'libs' / 'monalisa'


def packaged_dir() -> Path:
    from imswitch.imcommon.model import dirtools
    return Path(dirtools.DataFileDirs.Libs)


def candidate_dirs() -> List[Path]:
    dirs = []
    if os.environ.get(ENV_VAR):
        dirs.append(Path(os.environ[ENV_VAR]))
    dirs += [user_dir(), packaged_dir()]
    return dirs


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def complete(folder: Path) -> bool:
    """Whether ``folder`` holds all five files (by name and size)."""
    return all((folder / name).is_file() and (folder / name).stat().st_size == size
               for name, (_sha, size) in FILES.items())


def find() -> Optional[Path]:
    """The first folder that holds all five DLLs, or None."""
    for folder in candidate_dirs():
        if complete(folder):
            return folder
    return None


def how_to_get() -> str:
    return (f'The classic MoNaLISA reconstruction needs five optional Windows DLLs '
            f'(68 MB) that are not installed. Run "{COMMAND} fetch" (downloads them from '
            f'the ImSwitch repository and checks them), or "{COMMAND} install --from '
            f'<folder or zip>" on a computer without internet; they go to {user_dir()}. '
            f'Or set {ENV_VAR} to a folder that holds them.')


def availability() -> str:
    """One line for the GUI: where the DLLs are, or how to get them."""
    if os.name != 'nt':
        return 'The Legacy DLL reconstruction runs on Windows only.'
    folder = find()
    if folder is None:
        return f'Needs the optional MoNaLISA DLLs: run "{COMMAND} fetch".'
    return f'MoNaLISA DLLs: {folder}'


def load():
    """Load the CUDA runtime and ``GPU_acc_recon.dll``; returns the latter.
    Windows only."""
    if os.name != 'nt':
        raise RuntimeError('This module does unfortunately currently not support non-Windows'
                           ' operating systems.')
    folder = find()
    if folder is None:
        raise MissingNativeLibs(how_to_get())
    import ctypes
    # Since Python 3.8 PATH no longer finds a DLL's dependencies; the folder
    # must be added for the OpenCV DLLs GPU_acc_recon needs.
    add = getattr(os, 'add_dll_directory', None)
    if add is not None:
        add(str(folder))
    ctypes.cdll.LoadLibrary(str(folder / 'cudart64_90.dll'))
    return ctypes.cdll.LoadLibrary(str(folder / 'GPU_acc_recon.dll'))


# -- getting them ------------------------------------------------------------

def _place(sources: Dict[str, Callable[[Path], None]], target: Path) -> Path:
    """Write each file through ``sources[name](path)`` into a temporary folder
    beside ``target``, check every SHA-256, then move them into ``target``.
    Nothing reaches ``target`` unless all five are right."""
    target.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.monalisa-dlls-', dir=target.parent))
    try:
        for name, (sha, size) in FILES.items():
            path = staging / name
            sources[name](path)
            if not path.is_file():
                raise MissingNativeLibs(f'{name} was not found in the source.')
            got = _sha256(path)
            if got != sha or path.stat().st_size != size:
                raise MissingNativeLibs(
                    f'{name} is not the expected file (SHA-256 {got}, expected {sha}); '
                    'nothing was installed.')
        for name in FILES:
            os.replace(staging / name, target / name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def fetch(target: Optional[Path] = None, url: str = UPSTREAM_URL,
          opener: Optional[Callable] = None) -> Path:
    """Download the five DLLs (``url`` has a ``{name}`` field) into
    ``target`` (the user folder by default)."""
    import urllib.request
    open_url = opener or urllib.request.urlopen

    def download(name):
        def write(path):
            with open_url(url.format(name=name), timeout=120) as response, \
                    open(path, 'wb') as out:
                shutil.copyfileobj(response, out, 1 << 20)
        return write

    return _place({name: download(name) for name in FILES}, Path(target or user_dir()))


def install(source: Path, target: Optional[Path] = None) -> Path:
    """Copy the five DLLs from a folder, or from a zip (only those five
    members, by their base name; nothing else is extracted)."""
    source = Path(source)
    if source.is_dir():
        sources = {name: (lambda path, name=name: shutil.copyfile(source / name, path))
                   for name in FILES if (source / name).is_file()}
    elif zipfile.is_zipfile(source):
        archive = zipfile.ZipFile(source)
        members = {Path(info.filename).name: info for info in archive.infolist()
                   if not info.is_dir() and Path(info.filename).name in FILES}

        def extract(path, name):
            with archive.open(members[name]) as member, open(path, 'wb') as out:
                shutil.copyfileobj(member, out, 1 << 20)
        sources = {name: (lambda path, name=name: extract(path, name)) for name in members}
    else:
        raise MissingNativeLibs(f'{source} is neither a folder nor a zip file.')
    missing = sorted(set(FILES) - set(sources))
    if missing:
        raise MissingNativeLibs(f'{source} lacks {", ".join(missing)}; nothing was installed.')
    return _place(sources, Path(target or user_dir()))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND, description='The optional DLLs of the classic MoNaLISA reconstruction.')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='say where the DLLs are')
    getter = sub.add_parser('fetch', help='download them from the ImSwitch repository')
    getter.add_argument('--to', type=Path, default=None, help='folder (default: user folder)')
    getter.add_argument('--url', default=UPSTREAM_URL,
                        help='URL with a {name} field (default: upstream ImSwitch, pinned)')
    local = sub.add_parser('install', help='copy them from a folder or a zip')
    local.add_argument('--from', dest='source', type=Path, required=True)
    local.add_argument('--to', type=Path, default=None, help='folder (default: user folder)')
    args = parser.parse_args(argv)
    try:
        if args.command == 'status':
            folder = find()
            print(f'Found in {folder}' if folder else how_to_get())
            for path in candidate_dirs():
                print(f'  {"complete" if complete(path) else "missing  "}  {path}')
            return 0 if folder else 1
        if args.command == 'fetch':
            print(f'Installed in {fetch(args.to, args.url)}')
        else:
            print(f'Installed in {install(args.source, args.to)}')
        return 0
    except (MissingNativeLibs, OSError) as error:
        print(f'{COMMAND}: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
