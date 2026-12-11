"""
Main Window for the 32-Channel Biomedical EEG Desktop Host Application.

Coordinates:
  - Non-blocking background AcquisitionWorker (USB CDC / Wi-Fi TCP / Simulator)
  - SampleRingBuffer -> 30 Hz UI timer draining unread samples -> DspPipeline
  - Real-time 32-channel Oscilloscope + Welch PSD / Band Power Analyzer
  - Host raw `.bin` + `.meta.json` recording, CSV export, and SD-card control
  - Hardware flags monitoring, packet-gap tracking, and ASCII console
"""

from pathlib import Path
import time
import numpy as np

from ..core.recorder import SessionRecorder, export_frames_to_csv, read_raw_bin_file
from ..core.ring_buffer import SampleRingBuffer
from ..core.sequence import SequenceTracker
from ..core.session_mgr import CommandError, SessionManager
from ..dsp.filters import DspConfig, DspPipeline
from ..dsp.spectral import compute_psd_and_bands
from ..protocol.constants import (
    CHANNEL_COUNT,
    FLAG_NAMES,
    TransportType,
)
from ..protocol.models import ControlResponse, DeviceEvent, GapRecord
from ..transport.base import BaseTransport
from ..transport.serial_transport import SerialTransport, list_serial_ports
from ..transport.sim_transport import SimulatorTransport
from ..transport.tcp_transport import TcpTransport
from ..transport.worker import AcquisitionWorker
from .channel_dialog import ChannelConfigDialog
from .qt_compat import Qt, QtCore, QtWidgets, Signal
from .register_dialog import RegisterDebugDialog
from .spectrum_widget import SpectrumWidget
from .theme import APP_STYLESHEET
from .waveform_widget import WaveformWidget


class MainWindow(QtWidgets.QMainWindow):
    """Primary desktop instrumentation interface."""

    _sig_ascii = Signal(str)
    _sig_event = Signal(object)
    _sig_gap = Signal(object)
    _sig_flags = Signal(int, int)
    _sig_error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("EEG-32CH Desktop Acquisition & DSP Host (STM32H743 + 4x ADS1299)")
        self.resize(1420, 860)
        self.setStyleSheet(APP_STYLESHEET)

        # Core pipeline components
        self.ring_buffer = SampleRingBuffer(capacity=60_000)
        self.sequence_tracker = SequenceTracker()
        self.dsp_pipeline = DspPipeline(DspConfig(sample_rate=250))

        self.transport: BaseTransport | None = None
        self.worker: AcquisitionWorker | None = None
        self.session_mgr: SessionManager | None = None
        self.recorder: SessionRecorder | None = None

        # Pre-allocated display buffer (max 20s @ 1000 SPS = 20,000 samples)
        self._display_cap = 20_000
        self._disp_uv = np.zeros((0, CHANNEL_COUNT), dtype=np.float64)
        self._disp_gaps = np.zeros(0, dtype=np.uint8)
        self._selected_ch = 0
        self._current_sr = 250
        self._current_session = 1
        self._streaming = False
        self._last_spectrum_ts = 0.0
        self._latched_flags = 0

        self._build_ui()
        self._connect_signals()

        # 30 Hz non-blocking UI refresh timer
        self._ui_timer = QtCore.QTimer(self)
        self._ui_timer.timeout.connect(self._on_ui_tick)
        self._ui_timer.start(33)

        self._refresh_serial_ports()

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        # 1. Top Connection & Control Toolbar
        conn_bar = QtWidgets.QHBoxLayout()
        conn_bar.addWidget(QtWidgets.QLabel("Interface:"))
        self.iface_combo = QtWidgets.QComboBox()
        self.iface_combo.addItem("Hardware Simulator (32CH)", "SIM")
        self.iface_combo.addItem("USB CDC (Virtual COM)", "USB")
        self.iface_combo.addItem("Wi-Fi TCP (ESP32-C3)", "TCP")
        self.iface_combo.currentIndexChanged.connect(self._on_iface_changed)
        conn_bar.addWidget(self.iface_combo)

        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setMinimumWidth(150)
        conn_bar.addWidget(self.port_combo)

        self.btn_scan = QtWidgets.QPushButton("Scan Ports")
        self.btn_scan.clicked.connect(self._refresh_serial_ports)
        conn_bar.addWidget(self.btn_scan)

        self.tcp_host_edit = QtWidgets.QLineEdit("192.168.4.1")
        self.tcp_host_edit.setFixedWidth(115)
        self.tcp_port_spin = QtWidgets.QSpinBox()
        self.tcp_port_spin.setRange(1, 65535)
        self.tcp_port_spin.setValue(3333)
        conn_bar.addWidget(self.tcp_host_edit)
        conn_bar.addWidget(self.tcp_port_spin)

        self.btn_connect = QtWidgets.QPushButton("Connect & Init")
        self.btn_connect.setProperty("accent", "primary")
        self.btn_connect.clicked.connect(self._on_connect_clicked)
        conn_bar.addWidget(self.btn_connect)

        self.btn_stream = QtWidgets.QPushButton("Start Stream")
        self.btn_stream.setProperty("accent", "success")
        self.btn_stream.setEnabled(False)
        self.btn_stream.clicked.connect(self._on_toggle_stream)
        conn_bar.addWidget(self.btn_stream)

        conn_bar.addWidget(QtWidgets.QLabel("Session:"))
        self.session_spin = QtWidgets.QSpinBox()
        self.session_spin.setRange(1, 9999999)
        self.session_spin.setValue(1)
        conn_bar.addWidget(self.session_spin)

        self.btn_set_session = QtWidgets.QPushButton("Set Session")
        self.btn_set_session.setEnabled(False)
        self.btn_set_session.clicked.connect(self._on_set_session)
        conn_bar.addWidget(self.btn_set_session)

        self.btn_host_rec = QtWidgets.QPushButton("Host Record (.bin)")
        self.btn_host_rec.setEnabled(False)
        self.btn_host_rec.clicked.connect(self._on_toggle_host_record)
        conn_bar.addWidget(self.btn_host_rec)

        self.btn_sd_rec = QtWidgets.QPushButton("SD Record")
        self.btn_sd_rec.setEnabled(False)
        self.btn_sd_rec.clicked.connect(self._on_toggle_sd_record)
        conn_bar.addWidget(self.btn_sd_rec)

        conn_bar.addStretch(1)
        outer.addLayout(conn_bar)

        # 2. Main Split Workspace (Left DSP/Hardware Panel + Center Visualization Tabs)
        splitter = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter, 1)

        sidebar = QtWidgets.QWidget()
        sidebar.setFixedWidth(285)
        sb_layout = QtWidgets.QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(0, 0, 4, 0)

        # DSP Controls
        dsp_box = QtWidgets.QGroupBox("Real-Time DSP (Display Only)")
        dsp_form = QtWidgets.QFormLayout(dsp_box)

        self.chk_hpf = QtWidgets.QCheckBox("DC Removal / HPF (0.5 Hz)")
        self.chk_hpf.setChecked(True)
        self.chk_hpf.toggled.connect(self._on_dsp_changed)
        dsp_form.addRow(self.chk_hpf)

        self.chk_notch = QtWidgets.QCheckBox("Notch Filter")
        self.chk_notch.setChecked(True)
        self.chk_notch.toggled.connect(self._on_dsp_changed)
        self.notch_combo = QtWidgets.QComboBox()
        self.notch_combo.addItem("50 Hz", 50.0)
        self.notch_combo.addItem("60 Hz", 60.0)
        self.notch_combo.currentIndexChanged.connect(self._on_dsp_changed)
        dsp_form.addRow(self.chk_notch, self.notch_combo)

        self.chk_lpf = QtWidgets.QCheckBox("Low-Pass Filter")
        self.chk_lpf.setChecked(True)
        self.chk_lpf.toggled.connect(self._on_dsp_changed)
        self.lpf_spin = QtWidgets.QSpinBox()
        self.lpf_spin.setRange(10, 400)
        self.lpf_spin.setValue(45)
        self.lpf_spin.setSuffix(" Hz")
        self.lpf_spin.valueChanged.connect(self._on_dsp_changed)
        dsp_form.addRow(self.chk_lpf, self.lpf_spin)

        self.chk_car = QtWidgets.QCheckBox("Common Average Ref (CAR)")
        self.chk_car.toggled.connect(self._on_dsp_changed)
        dsp_form.addRow(self.chk_car)

        self.scale_combo = QtWidgets.QComboBox()
        for uv in (25, 50, 100, 200, 500, 1000):
            self.scale_combo.addItem(f"±{uv} uV", float(uv))
        self.scale_combo.setCurrentIndex(2)
        self.scale_combo.currentIndexChanged.connect(self._on_view_changed)
        dsp_form.addRow("Vertical Scale:", self.scale_combo)

        self.win_combo = QtWidgets.QComboBox()
        for sec in (2.0, 5.0, 10.0, 15.0):
            self.win_combo.addItem(f"{sec:.0f} sec", sec)
        self.win_combo.setCurrentIndex(1)
        self.win_combo.currentIndexChanged.connect(self._on_view_changed)
        dsp_form.addRow("Timebase:", self.win_combo)

        self.ch_view_combo = QtWidgets.QComboBox()
        self.ch_view_combo.addItem("All 32 Channels", list(range(32)))
        self.ch_view_combo.addItem("CH1..CH16 (ADS 0-1)", list(range(0, 16)))
        self.ch_view_combo.addItem("CH17..CH32 (ADS 2-3)", list(range(16, 32)))
        self.ch_view_combo.addItem("CH1..CH8 (ADS 0)", list(range(0, 8)))
        self.ch_view_combo.currentIndexChanged.connect(self._on_view_changed)
        dsp_form.addRow("Channel View:", self.ch_view_combo)
        sb_layout.addWidget(dsp_box)

        # Hardware & Config Tools
        hw_box = QtWidgets.QGroupBox("Hardware & Offline Tools")
        hw_lay = QtWidgets.QVBoxLayout(hw_box)
        self.btn_ch_cfg = QtWidgets.QPushButton("32-CH Config / Impedance...")
        self.btn_ch_cfg.setEnabled(False)
        self.btn_ch_cfg.clicked.connect(self._on_open_channel_dialog)
        hw_lay.addWidget(self.btn_ch_cfg)

        self.btn_reg_dbg = QtWidgets.QPushButton("Register Debugger & ESP32...")
        self.btn_reg_dbg.clicked.connect(self._on_open_register_dialog)
        hw_lay.addWidget(self.btn_reg_dbg)

        self.btn_load_bin = QtWidgets.QPushButton("Load & Export .bin File...")
        self.btn_load_bin.clicked.connect(self._on_load_bin_file)
        hw_lay.addWidget(self.btn_load_bin)
        sb_layout.addWidget(hw_box)

        # Telemetry & Health Box
        tel_box = QtWidgets.QGroupBox("Stream Telemetry & Flags")
        tel_form = QtWidgets.QFormLayout(tel_box)
        self.lbl_fw = QtWidgets.QLabel("--")
        self.lbl_rate = QtWidgets.QLabel("--")
        self.lbl_throughput = QtWidgets.QLabel("0.0 KB/s (0 SPS)")
        self.lbl_frames = QtWidgets.QLabel("0")
        self.lbl_gaps = QtWidgets.QLabel("0 (0 missing)")
        self.lbl_crc = QtWidgets.QLabel("0")
        self.lbl_flags = QtWidgets.QLabel("NONE")
        tel_form.addRow("Firmware:", self.lbl_fw)
        tel_form.addRow("Sample Rate:", self.lbl_rate)
        tel_form.addRow("Throughput:", self.lbl_throughput)
        tel_form.addRow("Frames OK:", self.lbl_frames)
        tel_form.addRow("Gaps:", self.lbl_gaps)
        tel_form.addRow("CRC Errors:", self.lbl_crc)
        tel_form.addRow("HW Flags:", self.lbl_flags)

        btn_clear_flags = QtWidgets.QPushButton("Clear Latched Flags")
        btn_clear_flags.clicked.connect(self._on_clear_flags)
        tel_form.addRow(btn_clear_flags)
        sb_layout.addWidget(tel_box)

        sb_layout.addStretch(1)
        splitter.addWidget(sidebar)

        # Center Tabs
        self.tabs = QtWidgets.QTabWidget()
        self.waveform_widget = WaveformWidget()
        self.waveform_widget.channelSelected.connect(self._on_channel_selected)
        self.tabs.addTab(self.waveform_widget, "32-Channel Oscilloscope")

        self.spectrum_widget = SpectrumWidget()
        self.tabs.addTab(self.spectrum_widget, "FFT / Band Power")

        self.console = QtWidgets.QPlainTextEdit()
        self.console.setReadOnly(True)
        self.tabs.addTab(self.console, "ASCII & Event Console")

        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(1, 1)

        self._on_iface_changed()
        self.statusBar().showMessage("Disconnected — Select Simulator, USB CDC, or Wi-Fi TCP to begin.")

    def _connect_signals(self) -> None:
        self._sig_ascii.connect(self._append_console)
        self._sig_event.connect(self._handle_device_event)
        self._sig_gap.connect(self._handle_gap_record)
        self._sig_flags.connect(self._handle_flags)
        self._sig_error.connect(self._handle_worker_error)

    def _append_console(self, line: str) -> None:
        self.console.appendPlainText(line)

    def _on_iface_changed(self) -> None:
        mode = self.iface_combo.currentData()
        is_usb = mode == "USB"
        is_tcp = mode == "TCP"
        self.port_combo.setVisible(is_usb)
        self.btn_scan.setVisible(is_usb)
        self.tcp_host_edit.setVisible(is_tcp)
        self.tcp_port_spin.setVisible(is_tcp)

    def _refresh_serial_ports(self) -> None:
        self.port_combo.clear()
        ports = list_serial_ports()
        if not ports:
            self.port_combo.addItem("(No COM ports detected)", "")
        else:
            for p in ports:
                self.port_combo.addItem(f"{p.device} — {p.description}", p.device)

    def _on_connect_clicked(self) -> None:
        if self.worker is not None:
            self._disconnect()
            return

        mode = self.iface_combo.currentData()
        try:
            if mode == "SIM":
                transport: BaseTransport = SimulatorTransport()
                target_tr = TransportType.USB_CDC
            elif mode == "USB":
                port = self.port_combo.currentData()
                if not port:
                    raise RuntimeError("No USB CDC port selected.")
                transport = SerialTransport(port=str(port))
                target_tr = TransportType.USB_CDC
            else:
                transport = TcpTransport(
                    host=self.tcp_host_edit.text().strip(),
                    port=self.tcp_port_spin.value(),
                )
                target_tr = TransportType.WIFI_TCP

            transport.connect()
            self.transport = transport
            self.ring_buffer.clear()
            self.sequence_tracker.reset()
            self._disp_uv = np.zeros((0, CHANNEL_COUNT), dtype=np.float64)
            self._disp_gaps = np.zeros(0, dtype=np.uint8)

            self.session_mgr = SessionManager(send_fn=lambda data: self.worker.send_bytes(data))  # type: ignore[union-attr]
            self.worker = AcquisitionWorker(
                transport=transport,
                ring_buffer=self.ring_buffer,
                sequence_tracker=self.sequence_tracker,
                on_response=self.session_mgr.handle_response,
                on_event=lambda e: self._sig_event.emit(e),
                on_gap=lambda g: self._sig_gap.emit(g),
                on_flags=lambda f, idx: self._sig_flags.emit(f, idx),
                on_ascii=lambda s: self._sig_ascii.emit(f"[ASCII] {s}"),
                on_error=lambda err: self._sig_error.emit(err),
            )
            self.worker.start()

            # Recommended binary initialization sequence (PDF p.2)
            info, status, cfgs = self.session_mgr.initialize_device(target_tr)
            self._current_sr = info.sample_rate
            self._current_session = status.session_id
            self.session_spin.setValue(self._current_session)
            self.dsp_pipeline.update_config(sample_rate=self._current_sr)
            self.dsp_pipeline.set_gains(self.session_mgr.get_gains())
            self.dsp_pipeline.reset_states()

            self.waveform_widget.set_metadata(gains=[c.gain for c in cfgs])
            self.lbl_fw.setText(f"v{info.firmware_version_str} (proto v{info.proto_ver})")
            self.lbl_rate.setText(f"{info.sample_rate} SPS")
            self._append_console(
                f"[INIT] Connected via {mode} | FW {info.firmware_version_str} | "
                f"{info.channel_count}ch | {info.sample_rate} SPS | Session {status.session_id}"
            )

            self.btn_connect.setText("Disconnect")
            self.btn_stream.setEnabled(True)
            self.btn_set_session.setEnabled(True)
            self.btn_host_rec.setEnabled(True)
            self.btn_sd_rec.setEnabled(True)
            self.btn_ch_cfg.setEnabled(True)
            self.statusBar().showMessage(f"Connected ({mode}) — Ready to stream.")

        except Exception as exc:
            self._disconnect()
            QtWidgets.QMessageBox.critical(self, "Connection Error", str(exc))

    def _disconnect(self) -> None:
        if self.recorder is not None:
            self.worker.set_recorder(None) if self.worker else None
            self.recorder.close()
            self.recorder = None
            self.btn_host_rec.setText("Host Record (.bin)")

        if self._streaming and self.session_mgr is not None:
            try:
                self.session_mgr.stop_stream()
            except Exception:
                pass
        self._streaming = False

        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        if self.transport is not None:
            self.transport.disconnect()
            self.transport = None
        self.session_mgr = None

        self.btn_connect.setText("Connect & Init")
        self.btn_stream.setText("Start Stream")
        self.btn_stream.setEnabled(False)
        self.btn_set_session.setEnabled(False)
        self.btn_host_rec.setEnabled(False)
        self.btn_sd_rec.setEnabled(False)
        self.btn_ch_cfg.setEnabled(False)
        self.statusBar().showMessage("Disconnected.")

    def _on_toggle_stream(self) -> None:
        if self.session_mgr is None:
            return
        try:
            if not self._streaming:
                self.dsp_pipeline.update_config(sample_rate=self._current_sr)
                self.dsp_pipeline.set_gains(self.session_mgr.get_gains())
                self.dsp_pipeline.reset_states()
                self.session_mgr.start_stream()
                self._streaming = True
                self.btn_stream.setText("Stop Stream")
                self.btn_stream.setProperty("accent", "danger")
                self.btn_stream.style().unpolish(self.btn_stream)
                self.btn_stream.style().polish(self.btn_stream)
                self._append_console("[CTRL] START_STREAM OK")
            else:
                self.session_mgr.stop_stream()
                self._streaming = False
                self.btn_stream.setText("Start Stream")
                self.btn_stream.setProperty("accent", "success")
                self.btn_stream.style().unpolish(self.btn_stream)
                self.btn_stream.style().polish(self.btn_stream)
                self._append_console("[CTRL] STOP_STREAM OK")
        except (CommandError, ConnectionError) as exc:
            QtWidgets.QMessageBox.warning(self, "Stream Command Failed", str(exc))

    def _on_set_session(self) -> None:
        if self.session_mgr is None:
            return
        sid = self.session_spin.value()
        try:
            self.session_mgr.set_session(sid)
            self._current_session = sid
            self._append_console(f"[CTRL] SET_SESSION -> {sid}")
        except (CommandError, ConnectionError) as exc:
            QtWidgets.QMessageBox.warning(self, "Set Session Failed", str(exc))

    def _on_toggle_host_record(self) -> None:
        if self.worker is None or self.session_mgr is None:
            return
        if self.recorder is None:
            out_dir = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select Recording Output Directory", str(Path.cwd() / "recordings")
            )
            if not out_dir:
                return
            self.recorder = SessionRecorder(
                output_dir=out_dir,
                session_id=self._current_session,
                sample_rate=self._current_sr,
                vref=self.session_mgr.vref,
                device_info=self.session_mgr.device_info,
                channel_configs=self.session_mgr.channel_configs,
            )
            self.worker.set_recorder(self.recorder)
            self.btn_host_rec.setText("Stop Host Record")
            self._append_console(f"[REC] Host recording started -> {self.recorder.bin_path}")
        else:
            self.worker.set_recorder(None)
            path = self.recorder.close()
            frames = self.recorder.frames_written
            self.recorder = None
            self.btn_host_rec.setText("Host Record (.bin)")
            self._append_console(f"[REC] Host recording saved ({frames} frames) -> {path}")

    def _on_toggle_sd_record(self) -> None:
        if self.session_mgr is None:
            return
        try:
            if self.btn_sd_rec.text() == "SD Record":
                self.session_mgr.start_record(self.session_spin.value())
                self.btn_sd_rec.setText("Stop SD Record")
                self._append_console("[SD] START_RECORD OK")
            else:
                sd_err = self.session_mgr.stop_record()
                self.btn_sd_rec.setText("SD Record")
                self._append_console(f"[SD] STOP_RECORD OK (sd_error={sd_err})")
        except (CommandError, ConnectionError) as exc:
            QtWidgets.QMessageBox.warning(self, "SD Record Error", str(exc))

    def _on_dsp_changed(self) -> None:
        self.dsp_pipeline.update_config(
            enable_dc_hpf=self.chk_hpf.isChecked(),
            enable_notch=self.chk_notch.isChecked(),
            notch_freq_hz=float(self.notch_combo.currentData()),
            enable_lpf=self.chk_lpf.isChecked(),
            lpf_cutoff_hz=float(self.lpf_spin.value()),
            enable_car=self.chk_car.isChecked(),
        )

    def _on_view_changed(self) -> None:
        self.waveform_widget.set_display_params(
            window_sec=float(self.win_combo.currentData()),
            scale_uv=float(self.scale_combo.currentData()),
            visible_channels=self.ch_view_combo.currentData(),
        )

    def _on_channel_selected(self, ch_idx: int) -> None:
        self._selected_ch = ch_idx

    def _on_open_channel_dialog(self) -> None:
        if self.session_mgr is None:
            return
        dlg = ChannelConfigDialog(self.session_mgr, self._current_sr, parent=self)
        dlg.exec()
        # Sync updated gains & rate back to DSP & oscilloscope
        if self.session_mgr.device_info:
            try:
                info = self.session_mgr.get_info()
                self._current_sr = info.sample_rate
                self.lbl_rate.setText(f"{self._current_sr} SPS")
            except Exception:
                pass
        self.dsp_pipeline.update_config(sample_rate=self._current_sr)
        self.dsp_pipeline.set_gains(self.session_mgr.get_gains())
        self.dsp_pipeline.reset_states()
        self.waveform_widget.set_metadata(
            gains=[c.gain for c in self.session_mgr.channel_configs],
            impedances=dlg.impedances_ohm if dlg.impedances_ohm else None,
            leadoff_mask=dlg.leadoff_mask,
        )

    def _on_open_register_dialog(self) -> None:
        dlg = RegisterDebugDialog(self.session_mgr, parent=self)
        dlg.exec()

    def _on_load_bin_file(self) -> None:
        bin_file, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open Raw 122B EEG .bin File", "", "Binary EEG (*.bin);;All Files (*)"
        )
        if not bin_file:
            return
        try:
            frames = read_raw_bin_file(bin_file, verify_crc=True)
            if not frames:
                QtWidgets.QMessageBox.information(self, "Empty File", "No frames found in file.")
                return
            csv_path = str(Path(bin_file).with_suffix(".csv"))
            gains = self.session_mgr.get_gains() if self.session_mgr else None
            written = export_frames_to_csv(frames, csv_path, gains=gains)
            QtWidgets.QMessageBox.information(
                self,
                "Offline Export Complete",
                f"Verified {len(frames)} CRC-valid frames.\nExported microvolt CSV to:\n{csv_path}",
            )
            self._append_console(f"[OFFLINE] Decoded {written} frames from {bin_file} -> {csv_path}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Decode Error", str(exc))

    def _handle_device_event(self, evt: DeviceEvent) -> None:
        if self.session_mgr:
            self.session_mgr.handle_event(evt)
        self._append_console(
            f"[EVENT] id={evt.event_id:#06x} cfg_rev={evt.config_rev} orig_cmd={evt.original_command}"
        )

    def _handle_gap_record(self, gap: GapRecord) -> None:
        self._append_console(
            f"[GAP] {gap.reason}: prev={gap.prev_sample_index} curr={gap.curr_sample_index} "
            f"missing={gap.missing_samples}"
        )

    def _handle_flags(self, flags: int, sample_idx: int) -> None:
        self._latched_flags |= flags
        active = [name for mask, name in FLAG_NAMES.items() if self._latched_flags & mask]
        self.lbl_flags.setText(", ".join(active) if active else "NONE")
        self.lbl_flags.setStyleSheet("color: #F87171; font-weight: 600;" if active else "")

    def _on_clear_flags(self) -> None:
        self._latched_flags = 0
        self.lbl_flags.setText("NONE")
        self.lbl_flags.setStyleSheet("")

    def _handle_worker_error(self, msg: str) -> None:
        self._append_console(f"[ERROR] {msg}")
        self._disconnect()
        QtWidgets.QMessageBox.critical(self, "Link Disconnected", msg)

    def _on_ui_tick(self) -> None:
        if self.worker is None:
            return

        snap = self.ring_buffer.drain_unread(max_items=4000)
        if snap.count > 0:
            last_sr = int(snap.sample_rates[-1])
            if last_sr != self._current_sr:
                self._current_sr = last_sr
                self.dsp_pipeline.update_config(sample_rate=last_sr)
                self.lbl_rate.setText(f"{last_sr} SPS")

            processed_uv = self.dsp_pipeline.process_chunk(snap.counts, snap.gap_markers)
            if self._disp_uv.shape[0] == 0:
                self._disp_uv = processed_uv[-self._display_cap :]
                self._disp_gaps = snap.gap_markers[-self._display_cap :]
            else:
                self._disp_uv = np.vstack((self._disp_uv, processed_uv))[-self._display_cap :]
                self._disp_gaps = np.concatenate((self._disp_gaps, snap.gap_markers))[-self._display_cap :]

            self.waveform_widget.update_samples(self._disp_uv, self._disp_gaps, self._current_sr)

        # Update PSD at ~5 Hz when visible or streaming
        now = time.monotonic()
        if self._disp_uv.shape[0] >= 64 and (now - self._last_spectrum_ts) >= 0.2:
            self._last_spectrum_ts = now
            if self.tabs.currentWidget() is self.spectrum_widget:
                win_n = min(self._disp_uv.shape[0], self._current_sr * 4)
                res = compute_psd_and_bands(
                    self._disp_uv[-win_n:, self._selected_ch],
                    sample_rate=self._current_sr,
                    gap_markers=self._disp_gaps[-win_n:],
                )
                self.spectrum_widget.update_spectrum(self._selected_ch, res)

        # Telemetry labels
        stats = self.worker.parser.stats
        self.lbl_throughput.setText(
            f"{self.worker.current_bps / 1000.0:.1f} KB/s ({self.worker.current_sps:.0f} SPS)"
        )
        self.lbl_frames.setText(f"{stats.data_frames_ok:,}")
        self.lbl_gaps.setText(
            f"{len(self.sequence_tracker.gap_history)} ({self.sequence_tracker.total_missing_samples} missing)"
        )
        self.lbl_crc.setText(f"{stats.crc_errors}")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._disconnect()
        super().closeEvent(event)
