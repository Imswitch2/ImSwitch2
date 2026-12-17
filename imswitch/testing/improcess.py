"""Drive the real ImProcess window from a virtual-rig script.

ImProcess has no script API yet (no ``api.improcess``). Until it has one, a
rig script does what a user does with the mouse through this driver: it
presses the same buttons, picks in the same combo boxes and triggers the same
menu actions, so the slots that run are the ones a user's click runs::

    from imswitch.testing.improcess import ImProcess

    ip = ImProcess(rig)
    ip.selectReconstructor('view-only')
    ip.open(path)                      # Quick load, as from the file dialog
    stack = ip.results()[-1]           # {'name', 'kind', 'shape', 'axes', 'scales', 'unit', ...}
    made = ip.runProcessor('projection', {'Mode': 'mean'})
    image = ip.data(made[0]['name'])   # numpy array
    ip.save(made[0]['name'], rig.folder + '/mean.tiff')

Every method may be called from the script thread (it hops to the GUI thread
itself) or from inside ``rig.onGui``. What a method returns is plain data
(``dict``/``list``/``numpy``), never a widget or a result object, so a script
can hand it to ``rig.report``.

The driver is thin on purpose. Where the application offers a public method
or a signal of the view, the driver uses it. Where the only way is a private
attribute, the access is in :class:`_Private` at the end of this file and
nowhere else: that class is the list of what a script API of ImProcess
(``@APIExport`` on its controllers) has to offer.
"""
import os
import time

import numpy as np

__all__ = ['ImProcess']


class ImProcess:
    """The ImProcess window of a running virtual-rig program.

    Args:
        rig: the script's ``rig``.
    """

    def __init__(self, rig):
        if 'improcess' not in rig.controllers:
            raise RuntimeError("ImProcess is not loaded in this run (modules=[..., 'improcess'])")
        self._rig = rig
        self._main = rig.controllers['improcess']
        self._view = rig.views['improcess']
        self._private = _Private(self._main, self._view)

    # -- reconstructors ----------------------------------------------------

    def reconstructors(self):
        """Ids of the reconstructors the picker offers, in its order."""
        return self._gui(lambda: [self._private.picker().itemData(i)
                                  for i in range(self._private.picker().count())])

    def activeReconstructor(self):
        """Id of the reconstructor that would run now."""
        return self._gui(lambda: self._private.activeReconstructor().id)

    def loadReconstructor(self, pluginId):
        """Tools > Load reconstructor > ``pluginId``: bring a known reconstructor
        into the picker for the session (the picker only offers the setup's)."""
        def load():
            if pluginId in [self._private.picker().itemData(i)
                            for i in range(self._private.picker().count())]:
                return
            self._view.sigLoadReconstructorRequested.emit(pluginId)
            offered = [self._private.picker().itemData(i)
                       for i in range(self._private.picker().count())]
            if pluginId not in offered:
                raise AssertionError(f'Load reconstructor {pluginId!r}: the picker now offers {offered}')
        self._gui(load)

    def selectReconstructor(self, pluginId):
        """Pick a reconstructor in the Parameters dock's picker."""
        def pick():
            combo = self._private.picker()
            for index in range(combo.count()):
                if combo.itemData(index) == pluginId:
                    combo.setCurrentIndex(index)  # the user's pick: emits like a click
                    break
            else:
                raise ValueError(f'the picker does not offer {pluginId!r}; it offers '
                                 f'{[combo.itemData(i) for i in range(combo.count())]}')
            active = self._private.activeReconstructor().id
            if active != pluginId:
                raise AssertionError(
                    f'picked {pluginId!r} but the active reconstructor is {active!r}')
        self._gui(pick)

    def parameters(self):
        """The active reconstructor's parameters, as its widget reports them."""
        return self._gui(lambda: dict(self._private.parameterWidget().get_values()))

    def setParameters(self, values):
        """Set parameters of the active reconstructor in its widget.

        ``values`` maps what the widget understands: keys of ``set_values``
        when the widget has one, else labels of its form rows (see
        :meth:`setProcessorParameters`).
        """
        self._gui(lambda: _setValues(self._private.parameterWidget(), values))

    # -- data ---------------------------------------------------------------

    def open(self, paths, timeout=60.0):
        """Quick load one file or several (File > Quick load, with the file
        dialog answered by ``paths``). Returns :meth:`currentData`.

        The first file becomes Current data. With a pass-through reconstructor
        (view-only) that alone publishes a result.
        """
        paths = [paths] if isinstance(paths, (str, os.PathLike)) else list(paths)
        paths = [str(path) for path in paths]
        for path in paths:
            if not os.path.exists(path):
                raise FileNotFoundError(path)

        def load():
            with self._private.fileDialogAnswer(paths):
                self._view.sigQuickLoadData.emit()
        self._gui(load)
        self._waitIdle(timeout)
        return self.currentData()

    def drop(self, paths, timeout=60.0):
        """Drop files onto the window (the drag-and-drop path)."""
        paths = [paths] if isinstance(paths, (str, os.PathLike)) else list(paths)
        self._gui(lambda: self._view.sigFilesDropped.emit([str(path) for path in paths]))
        self._waitIdle(timeout)
        return self.currentData()

    def currentData(self):
        """Current data: ``{'name', 'path', 'dataset', 'shape', 'axes',
        'scales', 'unit'}``, or None when nothing is current."""
        def describe():
            dataObj = self._private.currentDataObj()
            if dataObj is None:
                return None
            entry = {'name': dataObj.name, 'path': _text(getattr(dataObj, 'dataPath', None)),
                     'dataset': _text(getattr(dataObj, 'datasetName', None)),
                     'shape': None, 'axes': None, 'scales': None, 'unit': None}
            if getattr(dataObj, 'sourceKind', 'image') == 'image':
                data = dataObj.data_source if dataObj.sourceLoaded else None
                if data is None and dataObj.dataLoaded:
                    data = dataObj.data
                # A lazily opened source (every HDF5/Zarr recording, kept in memory
                # or not) is a VirtualImageSource that wraps the array.
                data = getattr(data, 'array', data)
                entry['shape'] = None if data is None else [int(n) for n in data.shape]
                entry['axes'] = _strings(dataObj.axis_labels)
                entry['scales'] = _floats(dataObj.axis_scales)
                entry['unit'] = _text(dataObj.scale_unit)
            return entry
        return self._gui(describe)

    def loaded(self):
        """Names of the sources in the Loaded catalog."""
        return self._gui(lambda: [obj.name for obj in self._private.loadedDataObjs()])

    def multiData(self):
        """Names of the items in the Multi-data list."""
        return self._gui(lambda: [obj.name for obj in self._view.getMultiDatas()])

    def memoryRecordings(self):
        """Names of ImControl's recordings kept in memory that ImProcess can
        open (``moduleCommChannel.memoryRecordings``)."""
        return self._gui(lambda: [name for name, _item in self._private.memoryRecordings()])

    def setMemoryRecordingPolicy(self, policy):
        """The Multidata dock's "In-memory recordings" setting: ``'list'``,
        ``'current'`` or ``'reconstruct'``, chosen as the user does."""
        self._gui(lambda: self._private.setMemoryRecordingPolicy(policy))

    # -- reconstruction -----------------------------------------------------

    def reconstruct(self, timeout=120.0):
        """Press "Reconstruct current" and wait for the run to end.

        Returns the descriptions of the results the run added to the list.
        AssertionError when the run adds none.
        """
        before = self._identities()
        self._gui(lambda: self._private.reconstructButton().click())
        self._waitIdle(timeout)
        try:
            self._rig.waitUntil(lambda: self._identities() != before, timeout=5.0,
                                what='a result of "Reconstruct current" in the list')
        except AssertionError:
            raise AssertionError(
                f'"Reconstruct current" with {self.activeReconstructor()!r} on '
                f'{self.currentData()} added no result. Status: {self.status()!r}') from None
        self._waitIdle(timeout)
        return [entry for entry in self.results() if entry['id'] not in before]

    def status(self):
        """What the window tells the user: the reconstruction job line and
        the status bar."""
        return self._gui(lambda: self._private.statusTexts())

    # -- results ------------------------------------------------------------

    def results(self):
        """The results list, in its order: one ``dict`` per entry with
        ``name`` (as listed), ``kind``, ``type``, ``shape``, ``axes``,
        ``scales``, ``unit``, ``dtype``, ``current`` and, for localization results,
        ``count`` and ``columns``."""
        def listed():
            current = self._private.resultList().getActiveResult()
            return [_describe(name, result, result is current)
                    for name, result in self._private.resultList().getAllResults()]
        return self._gui(listed)

    def result(self, name=None):
        """One entry of :meth:`results`: by listed name, or the current one."""
        self._ensureCurrent(name)
        return self._gui(lambda: _describe(*self._find(name), True))

    def select(self, name):
        """Click a result in the list: it becomes current and is shown."""
        def click():
            _name, result = self._find(name)
            if not self._private.resultList().selectResult(result):
                raise AssertionError(f'{name!r} is not in the results list')
        self._gui(click)
        self._rig.settle(0.2)

    def data(self, name=None):
        """The pixels of a result as a numpy array (materialised)."""
        self._ensureCurrent(name)
        return self._gui(lambda: np.array(self._find(name)[1].data))

    def table(self, name=None, columns=None):
        """A localization (or table) result as ``{column: numpy array}``."""
        self._ensureCurrent(name)
        def read():
            result = self._find(name)[1]
            return _table(result, columns)
        return self._gui(read)

    def attribute(self, attribute, name=None):
        """A public attribute of a result object as a numpy array: what a
        result type carries beside its pixels (``'drift_xy'`` of a
        drift-corrected stack, in pixels as ``(dy, dx)`` per frame)."""
        self._ensureCurrent(name)
        return self._gui(lambda: np.array(getattr(self._find(name)[1], attribute)))

    def remove(self, name):
        """Remove a result from the list (the file, if any, stays)."""
        self._gui(lambda: self._private.resultList().removeResult(self._find(name)[1]))

    # -- processors ---------------------------------------------------------

    def openTool(self, toolId):
        """Open a tool's panel as the Tools menu does; returns its dock title."""
        def load():
            self._view.sigLoadProcessorRequested.emit(toolId)
            if self._view.getRuntimeAnalysisWidget(toolId) is None:
                raise AssertionError(f'no panel opened for the tool {toolId!r}')
        self._gui(load)
        self._rig.settle(0.2)

    def processorParameters(self, toolId):
        """What the panel of ``toolId`` would run with."""
        return self._gui(lambda: dict(self._panel(toolId).parameterValues()))

    def setProcessorParameters(self, toolId, values):
        """Set parameters in a processor panel, as the user does.

        Keys are the labels of the panel's form rows without the colon
        (``{'Mode': 'mean', 'First slice': 2}``): a combo takes its text, a
        spin box a number, a check box a bool, a line edit text. A panel
        whose widget declares ``set_values`` also takes its own keys.
        """
        self._gui(lambda: _setValues(self._panel(toolId).paramWidget, values))

    def runProcessor(self, toolId, parameters=None, on=None, timeout=120.0, expectResults=True):
        """Run a processor on a result through its panel and wait.

        Opens the panel if needed, selects ``on`` in the results list (the
        current result when None), sets ``parameters``, presses the panel's
        Run button and waits until the run is over. Returns the descriptions
        of the results it added (or replaced the input with).
        """
        self.openTool(toolId)
        if on is not None:
            self.select(on)
        if parameters:
            self.setProcessorParameters(toolId, parameters)
        before = self._identities()

        def press():
            panel = self._panel(toolId)
            if not panel.runButton.isEnabled():
                raise AssertionError(
                    f'the Run button of {toolId!r} is disabled for '
                    f'{_describe(*self._find(None), True)}: {panel.statusLabel.text()!r}')
            panel.runButton.click()
        self._gui(press)
        self._rig.waitUntil(lambda: not self._panel(toolId).isRunning(), timeout=timeout,
                            what=f'the end of the {toolId} run')
        self._rig.settle(0.2)
        made = [entry for entry in self.results() if entry['id'] not in before]
        if expectResults and not made:
            raise AssertionError(f'{toolId} made no result: {self.processorStatus(toolId)!r}')
        return made

    def processorStatus(self, toolId):
        """The status line of a processor panel."""
        return self._gui(lambda: self._panel(toolId).statusLabel.text())

    def renderPanel(self):
        """The SMLM render panel, when the setup's processing block asks for it
        (``smlmRenderPanel``): ``{'enabled', 'status', 'mode'}`` or None."""
        return self._gui(lambda: self._private.renderPanel())

    # -- the viewer ---------------------------------------------------------

    def viewerLayers(self):
        """What the embedded napari viewer shows: one ``dict`` per layer with
        ``name``, ``type``, ``shape``, ``visible``, ``scale`` and, for image
        layers, ``contrast`` and the ``max`` of the data."""
        def layers():
            viewer = self._private.resultList().getNapariViewer()
            if viewer is None:
                return []
            described = []
            for layer in viewer.layers:
                data = getattr(layer, 'data', None)
                entry = {'name': layer.name, 'type': type(layer).__name__,
                         'visible': bool(layer.visible),
                         'shape': [int(n) for n in getattr(data, 'shape', ())],
                         'scale': _floats(layer.scale)}
                if type(layer).__name__ == 'Image':
                    entry['contrast'] = _floats(layer.contrast_limits)
                    entry['max'] = float(np.max(data)) if np.size(data) else None
                described.append(entry)
            return described
        return self._gui(layers)

    def viewerAxes(self):
        """Axis labels of the viewer's dimensions, in its order."""
        def labels():
            viewer = self._private.resultList().getNapariViewer()
            return [] if viewer is None else [str(label) for label in viewer.dims.axis_labels]
        return self._gui(labels)

    # -- saving -------------------------------------------------------------

    def save(self, name, path):
        """File > Save reconstruction for the result ``name`` (None: the
        current one), with the file dialog answered by ``path``. The suffix
        picks the format, as in the dialog. Returns the files now on disk
        that the save names (``path`` itself for a single-file format)."""
        path = str(path)
        if name is not None:
            self.select(name)

        def save():
            with self._private.fileDialogAnswer(path):
                self._view.sigSaveReconstruction.emit()
        self._gui(save)
        if not os.path.exists(path):
            raise AssertionError(f'Save reconstruction did not write {path}')
        return path

    # -- workflows ----------------------------------------------------------

    def runWorkflow(self, path, files=None, outDir=None, timeout=300.0):
        """Workflows > Run workflow: on ``files`` (a batch over recordings)
        when given, else on the selected results. Waits for the run to end
        and returns the results it added to the list."""
        before = self._identities()

        def start():
            controller = self._private.workflowController()
            if files is not None:
                controller.runWorkflowOverFiles(str(path), [str(f) for f in files],
                                                out_dir=outDir, overwrite=True)
            else:
                controller.runWorkflowOnResults(str(path), out_dir=outDir, overwrite=True)
        self._gui(start)
        self._rig.waitUntil(lambda: not self._private.workflowRunning(), timeout=timeout,
                            what='the end of the workflow run')
        self._rig.settle(0.3)
        return [entry for entry in self.results() if entry['id'] not in before]

    # -- live reconstruction (the Directory watcher panel) -------------------

    def watch(self, folder):
        """Directory watcher dock: choose ``folder`` as the watched root and tick
        *Start monitoring*. A recording written into ``folder`` is then followed
        by the active reconstructor while it is still being written."""
        folder = str(folder)
        if not os.path.isdir(folder):
            raise FileNotFoundError(folder)
        self._gui(lambda: self._private.watchFolder(folder))

    def stopWatching(self):
        """Untick *Start monitoring*; what was reconstructed stays in the list."""
        self._gui(lambda: self._private.stopWatching())

    def isWatching(self):
        """Whether *Start monitoring* is ticked."""
        return self._gui(lambda: self._private.isWatching())

    # -- internals ----------------------------------------------------------

    def _ensureCurrent(self, name):
        """A result that is current shows up a moment after the load or the run
        that makes it (the list is filled by a queued signal): on a loaded
        machine that moment is longer than the wait for "idle". Waits for it."""
        if name is None:
            self._rig.waitUntil(lambda: self._private.resultList().getActiveResult() is not None,
                                timeout=15.0, what='a current result in the results list')

    def _gui(self, function):
        return self._rig.onGui(function)

    def _identities(self):
        return self._gui(lambda: {id(result) for _name, result
                                  in self._private.resultList().getAllResults()})

    def _find(self, name):
        results = self._private.resultList()
        if name is None:
            result = results.getActiveResult()
            if result is None:
                raise AssertionError('no result is current')
            for listed, candidate in results.getAllResults():
                if candidate is result:
                    return listed, result
            return getattr(result, 'name', ''), result
        matches = [(listed, result) for listed, result in results.getAllResults()
                   if listed == name]
        if len(matches) != 1:
            raise AssertionError(
                f'{len(matches)} results are listed as {name!r}; the list has '
                f'{[listed for listed, _result in results.getAllResults()]}')
        return matches[0]

    def _panel(self, toolId):
        panel = self._view.getRuntimeAnalysisWidget(toolId)
        if panel is None:
            raise AssertionError(f'the panel of {toolId!r} is not open (openTool first)')
        return panel

    def _waitIdle(self, timeout):
        """Until no reconstruction, queue job or current-data load is running."""
        deadline = time.monotonic() + timeout
        quiet = 0
        while quiet < 3:
            busy = self._gui(self._private.busy)
            quiet = 0 if busy else quiet + 1
            if busy and time.monotonic() > deadline:
                raise AssertionError(f'ImProcess is still busy after {timeout:g} s: {busy}')
            self._rig.settle(0.1)


# -- plain descriptions -------------------------------------------------------

def _text(value):
    return None if value is None else str(value)


def _strings(values):
    return None if values is None else [str(value) for value in values]


def _floats(values):
    return None if values is None else [float(value) for value in values]


def _describe(name, result, current=False):
    data = getattr(result, 'data', None)
    shape = getattr(data, 'shape', None)
    entry = {
        'id': id(result),
        'name': str(name),
        'resultName': _text(getattr(result, 'name', None)),
        'type': type(result).__name__,
        'kind': _text(getattr(result, 'kind', None)),
        'shape': None if shape is None else [int(n) for n in shape],
        'dtype': _text(getattr(data, 'dtype', None)),
        'axes': _strings(getattr(result, 'axis_labels', None)),
        'scales': _floats(getattr(result, 'axis_scales', None)),
        'unit': _text(getattr(result, 'scale_unit', None)),
        'current': bool(current),
    }
    if entry['kind'] in ('localization', 'localizations'):
        columns = _table(result, None)
        entry['columns'] = sorted(columns)
        entry['count'] = int(len(next(iter(columns.values())))) if columns else 0
    return entry


def _table(result, columns):
    """Columns of a localization/table result as numpy arrays."""
    locs = getattr(result, 'localizations', None)
    if locs is None:
        locs = getattr(result, 'locs', None)
    if locs is not None and getattr(locs, 'dtype', None) is not None and locs.dtype.names:
        names = columns or locs.dtype.names
        return {name: np.array(locs[name]) for name in names}
    records = result.table_records()
    names = columns or (list(records[0]) if records else [])
    return {name: np.array([record[name] for record in records]) for name in names}


# -- setting a parameter widget the way a user does ---------------------------

def _setValues(widget, values):
    from qtpy import QtWidgets

    values = dict(values)
    setter = getattr(widget, 'set_values', None)
    rows = {}
    for layout in widget.findChildren(QtWidgets.QFormLayout):
        for row in range(layout.rowCount()):
            label = layout.itemAt(row, QtWidgets.QFormLayout.LabelRole)
            field = layout.itemAt(row, QtWidgets.QFormLayout.FieldRole)
            if label is None or field is None or label.widget() is None:
                continue
            text = getattr(label.widget(), 'text', lambda: '')()
            rows[text.replace('&', '').strip().rstrip(':').strip()] = field.widget()
    own = {}
    for key, value in values.items():
        editor = rows.get(key)
        if editor is None:
            own[key] = value
        else:
            _setEditor(key, editor, value)
    if own:
        if not callable(setter):
            raise KeyError(
                f'{sorted(own)}: no such form row in {type(widget).__name__} (rows: '
                f'{sorted(rows)}) and the widget has no set_values()')
        setter(own)


def _setEditor(key, editor, value):
    from qtpy import QtWidgets

    if isinstance(editor, QtWidgets.QComboBox):
        index = editor.findText(str(value))
        if index < 0:
            index = editor.findData(value)
        if index < 0:
            raise ValueError(f'{key}: {value!r} is not one of '
                             f'{[editor.itemText(i) for i in range(editor.count())]}')
        editor.setCurrentIndex(index)
    elif isinstance(editor, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
        if not editor.minimum() <= value <= editor.maximum():
            raise ValueError(f'{key}: {value!r} is outside {editor.minimum()}..{editor.maximum()}')
        editor.setValue(value)
    elif isinstance(editor, QtWidgets.QAbstractButton) and editor.isCheckable():
        editor.setChecked(bool(value))
    elif isinstance(editor, QtWidgets.QLineEdit):
        editor.setText(str(value))
    else:
        raise TypeError(f'{key}: cannot set a {type(editor).__name__}')


# =============================================================================
# PRIVATE ACCESS -- everything below reaches into ImProcess through attributes
# that are not public. Each method is one thing a script API of ImProcess
# (``@APIExport``) has to offer before this driver can stop doing so.
# =============================================================================

class _Private:
    def __init__(self, mainController, view):
        self._main = mainController
        self._view = view
        #: ``ImProcessMainController.mainViewController`` is a public attribute;
        #: what hangs below it is what the methods here read.
        self._mainView = mainController.mainViewController

    # 1. The reconstructor picker has no accessor: ``view._activeReconstructorCombo``.
    def picker(self):
        return self._view._activeReconstructorCombo

    # 2. The active reconstructor is ``mainViewController._activeReconstructor``.
    def activeReconstructor(self):
        return self._mainView._activeReconstructor

    # 3. The reconstructor's parameter widget is ``view.parTree`` (public name,
    #    but replaced per reconstructor and with no declared setter).
    def parameterWidget(self):
        return self._view.parTree

    # 4. Current data is ``mainViewController._currentDataObj``.
    def currentDataObj(self):
        return self._mainView._currentDataObj

    # 5. The Loaded catalog is ``fileIOController._loadedDataObjs``.
    def loadedDataObjs(self):
        return list(self._mainView.fileIOController._loadedDataObjs)

    # 6. Opening and saving take their path from a file dialog only
    #    (``guitools.askForFilePath``): there is no "open this path" entry
    #    that is not private (``FileIOController._loadFromPath``). The driver
    #    answers the dialog instead of calling the private loader, so the
    #    whole slot of the menu action runs.
    def fileDialogAnswer(self, answer):
        return _FileDialogAnswer(answer)

    # 7. The "Reconstruct current" button is ``view._btnFrame.reconCurrBtn``.
    def reconstructButton(self):
        return self._view._btnFrame.reconCurrBtn

    # 8. The results list's controller is ``mainViewController.reconstructionController``
    #    (public attribute; its getAllResults/getActiveResult/selectResult/
    #    removeResult/getNapariViewer are public methods).
    def resultList(self):
        return self._mainView.reconstructionController

    # 8b. The SMLM render panel is ``view.smlmRenderWidget`` (public name); its
    #     status line and mode combo are ``_status`` / ``_mode``.
    def renderPanel(self):
        widget = getattr(self._view, 'smlmRenderWidget', None)
        if widget is None:
            return None
        # The render controls have their own state; *Open in napari-storm*
        # stays live beside them, so the panel itself is always enabled.
        controls = getattr(widget, 'controlsEnabled', widget.isEnabled)
        return {'enabled': bool(controls()), 'status': widget._status.text(),
                'mode': widget._mode.currentText()}

    # 9. "Is anything still running" has no single answer: a worker
    #    reconstruction (public ``isReconstructionRunning``), the shared
    #    processing queue (``_shared_processing_queue_busy``), the current
    #    data's lazy load (``currentDataReadyForProcessing``) and the SMLM
    #    auto-localization thread (``_localizationThread``) are four places.
    def busy(self):
        manager = self._mainView.reconstructorManager
        reasons = []
        if manager.isReconstructionRunning():
            reasons.append('reconstruction')
        if manager._shared_processing_queue_busy():
            reasons.append('queue')
        if getattr(manager, '_localizationThread', None) is not None:
            reasons.append('localization')
        if (self._mainView._currentDataObj is not None
                and not self._mainView.dataFrameController.currentDataReadyForProcessing()):
            reasons.append('current data loading')
        return reasons

    # 10. The job status line is in the button frame; the status bar is the
    #     main window's.
    def statusTexts(self):
        texts = {}
        frame = self._view._btnFrame
        for name in ('statusLabel', 'progressLabel', '_statusLabel'):
            label = getattr(frame, name, None)
            if label is not None and hasattr(label, 'text'):
                texts[name] = label.text()
        bar = getattr(self._view, 'statusBar', None)
        if callable(bar):
            try:
                texts['statusBar'] = bar().currentMessage()
            except Exception:
                pass
        return texts

    # 11. Memory recordings: ``ImProcessMainController`` keeps the module
    #     channel name-mangled.
    def memoryRecordings(self):
        return self._main._ImProcessMainController__moduleCommChannel.memoryRecordings

    # 11b. The policy combo is ``view.multiDataFrame.memoryPolicyCombo``; its
    #      changed signal is what the dock's controller listens to.
    def setMemoryRecordingPolicy(self, policy):
        combo = self._view.multiDataFrame.memoryPolicyCombo
        index = combo.findData(policy)
        if index < 0:
            raise ValueError(f'no such in-memory policy {policy!r}')
        combo.setCurrentIndex(index)

    # 11c. The Directory watcher dock: ``view.directoryWatcherFrame`` (public
    #      name) has the folder as plain ``path`` + ``folderEdit`` and the
    #      ``liveCheck`` box; the folder dialog is the only public way to set it.
    def watchFolder(self, folder):
        frame = self._view.directoryWatcherFrame
        frame.path = folder
        frame.folderEdit.setText(folder)
        frame.liveCheck.setChecked(True)

    def stopWatching(self):
        self._view.directoryWatcherFrame.liveCheck.setChecked(False)

    def isWatching(self):
        return bool(self._view.directoryWatcherFrame.liveCheck.isChecked())

    # 12. Workflows: ``workflowController`` is public, "is a run going" is
    #     ``_thread``.
    def workflowController(self):
        controller = self._main.workflowController
        if controller is None:
            raise AssertionError('the workflow controller did not come up (see the log)')
        return controller

    def workflowRunning(self):
        return getattr(self._main.workflowController, '_thread', None) is not None


def _filterFor(path, nameFilter):
    """The entry of a Qt name filter (``'A (*.x);;B (*.y *.z)'``) whose
    patterns match ``path``'s name, or None."""
    import fnmatch
    import re

    if not path or not nameFilter or isinstance(path, (list, tuple)):
        return None
    name = os.path.basename(str(path)).lower()
    for entry in str(nameFilter).split(';;'):
        patterns = re.findall(r'\(([^)]*)\)', entry)
        globs = patterns[-1].split() if patterns else entry.split()
        if any(fnmatch.fnmatch(name, glob.lower()) for glob in globs):
            return entry.strip()
    return None


class _FileDialogAnswer:
    """While active, the application's file dialog answers with a given path.

    ``askForFilePath``/``askForFolderPath`` open a native ``QFileDialog``
    nobody can answer in a rig run. This replaces the two functions for the
    time of one call on the GUI thread and puts them back.
    """

    def __init__(self, answer):
        self._answer = answer
        self.asked = []

    def __enter__(self):
        from imswitch.imcommon.view import guitools

        self._guitools = guitools
        self._file, self._folder = guitools.askForFilePath, guitools.askForFolderPath

        def askForFilePath(widget, caption=None, defaultFolder=None, nameFilter=None,
                           isSaving=False, multiFiles=False, initialFilter=None,
                           returnSelectedFilter=False):
            # Same signature as guitools.askForFilePath. With returnSelectedFilter
            # the dialog also tells which filter was selected: the first one whose
            # patterns match the answer's name, as a user picks the entry of the
            # format they type. None when no pattern matches (``.hdf5`` against
            # ``HDF5 (*.h5)``), so the caller goes by the suffix of the name.
            self.asked.append(caption)
            answer = self._answer
            if multiFiles:
                path = list(answer) if isinstance(answer, (list, tuple)) else [answer]
            else:
                path = answer[0] if isinstance(answer, (list, tuple)) else answer
            if not returnSelectedFilter:
                return path
            return path, _filterFor(path, nameFilter)

        def askForFolderPath(widget, caption=None, defaultFolder=None):
            self.asked.append(caption)
            answer = self._answer
            return answer[0] if isinstance(answer, (list, tuple)) else answer

        guitools.askForFilePath, guitools.askForFolderPath = askForFilePath, askForFolderPath
        return self

    def __exit__(self, *exc):
        self._guitools.askForFilePath, self._guitools.askForFolderPath = self._file, self._folder
        if not self.asked and exc[0] is None:
            raise AssertionError('the action did not ask for a path')
        return False
