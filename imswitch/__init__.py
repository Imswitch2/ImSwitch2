__version__ = '0.4.0rc2'

#: PyPI distribution name.  The import package stays ``imswitch``; only the
#: distribution is renamed, because ``ImSwitch`` on PyPI is the upstream
#: project, and asking pip for the old name installs *that* over this package.
#: ``test_distribution_identity.py`` fails if this value and setup.cfg drift
#: apart, and if an install hint or a plugin dependency uses the old name.
__distname__ = 'imswitch2'

#: GitHub "owner/repo" of this project, for links and the bundle update check.
__github_repo__ = 'Imswitch2/Imswitch2'


def _preload_system_msvc_runtime():
    # PyQt5 bundles MSVC runtime 14.26; if Qt loads it first, torch's c10.dll
    # fails with WinError 1114. The newer system runtime serves both.
    import importlib.util
    import os
    import sys

    if sys.platform != 'win32' or importlib.util.find_spec('torch') is None:
        return
    import ctypes

    system32 = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32')
    for name in ('vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll'):
        path = os.path.join(system32, name)
        if os.path.isfile(path):
            try:
                ctypes.WinDLL(path)
            except OSError:
                pass


_preload_system_msvc_runtime()


# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
