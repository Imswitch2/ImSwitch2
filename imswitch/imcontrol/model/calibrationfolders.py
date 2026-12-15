"""Calibration folders of panels that used to keep their own folder.

Calibrations live under ``<ImSwitchConfig>/calibrations/<kind>/`` (see
``docs/user-folder.rst``). Four panels wrote theirs elsewhere up to 0.3.0;
their folder is taken over the first time the panel asks for it, so a rig
keeps its calibrations without anyone moving a file by hand.
"""

import filecmp
import os
import shutil
from pathlib import Path

from imswitch.imcommon.model import dirtools, initLogger

_logger = initLogger('calibration folders')


def adoptLegacyFolder(legacy, current) -> list:
    """Moves the entries of ``legacy`` into ``current`` and returns the names
    it moved. Nothing is ever overwritten or lost:

    * an entry ``current`` does not have is moved;
    * a file that is identical in both is removed from ``legacy`` (a shipped
      default that ImSwitch has already put at the new place);
    * a file that differs stays in ``legacy`` and a warning names it;
    * a ``__pycache__`` is dropped, it is rebuilt on import.

    ``legacy`` is removed once empty. Failures are logged, never raised: this
    runs while a panel is being built. """
    legacy, current = Path(legacy), Path(current)
    moved = []
    try:
        entries = sorted(legacy.iterdir())
    except OSError:  # no legacy folder: the usual case
        return moved
    try:
        current.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        _logger.warning(f'Calibrations stay in "{legacy}": cannot create "{current}" ({error})')
        return moved
    for entry in entries:
        target = current / entry.name
        try:
            if entry.name == '__pycache__':
                shutil.rmtree(entry)
            elif not target.exists():
                shutil.move(str(entry), str(target))
                moved.append(entry.name)
            elif entry.is_file() and target.is_file() and filecmp.cmp(entry, target, shallow=False):
                entry.unlink()
            else:
                _logger.warning(
                    f'"{entry}" was not moved to "{current}": a different "{entry.name}" is '
                    f'already there. The panel uses the one in "{current}".')
        except OSError as error:
            _logger.warning(f'Could not move "{entry}" to "{current}": {error}')
    if moved:
        _logger.info(f'Moved {len(moved)} calibration file(s) from "{legacy}" to "{current}"')
    try:
        legacy.rmdir()  # only succeeds when empty
    except OSError:
        pass
    return moved


def _folder(kind, *legacyParts) -> str:
    root = Path(dirtools.UserFileDirs.Root)
    current = root / 'calibrations' / kind
    adoptLegacyFolder(root.joinpath(*legacyParts), current)
    os.makedirs(current, exist_ok=True)
    return str(current)


def rotationScanCalibrationsFolder() -> str:
    """Polarization calibrations of the Rotation Scan panel
    (``imcontrol_rotscan`` up to 0.3.0)."""
    return _folder('rotation_scan', 'imcontrol_rotscan')


def etstedTransformsFolder() -> str:
    """Coordinate transforms of the EtSTED panel: the transform functions
    (``poly3.py``) and the coefficient files a calibration writes
    (``imcontrol_etsted/transform_pipelines`` up to 0.3.0)."""
    return _folder('etsted', 'imcontrol_etsted', 'transform_pipelines')


def etMonalisaTransformsFolder() -> str:
    """Coordinate transforms of the EtMONALISA panel
    (``imcontrol_etmonalisa/transform_pipelines`` up to 0.3.0)."""
    return _folder('etmonalisa', 'imcontrol_etmonalisa', 'transform_pipelines')


def etSnoutyTransformsFolder() -> str:
    """Coordinate transforms of the EtSNOUTY panel
    (``imcontrol_etsnouty/transform_pipelines`` up to 0.3.0). A working
    directory chosen with ``IMSWITCH_ETSNOUTY_ROOT`` is somebody's explicit
    choice and keeps its own ``transform_pipelines``."""
    from .EtSnoutyPaths import ETSNOUTY_ROOT_ENV, getEtSnoutyPath
    if os.environ.get(ETSNOUTY_ROOT_ENV):
        folder = getEtSnoutyPath('transform_pipelines')
        os.makedirs(folder, exist_ok=True)
        return folder
    return _folder('etsnouty', 'imcontrol_etsnouty', 'transform_pipelines')
