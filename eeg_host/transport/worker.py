"""
Dedicated low-latency background acquisition worker thread.

Never blocks the UI thread:
  - Polls transport (`read_chunk`)
  - Feeds `FrameParser`
  - Decodes type 0x01 data frames, runs `SequenceTracker`, pushes into `SampleRingBuffer`,
    and streams raw 122B frames to `SessionRecorder` when active
  - Routes type 0x11 responses and type 0x12 events to registered handlers
  - Captures out-of-frame ASCII text separately
"""

from collections import deque
import threading
import time
from typing import Callable

from ..core.recorder import SessionRecorder
from ..core.ring_buffer import SampleRingBuffer
from ..core.sequence import SequenceTracker
from ..protocol.constants import (
    CONTROL_TYPE_EVENT,
    CONTROL_TYPE_RESPONSE,
    DATA_FRAME_TYPE,
)
from ..protocol.frames import parse_control_frame, parse_data_frame
from ..protocol.models import ControlResponse, DeviceEvent, GapRecord
from ..protocol.parser import FrameParser
from .base import BaseTransport


class AcquisitionWorker:
    """Background ingestion and packet-demultiplexing thread."""

    def __init__(
        self,
        transport: BaseTransport,
        ring_buffer: SampleRingBuffer,
        sequence_tracker: SequenceTracker | None = None,
        on_response: Callable[[ControlResponse], None] | None = None,
        on_event: Callable[[DeviceEvent], None] | None = None,
        on_gap: Callable[[GapRecord], None] | None = None,
        on_flags: Callable[[int, int], None] | None = None,
        on_ascii: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.transport = transport
        self.ring_buffer = ring_buffer
        self.sequence_tracker = sequence_tracker or SequenceTracker()
        self._on_response = on_response
        self._on_event = on_event
        self._on_gap = on_gap
        self._on_flags = on_flags
        self._on_ascii = on_ascii
        self._on_error = on_error

        self._ascii_buf = bytearray()
        self.ascii_history: deque[str] = deque(maxlen=500)
        self.parser = FrameParser(on_ascii=self._handle_raw_ascii)

        self._recorder_lock = threading.Lock()
        self._recorder: SessionRecorder | None = None

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._tx_lock = threading.Lock()

        # Live throughput stats
        self._rate_window_start = time.monotonic()
        self._rate_window_bytes = 0
        self._rate_window_frames = 0
        self.current_bps: float = 0.0
        self.current_sps: float = 0.0
        self.last_flags: int = 0

    def _handle_raw_ascii(self, raw: bytes) -> None:
        # Filter printable ASCII / newlines so binary noise doesn't spam console
        filtered = bytes(b for b in raw if b in (9, 10, 13) or 32 <= b <= 126)
        if not filtered:
            return
        self._ascii_buf.extend(filtered)
        while b"\n" in self._ascii_buf:
            idx = self._ascii_buf.index(b"\n")
            line = self._ascii_buf[:idx].decode("ascii", errors="replace").strip("\r")
            del self._ascii_buf[: idx + 1]
            if line:
                self.ascii_history.append(line)
                if self._on_ascii is not None:
                    self._on_ascii(line)

    def set_recorder(self, recorder: SessionRecorder | None) -> None:
        with self._recorder_lock:
            self._recorder = recorder

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.parser.clear()
        self.sequence_tracker.reset()
        self._rate_window_start = time.monotonic()
        self._rate_window_bytes = 0
        self._rate_window_frames = 0
        self._thread = threading.Thread(
            target=self._run_loop,
            name="EEG-AcquisitionWorker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
            self._thread = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def send_bytes(self, data: bytes) -> int:
        """Thread-safe write to active transport."""
        with self._tx_lock:
            return self.transport.write(data)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                chunk = self.transport.read_chunk(16384)
            except ConnectionError as exc:
                if not self._stop_event.is_set() and self._on_error is not None:
                    self._on_error(str(exc))
                break
            except Exception as exc:
                if not self._stop_event.is_set() and self._on_error is not None:
                    self._on_error(f"Unexpected transport error: {exc}")
                break

            now = time.monotonic()
            if chunk:
                self._rate_window_bytes += len(chunk)
                frames = self.parser.feed(chunk)
                for typ, raw_frame in frames:
                    if typ == DATA_FRAME_TYPE:
                        sample = parse_data_frame(raw_frame, verify_crc=False)
                        gap = self.sequence_tracker.update(
                            session_id=sample.session_id,
                            sample_index=sample.sample_index,
                            timestamp_us=sample.timestamp_us,
                            sample_rate=sample.sample_rate,
                        )
                        is_gap = gap is not None
                        self.ring_buffer.push_sample(
                            raw_counts=sample.raw_counts,
                            timestamp_us=sample.timestamp_us,
                            sample_index=sample.sample_index,
                            session_id=sample.session_id,
                            sample_rate=sample.sample_rate,
                            flags=sample.flags,
                            is_gap=is_gap,
                        )
                        self._rate_window_frames += 1

                        if sample.flags:
                            self.last_flags = sample.flags
                            if self._on_flags is not None:
                                self._on_flags(sample.flags, sample.sample_index)

                        if gap is not None:
                            with self._recorder_lock:
                                if self._recorder is not None:
                                    self._recorder.record_gap(gap)
                            if self._on_gap is not None:
                                self._on_gap(gap)

                        with self._recorder_lock:
                            if self._recorder is not None:
                                self._recorder.write_raw_frame(raw_frame)

                    elif typ == CONTROL_TYPE_RESPONSE:
                        resp = parse_control_frame(raw_frame, verify_crc=False)
                        if isinstance(resp, ControlResponse) and self._on_response is not None:
                            self._on_response(resp)

                    elif typ == CONTROL_TYPE_EVENT:
                        evt = parse_control_frame(raw_frame, verify_crc=False)
                        if isinstance(evt, DeviceEvent):
                            with self._recorder_lock:
                                if self._recorder is not None:
                                    self._recorder.record_event(
                                        f"EVENT_{evt.event_id:#06x}",
                                        {
                                            "config_rev": evt.config_rev,
                                            "original_command": evt.original_command,
                                        },
                                    )
                            if self._on_event is not None:
                                self._on_event(evt)

            elapsed = now - self._rate_window_start
            if elapsed >= 0.5:
                self.current_bps = self._rate_window_bytes / elapsed
                self.current_sps = self._rate_window_frames / elapsed
                self._rate_window_start = now
                self._rate_window_bytes = 0
                self._rate_window_frames = 0
