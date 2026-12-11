"""PyQt6 / PySide6 compatibility shim."""

QT_API: str | None = None

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import Qt, pyqtSignal as Signal, pyqtSlot as Slot

    QT_API = "PyQt6"
except ImportError:
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
        from PySide6.QtCore import Qt, Signal, Slot

        QT_API = "PySide6"
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "PyQt6 or PySide6 is required to launch the desktop GUI. "
            "Install dependencies with: pip install -r requirements.txt"
        ) from exc

__all__ = ["QT_API", "QtCore", "QtGui", "QtWidgets", "Qt", "Signal", "Slot"]
