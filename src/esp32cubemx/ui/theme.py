"""Shared canvas and widget colors."""
from dataclasses import dataclass

from esp32cubemx.core.contracts import ThemeMode


@dataclass(frozen=True)
class ThemePalette:
    mode: ThemeMode
    bg_window: str
    bg_panel: str
    bg_canvas: str
    border: str
    text_primary: str
    text_muted: str
    accent: str
    chip_body: str
    chip_shield: str
    antenna_pcb: str
    antenna_trace: str
    pin_unassigned: str
    pin_power: str
    pin_reserved: str
    pin_gpio: str
    pin_iomux: str
    pin_matrix: str
    pin_analog: str
    pin_warning: str
    pin_error: str
    pin_highlight: str
    # Defaults keep third-party/Phase 1 positional palette construction valid.
    primary_action: str = "#0968a4"
    primary_hover: str = "#1475ad"
    primary_pressed: str = "#07527e"
    partition_boot: str = "#536073"
    partition_app: str = "#467dc4"
    partition_app_alt: str = "#248278"
    partition_nvs: str = "#8766b6"
    partition_ota: str = "#287e92"
    partition_fs: str = "#aa6129"
    partition_data: str = "#64768d"
    partition_free: str = "#273446"
    partition_error: str = "#a02b46"
    preview_fill: str = "#ffca6a"
    preview_ink: str = "#38230a"


_DARK = ThemePalette(ThemeMode.DARK, "#111824", "#192537", "#0b1320", "#42546b",
    "#f2f6fc", "#acbbcd", "#4aaef5", "#263342", "#76849a", "#174b45", "#edcc79",
    "#8492a4", "#ebcb7a", "#5e6876", "#74d8ad", "#47e396", "#6db5ff",
    "#cc9ff5", "#ffc257", "#ff7988", "#fff08f")
_LIGHT = ThemePalette(ThemeMode.LIGHT, "#edf2f8", "#ffffff", "#f8fbff", "#aab9ca",
    "#182637", "#42546b", "#126db1", "#303c4b", "#bac7d7", "#23594f", "#ffdd86",
    "#8998a8", "#c49624", "#778391", "#69c49e", "#39be83", "#6faee4",
    "#b28fe0", "#ab6816", "#bd2444", "#b56b00",
    primary_action="#0a659f", primary_hover="#1675ac", primary_pressed="#084d78",
    partition_free="#e9eff5", partition_boot="#546272")


def get_palette(mode: ThemeMode) -> ThemePalette:
    return _DARK if mode == ThemeMode.DARK else _LIGHT


def get_stylesheet(mode: ThemeMode) -> str:
    p = get_palette(mode)
    return f"""
    QMainWindow, QDialog, QWidget {{ background: {p.bg_window}; color: {p.text_primary}; }}
    QMenu, QLineEdit, QComboBox, QAbstractItemView, QPlainTextEdit, QTextEdit, QHeaderView::section
        {{ background: {p.bg_panel}; color: {p.text_primary}; border: 1px solid {p.border}; }}
    QLineEdit, QComboBox {{ padding: 5px 7px; border-radius: 4px; }}
    QPushButton, QToolButton {{ background: {p.bg_panel}; color: {p.text_primary};
        padding: 5px 9px; border: 1px solid {p.border}; border-radius: 4px; }}
    QMenu::item {{ padding: 5px 24px 5px 12px; }}
    QMenu::item:selected, QAbstractItemView::item:selected
        {{ background: {p.accent}; color: {p.bg_canvas}; }}
    QLineEdit:focus, QComboBox:focus, QPushButton:hover {{ border-color: {p.accent}; }}
    QPushButton:disabled, QMenu::item:disabled {{ color: {p.text_muted}; }}
    QToolButton#primaryActionButton, QPushButton#primaryActionButton {{
        background-color: {p.primary_action}; color: white; font-weight: 600;
        border: 1px solid {p.primary_action}; border-radius: 6px; padding: 6px 13px; }}
    QToolButton#primaryActionButton:hover, QPushButton#primaryActionButton:hover {{
        background-color: {p.primary_hover}; border-color: {p.accent}; }}
    QToolButton#primaryActionButton:pressed, QPushButton#primaryActionButton:pressed {{
        background-color: {p.primary_pressed}; }}
    QToolButton#primaryActionButton:focus, QPushButton#primaryActionButton:focus {{
        border-color: {p.pin_highlight}; }}
    QToolButton#primaryActionButton:disabled, QPushButton#primaryActionButton:disabled {{
        background: {p.bg_panel}; color: {p.text_muted}; border-color: {p.border}; }}
    QTabWidget::pane {{ border: 1px solid {p.border}; background: {p.bg_panel}; }}
    QTabBar::tab {{ background: {p.bg_window}; color: {p.text_muted};
        padding: 5px 12px; border-bottom: 2px solid transparent; }}
    QTabBar::tab:selected {{ background: {p.bg_panel}; color: {p.text_primary};
        border-bottom: 2px solid {p.accent}; }}
    QTabBar::tab:hover:!selected {{ color: {p.text_primary}; }}
    QHeaderView::section {{ background: {p.bg_panel}; color: {p.text_primary};
        border: 0; border-bottom: 1px solid {p.border}; border-right: 1px solid {p.border};
        padding: 3px 5px; font-weight: 600; }}
    QSplitter::handle {{ background: {p.border}; }}
    QSplitter::handle:horizontal {{ width: 4px; }}
    QSplitter::handle:vertical {{ height: 4px; }}
    QSplitter::handle:hover {{ background: {p.accent}; }}
    QDockWidget#aiAssistantDock::title {{ color: {p.text_primary}; background: {p.bg_panel};
        border-bottom: 1px solid {p.border}; padding: 5px 9px; }}
    QPlainTextEdit#aiTranscript, QPlainTextEdit#aiPrompt, QPlainTextEdit#aiDiff {{
        padding: 6px; border-radius: 4px; selection-background-color: {p.accent}; }}
    QPlainTextEdit#aiPrompt:focus {{ border-color: {p.accent}; }}
    QFrame#aiChangesCard {{ background: {p.bg_panel}; border: 1px solid {p.accent}; border-radius: 6px; }}
    QFrame#aiChangesCard QLabel {{ background: transparent; }}
    QLabel#aiCardTitle, QLabel#aiProvider {{ font-weight: 600; }}
    QLabel#aiGuide, QLabel#aiProgress {{ color: {p.text_muted}; }}
    QFrame#hardwareSpecCard {{ background: {p.bg_panel}; border: 1px solid {p.border};
        border-radius: 8px; }}
    QFrame#hardwareSpecCard QLabel {{ background: transparent; }}
    QLabel#specTitle {{ font-size: 17px; font-weight: 600; }}
    QLabel#specCaption {{ color: {p.text_muted}; }}
    QFrame#hardwareSpecCard QLabel#wirelessBadge {{
        background: {p.bg_canvas}; color: {p.text_primary}; border: 1px solid {p.border};
        border-radius: 7px; padding: 2px 7px; }}
    QFrame#hardwareSpecCard QLabel#previewNotice {{ background: {p.preview_fill};
        color: {p.preview_ink}; padding: 6px; border-radius: 5px; }}
    """
