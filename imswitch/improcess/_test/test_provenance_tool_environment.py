"""A processor that hands work to other software records that software.

Its node carries the environment (versions of the declared packages, Python,
extras such as a solver) and the digests of what went in and came out; a
replay warns when the environment changed.
"""

import numpy as np

from imswitch.imcommon.model import tool_environment
from imswitch.improcess.model import provenance as prov
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.processors.base import Processor, normalize_processor_output
from imswitch.improcess.workflows import replay


class _External(Processor):
    name = "External"
    id = "t.external"
    category = "Test"
    tool_packages = ("numpy",)

    @classmethod
    def default_params(cls):
        return {"gain": 2.0}

    @staticmethod
    def tool_environment():
        return {"solver": "CBC 2.10"}

    @property
    def applies_to(self):
        return lambda result: True

    def make_param_widget(self, parent):  # pragma: no cover
        raise AssertionError

    def apply(self, result, params):
        return ArrayProcessingResult(name="out", data=np.asarray(result.data) * params["gain"],
                                     axis_labels=list(result.axis_labels))


class _Plain(_External):
    id = "t.plain"
    tool_packages = ()
    tool_environment = None


def _source():
    return ArrayProcessingResult(name="src", data=np.arange(16, dtype=np.float32).reshape(4, 4),
                                 axis_labels=["Y", "X"])


def _run(processor, source, params=None):
    params = dict(processor.default_params(), **(params or {}))
    (out,) = normalize_processor_output(processor.apply(source, params), source, processor, params, ())
    return out


def test_a_tool_using_step_records_its_environment_and_the_digests_of_its_data():
    source = _source()
    out = _run(_External(), source)
    node = prov.output_node(out)
    assert node["environment"]["packages"] == {"numpy": np.__version__}
    assert node["environment"]["extra"] == {"solver": "CBC 2.10"}
    assert node["digests"]["inputs"] == [tool_environment.array_digest(source.data)]
    assert node["digests"]["outputs"] == {"out": tool_environment.array_digest(out.data)}
    assert node["replayable"] is True


def test_a_plain_step_records_neither():
    node = prov.output_node(_run(_Plain(), _source()))
    assert "environment" not in node and "digests" not in node


def test_a_failing_tool_environment_is_noted_not_raised():
    class Broken(_External):
        id = "t.broken"

        @staticmethod
        def tool_environment():
            raise RuntimeError("solver not found")

    node = prov.output_node(_run(Broken(), _source()))
    assert "solver not found" in node["environment"]["extra"]["error"]


def test_the_environment_survives_a_save_and_a_reload(tmp_path):
    from imswitch.improcess.model.provenance_io import read_provenance

    out = _run(_External(), _source())
    receipt = out.save(tmp_path / "out.h5", "hdf5")
    graph = read_provenance(receipt.primary).graph
    node = graph["nodes"][graph["output"]["node"]]
    assert node["environment"]["extra"] == {"solver": "CBC 2.10"}
    assert node["digests"]["outputs"]["out"] == tool_environment.array_digest(out.data)


def test_replay_warns_when_the_tools_version_changed(monkeypatch):
    node = prov.output_node(_run(_External(), _source()))
    monkeypatch.setattr(tool_environment, "distribution_version", lambda name: "0.0.1-other")
    warnings = []
    replay._decode(node, _External(), warnings, "step 1")
    assert any("the software it uses changed: numpy:" in line and "0.0.1-other now" in line for line in warnings)


def test_replay_is_quiet_when_nothing_changed():
    node = prov.output_node(_run(_External(), _source()))
    warnings = []
    replay._decode(node, _External(), warnings, "step 1")
    assert warnings == []


class _PerRun(_External):
    """An environment that names what this run's parameters chose."""

    id = "t.per-run"

    def tool_environment(self, params):
        return {"function": params["which"]}

    @classmethod
    def default_params(cls):
        return {"gain": 2.0, "which": "a"}


def test_an_environment_may_depend_on_the_runs_parameters():
    out = _run(_PerRun(), _source(), {"which": "b"})
    assert prov.output_node(out)["environment"]["extra"] == {"function": "b"}


def test_a_zero_argument_environment_still_works_with_parameters_passed():
    assert prov.tool_environment_of(_External(), {"gain": 3.0})["extra"] == {"solver": "CBC 2.10"}


def test_drift_is_checked_against_the_nodes_own_parameters(monkeypatch):
    node = prov.output_node(_run(_PerRun(), _source(), {"which": "b"}))
    assert prov.environment_drift_of(node, _PerRun()) == []
    other = dict(node, params=dict(node["params"], which="c"))
    assert any("function" in line for line in prov.environment_drift_of(other, _PerRun()))
