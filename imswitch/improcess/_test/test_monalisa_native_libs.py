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
    assert not list(nl.user_dir().parent.glob('.monalisa-dlls-*'))   # staging cleaned up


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


def test_the_real_dlls_are_no_longer_in_the_package():
    from imswitch.imcommon.model import dirtools
    assert not list(Path(dirtools.DataFileDirs.Libs).glob('*.dll'))
