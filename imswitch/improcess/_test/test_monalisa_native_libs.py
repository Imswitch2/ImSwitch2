"""The classic MoNaLISA DLLs are an optional download (native_libs): looked
for in IMSWITCH_MONALISA_DLL_DIR, the user folder, then the package; fetched
or installed only on request, checked file by file, never half-installed."""
import io
import zipfile
from pathlib import Path

import pytest

from imswitch.improcess.reconstructors.monalisa import native_libs as nl

# Stand-in files: the real ones are 68 MB. The pinned table is swapped for
# one that matches them, so the checks run for real.
FAKE = {name: (name.encode() * 7) for name in nl.FILES}


@pytest.fixture
def fake_files(monkeypatch, tmp_path):
    import hashlib
    monkeypatch.setattr(nl, 'FILES', {name: (hashlib.sha256(data).hexdigest(), len(data))
                                      for name, data in FAKE.items()})
    monkeypatch.setattr(nl, 'user_dir', lambda: tmp_path / 'user' / 'libs' / 'monalisa')
    monkeypatch.setattr(nl, 'packaged_dir', lambda: tmp_path / 'package' / 'libs')
    monkeypatch.delenv(nl.ENV_VAR, raising=False)
    return tmp_path


def _folder(path, files=FAKE):
    path.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (path / name).write_bytes(data)
    return path


def test_the_pinned_table_names_the_five_files_with_their_sizes():
    assert set(nl.FILES) == {'cudart64_90.dll', 'opencv_core340.dll', 'opencv_imgproc340.dll',
                             'opencv_imgcodecs340.dll', 'GPU_acc_recon.dll'}
    assert sum(size for _sha, size in nl.FILES.values()) == 67900928
    assert all(len(sha) == 64 for sha, _size in nl.FILES.values())
    assert nl.UPSTREAM_COMMIT in nl.UPSTREAM_URL and '{name}' in nl.UPSTREAM_URL


def test_the_first_complete_folder_wins(fake_files, monkeypatch):
    assert nl.find() is None
    packaged = _folder(fake_files / 'package' / 'libs')
    assert nl.find() == packaged
    user = _folder(nl.user_dir())
    assert nl.find() == user
    own = _folder(fake_files / 'own')
    monkeypatch.setenv(nl.ENV_VAR, str(own))
    assert nl.find() == own
    (own / 'GPU_acc_recon.dll').unlink()           # incomplete: skipped
    assert nl.find() == user


def test_install_from_a_folder_or_a_zip_puts_the_five_in_the_user_folder(fake_files):
    source = _folder(fake_files / 'old-install')
    assert nl.install(source) == nl.user_dir() and nl.complete(nl.user_dir())
    for name in nl.FILES:
        (nl.user_dir() / name).unlink()
    archive = fake_files / 'dlls.zip'
    with zipfile.ZipFile(archive, 'w') as zf:
        for name, data in FAKE.items():
            zf.writestr(f'some/folder/{name}', data)
        zf.writestr('../../evil.dll', b'x')         # never extracted
        zf.writestr('readme.txt', b'x')
    nl.install(archive)
    assert sorted(p.name for p in nl.user_dir().iterdir()) == sorted(nl.FILES)
    assert not (fake_files / 'evil.dll').exists()


def test_a_wrong_or_missing_file_installs_nothing(fake_files):
    bad = dict(FAKE, **{'GPU_acc_recon.dll': b'not the dll'})
    with pytest.raises(nl.MissingNativeLibs, match='not the expected file'):
        nl.install(_folder(fake_files / 'bad', bad))
    assert not any(nl.user_dir().glob('*.dll'))
    short = {k: v for k, v in FAKE.items() if k != 'cudart64_90.dll'}
    with pytest.raises(nl.MissingNativeLibs, match='lacks cudart64_90.dll'):
        nl.install(_folder(fake_files / 'short', short))
    assert not list(nl.user_dir().glob('.staging-*'))   # staging cleaned up


def test_fetch_downloads_each_file_from_the_pinned_url_and_checks_it(fake_files):
    asked = []

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(url, timeout):
        asked.append(url)
        return _Response(FAKE[url.rsplit('/', 1)[1]])

    assert nl.fetch(opener=opener) == nl.user_dir() and nl.complete(nl.user_dir())
    assert sorted(asked) == sorted(nl.UPSTREAM_URL.format(name=n) for n in nl.FILES)

    def tampered(url, timeout):
        return _Response(b'tampered')

    for name in nl.FILES:
        (nl.user_dir() / name).unlink()
    with pytest.raises(nl.MissingNativeLibs, match='not the expected file'):
        nl.fetch(opener=tampered)
    assert not any(nl.user_dir().glob('*.dll'))


def test_a_second_fetch_downloads_nothing_and_keeps_files_in_use(fake_files):
    _folder(nl.user_dir())

    def opener(url, timeout):
        raise AssertionError('nothing should be downloaded')
    assert nl.fetch(opener=opener) == nl.user_dir()


def test_a_failed_download_says_what_to_do_and_installs_nothing(fake_files):
    import urllib.error

    def offline(url, timeout):
        raise urllib.error.URLError('no route to host')
    with pytest.raises(nl.MissingNativeLibs) as caught:
        nl.fetch(opener=offline)
    message = str(caught.value)
    assert 'Could not download' in message and nl.UPSTREAM_URL.split('{')[0] in message
    assert 'HTTPS_PROXY' in message and 'install --from' in message
    assert not any(nl.user_dir().glob('*.dll'))


def test_a_download_is_read_only_one_byte_past_its_size(fake_files):
    class _Endless(io.RawIOBase):
        read_bytes = 0

        def readable(self):
            return True

        def read(self, n=-1):
            _Endless.read_bytes += n
            return b'x' * n

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False
    with pytest.raises(nl.MissingNativeLibs, match='not the expected file'):
        nl.fetch(opener=lambda url, timeout: _Endless())
    assert _Endless.read_bytes == len(FAKE['cudart64_90.dll']) + 1


def test_a_zip_member_of_the_wrong_size_is_skipped(fake_files):
    archive = fake_files / 'dlls.zip'
    with zipfile.ZipFile(archive, 'w') as zf:
        zf.writestr('a/GPU_acc_recon.dll', b'x' * 10_000)      # same name, wrong size
        for name, data in FAKE.items():
            zf.writestr(f'b/{name}', data)
    nl.install(archive)
    assert nl.complete(nl.user_dir())
    with zipfile.ZipFile(archive, 'w') as zf:
        zf.writestr('GPU_acc_recon.dll', b'x' * 10_000)
    with pytest.raises(nl.MissingNativeLibs, match='by name and size'):
        nl.install(archive, fake_files / 'elsewhere')


def test_legacy_dll_stops_before_localization_without_the_dlls(monkeypatch):
    from types import SimpleNamespace

    from imswitch.improcess.reconstructors.monalisa.reconstructor import (
        PRESET_LEGACY, MonalisaReconstructor)

    def missing():
        raise nl.MissingNativeLibs(nl.how_to_get())
    monkeypatch.setattr(nl, 'require', missing)
    reconstructor = MonalisaReconstructor()
    monkeypatch.setattr(reconstructor, 'localize', lambda *a, **k: pytest.fail('localized'))
    with pytest.raises(nl.MissingNativeLibs, match='fetch'):
        reconstructor.process(SimpleNamespace(name='raw'), {'preset': PRESET_LEGACY})


def test_without_the_dlls_loading_says_how_to_get_them(fake_files, monkeypatch):
    monkeypatch.setattr(nl.os, 'name', 'nt')
    with pytest.raises(nl.MissingNativeLibs, match='imswitch-monalisa-dlls fetch'):
        nl.load()
    assert 'fetch' in nl.availability()


def test_status_command_reports_and_exits_by_whether_they_are_there(fake_files, capsys):
    assert nl.main(['status']) == 1
    assert 'not installed' in capsys.readouterr().out
    _folder(nl.user_dir())
    assert nl.main(['status']) == 0
    assert 'Found in' in capsys.readouterr().out
    assert nl.main(['install', '--from', str(fake_files / 'nowhere')]) == 2


def test_the_real_dlls_are_no_longer_tracked_or_packaged():
    # By git and MANIFEST.in, not by the folder: a developer may keep a copy
    # there (it is still searched, and .gitignore hides it).
    import subprocess
    root = Path(__file__).resolve().parents[3]
    try:
        tracked = subprocess.run(
            ['git', 'ls-files', 'imswitch/_data/libs'], cwd=root, check=True,
            capture_output=True, text=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('not a git checkout')
    assert not [name for name in tracked if name.lower().endswith('.dll')]
    assert 'recursive-exclude imswitch/_data/libs *.dll' in (root / 'MANIFEST.in').read_text()
