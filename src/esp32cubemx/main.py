import sys

from PySide6.QtWidgets import QApplication

from .core.contracts import ThemeMode
from .ui.icon_loader import load_app_icon
from .ui.main_window import MainWindow
from .ui.theme import get_stylesheet


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID("EspressifCommunity.ESP32CubeMX")
    except (AttributeError, OSError):
        # Nonstandard Windows shells may not expose the taskbar API.
        pass


def run(argv: list[str] | None = None) -> int:
    _set_windows_app_id()
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName("ESP32CubeMX")
    app.setWindowIcon(load_app_icon())
    app.setStyleSheet(get_stylesheet(ThemeMode.DARK))
    window = MainWindow(start_empty=True)
    window.show()
    return app.exec()
