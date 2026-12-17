import threading
import time

import pytest

from imswitch.imcontrol.model.SetupInfo import PositionerInfo
from imswitch.imcontrol.model.interfaces.RS232Driver_mock import MockRS232Driver
from imswitch.imcontrol.model.managers.positioners.PiezoconceptZManager import (
    PiezoconceptZManager,
)
from imswitch.imcontrol.model.managers.positioners.PiezoconceptZManager2 import (
    PiezoconceptZManager2,
)

pytestmark = pytest.mark.nohardware


def _positioner_info(manager_properties=None):
    return PositionerInfo(
        analogChannel=None,
        digitalLine=None,
        managerName='PiezoconceptZManager',
        managerProperties=manager_properties or {'rs232device': 'missing-device'},
        axes=['Z'],
        forPositioning=True,
        resetOnClose=False,
        liveUpdate=True,
    )


class _MissingRS232Manager(dict):
    """Stands in for lowLevelManagers['rs232sManager'] when no RS232 device
    is configured, matching how MHXYStageManager's fallback is exercised."""

    def __getitem__(self, key):
        raise KeyError(key)


class _ScriptedRS232:
    def __init__(self, queryReplies, readReplies=()):
        self.queryReplies = list(queryReplies)
        self.readReplies = list(readReplies)
        self.commands = []

    def query(self, command):
        self.commands.append(command)
        return self.queryReplies.pop(0)

    def read(self):
        if not self.readReplies:
            return None
        return self.readReplies.pop(0)


class _ConcurrentRS232:
    def __init__(self):
        self._stateLock = threading.Lock()
        self.activeQueries = 0
        self.maxActiveQueries = 0

    def query(self, command):
        with self._stateLock:
            self.activeQueries += 1
            self.maxActiveQueries = max(
                self.maxActiveQueries, self.activeQueries
            )
        try:
            # Release the GIL long enough for an unprotected second caller to
            # enter query(). A manager-level lock must keep this at one.
            time.sleep(0.02)
            return '12.5 um' if command == 'GET_Z' else 'Ok'
        finally:
            with self._stateLock:
                self.activeQueries -= 1

    def read(self):
        return None


def _manager_with_rs232(managerClass, rs232):
    return managerClass(
        _positioner_info({'rs232device': 'piezo'}),
        'Z-piezo',
        rs232sManager={'piezo': rs232},
    )


@pytest.mark.parametrize('managerClass', [PiezoconceptZManager, PiezoconceptZManager2])
def test_a_missing_rs232_device_is_an_error_without_the_opt_in(managerClass):
    with pytest.raises(RuntimeError, match="'missing-device' is not available.*onFailure"):
        managerClass(_positioner_info(), 'Z-piezo', rs232sManager=_MissingRS232Manager())


def test_piezoconceptz_manager_falls_back_to_mock_rs232(caplog):
    # The mock is an explicit opt-in: without it a missing rs232 device is an
    # error (see test_a_missing_rs232_device_is_an_error_without_the_opt_in).
    manager = PiezoconceptZManager(
        _positioner_info({'rs232device': 'missing-device', 'useMockOnFailure': True}),
        'Z-piezo',
        rs232sManager=_MissingRS232Manager(),
    )

    assert isinstance(manager._rs232Manager, MockRS232Driver)

    manager.setPosition(5.0, 'Z')
    manager.move(1.5, 'Z')

    assert manager.position['Z'] == pytest.approx(6.5)


def test_piezoconceptz_manager2_falls_back_to_mock_rs232():
    manager = PiezoconceptZManager2(
        _positioner_info({'rs232device': 'missing-device', 'useMockOnFailure': True}),
        'Z-piezo-v2',
        rs232sManager=_MissingRS232Manager(),
    )

    assert isinstance(manager._rs232Manager, MockRS232Driver)

    manager.setPosition(5.0, 'Z')
    manager.move(1.5, 'Z')

    assert manager.position['Z'] == pytest.approx(6.5)

    # get_abs() must tolerate the mock driver's None reply instead of raising.
    assert manager.get_abs() == pytest.approx(6.5)


@pytest.mark.parametrize(
    'managerClass', [PiezoconceptZManager, PiezoconceptZManager2]
)
def test_piezoconcept_get_abs_skips_null_padded_move_ack(managerClass):
    rs232 = _ScriptedRS232(
        queryReplies=['Ok\x00'],
        readReplies=['12.345 um\x00'],
    )
    manager = _manager_with_rs232(managerClass, rs232)

    assert manager.get_abs() == pytest.approx(12.345)
    assert manager._position['Z'] == pytest.approx(12.345)
    assert rs232.commands == ['GET_Z']


@pytest.mark.parametrize(
    'managerClass', [PiezoconceptZManager, PiezoconceptZManager2]
)
def test_piezoconcept_move_drains_reply_until_ack(managerClass):
    rs232 = _ScriptedRS232(
        queryReplies=['9.5 um'],
        readReplies=['Ok\x00'],
    )
    manager = _manager_with_rs232(managerClass, rs232)

    manager.move(1.0, 'Z')

    assert manager._position['Z'] == pytest.approx(1.0)
    assert rs232.commands == ['MOVRZ +1.0u']


@pytest.mark.parametrize(
    'managerClass', [PiezoconceptZManager, PiezoconceptZManager2]
)
def test_piezoconcept_serializes_move_and_position_queries(managerClass):
    rs232 = _ConcurrentRS232()
    manager = _manager_with_rs232(managerClass, rs232)
    start = threading.Barrier(3)

    def move():
        start.wait()
        manager.move(1.0, 'Z')

    def readPosition():
        start.wait()
        manager.get_abs()

    threads = [
        threading.Thread(target=move),
        threading.Thread(target=readPosition),
    ]
    for thread in threads:
        thread.start()
    start.wait()
    for thread in threads:
        thread.join(timeout=1)

    assert all(not thread.is_alive() for thread in threads)
    assert rs232.maxActiveQueries == 1


class _AnsweringRS232:
    """A serial port that acknowledges every move and records what was sent."""

    def __init__(self):
        self.commands = []

    def query(self, command):
        self.commands.append(command)
        return '0.000 um' if command == 'GET_Z' else 'Ok'

    def read(self):
        return None


def _piezo2(rangeUm=300):
    rs232 = _AnsweringRS232()
    properties = {'rs232device': 'piezo'}
    if rangeUm is not None:
        properties['rangeUm'] = rangeUm if isinstance(rangeUm, list) else [0, rangeUm]
    manager = PiezoconceptZManager2(
        _positioner_info(properties), 'Z-piezo', rs232sManager={'piezo': rs232})
    return manager, rs232


def test_the_stage_goes_to_the_middle_of_its_range_once_at_start_up():
    # Wanted, not an accident: centred, the piezo has travel both ways. This
    # pins it so that it is not removed as a "nothing moves at start-up" fix.
    manager, rs232 = _piezo2(rangeUm=300)

    assert rs232.commands == ['MOVEZ 150.0u']
    assert manager._position['Z'] == 150


def test_without_a_range_the_stage_is_not_moved_at_start_up():
    manager, rs232 = _piezo2(rangeUm=None)

    assert rs232.commands == []


@pytest.mark.parametrize('target', [-0.5, 300.5, float('nan')])
def test_an_absolute_target_outside_the_travel_is_refused_and_nothing_is_sent(target):
    manager, rs232 = _piezo2(rangeUm=300)
    rs232.commands.clear()

    manager.setPosition(target, 'Z')

    assert rs232.commands == []
    assert manager._position['Z'] == 150               # where it was


def test_a_relative_move_that_would_leave_the_travel_is_refused():
    manager, rs232 = _piezo2(rangeUm=300)
    rs232.commands.clear()

    manager.move(200, 'Z')                              # 150 + 200 > 300
    manager.move(-151, 'Z')                             # 150 - 151 < 0
    assert rs232.commands == [] and manager._position['Z'] == 150

    manager.move(100, 'Z')
    manager.setPosition(300, 'Z')                       # the ends are inside
    manager.setPosition(0, 'Z')
    assert rs232.commands == ['MOVRZ +100.0u', 'MOVEZ 300.0u', 'MOVEZ 0.0u']


@pytest.mark.parametrize('managerClass', [PiezoconceptZManager, PiezoconceptZManager2])
def test_simulate_always_is_a_configured_mock_that_never_looks_for_the_rs232_device(managerClass):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode

    info = _positioner_info({'rs232device': 'piezo'})
    import dataclasses
    info = dataclasses.replace(info, simulate='always')
    manager = managerClass(info, 'Z-piezo', rs232sManager=_MissingRS232Manager())

    assert isinstance(manager._rs232Manager, MockRS232Driver)
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.NOT_APPLICABLE


def test_a_single_number_range_is_zero_to_x_and_centres_the_same_as_before():
    # format 1 wrote rangeUm: 301 (and range_um); the stage went to range // 2
    rs232 = _AnsweringRS232()
    info = _positioner_info({'rs232device': 'piezo', 'range_um': 301})
    info = PositionerInfo(**{**info.__dict__, 'managerName': 'PiezoconceptZManager2'})
    manager = PiezoconceptZManager2(info, 'Z-piezo', rs232sManager={'piezo': rs232})
    assert manager.rangeUm == [0, 301]
    assert manager._position['Z'] == 301 // 2
    assert rs232.commands == ['MOVEZ 150.0u']


def test_a_range_with_a_nonzero_minimum_centres_in_the_middle_and_limits_moves():
    rs232b = _AnsweringRS232()
    m = PiezoconceptZManager2(
        _positioner_info({'rs232device': 'piezo', 'rangeUm': [100, 300]}), 'Z-piezo',
        rs232sManager={'piezo': rs232b})
    assert m._position['Z'] == 200
    rs232b.commands.clear()
    m.setPosition(50, 'Z')
    assert rs232b.commands == []


def test_range_um_property_is_none_without_a_range():
    manager, _ = _piezo2(rangeUm=None)
    assert manager.rangeUm is None
