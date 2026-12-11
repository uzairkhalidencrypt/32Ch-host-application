"""
32-Channel ADS1299 Configuration, Lead-Off & Impedance Measurement Dialog.

Implements:
  - Per-channel Gain (1..24), Mode (0..8), SRB2, BIAS_P, BIAS_N
  - Safe flag-preserving updates via `SessionManager.update_channel_flags_preserving`
  - Global BIAS amplifier (SET_BIAS), SRB1 (SET_SRB1), Sample Rate (SET_RATE), Test Signal
  - Lead-Off Detection (LEADOFF_START/STOP/READ)
  - Electrode-Reference Impedance Sweep (IMPEDANCE_MEASURE) with OL (0xFFFFFFFF) handling
"""

from ..core.session_mgr import CommandError, SessionManager
from ..protocol.constants import (
    CHANNEL_COUNT,
    CHANNEL_MODE_NAMES,
    GAIN_CODE_MAP,
    LEADOFF_CURRENT_NAMES,
    SUPPORTED_SAMPLE_RATES,
)
from .qt_compat import Qt, QtWidgets


class ChannelConfigDialog(QtWidgets.QDialog):
    """Interactive 32-channel ADS1299 matrix & impedance/lead-off controller."""

    def __init__(
        self,
        session_mgr: SessionManager,
        current_sample_rate: int = 250,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("32-Channel ADS1299 Configuration & Impedance")
        self.resize(980, 680)
        self._mgr = session_mgr
        self._sample_rate = current_sample_rate
        self.impedances_ohm: dict[int, int | None] = {}
        self.leadoff_mask: int = 0

        self._build_ui()
        self._populate_table()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)

        note = QtWidgets.QLabel(
            "Note: Changing gain, mode, flags, rate, or running impedance requires stream and SD recording to be stopped."
        )
        note.setStyleSheet("color: #FBBF24;")
        root.addWidget(note)

        # Global Settings Bar
        global_box = QtWidgets.QGroupBox("Global ADS1299 Settings")
        g_layout = QtWidgets.QHBoxLayout(global_box)

        g_layout.addWidget(QtWidgets.QLabel("Sample Rate:"))
        self.rate_combo = QtWidgets.QComboBox()
        for sr in SUPPORTED_SAMPLE_RATES:
            self.rate_combo.addItem(f"{sr} SPS", sr)
        idx = self.rate_combo.findData(self._sample_rate)
        if idx >= 0:
            self.rate_combo.setCurrentIndex(idx)
        g_layout.addWidget(self.rate_combo)
        btn_rate = QtWidgets.QPushButton("Apply Rate")
        btn_rate.clicked.connect(self._on_apply_rate)
        g_layout.addWidget(btn_rate)

        self.chk_bias = QtWidgets.QCheckBox("BIAS Amp (Dev0)")
        self.chk_bias.setChecked(True)
        self.chk_bias_ref = QtWidgets.QCheckBox("Int BIAS Ref")
        self.chk_bias_ref.setChecked(True)
        btn_bias = QtWidgets.QPushButton("Set BIAS")
        btn_bias.clicked.connect(self._on_apply_bias)
        g_layout.addWidget(self.chk_bias)
        g_layout.addWidget(self.chk_bias_ref)
        g_layout.addWidget(btn_bias)

        self.chk_srb1 = QtWidgets.QCheckBox("SRB1 Closed (All 4x ADS)")
        self.chk_srb1.setChecked(True)
        btn_srb1 = QtWidgets.QPushButton("Set SRB1")
        btn_srb1.clicked.connect(self._on_apply_srb1)
        g_layout.addWidget(self.chk_srb1)
        g_layout.addWidget(btn_srb1)

        self.chk_testsig = QtWidgets.QCheckBox("Test Sig")
        btn_testsig = QtWidgets.QPushButton("Apply Test Sig")
        btn_testsig.clicked.connect(self._on_apply_test_signal)
        g_layout.addWidget(self.chk_testsig)
        g_layout.addWidget(btn_testsig)
        root.addWidget(global_box)

        # 32-Channel Table
        self.table = QtWidgets.QTableWidget(CHANNEL_COUNT, 9)
        self.table.setHorizontalHeaderLabels([
            "Sel",
            "Channel",
            "Chip",
            "Gain",
            "Mode",
            "SRB2",
            "BIAS_P",
            "BIAS_N",
            "Impedance / LOFF",
        ])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 38)
        self.table.setColumnWidth(1, 70)
        self.table.setColumnWidth(2, 65)
        self.table.setColumnWidth(3, 65)
        self.table.setColumnWidth(4, 155)
        self.table.setColumnWidth(5, 55)
        self.table.setColumnWidth(6, 65)
        self.table.setColumnWidth(7, 65)
        root.addWidget(self.table, 1)

        # Bulk Channel Action Bar
        bulk_box = QtWidgets.QGroupBox("Bulk Apply to Selected Channels")
        b_layout = QtWidgets.QHBoxLayout(bulk_box)

        btn_sel_all = QtWidgets.QPushButton("Select All")
        btn_sel_all.clicked.connect(lambda: self._select_range(0, 32, True))
        btn_sel_none = QtWidgets.QPushButton("Clear Sel")
        btn_sel_none.clicked.connect(lambda: self._select_range(0, 32, False))
        b_layout.addWidget(btn_sel_all)
        b_layout.addWidget(btn_sel_none)

        b_layout.addWidget(QtWidgets.QLabel("Gain:"))
        self.gain_combo = QtWidgets.QComboBox()
        for code, val in GAIN_CODE_MAP.items():
            self.gain_combo.addItem(f"x{val}", code)
        self.gain_combo.setCurrentIndex(6)
        b_layout.addWidget(self.gain_combo)
        btn_gain = QtWidgets.QPushButton("Set Gain")
        btn_gain.clicked.connect(self._on_apply_gain)
        b_layout.addWidget(btn_gain)

        b_layout.addWidget(QtWidgets.QLabel("Mode:"))
        self.mode_combo = QtWidgets.QComboBox()
        for m_id, m_name in CHANNEL_MODE_NAMES.items():
            self.mode_combo.addItem(f"{m_id}: {m_name}", m_id)
        b_layout.addWidget(self.mode_combo)
        btn_mode = QtWidgets.QPushButton("Set Mode")
        btn_mode.clicked.connect(self._on_apply_mode)
        b_layout.addWidget(btn_mode)

        self.chk_set_srb2 = QtWidgets.QCheckBox("SRB2")
        self.chk_set_bp = QtWidgets.QCheckBox("BIAS_P")
        self.chk_set_bn = QtWidgets.QCheckBox("BIAS_N")
        btn_flags = QtWidgets.QPushButton("Overwrite Flags")
        btn_flags.clicked.connect(self._on_apply_flags)
        b_layout.addWidget(self.chk_set_srb2)
        b_layout.addWidget(self.chk_set_bp)
        b_layout.addWidget(self.chk_set_bn)
        b_layout.addWidget(btn_flags)
        root.addWidget(bulk_box)

        # Lead-off & Impedance Bar
        imp_box = QtWidgets.QGroupBox("Impedance & Lead-Off Diagnostics")
        i_layout = QtWidgets.QHBoxLayout(imp_box)

        i_layout.addWidget(QtWidgets.QLabel("Current:"))
        self.curr_combo = QtWidgets.QComboBox()
        for c_id, c_name in LEADOFF_CURRENT_NAMES.items():
            self.curr_combo.addItem(c_name, c_id)
        i_layout.addWidget(self.curr_combo)

        btn_imp = QtWidgets.QPushButton("Measure Impedance (Selected)")
        btn_imp.setProperty("accent", "primary")
        btn_imp.clicked.connect(self._on_measure_impedance)
        i_layout.addWidget(btn_imp)

        btn_loff_start = QtWidgets.QPushButton("Start Lead-Off")
        btn_loff_start.clicked.connect(self._on_leadoff_start)
        btn_loff_read = QtWidgets.QPushButton("Read Lead-Off")
        btn_loff_read.clicked.connect(self._on_leadoff_read)
        btn_loff_stop = QtWidgets.QPushButton("Stop Lead-Off")
        btn_loff_stop.clicked.connect(self._on_leadoff_stop)
        i_layout.addWidget(btn_loff_start)
        i_layout.addWidget(btn_loff_read)
        i_layout.addWidget(btn_loff_stop)

        btn_refresh = QtWidgets.QPushButton("Refresh Mirror (GET_CHANNEL_CFG)")
        btn_refresh.clicked.connect(self._on_refresh)
        i_layout.addWidget(btn_refresh)
        root.addWidget(imp_box)

        self.status_label = QtWidgets.QLabel("Ready")
        root.addWidget(self.status_label)

    def _populate_table(self) -> None:
        cfgs = self._mgr.channel_configs
        for i in range(CHANNEL_COUNT):
            cfg = cfgs[i]
            sel_item = QtWidgets.QTableWidgetItem()
            sel_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            sel_item.setCheckState(Qt.CheckState.Checked if i == 0 else Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, sel_item)

            self.table.setItem(i, 1, QtWidgets.QTableWidgetItem(f"CH{i + 1:02d}"))
            self.table.setItem(i, 2, QtWidgets.QTableWidgetItem(f"ADS{i // 8}"))
            self.table.setItem(i, 3, QtWidgets.QTableWidgetItem(f"x{cfg.gain}"))
            self.table.setItem(i, 4, QtWidgets.QTableWidgetItem(cfg.mode_name))
            self.table.setItem(i, 5, QtWidgets.QTableWidgetItem("ON" if cfg.srb2 else "-"))
            self.table.setItem(i, 6, QtWidgets.QTableWidgetItem("ON" if cfg.bias_p else "-"))
            self.table.setItem(i, 7, QtWidgets.QTableWidgetItem("ON" if cfg.bias_n else "-"))

            imp_txt = "--"
            if self.leadoff_mask & (1 << i):
                imp_txt = "LEAD-OFF"
            elif i in self.impedances_ohm:
                ohm = self.impedances_ohm[i]
                imp_txt = "OL (Open Load)" if ohm is None else f"{ohm / 1000.0:.2f} kOhm"
            self.table.setItem(i, 8, QtWidgets.QTableWidgetItem(imp_txt))

    def _select_range(self, start: int, end: int, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(start, end):
            item = self.table.item(i, 0)
            if item is not None:
                item.setCheckState(state)

    def _selected_mask(self) -> int:
        mask = 0
        for i in range(CHANNEL_COUNT):
            item = self.table.item(i, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                mask |= 1 << i
        return mask

    def _run_cmd(self, label: str, fn) -> None:
        try:
            fn()
            self.status_label.setText(f"OK: {label}")
            self._populate_table()
        except (CommandError, ValueError, ConnectionError) as exc:
            self.status_label.setText(f"ERROR ({label}): {exc}")

    def _on_apply_rate(self) -> None:
        sr = int(self.rate_combo.currentData())
        self._run_cmd(f"SET_RATE {sr}", lambda: self._mgr.set_rate(sr))

    def _on_apply_bias(self) -> None:
        en = self.chk_bias.isChecked()
        ref = 1 if self.chk_bias_ref.isChecked() else 0
        self._run_cmd("SET_BIAS", lambda: self._mgr.set_bias(en, ref))

    def _on_apply_srb1(self) -> None:
        self._run_cmd("SET_SRB1", lambda: self._mgr.set_srb1(self.chk_srb1.isChecked()))

    def _on_apply_test_signal(self) -> None:
        en = self.chk_testsig.isChecked()
        self._run_cmd("SET_TEST_SIGNAL", lambda: self._mgr.set_test_signal(en, amp=0, freq=0))

    def _on_apply_gain(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText("Select at least one channel first.")
            return
        code = int(self.gain_combo.currentData())
        self._run_cmd("SET_GAIN", lambda: self._mgr.set_gain(mask, code))

    def _on_apply_mode(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText("Select at least one channel first.")
            return
        mode = int(self.mode_combo.currentData())
        self._run_cmd("SET_CHANNEL_MODE", lambda: self._mgr.set_channel_mode(mask, mode))

    def _on_apply_flags(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText("Select at least one channel first.")
            return
        flg = (
            (1 if self.chk_set_srb2.isChecked() else 0)
            | (2 if self.chk_set_bp.isChecked() else 0)
            | (4 if self.chk_set_bn.isChecked() else 0)
        )
        self._run_cmd("SET_CHANNEL_FLAGS", lambda: self._mgr.set_channel_flags(mask, flg))

    def _on_measure_impedance(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText("Select channels to measure impedance.")
            return
        curr = int(self.curr_combo.currentData())

        def _measure_all() -> None:
            for ch in range(CHANNEL_COUNT):
                if mask & (1 << ch):
                    self.impedances_ohm[ch] = self._mgr.measure_impedance(ch, curr)

        self._run_cmd("IMPEDANCE_MEASURE", _measure_all)

    def _on_leadoff_start(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText("Select channels for lead-off detection.")
            return
        curr = int(self.curr_combo.currentData())
        self._run_cmd("LEADOFF_START", lambda: self._mgr.leadoff_start(mask, curr, freq_code=2))

    def _on_leadoff_read(self) -> None:
        def _read() -> None:
            self.leadoff_mask = self._mgr.leadoff_read()

        self._run_cmd("LEADOFF_READ", _read)

    def _on_leadoff_stop(self) -> None:
        def _stop() -> None:
            self._mgr.leadoff_stop()
            self.leadoff_mask = 0

        self._run_cmd("LEADOFF_STOP", _stop)

    def _on_refresh(self) -> None:
        self._run_cmd("GET_CHANNEL_CFG", self._mgr.refresh_channel_configs)
