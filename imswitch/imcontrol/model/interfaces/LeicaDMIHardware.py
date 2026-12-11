"""Shared Leica DMI implementation; proprietary command definitions are local data."""

import importlib
import math
import threading
import time
import weakref
from collections.abc import Mapping
from string import Formatter

import numpy as np
from scipy.interpolate import interp1d


_PRIVATE_MODULE_NAME = "imswitch.imcontrol.model.interfaces.LeicaDMICommands_private"
_CACHE_LOCK = threading.RLock()
_HARDWARE_CACHE = weakref.WeakKeyDictionary()
_FAILED_INITIALIZATIONS = weakref.WeakKeyDictionary()


def createLeicaDMIHardware(rs232Manager, *, managerProperties=None, logger=None):
    """Create or return the shared Leica DMI hardware interface.

    Returns ``None`` when private command definitions are unavailable or when the
    hardware cannot be reached.
    """
    if rs232Manager is None:
        _log(logger, "error", "Leica DMI hardware unavailable: no RS232 manager was provided.")
        return None

    managerProperties = managerProperties or {}

    with _CACHE_LOCK:
        hardware = _HARDWARE_CACHE.get(rs232Manager)
        if hardware is not None:
            if _isConnected(hardware):
                _configureHardware(hardware, managerProperties, logger)
            if _isConnected(hardware):
                return hardware

            _log(
                logger,
                "warning",
                "Leica DMI hardware unavailable: cached hardware interface is not connected.",
            )
            return None

        if rs232Manager in _FAILED_INITIALIZATIONS:
            _log(logger, "warning", "Leica DMI startup previously failed; reconnect the transport before retrying.")
            return None

        definitions = _loadPrivateCommands(logger)
        if definitions is None:
            return None
        commands, event_prefix = definitions
        try:
            hardware = RealLeicaDMIHardware(
                rs232Manager,
                commands=commands,
                event_prefix=event_prefix,
                managerProperties=managerProperties,
                logger=logger,
            )
        except Exception as exc:
            _FAILED_INITIALIZATIONS[rs232Manager] = str(exc)
            _log(
                logger,
                "error",
                "Leica DMI hardware unavailable: private commands loaded, "
                f"but connection failed: {exc}",
            )
            return None

        if not _isConnected(hardware):
            _FAILED_INITIALIZATIONS[rs232Manager] = "Leica probe failed"
            _log(
                logger,
                "error",
                "Leica DMI hardware unavailable: private commands loaded, "
                "but connection probe failed.",
            )
            return None

        _HARDWARE_CACHE[rs232Manager] = hardware
        return hardware


def reconnectLeicaDMIHardware(
    rs232Manager, *, managerPropertiesSequence=None, logger=None
):
    """Revalidate or create the shared Leica interface after RS232 reconnect.

    Existing hardware-interface identity is preserved when one was already
    created. This matters for the stand and objective-Z managers, which share
    the same object. When startup never produced an interface (for example
    because RS232 fell back to mock), a new shared interface is created.
    """
    configurations = list(managerPropertiesSequence or [{}])
    if not configurations:
        configurations = [{}]

    with _CACHE_LOCK:
        hardware = _HARDWARE_CACHE.get(rs232Manager)

        if hardware is None:
            # This entry point is called only after a real transport reopen.
            _FAILED_INITIALIZATIONS.pop(rs232Manager, None)
            hardware = createLeicaDMIHardware(
                rs232Manager,
                managerProperties=configurations[0],
                logger=logger,
            )
            remaining = configurations[1:]
        else:
            reconnect = getattr(hardware, "reconnect", None)
            if callable(reconnect):
                try:
                    reconnect()
                except Exception as exc:
                    _log(
                        logger,
                        "error",
                        f"Leica DMI reconnect probe failed: {exc}",
                    )
                    return None
            elif not _isConnected(hardware):
                _log(
                    logger,
                    "error",
                    "Leica DMI reconnect unavailable: cached interface is disconnected.",
                )
                return None
            remaining = configurations

        if hardware is None or not _isConnected(hardware):
            return None

        for config in remaining:
            _configureHardware(hardware, config, logger)
            if not _isConnected(hardware):
                return None
        return hardware


# Stable semantic command names and their required template arguments. No wire
# identifiers are stored in this module. New operations may add keys here.
_COMMAND_FIELDS = {
    'get_z_position': (),
    'get_z_conversion_factor': (),
    'get_z_upper_limit': (),
    'move_z_relative': ('delta',),
    'set_z_position': ('position',),
    'set_motor_correction': ('position',),
    'set_fluorescence_mode': (),
    'set_confocal_mode': (),
    'set_il_shutter': ('state',),
    'set_tl_shutter': ('state',),
    'get_illumination_mode': (),
    'get_cube': (),
    'set_cube': ('slot',),
    'get_side_port': (),
    'set_side_port': ('port',),
    'get_magnification': (),
    'set_magnification': ('position',),
    'get_il_field_diaphragm': (),
    'set_il_field_diaphragm': ('position',),
    'get_il_aperture_diaphragm': (),
    'set_il_aperture_diaphragm': ('position',),
}


def _validateCommands(commands, event_prefix):
    """Check the complete command contract before any serial traffic."""
    if not isinstance(commands, Mapping):
        raise ValueError("COMMANDS must be a mapping")
    if (not isinstance(event_prefix, str) or not event_prefix
            or any(c.isspace() for c in event_prefix)):
        raise ValueError("EVENT_PREFIX must be a nonempty string without whitespace")
    missing = set(_COMMAND_FIELDS) - set(commands)
    if missing:
        raise ValueError(f"Missing Leica command definitions: {sorted(missing)}")
    validated = {}
    for name, fields in _COMMAND_FIELDS.items():
        template = commands[name]
        if (not isinstance(template, str) or not template.strip()
                or template != template.strip() or '\r' in template or '\n' in template):
            raise ValueError(f"Invalid Leica command template: {name}")
        try:
            parsed = list(Formatter().parse(template))
            actual = [field for _, field, _, _ in parsed if field is not None]
            if (sorted(actual) != sorted(fields)
                    or any(spec or conversion for _, field, spec, conversion in parsed
                           if field is not None)
                    or '{' in template.split()[0] or '}' in template.split()[0]
                    or template.startswith(event_prefix)):
                raise ValueError
            template.format(**{field: 0 for field in fields})
        except (ValueError, KeyError, IndexError) as exc:
            raise ValueError(f"Invalid Leica command arguments: {name}") from exc
        validated[name] = template
    return validated, event_prefix


def _loadPrivateCommands(logger):
    try:
        module = importlib.import_module(_PRIVATE_MODULE_NAME)
        return _validateCommands(module.COMMANDS, module.EVENT_PREFIX)
    except ModuleNotFoundError as exc:
        if exc.name == _PRIVATE_MODULE_NAME:
            _log(logger, "error", "Leica DMI hardware unavailable: private command file "
                 "LeicaDMICommands_private.py is not installed.")
        else:
            _log(logger, "error", f"Leica private command dependency could not be imported: {exc}")
    except Exception as exc:
        _log(logger, "error", f"Leica private command definitions unavailable: {exc}")
    return None


def _configureHardware(hardware, managerProperties, logger):
    configure = getattr(hardware, "configure", None)
    if configure is None:
        return

    try:
        configure(managerProperties or {})
    except Exception as exc:
        _log(logger, "warning", f"Leica DMI hardware configuration failed: {exc}")


def _isConnected(hardware):
    isConnected = getattr(hardware, "isConnected", None)
    if isConnected is None:
        return True
    return bool(isConnected())


def _log(logger, level, message):
    if logger is None:
        return

    logMethod = getattr(logger, level, None)
    if logMethod is not None:
        logMethod(message)


class LeicaProtocolError(RuntimeError):
    """A complete, valid matching reply was not obtained."""


class RealLeicaDMIHardware:
    # Bound stale/event frames without transmitting additional requests. The
    # underlying transport still owns each individual I/O timeout.
    _MAX_REPLY_FRAMES = 32
    _REPLY_WINDOW_S = 5.0

    def __init__(self, rs232Manager, *, commands, event_prefix, managerProperties=None, logger=None):
        self._commands, self._event_prefix = _validateCommands(commands, event_prefix)
        self.__logger = logger
        self._rs232Manager = rs232Manager
        self._lock = threading.RLock()
        self._is_connected = False
        self._connection_error = None
        self._needs_reconnect = False

        self._lut_du_to_nm = None
        self._lut_nm_to_du = None
        self._z_um_per_count = None
        self._value_units = "arb"
        self._position = 0
        self._z_lower_limit_du = 0
        self._z_upper_limit_du = None

        self._probe_connection()
        self.configure(managerProperties or {})
        self._load_z_limits()

    # ------------------------------------------------------------------
    # Connection handling
    # ------------------------------------------------------------------

    def configure(self, managerProperties):
        try:
            calib_csv_path = managerProperties["calibCsvPath"]
        except (TypeError, KeyError):
            if self._z_um_per_count is None and not self._needs_reconnect:
                self._load_z_conversion_factor()
            return

        try:
            self.create_lut_from_calib(calib_csv_path)
            self._value_units = "um"
            return
        except Exception as exc:
            if self.__logger is not None:
                self.__logger.warning(
                    "Could not load Leica DMI Z calibration LUT from "
                    f"{calib_csv_path}: {exc}"
                )

        if self._z_um_per_count is None and not self._needs_reconnect:
            self._load_z_conversion_factor()

    def _load_z_conversion_factor(self):
        # A failed transaction must not be hidden by optional calibration
        # handling. A valid but unusable factor remains a configuration issue.
        conversion_factor = self._query_float(self._command("get_z_conversion_factor"))

        if conversion_factor is None or conversion_factor <= 0:
            if self.__logger is not None:
                self.__logger.warning(
                    "Leica DMI Z conversion factor is unavailable or invalid."
                )
            return

        self._z_um_per_count = conversion_factor
        self._value_units = "um"

    def _load_z_limits(self):
        self._z_upper_limit_du = self.get_z_upper_limit_device_units(refresh=True)

    def _probe_connection(self):
        # A probe alone must never clear a failed transaction. Only the
        # lifecycle reconnect entry point may do so after reopening RS232.
        with self._lock:
            self._require_usable_transaction()
            try:
                self._position = self._query_int(self._command("get_z_position"), single_value=True)
            except Exception as exc:
                self._mark_disconnected_on_error(exc)
                raise RuntimeError(f"connection probe failed: {exc}") from exc

    def reconnect(self):
        """Revalidate the existing shared interface after RS232 reopen."""
        with self._lock:
            # Contract: called by reconnectLeicaDMIHardware only after a real
            # transport reopen. The RS232 manager has no reopen-generation API.
            self._needs_reconnect = False
            self._is_connected = False
            self._probe_connection()
            self._load_z_limits()
            if not self.has_z_position_um():
                self._load_z_conversion_factor()
            if not self.isConnected():
                raise LeicaProtocolError(self._connection_error or "Leica reconnect failed")

    def isConnected(self):
        return self._is_connected

    @property
    def connectionError(self):
        return self._connection_error

    def _mark_disconnected_on_error(self, exception):
        was_connected = self._is_connected
        self._is_connected = False
        self._needs_reconnect = True
        self._connection_error = str(exception)

        if was_connected and self.__logger is not None:
            self.__logger.warning(f"Leica DMI communication failed: {exception}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_usable_transaction(self):
        if self._needs_reconnect:
            raise LeicaProtocolError(
                "Leica transaction state uncertain; reconnect the stand before further commands. "
                + (self._connection_error or "")
            )

    def _command(self, name, **values):
        return self._commands[name].format(**values)

    def _query(self, cmd, *, expect_payload=True, validate=None):
        """Send exactly once; read until the matching complete reply arrives.

        The shared Leica lock covers the entire request/reply transaction.
        Never resend a command on a mismatched reply or an ambiguous timeout:
        the original command (especially relative Z motion) may have executed.
        """
        with self._lock:
            self._require_usable_transaction()
            started = time.monotonic()
            try:
                reply = self._rs232Manager.query(cmd)
                for index in range(self._MAX_REPLY_FRAMES):
                    if reply is None:
                        raise LeicaProtocolError(f"No reply for Leica DMI command {cmd}")
                    payload = self._strip_expected_reply_prefix(reply, cmd)
                    if payload is not None:
                        if expect_payload:
                            if not payload:
                                raise LeicaProtocolError(f"Missing payload for {cmd}: {reply!r}")
                            if validate is not None:
                                validate(payload)
                        elif payload:
                            if validate is None:
                                # Do not silently interpret an unknown status or
                                # echo as a successful acknowledgement.
                                raise LeicaProtocolError(f"Unexpected acknowledgement for {cmd}: {reply!r}")
                            validate(payload)
                        self._is_connected = True
                        self._connection_error = None
                        return reply
                    if self.__logger is not None:
                        self.__logger.debug(f"Ignoring unexpected Leica DMI reply for {cmd}: {reply!r}")
                    if (index + 1 >= self._MAX_REPLY_FRAMES or
                            time.monotonic() - started >= self._REPLY_WINDOW_S):
                        break
                    # Read only; another query would produce another reply.
                    reply = self._rs232Manager.read()
                raise LeicaProtocolError(f"No matching reply for {cmd} within reply scan limit")
            except Exception as exc:
                self._mark_disconnected_on_error(exc)
                raise

    def _write(self, cmd, *, expected_position=None, expected_delta=None):
        # The DMI Z absolute-position completion may include the
        # reached position; accept it only if it matches the requested target.
        # Relative moves may acknowledge the requested signed displacement.
        # Other setters retain the observed bare-code ACK contract until their
        # payload formats are verified on the actual stand.
        validate = None
        if expected_position is not None:
            target = int(expected_position)

            def validate(payload):
                try:
                    position = int(payload)
                except ValueError as exc:
                    raise LeicaProtocolError(f"Invalid Z completion for {cmd}: {payload!r}") from exc
                if position != target:
                    raise LeicaProtocolError(
                        f"Z completion for {cmd} reported {position}, expected {target}"
                    )

        elif expected_delta is not None:
            delta = int(expected_delta)

            def validate(payload):
                try:
                    acknowledged_delta = int(payload)
                except ValueError as exc:
                    raise LeicaProtocolError(f"Invalid Z movement acknowledgement for {cmd}: {payload!r}") from exc
                if acknowledged_delta != delta:
                    raise LeicaProtocolError(
                        f"Z movement acknowledgement for {cmd} reported {acknowledged_delta}, expected {delta}"
                    )

        return self._query(cmd, expect_payload=False, validate=validate)

    def _strip_reply_prefix(self, reply, cmd=None):
        if reply is None:
            return reply

        reply = str(reply).strip()

        if cmd is not None:
            cmd = str(cmd).strip()
            if reply.startswith(cmd + " "):
                return reply[len(cmd) + 1:]
            if reply.startswith(self._event_prefix + cmd + " "):
                return reply[len(self._event_prefix) + len(cmd) + 1:]

        width = len(self._command("get_z_position").split()[0])
        if len(reply) > width + 1 and reply[width] == " ":
            return reply[width + 1:]

        return reply

    def _query_int(self, cmd, default=None, *, single_value=False):
        def validate(payload):
            try:
                values = [int(value) for value in payload.split()]
                if single_value and len(values) != 1:
                    raise ValueError("expected one Z value")
            except ValueError as exc:
                raise LeicaProtocolError(f"Invalid integer reply for {cmd}: {payload!r}") from exc

        reply = self._query(cmd, validate=validate)
        return int(self._strip_expected_reply_prefix(reply, cmd).split()[0])

    def _query_float(self, cmd, default=None):
        def validate(payload):
            try:
                value = float(payload)
                if not math.isfinite(value):
                    raise ValueError("non-finite")
            except (ValueError, IndexError) as exc:
                raise LeicaProtocolError(f"Invalid float reply for {cmd}: {payload!r}") from exc
        reply = self._query(cmd, validate=validate)
        return float(self._strip_expected_reply_prefix(reply, cmd))

    def _strip_expected_reply_prefix(self, reply, cmd):
        if reply is None:
            return None
        reply = str(reply).strip()
        code = str(cmd).split()[0]
        # The event prefix denotes an unsolicited event, not a reply.
        # Even a same-code event must not complete a transaction.
        if reply.startswith(self._event_prefix):
            return None
        if reply == code:
            return ""
        if reply.startswith(code + " "):
            return reply[len(code) + 1:].strip()
        return None

    def _parse_position_and_label(self, cmd):
        def validate(payload):
            try:
                int(payload.split(maxsplit=1)[0])
            except (ValueError, IndexError) as exc:
                raise LeicaProtocolError(f"Invalid position reply for {cmd}: {payload!r}") from exc

        reply = self._query(cmd, validate=validate)
        parts = self._strip_expected_reply_prefix(reply, cmd).split(maxsplit=1)
        return int(parts[0]), parts[1] if len(parts) == 2 else None

    # ------------------------------------------------------------------
    # Legacy Z control
    # ------------------------------------------------------------------

    def move(self, value, *args):
        return self.move_z_relative_device_units(value)

    def setPosition(self, value, *args):
        return self.set_z_position_device_units(value)

    def move_z_relative_device_units(self, value):
        with self._lock:
            self._require_usable_transaction()
            value = int(value)
            actual_position = self._position

            target_position = self._clamp_z_position_device_units(actual_position + value)
            delta = target_position - actual_position

            if delta != 0:
                cmd = self._command("move_z_relative", delta=delta)
                if abs(delta) > 132 and self.__logger is not None:
                    self.__logger.warning("Leica DMI Z step bigger than 500 nm.")
                self._write(cmd, expected_delta=delta)

            self._position = target_position
            return self._position

    def set_z_position_device_units(self, value):
        with self._lock:
            value = self._clamp_z_position_device_units(int(value))
            cmd = self._command("set_z_position", position=value)
            self._write(cmd, expected_position=value)

            self._position = value
            return self._position

    def get_z_position_device_units(self):
        with self._lock:
            position = self._query_int(self._command("get_z_position"), single_value=True)
            if position is not None:
                self._position = position
            return position

    def get_z_upper_limit_device_units(self, refresh=False):
        if self._z_upper_limit_du is not None and not refresh:
            return self._z_upper_limit_du

        upper_limit = self._query_int(self._command("get_z_upper_limit"), single_value=True)
        if upper_limit is None:
            if self.__logger is not None:
                self.__logger.warning("Could not read Leica DMI Z upper limit.")
            return self._z_upper_limit_du

        self._z_upper_limit_du = upper_limit
        return self._z_upper_limit_du

    def has_z_position_um(self):
        return bool(self._lut_du_to_nm is not None or self._z_um_per_count is not None)

    def get_z_conversion_factor_um_per_count(self):
        return self._z_um_per_count

    def get_z_position_um(self):
        position_du = self.get_z_position_device_units()
        if position_du is None:
            return None

        return self._device_units_to_um(position_du)

    def set_z_position_um(self, value_um):
        position_du = self._um_to_device_units(value_um)
        position_du = self.set_z_position_device_units(position_du)
        return self._device_units_to_um(position_du)

    def move_z_relative_um(self, dist_um):
        with self._lock:
            self._require_usable_transaction()
            actual_position_du = self._position

            delta_du = self._um_distance_to_device_units(dist_um)
            target_position_du = self._clamp_z_position_device_units(
                actual_position_du + delta_du
            )
            delta_du = target_position_du - actual_position_du

            if delta_du != 0:
                cmd = self._command("move_z_relative", delta=delta_du)
                self._write(cmd, expected_delta=delta_du)

            self._position = target_position_du
            return self._device_units_to_um(self._position)

    def _clamp_z_position_device_units(self, value):
        value = int(value)
        clamped = max(self._z_lower_limit_du, value)

        upper_limit = self.get_z_upper_limit_device_units()
        if upper_limit is not None:
            clamped = min(upper_limit, clamped)

        if clamped != value and self.__logger is not None:
            self.__logger.warning(
                "Leica DMI Z target outside limits; clamped "
                f"{value} -> {clamped} device units."
            )

        return clamped

    def _device_units_to_um(self, value):
        value = float(value)

        if self._lut_du_to_nm is not None:
            value_um = float(self._lut_du_to_nm(value)) / 1000.0
        elif self._z_um_per_count is not None:
            value_um = value * self._z_um_per_count
        else:
            raise RuntimeError(
                "Leica DMI Z micrometer conversion is unavailable. Configure "
                "calibCsvPath or ensure the stand returns a Z conversion factor."
            )

        if not np.isfinite(value_um):
            raise RuntimeError(f"Leica DMI Z conversion returned non-finite value: {value_um}")

        return value_um

    def _um_to_device_units(self, value_um):
        value_um = float(value_um)

        if self._lut_nm_to_du is not None:
            value_du = float(self._lut_nm_to_du(value_um * 1000.0))
        elif self._z_um_per_count is not None:
            value_du = value_um / self._z_um_per_count
        else:
            raise RuntimeError(
                "Leica DMI Z micrometer conversion is unavailable. Configure "
                "calibCsvPath or ensure the stand returns a Z conversion factor."
            )

        if not np.isfinite(value_du):
            raise RuntimeError(f"Leica DMI Z conversion returned non-finite value: {value_du}")

        return int(round(value_du))

    def _um_distance_to_device_units(self, dist_um):
        dist_um = float(dist_um)

        if self._lut_nm_to_du is not None:
            zero_du = float(self._lut_nm_to_du(0.0))
            target_du = float(self._lut_nm_to_du(dist_um * 1000.0))
            value_du = target_du - zero_du
        elif self._z_um_per_count is not None:
            value_du = dist_um / self._z_um_per_count
        else:
            raise RuntimeError(
                "Leica DMI Z micrometer conversion is unavailable. Configure "
                "calibCsvPath or ensure the stand returns a Z conversion factor."
            )

        if not np.isfinite(value_du):
            raise RuntimeError(f"Leica DMI Z distance conversion returned non-finite value: {value_du}")

        return int(round(value_du))

    def get_pos_nm(self):
        pos_um = self.get_z_position_um()
        if pos_um is None:
            return None

        pos_nm = pos_um * 1000.0
        if self.__logger is not None:
            self.__logger.debug(f"objective pos: {pos_nm}")
        return pos_nm

    def set_pos_nm(self, pos_nm):
        return self.set_z_position_um(float(pos_nm) / 1000.0)

    def returnMod(self, reply):
        return self._strip_reply_prefix(reply)

    def position(self, *args):
        return str(self.get_z_position_device_units())

    def motCorrPos(self, value):
        movetopos = int(round(value * 93.83))
        cmd = self._command("set_motor_correction", position=movetopos)
        self._write(cmd)

    # ------------------------------------------------------------------
    # Illumination mode commands
    # ------------------------------------------------------------------

    def setFLUO(self, *args):
        cmd = self._command("set_fluorescence_mode")
        return self._write(cmd)

    def setCS(self, *args):
        cmd = self._command("set_confocal_mode")
        return self._write(cmd)

    # ------------------------------------------------------------------
    # Shutters
    # ------------------------------------------------------------------

    def setILshutter(self, value):
        cmd = self._command("set_il_shutter", state=int(bool(value)))
        return self._write(cmd)

    def setTLshutter(self, value):
        cmd = self._command("set_tl_shutter", state=int(bool(value)))
        return self._write(cmd)

    def getIlluminationMode(self):
        cmd = self._command("get_illumination_mode")

        def validate(payload):
            try:
                int(payload.split()[1])
            except (ValueError, IndexError) as exc:
                raise LeicaProtocolError(f"Invalid illumination mode reply: {payload!r}") from exc

        reply = self._query(cmd, validate=validate)
        return int(self._strip_expected_reply_prefix(reply, cmd).split()[1])

    # ------------------------------------------------------------------
    # Cube turret
    # ------------------------------------------------------------------

    def getCube(self):
        return self._parse_position_and_label(self._command("get_cube"))

    def setCube(self, slot):
        cmd = self._command("set_cube", slot=int(slot))
        self._write(cmd)
        return slot

    # ------------------------------------------------------------------
    # Side port
    # ------------------------------------------------------------------

    def getSidePort(self):
        return self._query_int(self._command("get_side_port"))

    def setSidePort(self, value):
        cmd = self._command("set_side_port", port=int(value))
        self._write(cmd)
        return value

    def setEyepiecePort(self):
        return self.setSidePort(1)

    def setCameraPort(self):
        return self.setSidePort(2)

    # ------------------------------------------------------------------
    # Magnification changer
    # ------------------------------------------------------------------

    def getMagnChanger(self):
        return self._query_int(self._command("get_magnification"))

    def setMagnChanger(self, value):
        cmd = self._command("set_magnification", position=int(value))
        self._write(cmd)
        return value

    def setMagn1(self):
        return self.setMagnChanger(1)

    def setMagnScan(self):
        return self.setMagnChanger(4)

    # ------------------------------------------------------------------
    # IL diaphragms
    # ------------------------------------------------------------------

    def getILFieldDiaphragm(self):
        return self._query_int(self._command("get_il_field_diaphragm"))

    def setILFieldDiaphragm(self, value):
        cmd = self._command("set_il_field_diaphragm", position=int(value))
        self._write(cmd)
        return value

    def getILApertureDiaphragm(self):
        return self._query_int(self._command("get_il_aperture_diaphragm"))

    def setILApertureDiaphragm(self, value):
        cmd = self._command("set_il_aperture_diaphragm", position=int(value))
        self._write(cmd)
        return value

    # ------------------------------------------------------------------
    # Calibration LUT
    # ------------------------------------------------------------------

    def create_lut_from_calib(self, calib_csv_path):
        data = np.loadtxt(calib_csv_path)
        data[:, 1] *= 1E6
        self._lut_nm_to_du = interp1d(data[:, 1], data[:, 0], bounds_error=False)
        self._lut_du_to_nm = interp1d(data[:, 0], data[:, 1], bounds_error=False)
