"""Memory recordings handed from ImControl to ImProcess, keyed by file name."""
from io import BytesIO

import h5py
import numpy as np

from imswitch.imcommon.model.VFileCollection import VFileCollection, VFileItem


def _ramFile(value):
    buffer = BytesIO()
    with h5py.File(buffer, 'w') as file:
        file.create_dataset('Cam', data=np.full((2, 2), value))
    return buffer


def test_a_recording_replaced_by_one_of_the_same_name_is_closed_and_announced(qtbot):
    collection = VFileCollection()
    events = []
    collection.sigDataWillRemove.connect(lambda name: events.append(('will', name)))
    collection.sigDataRemoved.connect(lambda name: events.append(('removed', name)))
    collection.sigDataSet.connect(lambda name, _item: events.append(('set', name)))

    first = _ramFile(1)
    collection['scan_Cam.h5'] = VFileItem(first, '/data/day1/scan_Cam.h5', False)
    second = _ramFile(2)
    collection['scan_Cam.h5'] = VFileItem(second, '/data/day2/scan_Cam.h5', False)

    assert first.closed, 'the replaced recording kept its bytes in RAM'
    assert not second.closed
    assert collection['scan_Cam.h5'].data is second
    assert events == [('set', 'scan_Cam.h5'), ('will', 'scan_Cam.h5'),
                      ('removed', 'scan_Cam.h5'), ('set', 'scan_Cam.h5')]


def test_setting_the_same_recording_again_closes_nothing(qtbot):
    collection = VFileCollection()
    data = _ramFile(1)
    collection['rec.h5'] = VFileItem(data, '/data/rec.h5', False)
    collection['rec.h5'] = VFileItem(data, '/data/rec.h5', True)   # now saved

    assert not data.closed
    assert collection['rec.h5'].savedToDisk is True
