"""The View > Layouts menu and its dialogs, shared by ImControl and ImProcess."""
from __future__ import annotations

from qtpy import QtWidgets

MENU_TOOLTIP = ('Save the way the panels are arranged under a name, and switch between'
                ' saved arrangements. Kept per setup on this computer; never'
                ' touches hardware.')


def fillLayoutsMenu(menu, names, onSave, onSwitch, onDelete, onDefault, defaultToolTip):
    """Rebuild ``menu``: save, the saved names, delete, default."""
    menu.clear()
    saveAction = menu.addAction('Save current layout as…')
    saveAction.setToolTip('Keep the present panel arrangement under a name.')
    saveAction.triggered.connect(lambda _checked=False: onSave())
    menu.addSeparator()
    for name in names:
        action = menu.addAction(name)
        action.setText(name.replace('&', '&&'))  # the name is data, not a mnemonic
        action.setToolTip(f'Arrange the panels as saved in “{name}”.')
        action.triggered.connect(lambda _checked=False, layoutName=name: onSwitch(layoutName))
    if names:
        menu.addSeparator()
    deleteAction = menu.addAction('Delete layout…')
    deleteAction.setEnabled(bool(names))
    deleteAction.triggered.connect(lambda _checked=False: onDelete())
    defaultAction = menu.addAction('Default layout')
    defaultAction.setToolTip(defaultToolTip)
    defaultAction.triggered.connect(lambda _checked=False: onDefault())


def askLayoutName(parent, message=''):
    """Ask for the name to save the layout under; None when cancelled."""
    text, ok = QtWidgets.QInputDialog.getText(
        parent, 'Save current layout',
        (message + '\n\n' if message else '') + 'Name of the layout:')
    return text if ok else None


def askToReplaceLayout(parent, name):
    answer = QtWidgets.QMessageBox.question(
        parent, 'Save current layout', f'A layout named “{name}” exists. Replace it?')
    return answer == QtWidgets.QMessageBox.Yes


def askLayoutToDelete(parent, names):
    """Ask which saved layout to delete and to confirm; None when cancelled."""
    name, ok = QtWidgets.QInputDialog.getItem(
        parent, 'Delete layout', 'Layout to delete:', list(names), 0, False)
    if not ok:
        return None
    answer = QtWidgets.QMessageBox.question(
        parent, 'Delete layout', f'Delete the layout “{name}”? This cannot be undone.')
    return name if answer == QtWidgets.QMessageBox.Yes else None
