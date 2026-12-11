"""Application entrypoint for the 32-Channel Biomedical EEG Desktop Host."""

import sys

from eeg_host.ui.main_window import MainWindow
from eeg_host.ui.qt_compat import QtWidgets


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("EEG-32CH Desktop Host")
    app.setOrganizationName("Biomedical Acquisition Systems")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
