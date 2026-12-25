"""Вкладка «Кілька портів»: 2–4 порти одночасно на одній шкалі часу.

Основний порт монітора показується тут автоматично; додаткові відкриваються прямо з вкладки. Кожен рядок —
час прийому, кольорова мітка порту, текст. Режим сніфера: два USB-UART на RX і TX однієї лінії — видно, хто кому
що відповів. Надіслати можна в будь-який з портів."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton, ToolButton,
    TransparentPushButton,
)
from qfluentwidgets import FluentIcon as FIF
from core.app_settings import settings
from core.ui import escape_text_to_bytes, is_dark, kind_color, mono_font, set_secondary, theme_changed

from . import timefmt
from .ports import PortRegistry, PortWatcher
from .serial_io import BAUD_RATES, LINE_ENDINGS, SerialWorker

COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#2dd4bf"]
# ті самі відтінки, притемнені для світлої теми (контраст AA на білому)
COLORS_LIGHT = {"#38bdf8": "#0369a1", "#f472b6": "#be185d", "#a3e635": "#4d7c0f", "#fbbf24": "#b45309",
                "#c084fc": "#7e22ce", "#2dd4bf": "#0f766e"}


def display_color(col):
    """Колір порту для поточної теми (у даних зберігається варіант для темної)."""
    return col if is_dark() else COLORS_LIGHT.get(col, col)
OWNER = "multiport"


class _Splitter:
    """Байти → рядки (\\n, \\r\\n, \\r); незавершений хвіст віддається після паузи."""

    def __init__(self):
        self.buf = bytearray()
        self.ts = None
        self.dec = None

    def feed(self, data, ts):
        out = []
        if not self.buf:
            self.ts = ts
        self.buf += data
        while True:
            i = min([x for x in (self.buf.find(b"\n"), self.buf.find(b"\r")) if x >= 0], default=-1)
            if i < 0:
                break
            line = bytes(self.buf[:i])
            j = i + 1
            if self.buf[i:i + 2] == b"\r\n":
                j = i + 2
            del self.buf[:j]
            out.append((self.ts, line.decode("utf-8", "replace")))
            self.ts = ts
        if len(self.buf) > 4096:
            out.append((self.ts, bytes(self.buf).decode("utf-8", "replace")))
            self.buf.clear()
        return out

    def flush(self, now, gap=0.25):
        if self.buf and self.ts is not None and now - self.ts > gap:
            line = bytes(self.buf).decode("utf-8", "replace")
            self.buf.clear()
            return [(self.ts, line)]
        return []


class MultiPortPanel(QWidget):
    MAIN = "main"

    def __init__(self, send_main=None, parent=None):
        super().__init__(parent)
        self.send_main = send_main          # функція(bytes) → bool — відправка в основний порт
        self.ports = {}                     # name → {"worker", "split", "color", "rx", "tx"}
        self.main_name = None
        self.lines = []                     # (ts, name, dir, text) — для збереження
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.port = EditableComboBox()
        self.port.setPlaceholderText(_T("додатковий порт, напр. /dev/ttyUSB1"))
        self.port.setMinimumWidth(200)
        bar.addWidget(self.port, 2)
        self.baud = EditableComboBox()
        self.baud.addItems([str(b) for b in BAUD_RATES])
        self.baud.setText("115200")
        bar.addWidget(self.baud)
        self.alias = LineEdit()
        self.alias.setPlaceholderText(_T("мітка, напр. GPS"))
        self.alias.setMaximumWidth(140)
        bar.addWidget(self.alias)
        b = PrimaryPushButton(FIF.ADD, _T("Відкрити"))
        b.clicked.connect(self.add_from_ui)
        bar.addWidget(b)
        self.chk_main = CheckBox(_T("основний порт"))
        self.chk_main.setChecked(True)
        self.chk_main.setToolTip(_T("Показувати тут і дані основного порту монітора"))
        bar.addWidget(self.chk_main)
        self.chk_tx = CheckBox(_T("відправлене"))
        self.chk_tx.setChecked(True)
        bar.addWidget(self.chk_tx)
        bar.addStretch(1)
        b = ToolButton(FIF.BROOM)
        b.setToolTip(_T("Очистити"))
        b.clicked.connect(self.clear)
        bar.addWidget(b)
        b = PushButton(FIF.SAVE, _T("Зберегти"))
        b.setToolTip(_T("Усі рядки з датою, часом і портом"))
        b.clicked.connect(self.save)
        bar.addWidget(b)
        lay.addLayout(bar)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        lay.addLayout(self.chips)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(mono_font(10.5))
        self.view.setMaximumBlockCount(20000)
        self.view.setUndoRedoEnabled(False)
        lay.addWidget(self.view, 1)
        send = QHBoxLayout()
        self.target = ComboBox()
        self.target.setMinimumWidth(140)
        send.addWidget(self.target)
        self.edit = LineEdit()
        self.edit.setPlaceholderText(_T("надіслати в обраний порт (\\n, \\xNN)…"))
        self.edit.returnPressed.connect(self.send_current)
        send.addWidget(self.edit, 1)
        self.eol = ComboBox()
        self.eol.addItems(list(LINE_ENDINGS))
        self.eol.setCurrentIndex(1 if len(LINE_ENDINGS) > 1 else 0)
        send.addWidget(self.eol)
        b = PushButton(_T("Надіслати"))
        b.clicked.connect(self.send_current)
        send.addWidget(b)
        lay.addLayout(send)
        self.hint = CaptionLabel(_T("Сніфер UART: під'єднайте RX одного адаптера до лінії TX пристрою А, а RX другого — до TX "
                              "пристрою Б (спільна земля) — тут буде видно розмову обох сторін з точним часом."))
        self.hint.setWordWrap(True)
        set_secondary(self.hint)
        lay.addWidget(self.hint)
        self._pending = []
        self._timer = QTimer(self, interval=60, timeout=self._flush)
        self._timer.start()
        theme_changed(self)
        settings.changed.connect(self._on_theme)

    def _on_theme(self):
        if theme_changed(self):
            self._refresh_chips()
        PortWatcher.instance().changed.connect(self._on_ports)
        self._on_ports(PortWatcher.instance().ports)
        self._refresh_targets()

    # ------------------------------ порти ------------------------------
    def _on_ports(self, ports):
        cur = self.port.text()
        self.port.blockSignals(True)
        self.port.clear()
        for p in ports:
            self.port.addItem(p.device)
        self.port.setText(cur)
        self.port.blockSignals(False)

    def _color(self, name):
        used = {p["color"] for p in self.ports.values()}
        for c in COLORS:
            if c not in used:
                return c
        return COLORS[len(self.ports) % len(COLORS)]

    def add_from_ui(self):
        dev = self.port.text().strip()
        if not dev:
            return
        try:
            baud = int(self.baud.text())
        except ValueError:
            baud = 115200
        self.add_port(dev, baud, self.alias.text().strip() or None)
        self.alias.clear()

    def add_port(self, device, baud=115200, alias=None, worker=None):
        """Відкрити додатковий порт. worker — для тестів (об'єкт з сигналами data/error/closed, write(), stop())."""
        name = alias or device.rsplit("/", 1)[-1]
        if name in self.ports:
            self._sys(_TF("{0} вже відкрито", name))
            return None
        owner = PortRegistry.instance().owner_of(device) if worker is None else None
        if owner and owner != OWNER:
            self._sys(_TF("Порт {0} вже зайнятий ({1}) — оберіть інший або відключіть його там", device, owner), "err")
            return None
        w = worker or SerialWorker(device, baud)
        e = {"worker": w, "split": _Splitter(), "color": self._color(name), "device": device, "rx": 0, "tx": 0}
        self.ports[name] = e
        w.data.connect(lambda d, ts, n=name: self._on_data(n, d, ts))
        w.error.connect(lambda t, n=name: self._sys(f"{n}: {t}", "err"))
        w.closed.connect(lambda why, n=name: self._on_closed(n, why))
        if worker is None:
            PortRegistry.instance().claim(device, OWNER)
            w.start()
        self._sys(_TF("{0}: відкрито {1} @ {2}", name, device, baud))
        self._refresh_chips()
        self._refresh_targets()
        return name

    def remove_port(self, name):
        e = self.ports.pop(name, None)
        if not e:
            return
        try:
            e["worker"].stop()
            if hasattr(e["worker"], "wait"):
                e["worker"].wait(1500)
        except Exception:
            pass
        PortRegistry.instance().release(e["device"], OWNER)
        self._refresh_chips()
        self._refresh_targets()

    def _on_closed(self, name, why):
        if name in self.ports:
            self._sys(_TF("{0}: закрито{1}", name, f" ({why})" if why else ""), "warn" if why else "sys")
            self.remove_port(name)

    def _refresh_chips(self):
        while self.chips.count():
            it = self.chips.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for name, e in self.ports.items():
            b = TransparentPushButton(FIF.CLOSE, f"● {name}")
            b.setToolTip(_TF("{0} — закрити", e["device"]))
            b.setStyleSheet(f"PushButton {{ color: {display_color(e['color'])}; font-weight: 600; background: transparent;"
                            f" border: none; padding: 4px 10px 4px 32px; }}")
            b.clicked.connect(lambda _=False, n=name: self.remove_port(n))
            self.chips.addWidget(b)
        self.chips.addStretch(1)

    def _refresh_targets(self):
        cur = self.target.currentData() if self.target.count() else None
        self.target.clear()
        if self.main_name:
            self.target.addItem(f"→ {self.main_name}", userData=self.MAIN)
        for name in self.ports:
            self.target.addItem(f"→ {name}", userData=name)
        i = self.target.findData(cur) if cur else -1
        self.target.setCurrentIndex(max(0, i))

    def set_main(self, name):
        """Основний порт монітора підключено (name) або відключено (None)."""
        self.main_name = name
        self._refresh_targets()

    # ------------------------------ дані ------------------------------
    def _on_data(self, name, data, ts):
        e = self.ports.get(name)
        if not e:
            return
        e["rx"] += len(data)
        for t, line in e["split"].feed(data, ts):
            self._pending.append((t, name, "rx", line))

    def feed_main(self, ts, text):
        if self.main_name and self.chk_main.isChecked():
            self._pending.append((ts, self.main_name, "rx", text))

    def _flush(self):
        now = time.time()
        for name, e in self.ports.items():
            for t, line in e["split"].flush(now):
                self._pending.append((t, name, "rx", line))
        if not self._pending:
            return
        items = sorted(self._pending, key=lambda x: x[0])
        self._pending = []
        self.lines.extend(items)
        if len(self.lines) > 100000:
            del self.lines[:50000]
        cur = QTextCursor(self.view.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        dim = QTextCharFormat()
        dim.setForeground(QColor(kind_color("dim") or "gray"))
        for ts, name, d, text in items:
            if d == "tx" and not self.chk_tx.isChecked():
                continue
            if not self.view.document().isEmpty():
                cur.insertBlock()
            cur.insertText(timefmt.hms(ts) + "  ", dim)
            tag = QTextCharFormat()
            col = self._name_color(name)
            tag.setForeground(QColor(col))
            tag.setFontWeight(700)
            cur.insertText(f"{name:>8} {'→' if d == 'tx' else '│'} ", tag)
            f = QTextCharFormat()
            if d == "tx":
                f.setForeground(QColor(col))
            elif d == "sys":
                f.setForeground(QColor(kind_color("dim") or "gray"))
            cur.insertText(text, f)
        cur.endEditBlock()
        sb = self.view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _name_color(self, name):
        e = self.ports.get(name)
        if e:
            return display_color(e["color"])
        if name == self.main_name:
            return kind_color("dim")
        return kind_color("dim") or "gray"

    def _sys(self, text, kind="sys"):
        self._pending.append((time.time(), "──", "sys", text))

    # ------------------------------ відправка ------------------------------
    def send_current(self):
        text = self.edit.text()
        data = escape_text_to_bytes(text) + LINE_ENDINGS.get(self.eol.currentText(), b"")
        if self.send_to(self.target.currentData(), data, text):
            self.edit.clear()

    def send_to(self, target, data, shown=None):
        if target == self.MAIN:
            ok = bool(self.send_main and self.send_main(data))
            name = self.main_name
        else:
            e = self.ports.get(target)
            ok = False
            if e:
                try:
                    e["worker"].write(data)
                    e["tx"] += len(data)
                    ok = True
                except Exception as ex:      # noqa: BLE001
                    self._sys(f"{target}: {ex}", "err")
            name = target
        if ok:
            self._pending.append((time.time(), name, "tx", shown if shown is not None else data.decode("utf-8", "replace")))
        return ok

    # ------------------------------ інше ------------------------------
    def clear(self):
        self.view.clear()
        self.lines.clear()

    def save(self, path=None):
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти"), time.strftime("multiport_%Y%m%d_%H%M%S.log"),
                                                  _T("Текст (*.log *.txt)"))
        if not path:
            return
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            for ts, name, d, text in self.lines:
                f.write(f"[{timefmt.full(ts)}] [{name}] {'TX: ' if d == 'tx' else ''}{text}\n")

    def shutdown(self):
        for name in list(self.ports):
            self.remove_port(name)
