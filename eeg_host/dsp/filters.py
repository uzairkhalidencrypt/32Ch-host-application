"""
Stateful Real-Time NumPy/SciPy DSP Pipeline for 32-channel EEG.

Features:
  - Per-channel gain & Vref conversion to microvolts (uV)
  - Stateful Butterworth IIR High-Pass (DC removal), Low-Pass, and 50/60 Hz Notch filters
    using Second-Order Sections (SOS) for numerical stability
  - Gap-aware filter state reset so packet drops never cause filter ringing across segments
  - Optional Common Average Reference (CAR) across active channels
"""

from dataclasses import dataclass, field
from typing import Sequence

from ..protocol.constants import ADC_SCALE_DENOM, CHANNEL_COUNT, DEFAULT_GAIN, DEFAULT_VREF

try:
    import numpy as np
    from scipy import signal as scipy_signal

    HAS_SCIPY = True
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
    scipy_signal = None  # type: ignore[assignment]
    HAS_SCIPY = False


@dataclass(slots=True)
class DspConfig:
    """User-configurable real-time DSP parameters."""

    sample_rate: int = 250
    vref: float = DEFAULT_VREF
    gains: list[float] = field(default_factory=lambda: [float(DEFAULT_GAIN)] * CHANNEL_COUNT)
    enable_dc_hpf: bool = True
    hpf_cutoff_hz: float = 0.5
    enable_notch: bool = True
    notch_freq_hz: float = 50.0  # 50 Hz or 60 Hz
    notch_q: float = 30.0
    enable_lpf: bool = True
    lpf_cutoff_hz: float = 45.0
    enable_car: bool = False
    active_channel_mask: int = 0xFFFFFFFF  # channels included in CAR


class DspPipeline:
    """
    Stateful multi-channel SOS filter pipeline using NumPy and SciPy.
    Processes `(N, 32)` raw integer sample chunks into `(N, 32)` float64 microvolts.
    """

    def __init__(self, config: DspConfig | None = None) -> None:
        self.config = config or DspConfig()
        self._sos_hpf = None
        self._zi_hpf = None
        self._sos_notch = None
        self._zi_notch = None
        self._sos_lpf = None
        self._zi_lpf = None
        self.rebuild_filters()

    def update_config(self, **kwargs: object) -> None:
        need_rebuild = False
        for k, v in kwargs.items():
            if hasattr(self.config, k):
                setattr(self.config, k, v)
                if k in (
                    "sample_rate",
                    "enable_dc_hpf",
                    "hpf_cutoff_hz",
                    "enable_notch",
                    "notch_freq_hz",
                    "notch_q",
                    "enable_lpf",
                    "lpf_cutoff_hz",
                ):
                    need_rebuild = True
        if need_rebuild:
            self.rebuild_filters()

    def set_gains(self, gains: Sequence[float]) -> None:
        if len(gains) != CHANNEL_COUNT:
            raise ValueError(f"Expected {CHANNEL_COUNT} gains, got {len(gains)}")
        self.config.gains = [float(g) for g in gains]

    def rebuild_filters(self) -> None:
        """Design SOS filter sections and initialize zero-state memories."""
        if not HAS_SCIPY:
            return
        fs = float(self.config.sample_rate)
        nyq = 0.5 * fs

        if self.config.enable_dc_hpf and 0.05 < self.config.hpf_cutoff_hz < nyq * 0.9:
            self._sos_hpf = scipy_signal.butter(
                2, self.config.hpf_cutoff_hz, btype="highpass", fs=fs, output="sos"
            )
            self._zi_hpf = np.zeros((self._sos_hpf.shape[0], 2, CHANNEL_COUNT), dtype=np.float64)
        else:
            self._sos_hpf = None
            self._zi_hpf = None

        if self.config.enable_notch and 1.0 < self.config.notch_freq_hz < nyq * 0.95:
            b, a = scipy_signal.iirnotch(self.config.notch_freq_hz, self.config.notch_q, fs=fs)
            self._sos_notch = scipy_signal.tf2sos(b, a)
            self._zi_notch = np.zeros((self._sos_notch.shape[0], 2, CHANNEL_COUNT), dtype=np.float64)
        else:
            self._sos_notch = None
            self._zi_notch = None

        if self.config.enable_lpf and 1.0 < self.config.lpf_cutoff_hz < nyq * 0.95:
            self._sos_lpf = scipy_signal.butter(
                4, self.config.lpf_cutoff_hz, btype="lowpass", fs=fs, output="sos"
            )
            self._zi_lpf = np.zeros((self._sos_lpf.shape[0], 2, CHANNEL_COUNT), dtype=np.float64)
        else:
            self._sos_lpf = None
            self._zi_lpf = None

    def reset_states(self, initial_uv: "np.ndarray | None" = None) -> None:
        """Reset filter delay states, optionally seeding HPF steady-state to avoid step transient."""
        if not HAS_SCIPY:
            return
        if self._sos_hpf is not None and self._zi_hpf is not None:
            if initial_uv is not None:
                zi_unit = scipy_signal.sosfilt_zi(self._sos_hpf)  # (n_sections, 2)
                self._zi_hpf = zi_unit[:, :, None] * initial_uv[None, None, :]
            else:
                self._zi_hpf.fill(0.0)
        if self._zi_notch is not None:
            if initial_uv is not None and self._sos_notch is not None and not self.config.enable_dc_hpf:
                zi_unit = scipy_signal.sosfilt_zi(self._sos_notch)
                self._zi_notch = zi_unit[:, :, None] * initial_uv[None, None, :]
            else:
                self._zi_notch.fill(0.0)
        if self._zi_lpf is not None:
            if initial_uv is not None and self._sos_lpf is not None and not self.config.enable_dc_hpf:
                zi_unit = scipy_signal.sosfilt_zi(self._sos_lpf)
                self._zi_lpf = zi_unit[:, :, None] * initial_uv[None, None, :]
            else:
                self._zi_lpf.fill(0.0)

    def counts_to_microvolts(self, raw_counts: "np.ndarray") -> "np.ndarray":
        """Scale `(N, 32)` signed 24-bit integers to `(N, 32)` float64 microvolts."""
        if not HAS_SCIPY:
            raise RuntimeError("NumPy and SciPy are required for DspPipeline")
        gains_arr = np.asarray(self.config.gains, dtype=np.float64)
        scale = (self.config.vref * 1e6) / (gains_arr * ADC_SCALE_DENOM)
        return raw_counts.astype(np.float64) * scale[None, :]

    def process_chunk(
        self,
        raw_counts: "np.ndarray",
        gap_markers: "np.ndarray | None" = None,
    ) -> "np.ndarray":
        """
        Convert raw ADC counts `(N, 32)` to microvolts and apply enabled filters.
        Splits processing around `gap_markers != 0` to reset filter state cleanly.
        """
        if not HAS_SCIPY:
            raise RuntimeError("NumPy and SciPy are required for DspPipeline")
        if raw_counts.shape[0] == 0:
            return np.empty((0, CHANNEL_COUNT), dtype=np.float64)

        uv = self.counts_to_microvolts(raw_counts)

        # Split at gap boundaries so discontinuous samples do not contaminate IIR memory
        if gap_markers is not None and np.any(gap_markers):
            split_indices = np.flatnonzero(gap_markers)
            boundaries = sorted(set([0, *split_indices.tolist(), uv.shape[0]]))
        else:
            boundaries = [0, uv.shape[0]]

        out = np.empty_like(uv)
        for idx in range(len(boundaries) - 1):
            s = boundaries[idx]
            e = boundaries[idx + 1]
            if e <= s:
                continue
            seg = uv[s:e]
            if s > 0:
                self.reset_states(seg[0])

            y = seg
            if self._sos_hpf is not None and self._zi_hpf is not None:
                y, self._zi_hpf = scipy_signal.sosfilt(self._sos_hpf, y, axis=0, zi=self._zi_hpf)
            if self._sos_notch is not None and self._zi_notch is not None:
                y, self._zi_notch = scipy_signal.sosfilt(self._sos_notch, y, axis=0, zi=self._zi_notch)
            if self._sos_lpf is not None and self._zi_lpf is not None:
                y, self._zi_lpf = scipy_signal.sosfilt(self._sos_lpf, y, axis=0, zi=self._zi_lpf)

            if self.config.enable_car:
                active = [ch for ch in range(CHANNEL_COUNT) if self.config.active_channel_mask & (1 << ch)]
                if active:
                    ref = np.mean(y[:, active], axis=1, keepdims=True)
                    y = y - ref

            out[s:e] = y

        return out
