"""ImSwitch Plugin API.

This is the stable surface for plugin authors. Plugin implementations should
import only from imswitch.pluginapi, not from deep internal paths.
"""

from . import devices as _devices
from .devices import *

__all__ = list(_devices.__all__)
