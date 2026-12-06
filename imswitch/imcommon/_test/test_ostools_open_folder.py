import subprocess
import sys

import pytest

from imswitch.imcommon.model import ostools


def test_a_failing_opener_is_reported_as_ostools_error(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')

    def opener_fails(command):
        raise subprocess.CalledProcessError(3, command)

    monkeypatch.setattr(subprocess, 'check_call', opener_fails)
    with pytest.raises(ostools.OSToolsError):
        ostools.openFolderInOS('/nonexistent')


def test_a_missing_opener_is_reported_as_ostools_error(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')

    def opener_missing(command):
        raise FileNotFoundError('xdg-open')

    monkeypatch.setattr(subprocess, 'check_call', opener_missing)
    with pytest.raises(ostools.OSToolsError):
        ostools.openFolderInOS('/nonexistent')
