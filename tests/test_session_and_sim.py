"""End-to-end integration tests: SessionManager, SimulatorTransport, Recorder, and TCP loopback."""

import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest

from eeg_host.core import (
    CommandError,
    HardwareSimulator,
    SampleRingBuffer,
    SessionManager,
    SessionRecorder,
    read_raw_bin_file,
)
from eeg_host.core.recorder import export_frames_to_csv
from eeg_host.protocol import CommandV3, TransportType, build_channel_mask
from eeg_host.transport import AcquisitionWorker, SimulatorTransport, TcpTransport


class TestSessionAndSimulator(unittest.TestCase):
    def test_recommended_init_config_impedance_debug_and_recording(self) -> None:
        sim = HardwareSimulator()
        transport = SimulatorTransport(sim)
        transport.connect()
        rb = SampleRingBuffer(capacity=4096)

        mgr = SessionManager(send_fn=lambda b: worker.send_bytes(b))
        worker = AcquisitionWorker(
            transport=transport,
            ring_buffer=rb,
            on_response=mgr.handle_response,
            on_event=mgr.handle_event,
        )
        worker.start()

        try:
            info, status, cfgs = mgr.initialize_device(TransportType.USB_CDC)
            self.assertEqual(info.channel_count, 32)
            self.assertEqual(info.sample_rate, 250)
            self.assertEqual(len(cfgs), 32)
            self.assertEqual(status.transport, TransportType.USB_CDC)

            # Set CH1..CH4 gain to 12x (code 5) and verify gain cache
            mgr.set_gain(build_channel_mask([1, 2, 3, 4]), 5)
            gains = mgr.get_gains()
            self.assertEqual(gains[:4], [12.0, 12.0, 12.0, 12.0])
            self.assertEqual(gains[4], 24.0)

            # Preserving flags update: set SRB2 on CH1+CH2, then add BIAS_P on CH2 only
            mgr.set_channel_flags(build_channel_mask([1, 2]), 0x01)
            mgr.update_channel_flags_preserving(build_channel_mask([2]), bias_p=True)
            mgr.refresh_channel_configs()
            self.assertTrue(mgr.channel_configs[0].srb2)
            self.assertFalse(mgr.channel_configs[0].bias_p)
            self.assertTrue(mgr.channel_configs[1].srb2)
            self.assertTrue(mgr.channel_configs[1].bias_p)

            # Impedance: CH1 normal (~4200 Ohm), CH31 (index 30) simulated OL -> None
            imp_ch1 = mgr.measure_impedance(0)
            imp_ch31 = mgr.measure_impedance(30)
            self.assertIsNotNone(imp_ch1)
            self.assertIsNone(imp_ch31)

            # Debug unlock & Register read/write + RO guard
            with self.assertRaises(CommandError):
                mgr.reg_write(0, 0x05, 0x10, 0xFF)  # locked -> UNSUPPORTED
            mgr.debug_unlock()
            mgr.reg_write(0, 0x05, 0x55, 0xFF)
            self.assertEqual(mgr.reg_read(0, 0x05, 1)[0], 0x55)
            with self.assertRaises(CommandError):
                mgr.reg_write(0, 0x00, 0x00, 0xFF)  # RO ID register -> INVALID

            # Host recording + streaming
            with tempfile.TemporaryDirectory() as tmpdir:
                rec = SessionRecorder(
                    output_dir=tmpdir,
                    session_id=7,
                    sample_rate=250,
                    device_info=info,
                    channel_configs=mgr.channel_configs,
                )
                mgr.set_session(7)
                worker.set_recorder(rec)
                mgr.start_stream()
                time.sleep(0.25)
                mgr.stop_stream()
                worker.set_recorder(None)
                bin_path = rec.close()

                self.assertGreater(rec.frames_written, 20)
                loaded = read_raw_bin_file(bin_path, verify_crc=True)
                self.assertEqual(len(loaded), rec.frames_written)
                self.assertEqual(loaded[0].session_id, 7)

                meta = json.loads(rec.meta_path.read_text(encoding="utf-8"))
                self.assertEqual(meta["channels"][0]["gain"], 12)

                csv_path = Path(tmpdir) / "export.csv"
                rows = export_frames_to_csv(loaded, csv_path, gains=mgr.get_gains())
                self.assertEqual(rows, len(loaded))
                self.assertTrue(csv_path.exists())
        finally:
            worker.stop()
            transport.disconnect()

    def test_tcp_loopback_streaming(self) -> None:
        """Verify TcpTransport + AcquisitionWorker + SessionManager over a real TCP socket."""
        sim = HardwareSimulator()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        stop_srv = threading.Event()

        def server_thread() -> None:
            conn, _ = srv.accept()
            conn.settimeout(0.01)
            try:
                while not stop_srv.is_set():
                    try:
                        data = conn.recv(1024)
                        if not data:
                            break
                        # Handle 32-byte command frames
                        for i in range(0, len(data) - 31, 32):
                            for resp in sim.handle_command_frame(data[i : i + 32]):
                                conn.sendall(resp)
                    except socket.timeout:
                        pass
                    if sim.streaming:
                        conn.sendall(sim.generate_next_sample_frame())
                        time.sleep(0.002)
            finally:
                conn.close()

        t_srv = threading.Thread(target=server_thread, daemon=True)
        t_srv.start()

        tcp = TcpTransport(host="127.0.0.1", port=port)
        tcp.connect()
        rb = SampleRingBuffer(capacity=1024)
        mgr = SessionManager(send_fn=lambda b: worker.send_bytes(b))
        worker = AcquisitionWorker(tcp, rb, on_response=mgr.handle_response)
        worker.start()

        try:
            info, status, _ = mgr.initialize_device(TransportType.WIFI_TCP)
            self.assertEqual(status.transport, TransportType.WIFI_TCP)
            self.assertEqual(info.channel_count, 32)
            mgr.start_stream()
            time.sleep(0.15)
            mgr.stop_stream()
            snap = rb.drain_unread()
            self.assertGreaterEqual(snap.count, 10)
        finally:
            stop_srv.set()
            worker.stop()
            tcp.disconnect()
            srv.close()
            t_srv.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
