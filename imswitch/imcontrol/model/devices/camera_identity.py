"""Passive Hamamatsu identity data; no SDK or Qt dependencies."""
from dataclasses import dataclass
import re


def _text(value):
    if isinstance(value, bytes):
        value = value.decode('utf-8', errors='replace')
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _serial_key(value):
    text = _text(value) or ''
    if text[:4].casefold() == 's/n:':
        text = text[4:].strip()
    return text.casefold()


@dataclass(frozen=True)
class CameraIdentity:
    index: int | None
    model: str | None
    camera_id: str | None
    serial_number: str | None

    @classmethod
    def from_dcam(cls, index, model, camera_id):
        model, camera_id = _text(model), _text(camera_id)
        # CAMERAID can be a bus-specific identifier. Import only IDs explicitly
        # labelled as serial numbers; keep the raw ID for diagnostics/recovery.
        serial = None
        if camera_id:
            match = re.fullmatch(r'S/N:\s*(.+)', camera_id, re.IGNORECASE)
            if match:
                serial = _text(match.group(1))
        try:
            index = int(index)
        except (TypeError, ValueError, OverflowError):
            index = None
        return cls(index, model, camera_id, serial)

    def config_updates(self, model, serial):
        """Only known, differing values; never erase an unavailable field."""
        updates = {}
        if self.model and (not isinstance(model, str) or
                           model.strip().casefold() != self.model.casefold()):
            updates['cameraModel'] = self.model
        if self.serial_number and (not isinstance(serial, str) or
                                   _serial_key(serial) != _serial_key(self.serial_number)):
            updates['cameraSerialNumber'] = self.serial_number
        return updates
