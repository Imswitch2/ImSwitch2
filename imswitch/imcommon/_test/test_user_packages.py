"""The standalone bundle's user packages folder (imcommon/model/userpackages).

Frozen is simulated with ``frozen=True``: the hook itself is what is tested;
that the bundle entry script calls it is checked by the bundle self-test.
"""

import importlib
import importlib.metadata
import logging
import os
import sys

import pytest

from imswitch.imcommon.model import dirtools, userpackages

_LOGGER = logging.getLogger('test_user_packages')


@pytest.fixture
def restore_path():
    """Each test may append to sys.path and import from it: undo both."""
    path, modules = list(sys.path), set(sys.modules)
    yield
    sys.path[:] = path
    for name in set(sys.modules) - modules:
        if name.startswith('imswitch_userpkg_'):
            del sys.modules[name]
    importlib.invalidate_caches()


def _package(folder, name, body='VALUE = 1\n'):
    os.makedirs(os.path.join(folder, name))
    with open(os.path.join(folder, name, '__init__.py'), 'w') as f:
        f.write(body)


def test_folder_is_in_the_user_config_folder():
    assert dirtools.getUserPackagesDir() == os.path.join(
        dirtools.UserFileDirs.Root, 'python_packages')


def test_not_frozen_leaves_the_path_alone(tmp_path, restore_path):
    _package(str(tmp_path), 'imswitch_userpkg_a')
    before = list(sys.path)

    report = userpackages.addUserPackagesFolder(str(tmp_path), frozen=False, logger=_LOGGER)

    assert not report.added
    assert sys.path == before


def test_not_frozen_by_default_outside_a_bundle(tmp_path, restore_path):
    assert not getattr(sys, 'frozen', False)
    report = userpackages.addUserPackagesFolder(str(tmp_path), logger=_LOGGER)
    assert not report.added
    assert str(tmp_path) not in sys.path


def test_appended_after_everything_already_on_the_path(tmp_path, restore_path, caplog):
    folder = str(tmp_path)
    _package(folder, 'imswitch_userpkg_b')
    before = list(sys.path)

    with caplog.at_level(logging.INFO, logger=_LOGGER.name):
        report = userpackages.addUserPackagesFolder(folder, frozen=True, logger=_LOGGER)

    assert report.added
    assert report.packages == ['imswitch_userpkg_b']
    assert sys.path[:len(before)] == before
    assert sys.path[-1] == folder
    assert importlib.import_module('imswitch_userpkg_b').VALUE == 1
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert len(info) == 1
    assert folder in info[0] and '1 top-level package' in info[0]
    assert f'Python {sys.version_info.major}.{sys.version_info.minor}' in info[0]


def test_a_bundled_module_wins_and_is_named(tmp_path, restore_path, caplog):
    import json

    folder = str(tmp_path)
    _package(folder, 'json', body='SHADOW = True\n')

    with caplog.at_level(logging.WARNING, logger=_LOGGER.name):
        report = userpackages.addUserPackagesFolder(folder, frozen=True, logger=_LOGGER)

    assert report.shadowed == ['json']
    assert importlib.import_module('json') is json
    assert not hasattr(json, 'SHADOW')
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any('json' in message and 'bundled' in message for message in warnings)


def test_missing_folder_is_fine(tmp_path, restore_path):
    folder = str(tmp_path / 'python_packages')
    before = list(sys.path)

    report = userpackages.addUserPackagesFolder(folder, frozen=True, logger=_LOGGER)

    assert not report.added and report.reason == 'no such folder'
    assert sys.path == before
    assert not os.path.exists(folder)  # never created


def test_unreadable_folder_does_not_raise(tmp_path, restore_path, monkeypatch):
    def refuse(_folder):
        raise PermissionError('denied')

    monkeypatch.setattr(userpackages.os, 'listdir', refuse)
    before = list(sys.path)

    report = userpackages.addUserPackagesFolder(str(tmp_path), frozen=True, logger=_LOGGER)

    assert not report.added and 'denied' in report.reason
    assert sys.path == before


def test_pth_files_are_processed_and_a_broken_one_does_not_raise(tmp_path, restore_path,
                                                                 capsys):
    folder = tmp_path / 'packages'
    extra = tmp_path / 'extra'
    folder.mkdir()
    extra.mkdir()
    (folder / 'good.pth').write_text(f'{extra}\n')
    (folder / 'broken.pth').write_text('import imswitch_userpkg_no_such_module\n')

    report = userpackages.addUserPackagesFolder(str(folder), frozen=True, logger=_LOGGER)

    assert report.added
    assert str(extra) in sys.path
    assert sys.path.index(str(folder)) < sys.path.index(str(extra))
    # site reports the broken line on stderr and goes on.
    assert 'broken.pth' in capsys.readouterr().err


def test_entry_points_of_installed_distributions_are_found(tmp_path, restore_path):
    folder = str(tmp_path)
    _package(folder, 'imswitch_userpkg_plugin')
    distInfo = tmp_path / 'imswitch_userpkg_plugin-1.0.dist-info'
    distInfo.mkdir()
    (distInfo / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: imswitch-userpkg-plugin\nVersion: 1.0\n')
    (distInfo / 'entry_points.txt').write_text(
        '[imswitch.manifest]\nimswitch_userpkg_plugin = imswitch_userpkg_plugin:manifest.yaml\n')

    userpackages.addUserPackagesFolder(folder, frozen=True, logger=_LOGGER)

    assert importlib.metadata.version('imswitch-userpkg-plugin') == '1.0'
    names = {ep.name for ep in importlib.metadata.entry_points(group='imswitch.manifest')}
    assert 'imswitch_userpkg_plugin' in names


def test_top_level_names(tmp_path):
    _package(str(tmp_path), 'pkg_a')
    (tmp_path / 'mod_b.py').write_text('')
    (tmp_path / 'ext_c.cp312-win_amd64.pyd').write_bytes(b'')
    (tmp_path / 'ext_d.cpython-312-darwin.so').write_bytes(b'')
    for skipped in ('pkg_a-1.0.dist-info', '__pycache__', 'bin', 'not-a-name'):
        (tmp_path / skipped).mkdir()
    (tmp_path / 'x.pth').write_text('')

    assert userpackages.topLevelNames(str(tmp_path)) == ['ext_c', 'ext_d', 'mod_b', 'pkg_a']
