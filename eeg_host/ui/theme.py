"""Clinical Paper & Dark Lab QSS stylesheets and ADS1299 chip color palette."""

# Distinct high-contrast colors grouped by ADS1299 chip (8 channels per chip)
CHIP_TRACE_COLORS: tuple[str, ...] = (
    "#38BDF8",  # Device 0 (CH1..CH8): Sky Cyan
    "#34D399",  # Device 1 (CH9..CH16): Emerald
    "#FBBF24",  # Device 2 (CH17..CH24): Amber
    "#C084FC",  # Device 3 (CH25..CH32): Violet
)

DARK_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #0B1016;
    color: #E2E8F0;
    font-family: "Inter", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    font-size: 12px;
}
QGroupBox {
    border: 1px solid #1E293B;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
    color: #94A3B8;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QPushButton {
    background-color: #16202C;
    border: 1px solid #2A3A4D;
    border-radius: 4px;
    padding: 5px 11px;
    color: #E2E8F0;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #1F2D3D;
    border-color: #38BDF8;
}
QPushButton:pressed {
    background-color: #0F172A;
}
QPushButton:disabled {
    color: #475569;
    border-color: #1E293B;
    background-color: #0E141B;
}
QPushButton[accent="primary"] {
    background-color: #0284C7;
    border-color: #0EA5E9;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[accent="primary"]:hover {
    background-color: #0369A1;
}
QPushButton[accent="danger"] {
    background-color: #991B1B;
    border-color: #DC2626;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[accent="success"] {
    background-color: #065F46;
    border-color: #10B981;
    color: #FFFFFF;
    font-weight: 600;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #111822;
    border: 1px solid #263547;
    border-radius: 4px;
    padding: 4px 7px;
    color: #F1F5F9;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #38BDF8;
}
QTabWidget::pane {
    border: 1px solid #1E293B;
    border-radius: 4px;
}
QTabBar::tab {
    background-color: #111822;
    border: 1px solid #1E293B;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    color: #94A3B8;
}
QTabBar::tab:selected {
    background-color: #182332;
    color: #38BDF8;
    border-bottom-color: #182332;
    font-weight: 600;
}
QTableWidget {
    background-color: #0E141C;
    gridline-color: #1E293B;
    border: 1px solid #1E293B;
}
QHeaderView::section {
    background-color: #141E2B;
    color: #94A3B8;
    border: 1px solid #1E293B;
    padding: 4px;
    font-weight: 600;
}
QPlainTextEdit {
    background-color: #080C11;
    border: 1px solid #1E293B;
    font-family: "JetBrains Mono", "Consolas", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    color: #CBD5E1;
}
QStatusBar {
    background-color: #0F1722;
    border-top: 1px solid #1E293B;
    color: #94A3B8;
}
"""

PAPER_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #F3F5F8;
    color: #1E293B;
    font-family: "Inter", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    font-size: 12px;
}
QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
    color: #334155;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 5px 11px;
    color: #1E293B;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #F1F5F9;
    border-color: #0284C7;
}
QPushButton:pressed {
    background-color: #E2E8F0;
}
QPushButton:disabled {
    color: #94A3B8;
    border-color: #E2E8F0;
    background-color: #F8FAFC;
}
QPushButton[accent="primary"] {
    background-color: #0284C7;
    border-color: #0369A1;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[accent="primary"]:hover {
    background-color: #0369A1;
}
QPushButton[accent="danger"] {
    background-color: #DC2626;
    border-color: #B91C1C;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[accent="success"] {
    background-color: #059669;
    border-color: #047857;
    color: #FFFFFF;
    font-weight: 600;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 4px 7px;
    color: #0F172A;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #0284C7;
}
QTabWidget::pane {
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    background-color: #FFFFFF;
}
QTabBar::tab {
    background-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    color: #475569;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #0284C7;
    border-bottom-color: #FFFFFF;
    font-weight: 600;
}
QTableWidget {
    background-color: #FFFFFF;
    gridline-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    color: #0F172A;
}
QHeaderView::section {
    background-color: #F1F5F9;
    color: #334155;
    border: 1px solid #CBD5E1;
    padding: 4px;
    font-weight: 600;
}
QPlainTextEdit {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    font-family: "JetBrains Mono", "Consolas", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    color: #1E293B;
}
QStatusBar {
    background-color: #E2E8F0;
    border-top: 1px solid #CBD5E1;
    color: #334155;
}
"""

APP_STYLESHEET = DARK_STYLESHEET


def get_stylesheet(theme_name: str) -> str:
    """Return stylesheet for 'paper' (Clinical EEG Paper) or 'dark' (Dark Lab)."""
    return PAPER_STYLESHEET if theme_name == "paper" else DARK_STYLESHEET
