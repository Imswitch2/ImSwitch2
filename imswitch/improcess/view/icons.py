"""Semantic icons for ImProcess toolbars and menus."""

from __future__ import annotations

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.model import initLogger


IMPROCESS_ICON_NAMES = {
    "quick-load-data": "fa5s.file-upload",
    "quick-load-virtual-data": "mdi6.file-eye",
    "save-reconstruction": "fa5s.file-download",
    "export-figure": "mdi6.file-image-outline",
    "annotations": "mdi6.draw-pen",
    "auto-contrast": "mdi.contrast-circle",
    "brightness-contrast": "mdi.contrast",
    "reset-contrast": "mdi.contrast-box",
    "channels": "mdi6.layers-triple",
    "duplicate": "mdi6.layers-plus",
    "crop-substack": "mdi6.layers-minus",
    "max-projection": "fa6s.arrows-down-to-line",
    "split-stack": "mdi.arrow-split-horizontal",
    "split-channels": "mdi6.arrow-split-vertical",
    "merge-channels": "mdi.arrow-collapse-vertical",
    "stack-combine": "mdi6.layers-triple-outline",
    "image-calculator": "mdi6.calculator-variant-outline",
    "make-composite": "mdi6.layers-edit",
    "make-rgb": "mdi6.google-circles-communities",
    "reset-view": "ph.arrows-out-thin",
    "graph": "fa6s.chart-line",
    "profile": "mdi6.vector-line",
    "roi-manager": "mdi6.select-marker",
    "roi-stats": "mdi.format-list-numbered",
    "projection": "mdi6.axis-arrow",
    "segmentation": "ph.user-rectangle-fill",
    "metadata": "mdi6.file-tree",
    "results-table": "fa6s.rectangle-list",
    "plugin-store": "mdi6.storefront-outline",
    "plugin-folder": "mdi6.folder-open-outline",
    "plugin-reload": "mdi6.reload",
    "plugin-add": "mdi6.file-plus-outline",
    "session-auto-folder": "mdi6.subdirectory-arrow-right",
    # ROI manager toolbar
    "roi-draw": "mdi6.draw",
    "roi-add": "mdi6.shape-square-plus",
    "roi-update": "mdi6.vector-square-edit",
    "roi-delete": "mdi6.delete-outline",
    "undo": "mdi6.undo",
    "redo": "mdi6.redo",
    "roi-measure": "mdi6.table-arrow-right",
    "cancel": "mdi6.stop-circle-outline",
    "roi-show-all": "mdi6.eye-outline",
    "roi-labels": "mdi6.tag-text-outline",
}

_FALLBACK_STANDARDS = {
    "quick-load-data": QtWidgets.QStyle.SP_ArrowUp,
    "quick-load-virtual-data": QtWidgets.QStyle.SP_FileDialogInfoView,
    "save-reconstruction": QtWidgets.QStyle.SP_ArrowDown,
    "export-figure": QtWidgets.QStyle.SP_DialogSaveButton,
    "annotations": QtWidgets.QStyle.SP_FileDialogContentsView,
    "auto-contrast": QtWidgets.QStyle.SP_DialogApplyButton,
    "brightness-contrast": QtWidgets.QStyle.SP_FileDialogDetailedView,
    "reset-contrast": QtWidgets.QStyle.SP_BrowserReload,
    "channels": QtWidgets.QStyle.SP_FileDialogInfoView,
    "duplicate": QtWidgets.QStyle.SP_FileDialogNewFolder,
    "crop-substack": QtWidgets.QStyle.SP_DialogSaveButton,
    "max-projection": QtWidgets.QStyle.SP_ArrowDown,
    "split-stack": QtWidgets.QStyle.SP_FileDialogListView,
    "split-channels": QtWidgets.QStyle.SP_DirIcon,
    "merge-channels": QtWidgets.QStyle.SP_DialogOpenButton,
    "stack-combine": QtWidgets.QStyle.SP_FileDialogNewFolder,
    "image-calculator": QtWidgets.QStyle.SP_FileDialogContentsView,
    "make-composite": QtWidgets.QStyle.SP_FileDialogContentsView,
    "make-rgb": QtWidgets.QStyle.SP_DriveHDIcon,
    "reset-view": QtWidgets.QStyle.SP_ComputerIcon,
    "graph": QtWidgets.QStyle.SP_FileDialogDetailedView,
    "profile": QtWidgets.QStyle.SP_TitleBarShadeButton,
    "roi-manager": QtWidgets.QStyle.SP_FileDialogListView,
    "roi-stats": QtWidgets.QStyle.SP_FileDialogDetailedView,
    "projection": QtWidgets.QStyle.SP_ArrowDown,
    "segmentation": QtWidgets.QStyle.SP_DialogApplyButton,
    "metadata": QtWidgets.QStyle.SP_FileDialogInfoView,
    "results-table": QtWidgets.QStyle.SP_FileDialogDetailedView,
    "plugin-store": QtWidgets.QStyle.SP_DialogOpenButton,
    "plugin-folder": QtWidgets.QStyle.SP_DirOpenIcon,
    "plugin-reload": QtWidgets.QStyle.SP_BrowserReload,
    "plugin-add": QtWidgets.QStyle.SP_FileIcon,
    "session-auto-folder": QtWidgets.QStyle.SP_ArrowRight,
    "roi-draw": QtWidgets.QStyle.SP_FileDialogContentsView,
    "roi-add": QtWidgets.QStyle.SP_FileDialogNewFolder,
    "roi-update": QtWidgets.QStyle.SP_BrowserReload,
    "roi-delete": QtWidgets.QStyle.SP_TrashIcon,
    "undo": QtWidgets.QStyle.SP_ArrowBack,
    "redo": QtWidgets.QStyle.SP_ArrowForward,
    "roi-measure": QtWidgets.QStyle.SP_FileDialogDetailedView,
    "cancel": QtWidgets.QStyle.SP_BrowserStop,
    "roi-show-all": QtWidgets.QStyle.SP_DesktopIcon,
    "roi-labels": QtWidgets.QStyle.SP_FileDialogInfoView,
}

# Panel commands that have their own artwork in addition to the toolbar actions.
_PANEL_SYMBOLS = {
    "add-to-data-list", "append-table", "detach-slice", "measure-dx", "measure-results", "measure-roi",
    "measure-stack", "overlay-curves", "reconstruct", "reconstruct-batch", "register",
    "update-placement",
}

_QTAWESOME_MISSING_WARNED = False
_QTAWESOME_ICON_WARNED: set[str] = set()


def improcessIcon(action_id: str, owner=None, *, color: str | None = None) -> QtGui.QIcon:
    """Return a semantic toolbar icon, falling back to Qt built-ins."""
    icon_name = IMPROCESS_ICON_NAMES.get(action_id)
    if color is None and (icon_name or action_id in _PANEL_SYMBOLS):
        symbol = instrumentIcon(f"improcess/{action_id}")
        if not symbol.isNull():
            return symbol
    if icon_name:
        if color is None:
            symbol = instrumentIcon(str(action_id))
            if not symbol.isNull():
                return symbol
        icon = _qtawesomeIcon(icon_name, owner, color=color)
        if icon is not None:
            return icon
    return _fallbackIcon(str(action_id), owner)


_CONTENT_SYMBOLS = {
    "mdi6.image-outline": "image", "mdi6.image-multiple-outline": "stack",
    "mdi6.filmstrip": "film", "mdi6.layers-triple-outline": "channels",
    "mdi6.shape-outline": "roi", "mdi6.table": "results-table",
    "mdi6.chart-line": "graph", "mdi6.scatter-plot": "points",
    "mdi6.palette-outline": "make-rgb", "mdi6.numeric": "number",
    "mdi6.file-image-outline": "image", "mdi6.folder-multiple-image": "open-folder",
    "mdi6.file-outline": "document", "mdi6.chart-bell-curve": "fit",
}


def namedIcon(icon_name: str, color: str | None = None, owner=None) -> QtGui.QIcon:
    """Draw built-in content types in the row's ink and support plugin icon names."""
    if icon_name in _CONTENT_SYMBOLS:
        symbol = instrumentIcon(_CONTENT_SYMBOLS[icon_name])
        if not color:
            return symbol
        # The list delegate caches by ink, including the selected row's alpha.
        tinted = QtGui.QIcon()
        for size in (16, 32, 64):
            pixmap = symbol.pixmap(size, size)
            painter = QtGui.QPainter(pixmap)
            painter.setCompositionMode(QtGui.QPainter.CompositionMode_SourceIn)
            painter.fillRect(QtCore.QRect(0, 0, size, size), QtGui.QColor(color))
            painter.end()
            tinted.addPixmap(pixmap)
        return tinted
    icon = _qtawesomeIcon(icon_name, owner, color=color)
    return icon if icon is not None else _style(owner).standardIcon(QtWidgets.QStyle.SP_FileIcon)


def _qtawesomeIcon(icon_name: str, owner=None, color: str | None = None) -> QtGui.QIcon | None:
    global _QTAWESOME_MISSING_WARNED
    try:
        import qtawesome as qta
    except Exception as exc:
        if not _QTAWESOME_MISSING_WARNED:
            _iconsLogger().warning(
                'qtawesome is not available; using Qt fallback icons. '
                'Install or refresh the environment with qtawesome>=1.4. '
                f'Import error: {exc}'
            )
            _QTAWESOME_MISSING_WARNED = True
        return None
    try:
        return qta.icon(icon_name, color=color or _paletteIconColor(owner))
    except Exception as exc:
        if icon_name not in _QTAWESOME_ICON_WARNED:
            _iconsLogger().warning(
                f'qtawesome could not create icon {icon_name!r}; using Qt fallback: {exc}'
            )
            _QTAWESOME_ICON_WARNED.add(icon_name)
        return None


def _iconsLogger():
    return initLogger('ImProcessIcons')


def _fallbackIcon(action_id: str, owner=None) -> QtGui.QIcon:
    style = _style(owner)
    standard = _FALLBACK_STANDARDS.get(action_id, QtWidgets.QStyle.SP_FileIcon)
    return style.standardIcon(standard)


def _style(owner=None):
    if owner is not None and hasattr(owner, "style"):
        return owner.style()
    app = QtWidgets.QApplication.instance()
    if app is not None:
        return app.style()
    return QtWidgets.QApplication.style()


def _paletteIconColor(owner=None) -> str:
    if owner is not None and hasattr(owner, "palette"):
        palette = owner.palette()
    else:
        app = QtWidgets.QApplication.instance()
        palette = app.palette() if app is not None else QtGui.QPalette()
    return palette.color(QtGui.QPalette.ButtonText).name()


__all__ = ["IMPROCESS_ICON_NAMES", "improcessIcon", "namedIcon"]
