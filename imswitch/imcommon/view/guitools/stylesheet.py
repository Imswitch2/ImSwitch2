import os
from pathlib import Path

import qdarkstyle
from qdarkstyle import DarkPalette
from qtpy import QtGui, QtWidgets

from imswitch.imcommon.model import dirtools
from imswitch.imcommon.view.guitools import theme_tokens as tokens


#: The identity Windows groups the taskbar entry under. Without one of its
#: own the process counts as "python" and takes whatever icon was set last.
APP_USER_MODEL_ID = 'ImSwitch2.ImSwitch2'


def _dataIcon(name: str) -> QtGui.QIcon:
    """An icon from the application data folder: the ``.ico`` with all its
    sizes where Qt can read it, else the 256 px ``.png``."""
    root = dirtools.DataFileDirs.Root
    icon = QtGui.QIcon(os.path.join(root, f'{name}.ico'))
    if icon.isNull() or not icon.availableSizes():
        icon = QtGui.QIcon(os.path.join(root, f'{name}.png'))
    return icon


#: The icon applicationIcon() gives: ``icon`` for ImSwitch2, another file of
#: the data folder for another application of the installation (the ImProcess
#: application sets ``improcess_icon``; see imcommon.model.launchmodes).
_applicationIconName = 'icon'


def applicationIcon() -> QtGui.QIcon:
    """The window and taskbar icon of the application this process is."""
    return _dataIcon(_applicationIconName)


def configEditorIcon() -> QtGui.QIcon:
    """The Config Studio's window icon: the ImSwitch icon with a gear."""
    return _dataIcon('config_editor_icon')


def improcessAppIcon() -> QtGui.QIcon:
    """The ImProcess application's icon (``imswitch --modules improcess``)."""
    return _dataIcon('improcess_icon')


def applyApplicationIcon(app: QtWidgets.QApplication = None, iconName: str = None) -> None:
    """Give the application the ImSwitch icon, and keep it.

    ``iconName`` makes another icon of the data folder the application icon
    for the rest of this process, as the ImProcess application does.

    napari makes its own logo the *application* icon whenever it builds a
    window and whenever its theme changes; with a viewer embedded, the napari
    logo then shows in every ImSwitch title bar and in the taskbar. After
    this call a later ``app.setWindowIcon(...)`` from Python sets the ImSwitch
    icon again, whatever it was given. A window that wants its own icon sets
    it on itself (the Config Studio does).
    """
    global _applicationIconName
    if iconName:
        _applicationIconName = iconName
    app = app or QtWidgets.QApplication.instance()
    if app is None:
        return
    icon = applicationIcon()
    QtWidgets.QApplication.setWindowIcon(icon)
    if not getattr(app, '_imswitchIconPinned', False):
        try:
            app.setWindowIcon = lambda _icon=None: QtWidgets.QApplication.setWindowIcon(
                applicationIcon())
            app._imswitchIconPinned = True
        except Exception:
            pass        # a binding that refuses the attribute: icon set once


def applyApplicationIdentity(appId: str = APP_USER_MODEL_ID) -> None:
    """On Windows, give the process its own taskbar identity (once, before the
    first window is shown); a no-op elsewhere."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(appId)
    except Exception:
        pass


def applyApplicationStyle(app: QtWidgets.QApplication) -> None:
    """Apply the bundled typeface and control palette to an application."""
    font_id = QtGui.QFontDatabase.addApplicationFont(
        os.path.join(dirtools.DataFileDirs.Root, 'fonts', 'InstrumentSans.ttf')
    )
    if font_id >= 0:
        font = app.font()
        font.setFamily(QtGui.QFontDatabase.applicationFontFamilies(font_id)[0])
        app.setFont(font)
    app.setStyleSheet(getBaseStyleSheet())


def getBaseStyleSheet():
    baseStyleSheet = qdarkstyle.load_stylesheet(qt_api=os.environ.get('PYQTGRAPH_QT_LIB'))
    baseStyleSheet += f'''
        QWidget:disabled {{
            color: {DarkPalette.COLOR_BACKGROUND_5};
        }}

        QWidget {{
            font-size: 10px;
            color: {tokens.TEXT};
            background-color: {tokens.BACKGROUND};
            selection-background-color: {tokens.ACCENT};
            selection-color: {tokens.TEXT};
        }}

        QLineEdit, QComboBox, QAbstractSpinBox, QAbstractItemView, QMenu, QToolBar,
        QPushButton, QToolButton, QTabBar::tab {{
            background-color: {tokens.SURFACE};
        }}

        QComboBox {{
            padding-right: 4px;
            min-width: 40px;
        }}

        QPushButton {{
            min-width: 20px;
        }}

        QSplitter {{
            background-color: {DarkPalette.COLOR_BACKGROUND_3};
        }}

        QLabel {{
            background-color: transparent;
        }}

        DockLabel {{
            padding: 0;
        }}

        ParameterTree QTreeView::item, ParameterTree QAbstractSpinBox, ParameterTree QComboBox {{
            padding-top: 0;
            padding-bottom: 0;
            margin-top: 0;
            margin-bottom: 0;
            border: none;
        }}

        ParameterTree QComboBox QAbstractItemView {{
            min-width: 128px;
        }}
    '''
    skin = Path(dirtools.DataFileDirs.Root) / 'midnight.qss'
    symbols = (skin.parent / 'icons').as_posix()
    # Diagnostics: IMSWITCH_PLAIN_STYLE=1 leaves the skin out (the look of
    # before it), to tell a slow or stuck restyle apart from other causes.
    if os.environ.get('IMSWITCH_PLAIN_STYLE', '').strip() not in ('', '0'):
        return baseStyleSheet
    return baseStyleSheet + tokens.render(skin.read_text(encoding='utf-8')).replace('@symbols', symbols)


# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
