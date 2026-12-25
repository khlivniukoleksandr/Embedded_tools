"""Глобальна тема застосунку: QSS і палітра з дизайн-токенів (core/theme.py), шрифт інтерфейсу, тема qfluentwidgets.

setup_app_theme(app) викликається один раз при запуску: застосовує тему й підписується на settings.changed та на
зміну схеми кольорів ОС (для вибору "system"). apply_theme(app) можна викликати будь-коли — якщо тема й акцент не
змінились, він нічого не робить."""

import gc
import os
import sys
import tempfile

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from qfluentwidgets import Theme, setFontFamilies, setTheme, setThemeColor

from .app_settings import settings
from .theme import RADIUS, UI_FONT_PT, signature, tok, ui_font_family

_state = {"sig": None, "app": None}


def _base_qss(t):
    """Вікна, меню, підказки, діалоги."""
    return f"""
QMainWindow, QDialog {{ background-color: {t["bg_window"]}; }}
QToolTip {{ background-color: {t["elevated"]}; color: {t["text"]}; border: 1px solid {t["border_strong"]};
    border-radius: {RADIUS["md"]}px; padding: 5px 8px; }}
QMenu {{ background-color: {t["elevated"]}; color: {t["text"]}; border: 1px solid {t["border"]};
    border-radius: {RADIUS["lg"]}px; padding: 4px; }}
QMenu::item {{ padding: 6px 22px 6px 20px; border-radius: {RADIUS["sm"]}px; margin: 1px 0; }}
QMenu::item:selected {{ background-color: {t["selected"]}; color: {t["text"]}; }}
QMenu::item:disabled {{ color: {t["text_disabled"]}; }}
QMenu::separator {{ height: 1px; background: {t["divider"]}; margin: 4px 8px; }}
"""


def _data_views_qss(t):
    """Таблиці, дерева, списки, вкладки. Селектори з крапкою (.QTableWidget) — лише точний клас, щоб не перебити
    власні стилі qfluentwidgets."""
    return f"""
.QTableWidget, .QTableView, .QTreeWidget, .QTreeView, .QListWidget, .QListView {{
    background: {t["surface"]}; alternate-background-color: {t["surface_alt"]}; color: {t["text"]};
    border: 1px solid {t["border"]}; border-radius: {RADIUS["lg"]}px; gridline-color: transparent;
    selection-background-color: {t["accent_soft"]}; selection-color: {t["text"]}; outline: 0; }}
.QTableWidget::item, .QTreeWidget::item, .QListWidget::item {{ padding: 3px 6px; border: none; }}
.QTableWidget::item:hover, .QTreeWidget::item:hover, .QListWidget::item:hover {{ background: {t["hover"]}; }}
.QTableWidget::item:selected, .QTreeWidget::item:selected, .QListWidget::item:selected {{
    background: {t["accent_soft"]}; color: {t["text"]}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background-color: {t["surface_alt"]}; color: {t["text_secondary"]}; padding: 6px 8px;
    border: none; border-bottom: 1px solid {t["border"]}; font-weight: 600; }}
QTableCornerButton::section {{ background: {t["surface_alt"]}; border: none; }}
.QTabWidget::pane {{ border: none; border-top: 1px solid {t["border"]}; top: -1px; }}
.QTabWidget > QTabBar::tab, QTabBar::tab {{ background: transparent; color: {t["text_secondary"]}; padding: 8px 14px;
    margin-right: 2px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {t["text"]}; background: {t["hover"]}; border-top-left-radius: {RADIUS["md"]}px;
    border-top-right-radius: {RADIUS["md"]}px; }}
QTabBar::tab:selected {{ color: {t["text"]}; border-bottom: 2px solid {t["accent"]}; font-weight: 600; }}
QTabBar::scroller {{ width: 26px; }}
"""


# QSS не вміє малювати галочки й стрілки без картинок — генеруємо маленькі PNG під колір теми (без SVG-плагіна)
_GLYPH_PX = 24
_GLYPHS = {
    "check": ((5, 12.5), (10, 17), (19, 7.5)),
    "chevron_down": ((6, 9.5), (12, 15.5), (18, 9.5)),
    "chevron_up": ((6, 14.5), (12, 8.5), (18, 14.5)),
}


# версія геометрії гліфів у назві файлу: змінили _GLYPHS — збільшіть, щоб старі PNG не підхоплювались
_GLYPH_VERSION = 1


def _glyph_folders():
    """Куди класти PNG-гліфи: папка даних, а якщо вона недоступна для запису — тимчасова папка системи."""
    from .app_paths import data_dir

    return (os.path.join(data_dir(), "theme"), os.path.join(tempfile.gettempdir(), "dev-toolkit-theme"))


def _render_glyph(name, col):
    pm = QPixmap(_GLYPH_PX, _GLYPH_PX)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(col), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    points = [QPointF(x, y) for x, y in _GLYPHS[name]]
    line = QPainterPath(points[0])
    for pt in points[1:]:
        line.lineTo(pt)
    p.drawPath(line)
    p.end()
    return pm


def _glyph_path(name, col):
    """PNG-гліф (галочка/стрілка) заданого кольору; повертає шлях з / для url() у QSS або None, якщо записати файл
    не вдалося ніде (тоді правило з картинкою пропускається, а не ламає весь QSS)."""
    file_name = f"{name}_v{_GLYPH_VERSION}_{QColor(col).name()[1:]}.png"
    for folder in _glyph_folders():
        path = os.path.join(folder, file_name)
        if os.path.exists(path):
            return path.replace(os.sep, "/")
        # запис у тимчасовий файл і атомарна заміна — паралельний запуск не побачить напівзаписаний PNG
        tmp = f"{path}.tmp{os.getpid()}"
        try:
            os.makedirs(folder, exist_ok=True)
            if not _render_glyph(name, col).save(tmp, "PNG"):
                raise OSError(f"не вдалося записати {tmp}")
            os.replace(tmp, path)
        except OSError as e:
            sys.stderr.write(f"theme glyph {file_name}: {e}\n")
            continue
        return path.replace(os.sep, "/")
    return None


def _image(path):
    """Властивість image для QSS (шлях у лапках — пробіли у шляхах Windows) або порожньо, якщо гліфа немає."""
    return f'image: url("{path}");' if path else ""


def _inputs_qss(t):
    """Стандартні Qt-поля, кнопки й текстові області (лише точні класи — Fluent-віджети мають свій стиль)."""
    field = (
        f"background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border_strong']};"
        f" border-radius: {RADIUS['md']}px; padding: 4px 8px; selection-background-color: {t['accent']};"
        f" selection-color: {t['on_accent']};"
    )
    down, up = (
        _glyph_path("chevron_down", t["text_secondary"]),
        _glyph_path("chevron_up", t["text_secondary"]),
    )
    check = _glyph_path("check", t["on_accent"])
    return f"""
.QLineEdit, .QSpinBox, .QDoubleSpinBox, .QComboBox {{ {field} min-height: 20px; }}
.QSpinBox, .QDoubleSpinBox {{ padding-right: 24px; }}
.QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; }}
.QComboBox::down-arrow {{ {_image(down)} width: 12px; height: 12px; }}
.QSpinBox::up-button, .QDoubleSpinBox::up-button, .QSpinBox::down-button, .QDoubleSpinBox::down-button {{
    subcontrol-origin: border; width: 20px; border: none; background: transparent; }}
.QSpinBox::up-button, .QDoubleSpinBox::up-button {{ subcontrol-position: top right; margin: 2px 2px 0 0; }}
.QSpinBox::down-button, .QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0 2px 2px 0; }}
.QSpinBox::up-button:hover, .QDoubleSpinBox::up-button:hover, .QSpinBox::down-button:hover,
.QDoubleSpinBox::down-button:hover {{ background: {t["hover"]}; border-radius: {RADIUS["sm"]}px; }}
.QSpinBox::up-arrow, .QDoubleSpinBox::up-arrow {{ {_image(up)} width: 10px; height: 10px; }}
.QSpinBox::down-arrow, .QDoubleSpinBox::down-arrow {{ {_image(down)} width: 10px; height: 10px; }}
.QCheckBox {{ spacing: 8px; }}
.QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {t["text_disabled"]};
    border-radius: {RADIUS["sm"]}px; background: {t["surface"]}; }}
.QCheckBox::indicator:hover {{ border-color: {t["accent"]}; }}
.QCheckBox::indicator:checked, .QCheckBox::indicator:indeterminate {{ background: {t["accent"]};
    border-color: {t["accent"]}; {_image(check)} }}
.QCheckBox::indicator:disabled {{ background: {t["surface_alt"]}; border-color: {t["border"]}; }}
.QLineEdit:hover, .QSpinBox:hover, .QDoubleSpinBox:hover, .QComboBox:hover {{ border-color: {t["text_disabled"]}; }}
.QLineEdit:focus, .QSpinBox:focus, .QDoubleSpinBox:focus, .QComboBox:focus {{ border: 1px solid {t["accent"]}; }}
.QLineEdit:disabled, .QSpinBox:disabled, .QDoubleSpinBox:disabled, .QComboBox:disabled {{
    color: {t["text_disabled"]}; background: {t["surface_alt"]}; border-color: {t["border"]}; }}
.QComboBox QAbstractItemView {{ background: {t["elevated"]}; color: {t["text"]}; border: 1px solid {t["border"]};
    selection-background-color: {t["accent_soft"]}; selection-color: {t["text"]}; outline: 0; }}
.QPushButton {{ background: {t["surface"]}; color: {t["text"]}; border: 1px solid {t["border_strong"]};
    border-radius: {RADIUS["md"]}px; padding: 5px 14px; }}
.QPushButton:hover {{ background: {t["surface_alt"]}; }}
.QPushButton:pressed {{ background: {t["pressed"]}; }}
.QPushButton:disabled {{ color: {t["text_disabled"]}; border-color: {t["border"]}; }}
.QPushButton:focus {{ border-color: {t["accent"]}; }}
.QGroupBox {{ border: 1px solid {t["border"]}; border-radius: {RADIUS["lg"]}px; margin-top: 14px;
    padding: 12px 8px 8px 8px; }}
.QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {t["text_secondary"]};
    font-weight: 600; }}
LogView, .QPlainTextEdit, .QTextEdit, .QTextBrowser {{ background: {t["surface"]}; color: {t["text"]};
    border: 1px solid {t["border"]}; border-radius: {RADIUS["lg"]}px; padding: 6px;
    selection-background-color: {t["accent_soft"]}; }}
"""


def _chrome_qss(t):
    """Прокрутки (тонкі, заокруглені), прогрес, роздільники."""
    return f"""
.QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 2px 2px 0; }}
.QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0 2px 2px 2px; }}
.QScrollBar::handle {{ background: {t["scrollbar"]}; border-radius: 4px; min-height: 28px; min-width: 28px; }}
.QScrollBar::handle:hover {{ background: {t["scrollbar_hover"]}; }}
.QScrollBar::handle:pressed {{ background: {t["accent"]}; }}
.QScrollBar::add-line, .QScrollBar::sub-line {{ width: 0; height: 0; }}
.QScrollBar::add-page, .QScrollBar::sub-page {{ background: transparent; }}
.QProgressBar {{ background: {t["surface_alt"]}; border: none; border-radius: {RADIUS["md"]}px; text-align: center;
    color: {t["text"]}; min-height: 18px; }}
.QProgressBar::chunk {{ background: {t["accent"]}; border-radius: {RADIUS["md"]}px; }}
QSplitter::handle:horizontal {{ width: 6px; background: transparent; }}
QSplitter::handle:vertical {{ height: 6px; background: transparent; }}
QSplitter::handle:hover {{ background: {t["accent_soft"]}; }}
"""


def app_qss(t):
    """Повний QSS застосунку для словника токенів t (core.theme.tok())."""
    return _base_qss(t) + _data_views_qss(t) + _inputs_qss(t) + _chrome_qss(t)


def app_palette(t):
    """QPalette з токенів — для стандартних віджетів, які малює Fusion (прапорці, перемикачі, поля без QSS)."""
    roles = QPalette.ColorRole
    p = QPalette()
    for role, name in (
        (roles.Window, "bg_window"),
        (roles.WindowText, "text"),
        (roles.Base, "surface"),
        (roles.AlternateBase, "surface_alt"),
        (roles.Text, "text"),
        (roles.Button, "surface"),
        (roles.ButtonText, "text"),
        (roles.ToolTipBase, "elevated"),
        (roles.ToolTipText, "text"),
        (roles.Highlight, "accent"),
        (roles.HighlightedText, "on_accent"),
        (roles.Link, "accent_text"),
        (roles.PlaceholderText, "text_disabled"),
        (roles.Light, "surface_alt"),
        (roles.Midlight, "border"),
        (roles.Mid, "border_strong"),
        (roles.Dark, "border_strong"),
        (roles.Shadow, "bg_rail"),
        (roles.BrightText, "on_accent"),
    ):
        p.setColor(role, QColor(t[name]))
    disabled = QPalette.ColorGroup.Disabled
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        p.setColor(disabled, role, QColor(t["text_disabled"]))
    return p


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


def _apply_font(app):
    """Шрифт інтерфейсу — однаковий для Qt-віджетів і qfluentwidgets (їхні мітки беруть сімейства з qconfig)."""
    family = ui_font_family()
    setFontFamilies([family, "Segoe UI", "Microsoft YaHei", "PingFang SC"])
    if app.font().family() != family:
        font = QFont(family)
        font.setPointSizeF(UI_FONT_PT)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        app.setFont(font)


def _set_fluent_theme(dark, accent):
    """setTheme/setThemeColor обходять WeakKeyDictionary віджетів qfluentwidgets: якщо збирач сміття посеред обходу
    знищить віджет (з попереднього вікна/тесту), буде "RuntimeError: dictionary changed size during iteration" —
    у слоті PyQt6 це аварійне завершення процесу. Тому GC на час виклику вимкнений, а збій повторюється."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        for attempt in range(3):
            try:
                setTheme(Theme.DARK if dark else Theme.LIGHT, save=False)
                setThemeColor(QColor(accent), save=False)
                return
            except RuntimeError:
                if attempt == 2:
                    raise
    finally:
        if was_enabled:
            gc.enable()


def apply_theme(app):
    """Застосувати поточну тему (світла / темна / системна) й акцент до всього застосунку.
    Повертає True, якщо щось змінилось (False — тема й акцент ті самі, нічого не робилось)."""
    dark, accent = signature()
    sig = (id(app), dark, accent)
    if sig == _state["sig"]:
        return False
    if app.style().name().lower() != "fusion":
        app.setStyle("Fusion")
    _apply_font(app)
    t = tok(dark, accent)
    _set_fluent_theme(dark, accent)
    app.setPalette(app_palette(t))
    app.setStyleSheet(app_qss(t))
    _state["sig"] = sig
    return True


def _on_settings_changed():
    if _state["app"] is not None:
        apply_theme(_state["app"])


def _on_system_scheme(*_):
    """ОС перемкнула світлу/темну схему: якщо обрано "system" — перефарбувати все (через settings.changed, на який
    уже підписані віджети)."""
    if settings.get("theme") in ("light", "dark") or _state["app"] is None:
        return
    if apply_theme(_state["app"]):
        settings.changed.emit()


def setup_app_theme(app):
    """Застосувати тему при запуску й стежити за змінами налаштувань і схеми кольорів ОС."""
    first = _state["app"] is None
    _state["app"] = app
    apply_theme(app)
    if first:
        # підписка першою — глобальний QSS оновлюється раніше за _restyle окремих віджетів
        settings.changed.connect(_on_settings_changed)
        QGuiApplication.styleHints().colorSchemeChanged.connect(_on_system_scheme)


# сумісність зі старим кодом
TERMINAL_STYLE = terminal_style()
