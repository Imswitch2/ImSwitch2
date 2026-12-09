"""Small descriptor-driven form for editing a saved compound value (no hardware)."""
from copy import deepcopy

from qtpy import QtWidgets


def _fieldEditor(spec, value):
    kind = spec.get('kind')
    if kind in ('bool', 'enum'):
        control = QtWidgets.QComboBox()
        choices = ([{'label': 'ON', 'value': True}, {'label': 'OFF', 'value': False}]
                   if kind == 'bool' else spec.get('choices', []))
        for choice in choices:
            control.addItem(str(choice.get('label', choice.get('value'))), choice.get('value'))
        index = control.findData(value)
        if index < 0:
            control.insertItem(0, f'Unavailable: {value}', value)
            index = 0
        control.setCurrentIndex(index)
        return control, control.currentData
    if kind in ('int', 'float'):
        if kind == 'int':
            control = QtWidgets.QSpinBox()
            control.setRange(min(int(spec.get('minimum', -2147483647)), int(value)),
                             max(int(spec.get('maximum', 2147483647)), int(value)))
        else:
            control = QtWidgets.QDoubleSpinBox()
            control.setDecimals(int(spec.get('decimals', 9)))
            control.setRange(min(float(spec.get('minimum', -1e12)), float(value)),
                             max(float(spec.get('maximum', 1e12)), float(value)))
        control.setSuffix(spec.get('unit', ''))
        control.setKeyboardTracking(False)
        control.setValue(value)
        # Do not round an unchanged saved value merely by opening the dialog.
        displayed = control.value()
        return control, lambda: value if control.value() == displayed else control.value()
    if kind == 'string':
        control = QtWidgets.QLineEdit(str(value))
        return control, control.text
    # Retain saved fields for devices/parameters not present in today's catalog.
    control = QtWidgets.QLabel(str(value))
    control.setToolTip('No current editor available for this saved field.')
    return control, lambda: deepcopy(value)


def editCompoundValue(parent, spec, value, *, title, execute):
    """Return a detached mapping on OK, None on Cancel. No draft mutation here."""
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QtWidgets.QVBoxLayout(dialog)
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    content = QtWidgets.QWidget()
    form = QtWidgets.QFormLayout(content)
    fields = {field['key']: field for field in spec.get('fields', [])}
    readers = {}
    for key, saved in value.items():
        field = fields.get(key, {})
        control, getter = _fieldEditor(field, saved)
        control.setObjectName(str(key))
        form.addRow(str(field.get('label', key)), control)
        readers[key] = getter
    scroll.setWidget(content)
    layout.addWidget(scroll)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok |
                                         QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(360, min(500, max(160, 85 + 36 * len(readers))))
    if execute(dialog) != QtWidgets.QDialog.Accepted:
        return None
    return {key: deepcopy(getter()) for key, getter in readers.items()}
