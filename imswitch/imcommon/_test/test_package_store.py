""" The package store: wheels into the user packages folder without pip. """

import hashlib
import json
import os
import sys
import zipfile

import pytest

from imswitch.imcommon.model import packagestore as store


def makeWheel(folder, name, version, files=None, *, tag='py3-none-any', requires=(),
              dataFiles=None):
    """ Write a minimal wheel and return its path. """
    module = name.replace('-', '_')
    files = {f'{module}/__init__.py': f'__version__ = "{version}"\n'} if files is None else files
    distInfo = f'{module}-{version}.dist-info'
    metadata = f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nSummary: test\n'
    metadata += ''.join(f'Requires-Dist: {line}\n' for line in requires)
    path = os.path.join(str(folder), f'{module}-{version}-{tag}.whl')
    with zipfile.ZipFile(path, 'w') as archive:
        for member, content in files.items():
            archive.writestr(member, content)
        for member, content in (dataFiles or {}).items():
            archive.writestr(f'{module}-{version}.data/{member}', content)
        archive.writestr(f'{distInfo}/METADATA', metadata)
        archive.writestr(f'{distInfo}/WHEEL', 'Wheel-Version: 1.0\n')
        archive.writestr(f'{distInfo}/RECORD', '')
    return path


@pytest.fixture
def packages(tmp_path):
    folder = tmp_path / 'python_packages'
    return str(folder)


@pytest.fixture
def wheels(tmp_path):
    folder = tmp_path / 'wheels'
    folder.mkdir()
    return folder


def listing(folder):
    found = []
    for root, _dirs, names in os.walk(folder):
        for name in names:
            found.append(os.path.relpath(os.path.join(root, name), folder).replace(os.sep, '/'))
    return sorted(found)


# --- installing a wheel ------------------------------------------------------


def test_a_wheel_is_unpacked_with_its_metadata_and_who_installed_it(packages, wheels):
    wheel = makeWheel(wheels, 'rig-camera', '1.2.0', {
        'rig_camera/__init__.py': 'x = 1\n', 'rig_camera/driver/core.py': 'y = 2\n'})

    installed = store.installWheel(wheel, packages, origin={'source': 'file'})

    assert (installed.name, installed.version) == ('rig-camera', '1.2.0')
    assert installed.installer == store.INSTALLER_NAME
    assert installed.origin == {'source': 'file', 'wheel': os.path.basename(wheel)}
    assert installed.topLevel == ['rig_camera']
    assert 'rig_camera/driver/core.py' in listing(packages)
    assert [item.name for item in store.installedDistributions(packages)] == ['rig-camera']
    # Nothing of the unpacking is left beside the package.
    assert not [name for name in os.listdir(packages) if name.startswith('.')]


def test_the_folder_is_created_by_the_first_install(packages, wheels):
    assert not os.path.exists(packages)
    store.installWheel(makeWheel(wheels, 'rig-camera', '1.0'), packages)
    assert os.path.isdir(packages)


def test_purelib_and_platlib_data_go_to_the_top_and_scripts_are_left_out(packages, wheels):
    wheel = makeWheel(wheels, 'rig-camera', '1.0', files={}, dataFiles={
        'purelib/rig_camera/__init__.py': '', 'platlib/rig_native.pyd': 'binary',
        'scripts/rig-tool': '#!python\n'})

    installed = store.installWheel(wheel, packages)

    files = listing(packages)
    assert 'rig_camera/__init__.py' in files and 'rig_native.pyd' in files
    assert not any('rig-tool' in name or '.data' in name for name in files)
    assert installed.topLevel == ['rig_camera', 'rig_native']


def test_installing_again_replaces_the_installed_version_completely(packages, wheels):
    store.installWheel(makeWheel(wheels, 'rig-camera', '1.0', {
        'rig_camera/__init__.py': '', 'rig_camera/gone_in_two.py': ''}), packages)

    store.installWheel(makeWheel(wheels, 'rig-camera', '2.0', {
        'rig_camera/__init__.py': 'new = True\n'}), packages)

    assert [(item.name, item.version) for item in store.installedDistributions(packages)] == [
        ('rig-camera', '2.0')]
    assert 'rig_camera/gone_in_two.py' not in listing(packages)
    assert not [name for name in listing(packages) if '1.0.dist-info' in name]


def test_a_wheel_for_another_python_is_refused_and_names_this_one(packages, wheels):
    wheel = makeWheel(wheels, 'rig-camera', '1.0', tag='cp27-cp27m-win32')

    with pytest.raises(store.StoreError) as error:
        store.installWheel(wheel, packages)

    assert f'Python {sys.version_info.major}.{sys.version_info.minor}' in str(error.value)
    assert 'cp27' in str(error.value)
    assert store.installedDistributions(packages) == []


def test_a_wheel_that_would_write_outside_the_folder_installs_nothing(packages, wheels):
    wheel = makeWheel(wheels, 'rig-camera', '1.0', {
        'rig_camera/__init__.py': '', '../escaped.py': 'bad\n'})

    with pytest.raises(store.StoreError, match='not inside'):
        store.installWheel(wheel, packages)

    assert listing(packages) == []
    assert not os.path.exists(os.path.join(os.path.dirname(packages), 'escaped.py'))


def test_a_package_imswitch_already_contains_is_refused(packages, wheels):
    # `json` stands for numpy or Qt in a bundle: the bundled one is imported,
    # so a copy in the folder would only take space and mislead.
    wheel = makeWheel(wheels, 'json', '9.0', {'json/__init__.py': ''})

    with pytest.raises(store.StoreError, match='already part of this ImSwitch2'):
        store.installWheel(wheel, packages)


def test_a_wheel_does_not_overwrite_a_file_of_another_package(packages, wheels):
    store.installWheel(makeWheel(wheels, 'first', '1.0', {'shared/__init__.py': 'first\n'}),
                       packages)

    with pytest.raises(store.StoreError, match='would overwrite'):
        store.installWheel(makeWheel(wheels, 'second', '1.0', {
            'shared/__init__.py': 'second\n'}), packages)

    with open(os.path.join(packages, 'shared', '__init__.py')) as file:
        assert file.read() == 'first\n'
    assert [item.name for item in store.installedDistributions(packages)] == ['first']


def test_a_file_that_is_not_a_wheel_is_named_as_such(packages, wheels):
    path = wheels / 'rig_camera-1.0-py3-none-any.whl'
    path.write_bytes(b'not a zip')
    with pytest.raises(store.StoreError, match='not a readable wheel'):
        store.installWheel(str(path), packages)
    with pytest.raises(store.StoreError, match='not a wheel file name'):
        store.installWheel(str(wheels / 'sdk.zip'), packages)


# --- removing ----------------------------------------------------------------


def test_uninstall_removes_the_files_and_the_emptied_folders_only(packages, wheels):
    store.installWheel(makeWheel(wheels, 'rig-camera', '1.0', {
        'rig_camera/__init__.py': '', 'rig_camera/sub/deep.py': ''}), packages)
    store.installWheel(makeWheel(wheels, 'other', '1.0'), packages)
    # A compiled file from a run, and a file the user put beside the package.
    os.makedirs(os.path.join(packages, 'rig_camera', 'sub', '__pycache__'))
    open(os.path.join(packages, 'rig_camera', 'sub', '__pycache__', 'deep.cpython-312.pyc'),
         'w').close()
    open(os.path.join(packages, 'notes.txt'), 'w').close()

    removed = store.uninstall('Rig_Camera', packages)

    assert removed.name == 'rig-camera'
    assert listing(packages) == sorted([
        'notes.txt', 'other/__init__.py', 'other-1.0.dist-info/INSTALLER',
        f'other-1.0.dist-info/{store.ORIGIN_FILE}', 'other-1.0.dist-info/METADATA',
        'other-1.0.dist-info/RECORD', 'other-1.0.dist-info/WHEEL'])


def test_a_package_installed_by_pip_can_be_removed_by_its_record(packages):
    # What `pip install --target` leaves: hashes in RECORD, INSTALLER pip.
    os.makedirs(os.path.join(packages, 'byhand'))
    os.makedirs(os.path.join(packages, 'byhand-0.1.0.dist-info'))
    written = {
        'byhand/__init__.py': '',
        'byhand-0.1.0.dist-info/METADATA': 'Metadata-Version: 2.1\nName: byhand\nVersion: 0.1.0\n',
        'byhand-0.1.0.dist-info/INSTALLER': 'pip\n',
        'byhand-0.1.0.dist-info/RECORD': (
            'byhand/__init__.py,sha256=47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU,0\n'
            'byhand-0.1.0.dist-info/METADATA,,\nbyhand-0.1.0.dist-info/INSTALLER,,\n'
            'byhand-0.1.0.dist-info/RECORD,,\n'),
    }
    for relative, content in written.items():
        with open(os.path.join(packages, relative), 'w') as file:
            file.write(content)
    assert [(item.name, item.installer) for item in store.installedDistributions(packages)] == [
        ('byhand', 'pip')]

    store.uninstall('byhand', packages)

    assert listing(packages) == []


def test_uninstalling_what_is_not_there_says_so(packages):
    os.makedirs(packages)
    with pytest.raises(store.StoreError, match='is not installed'):
        store.uninstall('nothing', packages)


def test_a_file_that_cannot_be_deleted_is_moved_aside_and_cleared_later(
        packages, wheels, monkeypatch):
    # Windows refuses to delete a DLL the running ImSwitch2 has loaded, but
    # lets it be renamed.  The update must go through; the old file goes at
    # the next purge.
    store.installWheel(makeWheel(wheels, 'rig-camera', '1.0', {
        'rig_camera/__init__.py': '', 'rig_camera/native.dll': 'old'}), packages)
    locked = True

    def rmtree(path, ignore_errors=False):
        if locked and os.path.basename(path) == '.trash':
            return  # as with a loaded DLL inside: nothing can be removed
        realRmtree(path, ignore_errors=ignore_errors)

    realRmtree = store.shutil.rmtree
    monkeypatch.setattr(store.shutil, 'rmtree', rmtree)

    store.installWheel(makeWheel(wheels, 'rig-camera', '2.0', {
        'rig_camera/__init__.py': '', 'rig_camera/native.dll': 'new'}), packages)

    with open(os.path.join(packages, 'rig_camera', 'native.dll')) as file:
        assert file.read() == 'new'
    assert os.path.isdir(os.path.join(packages, '.trash'))
    assert [item.version for item in store.installedDistributions(packages)] == ['2.0']

    locked = False
    store.purgeTrash(packages)
    assert not os.path.exists(os.path.join(packages, '.trash'))


def test_modules_in_use_are_those_this_process_imported(packages, wheels):
    installed = store.installWheel(makeWheel(wheels, 'rig-camera', '1.0', {
        'rig_camera/__init__.py': '', 'rig_other/__init__.py': ''}), packages)
    sys.modules['rig_other'] = object()
    try:
        assert store.modulesInUse(installed) == ['rig_other']
    finally:
        del sys.modules['rig_other']


# --- PyPI --------------------------------------------------------------------


class FakePyPI:
    """ Answers the three URL shapes the store asks for. """

    def __init__(self, wheelFolder):
        self.folder = wheelFolder
        self.projects = {}
        self.requested = []

    def add(self, name, version, *, requires=(), tag='py3-none-any', sdistOnly=False,
            files=None, yanked=False):
        path = makeWheel(self.folder, name, version, files, tag=tag, requires=requires)
        with open(path, 'rb') as file:
            content = file.read()
        filename = os.path.basename(path)
        entry = {
            'filename': filename if not sdistOnly else f'{name}-{version}.tar.gz',
            'packagetype': 'sdist' if sdistOnly else 'bdist_wheel',
            'url': f'https://files.example/{filename}', 'size': len(content), 'yanked': yanked,
            'digests': {'sha256': hashlib.sha256(content).hexdigest()},
        }
        project = self.projects.setdefault(store.normalizeName(name), {})
        project[version] = {'file': entry, 'requires': list(requires), 'content': content}
        return entry

    def get(self, url, progress=None):
        self.requested.append(url)
        if url.startswith('https://files.example/'):
            filename = url.rsplit('/', 1)[1]
            for project in self.projects.values():
                for release in project.values():
                    if release['file']['filename'] == filename:
                        return release['content']
        parts = url[len('https://pypi.org/pypi/'):].split('/')
        project = self.projects.get(store.normalizeName(parts[0]))
        if project is None:
            import urllib.error
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        if len(parts) == 2:
            return json.dumps({'releases': {
                version: [release['file']] for version, release in project.items()}}).encode()
        return json.dumps({'info': {'requires_dist': project[parts[1]]['requires']}}).encode()


@pytest.fixture
def pypi(wheels, monkeypatch):
    fake = FakePyPI(wheels)
    monkeypatch.setattr(store, '_get', fake.get)
    return fake


def test_the_newest_release_is_installed_with_the_requirements_imswitch_lacks(packages, pypi):
    pypi.add('vendor-sdk', '1.0')
    pypi.add('vendor-sdk', '2.0', requires=[
        'vendor-core>=1', 'json', 'never-on-this-system; sys_platform == "plan9"',
        'only-with-extra; extra == "gui"'])
    pypi.add('vendor-core', '1.5')
    pypi.add('only-with-extra', '1.0')
    steps = []

    installed, plan = store.installFromPyPI('vendor-sdk', packages, report=steps.append)

    # Requirements first; the one ImSwitch2 has (json) and those the markers
    # rule out are not fetched.
    assert [(item.name, item.version) for item in installed] == [
        ('vendor-core', '1.5'), ('vendor-sdk', '2.0')]
    assert plan.skipped == [('json', 'part of ImSwitch2')]
    assert installed[1].origin['source'] == 'pypi'
    assert not any('only_with_extra' in url or 'never' in url for url in pypi.requested)
    assert steps[0] == 'Looking up vendor-sdk on PyPI…'


def test_an_extra_that_was_asked_for_brings_its_requirements(packages, pypi):
    pypi.add('vendor-sdk', '2.0', requires=['only-with-extra; extra == "gui"'])
    pypi.add('only-with-extra', '1.0')

    installed, _plan = store.installFromPyPI('vendor-sdk[gui]', packages)

    assert sorted(item.name for item in installed) == ['only-with-extra', 'vendor-sdk']


def test_the_specifier_limits_the_version_and_the_platform_picks_the_wheel(packages, pypi):
    pypi.add('vendor-sdk', '1.4')
    pypi.add('vendor-sdk', '2.0')
    pypi.add('vendor-sdk', '3.0', tag='cp27-cp27m-win32')  # newest, but not for this Python

    assert store.planFromPyPI('vendor-sdk', packages).wheels[0].version == '2.0'
    assert store.planFromPyPI('vendor-sdk<2', packages).wheels[0].version == '1.4'


def test_a_requirement_that_is_installed_and_fits_is_kept(packages, pypi, wheels):
    pypi.add('vendor-core', '1.0')
    pypi.add('vendor-core', '1.9')
    pypi.add('vendor-sdk', '2.0', requires=['vendor-core>=1'])
    store.installFromPyPI('vendor-core==1.0', packages)

    installed, plan = store.installFromPyPI('vendor-sdk', packages)

    assert [item.name for item in installed] == ['vendor-sdk']
    assert ('vendor-core', '1.0 is installed') in plan.skipped
    # Asked for by name, it is brought to the newest release.
    installed, _plan = store.installFromPyPI('vendor-core', packages)
    assert [(item.name, item.version) for item in installed] == [('vendor-core', '1.9')]


def test_a_download_that_does_not_match_its_hash_installs_nothing(packages, pypi):
    entry = pypi.add('vendor-sdk', '2.0')
    entry['digests']['sha256'] = '0' * 64

    with pytest.raises(store.StoreError, match='does not match its SHA-256'):
        store.installFromPyPI('vendor-sdk', packages)

    assert store.installedDistributions(packages) == []


def test_refusals_say_what_the_user_can_do(packages, pypi):
    pypi.add('source-only', '1.0', sdistOnly=True)
    pypi.add('other-python', '1.0', tag='cp27-cp27m-win32')

    with pytest.raises(store.StoreError, match='is not on PyPI'):
        store.planFromPyPI('no-such-package', packages)
    with pytest.raises(store.StoreError, match='source only'):
        store.planFromPyPI('source-only', packages)
    with pytest.raises(store.StoreError, match='no wheel of other-python for Python'):
        store.planFromPyPI('other-python', packages)
    with pytest.raises(store.StoreError, match='already part of this ImSwitch2'):
        store.planFromPyPI('json', packages)
    with pytest.raises(store.StoreError, match='is not a package requirement'):
        store.planFromPyPI('two words', packages)
    with pytest.raises(store.StoreError, match='only PyPI packages'):
        store.planFromPyPI('sdk @ https://example.org/sdk.whl', packages)


def test_a_requirement_the_bundle_has_under_another_module_name_is_not_installed(
        packages, pypi):
    # The distribution `py-json-tools` installs the module `json`: the name
    # does not give it away, the downloaded wheel does.
    pypi.add('py-json-tools', '1.0', files={'json/__init__.py': ''})
    pypi.add('vendor-sdk', '2.0', requires=['py-json-tools'])

    installed, plan = store.installFromPyPI('vendor-sdk', packages)

    assert [item.name for item in installed] == ['vendor-sdk']
    assert ('py-json-tools', 'part of ImSwitch2') in plan.skipped


def test_the_startup_hook_clears_what_was_moved_aside(tmp_path):
    from imswitch.imcommon.model.userpackages import addUserPackagesFolder

    folder = tmp_path / 'python_packages'
    (folder / '.trash' / 'abc').mkdir(parents=True)
    (folder / '.trash' / 'abc' / 'old.dll').write_text('old')
    before = list(sys.path)
    try:
        report = addUserPackagesFolder(str(folder), frozen=True)
    finally:
        sys.path[:] = before
    assert report.added and report.packages == []
    assert not (folder / '.trash').exists()
