"""Every third-party package that ImSwitch imports at module level is declared.

Walks the package's modules (tests excluded) for ``import`` statements at
module level -- not those inside a function, ``try`` or ``if``, which are
optional and load on demand -- maps each top-level module to the distribution that provides it
in this environment (``importlib.metadata.packages_distributions``), and
reports the ones that are neither in ``install_requires`` nor the standard
library nor imswitch itself.

A package that arrives only as another package's dependency (napari brings
pandas, for instance) is still reported: ImSwitch imports it, so ImSwitch
declares it. Run from the repository root::

    python tools/check_declared_imports.py          # exit 1 when one is missing
"""
from __future__ import annotations

import ast
import configparser
import re
import sys
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: Optional packages that these files import at module level (outside any
#: ``try``), each reached only through a lazy import of the file: module ->
#: the files allowed to. Anywhere else the import is reported. A test checks
#: that every entry is still needed.
OPTIONAL_AT_MODULE_LEVEL = {
    # the 'hardware' extra; drivers loaded only by the managers that use them
    'pyvisa': {'imswitch/imcontrol/model/interfaces/RS232Driver.py',
               'imswitch/imcontrol/model/lantzdrivers/cobolt/cobolt0601.py'},
    'slmcore': {'imswitch/imcontrol/controller/controllers/slm_host_bridge.py'},
    # the optional denoiser; Denoiser imports UNet inside a function
    'torch': {'imswitch/improcess/model/UNet.py', 'imswitch/improcess/model/UNetRCAN.py',
              'imswitch/improcess/model/unet_layers.py'},
}


#: Modules whose distribution this environment's metadata does not name
#: (editable or vendor builds): module -> distribution.
ALIASES = {'PyQt5': 'PyQt5', 'sip': 'PyQt5', 'skimage': 'scikit-image'}


def _norm(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def declared() -> set:
    config = configparser.ConfigParser()
    config.read(REPO / 'setup.cfg')
    names = set()
    for line in config['options']['install_requires'].splitlines():
        line = line.split('#')[0].strip()
        if line:
            names.add(_norm(re.split(r'[<>=!;\[ ]', line, maxsplit=1)[0]))
    return names


def module_level_imports():
    """Top-level module -> the files (repository paths) that import it at
    module level, outside any ``try`` or ``if``."""
    found = {}
    for path in sorted((REPO / 'imswitch').rglob('*.py')):
        rel = path.relative_to(REPO).as_posix()
        if '/_test/' in rel or path.name.startswith('test_') or '/interfaces/pipython/' in rel:
            continue
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for name in names:
                found.setdefault(name.split('.')[0], set()).add(rel)
    return found


def missing():
    stdlib = set(getattr(sys, 'stdlib_module_names', ()))
    providers = metadata.packages_distributions()
    have = declared()
    out = {}
    for module, files in module_level_imports().items():
        if module in stdlib or module == 'imswitch' or module.startswith('_'):
            continue
        files = files - OPTIONAL_AT_MODULE_LEVEL.get(module, set())
        if not files:
            continue
        dists = [ALIASES[module]] if module in ALIASES else (providers.get(module) or [module])
        if not any(_norm(d) in have for d in dists):
            out[module] = (sorted(set(dists)), min(files))
    return out


def unneeded_exemptions():
    """(module, file) pairs of OPTIONAL_AT_MODULE_LEVEL that no longer import
    the module at module level."""
    found = module_level_imports()
    return sorted((module, path) for module, paths in OPTIONAL_AT_MODULE_LEVEL.items()
                  for path in paths if path not in found.get(module, set()))


def main() -> int:
    gaps = missing()
    for module, (dists, where) in sorted(gaps.items()):
        print(f'{module} (distribution {", ".join(dists)}) is imported at module level in '
              f'{where} but not in install_requires')
    return 1 if gaps else 0


if __name__ == '__main__':
    sys.exit(main())
