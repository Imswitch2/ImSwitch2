from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.devices.status import DeviceConnectionState, DeviceRuntimeMode
from imswitch.imcontrol.model.interfaces import LeicaDMIHardware
from imswitch.imcontrol.model.managers.positioners.LeicaDMIZPositionerManager import (
    LeicaDMIZPositionerManager,
)
from imswitch.imcontrol.model.managers.stands.LeicaDMIStandManager import (
    LeicaDMIStandManager,
)


pytestmark = pytest.mark.nohardware
_REAL_LOAD_PRIVATE_COMMANDS = LeicaDMIHardware._loadPrivateCommands


# Synthetic wire commands: CI exercises production hardware logic without
# installing or publishing any Leica protocol identifiers.
COMMANDS = {
    "get_z_position": "ZPOS",
    "get_z_conversion_factor": "ZSCALE",
    "get_z_upper_limit": "ZLIMIT",
    "move_z_relative": "ZMOVE {delta}",
    "set_z_position": "ZSET {position}",
    "set_motor_correction": "CORRECTION {position}",
    "set_fluorescence_mode": "MODE F",
    "set_confocal_mode": "MODE C",
    "set_il_shutter": "SHUTTER I {state}",
    "set_tl_shutter": "SHUTTER T {state}",
    "get_illumination_mode": "GETMODE",
    "get_cube": "GETCUBE",
    "set_cube": "SETCUBE {slot}",
    "get_side_port": "GETPORT",
    "set_side_port": "SETPORT {port}",
    "get_magnification": "GETMAG",
    "set_magnification": "SETMAG {position}",
    "get_il_field_diaphragm": "GETFIELD",
    "set_il_field_diaphragm": "SETFIELD {position}",
    "get_il_aperture_diaphragm": "GETAPERTURE",
    "set_il_aperture_diaphragm": "SETAPERTURE {position}",
}
EVENT_PREFIX = "!"


class FakeLeicaRS232:
    def __init__(self):
        self.position_du = 1000
        self.commands = []
        self.queued_replies = []
        self.read_count = 0
        self.next_reply = None
        self.relative_move_bare_ack = False

    def query(self, cmd):
        self.commands.append(cmd)
        if self.next_reply is not None:
            reply, self.next_reply = self.next_reply, None
            return reply
        code, *args = cmd.split()
        if code == "ZSCALE":
            return "ZSCALE 0.004"
        if code == "ZPOS":
            return f"ZPOS {self.position_du}"
        if code == "ZLIMIT":
            return "ZLIMIT 100000"
        if code == "ZMOVE":
            self.position_du += int(args[0])
            return code if self.relative_move_bare_ack else f"{code} {args[0]}"
        if code == "ZSET":
            self.position_du = int(args[0])
            return f"ZSET {self.position_du}"
        if code == "GETCUBE":
            return "GETCUBE 2 FITC"
        if code == "GETMODE":
            return "GETMODE 0 1"
        if code in ("GETPORT", "GETMAG", "GETFIELD", "GETAPERTURE"):
            return f"{code} 2"
        return code

    def read(self):
        self.read_count += 1
        return self.queued_replies.pop(0) if self.queued_replies else None

    def write(self, cmd):
        self.commands.append(cmd)
        return None

    def reconnectTransport(self):
        return True


class FakeRS232sManager:
    def __init__(self, **devices):
        self._devices = devices

    def __getitem__(self, name):
        return self._devices[name]


@pytest.fixture(autouse=True)
def synthetic_leica_commands(monkeypatch):
    # Patch only the command source, never the real hardware implementation.
    monkeypatch.setattr(LeicaDMIHardware, "_loadPrivateCommands",
                        lambda _logger: (COMMANDS, EVENT_PREFIX))
    with LeicaDMIHardware._CACHE_LOCK:
        LeicaDMIHardware._HARDWARE_CACHE.clear()
        LeicaDMIHardware._FAILED_INITIALIZATIONS.clear()
    yield
    with LeicaDMIHardware._CACHE_LOCK:
        LeicaDMIHardware._HARDWARE_CACHE.clear()
        LeicaDMIHardware._FAILED_INITIALIZATIONS.clear()


def _positioner_info():
    return SimpleNamespace(
        axes=["Z"],
        forPositioning=True,
        forScanning=False,
        resetOnClose=False,
        joystick=False,
        liveUpdate=True,
        hide=False,
        shortcutModifier=None,
        managerProperties={"rs232device": "Leica"},
    )


def _stand_info():
    return SimpleNamespace(
        rs232device="Leica",
        managerProperties={"availableCubes": {1: "DAPI", 2: "EMP_BF"}},
    )


def test_stand_and_z_positioner_share_one_hardware_interface():
    rs232 = FakeLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)

    stand = LeicaDMIStandManager(_stand_info(), rs232sManager=rs232s)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    assert stand._hardware is z._hardware
    assert stand.isConnected()
    assert z.isAvailable
    assert stand.connectionState is DeviceConnectionState.CONNECTED
    assert z.connectionState is DeviceConnectionState.CONNECTED


def test_z_positioner_reports_micrometers_and_refreshes_external_motion():
    rs232 = FakeLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    assert z.position["Z"] == pytest.approx(4.0)

    # Simulate a move made outside ImSwitch. Generic PositionerController live
    # polling calls updatePosition(), which must refresh the cached position.
    rs232.position_du = 1750
    z.updatePosition()
    assert z.position["Z"] == pytest.approx(7.0)


def test_z_positioner_uses_physical_units_for_moves():
    rs232 = FakeLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    z.move(2.0, "Z")
    assert z.position["Z"] == pytest.approx(6.0)
    assert rs232.position_du == 1500

    z.setPosition(8.0, "Z")
    assert z.position["Z"] == pytest.approx(8.0)
    assert rs232.position_du == 2000


def test_z_poll_failure_requires_transport_reconnect_but_keeps_positioner_available():
    class FailingOnceRS232(FakeLeicaRS232):
        fail_next_position = False

        def query(self, cmd):
            if cmd == "ZPOS" and self.fail_next_position:
                self.fail_next_position = False
                raise RuntimeError("temporary serial loss")
            return super().query(cmd)

    rs232 = FailingOnceRS232()
    rs232s = FakeRS232sManager(Leica=rs232)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    rs232.fail_next_position = True
    with pytest.raises(RuntimeError, match="temporary serial loss"):
        z.updatePosition()

    # Availability stays true so PositionerController's guarded live polling
    # keeps retrying instead of permanently hiding the positioner.
    assert z.isAvailable
    assert z.connectionState is DeviceConnectionState.ERROR

    before = list(rs232.commands)
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError, match="reconnect"):
        z.updatePosition()
    assert rs232.commands == before  # polling cannot clear an ambiguous transaction

    result = z.getDeviceLifecycle().reconnect()
    assert result.success
    assert z.connectionState is DeviceConnectionState.CONNECTED


def test_stand_and_z_positioner_share_one_physical_lifecycle():
    rs232 = FakeLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)

    stand = LeicaDMIStandManager(_stand_info(), rs232sManager=rs232s)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    lifecycle = stand.getDeviceLifecycle()
    assert lifecycle is z.getDeviceLifecycle()
    assert lifecycle.hardware_id == stand.getDeviceDescriptorSpec().hardware_id
    assert lifecycle.hardware_id == z.getDeviceDescriptorSpec().hardware_id
    assert lifecycle.capabilities.reconnect


def test_leica_lifecycle_reconnects_mock_transport_and_rebinds_shared_hardware():
    from imswitch.imcontrol.model.devices.status import (
        DeviceManagerStatusMixin,
        DeviceRuntimeMode,
    )

    class ReconnectableLeicaRS232(FakeLeicaRS232, DeviceManagerStatusMixin):
        def __init__(self):
            super().__init__()
            self._real_available = False
            self._setConnectionError(
                "COM unavailable",
                summary="mock fallback active",
                mock_active=True,
            )

        def query(self, cmd):
            if self.runtimeMode is DeviceRuntimeMode.MOCK:
                self.commands.append(cmd)
                return None
            return super().query(cmd)

        def write(self, cmd):
            if self.runtimeMode is DeviceRuntimeMode.MOCK:
                self.commands.append(cmd)
                return None
            return super().write(cmd)

        def reconnectTransport(self):
            self._real_available = True
            self._setConnected("transport reopened")
            return True

    rs232 = ReconnectableLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)
    stand = LeicaDMIStandManager(_stand_info(), rs232sManager=rs232s)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    assert stand._hardware is None
    assert z._hardware is None

    result = stand.getDeviceLifecycle().reconnect()

    assert result.success
    assert "shutters closed" in result.summary
    assert stand._hardware is z._hardware
    assert stand.isConnected()
    assert z.isAvailable
    assert stand.runtimeMode is DeviceRuntimeMode.REAL
    assert z.runtimeMode is DeviceRuntimeMode.REAL
    assert z.position["Z"] == pytest.approx(4.0)
    assert "SHUTTER I 0" in rs232.commands
    assert "SHUTTER T 0" in rs232.commands
    assert {device_id.kind for device_id in result.affected_device_ids} == {
        "stand",
        "positioner",
    }


def test_leica_lifecycle_failed_transport_reconnect_stays_not_connected_and_refuses_commands():
    from imswitch.imcontrol.model.devices.status import (
        DeviceManagerStatusMixin,
        DeviceRuntimeMode,
    )

    class FailedReconnectLeicaRS232(FakeLeicaRS232, DeviceManagerStatusMixin):
        def __init__(self):
            super().__init__()
            self._setConnectionError(
                "COM unavailable",
                summary="mock fallback active",
                mock_active=True,
            )

        def query(self, cmd):
            self.commands.append(cmd)
            return None

        def reconnectTransport(self):
            self._setConnectionError(
                "still unavailable",
                summary="reconnect failed; mock fallback active",
                mock_active=True,
            )
            return False

    rs232 = FailedReconnectLeicaRS232()
    rs232s = FakeRS232sManager(Leica=rs232)
    stand = LeicaDMIStandManager(_stand_info(), rs232sManager=rs232s)
    z = LeicaDMIZPositionerManager(
        _positioner_info(), "Objective Z", rs232sManager=rs232s
    )

    result = stand.getDeviceLifecycle().reconnect()

    assert not result.success
    assert "not connected" in result.summary
    assert stand._hardware is None
    assert z._hardware is None
    # Not connected, not a mock (the Leica stand has none): policy.
    assert stand.runtimeMode is DeviceRuntimeMode.REAL
    assert z.runtimeMode is DeviceRuntimeMode.REAL
    assert stand.connectionState is DeviceConnectionState.ERROR
    assert z.connectionState is DeviceConnectionState.ERROR
    assert not stand.isUsable and not z.isUsable

    # Commands are refused by name; nothing silently "succeeds".
    from imswitch.imcontrol.model.devices import DeviceNotConnectedError
    with pytest.raises(DeviceNotConnectedError, match="Leica stand: setFLUO refused"):
        stand.setFLUO()
    with pytest.raises(DeviceNotConnectedError, match="Objective Z: move refused"):
        z.move(1.0, "Z")
    with pytest.raises(DeviceNotConnectedError):
        z.setPosition(1.0, "Z")


def test_leica_stand_on_a_failed_port_starts_not_connected_not_as_a_mock():
    from imswitch.imcontrol.model.devices.status import DeviceManagerStatusMixin

    class DeadPortRS232(FakeLeicaRS232, DeviceManagerStatusMixin):
        def __init__(self):
            super().__init__()
            self._setConnectionError("COM unavailable", summary="port failed",
                                     mock_active=True)   # the placeholder port

        def query(self, cmd):
            return None

        def reconnectTransport(self):
            return False

    rs232s = FakeRS232sManager(Leica=DeadPortRS232())
    stand = LeicaDMIStandManager(_stand_info(), rs232sManager=rs232s)
    assert stand.runtimeMode is DeviceRuntimeMode.REAL
    assert "not connected" in stand.connectionStatusSummary
    assert not stand.isUsable


def test_reconnect_never_claims_shutters_it_could_not_close():
    """A hardware interface without shutter control: the reconnect must not
    report "illumination shutters closed"."""
    from imswitch.imcontrol.model.managers.LeicaDMILifecycle import LeicaDMILifecycle

    class NoShutters:
        pass

    errors = LeicaDMILifecycle._forceSafeIlluminationOff(NoShutters())
    assert len(errors) == 2
    assert all('not available' in e for e in errors)


def test_production_hardware_drives_all_command_templates():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    assert isinstance(hardware, LeicaDMIHardware.RealLeicaDMIHardware)
    assert hardware.getCube() == (2, 'FITC')
    assert hardware.getIlluminationMode() == 1
    assert hardware.getSidePort() == 2
    assert hardware.getMagnChanger() == 2
    assert hardware.getILFieldDiaphragm() == 2
    assert hardware.getILApertureDiaphragm() == 2
    hardware.setFLUO()
    hardware.setCS()
    hardware.setILshutter(True)
    hardware.setTLshutter(False)
    hardware.setCube(3)
    hardware.setSidePort(1)
    hardware.setMagnChanger(4)
    hardware.setILFieldDiaphragm(12)
    hardware.setILApertureDiaphragm(5)
    hardware.motCorrPos(1)
    assert rs232.commands[-10:] == [
        'MODE F', 'MODE C', 'SHUTTER I 1', 'SHUTTER T 0', 'SETCUBE 3',
        'SETPORT 1', 'SETMAG 4', 'SETFIELD 12', 'SETAPERTURE 5', 'CORRECTION 94',
    ]


def test_stale_and_event_replies_are_drained_without_resending():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    rs232.next_reply = '!ZPOS 9876'
    rs232.queued_replies = ['SETCUBE', 'ZPOS 1250']
    before = len(rs232.commands)
    assert hardware.get_z_position_um() == pytest.approx(5)
    assert rs232.commands[before:] == ['ZPOS']
    assert rs232.read_count == 2
    assert hardware.isConnected()


@pytest.mark.parametrize('reply', ['ZPOS', 'ZPOS bad', 'ZPOS 2 3'])
def test_invalid_position_reply_latches_protocol_failure(reply):
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    rs232.next_reply = reply
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError):
        hardware.get_z_position_um()
    assert not hardware.isConnected()
    before = list(rs232.commands)
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError, match='reconnect'):
        hardware.set_z_position_um(5)
    assert rs232.commands == before


@pytest.mark.parametrize('bare_ack', [False, True])
@pytest.mark.parametrize('method, scale', [
    ('move_z_relative_device_units', 1),
    ('move_z_relative_um', 0.004),
])
def test_relative_move_accepts_bare_ack_and_matching_signed_delta(bare_ack, method, scale):
    rs232 = FakeLeicaRS232()
    rs232.relative_move_bare_ack = bare_ack
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    move = getattr(hardware, method)
    before = len(rs232.commands)
    assert move(263 * scale) == pytest.approx(1263 * scale)
    assert move(-263 * scale) == pytest.approx(1000 * scale)
    # The acknowledged displacement must match the clamped command, not the
    # original request (which would travel past the lower limit).
    assert move(-2000 * scale) == 0
    assert rs232.commands[before:] == ['ZMOVE 263', 'ZMOVE -263', 'ZMOVE -1000']
    assert rs232.position_du == hardware._position == 0
    assert hardware.isConnected()
    assert hardware.get_z_position_device_units() == 0


def test_relative_move_ignores_event_before_matching_ack():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    rs232.next_reply = '!ZMOVE -263'
    rs232.queued_replies = ['ZMOVE -263']
    before = len(rs232.commands)
    assert hardware.move_z_relative_device_units(-263) == 737
    assert rs232.commands[before:] == ['ZMOVE -263']
    assert rs232.read_count == 1
    assert hardware.isConnected()


@pytest.mark.parametrize('reply', ['ZMOVE bad', 'ZMOVE 0', 'ZMOVE -250', 'ZMOVE 250 1', '!ZMOVE'])
def test_ambiguous_relative_move_is_not_replayed(reply):
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    rs232.next_reply = reply
    before = len(rs232.commands)
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError):
        hardware.move_z_relative_um(1)
    assert rs232.commands[before:] == ['ZMOVE 250']
    assert hardware._position == 1000
    assert not hardware.isConnected()
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError, match='reconnect'):
        hardware.move_z_relative_um(1)
    assert rs232.commands[before:] == ['ZMOVE 250']


def test_absolute_move_accepts_bare_ack_and_matching_completion_only():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    rs232.next_reply = 'ZSET'
    assert hardware.set_z_position_device_units(1200) == 1200
    assert hardware.set_z_position_device_units(1300) == 1300
    rs232.next_reply = 'ZSET 999'
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError, match='expected 1400'):
        hardware.set_z_position_device_units(1400)
    assert hardware._position == 1300
    assert not hardware.isConnected()


def test_reply_scan_is_bounded():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    hardware._MAX_REPLY_FRAMES = 3
    rs232.next_reply = '!ZPOS 500'
    rs232.queued_replies = ['STALE', 'OTHER', 'ZPOS 600']
    with pytest.raises(LeicaDMIHardware.LeicaProtocolError, match='scan limit'):
        hardware.get_z_position_device_units()
    assert rs232.read_count == 2
    assert rs232.queued_replies == ['ZPOS 600']


def test_failed_initialization_is_not_retried_until_transport_reopen():
    rs232 = FakeLeicaRS232()
    rs232.next_reply = 'ZPOS invalid'
    assert LeicaDMIHardware.createLeicaDMIHardware(rs232) is None
    assert LeicaDMIHardware.createLeicaDMIHardware(rs232) is None
    assert rs232.commands == ['ZPOS']
    assert rs232.reconnectTransport()
    hardware = LeicaDMIHardware.reconnectLeicaDMIHardware(rs232)
    assert hardware.isConnected()
    assert LeicaDMIHardware.createLeicaDMIHardware(rs232) is hardware


@pytest.mark.parametrize('change', ['missing', 'wrong_argument', 'empty', 'multiline'])
def test_invalid_command_definitions_are_refused_before_any_traffic(monkeypatch, change):
    commands = dict(COMMANDS)
    if change == 'missing':
        del commands['get_cube']
    elif change == 'wrong_argument':
        commands['set_cube'] = 'SETCUBE {wrong}'
    elif change == 'empty':
        commands['set_cube'] = ''
    else:
        commands['set_cube'] = 'SETCUBE {slot}\nOTHER'
    # Exercise the actual loader, with a fake private module.
    loader = _REAL_LOAD_PRIVATE_COMMANDS
    monkeypatch.setattr(LeicaDMIHardware.importlib, 'import_module',
                        lambda name: SimpleNamespace(COMMANDS=commands, EVENT_PREFIX=EVENT_PREFIX))
    monkeypatch.setattr(LeicaDMIHardware, '_loadPrivateCommands', loader)
    rs232 = FakeLeicaRS232()
    assert LeicaDMIHardware.createLeicaDMIHardware(rs232) is None
    assert rs232.commands == []
    assert rs232 not in LeicaDMIHardware._FAILED_INITIALIZATIONS


def test_missing_private_commands_do_not_send_or_create_hardware(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError(name, name=name)
    monkeypatch.setattr(LeicaDMIHardware.importlib, 'import_module', missing)
    monkeypatch.setattr(LeicaDMIHardware, '_loadPrivateCommands', _REAL_LOAD_PRIVATE_COMMANDS)
    rs232 = FakeLeicaRS232()
    assert LeicaDMIHardware.createLeicaDMIHardware(rs232) is None
    assert not rs232.commands


def test_position_limits_and_conversion_are_preserved():
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    assert hardware.set_z_position_um(9999) == pytest.approx(400)
    assert rs232.position_du == 100000
    assert hardware.move_z_relative_um(-9999) == 0
    assert rs232.position_du == 0


def test_valid_private_command_file_is_loaded_without_a_private_driver(monkeypatch):
    monkeypatch.setattr(LeicaDMIHardware.importlib, 'import_module',
                        lambda name: SimpleNamespace(COMMANDS=dict(COMMANDS),
                                                     EVENT_PREFIX=EVENT_PREFIX))
    monkeypatch.setattr(LeicaDMIHardware, '_loadPrivateCommands', _REAL_LOAD_PRIVATE_COMMANDS)
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(rs232)
    assert isinstance(hardware, LeicaDMIHardware.RealLeicaDMIHardware)
    assert rs232.commands == ['ZPOS', 'ZSCALE', 'ZLIMIT']


def test_calibration_lut_does_not_require_a_conversion_factor(tmp_path):
    calibration = tmp_path / 'calibration.csv'
    # The calibration's second column is in millimetres.
    calibration.write_text('0 0\n100000 0.4\n', encoding='utf-8')
    rs232 = FakeLeicaRS232()
    hardware = LeicaDMIHardware.createLeicaDMIHardware(
        rs232, managerProperties={'calibCsvPath': str(calibration)})
    assert hardware.has_z_position_um()
    assert hardware.get_z_position_um() == pytest.approx(4.0)
    assert hardware.set_z_position_um(8.0) == pytest.approx(8.0)
    assert 'ZSCALE' not in rs232.commands
    assert 'ZSET 2000' in rs232.commands
    before = list(rs232.commands)
    with pytest.raises(RuntimeError, match='non-finite'):
        hardware.set_z_position_um(1000)
    assert rs232.commands == before
