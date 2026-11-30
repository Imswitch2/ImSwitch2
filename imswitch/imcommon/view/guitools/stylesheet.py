import os
from pathlib import Path

import qdarkstyle
from qdarkstyle import DarkPalette
from qtpy import QtGui, QtWidgets

from imswitch.imcommon.model import dirtools


#: The identity Windows groups the taskbar entry under. Without one of its
#: own the process counts as "python" and takes whatever icon was set last.
APP_USER_MODEL_ID = 'ImSwitch2.ImSwitch2'


def applicationIcon() -> QtGui.QIcon:
    """The ImSwitch window and taskbar icon."""
    return QtGui.QIcon(os.path.join(dirtools.DataFileDirs.Root, 'icon.png'))


def applyApplicationIcon(app: QtWidgets.QApplication = None) -> None:
    """Give the application the ImSwitch icon.

    Called when the application is prepared and again after an embedded
    napari viewer was made: napari sets its own logo as the application icon
    whenever it builds a window, which then shows in every title bar and in
    the taskbar.
    """
    app = app or QtWidgets.QApplication.instance()
    if app is not None:
        app.setWindowIcon(applicationIcon())


def applyApplicationIdentity() -> None:
    """On Windows, give the process its own taskbar identity (once, before the
    first window is shown); a no-op elsewhere."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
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
            color: #EEECE5;
            background-color: #0B1929;
            selection-background-color: #375B79;
            selection-color: #EEECE5;
        }}

        QLineEdit, QComboBox, QAbstractSpinBox, QAbstractItemView, QMenu, QToolBar,
        QPushButton, QToolButton, QTabBar::tab {{
            background-color: #11263B;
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
    return baseStyleSheet + skin.read_text(encoding='utf-8').replace('@symbols', symbols)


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
