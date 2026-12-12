"""Прості та швидкі графіки на QPainter (без додаткових залежностей → однаково працюють на
Windows / macOS / Linux і легко пакуються в exe/app)."""
from core.i18n import _T, _TF
import math
import time

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPalette
from PyQt6.QtWidgets import QWidget, QToolTip


def nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1
    span = hi - lo
    step = 10 ** math.floor(math.log10(span / n))
    for m in (1, 2, 2.5, 5, 10):
        if span / (step * m) <= n:
            step *= m
            break
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 0.001:
        ticks.append(round(v, 10))
        v += step
    return ticks


def fmt_time(ts, span):
    lt = time.localtime(ts)
    if span <= 36 * 3600:
        return time.strftime("%H:%M", lt)
    return time.strftime("%d.%m %H:%M", lt)


def _theme_colors(widget):
    pal = widget.palette()
    text = pal.color(QPalette.ColorRole.WindowText)
    base = pal.color(QPalette.ColorRole.Base)
    return text, base


def downsample(pts, target=700, agg="mean"):
    """[(ts, v|None)] → не більше ~target точок (середнє або максимум у кожному шматку). Можна викликати з потоку."""
    if len(pts) <= target * 2:
        return pts
    size = math.ceil(len(pts) / target)
    out = []
    for i in range(0, len(pts), size):
        chunk = pts[i:i + size]
        vals = [v for _, v in chunk if v is not None]
        ts = (chunk[0][0] + chunk[-1][0]) / 2
        if not vals:
            out.append((ts, None))
        else:
            out.append((ts, max(vals) if agg == "max" else sum(vals) / len(vals)))
    return out


def flag_runs(samples, lanes):
    """Для FlagTimeline: [(ts, throttled)] → {bit: [(від, до), ...]} — злиті інтервали, де біт був увімкнений.
    Рахується один раз при set_data (раніше — на кожну перемальовку, по всіх точках)."""
    valid = [(t, int(v)) for t, v in samples if v is not None]
    gaps = sorted(valid[i + 1][0] - valid[i][0] for i in range(len(valid) - 1))
    median = gaps[len(gaps) // 2] if gaps else 120
    cap = max(median * 3, 180)
    runs = {}
    for *_x, bit in lanes:
        mask, out = 1 << bit, []
        for j, (t, v) in enumerate(valid):
            if v & mask:
                nxt = valid[j + 1][0] if j + 1 < len(valid) else t + median
                end = min(nxt, t + cap)
                if out and out[-1][1] >= t - 1e-6:          # стикується з попереднім — зливаємо
                    out[-1] = (out[-1][0], max(out[-1][1], end))
                else:
                    out.append((t, end))
        runs[bit] = out
    return runs, bool(valid)


class _ChartBase(QWidget):
    ML, MR, MT, MB = 54, 16, 30, 26

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.t0 = time.time() - 3600
        self.t1 = time.time()
        self._hover_x = None

    def plot_rect(self):
        return QRectF(self.ML, self.MT, max(10, self.width() - self.ML - self.MR),
                      max(10, self.height() - self.MT - self.MB))

    def x_of(self, ts):
        r = self.plot_rect()
        span = max(1e-6, self.t1 - self.t0)
        return r.left() + (ts - self.t0) / span * r.width()

    def ts_of(self, x):
        r = self.plot_rect()
        return self.t0 + (x - r.left()) / max(1, r.width()) * (self.t1 - self.t0)

    def leaveEvent(self, e):
        self._hover_x = None
        self.update()

    def _draw_time_axis(self, p, text_col):
        r = self.plot_rect()
        span = self.t1 - self.t0
        p.setPen(QPen(text_col, 1))
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        n = max(2, int(r.width() // 110))
        grid = QColor(text_col)
        grid.setAlpha(35)
        for i in range(n + 1):
            ts = self.t0 + span * i / n
            x = self.x_of(ts)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.setPen(QPen(text_col, 1))
            label = fmt_time(ts, span)
            tw = p.fontMetrics().horizontalAdvance(label)
            xx = min(max(r.left(), x - tw / 2), self.width() - tw - 2)
            p.drawText(QPointF(xx, r.bottom() + 16), label)


class LineChart(_ChartBase):
    """Лінійний графік: title, одиниці, пороги (жовта/червона лінія), розриви при offline, підказка при наведенні."""

    def __init__(self, title, unit="", color="#38bdf8", y_min=None, y_max=None, thresholds=(),
                 agg="mean", decimals=1, min_height=170):
        super().__init__()
        self.title = title
        self.unit = unit
        self.color = QColor(color)
        self.y_min_fixed = y_min
        self.y_max_fixed = y_max
        self.thresholds = list(thresholds)       # [(value, "#hex", "label")]
        self.agg = agg
        self.decimals = decimals
        self.points = []                         # [(ts, value|None)]
        self.bands = []                          # [(ts_a, ts_b)] — періоди offline
        self.setMinimumHeight(min_height)

    # -------------------------------------------------------------- data
    def set_data(self, points, t0, t1, bands=None):
        self.t0, self.t1 = t0, max(t1, t0 + 1)
        self.bands = bands or []
        self.points = self._downsample(points, 700)
        self.update()

    def _downsample(self, pts, target):
        return downsample(pts, target, self.agg)

    def _stats(self):
        vals = [v for _, v in self.points if v is not None]
        if not vals:
            return None
        return vals[-1], min(vals), sum(vals) / len(vals), max(vals)

    # ------------------------------------------------------------- paint
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        text_col, base = _theme_colors(self)
        r = self.plot_rect()

        card = QColor(base)
        p.fillRect(self.rect(), card)

        # заголовок + статистика
        tf = QFont(self.font())
        tf.setBold(True)
        p.setFont(tf)
        p.setPen(self.color)
        p.drawText(QPointF(self.ML, 19), self.title)
        st = self._stats()
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        p.setPen(text_col)
        if st:
            d = self.decimals
            txt = (_TF("зараз {0}{1}   мін {2}   сер {3}   макс {4}", f"{st[0]:.{d}f}", self.unit, f"{st[1]:.{d}f}", f"{st[2]:.{d}f}", f"{st[3]:.{d}f}"))
            tw = p.fontMetrics().horizontalAdvance(txt)
            p.drawText(QPointF(self.width() - self.MR - tw, 19), txt)
        else:
            p.drawText(QPointF(self.ML + 140, 19), _T("немає даних за цей період"))

        vals = [v for _, v in self.points if v is not None]
        lo = self.y_min_fixed if self.y_min_fixed is not None else (min(vals) if vals else 0)
        hi = self.y_max_fixed if self.y_max_fixed is not None else (max(vals) if vals else 1)
        for tv, _, _ in self.thresholds:
            if self.y_max_fixed is None:
                hi = max(hi, tv * 1.02)
        if self.y_min_fixed is None:
            pad = (hi - lo) * 0.1 or 1
            lo = max(0, lo - pad) if lo >= 0 else lo - pad
        if self.y_max_fixed is None:
            hi = hi + ((hi - lo) * 0.08 or 1)
        ticks = nice_ticks(lo, hi, 4)
        lo, hi = min(lo, ticks[0]), max(hi, ticks[-1])

        def y_of(v):
            return r.bottom() - (v - lo) / max(1e-9, hi - lo) * r.height()

        grid = QColor(text_col)
        grid.setAlpha(35)
        p.setFont(f)
        for tv in ticks:
            if tv < lo or tv > hi:
                continue
            y = y_of(tv)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(text_col)
            lab = f"{tv:g}"
            p.drawText(QPointF(r.left() - 8 - p.fontMetrics().horizontalAdvance(lab), y + 4), lab)

        self._draw_time_axis(p, text_col)

        # offline-смуги
        for a, b in self.bands:
            xa, xb = max(r.left(), self.x_of(a)), min(r.right(), self.x_of(b))
            if xb > xa:
                band = QColor("#ef4444")
                band.setAlpha(45)
                p.fillRect(QRectF(xa, r.top(), xb - xa, r.height()), band)

        # пороги
        for tv, col, label in self.thresholds:
            if lo <= tv <= hi:
                y = y_of(tv)
                pen = QPen(QColor(col), 1, Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
                if label:
                    p.setPen(QColor(col))
                    p.drawText(QPointF(r.right() - p.fontMetrics().horizontalAdvance(label) - 4, y - 3), label)

        # лінія (з розривами при None та великих проміжках)
        p.setClipRect(r.adjusted(-2, -2, 2, 2))
        pts = [(t, v) for t, v in self.points]
        gaps = [pts[i + 1][0] - pts[i][0] for i in range(len(pts) - 1)]
        gaps_sorted = sorted(gaps)
        median = gaps_sorted[len(gaps_sorted) // 2] if gaps_sorted else 60
        max_gap = max(median * 6, 120)

        path = QPainterPath()
        area = []
        prev_t = None
        segs = []
        cur = []
        for t, v in pts:
            if v is None or (prev_t is not None and t - prev_t > max_gap):
                if cur:
                    segs.append(cur)
                cur = []
            if v is not None:
                cur.append((t, v))
            prev_t = t
        if cur:
            segs.append(cur)

        fill = QColor(self.color)
        fill.setAlpha(40)
        p.setPen(QPen(self.color, 1.8))
        for seg in segs:
            if len(seg) == 1:
                p.drawEllipse(QPointF(self.x_of(seg[0][0]), y_of(seg[0][1])), 2.2, 2.2)
                continue
            path = QPainterPath(QPointF(self.x_of(seg[0][0]), y_of(seg[0][1])))
            for t, v in seg[1:]:
                path.lineTo(QPointF(self.x_of(t), y_of(v)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            area_path = QPainterPath(path)
            area_path.lineTo(QPointF(self.x_of(seg[-1][0]), r.bottom()))
            area_path.lineTo(QPointF(self.x_of(seg[0][0]), r.bottom()))
            area_path.closeSubpath()
            p.fillPath(area_path, fill)
        p.setClipping(False)

        # hover
        if self._hover_x is not None and r.left() <= self._hover_x <= r.right() and self.points:
            ts = self.ts_of(self._hover_x)
            near = min((pt for pt in self.points if pt[1] is not None), key=lambda pt: abs(pt[0] - ts), default=None)
            if near and abs(self.x_of(near[0]) - self._hover_x) < 40:
                x, y = self.x_of(near[0]), y_of(near[1])
                p.setPen(QPen(text_col, 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                p.setBrush(self.color)
                p.setPen(QPen(QColor("#ffffff"), 1.5))
                p.drawEllipse(QPointF(x, y), 4, 4)
        p.end()

    def mouseMoveEvent(self, e):
        self._hover_x = e.position().x()
        r = self.plot_rect()
        if self.points and r.left() <= self._hover_x <= r.right():
            ts = self.ts_of(self._hover_x)
            near = min((pt for pt in self.points if pt[1] is not None), key=lambda pt: abs(pt[0] - ts), default=None)
            if near and abs(self.x_of(near[0]) - self._hover_x) < 40:
                QToolTip.showText(e.globalPosition().toPoint(),
                                  f"{time.strftime('%d.%m %H:%M:%S', time.localtime(near[0]))}\n"
                                  f"{self.title}: {near[1]:.{self.decimals}f}{self.unit}", self)
        self.update()


class FlagTimeline(_ChartBase):
    """Смуги станів у часі (недостатня напруга, тротлінг, обмеження частоти, перегрів)."""

    def __init__(self, lanes, min_height=120):
        super().__init__()
        self.lanes = lanes                       # [(label, "#hex", bit)]
        self.samples = []                        # [(ts, throttled|None)]
        self.setMinimumHeight(min_height)
        self.ML = 150

    def set_data(self, samples, t0, t1, runs=None):
        """samples — [(ts, throttled)]; або готові runs=(flag_runs(...)) з фонового потоку."""
        self.t0, self.t1 = t0, max(t1, t0 + 1)
        self.samples = samples
        self._runs, self._has = runs if runs is not None else flag_runs(samples, self.lanes)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        text_col, base = _theme_colors(self)
        p.fillRect(self.rect(), base)
        r = self.plot_rect()
        tf = QFont(self.font())
        tf.setBold(True)
        p.setFont(tf)
        p.setPen(QColor("#fbbf24"))
        p.drawText(QPointF(14, 19), _T("⚡ Живлення та охолодження у часі"))
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        self._draw_time_axis(p, text_col)

        lane_h = r.height() / max(1, len(self.lanes))
        runs = getattr(self, "_runs", {})
        for i, (label, color, bit) in enumerate(self.lanes):
            y0 = r.top() + i * lane_h
            p.setPen(text_col)
            p.drawText(QPointF(14, y0 + lane_h / 2 + 4), label)
            lane_bg = QColor(text_col)
            lane_bg.setAlpha(18)
            p.fillRect(QRectF(r.left(), y0 + 3, r.width(), lane_h - 6), lane_bg)
            col = QColor(color)
            col.setAlpha(210)
            for a, b in runs.get(bit, ()):
                xa, xb = self.x_of(a), self.x_of(b)
                p.fillRect(QRectF(xa, y0 + 3, max(2.0, xb - xa), lane_h - 6), col)
        if not getattr(self, "_has", False):
            p.setPen(text_col)
            p.drawText(QPointF(r.left() + 10, r.top() + 24), _T("немає даних vcgencmd (не Raspberry Pi OS або ще не було опитування)"))
        p.end()
