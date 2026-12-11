"""
High-throughput binary stream demultiplexer and frame resynchronizer.

Handles:
  - Partial frames split across arbitrary USB CDC / TCP reads
  - Multiple concatenated frames in a single chunk (sticky packets)
  - Out-of-frame ASCII boot/debug text isolation
  - Single-byte sliding resynchronization on corrupted CRC or invalid headers
  - Zero-allocation O(N) single-compaction per chunk for 122,000+ B/s throughput
"""

from dataclasses import dataclass
import struct
from typing import Callable

from .constants import (
    CHANNEL_COUNT,
    CONTROL_FRAME_LEN,
    CONTROL_TYPE_EVENT,
    CONTROL_TYPE_RESPONSE,
    CONTROL_VERSION_V2,
    CONTROL_VERSION_V3,
    DATA_FRAME_LEN,
    DATA_FRAME_TYPE,
    DATA_FRAME_VERSION,
    FRAME_MAGIC,
    MAX_CONTROL_PAYLOAD,
    SUPPORTED_SAMPLE_RATES,
)
from .crc import crc16_ccitt_false

_U16_LE = struct.Struct("<H")


@dataclass(slots=True)
class ParserStats:
    """Live telemetry counters for stream demultiplexing."""

    bytes_received: int = 0
    data_frames_ok: int = 0
    response_frames_ok: int = 0
    event_frames_ok: int = 0
    crc_errors: int = 0
    header_rejects: int = 0
    resync_bytes_skipped: int = 0


class FrameParser:
    """
    Incremental binary stream parser for mixed EEG data, control responses,
    events, and out-of-band ASCII text.
    """

    def __init__(
        self,
        max_buffer_bytes: int = 1024 * 1024,
        on_ascii: Callable[[bytes], None] | None = None,
    ) -> None:
        self._buf = bytearray()
        self._max_buffer_bytes = max_buffer_bytes
        self._on_ascii = on_ascii
        self.stats = ParserStats()

    def clear(self) -> None:
        """Reset internal byte accumulation buffer."""
        self._buf.clear()

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf)

    def _emit_skipped(self, raw: bytes) -> None:
        if not raw:
            return
        self.stats.resync_bytes_skipped += len(raw)
        if self._on_ascii is not None:
            self._on_ascii(raw)

    def feed(self, chunk: bytes | bytearray | memoryview) -> list[tuple[int, bytes]]:
        """
        Ingest a raw byte chunk from USB CDC or Wi-Fi TCP.

        Returns a list of validated `(frame_type, raw_frame_bytes)` tuples where
        `frame_type` is one of `0x01` (122B data), `0x11` (32B response),
        or `0x12` (32B event).
        """
        if not chunk:
            return []

        self.stats.bytes_received += len(chunk)
        self._buf.extend(chunk)

        # Safety cap against unbounded garbage streams without magic bytes
        if len(self._buf) > self._max_buffer_bytes:
            drop = len(self._buf) - self._max_buffer_bytes
            self._emit_skipped(bytes(self._buf[:drop]))
            del self._buf[:drop]

        frames: list[tuple[int, bytes]] = []
        buf = self._buf
        buf_len = len(buf)
        pos = 0
        mv = memoryview(buf)

        while pos < buf_len:
            at = buf.find(FRAME_MAGIC, pos)
            if at < 0:
                # Preserve trailing 0xA5 in case magic header spans next read
                if buf[-1] == 0xA5 and pos < buf_len - 1:
                    self._emit_skipped(bytes(mv[pos : buf_len - 1]))
                    pos = buf_len - 1
                elif buf[-1] != 0xA5:
                    self._emit_skipped(bytes(mv[pos:buf_len]))
                    pos = buf_len
                break

            if at > pos:
                self._emit_skipped(bytes(mv[pos:at]))
                pos = at

            avail = buf_len - pos
            if avail < 4:
                break

            ver = buf[pos + 2]
            typ = buf[pos + 3]

            if ver == DATA_FRAME_VERSION and typ == DATA_FRAME_TYPE:
                needed = DATA_FRAME_LEN
            elif ver in (CONTROL_VERSION_V2, CONTROL_VERSION_V3) and typ in (
                CONTROL_TYPE_RESPONSE,
                CONTROL_TYPE_EVENT,
            ):
                needed = CONTROL_FRAME_LEN
            else:
                self.stats.header_rejects += 1
                self._emit_skipped(bytes(mv[pos : pos + 1]))
                pos += 1
                continue

            if avail < needed:
                break

            if needed == DATA_FRAME_LEN:
                # Quick structural checks before CRC
                ch_count = buf[pos + 22]
                sample_rate = _U16_LE.unpack_from(buf, pos + 20)[0]
                if ch_count != CHANNEL_COUNT or sample_rate not in SUPPORTED_SAMPLE_RATES:
                    self.stats.header_rejects += 1
                    self._emit_skipped(bytes(mv[pos : pos + 1]))
                    pos += 1
                    continue

                expected_crc = _U16_LE.unpack_from(buf, pos + 120)[0]
                actual_crc = crc16_ccitt_false(mv[pos : pos + 120])
                if expected_crc != actual_crc:
                    self.stats.crc_errors += 1
                    self._emit_skipped(bytes(mv[pos : pos + 1]))
                    pos += 1
                    continue

                frames.append((DATA_FRAME_TYPE, bytes(mv[pos : pos + DATA_FRAME_LEN])))
                self.stats.data_frames_ok += 1
                pos += DATA_FRAME_LEN
            else:
                plen = _U16_LE.unpack_from(buf, pos + 8)[0]
                if plen > MAX_CONTROL_PAYLOAD or (typ == CONTROL_TYPE_RESPONSE and plen < 1):
                    self.stats.header_rejects += 1
                    self._emit_skipped(bytes(mv[pos : pos + 1]))
                    pos += 1
                    continue

                expected_crc = _U16_LE.unpack_from(buf, pos + 30)[0]
                actual_crc = crc16_ccitt_false(mv[pos : pos + 30])
                if expected_crc != actual_crc:
                    self.stats.crc_errors += 1
                    self._emit_skipped(bytes(mv[pos : pos + 1]))
                    pos += 1
                    continue

                frames.append((typ, bytes(mv[pos : pos + CONTROL_FRAME_LEN])))
                if typ == CONTROL_TYPE_RESPONSE:
                    self.stats.response_frames_ok += 1
                else:
                    self.stats.event_frames_ok += 1
                pos += CONTROL_FRAME_LEN

        # Release memoryview before mutating bytearray
        mv.release()
        if pos > 0:
            del self._buf[:pos]

        return frames
