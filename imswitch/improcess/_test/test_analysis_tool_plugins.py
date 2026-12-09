"""Standalone user AnalysisTool discovery, registration and runtime descriptors."""

import textwrap

import pytest

from imswitch.improcess.model.analysis_tools import available_user_analysis_tools
from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs
from imswitch.improcess.plugins.user_plugins import (
    clear_user_plugins,
    discover_plugins,
    load_user_plugins,
)


@pytest.fixture(autouse=True)
def _clean():
    clear_user_plugins()
    yield
    clear_user_plugins()


def _tool_source(tool_id="user.example-tool"):
    return textwrap.dedent(f'''
        from imswitch.improcess.model.analysis_tools import AnalysisTool
        class ExampleTool(AnalysisTool):
            id = {tool_id!r}
            name = "Example analysis"
            category = "User"
            def make_widget(self, parent):
                return parent
    ''')


def test_analysis_tool_only_file_is_valid_and_runtime_loadable(tmp_path):
    (tmp_path / "example.py").write_text(_tool_source(), encoding="utf-8")
    found = discover_plugins(str(tmp_path))
    assert list(found.analysis_tools) == ["user.example-tool"]
    assert not found.processors and not found.reconstructors and not found.errors

    loaded = load_user_plugins(str(tmp_path))
    assert loaded.analysis_tools == ["user.example-tool"]
    assert "user.example-tool" in loaded.ids
    assert not loaded.errors
    specs = runtime_analysis_tool_specs(origin="user")
    spec = specs["user.example-tool"]
    assert spec.title == "Example analysis"
    assert spec.category == "User"
    assert spec.widget_kind == "analysis-tool"
    assert spec.processor_id is None
    assert spec.attribute.startswith("runtimeAnalysisWidget_")
    assert "user.example-tool" not in runtime_analysis_tool_specs(origin="builtin")


def test_analysis_tool_is_removed_on_reload(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(_tool_source(), encoding="utf-8")
    load_user_plugins(str(tmp_path))
    assert "user.example-tool" in available_user_analysis_tools()
    path.unlink()
    loaded = load_user_plugins(str(tmp_path))
    assert loaded.analysis_tools == []
    assert "user.example-tool" not in runtime_analysis_tool_specs()


def test_analysis_tool_cannot_shadow_builtin_panel(tmp_path):
    (tmp_path / "example.py").write_text(_tool_source("graph"), encoding="utf-8")
    loaded = load_user_plugins(str(tmp_path))
    assert not loaded.analysis_tools
    assert any("conflicts" in item.message for item in loaded.errors)
    assert runtime_analysis_tool_specs()["graph"].widget_kind == "graph"


def test_two_tools_from_same_file_have_independent_ids(tmp_path):
    source = _tool_source() + textwrap.dedent('''
        class AnotherTool(AnalysisTool):
            id = "user.second-tool"
            name = "Another"
            def make_widget(self, parent):
                return parent
    ''')
    (tmp_path / "example.py").write_text(source, encoding="utf-8")
    loaded = load_user_plugins(str(tmp_path))
    assert set(loaded.analysis_tools) == {"user.example-tool", "user.second-tool"}
