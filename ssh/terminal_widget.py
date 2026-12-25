"""Повноцінний інтерактивний термінал (як у Ubuntu) для програм, яким потрібен
посимвольний ввід і повноекранний рендер: nano, vim, htop, top, less, man, sudo nano ...

Використовує емулятор VT100/xterm `pyte` для розбору потоку та власне
малювання сітки символів через QPainter з палітрою Ubuntu (Tango).
"""
from core.i18n import _T, _TF
import sys
import time
import threading

import pyte
from collections import deque
from pyte.screens import Margins
from PyQt6.QtCore import Qt, QEvent, QTimer, QThread, pyqtSignal, QRect, QRectF, QPointF
from PyQt6.QtGui import QPainter, QColor, QFont, QFontMetrics, QFontMetricsF, QFontDatabase, QGuiApplication
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QWidget, QLabel, QHBoxLayout, QMenu
from PyQt6.QtGui import QAction

from core.app_settings import settings
from core.theme import is_dark, mix, tok
from . import ansi_console as _ac
from .term_rules_view import TermRules

UBUNTU_BG = "#300a24"   # залишено для сумісності; реальні кольори беруться з налаштувань
UBUNTU_FG = "#eeeeec"


def _bg():
    return settings.get("console_bg")


def _fg():
    return settings.get("console_fg")


_NAME_TO_ANSI = {"black": 30, "red": 31, "green": 32, "brown": 33, "yellow": 33, "blue": 34,
                 "magenta": 35, "cyan": 36, "white": 37, "brightblack": 90, "brightred": 91,
                 "brightgreen": 92, "brightbrown": 93, "brightyellow": 93, "brightblue": 94,
                 "brightmagenta": 95, "brightcyan": 96, "brightwhite": 97}


class _Pal:
    def __contains__(self, k):
        return k in _NAME_TO_ANSI

    def get(self, k, default=None):
        code = _NAME_TO_ANSI.get(k)
        return _ac._BASE_COLORS.get(code, default) if code else default

    def __getitem__(self, k):
        return self.get(k)


_PALETTE = _Pal()


IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

# Фізична клавіша -> латинська літера для української/російської розкладок (Ctrl+С = Ctrl+C тощо)
_CYR_TO_LAT = {
    "й": "q", "ц": "w", "у": "e", "к": "r", "е": "t", "н": "y", "г": "u", "ш": "i", "щ": "o",
    "з": "p", "ф": "a", "і": "s", "ы": "s", "в": "d", "а": "f", "п": "g", "р": "h", "о": "j",
    "л": "k", "д": "l", "я": "z", "ч": "x", "с": "c", "м": "v", "и": "b", "т": "n", "ь": "m",
}


def ctrl_letter(e):
    """Латинська літера (a–z) клавіші для Ctrl-комбінацій НЕЗАЛЕЖНО від розкладки.
    Без цього Ctrl+C у терміналі не працює при активній українській розкладці."""
    k = int(e.key())
    if 0x41 <= k <= 0x5A:
        return chr(k + 32)
    if IS_WIN:
        try:
            vk = int(e.nativeVirtualKey())
            if 0x41 <= vk <= 0x5A:
                return chr(vk + 32)
        except Exception:
            pass
    t = e.text()
    if t and len(t) == 1:
        o = ord(t)
        if 1 <= o <= 26:
            return chr(o + 96)
        low = t.lower()
        if low in _CYR_TO_LAT:
            return _CYR_TO_LAT[low]
        if "a" <= low <= "z":
            return low
    # Qt для кириличних клавіш повертає key() = код Unicode літери
    if 0x430 <= k <= 0x44F or k in (0x456, 0x457, 0x454, 0x491, 0x44B):
        return _CYR_TO_LAT.get(chr(k), None)
    if 0x410 <= k <= 0x42F:
        return _CYR_TO_LAT.get(chr(k).lower(), None)
    return None


def _color(name, default):
    if not name or name == "default":
        return default
    if name in _PALETTE:
        return _PALETTE[name]
    if len(name) == 6:
        try:
            int(name, 16)
            return "#" + name
        except ValueError:
            pass
    return default


def pick_mono_font(size=11, pixel=False) -> QFont:
    families = set(QFontDatabase.families())
    pref = settings.get("console_font")
    for fam in ((pref,) if pref else ()) + ("Ubuntu Mono", "DejaVu Sans Mono", "Cascadia Mono", "Consolas",
                                            "SF Mono", "Menlo", "Monaco", "Liberation Mono", "Noto Sans Mono",
                                            "Courier New"):
        if fam in families:
            f = QFont(fam)
            break
    else:
        f = QFont("monospace")
        f.setStyleHint(QFont.StyleHint.Monospace)
    if pixel:
        f.setPixelSize(int(size))
    else:
        f.setPointSize(int(size))
    f.setFixedPitch(True)
    f.setKerning(False)
    return f


class _ReaderThread(QThread):
    data = pyqtSignal(bytes)
    closed = pyqtSignal(int)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ch = self.channel
        ch.settimeout(0.2)
        import socket
        while not self._stop:
            try:
                chunk = ch.recv(65536)
                if chunk:
                    self.data.emit(chunk)
                    continue
                # пустий chunk = EOF
                break
            except socket.timeout:
                if ch.closed or (ch.exit_status_ready() and not ch.recv_ready()):
                    break
                continue
            except Exception:
                break
        code = -1
        try:
            deadline = time.time() + 2.0
            while not ch.exit_status_ready() and time.time() < deadline:
                time.sleep(0.05)
            if ch.exit_status_ready():
                code = ch.recv_exit_status()
        except Exception:
            pass
        self.closed.emit(code)


class ScrollScreen(pyte.Screen):
    """pyte-екран із буфером прокрутки (scrollback) та підтримкою альтернативного екрана
    (?1049/?47) — як у xterm: nano/vim/less малюють на окремому екрані й після виходу
    повертають попередній вміст терміналу."""
    MAX_SCROLLBACK = 5000

    def __init__(self, cols, rows):
        super().__init__(cols, rows)
        self.scrollback = deque(maxlen=self.MAX_SCROLLBACK)
        self.alt_active = False
        self._saved_main = None
        # скільки рядків уже випало з початку прокрутки: номер рядка «назавжди» = dropped + абсолютний рядок
        self.dropped = 0

    def index(self):
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom and top == 0 and not self.alt_active:
            row = self.buffer.get(0)
            if len(self.scrollback) == self.scrollback.maxlen:
                self.dropped += 1
            self.scrollback.append(dict(row) if row else {})
        super().index()

    def set_mode(self, *modes, **kwargs):
        if kwargs.get("private") and not self.alt_active and any(m in (47, 1047, 1049) for m in modes):
            self._enter_alt()
        super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes, **kwargs):
        if kwargs.get("private") and self.alt_active and any(m in (47, 1047, 1049) for m in modes):
            self._leave_alt()
        super().reset_mode(*modes, **kwargs)

    def _enter_alt(self):
        self._saved_main = ({y: dict(r) for y, r in self.buffer.items()},
                            self.cursor.x, self.cursor.y, self.cursor.attrs, self.margins)
        self.alt_active = True
        self.erase_in_display(2)
        self.cursor_position()

    def _leave_alt(self):
        saved = self._saved_main
        self.alt_active = False
        if not saved:
            return
        rows, cx, cy, attrs, margins = saved
        self.buffer.clear()
        for y, r in rows.items():
            row = self.buffer[y]
            for x, c in r.items():
                row[x] = c
        self.cursor.x, self.cursor.y, self.cursor.attrs = cx, cy, attrs
        self.margins = margins
        self.dirty.update(range(self.lines))
        self._saved_main = None


class TerminalView(QWidget):
    """Справжній термінал: сітка символів, scrollback, виділення мишею, вставка,
    повна обробка клавіатури (стрілки, Ctrl+..., F-клавіші, Tab-доповнення тощо)."""
    resized = pyqtSignal(int, int)  # cols, rows
    send_bytes = pyqtSignal(bytes)
    app_shortcut = pyqtSignal(str)
    rule_notify = pyqtSignal(str, str, str)   # заголовок, текст, вид — сповіщення тригера
    markers_changed = pyqtSignal()

    MAX_MARKERS = 500
    MARK_FLASH_MS = 1200

    def __init__(self, cols=100, rows=30, font_size=None, parent=None, live_rules=True):
        super().__init__(parent)
        self.profile_name_cb = None        # () -> назва профілю: правила профілю й заголовок сповіщень
        self.connected_cb = None           # () -> чи жива сесія: команди тригерів не йдуть у закрите з'єднання
        self.markers = []                  # [{"g": dropped + рядок, "label": str, "ts": float}]
        self._flash_g = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self._font_size = font_size
        self._init_font()
        self.screen = ScrollScreen(cols, rows)
        self.stream = pyte.ByteStream(self.screen)
        self._offset = 0
        self._sel_a = None
        self._sel_b = None
        self._selecting = False
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._flush)
        self._timer.start()
        self.setMinimumSize(int(self.cw * 20), self.ch * 5)
        self.rules = TermRules(self, live=live_rules)

    # ------------------------------------------------------------- шрифт
    def _init_font(self):
        size = self._font_size
        if size is None:
            size = max(8, int(settings.get("console_font_size")))
        self.font_ = pick_mono_font(size, pixel=True)
        self.font_bold = QFont(self.font_)
        self.font_bold.setBold(True)
        # Метрики — ДРОБОВІ: цілий horizontalAdvance накопичує похибку на довгих рядках,
        # і курсор/виділення "з'їжджають" відносно тексту. Тому кожен символ малюємо
        # у власній комірці сітки (x * cw), а не суцільним рядком.
        fm = QFontMetricsF(self.font_)
        self.cw = max(1.0, fm.horizontalAdvance("M"))
        self.ch = max(1, int(fm.height() + 0.999))
        self.ascent = fm.ascent()

    def apply_settings(self):
        self._init_font()
        self.setMinimumSize(int(self.cw * 20), self.ch * 5)
        self._relayout()
        self.update()

    # --------------------------------------------------------- дані/екран
    def feed(self, data: bytes):
        before = len(self.screen.scrollback)
        alt_before = self.screen.alt_active
        self.stream.feed(data)
        self.rules.on_output(data, alt_before or self.screen.alt_active)
        grown = len(self.screen.scrollback) - before
        if self._offset > 0 and grown > 0:
            self._offset = min(self._offset + grown, len(self.screen.scrollback))
        if self._sel_a is not None and not self._selecting:
            lo = min(self._sel_a[0], self._sel_b[0]) if self._sel_b else self._sel_a[0]
            hi = max(self._sel_a[0], self._sel_b[0]) if self._sel_b else self._sel_a[0]
            if hi >= before or self.screen.alt_active:
                self._clear_sel()
        self._dirty = True

    def reset(self):
        self.screen.reset()
        self.screen.scrollback.clear()
        self.screen.alt_active = False
        self.screen.dropped = 0
        self._offset = 0
        self._clear_sel()
        self.rules.reset()
        self.clear_markers()
        self._dirty = True

    def clear_scrollback(self):
        self.screen.dropped += len(self.screen.scrollback)
        self.screen.scrollback.clear()
        self._offset = 0
        self._clear_sel()
        self._prune_markers()
        self.update()

    # ---------------------------------------------------------------- позначки
    def marker_rows(self):
        """[(абсолютний рядок, позначка)] для позначок, що ще є в прокрутці / на екрані (від старих до нових)."""
        base = self.screen.dropped
        total = self._abs_total()
        return [(m["g"] - base, m) for m in self.markers if 0 <= m["g"] - base < total]

    def add_marker(self, absrow, label=""):
        absrow = max(0, min(self._abs_total() - 1, int(absrow)))
        g = self.screen.dropped + absrow
        if any(m["g"] == g for m in self.markers):
            return
        self.markers.append({"g": g, "label": str(label), "ts": time.time()})
        self.markers.sort(key=lambda m: m["g"])
        del self.markers[:-self.MAX_MARKERS]
        self.markers_changed.emit()
        self._dirty = True

    def add_marker_for(self, line, lines_after, partial, label=""):
        """Позначка для рядка, щойно знайденого тригером. Рядок оцінюємо від курсора (pyte уже отримав пакет),
        а потім уточнюємо пошуком тексту вище — довгі рядки займають кілька рядків екрана."""
        est = len(self.screen.scrollback) + self.screen.cursor.y - (0 if partial else 1 + lines_after)
        snippet = line.strip()[:min(40, self.screen.columns)]
        row = est
        if snippet:
            for r in range(est, max(-1, est - 80), -1):
                if 0 <= r < self._abs_total() and snippet in self._row_text(r, 0, self.screen.columns):
                    row = r
                    break
        self.add_marker(row, label)

    def clear_markers(self):
        if self.markers:
            self.markers.clear()
            self.markers_changed.emit()
            self.update()

    def _prune_markers(self):
        n = len(self.markers)
        self.markers = [m for m in self.markers if m["g"] >= self.screen.dropped]
        if len(self.markers) != n:
            self.markers_changed.emit()

    def scroll_to_row(self, absrow):
        """Прокрутити так, щоб рядок був у верхній третині екрана, і коротко підсвітити його."""
        if self.screen.alt_active:
            return
        sb = len(self.screen.scrollback)
        top = absrow - self.screen.lines // 3
        self._offset = max(0, min(sb, sb - top))
        self._flash_g = self.screen.dropped + absrow
        QTimer.singleShot(self.MARK_FLASH_MS, self._end_flash)
        self.update()

    def _end_flash(self):
        self._flash_g = None
        self.update()

    def goto_marker(self, step):
        """step = -1 — попередня позначка (вище), +1 — наступна, відносно рядка в фокусі перегляду."""
        rows = [r for r, _m in self.marker_rows()]
        if not rows:
            return
        focus = len(self.screen.scrollback) - self._offset + self.screen.lines // 3
        if self._flash_g is not None:
            focus = self._flash_g - self.screen.dropped
        if step < 0:
            cand = [r for r in rows if r < focus]
            target = cand[-1] if cand else rows[0]
        else:
            cand = [r for r in rows if r > focus]
            target = cand[0] if cand else rows[-1]
        self.scroll_to_row(target)

    def _flush(self):
        if self._dirty:
            self._dirty = False
            self.update()

    def screen_text(self) -> str:
        return "\n".join(line.rstrip() for line in self.screen.display)

    def full_text(self) -> str:
        rows = [self._row_text(r, 0, self.screen.columns) for r in range(self._abs_total())]
        return "\n".join(rows)

    def current_size(self):
        return self.screen.columns, self.screen.lines

    # ---------------------------------------------------- координати рядків
    def _abs_total(self):
        return len(self.screen.scrollback) + self.screen.lines

    def _row(self, absrow):
        sb = self.screen.scrollback
        if absrow < len(sb):
            return sb[absrow]
        return self.screen.buffer.get(absrow - len(sb)) or {}

    def _row_text(self, absrow, c0, c1):
        row = self._row(absrow)
        out = []
        for x in range(c0, c1):
            ch = row.get(x)
            out.append(ch.data if ch is not None and ch.data != "" else (" " if ch is None else ""))
        return "".join(out).rstrip()

    def _cell_at(self, pos):
        col = max(0, min(self.screen.columns - 1, int(pos.x() // self.cw)))
        vy = max(0, min(self.screen.lines - 1, int(pos.y() // self.ch)))
        absrow = len(self.screen.scrollback) - self._offset + vy
        return (absrow, col)

    # -------------------------------------------------------------- виділення
    def _clear_sel(self):
        self._sel_a = self._sel_b = None

    def _sel_range(self):
        if self._sel_a is None or self._sel_b is None or self._sel_a == self._sel_b:
            return None
        a, b = sorted([self._sel_a, self._sel_b])
        return a, b

    def selected_text(self):
        r = self._sel_range()
        if not r:
            return ""
        (r0, c0), (r1, c1) = r
        lines = []
        for ar in range(r0, r1 + 1):
            start = c0 if ar == r0 else 0
            end = (c1 + 1) if ar == r1 else self.screen.columns
            lines.append(self._row_text(ar, start, end))
        return "\n".join(lines).rstrip("\n")

    def copy_selection(self):
        t = self.selected_text()
        if t:
            QGuiApplication.clipboard().setText(t)
        return bool(t)

    def paste_clipboard(self):
        txt = QGuiApplication.clipboard().text()
        if not txt:
            return
        data = txt.replace("\r\n", "\n").replace("\n", "\r")
        if (2004 << 5) in self.screen.mode:               # bracketed paste
            data = "\x1b[200~" + data + "\x1b[201~"
        self.send_bytes.emit(data.encode("utf-8"))

    # ---------------------------------------------------------------- малювання
    def paintEvent(self, event):
        p = QPainter(self)
        p.setFont(self.font_)
        bg_default = _bg()
        fg_default = _fg()
        p.fillRect(self.rect(), QColor(bg_default))
        scr = self.screen
        sb_len = len(scr.scrollback)
        default = scr.default_char
        sel = self._sel_range()
        accent = settings.get("accent")
        on_accent = tok()["on_accent"]
        cur = scr.cursor
        show_cursor = (self._offset == 0 and not cur.hidden)
        has_focus = self.hasFocus()
        bright_map = ("black", "red", "green", "brown", "blue", "magenta", "cyan", "white")
        # підсвічування правил — не в повноекранних програмах (vim, htop малюють власні кольори)
        self.rules.sync_profile()
        use_hl = bool(self.rules.highlighter) and not scr.alt_active
        marks = {r for r, _m in self.marker_rows()} if self.markers else ()
        flash_row = self._flash_g - scr.dropped if self._flash_g is not None else None

        for vy in range(scr.lines):
            absrow = sb_len - self._offset + vy
            row = self._row(absrow)
            hl = self.rules.row_overlay(row, scr.columns) if use_hl and row else None
            runs = []
            cur_key = None
            cur_cells = None
            for x in range(scr.columns):
                c = row.get(x) or default
                fg = _color(c.fg, fg_default)
                bg = _color(c.bg, None)
                if c.bold and c.fg in bright_map:
                    fg = _PALETTE.get("bright" + c.fg, fg)
                bold = bool(c.bold)
                if c.reverse:
                    fg, bg = (bg or bg_default), (fg or fg_default)
                elif hl and x in hl:
                    # накладка лише там, де віддалена сторона не задала свій колір
                    hfg, hbg, hbold = hl[x]
                    if hfg and c.fg == "default":
                        fg = hfg
                    if hbg and c.bg == "default":
                        bg = hbg
                    bold = bold or hbold
                if sel and (absrow, x) >= sel[0] and (absrow, x) <= sel[1]:
                    fg, bg = on_accent, accent
                elif show_cursor and has_focus and x == cur.x and vy == cur.y:
                    fg, bg = bg_default, fg_default
                key = (fg, bg, bold, bool(c.underscore))
                if key != cur_key:
                    cur_key = key
                    cur_cells = []
                    runs.append((key, cur_cells))
                cur_cells.append((x, c.data))
            y0 = vy * self.ch
            for (fg, bg, bold, under), cells in runs:
                x0 = cells[0][0]
                if bg and bg != bg_default:
                    p.fillRect(QRectF(x0 * self.cw, y0, len(cells) * self.cw, self.ch), QColor(bg))
                if not any(ch and ch != " " for _, ch in cells):
                    continue
                p.setPen(QColor(fg))
                p.setFont(self.font_bold if bold else self.font_)
                for xx, ch in cells:            # кожен символ — у власній комірці сітки
                    if ch and ch != " ":
                        p.drawText(QPointF(xx * self.cw, y0 + self.ascent), ch)
                if under:
                    p.drawLine(QPointF(x0 * self.cw, y0 + self.ch - 1),
                               QPointF((x0 + len(cells)) * self.cw, y0 + self.ch - 1))
            if absrow == flash_row:
                fl = QColor(accent)
                fl.setAlpha(60)
                p.fillRect(QRectF(0, y0, self.width(), self.ch), fl)
            if absrow in marks:                # позначка: ледь помітне тло рядка й смужка акценту зліва
                band = QColor(accent)
                band.setAlpha(28)
                p.fillRect(QRectF(0, y0, self.width(), self.ch), band)
                p.fillRect(QRectF(0, y0, 2, self.ch), QColor(accent))

        if show_cursor and not has_focus:
            p.setPen(QColor(fg_default))
            p.drawRect(QRectF(cur.x * self.cw, cur.y * self.ch, self.cw - 1, self.ch - 1))

        if self._offset > 0:                       # індикатор прокрутки
            total = self._abs_total()
            h = self.height()
            bar_h = max(20, int(h * scr.lines / total))
            top = int((h - bar_h) * (1 - self._offset / max(1, len(scr.scrollback))))
            p.fillRect(self.width() - 6, top, 4, bar_h, QColor(128, 128, 128, 160))
        if self.markers and sb_len:                # позначки на смузі прокрутки (як у редакторах коду)
            total = self._abs_total()
            for r, _m in self.marker_rows():
                p.fillRect(QRectF(self.width() - 7, r * self.height() / total, 6, 2), QColor(accent))
        p.end()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.update()

    def _relayout(self):
        cols = max(20, int(self.width() // self.cw))
        rows = max(5, int(self.height() // self.ch))
        if cols != self.screen.columns or rows != self.screen.lines:
            self.screen.resize(rows, cols)
            self.resized.emit(cols, rows)

    def resizeEvent(self, event):
        self._relayout()
        self.update()
        super().resizeEvent(event)

    # ------------------------------------------------------------------ миша
    def wheelEvent(self, e):
        steps = int(e.angleDelta().y() / 120) or (1 if e.angleDelta().y() > 0 else -1)
        if self.screen.alt_active:
            # як у xterm "alternate scroll": колесо = стрілки (less, man, vim)
            seq = ("\x1bOA" if steps > 0 else "\x1bOB") if self._app_cursor() else ("\x1b[A" if steps > 0 else "\x1b[B")
            self.send_bytes.emit((seq * (abs(steps) * 3)).encode())
        else:
            self._offset = max(0, min(len(self.screen.scrollback), self._offset + steps * 3))
            self.update()
        e.accept()

    def mousePressEvent(self, e):
        self.setFocus()
        if e.button() == Qt.MouseButton.LeftButton:
            self._sel_a = self._cell_at(e.position())
            self._sel_b = self._sel_a
            self._selecting = True
            self.update()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._selecting:
            pos = e.position()
            if pos.y() < 0:
                self._offset = min(len(self.screen.scrollback), self._offset + 1)
            elif pos.y() > self.height():
                self._offset = max(0, self._offset - 1)
            self._sel_b = self._cell_at(pos)
            self.update()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._selecting:
            self._selecting = False
            if self._sel_range():
                self.copy_selection()          # як у PuTTY: виділив — скопіювалось
            else:
                self._clear_sel()
            self.update()
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        a_copy = QAction(_T("Копіювати (Ctrl+Shift+C)"), self)
        a_copy.setEnabled(bool(self._sel_range()))
        a_copy.triggered.connect(self.copy_selection)
        a_paste = QAction(_T("Вставити (Ctrl+Shift+V)"), self)
        a_paste.triggered.connect(self.paste_clipboard)
        a_clr = QAction(_T("Очистити історію прокрутки"), self)
        a_clr.triggered.connect(self.clear_scrollback)
        a_clear_screen = QAction(_T("Очистити екран (Ctrl+L)"), self)
        a_clear_screen.triggered.connect(lambda: self.send_bytes.emit(b"\x0c"))
        for a in (a_copy, a_paste):
            m.addAction(a)
        m.addSeparator()
        m.addAction(a_clear_screen)
        m.addAction(a_clr)
        self.rules.extend_menu(m, self._cell_at(e.pos())[0])
        m.exec(e.globalPos())

    # ------------------------------------------------------------- клавіатура
    def focusNextPrevChild(self, nxt):
        return False

    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride:
            e.accept()
            return True
        return super().event(e)

    def inputMethodEvent(self, e):
        txt = e.commitString()
        if txt:
            self._to_bottom()
            self.send_bytes.emit(txt.encode("utf-8"))

    def _app_cursor(self):
        return (1 << 5) in self.screen.mode  # DECCKM (private mode 1)

    def _to_bottom(self):
        if self._offset:
            self._offset = 0
            self.update()
        if self._sel_a is not None:
            self._clear_sel()
            self.update()

    def keyPressEvent(self, e):
        key = e.key()
        mods = e.modifiers()
        # На macOS Qt міняє місцями Ctrl і Cmd: фізична клавіша Control = MetaModifier,
        # а Cmd = ControlModifier. Для терміналу керуючі коди (Ctrl+C) — це справжній Control.
        ctrl_mod = Qt.KeyboardModifier.MetaModifier if IS_MAC else Qt.KeyboardModifier.ControlModifier
        ctrl = bool(mods & ctrl_mod)
        cmd = bool(mods & Qt.KeyboardModifier.ControlModifier) if IS_MAC else False
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        K = Qt.Key
        app = self._app_cursor()

        # AltGr на Windows приходить як Ctrl+Alt — це друк символу (@, €, { ...), а не керуючий код
        if IS_WIN and ctrl and alt:
            t = e.text()
            if t and t.isprintable():
                self._to_bottom()
                self.send_bytes.emit(t.encode("utf-8"))
                e.accept()
                return

        # Швидкий перехід по профілях: Cmd+K (macOS) / Ctrl+Shift+K (Win/Linux) — у терміналі Ctrl+K
        # лишається за bash (kill-line).
        if (IS_MAC and cmd and key == K.Key_K) or (not IS_MAC and ctrl and shift and ctrl_letter(e) == "k"):
            self.app_shortcut.emit("switcher")
            return
        # глобальні комбінації вікна, які термінал інакше «з'їв» би (ShortcutOverride приймається для всіх клавіш):
        # центр сповіщень (Ctrl+Shift+N / Cmd+Shift+N) і налаштування (Ctrl+, / Cmd+,)
        if shift and ((IS_MAC and cmd and key == K.Key_N) or (not IS_MAC and ctrl and ctrl_letter(e) == "n")):
            self.app_shortcut.emit("notifications")
            return
        if key == K.Key_Comma and ((IS_MAC and cmd) or (not IS_MAC and ctrl and not shift and not alt)):
            self.app_shortcut.emit("settings")
            return

        # --- службові комбінації терміналу
        if (cmd and key == K.Key_C) or (not IS_MAC and ctrl and shift and key == K.Key_C) or (ctrl and key == K.Key_Insert):
            self.copy_selection()
            return
        if (cmd and key == K.Key_V) or (not IS_MAC and ctrl and shift and key == K.Key_V) or (shift and key == K.Key_Insert):
            self._to_bottom()
            self.paste_clipboard()
            return
        if ctrl and shift and key in (K.Key_PageUp, K.Key_PageDown) and not self.screen.alt_active:
            self.goto_marker(-1 if key == K.Key_PageUp else 1)
            return
        if shift and key in (K.Key_PageUp, K.Key_PageDown) and not self.screen.alt_active:
            page = max(1, self.screen.lines - 1)
            delta = page if key == K.Key_PageUp else -page
            self._offset = max(0, min(len(self.screen.scrollback), self._offset + delta))
            self.update()
            return
        if shift and key in (K.Key_Home, K.Key_End) and not self.screen.alt_active:
            self._offset = len(self.screen.scrollback) if key == K.Key_Home else 0
            self.update()
            return

        arrows = {K.Key_Up: "A", K.Key_Down: "B", K.Key_Right: "C", K.Key_Left: "D",
                  K.Key_Home: "H", K.Key_End: "F"}
        tilde = {K.Key_Insert: 2, K.Key_Delete: 3, K.Key_PageUp: 5, K.Key_PageDown: 6}
        fkeys = {K.Key_F1: "\x1bOP", K.Key_F2: "\x1bOQ", K.Key_F3: "\x1bOR", K.Key_F4: "\x1bOS",
                 K.Key_F5: "\x1b[15~", K.Key_F6: "\x1b[17~", K.Key_F7: "\x1b[18~", K.Key_F8: "\x1b[19~",
                 K.Key_F9: "\x1b[20~", K.Key_F10: "\x1b[21~", K.Key_F11: "\x1b[23~", K.Key_F12: "\x1b[24~"}

        data = None
        if key in (K.Key_Return, K.Key_Enter):
            data = "\r"
        elif key == K.Key_Backspace:
            data = "\x7f"
        elif key == K.Key_Tab:
            data = "\t"
        elif key == K.Key_Backtab:
            data = "\x1b[Z"
        elif key == K.Key_Escape:
            data = "\x1b"
        elif key in arrows:
            mod_code = 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)
            if mod_code > 1:
                data = f"\x1b[1;{mod_code}{arrows[key]}"
            else:
                data = ("\x1bO" if app else "\x1b[") + arrows[key]
        elif key in tilde:
            data = f"\x1b[{tilde[key]}~"
        elif key in fkeys:
            data = fkeys[key]
        elif ctrl and ctrl_letter(e):
            data = chr(ord(ctrl_letter(e)) - 96)
        elif ctrl and key in (K.Key_Underscore, K.Key_Slash, K.Key_Minus):
            data = "\x1f"
        elif ctrl and key == K.Key_Space:
            data = "\x00"
        elif ctrl and key == K.Key_BracketLeft:
            data = "\x1b"
        elif ctrl and key == K.Key_Backslash:
            data = "\x1c"
        elif ctrl and key == K.Key_BracketRight:
            data = "\x1d"
        else:
            txt = e.text()
            if txt and txt.isprintable():
                data = txt
                if alt:
                    data = "\x1b" + txt
        if data is not None:
            self._to_bottom()
            self.send_bytes.emit(data.encode("utf-8"))
            e.accept()
        else:
            super().keyPressEvent(e)


class InteractiveTerminalDialog(QDialog):
    """Окреме вікно з реальним PTY: відкриває будь-яку команду так, як це зробив би
    Ubuntu-термінал (ввід пароля sudo, nano, vim, htop, less, man ...)."""

    def __init__(self, parent, ssh_client, command, cwd=None, title=None):
        super().__init__(parent)
        self.ssh = ssh_client
        self.command = command
        self.cwd = cwd
        self.exit_code = None
        self.channel = None
        self.reader = None
        self._started = False
        self.setWindowTitle(title or _TF('Термінал — {0}', command))
        self.resize(1000, 640)
        self.setStyleSheet(f"QDialog {{ background: {_bg()}; }}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.view = TerminalView(cols=110, rows=32)
        self.view.send_bytes.connect(self._send)
        self.view.resized.connect(self._on_resized)
        lay.addWidget(self.view, 1)

        self.status = QLabel("")
        self.status.hide()
        lay.addWidget(self.status)

    # --------------------------------------------------------------- start
    def showEvent(self, e):
        super().showEvent(e)
        if not self._started:
            self._started = True
            QTimer.singleShot(50, self._start)
            self.view.setFocus()

    def _start(self):
        import shlex
        try:
            transport = self.ssh.get_transport()
            cols, rows = self.view.current_size()
            self.channel = transport.open_session(timeout=10)
            self.channel.get_pty(term="xterm-256color", width=cols, height=rows)
            prefix = "export LANG=${LANG:-C.UTF-8}; "
            if self.cwd:
                prefix += f"cd {shlex.quote(self.cwd)} 2>/dev/null; "
            self.channel.exec_command(prefix + self.command)
        except Exception as ex:
            self.view.feed(_TF('\r\n[Не вдалося відкрити термінал: {0}]\r\n', ex).encode())
            self._show_status(_TF('Помилка: {0}', ex), error=True)
            return
        self.reader = _ReaderThread(self.channel)
        self.reader.data.connect(self.view.feed)
        self.reader.closed.connect(self._on_closed)
        self.reader.start()
        self.view.setFocus()

    def _send(self, data: bytes):
        if self.exit_code is not None:
            if data in (b"\x1b", b"\r"):
                self.reject()
            return
        try:
            if self.channel and not self.channel.closed:
                self.channel.send(data)
        except Exception:
            pass

    def _on_resized(self, cols, rows):
        try:
            if self.channel and not self.channel.closed:
                self.channel.resize_pty(width=cols, height=rows)
        except Exception:
            pass

    def _show_status(self, text, error=False):
        self.status.setText(text)
        # смуга стану під терміналом (тло вікна — колір консолі, не теми): суцільний семантичний колір,
        # у темній темі притемнений, щоб білий текст мав достатній контраст
        t = tok()
        kind = "danger" if error else "success"
        bg = mix(t[kind], "#000000", 0.45) if is_dark() else t[kind]
        self.status.setStyleSheet(f"background:{bg};color:#ffffff;padding:4px 10px;font-weight:600;")
        self.status.show()

    def _on_closed(self, code):
        self.exit_code = code
        self.view._flush()
        if code == 0:
            QTimer.singleShot(150, self.accept)
        else:
            self._show_status(_TF('Процес завершився з кодом {0}. Закрийте вікно (Esc / ✕).', code), error=True)

    def keyPressEvent(self, e):
        # Коли процес уже завершився — Esc/Enter закривають вікно.
        if self.exit_code is not None and e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.reject()
            return
        super().keyPressEvent(e)

    def done(self, r):
        try:
            if self.reader:
                self.reader.stop()
            if self.channel and not self.channel.closed:
                self.channel.close()
            if self.reader:
                self.reader.wait(1000)
        except Exception:
            pass
        super().done(r)
