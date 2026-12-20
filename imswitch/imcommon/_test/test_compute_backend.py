"""Where numerical work runs (imswitch.imcommon.compute.backend).

The choice logic is tested with a stand-in PyTorch; the FFT self-check and the
host transfer with real PyTorch on the CPU where it is installed.
"""

import sys
import types

import numpy as np
import pytest

from imswitch.imcommon.compute import backend


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(backend.ENV_VAR, raising=False)
    backend._reset_for_tests()
    yield
    backend._reset_for_tests()


def _fake_torch(*, cuda=False, mps=False):
    torch = types.SimpleNamespace(__version__="9.9-test")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda, get_device_name=lambda i: "Fake RTX")
    torch.backends = types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: mps))
    return torch


def _install(monkeypatch, torch, check=(True, "ok")):
    monkeypatch.setattr(backend, "_torch", torch if torch is not None else False)
    monkeypatch.setitem(backend._CHECKS, "fft", lambda _torch, _device: check)


def test_cpu_is_always_the_cpu(monkeypatch):
    _install(monkeypatch, _fake_torch(cuda=True))
    target = backend.resolve("cpu")
    assert (target.device, target.label, target.is_gpu) == ("cpu", "CPU", False)


def test_auto_takes_cuda_before_mps(monkeypatch):
    _install(monkeypatch, _fake_torch(cuda=True, mps=True))
    target = backend.resolve("auto")
    assert target.device == "cuda" and target.label == "GPU (CUDA, Fake RTX)"
    assert target.reason == "auto: a GPU is available"


def test_auto_takes_mps_on_a_mac(monkeypatch):
    _install(monkeypatch, _fake_torch(mps=True))
    assert backend.resolve("auto").label == "GPU (Apple MPS)"


def test_without_pytorch_auto_runs_on_the_cpu_and_gpu_says_how_to_get_it(monkeypatch):
    _install(monkeypatch, None)
    target = backend.resolve("auto")
    assert target.device == "cpu" and "PyTorch is not installed" in target.reason
    with pytest.raises(backend.GpuUnavailable, match=r"imswitch2\[gpu\]"):
        backend.resolve("gpu")


def test_without_a_gpu_auto_says_so(monkeypatch):
    _install(monkeypatch, _fake_torch())
    assert "sees no CUDA or MPS GPU" in backend.resolve("auto").reason


def test_a_failed_self_check_sends_auto_to_the_cpu_and_refuses_gpu(monkeypatch):
    _install(monkeypatch, _fake_torch(mps=True), check=(False, "FFT on mps failed its self-check"))
    assert backend.resolve("auto").reason == "auto: FFT on mps failed its self-check"
    with pytest.raises(backend.GpuUnavailable, match="self-check"):
        backend.resolve("gpu")


def test_a_check_that_raises_counts_as_failed_and_is_run_once(monkeypatch):
    _install(monkeypatch, _fake_torch(cuda=True))
    calls = []

    def broken(_torch, _device):
        calls.append(1)
        raise NotImplementedError("aten::_fft_r2c")
    monkeypatch.setitem(backend._CHECKS, "fft", broken)
    for _ in range(3):
        assert backend.resolve("auto").device == "cpu"
    assert len(calls) == 1
    assert "NotImplementedError" in backend.resolve("auto").reason


def test_the_environment_sets_what_auto_means(monkeypatch):
    _install(monkeypatch, _fake_torch(cuda=True))
    monkeypatch.setenv(backend.ENV_VAR, "cpu")
    assert backend.resolve("auto").reason == f"{backend.ENV_VAR}=cpu"
    assert backend.resolve("gpu").device == "cuda"       # an explicit choice wins
    monkeypatch.setenv(backend.ENV_VAR, "gpu")
    assert backend.resolve("auto").device == "cuda"
    _install(monkeypatch, _fake_torch())
    backend._gpu = None
    with pytest.raises(backend.GpuUnavailable):
        backend.resolve("auto")                          # gpu was asked for, by the environment


def test_an_unknown_choice_is_refused():
    with pytest.raises(ValueError, match="Unknown device"):
        backend.resolve("tpu")


def test_provenance_names_the_device_choice_and_reason(monkeypatch):
    _install(monkeypatch, _fake_torch(mps=True))
    record = backend.resolve("auto").provenance()
    assert record == {"device": "GPU (Apple MPS)", "device_choice": "auto",
                      "device_reason": "auto: a GPU is available", "torch_version": "9.9-test"}
    assert backend.resolve("cpu").provenance() == {
        "device": "CPU", "device_choice": "cpu", "device_reason": "asked for"}


def test_describe_without_probing_imports_nothing():
    before = "torch" in sys.modules
    text = backend.describe(probe=False)
    assert ("torch" in sys.modules) == before
    assert text.startswith("Auto uses")


def test_to_host_and_device_detection_for_numpy():
    data = np.arange(6).reshape(2, 3)
    assert backend.to_host(data) is data
    assert not backend.is_device_array(data)
    assert backend.to_host([1, 2]).tolist() == [1, 2]


def test_real_fft_self_check_and_host_copy_on_the_cpu():
    torch = pytest.importorskip("torch")
    ok, detail = backend._check_fft(torch, "cpu")
    assert ok, detail
    tensor = torch.arange(6, dtype=torch.float32).reshape(2, 3)
    assert not backend.is_device_array(tensor)
    np.testing.assert_array_equal(backend.to_host(tensor), np.arange(6).reshape(2, 3))


def test_the_fft_self_check_catches_a_wrong_round_trip():
    torch = pytest.importorskip("torch")

    class WrongFFT:
        def __getattr__(self, name):
            return getattr(torch, name)

        fft = types.SimpleNamespace(
            rfft2=torch.fft.rfft2,
            irfft2=lambda spectrum, s: torch.fft.irfft2(spectrum, s=s) * 1.01,
        )
    ok, detail = backend._check_fft(WrongFFT(), "cpu")
    assert not ok and "self-check" in detail


def test_concurrent_callers_run_each_self_check_once(monkeypatch):
    import threading
    import time

    _install(monkeypatch, _fake_torch(cuda=True))
    runs = []

    def slow(_torch, _device):
        runs.append(1)
        time.sleep(0.05)
        return True, "ok"
    monkeypatch.setitem(backend._CHECKS, "fft", slow)
    threads = [threading.Thread(target=backend.resolve, args=("auto",)) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert runs == [1]


def test_a_registered_check_is_asked_for_by_name(monkeypatch):
    _install(monkeypatch, _fake_torch(cuda=True))
    monkeypatch.setitem(backend._CHECKS, "my-step", lambda _torch, _device: (False, "my-step is wrong on cuda"))
    assert backend.resolve("auto", needs=("fft",)).device == "cuda"
    assert backend.resolve("auto", needs=("fft", "my-step")).reason == "auto: my-step is wrong on cuda"
    assert backend.self_check("my-step") == (False, "my-step is wrong on cuda")
    with pytest.raises(ValueError, match="No self-check"):
        backend.resolve("auto", needs=("unknown",))


def test_only_mps_work_is_serialised():
    assert backend.device_lock("mps") is backend.device_lock("mps")
    with backend.device_lock("mps"):
        with backend.device_lock("mps"):        # re-entrant: a check may call step code
            pass
    assert backend.device_lock("cuda") is not backend.device_lock("cuda")


def test_memory_budget_falls_back_without_a_device_answer(monkeypatch):
    _install(monkeypatch, _fake_torch())
    assert backend.memory_budget("cuda", 123) == 123
    torch = _fake_torch(mps=True)
    torch.mps = types.SimpleNamespace(recommended_max_memory=lambda: 10_000, driver_allocated_memory=lambda: 2_000)
    torch.cuda.mem_get_info = lambda: (8_000, 16_000)
    _install(monkeypatch, torch)
    assert backend.memory_budget("mps") == 4_000
    assert backend.memory_budget("cuda") == 4_000


def test_describe_without_probing_reports_a_failed_check_without_running_one(monkeypatch):
    _install(monkeypatch, _fake_torch(mps=True), check=(False, "FFT on mps failed its self-check"))
    backend.resolve("auto")
    monkeypatch.setitem(backend._CHECKS, "fft", lambda *_a: pytest.fail("ran a check"))
    assert backend.describe(probe=False) == "Auto uses the CPU: FFT on mps failed its self-check"
