"""Which installed packages a Python step's code imports, with their versions.

A Python step is recorded with its code, so a replay runs the same text --
but ``from skimage import filters`` then means whatever scikit-image is
installed. The step's environment names the distribution behind every
top-level import, with its version, so a replay on another installation
warns when one changed. Read statically (``ast``): nothing is imported, and
an import inside a function or behind a condition counts too. The standard
library and ImSwitch itself are left out.
"""

from __future__ import annotations

import ast
import sys

__all__ = ["imported_distributions", "imported_modules"]


def imported_modules(code: str) -> set[str]:
    """Top-level module names ``code`` imports (absolute imports only)."""
    try:
        tree = ast.parse(str(code or ""))
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names.add(node.module.split(".")[0])
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    return {name for name in names if name not in stdlib and name != "imswitch" and not name.startswith("_")}


def imported_distributions(code: str) -> dict[str, str]:
    """``{distribution: version}`` for the modules ``code`` imports; a module no
    installed distribution provides is listed under its own name as
    ``"not installed"``."""
    from importlib.metadata import packages_distributions

    from imswitch.imcommon.model.tool_environment import distribution_version

    try:
        provided = packages_distributions()
    except Exception:  # noqa: BLE001 - metadata of a broken environment must not fail the run
        provided = {}
    out: dict[str, str] = {}
    for module in sorted(imported_modules(code)):
        distributions = provided.get(module) or []
        if not distributions:
            # Some installations lack the metadata packages_distributions reads;
            # most distributions are named like their module.
            out[module] = distribution_version(module) or "not installed"
            continue
        for distribution in sorted(set(distributions)):
            out[distribution] = distribution_version(distribution) or "not installed"
    return out
