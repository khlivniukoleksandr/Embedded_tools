"""Живий графік чисел із Serial (як Arduino Serial Plotter / Teleplot), на QPainter без залежностей.

Розпізнає рядки:
    23.5 41 1013            → серії "1", "2", "3"
    23.5,41,1013            → те саме (роздільник , ; таб пробіл)
    temp:23.5 hum:41        → іменовані серії (також '=' та Teleplot '>temp:23.5')
"""
from core.i18n import _T
import math
import re
from collections import deque

from PyQt6.QtCore import Qt, QPointF, QRectF, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPalette
from PyQt6.QtWidgets import QWidget

PALETTE = ["#38bdf8", "#f59e0b", "#22c55e", "#ef4444", "#a855f7", "#ec4899", "#14b8a6", "#eab308",
           "#6366f1", "#f97316", "#84cc16", "#06b6d4"]

_NUM = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?"
_NAMED = re.compile(r"([A-Za-z_][\w.\-/\[\]]*)\s*[:=]\s*(" + _NUM + r")")
_ESP_PREFIX = re.compile(r"^[EWIDV] \(\d+\) [^:]*:\s*")
_NUMS = re.compile(r"(?<![\w.])(" + _NUM + r")(?![\w.])")


def parse_line(line: str):
    """→ list[(name, value)] або []."""
    s = line.strip()
    if not s:
        return []
    if s.startswith(">"):
        s = s[1:]
    s = _ESP_PREFIX.sub("", s)   # «I (1234) tag: …» — час ESP-IDF не є даними
    named = _NAMED.findall(s)
    if named:
        out = []
        for n, v in named:
            try:
                out.append((n, float(v)))
            except ValueError:
                pass
        return out
    # неіменовані числа беремо, лише якщо рядок переважно з чисел (інакше це звичайний лог)
    rest = _NUMS.sub("", s)
    letters = sum(ch.isalpha() for ch in rest)
    if letters > max(12, len(s) * 0.3):
        return []
    vals = []
    for i, v in enumerate(_NUMS.findall(s)):
        try:
            f = float(v)
        except ValueError:
            continue
        if math.isfinite(f):
            vals.append((str(len(vals) + 1), f))
    return vals


def nice_ticks(lo, hi, n=6):
    if not math.isfinite(lo) or not math.isfinite(hi):
        return [0]
    if hi <= lo:
        hi = lo + 1
    span = hi - lo
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    step = mag
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            break
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 1e-6 and len(ticks) < 40:
        ticks.append(v)
        v += step
    return ticks


def fmt_num(v):
    a = abs(v)
    if a == 0:
        return "0"
    if a >= 1e6 or a < 1e-3:
        return f"{v:.3g}"
    if a >= 100:
        return f"{v:.0f}"
    if a >= 1:
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{v:.4f}".rstrip("0").rstrip(".")


class Series:
    def __init__(self, name, color, maxlen):
        self.name = name
        self.color = color
        self.values = deque(maxlen=maxlen)   # (index, value)
        self.visible = True

    def stats(self):
        if not self.values:
            return None
        vs = [v for _, v in self.values]
        return {"last": vs[-1], "min": min(vs), "max": max(vs), "avg": sum(vs) / len(vs), "n": len(vs)}


class LivePlot(QWidget):
    series_added = pyqtSignal(str)
    ML, MR, MT, MB = 62, 14, 14, 26

    def __init__(self, max_points=500):
        super().__init__()
        self.setMinimumHeight(160)
        self.setMouseTracking(True)
        self.max_points = max_points
        self.series = {}
        self.counter = 0
        self.paused = False
        self.auto_y = True
        self.y_lo, self.y_hi = 0.0, 100.0
        self._hover = None

    # ----------------------------- дані -----------------------------
    def set_max_points(self, n):
        self.max_points = max(20, int(n))
        for s in self.series.values():
            s.values = deque(s.values, maxlen=self.max_points)
        self.update()

    def clear(self):
        self.series.clear()
        self.counter = 0
        self.update()

    def add_samples(self, pairs):
        if self.paused or not pairs:
            return
        self.counter += 1
        for name, v in pairs:
            s = self.series.get(name)
            if s is None:
                s = Series(name, PALETTE[len(self.series) % len(PALETTE)], self.max_points)
                self.series[name] = s
                self.series_added.emit(name)
            s.values.append((self.counter, v))

    def set_visible(self, name, vis):
        if name in self.series:
            self.series[name].visible = vis
            self.update()

    def to_csv(self):
        names = list(self.series)
        rows = {}
        for n in names:
            for i, v in self.series[n].values:
                rows.setdefault(i, {})[n] = v
        lines = ["sample," + ",".join(names)]
        for i in sorted(rows):
            lines.append(str(i) + "," + ",".join("" if n not in rows[i] else repr(rows[i][n]) for n in names))
        return "\n".join(lines) + "\n"

    # ---------------------------- малювання ----------------------------
    def _range(self):
        vis = [s for s in self.series.values() if s.visible and s.values]
        if not vis:
            return 0, 1, 0, 1
        x1 = self.counter
        x0 = max(1, x1 - self.max_points + 1)
        if self.auto_y:
            vals = [v for s in vis for i, v in s.values if i >= x0]
            if not vals:
                return x0, x1, 0, 1
            lo, hi = min(vals), max(vals)
            if hi - lo < 1e-9:
                lo, hi = lo - 1, hi + 1
            pad = (hi - lo) * 0.08
            lo, hi = lo - pad, hi + pad
        else:
            lo, hi = self.y_lo, self.y_hi
        return x0, max(x0 + 1, x1), lo, hi

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        text = pal.color(QPalette.ColorRole.WindowText)
        base = pal.color(QPalette.ColorRole.Base)
        p.fillRect(self.rect(), base)
        r = QRectF(self.ML, self.MT, max(10, self.width() - self.ML - self.MR), max(10, self.height() - self.MT - self.MB))
        x0, x1, lo, hi = self._range()

        grid = QColor(text)
        grid.setAlpha(35)
        dim = QColor(text)
        dim.setAlpha(150)
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() * 0.85))
        p.setFont(f)

        def y_of(v):
            return r.bottom() - (v - lo) / (hi - lo) * r.height()

        def x_of(i):
            return r.left() + (i - x0) / max(1, (x1 - x0)) * r.width()

        for t in nice_ticks(lo, hi):
            if t < lo or t > hi:
                continue
            y = y_of(t)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(dim)
            p.drawText(QRectF(0, y - 8, self.ML - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, fmt_num(t))
        for t in nice_ticks(x0, x1, 8):
            if t < x0 or t > x1:
                continue
            x = x_of(t)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.setPen(dim)
            p.drawText(QRectF(x - 30, r.bottom() + 4, 60, 16), Qt.AlignmentFlag.AlignCenter, str(int(t)))
        if lo < 0 < hi:
            p.setPen(QPen(dim, 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(r.left(), y_of(0)), QPointF(r.right(), y_of(0)))

        if not self.series:
            p.setPen(dim)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       _T("Чекаю на числа…\nФормати: «1.5 2 3», «a:1,b:2», «>temp:23.4»"))
            p.end()
            return

        p.setClipRect(r.adjusted(-2, -2, 2, 2))
        for s in self.series.values():
            if not s.visible or not s.values:
                continue
            path = QPainterPath()
            started = False
            pts = [(i, v) for i, v in s.values if i >= x0]
            step = max(1, len(pts) // int(max(50, r.width())))
            for k in range(0, len(pts), step):
                i, v = pts[k]
                pt = QPointF(x_of(i), y_of(v))
                if not started:
                    path.moveTo(pt)
                    started = True
                else:
                    path.lineTo(pt)
            p.setPen(QPen(QColor(s.color), 1.8))
            p.drawPath(path)
            if pts and len(pts) < 60:
                p.setBrush(QColor(s.color))
                for i, v in pts:
                    p.drawEllipse(QPointF(x_of(i), y_of(v)), 2.2, 2.2)
                p.setBrush(Qt.BrushStyle.NoBrush)
        p.setClipping(False)

        if self._hover is not None and r.contains(self._hover):
            idx = round(x0 + (self._hover.x() - r.left()) / r.width() * (x1 - x0))
            x = x_of(idx)
            p.setPen(QPen(dim, 1, Qt.PenStyle.DotLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            rows = []
            for s in self.series.values():
                if not s.visible:
                    continue
                for i, v in reversed(s.values):
                    if i == idx:
                        rows.append((s, v))
                        break
                    if i < idx:
                        break
            if rows:
                lines = [f"#{idx}"] + [f"{s.name}: {fmt_num(v)}" for s, v in rows]
                fm = p.fontMetrics()
                w = max(fm.horizontalAdvance(t) for t in lines) + 26
                h = fm.height() * len(lines) + 10
                bx = x + 10 if x + 10 + w < r.right() else x - 10 - w
                box = QRectF(bx, r.top() + 6, w, h)
                bg = QColor(base)
                bg.setAlpha(235)
                p.setPen(QPen(grid, 1))
                p.setBrush(bg)
                p.drawRoundedRect(box, 6, 6)
                p.setBrush(Qt.BrushStyle.NoBrush)
                y = box.top() + 5
                for k, t in enumerate(lines):
                    if k:
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(QColor(rows[k - 1][0].color))
                        p.drawEllipse(QPointF(box.left() + 10, y + fm.height() / 2), 4, 4)
                        p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(text)
                    p.drawText(QPointF(box.left() + 18, y + fm.ascent()), t)
                    y += fm.height()
        p.end()

    def mouseMoveEvent(self, e):
        self._hover = e.position()
        self.update()

    def leaveEvent(self, e):
        self._hover = None
        self.update()
