"""What an import from a napari plugin records about who made the layer.

The step stays non-replayable (ImSwitch did not run the plugin), but its node
says which plugin, version and command produced the result, under which
napari, from which session, what the data were, and how the layer was placed
when the result cannot keep that placement.
"""

import numpy as np

from imswitch.imcommon.model.tool_environment import array_digest
from imswitch.improcess.model import provenance as prov
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.napari_endpoints import (
    InstalledPlugins,
    InstalledWidget,
    NapariEndpoint,
    import_details,
)
from imswitch.improcess.model.napari_import import LayerSnapshot, import_layer, layer_transform


def _source():
    return ArrayProcessingResult("src", np.zeros((8, 8), np.float32), axis_labels=["Y", "X"])


def _snapshot(**fields):
    base = dict(name="mask", layer_type="labels", data=np.eye(8, dtype=np.int32), ndim=2, scale=(1.0, 1.0),
                translate=(0.0, 0.0))
    base.update(fields)
    return LayerSnapshot(**base)


def _node(result):
    return prov.output_node(result)


def test_the_node_names_the_plugin_its_version_command_and_napari():
    installed = InstalledPlugins(plugin_names=frozenset({"numpy"}),
                                 widgets=(InstalledWidget("numpy", "Segment", command="numpy.segment"),))
    endpoint = NapariEndpoint(id="seg", label="Segment", lane="dock", plugin_name="numpy", widget_name="Segment",
                              kinds=("image",), verified=True)
    details = import_details("numpy", "Segment", endpoint=endpoint, installed=installed, session_uid="sess-1")
    imported = import_layer(_snapshot(), _source(), plugin_name="numpy", widget_name="Segment", details=details)
    recorded = _node(imported.result)["details"]
    assert recorded["plugin_version"] == np.__version__
    assert recorded["command"] == "numpy.segment"
    assert recorded["endpoint_id"] == "seg" and recorded["verified"] is True
    assert recorded["session_uid"] == "sess-1"
    assert "napari_version" in recorded
    assert recorded["data_digest"] == array_digest(imported.result.data)
    assert _node(imported.result)["replayable"] is False


def test_a_plugin_that_is_not_a_distribution_says_so_instead_of_guessing():
    details = import_details("no-such-plugin-xyz", None)
    assert details["plugin_version"] is None and details["command"] == ""


def test_the_distribution_comes_from_the_package_not_the_manifest_name():
    installed = InstalledPlugins(frozenset({"short-name"}), widgets=(
        InstalledWidget("short-name", "Segment", command="short-name.segment",
                        distribution="numpy", version="9.9.9"),))
    details = import_details("short-name", "Segment", installed=installed)
    assert details["plugin_distribution"] == "numpy" and details["plugin_version"] == "9.9.9"


def test_with_no_widget_named_the_command_is_recorded_only_when_it_cannot_be_another():
    two = InstalledPlugins(frozenset({"p"}), widgets=(InstalledWidget("p", "A", command="p.a"),
                                                      InstalledWidget("p", "B", command="p.b")))
    assert import_details("p", None, installed=two)["command"] == ""
    assert import_details("p", "B", installed=two)["command"] == "p.b"
    one = InstalledPlugins(frozenset({"p"}), widgets=(InstalledWidget("p", "A", command="p.a"),))
    assert import_details("p", None, installed=one)["command"] == "p.a"


def test_a_translated_layer_keeps_its_translation_in_the_record_and_the_result():
    imported = import_layer(_snapshot(translate=(5.0, 0.0)), _source(), plugin_name="p")
    assert imported.result.metadata["layer_transform"] == {"translate": [5.0, 0.0]}
    assert _node(imported.result)["details"]["layer_transform"] == {"translate": [5.0, 0.0]}


def test_a_layer_placed_by_scale_alone_records_no_transform():
    identity = _snapshot(rotate=np.eye(2), shear=np.zeros(1), affine=np.eye(3))
    assert layer_transform(identity) == {}
    imported = import_layer(identity, _source(), plugin_name="p")
    assert "layer_transform" not in imported.result.metadata


def test_a_rotated_layer_records_its_rotation():
    rotation = np.array([[0.0, -1.0], [1.0, 0.0]])
    assert layer_transform(_snapshot(rotate=rotation))["rotate"] == rotation.tolist()


def test_imported_points_carry_the_digest_of_their_coordinates():
    points = _snapshot(name="pts", layer_type="points", data=np.array([[1.0, 2.0], [3.0, 4.0]]))
    imported = import_layer(points, _source(), plugin_name="p")
    assert _node(imported.result)["details"]["data_digest"] == array_digest(imported.result.coordinates)
