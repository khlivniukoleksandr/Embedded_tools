from PyQt6.QtGui import QColor, QPalette
from qfluentwidgets import Theme, setTheme, setThemeColor

from .app_settings import settings


def _dark_qss(accent):
    return f"""
QMainWindow, QDialog {{ background-color: #1a1a1a; }}
QMenu {{ background-color: #242424; color: #ffffff; border: 1px solid #333333; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {accent}; color: #ffffff; }}
QHeaderView::section {{ background-color: #1f1f1f; color: #a0a0a0; padding: 6px; border: none;
    border-bottom: 1px solid #333333; font-weight: 600; }}
QToolTip {{ background-color: #2b2b2b; color: #ffffff; border: 1px solid #444; }}
"""


def _light_qss(accent):
    return f"""
QMainWindow, QDialog {{ background-color: #f3f3f3; }}
QMenu {{ background-color: #ffffff; color: #1f1f1f; border: 1px solid #d0d0d0; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {accent}; color: #ffffff; }}
QHeaderView::section {{ background-color: #ececec; color: #555555; padding: 6px; border: none;
    border-bottom: 1px solid #d0d0d0; font-weight: 600; }}
QToolTip {{ background-color: #ffffff; color: #1f1f1f; border: 1px solid #c0c0c0; }}
"""


def _widgets_qss(accent, dark):
    """Єдиний вигляд стандартних Qt-віджетів (таблиці, вкладки, логи, прокрутки) у стилі Fluent-карток.
    Селектори з крапкою (.QTableWidget) — лише точний клас, щоб не перебити власні стилі qfluentwidgets."""
    c = QColor(accent)
    acc_a = f"rgba({c.red()},{c.green()},{c.blue()},0.28)"
    acc_b = f"rgba({c.red()},{c.green()},{c.blue()},0.16)"
    if dark:
        base, alt, border, text, sub = "#161616", "rgba(255,255,255,0.025)", "rgba(255,255,255,0.08)", "#e5e5e5", "#9a9a9a"
        head, hover, bar, handle = "#1c1c1c", "rgba(255,255,255,0.05)", "rgba(255,255,255,0.06)", "rgba(255,255,255,0.22)"
    else:
        base, alt, border, text, sub = "#ffffff", "rgba(0,0,0,0.022)", "rgba(0,0,0,0.10)", "#1f2937", "#6b7280"
        head, hover, bar, handle = "#f6f7f9", "rgba(0,0,0,0.04)", "rgba(0,0,0,0.05)", "rgba(0,0,0,0.25)"
    return f"""
.QTableWidget, .QTableView, .QTreeWidget, .QListWidget {{
    background: {base}; alternate-background-color: {alt}; color: {text};
    border: 1px solid {border}; border-radius: 8px; gridline-color: transparent;
    selection-background-color: {acc_a}; selection-color: {text}; outline: 0; }}
.QTableWidget::item, .QTreeWidget::item, .QListWidget::item {{ padding: 2px 6px; border: none; }}
.QTableWidget::item:hover, .QTreeWidget::item:hover, .QListWidget::item:hover {{ background: {hover}; }}
.QTableWidget::item:selected, .QTreeWidget::item:selected, .QListWidget::item:selected {{
    background: {acc_a}; color: {text}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background-color: {head}; color: {sub}; padding: 6px 8px; border: none;
    border-bottom: 1px solid {border}; font-weight: 600; }}
QTableCornerButton::section {{ background: {head}; border: none; }}
.QTabWidget::pane {{ border: none; border-top: 1px solid {border}; top: -1px; }}
.QTabWidget > QTabBar::tab, QTabBar::tab {{ background: transparent; color: {sub}; padding: 7px 14px;
    margin-right: 2px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {text}; background: {hover}; border-top-left-radius: 6px;
    border-top-right-radius: 6px; }}
QTabBar::tab:selected {{ color: {text}; border-bottom: 2px solid {accent}; font-weight: 600; }}
QTabBar::scroller {{ width: 26px; }}
LogView, .QPlainTextEdit {{ background: {base}; color: {text}; border: 1px solid {border}; border-radius: 8px;
    padding: 6px; selection-background-color: {acc_a}; }}
.QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
.QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
.QScrollBar::handle {{ background: {handle}; border-radius: 3px; min-height: 24px; min-width: 24px; }}
.QScrollBar::handle:hover {{ background: {accent}; }}
.QScrollBar::add-line, .QScrollBar::sub-line {{ width: 0; height: 0; }}
.QScrollBar::add-page, .QScrollBar::sub-page {{ background: transparent; }}
.QProgressBar {{ background: {bar}; border: none; border-radius: 6px; text-align: center; color: {text};
    min-height: 18px; }}
.QProgressBar::chunk {{ background: {accent}; border-radius: 6px; }}
QSplitter::handle:horizontal {{ width: 6px; background: transparent; }}
QSplitter::handle:vertical {{ height: 6px; background: transparent; }}
QSplitter::handle:hover {{ background: {acc_b}; }}
"""


def _shade(hex_color, delta):
    c = QColor(hex_color)
    l = c.lightness()
    if l > 128:
        c = c.darker(100 + abs(delta))
    else:
        c = c.lighter(100 + abs(delta))
    return c.name()


def terminal_style():
    bg, fg = settings.get("console_bg"), settings.get("console_fg")
    family = settings.get("console_font")
    size = int(settings.get("console_font_size"))
    return f"""
TextEdit, QTextEdit {{
    background-color: {bg};
    color: {fg};
    border: 1px solid {_shade(bg, 60)};
    border-radius: 8px;
    padding: 10px;
    font-family: '{family}', 'Ubuntu Mono', 'DejaVu Sans Mono', 'Cascadia Mono', 'Consolas', monospace;
    font-size: {size}px;
}}
"""


def apply_theme(app):
    theme = settings.get("theme")
    accent = settings.get("accent")
    dark = theme != "light"

    app.setStyle("Fusion")
    setTheme(Theme.DARK if dark else Theme.LIGHT, save=False)
    setThemeColor(QColor(accent), save=False)

    p = QPalette()
    if dark:
        p.setColor(QPalette.ColorRole.Window, QColor(26, 26, 26))
        p.setColor(QPalette.ColorRole.WindowText, QColor(255, 255, 255))
        p.setColor(QPalette.ColorRole.Base, QColor(18, 18, 18))
        p.setColor(QPalette.ColorRole.AlternateBase, QColor(26, 26, 26))
        p.setColor(QPalette.ColorRole.Text, QColor(255, 255, 255))
        p.setColor(QPalette.ColorRole.Button, QColor(36, 36, 36))
        p.setColor(QPalette.ColorRole.ButtonText, QColor(255, 255, 255))
    else:
        p.setColor(QPalette.ColorRole.Window, QColor(243, 243, 243))
        p.setColor(QPalette.ColorRole.WindowText, QColor(31, 31, 31))
        p.setColor(QPalette.ColorRole.Base, QColor(255, 255, 255))
        p.setColor(QPalette.ColorRole.AlternateBase, QColor(243, 243, 243))
        p.setColor(QPalette.ColorRole.Text, QColor(31, 31, 31))
        p.setColor(QPalette.ColorRole.Button, QColor(251, 251, 251))
        p.setColor(QPalette.ColorRole.ButtonText, QColor(31, 31, 31))
    p.setColor(QPalette.ColorRole.Highlight, QColor(accent))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    app.setPalette(p)
    app.setStyleSheet((_dark_qss(accent) if dark else _light_qss(accent)) + _widgets_qss(accent, dark))


def setup_app_theme(app):
    apply_theme(app)


# сумісність зі старим кодом
TERMINAL_STYLE = terminal_style()
