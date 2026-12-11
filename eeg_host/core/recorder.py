"""
Host-side recording and offline SD-card binary importer/exporter.

Per protocol specification (p.7 & p.17):
  - Firmware SD files are named `EEG_%08lX.bin` and contain raw concatenated 122-byte
    sampling frames with NO header and NO channel gain/Vref metadata.
  - Therefore, the host recorder saves BOTH:
      1) Raw 122-byte binary frames (`EEG_<session:08X>.bin`)
      2) Companion JSON metadata sidecar (`EEG_<session:08X>.meta.json`) storing
         per-channel `gain_code`, `mode`, `flags`, `sample_rate`, `vref`, `vref_source`,
         `device_info`, `gap_events`, and `config_events`.
  - Also supports exporting decoded microvolt CSV files with explicit gap/flag columns.
"""

import csv
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Iterable

from ..protocol.constants import CHANNEL_COUNT, DATA_FRAME_LEN, DEFAULT_GAIN, DEFAULT_VREF
from ..protocol.frames import counts_to_volts, parse_data_frame
from ..protocol.models import ChannelConfig, DeviceInfo, GapRecord, ParsedSampleFrame


class SessionRecorder:
    """Streams raw 122-byte EEG frames to disk alongside full acquisition metadata."""

    def __init__(
        self,
        output_dir: str | Path,
        session_id: int,
        sample_rate: int = 250,
        vref: float = DEFAULT_VREF,
        vref_source: str = "ADS1299_INT_4.5V",
        device_info: DeviceInfo | None = None,
        channel_configs: list[ChannelConfig] | None = None,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.sample_rate = sample_rate
        self.vref = vref
        self.vref_source = vref_source
        self.device_info = device_info
        self.channel_configs = list(channel_configs) if channel_configs else [
            ChannelConfig(channel_index=i, mode=0, gain_code=6) for i in range(CHANNEL_COUNT)
        ]
        self.started_utc = datetime.now(timezone.utc).isoformat()
        self.frames_written = 0
        self.gaps: list[dict] = []
        self.events: list[dict] = []

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        base_name = f"EEG_{session_id:08X}_{stamp}"
        self.bin_path = self.output_dir / f"{base_name}.bin"
        self.meta_path = self.output_dir / f"{base_name}.meta.json"
        self._fp = open(self.bin_path, "wb")

    def write_raw_frame(self, raw_frame: bytes) -> None:
        """Append one validated 122-byte frame to the binary recording."""
        if len(raw_frame) != DATA_FRAME_LEN:
            raise ValueError(f"Expected {DATA_FRAME_LEN} bytes, got {len(raw_frame)}")
        self._fp.write(raw_frame)
        self.frames_written += 1

    def record_gap(self, gap: GapRecord) -> None:
        self.gaps.append(asdict(gap))

    def record_event(self, event_name: str, details: dict) -> None:
        self.events.append({
            "utc": datetime.now(timezone.utc).isoformat(),
            "event": event_name,
            "details": details,
        })

    def update_channel_configs(self, configs: list[ChannelConfig]) -> None:
        self.channel_configs = list(configs)

    def flush_metadata(self) -> None:
        """Write/update the JSON metadata sidecar."""
        payload = {
            "format": "EEG32CH_RAW_V2",
            "session_id": self.session_id,
            "sample_rate": self.sample_rate,
            "vref": self.vref,
            "vref_source": self.vref_source,
            "started_utc": self.started_utc,
            "updated_utc": datetime.now(timezone.utc).isoformat(),
            "frames_written": self.frames_written,
            "bin_file": self.bin_path.name,
            "device_info": asdict(self.device_info) if self.device_info else None,
            "channels": [
                {
                    "channel": cfg.channel_index + 1,
                    "gain_code": cfg.gain_code,
                    "gain": cfg.gain,
                    "mode": cfg.mode,
                    "mode_name": cfg.mode_name,
                    "srb2": cfg.srb2,
                    "bias_p": cfg.bias_p,
                    "bias_n": cfg.bias_n,
                    "powered_down": cfg.powered_down,
                }
                for cfg in self.channel_configs
            ],
            "gaps": self.gaps,
            "events": self.events,
        }
        with open(self.meta_path, "w", encoding="utf-8") as mf:
            json.dump(payload, mf, indent=2)

    def close(self) -> Path:
        """Flush binary file and metadata sidecar, then close."""
        if not self._fp.closed:
            self._fp.flush()
            self._fp.close()
        self.flush_metadata()
        return self.bin_path


def read_raw_bin_file(
    bin_path: str | Path,
    verify_crc: bool = True,
) -> list[ParsedSampleFrame]:
    """
    Read an SD-card or host-recorded `.bin` file containing raw 122-byte frames.
    """
    path = Path(bin_path)
    data = path.read_bytes()
    if len(data) % DATA_FRAME_LEN != 0:
        raise ValueError(
            f"File size {len(data)} is not a multiple of {DATA_FRAME_LEN} bytes"
        )
    frames: list[ParsedSampleFrame] = []
    mv = memoryview(data)
    for offset in range(0, len(data), DATA_FRAME_LEN):
        frames.append(parse_data_frame(mv[offset : offset + DATA_FRAME_LEN], verify_crc=verify_crc))
    return frames


def export_frames_to_csv(
    frames: Iterable[ParsedSampleFrame],
    csv_path: str | Path,
    gains: list[float] | None = None,
    vref: float = DEFAULT_VREF,
) -> int:
    """Export parsed frames to a microvolt CSV file with raw metadata columns."""
    ch_gains = gains if gains and len(gains) == CHANNEL_COUNT else [float(DEFAULT_GAIN)] * CHANNEL_COUNT
    out_path = Path(csv_path)
    count = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fp:
        writer = csv.writer(fp)
        header = [
            "session_id",
            "sample_index",
            "timestamp_us",
            "sample_rate",
            "flags",
        ] + [f"CH{i + 1}_uV" for i in range(CHANNEL_COUNT)]
        writer.writerow(header)
        for frame in frames:
            uv_vals = [
                f"{counts_to_volts(frame.raw_counts[ch], gain=ch_gains[ch], vref=vref) * 1e6:.4f}"
                for ch in range(CHANNEL_COUNT)
            ]
            writer.writerow([
                frame.session_id,
                frame.sample_index,
                frame.timestamp_us,
                frame.sample_rate,
                f"0x{frame.flags:02X}",
                *uv_vals,
            ])
            count += 1
    return count
