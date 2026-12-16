"""Decisions behind the Detector placement window and the Transforms menu.

The window (``view/widgets/PlacementWidget.py``) only displays what this
controller hands it and reports Save and Reload; what each row says, what is
written and the live overlay are here, drivable without the window
(``_test/unit/test_placement_controller.py``). The placements themselves are
the :class:`~imswitch.imcontrol.controller.placement_service.PlacementService`
on ``commChannel.placement`` (``None`` when it failed to start: the window
then says so and the API raises).

* Save writes the setup's placement file through ``service.setConfig``;
  Reload reads it and the calibration records again.
* The overlay (``placement_overlay.PlacementOverlay``) is built on first use,
  from the Image panel's widget, and toggled by the Transforms menu or the
  API; its notes (why a detector is not drawn) go to the status label.
"""
from __future__ import annotations

from typing import Any, Dict, List

from imswitch.imcommon.algorithms.transforms.placement import (
    STATUS_REFERENCE,
    STATUS_UNCALIBRATED,
    PlacementError,
)
from imswitch.imcommon.framework import Signal
from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import transform_store
from imswitch.imcontrol.model.placement_store import PlacementConfig

from ..basecontrollers import ImConWidgetController

_NO_SERVICE = 'Detector placement is not available in this session (it failed to start; see the log).'


class PlacementController(ImConWidgetController):
    """Feeds the Detector placement window and owns the live overlay."""

    #: The overlay was turned on or off (the menu check follows).
    sigOverlayChanged = Signal(bool)

    def __init__(self, *args, imageWidget=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self)
        self._imageWidget = imageWidget
        self._overlay = None
        self._overlayMessage = ''
        self._rows: List[Dict[str, Any]] = []
        service = self._service()
        if service is not None:
            service.sigPlacementsChanged.connect(self._placementsChanged)
        if self._widget is not None:
            self._widget.sigSaveRequested.connect(self.save)
            self._widget.sigReloadRequested.connect(self.reload)
            self._widget.sigRefreshRequested.connect(self.refresh)

    # -- facts -------------------------------------------------------------------

    def _service(self):
        return getattr(self._commChannel, 'placement', None)

    def _status(self, text, error=False):
        if self._widget is not None:
            self._widget.setStatus(text, error=error)

    def _requireService(self):
        service = self._service()
        if service is None:
            raise RuntimeError(_NO_SERVICE)
        return service

    def _knownDetector(self, service, name):
        if name not in service.detectorNames():
            raise ValueError(f'No detector {name!r}; this setup has {", ".join(service.detectorNames()) or "none"}')

    # -- rows --------------------------------------------------------------------

    def rows(self) -> List[Dict[str, Any]]:
        """One dict per detector, as the window shows it."""
        service = self._service()
        if service is None:
            return []
        config = service.config
        rows = []
        for name in service.detectorNames():
            placement = service.placement(name)
            isReference = name == config.reference
            row = {'detector': name, 'calibration': config.calibrations.get(name, ''),
                   'locked': isReference, 'status': '', 'conversion': '', 'notes': ''}
            if placement is None:
                row['status'] = STATUS_REFERENCE if isReference else 'not placed'
                row['notes'] = service.problem(name)
            else:
                data = placement.to_dict()
                row['status'] = STATUS_REFERENCE if isReference else data['status']
                if data['status'] == STATUS_UNCALIBRATED:
                    row['status'] = 'uncalibrated: placed by pixel size only'
                row['conversion'] = '' if isReference else data['conversion']
                row['notes'] = '; '.join(data['notes'])
            rows.append(row)
        return rows

    def refresh(self) -> None:
        """Fill the whole window from the service and the saved records."""
        if self._widget is None:
            return
        service = self._service()
        if service is None:
            self._widget.setDetectors([])
            self._widget.setRows([])
            self._widget.setEditable(False)
            self._status(_NO_SERVICE, error=True)
            return
        records = [r['id'] for r in transform_store.list_records() if 'error' not in r]
        config = service.config
        self._widget.setEditable(True)
        self._widget.setDetectors(service.detectorNames(), config.reference)
        self._widget.setScannerAxes(config.scanner_axes)
        self._widget.setCalibrationIds(records)
        self._rows = self.rows()
        self._widget.setRows(self._rows)
        self._showStatus()

    def _placementsChanged(self) -> None:
        if self._widget is None:
            return
        if self.overlayEnabled:
            # This slot was connected before the overlay's own; its notes must
            # be the current ones when the label shows them (update is idempotent).
            self._overlay.update()
        self._rows = self.rows()
        self._widget.updateRows(self._rows)
        self._showStatus()

    def _showStatus(self, prefix: str = '') -> None:
        service = self._service()
        if service is not None and service.configError:
            self._status(f'The placement file was not read: {service.configError}', error=True)
            return
        parts = [prefix] if prefix else []
        if self._overlay is not None and self._overlay.enabled:
            parts.append('Overlay on.')
            parts.extend(self._overlay.notes())
        elif self._overlayMessage:
            parts.append(self._overlayMessage)
        self._status(' '.join(parts))

    # -- window actions ------------------------------------------------------------

    def save(self, values) -> None:
        service = self._service()
        if service is None:
            self._status(_NO_SERVICE, error=True)
            return
        axes = tuple(a for a in (str(v).strip() for v in values.get('scannerAxes') or ()) if a)
        if len(axes) == 1:
            self._status('Not saved: name both scanner axes, or leave both empty for automatic.', error=True)
            return
        reference = str(values.get('reference') or '')
        calibrations = {str(d): str(c) for d, c in (values.get('calibrations') or {}).items()
                        if c and str(d) != reference}
        try:
            service.setConfig(PlacementConfig(reference=reference, scanner_axes=axes,
                                              calibrations=calibrations))
        except Exception as e:  # noqa: BLE001 - disk errors are reported, not raised into Qt
            self.__logger.warning(f'Detector placement not saved: {e}')
            self._status(f'Not saved: {e}', error=True)
            return
        self.refresh()
        self._showStatus('Saved.')

    def reload(self) -> None:
        service = self._service()
        if service is None:
            self._status(_NO_SERVICE, error=True)
            return
        service.reload()
        self.refresh()

    # -- overlay -------------------------------------------------------------------

    @property
    def overlayEnabled(self) -> bool:
        return self._overlay is not None and self._overlay.enabled

    def setOverlay(self, enabled: bool) -> List[str]:
        """Turn the overlay on or off; returns why detectors are not drawn."""
        enabled = bool(enabled)
        service = self._service()
        self._overlayMessage = ''
        if enabled and self._overlay is None:
            if service is None:
                self._overlayMessage = _NO_SERVICE
            elif self._imageWidget is None:
                self._overlayMessage = 'This setup has no Image panel to overlay detectors on.'
            else:
                from imswitch.imcontrol.controller.placement_overlay import PlacementOverlay
                self._overlay = PlacementOverlay(service, self._imageWidget, self.__logger)
            if self._overlay is None:
                self._showStatus()
                self.sigOverlayChanged.emit(False)
                return [self._overlayMessage]
        if self._overlay is not None:
            self._overlay.setEnabled(enabled)
        self._showStatus()
        self.sigOverlayChanged.emit(self.overlayEnabled)
        return self._overlay.notes() if self.overlayEnabled else []

    # -- scripting API -------------------------------------------------------------

    @APIExport()
    def getDetectorPlacement(self, detectorName: str) -> dict:
        """ Where ``detectorName``'s pixels are in the sample for the frame it
        shows now: ``status`` (``reference``, ``calibrated``, ``uncalibrated``
        or ``unplaced``), ``calibration`` id, ``conversion`` (``exact`` or
        ``assumed``), ``notes``, ``units`` (``um``) and ``pixel_to_sample``,
        the 3x3 affine on ``(row, col, 1)`` of the raw pixels as delivered
        (``None`` when unplaced), plus ``problem``: why it is not placed
        (empty when placed). """
        service = self._requireService()
        self._knownDetector(service, detectorName)
        placement = service.placement(detectorName)
        if placement is None:
            return {'detector': detectorName, 'status': 'unplaced', 'calibration': '', 'conversion': '',
                    'notes': [], 'displayed': False, 'units': 'um', 'pixel_to_sample': None,
                    'problem': service.problem(detectorName)}
        data = placement.to_dict()
        data['problem'] = ''
        return data

    @APIExport()
    def mapDetectorPoints(self, points: list, fromDetector: str, toDetector: str = '') -> list:
        """ Map ``points``, ``(row, col)`` raw pixels of ``fromDetector`` (as
        delivered, before any display transform), to the raw ``(row, col)``
        pixels of ``toDetector``, or to sample micrometres ``(y, x)`` when
        ``toDetector`` is empty. Raises ValueError, with the reason, when
        either detector is not placed. """
        service = self._requireService()
        self._knownDetector(service, fromDetector)
        if toDetector:
            self._knownDetector(service, toDetector)
        try:
            mapped = service.mapPoints(points, fromDetector, toDetector or None)
        except PlacementError as e:
            raise ValueError(str(e)) from e
        return mapped.tolist()

    @APIExport(runOnUIThread=True)
    def setDetectorOverlay(self, enabled: bool) -> list:
        """ Draw every placed detector's live image over the reference
        detector's (``enabled=True``) or stop doing so. Returns one line per
        detector that is not drawn, saying why. """
        self._requireService()
        return self.setOverlay(enabled)
