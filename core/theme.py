"""Дизайн-токени — єдине джерело кольорів, радіусів, відступів і розмірів шрифту для обох тем.

Як користуватись у коді розділів:
    from core.theme import color, tok, is_dark, RADIUS, SPACE, FONT_PX
    lbl.setStyleSheet(f"color: {color('text_secondary')};")
    t = tok()                      # усі кольори поточної теми одним словником
    t["surface"], t["accent"], t["danger_soft"]

Як реагувати на зміну теми (світла / темна / системна, акцент): під'єднати метод віджета до
core.app_settings.settings.changed і там перечитати color()/tok(). Зміну теми ОС core.styles теж
перетворює на settings.changed, тож окремої підписки не треба.
"""

from functools import lru_cache

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFontDatabase, QGuiApplication

from .app_settings import settings

THEME_CHOICES = ("system", "light", "dark")

# радіуси, px: sm — дрібні елементи (чіпи в таблицях), md — поля й кнопки, lg — картки, xl — великі плитки
RADIUS = {"sm": 4, "md": 6, "lg": 10, "xl": 14}
# крок відступів, px (сітка 4/8)
SPACE = {"xxs": 2, "xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24, "xxl": 32}
# шкала шрифтів інтерфейсу, px
FONT_PX = {
    "caption": 12,
    "body": 13,
    "body_strong": 14,
    "subtitle": 16,
    "title": 24,
    "display": 30,
}
# шрифти інтерфейсу в порядку переваги — береться перший встановлений (власних файлів шрифтів не постачаємо)
UI_FONTS = (
    "Inter",
    "Segoe UI Variable Text",
    "Segoe UI",
    "SF Pro Text",
    "Helvetica Neue",
    "Noto Sans",
    "Ubuntu",
    "Cantarell",
    "DejaVu Sans",
)
UI_FONT_PT = 10

_LIGHT = {
    "bg_window": "#f7f8fa",  # тло сторінок
    "bg_rail": "#eef0f4",  # бічна навігація
    "surface": "#ffffff",  # картки
    "surface_alt": "#f2f4f7",  # вкладені блоки, шапки таблиць, поля
    "elevated": "#ffffff",  # меню, підказки, діалоги
    "hover": "rgba(15,23,42,0.05)",
    "pressed": "rgba(15,23,42,0.09)",
    "selected": "rgba(15,23,42,0.07)",
    "border": "#e2e5ea",
    "border_strong": "#cdd2d9",
    "divider": "#eceef2",
    "text": "#1a1d23",
    "text_secondary": "#5b6470",
    "text_disabled": "#a2a8b1",
    "success": "#15803d",
    "warning": "#b45309",
    "danger": "#c42b1c",
    "info": "#1d4ed8",
    "neutral": "#4b5563",
    "scrollbar": "rgba(15,23,42,0.20)",
    "scrollbar_hover": "rgba(15,23,42,0.38)",
}

_DARK = {
    "bg_window": "#1b1c1f",
    "bg_rail": "#141518",
    "surface": "#232428",
    "surface_alt": "#2a2b30",
    "elevated": "#2c2d33",
    "hover": "rgba(255,255,255,0.06)",
    "pressed": "rgba(255,255,255,0.10)",
    "selected": "rgba(255,255,255,0.08)",
    "border": "#303137",
    "border_strong": "#41434a",
    "divider": "#2a2b30",
    "text": "#ececef",
    "text_secondary": "#a0a3ab",
    "text_disabled": "#62656d",
    "success": "#4ade80",
    "warning": "#fbbf24",
    "danger": "#f87171",
    "info": "#60a5fa",
    "neutral": "#b4b7bf",
    "scrollbar": "rgba(255,255,255,0.18)",
    "scrollbar_hover": "rgba(255,255,255,0.34)",
}

SEMANTIC = ("success", "warning", "danger", "info", "neutral")
# мінімальний контраст тексту за WCAG AA
AA_CONTRAST = 4.5


def system_dark() -> bool | None:
    """Схема кольорів ОС: True — темна, False — світла, None — невідомо (немає застосунку або платформа не каже)."""
    if QGuiApplication.instance() is None:
        return None
    scheme = QGuiApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return None


def resolve_dark(choice: str | None, system_is_dark: bool | None) -> bool:
    """Вибір теми з налаштувань ("light" | "dark" | "system") + схема ОС → чи темна тема.

    Будь-яке інше значення трактується як "system". Якщо ОС не повідомляє схему — темна (як було до появи "system").
    """
    if choice == "light":
        return False
    if choice == "dark":
        return True
    return True if system_is_dark is None else system_is_dark


def is_dark() -> bool:
    """Чи зараз активна темна тема (з урахуванням вибору "system")."""
    return resolve_dark(settings.get("theme"), system_dark())


def signature() -> tuple[bool, str]:
    """Усе, від чого залежать кольори: (темна?, акцент). Віджети порівнюють її з попередньою й не перефарбовуються,
    коли settings.changed прийшов через зміну іншого, не пов'язаного з темою ключа."""
    return is_dark(), str(settings.get("accent") or "#0078d4")


def _relative_luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * channel(c.red())
        + 0.7152 * channel(c.green())
        + 0.0722 * channel(c.blue())
    )


def contrast(a: str, b: str) -> float:
    """Контраст двох непрозорих кольорів за WCAG (1…21)."""
    la, lb = _relative_luminance(QColor(a)), _relative_luminance(QColor(b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mix(a: str, b: str, t: float) -> str:
    """Лінійне змішування кольорів: t=0 → a, t=1 → b. Повертає #rrggbb."""
    ca, cb = QColor(a), QColor(b)
    r = round(ca.red() + (cb.red() - ca.red()) * t)
    g = round(ca.green() + (cb.green() - ca.green()) * t)
    bl = round(ca.blue() + (cb.blue() - ca.blue()) * t)
    return QColor(r, g, bl).name()


def rgba(hex_color: str, alpha: float) -> str:
    """#rrggbb + прозорість 0…1 → рядок rgba() для QSS."""
    c = QColor(hex_color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha:.2f})"


def _readable(fg: str, bg: str, toward: str) -> str:
    """Підсвітлити/притемнити fg у бік toward, доки контраст з bg не досягне AA."""
    out = fg
    step = 0.0
    while contrast(out, bg) < AA_CONTRAST and step < 1.0:
        step += 0.05
        out = mix(fg, toward, step)
    return out


@lru_cache(maxsize=16)
def _build(dark: bool, accent: str) -> tuple[tuple[str, str], ...]:
    base = dict(_DARK if dark else _LIGHT)
    acc = QColor(accent).name() if QColor(accent).isValid() else "#0078d4"
    toward = "#ffffff" if dark else "#000000"
    base["accent"] = acc
    base["accent_hover"] = mix(acc, toward, 0.12)
    base["accent_pressed"] = mix(acc, toward, 0.24)
    base["accent_soft"] = rgba(acc, 0.18 if dark else 0.12)
    base["accent_text"] = _readable(acc, base["bg_window"], toward)
    base["on_accent"] = (
        "#ffffff" if contrast("#ffffff", acc) >= contrast("#000000", acc) else "#000000"
    )
    for name in SEMANTIC:
        base[f"{name}_soft"] = rgba(base[name], 0.14 if dark else 0.10)
        base[f"{name}_border"] = rgba(base[name], 0.35 if dark else 0.30)
    return tuple(base.items())


def tok(dark: bool | None = None, accent: str | None = None) -> dict[str, str]:
    """Усі кольорові токени теми. Без аргументів — поточна тема й акцент з налаштувань."""
    if dark is None:
        dark = is_dark()
    if accent is None:
        accent = str(settings.get("accent") or "#0078d4")
    return dict(_build(dark, accent))


def color(name: str) -> str:
    """Один токен поточної теми, напр. color("text_secondary"). KeyError для невідомого імені."""
    return tok()[name]


def qcolor(name: str) -> QColor:
    """Токен поточної теми як QColor (розуміє і rgba(...) з QSS)."""
    value = color(name)
    if not value.startswith("rgba("):
        return QColor(value)
    r, g, b, a = (part.strip() for part in value[5:-1].split(","))
    c = QColor(int(r), int(g), int(b))
    c.setAlphaF(float(a))
    return c


def ui_font_family() -> str:
    """Перший встановлений шрифт зі списку UI_FONTS (або системний за замовчуванням)."""
    installed = set(QFontDatabase.families())
    for family in UI_FONTS:
        if family in installed:
            return family
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()
