"""Apply a drift estimated elsewhere to a localization table.

The drift comes from a file (napari-storm drift HDF5, Picasso drift text) or
from another drift-corrected result in the list; the result type is the one
``smlm-drift`` produces.
"""

from .processor import SmlmApplyDriftProcessor, drift_roles

__all__ = ["SmlmApplyDriftProcessor", "drift_roles"]
