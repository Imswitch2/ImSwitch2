import ctypes
import ctypes.util
import threading
import time

import numpy as np

from imswitch.imcommon.model import initLogger


class HMockCamData:

    # __init__
    #
    # Create a data object of the appropriate size.
    #
    # @param size The size of the data object in bytes.
    #
    def __init__(self, size, max_value):
        # uint16 to match a real Hamamatsu (12/16-bit) frame: the recording
        # declares uint16, so int64/float frames here trip a dtype-mismatch
        # warning and force a per-frame cast.
        self.np_array = np.random.randint(1, max_value, int(size), dtype=np.uint16)
        self.size = size

    # __getitem__
    #
    # @param slice The slice of the item to get.
    #
    def __getitem__(self, slice):
        return self.np_array[slice]

    # copyData
    #
    # Uses the C memmove function to copy data from an address in memory
    # into memory allocated for the numpy array of this object.
    #
    # @param address The memory address of the data to copy.
    #
    def copyData(self, address):
        ctypes.memmove(self.np_array.ctypes.data, address, self.size)

    # getData
    #
    # @return A numpy array that contains the camera data.
    #
    def getData(self):
        return self.np_array

    # getDataPtr
    #
    # @return The physical address in memory of the data.
    #
    def getDataPtr(self):
        return self.np_array.ctypes.data


class MockHamamatsu:

    def __init__(self, width=2048, height=2048):
        self.__logger = initLogger(self, tryInheritParent=True)

        self.buffer_index = 0
        self.camera_id = 9999
        self.camera_model = b'Mock Hamamatsu camera'
        self.debug = False
        width = max(1, int(width))
        height = max(1, int(height))
        self.frame_x = width
        self.frame_y = height
        self.frame_bytes = self.frame_x * self.frame_y * 2
        self.last_frame_number = 0
        self.properties = {}
        self.max_backlog = 0
        self.number_image_buffers = 0
        self.hcam_data = []

        # Brightness ceiling for generated frames; kept within uint16 and >=2
        # so np.random.randint(1, max_value, ...) is always valid.
        self.mock_data_max_value = int(np.random.randint(1000, 60000))
        self.mock_acquisiton_running = False
        self.mock_start_time = time.time_ns()

        # External-trigger simulation: frames queued by mockTrigger() (e.g. from
        # a simulated NIDAQ scan) and drained by getFrames() when the camera is
        # in an external trigger mode. Guarded by a lock because triggers are
        # queued from one thread and drained from the recording thread.
        self._mock_trigger_lock = threading.Lock()
        self._mock_pending_frames = 0
        #: Triggers ever queued; the latest frame shown, and at which count.
        #: In an external trigger mode the camera takes a frame per trigger
        #: and nothing in between, so its latest frame stays where the last
        #: trigger (or the last free-running frame) left it.
        self._mock_trigger_count = 0
        self._mock_shown_count = -1
        self._mock_last_frame = None
        #: Free-running, a frame source that wants it (``free_running``)
        #: takes every frame of the internal clock once, read or not: the
        #: frames up to this number are taken.
        self._mock_taken = 0
        #: Set when the acquisition starts: the free-running frame kept from
        #: the acquisition before is not this one's (see
        #: _mock_free_running_frame).
        self._mock_restarted = False
        # Optional frame source (a MockLatticeFrames, set by the manager for a
        # ``mockSample``); None keeps the random frames.
        self.mock_frame_source = None

        self.s = 1.0  # time unit placeholder (seconds)

        # Open the camera.
        # self.camera_handle = ctypes.c_void_p(0)
        # self.checkStatus(dcam.dcam_open(ctypes.byref(self.camera_handle),
        #                                 ctypes.c_int32(self.camera_id),
        #                                 None),
        #                  "dcam_open")
        # Get camera properties.
        self.properties = {'Name': 'MOCK Hamamatsu',
                           'exposure_time': 10,  # * self.s,
                           'accumulation_time': 99999,  # * self.s,
                           'image_width': width,
                           'image_height': height,
                           'image_framebytes': 8,
                           'subarray_hpos': 0,
                           'subarray_vpos': 0,
                           'subarray_hsize': width,
                           'subarray_vsize': height,
                           'subarray_mode': 'OFF',
                           # Seconds, as DCAM reports it; recomputed from
                           # the ROI height (see _updateMockReadoutTime). It
                           # was 10 -- ten seconds a frame -- so a MoNaLISA
                           # cycle derived from it took minutes per position.
                           'timing_readout_time': 0.01,
                           'internal_frame_rate': 10,
                           # Seconds per frame, as DCAM reports it on hardware:
                           # the reciprocal of the rate above, which is also
                           # what paces this mock's frames. It was 10 -- the
                           # rate copied into a field labelled seconds -- so
                           # every consumer that trusted the declared interval
                           # (the OME time axis, and now the recording stall
                           # watchdog) believed this camera framed once every
                           # ten seconds while it delivered ten a second.
                           'internal_frame_interval': 0.1,
                           'trigger_source': 1,
                           'trigger_mode': 1}

        # Get camera max width, height.
        self.max_width = self.getPropertyValue("image_width")[0]
        self.max_height = self.getPropertyValue("image_height")[0]

    #: Full-chip readout time, s (ORCA-Flash 4.0, standard scan: 2048 rows).
    MOCK_FULL_READOUT_S = 0.01

    #: The most frames a second this mock free-runs at: a frame of the virtual
    #: microscope takes a good part of 0.1 s to render at full chip, so it
    #: keeps the 10 fps it always had where a real camera would run faster.
    MOCK_MAX_FRAME_RATE = 10.0

    def _updateMockFrameRate(self):
        """Free-running, a frame comes every exposure (or readout, if
        longer), at most ``MOCK_MAX_FRAME_RATE`` a second: a 500 ms exposure
        frames twice a second, not ten times (audit 2026-12-18). The frame
        clock is rebased so the frames counted so far stay counted."""
        try:
            exposure = float(self.properties.get('exposure_time', 0.0))
            readout = float(self.properties.get('timing_readout_time', 0.0))
        except (TypeError, ValueError):
            return
        # The readout (10 ms at full chip) never exceeds the cap's period.
        period = max(exposure, readout, 1.0 / self.MOCK_MAX_FRAME_RATE)
        rate = 1.0 / period
        old = float(self.properties.get('internal_frame_rate', rate) or rate)
        if abs(rate - old) < 1e-12:
            return
        start = getattr(self, 'mock_start_time', None)
        if start is not None:
            elapsed_s = (time.time_ns() - start) / 1e9
            # The same frame number now, at the new rate.
            self.mock_start_time = time.time_ns() - int(elapsed_s * old / rate * 1e9)
        self.properties['internal_frame_rate'] = rate
        self.properties['internal_frame_interval'] = period

    def _updateMockReadoutTime(self):
        """Readout scales with the rows read out, as on a CMOS camera."""
        try:
            mode = self.properties.get('subarray_mode', 'OFF')
            if isinstance(mode, bytes):
                mode = mode.decode(errors='replace')
            rows = int(self.properties['subarray_vsize'])
            if str(mode).strip().upper() != 'ON':
                rows = int(self.properties['image_height'])
            rows = max(1, min(rows, int(self.max_height)))
        except Exception:
            return
        self.properties['timing_readout_time'] = (
            self.MOCK_FULL_READOUT_S * rows / float(self.max_height)
        )

    def captureSetup(self):
        ''' (internal use only). This is called at the start of new acquisition
        sequence to determine the current ROI and get the camera configured
        properly.'''
        self.buffer_index = -1
        self.last_frame_number = 0

        # Set sub array mode.
        self.setSubArrayMode()

        # Get frame properties.
        self.frame_x = int(self.getPropertyValue("image_width")[0])
        self.frame_y = int(self.getPropertyValue("image_height")[0])
        self.frame_bytes = self.getPropertyValue("image_framebytes")[0]

    def checkStatus(self, fn_return, fn_name="unknown"):
        ''' Check return value of the dcam function call. Throw an error if
        not as expected?
        @return The return value of the function.'''
        pass

    def getFrames(self):
        ''' Gets all of the available frames.

        This will block waiting for new frames even if there new frames
        available when it is called.

        @return (frames, (frame x size, frame y size))'''
        frames = []
        frame_x, frame_y = self.frame_x, self.frame_y

        if int(self.properties.get('trigger_source', 1)) != 1:
            # External trigger mode: return exactly the frames triggered (e.g.
            # by a simulated NIDAQ scan via mockTrigger) since the last call,
            # mirroring a hardware camera that exposes one frame per TTL edge.
            with self._mock_trigger_lock:
                num_frames = self._mock_pending_frames
                self._mock_pending_frames = 0
        else:
            # Internal trigger mode: free-run at the internal frame rate.
            cur_frame_number = self._mock_frame_number()
            num_frames = cur_frame_number - self.last_frame_number
            first = self.last_frame_number
            self.last_frame_number = cur_frame_number

        source = self.mock_frame_source
        if source is not None and num_frames > 0:
            if int(self.properties.get('trigger_source', 1)) != 1:
                frames = source.nextFrames(num_frames, (frame_y, frame_x))
            elif getattr(source, 'free_running', False):
                # Each frame of the clock is taken once: those a look took
                # already are read again, the rest taken now.
                shape = (frame_y, frame_x)
                frames = [self._mock_live_frame(source, shape, advance=number > self._mock_taken)
                          for number in range(first + 1, cur_frame_number + 1)]
                self._mock_taken = max(self._mock_taken, cur_frame_number)
            else:
                # Frames the camera took: their light acts on the sample
                # (a switchable one switches) over the set exposure.
                frames = [self._mock_live_frame(source, (frame_y, frame_x), advance=True)
                          for _ in range(num_frames)]
            if len(frames):
                self._mock_last_frame = frames[-1]
            return frames, (frame_x, frame_y)

        for i in range(num_frames):
            # Create storage
            hc_data = HMockCamData(frame_x * frame_y, self.mock_data_max_value)
            frames.append(np.reshape(hc_data.getData(), (frame_y, frame_x)))

        return frames, (frame_x, frame_y)

    def _mock_frame_number(self):
        """Frames the free-running camera has made since its clock started."""
        return int((time.time_ns() - self.mock_start_time) / 10e8
                   * self.properties['internal_frame_rate'])

    def _mock_free_running_frame(self, source, shape):
        """The newest frame of a free-running source: the frame of the clock
        taken (the ones between two looks only moved its clock on); the
        same frame until the next is due."""
        due = self._mock_frame_number() - self._mock_taken
        last = self._mock_last_frame
        # The frame kept is this acquisition's. One kept from the acquisition
        # before -- a snap, a recording or a live view that ended -- shows the
        # sample as it was then: a snap taken with the live view off returned
        # the frame of the snap before it, whatever the lasers and the stage
        # had done since.
        if (due <= 0 and last is not None and np.shape(last) == tuple(shape)
                and not self._mock_restarted):
            return last
        self._mock_restarted = False
        if due > 1:
            skip = getattr(source, 'skip', None)
            if callable(skip):
                skip(due - 1, shape)
        frame = self._mock_live_frame(source, shape, advance=due > 0)
        self._mock_taken += max(0, due)
        self._mock_last_frame = frame
        return frame

    def _mock_live_frame(self, source, shape, advance=False):
        """A live frame from the frame source, told the exposure (and whether
        the camera took it) when it takes them -- a stand-in source that
        takes only the shape gets only the shape."""
        import inspect
        try:
            parameters = inspect.signature(source.liveFrame).parameters
        except (TypeError, ValueError):
            parameters = {}
        if 'exposure_s' in parameters:
            return source.liveFrame(shape, advance=advance, exposure_s=self._mock_exposure_s())
        return source.liveFrame(shape)

    def _mock_exposure_s(self):
        """The set exposure in seconds, as the manager sets it; None (the
        frame source's reference exposure) for a value no live frame has --
        the mock's own unset default is a placeholder."""
        try:
            value = float(self.properties.get('exposure_time', 0.0))
        except (TypeError, ValueError):
            return None
        return value if 0.0 < value <= 1.0 else None

    def getLast(self):
        frame_x, frame_y = self.frame_x, self.frame_y
        source = self.mock_frame_source
        if source is not None:
            latest = getattr(source, 'latestFrame', None)
            if int(self.properties.get('trigger_source', 1)) != 1:
                # Triggered: the latest frame is the newest one the triggers
                # exposed (lit by the scan's pulses), not a look at the
                # sample between them -- the lasers are off there, and a
                # MoNaLISA scan looked dark (reported 2026-12-01). Without a
                # trigger the camera takes nothing: it keeps the last frame
                # it took, in either mode -- a fresh look showed the sample
                # with no scan running (reported 2026-12-01). getFrames
                # still takes every frame, in order.
                with self._mock_trigger_lock:
                    pending = self._mock_pending_frames
                    count = self._mock_trigger_count
                if count != self._mock_shown_count:
                    frame = (latest((frame_y, frame_x), pending)
                             if callable(latest) else None)
                    if frame is not None:
                        self._mock_last_frame = frame
                    self._mock_shown_count = count
                last = self._mock_last_frame
                if last is not None and np.shape(last) == (frame_y, frame_x):
                    return last
                return np.zeros((frame_y, frame_x), dtype=np.uint16)  # none taken yet
            if getattr(source, 'free_running', False):
                # A real camera free-runs: it takes a frame every frame
                # period, looked at or not -- a look that took none left the
                # etSTED demo's events, which come with frames, never shown
                # (reported 2026-12-02).
                return self._mock_free_running_frame(source, (frame_y, frame_x))
            frame = self._mock_live_frame(source, (frame_y, frame_x))
            self._mock_last_frame = frame
            return frame
        hc_data = HMockCamData(frame_x * frame_y, self.mock_data_max_value)
        return np.reshape(hc_data.getData(), (frame_y, frame_x))

    def mockTrigger(self, n=1):
        """Queue ``n`` externally-triggered frames (software stand-in for a
        hardware frame trigger). Only consumed by getFrames() while the camera
        is in an external trigger mode (``trigger_source != 1``)."""
        n = int(n)
        if n <= 0:
            return
        with self._mock_trigger_lock:
            self._mock_pending_frames += n
            self._mock_trigger_count += n
        # Exposed frames light the sample, taken or not.
        triggered = getattr(self.mock_frame_source, 'triggered', None)
        if callable(triggered):
            triggered(n)

    def getModelInfo(self):
        ''' Returns the model of the camera

        @param camera_id The (integer) camera id number.

        @return A string containing the camera name.'''
        return ('WARNING!: This is a Mock Version of the Hamamatsu Orca flash '
                'camera')

    def getProperties(self):
        ''' Return the list of camera properties. This is the one to call if you
        want to know the camera properties.

        @return A dictionary of camera properties.'''
        return self.properties

    def getPropertyAttribute(self, property_name):
        ''' Return the attribute structure of a particular property.

        FIXME (OPTIMIZATION): Keep track of known attributes?

        @param property_name The name of the property to get the attributes of.

        @return A DCAM_PARAM_PROPERTYATTR object.'''
        pass

    # getPropertyText
    #
    # Return the text options of a property (if any).
    #
    # @param property_name The name of the property to get the text values of.
    #
    # @return A dictionary of text properties (which may be empty).
    #
    def getPropertyText(self, property_name):
        pass

    # getPropertyRange
    #
    # Return the range for an attribute.
    #
    # @param property_name The name of the property (as a string).
    #
    # @return (minimum value, maximum value)
    #
    def getPropertyRange(self, property_name):
        pass

    # getPropertyRW
    #
    # Return if a property is readable / writeable.
    #
    # @return (True/False (readable), True/False (writeable))
    #
    def getPropertyRW(self, property_name):
        pass

    # getPropertyVale
    #
    # Return the current setting of a particular property.
    #
    # @param property_name The name of the property.
    #
    # @return (the property value, the property type)
    #
    def getPropertyValue(self, property_name):

        prop_value = self.properties[property_name]
        prop_type = property_name

        return prop_value, prop_type

    def getAdvancedPropertyInfo(self):
        """
        Mock implementation of advanced property introspection.
        Returns structured metadata for all mock camera properties.
        """
        property_info_list = []
        
        # Define mock ranges and attributes for different property types
        mock_property_metadata = {
            'exposure_time': {
                'type': 'REAL',
                'readable': True,
                'writable': True,
                'range': (0.001, 10.0),
                'text_options': None
            },
            'accumulation_time': {
                'type': 'REAL',
                'readable': True,
                'writable': False,
                'range': (1.0, 99999.0),
                'text_options': None
            },
            'image_width': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (64, self.max_width),
                'text_options': None
            },
            'image_height': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (64, self.max_height),
                'text_options': None
            },
            'subarray_hpos': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (0, self.max_width),
                'text_options': None
            },
            'subarray_vpos': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (0, self.max_height),
                'text_options': None
            },
            'subarray_hsize': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (64, self.max_width),
                'text_options': None
            },
            'subarray_vsize': {
                'type': 'LONG',
                'readable': True,
                'writable': True,
                'range': (64, self.max_height),
                'text_options': None
            },
            'subarray_mode': {
                'type': 'MODE',
                'readable': True,
                'writable': True,
                'range': None,
                'text_options': {b'OFF': 1, b'ON': 2}
            },
            'trigger_source': {
                'type': 'MODE',
                'readable': True,
                'writable': True,
                'range': (1, 3),
                'text_options': {b'INTERNAL': 1, b'EXTERNAL': 2, b'SOFTWARE': 3}
            },
            'trigger_mode': {
                'type': 'MODE',
                'readable': True,
                'writable': True,
                'range': (1, 6),
                'text_options': {b'NORMAL': 1, b'START': 6}
            },
            'internal_frame_rate': {
                'type': 'REAL',
                'readable': True,
                'writable': False,
                'range': (0.1, 100.0),
                'text_options': None
            },
            'internal_frame_interval': {
                'type': 'REAL',
                'readable': True,
                'writable': False,
                'range': (0.01, 10.0),
                'text_options': None
            },
            'timing_readout_time': {
                'type': 'REAL',
                'readable': True,
                'writable': False,
                'range': (0.001, 1.0),
                'text_options': None
            }
        }
        
        for prop_name, prop_value in self.properties.items():
            # Get metadata or use defaults
            metadata = mock_property_metadata.get(prop_name, {
                'type': 'NONE',
                'readable': True,
                'writable': True,
                'range': None,
                'text_options': None
            })
            
            prop_info = {
                'name': prop_name,
                'id': hash(prop_name) % 10000,  # Mock property ID
                'value': prop_value,
                'type': metadata['type'],
                'readable': metadata['readable'],
                'writable': metadata['writable'],
                'range': metadata['range'],
                'text_options': metadata['text_options'],
                'error': None
            }
            
            property_info_list.append(prop_info)
        
        self.__logger.debug(f"Mock: Introspected {len(property_info_list)} camera properties")
        return property_info_list

    # isCameraProperty
    #
    # Check if a property name is supported by the camera.
    #
    # @param property_name The name of the property.
    #
    # @return True/False if property_name is a supported camera property.
    #
    def isCameraProperty(self, property_name):
        if (property_name in self.properties):
            return True
        else:
            return False

    # newFrames
    #
    # Return a list of the ids of all the new frames since the last check.
    #
    # This will block waiting for at least one new frame.
    #
    # @return [id of the first frame, .. , id of the last frame]
    #
    def newFrames(self):

        # Create a list of the new frames.
        new_frames = [0]

        return new_frames

    # setPropertyValue
    #
    # Set the value of a property.
    #
    # @param property_name The name of the property.
    # @param property_value The value to set the property to.
    #
    def setPropertyValue(self, property_name, property_value):

        # Check if the property exists.
        if not (property_name in self.properties):
            return False

        # Some values are not changeable while the acquisition is running
        if (self.mock_acquisiton_running and
                (property_name == 'subarray_vpos' or property_name == 'subarray_hpos' or
                 property_name == 'subarray_vsize' or property_name == 'subarray_hsize')):
            raise Exception('Value not changeable while acquisition is running')

        # If the value is text, figure out what the
        # corresponding numerical property value is.

        self.properties[property_name] = property_value
        if property_name in ('subarray_vsize', 'subarray_mode', 'image_height'):
            self._updateMockReadoutTime()
        elif property_name == 'exposure_time':
            self._updateMockFrameRate()
        # self.__logger.debug(f'{property_name} set to: {self.properties[property_name]}')
        #     if (property_value in text_values):
        #         property_value = float(text_values[property_value])
        #     else:
        #         self.__logger.warning(f'Unknown property text value {property_value} for
        #                               f'{property_name}')
        #         return False
        return property_value

    # setSubArrayMode
    #
    # This sets the sub-array mode as appropriate based on the current ROI.
    #
    def setSubArrayMode(self):

        # Check ROI properties.
        roi_w = self.getPropertyValue("subarray_hsize")[0]
        roi_h = self.getPropertyValue("subarray_vsize")[0]
        self.properties['image_height'] = roi_h
        self.properties['image_width'] = roi_w

        # If the ROI is smaller than the entire frame turn on subarray mode
        if ((roi_w == self.max_width) and (roi_h == self.max_height)):
            self.setPropertyValue("subarray_mode", "OFF")
        else:
            self.setPropertyValue("subarray_mode", "ON")

    # startAcquisition
    #
    # Start data acquisition.
    #
    def startAcquisition(self):
        self.captureSetup()
        n_buffers = int((2.0 * 1024 * 1024 * 1024) / self.frame_bytes)
        self.number_image_buffers = n_buffers

        self.hcam_data = [HMockCamData(self.frame_x * self.frame_y, self.mock_data_max_value)
                          for i in range(1, 2)]

        self.mock_acquisiton_running = True
        self.mock_start_time = time.time_ns()
        self._mock_taken = 0
        self._mock_restarted = True

    # stopAcquisition
    #
    # Stop data acquisition.
    #
    def stopAcquisition(self):
        self.mock_acquisiton_running = False

    def updateIndices(self):
        self.mock_start_time = time.time_ns()
        self.last_frame_number = 0
        self._mock_taken = 0
        with self._mock_trigger_lock:
            self._mock_pending_frames = 0

    # shutdown
    #
    # Close down the connection to the camera.
    #
    def shutdown(self):
        pass


# Copyright (C) 2017 Federico Barabas
# This file is part of Tormenta.
#
# Tormenta is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Tormenta is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
