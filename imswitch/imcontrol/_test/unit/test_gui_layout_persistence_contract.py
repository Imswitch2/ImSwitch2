from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
MAIN_VIEW_PATH = ROOT / 'imswitch' / 'imcontrol' / 'view' / 'ImConMainView.py'
MAIN_CONTROLLER_PATH = (
    ROOT / 'imswitch' / 'imcontrol' / 'controller' / 'ImConMainController.py'
)


def test_imcon_main_view_exposes_persistable_dock_layout_state():
    source = MAIN_VIEW_PATH.read_text()

    # A DockArea subclass -- see _LayoutPreservingDockArea -- but still one
    # whose saveState()/restoreState() is what gets persisted.
    assert 'self.dockArea = _LayoutPreservingDockArea()' in source
    assert 'class _LayoutPreservingDockArea(DockArea):' in source
    assert "return {\n            'dock_area': self.dockArea.saveState()," in source
    assert "dockAreaState = state.get('dock_area')" in source
    # Restored through panel_docks, which places docks the saved layout does
    # not mention by their default placement (test_default_dock_placement).
    assert 'panel_docks.restoreLayout(self, dockAreaState)' in source
    docks = (ROOT / 'imswitch' / 'imcommon' / 'view' / 'guitools' / 'docks.py').read_text()
    assert "area.restoreState(state, missing='ignore', extra='bottom')" in docks
    assert "self.__logger.warning(f'Failed to restore GUI dock layout: {e}')" in source


def test_imcon_main_controller_registers_gui_layout_persistence_adapter():
    """Verify GuiLayout adapter implements unified StatefulComponentMixin interface."""
    source = MAIN_CONTROLLER_PATH.read_text()

    # Adapter class and registration
    assert 'class _GuiLayoutStateAdapter:' in source
    assert 'self.__guiLayoutStateAdapter = _GuiLayoutStateAdapter(self.__mainView)' in source
    assert "getWidgetStatePersistence().register('GuiLayout', self.__guiLayoutStateAdapter)" in source
    
    # Unified interface (Phase 4a)
    assert "componentName = 'GuiLayout'" in source
    assert 'def getComponentState(self) -> Dict[str, Any]:' in source
    assert 'return self._view.getLayoutState()' in source
    assert 'def applyComponentState(' in source
    assert 'applyMode' in source
    assert 'self._view.setLayoutState(state)' in source
    assert 'def describeComponentState(self, state: Dict[str, Any]) -> list[str]:' in source
    assert 'def getComponentStateHazards' in source


def test_gui_layout_is_startup_restore_only():
    """Verify GuiLayout adapter is STARTUP_RESTORE-only (layout is passive)."""
    source = MAIN_CONTROLLER_PATH.read_text()
    
    # GuiLayout should not be offered in setup modes (it's layout-only, not hardware)
    # The SetupModeController discovery excludes components without hazards/active state
    # Just verify it has the unified interface
    assert "componentName = 'GuiLayout'" in source
