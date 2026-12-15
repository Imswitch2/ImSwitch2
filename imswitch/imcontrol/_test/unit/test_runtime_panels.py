"""Adding panels while ImSwitch runs, on the real ImControl stack.

The real ImConMainView and ImConMainController on the shipped mock setup
``example_mock.json`` (one XY stage, one camera), without the Image panel --
napari cannot draw headless. The setup file is a copy in a temporary setup
folder, so saving can be checked on disk; the dialogs are replaced by a
scripted stand-in (``_UI``).
"""

import json
from pathlib import Path

import pytest

from imswitch import imcontrol
from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcommon.model import ostools
from imswitch.imcontrol.controller import ImConMainController as mainControllerModule
from imswitch.imcontrol.controller import controllers as controllerTable
from imswitch.imcontrol.controller.ImConMainController import ImConMainController
from imswitch.imcontrol.model import (
    configfiletools, getWidgetStatePersistence, setupfolder,
)
from imswitch.imcontrol.model.SetupInfo import TilingInfo
from imswitch.imcontrol.view import ImConMainView, ViewSetupInfo, widgets as widgetTable


pytestmark = pytest.mark.nohardware

BASE_WIDGETS = ['Settings', 'View', 'Recording', 'Console']


class _UI:
    """Scripted answers to PanelService's questions; records what it was asked."""

    def __init__(self):
        self.asked = []
        self.warnings = []
        self.informed = []
        self.sectionAnswer = 'accept'   # 'accept', 'cancel' or a dict
        self.reviewAnswer = 'add'
        self.saveAnswer = 'session'
        self.newSetupName = 'lab/with_tiling'
        self.yes = False
        self.formCurrent = None
        self.formValidator = None
        self.formNotes = None

    def editSection(self, spec, schema, current, pool, validator, notes):
        self.asked.append(('section', spec.key))
        self.formCurrent, self.formValidator, self.formNotes = dict(current), validator, notes
        if self.sectionAnswer == 'cancel':
            return None
        values = dict(current) if self.sectionAnswer == 'accept' else dict(self.sectionAnswer)
        assert validator(values) == []
        return values

    def askReviewExisting(self, spec, summary):
        self.asked.append(('review', spec.key, summary))
        return self.reviewAnswer

    def askSaveChoice(self, title, message, details):
        self.asked.append(('save', title, message, details))
        return self.saveAnswer

    def askNewSetupName(self, folder, suggested):
        self.asked.append(('name', folder, suggested))
        return self.newSetupName

    def askYesNo(self, title, question):
        self.asked.append(('yesno', title, question))
        return self.yes

    def inform(self, title, message):
        self.informed.append((title, message))

    def warn(self, title, message):
        self.warnings.append((title, message))


@pytest.fixture
def setupFolder(tmp_path, monkeypatch):
    folder = tmp_path / 'imcontrol_setups'
    (folder / 'mock').mkdir(parents=True)
    optionsPath = tmp_path / 'imcontrol_options.json'
    optionsPath.write_text(json.dumps({'setupFileName': 'mock/scope.json'}))
    monkeypatch.setattr(setupfolder, 'defaultSetupFolder', lambda: str(folder))
    monkeypatch.setattr(configfiletools, '_optionsFilePath', str(optionsPath))
    monkeypatch.setattr(configfiletools, '_options', None)
    monkeypatch.setattr(configfiletools, '_setupForThisRun', None)
    monkeypatch.setattr(ImConMainController, '_shouldSaveWidgetStateOnClose',
                        lambda self: False)
    warnings = []
    monkeypatch.setattr(mainControllerModule.guitools, 'showWarning',
                        lambda *args, **kwargs: warnings.append(args[1:]))
    ostools.cancelRestart()
    yield folder, optionsPath, warnings
    ostools.cancelRestart()


def _classesNotModules(monkeypatch):
    """Other tests import controller submodules directly, which binds the
    module onto the lazy package under the class's name (other tests patch
    through that binding). ImConMainController reads e.g.
    ``controllers.HardwareStatusController``; point such names back at the
    class for this test."""
    import types
    from imswitch.imcontrol.controller.controllers import _CONTROLLER_MODULES
    for name in _CONTROLLER_MODULES:
        found = controllerTable.__dict__.get(name)
        if isinstance(found, types.ModuleType):
            monkeypatch.setattr(controllerTable, name, getattr(found, name))


def _replaceController(monkeypatch, name, cls):
    """Put ``cls`` where the controller factory reads controller ``name``.

    On dev the factory resolves the class from its own module
    (``controllers.resolve_controller``), not through the package attribute,
    so the class is replaced in its module as well as on the package."""
    import importlib
    from imswitch.imcontrol.controller.controllers import _CONTROLLER_MODULES
    module = importlib.import_module(
        f'imswitch.imcontrol.controller.controllers.{_CONTROLLER_MODULES[name]}')
    monkeypatch.setattr(module, name, cls)
    monkeypatch.setattr(controllerTable, name, cls, raising=False)


@pytest.fixture
def imcontrolApp(setupFolder, qapp, monkeypatch):
    folder, optionsPath, warnings = setupFolder
    made = []

    def start(widgets=BASE_WIDGETS, edit=None, name='mock/scope.json'):
        data = json.loads(Path(setupfolder.shippedSetupPath('example_mock.json'))
                          .read_text(encoding='utf-8'))
        data['availableWidgets'] = list(widgets)
        data.pop('tiling', None)
        data['handEditedUnknownKey'] = {'keep': True}
        if edit is not None:
            edit(data)
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        options, _ = configfiletools.loadOptions()
        setup = configfiletools.loadSetupInfo(options, ViewSetupInfo)
        _classesNotModules(monkeypatch)
        channel = ModuleCommunicationChannel()
        channel.register(imcontrol)
        view = ImConMainView(options, setup)
        controller = ImConMainController(options, setup, view, channel)
        ui = _UI()
        controller.panelService.ui = ui
        app = _App(view, controller, setup, ui, path, optionsPath, warnings)
        made.append(app)
        return app

    yield start
    for app in made:
        app.controller.closeEvent()
        app.view.deleteLater()
    qapp.processEvents()


class _App:
    def __init__(self, view, controller, setup, ui, path, optionsPath, warnings):
        self.view, self.controller, self.setup, self.ui = view, controller, setup, ui
        self.path, self.optionsPath, self.warnings = path, optionsPath, warnings

    @property
    def master(self):
        return self.controller._ImConMainController__masterController

    def file(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def dockedInArea(self, key):
        dock = self.view.docks.get(key)
        return dock is not None and dock.area is self.view.dockArea

    def defaultLayoutNames(self):
        names = []

        def walk(node):
            if node[0] == 'dock':
                names.append(node[1])
            else:
                for child in node[1]:
                    walk(child)

        walk(self.view._defaultDockState['main'])
        return names


# --------------------------------------------------------------------------
# A panel that can be added as it is
# --------------------------------------------------------------------------

def test_adding_a_panel_docks_it_and_builds_its_controller(imcontrolApp):
    app = imcontrolApp()
    fileBefore = app.path.read_text(encoding='utf-8')

    assert app.controller.addPanel('Watcher') == 'added'

    assert app.dockedInArea('Watcher')
    assert 'Watcher' in app.view.widgets
    assert type(app.controller.controllers['Watcher']).__name__ == 'WatcherController'
    assert app.controller.controllers['Watcher']._widget is app.view.widgets['Watcher']
    assert app.setup.availableWidgets == BASE_WIDGETS + ['Watcher']
    # Reset panel layout knows it, and keeps it docked.
    assert 'File Watcher' in app.defaultLayoutNames()
    app.view.resetDockLayout()
    assert app.dockedInArea('Watcher')
    # Session only unless asked: the file is as it was.
    [save] = [q for q in app.ui.asked if q[0] == 'save']
    assert 'for this session' in save[2]
    assert app.path.read_text(encoding='utf-8') == fileBefore


def _tabTitles(dock):
    container = dock.container()
    if container is None or container.type() != 'tab':
        return [dock.name()]
    return [container.widget(i).name() for i in range(container.count())]


def _commonContainer(a, b):
    """The innermost container holding both docks."""
    ancestors = []
    node = a.container()
    while node is not None and hasattr(node, 'type'):
        ancestors.append(node)
        node = node.container()
    node = b.container()
    while node not in ancestors:
        node = node.container()
    return node


def test_a_panel_added_later_goes_to_its_declared_stack(imcontrolApp):
    """The setup's widgetLayout puts every panel in the left column; a
    Timelapse added later is a tab beside Recording there (its stack), not a
    new row under everything; FFT, with no relative docked, opens a column
    of its own -- also not under everything."""
    app = imcontrolApp()

    assert app.controller.addPanel('Timelapse') == 'added'
    assert app.controller.addPanel('FFT') == 'added'

    assert _tabTitles(app.view.docks['Timelapse']) == ['Recording', 'Timelapse']
    assert _commonContainer(app.view.docks['FFT'], app.view.docks['Recording']).type() \
        == 'horizontal'
    app.view.resetDockLayout()
    assert _tabTitles(app.view.docks['Timelapse']) == ['Recording', 'Timelapse']


def test_a_fresh_layout_tabs_the_workflow_panels_in_a_side_column(imcontrolApp):
    app = imcontrolApp(widgets=BASE_WIDGETS + ['Tiling', 'Watcher'],
                       edit=lambda data: data.pop('widgetLayout', None))

    assert _tabTitles(app.view.docks['Watcher']) == [
        'Recording', 'Tiling', 'File Watcher']
    tabs = app.view.docks['Recording'].container()
    assert tabs.stack.currentWidget() is app.view.docks['Recording']
    # In a column beside the detector settings' column -- not a row of its own.
    assert _commonContainer(app.view.docks['Watcher'], app.view.docks['Settings']).type() \
        == 'horizontal'
    assert tabs.container() is not app.view.docks['Settings'].container()


def test_adding_an_open_panel_shows_it_instead(imcontrolApp):
    app = imcontrolApp()
    app.controller.addPanel('FFT')
    controller = app.controller.controllers['FFT']
    asked = len(app.ui.asked)

    assert app.controller.addPanel('FFT') == 'shown'
    assert app.controller.addPanel('Console') == 'shown'

    assert app.controller.controllers['FFT'] is controller
    assert len(app.ui.asked) == asked  # no second save question
    assert app.setup.availableWidgets.count('FFT') == 1


def test_the_save_question_says_when_the_api_appears(imcontrolApp):
    app = imcontrolApp()

    app.controller.addPanel('Tiling')

    [save] = [q for q in app.ui.asked if q[0] == 'save']
    assert 'only after ImSwitch restarts' in save[3]
    # The panel's exported functions are named (the first few, alphabetically:
    # with the tiling target calls, startTiling is among the "more").
    from imswitch.imcontrol.controller.runtime_panels import apiFunctionNames
    from imswitch.imcontrol.controller.controllers import resolve_controller
    names = apiFunctionNames(resolve_controller('TilingController'))
    assert 'startTiling' in names
    assert f'<code>{names[0]}</code>' in save[3]
    assert not hasattr(app.controller.api, 'startTiling')
    # The API object built at startup is left as it was.
    assert app.controller.api is not None


def test_a_runtime_setup_modes_panel_gets_what_startup_gives_it(imcontrolApp):
    app = imcontrolApp()

    app.controller.addPanel('SetupModes')

    modes = app.controller.controllers['SetupModes']
    assert modes._setupModeController is app.controller.setupModeController
    assert modes._shortcutManager is app.controller.shortcutManager


def test_transform_calibration_is_added_on_a_setup_that_does_not_list_it(imcontrolApp):
    """The camera -> scan calibration lives in the Transform Calibration panel
    (the Hardware menu window is gone): View > Add panel… must reach it on
    any setup, even without the Image panel -- the file-based methods need
    no viewer."""
    app = imcontrolApp()
    assert 'TransformCalibration' not in app.setup.availableWidgets
    assert not any('scan calibration' in action.text()
                   for menu in app.view.menuBar().actions() if menu.menu() is not None
                   for action in menu.menu().actions())

    assert app.controller.addPanel('TransformCalibration') == 'added'

    controller = app.controller.controllers['TransformCalibration']
    widget = app.view.widgets['TransformCalibration']
    assert type(controller).__name__ == 'TransformCalibrationController'
    assert controller._recordingWidget is app.view.widgets['Recording']
    assert widget.storeControls.isVisibleTo(widget)          # saving under an id
    assert widget._recording_reader is not None              # ImSwitch recordings
    assert not widget.snapSourceButton.isVisibleTo(widget)    # no Image panel: no live snap
    assert 'calibrations from files work' in widget.hostStatusLabel.text()


def test_a_panel_that_cannot_be_added_says_why(imcontrolApp):
    app = imcontrolApp()

    assert app.controller.addPanel('Laser') == 'unavailable'
    assert app.controller.addPanel('ViewerTools') == 'unavailable'

    assert 'Laser' not in app.view.docks
    assert app.ui.warnings[0][1].startswith('Hardware panel')
    assert 'Image Display' in app.ui.warnings[1][1]


def test_the_add_panel_dialog_lists_and_greys(imcontrolApp, qapp):
    app = imcontrolApp()
    dialog = app.controller.panelService.openAddPanelDialog()

    assert dialog.entryFor('FFT').flags() & 0x20  # ItemIsEnabled
    laser = dialog.entryFor('Laser')
    assert not laser.flags()
    assert laser.toolTip(0).startswith('Hardware panel')
    assert dialog.entryFor('Tiling').text(1) == 'Can be added after configuring'

    dialog._request(dialog.entryFor('Watcher'))
    assert 'Watcher' in app.controller.controllers
    assert dialog.entryFor('Watcher').text(1) == 'Open: shows it'
    dialog.close()


# --------------------------------------------------------------------------
# Rollback
# --------------------------------------------------------------------------

class _BrokenController:
    """Registers for state persistence, then fails, like a constructor that
    gets half way."""

    componentName = 'BrokenFFT'

    def __init__(self, *args, **kwargs):
        getWidgetStatePersistence().register('BrokenFFT', self)
        raise RuntimeError('constructor failed half way')

    def getComponentState(self):
        return {}

    def applyComponentState(self, state, *, applyMode):
        return []

    def describeComponentState(self, state):
        return []

    def getComponentStateHazards(self, state, *, applyMode, context=None):
        return []


def test_a_failing_controller_leaves_nothing_behind(imcontrolApp, monkeypatch):
    app = imcontrolApp()
    layoutBefore = app.view._defaultDockState
    docksBefore = dict(app.view.docks)
    _replaceController(monkeypatch, 'FFTController', _BrokenController)

    assert app.controller.addPanel('FFT') == 'failed'

    assert 'FFT' not in app.view.docks and app.view.docks == docksBefore
    assert 'FFT' not in app.view.widgets
    assert 'FFT' not in app.controller.controllers
    assert app.setup.availableWidgets == BASE_WIDGETS
    assert app.view._defaultDockState == layoutBefore
    assert not getWidgetStatePersistence().isRegistered('BrokenFFT')
    assert 'constructor failed half way' in app.ui.warnings[-1][1]
    assert not [q for q in app.ui.asked if q[0] == 'save']
    # And it can be tried again once the cause is gone.
    monkeypatch.undo()
    assert app.controller.addPanel('FFT') == 'added'


def test_a_failing_widget_leaves_nothing_behind(imcontrolApp, monkeypatch):
    app = imcontrolApp()

    class broken(widgetTable.WatcherWidget):
        def __init__(self, *args, **kwargs):
            raise RuntimeError('widget failed')

    monkeypatch.setattr(widgetTable, 'WatcherWidget', broken, raising=False)

    assert app.controller.addPanel('Watcher') == 'failed'
    assert 'Watcher' not in app.view.docks and 'Watcher' not in app.view.widgets
    assert app.setup.availableWidgets == BASE_WIDGETS


# --------------------------------------------------------------------------
# Startup: one failing optional panel does not stop ImControl
# --------------------------------------------------------------------------

def test_a_failing_optional_controller_at_startup_is_left_out(imcontrolApp, monkeypatch):
    _replaceController(monkeypatch, 'ConsoleController', _BrokenController)

    app = imcontrolApp(BASE_WIDGETS + ['Watcher'])

    assert 'Console' not in app.controller.controllers
    assert 'Console' not in app.view.docks and 'Console' not in app.view.widgets
    assert 'Console' not in app.setup.availableWidgets
    assert 'Watcher' in app.controller.controllers  # the others are built
    assert not getWidgetStatePersistence().isRegistered('BrokenFFT')
    # Reported without a message box: a red start-up message, in the notice
    # and in Hardware status (this setup has no Image viewer).
    assert app.warnings == []
    [message] = [m for m in app.controller.startupMessages.messages()
                 if m.title == 'Console panel']
    assert message.level == 'error'
    assert 'RuntimeError: constructor failed half way' in message.detail
    assert 'Console' in app.view._hardwareNoticeLabel.text()
    assert app.view.hardwareStatusWidget.startupList.count() >= 1


def test_a_failing_optional_widget_at_startup_is_left_out(imcontrolApp, monkeypatch):
    class broken(widgetTable.ConsoleWidget):
        def __init__(self, *args, **kwargs):
            raise RuntimeError('no widget today')

    monkeypatch.setattr(widgetTable, 'ConsoleWidget', broken, raising=False)

    app = imcontrolApp()

    assert 'Console' not in app.view.docks and 'Console' not in app.controller.controllers
    assert app.view.panelBuildErrors == {'Console': 'RuntimeError: no widget today'}
    assert app.warnings == []
    assert any(m.title == 'Console panel' and 'RuntimeError: no widget today' in m.detail
               for m in app.controller.startupMessages.messages())


def test_startup_problems_go_to_the_viewer_welcome_not_to_message_boxes(
        imcontrolApp, monkeypatch, qapp):
    """A panel that could not start (red) and a saved setting that was not
    applied (orange): on the Image viewer's welcome background, in the notice
    and in Hardware status -- no message box at start-up."""
    from imswitch.imcommon.model.state_contracts import RestoreWarning
    from imswitch.imcommon.view.guitools.viewer_theme import startupSections

    _replaceController(monkeypatch, 'ConsoleController', _BrokenController)
    persistence = type(getWidgetStatePersistence())
    loadAll = persistence.loadAllWidgetStates

    def loadWithWarning(self, name='default', warnings_out=None):
        result = loadAll(self, name, warnings_out=warnings_out)
        if warnings_out is not None:
            warnings_out.append(RestoreWarning('Settings: Could not restore Trigger source'))
        return result

    monkeypatch.setattr(persistence, 'loadAllWidgetStates', loadWithWarning)

    app = imcontrolApp(BASE_WIDGETS + ['Image'])
    qapp.processEvents()

    assert app.warnings == []                                   # no message box
    [section] = startupSections(app.view.widgets['Image'].napariViewer.window)
    # The section has every message (errors first); how many lines it shows
    # depends on the viewer's height, the rest is "+N more".
    rows = section.rows()
    assert any(level == 'error' and title == 'Console panel' for level, title, *_ in rows)
    assert ('warning', 'Not applied', 'Settings: Could not restore Trigger source') in \
        [row[:3] for row in rows]
    assert rows[-1][0] == 'warning'                             # errors first
    shown = [(title.property('level'), body.fullText()) for title, body in section.lineLabels()]
    assert shown == [(row[0], row[2]) for row in rows[:len(shown)]]
    notice = app.view._hardwareNoticeLabel.text()
    assert 'Console' in notice and '1 warning' in notice
    assert app.view.hardwareStatusWidget.startupList.count() == \
        len(app.controller.startupMessages.messages())



def test_optional_dependency_controller_failure_keeps_placeholder(imcontrolApp, monkeypatch):
    from imswitch.imcontrol.model.panels import PanelDependencyError

    class MissingDependencyController(_BrokenController):
        def __init__(self, *args, **kwargs):
            getWidgetStatePersistence().register('BrokenFFT', self)
            raise PanelDependencyError('Install the optional test package')

    _replaceController(monkeypatch, 'ConsoleController', MissingDependencyController)
    app = imcontrolApp()
    assert 'Console' in app.view.docks
    assert 'Console' not in app.controller.controllers
    assert 'Console' not in app.view.widgets
    assert not getWidgetStatePersistence().isRegistered('BrokenFFT')
    placeholder = app.view.panelPlaceholders['Console']
    assert 'Install the optional test package' in placeholder.message.text()
    assert 'Console' in app.controller.panelService.startupProblems()
    assert app.controller.panelService.addPanel('Console') == 'shown'


def test_a_failing_core_panel_still_stops_imcontrol(imcontrolApp, monkeypatch):
    _replaceController(monkeypatch, 'SettingsController', _BrokenController)

    with pytest.raises(RuntimeError, match='half way'):
        imcontrolApp()


# --------------------------------------------------------------------------
# Tiling: configured while running
# --------------------------------------------------------------------------

def test_a_listed_tiling_without_its_section_says_so_in_its_dock(imcontrolApp):
    app = imcontrolApp(BASE_WIDGETS + ['Tiling'])

    placeholder = app.view.panelPlaceholders['Tiling']
    assert app.dockedInArea('Tiling')
    assert 'Tiling' not in app.controller.controllers
    assert 'Tiling is not configured' in placeholder.title.text()
    assert 'no <code>tiling</code> section' in placeholder.message.text()
    assert placeholder.configureButton.text() == 'Configure…'


def test_configuring_tiling_from_its_placeholder(imcontrolApp):
    app = imcontrolApp(BASE_WIDGETS + ['Tiling'])
    placeholder = app.view.panelPlaceholders['Tiling']

    placeholder.configureButton.click()

    assert isinstance(app.setup.tiling, TilingInfo)
    assert app.setup.tiling.xyPositioner == 'Mock XY Stage'
    tiling = app.controller.controllers['Tiling']
    assert tiling._widget is app.view.widgets['Tiling']
    assert 'Tiling' not in app.view.panelPlaceholders
    assert app.view.docks['Tiling'].widgets[-1] is app.view.widgets['Tiling']
    assert tiling._widget.getTileStepUm() == pytest.approx(app.setup.tiling.defaultTileStepUm)


def test_adding_tiling_asks_for_its_section_with_proposed_values(imcontrolApp):
    app = imcontrolApp()

    assert app.controller.addPanel('Tiling') == 'added'

    assert ('section', 'Tiling') in app.ui.asked
    assert app.ui.formCurrent['xyPositioner'] == 'Mock XY Stage'
    assert app.ui.formCurrent['camera'] == 'Camera'
    assert any('field of view of Camera' in note for note in app.ui.formNotes)
    # The form's check refuses a single-axis stage, in words.
    assert app.ui.formValidator({**app.ui.formCurrent, 'xyPositioner': 'Nope'}) == [
        'XY positioner: there is no positioner "Nope" in this setup.']
    assert app.setup.tiling.camera == 'Camera'
    assert 'Tiling' in app.setup.availableWidgets
    [save] = [q for q in app.ui.asked if q[0] == 'save']
    assert 'tiling' in save[3]


def test_cancelling_the_form_adds_nothing(imcontrolApp):
    app = imcontrolApp()
    app.ui.sectionAnswer = 'cancel'

    assert app.controller.addPanel('Tiling') == 'cancelled'

    assert app.setup.tiling is None
    assert 'Tiling' not in app.view.docks


def test_a_tiling_controller_that_fails_takes_its_section_back(imcontrolApp, monkeypatch):
    app = imcontrolApp()
    _replaceController(monkeypatch, 'TilingController', _BrokenController)

    assert app.controller.addPanel('Tiling') == 'failed'

    assert app.setup.tiling is None
    assert 'Tiling' not in app.view.docks


def test_a_configured_but_unlisted_tiling_is_added_without_the_form(imcontrolApp):
    def withTiling(data):
        data['tiling'] = {'xyPositioner': 'Mock XY Stage', 'defaultTileStepUm': 50.0}

    app = imcontrolApp(edit=withTiling)

    assert app.controller.addPanel('Tiling') == 'added'

    assert ('section', 'Tiling') not in app.ui.asked
    [review] = [q for q in app.ui.asked if q[0] == 'review']
    assert 'xyPositioner Mock XY Stage' in review[2]
    assert app.controller.controllers['Tiling']._widget.getTileStepUm() == pytest.approx(50.0)


def test_reviewing_an_existing_tiling_starts_from_the_file(imcontrolApp):
    def withTiling(data):
        data['tiling'] = {'xyPositioner': 'Mock XY Stage', 'defaultTileStepUm': 50.0,
                          'siteSpecificKey': 'kept'}

    app = imcontrolApp(edit=withTiling)
    app.ui.reviewAnswer = 'review'
    app.ui.saveAnswer = 'current'

    app.controller.addPanel('Tiling')

    assert app.ui.formCurrent['siteSpecificKey'] == 'kept'
    assert app.file()['tiling']['siteSpecificKey'] == 'kept'


def test_focus_lock_without_its_section_says_so_without_a_configure_button(imcontrolApp):
    app = imcontrolApp(BASE_WIDGETS + ['FocusLock'])

    placeholder = app.view.panelPlaceholders['FocusLock']
    assert placeholder.configureButton is None
    assert 'restart' in placeholder.message.text()
    assert 'FocusLock' not in app.controller.controllers


def test_a_mock_tiling_run_completes_on_the_added_panel(imcontrolApp, qtbot):
    app = imcontrolApp()
    app.controller.addPanel('Tiling')
    tiling = app.controller.controllers['Tiling']
    tiling._widget.setDefaultTileCounts(1, 1)
    tiling._widget.setDefaultSettleTimeMs(0)

    tiling.startTiling()
    qtbot.waitUntil(lambda: not tiling._scanning, timeout=20000)

    assert tiling._gridPositions
    assert tiling._stitcher is not None


# --------------------------------------------------------------------------
# Saving
# --------------------------------------------------------------------------

def test_save_to_current_setup_patches_only_the_panel(imcontrolApp):
    app = imcontrolApp()
    before = app.file()
    app.ui.saveAnswer = 'current'

    app.controller.addPanel('Tiling')

    after = app.file()
    assert after['availableWidgets'] == BASE_WIDGETS + ['Tiling']
    assert after['tiling']['xyPositioner'] == 'Mock XY Stage'
    assert list(after) == list(before) + ['tiling']
    for key in before:
        if key != 'availableWidgets':
            assert after[key] == before[key], key
    [(title, message)] = app.ui.informed
    assert str(app.path) in message and 'added the tiling section' in message


def test_save_to_current_setup_on_a_setup_flag_run_keeps_the_default(imcontrolApp, setupFolder):
    folder, optionsPath, _ = setupFolder
    (folder / 'mock').mkdir(exist_ok=True)
    (folder / 'mock' / 'usual.json').write_text('{}')
    optionsPath.write_text(json.dumps({'setupFileName': 'mock/usual.json'}))
    configfiletools.useSetupForThisRun('mock/scope.json')
    optionsBefore = optionsPath.read_text()

    app = imcontrolApp()
    app.ui.saveAnswer = 'current'
    app.controller.addPanel('Watcher')

    assert 'Watcher' in app.file()['availableWidgets']       # the --setup file
    assert (folder / 'mock' / 'usual.json').read_text() == '{}'
    assert optionsPath.read_text() == optionsBefore            # default unchanged


def test_save_as_new_setup_writes_a_new_file_and_offers_it_as_default(imcontrolApp, setupFolder):
    folder, optionsPath, _ = setupFolder
    app = imcontrolApp()
    fileBefore = app.path.read_text(encoding='utf-8')
    app.ui.saveAnswer = 'new'
    app.ui.yes = True

    app.controller.addPanel('Tiling')

    new = json.loads((folder / 'lab' / 'with_tiling.json').read_text(encoding='utf-8'))
    assert new['tiling']['xyPositioner'] == 'Mock XY Stage'
    assert new['handEditedUnknownKey'] == {'keep': True}
    assert app.path.read_text(encoding='utf-8') == fileBefore
    [(_, folderAsked, suggested)] = [q for q in app.ui.asked if q[0] == 'name']
    assert folderAsked == str(folder) and suggested == 'mock/scope_tiling'
    assert json.loads(optionsPath.read_text())['setupFileName'] == 'lab/with_tiling.json'
    # This session keeps running what it runs.
    assert app.controller._ImConMainController__activeSetupPath == str(app.path.resolve())


def test_save_as_new_setup_never_overwrites(imcontrolApp, setupFolder):
    folder, _, _ = setupFolder
    (folder / 'lab').mkdir()
    (folder / 'lab' / 'with_tiling.json').write_text('{"mine": true}')
    app = imcontrolApp()
    app.ui.saveAnswer = 'new'

    app.controller.addPanel('Watcher')

    assert (folder / 'lab' / 'with_tiling.json').read_text() == '{"mine": true}'
    assert 'already is a setup' in app.ui.warnings[-1][1]


def test_declining_the_new_default_leaves_the_options_alone(imcontrolApp, setupFolder):
    _, optionsPath, _ = setupFolder
    app = imcontrolApp()
    optionsBefore = optionsPath.read_text()
    app.ui.saveAnswer = 'new'
    app.ui.yes = False

    app.controller.addPanel('Watcher')

    assert optionsPath.read_text() == optionsBefore


# --------------------------------------------------------------------------
# Autofocus: adding it starts no camera
# --------------------------------------------------------------------------

def test_adding_autofocus_takes_no_camera_lease(imcontrolApp, monkeypatch):
    def withZ(data):
        data['positioners']['Mock Z'] = {
            'analogChannel': None, 'digitalLine': None,
            'managerName': 'MockPositionerManager', 'managerProperties': {},
            'axes': ['Z'], 'forPositioning': True, 'resetOnClose': False,
        }

    app = imcontrolApp(edit=withZ)
    # The autofocus form invents no update rate on dev (the Config Studio's
    # rule for a required field nothing can derive): the operator types one.
    edit = app.ui.editSection

    def typeTheUpdateRate(spec, schema, current, pool, validator, notes):
        app.ui.sectionAnswer = {**current, 'updateFreq': 10}
        return edit(spec, schema, current, pool, validator, notes)

    app.ui.editSection = typeTheUpdateRate
    acquired = []
    detectors = app.master.detectorsManager
    real = detectors.acquire
    monkeypatch.setattr(detectors, 'acquire',
                        lambda names, purpose: (acquired.append((names, purpose)),
                                                real(names, purpose))[1])

    assert app.controller.addPanel('Autofocus') == 'added'

    assert app.ui.formCurrent['positioner'] == 'Mock Z'
    assert app.ui.formCurrent['camera'] == 'Camera'
    assert 'Autofocus' in app.controller.controllers
    assert acquired == []


# --------------------------------------------------------------------------
# Live Reconstruction, Bead Rec, Smart Pipeline: built without touching a
# detector, and working once added
# --------------------------------------------------------------------------

@pytest.mark.parametrize('key', ['LiveRecon', 'BeadRec', 'SmartPipeline'])
def test_adding_an_acquisition_tool_takes_no_lease_and_no_frame_queue(
        imcontrolApp, monkeypatch, key):
    """These panels lease a detector and read its frame queue while they
    run. Adding one must do neither: the camera keeps doing what it does."""
    app = imcontrolApp()
    detectors = app.master.detectorsManager
    touched = []
    realAcquire = detectors.acquire
    monkeypatch.setattr(detectors, 'acquire',
                        lambda names, purpose: (touched.append(('acquire', names, purpose)),
                                                realAcquire(names, purpose))[1])
    camera = detectors['Camera']
    realStart = camera.startChunkConsumer
    monkeypatch.setattr(camera, 'startChunkConsumer',
                        lambda *args, **kwargs: (touched.append(('consumer', args)),
                                                 realStart(*args, **kwargs))[1])

    assert app.controller.addPanel(key) == 'added'

    assert app.ui.warnings == []
    assert type(app.controller.controllers[key]).__name__ == f'{key}Controller'
    assert app.dockedInArea(key)
    assert touched == []


def test_a_runtime_smart_pipeline_panel_gets_the_mode_service(imcontrolApp):
    app = imcontrolApp()

    assert app.controller.addPanel('SmartPipeline') == 'added'

    assert app.controller.controllers['SmartPipeline']._smartModeService \
        is app.controller.smartModeService


def test_a_live_reconstruction_added_later_reconstructs_the_camera_stream(imcontrolApp, qtbot):
    """Added on a running session, the panel offers the setup's detector and
    reconstructors, and a free-running View only run on the mock camera
    receives frames, holds a result and gives its lease back when stopped."""
    from imswitch.imcontrol.view.widgets.LiveReconWidget import MODE_FREE

    app = imcontrolApp()
    assert app.controller.addPanel('LiveRecon') == 'added'
    live = app.controller.controllers['LiveRecon']
    widget = app.view.widgets['LiveRecon']
    assert widget.selectedDetector() == 'Camera'
    assert 'view-only' in live._offered
    # It is one of the controllers setup modes and the close sequence see.
    assert app.controller.setupModeController._controllers['LiveRecon'] is live

    live.selectReconstructor('view-only')
    widget.setMode(MODE_FREE)
    widget.setFramesPerUpdate(2)
    live.setLiveEnabled(True)
    try:
        assert live._run is not None, widget.statusText()
        qtbot.waitUntil(lambda: live._heldResult is not None, timeout=30000)
    finally:
        live.setLiveEnabled(False)
    qtbot.waitUntil(lambda: live._run is None, timeout=30000)
    assert live._heldResult is not None


# --------------------------------------------------------------------------
# SLMCore: optional package boundary and full Setup Mode round trips
# --------------------------------------------------------------------------


def _mockSlmSetup(data):
    data['slms'] = {'test_slm': {
        'managerName': 'HamamatsuSLMusbManager',
        'managerProperties': {'mockermode': True},
        'definition': {
            'identity': {'serial_number': 'CI-MOCK-SLM', 'display_name': 'Test SLM'},
            'geometry': {'width': 64, 'height': 48, 'pixel_size_um': 12.5},
            'sections': {'layout': {'n_sections': 1}},
        },
    }}


@pytest.mark.parametrize('slm_state', ['not_requested', 'not_configured', 'configured'])
def test_startup_without_optional_slmcore(imcontrolApp, monkeypatch, tmp_path, slm_state):
    """Use the real view/controller startup path, not a substitute broken panel."""
    import builtins
    import sys
    from imswitch.imcommon.model import dirtools
    from importlib import import_module

    persistence = import_module("imswitch.imcommon.model.WidgetStatePersistence")
    monkeypatch.setattr(persistence, "_persistence_instance", None)
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    # Other tests may have already imported the optional panel. Force its
    # actual module import again, without disturbing other loaded Qt objects.
    for table, name in ((widgetTable, 'SLMsWidget'), (controllerTable, 'SLMsController')):
        monkeypatch.delitem(table.__dict__, name, raising=False)
        monkeypatch.delitem(sys.modules, f'{table.__name__}.{name}', raising=False)
    original = builtins.__import__
    attempts = []

    def without_slmcore(name, *args, **kwargs):
        if name == 'slmcore' or name.startswith('slmcore.'):
            attempts.append(name)
            raise ModuleNotFoundError('simulated missing SLMCore', name='slmcore')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_slmcore)
    widgets = BASE_WIDGETS + (['SLMs'] if slm_state != 'not_requested' else [])
    app = imcontrolApp(widgets, edit=_mockSlmSetup if slm_state == 'configured' else None)
    assert all(key in app.controller.controllers for key in BASE_WIDGETS)
    assert 'SLMs' not in app.controller.controllers
    assert 'SLMs' not in app.view.widgets
    assert not getWidgetStatePersistence().isRegistered('SLMs')
    if slm_state == 'configured':
        assert attempts
        assert 'SLMs' in app.view.docks
        placeholder = app.view.panelPlaceholders['SLMs']
        assert 'SLMs is unavailable' in placeholder.title.text()
        assert 'slmcore-microscopy[qt]==0.2.0' in placeholder.message.text()
        assert 'Restart ImSwitch' in placeholder.message.text()
        assert app.controller.panelService.addPanel('SLMs') == 'shown'
        problems = app.controller.panelService.startupProblems()
        assert 'slmcore-microscopy[qt]==0.2.0' in problems['SLMs']
        assert app.warnings == []
        assert any(m.title == 'SLMs panel'
                   and 'slmcore-microscopy[qt]==0.2.0' in m.detail
                   for m in app.controller.startupMessages.messages())
    else:
        assert not attempts
        if slm_state == 'not_configured':
            assert 'SLMs' in app.view.docks
            assert 'SLMs is not configured' in app.view.panelPlaceholders['SLMs'].title.text()
        else:
            assert 'SLMs' not in app.view.docks
        assert 'SLMs' not in app.controller.panelService.startupProblems()



def test_startup_with_incompatible_slmcore_host_export(imcontrolApp, monkeypatch, tmp_path):
    """The Qt widget loads, but the controller's measurement factory is missing."""
    pytest.importorskip('slmcore.qt')
    import builtins
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.model import panels

    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    original = builtins.__import__

    def incompatible_host(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'slmcore.host' and 'create_image_measurement' in (fromlist or ()):
            raise ImportError("cannot import name 'create_image_measurement' from 'slmcore.host'")
        return original(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', incompatible_host)
    app = imcontrolApp(BASE_WIDGETS + ['SLMs'], edit=_mockSlmSetup)
    assert all(key in app.controller.controllers for key in BASE_WIDGETS)
    assert 'SLMs' not in app.controller.controllers
    assert 'SLMs' not in app.view.widgets
    assert not getWidgetStatePersistence().isRegistered('SLMs')
    assert 'SLMs' in app.view.docks
    message = app.view.panelPlaceholders['SLMs'].message.text()
    assert 'create_image_measurement' in message
    assert 'slmcore-microscopy[qt]==0.2.0' in message
    assert panels.PanelDependencyError.__name__ in app.controller.panelService.startupFailures['SLMs']


@pytest.fixture
def slmApp(imcontrolApp, monkeypatch, tmp_path):
    """Real SLMCore configs, real Qt panel and mock-only USB manager."""
    pytest.importorskip('slmcore.qt')
    from slmcore import (DEFAULT_REGISTRIES, SLMConfigurationService, SLMDefinition,
                         SLMRuntimeFactory, SLMSession, SLMWorkspace)
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.view.widgets.SLMsWidget import SLMsWidget
    from importlib import import_module

    persistence = import_module("imswitch.imcommon.model.WidgetStatePersistence")
    monkeypatch.setattr(persistence, "_persistence_instance", None)
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    data = {}
    _mockSlmSetup(data)
    info = data['slms']['test_slm']
    definition = SLMDefinition.from_dict(info['definition'], key='test_slm')
    workspace = SLMWorkspace(tmp_path / 'imcontrol_slm')
    workspace.parameter_policy_store.set({'policies': {
        'param:patterns/lens_phase/params/focal_mm': {
            'access': 'write', 'category': 'protected',
        },
    }})
    factory = SLMRuntimeFactory(definition=definition, registries=DEFAULT_REGISTRIES,
                                correction_provider=workspace.correction_store(definition.identity))
    storage = SLMConfigurationService(
        store=workspace.config_store(definition.identity, DEFAULT_REGISTRIES),
        runtime_factory=factory,
    )
    seed = SLMSession(runtime=factory.create_default(), configuration_service=storage,
                      runtime_factory=factory, parameter_policy_store=workspace.parameter_policy_store)
    try:
        section = seed.runtime.section_keys[0]
        for name, focal in [('sample', 225.0), ('other', 250.0)]:
            seed.apply_section_patch(section, {
                ('patterns', 'active'): True,
                ('patterns', 'lens_phase', 'params', 'active'): True,
                ('patterns', 'lens_phase', 'params', 'focal_mm'): focal,
            })
            seed.save_config(name)
    finally:
        seed.dispose()
    info['startup_preferences'] = {'startup_config': 'sample.h5'}

    # A construction failure should fail the test, not open a modal dialog.
    def fail(_self, title, message):
        pytest.fail(f'{title}: {message}')

    monkeypatch.setattr(SLMsWidget, 'show_error', fail)
    app = imcontrolApp(BASE_WIDGETS + ['SLMs', 'SetupModes'],
                       edit=lambda setup: setup.update(data))
    assert 'SLMs' in app.controller.controllers
    assert 'SLMs' not in app.controller.panelService.startupProblems()
    slm = app.controller.controllers['SLMs']
    assert app.view.widgets['SLMs'].get_panel('test_slm') is not None
    assert getWidgetStatePersistence().isRegistered('SLMs')
    address, = slm.slm_host_bridge.section_addresses()
    assert slm.slm_host_bridge.get_focal_length(address) == 225.0
    return app, slm, address


def test_slm_manager_fixed_follow_round_trip(slmApp, monkeypatch):
    """Capture, edit through the actual editor/Manager, persist, reload, apply."""
    from qtpy import QtWidgets

    app, slm, address = slmApp
    backend = app.controller.setupModeController
    manager = app.controller.controllers['SetupModes']
    widget = app.view.widgets['SetupModes']
    bridge = slm.slm_host_bridge
    item = f'slm/{address.slm_key}/focal/{address.section_key}'
    scope = {'SLMs': {'kind': 'items', 'items': [item]}}
    backend.setSetupModeGroupOwnership('general', scope)
    assert not backend.saveSetupMode('CapturedFocal', componentNames=['SLMs'])['warnings']
    captured = backend.getSetupMode('CapturedFocal')['state']['SLMs']
    assert captured['slms'][address.slm_key]['focalLengths'][address.section_key] == {
        'kind': 'fixed', 'value': 225.0,
    }
    # Also exercise a truly new preset, where the focal item is added in the
    # Manager rather than captured when the preset is first created.
    assert not backend.saveSetupMode('Focal', componentNames=[])['warnings']

    def fail(title, message):
        pytest.fail(f'{title}: {message}')

    monkeypatch.setattr(widget, 'showError', fail)

    def saved_binding():
        mode = backend.getSetupMode('Focal')  # reads the saved JSON, not a UI cache
        return (mode['state'].get('SLMs', {}).get('slms', {}).get(address.slm_key, {})
                .get('focalLengths', {}).get(address.section_key))

    def edit(kind, focal=None):
        def inspect(dialog):
            assert widget.getSetupModeManagerSelectedName() == 'Focal'
            widget._beginManagerEdit()
            details = widget._setupModeManagerDetails['Focal']
            row = next(row for row in details['controls'] if row['itemId'] == item)
            assert row['value'] == saved_binding()
            # Add the focal item to the new draft, as the Add settings menu
            # would do. Reopening an existing preset already owns the item.
            if 'SLMs' not in widget._managerDraft['selectedScopes']:
                widget._managerDraft['selectedScopes']['SLMs'] = {
                    'kind': 'items', 'items': [item],
                }
                widget._managerDraft['includedComponents'].append('SLMs')
                widget._populateManagerControls(details['controls'])
            table = widget._setupModeManagerWidgets['controlsTable']
            assert table.rowCount() == 1
            editor = table.cellWidget(0, 2)
            assert editor is not None
            source, reference = editor.findChildren(QtWidgets.QComboBox)
            source.setCurrentIndex(source.findData(kind))
            if kind == 'fixed':
                editor.findChild(QtWidgets.QDoubleSpinBox).setValue(focal)
            else:
                reference.setCurrentIndex(reference.findData('configuration'))
            _, getter = widget._managerDraftEditors[0]
            expected = ({'kind': 'fixed', 'value': focal} if kind == 'fixed' else
                        {'kind': 'follow', 'reference': 'configuration'})
            assert getter() == expected
            # Use the normal draft serialization, signal and save handler.
            widget._saveManagerDraft()
            assert widget._managerDraft is None
            dialog.reject()

        monkeypatch.setattr(widget, '_execDialog', inspect)
        widget.showSetupModeManagerDialog(
            manager._collectModeDetails(), groups=backend.listSetupModeGroups(),
            selectedName='Focal',
        )

    assert saved_binding() is None
    edit('fixed', 180.0)
    assert saved_binding() == {'kind': 'fixed', 'value': 180.0}
    assert bridge.get_focal_length(address) == 225.0  # editing never actuates
    assert not backend.applySetupMode('Focal').warnings
    assert bridge.get_focal_length(address) == 180.0
    assert backend.getSetupModeSelectionStatuses()['general'] == 'applied'

    edit('follow')
    assert saved_binding() == {'kind': 'follow', 'reference': 'configuration', 'fallback': 225.0}
    assert bridge.get_focal_length(address) == 180.0
    assert not backend.applySetupMode('Focal').warnings
    assert bridge.get_focal_length(address) == 225.0
    assert backend.getSetupModeSelectionStatuses()['general'] == 'applied'
    # Reopening an existing Follow preset must remain editable.
    edit('fixed', 195.0)
    assert saved_binding() == {'kind': 'fixed', 'value': 195.0}
    assert bridge.get_focal_length(address) == 225.0
    assert not backend.applySetupMode('Focal').warnings
    assert bridge.get_focal_length(address) == 195.0
    assert backend.getSetupModeSelectionStatuses()['general'] == 'applied'
    assert manager._setupModeController is backend


def test_slm_setup_modes_editor_fast_config_round_trip(slmApp):
    """Two real HDF5 configurations through both Setup Mode load paths."""
    from slmcore.qt import SLMControlMode

    app, slm, address = slmApp
    backend = app.controller.setupModeController
    session = slm._slm_qt_session(address.slm_key)
    bridge = slm.slm_host_bridge
    item = f'slm/{address.slm_key}/config'
    backend.setSetupModeGroupOwnership('general', {'SLMs': {
        'kind': 'items', 'items': ['slm/control_mode', item],
    }})
    sample = session.current_config_path
    other = session.resolve_config_path('other.h5')
    assert sample and other and sample != other
    assert not backend.saveSetupMode('EditorSample', componentNames=['SLMs'])['warnings']
    bridge.set_control_mode(SLMControlMode.FAST_CONFIG)
    assert session.activate_compiled_config(other)
    assert not backend.saveSetupMode('FastOther', componentNames=['SLMs'])['warnings']

    assert not backend.applySetupMode('EditorSample').warnings
    assert bridge.control_mode is SLMControlMode.EDITOR
    assert session.current_config_path == sample
    assert bridge.get_focal_length(address) == 225.0
    assert backend.getSetupModeSelectionStatuses()['general'] == 'applied'
    assert not backend.applySetupMode('FastOther').warnings
    assert bridge.control_mode is SLMControlMode.FAST_CONFIG
    assert session.fast_config_path == other
    assert backend.getSetupModeSelectionStatuses()['general'] == 'applied'


def test_slm_scripting_api_editor_and_fast_config(slmApp):
    app, slm, address = slmApp
    api = app.controller.api
    key = address.slm_key
    session = slm._slm_qt_session(key)
    assert api.getSLMNames() == [key]
    assert set(api.getSLMConfigNames(key)) == {'sample.h5', 'other.h5'}
    assert api.getSLMControlMode() == 'editor'
    assert api.getSLMCurrentConfig(key) == session.current_config_path
    other = api.loadSLMConfig(key, 'other.h5')
    assert other == session.current_config_path
    api.setSLMControlMode('fast_config')
    assert api.getSLMControlMode() == 'fast_config'
    sample = api.loadSLMConfig(key, 'sample.h5')
    assert sample == api.getSLMCurrentConfig(key) == session.fast_config_path
    api.setSLMControlMode('editor')
    assert api.getSLMControlMode() == 'editor'
    assert api.getSLMCurrentConfig(key) == session.current_config_path == sample


def test_slm_hardware_status_reconnect_updates_panel(imcontrolApp, monkeypatch, tmp_path, qtbot):
    """The real service and embedded session agree, without uploading on recovery."""
    pytest.importorskip('slmcore.qt')
    import threading
    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.model.devices import HardwareDeviceId
    from imswitch.imcontrol.model.managers.slms.HamamatsuSLMusbManager import HamamatsuSLMusbManager
    from imswitch.imcontrol._test.unit.test_hamamatsu_usb_slm_fallback import FakeUsbDll

    dll = FakeUsbDll()
    def load(manager):
        manager.dll = dll
        manager.define_dll_prototypes()
    monkeypatch.setattr(HamamatsuSLMusbManager, '_loadDll', load)
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))

    def configure(data):
        _mockSlmSetup(data)
        data['slms']['test_slm']['managerProperties'] = {'dll': 'fake.dll'}
        data['slms']['test_slm']['definition']['identity']['serial_number'] = 'CI-SLM'

    app = imcontrolApp(BASE_WIDGETS + ['SLMs'], edit=configure)
    controller = app.controller.controllers['SLMs']
    session = controller._slm_qt_sessions['test_slm']
    panel = session.panel
    manager = app.master.slmsManager.getDevice('test_slm')
    service = app.master.deviceLifecycleService
    hardware_id = HardwareDeviceId('slm', 'slm:test_slm')
    assert service.canReconnect(hardware_id)
    assert not panel.connection_state and not manager.connected
    assert dll.writes == 0

    dll.serials = ('CI-SLM',)
    results = []
    worker = threading.Thread(target=lambda: results.append(service.reconnect(hardware_id)))
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert len(results) == 1 and results[0].success
    qtbot.waitUntil(lambda: panel.connection_state)
    assert manager.connected and dll.writes == 0
    assert session.host_services.can_upload_frame

    assert session.upload_current_frame()
    assert dll.writes == 1

    # SLMCore reports upload errors through a modal QMessageBox. Record the
    # dialog instead of waiting for an operator in the headless test runner.
    from qtpy import QtWidgets
    errors = []

    def capture_error(parent, title, message):
        errors.append((title, message))
        return QtWidgets.QMessageBox.Ok

    monkeypatch.setattr(QtWidgets.QMessageBox, 'critical', capture_error)
    dll.fail_slot = True
    assert not session.upload_current_frame()
    assert any(title == 'SLM frame upload failed' and 'Change_DispSlot failed' in message
               for title, message in errors)
    qtbot.waitUntil(lambda: not panel.connection_state)
    assert not manager.connected and not session.host_services.can_upload_frame
    assert manager.connectionFailureKind.value == 'connection_error'
    assert dll.writes == 2
