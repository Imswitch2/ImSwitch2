import os

from imswitch.improcess.model import DataObj
from imswitch.improcess.model.dataset_sources import resolve_dataset_source
from imswitch.improcess.model.image_sources import dataset_names, open_memory_container
from imswitch.improcess.model.memory_recording_preferences import (
    POLICY_CURRENT,
    POLICY_RECONSTRUCT,
    load_memory_recording_policy,
    normalize_policy,
    save_memory_recording_policy,
)
from .basecontrollers import ImProcessWidgetController


class MultiDataFrameController(ImProcessWidgetController):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._loadingData = False
        self._dataFolder = None
        self._addDataDelegate = None

        self._moduleCommChannel.memoryRecordings.sigDataSet.connect(self.memoryDataSet)
        self._moduleCommChannel.memoryRecordings.sigDataSavedToDisk.connect(
            self.memoryDataSavedToDisk
        )
        self._moduleCommChannel.memoryRecordings.sigDataWillRemove.connect(
            self.memoryDataWillRemove
        )
        self._commChannel.sigDataFolderChanged.connect(self.dataFolderChanged)
        self._commChannel.sigCurrentDataChanged.connect(self.currentDataChanged)
        self._commChannel.sigUseResultsAsData.connect(self.addResultsAsData)

        self._widget.sigAddDataClicked.connect(self.addDataClicked)
        self._widget.sigLoadCurrentDataClicked.connect(self.loadCurrData)
        self._widget.sigLoadAllDataClicked.connect(self.loadAllData)
        self._widget.sigUnloadCurrentDataClicked.connect(self.unloadCurrData)
        self._widget.sigUnloadAllDataClicked.connect(self.unloadAllData)
        self._widget.sigDeleteCurrentDataClicked.connect(self.deleteCurrData)
        self._widget.sigDeleteAllDataClicked.connect(self.deleteAllData)
        self._widget.sigSetAsCurrentDataClicked.connect(self.setAsCurrentData)
        self._widget.sigSaveCurrentDataClicked.connect(self.saveCurrData)
        self._widget.sigSaveAllDataClicked.connect(self.saveAllData)
        self._widget.sigSelectedItemChanged.connect(self.updateInfo)

        # How a recording ImControl kept in memory is received: listed, opened
        # as current, or opened and reconstructed. Persisted per computer; the
        # RAM reconstruction controller follows the channel signal.
        self._memoryRecordingPolicy = load_memory_recording_policy()
        setPolicy = getattr(self._widget, 'setMemoryRecordingPolicy', None)
        if callable(setPolicy):
            setPolicy(self._memoryRecordingPolicy)
        policySignal = getattr(self._widget, 'sigMemoryRecordingPolicyChanged', None)
        if policySignal is not None:
            policySignal.connect(self.memoryRecordingPolicyChanged)

        self.updateInfo()

    @property
    def memoryRecordingPolicy(self):
        return self._memoryRecordingPolicy

    def memoryRecordingPolicyChanged(self, policy):
        policy = normalize_policy(policy)
        self._memoryRecordingPolicy = policy
        try:
            save_memory_recording_policy(policy)
        except OSError as error:
            self._logger.warning(
                f'The memory-recording policy could not be saved ({error}); '
                f'it applies until ImSwitch closes.'
            )
        self._commChannel.sigMemoryRecordingPolicyChanged.emit(policy)

    def dataFolderChanged(self, dataFolder):
        self._dataFolder = dataFolder

    def currentDataChanged(self):
        if not self._loadingData:
            self._widget.setAllRowsHighlighted(False)

    def memoryDataSet(self, name, vFileItem):
        # An HDF5 byte stream, an open HDF5 file, a Zarr group or a TIFF file
        # object: whatever the storer kept, DataObj reads it as it reads the
        # same container on disk. (A Zarr group used to be pushed through
        # h5py and failed on arrival.)
        try:
            data = open_memory_container(vFileItem.data)
        except Exception as error:
            self._logger.error(
                f'The recording {name!r} handed over in memory cannot be opened: {error}'
            )
            return

        # The same discovery the on-disk path uses, rather than the container's
        # root keys. A lapse recorded to memory as one file holds a group per
        # timepoint (``scan0/Camera``), so root keys are group names that no
        # reader can open, and every timepoint arrived in ImProcess as a row
        # that fails when clicked.
        added = []
        for datasetName in dataset_names(data):
            dataObj = self.makeAndAddDataObj(
                name, datasetName, path=vFileItem.filePath if vFileItem.savedToDisk else None,
                file=data
            )
            if dataObj is not None:
                added.append(dataObj)

        if added and self._memoryRecordingPolicy in (POLICY_CURRENT, POLICY_RECONSTRUCT):
            self.openAsCurrentData(added[0])

    def openAsCurrentData(self, dataObj):
        """Load ``dataObj`` and make it the current data, as "Set as current" does."""
        try:
            self._loadingData = True
            dataObj.checkAndLoadData()
            self._commChannel.sigCurrentDataChanged.emit(dataObj)
            self._widget.setAllRowsHighlighted(False)
            highlight = getattr(self._widget, 'setRowHighlightedByDataObj', None)
            if callable(highlight):
                highlight(dataObj, True)
            self.updateInfo()
        except Exception as error:
            self._logger.error(
                f'The recording {dataObj.name!r} handed over in memory could not be '
                f'opened as the current data: {error}', exc_info=True,
            )
        finally:
            self._loadingData = False

    def memoryDataSavedToDisk(self, name, filePath):
        for dataObj in self.getDataObjsByMemRecordingName(name):
            dataObj.dataPath = filePath
            self._widget.setDataObjMemoryFlag(dataObj, False)
        self.updateInfo()

    def memoryDataWillRemove(self, name):
        for dataObj in self.getDataObjsByMemRecordingName(name):
            dataObj.checkAndUnloadData()
            self._widget.delDataByDataObj(dataObj)
        self.updateInfo()

    def getDataObjsByMemRecordingName(self, name):
        try:
            payload = self._moduleCommChannel.memoryRecordings[name].data
        except KeyError:
            return
        expectedFilename = str(payload)
        for dataObj in self._widget.getAllDataObjs():
            file = dataObj._file
            if file is None:
                continue
            # An open container handed over as is (a Zarr group, a TIFF file)
            # is the payload itself; an HDF5 file opened on the byte stream
            # names that stream.
            if file is payload or getattr(file, 'filename', None) == expectedFilename:
                yield dataObj

    def addDataObj(self, dataObj):
        """Reference an existing DataObj in Multi-data without copying it."""
        for existingDataObj in self._widget.getAllDataObjs():
            if dataObj is existingDataObj or dataObj.describesSameAs(existingDataObj):
                return existingDataObj

        self._widget.addDataObj(dataObj.name, dataObj.datasetName, dataObj)
        self._widget.setDataObjMemoryFlag(dataObj, dataObj.dataPath is None)
        self.updateInfo()
        return dataObj

    def makeAndAddDataObj(self, name, datasetName, path=None, file=None):
        """Add a row for the dataset; returns its DataObj (the existing one if listed)."""
        dataObj = DataObj(name, datasetName, path=path, file=file)
        return self.addDataObj(dataObj)

    def addResultsAsData(self, results):
        """List each image result as data a reconstructor can read; returns
        the rows added. The first becomes the current data, as a recording
        opened from disk does."""
        from imswitch.improcess.model.result_source import data_obj_from_result, is_image_result

        added = []
        for result in list(results or []):
            if not is_image_result(result):
                self._logger.warning(
                    f'{getattr(result, "name", result)!r} is not an image result; '
                    'only image results can be reconstructed'
                )
                continue
            dataObj = data_obj_from_result(result)
            if any(dataObj.describesSameAs(existing) for existing in self._widget.getAllDataObjs()):
                continue
            self._widget.addDataObj(dataObj.name, dataObj.datasetName, dataObj)
            self._widget.setDataObjMemoryFlag(dataObj, True)
            added.append(dataObj)
        if added:
            # Made the current data the way "Set as current" makes a row so.
            try:
                self._loadingData = True
                added[0].checkAndLoadData()
                self._commChannel.sigCurrentDataChanged.emit(added[0])
                self._widget.setAllRowsHighlighted(False)
                highlight = getattr(self._widget, 'setRowHighlightedByDataObj', None)
                if callable(highlight):
                    highlight(added[0], True)
            finally:
                self._loadingData = False
        self.updateInfo()
        return added

    def _normalizedPathAndName(self, path):
        source = resolve_dataset_source(path)
        normalized = str(source.path)
        return normalized, os.path.basename(normalized) or normalized

    def setAddDataDelegate(self, callback) -> None:
        """Let FileIO own the picker while preserving the Multi-data action."""
        self._addDataDelegate = callback

    def addDataClicked(self):
        if callable(self._addDataDelegate):
            self._addDataDelegate()
            return
        paths = self._widget.requestFilePathsFromUser(self._dataFolder)
        for path in paths:
            path, name = self._normalizedPathAndName(path)
            datasetsInFile = DataObj.getDatasetNames(path)
            for datasetName in datasetsInFile:
                self.makeAndAddDataObj(name, datasetName, path=path)

    def loadCurrData(self):
        for dataObj in self._widget.getSelectedDataObjs():
            dataObj.checkAndLoadData()
        self.updateInfo()

    def loadAllData(self):
        for dataObj in self._widget.getAllDataObjs():
            dataObj.checkAndLoadData()
        self.updateInfo()

    def unloadCurrData(self):
        for dataObj in self._widget.getSelectedDataObjs():
            if dataObj.dataPath is not None:  # Don't allow unloading RAM-only data
                dataObj.checkAndUnloadData()
        self.updateInfo()

    def unloadAllData(self):
        for dataObj in self._widget.getAllDataObjs():
            if dataObj.dataPath is not None:  # Don't allow unloading RAM-only data
                dataObj.checkAndUnloadData()
        self.updateInfo()

    def deleteCurrData(self):
        if not self._widget.requestDeleteSelectedConfirmation():
            return

        self.unloadCurrData()
        for dataObj in list(self._widget.getSelectedDataObjs()):
            self.deleteDataObj(dataObj)
        self.updateInfo()

    def deleteAllData(self):
        if not self._widget.requestDeleteAllConfirmation():
            return

        self.unloadAllData()
        for dataObj in list(self._widget.getAllDataObjs()):
            self.deleteDataObj(dataObj)
        self.updateInfo()

    def deleteDataObj(self, dataObj):
        if len(list(self.getDataObjsByMemRecordingName(dataObj.name))) == 1:
            del self._moduleCommChannel.memoryRecordings[dataObj.name]
            # No need to call delDataByDataObj, it will be called in memoryDataWillRemove
        else:
            self._widget.delDataByDataObj(dataObj)

    def saveCurrData(self):
        for dataObj in self._widget.getSelectedDataObjs():
            self.saveDataObj(dataObj)

    def saveAllData(self):
        for dataObj in self._widget.getAllDataObjs():
            self.saveDataObj(dataObj)

    def saveDataObj(self, dataObj):
        if dataObj.dataPath is not None:
            return  # Can't save data already on disk
        if getattr(dataObj, 'provenance_parent', None) is not None:
            return  # A result's row: the result is saved from the results list

        if (os.path.exists(self._moduleCommChannel.memoryRecordings.getSavePath(dataObj.name)) and
                not self._widget.requestOverwriteConfirmation(dataObj.name)):
            return  # File exists, user does not wish to overwrite

        self._moduleCommChannel.memoryRecordings.saveToDisk(dataObj.name)

    def setAsCurrentData(self):
        try:
            self._loadingData = True
            selectedDataObj = self._widget.getSelectedDataObj()
            selectedDataObj.checkAndLoadData()
            self._commChannel.sigCurrentDataChanged.emit(selectedDataObj)

            self._widget.setAllRowsHighlighted(False)
            self._widget.setCurrentRowHighlighted(True)
            self.updateInfo()
        finally:
            self._loadingData = False

    def updateInfo(self):
        selectedDataObj = self._widget.getSelectedDataObj()
        if selectedDataObj is None:
            self._widget.setLoadedStatusText('')
        else:
            if selectedDataObj.dataLoaded:
                self._widget.setLoadedStatusText('Yes')
            else:
                self._widget.setLoadedStatusText('No')

        self._widget.setLoadButtonEnabled(
            selectedDataObj is not None and not selectedDataObj.dataLoaded
        )
        self._widget.setUnloadButtonEnabled(
            selectedDataObj is not None and selectedDataObj.dataLoaded
            and selectedDataObj.dataPath is not None
        )
        self._widget.setSaveButtonEnabled(
            selectedDataObj is not None and selectedDataObj.dataPath is None
        )
        self._widget.setDeleteButtonEnabled(selectedDataObj is not None)
        self._widget.setSetCurrentButtonEnabled(selectedDataObj is not None)

        allDataObjs = list(self._widget.getAllDataObjs())
        self._widget.setLoadAllButtonEnabled(
            len(allDataObjs) > 0 and any([not obj.dataLoaded for obj in allDataObjs])
        )
        self._widget.setUnloadAllButtonEnabled(
            len(allDataObjs) > 0 and any([obj.dataLoaded and obj.dataPath is not None
                                          for obj in allDataObjs])
        )
        self._widget.setSaveAllButtonEnabled(
            len(allDataObjs) > 0 and any([obj.dataLoaded and obj.dataPath is None
                                          for obj in allDataObjs])
        )
        self._widget.setDeleteAllButtonEnabled(len(allDataObjs) > 0)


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
