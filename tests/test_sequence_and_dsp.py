"""Sequence continuity tracking (mod-2^32, gaps) and NumPy/SciPy DSP tests."""

import importlib.util
import unittest

from eeg_host.core.sequence import SequenceTracker

HAS_SCIPY = (
    importlib.util.find_spec("numpy") is not None
    and importlib.util.find_spec("scipy") is not None
)


class TestSequenceAndDsp(unittest.TestCase):
    def test_modulo_u32_wraparound_is_contiguous(self) -> None:
        tr = SequenceTracker()
        self.assertIsNone(tr.update(1, 0xFFFFFFFE, 1000, 1000))
        self.assertIsNone(tr.update(1, 0xFFFFFFFF, 2000, 1000))
        self.assertIsNone(tr.update(1, 0x00000000, 3000, 1000))
        self.assertIsNone(tr.update(1, 0x00000001, 4000, 1000))
        self.assertEqual(tr.total_missing_samples, 0)
        self.assertEqual(len(tr.gap_history), 0)

    def test_gap_and_session_change_detection(self) -> None:
        tr = SequenceTracker()
        self.assertIsNone(tr.update(1, 10, 10_000, 250))
        gap = tr.update(1, 14, 26_000, 250)  # missing 11, 12, 13 -> 3 samples
        self.assertIsNotNone(gap)
        assert gap is not None
        self.assertEqual(gap.missing_samples, 3)
        self.assertEqual(tr.total_missing_samples, 3)

        sess_gap = tr.update(2, 0, 30_000, 250)
        self.assertIsNotNone(sess_gap)
        assert sess_gap is not None
        self.assertIn("SESSION_CHANGE", sess_gap.reason)
        self.assertEqual(tr.session_switches, 1)

    @unittest.skipUnless(HAS_SCIPY, "NumPy and SciPy required for DSP tests")
    def test_dsp_notch_hpf_and_gap_truncated_psd(self) -> None:
        import numpy as np
        from eeg_host.dsp import DspConfig, DspPipeline, compute_psd_and_bands

        fs = 250
        t = np.arange(fs * 4) / fs
        # 10 Hz alpha (30 uV) + 50 Hz mains (200 uV) + 10 mV DC offset
        uv_in = 10_000.0 + 30.0 * np.sin(2 * np.pi * 10.0 * t) + 200.0 * np.sin(2 * np.pi * 50.0 * t)
        counts_1ch = np.round(uv_in * 1e-6 * 24 * 8388608.0 / 4.5).astype(np.int32)
        raw = np.tile(counts_1ch[:, None], (1, 32))

        pipe = DspPipeline(
            DspConfig(sample_rate=fs, enable_dc_hpf=True, enable_notch=True, notch_freq_hz=50.0, enable_lpf=True)
        )
        pipe.reset_states(pipe.counts_to_microvolts(raw[:1])[0])
        out = pipe.process_chunk(raw)

        # Steady state after first 1s: DC offset and 50 Hz removed, 10 Hz retained
        steady = out[fs:, 0]
        self.assertLess(abs(np.mean(steady)), 3.0)
        psd_res = compute_psd_and_bands(steady, sample_rate=fs)
        self.assertGreater(psd_res.band_powers_uv2["Alpha"], psd_res.band_powers_uv2["Gamma"])
        self.assertFalse(psd_res.gap_truncated)

        # Gap marker test: PSD must truncate before the gap
        gaps = np.zeros(len(steady), dtype=np.uint8)
        gaps[len(steady) // 2] = 1
        psd_gapped = compute_psd_and_bands(steady, sample_rate=fs, gap_markers=gaps)
        self.assertTrue(psd_gapped.gap_truncated)
        self.assertEqual(psd_gapped.samples_used, len(steady) - len(steady) // 2)


if __name__ == "__main__":
    unittest.main()
