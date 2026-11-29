import platform
import time
import numpy as np
import os
import sys
import platform
import tempfile
import re
import importlib
from ctypes import *

if sys.version_info >= (3,0):
    import urllib.parse

from imswitch.imcommon.model import initLogger


class StandaMotor():
    def __init__(self, device_id, lib_loc, steps_per_turn, microsteps_per_step):
        self.__logger = initLogger(self)
        # Initiate ximc library
        self.__initiate_library(lib_loc)
        self._device_id = device_id
        self._steps_per_turn = steps_per_turn
        self._microsteps_per_step = microsteps_per_step
        #: True when no controller was found and libximc's virtual controller
        #: (xi-emu) was opened instead: it "moves", but nothing is connected.
        self.emulated = False
        if self._imported:
            # This is device search and enumeration with probing. It gives more information about devices.
            probe_flags = pyximc.EnumerateFlags.ENUMERATE_PROBE
            enum_hints = b"addr="
            devenum = pyximc.lib.enumerate_devices(probe_flags, enum_hints)
            dev_count = pyximc.lib.get_device_count(devenum)
            if dev_count > 0:
                #open_name = pyximc.lib.get_device_name(devenum, self._device_id)
                open_name = pyximc.lib.get_device_name(devenum, 0)
            elif sys.version_info >= (3,0):
                # use URI for virtual device when there is new urllib python3 API
                tempdir = tempfile.gettempdir() + "/testdevice.bin"
                if os.altsep:
                    tempdir = tempdir.replace(os.sep, os.altsep)
                # urlparse build wrong path if scheme is not file
                uri = urllib.parse.urlunparse(urllib.parse.ParseResult(scheme="file", \
                        netloc=None, path=tempdir, params=None, query=None, fragment=None))
                open_name = re.sub(r'^file', 'xi-emu', uri).encode()
                self.emulated = True
                self.__logger.warning("Standa controller not found: libximc's virtual "
                                      "controller (xi-emu) opened instead.")

            if type(open_name) is str:
                open_name = open_name.encode()

            self._device_id = pyximc.lib.open_device(open_name)
            self.set_def_sync_in_settings()
            self.set_def_sync_out_settings()
            self.set_def_power_settings()

    def close(self):
        if self._imported:
            pyximc.lib.close_device(byref(cast(self._device_id, POINTER(c_int))))

    def set_def_sync_in_settings(self, rel_shift_deg=0, enabled=False):
        if enabled:
            enabled = 1
        else:
            enabled = 0
        pos_steps, pos_usteps = self.dist_translate(rel_shift_deg)
        x_sync_in_settings = pyximc.sync_in_settings_t()
        x_sync_in_settings.Position = pos_steps
        x_sync_in_settings.uPosition = pos_usteps
        x_sync_in_settings.Speed = 200  # changed from 2000, which it was before, to limit the speed and be more conservative
        x_sync_in_settings.SyncInFlags = enabled  # (0x01 (enabled) + 0x02 (trigger on falling edge) + 0x04 (go to position, not relative shift))
        _ = pyximc.lib.set_sync_in_settings(self._device_id, x_sync_in_settings)

    def set_sync_in_settings(self, abs_pos_deg, rel_shift=True, enabled=True):
        if rel_shift:
            rel_shift = 0
        else:
            rel_shift = 4
        if enabled:
            enabled = 1
        else:
            enabled = 0
        pos_steps, pos_usteps = self.dist_translate(abs_pos_deg)
        x_sync_in_settings = pyximc.sync_in_settings_t()
        x_sync_in_settings.Position = pos_steps
        x_sync_in_settings.uPosition = pos_usteps
        x_sync_in_settings.Speed = 200  # changed from 2000, which it was before, to limit the speed and be more conservative
        x_sync_in_settings.ClutterTime = 1
        x_sync_in_settings.SyncInFlags = enabled + rel_shift  # (0x01 (enabled) + 0x04 (True: go to position, False: relative shift))
        _ = pyximc.lib.set_sync_in_settings(self._device_id, x_sync_in_settings)

    def set_def_sync_out_settings(self):
        x_sync_out_settings = pyximc.sync_out_settings_t()
        x_sync_out_settings.SyncOutPulseSteps = 100  # (0x01 (enabled))
        x_sync_out_settings.SyncOutFlags = 0  # (0x01 (enabled) + 0x10 (on motion start) (+ 0x20 (on motion stop)))
        _ = pyximc.lib.set_sync_out_settings(self._device_id, x_sync_out_settings)

    def set_def_power_settings(self):
        power_settings = pyximc.power_settings_t()
        power_settings.CurrentSetTime = 300
        power_settings.PowerFlags = 4  # (0x01 (power reduction enabled) + 0x02 (power off enabled) + 0x04 (power smooth current))
        _ = pyximc.lib.set_power_settings(self._device_id, power_settings)

    #def set_sync_out_settings(self):
    #    x_sync_out_settings = pyximc.sync_out_settings_t()
    #    x_sync_out_settings.SyncOutPulseSteps = 1000  # (0x01 (enabled))
    #    x_sync_out_settings.SyncOutFlags = 17  # (0x01 (enabled) + 0x10 (on motion start))
    #    _ = pyximc.lib.set_sync_out_settings(self._device_id, x_sync_out_settings)

    def get_pos(self, wait=True, timeout_s=None):
        """ Position in degrees. ``wait``: first wait (bounded, see
        wait_for_stop) until the motor has stopped; without it the position
        is read as it is now, which never blocks. """
        if wait:
            if not self.wait_for_stop(interval=10, timeout_s=timeout_s):
                raise TimeoutError("Standa motion did not stop or status could not be verified")
        return self._read_pos()

    def get_pos_if_idle(self):
        if self.is_moving() is not False:
            return None
        angle = self._read_pos()
        return angle if self.is_moving() is False else None

    def _read_pos(self):
        x_pos = pyximc.get_position_t()
        result = pyximc.lib.get_position(self._device_id, byref(x_pos))
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa position read failed: {result}")
        pos_deg = self.dist_translate_inv(x_pos.Position, x_pos.uPosition)
        return pos_deg

    def moverel(self, d_move_deg):
        d_move, d_move_u = self.dist_translate(d_move_deg)
        #self.__logger.debug(f'Move relative {d_move_deg} deg / {d_move} st, {d_move_u} ust')
        result = pyximc.lib.command_movr(self._device_id, d_move, d_move_u)
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa relative movement failed: {result}")

    def moveabs(self, pos_move):
        d_move, d_move_u = self.dist_translate(pos_move)
        #self.__logger.debug(f'Position absolute {pos_move} deg / {d_move} st, {d_move_u} ust')
        result = pyximc.lib.command_move(self._device_id, d_move, d_move_u)
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa absolute movement failed: {result}")

    #: Longest wait for a move to end, seconds. libximc's own
    #: ``command_wait_for_stop`` has no limit: a motor left rotating, waiting
    #: on its sync input, or a controller that keeps reporting "moving" held
    #: the calling thread -- the GUI thread, at start-up -- for good.
    STOP_TIMEOUT_S = 30.0

    def is_moving(self):
        """ True / False from the controller's status; None when the status
        cannot be read. """
        try:
            status = pyximc.status_t()
            result = pyximc.lib.get_status(self._device_id, byref(status))
            if result != pyximc.Result.Ok:
                return None
            # MvCmdSts bit 0x80: a movement command is running; MoveSts bit
            # 0x01: the motor is moving.
            return bool((status.MvCmdSts & 0x80) or (status.MoveSts & 0x01))
        except Exception:
            return None

    def wait_for_stop(self, interval=100, timeout_s=None):
        """ Wait until the motor has stopped, at most ``timeout_s`` seconds
        (default STOP_TIMEOUT_S), polling its status every ``interval`` ms.
        Returns True when it has stopped, False when it is still moving at the
        deadline or its status cannot be read (logged; never blocks for
        longer). """
        import time
        timeout_s = self.STOP_TIMEOUT_S if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + max(0.0, timeout_s)
        pause = max(0.001, float(interval) / 1000.0)
        while True:
            moving = self.is_moving()
            if moving is False:
                return True
            if moving is None:
                self.__logger.warning(
                    'Standa motor: the status could not be read; not waiting for a stop.')
                return False
            if time.monotonic() >= deadline:
                self.__logger.warning(
                    f'Standa motor still moving after {timeout_s:g} s; not waiting longer.')
                return False
            time.sleep(pause)

    def set_zero_pos(self):
        result = pyximc.lib.command_zero(self._device_id)
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa zero command failed: {result}")

    def dist_translate(self, d_deg):
        d = d_deg/360 * self._steps_per_turn
        if d > 0:
            d = np.floor(d)
            d_u = round(((d_deg/360 * self._steps_per_turn) % 1) * self._microsteps_per_step)
        elif d < 0:
            d = np.ceil(d)
            d_u = round(-(-(d_deg/360 * self._steps_per_turn) % 1) * self._microsteps_per_step)
        else:
            d_u = 0
        return int(d), int(d_u)

    def dist_translate_inv(self, steps, usteps):
        d_deg = steps/self._steps_per_turn*360 + usteps/self._microsteps_per_step*360/self._steps_per_turn
        return d_deg

    def test_info(self):
        info = {}
        if self._imported:
            x_device_information = pyximc.device_information_t()
            result = pyximc.lib.get_device_information(self._device_id, byref(x_device_information))
            if result == pyximc.Result.Ok:
                info['Manufacturer'] = repr(string_at(x_device_information.Manufacturer).decode())
                info['ManufacturerId'] = repr(string_at(x_device_information.ManufacturerId).decode())
                info['ProductDescription'] = repr(string_at(x_device_information.ProductDescription).decode())
                info['Major'] = repr(x_device_information.Major)
                info['Minor'] = repr(x_device_information.Minor)
                info['Release'] = repr(x_device_information.Release)
        return info

    def set_rot_speed(self, speed):
        """ Speed currently input in milli rpm, change this to be deg/s later with a transformation below. """
        #speed_mrpm = transf * speed_deg
        x_move_settings = pyximc.move_settings_t()
        _ = pyximc.lib.get_move_settings(self._device_id, byref(x_move_settings))
        x_move_settings.Speed = int(speed)
        pyximc.lib.set_move_settings(self._device_id, x_move_settings)
    
    def start_cont_rot(self):
        result = pyximc.lib.command_right(self._device_id)
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa continuous start failed: {result}")

    def stop_cont_rot(self):
        result = pyximc.lib.command_sstp(self._device_id)
        if result != pyximc.Result.Ok:
            raise RuntimeError(f"Standa continuous stop failed: {result}")
        if not self.wait_for_stop(interval=10):
            raise TimeoutError("Standa stop could not be verified")

    def __initiate_library(self, lib_loc):
        """ Initiate ximc library, necessary for communicating with motor controller. 
        Import library locally only if standamotor is instantiated, otherwise avoid it. """
        # For correct usage of the library libximc, you need to add the file pyximc.py wrapper with the structures of the library to the python path.
        ximc_dir = os.path.join(lib_loc) # Formation of the directory name with all dependencies. The dependencies for the examples are located in the ximc directory.
        ximc_package_dir = os.path.join(ximc_dir, "crossplatform", "wrappers", "python") # Formation of the directory name with python dependencies.
        sys.path.append(ximc_package_dir)  # add pyximc.py wrapper to python path

        # Determining the directory with dependencies for windows depending on the bit depth.
        arch_dir = "win64" if "64" in platform.architecture()[0] else "win32"
        libdir = os.path.join(ximc_dir, arch_dir)
        if sys.version_info >= (3,8):
            os.chdir(libdir)
            os.add_dll_directory(libdir)
        try:
            global pyximc
            pyximc = importlib.__import__("pyximc", globals=globals(), locals=locals(), fromlist=[], level=0)
            self._imported = True
        except ImportError as err:
            self._imported = False
            self.__logger.warning('pyximc library import failed, check lib location in setup json file.')
        except OSError as err:
            self._imported = False
            self.__logger.error(err.errno, err.filename, err.strerror, err.winerror)


class MockStandaMotor():
    def __init__(self, *args):
        pass

    def close(self):
        pass

    def get_pos(self, wait=True, timeout_s=None):
        return 0

    def is_moving(self):
        return False

    def wait_for_stop(self, interval=100, timeout_s=None):
        return True

    def moverel(self, d_move_deg):
        pass

    def moveabs(self, pos_move):
        pass

    def test_info(self):
        return {}

    def startmove(self):
        pass

    def stopmove(self):
        pass

    # Same optional operation surface as the real motor.
    def set_zero_pos(self):
        pass

    def set_rot_speed(self, speed):
        pass

    def start_cont_rot(self):
        pass

    def stop_cont_rot(self):
        pass

    def set_sync_in_settings(self, abs_pos_deg, rel_shift=True, enabled=True):
        pass
