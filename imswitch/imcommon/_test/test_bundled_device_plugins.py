""" The device plugins the standalone installers carry.

``imswitch.spec`` names them (``BUNDLED_DEVICE_PLUGINS``), three build scripts
install them, and the bundle self-test resolves their managers.  Nothing but
these tests ties the four places together before a release build runs.
"""

import ast
import json
import os
import re

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
_SPEC = os.path.join(_REPO_ROOT, 'imswitch.spec')
_ENTRY = os.path.join(_REPO_ROOT, 'release', 'pyinstaller', 'imswitch_bundle_entry.py')
_BUILD_SCRIPTS = (
    os.path.join('.github', 'workflows', 'imswitch-bundle.yml'),
    os.path.join('release', 'windows', 'create_installer_windows.bat'),
    os.path.join('release', 'macos', 'create_macos_dmg.sh'),
)

pytestmark = pytest.mark.skipif(
    not os.path.isfile(_SPEC), reason='needs a source checkout (imswitch.spec)')


def _read(*parts):
    with open(os.path.join(_REPO_ROOT, *parts), encoding='utf-8') as file:
        return file.read()


def _assigned(path, name):
    """ The literal assigned to ``name`` at the top level of the file. """
    with open(path, encoding='utf-8') as file:
        tree = ast.parse(file.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'{name} is not assigned in {path}')


def _bundledPlugins():
    return _assigned(_SPEC, 'BUNDLED_DEVICE_PLUGINS')


def _manifest(distribution, package):
    return json.loads(_read('examples', 'plugins', distribution, 'src', package, 'imswitch.json'))


def test_a_plugin_is_bundled():
    assert ('imswitch-device-tis', 'imswitch_device_tis') in _bundledPlugins()


@pytest.mark.parametrize('distribution, package', _bundledPlugins()
                         if os.path.isfile(_SPEC) else [])
def test_every_build_script_installs_a_bundled_plugin_from_the_checkout(distribution, package):
    for script in _BUILD_SCRIPTS:
        text = _read(script)
        installs = [line for line in text.splitlines()
                    if 'pip install' in line and distribution in line]
        assert installs, f'{script} does not install {distribution}'
        for line in installs:
            # An editable install leaves an import hook instead of the files
            # and metadata PyInstaller collects.
            assert not re.search(r'\s(-e|--editable)\s', line), f'{script}: {line.strip()}'
            assert re.search(r'examples[\\/]plugins[\\/]' + re.escape(distribution), line), (
                f'{script} installs {distribution} from somewhere else: {line.strip()}')


@pytest.mark.parametrize('distribution, package', _bundledPlugins()
                         if os.path.isfile(_SPEC) else [])
def test_a_bundled_plugin_takes_no_name_from_an_in_tree_manager(distribution, package):
    # Bundled, a plugin with aliases would change which code drives a device
    # of an existing setup at the next update, without anyone choosing that.
    managers = _manifest(distribution, package)['contributions']['device_managers']
    assert managers
    for manager in managers:
        assert manager.get('manager_name_aliases', []) == [], (
            f'{distribution}: {manager["id"]} declares aliases; do not bundle it')


def test_the_self_test_resolves_a_manager_of_every_bundled_plugin():
    checked = set(_assigned(_ENTRY, '_BUNDLED_DEVICE_MANAGERS'))
    for distribution, package in _bundledPlugins():
        managers = _manifest(distribution, package)['contributions']['device_managers']
        offered = {(manager['kind'], manager['id']) for manager in managers}
        assert offered & checked, f'the bundle self-test checks no manager of {distribution}'
    everyOffered = {
        (manager['kind'], manager['id'])
        for distribution, package in _bundledPlugins()
        for manager in _manifest(distribution, package)['contributions']['device_managers']
    }
    assert checked <= everyOffered, f'not of a bundled plugin: {sorted(checked - everyOffered)}'


def test_thorlabs_apt_device_is_in_the_hardware_extra_and_the_self_test():
    import configparser

    config = configparser.ConfigParser()
    config.read(os.path.join(_REPO_ROOT, 'setup.cfg'), encoding='utf-8')
    hardware = config['options.extras_require']['hardware']
    assert re.search(r'^thorlabs-apt-device\b', hardware, re.MULTILINE)
    assert 'thorlabs_apt_device.devices.kdc101' in _assigned(_ENTRY, '_HARDWARE_MODULES')
    assert "'thorlabs_apt_device'" in _read('imswitch.spec')
