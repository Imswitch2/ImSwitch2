"""A Python step records the packages its code imports, so a replay elsewhere says which changed."""

import numpy as np

from imswitch.improcess.model import provenance as prov
from imswitch.improcess.model.methods_report import methods_report
from imswitch.improcess.processors.python_step.imports import imported_distributions, imported_modules
from imswitch.improcess.processors.python_step.processor import PythonStepProcessor

CODE = """
import numpy as np
from scipy import ndimage
import os, json
from . import local_thing
def later():
    import imswitch.imcommon
    import not_a_real_module_xyz
"""


def test_the_codes_imports_are_read_without_importing_them():
    assert imported_modules(CODE) == {"numpy", "scipy", "not_a_real_module_xyz"}
    assert imported_modules("this is not python") == set()


def test_each_import_is_named_by_its_distribution_and_version():
    found = imported_distributions(CODE)
    assert found["numpy"] == np.__version__ and found["scipy"]
    assert found["not_a_real_module_xyz"] == "not installed"


def test_the_node_records_them_and_a_methods_report_pins_them():
    processor = PythonStepProcessor()
    environment = prov.tool_environment_of(processor, {"code": CODE})
    assert environment["extra"]["python.import.numpy"] == np.__version__
    graph = {"nodes": {"n": {"op": "process", "plugin_id": "python", "label": "Python step",
                             "params": {"code": CODE}, "environment": environment}}}
    report = methods_report(graph, "n")
    assert f"numpy=={np.__version__}" in report.requirements()


def test_a_changed_numpy_is_named_on_replay():
    processor = PythonStepProcessor()
    node = {"params": {"code": "import numpy"},
            "environment": prov.tool_environment_of(processor, {"code": "import numpy"})}
    node["environment"]["extra"]["python.import.numpy"] = "0.0.1"
    assert any("python.import.numpy: '0.0.1' then" in line for line in prov.environment_drift_of(node, processor))


def test_the_np_the_step_supplies_is_recorded_as_numpy():
    assert imported_modules("out = np.zeros(3)") == {"numpy"}
    assert imported_modules("import numpy as np\nout = np.zeros(3)") == {"numpy"}
    assert imported_modules("out = data * 2") == set()
    assert imported_modules("np = 3\nout = np + 1") == set()           # the code's own np is not numpy
    assert imported_modules("from scipy import ndimage as np\nnp.label") == {"scipy"}
    env = PythonStepProcessor().tool_environment({"code": "out = np.zeros(3)"})
    assert env == {"python.import.numpy": np.__version__}


def test_the_distribution_map_is_read_once_per_process(monkeypatch):
    import importlib.metadata as metadata

    from imswitch.improcess.processors.python_step import imports

    reads = []
    real = metadata.packages_distributions
    monkeypatch.setattr(metadata, "packages_distributions", lambda: (reads.append(1), real())[1])
    imports.clear_distribution_cache()
    try:
        for _ in range(4):
            imported_distributions(CODE)
            PythonStepProcessor().tool_environment({"code": CODE})
        assert len(reads) == 1
        imports.clear_distribution_cache()
        imported_distributions(CODE)
        assert len(reads) == 2
    finally:
        imports.clear_distribution_cache()


def test_a_namespace_shared_by_distributions_pins_the_one_named_like_the_module(monkeypatch):
    from imswitch.improcess.processors.python_step import imports

    monkeypatch.setattr(imports, "_distribution_map", lambda: {
        "PyQt5": ("PyQt5", "PyQt5-Qt5", "PyQt5-sip"), "google": ("protobuf", "google-auth")})
    found = imported_distributions("from PyQt5 import QtWidgets\nimport google.protobuf")
    assert set(found) == {"PyQt5", "protobuf", "google-auth"}          # PyQt5 alone; google: none is named google
    assert imports.ambiguous_modules("from PyQt5 import QtWidgets\nimport google") == {
        "google": ["google-auth", "protobuf"]}
    env = PythonStepProcessor().tool_environment({"code": "import google"})
    assert env["python.module.google"] == "provided by google-auth, protobuf (not told apart)"
    assert "python.import.protobuf" in env and "python.import.google-auth" in env
