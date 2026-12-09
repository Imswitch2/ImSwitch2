"""User-supplied standalone analysis panels (not result processors).

AnalysisTool has deliberately no Qt dependency at import time. Plugins return a
QWidget from make_widget when the user opens their panel. This plugin category
has no apply(), result selection, workflow step or generic Run button.
"""
from __future__ import annotations


class AnalysisTool:
    """Base class for a loadable, independent ImProcess analysis panel."""

    id: str = ""
    name: str = ""
    category: str = "Other"

    def make_widget(self, parent):
        """Build the panel QWidget. Called on the GUI thread when opened."""
        raise NotImplementedError


_USER_ANALYSIS_TOOLS: dict[str, type[AnalysisTool]] = {}


def available_user_analysis_tools() -> dict[str, type[AnalysisTool]]:
    """Return registered user tool classes without constructing their widgets."""
    return dict(_USER_ANALYSIS_TOOLS)


def get_user_analysis_tool(tool_id: str) -> type[AnalysisTool]:
    return _USER_ANALYSIS_TOOLS[tool_id]


def replace_user_analysis_tools(classes: dict[str, type[AnalysisTool]]) -> None:
    """Replace the complete discovery snapshot; removed plugins disappear."""
    global _USER_ANALYSIS_TOOLS
    _USER_ANALYSIS_TOOLS = dict(classes)


def clear_user_analysis_tools() -> None:
    _USER_ANALYSIS_TOOLS.clear()
