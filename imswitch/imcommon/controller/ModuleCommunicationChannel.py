from imswitch.imcommon.framework import Signal, SignalInterface
from imswitch.imcommon.model import VFileCollection


class ModuleCommunicationChannel(SignalInterface):
    """
    ModuleCommunicationChannel is a class that handles the communication
    between modules.
    """
    sigRunScript = Signal(str)
    sigExecutionFinished = Signal()
    # Runs of a script file with scriptInput() values (imcontrol's
    # ScriptRunner widget -> imscripting). Started/finished are emitted for
    # every run, whoever asked for it, with its ScriptRunResult; a refused
    # request is reported as finished (failed) without a start.
    sigRunScriptFile = Signal(str, object, str)  # (scriptPath, inputs, requestId)
    sigStopScriptRun = Signal(str)  # (requestId)
    sigScriptRunStarted = Signal(object)  # (ScriptRunResult)
    sigScriptRunFinished = Signal(object)  # (ScriptRunResult)
    #: A script run has ended; True if it ran to completion (not cancelled or failed).
    sigScriptRunEnded = Signal(bool)  # (succeeded)
    sigLiveReconResult = Signal(str, object, object)  # (name, image, scale)
    #: A ``ProcessingResult`` made outside ImProcess -- ImControl's live
    #: reconstruction tool sends the one it holds -- offered to ImProcess's
    #: result list: ``(result, displayName)``. The object itself crosses,
    #: as everything on this channel does; the modules share one process.
    sigProcessingResultProduced = Signal(object, str)
    #: A script's show(): display an array in ImControl's image view, in the
    #: layer of that name (replaced when it exists).
    sigShowImage = Signal(str, object, object)  # (name, image, scale)

    #: Open these files in ImProcess as File > Quick load data does (ImControl's
    #: after-recording action "open in ImProcess" -> ImProcess): ``(paths)``,
    #: a list of file or Zarr-directory paths on disk.
    sigOpenInImProcess = Signal(object)

    @property
    def memoryRecordings(self):
        return self.__memoryRecordings

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__memoryRecordings = VFileCollection()
        self.__registeredModules = set()

    def register(self, modulePackage):
        self.__registeredModules.add(self.getModuleId(modulePackage))

    def unregister(self, modulePackage):
        self.__registeredModules.remove(self.getModuleId(modulePackage))

    def getModuleId(self, modulePackage):
        moduleId = modulePackage.__name__
        moduleId = moduleId[moduleId.rindex('.') + 1:]  # E.g. "imswitch.imcontrol" -> "imcontrol"
        return moduleId

    def isModuleRegistered(self, moduleId):
        return moduleId in self.__registeredModules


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
