"""Спільні UI-цеглинки для всіх розділів: картки, заголовки сторінок, бейджі стану, рядки налаштувань у стилі
Windows 11, порожні стани, перемикач теми. Кольори — лише з дизайн-токенів core/theme.py."""
import html
import time

from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QPainter,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    PrimaryPushButton,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
    TransparentPushButton,
)
from qfluentwidgets import FluentIcon as FIF

from core.i18n import _T

from . import theme
from .app_settings import settings
from .theme import FONT_PX, RADIUS, color, rgba

KIND_COLORS_DARK = {"ok": "#4ade80", "err": "#f87171", "warn": "#fbbf24", "info": "#93c5fd", "dim": "#8b8b8b",
                    "tx": "#38bdf8", "sys": "#c084fc", "debug": "#9ca3af", "rx": None}
KIND_COLORS_LIGHT = {"ok": "#15803d", "err": "#b91c1c", "warn": "#b45309", "info": "#1d4ed8", "dim": "#6b7280",
                     "tx": "#0369a1", "sys": "#7e22ce", "debug": "#6b7280", "rx": None}

# назви станів Chip / kind_color → семантичні токени StatusBadge
BADGE_KINDS = {"ok": "success", "err": "danger", "warn": "warning", "dim": "neutral", "error": "danger",
               "success": "success", "warning": "warning", "danger": "danger", "info": "info", "neutral": "neutral",
               "accent": "accent"}


def is_dark():
    """Чи активна темна тема (вибір "system" вирішується за схемою ОС)."""
    return theme.is_dark()


def kind_color(kind):
    table = KIND_COLORS_DARK if is_dark() else KIND_COLORS_LIGHT
    if kind == "tx":
        return settings.get("accent") if not is_dark() else table["tx"]
    return table.get(kind)


def mono_font(size=None):
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    for fam in ("JetBrains Mono", "Cascadia Mono", "Ubuntu Mono", "DejaVu Sans Mono", "Consolas", "Menlo"):
        if fam in QFontDatabase.families():
            f = QFont(fam)
            break
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPointSizeF(size or 10.5)
    return f


def set_secondary(label):
    """Другорядний (приглушений) колір тексту Fluent-мітки (CaptionLabel, BodyLabel…); qfluentwidgets сам
    перефарбовує її при зміні теми. Повертає ту саму мітку."""
    label.setTextColor(QColor(theme.tok(False)["text_secondary"]), QColor(theme.tok(True)["text_secondary"]))
    return label


def set_font_px(widget, px, weight=None):
    """Розмір шрифту в пікселях зі шкали FONT_PX (і, за потреби, жирність QFont.Weight)."""
    f = widget.font()
    f.setPixelSize(px)
    if weight is not None:
        f.setWeight(weight)
    widget.setFont(f)
    return widget


def theme_changed(widget, extra=None):
    """True, якщо тема чи акцент (і extra) змінились з попереднього виклику для цього віджета; запам'ятовує новий стан.
    Потрібна, бо settings.changed приходить при зміні БУДЬ-якого ключа — без перевірки віджети перефарбовувались би
    щоразу."""
    sig = (theme.signature(), extra)
    if getattr(widget, "_theme_sig", None) == sig:
        return False
    widget._theme_sig = sig
    return True


def icon_pixmap(fluent_icon, size=20, col=None):
    """FluentIcon → QPixmap заданого розміру й кольору (за замовчуванням — колір тексту).
    Готовий QIcon повертається як є, без перефарбування (col ігнорується)."""
    if isinstance(fluent_icon, QIcon):
        return fluent_icon.pixmap(QSize(size, size))
    col = QColor(col or color("text"))
    dpr = 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    fluent_icon.icon(color=col).paint(p, 0, 0, size, size)
    p.end()
    return pm


def card_qss():
    t = theme.tok()
    return (f"QFrame#card {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}")


class Card(QFrame):
    """Картка з необов'язковим заголовком. Вміст — у self.body (QVBoxLayout)."""

    def __init__(self, title=None, subtitle=None, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(card_qss())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        if title:
            head = QHBoxLayout()
            t = StrongBodyLabel(title)
            head.addWidget(t)
            head.addStretch(1)
            self.head = head
            lay.addLayout(head)
            if subtitle:
                s = CaptionLabel(subtitle)
                s.setWordWrap(True)
                set_secondary(s)
                lay.addWidget(s)
        else:
            self.head = None
        self.body = lay
        # метод QObject, а не lambda: PyQt сам від'єднає його, коли картку знищать (lambda лишалась би
        # підключеною і при зміні теми звертались би до видаленого віджета → аварійне завершення)
        theme_changed(self)
        settings.changed.connect(self._restyle)

    def _restyle(self):
        if theme_changed(self):
            self.setStyleSheet(card_qss())


class PageHeader(QWidget):
    """Заголовок сторінки: бейдж розділу, назва, підзаголовок; праворуч — дії (self.right)."""

    def __init__(self, icon, title, subtitle="", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 6)
        lay.setSpacing(14)
        from .icons import EMOJI_TO_KEY, badge_pixmap
        key = EMOJI_TO_KEY.get(icon.replace("\ufe0f", ""))
        ic = QLabel()
        if key:
            # векторна Fluent-іконка розділу в тонованому бейджі — однаково на всіх сторінках і в навігації
            self._badge_key = key
            self._badge = ic
            ic.setPixmap(badge_pixmap(key, 44, is_dark()))
            ic.setFixedSize(44, 44)
            theme_changed(self)
            settings.changed.connect(self._update_badge)
        else:
            ic.setText(icon)
            f = ic.font()
            f.setPointSize(22)
            ic.setFont(f)
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(set_font_px(TitleLabel(title), FONT_PX["title"], QFont.Weight.DemiBold))
        if subtitle:
            s = CaptionLabel(subtitle)
            set_secondary(s)
            s.setWordWrap(True)
            col.addWidget(s)
        lay.addLayout(col, 1)
        self.right = QHBoxLayout()
        self.right.setSpacing(8)
        lay.addLayout(self.right)

    def _update_badge(self):
        from .icons import badge_pixmap
        if not theme_changed(self):
            return
        self._badge.setPixmap(badge_pixmap(self._badge_key, 44, is_dark()))


class Chip(QLabel):
    """Невеликий кольоровий «бейдж» стану."""

    def __init__(self, text="", kind="dim"):
        super().__init__(text)
        self.set(text, kind)
        theme_changed(self)
        settings.changed.connect(self._restyle)

    def set(self, text, kind="dim"):
        self.setText(text)
        self._kind = kind
        col = kind_color(kind) or color("neutral")
        self.setStyleSheet(f"QLabel {{ color: {col}; background: {rgba(col, 0.14)}; border: 1px solid "
                           f"{rgba(col, 0.32)}; border-radius: 10px; padding: 2px 10px; font-weight: 600; }}")

    def _restyle(self):
        if theme_changed(self):
            self.set(self.text(), self._kind)


class StatusBadge(QLabel):
    """Бейдж стану з крапкою: kind = success | warning | danger | info | neutral | accent
    (приймає й старі назви Chip: ok / err / warn / dim). Сам перефарбовується при зміні теми."""

    def __init__(self, text="", kind="neutral", dot=True, parent=None):
        super().__init__(parent)
        self._dot = dot
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set(text, kind)
        settings.changed.connect(self._restyle)

    def set(self, text, kind="neutral"):
        """Змінити текст і вид бейджа."""
        self._text, self._kind = text, BADGE_KINDS.get(kind, "neutral")
        self._restyle(force=True)

    def kind(self):
        return self._kind

    def _restyle(self, force=False):
        if not theme_changed(self) and not force:
            return
        t = theme.tok()
        name = self._kind
        fg = t["accent_text"] if name == "accent" else t[name]
        bg = t["accent_soft"] if name == "accent" else t[f"{name}_soft"]
        if self._dot:
            # крапка — rich text, тому сам текст екрануємо (імена хостів, «<unknown>», «&»)
            self.setTextFormat(Qt.TextFormat.RichText)
            self.setText(f"<span style='color:{fg}'>●</span>&nbsp;&nbsp;{html.escape(self._text)}")
        else:
            self.setTextFormat(Qt.TextFormat.PlainText)
            self.setText(self._text)
        self.setStyleSheet(f"QLabel {{ color: {fg}; background: {bg}; border-radius: 11px; padding: 3px 10px;"
                           f" font-size: {FONT_PX['caption']}px; font-weight: 600; }}")


class SectionTitle(QWidget):
    """Заголовок групи над картками: назва, необов'язкова примітка і посилання-дія праворуч (сигнал action_clicked)."""
    action_clicked = pyqtSignal()

    def __init__(self, text, note="", action_text="", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 8, 2, 2)
        lay.setSpacing(8)
        self.title = set_font_px(StrongBodyLabel(text), FONT_PX["body_strong"], QFont.Weight.DemiBold)
        lay.addWidget(self.title, 0, Qt.AlignmentFlag.AlignVCenter)
        self.note = set_secondary(CaptionLabel(note))
        self.note.setVisible(bool(note))
        lay.addWidget(self.note, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        self.action = None
        if action_text:
            self.action = TransparentPushButton(action_text)
            self.action.clicked.connect(self.action_clicked.emit)
            lay.addWidget(self.action)

    def set_note(self, text):
        self.note.setText(text)
        self.note.setVisible(bool(text))


class SettingRow(QFrame):
    """Рядок налаштування у стилі Windows 11: іконка, назва, опис і елемент керування праворуч.

    icon — FluentIcon/QIcon або None; control — будь-який віджет (кнопка, ComboBox, SwitchButton…), можна додати
    ще кілька через add_control(). Зазвичай рядки збирають у SettingsCard."""

    def __init__(self, icon=None, title="", description="", control=None, parent=None):
        super().__init__(parent)
        self.setObjectName("settingrow")
        self.setMinimumHeight(60)
        self._icon = icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(14)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(20, 20)
        self.icon_label.setVisible(icon is not None)
        lay.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title_label = BodyLabel(title)
        col.addWidget(self.title_label)
        self.description_label = set_secondary(CaptionLabel(description))
        self.description_label.setWordWrap(True)
        self.description_label.setVisible(bool(description))
        col.addWidget(self.description_label)
        lay.addLayout(col, 1)
        self.controls = QHBoxLayout()
        self.controls.setSpacing(8)
        lay.addLayout(self.controls)
        if control is not None:
            self.add_control(control)
        self._restyle()
        settings.changed.connect(self._restyle)

    def add_control(self, widget):
        """Додати елемент керування праворуч (у порядку додавання)."""
        self.controls.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return widget

    def set_description(self, text):
        self.description_label.setText(text)
        self.description_label.setVisible(bool(text))

    def set_icon(self, icon):
        self._icon = icon
        self.icon_label.setVisible(icon is not None)
        self._restyle(force=True)

    def _restyle(self, force=False):
        if not theme_changed(self) and not force:
            return
        if self._icon is not None:
            self.icon_label.setPixmap(icon_pixmap(self._icon, 20))
        self.setStyleSheet(f"QFrame#settingrow {{ background: transparent; border: none; }}"
                           f"QFrame#settingrow:hover {{ background: {color('hover')}; }}")


class ToggleRow(SettingRow):
    """SettingRow з перемикачем (qfluentwidgets SwitchButton) праворуч. Сигнал toggled(bool)."""
    toggled = pyqtSignal(bool)

    def __init__(self, icon=None, title="", description="", checked=False, parent=None):
        self.switch = SwitchButton()
        self.switch.setOnText(_T("Увімк."))
        self.switch.setOffText(_T("Вимк."))
        self.switch.setChecked(bool(checked))
        super().__init__(icon, title, description, self.switch, parent)
        self.switch.checkedChanged.connect(self.toggled.emit)

    def isChecked(self):
        return self.switch.isChecked()

    def setChecked(self, on, silent=False):
        """Встановити стан; silent=True — без сигналу toggled (для заповнення з налаштувань)."""
        self.switch.blockSignals(silent)
        self.switch.setChecked(bool(on))
        self.switch.blockSignals(False)


class SettingsCard(QWidget):
    """Група рядків налаштувань: необов'язковий заголовок над карткою і картка з рядками, розділеними тонкою лінією.

    add_row(row) додає SettingRow/ToggleRow або будь-який віджет і повертає його."""

    def __init__(self, title="", description="", parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        self.header = SectionTitle(title, description) if title else None
        if self.header is not None:
            outer.addWidget(self.header)
        self.card = QFrame()
        self.card.setObjectName("settingscard")
        self.rows = QVBoxLayout(self.card)
        self.rows.setContentsMargins(1, 1, 1, 1)
        self.rows.setSpacing(0)
        outer.addWidget(self.card)
        self._count = 0
        self._restyle()
        settings.changed.connect(self._restyle)

    def add_row(self, row):
        if self._count:
            line = QFrame()
            line.setObjectName("settingsdivider")
            line.setFixedHeight(1)
            self.rows.addWidget(line)
        self.rows.addWidget(row)
        self._count += 1
        return row

    def _restyle(self):
        if not theme_changed(self):
            return
        t = theme.tok()
        self.card.setStyleSheet(
            f"QFrame#settingscard {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QFrame#settingsdivider {{ background: {t['divider']}; border: none; margin: 0 16px; }}"
            f"QFrame#settingrow {{ border-radius: {RADIUS['lg'] - 1}px; }}")


class EmptyState(QWidget):
    """Порожній стан: іконка в колі, заголовок, підказка й необов'язкова основна кнопка (сигнал action_clicked)."""
    action_clicked = pyqtSignal()

    def __init__(self, icon=FIF.INFO, title="", hint="", action_text="", parent=None):
        super().__init__(parent)
        self._icon = icon
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(8)
        lay.addStretch(1)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(56, 56)
        lay.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(4)
        self.title_label = set_font_px(SubtitleLabel(title), FONT_PX["subtitle"], QFont.Weight.DemiBold)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.hint_label = set_secondary(BodyLabel(hint))
        self.hint_label.setWordWrap(True)
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setVisible(bool(hint))
        lay.addWidget(self.hint_label)
        self.button = None
        if action_text:
            lay.addSpacing(6)
            self.button = PrimaryPushButton(action_text)
            self.button.clicked.connect(self.action_clicked.emit)
            lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)
        self._restyle()
        settings.changed.connect(self._restyle)

    def _restyle(self):
        if not theme_changed(self):
            return
        t = theme.tok()
        size = 56
        dpr = 2
        pm = QPixmap(QSize(size * dpr, size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor("accent_soft"))
        p.drawEllipse(QRectF(0, 0, size, size))
        pad = 16
        # готовий QIcon малюємо як є, FluentIcon — тонуємо акцентом
        icon = self._icon if isinstance(self._icon, QIcon) else self._icon.icon(color=QColor(t["accent_text"]))
        icon.paint(p, pad, pad, size - 2 * pad, size - 2 * pad)
        p.end()
        self.icon_label.setPixmap(pm)


class ThemeToggle(QFrame):
    """Сегментний перемикач теми: системна / світла / темна. Пише settings.theme і стежить за зовнішніми змінами.
    set_compact(True) — одна кнопка, що перемикає по колу (для згорнутої бічної панелі)."""

    CHOICES = (("system", FIF.CONSTRACT), ("light", FIF.BRIGHTNESS), ("dark", FIF.QUIET_HOURS))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("themetoggle")
        tips = {"system": _T("Як у системі"), "light": _T("Світла тема"), "dark": _T("Темна тема")}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.buttons = {}
        for name, _ic in self.CHOICES:
            b = QToolButton()
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tips[name])
            b.setIconSize(QSize(16, 16))
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(28)
            b.clicked.connect(lambda _=False, n=name: self._pick(n))
            lay.addWidget(b)
            self.buttons[name] = b
        self._compact = False
        self._restyle()
        settings.changed.connect(self._restyle)

    def current(self):
        value = settings.get("theme")
        return value if value in theme.THEME_CHOICES else "system"

    def _pick(self, name):
        if self._compact:
            order = [n for n, _ic in self.CHOICES]
            name = order[(order.index(self.current()) + 1) % len(order)]
        settings.update(theme=name)
        self._restyle(force=True)        # клік по вже вибраній кнопці зняв би з неї позначку — повертаємо

    def set_compact(self, compact):
        self._compact = compact
        self._restyle()

    def _restyle(self, force=False):
        if not theme_changed(self, (self.current(), self._compact)) and not force:
            return
        t = theme.tok()
        cur = self.current()
        for name, ic in self.CHOICES:
            b = self.buttons[name]
            b.setChecked(name == cur)
            b.setVisible(not self._compact or name == cur)
            b.setIcon(ic.icon(color=QColor(t["text"] if name == cur else t["text_secondary"])))
        self.setStyleSheet(
            f"QFrame#themetoggle {{ background: {t['hover']}; border-radius: {RADIUS['md'] + 2}px; }}"
            f"QFrame#themetoggle QToolButton {{ border: none; border-radius: {RADIUS['md']}px; background: transparent; }}"
            f"QFrame#themetoggle QToolButton:hover {{ background: {t['hover']}; }}"
            f"QFrame#themetoggle QToolButton:checked {{ background: {t['surface']}; border: 1px solid {t['border']}; }}")


class LogView(QPlainTextEdit):
    """Лог з кольоровими рядками і часом (для прошивки та інструментів)."""

    def __init__(self, max_lines=8000, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(mono_font(10))
        self.setMaximumBlockCount(max_lines)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._progress_block = None

    def log(self, text, kind="rx", stamp=True):
        cur = self.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        if not self.document().isEmpty():
            cur.insertBlock()
        if stamp:
            f = QTextCharFormat()
            f.setForeground(QColor(kind_color("dim")))
            cur.insertText(time.strftime("%H:%M:%S  "), f)
        f = QTextCharFormat()
        col = kind_color(kind)
        if col:
            f.setForeground(QColor(col))
        cur.insertText(str(text), f)
        self._progress_block = None
        from core import hints
        hints.check(text)
        self.setTextCursor(cur)
        self.ensureCursorVisible()

    def progress(self, text):
        """Оновлювати один і той самий рядок (прогрес) замість додавання нових."""
        doc = self.document()
        cur = self.textCursor()
        if self._progress_block is not None and self._progress_block == doc.blockCount():
            cur.movePosition(QTextCursor.MoveOperation.End)
            cur.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cur.removeSelectedText()
            f = QTextCharFormat()
            f.setForeground(QColor(kind_color("info")))
            cur.insertText(text, f)
        else:
            self.log(text, "info", stamp=False)
            self._progress_block = doc.blockCount()
        self.ensureCursorVisible()

    def save_dialog(self, parent=None, default="log.txt"):
        path, _ = QFileDialog.getSaveFileName(parent or self, _T("Зберегти лог"), default, _T("Текст (*.txt *.log);;Усі (*)"))
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.toPlainText())
        return path


def h_line():
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color: {color('border')};")
    return line


def field(label, widget, stretch=0):
    """Підпис над полем."""
    box = QVBoxLayout()
    box.setSpacing(3)
    lbl = set_secondary(CaptionLabel(label))
    box.addWidget(lbl)
    if isinstance(widget, QWidget):
        box.addWidget(widget)
    else:
        box.addLayout(widget)
    return box


def copy_text(text):
    QApplication.clipboard().setText(text)


def human_size(n):
    for unit in (_T("Б"), _T("КБ"), _T("МБ"), _T("ГБ")):
        if abs(n) < 1024 or unit == _T("ГБ"):
            return f"{n:.0f} {unit}" if unit == _T("Б") else f"{n:.1f} {unit}"
        n /= 1024.0


def parse_int(text, default=None):
    """'0x08000000', '0b101', '1234', '64K', '4M' → int."""
    s = (text or "").strip().replace("_", "").replace(" ", "")
    if not s:
        return default
    mult = 1
    if s[-1:].upper() in ("K", "M") and not s.lower().startswith("0x"):
        mult = 1024 if s[-1].upper() == "K" else 1024 * 1024
        s = s[:-1]
    try:
        return int(s, 0) * mult
    except ValueError:
        try:
            return int(float(s) * mult)
        except ValueError:
            return default


def parse_hex_bytes(text):
    """'DE AD be ef', 'DEADBEEF', '0xDE,0xAD', 'de:ad' → bytes. ValueError при помилці."""
    s = (text or "").strip()
    for sep in (",", ":", ";", "-", "\n", "\t", "\r"):
        s = s.replace(sep, " ")
    parts = []
    for tok in s.split():
        t = tok[2:] if tok.lower().startswith("0x") else tok
        if len(t) % 2:
            t = "0" + t
        parts.append(t)
    return bytes.fromhex("".join(parts))


def escape_text_to_bytes(text):
    """Текст з C-escape (\\n \\r \\t \\xNN \\0 \\\\) → bytes (UTF-8)."""
    out = bytearray()
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            n = text[i + 1]
            simple = {"n": 10, "r": 13, "t": 9, "0": 0, "\\": 92, "e": 27, "a": 7, "b": 8}
            if n in simple:
                out.append(simple[n])
                i += 2
                continue
            if n == "x" and i + 3 < len(text) + 0:
                try:
                    out.append(int(text[i + 2:i + 4], 16))
                    i += 4
                    continue
                except ValueError:
                    pass
        out += ch.encode("utf-8")
        i += 1
    return bytes(out)


def theme_icon(fluent_icon):
    """FluentIcon → QIcon, що перемальовується в кольорі поточної теми (для вкладок QTabWidget, пунктів меню,
    QListWidget), — без ручного оновлення при перемиканні світла/темна."""
    from qfluentwidgets.common.icon import FluentIconEngine
    return QIcon(FluentIconEngine(fluent_icon))


def set_kind_color(label, kind):
    """Колір тексту Fluent-мітки (CaptionLabel, BodyLabel…) за станом логу: ok | err | warn | info | dim…
    Варіанти для світлої й темної теми задаються одразу — мітка перефарбовується сама. Невідомий стан /
    None → другорядний колір тексту. Повертає ту саму мітку."""
    light, dark = KIND_COLORS_LIGHT.get(kind), KIND_COLORS_DARK.get(kind)
    if not light or not dark:
        return set_secondary(label)
    label.setTextColor(QColor(light), QColor(dark))
    return label
