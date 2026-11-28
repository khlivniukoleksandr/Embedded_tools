from PyQt6.QtGui import QColor, QPalette
from qfluentwidgets import Theme, setTheme, setThemeColor

from .app_settings import settings


def _dark_qss(accent):
    return f"""
QMainWindow, QDialog {{ background-color: #1a1a1a; }}
QMenu {{ background-color: #242424; color: #ffffff; border: 1px solid #333333; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {accent}; color: #ffffff; }}
QSplitter::handle {{ background-color: #2b2b2b; border-radius: 2px; }}
QSplitter::handle:hover {{ background-color: {accent}; }}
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
QSplitter::handle {{ background-color: #dcdcdc; border-radius: 2px; }}
QSplitter::handle:hover {{ background-color: {accent}; }}
QHeaderView::section {{ background-color: #ececec; color: #555555; padding: 6px; border: none;
    border-bottom: 1px solid #d0d0d0; font-weight: 600; }}
QToolTip {{ background-color: #ffffff; color: #1f1f1f; border: 1px solid #c0c0c0; }}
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
    app.setStyleSheet(_dark_qss(accent) if dark else _light_qss(accent))


def setup_app_theme(app):
    apply_theme(app)


# сумісність зі старим кодом
TERMINAL_STYLE = terminal_style()
