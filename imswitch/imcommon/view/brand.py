"""Shared Midnight Porcelain symbols for microscope and image controls."""

from pathlib import Path

from qtpy.QtGui import QIcon

from imswitch.imcommon.model.dirtools import DataFileDirs


def instrumentIcon(name: str) -> QIcon:
    """Load a scalable symbol from the installed application assets."""
    path = Path(DataFileDirs.Root) / 'icons' / f'{name}.svg'
    return QIcon(str(path)) if path.is_file() else QIcon()
