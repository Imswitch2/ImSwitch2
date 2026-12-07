import h5py
import numpy as np

from imswitch.improcess.workflows import Reconstruct, Save, Source, Workflow, bootstrap_registry
from imswitch.improcess.workflows.batch import bindings_for_inputs, rows_from_manifest, run_over
from imswitch.improcess.workflows.runner import _slug, source_stem_of


def _h5(path, value):
    with h5py.File(path, "w") as f:
        d = f.create_dataset("data", data=np.full((2, 4, 4), value, np.float32))
        d.attrs["axes"] = "CYX"


def _workflow():
    return Workflow("w", [Source("raw"), Reconstruct("rec", "view-only", inputs=["raw"]),
                          Save("out", input="rec", fmt="hdf5")])


def test_input_names_differing_only_in_non_ascii_letters_get_different_output_names():
    assert _slug(source_stem_of("Zelle_ä1.h5")) != _slug(source_stem_of("Zelle_ö1.h5"))
    assert _slug(source_stem_of("Probe_α.h5")) != _slug(source_stem_of("Probe_β.h5"))
    assert _slug("a b/c") == "a-b-c"


def test_batch_over_non_ascii_names_writes_one_file_per_input(tmp_path):
    a, b = tmp_path / "Zelle_ä1.h5", tmp_path / "Zelle_ö1.h5"
    _h5(a, 1.0)
    _h5(b, 2.0)
    reg = bootstrap_registry(user_plugins=False)
    batch = run_over(_workflow(), bindings_for_inputs(_workflow(), [a, b]), registry=reg,
                     out_dir=tmp_path / "out", overwrite=True)
    assert [r.ok for r in batch.rows] == [True, True]
    assert len(list((tmp_path / "out").glob("*.h5"))) == 2


def test_batch_row_that_replaces_an_earlier_rows_output_is_reported_failed(tmp_path):
    (tmp_path / "run1").mkdir()
    (tmp_path / "run2").mkdir()
    a, b = tmp_path / "run1" / "cell.h5", tmp_path / "run2" / "cell.h5"
    _h5(a, 1.0)
    _h5(b, 2.0)
    reg = bootstrap_registry(user_plugins=False)
    batch = run_over(_workflow(), bindings_for_inputs(_workflow(), [a, b]), registry=reg,
                     out_dir=tmp_path / "out", overwrite=True)
    assert [r.ok for r in batch.rows] == [True, False]
    assert "row 0" in batch.rows[1].error


def test_manifest_saved_by_excel_with_a_byte_order_mark_is_read(tmp_path):
    manifest = tmp_path / "m.csv"
    manifest.write_bytes("﻿raw\r\na.h5\r\n".encode("utf-8"))
    rows = rows_from_manifest(manifest, Workflow("w", [Source("raw", path="x.h5"),
                                                       Save("out", input="raw", fmt="hdf5")]))
    assert rows[0].bindings["raw"].path == "a.h5"
