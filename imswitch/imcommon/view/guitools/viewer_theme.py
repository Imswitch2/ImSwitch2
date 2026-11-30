"""Color theme for napari viewers hosted inside ImSwitch."""

from pathlib import Path

from napari.utils.theme import available_themes, get_theme, register_theme
from qtpy.QtWidgets import QLabel

from imswitch.imcommon.model.dirtools import DataFileDirs


def midnightViewerTheme() -> str:
    """Register the instrument palette once per process and return its napari ID."""
    name = 'imswitch-midnight'
    if name not in available_themes():
        palette = get_theme('dark').model_dump()
        palette.update(
            id=name, label='ImSwitch² Midnight Porcelain', background='#0B1929',
            foreground='#11263B', primary='#253F59', secondary='#496680',
            highlight='#375B79', current='#375B79', text='#EEECE5', icon='#EEECE5',
            warning='#E8B8BF', error='#E596A9',
        )
        register_theme(name, palette, 'imswitch2')
    return name


def styleViewerWelcome(window):
    """Style napari's native drop target while its canvas is empty."""
    viewer = getattr(window, '_qt_viewer', None)
    welcome = getattr(viewer, '_welcome_widget', None)
    if welcome is None:
        return
    logo = welcome.findChild(QLabel, 'logo_silhouette')
    if logo is None:
        return
    artwork = (Path(DataFileDirs.Root) / 'icons' / 'imswitch.svg').as_posix()
    logo.setFixedSize(88, 88)
    logo.setAccessibleName('ImSwitch²')
    logo.setStyleSheet(f'image: url("{artwork}"); background: transparent;')
    caption = getattr(welcome, '_version_label', None)
    if isinstance(caption, QLabel):
        caption.setToolTip(caption.text())
        caption.setText('ImSwitch²')
        caption.setStyleSheet('color: #EEECE5; font-size: 24px; font-weight: 600;')
    welcome.setStyleSheet(
        'QtWelcomeWidget { background-color: #0B1929; }'
        'QtWelcomeWidget[drag="true"] { background-color: #253F59; }'
    )
