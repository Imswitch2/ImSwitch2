import ast
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[4]
MAIN_VIEW_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'ImConMainView.py'
SCAN_BASE_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'ScanWidgetBase.py'
SCAN_ADVANCED_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'ScanWidgetAdvanced.py'
SCAN_ADVANCED_CONTROLLER_PATH = (
    ROOT / 'imswitch' / 'imcontrol' / 'controller' / 'controllers' / 'ScanControllerAdvanced.py'
)
BASE_WIDGETS_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'basewidgets.py'
MAIN_CONTROLLER_PATH = (
    ROOT / 'imswitch' / 'imcontrol' / 'controller' / 'ImConMainController.py'
)
LASER_WIDGET_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'LaserWidget.py'
LASER_CONTROLLER_PATH = (
    ROOT / 'imswitch' / 'imcontrol' / 'controller' / 'controllers' / 'LaserController.py'
)
RECORDING_WIDGET_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'RecordingWidget.py'
POSITIONER_WIDGET_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'PositionerWidget.py'
BEAD_REC_WIDGET_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets' / 'BeadRecWidget.py'
WIDGETS_DIR = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'widgets'


def test_main_view_keeps_direct_dock_widget_insertion():
    source = MAIN_VIEW_PATH.read_text()

    assert 'def _addScrollableWidgetToDock(self, dock, widget):' not in source
    assert 'class _DockScrollArea(QtWidgets.QScrollArea):' not in source
    assert 'self._addScrollableWidgetToDock(self.docks[widgetKey], self.widgets[widgetKey])' not in source
    assert 'self.docks[widgetKey].addWidget(self.widgets[widgetKey])' in source
    assert "self.docks['Image'].addWidget(self.widgets['Image'])" in source


def test_panels_are_wrapped_in_their_own_scroll_area_by_the_factory():
    """Every docked panel shrinks, and does so without ImConMainView's help.

    Wrapping the dock's contents from ImConMainView was tried and rejected
    (see test_main_view_keeps_direct_dock_widget_insertion); the wrapper
    belongs inside the panel, where one place -- the factory -- can apply it
    to all of them and a panel can still opt out.
    """
    source = BASE_WIDGETS_PATH.read_text()

    assert 'scrollablePanel = True' in source
    assert 'def makeScrollable(self, horizontal=True):' in source
    assert 'if widget.scrollablePanel and QtWidgets.QWidget.layout(widget) is not None:' in source
    assert 'widget.makeScrollable()' in source
    assert 'scrollArea.setWidgetResizable(True)' in source
    assert 'scrollArea.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.setMinimumSize(0, 0)' in source
    # self.layout is shadowed by a plain attribute in SettingsWidget and
    # LaserWidget, so the method has to be reached explicitly.
    assert 'innerLayout = QtWidgets.QWidget.layout(self)' in source


def test_dock_space_is_shared_out_by_panel_height():
    """Docks are sized from their content, not from equal stretch factors.

    pyqtgraph hands every dock the same slice unless the stretch factors say
    otherwise, and recomputes that share from scratch whenever a dock is
    dragged. What used to hide it was panels refusing to shrink -- which is
    exactly what made the window taller than the screen.
    """
    view_source = MAIN_VIEW_PATH.read_text()
    controller_source = MAIN_CONTROLLER_PATH.read_text()

    assert 'def applyContentAwareDockSizing(self):' in view_source
    assert 'def scheduleInitialDockLayout(self):' in view_source
    assert 'def panelContentSizeHint' in BASE_WIDGETS_PATH.read_text()
    # No hard-coded per-dock stretch left over.
    assert "self.docks['Settings'].setStretch(1, 5)" not in view_source
    assert 'rightDocks[-1].setStretch(1, 5)' not in view_source
    # Both passes are wired up: one once the panels are populated, one once
    # the window is on screen and has its real size.
    assert 'self.__mainView.applyContentAwareDockSizing()' in controller_source
    assert 'self.__mainView.scheduleInitialDockLayout()' in controller_source
    # A restored layout is the user's own and wins over content-derived sizes.
    assert 'self._layoutRestored = True' in view_source
    assert 'if self._layoutRestored:' in view_source


def test_there_is_a_way_back_from_a_shuffled_layout():
    """Dragging one dock resizes every other one; users need an undo."""
    view_source = MAIN_VIEW_PATH.read_text()

    assert 'def resetDockLayout(self):' in view_source
    assert 'self._defaultDockState = self.dockArea.saveState()' in view_source
    assert "QtWidgets.QAction('Reset panel layout', self)" in view_source
    assert 'self.resetLayoutAction.triggered.connect(self.resetDockLayout)' in view_source


def test_window_minimum_never_exceeds_the_screen():
    """The window must always be able to fit the space it is given.

    This view is a page of MultiModuleWindow's tab widget, so its minimum
    becomes the application window's minimum -- and a window that cannot be
    made as small as the screen opens with its bottom edge below it.
    """
    view_source = MAIN_VIEW_PATH.read_text()

    assert 'def minimumSizeHint(self):' in view_source
    assert 'availableGeometry()' in view_source
    assert '_MAX_MINIMUM_SCREEN_FRACTION' in view_source


def test_dock_widgets_do_not_pin_their_own_minimum_height():
    """A docked panel must not decide how tall the window has to open.

    Docks stack vertically and a splitter's minimum is the sum of its
    children's, so a panel insisting on 320 px adds 320 px to the smallest
    size the window can take -- and a few of them together push it past the
    screen, at which point Qt holds the window at its minimum and the bottom
    is cut off. That is what the maximize / restore / maximize cycle works
    around.

    Panels scroll their own contents instead (the same treatment their widths
    already had), so the minimum belongs on what is inside the scroll area,
    never on the panel itself.
    """
    offenders = []
    for widgetFile in sorted(WIDGETS_DIR.glob('*.py')):
        source = widgetFile.read_text()
        for match in re.finditer(r'self\.setMinimumHeight\s*\(', source):
            line = source[:match.start()].count('\n') + 1
            offenders.append(f'{widgetFile.name}:{line}')

    assert offenders == [], (
        'These widgets pin their own minimum height, which propagates into '
        'the window minimum: ' + ', '.join(offenders)
    )


def test_scan_widget_base_does_not_force_minimum_width_or_hide_horizontal_scrollbar():
    source = SCAN_BASE_PATH.read_text()

    assert 'self.scrollArea.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.scrollArea.setMinimumWidth(width)' not in source
    assert 'self.setMinimumWidth(width)' not in source
    assert 'QtCore.Qt.ScrollBarAlwaysOff' not in source


def test_laser_widget_does_not_force_minimum_width_or_hide_horizontal_scrollbar():
    source = LASER_WIDGET_PATH.read_text()

    assert 'self.scrollArea.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.scrollArea.setMinimumWidth(width)' not in source
    assert 'self.setMinimumWidth(width)' not in source
    assert 'QtCore.Qt.ScrollBarAlwaysOff' not in source


def test_laser_scan_uses_current_setpoints_not_scan_default_presets():
    widget_source = LASER_WIDGET_PATH.read_text()
    controller_source = LASER_CONTROLLER_PATH.read_text()

    assert 'sigPresetScanDefaultToggled' not in widget_source
    assert 'setScanDefaultPreset' not in widget_source
    assert 'default for scanning' not in widget_source
    assert 'presetBeforeScan' not in controller_source
    assert 'defaultLaserPresetForScan' not in controller_source
    # Legacy preset keys are still read by migration/reference maintenance.
    # They must not be used by runtime scan or power-control methods.
    legacy_readers = {'_normalizeSetupModeState', '_rewriteSetupModePresetReferences',
                      '_stateReferencesPreset'}
    for node in ast.walk(ast.parse(controller_source)):
        if isinstance(node, ast.FunctionDef) and node.name not in legacy_readers:
            assert not any(isinstance(child, ast.Constant) and child.value == 'scanDefaultPreset'
                           for child in ast.walk(node)), node.name
    assert (
        'def changeScanPower(self, laserName: str, laserValue: Union[int, float]) -> None:'
        in controller_source
    )
    # Runs on the UI thread and goes straight to the current-setpoint path.
    assert 'self._setLaserValue(laserName, laserValue)' in controller_source
    from imswitch.imcontrol.controller.controllers.LaserController import LaserController
    assert LaserController.changeScanPower._APIRunOnUIThread is True


def test_recording_widget_uses_internal_scroll_area():
    source = RECORDING_WIDGET_PATH.read_text()

    assert 'self.scrollArea = QtWidgets.QScrollArea()' in source
    assert 'self.scrollArea.setWidget(self.recGridContainer)' in source
    assert 'self.scrollArea.setWidgetResizable(True)' in source
    assert 'layout.addWidget(self.scrollArea)' in source
    assert 'self.scrollArea.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.setMinimumSize(0, 0)' in source


def test_positioner_widget_uses_internal_scroll_area():
    source = POSITIONER_WIDGET_PATH.read_text()

    assert 'self.gridContainer = QtWidgets.QWidget()' in source
    assert 'self.gridContainer.setLayout(self.grid)' in source
    assert 'self.scrollArea = QtWidgets.QScrollArea()' in source
    assert 'self.scrollArea.setWidget(self.gridContainer)' in source
    assert 'self.scrollArea.setWidgetResizable(True)' in source
    assert 'self.scrollArea.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.setMinimumSize(0, 0)' in source


def test_bead_rec_widget_has_responsive_list_and_status_controls():
    source = BEAD_REC_WIDGET_PATH.read_text()

    assert 'listPanel.setMaximumWidth(100)' not in source
    assert 'listPanel.setMinimumWidth(140)' in source
    # The canvas keeps a floor inside the panel's scroll area (it never pins
    # the window), and the status label wraps without making the panel
    # height-for-width -- see test_beadrec_display.
    assert 'self.cwidget.setMinimumSize(0, self.MINIMUM_CANVAS_HEIGHT)' in source
    assert 'self.imageListWidget.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)' in source
    assert 'self.statusLabel = _StatusLabel("Idle")' in source
    assert 'self.progressBar = QtWidgets.QProgressBar()' in source
    assert 'def setStatusText(self, text):' in source
    assert 'def updateProgress(self, current, total):' in source
    assert 'return name' in source
    assert 'self.setMinimumSize(0, 0)' in source


def test_advanced_scan_centers_allow_negative_positions():
    source = SCAN_ADVANCED_PATH.read_text()

    assert 'centerPar.setRange(-1e9, 1e9)' in source


def test_advanced_scan_has_no_partial_bead_rec_controls():
    widget_source = SCAN_ADVANCED_PATH.read_text()
    controller_source = SCAN_ADVANCED_CONTROLLER_PATH.read_text()

    assert 'sigUpdateBeadRecCenter' not in widget_source
    assert 'sigShowBeadRecCenterCross' not in widget_source
    assert 'sigAutoAxialToggled' not in widget_source
    assert '_showBeadCenterBox' not in widget_source
    assert '_beadCenterXEdit' not in widget_source
    assert '_beadCenterYEdit' not in widget_source
    assert '_emitBeadRecCenter' not in widget_source
    assert 'beadRecWorkflow.update_bead_rec_center' not in controller_source
    assert 'beadRecWorkflow.show_bead_rec_center_cross' not in controller_source
    assert 'beadRecWorkflow.set_auto_axial' not in controller_source


def test_widget_sizing_audit():
    """
    Source-level audit for problematic hard-sizing patterns in widget files.

    This test scans all widget source files for patterns that are known to
    break responsive layouts, specifically:
    - scrollArea.setMinimumWidth(...) - forces scroll areas to minimum width
    - ScrollBarAlwaysOff - prevents scrolling when content overflows

    NOTE: This is a conservative audit focused on narrow, agreed-upon
    problematic patterns. A broader hard-size audit (e.g., all setFixedHeight,
    all setMinimumWidth) would flag many legitimate uses in dialogs, numeric
    inputs, graph controls, and specialized widgets. Those require case-by-case
    review and are documented in docs/design/plans/widget-usability-improvements.md (retired; see git history).

    Known legitimate sizing patterns NOT flagged here:
    - Small numeric field widths (e.g., coordinate inputs, power controls)
    - Graph/plot minimum heights (e.g., FFT displays, line profiles)
    - Dialog fixed sizes (e.g., about boxes, simple input dialogs)
    - Specialized widget constraints (e.g., BeadRec list panel minimum width)
    """
    # Patterns to flag (problematic for responsive layouts)
    problematic_patterns = [
        (r'scrollArea\.setMinimumWidth\s*\(', 'scrollArea.setMinimumWidth('),
        (r'ScrollBarAlwaysOff', 'ScrollBarAlwaysOff'),
        # A minimum height on the panel itself, as opposed to on something
        # inside its scroll area, adds itself to the window's own minimum --
        # see test_dock_widgets_do_not_pin_their_own_minimum_height.
        (r'self\.setMinimumHeight\s*\(', 'self.setMinimumHeight('),
    ]

    # Files with known, reviewed exceptions (allowlist)
    # These files contain sizing patterns that have been reviewed and deemed
    # legitimate for specific use cases. Add entries here only after review.
    allowlist = {
        'SLMsWidget.py': {
            'ScrollBarAlwaysOff': (
                'Existing pattern: disables horizontal scrolling for SLM image preview. '
                'Consider reviewing if this breaks small-screen usability.'
            ),
        },
        # TriggerScope-family scanner panels: dense fixed-column parameter
        # forms wrapped in a vertical-only scroll area. The min-width keeps all
        # parameter columns visible and the horizontal scrollbar is disabled by
        # design (vertical scrolling only). Reviewed: legitimate for these
        # instrument-control panels.
        'LightSheetMulticolorWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
        'TriggerScopeGalvoDetectionWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
        'TriggerScopeLSXYRWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
        'TriggerScopePLSRMulticolorWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
        'TriggerScopePLSRWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
        'TriggerScopeRasterWidget.py': {
            'scrollArea.setMinimumWidth(': 'Fixed-column scanner parameter panel; keep columns visible.',
            'ScrollBarAlwaysOff': 'Vertical-only scroll for the scanner parameter panel.',
        },
    }

    violations = []
    widget_files = sorted(WIDGETS_DIR.glob('*.py'))
    assert len(widget_files) > 0, "No widget files found for audit"

    for widget_file in widget_files:
        if widget_file.name in ('__init__.py', 'basewidgets.py'):
            continue

        source = widget_file.read_text()
        file_allowlist = allowlist.get(widget_file.name, {})

        for pattern_re, pattern_name in problematic_patterns:
            # Skip if this pattern is allowlisted for this file
            if pattern_name in file_allowlist:
                continue

            matches = list(re.finditer(pattern_re, source))
            if matches:
                for match in matches:
                    # Find line number
                    line_num = source[:match.start()].count('\n') + 1
                    # Get context line
                    lines = source.split('\n')
                    context_line = lines[line_num - 1].strip() if line_num <= len(lines) else ''

                    violations.append(
                        f"{widget_file.name}:{line_num}: {pattern_name}\n"
                        f"  Context: {context_line}"
                    )

    # Generate detailed failure message if violations found
    if violations:
        msg = (
            "\nProblematic widget sizing patterns found:\n\n"
            + "\n\n".join(violations)
            + "\n\nThese patterns break responsive layouts. "
            "If a use is legitimate, add it to the allowlist in this test "
            "with a clear justification."
        )
        assert False, msg
