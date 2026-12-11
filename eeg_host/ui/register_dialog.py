"""
Low-Level ADS1299 Register Debugger & ESP32-C3 Wi-Fi AP HTTP Management Dialog.

Supports bilingual EN/ZH UI and:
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
from .i18n import tr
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
        self.resize(860, 620)
        self._mgr = session_mgr
        self._unlock_expires_at: float = 0.0

        self.tabs = QtWidgets.QTabWidget(self)
        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(self.tabs)

        reg_tab = QtWidgets.QWidget()
        self.tabs.addTab(reg_tab, "")
        self._build_reg_tab(reg_tab)

        esp_tab = QtWidgets.QWidget()
        self.tabs.addTab(esp_tab, "")
        self._build_esp_tab(esp_tab, esp_base_url)

        self.retranslate_ui()

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._update_unlock_timer)
        self._timer.start(500)

    def _build_reg_tab(self, parent: QtWidgets.QWidget) -> None:
        layout = QtWidgets.QVBoxLayout(parent)

        top = QtWidgets.QHBoxLayout()
        self.lbl_chip = QtWidgets.QLabel()
        top.addWidget(self.lbl_chip)
        self.dev_combo = QtWidgets.QComboBox()
        for d in range(4):
            self.dev_combo.addItem("", d)
        top.addWidget(self.dev_combo)

        self.btn_read_all = QtWidgets.QPushButton()
        self.btn_read_all.clicked.connect(self._on_read_all)
        top.addWidget(self.btn_read_all)

        self.btn_unlock = QtWidgets.QPushButton()
        self.btn_unlock.setProperty("accent", "primary")
        self.btn_unlock.clicked.connect(self._on_debug_unlock)
        top.addWidget(self.btn_unlock)

        self.unlock_lbl = QtWidgets.QLabel()
        top.addWidget(self.unlock_lbl)

        self.btn_reinit = QtWidgets.QPushButton()
        self.btn_reinit.setProperty("accent", "danger")
        self.btn_reinit.clicked.connect(self._on_ads_reinit)
        top.addWidget(self.btn_reinit)
        layout.addLayout(top)

        self.reg_table = QtWidgets.QTableWidget(len(ADS1299_REGISTERS), 4)
        self.reg_table.horizontalHeader().setStretchLastSection(True)
        for idx, (addr, name, ro) in enumerate(ADS1299_REGISTERS):
            self.reg_table.setItem(idx, 0, QtWidgets.QTableWidgetItem(f"0x{addr:02X}"))
            self.reg_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(name))
            self.reg_table.setItem(idx, 2, QtWidgets.QTableWidgetItem("RO" if ro else "R/W"))
            self.reg_table.setItem(idx, 3, QtWidgets.QTableWidgetItem("--"))
        layout.addWidget(self.reg_table, 1)

        self.wr_box = QtWidgets.QGroupBox()
        wr_lay = QtWidgets.QHBoxLayout(self.wr_box)
        self.lbl_wr_reg = QtWidgets.QLabel()
        wr_lay.addWidget(self.lbl_wr_reg)
        self.wr_reg_combo = QtWidgets.QComboBox()
        for addr, name, ro in ADS1299_REGISTERS:
            if not ro:
                self.wr_reg_combo.addItem(f"0x{addr:02X} ({name})", addr)
        wr_lay.addWidget(self.wr_reg_combo)

        self.lbl_wr_val = QtWidgets.QLabel()
        wr_lay.addWidget(self.lbl_wr_val)
        self.wr_val_edit = QtWidgets.QLineEdit("0x60")
        self.wr_val_edit.setFixedWidth(70)
        wr_lay.addWidget(self.wr_val_edit)

        self.lbl_wr_mask = QtWidgets.QLabel()
        wr_lay.addWidget(self.lbl_wr_mask)
        self.wr_mask_edit = QtWidgets.QLineEdit("0xFF")
        self.wr_mask_edit.setFixedWidth(70)
        wr_lay.addWidget(self.wr_mask_edit)

        self.btn_write = QtWidgets.QPushButton()
        self.btn_write.clicked.connect(self._on_reg_write)
        wr_lay.addWidget(self.btn_write)
        layout.addWidget(self.wr_box)

        self.reg_status = QtWidgets.QLabel()
        layout.addWidget(self.reg_status)

    def _build_esp_tab(self, parent: QtWidgets.QWidget, base_url: str) -> None:
        layout = QtWidgets.QVBoxLayout(parent)
        top = QtWidgets.QHBoxLayout()
        self.lbl_esp_url = QtWidgets.QLabel()
        top.addWidget(self.lbl_esp_url)
        self.esp_url_edit = QtWidgets.QLineEdit(base_url)
        top.addWidget(self.esp_url_edit)
        self.btn_esp_status = QtWidgets.QPushButton()
        self.btn_esp_status.setProperty("accent", "primary")
        self.btn_esp_status.clicked.connect(self._on_esp_status)
        top.addWidget(self.btn_esp_status)
        layout.addLayout(top)

        self.esp_info_box = QtWidgets.QPlainTextEdit()
        self.esp_info_box.setReadOnly(True)
        layout.addWidget(self.esp_info_box, 1)

        self.cfg_box = QtWidgets.QGroupBox()
        form = QtWidgets.QFormLayout(self.cfg_box)
        self.ssid_edit = QtWidgets.QLineEdit("EEG32CH")
        self.port_spin = QtWidgets.QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(3333)
        self.pass_edit = QtWidgets.QLineEdit()
        self.chk_clear_pass = QtWidgets.QCheckBox()

        self.lbl_ssid = QtWidgets.QLabel()
        self.lbl_tcp_port = QtWidgets.QLabel()
        self.lbl_password = QtWidgets.QLabel()
        form.addRow(self.lbl_ssid, self.ssid_edit)
        form.addRow(self.lbl_tcp_port, self.port_spin)
        form.addRow(self.lbl_password, self.pass_edit)
        form.addRow("", self.chk_clear_pass)

        btn_row = QtWidgets.QHBoxLayout()
        self.btn_save = QtWidgets.QPushButton()
        self.btn_save.clicked.connect(self._on_esp_save)
        self.btn_reset = QtWidgets.QPushButton()
        self.btn_reset.setProperty("accent", "danger")
        self.btn_reset.clicked.connect(self._on_esp_reset)
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_reset)
        form.addRow(btn_row)
        layout.addWidget(self.cfg_box)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("regdlg.title"))
        self.tabs.setTabText(0, tr("regdlg.tab_ads"))
        self.tabs.setTabText(1, tr("regdlg.tab_esp"))
        self.lbl_chip.setText(tr("regdlg.chip"))
        for d in range(self.dev_combo.count()):
            self.dev_combo.setItemText(d, tr("regdlg.chip_fmt", d=d, s=d * 8 + 1, e=d * 8 + 8))
        self.btn_read_all.setText(tr("regdlg.read_all"))
        self.btn_unlock.setText(tr("regdlg.unlock"))
        self.btn_reinit.setText(tr("regdlg.reinit"))
        self.reg_table.setHorizontalHeaderLabels([
            tr("regdlg.col_addr"),
            tr("regdlg.col_reg"),
            tr("regdlg.col_access"),
            tr("regdlg.col_val"),
        ])
        self.wr_box.setTitle(tr("regdlg.wr_group"))
        self.lbl_wr_reg.setText(tr("regdlg.reg"))
        self.lbl_wr_val.setText(tr("regdlg.val_hex"))
        self.lbl_wr_mask.setText(tr("regdlg.mask_hex"))
        self.btn_write.setText(tr("regdlg.write_btn"))
        if not self.reg_status.text():
            self.reg_status.setText(tr("chdlg.ready"))

        self.lbl_esp_url.setText(tr("regdlg.esp_url"))
        self.btn_esp_status.setText(tr("regdlg.query_status"))
        self.cfg_box.setTitle(tr("regdlg.ap_group"))
        self.lbl_ssid.setText(tr("regdlg.ssid"))
        self.lbl_tcp_port.setText(tr("regdlg.tcp_port"))
        self.lbl_password.setText(tr("regdlg.password"))
        self.pass_edit.setPlaceholderText(tr("regdlg.pass_ph"))
        self.chk_clear_pass.setText(tr("regdlg.clear_pass"))
        self.btn_save.setText(tr("regdlg.save_reboot"))
        self.btn_reset.setText(tr("regdlg.reset_ap"))
        self._update_unlock_timer()

    def _update_unlock_timer(self) -> None:
        rem = self._unlock_expires_at - time.monotonic()
        if rem > 0:
            self.unlock_lbl.setText(tr("regdlg.unlocked", sec=rem))
            self.unlock_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
        else:
            self.unlock_lbl.setText(tr("regdlg.locked"))
            self.unlock_lbl.setStyleSheet("color: #94A3B8;")

    def _on_debug_unlock(self) -> None:
        if self._mgr is None:
            return
        try:
            self._mgr.debug_unlock()
            self._unlock_expires_at = time.monotonic() + 30.0
            self._update_unlock_timer()
            self.reg_status.setText("DEBUG_UNLOCK OK (30s).")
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
            self.reg_status.setText(f"REG_READ OK (ADS{dev}, 24 regs).")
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
            self.reg_status.setText(f"REG_WRITE OK: ADS{dev} reg {reg:#04x} val={val:#04x} mask={mask:#04x}.")
            self._on_read_all()
        except (ValueError, CommandError, ConnectionError) as exc:
            self.reg_status.setText(f"REG_WRITE error: {exc}")

    def _on_ads_reinit(self) -> None:
        if self._mgr is None:
            return
        try:
            self._mgr.ads_reinit()
            self.reg_status.setText("ADS_REINIT OK (250 SPS, Gain 24).")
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
