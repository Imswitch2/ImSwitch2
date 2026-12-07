"""The start-up section of the viewer's welcome background: under the setup
summary, one line per message, red errors and orange warnings (with a symbol
and the word in the tooltip), the detail in the tooltip, at most a few lines
and "+N more", gone when there is nothing to say."""
from types import SimpleNamespace

import pytest

ERROR_ROW = ('error', 'Stage', 'not connected', 'Stage (positioner): not connected [USB gone]')
WARNING_ROW = ('warning', 'Not applied', 'Settings: Trigger source for Camera1', 'Check it')


@pytest.fixture
def welcomeViewer(qapp, qtbot):
    from qtpy import QtWidgets
    from napari._qt.widgets.qt_welcome import QtWelcomeWidget
    from imswitch.imcommon.view.guitools.viewer_theme import styleViewerWelcome

    host = QtWidgets.QWidget()
    qtbot.addWidget(host)
    host.resize(800, 600)
    welcome = QtWelcomeWidget(host)
    welcome.resize(800, 600)
    window = SimpleNamespace(_qt_viewer=SimpleNamespace(_welcome_widget=welcome))
    styleViewerWelcome(window, ('my_setup.json', 'Detectors  ·  Camera'))
    host.show()
    welcome.show()
    qapp.processEvents()
    yield window, welcome
    host.deleteLater()          # kept alive by this fixture until here


def _texts(widget):
    from qtpy import QtWidgets
    return [label.text() for label in widget.findChildren(QtWidgets.QLabel)
            if label.isVisible() and label.text()]


def _section(window):
    from imswitch.imcommon.view.guitools.viewer_theme import startupSections
    [section] = startupSections(window)
    return section


def test_the_section_appears_under_the_summary_with_one_line_per_message(welcomeViewer, qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import setViewerStartupMessages

    window, welcome = welcomeViewer
    assert not _section(window).isVisible()                # nothing to say: nothing shown
    assert _texts(welcome) == ['ImSwitch²', 'my_setup.json', 'Detectors  ·  Camera']

    opened = []
    assert setViewerStartupMessages(window, [ERROR_ROW, WARNING_ROW], lambda: opened.append(1))
    qapp.processEvents()
    section = _section(window)
    assert section.isVisible()
    texts = _texts(welcome)
    assert texts[:3] == ['ImSwitch²', 'my_setup.json', 'Detectors  ·  Camera']   # kept
    assert texts[3] == 'Start-up: 1 error, 1 warning'
    summaryBottom = max(label.mapTo(welcome, label.rect().bottomLeft()).y()
                        for label in welcome.findChildren(type(section.heading))
                        if label.text() == 'Detectors  ·  Camera')
    assert section.heading.mapTo(welcome, section.heading.rect().topLeft()).y() > summaryBottom

    lines = section.lineLabels()
    assert [(title.property('level'), body.text()) for title, body in lines] == [
        ('error', 'not connected'), ('warning', 'Settings: Trigger source for Camera1')]
    (errorTitle, errorText), (warningTitle, _) = lines
    assert '✕' in errorTitle.text() and '<b>Stage</b>' in errorTitle.text()
    assert '⚠' in warningTitle.text()
    assert errorTitle.property('levelColor') == '#F09595'          # red
    assert warningTitle.property('levelColor') == '#EF9F27'        # orange
    assert errorText.property('levelColor') == '#F09595'
    assert 'USB gone' in errorTitle.toolTip() and 'Error: Stage' in errorText.toolTip()
    assert 'Check it' in warningTitle.toolTip()

    section.footer.linkActivated.emit('hardware-status')
    assert opened == [1]


def test_a_click_on_the_section_opens_hardware_status(welcomeViewer, qtbot):
    from qtpy.QtCore import Qt
    from imswitch.imcommon.view.guitools.viewer_theme import setViewerStartupMessages

    window, _ = welcomeViewer
    opened = []
    setViewerStartupMessages(window, [ERROR_ROW], lambda: opened.append(1))
    qtbot.mouseClick(_section(window), Qt.LeftButton)
    assert opened == [1]


def test_lines_are_capped_with_how_many_more(welcomeViewer, qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import (
        STARTUP_VISIBLE_LINES, setViewerStartupMessages,
    )

    window, _ = welcomeViewer
    rows = [('error', f'Device {i}', 'not connected', '') for i in range(4)] + \
           [('warning', 'Not applied', f'value {i}', '') for i in range(4)]
    setViewerStartupMessages(window, rows, lambda: None)
    qapp.processEvents()
    section = _section(window)
    assert len(section.lineLabels()) == STARTUP_VISIBLE_LINES == 5
    assert section.heading.text() == 'Start-up: 4 errors, 4 warnings'
    assert section.footer.text().startswith('+3 more — see ')
    assert 'Hardware status' in section.footer.text()
    assert 'value 3' in section.footer.toolTip()                 # every line is there


def test_the_section_follows_the_messages_and_goes_when_there_are_none(welcomeViewer, qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import setViewerStartupMessages

    window, welcome = welcomeViewer
    setViewerStartupMessages(window, [ERROR_ROW, WARNING_ROW])
    qapp.processEvents()
    setViewerStartupMessages(window, [WARNING_ROW])               # the stage reconnected
    qapp.processEvents()
    section = _section(window)
    assert [title.property('level') for title, _ in section.lineLabels()] == ['warning']
    assert section.heading.text() == 'Start-up: 1 warning'
    assert 'Stage' not in ' '.join(_texts(welcome))
    setViewerStartupMessages(window, [])
    qapp.processEvents()
    assert not section.isVisible()
    assert _texts(welcome) == ['ImSwitch²', 'my_setup.json', 'Detectors  ·  Camera']


def test_a_long_text_is_cut_to_one_line_and_kept_whole_in_the_tooltip(welcomeViewer, qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import setViewerStartupMessages

    window, _ = welcomeViewer
    long = 'Laser preset for laser "488": ' + 'saved under another calibration; ' * 10
    setViewerStartupMessages(window, [('warning', 'Not applied', long, long)])
    qapp.processEvents()
    [(_, body)] = _section(window).lineLabels()
    assert body.fullText() == long and body.text() != long and body.text().endswith('…')
    assert long in body.toolTip()


def test_a_napari_without_a_replaceable_welcome_takes_no_messages(qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import setViewerStartupMessages

    assert setViewerStartupMessages(SimpleNamespace(_qt_viewer=None), [ERROR_ROW]) is False
    assert setViewerStartupMessages(object(), [ERROR_ROW]) is False   # never raises


def test_a_short_viewer_shows_fewer_lines_rather_than_cutting_the_section(welcomeViewer, qapp):
    from imswitch.imcommon.view.guitools.viewer_theme import (
        STARTUP_VISIBLE_LINES, setViewerStartupMessages,
    )

    window, welcome = welcomeViewer
    rows = [('error', f'Device {i}', 'not connected', '') for i in range(8)]
    setViewerStartupMessages(window, rows)
    qapp.processEvents()
    section = _section(window)
    assert len(section.lineLabels()) == STARTUP_VISIBLE_LINES

    welcome.resize(800, 330)
    qapp.processEvents()
    panel = section.parentWidget()
    assert len(section.lineLabels()) < STARTUP_VISIBLE_LINES
    assert panel.layout().sizeHint().height() <= welcome.height() or not section.lineLabels()
    hidden = len(rows) - len(section.lineLabels())
    assert section.footer.text().startswith(f'+{hidden} more')
    assert section.heading.text() == 'Start-up: 8 errors'

    welcome.resize(800, 600)                                     # room again
    qapp.processEvents()
    assert len(section.lineLabels()) == STARTUP_VISIBLE_LINES
