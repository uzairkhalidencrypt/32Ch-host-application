"""
32-Channel ADS1299 Configuration, Lead-Off & Impedance Measurement Dialog.

Implements:
  - Full bilingual EN/ZH UI via `i18n`
  - Auto-pause & auto-resume streaming around configuration commands (prevents BUSY errors)
  - Quick chip selection (CH1-8, CH9-16, CH17-24, CH25-32) + Select All / Clear
  - Per-channel Gain (1..24), Mode (0..8), SRB2, BIAS_P, BIAS_N
  - Global BIAS amplifier (SET_BIAS), SRB1 (SET_SRB1), Sample Rate (SET_RATE), Test Signal
  - Lead-Off Detection (LEADOFF_START/STOP/READ) & Electrode Impedance (IMPEDANCE_MEASURE)
"""

from typing import Callable

from ..core.session_mgr import CommandError, SessionManager
from ..protocol.constants import (
    CHANNEL_COUNT,
    CHANNEL_MODE_NAMES,
    GAIN_CODE_MAP,
    LEADOFF_CURRENT_NAMES,
    SUPPORTED_SAMPLE_RATES,
)
from .i18n import tr
from .qt_compat import Qt, QtWidgets


class ChannelConfigDialog(QtWidgets.QDialog):
    """Interactive 32-channel ADS1299 matrix & impedance/lead-off controller."""

    def __init__(
        self,
        session_mgr: SessionManager,
        current_sample_rate: int = 250,
        is_streaming_cb: Callable[[], bool] | None = None,
        pause_stream_cb: Callable[[], None] | None = None,
        resume_stream_cb: Callable[[], None] | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.resize(1020, 710)
        self._mgr = session_mgr
        self._sample_rate = current_sample_rate
        self._is_streaming_cb = is_streaming_cb
        self._pause_stream_cb = pause_stream_cb
        self._resume_stream_cb = resume_stream_cb
        self.impedances_ohm: dict[int, int | None] = {}
        self.leadoff_mask: int = 0

        self._build_ui()
        self.retranslate_ui()
        self._populate_table()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)

        self.note_lbl = QtWidgets.QLabel()
        self.note_lbl.setStyleSheet("color: #FBBF24;")
        self.note_lbl.setWordWrap(True)
        root.addWidget(self.note_lbl)

        self.chk_auto_pause = QtWidgets.QCheckBox()
        self.chk_auto_pause.setChecked(True)
        self.chk_auto_pause.setVisible(self._pause_stream_cb is not None)
        root.addWidget(self.chk_auto_pause)

        # Global Settings Bar
        self.global_box = QtWidgets.QGroupBox()
        g_layout = QtWidgets.QHBoxLayout(self.global_box)

        self.lbl_sr = QtWidgets.QLabel()
        g_layout.addWidget(self.lbl_sr)
        self.rate_combo = QtWidgets.QComboBox()
        for sr in SUPPORTED_SAMPLE_RATES:
            self.rate_combo.addItem(f"{sr} SPS", sr)
        idx = self.rate_combo.findData(self._sample_rate)
        if idx >= 0:
            self.rate_combo.setCurrentIndex(idx)
        g_layout.addWidget(self.rate_combo)
        self.btn_rate = QtWidgets.QPushButton()
        self.btn_rate.clicked.connect(self._on_apply_rate)
        g_layout.addWidget(self.btn_rate)

        self.chk_bias = QtWidgets.QCheckBox()
        self.chk_bias.setChecked(True)
        self.chk_bias_ref = QtWidgets.QCheckBox()
        self.chk_bias_ref.setChecked(True)
        self.btn_bias = QtWidgets.QPushButton()
        self.btn_bias.clicked.connect(self._on_apply_bias)
        g_layout.addWidget(self.chk_bias)
        g_layout.addWidget(self.chk_bias_ref)
        g_layout.addWidget(self.btn_bias)

        self.chk_srb1 = QtWidgets.QCheckBox()
        self.chk_srb1.setChecked(True)
        self.btn_srb1 = QtWidgets.QPushButton()
        self.btn_srb1.clicked.connect(self._on_apply_srb1)
        g_layout.addWidget(self.chk_srb1)
        g_layout.addWidget(self.btn_srb1)

        self.chk_testsig = QtWidgets.QCheckBox()
        self.btn_testsig = QtWidgets.QPushButton()
        self.btn_testsig.clicked.connect(self._on_apply_test_signal)
        g_layout.addWidget(self.chk_testsig)
        g_layout.addWidget(self.btn_testsig)
        root.addWidget(self.global_box)

        # 32-Channel Table
        self.table = QtWidgets.QTableWidget(CHANNEL_COUNT, 9)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 70)
        self.table.setColumnWidth(2, 65)
        self.table.setColumnWidth(3, 65)
        self.table.setColumnWidth(4, 165)
        self.table.setColumnWidth(5, 55)
        self.table.setColumnWidth(6, 65)
        self.table.setColumnWidth(7, 65)
        root.addWidget(self.table, 1)

        # Bulk Channel Action Bar
        self.bulk_box = QtWidgets.QGroupBox()
        b_outer = QtWidgets.QVBoxLayout(self.bulk_box)

        sel_row = QtWidgets.QHBoxLayout()
        self.btn_sel_all = QtWidgets.QPushButton()
        self.btn_sel_all.clicked.connect(lambda: self._select_range(0, 32, True))
        self.btn_sel_none = QtWidgets.QPushButton()
        self.btn_sel_none.clicked.connect(lambda: self._select_range(0, 32, False))
        sel_row.addWidget(self.btn_sel_all)
        sel_row.addWidget(self.btn_sel_none)
        for chip_idx in range(4):
            s = chip_idx * 8
            btn_chip = QtWidgets.QPushButton(f"ADS{chip_idx} (CH{s+1}-{s+8})")
            btn_chip.clicked.connect(lambda _=False, a=s, b=s + 8: self._select_only_range(a, b))
            sel_row.addWidget(btn_chip)
        sel_row.addStretch(1)
        b_outer.addLayout(sel_row)

        b_layout = QtWidgets.QHBoxLayout()
        self.lbl_gain = QtWidgets.QLabel()
        b_layout.addWidget(self.lbl_gain)
        self.gain_combo = QtWidgets.QComboBox()
        for code, val in GAIN_CODE_MAP.items():
            self.gain_combo.addItem(f"x{val}", code)
        self.gain_combo.setCurrentIndex(6)
        b_layout.addWidget(self.gain_combo)
        self.btn_gain = QtWidgets.QPushButton()
        self.btn_gain.clicked.connect(self._on_apply_gain)
        b_layout.addWidget(self.btn_gain)

        self.lbl_mode = QtWidgets.QLabel()
        b_layout.addWidget(self.lbl_mode)
        self.mode_combo = QtWidgets.QComboBox()
        for m_id in CHANNEL_MODE_NAMES:
            self.mode_combo.addItem("", m_id)
        b_layout.addWidget(self.mode_combo)
        self.btn_mode = QtWidgets.QPushButton()
        self.btn_mode.clicked.connect(self._on_apply_mode)
        b_layout.addWidget(self.btn_mode)

        self.chk_set_srb2 = QtWidgets.QCheckBox("SRB2")
        self.chk_set_bp = QtWidgets.QCheckBox("BIAS_P")
        self.chk_set_bn = QtWidgets.QCheckBox("BIAS_N")
        self.btn_flags = QtWidgets.QPushButton()
        self.btn_flags.clicked.connect(self._on_apply_flags)
        b_layout.addWidget(self.chk_set_srb2)
        b_layout.addWidget(self.chk_set_bp)
        b_layout.addWidget(self.chk_set_bn)
        b_layout.addWidget(self.btn_flags)
        b_outer.addLayout(b_layout)
        root.addWidget(self.bulk_box)

        # Lead-off & Impedance Bar
        self.imp_box = QtWidgets.QGroupBox()
        i_layout = QtWidgets.QHBoxLayout(self.imp_box)

        self.lbl_curr = QtWidgets.QLabel()
        i_layout.addWidget(self.lbl_curr)
        self.curr_combo = QtWidgets.QComboBox()
        for c_id, c_name in LEADOFF_CURRENT_NAMES.items():
            self.curr_combo.addItem(c_name, c_id)
        i_layout.addWidget(self.curr_combo)

        self.btn_imp = QtWidgets.QPushButton()
        self.btn_imp.setProperty("accent", "primary")
        self.btn_imp.clicked.connect(self._on_measure_impedance)
        i_layout.addWidget(self.btn_imp)

        self.btn_loff_start = QtWidgets.QPushButton()
        self.btn_loff_start.clicked.connect(self._on_leadoff_start)
        self.btn_loff_read = QtWidgets.QPushButton()
        self.btn_loff_read.clicked.connect(self._on_leadoff_read)
        self.btn_loff_stop = QtWidgets.QPushButton()
        self.btn_loff_stop.clicked.connect(self._on_leadoff_stop)
        i_layout.addWidget(self.btn_loff_start)
        i_layout.addWidget(self.btn_loff_read)
        i_layout.addWidget(self.btn_loff_stop)

        self.btn_refresh = QtWidgets.QPushButton()
        self.btn_refresh.clicked.connect(self._on_refresh)
        i_layout.addWidget(self.btn_refresh)
        root.addWidget(self.imp_box)

        self.status_label = QtWidgets.QLabel()
        root.addWidget(self.status_label)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("chdlg.title"))
        self.note_lbl.setText(tr("chdlg.note"))
        self.chk_auto_pause.setText(tr("chdlg.auto_pause"))
        self.global_box.setTitle(tr("chdlg.global_group"))
        self.lbl_sr.setText(tr("chdlg.sample_rate"))
        self.btn_rate.setText(tr("chdlg.apply_rate"))
        self.chk_bias.setText(tr("chdlg.bias_amp"))
        self.chk_bias_ref.setText(tr("chdlg.bias_ref"))
        self.btn_bias.setText(tr("chdlg.set_bias"))
        self.chk_srb1.setText(tr("chdlg.srb1"))
        self.btn_srb1.setText(tr("chdlg.set_srb1"))
        self.chk_testsig.setText(tr("chdlg.test_sig"))
        self.btn_testsig.setText(tr("chdlg.apply_test_sig"))

        self.table.setHorizontalHeaderLabels([
            tr("chdlg.col_sel"),
            tr("chdlg.col_ch"),
            tr("chdlg.col_chip"),
            tr("chdlg.col_gain"),
            tr("chdlg.col_mode"),
            "SRB2",
            "BIAS_P",
            "BIAS_N",
            tr("chdlg.col_imp"),
        ])

        self.bulk_box.setTitle(tr("chdlg.bulk_group"))
        self.btn_sel_all.setText(tr("chdlg.sel_all"))
        self.btn_sel_none.setText(tr("chdlg.sel_none"))
        self.lbl_gain.setText(tr("chdlg.gain"))
        self.btn_gain.setText(tr("chdlg.set_gain"))
        self.lbl_mode.setText(tr("chdlg.mode"))
        self.btn_mode.setText(tr("chdlg.set_mode"))
        self.btn_flags.setText(tr("chdlg.overwrite_flags"))

        for idx in range(self.mode_combo.count()):
            m_id = int(self.mode_combo.itemData(idx))
            self.mode_combo.setItemText(idx, f"{m_id}: {tr(f'mode.{m_id}')}")

        self.imp_box.setTitle(tr("chdlg.imp_group"))
        self.lbl_curr.setText(tr("chdlg.current"))
        self.btn_imp.setText(tr("chdlg.measure_imp"))
        self.btn_loff_start.setText(tr("chdlg.loff_start"))
        self.btn_loff_read.setText(tr("chdlg.loff_read"))
        self.btn_loff_stop.setText(tr("chdlg.loff_stop"))
        self.btn_refresh.setText(tr("chdlg.refresh"))
        if not self.status_label.text():
            self.status_label.setText(tr("chdlg.ready"))

    def _populate_table(self) -> None:
        # Preserve existing check states when refreshing table values
        prev_checked = set()
        if self.table.item(0, 0) is not None:
            for i in range(CHANNEL_COUNT):
                it = self.table.item(i, 0)
                if it is not None and it.checkState() == Qt.CheckState.Checked:
                    prev_checked.add(i)
        else:
            prev_checked.add(0)

        cfgs = self._mgr.channel_configs
        for i in range(CHANNEL_COUNT):
            cfg = cfgs[i]
            sel_item = QtWidgets.QTableWidgetItem()
            sel_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            sel_item.setCheckState(Qt.CheckState.Checked if i in prev_checked else Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, sel_item)

            self.table.setItem(i, 1, QtWidgets.QTableWidgetItem(f"CH{i + 1:02d}"))
            self.table.setItem(i, 2, QtWidgets.QTableWidgetItem(f"ADS{i // 8}"))
            self.table.setItem(i, 3, QtWidgets.QTableWidgetItem(f"x{cfg.gain}"))
            self.table.setItem(i, 4, QtWidgets.QTableWidgetItem(tr(f"mode.{cfg.mode}")))
            self.table.setItem(i, 5, QtWidgets.QTableWidgetItem(tr("chdlg.on") if cfg.srb2 else "-"))
            self.table.setItem(i, 6, QtWidgets.QTableWidgetItem(tr("chdlg.on") if cfg.bias_p else "-"))
            self.table.setItem(i, 7, QtWidgets.QTableWidgetItem(tr("chdlg.on") if cfg.bias_n else "-"))

            imp_txt = "--"
            if self.leadoff_mask & (1 << i):
                imp_txt = tr("chdlg.loff")
            elif i in self.impedances_ohm:
                ohm = self.impedances_ohm[i]
                imp_txt = tr("chdlg.ol") if ohm is None else f"{ohm / 1000.0:.2f} kOhm"
            self.table.setItem(i, 8, QtWidgets.QTableWidgetItem(imp_txt))

    def _select_range(self, start: int, end: int, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(start, end):
            item = self.table.item(i, 0)
            if item is not None:
                item.setCheckState(state)

    def _select_only_range(self, start: int, end: int) -> None:
        for i in range(CHANNEL_COUNT):
            item = self.table.item(i, 0)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked if start <= i < end else Qt.CheckState.Unchecked
                )

    def _selected_mask(self) -> int:
        mask = 0
        for i in range(CHANNEL_COUNT):
            item = self.table.item(i, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                mask |= 1 << i
        return mask

    def _run_cmd(self, label: str, fn, requires_idle: bool = True) -> None:
        was_streaming = bool(
            requires_idle
            and self.chk_auto_pause.isChecked()
            and self._is_streaming_cb is not None
            and self._is_streaming_cb()
            and self._pause_stream_cb is not None
        )
        try:
            if was_streaming and self._pause_stream_cb is not None:
                self._pause_stream_cb()
            fn()
            self.status_label.setText(tr("chdlg.ok_prefix", label=label))
            self._populate_table()
        except (CommandError, ValueError, ConnectionError) as exc:
            self.status_label.setText(tr("chdlg.err_prefix", label=label, exc=exc))
        finally:
            if was_streaming and self._resume_stream_cb is not None:
                try:
                    self._resume_stream_cb()
                except Exception as exc:
                    self.status_label.setText(tr("chdlg.err_prefix", label="RESUME", exc=exc))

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
            self.status_label.setText(tr("chdlg.err_select_one"))
            return
        code = int(self.gain_combo.currentData())
        self._run_cmd("SET_GAIN", lambda: self._mgr.set_gain(mask, code))

    def _on_apply_mode(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText(tr("chdlg.err_select_one"))
            return
        mode = int(self.mode_combo.currentData())
        self._run_cmd("SET_CHANNEL_MODE", lambda: self._mgr.set_channel_mode(mask, mode))

    def _on_apply_flags(self) -> None:
        mask = self._selected_mask()
        if mask == 0:
            self.status_label.setText(tr("chdlg.err_select_one"))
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
            self.status_label.setText(tr("chdlg.err_select_imp"))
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
            self.status_label.setText(tr("chdlg.err_select_loff"))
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
        self._run_cmd("GET_CHANNEL_CFG", self._mgr.refresh_channel_configs, requires_idle=False)
