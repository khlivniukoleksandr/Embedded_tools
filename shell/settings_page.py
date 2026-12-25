"""Сторінка «Налаштування» оболонки у стилі Windows 11: категорії ліворуч, картки з рядками праворуч, пошук.

Усе зберігається в core.app_settings.settings (ключі ті самі, що й у колишній вкладці SSH → «Налаштування»)."""

import os

from PyQt6.QtCore import QRectF, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SpinBox,
    StrongBodyLabel,
    TextEdit,
    TitleLabel,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import ACCENT_PRESETS, CONSOLE_PRESETS, config_path, settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS, color, tok
from core.ui import (
    EmptyState,
    SettingRow,
    SettingsCard,
    StatusBadge,
    ToggleRow,
    set_font_px,
    set_secondary,
    theme_changed,
)
from ssh import ansi_console, profiles_io, secrets_store

# ключ → (іконка, назва, опис під заголовком сторінки)
CATEGORY_KEYS = ["appearance", "console", "notifications", "security", "files", "feedback", "app"]
CONTENT_MAX_W = 900  # ширина колонки карток, px — довші рядки важко читати
NAV_W = 264  # ширина колонки категорій, px
THEME_TILE = QSize(176, 136)
SWATCH = 32
CUSTOM_PRESET = (
    "Власна"  # значення console_preset для власних кольорів (так було в конфігах)
)


def categories():
    """Категорії сторінки: [(ключ, іконка, назва, опис під заголовком)] — у порядку CATEGORY_KEYS."""
    return [
        ("appearance", FIF.PALETTE, _T("Вигляд"), _T("Тема, акцентний колір і бічна панель")),
        ("console", FIF.COMMAND_PROMPT, _T("Консоль і редактор"),
         _T("Кольори й шрифт SSH-термінала, консолей і редактора файлів")),
        ("notifications", FIF.RINGER, _T("Сповіщення"), _T("Де й як довго показувати події, про що повідомляти")),
        ("security", FIF.FINGERPRINT, _T("Безпека"), _T("Збереження паролів SSH-профілів")),
        ("files", FIF.FOLDER, _T("Файли"), _T("Поведінка файлового менеджера SFTP")),
        ("feedback", FIF.CHAT, _T("Ідеї та відгуки"),
         _T("Запропонуйте нову функцію або покращення")),
        ("app", FIF.APPLICATION, _T("Програма"), _T("Версія, оновлення, мова, підтримка")),
    ]


# ---- «Ідеї та відгуки»: чистий код формування тексту й посилання (без віджетів — легко тестувати) ----
IDEA_LABEL = "idea"
IDEA_TITLE_MIN = 5
IDEA_TITLE_MAX = 120
IDEA_MAX_ENCODED = 6000  # довжина закодованого запиту; GitHub відхиляє дуже довгі URL
IDEA_TRUNC_NOTE = "\n\n(truncated — the text was too long for a link, please paste the rest manually)"
# ключ → назва для користувача; у тексті issue йдуть англійські назви (мейнтейнеру однаково зрозуміло)
IDEA_TYPES = [
    ("feature", "Нова функція", "New feature"),
    ("improvement", "Покращення наявного", "Improvement"),
    ("design", "Дизайн / зручність", "Design / usability"),
    ("other", "Інше", "Other"),
]


def idea_sections():
    """Назви розділів програми для вибору: «Загальне» + заголовки з core.icons.SECTIONS (без «Головна»)."""
    from core.icons import SECTIONS

    names = [_T("Загальне")]
    for _group, items in SECTIONS:
        names += [title for key, _i, title, _d, _c in items if key != "home"]
    return names


def idea_environment():
    """Версія програми, ОС і мова — без особистих даних (ті самі рядки, що й у звіті про проблему)."""
    from core import crash_report, i18n

    return crash_report.system_info() + f"\n- Language: {i18n.LANG}"


def idea_markdown(kind, section, title, description, with_env=True, max_encoded=None):
    """Текст пропозиції у Markdown. max_encoded — обрізати опис, щоб закодований текст не перевищував ліміт."""
    en = {k: e for k, _u, e in IDEA_TYPES}.get(kind, kind)
    env = ("\n\n**System**\n" + idea_environment()) if with_env else ""

    def build(desc):
        head = f"**Type:** {en}\n**Section:** {section or 'General'}\n\n**Idea**\n"
        return head + (desc.strip() or "<!-- describe your idea -->") + env

    desc = description
    text = build(desc)
    if max_encoded is not None:
        import urllib.parse

        while len(urllib.parse.quote_plus(text)) > max_encoded and desc:
            desc = desc[: int(len(desc) * 0.9) - 1]
            text = build(desc.rstrip() + IDEA_TRUNC_NOTE)
    return text


def idea_url(kind, section, title, description, with_env=True):
    """Посилання на новий issue з готовими заголовком, текстом і міткою idea."""
    import urllib.parse

    from core import crash_report

    title = " ".join(title.split())[:IDEA_TITLE_MAX]
    body = idea_markdown(kind, section, title, description, with_env, max_encoded=IDEA_MAX_ENCODED)
    q = urllib.parse.urlencode({"title": title, "body": body, "labels": IDEA_LABEL})
    return f"{crash_report.ISSUE_URL}?{q}"


def ideas_list_url():
    from core.version import REPO

    return f"https://github.com/{REPO}/issues?q=label%3A{IDEA_LABEL}"


def _circle_icon(col, size=14):
    """Кругла кольорова «крапка» для кнопки вибору кольору."""
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor(color("border_strong")))
    p.setBrush(QColor(col))
    p.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    p.end()
    return QIcon(pm)


def matches(query, *texts):
    """Чи містять тексти всі слова запиту (без урахування регістру). Порожній запит — збіг."""
    hay = " ".join(t for t in texts if t).lower()
    return all(word in hay for word in query.lower().split())


class ColorButton(PushButton):
    """Кнопка з кольоровою крапкою й hex-кодом; клік відкриває вибір кольору й передає його в on_pick."""

    def __init__(self, on_pick, title=""):
        super().__init__()
        self._on_pick = on_pick
        self._title = title or _T("Оберіть колір")
        self._color = "#000000"
        self.setMinimumWidth(124)
        self.clicked.connect(self._pick)

    def set_color(self, col):
        self._color = col
        self.setText(col.upper())
        self.setIcon(_circle_icon(col))

    def _pick(self):
        c = QColorDialog.getColor(QColor(self._color), self, self._title)
        if c.isValid():
            self._on_pick(c.name())


class ThemeTile(QAbstractButton):
    """Плитка вибору теми з мініатюрою вікна в цих кольорах (system — половина світла, половина темна)."""

    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(THEME_TILE)
        self.label = {"system": _T("Як у системі"), "light": _T("Світла"), "dark": _T("Темна")}[mode]
        self.setToolTip(self.label)
        self.setAccessibleName(self.label)

    def _paint_window(self, p, rect, dark):
        """Мініатюра вікна програми: бічна панель з активним пунктом, заголовок, дві картки, кнопка."""
        t = tok(dark)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["bg_window"]))
        p.drawRect(rect)
        rail = QRectF(rect.left(), rect.top(), rect.width() * 0.26, rect.height())
        p.setBrush(QColor(t["bg_rail"]))
        p.drawRect(rail)
        p.setBrush(QColor(t["accent"]))
        p.drawRoundedRect(QRectF(rail.left() + 7, rail.top() + 16, 2, 8), 1, 1)
        p.setBrush(QColor(t["text_disabled"]))
        for i in range(3):
            p.drawRoundedRect(
                QRectF(
                    rail.left() + 12, rail.top() + 17 + i * 12, rail.width() - 20, 5
                ),
                2,
                2,
            )
        x0 = rail.right() + 10
        w = rect.right() - x0 - 10
        p.setBrush(QColor(t["text"]))
        p.drawRoundedRect(QRectF(x0, rect.top() + 12, w * 0.55, 6), 3, 3)
        p.setPen(QColor(t["border"]))
        p.setBrush(QColor(t["surface"]))
        card_w = (w - 6) / 2
        for i in range(2):
            p.drawRoundedRect(
                QRectF(
                    x0 + i * (card_w + 6), rect.top() + 26, card_w, rect.height() - 38
                ),
                4,
                4,
            )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["accent"]))
        p.drawRoundedRect(QRectF(x0 + 6, rect.bottom() - 22, card_w * 0.6, 7), 3, 3)
        p.setBrush(QColor(t["text_secondary"]))
        p.drawRoundedRect(
            QRectF(x0 + card_w + 12, rect.top() + 34, card_w * 0.55, 4), 2, 2
        )

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = tok()
        frame = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        preview = QRectF(
            frame.left() + 8, frame.top() + 8, frame.width() - 16, frame.height() - 44
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(
            QColor(t["surface"]) if not self.underMouse() else theme.qcolor("hover")
        )
        p.drawRoundedRect(frame, RADIUS["lg"], RADIUS["lg"])
        clip = QPainterPath()
        clip.addRoundedRect(preview, RADIUS["md"], RADIUS["md"])
        p.save()
        p.setClipPath(clip)
        if self.mode == "system":
            self._paint_window(p, preview, False)
            half = QPainterPath()
            half.moveTo(preview.center().x() + 18, preview.top())
            half.lineTo(preview.right(), preview.top())
            half.lineTo(preview.right(), preview.bottom())
            half.lineTo(preview.center().x() - 18, preview.bottom())
            half.closeSubpath()
            p.setClipPath(clip.intersected(half))
            self._paint_window(p, preview, True)
        else:
            self._paint_window(p, preview, self.mode == "dark")
        p.restore()
        p.setPen(QColor(t["border"]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(preview, RADIUS["md"], RADIUS["md"])
        # радіо-індикатор і підпис
        cy = frame.bottom() - 18
        dot = QRectF(frame.left() + 12, cy - 8, 16, 16)
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["accent"]))
            p.drawEllipse(dot)
            p.setBrush(QColor(t["on_accent"]))
            p.drawEllipse(dot.adjusted(5, 5, -5, -5))
        else:
            p.setPen(QColor(t["text_secondary"]))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(dot.adjusted(0.5, 0.5, -0.5, -0.5))
        f = self.font()
        f.setPixelSize(FONT_PX["body"])
        f.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(t["text"]))
        p.drawText(
            QRectF(dot.right() + 8, cy - 10, frame.width() - 40, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.label,
        )
        # рамка: вибрана — акцентна, у фокусі з клавіатури — теж помітна
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.isChecked() or self.hasFocus():
            pen = p.pen()
            pen.setColor(QColor(t["accent"]))
            pen.setWidthF(2)
            p.setPen(pen)
            p.drawRoundedRect(
                frame.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS["lg"], RADIUS["lg"]
            )
        else:
            p.setPen(QColor(t["border_strong"] if self.underMouse() else t["border"]))
            p.drawRoundedRect(frame, RADIUS["lg"], RADIUS["lg"])
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class AccentSwatch(QAbstractButton):
    """Кругла кнопка готового акцентного кольору; вибрана — з кільцем і галочкою."""

    def __init__(self, col, parent=None):
        super().__init__(parent)
        self.color = col
        self.setCheckable(True)
        self.setAutoExclusive(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(SWATCH + 8, SWATCH + 8)
        self.setToolTip(col.upper())
        self.setAccessibleName(col.upper())

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(4, 4, SWATCH, SWATCH)
        if self.isChecked() or self.hasFocus() or self.underMouse():
            pen = p.pen()
            pen.setColor(
                QColor(
                    color("text")
                    if self.isChecked() or self.hasFocus()
                    else color("border_strong")
                )
            )
            pen.setWidthF(2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r.adjusted(-2.5, -2.5, 2.5, 2.5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color))
        p.drawEllipse(r.adjusted(1, 1, -1, -1))
        if self.isChecked():
            on = (
                "#ffffff"
                if theme.contrast("#ffffff", self.color)
                >= theme.contrast("#000000", self.color)
                else "#000000"
            )
            FIF.ACCEPT.icon(color=QColor(on)).paint(
                p, int(r.left() + 9), int(r.top() + 9), SWATCH - 18, SWATCH - 18
            )
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class SettingsPage(QWidget):
    """Глобальні налаштування програми. test_notification — кнопка «Показати тестове» (під'єднується до Notifier)."""

    test_notification = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from shell.window import NavButton

        self._entries = []  # (категорія, SettingsCard, рядок, текст для пошуку)
        self._cards = []  # (категорія, SettingsCard)
        self.nav_buttons = {}
        self.pages = {}
        self._lang_at_start = None

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- колонка категорій ----
        self.nav = QFrame()
        self.nav.setObjectName("settingsnav")
        self.nav.setFixedWidth(NAV_W)
        nl = QVBoxLayout(self.nav)
        nl.setContentsMargins(20, 28, 12, 20)
        nl.setSpacing(2)
        nl.addWidget(
            set_font_px(
                TitleLabel(_T("Налаштування")), FONT_PX["title"], QFont.Weight.DemiBold
            )
        )
        nl.addSpacing(14)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Знайти параметр"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.set_filter)
        nl.addWidget(self.search)
        nl.addSpacing(12)
        for key, icon, title, desc in categories():
            b = NavButton(key, title, icon)
            b.hint = desc
            b.setToolTip(b.hint)
            b.clicked.connect(lambda _=False, k=key: self.show_category(k))
            nl.addWidget(b)
            self.nav_buttons[key] = b
        nl.addStretch(1)
        root.addWidget(self.nav)

        # ---- вміст ----
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        for key, _icon, title, desc in categories():
            self.pages[key] = self._make_page(title, desc)
        self.no_results = EmptyState(
            FIF.SEARCH,
            _T("Нічого не знайдено"),
            _T("Спробуйте інше слово: «тема», «шрифт», «оновлення», «паролі»…"),
        )
        self.stack.addWidget(self.no_results)

        self._build_appearance()
        self._build_console()
        self._build_notifications()
        self._build_security()
        self._build_files()
        self._build_feedback()
        self._build_app()
        for key in CATEGORY_KEYS:
            self.pages[key].addStretch(1)

        self.show_category("appearance")
        self._restyle()
        settings.changed.connect(self.refresh)
        settings.changed.connect(self._restyle)
        self.refresh()
        self._refresh_security()

    # ------------------------------------------------------------------ каркас
    def _make_page(self, title, desc):
        """Прокручувана сторінка категорії з заголовком; повертає її вертикальний layout для карток."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("settingsbody")
        outer = QHBoxLayout(body)
        outer.setContentsMargins(32, 28, 32, 32)
        column = QWidget()
        column.setMaximumWidth(CONTENT_MAX_W)
        lay = QVBoxLayout(column)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(24)
        head = QVBoxLayout()
        head.setSpacing(4)
        head.addWidget(
            set_font_px(TitleLabel(title), FONT_PX["title"], QFont.Weight.DemiBold)
        )
        sub = set_secondary(CaptionLabel(desc))
        set_font_px(sub, FONT_PX["body"])
        head.addWidget(sub)
        lay.addLayout(head)
        outer.addWidget(column, 1)
        outer.addStretch(0)
        area.setWidget(body)
        self.stack.addWidget(area)
        return lay

    def _card(self, category, title, desc=""):
        card = SettingsCard(title, desc)
        self.pages[category].addWidget(card)
        self._cards.append((category, card))
        return card

    def _add(self, category, card, row, keywords=""):
        """Додати рядок у картку й зареєструвати його для пошуку (назва, опис, ключові слова, заголовок картки)."""
        card.add_row(row)
        texts = [keywords, card.header.title.text() if card.header else ""]
        if isinstance(row, SettingRow):
            texts += [row.title_label.text(), row.description_label.text()]
        self._entries.append((category, card, row, " ".join(texts)))
        return row

    def _restyle(self):
        if not theme_changed(self):
            return
        t = tok()
        r = RADIUS["md"] + 1
        self.setStyleSheet(
            f"QFrame#settingsnav {{ background: {t['bg_window']}; border-right: 1px solid {t['divider']}; }}"
            f"QFrame#settingsnav QPushButton {{ text-align: left; padding: 8px 12px; border: none; border-radius: {r}px;"
            f" color: {t['text']}; background: transparent; font-size: {FONT_PX['body']}px; }}"
            f"QFrame#settingsnav QPushButton:hover {{ background: {t['hover']}; }}"
            f"QFrame#settingsnav QPushButton:pressed {{ background: {t['pressed']}; }}"
            f"QFrame#settingsnav QPushButton:checked {{ background: {t['selected']}; font-weight: 600; }}"
            f"QFrame#settingsnav QPushButton:disabled {{ color: {t['text_disabled']}; }}"
            f"QFrame#settingsnav QPushButton:focus {{ outline: none; }}"
            f"QWidget#settingsbody {{ background: {t['bg_window']}; }}"
            f"QScrollArea {{ background: {t['bg_window']}; }}"
        )
        for b in self.nav_buttons.values():
            b.refresh_icon()
        self._render_preview()

    # ------------------------------------------------------------------ навігація і пошук
    def show_category(self, key):
        """Відкрити категорію за ключем (див. CATEGORY_KEYS); невідомий ключ — ігнорується."""
        if key not in self.pages:
            return
        self.current = key
        self.stack.setCurrentIndex(CATEGORY_KEYS.index(key))
        for k, b in self.nav_buttons.items():
            b.setChecked(k == key)

    def set_filter(self, query):
        """Сховати рядки, що не відповідають запиту; повертає {категорія: кількість збігів}."""
        query = query.strip()
        counts = dict.fromkeys(CATEGORY_KEYS, 0)
        for cat, _card, row, hay in self._entries:
            hit = matches(query, hay)
            row.setHidden(not hit)
            counts[cat] += hit
        for _cat, card in self._cards:
            self._sync_card(card)
        for key, b in self.nav_buttons.items():
            b.shortcut_hint = str(counts[key]) if query and counts[key] else ""
            b.setEnabled(not query or counts[key] > 0)
            b.update()
        if query and not any(counts.values()):
            self.stack.setCurrentWidget(self.no_results)
            for b in self.nav_buttons.values():
                b.setChecked(False)
            return counts
        target = self.current
        if query and counts[target] == 0:
            target = next(k for k in CATEGORY_KEYS if counts[k])
        self.show_category(target)
        return counts

    @staticmethod
    def _sync_card(card):
        """Роздільники між видимими рядками; картка без видимих рядків ховається."""
        lay = card.rows
        seen_row, pending = False, None
        for i in range(lay.count()):
            w = lay.itemAt(i).widget()
            if w is None:
                continue
            if w.objectName() == "settingsdivider":
                w.setHidden(True)
                pending = w
                continue
            if w.isHidden():
                continue
            if seen_row and pending is not None:
                pending.setHidden(False)
            seen_row, pending = True, None
        card.setHidden(not seen_row)

    # ------------------------------------------------------------------ категорії
    def _build_appearance(self):
        c = "appearance"
        card = self._card(c, _T("Тема"), _T("Застосовується одразу"))
        tiles = QWidget()
        tl = QHBoxLayout(tiles)
        tl.setContentsMargins(16, 16, 16, 16)
        tl.setSpacing(12)
        self.theme_tiles = {}
        for mode in theme.THEME_CHOICES:
            tile = ThemeTile(mode)
            tile.clicked.connect(lambda _=False, m=mode: settings.update(theme=m))
            tl.addWidget(tile)
            self.theme_tiles[mode] = tile
        tl.addStretch(1)
        self._add(
            c,
            card,
            tiles,
            _T(
                "тема світла темна системна як у системі режим кольорів theme dark light"
            ),
        )

        card = self._card(
            c, _T("Акцентний колір"), _T("Кнопки, вибрані пункти, індикатори")
        )
        swatches = QWidget()
        sl = QHBoxLayout(swatches)
        sl.setContentsMargins(12, 12, 16, 12)
        sl.setSpacing(4)
        self.accent_btns = []
        for col in ACCENT_PRESETS:
            b = AccentSwatch(col)
            b.clicked.connect(lambda _=False, v=col: settings.update(accent=v))
            sl.addWidget(b)
            self.accent_btns.append(b)
        sl.addStretch(1)
        self._add(c, card, swatches, _T("акцентний колір accent колір"))
        self.accent_custom = ColorButton(
            lambda v: settings.update(accent=v), _T("Акцентний колір")
        )
        self._add(
            c,
            card,
            SettingRow(
                FIF.PALETTE,
                _T("Власний колір"),
                _T("Будь-який колір; текст на ньому програма підбере читабельним"),
                self.accent_custom,
            ),
            _T("акцент accent"),
        )

        card = self._card(c, _T("Бічна панель"))
        self.collapsed_row = ToggleRow(
            FIF.MENU,
            _T("Компактна бічна панель"),
            _T(
                "Лише іконки розділів; назва — у підказці. Також кнопка ☰ угорі панелі"
            ),
        )
        self.collapsed_row.toggled.connect(self._on_collapsed)
        self._add(c, card, self.collapsed_row, _T("навігація згорнути sidebar"))

    def _build_console(self):
        c = "console"
        card = self._card(
            c, _T("Кольори"), _T("SSH-термінал, консоль скриптів і редактор файлів")
        )
        self.preset_combo = ComboBox()
        self.preset_combo.setMinimumWidth(220)
        for key in list(CONSOLE_PRESETS) + [
            CUSTOM_PRESET
        ]:  # ключ зберігається в конфігу — показуємо переклад
            self.preset_combo.addItem(_T(key), userData=key)
        self.preset_combo.currentIndexChanged.connect(self._on_preset)
        self._add(
            c,
            card,
            SettingRow(
                FIF.BRUSH,
                _T("Готова схема"),
                _T("Ubuntu, GitHub, Solarized, Matrix…"),
                self.preset_combo,
            ),
            _T("пресет схема кольорів"),
        )
        self.bg_btn = ColorButton(
            lambda v: settings.update(console_bg=v, console_preset=CUSTOM_PRESET),
            _T("Колір фону консолі"),
        )
        self._add(
            c,
            card,
            SettingRow(FIF.BACKGROUND_FILL, _T("Колір фону"), "", self.bg_btn),
            "background",
        )
        self.fg_btn = ColorButton(
            lambda v: settings.update(console_fg=v, console_preset=CUSTOM_PRESET),
            _T("Колір тексту консолі"),
        )
        self._add(
            c,
            card,
            SettingRow(FIF.FONT, _T("Колір тексту"), "", self.fg_btn),
            "foreground",
        )

        card = self._card(c, _T("Шрифт"))
        self.font_combo = ComboBox()
        self.font_combo.setMinimumWidth(240)
        self.font_combo.setMaxVisibleItems(12)
        for fam in sorted(
            {f for f in QFontDatabase.families() if QFontDatabase.isFixedPitch(f)}
        ):
            self.font_combo.addItem(fam)
        self.font_combo.currentTextChanged.connect(
            lambda f: settings.update(console_font=f) if f else None
        )
        self._add(
            c,
            card,
            SettingRow(
                FIF.FONT,
                _T("Шрифт"),
                _T("Лише моноширинні шрифти, встановлені в системі"),
                self.font_combo,
            ),
            "font monospace",
        )
        self.size_spin = SpinBox()
        self.size_spin.setRange(8, 28)
        self.size_spin.setSuffix(" px")
        self.size_spin.setMinimumWidth(130)
        self.size_spin.valueChanged.connect(
            lambda v: settings.update(console_font_size=v)
        )
        self._add(
            c,
            card,
            SettingRow(FIF.FONT_SIZE, _T("Розмір шрифту"), "", self.size_spin),
            "size",
        )

        card = self._card(c, _T("Попередній перегляд"))
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(16, 16, 16, 16)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(132)
        self.preview.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        hl.addWidget(self.preview)
        self._add(c, card, holder, _T("попередній перегляд консоль термінал preview"))

    def _build_notifications(self):
        from core.notifier import TIMEOUT_OPTS

        c = "notifications"
        card = self._card(c, _T("Показ"))
        self.n_mode = ComboBox()
        self.n_mode.setMinimumWidth(240)
        for code, name in (
            ("auto", _T("Авто")),
            ("system", _T("Лише системні")),
            ("app", _T("Лише у вікні програми")),
            ("off", _T("Не показувати")),
        ):
            self.n_mode.addItem(name, userData=code)
        self.n_mode.currentIndexChanged.connect(
            lambda _i: settings.update(notify_mode=self.n_mode.currentData())
        )
        self._add(
            c,
            card,
            SettingRow(
                FIF.MESSAGE,
                _T("Де показувати"),
                _T("Авто: системні, коли вікно згорнуте, інакше у вікні"),
                self.n_mode,
            ),
        )
        self.n_timeout = ComboBox()
        self.n_timeout.setMinimumWidth(160)
        for sec in TIMEOUT_OPTS:
            self.n_timeout.addItem(
                _TF("{0} с", sec) if sec else _T("не прибирати"), userData=sec
            )
        self.n_timeout.currentIndexChanged.connect(
            lambda _i: settings.update(notify_timeout=self.n_timeout.currentData())
        )
        self._add(
            c,
            card,
            SettingRow(
                FIF.STOP_WATCH,
                _T("Прибирати через"),
                _T("Скільки секунд сповіщення лишається на екрані"),
                self.n_timeout,
            ),
            "timeout",
        )
        self.n_group = ToggleRow(
            FIF.TILES,
            _T("Об'єднувати одночасні події"),
            _T(
                "Наприклад, коли зникло кілька пристроїв — одне сповіщення замість десятка"
            ),
        )
        self.n_group.toggled.connect(lambda on: settings.update(notify_group=on))
        self._add(c, card, self.n_group, "group")
        self.n_transient = ToggleRow(
            FIF.HIDE,
            _T("Не залишати в центрі сповіщень системи"),
            _T(
                "Зникли з екрана — і все; історія лишається в центрі сповіщень програми"
            ),
        )
        self.n_transient.toggled.connect(
            lambda on: settings.update(notify_transient=on)
        )
        self._add(c, card, self.n_transient, "transient")
        b_test = PushButton(_T("Показати тестове"))
        b_test.clicked.connect(self.test_notification.emit)
        self._add(
            c,
            card,
            SettingRow(
                FIF.RINGER, _T("Перевірити"), _T("Так виглядатимуть сповіщення"), b_test
            ),
            "test",
        )

        card = self._card(c, _T("Про що повідомляти"))
        self.n_usb = ToggleRow(
            FIF.CONNECT,
            _T("USB-пристрої"),
            _T("Підключення й відключення плат і адаптерів"),
        )
        self.n_usb.toggled.connect(lambda on: settings.update(notify_usb=on))
        self._add(c, card, self.n_usb, "usb serial")
        self.n_hints = ToggleRow(
            FIF.HELP,
            _T("Підказки довідника"),
            _T(
                "Коли в лозі типова помилка (наприклад, «Failed to connect» від esptool) — "
                "запропонувати статтю чи майстер"
            ),
        )
        self.n_hints.toggled.connect(lambda on: settings.update(context_hints=on))
        self._add(c, card, self.n_hints, "hints reference")

        card = self._card(c, _T("Центр сповіщень"))
        b_open = PushButton(_T("Відкрити"))
        b_open.clicked.connect(self._open_center)
        self._add(
            c,
            card,
            SettingRow(
                FIF.HISTORY,
                _T("Історія подій"),
                _T("Зберігається між запусками (до 500 подій). Ctrl+Shift+N"),
                b_open,
            ),
            "history notification center",
        )

    def _build_security(self):
        c = "security"
        card = self._card(c, _T("Паролі SSH-профілів"))
        self.chk_secure = ToggleRow(
            FIF.FINGERPRINT,
            _T("Системне сховище паролів"),
            _T(
                "Зберігати паролі в Keyring / Keychain / Credential Manager, а не у файлі"
            ),
        )
        self.chk_secure.toggled.connect(self._on_secure_toggled)
        self._add(c, card, self.chk_secure, "keyring password secure")
        self.secure_badge = StatusBadge("", "neutral")
        self.secure_row = SettingRow(FIF.CERTIFICATE, _T("Стан"), "", self.secure_badge)
        self._add(c, card, self.secure_row, "keyring status")
        self.btn_migrate = PushButton(_T("Перенести зараз"))
        self.btn_migrate.clicked.connect(self._migrate_now)
        self._add(
            c,
            card,
            SettingRow(
                FIF.SYNC,
                _T("Перенести паролі у сховище"),
                _T("Паролі, що ще лежать у файлі профілів відкритим текстом"),
                self.btn_migrate,
            ),
            "migrate",
        )

    def _build_files(self):
        c = "files"
        card = self._card(c, _T("Файловий менеджер"))
        self.hold_spin = SpinBox()
        self.hold_spin.setRange(1, 10)
        self.hold_spin.setSuffix(_T(" с"))
        self.hold_spin.setMinimumWidth(130)
        self.hold_spin.valueChanged.connect(lambda v: settings.update(hold_seconds=v))
        self._add(
            c,
            card,
            SettingRow(
                FIF.MOVE,
                _T("Утримання перед перенесенням"),
                _T(
                    "Скільки тримати файл чи папку, щоб почати перетягування між панелями"
                ),
                self.hold_spin,
            ),
            "drag hold sftp",
        )

    def _build_feedback(self):
        c = "feedback"
        kw = "idea feedback suggestion improvement feature ідея ідеї відгук пропозиція покращення функція побажання"
        card = self._card(c, _T("Запропонувати ідею"))
        hint = set_secondary(
            CaptionLabel(_T("Маєте ідею або бачите, що можна зробити краще? Напишіть — ми читаємо кожну пропозицію."))
        )
        hint.setWordWrap(True)
        hint_box = QWidget()
        hb = QVBoxLayout(hint_box)
        hb.setContentsMargins(16, 12, 16, 12)
        hb.addWidget(hint)
        self._add(c, card, hint_box, kw)

        self.idea_type = ComboBox()
        self.idea_type.setMinimumWidth(220)
        for key, ua, _en in IDEA_TYPES:
            self.idea_type.addItem(_T(ua), userData=key)
        self._add(c, card, SettingRow(FIF.TAG, _T("Тип пропозиції"), "", self.idea_type), kw)
        self.idea_section = ComboBox()
        self.idea_section.setMinimumWidth(220)
        for name in idea_sections():
            self.idea_section.addItem(name, userData=name)
        self._add(c, card, SettingRow(FIF.APPLICATION, _T("Розділ програми"), _T("Необов'язково"), self.idea_section), kw)

        form = QWidget()
        fl = QVBoxLayout(form)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(8)
        fl.addWidget(StrongBodyLabel(_T("Коротко: що запропонувати")))
        self.idea_title = LineEdit()
        self.idea_title.setMaxLength(IDEA_TITLE_MAX)
        self.idea_title.setClearButtonEnabled(True)
        self.idea_title.setPlaceholderText(_T("Наприклад: «Експорт графіків у PNG»"))
        fl.addWidget(self.idea_title)
        fl.addSpacing(4)
        fl.addWidget(StrongBodyLabel(_T("Опис")))
        self.idea_text = TextEdit()
        self.idea_text.setAcceptRichText(False)
        self.idea_text.setMinimumHeight(140)
        self.idea_text.setPlaceholderText(
            _T("Що ви хочете зробити? Як це має працювати? Навіщо це потрібно — яку задачу вирішує?")
        )
        fl.addWidget(self.idea_text)
        self._add(c, card, form, kw)

        self.idea_env = CheckBox(_T("Додати версію програми та ОС"))
        self.idea_env.setChecked(True)
        env_box = QWidget()
        eb = QVBoxLayout(env_box)
        eb.setContentsMargins(16, 10, 16, 10)
        eb.addWidget(self.idea_env)
        eb.addWidget(set_secondary(CaptionLabel(_T("Лише версія, система й мова — без профілів, адрес і паролів"))))
        self._add(c, card, env_box, kw)

        self.idea_send = PrimaryPushButton(FIF.GITHUB, _T("Надіслати на GitHub"))
        self.idea_copy = PushButton(FIF.COPY, _T("Скопіювати текст"))
        self.idea_list = PushButton(FIF.HISTORY, _T("Мої ідеї"))
        self.idea_send.clicked.connect(self._send_idea)
        self.idea_copy.clicked.connect(self._copy_idea)
        self.idea_list.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ideas_list_url())))
        actions = QWidget()
        al = QVBoxLayout(actions)
        al.setContentsMargins(16, 12, 16, 12)
        al.setSpacing(8)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        for b in (self.idea_send, self.idea_copy, self.idea_list):
            btns.addWidget(b)
        btns.addStretch(1)
        al.addLayout(btns)
        no_gh = set_secondary(CaptionLabel(_T("Немає GitHub? Скопіюйте текст і надішліть будь-яким зручним способом")))
        no_gh.setWordWrap(True)
        al.addWidget(no_gh)
        self._add(c, card, actions, kw)

        self.idea_title.textChanged.connect(self._refresh_idea_buttons)
        self._refresh_idea_buttons()

    def _idea_args(self):
        return (
            self.idea_type.currentData(),
            self.idea_section.currentData(),
            self.idea_title.text(),
            self.idea_text.toPlainText(),
            self.idea_env.isChecked(),
        )

    def _refresh_idea_buttons(self, *_):
        ok = len(self.idea_title.text().strip()) >= IDEA_TITLE_MIN
        self.idea_send.setEnabled(ok)
        self.idea_copy.setEnabled(ok)

    def _send_idea(self):
        if not self.idea_send.isEnabled():
            return
        QDesktopServices.openUrl(QUrl(idea_url(*self._idea_args())))
        InfoBar.success(
            _T("Готово"),
            _T("Відкрито сторінку GitHub — залишилось натиснути «Submit»"),
            duration=6000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def _copy_idea(self):
        if not self.idea_copy.isEnabled():
            return
        kind, section, title, desc, env = self._idea_args()
        title = " ".join(title.split())
        text = f"# {title}\n\n" + idea_markdown(kind, section, title, desc, env)
        QGuiApplication.clipboard().setText(text)
        InfoBar.success(
            _T("Скопійовано"),
            _T("Текст у буфері обміну"),
            duration=3000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def _build_app(self):
        from core import desktop_entry, i18n
        from core.notifier import make_icon
        from core.version import version_label

        c = "app"
        # «картка про програму»: іконка, назва, версія і головна дія
        about = self._card(c, "")
        hero = QWidget()
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(20, 18, 20, 18)
        hl.setSpacing(16)
        logo = QLabel()
        logo.setPixmap(make_icon().pixmap(QSize(52, 52)))
        logo.setFixedSize(52, 52)
        hl.addWidget(logo)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(
            set_font_px(
                StrongBodyLabel("Embedded Dev Toolkit"),
                FONT_PX["subtitle"],
                QFont.Weight.DemiBold,
            )
        )
        col.addWidget(set_secondary(CaptionLabel(_TF("Версія {0}", version_label()))))
        hl.addLayout(col, 1)
        b_check = PrimaryPushButton(FIF.UPDATE, _T("Перевірити оновлення"))
        b_check.clicked.connect(self._check_updates_now)
        hl.addWidget(b_check)
        self._add(c, about, hero, _T("версія оновлення про програму version about"))

        card = self._card(c, _T("Оновлення"))
        self.chk_updates = ToggleRow(
            FIF.SYNC,
            _T("Перевіряти оновлення при запуску"),
            _T("Запит до GitHub Releases, без ваших даних"),
        )
        self.chk_updates.toggled.connect(lambda on: settings.update(check_updates=on))
        self._add(c, card, self.chk_updates, "update")
        self.chk_nightly = ToggleRow(
            FIF.DEVELOPER_TOOLS,
            _T("Nightly-збірки"),
            _T("Найсвіжіший код з main; можуть бути нестабільні"),
        )
        self.chk_nightly.toggled.connect(
            lambda on: settings.update(update_channel="nightly" if on else "stable")
        )
        self._add(c, card, self.chk_nightly, "nightly channel")

        card = self._card(c, _T("Мова й система"))
        self.lang_combo = ComboBox()
        self.lang_combo.setMinimumWidth(200)
        for code, name in (
            ("auto", _T("Авто (як у системі)")),
            ("uk", "Українська"),
            ("en", "English"),
        ):
            self.lang_combo.addItem(name, userData=code)
        self.lang_combo.currentIndexChanged.connect(self._on_language)
        self.lang_row = SettingRow(
            FIF.LANGUAGE,
            "Мова / Language",
            _T("Застосовується після перезапуску"),
            self.lang_combo,
        )
        self._add(c, card, self.lang_row, "language english українська")
        self._lang_at_start = i18n.LANG
        self.btn_menu = PushButton("")
        self.btn_menu.clicked.connect(self._toggle_menu_entry)
        menu_row = SettingRow(
            FIF.PIN,
            _T("Ярлик у меню програм"),
            _T("Щоб запускати програму з меню, як інші застосунки"),
            self.btn_menu,
        )
        if desktop_entry.supported():
            self._add(c, card, menu_row, "desktop menu shortcut")
        self._refresh_menu_btn()

        card = self._card(c, _T("Підтримка"))
        b_bug = PushButton(FIF.GITHUB, _T("Повідомити"))
        b_bug.setToolTip(
            _T(
                "Відкриє на GitHub новий issue з версією програми й системою (без ваших даних)"
            )
        )
        b_bug.clicked.connect(self._report_problem)
        self._add(
            c,
            card,
            SettingRow(
                FIF.FEEDBACK,
                _T("Повідомити про проблему"),
                _T(
                    "Новий issue на GitHub з версією програми й системою, без ваших даних"
                ),
                b_bug,
            ),
            "bug issue",
        )
        b_log = PushButton(_T("Відкрити"))
        b_log.clicked.connect(self._open_crash_log)
        self._add(
            c,
            card,
            SettingRow(FIF.DOCUMENT, _T("Журнал збоїв"), "crash.log", b_log),
            "crash log",
        )

        card = self._card(c, _T("Скидання"))
        btn_reset = PushButton(_T("Скинути"))
        btn_reset.clicked.connect(self._reset)
        row = SettingRow(
            FIF.RETURN,
            _T("Скинути до стандартних"),
            _TF("Конфіг: {0}", config_path()),
            btn_reset,
        )
        row.description_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._add(c, card, row, "reset config")

    # ------------------------------------------------------------------ дії
    def _shell(self):
        w = self.window()
        return w if hasattr(w, "open_settings") else None

    def _on_collapsed(self, on):
        win = self._shell()
        if win is not None and hasattr(win, "set_collapsed"):
            win.set_collapsed(bool(on))
        else:
            settings.put(nav_collapsed=bool(on))

    def _open_center(self):
        win = self._shell()
        if win is not None and hasattr(win, "open_notifications"):
            win.open_notifications()

    def _reset(self):
        r = QMessageBox.question(
            self,
            _T("Скинути налаштування"),
            _T("Повернути стандартні тему, кольори, шрифти й параметри сповіщень?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r == QMessageBox.StandardButton.Yes:
            settings.reset()

    def _report_problem(self):
        from core import crash_report

        QDesktopServices.openUrl(QUrl(crash_report.issue_url("", "")))

    def _open_crash_log(self):
        from core.app_paths import data_file

        path = data_file("crash.log")
        if not os.path.exists(path):
            open(path, "a").close()
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _check_updates_now(self):
        w = self.window()
        if hasattr(w, "check_updates"):
            w.check_updates(manual=True)

    def _refresh_menu_btn(self):
        from core import desktop_entry

        self.btn_menu.setText(
            _T("Прибрати") if desktop_entry.installed() else _T("Додати")
        )

    def _toggle_menu_entry(self):
        from core import desktop_entry

        try:
            if desktop_entry.installed():
                desktop_entry.uninstall()
            else:
                path = desktop_entry.install()
                QMessageBox.information(
                    self,
                    _T("Меню програм"),
                    _TF(
                        "Ярлик створено:\n{0}\n\nПрограма з'явиться в меню (іноді — після повторного входу в систему). Якщо перемістите файл програми — натисніть кнопку ще раз.",
                        path,
                    ),
                )
        except OSError as e:
            QMessageBox.warning(self, _T("Меню програм"), _TF("Не вдалося: {0}", e))
        self._refresh_menu_btn()

    def _refresh_security(self):
        avail = secrets_store.available()
        n_plain = profiles_io.plaintext_count()
        self.chk_secure.setChecked(
            bool(settings.get("secure_passwords")) and avail, silent=True
        )
        self.chk_secure.setEnabled(avail)
        if not avail:
            self.secure_badge.set(_T("Сховище недоступне"), "warning")
            self.secure_row.set_description(
                _TF(
                    "{0}. Паролі зберігаються у файлі профілів відкритим текстом{1}.",
                    secrets_store.backend_name(),
                    _TF(" ({0} шт.)", n_plain) if n_plain else "",
                )
            )
        elif n_plain:
            self.secure_badge.set(_TF("Відкритим текстом: {0}", n_plain), "danger")
            self.secure_row.set_description(
                _TF("Сховище: {0}", secrets_store.backend_name())
            )
        else:
            self.secure_badge.set(_T("Усі паролі захищені"), "success")
            self.secure_row.set_description(
                _TF("Сховище: {0}", secrets_store.backend_name())
            )
        self.btn_migrate.setEnabled(avail and n_plain > 0)

    def _on_secure_toggled(self, on):
        if on:
            settings.put(secure_passwords=True)
            n = profiles_io.migrate_plaintext_passwords()
            if n:
                QMessageBox.information(
                    self,
                    _T("Безпека"),
                    _TF("{0} паролів перенесено в системне сховище.", n),
                )
        else:
            r = QMessageBox.question(
                self,
                _T("Вимкнути захист"),
                _T(
                    "Паролі будуть записані у файл профілів ВІДКРИТИМ ТЕКСТОМ.\nПродовжити?"
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                self._refresh_security()
                return
            settings.put(secure_passwords=False)
            profiles_io.save_profiles(profiles_io.load_profiles(force=True))
        self._refresh_security()

    def _migrate_now(self):
        n = profiles_io.migrate_plaintext_passwords()
        QMessageBox.information(self, _T("Безпека"), _TF("Перенесено паролів: {0}", n))
        self._refresh_security()

    def _on_preset(self, idx):
        name = self.preset_combo.itemData(idx)
        if name in CONSOLE_PRESETS:
            settings.apply_preset(name)

    def _on_language(self, _i):
        from core import i18n

        code = self.lang_combo.currentData() or "auto"
        settings.update(language=code)
        changed = i18n.resolve_language(code) != self._lang_at_start
        # обидві мовою, бо користувач міг щойно обрати незнайому йому мову
        self.lang_row.set_description(
            "↻ Перезапустіть програму / Restart the app"
            if changed
            else _T("Застосовується після перезапуску")
        )

    # ------------------------------------------------------------------ стан із налаштувань
    @staticmethod
    def _set_combo(combo, value, fallback=0):
        combo.blockSignals(True)
        i = combo.findData(value)
        combo.setCurrentIndex(i if i >= 0 else fallback)
        combo.blockSignals(False)

    def refresh(self):
        """Перечитати всі елементи з settings (без зворотних записів)."""
        s = settings
        cur_theme = (
            s.get("theme") if s.get("theme") in theme.THEME_CHOICES else "system"
        )
        for mode, tile in self.theme_tiles.items():
            tile.setChecked(mode == cur_theme)
            tile.update()
        acc = str(s.get("accent") or "")
        for b in self.accent_btns:
            b.setChecked(b.color.lower() == acc.lower())
            b.update()
        self.accent_custom.set_color(acc)
        self.collapsed_row.setChecked(bool(s.get("nav_collapsed")), silent=True)
        self._set_combo(self.n_mode, s.get("notify_mode"))
        self._set_combo(self.n_timeout, s.get("notify_timeout"))
        for row, key in (
            (self.n_transient, "notify_transient"),
            (self.n_group, "notify_group"),
            (self.n_usb, "notify_usb"),
            (self.n_hints, "context_hints"),
            (self.chk_updates, "check_updates"),
        ):
            row.setChecked(bool(s.get(key)), silent=True)
        self.chk_nightly.setChecked(s.get("update_channel") == "nightly", silent=True)
        self._set_combo(self.lang_combo, s.get("language") or "auto")
        self._set_combo(
            self.preset_combo, s.get("console_preset"), self.preset_combo.count() - 1
        )
        self.bg_btn.set_color(s.get("console_bg"))
        self.fg_btn.set_color(s.get("console_fg"))
        fam = str(s.get("console_font") or "")
        self.font_combo.blockSignals(True)
        if fam and self.font_combo.findText(fam) < 0:
            self.font_combo.addItem(
                fam
            )  # шрифт з конфігу, якого немає в системі, — щоб не загубити
        self.font_combo.setCurrentIndex(max(0, self.font_combo.findText(fam)))
        self.font_combo.blockSignals(False)
        for spin, key in (
            (self.size_spin, "console_font_size"),
            (self.hold_spin, "hold_seconds"),
        ):
            spin.blockSignals(True)
            spin.setValue(int(s.get(key)))
            spin.blockSignals(False)
        self._render_preview()

    def _render_preview(self):
        bg, fg = settings.get("console_bg"), settings.get("console_fg")
        pal = ansi_console.palette_for(bg)
        fam, size = settings.get("console_font"), int(settings.get("console_font_size"))
        self.preview.setStyleSheet(
            f"QTextEdit {{ background:{bg}; color:{fg}; border:1px solid {color('border')};"
            f" border-radius:{RADIUS['md']}px; padding:10px 12px; font-family:'{fam}',monospace; font-size:{size}px; }}"
        )

        def c(code, text, bold=False):
            return f'<span style="color:{pal[code]};{"font-weight:700;" if bold else ""}">{text}</span>'

        html = _TF(
            "{0}:{1}$ ls -la<br>drwxr-xr-x  2 user user 4096 {2}<br>-rwxr-xr-x  1 user user  512 {3}<br>{4} {5} {6} звичайний текст",
            c(32, "user@raspberrypi", True),
            c(34, "~/projects", True),
            c(34, "boxes", True),
            c(32, "start.sh", True),
            c(31, _T("[ПОМИЛКА]")),
            c(33, _T("[УВАГА]")),
            c(36, _T("[СИСТЕМА]")),
        )
        self.preview.setHtml(html)
