"""Setup files are UTF-8 whatever the computer's locale: the Config Studio
writes them as UTF-8, and a Windows PC reading them as cp1252 misread or
refused non-ASCII names."""

import json
import os
import subprocess
import sys
import textwrap


SETUP = {
    "lasers": {
        "561 nm – Cobolt": {"managerName": "MockLaserManager", "valueRangeMin": 0,
                            "valueRangeMax": 100, "wavelength": 561},
    },
    "availableWidgets": ["Laser"],
}


def test_a_utf8_setup_loads_and_saves_under_a_non_utf8_locale(tmp_path):
    folder = tmp_path / "setups"
    folder.mkdir()
    with open(folder / "rig.json", "w", encoding="utf-8") as fh:  # as the Config Studio
        json.dump(SETUP, fh, indent=2, ensure_ascii=False)
    code = textwrap.dedent(f"""
        import locale
        assert locale.getpreferredencoding(False).lower() not in ('utf-8', 'utf8')
        from imswitch.imcontrol.model import configfiletools
        from imswitch.imcontrol.model.Options import Options
        from imswitch.imcontrol.view.guitools.ViewSetupInfo import ViewSetupInfo
        o = Options(setupFileName='rig.json', setupFolder={str(folder)!r})
        s = configfiletools.loadSetupInfo(o, ViewSetupInfo)
        configfiletools.saveSetupInfo(o, s)
        s = configfiletools.loadSetupInfo(o, ViewSetupInfo)
        print(ascii(list(s.lasers)))
    """)
    # LC_ALL=C without UTF-8 coercion: the Linux stand-in for a cp1252 Windows.
    env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0",
               PYTHONUTF8="0", HOME=str(tmp_path / "home"))
    proc = subprocess.run([sys.executable, "-X", "utf8=0", "-c", code], env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=240)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert proc.stdout.strip().splitlines()[-1] == ascii(list(SETUP["lasers"]))
