import re
from PyQt6.QtGui import QTextCursor, QTextCharFormat, QColor, QFont
from PyQt6.QtCore import Qt
from PyQt6 import sip

# Розпізнає ESC-послідовності виду CSI: \x1b[ <params> <final-letter>
_CSI_RE = re.compile(r'\x1b\[([0-9;?]*)([A-Za-z])')
# OSC-послідовності (напр. встановлення заголовка вікна \x1b]0;title\x07) - просто ковтаємо.
_OSC_RE = re.compile(r'\x1b\][^\x07\x1b]*(\x07|\x1b\\)')

_BASE_COLORS = {
    30: "#2e3436", 31: "#cc0000", 32: "#4e9a06", 33: "#c4a000",
    34: "#3465a4", 35: "#75507b", 36: "#06989a", 37: "#d3d7cf",
    90: "#555753", 91: "#ef2929", 92: "#8ae234", 93: "#fce94f",
    94: "#729fcf", 95: "#ad7fa8", 96: "#34e2e2", 97: "#eeeeec",
}

DEFAULT_FG = "#eeeeec"
_BG = "#300a24"
DEFAULT_BG = None  # прозорий, успадковує фон QTextEdit


def _xterm256_to_hex(n: int) -> str:
    if n < 16:
        return _BASE_COLORS.get(30 + n if n < 8 else 90 + n - 8, DEFAULT_FG)
    if 16 <= n <= 231:
        n -= 16
        r = (n // 36) % 6
        g = (n // 6) % 6
        b = n % 6
        scale = lambda v: 55 + v * 40 if v else 0
        return f"#{scale(r):02x}{scale(g):02x}{scale(b):02x}"
    if 232 <= n <= 255:
        v = 8 + (n - 232) * 10
        return f"#{v:02x}{v:02x}{v:02x}"
    return DEFAULT_FG


class AnsiConsole:
    """Обгортка над QTextEdit, що рендерить сирий байт-потік термінала
    (кольори ANSI SGR, \\r-перезапис рядка, \\b backspace, очищення екрану)
    максимально близько до того, як це показав би справжній термінал Ubuntu."""

    def __init__(self, text_edit):
        self.edit = text_edit
        self._pending = ""  # незавершена ESC-послідовність на межі чанків
        self._reset_state()

    def alive(self) -> bool:
        """QTextEdit ще існує (вкладку могли закрити, а потік — ще прислати рядок)."""
        return self.edit is not None and not sip.isdeleted(self.edit)

    def _reset_state(self):
        self.fg = DEFAULT_FG
        self.bg = DEFAULT_BG
        self.bold = False
        self.underline = False
        self.reverse = False

    def _current_format(self) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fg, bg = self.fg, self.bg
        if self.reverse:
            fg, bg = (bg or _BG), (fg or DEFAULT_FG)
        fmt.setForeground(QColor(fg or DEFAULT_FG))
        if bg:
            fmt.setBackground(QColor(bg))
        if self.bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        if self.underline:
            fmt.setFontUnderline(True)
        return fmt

    def _apply_sgr(self, params: str):
        if params == "":
            codes = [0]
        else:
            codes = [int(p) if p.isdigit() else 0 for p in params.split(";")]

        i = 0
        while i < len(codes):
            code = codes[i]
            if code == 0:
                self._reset_state()
            elif code == 1:
                self.bold = True
            elif code == 2:
                self.bold = False
            elif code == 4:
                self.underline = True
            elif code in (22, 24):
                if code == 22:
                    self.bold = False
                else:
                    self.underline = False
            elif code == 7:
                self.reverse = True
            elif code == 27:
                self.reverse = False
            elif code == 39:
                self.fg = DEFAULT_FG
            elif code == 49:
                self.bg = None
            elif code in _BASE_COLORS:
                self.fg = _BASE_COLORS[code]
            elif 40 <= code <= 47:
                self.bg = _BASE_COLORS.get(code - 10, DEFAULT_FG)
            elif 100 <= code <= 107:
                self.bg = _BASE_COLORS.get(code - 10, DEFAULT_FG)
            elif code == 38 or code == 48:
                target = "fg" if code == 38 else "bg"
                if i + 1 < len(codes) and codes[i + 1] == 5 and i + 2 < len(codes):
                    color = _xterm256_to_hex(codes[i + 2])
                    setattr(self, target, color)
                    i += 2
                elif i + 1 < len(codes) and codes[i + 1] == 2 and i + 4 < len(codes):
                    r, g, b = codes[i + 2], codes[i + 3], codes[i + 4]
                    setattr(self, target, f"#{r:02x}{g:02x}{b:02x}")
                    i += 4
            i += 1

    # ------------------------------------------------------------- writing
    def _cursor_at_end(self) -> QTextCursor:
        cursor = self.edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        return cursor

    def _insert_text(self, text: str):
        if not text:
            return
        cursor = self._cursor_at_end()
        cursor.insertText(text, self._current_format())
        self.edit.setTextCursor(cursor)

    def _clear_current_line(self):
        cursor = self._cursor_at_end()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self.edit.setTextCursor(cursor)

    def _backspace(self):
        cursor = self._cursor_at_end()
        cursor.deletePreviousChar()
        self.edit.setTextCursor(cursor)

    def _handle_csi(self, params: str, final: str):
        if final == "m":
            self._apply_sgr(params)
        elif final in ("J",):
            # Erase screen. 2/3 = увесь екран - найближчий еквівалент "clear".
            if params in ("2", "3", ""):
                self.edit.clear()
        elif final == "K":
            # Erase in line - найпростіший коректний варіант: очистити поточний рядок.
            self._clear_current_line()
        # Курсорні переміщення (A/B/C/D/H/f), збереження позиції (s/u) тощо -
        # свідомо ігноруємо: без повноцінної 2D-моделі екрану чесніше не
        # намагатись імітувати позиціювання курсора, ніж робити це неправильно.

    def feed(self, chunk: str):
        """Додає новий шматок сирого виводу термінала на екран."""
        if not chunk or not self.alive():
            return

        text = self._pending + chunk
        self._pending = ""

        i, n = 0, len(text)
        while i < n:
            ch = text[i]

            if ch == "\x1b":
                m = _CSI_RE.match(text, i)
                if m:
                    self._handle_csi(m.group(1), m.group(2))
                    i = m.end()
                    continue
                m2 = _OSC_RE.match(text, i)
                if m2:
                    i = m2.end()
                    continue
                # Можливо, escape-послідовність обірвана на межі чанків - чекаємо.
                if n - i < 32:
                    self._pending = text[i:]
                    break
                i += 1
                continue

            if ch == "\r":
                if i + 1 < n and text[i + 1] == "\n":
                    i += 1
                    continue
                if i + 1 == n:
                    # \r у самому кінці чанку - можливо, далі йде \n у наступному чанку.
                    self._pending = "\r"
                    break
                self._clear_current_line()
                i += 1
                continue

            if ch == "\n":
                self._insert_text("\n")
                i += 1
                continue

            if ch == "\b":
                self._backspace()
                i += 1
                continue

            j = i
            while j < n and text[j] not in ("\x1b", "\r", "\n", "\b"):
                j += 1
            self._insert_text(text[i:j])
            i = j

        self._scroll_to_bottom()

    def write_system_line(self, text: str, color: str = None, bold: bool = True):
        """Для власних службових повідомлень менеджера ([СИСТЕМА]/[ПОМИЛКА]/...),
        а не сирого виводу термінала - завжди на новому рядку."""
        if not self.alive():
            return
        cursor = self._cursor_at_end()
        if not self.edit.document().isEmpty():
            cursor.insertText("\n")

        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color or DEFAULT_FG))
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        cursor.insertText(text, fmt)
        self.edit.setTextCursor(cursor)
        self._scroll_to_bottom()

    def _scroll_to_bottom(self):
        sb = self.edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    def clear(self):
        if self.alive():
            self.edit.clear()
        self._reset_state()
        self._pending = ""


_DARK_COLORS = dict(_BASE_COLORS)
_LIGHT_COLORS = {
    30: "#2e3436", 31: "#c00000", 32: "#2d7a00", 33: "#8a6d00",
    34: "#1f4e9c", 35: "#6a3d73", 36: "#047a7c", 37: "#555753",
    90: "#555753", 91: "#d22d2d", 92: "#3a8f00", 93: "#a07f00",
    94: "#2a63c4", 95: "#8a52a0", 96: "#0a8f92", 97: "#000000",
}


def palette_for(bg_hex):
    return _LIGHT_COLORS if QColor(bg_hex).lightness() > 140 else _DARK_COLORS


def set_theme_colors(fg, bg):
    """Застосовує кольори консолі глобально (текст за замовчуванням + ANSI-палітра під фон)."""
    global DEFAULT_FG, _BG
    DEFAULT_FG = fg
    _BG = bg
    _BASE_COLORS.clear()
    _BASE_COLORS.update(palette_for(bg))
