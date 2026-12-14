"""Public ImSwitch adapter for SLMCore sessions and their change notifications.

This bridge does not own SLM sessions, patch their runtime directly, or decide
which observation plane should be active. Setup Modes and future alignment tools
can subscribe to changes and issue explicitly authorized SLMCore operations.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from typing import Any, Mapping

from qtpy import QtCore

from slmcore import SLMSectionAddress
from slmcore.qt import SLMControlMode


FOCAL_LENGTH_PATH = ("patterns", "lens_phase", "params", "focal_mm")
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class SlmStateChange:
    """A lightweight notification, not a snapshot or a command to reapply.

    ``slm_key=None`` represents a group-wide change. Consumers that need
    values should read them from the bridge after receiving the notification.
    """

    kind: str
    slm_key: str | None = None
    section_key: str | None = None
    reason: str | None = None
    changed_paths: tuple[tuple[str, ...], ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class SlmSectionControls:
    """Current setup-mode controls for one section, without live values.

    This snapshot is intentionally re-evaluated from cheap SLMCore capability
    lookups so policy and topology edits are observed even without an event.
    """

    address: SLMSectionAddress
    focal_writable: bool


class SLMHostBridge(QtCore.QObject):
    """One subscription point for all ImSwitch SLMCore sessions.

    Runs on the SLM Qt owner thread, as required by SLMCore's host API.
    Only SLMCore itself decides which parameters the user has authorized.
    """

    sigStateChanged = QtCore.Signal(object)

    def __init__(self, session_group, *, parent=None) -> None:
        super().__init__(parent)
        self._group = session_group
        self._session_connections: dict[str, list[tuple[Any, Any]]] = {}
        self._closed = False
        self._group.sigSessionAdded.connect(self._on_session_added)
        self._group.sigSessionRemoved.connect(self._on_session_removed)
        self._group.sigControlModeChanged.connect(self._on_control_mode_changed)
        self._group.sigMeasurementObservationPlaneChanged.connect(self._on_measurement_plane_changed)
        self._group.sigObservationPlaneCatalogChanged.connect(self._on_observation_catalog_changed)
        for key, session in self._group.session_items():
            self._on_session_added(key, session)

    def _emit(self, kind: str, slm_key: str | None = None,
              section_key: str | None = None, *, reason: str | None = None,
              changed_paths=(), error: str | None = None) -> None:
        if self._closed:
            return
        self.sigStateChanged.emit(SlmStateChange(
            kind=kind, slm_key=slm_key, section_key=section_key,
            reason=reason, changed_paths=tuple(tuple(p) for p in changed_paths),
            error=error,
        ))

    def _on_session_added(self, slm_key: str, session) -> None:
        slm_key = str(slm_key)
        if self._closed:
            return
        self._unbind_session(slm_key)
        connections = []

        def bind(signal_name: str, callback) -> None:
            signal = getattr(session, signal_name, None)
            if signal is not None:
                signal.connect(callback)
                connections.append((signal, callback))

        bind("sigHostParametersChanged", lambda section, event, key=slm_key:
             self._on_host_parameters_changed(key, section, event))
        bind("sigSectionSynchronized", lambda section, key=slm_key:
             self._emit("section", key, str(section)))
        bind("sigHostParameterOperationFailed", lambda section, error, key=slm_key:
             self._emit("parameter_error", key, str(section), error=str(error)))
        bind("sigUploadFailed", lambda error, key=slm_key:
             self._emit("upload_failed", key, error=str(error)))
        bind("sigFrameChanged", lambda _frame, key=slm_key:
             self._emit("frame", key))
        bind("sigConfigurationLoaded", lambda outcome, key=slm_key:
             self._emit("configuration", key, reason="committed",
                        error=("Partial configuration load" if
                               getattr(outcome, "failed_section_snapshots", None) else None)))
        self._session_connections[slm_key] = connections
        self._emit("session_added", slm_key)

    def _on_host_parameters_changed(self, slm_key, section_key, event) -> None:
        reason = getattr(event, "reason", None)
        self._emit(
            "configuration" if reason in ("config_loaded", "config_saved") else "parameters",
            slm_key, str(section_key),
            reason=reason,
            changed_paths=getattr(event, "changed_paths", ()) or (),
        )

    def _on_control_mode_changed(self, mode) -> None:
        self._emit("control_mode", reason=str(getattr(mode, "value", mode)))

    def _on_measurement_plane_changed(self, plane) -> None:
        self._emit("measurement_plane", reason=plane)

    def _on_observation_catalog_changed(self) -> None:
        self._emit("observation_plane_catalog")

    def _unbind_session(self, slm_key: str) -> None:
        for signal, callback in self._session_connections.pop(str(slm_key), ()):
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass

    def _on_session_removed(self, slm_key: str) -> None:
        self._unbind_session(slm_key)
        self._emit("session_removed", str(slm_key))

    def dispose(self) -> None:
        """Disconnect before SLMQtSession objects are disposed/replaced."""
        if self._closed:
            return
        self._closed = True
        for signal, callback in (
            (self._group.sigSessionAdded, self._on_session_added),
            (self._group.sigSessionRemoved, self._on_session_removed),
            (self._group.sigControlModeChanged, self._on_control_mode_changed),
            (self._group.sigMeasurementObservationPlaneChanged, self._on_measurement_plane_changed),
            (self._group.sigObservationPlaneCatalogChanged, self._on_observation_catalog_changed),
        ):
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass
        for key in tuple(self._session_connections):
            self._unbind_session(key)

    def section_addresses(self) -> tuple[SLMSectionAddress, ...]:
        return self._group.section_addresses()

    def _resolve(self, address: SLMSectionAddress):
        return self._group.resolve(address)

    def authorized_parameters(self, address: SLMSectionAddress, *,
                              include_unavailable: bool = False):
        """Return the SLMCore catalog, including effective user permissions."""
        return self._resolve(address).host_parameters.catalog(
            address.section_key, include_unavailable=include_unavailable,
        )

    def get_parameter(self, address: SLMSectionAddress, path):
        return self._resolve(address).host_parameters.get(address.section_key, tuple(path))

    def get_config_parameter(self, address: SLMSectionAddress, path):
        return self._resolve(address).host_parameters.get_config(address.section_key, tuple(path))

    def apply_parameters(self, address: SLMSectionAddress, changes: Mapping,
                         *, source: str = "ImSwitch", allow_unsaved_changes: bool = False):
        return self._resolve(address).host_parameters.apply(
            address.section_key, changes, source=source,
            allow_unsaved_changes=allow_unsaved_changes,
        )

    def restore_config_parameters(self, address: SLMSectionAddress, paths):
        return self._resolve(address).host_parameters.restore_config(
            address.section_key, paths,
        )

    def overrides(self, address: SLMSectionAddress):
        return self._resolve(address).host_parameters.overrides(address.section_key)

    def focal_is_available(self, address: SLMSectionAddress, *, writable: bool = False) -> bool:
        """Query only focal capability; never build a full parameter catalog.

        The capability includes the *current* section presence and workspace
        authorization. Editor-mode writability is intentionally distinct from
        whether the group is currently in Fast Config, since the item must
        remain discoverable when the control mode changes.
        """
        capability = self._resolve(address).host_parameters.capability(
            address.section_key, FOCAL_LENGTH_PATH,
        )
        if capability is None:
            return False
        return bool(capability.writable_in_editor if writable
                    else capability.permitted_read)

    def setup_mode_interfaces(self) -> tuple[SlmSectionControls, ...]:
        """Cheap current control descriptors; no live focal readbacks.

        Recheck capabilities when requested rather than caching user permissions
        without a public invalidation signal. No hardware I/O is performed.
        """
        result = []
        for address in self.section_addresses():
            try:
                focal_writable = self.focal_is_available(address, writable=True)
            except Exception:
                _LOG.debug("SLM focal capability unavailable for %s/%s",
                           address.slm_key, address.section_key, exc_info=True)
                focal_writable = False
            result.append(SlmSectionControls(
                address=address,
                focal_writable=focal_writable,
            ))
        return tuple(result)

    def has_upload_errors(self) -> bool:
        """Check the public upload result after frame publication has finished."""
        return any(session.last_upload_error is not None
                   for _, session in self._group.session_items())

    def measurement_planes(self) -> tuple[str, ...]:
        return tuple(self._group.list_measurement_observation_planes())

    def get_measurement_plane(self) -> str | None:
        return self._group.get_measurement_observation_plane()

    def set_measurement_plane(self, plane: str) -> None:
        if plane not in self.measurement_planes():
            raise ValueError(f"Unknown SLM measurement plane {plane!r}")
        self._group.select_measurement_observation_plane(plane)
        if self.get_measurement_plane() != plane:
            raise RuntimeError(f"SLM measurement plane did not become {plane!r}")

    def get_focal_length(self, address: SLMSectionAddress) -> float:
        return float(self.get_parameter(address, FOCAL_LENGTH_PATH))

    def get_config_focal_length(self, address: SLMSectionAddress) -> float:
        return float(self.get_config_parameter(address, FOCAL_LENGTH_PATH))

    def set_focal_length(self, address: SLMSectionAddress, focal_mm: float,
                         *, source: str = "ImSwitch Setup Modes"):
        if isinstance(focal_mm, bool):
            raise TypeError("Focal length must be a finite number in mm")
        value = float(focal_mm)
        if not math.isfinite(value):
            raise ValueError("Focal length must be finite")
        result = self.apply_parameters(address, {FOCAL_LENGTH_PATH: value}, source=source)
        self._verify_focal(address, value)
        return result

    def restore_config_focal_length(self, address: SLMSectionAddress):
        value = self.get_config_focal_length(address)
        result = self.restore_config_parameters(address, [FOCAL_LENGTH_PATH])
        self._verify_focal(address, value)
        return result

    def _verify_focal(self, address: SLMSectionAddress, expected: float) -> None:
        actual = self.get_focal_length(address)
        if not math.isclose(actual, expected, rel_tol=0, abs_tol=1e-9):
            raise RuntimeError(
                f"SLM {address.slm_key}/{address.section_key}: "
                f"effective focal length {actual} mm differs from requested {expected} mm"
            )
        # This checks SLMCore's committed parameter state, not hardware upload.

    @property
    def control_mode(self) -> SLMControlMode:
        return self._group.control_mode

    def set_control_mode(self, mode) -> None:
        requested = SLMControlMode.normalize(mode)
        if not self._group.set_control_mode(requested) or self._group.control_mode is not requested:
            raise RuntimeError(f"Could not switch SLMCore group to {requested.value} mode")
