import os

import qdarkstyle
from qdarkstyle import DarkPalette
from qtpy import QtGui, QtWidgets

from imswitch.imcommon.model import dirtools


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

        QTabBar::tab:selected, QMenu::item:selected, QToolButton:checked,
        QPushButton:hover:enabled {{
            background-color: #375B79;
        }}

        QPushButton[scanAction="run"]:enabled {{
            background-color: #8ADBB7;
            color: #0B1929;
        }}

        QPushButton[scanAction="stop"]:enabled {{
            background-color: #742D43;
            color: #EEECE5;
        }}

        QComboBox {{
            padding-right: 4px;
            min-width: 40px;
        }}

        QPushButton {{
            min-width: 20px;
        }}

        QPushButton:disabled {{
            color: #788D9C;
        }}

        QPushButton:checked {{
            background-color: #375B79;
            border: 2px solid #849FB7;
        }}

        QPushButton:pressed {{
            background-color: #262E38;
        }}

        QScrollArea QWidget QPushButton:disabled {{
            background-color: {DarkPalette.COLOR_BACKGROUND_4};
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
    return baseStyleSheet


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
