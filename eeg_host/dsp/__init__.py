"""Real-time NumPy/SciPy digital signal processing and spectral analysis."""

from .filters import DspConfig, DspPipeline
from .spectral import BAND_DEFINITIONS, SpectralResult, compute_psd_and_bands

__all__ = [
    "DspConfig",
    "DspPipeline",
    "BAND_DEFINITIONS",
    "SpectralResult",
    "compute_psd_and_bands",
]
