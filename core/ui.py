"""Спільні UI-цеглинки для нових розділів (Serial, інструменти, прошивка)."""
from core.i18n import _T
import html
import time

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QTextCharFormat, QTextCursor, QPalette
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget,
                             QFileDialog, QApplication)
from qfluentwidgets import BodyLabel, CaptionLabel, StrongBodyLabel, SubtitleLabel, TitleLabel

from .app_settings import settings

KIND_COLORS_DARK = {"ok": "#4ade80", "err": "#f87171", "warn": "#fbbf24", "info": "#93c5fd", "dim": "#8b8b8b",
                    "tx": "#38bdf8", "sys": "#c084fc", "debug": "#9ca3af", "rx": None}
KIND_COLORS_LIGHT = {"ok": "#15803d", "err": "#b91c1c", "warn": "#b45309", "info": "#1d4ed8", "dim": "#6b7280",
                     "tx": "#0369a1", "sys": "#7e22ce", "debug": "#6b7280", "rx": None}


def is_dark():
    return settings.get("theme") != "light"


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


def card_qss():
    if is_dark():
        return ("QFrame#card { background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.09);"
                " border-radius: 10px; }")
    return "QFrame#card { background: #ffffff; border: 1px solid rgba(0,0,0,0.10); border-radius: 10px; }"


class Card(QFrame):
    """Картка з необов'язковим заголовком. Вміст — у self.body (QVBoxLayout)."""

    def __init__(self, title=None, subtitle=None, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(card_qss())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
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
                s.setStyleSheet("color: gray;")
                lay.addWidget(s)
        else:
            self.head = None
        self.body = lay
        # метод QObject, а не lambda: PyQt сам від'єднає його, коли картку знищать (lambda лишалась би
        # підключеною і при зміні теми звертались би до видаленого віджета → аварійне завершення)
        settings.changed.connect(self._restyle)

    def _restyle(self):
        self.setStyleSheet(card_qss())


class PageHeader(QWidget):
    def __init__(self, icon, title, subtitle="", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 4)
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
            settings.changed.connect(self._update_badge)
        else:
            ic.setText(icon)
            f = ic.font()
            f.setPointSize(22)
            ic.setFont(f)
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(TitleLabel(title))
        if subtitle:
            s = CaptionLabel(subtitle)
            s.setStyleSheet("color: gray;")
            s.setWordWrap(True)
            col.addWidget(s)
        lay.addLayout(col, 1)
        self.right = QHBoxLayout()
        self.right.setSpacing(8)
        lay.addLayout(self.right)

    def _update_badge(self):
        from .icons import badge_pixmap
        self._badge.setPixmap(badge_pixmap(self._badge_key, 44, is_dark()))


class Chip(QLabel):
    """Невеликий кольоровий «бейдж» стану."""

    def __init__(self, text="", kind="dim"):
        super().__init__(text)
        self.set(text, kind)

    def set(self, text, kind="dim"):
        self.setText(text)
        col = kind_color(kind) or ("#d4d4d4" if is_dark() else "#374151")
        c = QColor(col)
        bg = f"rgba({c.red()},{c.green()},{c.blue()},0.14)"
        self.setStyleSheet(f"QLabel {{ color: {col}; background: {bg}; border: 1px solid rgba({c.red()},{c.green()},"
                           f"{c.blue()},0.35); border-radius: 9px; padding: 2px 9px; font-weight: 600; }}")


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
    line.setStyleSheet("color: rgba(128,128,128,0.35);")
    return line


def field(label, widget, stretch=0):
    """Підпис над полем."""
    box = QVBoxLayout()
    box.setSpacing(3)
    lbl = CaptionLabel(label)
    lbl.setStyleSheet("color: gray;")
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
