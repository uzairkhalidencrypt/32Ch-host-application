"""
Serialized transaction manager and recommended device initialization orchestrator.

Implements protocol rules (pp. 2, 5, 7, 8, 10, 17):
  - Serializes binary commands on a single connection with unique `transaction_id`
  - Matches responses strictly on `(version, command, transaction_id)`
  - Uses separate timeouts for normal commands, IMPEDANCE_MEASURE, and ADS_REINIT
  - Performs the 4-step recommended init sequence:
      1. GET_INFO (0x0002) & GET_STATUS (0x0003); stop stream/record if active
      2. GET_CHANNEL_CFG x4 (offset=0, 8, 16, 24, count=8) to cache actual gains
      3. SET_TRANSPORT (0=USB CDC, 1=Wi-Fi TCP)
  - Preserves existing bits when updating SRB2 / BIAS_P / BIAS_N via SET_CHANNEL_FLAGS
"""

from collections import defaultdict
from dataclasses import dataclass
import struct
import threading
from typing import Callable

from ..protocol.constants import (
    ADS_CHIP_COUNT,
    CHANNEL_COUNT,
    CONTROL_VERSION_V3,
    CommandV3,
    DEFAULT_GAIN,
    DEFAULT_VREF,
    IMPEDANCE_OL_RAW,
    RATE_VALUE_TO_CODE,
    StatusCode,
    STATUS_NAMES,
    TransportType,
)
from ..protocol.frames import (
    build_command,
    parse_channel_cfg_response,
    parse_device_counters,
    parse_device_info,
    parse_device_status,
    parse_record_info,
)
from ..protocol.models import (
    ChannelConfig,
    ControlResponse,
    DeviceCounters,
    DeviceEvent,
    DeviceInfo,
    DeviceStatus,
    RecordInfo,
)


class CommandError(RuntimeError):
    """Raised when a device command fails, times out, or returns non-OK status."""

    def __init__(self, message: str, status: int | None = None, command: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.command = command


@dataclass(slots=True)
class _PendingTx:
    event: threading.Event
    response: ControlResponse | None = None


class SessionManager:
    """Thread-safe serialized command/response client and device state cache."""

    NORMAL_TIMEOUT_S = 1.5
    IMPEDANCE_TIMEOUT_S = 2.5
    REINIT_TIMEOUT_S = 6.0

    def __init__(self, send_fn: Callable[[bytes], int], version: int = CONTROL_VERSION_V3) -> None:
        self._send_fn = send_fn
        self.version = version
        self._cmd_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._next_tid: int = 1
        self._pending: dict[tuple[int, int, int], _PendingTx] = {}

        # Cached device state
        self.device_info: DeviceInfo | None = None
        self.device_status: DeviceStatus | None = None
        self.vref: float = DEFAULT_VREF
        self.channel_configs: list[ChannelConfig] = [
            ChannelConfig(channel_index=i, mode=0, gain_code=6) for i in range(CHANNEL_COUNT)
        ]
        self.config_dirty: bool = False

    def _alloc_tid(self) -> int:
        tid = self._next_tid
        self._next_tid = 1 if self._next_tid >= 0xFFFF else self._next_tid + 1
        return tid

    def handle_response(self, resp: ControlResponse) -> None:
        """Called by AcquisitionWorker when a type 0x11 response arrives."""
        key = (resp.version, resp.command, resp.transaction_id)
        with self._pending_lock:
            pending = self._pending.get(key)
            if pending is not None:
                pending.response = resp
                pending.event.set()

    def handle_event(self, event: DeviceEvent) -> None:
        """Called by AcquisitionWorker when a type 0x12 event arrives."""
        if event.event_id == 0x0001:  # CONFIG_CHANGED
            self.config_dirty = True

    def send_command(
        self,
        cmd: int,
        payload: bytes = b"",
        timeout_s: float | None = None,
        raise_on_error: bool = True,
    ) -> ControlResponse:
        """
        Send a binary command serialized on the active link and await matching response.
        """
        if timeout_s is None:
            if cmd == CommandV3.IMPEDANCE_MEASURE:
                timeout_s = self.IMPEDANCE_TIMEOUT_S
            elif cmd == CommandV3.ADS_REINIT:
                timeout_s = self.REINIT_TIMEOUT_S
            else:
                timeout_s = self.NORMAL_TIMEOUT_S

        with self._cmd_lock:
            tid = self._alloc_tid()
            frame = build_command(cmd=cmd, tid=tid, payload=payload, version=self.version)
            key = (self.version, int(cmd), tid)
            pending = _PendingTx(event=threading.Event())
            with self._pending_lock:
                self._pending[key] = pending
            try:
                self._send_fn(frame)
                if not pending.event.wait(timeout=timeout_s):
                    raise CommandError(
                        f"Command {cmd:#06x} (tid={tid}) timed out after {timeout_s:.2f}s",
                        command=int(cmd),
                    )
                resp = pending.response
                assert resp is not None
                if raise_on_error and resp.status != StatusCode.OK:
                    st_name = STATUS_NAMES.get(resp.status, f"STATUS_{resp.status}")
                    raise CommandError(
                        f"Command {cmd:#06x} failed with {st_name}",
                        status=resp.status,
                        command=int(cmd),
                    )
                return resp
            finally:
                with self._pending_lock:
                    self._pending.pop(key, None)

    def get_gains(self) -> list[float]:
        """Return actual per-channel gain list (length 32) for voltage scaling."""
        return [float(cfg.gain or DEFAULT_GAIN) for cfg in self.channel_configs]

    def ping(self, data: bytes = b"PING") -> bytes:
        resp = self.send_command(CommandV3.PING, data[:20])
        return resp.data

    def get_info(self) -> DeviceInfo:
        resp = self.send_command(CommandV3.GET_INFO)
        info = parse_device_info(resp.data)
        self.device_info = info
        return info

    def get_status(self) -> DeviceStatus:
        resp = self.send_command(CommandV3.GET_STATUS)
        status = parse_device_status(resp.data)
        self.device_status = status
        return status

    def get_counters(self) -> DeviceCounters:
        resp = self.send_command(CommandV3.GET_COUNTERS)
        return parse_device_counters(resp.data)

    def refresh_channel_configs(self) -> list[ChannelConfig]:
        """Read all 32 channels via 4 batched GET_CHANNEL_CFG requests (offset 0,8,16,24)."""
        all_cfgs: list[ChannelConfig] = []
        for offset in (0, 8, 16, 24):
            resp = self.send_command(CommandV3.GET_CHANNEL_CFG, bytes((offset, 8)))
            all_cfgs.extend(parse_channel_cfg_response(resp.data, offset=offset, count=8))
        self.channel_configs = all_cfgs
        self.config_dirty = False
        return all_cfgs

    def initialize_device(
        self,
        target_transport: TransportType,
        stop_active_record: bool = False,
    ) -> tuple[DeviceInfo, DeviceStatus, list[ChannelConfig]]:
        """
        Execute the recommended binary initialization sequence (PDF p.2):
          1. GET_INFO + GET_STATUS
          2. STOP_STREAM (and STOP_RECORD if active & requested)
          3. GET_CHANNEL_CFG x4 to cache actual channel gains/modes
          4. SET_TRANSPORT to match the connected interface
        """
        info = self.get_info()
        status = self.get_status()

        if status.streaming:
            self.stop_stream()
        if status.recording and stop_active_record:
            self.stop_record()

        cfgs = self.refresh_channel_configs()
        self.set_transport(target_transport)
        status = self.get_status()
        return info, status, cfgs

    def set_session(self, session_id: int) -> None:
        self.send_command(CommandV3.SET_SESSION, struct.pack("<I", session_id))

    def set_transport(self, transport: TransportType) -> None:
        self.send_command(CommandV3.SET_TRANSPORT, bytes((int(transport),)))

    def start_stream(self) -> None:
        self.send_command(CommandV3.START_STREAM)

    def stop_stream(self) -> None:
        self.send_command(CommandV3.STOP_STREAM)

    def start_record(self, session_id: int | None = None) -> None:
        payload = struct.pack("<I", session_id) if session_id is not None else b""
        self.send_command(CommandV3.START_RECORD, payload)

    def stop_record(self) -> int:
        resp = self.send_command(CommandV3.STOP_RECORD)
        return resp.data[0] if resp.data else 0

    def get_record_info(self) -> RecordInfo:
        resp = self.send_command(CommandV3.GET_RECORD_INFO)
        return parse_record_info(resp.data)

    def set_gain(self, mask: int, gain_code: int) -> None:
        self.send_command(CommandV3.SET_GAIN, struct.pack("<IB", mask, gain_code))
        for i in range(CHANNEL_COUNT):
            if mask & (1 << i):
                self.channel_configs[i].gain_code = gain_code

    def set_channel_mode(self, mask: int, mode: int) -> None:
        self.send_command(CommandV3.SET_CHANNEL_MODE, struct.pack("<IB", mask, mode))
        for i in range(CHANNEL_COUNT):
            if mask & (1 << i):
                self.channel_configs[i].mode = mode
                self.channel_configs[i].powered_down = mode == 8

    def set_channel_flags(self, mask: int, flags: int) -> None:
        """Directly overwrite SRB2 (bit0), BIAS_P (bit1), BIAS_N (bit2) on masked channels."""
        self.send_command(CommandV3.SET_CHANNEL_FLAGS, struct.pack("<IB", mask, flags & 0x07))
        for i in range(CHANNEL_COUNT):
            if mask & (1 << i):
                self.channel_configs[i].srb2 = bool(flags & 0x01)
                self.channel_configs[i].bias_p = bool(flags & 0x02)
                self.channel_configs[i].bias_n = bool(flags & 0x04)

    def update_channel_flags_preserving(
        self,
        mask: int,
        *,
        srb2: bool | None = None,
        bias_p: bool | None = None,
        bias_n: bool | None = None,
    ) -> None:
        """
        Safely update selected flag bits while preserving other existing bits per channel
        (groups channels with identical target flags into minimal SET_CHANNEL_FLAGS calls).
        """
        self.refresh_channel_configs()
        groups: dict[int, int] = defaultdict(int)
        for i in range(CHANNEL_COUNT):
            if not (mask & (1 << i)):
                continue
            cfg = self.channel_configs[i]
            new_srb2 = cfg.srb2 if srb2 is None else srb2
            new_bp = cfg.bias_p if bias_p is None else bias_p
            new_bn = cfg.bias_n if bias_n is None else bias_n
            val = (1 if new_srb2 else 0) | (2 if new_bp else 0) | (4 if new_bn else 0)
            groups[val] |= 1 << i

        for val, grp_mask in groups.items():
            self.set_channel_flags(grp_mask, val)

    def set_bias(self, enable: bool, ref_int: int = 0xFF) -> None:
        self.send_command(CommandV3.SET_BIAS, bytes((1 if enable else 0, ref_int & 0xFF)))

    def set_srb1(self, enable: bool) -> None:
        self.send_command(CommandV3.SET_SRB1, bytes((1 if enable else 0,)))

    def set_rate(self, sample_rate_hz: int) -> None:
        if sample_rate_hz not in RATE_VALUE_TO_CODE:
            raise ValueError(f"Unsupported sample rate {sample_rate_hz}; must be 250, 500, or 1000")
        code = RATE_VALUE_TO_CODE[sample_rate_hz]
        self.send_command(CommandV3.SET_RATE, bytes((code,)))

    def set_test_signal(self, enable: bool, amp: int = 0, freq: int = 0) -> None:
        self.send_command(
            CommandV3.SET_TEST_SIGNAL,
            bytes((1 if enable else 0, amp & 0x01, freq & 0x03)),
        )

    def leadoff_start(self, mask: int, current_code: int = 0, freq_code: int = 2) -> None:
        if freq_code == 0:
            raise ValueError("DC lead-off (freq=0) is rejected by firmware; use 1, 2, or 3")
        self.send_command(
            CommandV3.LEADOFF_START,
            struct.pack("<IBB", mask, current_code & 0x03, freq_code & 0x03),
        )

    def leadoff_stop(self) -> None:
        self.send_command(CommandV3.LEADOFF_STOP)

    def leadoff_read(self) -> int:
        resp = self.send_command(CommandV3.LEADOFF_READ)
        if len(resp.data) < 4:
            raise CommandError("LEADOFF_READ returned fewer than 4 bytes")
        return struct.unpack_from("<I", resp.data, 0)[0]

    def measure_impedance(self, channel_0_based: int, current_code: int = 0) -> int | None:
        """
        Measure electrode-reference impedance on `channel_0_based` (0..31).
        Returns resistance in Ohms, or `None` when firmware reports 0xFFFFFFFF (OL / Open Load).
        """
        if not (0 <= channel_0_based < CHANNEL_COUNT):
            raise ValueError(f"Channel must be 0..31, got {channel_0_based}")
        resp = self.send_command(
            CommandV3.IMPEDANCE_MEASURE,
            bytes((channel_0_based, current_code & 0x03)),
            timeout_s=self.IMPEDANCE_TIMEOUT_S,
        )
        if len(resp.data) < 4:
            raise CommandError("IMPEDANCE_MEASURE returned fewer than 4 bytes")
        ohm = struct.unpack_from("<I", resp.data, 0)[0]
        return None if ohm == IMPEDANCE_OL_RAW else ohm

    def debug_unlock(self) -> None:
        self.send_command(CommandV3.DEBUG_UNLOCK, b"\xA5\x31\x5A\x4F")

    def reg_read(self, dev: int, reg: int, count: int = 1) -> bytes:
        if not (0 <= dev < ADS_CHIP_COUNT):
            raise ValueError("dev must be 0..3")
        resp = self.send_command(CommandV3.REG_READ, bytes((dev, reg, count)))
        return resp.data

    def reg_write(self, dev: int, reg: int, value: int, mask: int = 0xFF) -> None:
        if not (0 <= dev < ADS_CHIP_COUNT):
            raise ValueError("dev must be 0..3")
        self.send_command(CommandV3.REG_WRITE, bytes((dev, reg, value & 0xFF, mask & 0xFF)))

    def ads_reinit(self) -> list[ChannelConfig]:
        """Full ADS1299 re-init (restores 250 SPS, Gain 24). Reserves >=5s and reloads config."""
        self.send_command(CommandV3.ADS_REINIT, timeout_s=self.REINIT_TIMEOUT_S)
        return self.refresh_channel_configs()

    def enter_esp_boot(self) -> None:
        self.send_command(CommandV3.ENTER_ESP_BOOT)
