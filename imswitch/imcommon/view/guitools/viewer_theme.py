"""Color theme for napari viewers hosted inside ImSwitch."""

from pathlib import Path

from napari.utils.theme import available_themes, get_theme, register_theme
from html import escape

from qtpy.QtCore import QEvent, Qt
from qtpy.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.dirtools import DataFileDirs
from imswitch.imcommon.view.brand import STARTUP_LEVEL_STYLE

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
    # Not transparent for the mouse as a whole: the start-up section takes a
    # click and shows tooltips. Everything else is, and a click anywhere else
    # reaches napari's overlay as before.
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(16, 8, 16, 8)
    layout.setSpacing(6)
    layout.addStretch()
    artwork = (Path(DataFileDirs.Root) / 'icons' / 'imswitch.svg').as_posix()
    logo.setFixedSize(88, 88)
    logo.setAccessibleName('ImSwitch²')
    logo.setStyleSheet(f'image: url("{artwork}"); background: transparent;')
    logo.setAttribute(Qt.WA_TransparentForMouseEvents)
    layout.addWidget(logo, alignment=Qt.AlignHCenter)
    logo.show()
    title = QLabel('ImSwitch²')
    title.setStyleSheet('color: #EEECE5; font-size: 24px; font-weight: 600;')
    title.setAttribute(Qt.WA_TransparentForMouseEvents)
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
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(label)
    section = StartupMessagesSection()
    layout.addWidget(section, alignment=Qt.AlignHCenter)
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


# -- start-up messages ----------------------------------------------------------

#: Lines shown before "+N more": the welcome area also holds the mark and the
#: setup summary; with a four-line summary, five lines need about 450 px of
#: viewer height. A shorter viewer shows fewer (down to the heading and
#: "+N more" alone) rather than cut the section off.
STARTUP_VISIBLE_LINES = 5
_SECTION_OBJECT_NAME = 'imswitchStartupMessages'


def startupHeadingText(rows):
    """``"Start-up: 2 errors, 1 warning"``, or '' when ``rows`` is empty."""
    counts = [(sum(1 for row in rows if row[0] == level), word.lower())
              for level, (_, word, _) in STARTUP_LEVEL_STYLE.items()]
    parts = [f"{count} {word}{'s' if count != 1 else ''}" for count, word in counts if count]
    return 'Start-up: ' + ', '.join(parts) if parts else ''


class _ElidedLabel(QLabel):
    """A one-line plain-text label that ends in an ellipsis when too narrow."""

    def __init__(self, text=''):
        super().__init__()
        self._fullText = text
        self.setTextFormat(Qt.PlainText)
        self.setMinimumWidth(40)
        super().setText(text)

    def fullText(self):
        return self._fullText

    def sizeHint(self):
        # As wide as the whole text: the layout gives it what there is, and
        # the elided text must not shrink what it asks for next time.
        hint = super().sizeHint()
        hint.setWidth(self.fontMetrics().horizontalAdvance(self._fullText) + 4)
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(40)
        return hint

    def setText(self, text):
        self._fullText = text
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        super().setText(self.fontMetrics().elidedText(
            self._fullText, Qt.ElideRight, max(self.width(), 40)))


class StartupMessagesSection(QWidget):
    """What went wrong at start-up, under the setup summary: a heading and
    one line per message (symbol and title in the level's colour, then the
    text), the detail in each line's tooltip, at most
    :data:`STARTUP_VISIBLE_LINES` lines -- fewer when the viewer is too short
    for them -- and "+N more". Hidden while there is nothing to say. A click
    opens what ``onOpen`` opens (Hardware status)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName(_SECTION_OBJECT_NAME)
        self.setStyleSheet('background: transparent;')
        self.setMaximumWidth(620)
        self._onOpen = None
        self._rows = []
        self.heading = self.footer = self._table = None
        self._watched = None
        self._fittedHeight = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 10, 0, 0)   # apart from the summary
        self._layout.setSpacing(3)
        self.hide()

    # -- content -----------------------------------------------------------

    def rows(self):
        return list(self._rows)

    def setMessages(self, rows, onOpen=None):
        """``rows``: ``(level, title, text, detail)``, errors first."""
        rows = [tuple(row) for row in rows or () if row and row[0] in STARTUP_LEVEL_STYLE]
        self._onOpen = onOpen
        self._rows = rows
        self._watchHost()
        self._fit()

    def _host(self):
        """The welcome widget this section is drawn on (the panel's parent)."""
        panel = self.parentWidget()
        return panel.parentWidget() if panel is not None else None

    def _watchHost(self):
        host = self._host()
        if host is not None and host is not self._watched:
            host.installEventFilter(self)
            self._watched = host

    def eventFilter(self, watched, event):
        if watched is self._watched and event.type() == QEvent.Resize \
                and self._rows and watched.height() != self._fittedHeight:
            self._fit()
        return False

    def _fit(self):
        """Build with as many lines as the welcome area has room for."""
        lines = STARTUP_VISIBLE_LINES
        self._build(lines)
        host, panel = self._host(), self.parentWidget()
        if host is None or panel is None or panel.layout() is None or host.height() <= 0:
            return
        self._fittedHeight = host.height()

        def needed():
            # New labels take their style-sheet font when polished, and the
            # panel's layout caches its size until the next layout pass.
            self.ensurePolished()
            self._layout.invalidate()
            panel.layout().invalidate()
            return panel.layout().sizeHint().height()

        while lines > 0 and needed() > host.height():
            lines -= 1
            self._build(lines)

    def _build(self, visibleLines):
        rows = self._rows
        onOpen = self._onOpen
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        self.heading = self.footer = self._table = None
        if not rows:
            self.hide()
            return
        heading = self.heading = QLabel(startupHeadingText(rows))
        heading.setObjectName('startupHeading')
        heading.setTextFormat(Qt.PlainText)
        heading.setStyleSheet('color: #EEECE5; font-size: 14px; font-weight: 600;')
        heading.setAlignment(Qt.AlignHCenter)
        self._layout.addWidget(heading)
        heading.show()   # now, not at the next event: _fit() measures at once
        # Titles in one column, texts in the next: the lines read as a table.
        table = self._table = QWidget()
        table.setObjectName('startupLines')
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        for index, row in enumerate(rows[:visibleLines]):
            for column, label in enumerate(self._line(*row[:4])):
                grid.addWidget(label, index, column)
        self._layout.addWidget(table)
        table.setVisible(visibleLines > 0)
        hidden = len(rows) - min(visibleLines, len(rows))
        footer = self.footer = QLabel()
        footer.setObjectName('startupFooter')
        footer.setTextFormat(Qt.RichText)
        footer.setAlignment(Qt.AlignHCenter)
        footer.setStyleSheet('color: #B8CBD8; font-size: 13px;')
        link = ('<a href="hardware-status" style="color: #85B7EB;">Hardware status\u2026</a>'
                if onOpen is not None else 'Hardware \u2192 Hardware status')
        footer.setText((f'+{hidden} more \u2014 see {link}' if hidden > 0 else link))
        footer.setToolTip('\n'.join(f'{STARTUP_LEVEL_STYLE[r[0]][1]}: {r[1]}: {r[2]}'
                                    for r in rows))
        footer.linkActivated.connect(lambda _href: self._open())
        self._layout.addWidget(footer)
        footer.show()
        self.setCursor(Qt.PointingHandCursor if onOpen is not None else Qt.ArrowCursor)
        self.show()

    def lineLabels(self):
        """The visible lines as ``(title label, text label)`` pairs."""
        if self._table is None:
            return []
        grid = self._table.layout()
        return [(grid.itemAtPosition(row, 0).widget(), grid.itemAtPosition(row, 1).widget())
                for row in range(grid.rowCount()) if grid.itemAtPosition(row, 0) is not None]

    @staticmethod
    def _line(level, title, text, detail):
        """The two labels of one line; each carries the level (``level``,
        ``levelColor`` properties) and the detail as its tooltip."""
        symbol, word, color = STARTUP_LEVEL_STYLE[level]
        tooltip = f'{word}: {title}\n\n{detail or text}'
        head = QLabel(f'{symbol}&nbsp;<b>{escape(str(title))}</b>')
        head.setObjectName('startupLineTitle')
        head.setTextFormat(Qt.RichText)
        head.setAccessibleName(f'{word}: {title}')
        body = _ElidedLabel(str(text))
        body.setObjectName('startupLineText')
        for label in (head, body):
            label.setProperty('level', level)
            label.setProperty('levelColor', color)
            label.setToolTip(tooltip)
            label.setStyleSheet(f'background: transparent; color: {color}; font-size: 13px;')
        return head, body

    # -- click -------------------------------------------------------------

    def _open(self):
        if self._onOpen is not None:
            try:
                self._onOpen()
            except Exception as error:
                _logger.warning(f'Could not open the hardware status: {error}')

    def mousePressEvent(self, event):
        # Taken, so that the release comes here and not to the canvas below.
        if self._onOpen is not None and event.button() == Qt.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._onOpen is not None and event.button() == Qt.LeftButton:
            self._open()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def startupSections(window):
    """The start-up sections on this viewer's welcome background (none on a
    napari that draws its welcome inside the canvas)."""
    sections = []
    for welcome in _welcomeWidgets(window):
        found = welcome.findChildren(QWidget, _SECTION_OBJECT_NAME)
        sections.extend(section for section in found
                        if isinstance(section, StartupMessagesSection))
    return sections


def setViewerStartupMessages(window, rows, onOpen=None):
    """Show ``rows`` (``(level, title, text, detail)``; level ``'error'`` or
    ``'warning'``) under the setup summary of this viewer's welcome
    background. Returns whether a section took them (False on a napari too
    old for the ImSwitch welcome). Never raises."""
    try:
        sections = startupSections(window)
        for section in sections:
            section.setMessages(rows, onOpen)
        return bool(sections)
    except Exception as error:
        _warnOnce(f'The start-up messages could not be shown on the empty viewer: '
                  f'{type(error).__name__}: {error}')
        return False
