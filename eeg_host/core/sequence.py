"""
Sequence continuity and packet-gap tracker.

Per protocol specification (p.4 & p.17):
  - `sample_index` is u32 LE incrementing on every DRDY interrupt (even across STOP_STREAM).
  - Check `session_id`, modulo-2^32 `sample_index` delta, and `timestamp_us` delta.
  - Never silently compress missing samples away; emit explicit GapRecord markers.
"""

from collections import deque
import time

from ..protocol.models import GapRecord


class SequenceTracker:
    """Tracks sample continuity across frames with modulo-2^32 wrap-around."""

    U32_MOD = 1 << 32
    U64_MOD = 1 << 64

    def __init__(self, max_gap_history: int = 1000) -> None:
        self._last_session_id: int | None = None
        self._last_sample_index: int | None = None
        self._last_timestamp_us: int | None = None
        self.total_frames: int = 0
        self.total_missing_samples: int = 0
        self.session_switches: int = 0
        self.gap_history: deque[GapRecord] = deque(maxlen=max_gap_history)

    def reset(self) -> None:
        """Reset continuity state (e.g., on new device connection)."""
        self._last_session_id = None
        self._last_sample_index = None
        self._last_timestamp_us = None
        self.total_frames = 0
        self.total_missing_samples = 0
        self.session_switches = 0
        self.gap_history.clear()

    def update(
        self,
        session_id: int,
        sample_index: int,
        timestamp_us: int,
        sample_rate: int,
    ) -> GapRecord | None:
        """
        Evaluate a newly received sample frame for continuity.

        Returns a `GapRecord` if a discontinuity (gap or session change) occurred,
        or `None` when contiguous or on the very first frame.
        """
        self.total_frames += 1

        if self._last_session_id is None:
            self._last_session_id = session_id
            self._last_sample_index = sample_index
            self._last_timestamp_us = timestamp_us
            return None

        gap: GapRecord | None = None
        prev_idx = self._last_sample_index
        prev_ts = self._last_timestamp_us
        assert prev_idx is not None and prev_ts is not None

        if session_id != self._last_session_id:
            self.session_switches += 1
            gap = GapRecord(
                host_time_s=time.monotonic(),
                session_id=session_id,
                prev_sample_index=prev_idx,
                curr_sample_index=sample_index,
                missing_samples=0,
                prev_timestamp_us=prev_ts,
                curr_timestamp_us=timestamp_us,
                reason=f"SESSION_CHANGE({self._last_session_id}->{session_id})",
            )
            self.gap_history.append(gap)
        else:
            delta_idx = (sample_index - prev_idx) % self.U32_MOD
            if delta_idx == 0:
                gap = GapRecord(
                    host_time_s=time.monotonic(),
                    session_id=session_id,
                    prev_sample_index=prev_idx,
                    curr_sample_index=sample_index,
                    missing_samples=0,
                    prev_timestamp_us=prev_ts,
                    curr_timestamp_us=timestamp_us,
                    reason="DUPLICATE_SAMPLE_INDEX",
                )
                self.gap_history.append(gap)
            elif delta_idx > 1:
                # Guard against backward jump or wrap-around noise (> 1 hour at 1000 SPS = 3.6M samples)
                if delta_idx < 0x80000000:
                    missing = delta_idx - 1
                    self.total_missing_samples += missing
                    gap = GapRecord(
                        host_time_s=time.monotonic(),
                        session_id=session_id,
                        prev_sample_index=prev_idx,
                        curr_sample_index=sample_index,
                        missing_samples=missing,
                        prev_timestamp_us=prev_ts,
                        curr_timestamp_us=timestamp_us,
                        reason="SAMPLE_INDEX_GAP",
                    )
                else:
                    gap = GapRecord(
                        host_time_s=time.monotonic(),
                        session_id=session_id,
                        prev_sample_index=prev_idx,
                        curr_sample_index=sample_index,
                        missing_samples=0,
                        prev_timestamp_us=prev_ts,
                        curr_timestamp_us=timestamp_us,
                        reason="OUT_OF_ORDER_SAMPLE_INDEX",
                    )
                self.gap_history.append(gap)
            else:
                # delta_idx == 1: also verify timestamp_us delta matches expected period within ±25%
                expected_dt_us = 1_000_000.0 / sample_rate
                dt_us = (timestamp_us - prev_ts) % self.U64_MOD
                if dt_us > expected_dt_us * 1.5 and dt_us < 0x8000000000000000:
                    gap = GapRecord(
                        host_time_s=time.monotonic(),
                        session_id=session_id,
                        prev_sample_index=prev_idx,
                        curr_sample_index=sample_index,
                        missing_samples=0,
                        prev_timestamp_us=prev_ts,
                        curr_timestamp_us=timestamp_us,
                        reason=f"TIMESTAMP_JUMP({dt_us}us)",
                    )
                    self.gap_history.append(gap)

        self._last_session_id = session_id
        self._last_sample_index = sample_index
        self._last_timestamp_us = timestamp_us
        return gap
