"""
Protocol-faithful Hardware Simulator for STM32H743 + 4x ADS1299 + ESP32-C3.

Allows full end-to-end validation and UI demonstration without physical hardware:
  - Responds to v3 (and v2) binary control frames with exact CRC16 and status codes
  - Maintains 32-channel register/configuration state, debug unlock window, and SD state
  - Generates 122-byte EEG sampling frames at 250 / 500 / 1000 SPS with realistic
    synthetic multi-rhythm EEG + 50 Hz mains interference + optional test signals
"""

import math
import random
import struct
import time

from ..protocol.constants import (
    ADS_CHIP_COUNT,
    AdsState,
    CHANNEL_COUNT,
    CONTROL_FRAME_LEN,
    CONTROL_TYPE_COMMAND,
    CONTROL_TYPE_EVENT,
    CONTROL_TYPE_RESPONSE,
    CONTROL_VERSION_V2,
    CONTROL_VERSION_V3,
    DATA_FRAME_TYPE,
    DATA_FRAME_VERSION,
    DEBUG_UNLOCK_MAGIC,
    DEFAULT_VREF,
    EventId,
    FRAME_MAGIC,
    GAIN_CODE_MAP,
    IMPEDANCE_OL_RAW,
    MAX_CONTROL_PAYLOAD,
    RATE_CODE_MAP,
    StatusCode,
    TransportType,
    CommandV2,
    CommandV3,
)
from ..protocol.crc import crc16_ccitt_false
from ..protocol.models import ChannelConfig

_DATA_HDR = struct.Struct("<2sBBIIQHBB")
_CTRL_HDR = struct.Struct("<2sBBHHH")
_U16_LE = struct.Struct("<H")


def _encode_24bit_signed(val: int) -> bytes:
    """Encode signed 24-bit integer (-8388608..+8388607) as 3 big-endian bytes."""
    clamped = max(-8388608, min(8388607, int(val)))
    if clamped < 0:
        clamped += 0x1000000
    return bytes(((clamped >> 16) & 0xFF, (clamped >> 8) & 0xFF, clamped & 0xFF))


class HardwareSimulator:
    """In-memory STM32H743 + 4x ADS1299 + ESP32-C3 firmware state machine."""

    def __init__(self) -> None:
        self.proto_ver = 3
        self.fw_major = 3
        self.fw_minor = 0
        self.hw_rev = 0x11
        self.capabilities = 0x01FF

        self.mode = 0  # 0 normal, 1 esp boot
        self.ads_state = AdsState.RUNNING
        self.transport = TransportType.USB_CDC
        self.streaming = False
        self.recording = False
        self.session_id = 1
        self.sample_rate = 250
        self.config_rev = 0

        self.ads_error = 0
        self.sd_error = 0
        self.esp_ready = True
        self.device_ids = (0x3E, 0x3E, 0x3E, 0x3E)

        self.sample_index = 0
        self.timestamp_us = 0
        self.sd_frames_written = 0

        self.overrun_cnt = 0
        self.sync_err_cnt = 0
        self.spi_err_cnt = 0
        self.app_drop_cnt = 0

        self.bias_enabled = True
        self.bias_ref_int = True
        self.srb1_enabled = True
        self.test_sig_enable = False
        self.test_sig_amp = 0
        self.test_sig_freq = 0
        self.leadoff_sense_mask = 0
        self.ol_channels: set[int] = {30}  # Simulate CH31 open-load by default for impedance testing
        self.simulated_impedances_ohm: dict[int, int] = {
            ch: 4200 + ch * 350 for ch in range(CHANNEL_COUNT)
        }

        self._debug_unlock_until: float = 0.0
        self._regs: list[bytearray] = [
            bytearray([0x3E, 0x96, 0xC0, 0xEC, 0x00] + [0x60] * 8 + [0] * 11)
            for _ in range(ADS_CHIP_COUNT)
        ]
        # Default CHnSET = 0x60 (gain 24, mode 0), MISC1 = 0x20 (SRB1 closed)
        for chip in self._regs:
            chip[0x15] = 0x20

        self.channels: list[ChannelConfig] = [
            ChannelConfig(channel_index=i, mode=0, gain_code=6, srb2=False, bias_p=False, bias_n=False)
            for i in range(CHANNEL_COUNT)
        ]

        # Test fault-injection hooks
        self.inject_next_frame_flags: int = 0
        self.inject_skip_samples: int = 0

    def _build_ctrl_frame(self, ver: int, typ: int, cmd_or_evt: int, tid: int, payload: bytes) -> bytes:
        if len(payload) > MAX_CONTROL_PAYLOAD:
            payload = payload[:MAX_CONTROL_PAYLOAD]
        hdr = _CTRL_HDR.pack(FRAME_MAGIC, ver, typ, cmd_or_evt, tid, len(payload))
        body = hdr + payload + bytes(MAX_CONTROL_PAYLOAD - len(payload))
        return body + _U16_LE.pack(crc16_ccitt_false(body))

    def _resp(self, ver: int, cmd: int, tid: int, status: int, data: bytes = b"") -> bytes:
        payload = bytes([status]) + data[: MAX_CONTROL_PAYLOAD - 1]
        return self._build_ctrl_frame(ver, CONTROL_TYPE_RESPONSE, cmd, tid, payload)

    def _event(self, ver: int, evt_id: int, orig_cmd: int) -> bytes:
        payload = struct.pack("<BH", self.config_rev & 0xFF, orig_cmd)
        return self._build_ctrl_frame(ver, CONTROL_TYPE_EVENT, evt_id, 0, payload)

    def _busy_cfg(self) -> bool:
        return self.streaming or self.recording or self.ads_state != AdsState.RUNNING

    def handle_command_frame(self, frame: bytes) -> list[bytes]:
        """Process a 32-byte command frame and return response (+ optional event) frames."""
        if len(frame) != CONTROL_FRAME_LEN:
            return []
        magic, ver, typ, cmd, tid, plen = _CTRL_HDR.unpack_from(frame, 0)
        if magic != FRAME_MAGIC or typ != CONTROL_TYPE_COMMAND or plen > MAX_CONTROL_PAYLOAD:
            return []
        if crc16_ccitt_false(frame[:30]) != _U16_LE.unpack_from(frame, 30)[0]:
            return []

        payload = frame[10 : 10 + plen]

        # Map v2 legacy command numbers if version == 2
        if ver == CONTROL_VERSION_V2:
            v2_map = {
                CommandV2.GET_STATUS: CommandV3.GET_STATUS,
                CommandV2.GET_COUNTERS: CommandV3.GET_COUNTERS,
                CommandV2.SET_SESSION: CommandV3.SET_SESSION,
                CommandV2.SET_TRANSPORT: CommandV3.SET_TRANSPORT,
                CommandV2.START_STREAM: CommandV3.START_STREAM,
                CommandV2.STOP_STREAM: CommandV3.STOP_STREAM,
                CommandV2.START_RECORD: CommandV3.START_RECORD,
                CommandV2.STOP_RECORD: CommandV3.STOP_RECORD,
                CommandV2.ENTER_ESP_BOOT: CommandV3.ENTER_ESP_BOOT,
                CommandV2.ADS_REINIT: CommandV3.ADS_REINIT,
                CommandV2.PING: CommandV3.PING,
            }
            if cmd not in v2_map:
                return [self._resp(ver, cmd, tid, StatusCode.UNSUPPORTED)]
            mapped_cmd = v2_map[CommandV2(cmd)]
            return self._dispatch(ver, cmd, mapped_cmd, tid, payload)

        if ver == CONTROL_VERSION_V3:
            return self._dispatch(ver, cmd, cmd, tid, payload)

        return []

    def _dispatch(self, ver: int, wire_cmd: int, cmd: int, tid: int, payload: bytes) -> list[bytes]:
        out: list[bytes] = []

        if cmd == CommandV3.PING:
            out.append(self._resp(ver, wire_cmd, tid, StatusCode.OK, payload[:19]))
            return out

        if cmd == CommandV3.GET_INFO:
            d = struct.pack(
                "<BBBBBBHHB",
                self.proto_ver,
                self.fw_major,
                self.fw_minor,
                self.hw_rev,
                CHANNEL_COUNT,
                ADS_CHIP_COUNT,
                self.capabilities,
                self.sample_rate,
                self.config_rev & 0xFF,
            )
            out.append(self._resp(ver, wire_cmd, tid, StatusCode.OK, d))
            return out

        if cmd == CommandV3.GET_STATUS:
            d = struct.pack(
                "<BBBBBBBB4BI",
                self.mode,
                int(self.ads_state),
                int(self.transport),
                int(self.streaming),
                int(self.recording),
                self.ads_error,
                self.sd_error,
                int(self.esp_ready),
                *self.device_ids,
                self.session_id,
            )
            out.append(self._resp(ver, wire_cmd, tid, StatusCode.OK, d))
            return out

        if cmd == CommandV3.GET_COUNTERS:
            d = struct.pack(
                "<IIII",
                self.overrun_cnt,
                self.sync_err_cnt,
                self.spi_err_cnt,
                self.app_drop_cnt,
            )
            out.append(self._resp(ver, wire_cmd, tid, StatusCode.OK, d))
            return out

        if cmd == CommandV3.GET_LAST_ERROR:
            d = struct.pack("<BI", self.ads_error, 0)
            out.append(self._resp(ver, wire_cmd, tid, StatusCode.OK, d))
            return out

        if cmd == CommandV3.SET_SESSION:
            if len(payload) < 4:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self.streaming or self.recording:
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.session_id = struct.unpack_from("<I", payload, 0)[0]
            self.sample_index = 0
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.SET_TRANSPORT:
            if len(payload) < 1 or payload[0] not in (0, 1):
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            self.transport = TransportType(payload[0])
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.START_STREAM:
            if self.ads_state != AdsState.RUNNING:
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.streaming = True
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.STOP_STREAM:
            self.streaming = False
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.START_RECORD:
            if len(payload) >= 4:
                self.session_id = struct.unpack_from("<I", payload, 0)[0]
            self.recording = True
            self.sd_frames_written = 0
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.STOP_RECORD:
            self.recording = False
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, bytes([self.sd_error]))]

        if cmd == CommandV3.GET_RECORD_INFO:
            d = struct.pack("<IB", self.sd_frames_written, self.sd_error)
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, d)]

        if cmd == CommandV3.GET_CHANNEL_CFG:
            if len(payload) < 2:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            offset, count = payload[0], payload[1]
            if offset >= CHANNEL_COUNT or count < 1 or count > 8 or offset + count > CHANNEL_COUNT:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            buf = bytearray()
            for ch in self.channels[offset : offset + count]:
                b0 = ((ch.mode & 0x0F) << 4) | (ch.gain_code & 0x0F)
                b1 = (
                    (1 if ch.srb2 else 0)
                    | (2 if ch.bias_p else 0)
                    | (4 if ch.bias_n else 0)
                    | (8 if ch.powered_down else 0)
                )
                buf.extend((b0, b1))
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, bytes(buf))]

        if cmd == CommandV3.SET_GAIN:
            if len(payload) < 5:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            mask, code = struct.unpack_from("<IB", payload, 0)
            if mask == 0 or code not in GAIN_CODE_MAP:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            for i in range(CHANNEL_COUNT):
                if mask & (1 << i):
                    self.channels[i].gain_code = code
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_CHANNEL_MODE:
            if len(payload) < 5:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            mask, mode = struct.unpack_from("<IB", payload, 0)
            if mask == 0 or mode > 8:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            for i in range(CHANNEL_COUNT):
                if mask & (1 << i):
                    self.channels[i].mode = mode
                    self.channels[i].powered_down = mode == 8
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_CHANNEL_FLAGS:
            if len(payload) < 5:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            mask, flg = struct.unpack_from("<IB", payload, 0)
            if mask == 0 or flg > 7:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            for i in range(CHANNEL_COUNT):
                if mask & (1 << i):
                    self.channels[i].srb2 = bool(flg & 0x01)
                    self.channels[i].bias_p = bool(flg & 0x02)
                    self.channels[i].bias_n = bool(flg & 0x04)
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_BIAS:
            if len(payload) < 2 or payload[0] not in (0, 1) or payload[1] not in (0, 1, 0xFF):
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.bias_enabled = bool(payload[0])
            if payload[1] != 0xFF:
                self.bias_ref_int = bool(payload[1])
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_SRB1:
            if len(payload) < 1 or payload[0] not in (0, 1):
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.srb1_enabled = bool(payload[0])
            for chip in self._regs:
                chip[0x15] = 0x20 if self.srb1_enabled else 0x00
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_RATE:
            if len(payload) < 1:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if payload[0] not in RATE_CODE_MAP:
                return [self._resp(ver, wire_cmd, tid, StatusCode.UNSUPPORTED)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.sample_rate = RATE_CODE_MAP[payload[0]]
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.SET_TEST_SIGNAL:
            if len(payload) < 3 or payload[0] > 1 or payload[1] > 1 or payload[2] > 3:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.test_sig_enable = bool(payload[0])
            self.test_sig_amp = payload[1]
            self.test_sig_freq = payload[2]
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.LEADOFF_START:
            if len(payload) < 6:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            mask, current, freq = struct.unpack_from("<IBB", payload, 0)
            if mask == 0 or current > 3 or freq not in (1, 2, 3):
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.leadoff_sense_mask |= mask
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.LEADOFF_STOP:
            if self._busy_cfg():
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            self.leadoff_sense_mask = 0
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.LEADOFF_READ:
            if self.streaming or self.recording:
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            leadoff_status = 0
            for ch in self.ol_channels:
                if self.leadoff_sense_mask & (1 << ch):
                    leadoff_status |= 1 << ch
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, struct.pack("<I", leadoff_status))]

        if cmd == CommandV3.IMPEDANCE_MEASURE:
            if len(payload) < 2 or payload[0] >= CHANNEL_COUNT or payload[1] > 3:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            if self.streaming or self.recording:
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            ch = payload[0]
            self.leadoff_sense_mask = 0
            self.config_rev = (self.config_rev + 1) & 0xFF
            ohm = IMPEDANCE_OL_RAW if ch in self.ol_channels else self.simulated_impedances_ohm.get(ch, 5000)
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, struct.pack("<I", ohm))]

        if cmd == CommandV3.DEBUG_UNLOCK:
            if len(payload) < 4 or payload[:4] != DEBUG_UNLOCK_MAGIC:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            self._debug_unlock_until = time.monotonic() + 30.0
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.REG_READ:
            if len(payload) < 3:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            dev, reg, count = payload[0], payload[1], payload[2]
            if dev >= ADS_CHIP_COUNT or reg > 0x17 or count < 1 or count > 8 or reg + count > 0x18:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            data = bytes(self._regs[dev][reg : reg + count])
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK, data)]

        if cmd == CommandV3.REG_WRITE:
            if len(payload) < 4:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            dev, reg, value, mask = payload[0], payload[1], payload[2], payload[3]
            if time.monotonic() > self._debug_unlock_until:
                return [self._resp(ver, wire_cmd, tid, StatusCode.UNSUPPORTED)]
            if self.streaming or self.recording:
                return [self._resp(ver, wire_cmd, tid, StatusCode.BUSY)]
            if dev >= ADS_CHIP_COUNT or reg > 0x17 or mask == 0:
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            # Forbidden read-only registers: 0x00 (ID), 0x12 (LOFF_STATP), 0x13 (LOFF_STATN)
            if reg in (0x00, 0x12, 0x13) or (reg == 0x03 and (mask & 0x01) == mask):
                return [self._resp(ver, wire_cmd, tid, StatusCode.INVALID)]
            cur = self._regs[dev][reg]
            self._regs[dev][reg] = (cur & (~mask & 0xFF)) | (value & mask)
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        if cmd == CommandV3.ADS_REINIT:
            self.streaming = False
            self.recording = False
            self.sample_rate = 250
            for ch in self.channels:
                ch.mode = 0
                ch.gain_code = 6
                ch.srb2 = False
                ch.bias_p = False
                ch.bias_n = False
                ch.powered_down = False
            self.config_rev = (self.config_rev + 1) & 0xFF
            return [
                self._resp(ver, wire_cmd, tid, StatusCode.OK),
                self._event(ver, EventId.CONFIG_CHANGED, wire_cmd),
            ]

        if cmd == CommandV3.ENTER_ESP_BOOT:
            if self.transport != TransportType.USB_CDC:
                return [self._resp(ver, wire_cmd, tid, StatusCode.UNSUPPORTED)]
            self.mode = 1
            return [self._resp(ver, wire_cmd, tid, StatusCode.OK)]

        return [self._resp(ver, wire_cmd, tid, StatusCode.UNSUPPORTED)]

    def generate_next_sample_frame(self) -> bytes:
        """Synthesize one valid 122-byte EEG sampling frame and advance sample clock."""
        if self.inject_skip_samples > 0:
            skip = self.inject_skip_samples
            self.inject_skip_samples = 0
            self.sample_index = (self.sample_index + skip) & 0xFFFFFFFF
            self.timestamp_us += int(skip * (1_000_000 / self.sample_rate))

        dt_us = int(round(1_000_000.0 / self.sample_rate))
        t_s = self.timestamp_us * 1e-6

        flags = self.inject_next_frame_flags
        self.inject_next_frame_flags = 0

        header = _DATA_HDR.pack(
            FRAME_MAGIC,
            DATA_FRAME_VERSION,
            DATA_FRAME_TYPE,
            self.session_id,
            self.sample_index & 0xFFFFFFFF,
            self.timestamp_us,
            self.sample_rate,
            CHANNEL_COUNT,
            flags,
        )

        ch_bytes = bytearray(96)
        for ch_idx in range(CHANNEL_COUNT):
            cfg = self.channels[ch_idx]
            gain = cfg.gain
            if cfg.mode == 8 or cfg.powered_down:
                volts = 0.0
            elif cfg.mode == 1:  # Input shorted -> ~1 uV thermal noise
                volts = random.gauss(0.0, 1e-6)
            elif cfg.mode == 5:  # Test signal square wave
                freq_hz = 0.9765625 if self.test_sig_freq == 0 else 1.953125
                amp_v = 1.875e-3 if self.test_sig_amp == 0 else 3.75e-3
                volts = amp_v if math.sin(2.0 * math.pi * freq_hz * t_s) >= 0 else -amp_v
            else:
                # Realistic synthetic EEG:
                # - Posterior channels (CH17..32) stronger alpha (10 Hz)
                # - Frontal channels (CH1..8) occasional slow blink + beta (18 Hz)
                # - 50 Hz powerline hum + DC offset (~2 mV)
                alpha_amp = 28e-6 if ch_idx >= 16 else 10e-6
                beta_amp = 8e-6
                theta_amp = 12e-6
                phase = ch_idx * 0.35
                volts = (
                    2e-3  # realistic electrode DC offset
                    + alpha_amp * math.sin(2.0 * math.pi * 10.0 * t_s + phase)
                    + beta_amp * math.sin(2.0 * math.pi * 18.5 * t_s + phase * 1.7)
                    + theta_amp * math.sin(2.0 * math.pi * 5.5 * t_s + phase * 0.5)
                    + 15e-6 * math.sin(2.0 * math.pi * 50.0 * t_s)  # 50 Hz mains
                    + random.gauss(0.0, 2.5e-6)
                )

            code = int(round(volts * gain * 8388608.0 / DEFAULT_VREF))
            packed = _encode_24bit_signed(code)
            off = ch_idx * 3
            ch_bytes[off : off + 3] = packed

        body = header + bytes(ch_bytes)
        crc_val = crc16_ccitt_false(body)
        frame = body + _U16_LE.pack(crc_val)

        self.sample_index = (self.sample_index + 1) & 0xFFFFFFFF
        self.timestamp_us += dt_us
        if self.recording:
            self.sd_frames_written += 1
        return frame
