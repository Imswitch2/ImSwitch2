"""Reusable preferences are independent of saved lock intent and hardware motion."""
import time
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model import focus_lock_quality as flq
from imswitch.imcontrol.model import focus_lock_preferences as flp
from .focus_lock_sim import Rig


@pytest.fixture(autouse=True)
def state_path(tmp_path, monkeypatch):
    monkeypatch.setattr(flq, 'lock_state_path', lambda: tmp_path / 'focus_lock_state.json')


def make_record(ctrl, slope=-40., age=0.):
    return dict(pxPerUm=slope, calibratedAt=time.time() - age * 86400,
                metadata=ctrl._calibrationMetadata())


def test_preferences_roundtrip_and_axis_isolation():
    flp.save_preferences('a', 'z', 'Z', dict(rawGains=[1., 2.], autoLoad=False))
    flp.save_preferences('a', 'z', 'X', dict(normalizedGains=[.1, .2]))
    assert flp.load_preferences('a', 'z', 'Z')['rawGains'] == [1., 2.]
    assert flp.load_preferences('a', 'z', 'X')['normalizedGains'] == [.1, .2]
    assert flp.load_preferences('b', 'z', 'Z') == {}
    assert flp.load_preferences('a', 'other', 'Z') == {}
    assert not flq.lock_state_path().exists()


@pytest.mark.parametrize('slope', [-40., 40.])
def test_default_calibration_autoload_and_independent_gains(monkeypatch, slope):
    rig = Rig(monkeypatch, calibrated=False)
    c = rig.ctrl
    c._loadFocusPreferences()
    c._widget.setKp(-5.)
    c._widget.setKi(-.1)
    c._saveGainDefaults()
    record = make_record(c, slope)
    c._setActiveCalibration(record, measured=True)
    assert c._panelGains(c._widget) == (-5., -.1)  # no normalized defaults yet
    c._widget.setKp(flq.gain_from_display(.4, slope))
    c._widget.setKi(flq.gain_from_display(.1, slope))
    c._saveGainDefaults()
    c._saveDefaultCalibration()
    c._deactivateCalibration()
    assert c._lockEngine().pxPerUm is None
    assert c._panelGains(c._widget) == (-5., -.1)
    c._loadDefaultCalibration()
    assert c._activeCalibration == record
    assert c._panelGains(c._widget) == pytest.approx((.4 / (.001 * slope), .1 / (.001 * slope)))
    c._setActiveCalibration(make_record(c, -2*slope), measured=True)
    assert c._panelGains(c._widget) == pytest.approx((.4 / (-.002*slope), .1 / (-.002*slope)))
    fresh = Rig(monkeypatch, calibrated=False)
    fresh.ctrl._loadFocusPreferences()
    assert fresh.ctrl._activeCalibration == record
    assert fresh.ctrl._lockEngine().setPoint is None and fresh.ctrl._lockEngine().reference is None
    assert fresh.state() == 'unlocked' and fresh.moves == [] and rig.moves == []
    assert not flq.lock_state_path().exists()


@pytest.mark.parametrize('reason', ['expired', 'roi', 'camera', 'binning', 'orientation', 'spot', 'legacy', 'disabled'])
def test_startup_rejects_incompatible_or_expired_default(monkeypatch, reason):
    c = Rig(monkeypatch, calibrated=False).ctrl
    record = make_record(c, age=8 if reason == 'expired' else 0)
    fields = {'roi': ('roi', [1, 0, 300, 300]), 'camera': ('camera', 'other'),
              'binning': ('binning', 2), 'orientation': ('swapImageAxes', True), 'spot': ('twoFoci', True)}
    if reason in fields:
        key, value = fields[reason]
        record['metadata'][key] = value
    if reason == 'legacy':
        del record['calibratedAt']
    flp.save_preferences(*c._preferenceIdentity(), dict(calibration=record, rawGains=[3., 4.], autoLoad=reason != 'disabled'))
    c._loadFocusPreferences()
    assert c._lockEngine().pxPerUm is None
    assert c._panelGains(c._widget) == (3., 4.)


def test_expiry_only_on_loading_and_zero_disables_expiry(monkeypatch):
    rig = Rig(monkeypatch, calibrated=False)
    c = rig.ctrl
    c._loadFocusPreferences()
    record = make_record(c, age=8)
    c._setActiveCalibration(record)
    c._saveDefaultCalibration()  # saving is not a new calibration
    assert c._activeCalibration == record
    with pytest.raises(ValueError, match='expired'):
        c._loadDefaultCalibration()
    assert c._lockEngine().pxPerUm is None
    c._writeFocusPreferences(maxAgeDays=0)
    c._loadDefaultCalibration()
    assert c._activeCalibration == record
    rig.lock()
    c._writeFocusPreferences(maxAgeDays=1)
    assert c._lockEngine().pxPerUm == record['pxPerUm'] and rig.state() == 'locked'
    with pytest.raises(RuntimeError, match='Unlock'):
        c._deactivateCalibration()


def test_settings_saves_do_not_overwrite_old_lock_snapshot(monkeypatch):
    rig = Rig(monkeypatch)
    rig.lock()
    stored = flq.load_lock_state('sim-setup', 'Z')
    fresh = Rig(monkeypatch, calibrated=False)
    c = fresh.ctrl
    c._loadFocusPreferences()
    c._loadStoredLockSettings()
    c._setActiveCalibration(make_record(c, -80.))
    c.setFocusLockRelockLimits(minCorrelation=0.)
    after = flq.load_lock_state('sim-setup', 'Z')
    for key in ('setPoint', 'reference', 'calibration', 'pxPerUm'):
        assert stored[key] == after[key]
    assert after['limits']['minCorrelation'] == 0.
    assert c._lockEngine().setPoint is None and fresh.moves == []
    c._master.detectorsManager[c.camera].binning = 2
    c._checkCalibrationGeometry()
    assert c._lockEngine().pxPerUm is None
    assert not c._storedLockAvailable
    with pytest.raises(RuntimeError, match='incompatible'):
        c.reengagePreviousFocusLock()
    assert fresh.moves == []


def test_legacy_reengage_refused_without_mutating_current_calibration(monkeypatch):
    rig = Rig(monkeypatch)
    rig.lock()
    old = flq.load_lock_state('sim-setup', 'Z')
    old.pop('calibration')
    flq.save_lock_state('sim-setup', 'Z', old)
    rig.ctrl.unlockFocus()
    with pytest.raises(RuntimeError, match='metadata'):
        rig.ctrl.reengagePreviousFocusLock()
    assert rig.state() == 'unlocked'


def test_measurement_timestamp_is_not_renewed_by_save_load_or_lock(monkeypatch):
    c = Rig(monkeypatch, calibrated=False).ctrl
    c._loadFocusPreferences()
    stamp = time.time() - 3.
    c._calibrationSweepMetadata = c._calibrationMetadata()
    c._FocusLockController__focusCalibThread = SimpleNamespace(
        getData=lambda: dict(poly=[-40., 0.], calibratedAt=stamp))
    c._onFocusCalibrationFinished(-25.)
    assert c._activeCalibration['calibratedAt'] == stamp
    c._saveDefaultCalibration()
    c._deactivateCalibration()
    c._loadDefaultCalibration()
    assert c._activeCalibration['calibratedAt'] == stamp
    assert flp.load_preferences(*c._preferenceIdentity())['calibration']['calibratedAt'] == stamp


def test_switching_preference_identity_selects_corresponding_pairs(monkeypatch):
    c = Rig(monkeypatch, calibrated=False).ctrl
    c._loadFocusPreferences()
    c._writeFocusPreferences(rawGains=[3., 4.])
    c.positioner = 'Other'
    c._loadFocusPreferences()
    assert c._panelGains(c._widget) == (20., 20.)
    c._writeFocusPreferences(rawGains=[7., 8.], normalizedGains=[.4, .1],
                             calibration=make_record(c, -40.))
    c._loadFocusPreferences()
    assert c._panelGains(c._widget) == (-10., -2.5)
    c.positioner = 'Z'
    c._loadFocusPreferences()
    assert c._panelGains(c._widget) == (3., 4.)
    assert c._lockEngine().pxPerUm is None


def test_ordinary_gain_edit_does_not_replace_defaults(monkeypatch):
    c = Rig(monkeypatch, calibrated=False).ctrl
    c._loadFocusPreferences()
    c._writeFocusPreferences(rawGains=[3., 4.])
    c._widget.setKp(123.)
    c.gainsChanged()
    assert flp.load_preferences(*c._preferenceIdentity())['rawGains'] == [3., 4.]


def test_relock_cannot_start_during_calibration(monkeypatch):
    rig = Rig(monkeypatch)
    engine = rig.lock()
    engine.markLost('test')
    rig.ctrl.locked = False
    rig.ctrl._focusCalibrationActive = True
    moves = list(rig.moves)
    rig.ctrl.startRelock()
    assert engine.relock is None and rig.state() == 'lost'
    assert rig.moves == moves
