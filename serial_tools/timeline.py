"""Шкала часу під терміналом: скільки рядків прийшло в кожен момент, де помилки, попередження й мітки.
Клік або перетягування — перейти в терміналі до рядка, прийнятого в цей момент."""
from bisect import bisect_left

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QTextBlockUserData, QTextCursor
from PyQt6.QtWidgets import QToolTip, QWidget

from core.i18n import _T
from core.ui import kind_color
from . import timefmt

STATE_WARN, STATE_ERR, STATE_MARK = 1, 2, 3


class TsData(QTextBlockUserData):
    __slots__ = ("ts",)

    def __init__(self, ts):
        super().__init__()
        self.ts = ts


class TimelineBar(QWidget):
    jumped = pyqtSignal(int)        # номер блоку

    def __init__(self, term, parent=None):
        super().__init__(parent)
        self.term = term
        self.setFixedHeight(30)
        self.setMouseTracking(True)
        self.setToolTip(_T("Шкала часу термінала: висота — кількість рядків; червоне — помилки, жовте — попередження, "
                           "фіолетове — мітки. Клік — перейти до цього моменту."))
        self.ts = []          # час кожного блоку (за зростанням)
        self.blocks = []      # номер блоку
        self.events = []      # (ts, state)
        self.t0 = self.t1 = None
        self.dirty = True

    def rebuild(self):
        """Зібрати мітки з блоків термінала (викликається з таймера, лише коли вкладка видима)."""
        ts, blocks, events = [], [], []
        b = self.term.document().firstBlock()
        last = None
        while b.isValid():
            d = b.userData()
            t = getattr(d, "ts", None)
            if t is not None:
                if last is None or t >= last:
                    ts.append(t)
                    blocks.append(b.blockNumber())
                    last = t
                st = b.userState()
                if st in (STATE_WARN, STATE_ERR, STATE_MARK):
                    events.append((t, st))
            b = b.next()
        self.ts, self.blocks, self.events = ts, blocks, events
        self.t0, self.t1 = (ts[0], ts[-1]) if ts else (None, None)
        self.update()

    def _x(self, t):
        span = max(1e-6, self.t1 - self.t0)
        return 4 + (t - self.t0) / span * (self.width() - 8)

    def _t(self, x):
        span = max(1e-6, self.t1 - self.t0)
        return self.t0 + max(0.0, min(1.0, (x - 4) / max(1, self.width() - 8))) * span

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        w, h = self.width(), self.height()
        base = self.palette().window().color()
        p.fillRect(0, 0, w, h, base.darker(108) if base.lightness() > 128 else base.lighter(118))
        fg = self.palette().windowText().color()
        if not self.ts or self.t1 <= self.t0:
            p.setPen(QColor(fg.red(), fg.green(), fg.blue(), 120))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("шкала часу з'явиться, коли прийдуть рядки"))
            return
        bins = max(1, (w - 8) // 3)
        counts = [0] * bins
        span = self.t1 - self.t0
        for t in self.ts:
            counts[min(bins - 1, int((t - self.t0) / span * bins))] += 1
        mx = max(counts) or 1
        col = QColor(kind_color("info") or "#38bdf8")
        col.setAlpha(150)
        for i, c in enumerate(counts):
            if c:
                bh = max(2, int((h - 17) * c / mx))
                p.fillRect(QRectF(4 + i * 3, h - 4 - bh, 2, bh), col)
        colors = {STATE_ERR: QColor(kind_color("err") or "#ef4444"), STATE_WARN: QColor(kind_color("warn") or "#f59e0b"),
                  STATE_MARK: QColor(kind_color("sys"))}
        for t, st in self.events:
            x = self._x(t)
            p.setPen(colors[st])
            p.drawLine(int(x), 2 if st == STATE_MARK else h // 2, int(x), h - 2)
        p.setPen(QColor(fg.red(), fg.green(), fg.blue(), 150))
        f = p.font()
        f.setPointSizeF(max(7.0, f.pointSizeF() - 2))
        p.setFont(f)
        p.drawText(6, 11, timefmt.hms(self.t0, ms=False))
        p.drawText(QRectF(0, 0, w - 6, 13), Qt.AlignmentFlag.AlignRight, timefmt.hms(self.t1, ms=False))

    def block_at(self, x):
        if not self.ts:
            return None
        t = self._t(x)
        i = min(len(self.ts) - 1, bisect_left(self.ts, t))
        if i > 0 and abs(self.ts[i - 1] - t) < abs(self.ts[i] - t):
            i -= 1
        return self.blocks[i]

    def mousePressEvent(self, e):
        self._jump(e.position().x())

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._jump(x)
        if self.ts:
            QToolTip.showText(e.globalPosition().toPoint(), timefmt.smart(self._t(x)), self)

    def _jump(self, x):
        n = self.block_at(x)
        if n is None:
            return
        b = self.term.document().findBlockByNumber(n)
        if not b.isValid():
            return
        c = QTextCursor(b)
        c.select(QTextCursor.SelectionType.LineUnderCursor)
        self.term.setTextCursor(c)
        self.term.centerCursor()
        self.jumped.emit(n)

