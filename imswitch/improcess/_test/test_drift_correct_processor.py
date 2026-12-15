from pathlib import Path

import numpy as np

from imswitch.improcess.model import ProcessingResult
from imswitch.improcess.processors.drift_correct import DriftCorrectProcessor
from imswitch.improcess.processors.drift_correct.result import DriftCorrectedResult


class MinimalResult(ProcessingResult):
    def save(self, path: Path, fmt: str):
        pass


def test_drift_correct_processor_preserves_axis_calibration():
    data = np.zeros((2, 12, 12), dtype=np.float32)
    data[:, 4:8, 5:9] = 1.0
    result = MinimalResult(
        name="stack",
        data=data,
        axis_labels=["T", "Y", "X"],
        axis_scales=[1.0, 0.12, 0.13],
        scale_unit="um",
    )
    processor = DriftCorrectProcessor()

    corrected = processor.apply(
        result,
        {
            "reference_frame": 0,
            "mode": "reference",
            "upsample_factor": 1,
        },
    )

    assert isinstance(corrected, DriftCorrectedResult)
    assert corrected.axis_labels == ["T", "Y", "X"]
    assert corrected.axis_scales == [1.0, 0.12, 0.13]
    assert corrected.scale_unit == "um"


def test_an_integer_stack_does_not_wrap_around_where_the_shift_rings_below_zero():
    # The Fourier shift rings slightly negative around a bright spot on a
    # dark background. Written back into uint16 that became ~65535.
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[:48, :48]
    frames = []
    for dx in (0.0, 0.4, 0.8):
        spot = 40000.0 * np.exp(-((yy - 24) ** 2 + (xx - 24 - dx) ** 2) / (2 * 1.2 ** 2))
        frames.append(spot + rng.integers(0, 4, spot.shape))
    data = np.asarray(frames).astype(np.uint16)
    result = MinimalResult(name="stack", data=data, axis_labels=["T", "Y", "X"],
                           axis_scales=[1.0, 0.1, 0.1], scale_unit="um")

    corrected = DriftCorrectProcessor().apply(
        result, {"reference_frame": 0, "mode": "reference", "upsample_factor": 20})

    out = np.asarray(corrected.data)
    assert np.issubdtype(out.dtype, np.floating)
    assert out.max() < 1.2 * data.max()
    assert out[1:].min() < 0  # the ringing is kept as it is, not wrapped
