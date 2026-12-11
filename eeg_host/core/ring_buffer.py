"""
Thread-safe pre-allocated Circular Ring Buffer for 32-channel real-time EEG streaming.

Architecture:
  - Uses pre-allocated contiguous NumPy arrays when NumPy is available (zero GC
    churn during 1000 SPS continuous streaming).
  - Provides both a non-destructive `read_latest(n)` view for UI rendering and
    a lossless cursor-based `drain_unread()` stream for stateful DSP and recording.
  - Falls back cleanly to Python standard-library arrays in minimal test environments.
"""

from dataclasses import dataclass
import threading
from typing import Sequence

from ..protocol.constants import CHANNEL_COUNT

try:
    import numpy as np

    HAS_NUMPY = True
except ImportError:  # pragma: no cover - fallback only when numpy absent
    np = None  # type: ignore[assignment]
    HAS_NUMPY = False


@dataclass(slots=True)
class RingBufferSnapshot:
    """Immutable batch of samples drained or snapshotted from the ring buffer."""

    counts: object  # np.ndarray shape (N, 32) int32, or list[tuple[int, ...]]
    timestamps_us: object  # np.ndarray shape (N,) uint64, or list[int]
    sample_indices: object  # np.ndarray shape (N,) uint32, or list[int]
    session_ids: object  # np.ndarray shape (N,) uint32, or list[int]
    sample_rates: object  # np.ndarray shape (N,) uint16, or list[int]
    flags: object  # np.ndarray shape (N,) uint8, or list[int]
    gap_markers: object  # np.ndarray shape (N,) uint8, or list[int]
    dropped_before: int = 0

    @property
    def count(self) -> int:
        return len(self.timestamps_us)  # type: ignore[arg-type]


class SampleRingBuffer:
    """
    Fixed-capacity circular ring buffer supporting concurrent producer writes
    and consumer drains/snapshots with zero dynamic allocation in the hot path.
    """

    def __init__(self, capacity: int = 60_000) -> None:
        if capacity <= 0:
            raise ValueError("RingBuffer capacity must be > 0")
        self.capacity = capacity
        self._lock = threading.Lock()
        self._write_seq: int = 0  # monotonically increasing total pushed count
        self._read_seq: int = 0   # monotonically increasing drained count
        self.overrun_drops: int = 0

        if HAS_NUMPY:
            self._counts = np.zeros((capacity, CHANNEL_COUNT), dtype=np.int32)
            self._timestamps_us = np.zeros(capacity, dtype=np.uint64)
            self._sample_indices = np.zeros(capacity, dtype=np.uint32)
            self._session_ids = np.zeros(capacity, dtype=np.uint32)
            self._sample_rates = np.zeros(capacity, dtype=np.uint16)
            self._flags = np.zeros(capacity, dtype=np.uint8)
            self._gap_markers = np.zeros(capacity, dtype=np.uint8)
        else:
            self._counts = [(0,) * CHANNEL_COUNT] * capacity  # type: ignore[assignment]
            self._timestamps_us = [0] * capacity  # type: ignore[assignment]
            self._sample_indices = [0] * capacity  # type: ignore[assignment]
            self._session_ids = [0] * capacity  # type: ignore[assignment]
            self._sample_rates = [0] * capacity  # type: ignore[assignment]
            self._flags = [0] * capacity  # type: ignore[assignment]
            self._gap_markers = [0] * capacity  # type: ignore[assignment]

    def clear(self) -> None:
        """Reset read and write cursors."""
        with self._lock:
            self._write_seq = 0
            self._read_seq = 0
            self.overrun_drops = 0

    @property
    def total_written(self) -> int:
        with self._lock:
            return self._write_seq

    @property
    def available_unread(self) -> int:
        with self._lock:
            return min(self.capacity, self._write_seq - self._read_seq)

    def push_sample(
        self,
        raw_counts: Sequence[int],
        timestamp_us: int,
        sample_index: int,
        session_id: int,
        sample_rate: int,
        flags: int,
        is_gap: bool = False,
    ) -> None:
        """Push one 32-channel sample frame into the circular buffer."""
        with self._lock:
            idx = self._write_seq % self.capacity
            if HAS_NUMPY:
                self._counts[idx, :] = raw_counts  # type: ignore[index]
            else:
                self._counts[idx] = tuple(raw_counts)  # type: ignore[index]
            self._timestamps_us[idx] = timestamp_us  # type: ignore[index]
            self._sample_indices[idx] = sample_index  # type: ignore[index]
            self._session_ids[idx] = session_id  # type: ignore[index]
            self._sample_rates[idx] = sample_rate  # type: ignore[index]
            self._flags[idx] = flags  # type: ignore[index]
            self._gap_markers[idx] = 1 if is_gap else 0  # type: ignore[index]

            self._write_seq += 1
            if self._write_seq - self._read_seq > self.capacity:
                dropped = (self._write_seq - self._read_seq) - self.capacity
                self._read_seq += dropped
                self.overrun_drops += dropped

    def _slice_range(self, start_seq: int, end_seq: int, dropped: int = 0) -> RingBufferSnapshot:
        """Extract contiguous copy for [start_seq, end_seq). Caller holds self._lock."""
        n = end_seq - start_seq
        if n <= 0:
            if HAS_NUMPY:
                return RingBufferSnapshot(
                    counts=np.empty((0, CHANNEL_COUNT), dtype=np.int32),
                    timestamps_us=np.empty(0, dtype=np.uint64),
                    sample_indices=np.empty(0, dtype=np.uint32),
                    session_ids=np.empty(0, dtype=np.uint32),
                    sample_rates=np.empty(0, dtype=np.uint16),
                    flags=np.empty(0, dtype=np.uint8),
                    gap_markers=np.empty(0, dtype=np.uint8),
                    dropped_before=dropped,
                )
            return RingBufferSnapshot([], [], [], [], [], [], [], dropped_before=dropped)

        start_idx = start_seq % self.capacity
        end_idx = end_seq % self.capacity

        if HAS_NUMPY:
            if start_idx < end_idx:
                counts = self._counts[start_idx:end_idx].copy()  # type: ignore[union-attr]
                ts = self._timestamps_us[start_idx:end_idx].copy()  # type: ignore[union-attr]
                sidx = self._sample_indices[start_idx:end_idx].copy()  # type: ignore[union-attr]
                sid = self._session_ids[start_idx:end_idx].copy()  # type: ignore[union-attr]
                sr = self._sample_rates[start_idx:end_idx].copy()  # type: ignore[union-attr]
                flg = self._flags[start_idx:end_idx].copy()  # type: ignore[union-attr]
                gaps = self._gap_markers[start_idx:end_idx].copy()  # type: ignore[union-attr]
            else:
                counts = np.concatenate(
                    (self._counts[start_idx:], self._counts[:end_idx]), axis=0  # type: ignore[index]
                )
                ts = np.concatenate((self._timestamps_us[start_idx:], self._timestamps_us[:end_idx]))  # type: ignore[index]
                sidx = np.concatenate((self._sample_indices[start_idx:], self._sample_indices[:end_idx]))  # type: ignore[index]
                sid = np.concatenate((self._session_ids[start_idx:], self._session_ids[:end_idx]))  # type: ignore[index]
                sr = np.concatenate((self._sample_rates[start_idx:], self._sample_rates[:end_idx]))  # type: ignore[index]
                flg = np.concatenate((self._flags[start_idx:], self._flags[:end_idx]))  # type: ignore[index]
                gaps = np.concatenate((self._gap_markers[start_idx:], self._gap_markers[:end_idx]))  # type: ignore[index]
            return RingBufferSnapshot(
                counts=counts,
                timestamps_us=ts,
                sample_indices=sidx,
                session_ids=sid,
                sample_rates=sr,
                flags=flg,
                gap_markers=gaps,
                dropped_before=dropped,
            )

        # Pure-Python fallback
        indices = [(start_seq + i) % self.capacity for i in range(n)]
        return RingBufferSnapshot(
            counts=[self._counts[i] for i in indices],  # type: ignore[index]
            timestamps_us=[self._timestamps_us[i] for i in indices],  # type: ignore[index]
            sample_indices=[self._sample_indices[i] for i in indices],  # type: ignore[index]
            session_ids=[self._session_ids[i] for i in indices],  # type: ignore[index]
            sample_rates=[self._sample_rates[i] for i in indices],  # type: ignore[index]
            flags=[self._flags[i] for i in indices],  # type: ignore[index]
            gap_markers=[self._gap_markers[i] for i in indices],  # type: ignore[index]
            dropped_before=dropped,
        )

    def drain_unread(self, max_items: int | None = None) -> RingBufferSnapshot:
        """
        Consume and return all unread samples since the previous `drain_unread()` call.
        """
        with self._lock:
            avail = self._write_seq - self._read_seq
            if avail <= 0:
                return self._slice_range(0, 0, dropped=0)
            dropped = 0
            if avail > self.capacity:
                dropped = avail - self.capacity
                self._read_seq = self._write_seq - self.capacity
                avail = self.capacity

            take = avail if max_items is None else min(avail, max_items)
            start_seq = self._read_seq
            end_seq = start_seq + take
            self._read_seq = end_seq
            return self._slice_range(start_seq, end_seq, dropped=dropped)

    def read_latest(self, n: int) -> RingBufferSnapshot:
        """
        Return a non-destructive snapshot of up to the most recent `n` samples.
        """
        if n <= 0:
            with self._lock:
                return self._slice_range(0, 0)
        with self._lock:
            avail = min(self._write_seq, self.capacity)
            take = min(avail, n)
            end_seq = self._write_seq
            start_seq = end_seq - take
            return self._slice_range(start_seq, end_seq)
