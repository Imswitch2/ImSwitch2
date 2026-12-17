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
