"""Швидкий перехід (Ctrl+K): пошук профілів і дій — Enter виконує вибране."""
from core.i18n import _T
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QListWidget, QListWidgetItem, QLabel
from qfluentwidgets import LineEdit

STATE_COLOR = {"online": "#22c55e", "offline": "#ef4444", "auth": "#f59e0b", "unknown": "#6b7280"}


class Entry:
    def __init__(self, label, detail="", keywords="", callback=None, state=None, hidden_until_match=False, icon=""):
        self.label, self.detail, self.keywords = label, detail, keywords
        self.callback, self.state = callback, state
        self.hidden_until_match = hidden_until_match
        self.icon = icon


def score(entry, tokens):
    """None — не підходить; менше — краще."""
    hay = f"{entry.label} {entry.detail} {entry.keywords}".lower()
    total = 0
    for t in tokens:
        i = hay.find(t)
        if i < 0:
            return None
        total += i + (0 if entry.label.lower().startswith(t) else 5)
    return total


class QuickSwitcher(QDialog):
    def __init__(self, parent, entries, placeholder=None):
        super().__init__(parent)
        self.entries = entries
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.resize(640, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)
        self.input = LineEdit()
        self.input.setPlaceholderText(placeholder or
                                      _T("Назва, IP, #тег — або дія: «метрики», «перезапустити», «логи», «обрані»…"))
        self.input.textChanged.connect(self._refresh)
        self.input.installEventFilter(self)
        lay.addWidget(self.input)
        self.list = QListWidget()
        self.list.itemActivated.connect(lambda *_: self._run())
        self.list.itemClicked.connect(lambda *_: self._run())
        lay.addWidget(self.list, 1)
        hint = QLabel(_T("↑↓ вибір • Enter виконати • Esc закрити"))
        hint.setStyleSheet("color:#7d8590;font-size:11px;")
        lay.addWidget(hint)
        self._shown = []
        self._refresh()
        if parent is not None:
            g = parent.geometry()
            self.move(g.center().x() - self.width() // 2, g.top() + 90)

    def _refresh(self, *_):
        tokens = [t for t in self.input.text().lower().split() if t]
        ranked = []
        for i, e in enumerate(self.entries):
            if e.hidden_until_match and not tokens:
                continue
            sc = score(e, tokens) if tokens else i
            if sc is not None:
                ranked.append((sc, i, e))
        ranked.sort(key=lambda x: (x[0], x[1]))
        self._shown = [e for _, _, e in ranked[:60]]
        self.list.clear()
        for e in self._shown:
            it = QListWidgetItem(f"{e.icon} {e.label}".strip() + (f"    —  {e.detail}" if e.detail else ""))
            self.list.addItem(it)
        if self._shown:
            self.list.setCurrentRow(0)

    def eventFilter(self, obj, ev):
        if obj is self.input and ev.type() == QEvent.Type.KeyPress:
            k = ev.key()
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                row = self.list.currentRow() + (1 if k == Qt.Key.Key_Down else -1)
                self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
                return True
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._run()
                return True
            if k == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, ev)

    def _run(self):
        row = self.list.currentRow()
        if 0 <= row < len(self._shown):
            cb = self._shown[row].callback
            self.accept()
            if cb:
                cb()

    def showEvent(self, e):
        super().showEvent(e)
        self.input.setFocus()
