"""RS232Driver turns setup-file serial settings into pyvisa attributes.

No port is opened: ``getDefaults`` is the whole mapping. The regression these
guard is a setup file whose line ending the device never sees -- the config
editor saved a chosen ``\\r`` as backslash + ``r``, pyvisa sent those two
characters after every command, and every query of an otherwise working
device timed out.
"""

import logging

import pytest

pytest.importorskip("pyvisa")

from pyvisa import constants

from imswitch.imcontrol.model.interfaces.RS232Driver import (
    RS232Driver,
    decodeTermination,
    generateDriverClass,
)


def _settings(**overrides):
    settings = {
        'port': 'ASRL7::INSTR',
        'baudrate': 9600,
        'parity': 'none',
        'stopbits': 1,
        'encoding': 'ascii',
        'receiveTermination': '\r',
        'sendTermination': '\r',
    }
    settings.update(overrides)
    return settings


def test_real_line_endings_pass_through_unchanged(caplog):
    with caplog.at_level(logging.WARNING):
        asrl = RS232Driver.getDefaults(_settings())['ASRL']
    assert asrl['write_termination'] == '\r'
    assert asrl['read_termination'] == '\r'
    assert not caplog.records


@pytest.mark.parametrize('escaped, decoded', [
    ('\\r', '\r'), ('\\n', '\n'), ('\\r\\n', '\r\n'),
])
def test_an_escaped_line_ending_is_decoded_with_a_warning(caplog, escaped, decoded):
    with caplog.at_level(logging.WARNING):
        asrl = RS232Driver.getDefaults(
            _settings(receiveTermination=escaped, sendTermination=escaped)
        )['ASRL']
    assert asrl['write_termination'] == decoded
    assert asrl['read_termination'] == decoded
    messages = ' '.join(record.getMessage() for record in caplog.records)
    assert 'sendTermination' in messages and 'receiveTermination' in messages


@pytest.mark.parametrize('value', ['\\x', 'ETX\\r', '\\\\r', '', None, '>'])
def test_anything_else_is_left_alone(value):
    assert decodeTermination(value) is value


@pytest.mark.parametrize('parity, expected', [
    ('none', constants.Parity.none),
    ('even', constants.Parity.even),
    ('odd', constants.Parity.odd),
    ('None', constants.Parity.none),
])
def test_every_parity_the_editor_offers_is_mapped(parity, expected):
    """``even`` and ``odd`` used to hit an unbound local, which the manager
    swallowed by silently substituting a mock port."""
    assert RS232Driver.getDefaults(_settings(parity=parity))['ASRL']['parity'] == expected


@pytest.mark.parametrize('stopbits, expected', [
    (1, constants.StopBits.one),
    ('1', constants.StopBits.one),
    (1.5, constants.StopBits.one_and_a_half),
    (2, constants.StopBits.two),
])
def test_stop_bits_are_mapped(stopbits, expected):
    assert RS232Driver.getDefaults(_settings(stopbits=stopbits))['ASRL']['stop_bits'] == expected


@pytest.mark.parametrize('key, value', [('parity', 'sometimes'), ('stopbits', 3)])
def test_an_unsupported_setting_names_itself(key, value):
    with pytest.raises(ValueError, match=key):
        RS232Driver.getDefaults(_settings(**{key: value}))


def test_generated_driver_carries_the_decoded_line_ending():
    driver = generateDriverClass(_settings(sendTermination='\\r'))
    assert driver.DEFAULTS['ASRL']['write_termination'] == '\r'
    assert 'bytesize' not in driver.DEFAULTS['ASRL']


def test_a_missing_serial_key_takes_its_documented_default():
    asrl = RS232Driver.getDefaults({'port': 'ASRL7::INSTR'})['ASRL']
    assert asrl['baud_rate'] == 9600
    assert asrl['parity'] == constants.Parity.none
    assert asrl['stop_bits'] == constants.StopBits.one
    assert asrl['encoding'] == 'ascii'
    assert asrl['write_termination'] == '\n'
    assert asrl['read_termination'] == '\n'


def test_an_invalid_baudrate_is_still_an_error():
    with pytest.raises(ValueError, match='baudrate'):
        RS232Driver.getDefaults(_settings(baudrate='fast'))


def test_format_1_serial_block_reaches_the_driver_under_the_new_names():
    from imswitch.imcontrol.model.SetupInfo import RS232Info
    info = RS232Info(managerName='RS232Manager', managerProperties={
        'port': 'COM3', 'baudrate': 19200, 'bytesize': 8, 'parity': 'none',
        'stopbits': 1, 'encoding': 'ascii', 'send_termination': '\r',
        'recv_termination': '\r\n', 'rtscts': 'false', 'dsrdtr': 'false',
        'xonxoff': 'false'})
    props = info.managerProperties
    assert props['sendTermination'] == '\r'
    assert props['receiveTermination'] == '\r\n'
    assert not {'rtscts', 'dsrdtr', 'xonxoff', 'bytesize'} & set(props)
    asrl = generateDriverClass(props).DEFAULTS['ASRL']
    assert asrl['write_termination'] == '\r' and asrl['read_termination'] == '\r\n'
