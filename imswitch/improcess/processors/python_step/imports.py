"""Which installed packages a Python step's code imports, with their versions.

A Python step is recorded with its code, so a replay runs the same text --
but ``from skimage import filters`` then means whatever scikit-image is
installed. The step's environment names the distribution behind every
top-level import, with its version, so a replay on another installation
warns when one changed. Read statically (``ast``): nothing is imported, and
an import inside a function or behind a condition counts too. The standard
library and ImSwitch itself are left out. ``np``, which the step supplies, counts
as an import of numpy when the code does not import it itself.
"""

from __future__ import annotations

import ast
import functools
import re
import sys

__all__ = ["ambiguous_modules", "clear_distribution_cache", "imported_distributions", "imported_modules"]


def _binds_np(tree: ast.AST) -> bool:
    """Whether the code itself binds the name ``np`` (an import, an assignment, a def)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (alias.asname or alias.name.split(".")[0]) == "np" for alias in node.names):
            return True
        if isinstance(node, ast.Name) and node.id == "np" and isinstance(node.ctx, (ast.Store, ast.Del)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and node.name == "np":
            return True
    return False


def imported_modules(code: str) -> set[str]:
    """Top-level module names ``code`` imports (absolute imports only), plus
    ``numpy`` when the code uses the ``np`` the step supplies without importing it."""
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
    if not _binds_np(tree) and any(isinstance(n, ast.Name) and n.id == "np" for n in ast.walk(tree)):
        names.add("numpy")          # the step's namespace provides np
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    return {name for name in names if name not in stdlib and name != "imswitch" and not name.startswith("_")}


@functools.lru_cache(maxsize=1)
def _distribution_map() -> dict[str, tuple[str, ...]]:
    """``{top-level module: distributions}`` of the installed environment, read once per
    process (reading every installed distribution's metadata takes seconds)."""
    from importlib.metadata import packages_distributions

    try:
        return {module: tuple(distributions) for module, distributions in packages_distributions().items()}
    except Exception:  # noqa: BLE001 - metadata of a broken environment must not fail the run
        return {}


def clear_distribution_cache() -> None:
    """Read the installed distributions again on the next lookup (after an install; tests)."""
    _distribution_map.cache_clear()


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def _resolve(code: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """``({distribution: version}, {module: [distributions]})``: the second says which
    modules several distributions provide and none is named like (all are listed)."""
    from imswitch.imcommon.model.tool_environment import distribution_version

    provided = _distribution_map()
    out: dict[str, str] = {}
    ambiguous: dict[str, list[str]] = {}
    for module in sorted(imported_modules(code)):
        distributions = sorted(set(provided.get(module) or ()))
        if not distributions:
            # Some installations lack the metadata packages_distributions reads;
            # most distributions are named like their module.
            out[module] = distribution_version(module) or "not installed"
            continue
        if len(distributions) > 1:
            # PyQt5 shares its namespace with PyQt5-Qt5 and PyQt5-sip: the one named like the module is the package.
            named = [d for d in distributions if _normalized(d) == _normalized(module)]
            if named:
                distributions = named
            else:
                ambiguous[module] = distributions
        for distribution in distributions:
            out[distribution] = distribution_version(distribution) or "not installed"
    return out, ambiguous


def imported_distributions(code: str) -> dict[str, str]:
    """``{distribution: version}`` for the modules ``code`` imports; a module no
    installed distribution provides is listed under its own name as
    ``"not installed"``. A module several distributions provide is named by the
    distribution called like it; when none is, every one is listed
    (:func:`ambiguous_modules` says which modules)."""
    return _resolve(code)[0]


def ambiguous_modules(code: str) -> dict[str, list[str]]:
    """``{module: [distributions]}`` for imports that several distributions provide
    and none of them is named like the module (every one is then pinned)."""
    return _resolve(code)[1]
