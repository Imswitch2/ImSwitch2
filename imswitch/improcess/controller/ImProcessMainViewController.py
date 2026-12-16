from .DataFrameController import DataFrameController
from .LiveModeController import LiveModeController
from .MemoryLiveController import MemoryLiveController
from .ReconstructionViewController import ReconstructionViewController
from .GraphController import GraphController
from .MetadataController import MetadataController
from .SmlmRenderController import SmlmRenderController
from .ScanParamsController import ScanParamsController
from .WidefieldStarssBatchController import WidefieldStarssBatchController
from .FileIOController import FileIOController
from .ProcessingSessionController import ProcessingSessionController
from .ProcessingQueueController import ProcessingQueueController
from .ReconstructorManagerController import ReconstructorManagerController
from .MoNaLISAController import MoNaLISAController
from .basecontrollers import ImProcessWidgetController


class ImProcessMainViewController(ImProcessWidgetController):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.dataFrameController = self._factory.createController(
            DataFrameController, self._widget.dataFrame, mainController=self
        )
        self.reconstructionController = self._factory.createController(
            ReconstructionViewController, self._widget.reconstructionWidget
        )
        self.liveModeController = self._factory.createController(
            LiveModeController, self._widget.directoryWatcherFrame, main_controller=self
        )
        self.memoryLiveController = self._factory.createController(
            MemoryLiveController, self._widget.directoryWatcherFrame, mainController=self
        )
        self.wfsBatchController = self._factory.createController(
            WidefieldStarssBatchController, self._widget, mainController=self
        )
        self.fileIOController = self._factory.createController(
            FileIOController, self._widget, mainController=self
        )
        self.processingSessionController = self._factory.createController(
            ProcessingSessionController,
            self._widget.processingSessionFrame,
            mainController=self,
            fileIOController=self.fileIOController,
            reconstructionController=self.reconstructionController,
            dataWorkspace=getattr(self._widget, "dataWorkspaceFrame", None),
        )
        set_session_controller = getattr(self.liveModeController, "setSessionController", None)
        if callable(set_session_controller):
            set_session_controller(self.processingSessionController)
        self.graphController = None
        if self._widget.graphWidget is not None:
            self.graphController = self._factory.createController(
                GraphController, self._widget.graphWidget
            )
        self.metadataController = None
        if self._widget.metadataWidget is not None:
            self.metadataController = self._factory.createController(
                MetadataController, self._widget.metadataWidget
            )
        self.smlmRenderController = None
        if getattr(self._widget, "smlmRenderWidget", None) is not None:
            self.smlmRenderController = self._factory.createController(
                SmlmRenderController, self._widget.smlmRenderWidget
            )
        self.scanParamsController = self._factory.createController(
            ScanParamsController, self._widget.scanParamsDialog
        )
        self.reconstructorManager = self._factory.createController(
            ReconstructorManagerController, self._widget, mainController=self
        )
        self.monalisaController = self._factory.createController(
            MoNaLISAController, self._widget, mainController=self
        )

        # Initialize the active reconstructor after all subsidiary controllers exist
        self._activeReconstructor = None
        self.reconstructorManager.initActiveReconstructor()

        # Shared processing lane for Session auto/manual work and Loaded batches.
        # DirectoryWatcher remains a separate legacy entry point.
        self.processingQueueController = self._factory.createController(
            ProcessingQueueController,
            self._widget,
            mainController=self,
            sessionController=self.processingSessionController,
            reconstructorManager=self.reconstructorManager,
        )
        self.processingSessionController.setProcessingQueueController(
            self.processingQueueController
        )
        queue_frame = getattr(self._widget, 'processingQueueFrame', None)
        if queue_frame is not None:
            queue_frame.sigPauseRequested.connect(self.processingQueueController.pause)
            queue_frame.sigResumeRequested.connect(self.processingQueueController.resume)
            queue_frame.sigSkipCurrentRequested.connect(self.processingQueueController.skipCurrent)
            queue_frame.sigRemoveWaitingRequested.connect(
                self.processingQueueController.removeWaiting
            )
            queue_frame.sigMoveWaitingRequested.connect(
                self.processingQueueController.moveWaiting
            )
            self.processingQueueController.sigQueueChanged.connect(
                queue_frame.setProcessingQueue
            )
            queue_frame.setProcessingQueue(self.processingQueueController.queueSnapshot())

        footer = getattr(self._widget, '_btnFrame', None)
        if footer is not None:
            footer.sigProcessSelectedRequested.connect(self._processSelectedFromDataFooter)
            footer.sigAddSelectedToMultiDataRequested.connect(
                self._addSelectedToMultiDataFromFooter
            )
            footer.sigAutoProcessingChanged.connect(
                self.processingSessionController.setAutoProcessingEnabled
            )
            footer.sigProcessWhileAcquiringChanged.connect(
                self.processingSessionController.setProcessWhileAcquiring
            )
            footer.sigQueuePauseResumeRequested.connect(
                self._queuePauseResumeFromFooter
            )
            footer.sigQueueSkipCurrentRequested.connect(
                self.processingQueueController.skipCurrent
            )
            footer.sigQueueRemoveSelectedRequested.connect(
                queue_frame.requestRemoveSelected if queue_frame is not None else lambda: None
            )
            footer.sigQueueMoveSelectedRequested.connect(
                queue_frame.requestMoveSelected if queue_frame is not None else lambda _direction: None
            )
            self.processingQueueController.sigQueueChanged.connect(footer.setProcessingQueue)
            self.processingQueueController.sigProgressChanged.connect(footer.setQueueProgress)
            self.processingQueueController.sigQueueChanged.connect(
                lambda _snapshot: self.reconstructorManager.refreshUpdateReconstructionAvailability()
            )
            footer.setProcessingQueue(self.processingQueueController.queueSnapshot())

        self._currentDataObj = None

        self._commChannel.sigDataFolderChanged.connect(self.fileIOController.dataFolderChanged)
        self._commChannel.sigSaveFolderChanged.connect(self.fileIOController.saveFolderChanged)
        self._commChannel.sigCurrentDataChanged.connect(self.currentDataChanged)
        self._commChannel.sigScanParamsUpdated.connect(self.monalisaController.scanParamsUpdated)

        self._widget.sigSaveReconstruction.connect(lambda: self.fileIOController.saveCurrent('reconstruction'))
        self._widget.sigSaveReconstructionAll.connect(lambda: self.fileIOController.saveAll('reconstruction'))
        savePicked = getattr(self._widget.reconstructionWidget, 'sigSaveResultRequested', None)
        if savePicked is not None:
            # The result list's own "Save result…": the same path, for the
            # entry that was right-clicked rather than the active one.
            savePicked.connect(
                lambda result: self.fileIOController.saveCurrent('reconstruction', result=result)
            )
        self._widget.sigSaveCoeffs.connect(lambda: self.fileIOController.saveCurrent('coefficients'))
        self._widget.sigSaveCoeffsAll.connect(lambda: self.fileIOController.saveAll('coefficients'))
        self._widget.sigOpenFolderPreferences.connect(self.fileIOController.openFolderPreferences)
        self._widget.folderPreferencesDialog.sigSaveRequested.connect(
            self.fileIOController.saveFolderPreferences
        )

        self._widget.sigReconstuctCurrent.connect(self.reconstructorManager.reconstructCurrent)
        self._widget.sigCancelReconstruction.connect(
            self.reconstructorManager.cancelReconstruction
        )
        self._widget.sigReconstructMultiConsolidated.connect(
            lambda: self.reconstructorManager.reconstructMulti(consolidate=True)
        )
        self._widget.sigReconstructMultiIndividual.connect(
            lambda: self.reconstructorManager.reconstructMulti(consolidate=False)
        )
        self._widget.sigQuickLoadData.connect(self.fileIOController.quickLoadData)
        self._widget.sigQuickLoadVirtualData.connect(self.fileIOController.quickLoadVirtualData)
        self._widget.sigUpdate.connect(self.reconstructorManager.updateReconstruction)

        self._widget.sigShowPatternChanged.connect(self.monalisaController.togglePattern)
        self._widget.sigFindPattern.connect(self.monalisaController.findPattern)
        self._widget.sigShowScanParamsClicked.connect(self.monalisaController.showScanParamsDialog)
        self._widget.sigPatternParamsChanged.connect(self.monalisaController.updatePattern)
        self._widget.sigFilesDropped.connect(self.fileIOController.handleDroppedFiles)

        # The Parameters-dock picker lets the user flip between registered
        # reconstructors on the fly. The controller is the authority on the
        # registry, so the view just signals the chosen plugin id.
        try:
            self._widget.sigActiveReconstructorChanged.connect(
                self.reconstructorManager._on_user_changed_reconstructor
            )
        except AttributeError:
            # Older view builds without the picker degrade silently.
            pass
        self.monalisaController.updatePattern()
        self.monalisaController.updateScanParams()

    def _processSelectedFromDataFooter(self, context: str, position: str) -> None:
        context = str(context or '')
        position = 'next' if str(position) == 'next' else 'end'
        footer = getattr(self._widget, '_btnFrame', None)
        scope_getter = getattr(footer, 'selectedTimepointScope', None) if footer is not None else None
        timepoint_scope = scope_getter() if callable(scope_getter) else None
        # ``None`` means Current T was selected while its lazy load is not ready.
        # The footer normally disables Reconstruct in that state; fail closed if
        # a programmatic trigger still reaches this method.
        if timepoint_scope is None:
            return
        if context == 'session':
            self.processingSessionController.processSelectedDatasets(
                position, timepoint_scope=timepoint_scope
            )
            return
        if context != 'loaded':
            return
        frame = getattr(self._widget, 'loadedDataFrame', None)
        data_objs = frame.selectedDataObjs() if frame is not None else []
        self.processingQueueController.enqueueLoadedDataObjs(
            data_objs, position=position, timepoint_scope=timepoint_scope
        )

    def _addSelectedToMultiDataFromFooter(self, context: str) -> None:
        context = str(context or '')
        if context == 'session':
            self.processingSessionController.loadSelectedAsMultiData()
        elif context == 'loaded':
            self.fileIOController.addLoadedSelectionToMultiData()

    def _queuePauseResumeFromFooter(self) -> None:
        snapshot = self.processingQueueController.queueSnapshot()
        if bool((snapshot or {}).get('paused', False)):
            self.processingQueueController.resume()
        else:
            self.processingQueueController.pause()

    def currentDataChanged(self, dataObj):
        """Thin dispatcher: set shared state and delegate to specialized
        controllers for parameter loading (reconstructor manager) and
        MoNaLISA scan-param parsing."""
        self._currentDataObj = dataObj

        self.reconstructorManager.currentDataChanged(dataObj)
        if dataObj is None:
            return

        # Load reconstructor parameters from dataset metadata (best-effort).
        if (
            getattr(dataObj, 'sourceKind', 'image') == 'image'
            and hasattr(self._widget.parTree, "load_from_attrs")
        ):
            try:
                # Pass the source too: a widget that can read the resolved
                # acquisition layout should not re-parse the same attributes.
                try:
                    self._widget.parTree.load_from_attrs(
                        dataObj.attrs or {}, dataObj
                    )
                except TypeError:
                    self._widget.parTree.load_from_attrs(dataObj.attrs or {})
            except Exception as exc:
                self._logger.warning(f"Could not load reconstructor params from metadata: {exc}")

        # MoNaLISA-specific scan-params housekeeping (also best-effort).
        if getattr(dataObj, 'sourceKind', 'image') == 'image':
            self.monalisaController.parseScanParamsFromAttrs(dataObj)

        # Pass-through reconstructors don't require an explicit click — the
        # data is the result. Route to the viewer the moment a current
        # DataObj is set, so 'view-only' and similar plugins display files
        # in a single user action instead of three.
        if (
            self._activeReconstructor is not None
            and getattr(self._activeReconstructor, 'is_pass_through', False)
            and dataObj is not None
            and self.reconstructorManager._accepts_current_source(
                self._activeReconstructor
            )
        ):
            try:
                self.reconstructorManager.showPassThrough(dataObj)
            except Exception as exc:
                self._logger.warning(
                    f"Pass-through auto-route failed for {self._activeReconstructor.id}: {exc}"
                )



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
