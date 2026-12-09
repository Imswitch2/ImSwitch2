"""In-mask processor: keep the points that fall on a segmented region."""

from .processor import InMaskProcessor, cell_mask, set_recording_reader

__all__ = ["InMaskProcessor", "cell_mask", "set_recording_reader"]
