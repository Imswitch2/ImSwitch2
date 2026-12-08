import os

import ctypes
from ctypes import c_int32, c_uint8, c_char_p, create_string_buffer

from imswitch.imcommon.framework import SignalInterface
from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices.status import (
    DeviceFailureKind, DeviceManagerStatusMixin, DeviceNotConnectedError, DeviceRuntimeMode,
)


# NOTE: dll is expected to be in "imswitch/imcontrol/model/interfaces" so we define the "_dll_base_directory" like this.
# But it can be override by providing "dll_base_directory" in the config file under "managerProperties"
cwd = os.getcwd()
_dll_base_directory = os.path.join(cwd, "imswitch", "imcontrol", "model", "interfaces")


def _geometryValue(slmName, geometry, key, legacyValue, legacyName, convert):
    """Read one geometry field: the definition's value, else the legacy setup field.

    Raises ValueError naming the SLM and the field when neither is set.
    """
    value = geometry.get(key)
    if value is None:
        value = legacyValue
    if value is None:
        raise ValueError(
            f"SLM {slmName}: geometry field '{key}' is missing. Set "
            f"definition.geometry.{key} in the setup file (legacy field "
            f"'{legacyName}' is not set either); for a legacy setup see "
            f"docs/slmcore-migration.md.")
    try:
        return convert(value)
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"SLM {slmName}: geometry field '{key}' has invalid value {value!r}.") from error


class HamamatsuSLMusbManager(DeviceManagerStatusMixin, SignalInterface):
    """Manager for communication with Hamamatsu SLM with USB connection.

    ``managerProperties.useMockOnFailure`` (default ``false``): an SLM whose
    DLL cannot be loaded is reported not connected, ``upload_pattern`` refuses
    with its name, and the SLM panel's Connect retries the DLL and the USB
    device (it never uploads a pattern by itself). ``true`` switches the
    manager to a reported mock instead.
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
        self.width = _geometryValue(slmName, geometry, "width", slmInfo.width, "width", int)
        self.height = _geometryValue(slmName, geometry, "height", slmInfo.height, "height", int)
        self.pixel_size = _geometryValue(slmName, geometry, "pixel_size_um", slmInfo.pixelSize, "pixelSize", float)

        self.mockermode = False
        self._useMockOnFailure = False
        if slmInfo.managerProperties is not None:
            self.mockermode = slmInfo.managerProperties.get("mockermode", False)
            useMock = slmInfo.managerProperties.get("useMockOnFailure", False)
            if isinstance(useMock, str):
                useMock = useMock.strip().lower() in ("1", "true", "yes", "on")
            self._useMockOnFailure = bool(useMock)
        
        self._configured_mock = self.mockermode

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
                        f"connected; fix the DLL and use Connect in the SLM panel.")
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

    def finalize(self):
        """Finalize the manager by closing any open connections."""
        if not self.mockermode:
            self.close_device()

    def connect_to_device(self):
        """
        Connect to the Hamamatsu SLM device that matches self.serial_number.
        """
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
            self.num_devices = self.dll.Open_Dev(self.bIDList, max_devices)
        except Exception as error:
            self._setConnectionError(error, summary="USB SLM enumeration failed")
            return self._fallback_connection(str(error))
        if self.num_devices > max_devices:
            self._setConnectionError("USB SLM enumeration exceeded buffer size")
            return self._fallback_connection("USB SLM enumeration exceeded buffer size")

        if self.num_devices <= 0:
            self.__logger.warning("No SLM devices detected via USB.")
            self.connected = False
            self._setDeviceNotFound(
                "No Hamamatsu SLM devices detected via USB",
                summary="No USB SLM detected",
            )
            return self._fallback_connection("No USB SLM detected")

        self.__logger.debug(f"{self.slmName} connection: detected {self.num_devices} SLM device(s)."
                           f"Searching for serial: {self.serial_number}")

        found = False
        serial_buf = create_string_buffer(11)

        # Loop through all connected device IDs
        for i in range(self.num_devices):
            bID = self.bIDList[i]
            success = self.dll.Check_HeadSerial(bID, serial_buf, 11)
            if not success:
                self.__logger.warning(f"Could not read serial for device index {i} (bID={bID}).")
                continue

            serial = serial_buf.value.decode(errors="ignore").strip()
            self.__logger.debug(f"Device index {i}: serial '{serial}'")

            if serial == self.serial_number:
                self.__logger.debug(f"Matched target device with serial {serial}")
                self.bID = bID
                found = True
                break

        if found:
            self.connected = True
            self._setConnected(f"Connected to USB SLM {serial}")
            self.__logger.info(f"{self.slmName}: successfully connected to target SLM device.")
            return True, serial
        else:
            self.__logger.warning(f"{self.slmName}: no connected SLM matched serial '{self.serial_number}'."
                                  f"Change serial number in config file or check USB connection.")
            # Cleanly close all connections opened by Open_Dev
            self.dll.Close_Dev(self.bIDList, self.num_devices)
            self.connected = False
            self._setDeviceNotFound(
                f"No connected SLM matched serial {self.serial_number}",
                summary="Configured USB SLM not found",
            )
            return self._fallback_connection("Configured USB SLM not found")

    def _fallback_connection(self, detail):
        if self._useMockOnFailure:
            self.mockermode = True
            self._setConnectionError(detail, summary=f"{detail}; mock fallback active",
                                     failure_kind=self.connectionFailureKind, mock_active=True)
            return True, detail
        return False, None

    def reconnect_to_device(self):
        """Retry real hardware after a fallback, never override explicit mock."""
        if self._configured_mock:
            return False, "Explicit mock mode is configured"
        if self.connected:
            ok, detail = self.close_device()
            if not ok:
                return False, detail
        self.mockermode = False
        self._deviceRuntimeMode = DeviceRuntimeMode.REAL
        self._setDisconnected("Retrying USB SLM connection")
        _, detail = self.connect_to_device()
        return self.connected, detail

    def upload_pattern(self, pattern, slot_no=0):
        """ Upload pattern to SLM """

        if self.mockermode:
            self.__logger.info("Mocker mode - not uploading pattern to device.")
            return

        if not hasattr(self, "bID") or self.bID is None:
            raise DeviceNotConnectedError(
                f"{self.slmName}: upload refused, no SLM connected "
                f"({self.connectionStatusSummary or 'not connected'}). "
                f"Use Connect in the SLM panel.")

        # Flatten to 1D
        array_1d = pattern.flatten()

        # Convert to ctypes
        c_array = (c_uint8 * array_1d.size)(*array_1d)

        # Upload to slot_no
        success = self.dll.Write_FMemArray(
            self.bID,
            c_array,
            array_1d.size,
            self.width,
            self.height,
            slot_no
        )

        if success:
            self.__logger.debug(f"Array uploaded successfully to slot_no {slot_no}")
            if not self.dll.Change_DispSlot(self.bID, slot_no):
                raise RuntimeError(f"{self.slmName}: Change_DispSlot failed")
            self.currently_displayed = pattern
        else:
            raise RuntimeError(f"{self.slmName}: Write_FMemArray failed")

    def close_device(self):
        """Close USB connection with SLM """

        if self.mockermode:
            return True, "Mocker mode - no device to close."

        if hasattr(self,"bID") and self.bID is not None:
            # NOTE: Close_Dev(uint8_t bIDList[], int32_t bIDSize) disconnects communication with 
            # the target device(s) specified in bIDList.To disconnect only one, we prepare a list 
            # containing only this device ID

            if self.dll is None:
                self.__logger.warning("DLL not loaded, cannot close device.")
                return False, "DLL not loaded"

            single_bID_list = (c_uint8 * 1)(self.bID)
            result = self.dll.Close_Dev(single_bID_list, 1)

            if result: 
                self.bID = None
                self.num_devices = 0
                self.connected = False
                self._setDisconnected("USB SLM connection closed")
                self.__logger.info(f"{self.slmName} connection closed.")
                success = True
                msg = "Sucessfully disconnected"
            else:
                self.__logger.warning(f"{self.slmName}: closing connection failed.")
                success = False
                msg = "Error when closing device"
        else:
            self.__logger.info("Found no device to close.")
            success = True
            msg = "Found no device to close"
        return success,msg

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