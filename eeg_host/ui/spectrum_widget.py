"""Real-time Welch PSD & EEG Band Power visualization widget."""

import numpy as np

from ..dsp.spectral import BAND_DEFINITIONS, SpectralResult
from .i18n import tr
from .qt_compat import Qt, QtCore, QtGui, QtWidgets


class SpectrumWidget(QtWidgets.QWidget):
    """Displays PSD curve (0..65 Hz) and Delta/Theta/Alpha/Beta/Gamma band power bars."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(480, 340)
        self._channel_idx: int = 0
        self._result: SpectralResult | None = None
        self._theme: str = "paper"
        self._band_colors = {
            "Delta": "#6366F1",
            "Theta": "#0284C7",
            "Alpha": "#059669",
            "Beta": "#D97706",
            "Gamma": "#DB2777",
        }

    def set_theme(self, theme_name: str) -> None:
        self._theme = "paper" if theme_name == "paper" else "dark"
        self.update()

    def update_spectrum(self, channel_idx: int, result: SpectralResult) -> None:
        self._channel_idx = channel_idx
        self._result = result
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        is_paper = self._theme == "paper"
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()

        bg = QtGui.QColor("#FCFBF8") if is_paper else QtGui.QColor("#090D13")
        fg = QtGui.QColor("#1E293B") if is_paper else QtGui.QColor("#E2E8F0")
        muted = QtGui.QColor("#64748B") if is_paper else QtGui.QColor("#94A3B8")
        border = QtGui.QColor("#CBD5E1") if is_paper else QtGui.QColor("#1E293B")
        grid = QtGui.QColor("#E2E8F0") if is_paper else QtGui.QColor("#1A2433")
        curve_color = QtGui.QColor("#0284C7") if is_paper else QtGui.QColor("#38BDF8")

        painter.fillRect(rect, bg)
        painter.setPen(fg)
        title_font = QtGui.QFont("Microsoft YaHei UI", 10, QtGui.QFont.Weight.Bold)
        painter.setFont(title_font)

        res = self._result
        if res is None or len(res.freqs_hz) < 2:
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignCenter,
                tr("spec.accumulating", ch=self._channel_idx + 1),
            )
            return

        gap_note = tr("spec.gap_tag") if res.gap_truncated else ""
        painter.drawText(
            QtCore.QRectF(16, 8, rect.width() - 32, 24),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("spec.title", ch=self._channel_idx + 1, n=res.samples_used, gap=gap_note),
        )

        # Top 62%: Log PSD curve
        pad_l, pad_r, pad_t = 58, 24, 40
        psd_h = int((rect.height() - 100) * 0.65)
        psd_w = max(40, rect.width() - pad_l - pad_r)
        psd_rect = QtCore.QRectF(pad_l, pad_t, psd_w, max(60, psd_h))

        painter.setPen(QtGui.QPen(border, 1))
        painter.drawRect(psd_rect)

        freqs = np.asarray(res.freqs_hz, dtype=np.float64)
        psd_db = 10.0 * np.log10(np.maximum(np.asarray(res.psd_uv2_hz, dtype=np.float64), 1e-6))
        f_max = max(10.0, float(freqs[-1]))
        y_min, y_max = -30.0, 50.0

        small_font = QtGui.QFont("JetBrains Mono", 8)
        painter.setFont(small_font)
        for f_tick in (0, 10, 20, 30, 40, 50, 60):
            if f_tick > f_max:
                continue
            gx = pad_l + (f_tick / f_max) * psd_w
            painter.setPen(QtGui.QPen(grid, 1, Qt.PenStyle.DotLine))
            painter.drawLine(int(gx), int(psd_rect.top()), int(gx), int(psd_rect.bottom()))
            painter.setPen(muted)
            painter.drawText(int(gx) - 10, int(psd_rect.bottom()) + 14, f"{f_tick}Hz")

        for db_tick in (-20, 0, 20, 40):
            gy = psd_rect.bottom() - ((db_tick - y_min) / (y_max - y_min)) * psd_rect.height()
            painter.setPen(QtGui.QPen(grid, 1, Qt.PenStyle.DotLine))
            painter.drawLine(int(psd_rect.left()), int(gy), int(psd_rect.right()), int(gy))
            painter.setPen(muted)
            painter.drawText(8, int(gy) + 4, f"{db_tick:+d}dB")

        poly = QtGui.QPolygonF()
        for f_val, db_val in zip(freqs, psd_db):
            px = pad_l + (float(f_val) / f_max) * psd_w
            clamped = max(y_min, min(y_max, float(db_val)))
            py = psd_rect.bottom() - ((clamped - y_min) / (y_max - y_min)) * psd_rect.height()
            poly.append(QtCore.QPointF(px, py))

        painter.setPen(QtGui.QPen(curve_color, 2.0))
        painter.drawPolyline(poly)

        # Bottom section: EEG Band Power bars
        bar_top = psd_rect.bottom() + 34
        bar_area_h = max(40.0, rect.height() - bar_top - 26)
        n_bands = len(BAND_DEFINITIONS)
        slot_w = psd_w / n_bands
        for idx, (b_name, f_lo, f_hi) in enumerate(BAND_DEFINITIONS):
            pct = res.band_relative_pct.get(b_name, 0.0)
            pwr = res.band_powers_uv2.get(b_name, 0.0)
            bx = pad_l + idx * slot_w + 10
            bw = max(16.0, slot_w - 20)
            bh = (min(100.0, max(0.0, pct)) / 100.0) * (bar_area_h - 22)
            by = bar_top + (bar_area_h - 22) - bh

            painter.fillRect(
                QtCore.QRectF(bx, by, bw, bh),
                QtGui.QColor(self._band_colors.get(b_name, "#0284C7")),
            )
            painter.setPen(fg)
            painter.drawText(
                QtCore.QRectF(bx - 4, bar_top + bar_area_h - 18, bw + 8, 18),
                Qt.AlignmentFlag.AlignCenter,
                f"{tr(f'band.{b_name}')} ({pct:.0f}%)",
            )
            painter.setPen(muted)
            painter.drawText(
                QtCore.QRectF(bx - 4, max(bar_top - 14, by - 16), bw + 8, 16),
                Qt.AlignmentFlag.AlignCenter,
                f"{pwr:.1f}uV²",
            )
