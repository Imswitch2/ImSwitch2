"""Reusable focus calibration and independent gain defaults (no lock intent)."""
import math
import time
from . import focus_lock_quality as flq

VERSION = 1
DEFAULT_MAX_AGE_DAYS = 7


def preferences_path():
    return flq.lock_state_path().with_name('focus_lock_preferences.json')


def load_preferences(setup, actuator, axis):
    entry = flq._read_states(preferences_path())
    for key in (setup, actuator, axis):
        if not isinstance(entry, dict):
            raise ValueError('invalid focus-lock preferences hierarchy')
        entry = entry.get(str(key), {})
    if not isinstance(entry, dict) or (entry and entry.get('version') != VERSION):
        raise ValueError('unsupported focus-lock preferences version')
    return dict(entry)


def save_preferences(setup, actuator, axis, preferences):
    target = preferences_path()
    # Unlike a lock snapshot, do not overwrite unreadable reusable defaults.
    content = flq._read_states(target)
    parent = content
    for key in (setup, actuator):
        parent = parent.setdefault(str(key), {})
        if not isinstance(parent, dict):
            raise ValueError('invalid focus-lock preferences hierarchy')
    previous = parent.get(str(axis), {})
    if previous and (not isinstance(previous, dict) or previous.get('version') != VERSION):
        raise ValueError('unsupported focus-lock preferences version')
    parent[str(axis)] = dict(preferences, version=VERSION)
    return flq._write_states(target, content)


def max_age(preferences):
    days = preferences.get('maxAgeDays', DEFAULT_MAX_AGE_DAYS)
    if type(days) is not int or not 0 <= days <= 36500:
        raise ValueError('invalid calibration maximum age')
    return days


def calibration_error(record, metadata, days, *, now=None):
    """Return a refusal reason, or None. Age is checked on loading only."""
    if not isinstance(record, dict):
        return 'no saved calibration metadata; calibrate again'
    try:
        slope = float(record['pxPerUm'])
        stamp = float(record['calibratedAt'])
    except (KeyError, TypeError, ValueError, OverflowError):
        return 'invalid saved calibration'
    now = time.time() if now is None else now
    if not flq.has_calibration(slope) or not math.isfinite(stamp) or not 0 < stamp <= now:
        return 'invalid saved calibration or timestamp'
    if metadata is None or record.get('metadata') != metadata:
        return 'calibration incompatible with current camera geometry, spot mode or actuator axis'
    if days and now - stamp > days * 86400:
        return 'saved calibration expired'
    return None


def gain_pair(values):
    if not isinstance(values, (tuple, list)) or len(values) != 2:
        raise ValueError('expected two PI gains')
    pair = tuple(float(v) for v in values)
    if not all(math.isfinite(v) for v in pair):
        raise ValueError('PI gains must be finite')
    return pair
