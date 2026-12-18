import os
import time
from dataclasses import dataclass, field
from typing import Any

from dataclasses_json import dataclass_json, Undefined, CatchAll

from imswitch.imcommon.model import dirtools


@dataclass(frozen=True)
class RecordingOptions:
    """Where the Recording widget saves by default. A property of the
    computer, set with Preferences > Recordings folder…"""
    outputFolder: str = os.path.join(dirtools.UserFileDirs.Root, 'recordings')
    includeDateInOutputFolder: bool = True
    #: Whether a recording keeps the whole shared attribute table beside its
    #: participants block (``Participants:json``, see
    #: ``imswitch.imcontrol.model.recording_participants``). Off, a file
    #: leaves out the other detectors' ``Detector:*`` keys, the ``Laser:*``
    #: keys of lasers that did not take part and the unset ``Rec:*`` keys.
    #: Set by hand in the options file; it has no dialog.
    writeLegacyMetadata: bool = True
    #: How recordings and snaps are compressed and chunked: the name of a
    #: storage profile, built in or from ``config/storage_profiles.json``
    #: (``model/storage_profiles.py``). ``Default`` writes what ImSwitch always
    #: wrote. A name that no profile has stops a recording or snap before it
    #: starts, saying so; it is never replaced by another profile.
    storageProfile: str = 'Default'

    def folderFor(self, when=None) -> str:
        """ The folder recordings made at ``when`` (a timestamp, default now)
        go to: ``outputFolder``, plus a ``YYYY-MM-DD`` subfolder when
        ``includeDateInOutputFolder`` is on. """
        if not self.includeDateInOutputFolder:
            return self.outputFolder
        return os.path.join(self.outputFolder,
                            time.strftime('%Y-%m-%d', time.localtime(when)))


@dataclass(frozen=True)
class WatcherOptions:
    outputFolder: str = os.path.join(dirtools.UserFileDirs.Root, 'scripts')


@dataclass(frozen=True)
class MemoryOptions:
    """How much RAM ImSwitch may spend on buffering and on automatic work.

    A property of the computer, which is why it lives here and not in the
    setup file. Each field is a limit on one thing, in MiB, and defaults to
    what the code did before it was settable; none of them is a process limit
    (camera drivers and datasets are outside them). Adopted at startup by
    ``imswitch.imcommon.model.memory_limits.configure``; a value that is not
    a positive whole number is reported and the default stands.

    The fields are typed ``Any`` on purpose: the JSON loader coerces an
    ``int`` field itself -- ``"lots"`` raised before any validation could
    run, and ``2.5`` silently became ``2`` -- so the raw value has to reach
    ``configure`` untouched for the promise above to hold.
    """
    #: Backlog the recording writer may hold before the acquisition loop
    #: blocks. MiB, a positive whole number.
    writerQueueMB: Any = 512
    #: Backlog any one (detector, consumer) chunk queue may hold before that
    #: consumer's stream is declared incomplete. MiB, a positive whole number.
    perDetectorQueueMB: Any = 256
    #: Working set ImProcess may spend on automatic work: contrast sampling and
    #: the mean preview computed on load. MiB, a positive whole number. Sized
    #: for a typical workstation, not tied to the acquisition queues: it bounds
    #: a transient computation, not a backlog.
    processingWorkingSetMB: Any = 1024
    #: Results the ImProcess workflow editor keeps between interactive runs,
    #: so a re-run starts from them. MiB, a positive whole number. Least
    #: recently used results go first; evicting one only costs a re-run.
    workflowCacheMB: Any = 4096
    #: The per-pixel TCSPC histograms the Lifetime panel keeps from its last
    #: run ("Keep histograms"), all detectors together. MiB, a positive whole
    #: number. A run whose histograms would exceed it is refused before it
    #: starts, saying the size and this limit.
    keptHistogramsMB: Any = 2048
    #: What recordings kept only in memory ("Save in memory") may hold in
    #: all, the ones still held included. MiB, a positive whole number;
    #: unset (None), a recording may fill half of the memory available when
    #: it starts. A recording that would not fit is refused; one that reaches
    #: it stops and keeps its frames.
    memoryRecordingMB: Any = None


@dataclass_json(undefined=Undefined.INCLUDE)
@dataclass(frozen=True)
class Options:
    #: The setup file in use, named relative to the setup folder with '/'
    #: separators (``mock/point_scanning/simple_mock_setup.json``), or by
    #: its absolute path when it lives elsewhere. See ``setupfolder``.
    setupFileName: str
    #: Where this computer keeps its setup files (Preferences > Setup
    #: folder…); empty for the default ``<ImSwitchConfig>/imcontrol_setups``.
    setupFolder: str = ''
    recording: RecordingOptions = field(default_factory=RecordingOptions)
    watcher: WatcherOptions = field(default_factory=WatcherOptions)
    memory: MemoryOptions = field(default_factory=MemoryOptions)
    _catchAll: CatchAll = None



# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
