"""imcontrol_options.json is written at every start and read by a second
ImSwitch or the Config Studio at any time: it is never seen empty, and one
that cannot be read does not stop Hardware Control from starting."""

import json

import pytest

from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model.Options import Options


@pytest.fixture
def optionsFile(tmp_path, monkeypatch):
    path = tmp_path / "imcontrol_options.json"
    monkeypatch.setattr(configfiletools, "_optionsFilePath", str(path))
    monkeypatch.setattr(configfiletools, "_options", None)
    monkeypatch.setattr(configfiletools, "_setupForThisRun", None)
    return path


def test_a_reader_never_sees_the_options_file_empty(optionsFile, monkeypatch):
    optionsFile.write_text(Options(setupFileName="rig.json").to_json(indent=4))
    seen = []
    original = Options.to_json

    def toJsonWhileAnotherProcessReads(self, *args, **kwargs):
        seen.append(optionsFile.read_text())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Options, "to_json", toJsonWhileAnotherProcessReads)
    configfiletools.saveOptions(Options(setupFileName="other.json"))

    assert seen and all(text for text in seen)
    assert json.loads(optionsFile.read_text())["setupFileName"] == "other.json"
    assert [p.name for p in optionsFile.parent.iterdir()] == [optionsFile.name]


def test_unchanged_options_are_not_rewritten(optionsFile):
    configfiletools.saveOptions(Options(setupFileName="rig.json"))
    stamp = optionsFile.stat().st_mtime_ns
    inode = optionsFile.stat().st_ino

    configfiletools.saveOptions(Options(setupFileName="rig.json"))

    assert (optionsFile.stat().st_mtime_ns, optionsFile.stat().st_ino) == (stamp, inode)


@pytest.mark.parametrize("broken", ["", '{"setupFileName": "rig.j', "[]"])
def test_an_unreadable_options_file_counts_as_missing_and_is_kept_aside(optionsFile, broken):
    optionsFile.write_text(broken)

    options, didNotExist = configfiletools.loadOptions()

    assert didNotExist  # the setup picker comes up
    assert isinstance(options, Options)
    bad = optionsFile.parent / (optionsFile.name + ".bad")
    assert bad.read_text() == broken
