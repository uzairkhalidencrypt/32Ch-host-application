# 32-Channel EEG Desktop Host Application (`STM32H743 + 4x ADS1299 + ESP32-C3`)

Production-grade Python 3.11+ PyQt6 desktop instrumentation host for real-time 32-channel biomedical signal acquisition, digital signal processing, impedance/lead-off diagnostics, and raw binary recording.

## Architecture
- **Protocol Layer (`eeg_host/protocol/`)**:
  - Exact binary framing (`A5 5A`) with C-accelerated `CRC-16/CCITT-FALSE` (`0x1021`, `0xFFFF`).
  - Type `0x01` 122-byte sampling frame parser with explicit 24-bit two's complement bit-shift decoding and gain-aware voltage conversion (`volts = code * Vref / (gain * 8388608)`).
  - Type `0x10/0x11/0x12` 32-byte control command, response, and asynchronous event codecs (v3 + legacy v2 command table).
  - High-speed `FrameParser` handling split packets, sticky frames, out-of-frame ASCII boot logs, and single-byte resynchronization.
- **Core & Threading (`eeg_host/core/`, `eeg_host/transport/`)**:
  - Dedicated background `AcquisitionWorker` thread isolating USB CDC (`pyserial`), Wi-Fi TCP (`192.168.4.1:3333`), and the built-in `HardwareSimulator` from the UI thread.
  - Pre-allocated circular `SampleRingBuffer` supporting lossless `drain_unread()` for DSP/recording and non-destructive `read_latest()` for rendering.
  - `SequenceTracker` detecting modulo-$2^{32}$ `sample_index` gaps, timestamp jumps, and session transitions without compressing missing samples away.
  - `SessionManager` implementing serialized `transaction_id` matching, separate command/impedance/reinit timeouts, the 4-step recommended init sequence, and `SessionRecorder` (`.bin` + `.meta.json` sidecar + CSV export).
- **Real-Time DSP (`eeg_host/dsp/`)**:
  - Stateful SciPy SOS Butterworth HPF (DC removal), 50/60 Hz IIR Notch, LPF, and optional Common Average Reference (CAR) with gap-aware filter state reset.
  - Gap-truncated Welch PSD & EEG Band Power (Delta, Theta, Alpha, Beta, Gamma).
- **Desktop UI (`eeg_host/ui/`)**:
  - 30+ FPS 32-channel `WaveformWidget` using min/max pixel-column envelope decimation and discontinuity markers.
  - `SpectrumWidget`, `ChannelConfigDialog` (gain, mode, SRB2/BIAS_P/BIAS_N, lead-off, impedance with `OL` handling), and `RegisterDebugDialog` (`DEBUG_UNLOCK`, `REG_READ/WRITE`, `ADS_REINIT`, ESP32 HTTP API).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python3 main.py
```

Select **Hardware Simulator (32CH)** to test 32-channel streaming at 250 / 500 / 1000 SPS immediately without physical hardware.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
