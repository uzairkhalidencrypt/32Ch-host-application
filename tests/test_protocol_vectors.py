"""Exact byte-for-byte protocol verification against PDF specification pp. 15-16."""

import unittest

from eeg_host.protocol import (
    CommandV3,
    ControlResponse,
    DeviceEvent,
    EventId,
    FLAG_ACQ_OVERRUN,
    FLAG_ADS_STATUS_ERROR,
    FLAG_DRDY_SYNC_ERROR,
    FLAG_LIVE_TX_DROP,
    FLAG_SD_ERROR,
    TransportType,
    build_channel_mask,
    build_command,
    counts_to_volts,
    crc16_ccitt_false,
    decode_24bit_signed,
    parse_control_frame,
    parse_data_frame,
)


class TestProtocolVectors(unittest.TestCase):
    def test_crc16_ccitt_false_standard_vector(self) -> None:
        self.assertEqual(crc16_ccitt_false(b"123456789"), 0x29B1)

    def test_pdf_p15_command_vectors(self) -> None:
        # GET_INFO * tid = 1
        expected_get_info = bytes.fromhex(
            "A5 5A 03 10 02 00 01 00 00 00 00 00 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 14 98"
        )
        self.assertEqual(build_command(CommandV3.GET_INFO, tid=1), expected_get_info)

        # STOP_STREAM * tid = 2
        expected_stop_stream = bytes.fromhex(
            "A5 5A 03 10 11 01 02 00 00 00 00 00 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 7D 07"
        )
        self.assertEqual(build_command(CommandV3.STOP_STREAM, tid=2), expected_stop_stream)

        # SET_TRANSPORT Wi-Fi * tid = 3
        expected_set_tr = bytes.fromhex(
            "A5 5A 03 10 02 01 03 00 01 00 01 00 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 CD EB"
        )
        self.assertEqual(
            build_command(CommandV3.SET_TRANSPORT, tid=3, payload=bytes([TransportType.WIFI_TCP])),
            expected_set_tr,
        )

        # SET_SESSION 1 * tid = 4
        expected_set_sess = bytes.fromhex(
            "A5 5A 03 10 01 01 04 00 04 00 01 00 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 DF 40"
        )
        self.assertEqual(
            build_command(CommandV3.SET_SESSION, tid=4, payload=b"\x01\x00\x00\x00"),
            expected_set_sess,
        )

        # SET_GAIN all channels 1x * tid = 5
        expected_set_gain = bytes.fromhex(
            "A5 5A 03 10 02 03 05 00 05 00 FF FF FF FF 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 4E F3"
        )
        self.assertEqual(
            build_command(CommandV3.SET_GAIN, tid=5, payload=b"\xFF\xFF\xFF\xFF\x00"),
            expected_set_gain,
        )

        # GET_CHANNEL_CFG CH1..CH8 * tid = 6
        expected_get_cfg = bytes.fromhex(
            "A5 5A 03 10 01 03 06 00 02 00 00 08 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 CD 7C"
        )
        self.assertEqual(
            build_command(CommandV3.GET_CHANNEL_CFG, tid=6, payload=b"\x00\x08"),
            expected_get_cfg,
        )

        # START_STREAM * tid = 7
        expected_start_stream = bytes.fromhex(
            "A5 5A 03 10 10 01 07 00 00 00 00 00 00 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 13 40"
        )
        self.assertEqual(build_command(CommandV3.START_STREAM, tid=7), expected_start_stream)

    def test_pdf_p16_ping_response_and_event_vectors(self) -> None:
        ping_req = bytes.fromhex(
            "A5 5A 03 10 01 00 08 00 03 00 41 42 43 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 9C 4B"
        )
        self.assertEqual(build_command(CommandV3.PING, tid=8, payload=b"ABC"), ping_req)

        ping_resp = bytes.fromhex(
            "A5 5A 03 11 01 00 08 00 04 00 00 41 42 43 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 1E 0C"
        )
        parsed_resp = parse_control_frame(ping_resp)
        self.assertIsInstance(parsed_resp, ControlResponse)
        assert isinstance(parsed_resp, ControlResponse)
        self.assertEqual(parsed_resp.command, CommandV3.PING)
        self.assertEqual(parsed_resp.transaction_id, 8)
        self.assertEqual(parsed_resp.status, 0)
        self.assertEqual(parsed_resp.data, b"ABC")

        cfg_evt = bytes.fromhex(
            "A5 5A 03 12 01 00 00 00 03 00 07 02 03 00 00 00 "
            "00 00 00 00 00 00 00 00 00 00 00 00 00 00 45 F3"
        )
        parsed_evt = parse_control_frame(cfg_evt)
        self.assertIsInstance(parsed_evt, DeviceEvent)
        assert isinstance(parsed_evt, DeviceEvent)
        self.assertEqual(parsed_evt.event_id, EventId.CONFIG_CHANGED)
        self.assertEqual(parsed_evt.config_rev, 7)
        self.assertEqual(parsed_evt.original_command, CommandV3.SET_GAIN)

    def test_pdf_p16_data_frame_vector(self) -> None:
        header = bytes.fromhex("A5 5A 02 01 01 00 00 00 2A 00 00 00 40 90 02 00 00 00 00 00 FA 00 20 00")
        frame = header + bytes(96) + bytes.fromhex("AF A2")
        self.assertEqual(len(frame), 122)

        parsed = parse_data_frame(frame)
        self.assertEqual(parsed.session_id, 1)
        self.assertEqual(parsed.sample_index, 42)
        self.assertEqual(parsed.timestamp_us, 168_000)
        self.assertEqual(parsed.sample_rate, 250)
        self.assertEqual(parsed.channel_count, 32)
        self.assertEqual(parsed.flags, 0)
        self.assertEqual(parsed.raw_counts, (0,) * 32)

    def test_24bit_signed_twos_complement_and_voltage(self) -> None:
        self.assertEqual(decode_24bit_signed(0x00, 0x00, 0x01), 1)
        self.assertEqual(decode_24bit_signed(0xFF, 0xFF, 0xFF), -1)
        self.assertEqual(decode_24bit_signed(0x7F, 0xFF, 0xFF), 8_388_607)
        self.assertEqual(decode_24bit_signed(0x80, 0x00, 0x00), -8_388_608)

        lsb_v = counts_to_volts(1, gain=24, vref=4.5)
        self.assertAlmostEqual(lsb_v * 1e9, 22.35174, places=4)
        min_v = counts_to_volts(-8_388_608, gain=24, vref=4.5)
        self.assertAlmostEqual(min_v, -0.1875, places=6)

        # Verify gain scaling changes inversely with gain
        v_gain1 = counts_to_volts(1000, gain=1, vref=4.5)
        v_gain24 = counts_to_volts(1000, gain=24, vref=4.5)
        self.assertAlmostEqual(v_gain1 / v_gain24, 24.0, places=9)

    def test_channel_mask_and_flags(self) -> None:
        self.assertEqual(build_channel_mask([1]), 0x00000001)
        self.assertEqual(build_channel_mask([1, 2]), 0x00000003)
        self.assertEqual(build_channel_mask([32]), 0x80000000)
        self.assertEqual(build_channel_mask(range(1, 33)), 0xFFFFFFFF)

        self.assertEqual(FLAG_DRDY_SYNC_ERROR, 0x01)
        self.assertEqual(FLAG_ADS_STATUS_ERROR, 0x02)
        self.assertEqual(FLAG_ACQ_OVERRUN, 0x04)
        self.assertEqual(FLAG_LIVE_TX_DROP, 0x08)
        self.assertEqual(FLAG_SD_ERROR, 0x10)


if __name__ == "__main__":
    unittest.main()
