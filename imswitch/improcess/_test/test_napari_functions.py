"""napari plugin functions: discovery, classification and calls (Qt-free model).

A fake npe2 manager points at :mod:`napari_fn_fake_plugin`, a module of the
kinds of function a real plugin has; the real napari-skimage is checked in
test_napari_function_real.py.
"""

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("napari")

from imswitch.improcess.model import napari_functions as nf  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.labels_result import LabelsResult  # noqa: E402

PLUGIN = "imswitch.improcess._test.napari_fn_fake_plugin"


def fake_manager(*entries, name="fake-plugin", distribution="fake-dist", version="1.2.3"):
    """``entries``: ``(command, python_name, autogenerate)``; display name = command's last word."""
    commands = [SimpleNamespace(id=c, python_name=p) for c, p, _a in entries]
    widgets = [SimpleNamespace(command=c, display_name=c.split(".")[-1], autogenerate=a) for c, _p, a in entries]
    manifest = SimpleNamespace(
        name=name, package_metadata=SimpleNamespace(name=distribution, version=version),
        contributions=SimpleNamespace(widgets=widgets, commands=commands, readers=[], writers=[]),
    )
    return SimpleNamespace(iter_manifests=lambda: [manifest])


ENTRIES = (
    ("fake.binarize", f"{PLUGIN}:binarize", True),
    ("fake.scaled", f"{PLUGIN}:scaled", False),
    ("fake.shifted", f"{PLUGIN}:shifted", True),
    ("fake.two_outputs", f"{PLUGIN}:two_outputs", True),
    ("fake.points_out", f"{PLUGIN}:points_out", True),
    ("fake.in_place", f"{PLUGIN}:in_place", True),
    ("fake.returns_nothing", f"{PLUGIN}:returns_nothing", True),
    ("fake.returns_a_string", f"{PLUGIN}:returns_a_string", True),
    ("fake.no_return_note", f"{PLUGIN}:no_return_note", True),
    ("fake.odd_parameter", f"{PLUGIN}:odd_parameter", True),
    ("fake.odd_parameter_with_default", f"{PLUGIN}:odd_parameter_with_default", True),
    ("fake.panel", f"{PLUGIN}:InteractivePanel", False),
    ("fake.needs_viewer", f"{PLUGIN}:needs_viewer", False),
    ("fake.points_layer", f"{PLUGIN}:only_a_points_layer", True),
    ("fake.broken", "imswitch.improcess._test.napari_fn_does_not_exist:thing", True),
    ("fake.missing_attribute", f"{PLUGIN}:nothing_here", True),
    ("fake.a_function_not_marked", f"{PLUGIN}:binarize", False),
    ("fake.int_float_default", f"{PLUGIN}:int_with_a_float_default", True),
    ("fake.set_choices", f"{PLUGIN}:set_choices", False),
    ("fake.optional_mask", f"{PLUGIN}:optional_mask", True),
    ("fake.string_annotations", f"{PLUGIN}:string_annotations", True),
)


@pytest.fixture(scope="module")
def functions():
    return {f.command.split(".")[-1]: f for f in nf.discover_functions(fake_manager(*ENTRIES))}


def image(shape=(6, 8), scales=(0.5, 0.5), unit="um", seed=0):
    data = np.random.default_rng(seed).random(shape).astype(np.float32)
    return ArrayProcessingResult("img", data, ["Y", "X"][-len(shape):] if len(shape) <= 2 else None,
                                 axis_scales=list(scales), scale_unit=unit)


# -- discovery ----------------------------------------------------------------------------------

def test_a_function_says_what_it_takes_and_makes(functions):
    f = functions["binarize"]
    assert f.available and f.reason == ""
    assert (f.plugin, f.distribution, f.version) == ("fake-plugin", "fake-dist", "1.2.3")
    assert f.python_name == f"{PLUGIN}:binarize" and f.title == "binarize"
    assert [(i.name, i.kind, i.as_layer) for i in f.inputs] == [("image", "image", False)]
    assert [(p.key, p.type, p.default) for p in f.params] == [("threshold", "float", 0.5), ("invert", "bool", False)]
    assert f.output == "labels"


def test_a_magic_factory_gives_choices_bounds_and_enum_names(functions):
    f = functions["scaled"]
    assert f.available
    assert [(i.name, i.kind, i.as_layer) for i in f.inputs] == [("layer", "image", True)]
    by_key = {p.key: p for p in f.params}
    assert (by_key["gain"].min, by_key["gain"].max, by_key["gain"].step) == (0, 10, 0.5)
    assert by_key["mode"].type == "select" and by_key["mode"].options == ("plus", "times")
    assert by_key["mode"].default == "plus"           # the first choice when the function names none
    assert by_key["repeat"].type == "int"
    assert by_key["speed"].type == "select" and by_key["speed"].options == ("fast", "slow")
    assert by_key["speed"].default == "fast"
    assert [name for name, _ in f.fixed] == ["note"]  # a dict: kept at its default, listed
    assert f.output == "layer-data"


def test_a_parameter_of_another_type_with_a_default_stays_at_it(functions):
    f = functions["odd_parameter_with_default"]
    assert f.available and [p.key for p in f.params] == ["k"] and [n for n, _ in f.fixed] == ["table"]


def test_an_int_parameter_with_an_integral_float_default_is_an_int_field(functions):
    f = functions["int_float_default"]
    (field,) = f.params
    assert f.available and (field.key, field.type, field.default) == ("ksize", "int", 3) and f.fixed == ()
    assert type(field.default) is int
    out = nf.call_function(f, [image()])           # the function asserts it is given an int
    assert out[0].data.shape == (6, 8)


def test_a_set_of_choices_is_accepted_sorted(functions):
    f = functions["set_choices"]
    (field,) = f.params
    assert f.available and field.type == "select"
    assert field.options == ("nearest", "reflect", "wrap") and field.default == "nearest"


def test_an_optional_layer_input_is_optional(functions):
    f = functions["optional_mask"]
    assert [(i.name, i.kind, i.optional) for i in f.inputs] == [("image", "image", False), ("mask", "labels", True)]
    labels = LabelsResult("m", np.zeros((6, 8), np.uint8), ["Y", "X"])
    assert nf.check_function_inputs(f, [image()]) == (True, "")
    assert nf.check_function_inputs(f, [image(), labels]) == (True, "")
    ok, why = nf.check_function_inputs(f, [])
    assert not ok and "1 to 2 input(s)" in why and "mask (labels, optional)" in why
    (alone,) = nf.call_function(f, [image()])
    (masked,) = nf.call_function(f, [image(), labels])
    assert alone.data.any() and not masked.data.any()


def test_a_bare_string_annotation_is_not_taken_for_a_napari_type(functions):
    f = functions["string_annotations"]          # 'Image' is not importable there: a fixed parameter, not a layer
    assert f.available and [i.name for i in f.inputs] == ["image"] and [n for n, _ in f.fixed] == ["note"]


def test_the_defaults_kept_by_a_step_are_compared_with_the_installed_ones(functions):
    f = functions["scaled"]
    assert f.fixed_values == {"note": "None"}
    assert nf.fixed_changes(f, {"note": "None"}) == []
    assert nf.fixed_changes(f, {"note": "{'a': 1}"}) == ["'note' was kept at {'a': 1}, the installed plugin's default is now None"]
    assert "no longer has it" in nf.fixed_changes(f, {"note": "None", "old": "1"})[0]
    assert "does not have it" in nf.fixed_changes(f, {})[0]


@pytest.mark.parametrize("name, words", [
    ("panel", "interactive widget"),
    ("needs_viewer", "napari viewer"),
    ("odd_parameter", "'table'"),
    ("points_layer", "only image and labels"),
    ("no_return_note", "does not say what it returns"),
    ("broken", "cannot be imported"),
    ("missing_attribute", "cannot be imported"),
    ("a_function_not_marked", "interactive widget"),
])
def test_what_cannot_be_a_step_is_refused_with_its_reason(functions, name, words):
    f = functions[name]
    assert not f.available and f.function is None
    assert words in f.reason
    assert f.plugin == "fake-plugin"           # still listed under its plugin


def test_a_broken_plugin_never_breaks_discovery(functions):
    assert len(functions) == len(ENTRIES)
    assert "ModuleNotFoundError" in functions["broken"].reason


def test_a_widget_without_a_manifest_callable_is_refused():
    manifest_commands = fake_manager(("fake.x", "", True))
    (f,) = nf.discover_functions(manifest_commands)
    assert not f.available and "no callable" in f.reason


def test_discovery_of_one_command_imports_only_that_one():
    (f,) = nf.discover_functions(fake_manager(*ENTRIES), command="fake.binarize")
    assert f.available
    assert nf.find_function("fake.nothing", fake_manager(*ENTRIES)) is None


def test_nothing_installed_is_an_empty_list():
    assert nf.discover_functions(SimpleNamespace(iter_manifests=lambda: [])) == []
    assert nf.discover_functions(SimpleNamespace(iter_manifests=lambda: 1 / 0)) == []


# -- calls --------------------------------------------------------------------------------------

def test_an_array_function_gives_labels_on_the_inputs_grid(functions):
    src = image()
    (out,) = nf.call_function(functions["binarize"], [src], {"threshold": 0.3})
    assert isinstance(out, LabelsResult)
    assert np.array_equal(out.data, (src.data > 0.3).astype(np.int32))
    assert out.axis_labels == ["Y", "X"] and out.axis_scales == [0.5, 0.5] and out.scale_unit == "um"
    assert out.metadata["grid"] == "inherit"


def test_a_magic_factory_function_gets_a_layer_and_a_enum_member(functions):
    src = image()
    (out,) = nf.call_function(functions["scaled"], [src], {"gain": 3.0, "mode": "times", "speed": "slow"})
    assert np.allclose(out.data, src.data * 3.0 + 1)
    assert out.name == "img scaled" and out.metadata["grid"] == "inherit"
    assert out.scale_unit == "um"


def test_an_output_placed_by_a_translate_gets_a_fresh_grid(functions):
    (out,) = nf.call_function(functions["shifted"], [image()], {})
    assert out.metadata["grid"] == "fresh" and "translated" in out.metadata["grid_reason"]
    assert out.metadata["layer_transform"]["translate"] == [3.0, 3.0]


def test_several_outputs_and_points(functions):
    src = image()
    double, mask = nf.call_function(functions["two_outputs"], [src], {})
    assert np.allclose(double.data, src.data * 2) and isinstance(mask, LabelsResult)
    (pts,) = nf.call_function(functions["points_out"], [src], {})
    assert type(pts).__name__ == "PointsTableResult" and pts.metadata["grid"] == "n/a"


def test_the_kwargs_are_completed_and_checked(functions):
    f = functions["scaled"]
    assert nf.coerce_kwargs(f, {"gain": 4}) == {"gain": 4.0, "mode": "plus", "repeat": 1, "speed": "fast"}
    with pytest.raises(ValueError, match="no parameter 'nope'"):
        nf.coerce_kwargs(f, {"nope": 1})
    with pytest.raises(ValueError, match="'mode' is not one of"):
        nf.coerce_kwargs(f, {"mode": "other"})
    with pytest.raises(ValueError, match="above the maximum"):
        nf.coerce_kwargs(f, {"gain": 11.0})


def test_inputs_are_bound_by_kind_and_count(functions):
    f = functions["binarize"]
    assert nf.check_function_inputs(f, [image()]) == (True, "")
    ok, why = nf.check_function_inputs(f, [])
    assert not ok and "1 input(s)" in why
    ok, why = nf.check_function_inputs(f, [LabelsResult("l", np.ones((3, 3), np.uint8))])
    assert not ok and "wants a image result" in why
    ok, why = nf.check_function_inputs(functions["panel"], [image()])
    assert not ok and "interactive widget" in why


def test_a_function_that_changes_its_input_in_place_fails_and_the_input_is_untouched(functions):
    src = image()
    before = np.array(src.data, copy=True)
    with pytest.raises(ValueError, match="changes its input in place"):
        nf.call_function(functions["in_place"], [src], {})
    assert np.array_equal(src.data, before)


def test_a_return_that_is_not_data_is_a_clear_error(functions):
    with pytest.raises(ValueError, match="returned nothing"):
        nf.call_function(functions["returns_nothing"], [image()], {})
    with pytest.raises(ValueError, match="returned a str"):
        nf.call_function(functions["returns_a_string"], [image()], {})


def test_a_plugins_requirements_are_listed_with_their_installed_versions():
    deps = nf.plugin_dependencies("napari")
    assert "numpy" in deps and deps["numpy"] == np.__version__
    assert list(deps) == sorted(deps, key=str.lower)
    assert nf.plugin_dependencies("a-distribution-nobody-installed") == {}
