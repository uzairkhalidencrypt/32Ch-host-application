"""Typed dataclasses representing decoded frames, device telemetry, and configuration."""

from dataclasses import dataclass
from .constants import AdsState, GAIN_CODE_MAP, CHANNEL_MODE_NAMES, FLAG_NAMES


@dataclass(slots=True)
class ParsedSampleFrame:
    """Decoded 122-byte EEG sampling data frame (type 0x01)."""

    session_id: int
    sample_index: int
    timestamp_us: int
    sample_rate: int
    channel_count: int
    flags: int
    raw_counts: tuple[int, ...]  # 32 signed 24-bit integers (-8388608 .. +8388607)
    raw_frame: bytes = b""

    @property
    def active_flags(self) -> list[str]:
        return [name for mask, name in FLAG_NAMES.items() if self.flags & mask]


@dataclass(slots=True)
class ControlResponse:
    """Decoded 32-byte control response frame (type 0x11)."""

    version: int
    command: int
    transaction_id: int
    status: int
    data: bytes  # d[] excluding status byte (0..19 bytes)
    raw_frame: bytes = b""

    @property
    def is_ok(self) -> bool:
        return self.status == 0


@dataclass(slots=True)
class DeviceEvent:
    """Decoded 32-byte asynchronous event frame (type 0x12)."""

    version: int
    event_id: int
    payload: bytes
    config_rev: int | None = None
    original_command: int | None = None
    raw_frame: bytes = b""


@dataclass(slots=True)
class DeviceInfo:
    """Decoded GET_INFO (0x0002) response payload d[0..10]."""

    proto_ver: int
    fw_major: int
    fw_minor: int
    hw_rev: int
    channel_count: int
    ads_count: int
    capabilities: int
    sample_rate: int
    config_rev: int

    @property
    def firmware_version_str(self) -> str:
        return f"{self.fw_major}.{self.fw_minor}"


@dataclass(slots=True)
class DeviceStatus:
    """Decoded GET_STATUS (0x0003) response payload d[0..15]."""

    mode: int  # 0=Normal, 1=ESP boot bridge
    ads_state: int
    transport: int  # 0=USB, 1=Wi-Fi
    streaming: bool
    recording: bool
    ads_error: int
    sd_error: int
    esp_ready: bool
    device_ids: tuple[int, int, int, int]
    session_id: int

    @property
    def ads_state_name(self) -> str:
        try:
            return AdsState(self.ads_state).name
        except ValueError:
            return f"UNKNOWN({self.ads_state})"


@dataclass(slots=True)
class DeviceCounters:
    """Decoded GET_COUNTERS (0x0004) response payload."""

    overrun: int
    sync_error: int
    spi_error: int
    app_drop: int


@dataclass(slots=True)
class ChannelConfig:
    """Per-channel ADS1299 configuration decoded from GET_CHANNEL_CFG."""

    channel_index: int  # 0..31 (CH1..CH32)
    mode: int  # 0..8
    gain_code: int  # 0..6
    srb2: bool = False
    bias_p: bool = False
    bias_n: bool = False
    powered_down: bool = False

    @property
    def gain(self) -> int:
        return GAIN_CODE_MAP.get(self.gain_code, 24)

    @property
    def mode_name(self) -> str:
        return CHANNEL_MODE_NAMES.get(self.mode, f"Mode({self.mode})")

    @property
    def flags_byte(self) -> int:
        """Return 3-bit flags byte for SET_CHANNEL_FLAGS (bit0=SRB2, bit1=BIAS_P, bit2=BIAS_N)."""
        val = 0
        if self.srb2:
            val |= 0x01
        if self.bias_p:
            val |= 0x02
        if self.bias_n:
            val |= 0x04
        return val


@dataclass(slots=True)
class RecordInfo:
    """Decoded GET_RECORD_INFO (0x0203) response."""

    frames_written: int
    sd_error: int


@dataclass(slots=True)
class GapRecord:
    """Represents a detected discontinuity in sample_index or session."""

    host_time_s: float
    session_id: int
    prev_sample_index: int
    curr_sample_index: int
    missing_samples: int
    prev_timestamp_us: int
    curr_timestamp_us: int
    reason: str = "SAMPLE_INDEX_GAP"
