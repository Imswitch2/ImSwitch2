"""Shared Midnight Porcelain symbols for microscope and image controls."""

from pathlib import Path

from qtpy.QtGui import QIcon

from imswitch.imcommon.model.dirtools import DataFileDirs


#: How a start-up message of each level is marked: symbol, word, colour. The
#: colours are the dark-theme "warn" and "bad" roles of ImSwitch's panels
#: (imcontrol's _expert_scan_parts.ROLE_COLORS): orange and red, legible on
#: the Midnight background (#0B1929). The symbol and the word carry the level
#: without the colour.
STARTUP_LEVEL_STYLE = {
    'error': ('\u2715', 'Error', '#F09595'),
    'warning': ('\u26a0', 'Warning', '#EF9F27'),
}


def instrumentIcon(name: str) -> QIcon:
    """Load a scalable symbol from the installed application assets."""
    path = Path(DataFileDirs.Root) / 'icons' / f'{name}.svg'
    return QIcon(str(path)) if path.is_file() else QIcon()
