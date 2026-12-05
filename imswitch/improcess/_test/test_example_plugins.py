"""The shipped example drop-in plugins load and apply correctly.

Guards examples/improcess_plugins/ so the reference plugins we tell users to
copy never drift from the Processor contract.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.improcess.model import ArrayProcessingResult, result_kind
from imswitch.improcess.model.plugin_contract import check_plugin_contract
from imswitch.improcess.plugins.user_plugins import discover_processor_plugins
from imswitch.improcess.processors.base import Processor

_EXAMPLES_DIR = Path(__file__).resolve().parents[3] / "examples" / "improcess_plugins"


def _image(shape=(6, 8)):
    data = np.arange(int(np.prod(shape)), dtype=np.float32).reshape(shape)
    return ArrayProcessingResult(name="img", data=data, axis_labels=["Y", "X"])


def test_examples_directory_exists():
    assert _EXAMPLES_DIR.is_dir()
    assert (_EXAMPLES_DIR / "invert.py").exists()
    assert (_EXAMPLES_DIR / "gaussian_blur.py").exists()
    assert (_EXAMPLES_DIR / "photophysics_suite.py").exists()
    assert (_EXAMPLES_DIR / "lisai_restore.py").exists()
    assert (_EXAMPLES_DIR / "n2v_denoise.py").exists()


def test_example_plugins_are_discoverable_processors():
    classes, errors = discover_processor_plugins(str(_EXAMPLES_DIR))

    assert errors == []
    assert set(classes) == {
        "example.invert",
        "example.gaussian-blur",
        "photophysics_suite",
        "lisai.restore",
        "n2v.train",
        "n2v.apply",
    }
    for processor_cls in classes.values():
        assert issubclass(processor_cls, Processor)
        assert processor_cls.kinds == ("image",)


def test_invert_example_applies():
    classes, _ = discover_processor_plugins(str(_EXAMPLES_DIR))
    processor = classes["example.invert"]()
    source = _image()

    out = processor.apply(source, {})

    assert result_kind(out) == "image"
    assert out.data.shape == source.data.shape
    np.testing.assert_array_equal(out.data, source.data.max() - source.data)
    # Gating: accepts an image, rejects a non-image (table) kind.
    assert processor.accepts(source)


def test_gaussian_blur_example_applies():
    pytest.importorskip("scipy")
    classes, _ = discover_processor_plugins(str(_EXAMPLES_DIR))
    processor = classes["example.gaussian-blur"]()
    source = _image((16, 16))

    out = processor.apply(source, {"sigma": 2.0})

    assert out.data.shape == source.data.shape
    assert out.data.dtype == source.data.dtype
    # Blurring reduces the dynamic range of a ramp image.
    assert np.ptp(out.data) < np.ptp(source.data)


def test_example_plugins_reject_non_image_kinds():
    """The example image processors must not offer themselves on a table."""
    classes, _ = discover_processor_plugins(str(_EXAMPLES_DIR))

    class _Table(ArrayProcessingResult):
        kind = "table"

    table = _Table(name="t", data=np.zeros((2, 3), np.float32), axis_labels=["ROI", "M"])
    for processor_cls in classes.values():
        assert not processor_cls().accepts(table)


@pytest.fixture(scope="module")
def qapp():
    from qtpy import QtWidgets

    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _lisai_plugin():
    classes, _ = discover_processor_plugins(str(_EXAMPLES_DIR))
    processor_cls = classes["lisai.restore"]
    return sys.modules[processor_cls.__module__], processor_cls


def _fake_lisai_checkout(root: Path) -> SimpleNamespace:
    package = root / "src" / "lisai"
    package.mkdir(parents=True)
    (root / "configs").mkdir()
    return SimpleNamespace(
        origin=str(package / "__init__.py"), submodule_search_locations=[str(package)]
    )


def test_lisai_restore_reports_missing_install(monkeypatch):
    module, processor_cls = _lisai_plugin()
    monkeypatch.setattr(module, "_lisai_spec", lambda: None)

    with pytest.raises(RuntimeError, match="not installed"):
        processor_cls().apply(_image(), {"model_name": "any"})


def test_lisai_restore_refuses_unconfigured_lisai_without_prompting(monkeypatch, tmp_path):
    module, processor_cls = _lisai_plugin()
    spec = _fake_lisai_checkout(tmp_path)
    monkeypatch.setattr(module, "_lisai_spec", lambda: spec)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("LISAI setup prompted on stdin"))

    with pytest.raises(RuntimeError, match="local_config.yml"):
        processor_cls().apply(_image(), {"model_name": "any"})

    (tmp_path / "configs" / "local_config.yml").write_text("infrastructure: {}\n")
    assert module._lisai_setup_problem() is None


def test_lisai_restore_output_axes_follow_upsampling():
    module, _ = _lisai_plugin()
    source = ArrayProcessingResult(
        name="s",
        data=np.zeros((2, 5, 8, 8), np.float32),
        axis_labels=["C", "T", "Y", "X"],
        axis_scales=[1.0, 0.5, 40.0, 40.0],
        scale_unit="nm",
    )

    stack, kept = module._frame_stack(source)
    assert stack.shape == (5, 8, 8)
    assert kept == [1, 2, 3]

    labels, scales, factor = module._output_axes(source, kept, stack.shape, np.zeros((5, 16, 16)))
    assert labels == ["T", "Y", "X"]
    assert factor == 2
    assert scales == [0.5, 20.0, 20.0]

    _, scales, factor = module._output_axes(source, kept, stack.shape, np.zeros((5, 8, 8)))
    assert factor == 1
    assert scales == [0.5, 40.0, 40.0]


def test_lisai_restore_drops_frames_without_context():
    module, _ = _lisai_plugin()
    prediction = np.arange(7, dtype=np.float32)[:, None, None] * np.ones((7, 4, 4), np.float32)

    trimmed, dropped = module._trim_context_edges(prediction, 5, False, "m")
    assert dropped == 2
    assert trimmed[:, 0, 0].tolist() == [2.0, 3.0, 4.0]

    padded, dropped = module._trim_context_edges(prediction, 5, True, "m")
    assert dropped == 0 and padded.shape == prediction.shape

    same, dropped = module._trim_context_edges(prediction, None, False, "m")
    assert dropped == 0 and same is prediction

    with pytest.raises(ValueError, match="Pad edge frames"):
        module._trim_context_edges(prediction[:4], 5, False, "m")
    with pytest.raises(ValueError, match="Pad edge frames"):
        module._trim_context_edges(prediction[0], 5, False, "m")


def test_lisai_restore_widget_matches_declaration(qapp, monkeypatch):
    module, processor_cls = _lisai_plugin()
    monkeypatch.setattr(module, "_lisai_spec", lambda: None)

    assert check_plugin_contract(processor_cls) == []


# --- Noise2Void (CAREamics) -------------------------------------------------


_N2V_LOADED = {}


def _n2v_module():
    # Discovery re-executes the file each time; load it once so every test (and
    # the fixtures that redirect its model folder) sees the same module.
    if not _N2V_LOADED:
        classes, _ = discover_processor_plugins(str(_EXAMPLES_DIR))
        _N2V_LOADED["value"] = (
            sys.modules[classes["n2v.train"].__module__], classes["n2v.train"], classes["n2v.apply"]
        )
        _N2V_LOADED[0] = True
    return _N2V_LOADED["value"]


@pytest.fixture
def n2v_models(monkeypatch, tmp_path):
    """The plugin's model folder, redirected into tmp_path (never the real config)."""
    module, _, _ = _n2v_module()
    models = tmp_path / "models" / "n2v"
    monkeypatch.setattr(module, "_models_dir", lambda: models)
    return models


@pytest.fixture
def fake_careamics(monkeypatch):
    """A tiny stand-in for ``careamics`` that mimics the real call shapes."""
    import types

    calls = {"configs": [], "predict": []}
    package = types.ModuleType("careamics")
    package.__version__ = "0.0-fake"
    config_module = types.ModuleType("careamics.config")

    def create_n2v_config(experiment_name, data_type, axes, patch_size, batch_size,
                          num_epochs=30, use_n2v2=False):
        config = dict(experiment_name=experiment_name, data_type=data_type, axes=axes,
                      patch_size=list(patch_size), batch_size=batch_size,
                      num_epochs=num_epochs, use_n2v2=use_n2v2)
        calls["configs"].append(config)
        return config

    class CAREamist:
        def __init__(self, config=None, *, checkpoint_path=None, work_dir=None,
                     callbacks=None, enable_progress_bar=True):
            self.config = config
            self.checkpoint_path = checkpoint_path
            self.work_dir = Path(work_dir) if work_dir else Path.cwd()
            self.callbacks = list(callbacks or [])

        def train(self, *, train_data=None):
            epochs = self.config["num_epochs"]
            trainer = SimpleNamespace(current_epoch=0, callback_metrics={})
            for epoch in range(epochs):
                trainer.current_epoch = epoch
                for callback in self.callbacks:
                    callback.on_train_epoch_end(trainer, None)
            ckpt_dir = self.work_dir / "checkpoints" / "run_0"
            ckpt_dir.mkdir(parents=True)
            (ckpt_dir / "run_last.ckpt").write_bytes(b"fake-weights")

        def predict(self, pred_data, *, tile_size=None, tile_overlap=(48, 48), axes=None,
                    data_type=None, checkpoint=None):
            calls["predict"].append(
                dict(shape=np.asarray(pred_data).shape, axes=axes, tile_size=tile_size,
                     checkpoint=checkpoint)
            )
            assert Path(checkpoint).read_bytes() == b"fake-weights"
            return [np.asarray(pred_data) * 0.5], ["array"]

    package.CAREamist = CAREamist
    config_module.create_n2v_config = create_n2v_config
    package.config = config_module
    monkeypatch.setitem(sys.modules, "careamics", package)
    monkeypatch.setitem(sys.modules, "careamics.config", config_module)
    return calls


def test_n2v_plugin_registers_both_processors_and_matches_contract(qapp):
    _, train_cls, apply_cls = _n2v_module()

    for processor_cls in (train_cls, apply_cls):
        assert check_plugin_contract(processor_cls) == []
        assert processor_cls.category == "Restoration"
        assert processor_cls.preserves_grid is True


def test_n2v_without_careamics_says_what_to_install(monkeypatch, n2v_models):
    _, train_cls, apply_cls = _n2v_module()
    monkeypatch.setitem(sys.modules, "careamics", None)  # makes ``import careamics`` fail

    with pytest.raises(RuntimeError, match="pip install careamics"):
        train_cls().apply(_image((32, 32)), {"model_name": "m", "patch_size": 16})
    with pytest.raises(RuntimeError, match="pip install careamics"):
        apply_cls().apply(_image((32, 32)), {"model_name": "m"})


def test_n2v_train_then_apply_writes_model_and_training_info(fake_careamics, n2v_models, capsys):
    _, train_cls, apply_cls = _n2v_module()
    source = _image((32, 48))
    params = {"model_name": "my model", "epochs": 3, "patch_size": 16, "batch_size": 4,
              "use_n2v2": True}

    out = train_cls().apply(source, params)

    folder = n2v_models / "my model"
    assert (folder / "model.ckpt").read_bytes() == b"fake-weights"
    info = json.loads((folder / "training.json").read_text())
    assert info["epochs"] == 3 and info["patch_size"] == 16 and info["use_n2v2"] is True
    assert info["trained_on"] == "img" and info["input_shape"] == [32, 48]
    assert info["careamics_version"] == "0.0-fake"
    assert fake_careamics["configs"][0]["axes"] == "YX"
    assert fake_careamics["configs"][0]["patch_size"] == [16, 16]
    printed = capsys.readouterr().out
    assert "Epoch 3 of 3" in printed
    assert out.data.shape == source.data.shape and out.axis_labels == ["Y", "X"]
    np.testing.assert_allclose(out.data, source.data * 0.5)
    assert out.model_name == "my model"

    # The saved model is then found and used by name.
    applied = apply_cls().apply(source, {"model_name": "my model"})
    np.testing.assert_allclose(applied.data, source.data * 0.5)
    assert "trained on 'img'" in applied.trained_on
    assert apply_cls().accepts(source)


def test_n2v_train_refuses_to_overwrite_and_bad_input(fake_careamics, n2v_models):
    _, train_cls, _ = _n2v_module()
    source = _image((32, 32))
    (n2v_models / "taken").mkdir(parents=True)

    with pytest.raises(ValueError, match="already exists"):
        train_cls().apply(source, {"model_name": "taken", "patch_size": 16})
    with pytest.raises(ValueError, match="power of two"):
        train_cls().apply(source, {"model_name": "a", "patch_size": 24})
    with pytest.raises(ValueError, match="larger than the image"):
        train_cls().apply(source, {"model_name": "a", "patch_size": 64})
    with pytest.raises(ValueError, match="not valid"):
        train_cls().apply(source, {"model_name": "../evil", "patch_size": 16})
    four_d = ArrayProcessingResult(
        name="x", data=np.zeros((2, 3, 32, 32), np.float32), axis_labels=["T", "Z", "Y", "X"]
    )
    with pytest.raises(ValueError, match="3 axes|three or fewer"):
        train_cls().apply(four_d, {"model_name": "a", "patch_size": 16})
    channels = ArrayProcessingResult(
        name="c", data=np.zeros((2, 32, 32), np.float32), axis_labels=["C", "Y", "X"]
    )
    with pytest.raises(ValueError, match="channels"):
        train_cls().apply(channels, {"model_name": "a", "patch_size": 16})


def test_n2v_apply_lists_existing_models_and_tiles_stacks(fake_careamics, n2v_models):
    _, train_cls, apply_cls = _n2v_module()
    stack = ArrayProcessingResult(
        name="movie", data=np.ones((20, 160, 160), np.float32), axis_labels=["T", "Y", "X"]
    )

    with pytest.raises(ValueError, match="none yet"):
        apply_cls().apply(stack, {"model_name": "nope"})
    train_cls().apply(_image((32, 32)), {"model_name": "good", "epochs": 1, "patch_size": 16})
    with pytest.raises(ValueError, match="Saved models: good"):
        apply_cls().apply(stack, {"model_name": "nope"})

    out = apply_cls().apply(stack, {"model_name": "good", "tile_size": 128})

    assert out.data.shape == (20, 160, 160)
    calls = [c for c in fake_careamics["predict"] if c["axes"] == "SYX"]
    assert [c["shape"][0] for c in calls] == [16, 4]  # frames per call: bounded chunks
    assert all(c["tile_size"] == (128, 128) for c in calls)


def test_n2v_train_honours_cancel(fake_careamics, n2v_models):
    from imswitch.imcommon.model import (
        CancelToken,
        OperationCancelled,
        clearCurrentCancelToken,
        setCurrentCancelToken,
    )

    _, train_cls, _ = _n2v_module()
    token = CancelToken()
    token.requestStop()
    setCurrentCancelToken(token)
    try:
        with pytest.raises(OperationCancelled):
            train_cls().apply(_image((32, 32)), {"model_name": "c", "epochs": 2, "patch_size": 16})
    finally:
        clearCurrentCancelToken()
    assert not (n2v_models / "c").exists()


def test_n2v_widgets_match_declarations(qapp, n2v_models):
    _, train_cls, apply_cls = _n2v_module()
    assert check_plugin_contract(train_cls) == []
    assert check_plugin_contract(apply_cls) == []
