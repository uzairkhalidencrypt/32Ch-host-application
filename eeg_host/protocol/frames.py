"""
Binary frame serialization and deserialization for STM32H743 + 4x ADS1299 protocol.

Strictly enforces:
  - Little-Endian (LE) multi-byte integers for headers, counters, CRCs, and commands.
  - Big-Endian 24-bit signed two's complement ADC samples via explicit bit-shifting.
  - CRC-16/CCITT-FALSE verification.
"""

import struct
from typing import Iterable

from .constants import (
    ADC_SCALE_DENOM,
    CHANNEL_COUNT,
    CONTROL_FRAME_LEN,
    CONTROL_TYPE_COMMAND,
    CONTROL_TYPE_EVENT,
    CONTROL_TYPE_RESPONSE,
    CONTROL_VERSION_V2,
    CONTROL_VERSION_V3,
    DATA_FRAME_LEN,
    DATA_FRAME_TYPE,
    DATA_FRAME_VERSION,
    DEFAULT_GAIN,
    DEFAULT_VREF,
    EventId,
    FRAME_MAGIC,
    MAX_CONTROL_PAYLOAD,
    SUPPORTED_SAMPLE_RATES,
)
from .crc import crc16_ccitt_false
from .models import (
    ChannelConfig,
    ControlResponse,
    DeviceCounters,
    DeviceEvent,
    DeviceInfo,
    DeviceStatus,
    ParsedSampleFrame,
    RecordInfo,
)

# Pre-compiled struct formats for hot-path performance
_DATA_HDR_STRUCT = struct.Struct("<2sBBIIQHBb")
# Note: offset 23 flags is u8, let's unpack with B instead of b!
_DATA_HEADER_STRUCT = struct.Struct("<2sBBIIQHBB")  # 2+1+1+4+4+8+2+1+1 = 24 bytes
_CTRL_HEADER_STRUCT = struct.Struct("<2sBBHHH")     # 2+1+1+2+2+2 = 10 bytes
_CRC_STRUCT = struct.Struct("<H")
_INFO_STRUCT = struct.Struct("<BBBBBBHHB")          # 11 bytes
_STATUS_STRUCT = struct.Struct("<BBBBBBBB4BI")      # 16 bytes
_COUNTERS_STRUCT = struct.Struct("<IIII")           # 16 bytes
_EVENT_CFG_STRUCT = struct.Struct("<BH")            # 3 bytes


def decode_24bit_signed(b0: int, b1: int, b2: int) -> int:
    """
    Convert 3 bytes (MSB=b0, MID=b1, LSB=b2) to signed 32-bit Python int.

    Matches specification:
      val = (b0 << 16) | (b1 << 8) | b2
      if val & 0x800000:
          val -= 0x1000000
    """
    val = (b0 << 16) | (b1 << 8) | b2
    if val & 0x800000:
        val -= 0x1000000
    return val


def decode_channels_raw(payload_96: bytes | bytearray | memoryview) -> tuple[int, ...]:
    """Decode 96 bytes (32 channels x 3 bytes MSB, MID, LSB) into 32 signed ints."""
    if len(payload_96) != 96:
        raise ValueError(f"Expected 96 channel bytes, got {len(payload_96)}")
    out: list[int] = [0] * CHANNEL_COUNT
    mv = memoryview(payload_96)
    for ch in range(CHANNEL_COUNT):
        off = ch * 3
        val = (mv[off] << 16) | (mv[off + 1] << 8) | mv[off + 2]
        if val & 0x800000:
            val -= 0x1000000
        out[ch] = val
    return tuple(out)


def counts_to_volts(
    code: int,
    gain: float = DEFAULT_GAIN,
    vref: float = DEFAULT_VREF,
) -> float:
    """Convert raw 24-bit signed ADC integer to volts."""
    if gain <= 0:
        raise ValueError(f"Channel gain must be positive, got {gain}")
    return code * vref / (gain * ADC_SCALE_DENOM)


def parse_data_frame(frame: bytes | bytearray | memoryview, verify_crc: bool = True) -> ParsedSampleFrame:
    """Parse a 122-byte EEG_DATA_FRAME (version 0x02, type 0x01)."""
    if len(frame) != DATA_FRAME_LEN:
        raise ValueError(f"Expected {DATA_FRAME_LEN} bytes, got {len(frame)}")

    magic, ver, typ, session_id, sample_index, timestamp_us, sample_rate, ch_count, flags = (
        _DATA_HEADER_STRUCT.unpack_from(frame, 0)
    )
    if magic != FRAME_MAGIC:
        raise ValueError(f"Invalid magic: {magic.hex()}")
    if ver != DATA_FRAME_VERSION or typ != DATA_FRAME_TYPE:
        raise ValueError(f"Unexpected data version/type: {ver:#04x}/{typ:#04x}")
    if ch_count != CHANNEL_COUNT:
        raise ValueError(f"Invalid channel_count: {ch_count}")
    if sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(f"Unsupported sample_rate: {sample_rate}")

    if verify_crc:
        expected_crc = _CRC_STRUCT.unpack_from(frame, 120)[0]
        actual_crc = crc16_ccitt_false(memoryview(frame)[:120])
        if expected_crc != actual_crc:
            raise ValueError(f"Data frame CRC mismatch: expected {expected_crc:#06x}, got {actual_crc:#06x}")

    raw_counts = decode_channels_raw(memoryview(frame)[24:120])
    return ParsedSampleFrame(
        session_id=session_id,
        sample_index=sample_index,
        timestamp_us=timestamp_us,
        sample_rate=sample_rate,
        channel_count=ch_count,
        flags=flags,
        raw_counts=raw_counts,
        raw_frame=bytes(frame),
    )


def build_command(
    cmd: int,
    tid: int,
    payload: bytes = b"",
    version: int = CONTROL_VERSION_V3,
) -> bytes:
    """
    Construct a 32-byte binary control command frame (type 0x10).

    Pad bytes after `payload` up to 20 bytes are zeroed and included in CRC.
    """
    if version not in (CONTROL_VERSION_V2, CONTROL_VERSION_V3):
        raise ValueError(f"Unsupported control protocol version: {version}")
    if len(payload) > MAX_CONTROL_PAYLOAD:
        raise ValueError(f"Payload length {len(payload)} exceeds max {MAX_CONTROL_PAYLOAD} bytes")
    if not (0 <= tid <= 0xFFFF):
        raise ValueError(f"transaction_id out of u16 range: {tid}")
    if not (0 <= cmd <= 0xFFFF):
        raise ValueError(f"command out of u16 range: {cmd}")

    header = _CTRL_HEADER_STRUCT.pack(
        FRAME_MAGIC,
        version,
        CONTROL_TYPE_COMMAND,
        cmd,
        tid,
        len(payload),
    )
    body = header + payload + bytes(MAX_CONTROL_PAYLOAD - len(payload))
    crc_val = crc16_ccitt_false(body)
    return body + _CRC_STRUCT.pack(crc_val)


def parse_control_frame(
    frame: bytes | bytearray | memoryview,
    verify_crc: bool = True,
) -> ControlResponse | DeviceEvent:
    """Parse a 32-byte response (0x11) or event (0x12) frame."""
    if len(frame) != CONTROL_FRAME_LEN:
        raise ValueError(f"Expected {CONTROL_FRAME_LEN} bytes, got {len(frame)}")

    magic, ver, typ, cmd_or_evt, tid, plen = _CTRL_HEADER_STRUCT.unpack_from(frame, 0)
    if magic != FRAME_MAGIC:
        raise ValueError(f"Invalid magic: {magic.hex()}")
    if ver not in (CONTROL_VERSION_V2, CONTROL_VERSION_V3):
        raise ValueError(f"Unsupported control version: {ver:#04x}")
    if plen > MAX_CONTROL_PAYLOAD:
        raise ValueError(f"Invalid payload_length: {plen}")

    if verify_crc:
        expected_crc = _CRC_STRUCT.unpack_from(frame, 30)[0]
        actual_crc = crc16_ccitt_false(memoryview(frame)[:30])
        if expected_crc != actual_crc:
            raise ValueError(f"Control frame CRC mismatch: expected {expected_crc:#06x}, got {actual_crc:#06x}")

    payload_slice = bytes(memoryview(frame)[10 : 10 + plen])
    raw_bytes = bytes(frame)

    if typ == CONTROL_TYPE_RESPONSE:
        if plen < 1:
            raise ValueError("Response frame payload_length must be >= 1 for status byte")
        status = payload_slice[0]
        data = payload_slice[1:]
        return ControlResponse(
            version=ver,
            command=cmd_or_evt,
            transaction_id=tid,
            status=status,
            data=data,
            raw_frame=raw_bytes,
        )
    elif typ == CONTROL_TYPE_EVENT:
        cfg_rev = None
        orig_cmd = None
        if cmd_or_evt in (EventId.CONFIG_CHANGED, EventId.CONFIG_FAILED) and len(payload_slice) >= 3:
            cfg_rev, orig_cmd = _EVENT_CFG_STRUCT.unpack_from(payload_slice, 0)
        return DeviceEvent(
            version=ver,
            event_id=cmd_or_evt,
            payload=payload_slice,
            config_rev=cfg_rev,
            original_command=orig_cmd,
            raw_frame=raw_bytes,
        )
    else:
        raise ValueError(f"Unexpected control frame type: {typ:#04x}")


def build_channel_mask(channels_1_based: Iterable[int]) -> int:
    """Build 32-bit channel bitmask where CH1 -> bit0 and CH32 -> bit31."""
    mask = 0
    for ch in channels_1_based:
        if not (1 <= ch <= CHANNEL_COUNT):
            raise ValueError(f"Channel index must be 1..32, got {ch}")
        mask |= 1 << (ch - 1)
    return mask


def parse_device_info(data: bytes) -> DeviceInfo:
    """Decode GET_INFO d[0..10] (11 bytes)."""
    if len(data) < 11:
        raise ValueError(f"GET_INFO requires 11 bytes, got {len(data)}")
    proto_ver, fw_maj, fw_min, hw_rev, ch_cnt, ads_cnt, caps, sr, cfg_rev = _INFO_STRUCT.unpack_from(data, 0)
    return DeviceInfo(
        proto_ver=proto_ver,
        fw_major=fw_maj,
        fw_minor=fw_min,
        hw_rev=hw_rev,
        channel_count=ch_cnt,
        ads_count=ads_cnt,
        capabilities=caps,
        sample_rate=sr,
        config_rev=cfg_rev,
    )


def parse_device_status(data: bytes) -> DeviceStatus:
    """Decode GET_STATUS d[0..15] (16 bytes)."""
    if len(data) < 16:
        raise ValueError(f"GET_STATUS requires 16 bytes, got {len(data)}")
    unpacked = _STATUS_STRUCT.unpack_from(data, 0)
    return DeviceStatus(
        mode=unpacked[0],
        ads_state=unpacked[1],
        transport=unpacked[2],
        streaming=bool(unpacked[3]),
        recording=bool(unpacked[4]),
        ads_error=unpacked[5],
        sd_error=unpacked[6],
        esp_ready=bool(unpacked[7]),
        device_ids=(unpacked[8], unpacked[9], unpacked[10], unpacked[11]),
        session_id=unpacked[12],
    )


def parse_device_counters(data: bytes) -> DeviceCounters:
    """Decode GET_COUNTERS d[0..15] (4 x u32 LE)."""
    if len(data) < 16:
        raise ValueError(f"GET_COUNTERS requires 16 bytes, got {len(data)}")
    ovr, sync_err, spi_err, app_drop = _COUNTERS_STRUCT.unpack_from(data, 0)
    return DeviceCounters(
        overrun=ovr,
        sync_error=sync_err,
        spi_error=spi_err,
        app_drop=app_drop,
    )


def parse_channel_cfg_response(data: bytes, offset: int, count: int) -> list[ChannelConfig]:
    """Decode GET_CHANNEL_CFG response d[0 .. 2*count-1]."""
    expected_len = 2 * count
    if len(data) < expected_len:
        raise ValueError(f"Expected {expected_len} bytes for {count} channels, got {len(data)}")
    configs: list[ChannelConfig] = []
    for i in range(count):
        b0 = data[2 * i]
        b1 = data[2 * i + 1]
        mode = (b0 >> 4) & 0x0F
        gain_code = b0 & 0x0F
        configs.append(
            ChannelConfig(
                channel_index=offset + i,
                mode=mode,
                gain_code=gain_code,
                srb2=bool(b1 & 0x01),
                bias_p=bool(b1 & 0x02),
                bias_n=bool(b1 & 0x04),
                powered_down=bool(b1 & 0x08),
            )
        )
    return configs


def parse_record_info(data: bytes) -> RecordInfo:
    """Decode GET_RECORD_INFO d[0..4]."""
    if len(data) < 5:
        raise ValueError(f"GET_RECORD_INFO requires 5 bytes, got {len(data)}")
    frames_written, sd_err = struct.unpack_from("<IB", data, 0)
    return RecordInfo(frames_written=frames_written, sd_error=sd_err)


def parse_config_event(event: DeviceEvent) -> tuple[int, int] | None:
    """Return (config_rev, original_command) if event is CONFIG_CHANGED or CONFIG_FAILED."""
    if event.config_rev is not None and event.original_command is not None:
        return (event.config_rev, event.original_command)
    return None
