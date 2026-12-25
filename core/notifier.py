"""Сповіщення: системні + вбудовані «тости» у вікні.

Linux: напряму через D-Bus (org.freedesktop.Notifications) — справжній таймаут, програмне закриття, заміна
попереднього сповіщення того ж виду замість нагромадження й підказка transient (не лишати в центрі сповіщень).
Windows / macOS: іконка в треї (QSystemTrayIcon.showMessage).

Сплеск подій (десяток пристроїв зникли/з'явились за секунду) групується в одне сповіщення.
Налаштування: notify_mode (auto|system|app|off), notify_timeout (с, 0 — не прибирати), notify_transient, notify_group.

Історія сповіщень (для центру сповіщень) — список Notice; якщо Notifier створено з history_path, вона зберігається
в JSON між запусками (не більше HISTORY_LIMIT записів)."""
import html
import json
import os
import sys
import time
from dataclasses import asdict, dataclass

from core.i18n import _T, _TF
from PyQt6.QtCore import (QEasingCurve, QObject, QPropertyAnimation, Qt, QThread, QTimer, pyqtSignal, pyqtSlot)
from PyQt6.QtGui import QAction, QColor, QPainter
from PyQt6.QtWidgets import (QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMenu,
                             QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget)

from .app_settings import settings
from .theme import is_dark

try:                                    # QtDBus є лише в Linux-збірках PyQt6
    from PyQt6.QtDBus import QDBusMessage as _QDBusMessage
except ImportError:                     # pragma: no cover
    _QDBusMessage = object

APP_NAME = "Embedded Dev Toolkit"
GROUP_WINDOW_MS = 1200          # події в межах цього вікна об'єднуються
MAX_TOASTS = 4
TIMEOUT_OPTS = [3, 5, 8, 15, 30, 0]   # секунди; 0 — поки не закриють
HISTORY_LIMIT = 500             # скільки подій пам'ятає центр сповіщень
SAVE_DELAY_MS = 800             # сплеск подій → один запис файлу історії

# вид → (нормалізований вид, іконка, колір, freedesktop-іконка, терміновість 0..2)
_KINDS = {
    "success": ("success", "✓", "#22c55e", "emblem-default", 1),
    "online": ("online", "●", "#22c55e", "network-transmit-receive", 1),
    "offline": ("offline", "●", "#ef4444", "network-offline", 1),
    "alert": ("warning", "!", "#f59e0b", "dialog-warning", 1),
    "warning": ("warning", "!", "#f59e0b", "dialog-warning", 1),
    "error": ("error", "✕", "#ef4444", "dialog-error", 2),
    "info": ("info", "i", "#38bdf8", "dialog-information", 1),
}
_ALIASES = {"ok": "success", "warn": "warning", "err": "error"}
KIND_COLOR = {k: v[2] for k, v in _KINDS.items()}       # сумісність зі старим кодом


@dataclass
class Notice:
    """Одна подія в історії: id — унікальний у межах історії, ts — час (с, epoch), source — ключ розділу
    оболонки ("ssh", "usb"…), куди веде клік у центрі сповіщень ("" — нікуди), read — чи переглянута."""
    id: int
    ts: float
    title: str
    text: str
    kind: str
    source: str = ""
    read: bool = False


def load_history(path):
    """Прочитати історію з JSON-файлу → [Notice] (старі спочатку). Немає файлу → []; пошкоджений файл чи записи
    пропускаються з попередженням у stderr."""
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        sys.stderr.write(f"notifications history unreadable ({path}): {e}\n")
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        notice = _notice_from_json(item)
        if notice is None:
            sys.stderr.write(f"notifications history: bad entry skipped: {item!r:.120}\n")
        else:
            out.append(notice)
    return out[-HISTORY_LIMIT:]


def _notice_from_json(item):
    """Запис JSON → Notice або None, якщо id/ts мають не той тип (bool теж відкидаємо — це не число)."""
    if not isinstance(item, dict):
        return None
    nid, ts = item.get("id"), item.get("ts")
    if not isinstance(nid, int) or isinstance(nid, bool) or not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    return Notice(nid, float(ts), str(item.get("title", "")), str(item.get("text", "")),
                  str(item.get("kind", "info")), str(item.get("source") or ""), bool(item.get("read", False)))


def save_history(path, items):
    """Записати історію в JSON атомарно (через тимчасовий файл). OSError — у stderr, без винятку."""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump([asdict(n) for n in items[-HISTORY_LIMIT:]], f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        sys.stderr.write(f"notifications history not saved ({path}): {e}\n")


def kind_info(kind):
    kind = _ALIASES.get(kind, kind)
    return _KINDS.get(kind, _KINDS["info"])


def make_icon(accent=None):
    from core.appicon import ACCENT, app_icon
    return app_icon(accent or ACCENT)


def timeout_ms():
    try:
        s = int(settings.get("notify_timeout"))
    except (TypeError, ValueError):
        s = 8
    return max(0, s) * 1000


def summarize(items):
    """Кілька подій → (заголовок, текст, вид). items: [(title, text, kind)]."""
    if len(items) == 1:
        return items[0]
    kinds = {kind_info(k)[0] for _t, _x, k in items}
    kind = items[-1][2] if len(kinds) == 1 else ("error" if kinds & {"error", "offline"} else
                                                 "warning" if "warning" in kinds else "info")
    titles = {t for t, _x, _k in items}
    title = (f"{next(iter(titles))} · {len(items)}" if len(titles) == 1
             else _TF("{0} сповіщень", len(items)))
    lines = [x if len(titles) == 1 else f"{t}: {x}" for t, x, _k in items[-5:]]
    if len(items) > 5:
        lines.insert(0, _TF("…і ще {0}", len(items) - 5))
    return title, "\n".join(lines), kind


# ====================================================================== тости
class Toast(QFrame):
    closed = pyqtSignal(object)

    def __init__(self, title, text, kind, ms, parent=None):
        super().__init__(parent)
        _k, glyph, color, _icon, _u = kind_info(kind)
        self.color = QColor(color)
        self.ms = ms
        self._left = ms
        self.setObjectName("toast")
        light = not is_dark()
        bg, fg, sub, border = (("#ffffff", "#1f2328", "#59636e", "rgba(0,0,0,0.12)") if light else
                               ("#2a2d33", "#f2f2f2", "#a0a7b2", "rgba(255,255,255,0.10)"))
        self.setStyleSheet(
            f"QFrame#toast {{ background:{bg}; border:1px solid {border}; border-radius:10px; }}"
            f"QLabel {{ background:transparent; border:none; color:{fg}; }}"
            f"QLabel#sub {{ color:{sub}; }}"
            f"QLabel#badge {{ background:{color}; color:white; border-radius:13px; font-weight:700; }}"
            f"QPushButton#x {{ border:none; background:transparent; color:{sub}; font-size:13px; }}"
            f"QPushButton#x:hover {{ color:{fg}; }}")
        self.setFixedWidth(380)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 8, 12)
        row.setSpacing(10)
        badge = QLabel(glyph)
        badge.setObjectName("badge")
        badge.setFixedSize(26, 26)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        head = QHBoxLayout()
        t = QLabel(f"<b>{html.escape(title)}</b>")
        t.setWordWrap(True)
        head.addWidget(t, 1)
        when = QLabel(time.strftime("%H:%M"))
        when.setObjectName("sub")
        head.addWidget(when, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        body = QLabel(html.escape(text).replace("\n", "<br>"))
        body.setObjectName("sub")
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        col.addWidget(body)
        row.addLayout(col, 1)
        x = QPushButton("✕")
        x.setObjectName("x")
        x.setFixedSize(22, 22)
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.clicked.connect(self.dismiss)
        row.addWidget(x, 0, Qt.AlignmentFlag.AlignTop)

        # QLabel з переносом не знає своєї висоти, доки не покладений у вікно — рахуємо самі
        text_w = 380 - 12 - 8 - 26 - 22 - 2 * 10
        title_h = t.heightForWidth(text_w - when.sizeHint().width() - 6)
        body_h = body.heightForWidth(text_w)
        self.setFixedHeight(max(54, 10 + 12 + max(title_h, 18) + 2 + max(body_h, 0) + 4))

        self._fx = QGraphicsOpacityEffect(self)
        self._fx.setOpacity(0.0)
        self.setGraphicsEffect(self._fx)
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._tick = QTimer(self, interval=50)
        self._tick.timeout.connect(self._on_tick)
        if ms > 0:
            self._tick.start()
        self._closing = False

    def _on_tick(self):
        if self.underMouse():          # навели — не зникає, поки читають
            return
        self._left -= 50
        self.update()
        if self._left <= 0:
            self.dismiss()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.ms > 0 and not self._closing:      # тонка смужка часу, що лишився
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w = int((self.width() - 20) * max(0, self._left) / self.ms)
            c = QColor(self.color)
            c.setAlpha(170)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(10, self.height() - 4, w, 2, 1, 1)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.dismiss()

    def dismiss(self):
        if self._closing:
            return
        self._closing = True
        self._tick.stop()
        self._anim.stop()
        self._anim.setStartValue(self._fx.opacity())
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(lambda: self.closed.emit(self))
        self._anim.start()


class ToastHost(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window_ = window
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self.btn_clear = QPushButton(_T("Закрити всі"))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setStyleSheet("QPushButton { border:none; background:rgba(127,127,127,0.35); color:#e8e8e8;"
                                     " border-radius:10px; padding:3px 12px; }"
                                     "QPushButton:hover { background:rgba(127,127,127,0.4); }")
        self.btn_clear.clicked.connect(self.clear)
        self._lay.addWidget(self.btn_clear, 0, Qt.AlignmentFlag.AlignRight)
        self.btn_clear.hide()
        self.hide()

    def toasts(self):
        out = []
        for i in range(self._lay.count()):
            w = self._lay.itemAt(i).widget()
            if isinstance(w, Toast):
                out.append(w)
        return out

    def add(self, title, text, kind, ms=None):
        ms = timeout_ms() if ms is None else ms
        card = Toast(title, text, kind, ms)
        card.closed.connect(self._remove)
        self._lay.addWidget(card)
        live = [t for t in self.toasts() if not t._closing]
        for old in live[:-MAX_TOASTS]:
            old.dismiss()
        self.show()
        self.reposition()
        QTimer.singleShot(0, self.reposition)        # після того як Qt розкладе нову картку
        self.raise_()
        return card

    def clear(self):
        for t in self.toasts():
            t.dismiss()

    def _remove(self, card):
        try:
            self._lay.removeWidget(card)
            card.deleteLater()
        except RuntimeError:
            pass
        self.reposition()
        QTimer.singleShot(0, self.reposition)

    def reposition(self):
        n = len(self.toasts())
        self.btn_clear.setVisible(n >= 2)
        if n == 0:
            self.hide()
            return
        self._lay.invalidate()
        self._lay.activate()
        self.resize(self.sizeHint())
        w = self.window_
        self.move(max(0, w.width() - self.width() - 18), max(0, w.height() - self.height() - 18))


# ================================================================== D-Bus (Linux)
class _DBusNotifications(QObject):
    """Клієнт org.freedesktop.Notifications. Якщо сервісу немає — available = False."""
    activated = pyqtSignal()

    SERVICE = "org.freedesktop.Notifications"
    PATH = "/org/freedesktop/Notifications"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.available = False
        self.caps = []
        self._ours = set()
        try:
            from PyQt6.QtDBus import QDBusConnection
            self.bus = QDBusConnection.sessionBus()
            if not self.bus.isConnected():
                return
            r = self._call("GetCapabilities")
            if r is None:
                return
            self.caps = list(r[0]) if r else []
            self.available = True
            self.bus.connect(self.SERVICE, self.PATH, self.SERVICE, "ActionInvoked", self._on_action)
        except Exception:
            self.available = False

    def _call(self, method, *args):
        from PyQt6.QtDBus import QDBusMessage
        m = QDBusMessage.createMethodCall(self.SERVICE, self.PATH, self.SERVICE, method)
        m.setArguments(list(args))
        r = self.bus.call(m, timeout=2000)
        if r.type() == QDBusMessage.MessageType.ErrorMessage:
            return None
        return r.arguments()

    @staticmethod
    def _typed(value, meta):
        from PyQt6.QtDBus import QDBusArgument
        a = QDBusArgument()
        a.add(value, meta.value)
        return a

    def notify(self, title, text, kind, replaces=0, ms=8000, transient=True):
        """→ id сповіщення або 0."""
        from PyQt6.QtCore import QMetaType
        from PyQt6.QtDBus import QDBusVariant
        _k, _g, _c, icon, urgency = kind_info(kind)
        body = html.escape(text).replace("\n", "<br>") if "body-markup" in self.caps else text
        actions = ["default", _T("Відкрити")] if "actions" in self.caps else []
        hints = {"urgency": QDBusVariant(self._typed(urgency, QMetaType.Type.UChar)),
                 "desktop-entry": QDBusVariant("dev-toolkit")}
        if transient:
            hints["transient"] = QDBusVariant(True)
        r = self._call("Notify", APP_NAME, self._typed(int(replaces), QMetaType.Type.UInt), icon, title, body,
                       self._typed(actions, QMetaType.Type.QStringList), hints, int(ms) if ms else 0)
        nid = int(r[0]) if r else 0
        if nid:
            self._ours.add(nid)
        return nid

    def close(self, nid):
        from PyQt6.QtCore import QMetaType
        if nid:
            self._call("CloseNotification", self._typed(int(nid), QMetaType.Type.UInt))
            self._ours.discard(nid)

    @pyqtSlot(_QDBusMessage)
    def _on_action(self, msg):
        try:
            args = msg.arguments()
            if args and int(args[0]) in self._ours:
                self.activated.emit()
        except Exception:
            pass


# ====================================================================== Notifier
class Notifier(QObject):
    shown = pyqtSignal(str, str, str)
    open_requested = pyqtSignal()
    history_changed = pyqtSignal()          # додано / прочитано / прибрано подію
    _post = pyqtSignal(str, str, str, str)  # show_message з фонового потоку → потік GUI

    def __init__(self, window, history_path=None):
        """history_path — JSON-файл для збереження історії між запусками; None — лише в пам'яті."""
        super().__init__(window)
        self.window = window
        self.history_path = history_path
        self.history = load_history(history_path)
        self._next_id = max((n.id for n in self.history), default=0) + 1
        self._save_timer = QTimer(self, singleShot=True, interval=SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.flush_history)
        self._post.connect(self._show_in_gui, Qt.ConnectionType.QueuedConnection)
        self.toasts = ToastHost(window)
        self.tray = None
        self.dbus = None
        self._pending = []                 # події, що чекають на групування
        self._flush_timer = QTimer(self, singleShot=True, interval=GROUP_WINDOW_MS)
        self._flush_timer.timeout.connect(self._flush)
        self._slots = {}                   # канал → (id сповіщення, таймер закриття)
        if sys.platform.startswith("linux"):
            self.dbus = _DBusNotifications(self)
            if self.dbus.available:
                self.dbus.activated.connect(self.open_requested.emit)
            else:
                self.dbus = None
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = QSystemTrayIcon(make_icon(settings.get("accent")), window)
                self.tray.setToolTip(APP_NAME)
                menu = QMenu()
                a_open = QAction(_T("Відкрити"), menu)
                a_open.triggered.connect(self.open_requested.emit)
                a_clear = QAction(_T("Прибрати сповіщення"), menu)
                a_clear.triggered.connect(self.clear_all)
                a_quit = QAction(_T("Вийти"), menu)
                a_quit.triggered.connect(window.close)
                menu.addAction(a_open)
                menu.addAction(a_clear)
                menu.addSeparator()
                menu.addAction(a_quit)
                self._menu = menu
                self.tray.setContextMenu(menu)
                self.tray.messageClicked.connect(self.open_requested.emit)
                self.tray.activated.connect(
                    lambda reason: self.open_requested.emit()
                    if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
                    else None)
                self.tray.show()
        except Exception:
            self.tray = None

    @property
    def has_system_tray(self):
        return self.dbus is not None or (self.tray is not None and QSystemTrayIcon.supportsMessages())

    # ------------------------------------------------------------ public
    def show_message(self, title, text, kind="info", *, source=""):
        """Показати сповіщення й додати його в історію. source — ключ розділу, з якого прийшла подія.

        Можна викликати з будь-якого потоку: з фонового виклик передається в потік GUI через чергу подій
        (тоді історія оновиться трохи пізніше, після обробки подій)."""
        if QThread.currentThread() is not self.thread():
            self._post.emit(str(title), str(text), str(kind), source or "")
            return
        self._show_in_gui(title, text, kind, source)

    def _show_in_gui(self, title, text, kind, source=""):
        self.history.append(Notice(self._next_id, time.time(), str(title), str(text), str(kind), source or ""))
        self._next_id += 1
        del self.history[:-HISTORY_LIMIT]
        self._history_touched()
        self.shown.emit(title, text, kind)
        if settings.get("notify_mode") == "off":
            return
        if settings.get("notify_group"):
            self._pending.append((title, text, kind))
            if not self._flush_timer.isActive():
                self._flush_timer.start()
        else:
            self._deliver(title, text, kind)

    def test(self):
        self._deliver(_T("Тестове сповіщення"),
                      _TF("Так виглядатимуть сповіщення. Зникне через {0} с.", timeout_ms() // 1000)
                      if timeout_ms() else _T("Так виглядатимуть сповіщення. Висить, доки не закриєте."), "success")

    # ------------------------------------------------------------ історія
    def unread_count(self):
        return sum(1 for n in self.history if not n.read)

    def mark_all_read(self):
        if not any(not n.read for n in self.history):
            return
        for n in self.history:
            n.read = True
        self._history_touched()

    def dismiss(self, notice_id):
        """Прибрати одну подію з історії за її id."""
        before = len(self.history)
        self.history[:] = [n for n in self.history if n.id != notice_id]
        if len(self.history) != before:
            self._history_touched()

    def clear_history(self):
        if self.history:
            self.history.clear()
            self._history_touched()

    def flush_history(self):
        """Записати історію у файл зараз (без очікування таймера)."""
        self._save_timer.stop()
        if self.history_path:
            save_history(self.history_path, self.history)

    def _history_touched(self):
        if self.history_path:
            self._save_timer.start()
        self.history_changed.emit()

    def clear_all(self):
        self.toasts.clear()
        for nid, timer in list(self._slots.values()):
            timer.stop()
            if self.dbus:
                self.dbus.close(nid)
        self._slots.clear()

    # ------------------------------------------------------------ internal
    def _flush(self):
        items, self._pending = self._pending, []
        if not items:
            return
        # окремо групуємо «пристрій з'явився / зник / тривоги» і решту — щоб у підсумку не змішувалось різне
        groups = {}
        for it in items:
            groups.setdefault(kind_info(it[2])[0], []).append(it)
        for chunk in groups.values():
            self._deliver(*summarize(chunk))

    def _target(self):
        mode = settings.get("notify_mode") or "auto"
        if mode == "app" or not self.has_system_tray:
            return "app"
        if mode == "system":
            return "system"
        return "app" if self.window.isActiveWindow() else "system"      # auto: без дублів

    def _deliver(self, title, text, kind):
        if self._target() == "app":
            self.toasts.add(title, text, kind)
            return
        ms = timeout_ms()
        if self.dbus:
            channel = kind_info(kind)[0]
            prev = self._slots.get(channel)
            nid = self.dbus.notify(title, text, kind, replaces=prev[0] if prev else 0, ms=ms,
                                   transient=bool(settings.get("notify_transient")))
            if prev:
                prev[1].stop()
            if nid and ms:
                # частина серверів (GNOME, Cinnamon) ігнорує таймаут — закриваємо самі
                t = QTimer(self, singleShot=True, interval=ms)
                t.timeout.connect(lambda c=channel, i=nid: self._expire(c, i))
                t.start()
                self._slots[channel] = (nid, t)
            elif nid:
                self._slots[channel] = (nid, QTimer(self))
            if nid:
                return
        if self.tray is not None:
            try:
                icon = {"warning": QSystemTrayIcon.MessageIcon.Warning, "error": QSystemTrayIcon.MessageIcon.Critical,
                        "offline": QSystemTrayIcon.MessageIcon.Critical}.get(kind_info(kind)[0],
                                                                             QSystemTrayIcon.MessageIcon.Information)
                self.tray.showMessage(title, text, icon, ms or 30_000)
                return
            except Exception:
                pass
        self.toasts.add(title, text, kind)

    def _expire(self, channel, nid):
        cur = self._slots.get(channel)
        if cur and cur[0] == nid:
            del self._slots[channel]
        if self.dbus:
            self.dbus.close(nid)

    def reposition(self):
        self.toasts.reposition()

    def shutdown(self):
        if self._save_timer.isActive():
            self.flush_history()
        try:
            self._flush_timer.stop()
            self.clear_all()
            if self.tray:
                self.tray.hide()
        except Exception:
            pass
