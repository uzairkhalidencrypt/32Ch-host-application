"""
High-FPS 32-Channel Clinical EEG Oscilloscope Widget.

Supports two visual styles:
  - "paper" (Default): Classic clinical EEG paper aesthetic — warm cream-white canvas,
    1.0s major vertical gridlines, 200ms dashed minor subdivisions, soft horizontal
    baselines, antialiased charcoal-ink traces, and natural clinical amplitude excursion.
  - "dark": High-contrast dark instrumentation oscilloscope with ADS chip color-coding.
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
        self._window_sec: float = 10.0
        self._scale_uv: float = 50.0  # +/- uV reference per lane half-height
        self._visible_channels: list[int] = list(range(CHANNEL_COUNT))
        self._selected_channel: int = 0
        self._gains: list[int] = [24] * CHANNEL_COUNT
        self._impedances_ohm: dict[int, int | None] = {}
        self._leadoff_mask: int = 0
        self._theme: str = "paper"

        self._dark_pens = [
            QtGui.QPen(QtGui.QColor(CHIP_TRACE_COLORS[i // 8]), 1.2) for i in range(CHANNEL_COUNT)
        ]
        self._dark_selected_pen = QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.6)
        self._paper_pen = QtGui.QPen(QtGui.QColor("#1A1F28"), 1.05)
        self._paper_selected_pen = QtGui.QPen(QtGui.QColor("#0369A1"), 1.5)

        self._gap_pen = QtGui.QPen(QtGui.QColor("#DC2626"), 1.4, Qt.PenStyle.DashLine)
        self._label_font = QtGui.QFont("JetBrains Mono", 8)

    def set_theme(self, theme_name: str) -> None:
        self._theme = "paper" if theme_name == "paper" else "dark"
        self.update()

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
        h = max(1, self.height() - 22)
        lane_h = h / n_vis
        row = int(event.position().y() / lane_h)
        if 0 <= row < n_vis:
            ch = self._visible_channels[row]
            self._selected_channel = ch
            self.channelSelected.emit(ch)
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        is_paper = self._theme == "paper"
        painter = QtGui.QPainter(self)
        # Smooth organic clinical waveforms with antialiasing enabled
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()

        if is_paper:
            bg_color = QtGui.QColor("#FCFBF8")
            gutter_bg = QtGui.QColor("#F4F6FA")
            gutter_border = QtGui.QColor("#CBD5E1")
            major_grid_pen = QtGui.QPen(QtGui.QColor("#BFC5DC"), 1.0, Qt.PenStyle.SolidLine)
            minor_grid_pen = QtGui.QPen(QtGui.QColor("#DCDFE9"), 0.85, Qt.PenStyle.DashLine)
            baseline_pen = QtGui.QPen(QtGui.QColor("#E3E6F0"), 0.8, Qt.PenStyle.SolidLine)
            sel_fill = QtGui.QColor(2, 132, 199, 18)
            footer_bg = QtGui.QColor("#F1F5F9")
            footer_text = QtGui.QColor("#334155")
            label_default = QtGui.QColor("#1E293B")
            label_sel = QtGui.QColor("#0369A1")
            alert_color = QtGui.QColor("#DC2626")
        else:
            bg_color = QtGui.QColor("#090D13")
            gutter_bg = QtGui.QColor("#0D131C")
            gutter_border = QtGui.QColor("#1E293B")
            major_grid_pen = QtGui.QPen(QtGui.QColor("#223044"), 1.0, Qt.PenStyle.SolidLine)
            minor_grid_pen = QtGui.QPen(QtGui.QColor("#151F2E"), 0.85, Qt.PenStyle.DashLine)
            baseline_pen = QtGui.QPen(QtGui.QColor("#172130"), 0.8, Qt.PenStyle.SolidLine)
            sel_fill = QtGui.QColor(56, 189, 248, 22)
            footer_bg = QtGui.QColor("#0D131C")
            footer_text = QtGui.QColor("#94A3B8")
            label_default = QtGui.QColor("#CBD5E1")
            label_sel = QtGui.QColor("#FFFFFF")
            alert_color = QtGui.QColor("#F87171")

        painter.fillRect(rect, bg_color)

        left_margin = 118
        right_margin = 8
        bottom_margin = 22
        plot_w = max(10, rect.width() - left_margin - right_margin)
        plot_h = max(10, rect.height() - bottom_margin)

        # Left channel gutter
        painter.fillRect(QtCore.QRectF(0, 0, left_margin, plot_h), gutter_bg)
        painter.setPen(QtGui.QPen(gutter_border, 1))
        painter.drawLine(left_margin, 0, left_margin, plot_h)

        n_vis = len(self._visible_channels)
        if n_vis == 0:
            return
        lane_h = plot_h / n_vis

        # Draw clinical EEG vertical timing grid:
        # Major line every 1.0s + 4 dashed minor subdivisions (200 ms each) per second
        total_subdivs = max(1, int(round(self._window_sec * 5)))
        for sub in range(total_subdivs + 1):
            t_sec = sub * 0.2
            if t_sec > self._window_sec + 1e-6:
                break
            x = left_margin + (t_sec / self._window_sec) * plot_w
            is_major = (sub % 5) == 0
            painter.setPen(major_grid_pen if is_major else minor_grid_pen)
            painter.drawLine(QtCore.QPointF(x, 0.0), QtCore.QPointF(x, float(plot_h)))

        # Prepare visible data window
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

        # First pass: draw baselines & channel labels
        for row, ch in enumerate(self._visible_channels):
            cy = (row + 0.5) * lane_h
            is_sel = ch == self._selected_channel
            if is_sel:
                painter.fillRect(
                    QtCore.QRectF(0, row * lane_h, rect.width(), lane_h),
                    sel_fill,
                )

            painter.setPen(baseline_pen)
            painter.drawLine(QtCore.QPointF(float(left_margin), cy), QtCore.QPointF(float(left_margin + plot_w), cy))

            base_color = label_default if is_paper else QtGui.QColor(CHIP_TRACE_COLORS[ch // 8])
            if self._leadoff_mask & (1 << ch):
                badge = "LOFF"
                painter.setPen(alert_color)
            elif ch in self._impedances_ohm:
                imp = self._impedances_ohm[ch]
                badge = "OL" if imp is None else f"{imp / 1000:.1f}k"
                painter.setPen(alert_color if imp is None else base_color)
            else:
                badge = f"x{self._gains[ch]}"
                painter.setPen(label_sel if is_sel else base_color)

            rms_txt = ""
            if view_data is not None and n_pts > 4:
                rms = float(np.sqrt(np.mean(np.square(view_data[:, ch]))))
                rms_txt = f" {rms:4.1f}uV"

            label = f"CH{ch + 1:02d} [{badge}]{rms_txt}"
            painter.drawText(
                QtCore.QRectF(6, row * lane_h, left_margin - 10, lane_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )

        # Second pass: draw waveforms clipped cleanly to the plot canvas
        # Allow natural clinical inter-lane overlap (1.5x lane_h) like standard EEG paper
        if view_data is not None and n_pts >= 2:
            painter.save()
            painter.setClipRect(QtCore.QRectF(left_margin, 0.0, plot_w, plot_h))

            x_offset = left_margin + plot_w * max(0.0, 1.0 - n_pts / max(1, max_samples))
            trace_w = max(1.0, plot_w - (x_offset - left_margin))
            bins = max(2, int(trace_w))

            for row, ch in enumerate(self._visible_channels):
                cy = (row + 0.5) * lane_h
                is_sel = ch == self._selected_channel
                trace = view_data[:, ch]
                scale_px = (lane_h * 0.55) / self._scale_uv
                max_excursion = lane_h * 1.6

                poly = QtGui.QPolygonF()
                if n_pts <= bins * 4:
                    # Direct organic sample path (crisp clinical waves without jagged decimation)
                    xs = x_offset + (np.arange(n_pts, dtype=np.float64) / max(1, n_pts - 1)) * trace_w
                    ys = cy - np.clip(trace * scale_px, -max_excursion, max_excursion)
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
                        y_hi = cy - max(-max_excursion, min(max_excursion, v_max * scale_px))
                        y_lo = cy - max(-max_excursion, min(max_excursion, v_min * scale_px))
                        poly.append(QtCore.QPointF(px, y_hi))
                        if abs(y_lo - y_hi) > 0.4:
                            poly.append(QtCore.QPointF(px, y_lo))

                if is_paper:
                    painter.setPen(self._paper_selected_pen if is_sel else self._paper_pen)
                else:
                    painter.setPen(self._dark_selected_pen if is_sel else self._dark_pens[ch])
                painter.drawPolyline(poly)

            painter.restore()

        # Draw discontinuity gap vertical markers across all lanes
        if view_gaps is not None and n_pts >= 2 and np.any(view_gaps):
            painter.setPen(self._gap_pen)
            x_offset = left_margin + plot_w * max(0.0, 1.0 - n_pts / max(1, max_samples))
            trace_w = max(1.0, plot_w - (x_offset - left_margin))
            for g_idx in np.flatnonzero(view_gaps):
                gx = int(x_offset + (int(g_idx) / max(1, n_pts - 1)) * trace_w)
                painter.drawLine(gx, 0, gx, plot_h)

        # Bottom footer bar
        painter.fillRect(QtCore.QRectF(0, plot_h, rect.width(), bottom_margin), footer_bg)
        painter.setPen(QtGui.QPen(gutter_border, 1))
        painter.drawLine(0, plot_h, rect.width(), plot_h)
        painter.setPen(footer_text)
        footer = tr(
            "wave.footer",
            win=self._window_sec,
            scale=self._scale_uv,
            rate=self._sample_rate,
            ch=self._selected_channel + 1,
        )
        painter.drawText(
            QtCore.QRectF(left_margin, plot_h + 1, plot_w, bottom_margin - 2),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            footer,
        )
