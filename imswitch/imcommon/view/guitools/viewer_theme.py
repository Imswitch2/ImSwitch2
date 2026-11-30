"""Color theme for napari viewers hosted inside ImSwitch."""

from pathlib import Path

from napari.utils.theme import available_themes, get_theme, register_theme
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QLabel, QVBoxLayout, QWidget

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


def styleViewerWelcome(window, setupSummary=None):
    """Style napari's native drop target while its canvas is empty."""
    viewer = getattr(window, '_qt_viewer', None)
    welcome = getattr(viewer, '_welcome_widget', None)
    if welcome is None:
        return
    logo = welcome.findChild(QLabel, 'logo_silhouette')
    if logo is None:
        return
    # Keep napari's overlay as the drop target. Its shortcut and tip labels
    # are refreshed internally whenever the layer list becomes empty.
    grid = welcome.layout()
    for index in range(grid.count()):
        widget = grid.itemAt(index).widget()
        if widget is not None:
            widget.hide()

    panel = QWidget()
    panel.setStyleSheet("background: transparent;")
    panel.setAttribute(Qt.WA_TransparentForMouseEvents)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(16, 8, 16, 8)
    layout.setSpacing(6)
    layout.addStretch()
    artwork = (Path(DataFileDirs.Root) / 'icons' / 'imswitch.svg').as_posix()
    logo.setFixedSize(88, 88)
    logo.setAccessibleName('ImSwitch²')
    logo.setStyleSheet(f'image: url("{artwork}"); background: transparent;')
    layout.addWidget(logo, alignment=Qt.AlignHCenter)
    logo.show()
    title = QLabel('ImSwitch²')
    title.setStyleSheet('color: #EEECE5; font-size: 24px; font-weight: 600;')
    layout.addWidget(title, alignment=Qt.AlignHCenter)

    filename, details = setupSummary or ('No active setup', '')
    for text, color in ((filename, '#EEECE5'), (details, '#B8CBD8')):
        if text:
            label = QLabel()
            label.setTextFormat(Qt.PlainText)
            label.setText(text)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignCenter)
            label.setStyleSheet(f'background: transparent; color: {color}; font-size: 15px;')
            layout.addWidget(label)
    layout.addStretch()
    grid.addWidget(panel, 0, 0)
    welcome.setStyleSheet(
        'QtWelcomeWidget { background-color: #0B1929; }'
        'QtWelcomeWidget[drag="true"] { background-color: #253F59; }'
    )
