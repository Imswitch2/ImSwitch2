from dataclasses import dataclass
from typing import Callable

import numpy as np


@dataclass
class EtSTEDTriggeredScanResult:
    """Outcome of preparing and triggering one etSTED slow scan."""

    success: bool
    message: str = ''
    signal_dict: dict | None = None
    scan_info_dict: dict | None = None
    scan_token: object | None = None
    scan_freq: float | None = None


class EtSTEDTriggeredScanRunner:
    """Validate, prepare, and trigger etSTED slow scans."""

    scan_widget_mode = 'ScanWidget'
    recording_widget_mode = 'RecordingWidget'

    def prepare(
        self,
        position,
        scan_initiation_mode: str,
        analog_params: dict,
        digital_params: dict,
        positioners_scan: list,
        scan_manager=None,
        comm_channel=None,
        scan_workflow=None,
        positioners_manager=None,
        apply_fast_axis_shift: bool = False,
        fast_axis_shift_fn: Callable[[float], float] | None = None,
        scan_source=None,
    ) -> EtSTEDTriggeredScanResult:
        """Prepare a triggered slow scan without starting unsupported hardware paths."""
        position = self._validate_position(position)
        self.validate_scan_parameters(analog_params, digital_params, positioners_scan)
        self.set_center_scan_parameter(
            analog_params,
            positioners_scan,
            position,
            positioners_manager,
            apply_fast_axis_shift,
            fast_axis_shift_fn,
        )

        if scan_initiation_mode == self.scan_widget_mode:
            builder = getattr(scan_source, 'buildTriggeredScanSignals', None)
            if builder is None and scan_manager is None:
                return EtSTEDTriggeredScanResult(False, 'ScanWidget initiation requires a scan manager.')
            try:
                # The active scan source builds with its own designers, so the
                # triggered scan equals what its panel would play; without one
                # (bare managers), the scan manager's generic design.
                if builder is not None:
                    signal_dict, scan_info_dict = builder(analog_params, digital_params)
                else:
                    signal_dict, scan_info_dict = scan_manager.makeFullScan(
                        analog_params, digital_params, False
                    )
            except Exception as e:
                return EtSTEDTriggeredScanResult(False, f'Error when initiating ScanWidget scan: {e}')
            return EtSTEDTriggeredScanResult(
                True,
                signal_dict=signal_dict,
                scan_info_dict=scan_info_dict,
            )

        if scan_initiation_mode == self.recording_widget_mode:
            scan_workflow = self._resolve_scan_workflow(scan_workflow, comm_channel)
            if scan_workflow is None:
                return EtSTEDTriggeredScanResult(False, 'RecordingWidget initiation requires a scan workflow.')
            scan_freq = scan_workflow.request_scan_frequency()
            self.set_centers_scan_widget(analog_params, scan_workflow=scan_workflow)
            return EtSTEDTriggeredScanResult(True, scan_freq=scan_freq)

        return EtSTEDTriggeredScanResult(False, f'Unknown scan initiation mode: {scan_initiation_mode}')

    def trigger(
        self,
        scan_initiation_mode: str,
        nidaq_manager=None,
        signal_dict=None,
        scan_info_dict=None,
        comm_channel=None,
        scan_workflow=None,
        scan_coordinator=None,
        scan_owner=None,
    ) -> EtSTEDTriggeredScanResult:
        """Trigger a previously prepared slow scan.

        ScanWidget initiation always arms through the shared scan coordinator,
        so this entry point gets the same participant snapshot / SCAN lease /
        exactly-once completion as the scan-widget controllers.
        """
        if scan_initiation_mode == self.scan_widget_mode:
            if scan_coordinator is None:
                return EtSTEDTriggeredScanResult(
                    False,
                    'ScanWidget trigger requires a scan execution coordinator.',
                )
            if scan_owner is None:
                return EtSTEDTriggeredScanResult(
                    False,
                    'ScanWidget trigger requires a non-None scan owner.',
                )
            if signal_dict is None or scan_info_dict is None:
                return EtSTEDTriggeredScanResult(False, 'ScanWidget trigger requires prepared scan signals.')
            try:
                token = scan_coordinator.arm(
                    signal_dict, scan_info_dict, owner=scan_owner
                )
            except Exception as e:
                # Busy refusal, hardware startup failure and unexpected
                # coordinator errors all cross a Qt callback boundary here.
                # Return an ordinary failed trigger so the controller can pair
                # its run-level lifecycle and recover safely.
                return EtSTEDTriggeredScanResult(
                    False, f'Failed to trigger ScanWidget scan: {e}'
                )
            return EtSTEDTriggeredScanResult(True, scan_token=token)

        if scan_initiation_mode == self.recording_widget_mode:
            scan_workflow = self._resolve_scan_workflow(scan_workflow, comm_channel)
            if scan_workflow is None:
                return EtSTEDTriggeredScanResult(False, 'RecordingWidget trigger requires a scan workflow.')
            try:
                scan_workflow.start_external_recording()
            except Exception as e:
                return EtSTEDTriggeredScanResult(
                    False, f'Failed to trigger RecordingWidget scan: {e}'
                )
            return EtSTEDTriggeredScanResult(True)

        return EtSTEDTriggeredScanResult(False, f'Unknown scan initiation mode: {scan_initiation_mode}')

    def set_center_scan_parameter(
        self,
        analog_params: dict,
        positioners_scan: list,
        position: np.ndarray,
        positioners_manager=None,
        apply_fast_axis_shift: bool = False,
        fast_axis_shift_fn: Callable[[float], float] | None = None,
    ) -> None:
        """Set active scan-axis centers from event coordinates using loaded scan axis order."""
        scan_axis_indices = self._scan_axis_indices(analog_params)
        for event_axis, analog_index in enumerate(scan_axis_indices[:2]):
            center = float(position[event_axis])
            if event_axis == 0 and apply_fast_axis_shift:
                if fast_axis_shift_fn is None:
                    raise ValueError('Fast-axis shift was requested without a shift function.')
                center = fast_axis_shift_fn(center)
            analog_params['axis_centerpos'][analog_index] = center

        if positioners_manager is None:
            return

        for index, positioner_name in enumerate(analog_params['target_device']):
            if positioner_name != 'None' and positioner_name not in positioners_scan:
                positioner = positioners_manager[positioner_name]
                positioner.setPosition(
                    analog_params['axis_centerpos'][index], positioner.axes[0]
                )

    def set_centers_scan_widget(self, analog_params: dict, comm_channel=None, scan_workflow=None) -> None:
        """Emit updated scan centers to the scan widget."""
        scan_workflow = self._resolve_scan_workflow(scan_workflow, comm_channel)
        if scan_workflow is None:
            raise ValueError('Updating scan centers requires a scan workflow.')
        devices = []
        centers = []
        for device, center in zip(analog_params['target_device'], analog_params['axis_centerpos']):
            devices.append(device)
            centers.append(center)
        scan_workflow.set_axis_centers(devices, centers)

    def _validate_position(self, position) -> np.ndarray:
        if position is None:
            position = [0.0, 0.0, 0.0]
        position = np.asarray(position, dtype=float)
        if position.size < 2:
            raise ValueError('Triggered etSTED scans require at least X/Y event coordinates.')
        return position

    def _resolve_scan_workflow(self, scan_workflow=None, comm_channel=None):
        if scan_workflow is not None:
            return scan_workflow
        if comm_channel is not None:
            scan_workflow = getattr(comm_channel, 'scanWorkflow', None)
            if scan_workflow is not None:
                return scan_workflow
            return _LegacyScanWorkflow(comm_channel)
        return None

    def validate_scan_parameters(self, analog_params: dict, digital_params: dict, positioners_scan: list) -> None:
        if not analog_params:
            raise ValueError('No analog scan parameters are loaded.')
        if digital_params is None:
            raise ValueError('No digital scan parameters are loaded.')
        if positioners_scan is None:
            raise ValueError('No scan positioner list is loaded.')

        required_keys = ('target_device', 'axis_centerpos')
        missing = [key for key in required_keys if key not in analog_params]
        if missing:
            raise ValueError(f'Analog scan parameters missing keys: {", ".join(missing)}')

        if len(analog_params['target_device']) != len(analog_params['axis_centerpos']):
            raise ValueError('target_device and axis_centerpos must have the same length.')

        if len(self._scan_axis_indices(analog_params)) < 2:
            raise ValueError('Triggered etSTED scans require at least two active scan axes.')

    def _scan_axis_indices(self, analog_params: dict) -> list[int]:
        return [
            index
            for index, positioner_name in enumerate(analog_params['target_device'])
            if positioner_name != 'None'
        ]


class _LegacyScanWorkflow:
    """Compatibility adapter for tests and callers that pass only a comm channel."""

    def __init__(self, comm_channel) -> None:
        self._comm_channel = comm_channel

    def request_scan_frequency(self):
        # A bare comm channel has no Recording controller to ask.
        return None

    def set_axis_centers(self, devices, centers) -> None:
        self._comm_channel.sigSetAxisCenters.emit(devices, centers)

    def start_external_recording(self) -> None:
        self._comm_channel.sigStartRecordingExternal.emit()
