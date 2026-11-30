"""Color theme for napari viewers hosted inside ImSwitch."""

from pathlib import Path

from napari.utils.theme import available_themes, get_theme, register_theme
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QGridLayout, QLabel, QVBoxLayout, QWidget

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.dirtools import DataFileDirs

_logger = initLogger('viewer_theme')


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


def _welcomeWidgets(window):
    """napari's welcome widget(s) of this window, whichever way this napari
    version holds them: ``QtViewer._welcome_widget`` is the widget itself in
    some releases and an overlay containing it in others."""
    found = []

    def consider(widget):
        if widget is None or widget in found:
            return
        if type(widget).__name__ == 'QtWelcomeWidget':
            found.append(widget)
            return
        finder = getattr(widget, 'findChildren', None)
        if callable(finder):
            for child in finder(QWidget):
                if type(child).__name__ == 'QtWelcomeWidget' and child not in found:
                    found.append(child)

    viewer = getattr(window, '_qt_viewer', None)
    consider(getattr(viewer, '_welcome_widget', None))
    if not found:
        consider(viewer)
        consider(getattr(window, '_qt_window', None))
    return found


def _hideLayoutWidgets(layout):
    """Hide every widget a layout holds, in nested layouts too."""
    if layout is None:
        return
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item.widget() is not None:
            item.widget().hide()
        elif item.layout() is not None:
            _hideLayoutWidgets(item.layout())


def styleViewerWelcome(window, setupSummary=None):
    """Put the ImSwitch mark on napari's drop target while its canvas is
    empty. Never raises: a napari whose welcome screen is built differently
    keeps its own, and the log says so."""
    try:
        welcomes = _welcomeWidgets(window)
        for welcome in welcomes:
            _styleWelcomeWidget(welcome, setupSummary)
        if not welcomes:
            _warnOnce(
                f'The ImSwitch mark on the empty viewer needs napari 0.7.1 or newer: this '
                f'napari ({_napariVersion()}) draws its welcome screen inside the canvas, '
                f'where it cannot be replaced. Update with: pip install -U "napari>=0.7.1,<0.8"')
    except Exception as error:
        _warnOnce(f'The empty-viewer mark could not be applied on napari '
                  f'{_napariVersion()}: {type(error).__name__}: {error}')


_warned = set()


def _warnOnce(message):
    """Every embedded viewer runs into the same thing: say it once."""
    if message not in _warned:
        _warned.add(message)
        _logger.warning(message)


def _napariVersion():
    try:
        import napari
        return napari.__version__
    except Exception:
        return 'unknown version'


def _styleWelcomeWidget(welcome, setupSummary):
    # Keep napari's overlay as the drop target; only what it shows changes.
    # Its own labels stay hidden: napari refreshes their text, not their
    # visibility, when the layer list becomes empty again.
    grid = welcome.layout()
    _hideLayoutWidgets(grid)
    logo = QLabel()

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
    if isinstance(grid, QGridLayout):
        grid.addWidget(panel, 0, 0)
    elif grid is not None:
        grid.addWidget(panel)
    else:
        QVBoxLayout(welcome).addWidget(panel)
    welcome.setStyleSheet(
        'QtWelcomeWidget { background-color: #0B1929; }'
        'QtWelcomeWidget[drag="true"] { background-color: #253F59; }'
    )
