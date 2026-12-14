"""Panels that kept calibrations in a folder of their own now keep them under
``calibrations/``, and take their old folder over without losing a file."""

import pytest

from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.model.calibrationfolders import (
    adoptLegacyFolder, etstedTransformsFolder, rotationScanCalibrationsFolder,
)


@pytest.fixture
def userFolder(monkeypatch, tmp_path):
    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    return tmp_path


def test_a_new_installation_gets_the_folders_under_calibrations(userFolder):
    assert rotationScanCalibrationsFolder() == str(userFolder / 'calibrations' / 'rotation_scan')
    assert etstedTransformsFolder() == str(userFolder / 'calibrations' / 'etsted')
    assert (userFolder / 'calibrations' / 'rotation_scan').is_dir()
    assert (userFolder / 'calibrations' / 'etsted').is_dir()
    assert not (userFolder / 'imcontrol_rotscan').exists()


def test_rotation_scan_calibrations_of_an_existing_rig_are_moved(userFolder):
    legacy = userFolder / 'imcontrol_rotscan'
    legacy.mkdir()
    (legacy / 'rig_polarization_calibration.json').write_text('{"0": 1.5}')

    current = userFolder / 'calibrations' / 'rotation_scan'
    assert rotationScanCalibrationsFolder() == str(current)

    assert (current / 'rig_polarization_calibration.json').read_text() == '{"0": 1.5}'
    assert not legacy.exists()
    # Asking again changes nothing.
    assert rotationScanCalibrationsFolder() == str(current)
    assert [p.name for p in current.iterdir()] == ['rig_polarization_calibration.json']


def test_etsted_transforms_are_moved_and_the_analysis_pipelines_stay(userFolder):
    legacy = userFolder / 'imcontrol_etsted' / 'transform_pipelines'
    legacy.mkdir(parents=True)
    (legacy / 'rig.csv').write_text('1.0\n')
    (legacy / '__pycache__').mkdir()
    (legacy / '__pycache__' / 'poly3.cpython-310.pyc').write_bytes(b'x')
    analysis = userFolder / 'imcontrol_etsted' / 'analysis_pipelines'
    analysis.mkdir()
    (analysis / 'mine.py').write_text('pass\n')

    current = userFolder / 'calibrations' / 'etsted'
    assert etstedTransformsFolder() == str(current)

    assert (current / 'rig.csv').read_text() == '1.0\n'
    assert not (current / '__pycache__').exists()
    assert not legacy.exists()
    assert (analysis / 'mine.py').read_text() == 'pass\n'


def test_nothing_is_overwritten_and_a_duplicate_of_a_shipped_file_is_dropped(tmp_path):
    legacy, current = tmp_path / 'old', tmp_path / 'new'
    legacy.mkdir()
    current.mkdir()
    # The defaults sync has already put the shipped files at the new place.
    (current / 'poly3.py').write_text('shipped\n')
    (legacy / 'poly3.py').write_text('shipped\n')          # untouched copy
    (current / 'mock.csv').write_text('shipped\n')
    (legacy / 'mock.csv').write_text('edited on the rig\n')  # the user's version
    (legacy / 'rig.csv').write_text('2.0\n')

    assert adoptLegacyFolder(legacy, current) == ['rig.csv']

    assert (current / 'rig.csv').read_text() == '2.0\n'
    assert (current / 'poly3.py').read_text() == 'shipped\n'
    assert not (legacy / 'poly3.py').exists()
    # Both versions of the file that differs survive, each where it was.
    assert (current / 'mock.csv').read_text() == 'shipped\n'
    assert (legacy / 'mock.csv').read_text() == 'edited on the rig\n'
    assert legacy.is_dir()


def test_a_missing_legacy_folder_is_not_an_error(tmp_path):
    assert adoptLegacyFolder(tmp_path / 'never_there', tmp_path / 'new') == []
    assert not (tmp_path / 'new').exists()


def test_etmonalisa_and_etsnouty_transforms_are_moved_too(userFolder, monkeypatch):
    from imswitch.imcontrol.model.calibrationfolders import (
        etMonalisaTransformsFolder, etSnoutyTransformsFolder,
    )
    from imswitch.imcontrol.model.EtSnoutyPaths import ETSNOUTY_ROOT_ENV
    monkeypatch.delenv(ETSNOUTY_ROOT_ENV, raising=False)
    for panel in ('imcontrol_etmonalisa', 'imcontrol_etsnouty'):
        legacy = userFolder / panel / 'transform_pipelines'
        legacy.mkdir(parents=True)
        (legacy / 'rig.csv').write_text(panel)

    assert etMonalisaTransformsFolder() == str(userFolder / 'calibrations' / 'etmonalisa')
    assert etSnoutyTransformsFolder() == str(userFolder / 'calibrations' / 'etsnouty')
    assert (userFolder / 'calibrations' / 'etmonalisa' / 'rig.csv').read_text() == 'imcontrol_etmonalisa'
    assert (userFolder / 'calibrations' / 'etsnouty' / 'rig.csv').read_text() == 'imcontrol_etsnouty'


def test_an_etsnouty_working_directory_chosen_by_environment_keeps_its_transforms(
        userFolder, monkeypatch, tmp_path_factory):
    from imswitch.imcontrol.model.calibrationfolders import etSnoutyTransformsFolder
    from imswitch.imcontrol.model.EtSnoutyPaths import ETSNOUTY_ROOT_ENV
    chosen = tmp_path_factory.mktemp('etsnouty')
    monkeypatch.setenv(ETSNOUTY_ROOT_ENV, str(chosen))

    assert etSnoutyTransformsFolder() == str(chosen / 'transform_pipelines')
    assert (chosen / 'transform_pipelines').is_dir()
    assert not (userFolder / 'calibrations' / 'etsnouty').exists()
