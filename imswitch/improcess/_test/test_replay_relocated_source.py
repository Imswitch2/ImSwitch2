import shutil, time, os, numpy as np, h5py, pytest
from imswitch.improcess.workflows import (Process, Reconstruct, Save, Source, Workflow, bootstrap_registry,
                                          run, workflow_from_file)
from imswitch.improcess.workflows.sources import SourceSpec


def _h5(path):
    with h5py.File(str(path), "w") as f:
        d = f.create_dataset("data", data=np.random.default_rng(0).random((2, 8, 8)).astype(np.float32))
        d.attrs["axes"] = "CYX"


def test_replay_accepts_a_copy_of_the_source_with_a_new_modification_time(tmp_path):
    reg = bootstrap_registry(user_plugins=False)
    raw = tmp_path / "scan.h5"; _h5(raw)
    wf = Workflow("w", [Source("raw", path=str(raw)), Reconstruct("rec", "view-only", inputs=["raw"]),
                        Save("out", input="rec", fmt="hdf5")])
    with run(wf, registry=reg, out_dir=tmp_path / "first") as rep:
        saved = rep.receipts[0].primary
    # the same bytes, copied elsewhere later (backup restore, scp, cp): identical content, new mtime
    (tmp_path / "moved").mkdir()
    copy = tmp_path / "moved" / "scan.h5"
    shutil.copyfile(raw, copy)
    later = time.time() + 3600
    os.utime(copy, (later, later))
    replay = workflow_from_file(saved, registry=reg).workflow
    # "Relocating a file is allowed" (sources.spec_mismatches docstring): bind the copy
    sid = [s.id for s in replay.sources()][0]
    with run(replay, registry=reg, out_dir=tmp_path / "second", mode="replay",
             bindings={sid: SourceSpec(path=str(copy))}) as again:
        assert again.ok
