"""PhysioCore: a simulated endocrine, blood, receptor, autonomic and vitals layer."""

from pathlib import Path

from .bus import BUS_PHYSICAL, SYSTEM_PHYSIO, LocalBus
from .physio_core import PhysioCore

# The bundled configuration (it loads hormone_spec_ml.yaml from the same folder).
DEFAULT_CONFIG = str(Path(__file__).resolve().parent / "configs" / "PhysioCore_configs.yaml")

__all__ = ["PhysioCore", "LocalBus", "BUS_PHYSICAL", "SYSTEM_PHYSIO", "DEFAULT_CONFIG"]
