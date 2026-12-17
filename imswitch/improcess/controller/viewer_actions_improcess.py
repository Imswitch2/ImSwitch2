"""Right-click actions of the ImProcess viewer.

A right-click, right-drag (rectangle) or Shift-right-drag (line) on the
embedded napari viewer offers the actions registered here (the framework is
``imcommon/model/viewer_actions.py`` and ``imcommon/view/guitools/viewer_gestures.py``):

* **Process** -- *Process with*: the processors that accept the current result,
  most recently used first. Choosing one opens its panel (nothing runs).
* **Regions** -- *Add ROI from rectangle / line* in the ROI manager.
* **Measure** -- *Line profile along this line* in the Profile panel.
* **Regions** -- *Crop to this rectangle*, *Duplicate this rectangle*.
* **View** -- *Reset view*.

Positions arrive in napari *world* coordinates; ROIs, crops and the like are
made in the data pixels of the layer under the pointer (``context.toData``),
so a scaled layer (a reconstruction in nm per pixel) gets the right pixels.
"""

from __future__ import annotations

import json
import os
from typing import Any, List, Optional

import numpy as np

from imswitch.imcommon.model import dirtools, initLogger
from imswitch.imcommon.model.viewer_actions import (
    LINE, POINT, RECT, GestureContext, ViewerAction, ViewerActionRegistry,
)

RECENT_FILENAME = 'improcess_recent_processors.json'
RECENT_KEEP = 5
OWNER_TAG = 'improcess'

ACTION_PROCESS = 'improcess.process-with'
ACTION_ROI_RECT = 'improcess.roi-from-rectangle'
ACTION_ROI_LINE = 'improcess.roi-from-line'
ACTION_PROFILE = 'improcess.line-profile'
ACTION_CROP = 'improcess.crop-rectangle'
ACTION_DUPLICATE = 'improcess.duplicate-rectangle'
ACTION_RESET_VIEW = 'improcess.reset-view'


def recentPath() -> str:
    return os.path.join(dirtools.UserFileDirs.Root, RECENT_FILENAME)


class RecentProcessors:
    """The last few processor ids the user picked here, newest first."""

    def __init__(self, path: Optional[str] = None, keep: int = RECENT_KEEP):
        self._path = path
        self._keep = keep

    def path(self) -> str:
        return self._path or recentPath()

    def load(self) -> List[str]:
        try:
            with open(self.path(), 'r', encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        ids = data.get('recent') if isinstance(data, dict) else None
        return [str(v) for v in ids if isinstance(v, str)][:self._keep] if isinstance(ids, list) else []

    def use(self, processorId: str) -> None:
        ids = [processorId] + [v for v in self.load() if v != processorId]
        path = self.path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump({'recent': ids[:self._keep]}, handle, indent=2)
            os.replace(tmp, path)
        except OSError:
            initLogger('viewer_actions_improcess').warning(
                f'Could not save {path}', exc_info=True)


def orderProcessors(entries, recent):
    """``entries``: ``[(id, label, ...)]``. Recent ids first (newest first),
    then the rest alphabetically by label."""
    rank = {pid: i for i, pid in enumerate(recent)}
    return sorted(entries, key=lambda e: (0, rank[e[0]], '') if e[0] in rank
                  else (1, 0, str(e[1]).lower()))


class ImProcessViewerActions:
    """Registers the ImProcess actions on a registry and owns the handler.

    ``view`` is the ImProcess main view, ``reconstructionController`` the
    object with ``getActiveResult()``, ``toolbarController`` the
    :class:`ImageToolbarController` (crop/duplicate). ``attachHandler=False``
    leaves the napari gestures off (tests call the actions directly).
    """

    def __init__(self, view, reconstructionController, toolbarController=None,
                 registry: Optional[ViewerActionRegistry] = None,
                 recent: Optional[RecentProcessors] = None, attachHandler: bool = True):
        self._view = view
        self._recon = reconstructionController
        self._toolbar = toolbarController
        self._recent = recent or RecentProcessors()
        self._logger = initLogger(self, tryInheritParent=False)
        self._processors = {}
        self.registry = registry or ViewerActionRegistry()
        self.handler = None
        self._register()
        if attachHandler:
            self._attach()

    # -- wiring -----------------------------------------------------------
    def _viewer(self):
        return self._view.reconstructionWidget.napariViewer

    def _attach(self):
        from imswitch.imcommon.view.guitools.viewer_gestures import ViewerGestureHandler

        self.handler = ViewerGestureHandler(
            self._viewer(), self.registry, contextExtra=lambda: {'module': 'improcess'})
        from types import SimpleNamespace
        from imswitch.imcommon.model.viewer_actions import UserActionLoader
        # ImProcess has no scripting API yet: user entries for it get an empty ``api``.
        self._userActions = UserActionLoader(self.registry, 'improcess', lambda: SimpleNamespace())

    def detach(self):
        """Stop listening to the viewer and drop the actions (window close)."""
        if self.handler is not None:
            self.handler.detach()
            self.handler = None
        if getattr(self, '_userActions', None) is not None:
            self._userActions.close()
            self._userActions = None
        self.registry.unregisterOwner(self)

    def _register(self):
        add = lambda **kw: self.registry.register(ViewerAction(owner=self, **kw))  # noqa: E731
        add(actionId=ACTION_PROCESS, label='Process with', gestures=(POINT, RECT), group='Process',
            run=lambda c: None, enabled=self._processEnabled, children=self._processChildren,
            tooltip='Processors that accept the current result; picking one opens its panel.')
        add(actionId=ACTION_ROI_RECT, label='Add ROI from rectangle', gestures=(RECT,),
            group='Regions', run=self._addRectangleRoi, enabled=self._needsImage)
        add(actionId=ACTION_ROI_LINE, label='Add line ROI', gestures=(LINE,),
            group='Regions', run=self._addLineRoi, enabled=self._needsImage)
        add(actionId=ACTION_PROFILE, label='Line profile along this line', gestures=(LINE,),
            group='Measure', run=self._lineProfile, enabled=self._needsImage)
        add(actionId=ACTION_CROP, label='Crop to this rectangle', gestures=(RECT,),
            group='Regions', run=lambda c: self._crop(c, copy=False), enabled=self._cropEnabled)
        add(actionId=ACTION_DUPLICATE, label='Duplicate this rectangle', gestures=(RECT,),
            group='Regions', run=lambda c: self._crop(c, copy=True), enabled=self._cropEnabled,
            tooltip='A new result with a copy of the pixels inside the rectangle.')
        add(actionId=ACTION_RESET_VIEW, label='Reset view', gestures=(POINT,), group='View',
            run=lambda c: self._viewer().reset_view())

    # -- availability -------------------------------------------------------
    def _activeResult(self):
        try:
            return self._recon.getActiveResult()
        except Exception:
            return None

    def _needsImage(self, context: GestureContext):
        if context.layer is None:
            return False, 'No image under the pointer.'
        return True

    def _cropEnabled(self, context: GestureContext):
        ok = self._needsImage(context)
        if ok is not True:
            return ok
        if self._toolbar is None:
            return False, 'Not available here.'
        return True

    # -- Process with -------------------------------------------------------
    def _processor(self, processorId):
        """A processor instance to ask ``accepts`` of (the registered one, else
        a throwaway; classes are cheap to build)."""
        from imswitch.improcess.reconstructors.registry import get_registry

        found = get_registry().get_processor(processorId, raise_on_missing=False)
        if found is not None:
            return found
        if processorId not in self._processors:
            from imswitch.improcess.processors import _all_processor_classes

            try:
                self._processors[processorId] = _all_processor_classes()[processorId]()
            except Exception:
                self._processors[processorId] = None
        return self._processors[processorId]

    def proposedProcessors(self, result=None):
        """``[(id, name, summary)]`` of the processors that accept ``result``
        and have a panel, recent ones first, then alphabetical."""
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs
        from imswitch.improcess.processors import available_processor_ids, processor_summary

        result = self._activeResult() if result is None else result
        if result is None:
            return []
        specs = runtime_analysis_tool_specs()
        entries = []
        for pid in available_processor_ids():
            spec = specs.get(pid)
            if spec is None:
                continue
            processor = self._processor(pid)
            if processor is None:
                continue
            try:
                if not processor.accepts(result):
                    continue
            except Exception:
                continue
            entries.append((pid, spec.title or pid, processor_summary(pid)))
        return orderProcessors(entries, self._recent.load())

    def _processEnabled(self, context: GestureContext):
        if self._activeResult() is None:
            return False, 'No result is shown.'
        if not self.proposedProcessors():
            return False, 'No processor accepts the current result.'
        return True

    def _processChildren(self, context: GestureContext):
        return [(label, (lambda ctx, pid=pid: self.chooseProcessor(pid, ctx)), summary)
                for pid, label, summary in self.proposedProcessors()]

    def chooseProcessor(self, processorId: str, context: Optional[GestureContext] = None):
        """Open the processor's panel on the current result. A rectangle is
        added to the ROI manager and picked as the panel's region when the
        processor can be restricted to one. Nothing runs."""
        self._recent.use(processorId)
        self._view.sigLoadProcessorRequested.emit(processorId)
        widget = self._view.getRuntimeAnalysisWidget(processorId)
        if context is None or context.gesture != RECT or context.layer is None or widget is None:
            return widget
        combo = getattr(widget, 'roiCombo', None)
        if combo is None:
            return widget
        roi = self._addRectangleRoi(context)
        if roi is not None:
            index = combo.findData(roi.uid)
            if index < 0:  # the panel learns of new ROIs on its next refresh
                widget._refreshROIChoices()
                index = combo.findData(roi.uid)
            if index >= 0:
                combo.setCurrentIndex(index)
        return widget

    # -- regions and measuring ------------------------------------------------
    def _roiManager(self):
        self._view.sigLoadProcessorRequested.emit('roi-manager')
        return self._view.getRuntimeAnalysisWidget('roi-manager')

    def _pixelVertices(self, context: GestureContext, rectangle: bool):
        if rectangle:
            r0, c0, r1, c1 = context.bounds
            corners = [(r0, c0), (r0, c1), (r1, c1), (r1, c0)]
        else:
            corners = list(context.points)
        return np.array([context.toData(p) for p in corners], dtype=float)

    def _addRoi(self, context, shape, rectangle):
        panel = self._roiManager()
        if panel is None:
            raise RuntimeError('The ROI manager could not be opened.')
        roi = panel.add_roi_from_pixels(
            self._pixelVertices(context, rectangle), shape, layer=context.layer)
        if roi is None:
            raise RuntimeError('The ROI manager did not accept the shape.')
        return next((r for r in panel.rois() if r.name == roi.name), roi)

    def _addRectangleRoi(self, context: GestureContext):
        return self._addRoi(context, 'rectangle', True)

    def _addLineRoi(self, context: GestureContext):
        return self._addRoi(context, 'line', False)

    def _lineProfile(self, context: GestureContext):
        self._view.sigLoadProcessorRequested.emit('profile')
        panel = self._view.getRuntimeAnalysisWidget('profile')
        if panel is None:
            raise RuntimeError('The Profile panel could not be opened.')
        panel.drawLine(context.points[0], context.points[1])

    def _crop(self, context: GestureContext, copy: bool):
        lo = context.toData(context.bounds[:2])
        hi = context.toData(context.bounds[2:])
        r0, r1 = sorted((lo[0], hi[0]))
        c0, c1 = sorted((lo[1], hi[1]))
        done = self._toolbar.cropRegion(
            (int(np.floor(r0)), int(np.ceil(r1))),
            (int(np.floor(c0)), int(np.ceil(c1))), copy=copy)
        if not done:
            raise RuntimeError('Nothing to crop.')


__all__ = ['ImProcessViewerActions', 'RecentProcessors', 'orderProcessors']
