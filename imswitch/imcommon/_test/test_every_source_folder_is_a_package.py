"""A folder of modules without ``__init__.py`` imports from a source checkout
(as a namespace package) but is left out of the wheel and of the bundle."""
from pathlib import Path

import imswitch

ROOT = Path(imswitch.__file__).resolve().parent
#: Not packages on purpose: shipped data that happens to be Python.
DATA_FOLDERS = ('_data',)
#: Test folders are collected by path and are not imported by the application.
TEST_FOLDERS = ('_test', 'tests')


def test_every_folder_with_modules_has_an_init_file():
    missing = []
    for folder in sorted({path.parent for path in ROOT.rglob('*.py')}):
        relative = folder.relative_to(ROOT)
        if relative.parts and relative.parts[0] in DATA_FOLDERS:
            continue
        if '__pycache__' in relative.parts or set(relative.parts) & set(TEST_FOLDERS):
            continue
        if not (folder / '__init__.py').is_file():
            missing.append(str(relative))
    assert missing == []
