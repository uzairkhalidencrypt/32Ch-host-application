"""
High-FPS 32-Channel EEG Oscilloscope Widget.

Uses min-max envelope decimation per horizontal pixel column so 32 channels x 1000 Hz
x 10 seconds renders smoothly at 30+ FPS with crisp QPainter paths and explicit
gap discontinuity markers.
"""

import numpy as np

from ..protocol.constants import CHANNEL_COUNT
from .i18n import tr
from .qt_compat import Qt, QtCore, QtGui, QtWidgets, Signal
from .theme import CHIP_TRACE_COLORS


class WaveformWidget(QtWidgets.QWidget):
    """Real-time multi-channel stacked EEG time-series canvas."""

    channelSelected = Signal(int)  # 0-based channel index

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(640, 420)
        self.setMouseTracking(True)

        self._data_uv: np.ndarray = np.zeros((0, CHANNEL_COUNT), dtype=np.float64)
        self._gaps: np.ndarray = np.zeros(0, dtype=np.uint8)
        self._sample_rate: int = 250
        self._window_sec: float = 5.0
        self._scale_uv: float = 100.0  # +/- uV per channel lane half-height
        self._visible_channels: list[int] = list(range(CHANNEL_COUNT))
        self._selected_channel: int = 0
        self._gains: list[int] = [24] * CHANNEL_COUNT
        self._impedances_ohm: dict[int, int | None] = {}
        self._leadoff_mask: int = 0

        self._pens = [QtGui.QPen(QtGui.QColor(CHIP_TRACE_COLORS[i // 8]), 1.2) for i in range(CHANNEL_COUNT)]
        self._selected_pen = QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.6)
        self._grid_pen = QtGui.QPen(QtGui.QColor("#1A2433"), 1, Qt.PenStyle.DotLine)
        self._gap_pen = QtGui.QPen(QtGui.QColor("#EF4444"), 1.4, Qt.PenStyle.DashLine)
        self._label_font = QtGui.QFont("JetBrains Mono", 9)

    def set_display_params(
        self,
        window_sec: float | None = None,
        scale_uv: float | None = None,
        visible_channels: list[int] | None = None,
    ) -> None:
        if window_sec is not None:
            self._window_sec = max(1.0, float(window_sec))
        if scale_uv is not None:
            self._scale_uv = max(5.0, float(scale_uv))
        if visible_channels is not None and len(visible_channels) > 0:
            self._visible_channels = list(visible_channels)
        self.update()

    def set_metadata(
        self,
        gains: list[int] | None = None,
        impedances: dict[int, int | None] | None = None,
        leadoff_mask: int | None = None,
    ) -> None:
        if gains is not None:
            self._gains = list(gains)
        if impedances is not None:
            self._impedances_ohm = dict(impedances)
        if leadoff_mask is not None:
            self._leadoff_mask = leadoff_mask
        self.update()

    def set_selected_channel(self, ch_idx: int) -> None:
        if 0 <= ch_idx < CHANNEL_COUNT:
            self._selected_channel = ch_idx
            self.update()

    def update_samples(
        self,
        data_uv: np.ndarray,
        gap_markers: np.ndarray,
        sample_rate: int,
    ) -> None:
        self._data_uv = data_uv
        self._gaps = gap_markers
        self._sample_rate = max(1, int(sample_rate))
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        n_vis = len(self._visible_channels)
        if n_vis == 0:
            return
        h = max(1, self.height() - 24)
        lane_h = h / n_vis
        row = int(event.position().y() / lane_h)
        if 0 <= row < n_vis:
            ch = self._visible_channels[row]
            self._selected_channel = ch
            self.channelSelected.emit(ch)
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        rect = self.rect()
        painter.fillRect(rect, QtGui.QColor("#090D13"))

        left_margin = 128
        right_margin = 12
        bottom_margin = 22
        plot_w = max(10, rect.width() - left_margin - right_margin)
        plot_h = max(10, rect.height() - bottom_margin)

        n_vis = len(self._visible_channels)
        if n_vis == 0:
            return
        lane_h = plot_h / n_vis

        # Draw vertical time grid (1 second intervals)
        painter.setPen(self._grid_pen)
        n_secs = max(1, int(self._window_sec))
        for sec in range(n_secs + 1):
            x = int(left_margin + (sec / self._window_sec) * plot_w)
            painter.drawLine(x, 0, x, plot_h)

        # Draw channel lanes, labels, baselines, and RMS stats
        has_data = self._data_uv.shape[0] > 1
        max_samples = int(self._window_sec * self._sample_rate)
        if has_data:
            view_data = self._data_uv[-max_samples:]
            view_gaps = self._gaps[-max_samples:] if len(self._gaps) >= len(view_data) else None
            n_pts = view_data.shape[0]
        else:
            view_data = None
            view_gaps = None
            n_pts = 0

        painter.setFont(self._label_font)
        for row, ch in enumerate(self._visible_channels):
            cy = (row + 0.5) * lane_h
            is_sel = ch == self._selected_channel
            if is_sel:
                painter.fillRect(
                    QtCore.QRectF(0, row * lane_h, rect.width(), lane_h),
                    QtGui.QColor(56, 189, 248, 22),
                )

            # Baseline
            painter.setPen(self._grid_pen)
            painter.drawLine(left_margin, int(cy), left_margin + plot_w, int(cy))

            # Channel label + gain + impedance/leadoff badge
            base_color = QtGui.QColor(CHIP_TRACE_COLORS[ch // 8])
            if self._leadoff_mask & (1 << ch):
                badge = "LOFF"
                painter.setPen(QtGui.QColor("#F87171"))
            elif ch in self._impedances_ohm:
                imp = self._impedances_ohm[ch]
                badge = "OL" if imp is None else f"{imp / 1000:.1f}k"
                painter.setPen(QtGui.QColor("#F87171") if imp is None else base_color)
            else:
                badge = f"x{self._gains[ch]}"
                painter.setPen(QtGui.QColor("#FFFFFF") if is_sel else base_color)

            rms_txt = ""
            if view_data is not None and n_pts > 4:
                rms = float(np.sqrt(np.mean(np.square(view_data[:, ch]))))
                rms_txt = f" {rms:5.1f}uV"

            label = f"CH{ch + 1:02d} [{badge}]{rms_txt}"
            painter.drawText(
                QtCore.QRectF(6, row * lane_h, left_margin - 10, lane_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )

            # Trace rendering with pixel-column min/max envelope decimation
            if view_data is not None and n_pts >= 2:
                trace = view_data[:, ch]
                scale_px = (lane_h * 0.45) / self._scale_uv
                x_offset = left_margin + plot_w * max(0.0, 1.0 - n_pts / max(1, max_samples))
                trace_w = max(1.0, plot_w - (x_offset - left_margin))

                poly = QtGui.QPolygonF()
                bins = max(2, int(trace_w))
                if n_pts <= bins * 2:
                    xs = x_offset + (np.arange(n_pts, dtype=np.float64) / max(1, n_pts - 1)) * trace_w
                    ys = cy - np.clip(trace * scale_px, -lane_h * 0.48, lane_h * 0.48)
                    for px, py in zip(xs, ys):
                        poly.append(QtCore.QPointF(float(px), float(py)))
                else:
                    edges = np.linspace(0, n_pts, bins + 1, dtype=np.int32)
                    for b in range(bins):
                        s_i, e_i = int(edges[b]), int(edges[b + 1])
                        if e_i <= s_i:
                            continue
                        seg = trace[s_i:e_i]
                        v_min = float(np.min(seg))
                        v_max = float(np.max(seg))
                        px = x_offset + (b / max(1, bins - 1)) * trace_w
                        y_hi = cy - max(-lane_h * 0.48, min(lane_h * 0.48, v_max * scale_px))
                        y_lo = cy - max(-lane_h * 0.48, min(lane_h * 0.48, v_min * scale_px))
                        poly.append(QtCore.QPointF(px, y_hi))
                        if abs(y_lo - y_hi) > 0.5:
                            poly.append(QtCore.QPointF(px, y_lo))

                painter.setPen(self._selected_pen if is_sel else self._pens[ch])
                painter.drawPolyline(poly)

        # Draw discontinuity gap vertical markers across all lanes
        if view_gaps is not None and n_pts >= 2 and np.any(view_gaps):
            painter.setPen(self._gap_pen)
            x_offset = left_margin + plot_w * max(0.0, 1.0 - n_pts / max(1, max_samples))
            trace_w = max(1.0, plot_w - (x_offset - left_margin))
            for g_idx in np.flatnonzero(view_gaps):
                gx = int(x_offset + (int(g_idx) / max(1, n_pts - 1)) * trace_w)
                painter.drawLine(gx, 0, gx, plot_h)

        # Bottom time axis & scale footer
        painter.setPen(QtGui.QColor("#94A3B8"))
        footer = tr(
            "wave.footer",
            win=self._window_sec,
            scale=self._scale_uv,
            rate=self._sample_rate,
            ch=self._selected_channel + 1,
        )
        painter.drawText(
            QtCore.QRectF(left_margin, plot_h + 2, plot_w, bottom_margin - 2),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            footer,
        )
