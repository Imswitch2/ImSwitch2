"""Shared Fixed/Follow selector, independent of component value schemas."""
from qtpy import QtWidgets


def addBindingSourceControls(layout, choices, *, kind='fixed', reference=None,
                             allowCapture=False, capture=False,
                             fixedKind='fixed', followKind='follow', fixedLabel=None):
    source = QtWidgets.QComboBox()
    if allowCapture:
        source.addItem('Capture current', 'capture')
    source.addItem(fixedLabel or ('Fixed (current value)' if capture else 'Fixed'), fixedKind)
    refs = QtWidgets.QComboBox()
    for choice in choices:
        refs.addItem(str(choice.get('label', choice.get('value'))), choice.get('value'))
    if kind == followKind and reference is not None and refs.findData(reference) < 0:
        refs.insertItem(0, f'Unavailable: {reference}', reference)
    if refs.count():
        source.addItem('Follow', followKind)
        if capture:
            refs.insertItem(0, 'Select reference…', None)
            refs.setCurrentIndex(0)
    index = refs.findData(reference)
    if reference is not None and index >= 0:
        refs.setCurrentIndex(index)
    source.setCurrentIndex(max(0, source.findData(kind)))
    layout.addWidget(source)
    layout.addWidget(refs, 1)

    def sync(*_):
        refs.setVisible(source.currentData() == followKind)
    source.currentIndexChanged.connect(sync)
    sync()
    return source, refs
