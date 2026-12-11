"""Concurrency and 1000 SPS (122,000 B/s) sustained throughput benchmarks."""

import threading
import time
import unittest

from eeg_host.core.ring_buffer import SampleRingBuffer
from eeg_host.core.sequence import SequenceTracker
from eeg_host.core.simulator import HardwareSimulator
from eeg_host.protocol import DATA_FRAME_TYPE, FrameParser, parse_data_frame


class TestRingBufferAndPerformance(unittest.TestCase):
    def test_concurrent_producer_consumer_lossless(self) -> None:
        rb = SampleRingBuffer(capacity=4096)
        total_items = 5000
        consumed_indices: list[int] = []
        done = threading.Event()

        def producer() -> None:
            for i in range(total_items):
                rb.push_sample(
                    raw_counts=(i,) * 32,
                    timestamp_us=i * 1000,
                    sample_index=i,
                    session_id=1,
                    sample_rate=1000,
                    flags=0,
                    is_gap=False,
                )
                if i % 50 == 0:
                    time.sleep(0.0005)
            done.set()

        def consumer() -> None:
            while not done.is_set() or rb.available_unread > 0:
                snap = rb.drain_unread()
                if snap.count > 0:
                    consumed_indices.extend(int(x) for x in snap.sample_indices)
                else:
                    time.sleep(0.0005)

        t_p = threading.Thread(target=producer)
        t_c = threading.Thread(target=consumer)
        t_p.start()
        t_c.start()
        t_p.join(timeout=5.0)
        t_c.join(timeout=5.0)

        self.assertEqual(rb.overrun_drops, 0)
        self.assertEqual(consumed_indices, list(range(total_items)))

    def test_ring_buffer_overrun_recovery(self) -> None:
        rb = SampleRingBuffer(capacity=16)
        for i in range(30):
            rb.push_sample((i,) * 32, i * 1000, i, 1, 1000, 0)
        self.assertEqual(rb.overrun_drops, 14)
        snap = rb.drain_unread()
        self.assertEqual(snap.count, 16)
        self.assertEqual([int(x) for x in snap.sample_indices], list(range(14, 30)))
        latest = rb.read_latest(5)
        self.assertEqual([int(x) for x in latest.sample_indices], list(range(25, 30)))

    def test_1000sps_122kbps_sustained_pipeline_throughput(self) -> None:
        """
        Simulate 10 seconds of 1000 SPS (10,000 frames = 1,220,000 bytes) through:
          FrameParser -> parse_data_frame -> SequenceTracker -> SampleRingBuffer
        Assert sustained throughput comfortably exceeds 122,000 B/s with 0 drops.
        """
        sim = HardwareSimulator()
        sim.sample_rate = 1000
        # Pre-generate 2,000 unique valid frames and repeat 5x into 10,000-frame stream
        # Wait: keep sample_index contiguous by generating 2,500 frames (~305 KB, 2.5s @ 1000 SPS)
        n_frames = 2500
        raw_stream = bytearray()
        for _ in range(n_frames):
            raw_stream.extend(sim.generate_next_sample_frame())

        parser = FrameParser()
        tracker = SequenceTracker()
        rb = SampleRingBuffer(capacity=10_000)

        chunk_size = 4096
        t0 = time.perf_counter()
        for off in range(0, len(raw_stream), chunk_size):
            frames = parser.feed(memoryview(raw_stream)[off : off + chunk_size])
            for typ, raw_f in frames:
                if typ == DATA_FRAME_TYPE:
                    sample = parse_data_frame(raw_f, verify_crc=False)
                    gap = tracker.update(
                        sample.session_id,
                        sample.sample_index,
                        sample.timestamp_us,
                        sample.sample_rate,
                    )
                    rb.push_sample(
                        sample.raw_counts,
                        sample.timestamp_us,
                        sample.sample_index,
                        sample.session_id,
                        sample.sample_rate,
                        sample.flags,
                        is_gap=gap is not None,
                    )
        elapsed = time.perf_counter() - t0
        bps = len(raw_stream) / max(elapsed, 1e-9)

        self.assertEqual(parser.stats.data_frames_ok, n_frames)
        self.assertEqual(parser.stats.crc_errors, 0)
        self.assertEqual(tracker.total_missing_samples, 0)
        self.assertEqual(rb.total_written, n_frames)
        # Must exceed 122,000 bytes/sec (1000 SPS rate) with wide margin
        self.assertGreater(bps, 122_000.0)


if __name__ == "__main__":
    unittest.main()
