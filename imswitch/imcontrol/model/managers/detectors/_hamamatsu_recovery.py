"""Coordinated recovery of the process-wide legacy DCAM session."""
from contextlib import ExitStack

from imswitch.imcontrol.model.devices import DeviceLifecycleAction, DeviceLifecycleResult
from imswitch.imcontrol.model.devices.camera_identity import CameraIdentity


def _key(value):
    return (value or '').strip().casefold()


def _serial(value):
    value = _key(value)
    return value[4:].strip() if value.startswith('s/n:') else value


def resolve_group(requests, inventory):
    """requests: name -> (model, serial, index, last CameraIdentity).

    Resolve globally in priority passes. Conflicting equal-priority claims
    are quarantined, not assigned in declaration order. Never use an index
    to replace a known missing serial, whether configured or remembered from
    the last connection. Return selections and failure reasons.
    """
    identities = [CameraIdentity.from_dcam(*row) for row in inventory]
    available = {c.index for c in identities}
    selections, errors, claimed = {}, {}, set()
    pending = set(requests)

    def apply_pass(candidates):
        claims = {}
        for name, (method, index, warning) in candidates.items():
            claims.setdefault(index, []).append(name)
        for index, names in claims.items():
            if index in claimed or len(names) != 1:
                for name in names:
                    errors[name] = f'Conflicting camera assignment at DCAM index {index}'
                    pending.discard(name)
                # A contested physical camera is not available to lower priorities.
                claimed.add(index)
            else:
                name = names[0]
                selections[name] = candidates[name]
                claimed.add(index)
                pending.discard(name)

    # Explicit serial is stronger than model-only. A model-only match that
    # would replace a known serial is not proof of the original camera.
    for serial_pass in (True, False):
        candidates = {}
        for name in sorted(pending):
            model, serial, _, last = requests[name]
            model, serial = _key(model), _serial(serial)
            if bool(serial) != serial_pass or not (model or serial):
                continue
            matches = [c for c in identities
                       if (not model or _key(c.model) == model)
                       and (not serial or _serial(c.camera_id) == serial)]
            if len(matches) == 1:
                match = matches[0]
                if not serial and last and last.serial_number and (
                        _serial(match.serial_number) != _serial(last.serial_number)):
                    errors[name] = 'Model-only match does not verify last known physical camera'
                    continue
                method = 'Model + serial number' if model and serial else ('Model' if model else 'Serial number')
                candidates[name] = (method, match.index, None)
            else:
                errors[name] = f'Configured identity matched {len(matches)} cameras'
                if serial:
                    # A configured serial names one physical camera: neither a
                    # remembered serial nor the index may stand in for it.
                    errors[name] += '; no index fallback for a configured serial number'
                    pending.discard(name)
        apply_pass(candidates)

    candidates = {}
    for name in sorted(pending):
        _, _, _, last = requests[name]
        if last is None or not last.serial_number:
            continue
        matches = [c.index for c in identities if c.serial_number and
                   _serial(c.serial_number) == _serial(last.serial_number)]
        if len(matches) == 1:
            candidates[name] = ('Last known serial number', matches[0], errors.get(name))
        else:
            errors[name] = f'Last known serial {last.serial_number!r} matched {len(matches)} cameras; no index fallback'
            pending.discard(name)
    apply_pass(candidates)

    candidates = {}
    for name in sorted(pending):
        _, _, index, _ = requests[name]
        try:
            index = int(str(index).strip())
        except (ValueError, TypeError):
            index = None
        if index not in available:
            errors[name] = f'{errors.get(name, "No reliable identity")}; configured index unavailable'
            continue
        candidates[name] = ('Camera list index (fallback)' if name in errors else 'Camera list index',
                            index, errors.get(name))
    apply_pass(candidates)
    return selections, {name: reason for name, reason in errors.items() if name not in selections}


def recover_group(lifecycle, device_ids):
    from imswitch.imcontrol.model.interfaces import hamamatsu

    host = lifecycle._detectorsManager
    managers = {d.name: host[d.name] for d in device_ids}
    errors = {}
    recovered = []
    with ExitStack() as stack:
        # The host lock is reentrant. Acquire/check every maintenance window
        # before retiring any backend; the service also holds the acquisition gate.
        for name in managers:
            stack.enter_context(host.detectorLifecycleMaintenance(name))
        for manager in managers.values():
            stack.enter_context(manager._sharedRecoveryMaintenance())
        replays = {name: m._snapshotCameraRuntime() for name, m in managers.items()}
        requests = {name: (m._cameraModelSelector, m._cameraSerialSelector,
                           m._cameraId, m._lastCameraIdentity) for name, m in managers.items()}
        retired = []
        reset_ok = False
        session_generation = hamamatsu.getDcamSessionGeneration()
        try:
            hamamatsu.prepareSharedDcamReset(lifecycle._manager._isDcamNoConnectionError)
            for name, manager in managers.items():
                retired.append(name)
                close_errors = manager._retireForSharedRecovery()
                if close_errors:
                    raise RuntimeError(f'{name}: cannot safely close camera: {"; ".join(close_errors)}')
            hamamatsu.resetDcamSession()
            reset_ok = True
            # Handles that reported NOCONNECTION are invalid after successful reset.
            for manager in managers.values():
                manager._retiredCameraBackends.clear()
            inventory = hamamatsu.enumerateCameraIdentities()
            selections, errors = resolve_group(requests, inventory)
        except Exception as exc:
            # Uninit can succeed even if init then fails. Those handles are
            # already invalid and must never be closed on the next retry.
            if hamamatsu.getDcamSessionGeneration() != session_generation:
                for manager in managers.values():
                    manager._retiredCameraBackends.clear()
            for name in retired:
                errors[name] = str(exc)
                mock_ok = managers[name]._installSharedRecoveryMock(replays[name], str(exc))
                if reset_ok and mock_ok:
                    host.clearFaultAfterHardwareReplacement(name)
            # Untouched cameras stay as they were. Do not clear their faults.
            for name in managers:
                if name not in retired:
                    errors[name] = f'Not attempted: shared recovery aborted ({exc})'
        else:
            for name, manager in managers.items():
                try:
                    if name not in selections:
                        raise RuntimeError(errors.get(name, 'No matching camera'))
                    manager._openSharedRecoveryCamera(selections[name], replays[name])
                except Exception as exc:
                    errors[name] = str(exc)
                    mock_ok = manager._installSharedRecoveryMock(replays[name], str(exc))
                    if mock_ok and not manager._retiredCameraBackends:
                        host.clearFaultAfterHardwareReplacement(name)
                else:
                    recovered.append(name)
                    host.clearFaultAfterHardwareReplacement(name)
    summary = ('Shared DCAM recovery: ' +
               (f'reconnected {", ".join(recovered)}' if recovered else 'no cameras reconnected') +
               (f'; failed/not attempted: {", ".join(errors)}' if errors else '') +
               '; acquisition remains stopped')
    return DeviceLifecycleResult(hardware_id=lifecycle.hardware_id,
                                 action=DeviceLifecycleAction.RECONNECT,
                                 success=not errors, summary=summary,
                                 details='; '.join(f'{n}: {e}' for n, e in errors.items()) or None,
                                 affected_device_ids=tuple(device_ids))
