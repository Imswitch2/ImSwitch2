"""An ImageJ1 macro run in a headless Fiji, as a reproducible ImProcess step."""

from .processor import ROLE_MODEL_MACRO, FijiMacroProcessor

__all__ = ["FijiMacroProcessor", "ROLE_MODEL_MACRO"]
