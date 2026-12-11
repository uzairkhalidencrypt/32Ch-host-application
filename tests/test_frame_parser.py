"""Tests for FrameParser: split frames, sticky frames, noise/CRC resync, and ASCII isolation."""

import struct
import unittest

from eeg_host.core.simulator import HardwareSimulator
from eeg_host.protocol import (
    CONTROL_TYPE_EVENT,
    CONTROL_TYPE_RESPONSE,
    CommandV3,
    DATA_FRAME_TYPE,
    FrameParser,
    build_command,
    crc16_ccitt_false,
    parse_data_frame,
)


class TestFrameParser(unittest.TestCase):
    def test_split_and_sticky_frames(self) -> None:
        sim = HardwareSimulator()
        f1 = sim.generate_next_sample_frame()
        f2 = sim.generate_next_sample_frame()
        resp = sim.handle_command_frame(build_command(CommandV3.GET_INFO, tid=10))[0]
        evt = sim.handle_command_frame(build_command(CommandV3.SET_RATE, tid=11, payload=b"\x02"))[1]

        combined = f1 + resp + evt + f2
        parser = FrameParser()

        # Feed 1 byte at a time (worst-case split including 0xA5/0x5A boundary)
        out = []
        for i in range(len(combined)):
            out.extend(parser.feed(combined[i : i + 1]))

        self.assertEqual(len(out), 4)
        self.assertEqual(out[0], (DATA_FRAME_TYPE, f1))
        self.assertEqual(out[1], (CONTROL_TYPE_RESPONSE, resp))
        self.assertEqual(out[2], (CONTROL_TYPE_EVENT, evt))
        self.assertEqual(out[3], (DATA_FRAME_TYPE, f2))
        self.assertEqual(parser.stats.crc_errors, 0)
        self.assertEqual(parser.buffered_bytes, 0)

    def test_ascii_isolation_and_trailing_magic_byte(self) -> None:
        sim = HardwareSimulator()
        f1 = sim.generate_next_sample_frame()
        ascii_captured = bytearray()
        parser = FrameParser(on_ascii=ascii_captured.extend)

        banner = b"STM32 BOOT OK\r\n"
        # End chunk with trailing 0xA5 then feed rest of f1
        chunk1 = banner + f1[:1]
        chunk2 = f1[1:]
        out1 = parser.feed(chunk1)
        out2 = parser.feed(chunk2)

        self.assertEqual(out1, [])
        self.assertEqual(out2, [(DATA_FRAME_TYPE, f1)])
        self.assertEqual(bytes(ascii_captured), banner)

    def test_corrupt_crc_sliding_resync(self) -> None:
        sim = HardwareSimulator()
        good1 = sim.generate_next_sample_frame()
        good2 = sim.generate_next_sample_frame()

        # Corrupt a byte in good1 and embed an earlier false A5 5A 02 01 header inside noise
        bad_frame = bytearray(good1)
        bad_frame[50] ^= 0xFF
        fake_prefix = b"\xA5\x5A\x02\x01\x00\x00\x00"

        stream = fake_prefix + bytes(bad_frame) + good2
        parser = FrameParser()
        out = parser.feed(stream)

        self.assertGreaterEqual(parser.stats.crc_errors + parser.stats.header_rejects, 1)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1], good2)
        self.assertEqual(parse_data_frame(out[0][1]).sample_index, 1)

    def test_invalid_data_header_rejected(self) -> None:
        sim = HardwareSimulator()
        good = bytearray(sim.generate_next_sample_frame())
        # Mutate sample_rate to unsupported 1234 Hz and recompute CRC so header check must reject
        struct.pack_into("<H", good, 20, 1234)
        crc = crc16_ccitt_false(good[:120])
        struct.pack_into("<H", good, 120, crc)

        good2 = sim.generate_next_sample_frame()
        parser = FrameParser()
        out = parser.feed(bytes(good) + good2)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1], good2)
        self.assertGreaterEqual(parser.stats.header_rejects, 1)


if __name__ == "__main__":
    unittest.main()
