from imswitch.imcontrol.model.SetupInfo import PositionerInfo
from imswitch.imcontrol.model.managers.positioners.KinesisStageManager import (
    KinesisStageManager,
)

KIRALUX_SETUP_PATH = (
    'imswitch/_data/user_defaults/imcontrol_setups/real/widefieldstarss/example_kiralux_teensy.json'
)


class _FakeStage:
    def __init__(self):
        self.positions = {1: 0.0, 2: 0.0}
        self.move_to_calls = []
        self.move_by_calls = []

    def get_position(self, channel):
        return self.positions[channel]

    def move_to(self, position, channel):
        self.move_to_calls.append((position, channel))
        self.positions[channel] = position

    def move_by(self, delta, channel):
        self.move_by_calls.append((delta, channel))
        self.positions[channel] += delta

    def close(self):
        pass


def _positioner_info(manager_properties):
    return PositionerInfo(
        analogChannel=None,
        digitalLine=None,
        managerName='KinesisStageManager',
        managerProperties=manager_properties,
        axes=['X', 'Y'],
        forPositioning=True,
    )


def test_kinesis_stage_scaling_uses_neutral_driver_units(monkeypatch):
    stage = _FakeStage()
    monkeypatch.setattr(
        KinesisStageManager,
        '_getStageObj',
        lambda self, snr, scale, is_rack_system: stage,
    )

    manager = KinesisStageManager(
        _positioner_info({
            'serial': 'MOCK_MLS203',
            'driverUnitsPerPositionUnit': 10.0,
        }),
        'XY',
    )

    manager.setPosition(2.5, 'X')
    manager.move(0.5, 'X')

    assert stage.move_to_calls == [(25.0, 1)]
    assert stage.move_by_calls == [(5.0, 1)]
    assert manager.position['X'] == 3.0


def test_kinesis_stage_public_update_reports_position_units(monkeypatch):
    stage = _FakeStage()
    stage.positions[1] = 25.0
    monkeypatch.setattr(
        KinesisStageManager,
        '_getStageObj',
        lambda self, snr, scale, is_rack_system: stage,
    )

    manager = KinesisStageManager(
        _positioner_info({
            'serial': 'MOCK_MLS203',
            'driverUnitsPerPositionUnit': 10.0,
        }),
        'XY',
    )

    stage.positions[1] = 40.0
    manager.updatePosition()

    assert manager.position['X'] == 4.0


def test_kinesis_stage_rejects_zero_scaling(monkeypatch):
    monkeypatch.setattr(
        KinesisStageManager,
        '_getStageObj',
        lambda self, snr, scale, is_rack_system: _FakeStage(),
    )

    try:
        KinesisStageManager(
            _positioner_info({
                'serial': 'MOCK_MLS203',
                'driverUnitsPerPositionUnit': 0,
            }),
            'XY',
        )
    except ValueError as exc:
        assert 'driverUnitsPerPositionUnit' in str(exc)
    else:
        raise AssertionError('Expected zero scaling to be rejected.')


def test_kiralux_kinesis_stage_does_not_reset_on_close():
    import json

    with open(KIRALUX_SETUP_PATH, encoding='utf-8') as setup_file:
        setup = json.load(setup_file)

    xy_stage = setup['positioners']['XY']

    assert xy_stage['managerName'] == 'KinesisStageManager'
    assert xy_stage['resetOnClose'] is False


def test_kinesis_stage_simulate_always_runs_the_mock_without_the_vendor_driver(monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    from imswitch.imcontrol.model.interfaces import kinesisstage

    def hardware(*args, **kwargs):
        raise AssertionError('the hardware must not be touched')
    monkeypatch.setattr(kinesisstage, 'KinesisStage', hardware)

    info = _positioner_info({'snr': '12345678'})
    import dataclasses
    info = dataclasses.replace(info, simulate='always')
    manager = KinesisStageManager(info, 'XY')

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    manager.setPosition(2.0, 'X')
    assert manager.position['X'] == 2.0
