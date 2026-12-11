"""UI package for the 32-channel EEG Desktop Host Application."""

from .i18n import LanguageManager, SUPPORTED_LANGUAGES, i18n, tr

__all__ = ["LanguageManager", "SUPPORTED_LANGUAGES", "i18n", "tr", "MainWindow"]


def __getattr__(name: str):
    if name == "MainWindow":
        from .main_window import MainWindow

        return MainWindow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
