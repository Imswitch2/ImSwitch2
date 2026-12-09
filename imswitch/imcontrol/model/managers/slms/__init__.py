"""SLM managers, resolved by name (``managerName`` in the setup file).

The file has to exist: without it this folder is not a regular package, so
neither the wheel (``packages = find:``) nor the PyInstaller bundle contains
the managers, and they only resolve from a source checkout.
"""
