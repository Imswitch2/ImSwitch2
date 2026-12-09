"""A serial command that keeps its caller waiting is named in the log."""
import pytest

pytest.importorskip('pyvisa')  # RS232Driver imports pyvisa at module level

from imswitch.imcontrol.model.interfaces import RS232Driver  # noqa: E402
from imswitch.imcontrol.model.managers.rs232 import RS232Manager as module  # noqa: E402

from .test_device_lifecycle import _rs232_info  # noqa: E402


class _Driver:
    def __init__(self, port):
        self.port = port

    def query(self, command):
        if command == 'FAIL':
            raise OSError('link lost')
        return 'ok'

    def close(self):
        pass


class _Recorder:
    def __init__(self):
        self.warnings = []

    def warning(self, message, *args, **kwargs):
        self.warnings.append(message)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(RS232Driver, 'generateDriverClass', lambda _settings: _Driver)
    manager = module.RS232Manager(_rs232_info(), 'piezo')
    manager._rs232port = _Driver('COM10')
    manager._RS232Manager__logger = _Recorder()
    return manager


def test_a_fast_command_is_not_logged(manager):
    assert manager.query('MOVEZ 1u') == 'ok'
    assert manager._RS232Manager__logger.warnings == []


def test_a_slow_command_names_port_command_and_thread(manager, monkeypatch):
    monkeypatch.setattr(module, 'SLOW_CALL_S', 0.0)
    assert manager.query('MOVEZ 1u') == 'ok'
    (line,) = manager._RS232Manager__logger.warnings
    assert "Slow serial query('MOVEZ 1u') on COM10" in line
    assert 'ms in the device call' in line and 'ms waiting for the port' in line
    assert 'on thread MainThread' in line


def test_a_slow_command_that_fails_is_logged_and_still_raises(manager, monkeypatch):
    monkeypatch.setattr(module, 'SLOW_CALL_S', 0.0)
    with pytest.raises(OSError, match='link lost'):
        manager.query('FAIL')
    assert len(manager._RS232Manager__logger.warnings) == 1
