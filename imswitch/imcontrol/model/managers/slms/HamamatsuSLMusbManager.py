import os

import ctypes
import threading
import weakref
from contextlib import contextmanager
from ctypes import c_int32, c_uint8, c_char_p, create_string_buffer

from imswitch.imcommon.framework import SignalInterface
from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices.lifecycle import (
    DeviceLifecycleAction, DeviceLifecycleBlockedError, DeviceLifecycleCapabilities,
    DeviceLifecycleNotSupportedError, DeviceLifecycleResult,
)
from imswitch.imcontrol.model.devices.status import (
    DeviceFailureKind, DeviceManagerStatusMixin, DeviceNotConnectedError, DeviceRuntimeMode,
)


# NOTE: dll is expected to be in "imswitch/imcontrol/model/interfaces" so we define the "_dll_base_directory" like this.
# But it can be override by providing "dll_base_directory" in the config file under "managerProperties"
cwd = os.getcwd()
_dll_base_directory = os.path.join(cwd, "imswitch", "imcontrol", "model", "interfaces")

# Open_Dev enumerates all SLMs through the same vendor DLL. A Hardware Status
# worker must not enumerate/close handles while another SLM is uploading.
_usb_io_lock = threading.RLock()
_usb_handle_owners = weakref.WeakValueDictionary()

class HamamatsuSLMusbManager(DeviceManagerStatusMixin, SignalInterface):
    """Manager for communication with Hamamatsu SLM with USB connection.

    ``managerProperties.useMockOnFailure`` (default ``false``): DLL, USB
    connection and upload failures are reported as disconnected/error.
    ``true`` enables a reported mock fallback. The failed real upload still
    raises. Both Hardware Status and the SLM panel can retry real hardware;
    connecting at manager level never uploads a pattern.
    """

    requires_device_connection: bool = True

    def __init__(self,slmInfo,slmName,*args,**kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self)
        self.serial_number = ((getattr(slmInfo, "definition", None) or {}).get("identity", {})
                              .get("serial_number", slmInfo.serial_number))
        if self.serial_number is None and not (slmInfo.managerProperties or {}).get("mockermode", False):
            raise ValueError(f"SLM serial number not provided for {slmName}, needed for USB connection!")
        
        self.slmName = slmName
        self.slmInfo = slmInfo
        geometry = (getattr(slmInfo, "definition", None) or {}).get("geometry", {})
        self.width = int(geometry.get("width", slmInfo.width))
        self.height = int(geometry.get("height", slmInfo.height))
        self.pixel_size = float(geometry.get("pixel_size_um", slmInfo.pixelSize))

        self.mockermode = False
        self._useMockOnFailure = False
        if slmInfo.managerProperties is not None:
            self.mockermode = slmInfo.managerProperties.get("mockermode", False)
            useMock = slmInfo.managerProperties.get("useMockOnFailure", False)
            if isinstance(useMock, str):
                useMock = useMock.strip().lower() in ("1", "true", "yes", "on")
            self._useMockOnFailure = bool(useMock)
        
        self._configured_mock = self.mockermode
        self._statusListeners = []
        self._device_lifecycle = _USBSlmLifecycle(self)
        self._reconnect_allowed = True
        self.connection_transition_active = False
        self.currently_displayed = None
        self._connection_generation = 0

        # Initialize connection state variables
        self.bID = None
        self.num_devices = 0
        self.connected = False
        
        if self.mockermode:
            self.__logger.info(f"SLM Manager {self.slmName} running in MOCKER MODE. No actual connection to SLM will be made.")
            self.dll = None
            self._setMockActive("USB SLM mock mode configured")
        else:
            self._setDisconnected("USB SLM not connected")
            self.dll = None
            try:
                self._loadDll()
            except Exception as e:
                self.dll = None
                if self._useMockOnFailure:
                    self.__logger.error(f"Could not load Hamamatsu SLM DLL: {e}. Using MockerMode")
                    self.mockermode = True
                    self._setConnectionError(
                        e,
                        summary="Hamamatsu SLM DLL could not be loaded; mock fallback active",
                        failure_kind=DeviceFailureKind.MISSING_DEPENDENCY,
                        mock_active=True,
                    )
                else:
                    self.__logger.error(
                        f"Could not load Hamamatsu SLM DLL: {e}. The SLM is left not "
                        f"connected; fix the DLL and reconnect in Hardware Status or the SLM panel.")
                    self._setConnectionError(
                        e,
                        summary=f"{self.slmName} not connected: DLL could not be loaded",
                        failure_kind=DeviceFailureKind.MISSING_DEPENDENCY,
                    )

    def _loadDll(self):
        """Load the vendor DLL and declare its prototypes (raises on failure)."""
        properties = self.slmInfo.managerProperties
        if properties is not None and properties.get("dll_base_directory") is not None:
            baseDir = properties.get("dll_base_directory")
        else:
            baseDir = _dll_base_directory

        if properties is not None and properties.get("dll") is not None:
            dll_name = properties.get("dll")
        else:
            raise ValueError("DLL name not provided in managerProperties")

        dll_path = os.path.join(baseDir, dll_name)
        self.dll = ctypes.CDLL(dll_path)
        try:
            self.define_dll_prototypes()
        except Exception:
            self.dll = None
            raise

    def addStatusListener(self, callback):
        """Notify cached-status consumers on the thread that made the change."""
        self._statusListeners.append(callback)

    def removeStatusListener(self, callback):
        if callback in self._statusListeners:
            self._statusListeners.remove(callback)

    def setReconnectAllowed(self, allowed):
        """Host-owned, cached availability (no Qt calls from lifecycle workers)."""
        self._reconnect_allowed = bool(allowed)

    @contextmanager
    def _operation(self, *, transition=False):
        # Serialize uploads, connection changes and finalization across USB SLMs.
        # Notify only after the operation is complete and the lock is released.
        before = None
        try:
            with _usb_io_lock:
                before = (self.statusSnapshot(), self._connection_generation,
                          self.currently_displayed is not None)
                self.connection_transition_active = transition
                try:
                    yield
                finally:
                    self.connection_transition_active = False
                    after = (self.statusSnapshot(), self._connection_generation,
                             self.currently_displayed is not None)
        finally:
            if before is not None and before != after:
                for callback in list(self._statusListeners):
                    try:
                        callback(self.slmName)
                    except Exception:
                        self.__logger.exception("USB SLM status listener failed")

    def getDeviceLifecycle(self):
        return self._device_lifecycle

    def finalize(self):
        """Finalize the manager by closing any open connections."""
        with self._operation(transition=True):
            if not self.mockermode:
                self._close_device()
            if not self.connected:
                self._setFinalizedStatus()

    def connect_to_device(self):
        """Connect to the configured USB SLM without uploading a frame."""
        with self._operation(transition=True):
            return self._connect_to_device()

    def _connect_to_device(self):
        if self.mockermode:
            return True, "Mocker mode - no actual device connection."
        if self.connected:
            return True, self.serial_number
        
        if self.dll is None:
            try:
                self._loadDll()          # the user may have fixed the DLL since startup
            except Exception as exc:
                self.dll = None
                self.__logger.warning(f"DLL not loaded, cannot connect to device: {exc}")
        if self.dll is None:
            self._setConnectionError(
                "DLL not loaded",
                summary="Hamamatsu SLM DLL not available",
                failure_kind=DeviceFailureKind.MISSING_DEPENDENCY,
            )
            return self._fallback_connection("Hamamatsu SLM DLL not available")
        max_devices = 8
        self.bIDList = (c_uint8 * max_devices)()
        try:
            self.num_devices = int(self.dll.Open_Dev(self.bIDList, max_devices))
        except Exception as error:
            self._setConnectionError(error, summary="USB SLM enumeration failed")
            return self._fallback_connection(str(error))
        if self.num_devices > max_devices:
            self._close_unmatched(max_devices)
            self._setConnectionError("USB SLM enumeration exceeded buffer size")
            return self._fallback_connection("USB SLM enumeration exceeded buffer size")
        if self.num_devices <= 0:
            self._setDeviceNotFound(
                "No Hamamatsu SLM devices detected via USB",
                summary="No USB SLM detected",
            )
            return self._fallback_connection("No USB SLM detected")

        try:
            for i in range(self.num_devices):
                bID = self.bIDList[i]
                serial_buf = create_string_buffer(11)
                if not self.dll.Check_HeadSerial(bID, serial_buf, 11):
                    continue
                serial = serial_buf.value.decode(errors="ignore").strip()
                if serial == self.serial_number:
                    owner = _usb_handle_owners.get(self._handle_key(bID))
                    if owner is not None and owner is not self:
                        self._close_unmatched(self.num_devices)
                        self._setConnectionError(
                            f"USB SLM serial {serial} is already connected by {owner.slmName}",
                            failure_kind=DeviceFailureKind.CONFIGURATION_ERROR)
                        return self._fallback_connection("USB SLM already in use")
                    self.bID = bID
                    _usb_handle_owners[self._handle_key(bID)] = self
                    self.connected = True
                    self.currently_displayed = None
                    self._connection_generation += 1
                    self._setConnected(f"Connected to USB SLM {serial}")
                    self.__logger.info(f"{self.slmName}: successfully connected to target SLM device.")
                    return True, serial
        except Exception as error:
            self._close_unmatched(self.num_devices)
            self._setConnectionError(error, summary="USB SLM serial enumeration failed")
            return self._fallback_connection(str(error))

        self._close_unmatched(self.num_devices)
        self._setDeviceNotFound(
            f"No connected SLM matched serial {self.serial_number}",
            summary="Configured USB SLM not found",
        )
        return self._fallback_connection("Configured USB SLM not found")

    def _handle_key(self, device_id):
        # CDLL wrappers for the same loaded library share its native handle.
        # The object identity fallback also supports fake DLLs in tests.
        return (getattr(self.dll, '_handle', id(self.dll)), int(device_id))

    def _release_handle(self):
        if self.bID is not None:
            key = self._handle_key(self.bID)
            if _usb_handle_owners.get(key) is self:
                _usb_handle_owners.pop(key, None)

    def _close_unmatched(self, count):
        # Do not close a peer SLM that already owns one of the enumerated IDs.
        ids = [self.bIDList[i] for i in range(count)
               if _usb_handle_owners.get(self._handle_key(self.bIDList[i])) is None]
        if not ids:
            return
        try:
            if not self.dll.Close_Dev((c_uint8 * len(ids))(*ids), len(ids)):
                self.__logger.warning("Could not close unmatched USB SLM handles")
        except Exception:
            self.__logger.warning("Could not close unmatched USB SLM handles", exc_info=True)

    def _fallback_connection(self, detail):
        self._release_handle()
        self.connected = False
        self.bID = None
        self.num_devices = 0
        self.currently_displayed = None
        if self._useMockOnFailure:
            self.mockermode = True
            # Keep the original vendor error details if available.
            self._setConnectionError(self.connectionStatusDetails or detail,
                                     summary=f"{detail}; mock fallback active",
                                     failure_kind=self.connectionFailureKind, mock_active=True)
            return True, detail
        return False, None

    def reconnect_to_device(self):
        """Retry real hardware after a fallback, never override explicit mock."""
        with self._operation(transition=True):
            if self._configured_mock:
                return False, "Explicit mock mode is configured"
            if (not self._reconnect_allowed or any(
                    not owner._reconnect_allowed for owner in list(_usb_handle_owners.values()))):
                raise DeviceLifecycleBlockedError(
                    "Finish or cancel the active SLM computation/calibration before reconnecting.")
            if self.connected:
                ok, detail = self._close_device()
                if not ok:
                    # Do not keep a stale, apparently connected handle after a
                    # failed recovery. A further explicit reconnect can retry.
                    self._setConnectionError(detail, summary="USB SLM close failed; not connected")
                    self._fallback_connection("USB SLM close failed")
                    return False, detail
            self.mockermode = False
            self._deviceRuntimeMode = DeviceRuntimeMode.REAL
            self._setDisconnected("Retrying USB SLM connection")
            _, detail = self._connect_to_device()
            return self.connected, detail or self.connectionStatusSummary

    def upload_pattern(self, pattern, slot_no=0):
        """Upload a pattern; retire a failed real connection before returning."""
        with self._operation():
            if self.mockermode:
                self.__logger.debug("Mocker mode - not uploading pattern to device.")
                return
            if not self.connected or self.bID is None:
                raise DeviceNotConnectedError(
                    f"{self.slmName}: upload refused, no SLM connected "
                    f"({self.connectionStatusSummary or 'not connected'}). "
                    "Reconnect in Hardware Status or the SLM panel.")

            array_1d = pattern.flatten()
            c_array = (c_uint8 * array_1d.size)(*array_1d)
            try:
                if not self.dll.Write_FMemArray(
                    self.bID, c_array, array_1d.size, self.width, self.height, slot_no
                ):
                    raise RuntimeError("Write_FMemArray failed")
                if not self.dll.Change_DispSlot(self.bID, slot_no):
                    raise RuntimeError("Change_DispSlot failed")
            except Exception as error:
                # Even if closing the failed handle raises, do not keep using it.
                closed, detail = self._close_device()
                if not closed:
                    self.__logger.warning("Could not close USB SLM after upload error: %s", detail)
                self._setConnectionError(error, summary="USB SLM upload failed; not connected")
                self._fallback_connection("USB SLM upload failed")
                raise RuntimeError(f"{self.slmName}: USB SLM upload failed: {error}") from error
            self.currently_displayed = pattern
            self.__logger.debug(f"Array uploaded successfully to slot_no {slot_no}")

    def close_device(self):
        """Close USB connection with SLM."""
        with self._operation(transition=True):
            return self._close_device()

    def _close_device(self):
        if self.mockermode:
            return True, "Mocker mode - no device to close."
        if self.bID is None:
            return True, "Found no device to close"
        if self.dll is None:
            return False, "DLL not loaded"
        try:
            single_bID_list = (c_uint8 * 1)(self.bID)
            if not self.dll.Close_Dev(single_bID_list, 1):
                return False, "Error when closing device"
        except Exception as error:
            return False, str(error)
        self._release_handle()
        self.bID = None
        self.num_devices = 0
        self.connected = False
        self.currently_displayed = None
        self._setDisconnected("USB SLM connection closed")
        return True, "Successfully disconnected"

    def define_dll_prototypes(self):
        self.dll.Open_Dev.argtypes = [ctypes.POINTER(c_uint8), c_int32]
        self.dll.Open_Dev.restype = c_int32

        self.dll.Close_Dev.argtypes = [ctypes.POINTER(c_uint8), c_int32]
        self.dll.Close_Dev.restype = c_int32

        self.dll.Check_HeadSerial.argtypes = [c_uint8, ctypes.c_char_p, c_int32]
        self.dll.Check_HeadSerial.restype = c_int32

        self.dll.Write_FMemBMPPath.argtypes = [c_uint8, c_char_p, c_int32]
        self.dll.Write_FMemBMPPath.restype = c_int32

        self.dll.Change_DispSlot.argtypes = [c_uint8, c_int32]
        self.dll.Change_DispSlot.restype = c_int32

        # Define prototype
        self.dll.Write_FMemArray.argtypes = [
            c_uint8,                     # bID
            ctypes.POINTER(c_uint8),     # ArrayIn
            c_int32,                     # ArraySize
            c_int32,                     # XPixel
            c_int32,                     # YPixel
            c_int32                      # SlotNo
        ]
        self.dll.Write_FMemArray.restype = c_int32


class _USBSlmLifecycle:
    """Connection-only recovery via ImSwitch's guarded lifecycle service."""

    def __init__(self, manager):
        self._manager = manager
        self.hardware_id = None  # Bound by DeviceLifecycleService.

    def bindHardwareId(self, hardware_id):
        self.hardware_id = hardware_id

    @property
    def capabilities(self):
        return DeviceLifecycleCapabilities(reconnect=not self._manager._configured_mock)

    def reconnect(self):
        if not self.capabilities.reconnect:
            raise DeviceLifecycleNotSupportedError("Explicit mock mode is configured")
        connected, message = self._manager.reconnect_to_device()
        return DeviceLifecycleResult(
            hardware_id=self.hardware_id,
            action=DeviceLifecycleAction.RECONNECT,
            success=connected,
            summary=("USB SLM reconnected; reapply the desired pattern" if connected else
                     f"USB SLM not connected: {message}"),
        )

    def connect(self):
        raise DeviceLifecycleNotSupportedError("Use Reconnect for USB SLMs")

    disconnect = probe = shutdown = connect
