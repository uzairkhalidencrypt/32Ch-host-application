"""
Real-time Welch PSD / FFT spectrum and EEG Band Power calculation.

Enforces PDF p.17 rule:
  - Do NOT compute continuous spectrum across packet gaps; truncate to the
    latest contiguous gap-free segment and report `gap_truncated` status.
"""

from dataclasses import dataclass

try:
    import numpy as np
    from scipy import signal as scipy_signal

    HAS_SCIPY = True
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
    scipy_signal = None  # type: ignore[assignment]
    HAS_SCIPY = False


BAND_DEFINITIONS: tuple[tuple[str, float, float], ...] = (
    ("Delta", 0.5, 4.0),
    ("Theta", 4.0, 8.0),
    ("Alpha", 8.0, 13.0),
    ("Beta", 13.0, 30.0),
    ("Gamma", 30.0, 45.0),
)


@dataclass(slots=True)
class SpectralResult:
    """Computed PSD and EEG band powers for a single channel."""

    freqs_hz: object  # np.ndarray
    psd_uv2_hz: object  # np.ndarray
    band_powers_uv2: dict[str, float]
    band_relative_pct: dict[str, float]
    total_power_uv2: float
    samples_used: int
    gap_truncated: bool


def compute_psd_and_bands(
    signal_uv: "np.ndarray",
    sample_rate: int,
    gap_markers: "np.ndarray | None" = None,
    max_freq_hz: float = 65.0,
) -> SpectralResult:
    """
    Compute Welch Power Spectral Density and standard EEG band powers on `signal_uv` (1D uV array).
    If `gap_markers` contains non-zero entries, uses only samples after the most recent gap.
    """
    if not HAS_SCIPY:
        raise RuntimeError("NumPy and SciPy are required for spectral analysis")

    data = np.asarray(signal_uv, dtype=np.float64)
    gap_truncated = False
    if gap_markers is not None and len(gap_markers) == len(data):
        gap_idxs = np.flatnonzero(gap_markers)
        if len(gap_idxs) > 0:
            last_gap = int(gap_idxs[-1])
            data = data[last_gap:]
            gap_truncated = True

    n = len(data)
    if n < 16:
        empty = np.array([], dtype=np.float64)
        return SpectralResult(
            freqs_hz=empty,
            psd_uv2_hz=empty,
            band_powers_uv2={name: 0.0 for name, _, _ in BAND_DEFINITIONS},
            band_relative_pct={name: 0.0 for name, _, _ in BAND_DEFINITIONS},
            total_power_uv2=0.0,
            samples_used=n,
            gap_truncated=gap_truncated,
        )

    nperseg = min(n, max(64, int(sample_rate * 2)))
    freqs, psd = scipy_signal.welch(
        data,
        fs=float(sample_rate),
        window="hann",
        nperseg=nperseg,
        noverlap=nperseg // 2,
        detrend="constant",
        scaling="density",
    )

    mask_view = freqs <= max_freq_hz
    freqs_out = freqs[mask_view]
    psd_out = psd[mask_view]

    df = float(freqs[1] - freqs[0]) if len(freqs) > 1 else 1.0
    band_powers: dict[str, float] = {}
    for name, f_lo, f_hi in BAND_DEFINITIONS:
        bmask = (freqs >= f_lo) & (freqs < f_hi)
        if np.any(bmask):
            band_powers[name] = float(np.trapezoid(psd[bmask], freqs[bmask])) if hasattr(np, "trapezoid") else float(np.trapz(psd[bmask], freqs[bmask]))
        else:
            band_powers[name] = 0.0

    total_power = sum(band_powers.values())
    if total_power > 0.0:
        band_rel = {name: (val / total_power) * 100.0 for name, val in band_powers.items()}
    else:
        band_rel = {name: 0.0 for name in band_powers}

    return SpectralResult(
        freqs_hz=freqs_out,
        psd_uv2_hz=psd_out,
        band_powers_uv2=band_powers,
        band_relative_pct=band_rel,
        total_power_uv2=total_power,
        samples_used=n,
        gap_truncated=gap_truncated,
    )
