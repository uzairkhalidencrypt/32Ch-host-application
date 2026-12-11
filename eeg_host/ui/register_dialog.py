"""
Low-Level ADS1299 Register Debugger & ESP32-C3 Wi-Fi AP HTTP Management Dialog.

Supports:
  - DEBUG_UNLOCK (0x04F0, magic 0x4F5A31A5, 30s TTL countdown)
  - REG_READ (0x0401) across ADS1299 dev 0..3, registers 0x00..0x17
  - REG_WRITE (0x0402) with bitmask & read-only register protection
  - ADS_REINIT (0x0501)
  - ESP32-C3 HTTP /api/status, /save, /reset
"""

import time

from ..core.session_mgr import CommandError, SessionManager
from ..protocol.constants import ADS1299_REGISTERS
from ..transport.esp_http import EspHttpClient
from .qt_compat import QtCore, QtWidgets


class RegisterDebugDialog(QtWidgets.QDialog):
    """ADS1299 register inspector and ESP32-C3 Wi-Fi HTTP manager."""

    def __init__(
        self,
        session_mgr: SessionManager | None,
        esp_base_url: str = "http://192.168.4.1",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Hardware Register Debugger & ESP32-C3 Wi-Fi Manager")
        self.resize(840, 600)
        self._mgr = session_mgr
        self._unlock_expires_at: float = 0.0

        tabs = QtWidgets.QTabWidget(self)
        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(tabs)

        # Tab 1: ADS1299 Registers
        reg_tab = QtWidgets.QWidget()
        tabs.addTab(reg_tab, "ADS1299 Registers")
        self._build_reg_tab(reg_tab)

        # Tab 2: ESP32-C3 HTTP Management
        esp_tab = QtWidgets.QWidget()
        tabs.addTab(esp_tab, "ESP32-C3 Wi-Fi AP (HTTP)")
        self._build_esp_tab(esp_tab, esp_base_url)

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._update_unlock_timer)
        self._timer.start(500)

    def _build_reg_tab(self, parent: QtWidgets.QWidget) -> None:
        layout = QtWidgets.QVBoxLayout(parent)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("ADS Chip:"))
        self.dev_combo = QtWidgets.QComboBox()
        for d in range(4):
            self.dev_combo.addItem(f"Device {d} (CH{d*8+1}..CH{d*8+8})", d)
        top.addWidget(self.dev_combo)

        btn_read_all = QtWidgets.QPushButton("Read All 24 Registers")
        btn_read_all.clicked.connect(self._on_read_all)
        top.addWidget(btn_read_all)

        btn_unlock = QtWidgets.QPushButton("DEBUG_UNLOCK (30s)")
        btn_unlock.setProperty("accent", "primary")
        btn_unlock.clicked.connect(self._on_debug_unlock)
        top.addWidget(btn_unlock)

        self.unlock_lbl = QtWidgets.QLabel("Locked")
        top.addWidget(self.unlock_lbl)

        btn_reinit = QtWidgets.QPushButton("ADS_REINIT (5s)")
        btn_reinit.setProperty("accent", "danger")
        btn_reinit.clicked.connect(self._on_ads_reinit)
        top.addWidget(btn_reinit)
        layout.addLayout(top)

        self.reg_table = QtWidgets.QTableWidget(len(ADS1299_REGISTERS), 4)
        self.reg_table.setHorizontalHeaderLabels(["Addr", "Register", "Access", "Value (Hex)"])
        self.reg_table.horizontalHeader().setStretchLastSection(True)
        for idx, (addr, name, ro) in enumerate(ADS1299_REGISTERS):
            self.reg_table.setItem(idx, 0, QtWidgets.QTableWidgetItem(f"0x{addr:02X}"))
            self.reg_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(name))
            self.reg_table.setItem(idx, 2, QtWidgets.QTableWidgetItem("RO" if ro else "R/W"))
            self.reg_table.setItem(idx, 3, QtWidgets.QTableWidgetItem("--"))
        layout.addWidget(self.reg_table, 1)

        wr_box = QtWidgets.QGroupBox("Masked Register Write (REG_WRITE 0x0402)")
        wr_lay = QtWidgets.QHBoxLayout(wr_box)
        wr_lay.addWidget(QtWidgets.QLabel("Reg:"))
        self.wr_reg_combo = QtWidgets.QComboBox()
        for addr, name, ro in ADS1299_REGISTERS:
            if not ro:
                self.wr_reg_combo.addItem(f"0x{addr:02X} ({name})", addr)
        wr_lay.addWidget(self.wr_reg_combo)

        wr_lay.addWidget(QtWidgets.QLabel("Value (hex):"))
        self.wr_val_edit = QtWidgets.QLineEdit("0x60")
        self.wr_val_edit.setFixedWidth(70)
        wr_lay.addWidget(self.wr_val_edit)

        wr_lay.addWidget(QtWidgets.QLabel("Mask (hex):"))
        self.wr_mask_edit = QtWidgets.QLineEdit("0xFF")
        self.wr_mask_edit.setFixedWidth(70)
        wr_lay.addWidget(self.wr_mask_edit)

        btn_write = QtWidgets.QPushButton("Write Register")
        btn_write.clicked.connect(self._on_reg_write)
        wr_lay.addWidget(btn_write)
        layout.addWidget(wr_box)

        self.reg_status = QtWidgets.QLabel("Ready")
        layout.addWidget(self.reg_status)

    def _build_esp_tab(self, parent: QtWidgets.QWidget, base_url: str) -> None:
        layout = QtWidgets.QVBoxLayout(parent)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("ESP URL:"))
        self.esp_url_edit = QtWidgets.QLineEdit(base_url)
        top.addWidget(self.esp_url_edit)
        btn_status = QtWidgets.QPushButton("Query /api/status")
        btn_status.setProperty("accent", "primary")
        btn_status.clicked.connect(self._on_esp_status)
        top.addWidget(btn_status)
        layout.addLayout(top)

        self.esp_info_box = QtWidgets.QPlainTextEdit()
        self.esp_info_box.setReadOnly(True)
        layout.addWidget(self.esp_info_box, 1)

        cfg_box = QtWidgets.QGroupBox("AP NVS Configuration (POST /save — reboots ESP32)")
        form = QtWidgets.QFormLayout(cfg_box)
        self.ssid_edit = QtWidgets.QLineEdit("EEG32CH")
        self.port_spin = QtWidgets.QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(3333)
        self.pass_edit = QtWidgets.QLineEdit()
        self.pass_edit.setPlaceholderText("Leave blank to keep existing password (8..63 chars)")
        self.chk_clear_pass = QtWidgets.QCheckBox("Clear Password (open AP)")
        form.addRow("SSID (1..32B):", self.ssid_edit)
        form.addRow("TCP Port (!=80):", self.port_spin)
        form.addRow("Password:", self.pass_edit)
        form.addRow("", self.chk_clear_pass)

        btn_row = QtWidgets.QHBoxLayout()
        btn_save = QtWidgets.QPushButton("Save & Reboot ESP")
        btn_save.clicked.connect(self._on_esp_save)
        btn_reset = QtWidgets.QPushButton("Factory Reset AP")
        btn_reset.setProperty("accent", "danger")
        btn_reset.clicked.connect(self._on_esp_reset)
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_reset)
        form.addRow(btn_row)
        layout.addWidget(cfg_box)

    def _update_unlock_timer(self) -> None:
        rem = self._unlock_expires_at - time.monotonic()
        if rem > 0:
            self.unlock_lbl.setText(f"Unlocked ({rem:.0f}s)")
            self.unlock_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
        else:
            self.unlock_lbl.setText("Locked")
            self.unlock_lbl.setStyleSheet("color: #94A3B8;")

    def _on_debug_unlock(self) -> None:
        if self._mgr is None:
            return
        try:
            self._mgr.debug_unlock()
            self._unlock_expires_at = time.monotonic() + 30.0
            self._update_unlock_timer()
            self.reg_status.setText("DEBUG_UNLOCK OK (valid 30s).")
        except (CommandError, ConnectionError) as exc:
            self.reg_status.setText(f"DEBUG_UNLOCK error: {exc}")

    def _on_read_all(self) -> None:
        if self._mgr is None:
            return
        dev = int(self.dev_combo.currentData())
        try:
            vals = bytearray()
            for offset in (0, 8, 16):
                vals.extend(self._mgr.reg_read(dev, offset, 8))
            for idx, b in enumerate(vals[: len(ADS1299_REGISTERS)]):
                self.reg_table.setItem(idx, 3, QtWidgets.QTableWidgetItem(f"0x{b:02X} ({b:08b})"))
            self.reg_status.setText(f"Read 24 registers from ADS device {dev}.")
        except (CommandError, ConnectionError) as exc:
            self.reg_status.setText(f"REG_READ error: {exc}")

    def _on_reg_write(self) -> None:
        if self._mgr is None:
            return
        dev = int(self.dev_combo.currentData())
        reg = int(self.wr_reg_combo.currentData())
        try:
            val = int(self.wr_val_edit.text(), 16)
            mask = int(self.wr_mask_edit.text(), 16)
            self._mgr.reg_write(dev, reg, val, mask)
            self.reg_status.setText(f"Wrote dev {dev} reg {reg:#04x} val={val:#04x} mask={mask:#04x}.")
            self._on_read_all()
        except (ValueError, CommandError, ConnectionError) as exc:
            self.reg_status.setText(f"REG_WRITE error: {exc}")

    def _on_ads_reinit(self) -> None:
        if self._mgr is None:
            return
        try:
            self._mgr.ads_reinit()
            self.reg_status.setText("ADS_REINIT complete (250 SPS, Gain 24 restored).")
        except (CommandError, ConnectionError) as exc:
            self.reg_status.setText(f"ADS_REINIT error: {exc}")

    def _on_esp_status(self) -> None:
        try:
            client = EspHttpClient(self.esp_url_edit.text().strip())
            st = client.get_status()
            self.esp_info_box.setPlainText(
                f"FW: {st.fw} | STM32: {st.stm32} | Mode: {st.mode}\n"
                f"SSID: {st.ssid} | Port: {st.port} | Auth: {st.auth} | Uptime: {st.uptime_s}s\n"
                f"Client Busy: {st.client_busy} | STA Count: {st.sta}\n"
                f"Sessions: {st.sessions} | Takeovers: {st.takeovers}\n"
                f"TCP Payloads: {st.tcp_payloads} | EEG Frames: {st.eeg_frames}\n"
                f"RX Dropped: {st.rx_dropped} | SPI Bad: {st.spi_bad} | SPI Drop: {st.spi_drop}\n"
            )
            self.ssid_edit.setText(st.ssid or "EEG32CH")
            self.port_spin.setValue(st.port or 3333)
        except Exception as exc:
            self.esp_info_box.setPlainText(f"HTTP /api/status failed: {exc}")

    def _on_esp_save(self) -> None:
        try:
            client = EspHttpClient(self.esp_url_edit.text().strip())
            res = client.save_config(
                ssid=self.ssid_edit.text().strip(),
                port=self.port_spin.value(),
                password=self.pass_edit.text(),
                clear_pass=self.chk_clear_pass.isChecked(),
            )
            self.esp_info_box.appendPlainText(f"\nSave response: {res}")
        except Exception as exc:
            self.esp_info_box.appendPlainText(f"\nSave failed: {exc}")

    def _on_esp_reset(self) -> None:
        try:
            client = EspHttpClient(self.esp_url_edit.text().strip())
            res = client.reset_defaults()
            self.esp_info_box.appendPlainText(f"\nReset response: {res}")
        except Exception as exc:
            self.esp_info_box.appendPlainText(f"\nReset failed: {exc}")
