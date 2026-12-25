"""Віджети візуалізації протоколів: плитки, небосхил супутників, SNR, трек, канали RC, стіки, авіагоризонт."""
from core.i18n import _T, _TF
import math
import time

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel

from core.app_settings import settings
from core.theme import RADIUS, color
from core.ui import is_dark, set_secondary, theme_changed

# рівень значення плитки → семантичний токен теми (контраст AA в обох темах)
LVL = {"ok": "success", "warn": "warning", "bad": "danger", "info": "info"}


def _fg():
    return QColor(color("text"))


def _muted():
    return QColor(color("text_secondary"))


def _grid():
    return QColor(255, 255, 255, 28) if is_dark() else QColor(0, 0, 0, 22)


def _panel():
    return QColor(255, 255, 255, 10) if is_dark() else QColor(0, 0, 0, 6)


class Tile(QFrame):
    def __init__(self, title, tip=""):
        super().__init__()
        self.setObjectName("ptile")
        self._lvl = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(0)
        t = set_secondary(CaptionLabel(title))
        lay.addWidget(t)
        self.value = QLabel("—")
        f = self.value.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        f.setBold(True)
        self.value.setFont(f)
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.value)
        self.sub = set_secondary(CaptionLabel(""))
        lay.addWidget(self.sub)
        if tip:
            self.setToolTip(tip)
        self._restyle(force=True)
        settings.changed.connect(self._restyle)

    def set(self, value, sub="", lvl=None):
        self.value.setText(str(value))
        if lvl != self._lvl:
            self._lvl = lvl
            self._restyle(force=True)
        self.sub.setText(sub)

    def _restyle(self, force=False):
        if not theme_changed(self) and not force:
            return
        self.setStyleSheet(f"QFrame#ptile {{ background: {color('surface')}; border: 1px solid {color('border')};"
                           f" border-radius: {RADIUS['lg']}px; }}")
        self.value.setStyleSheet(f"color: {color(LVL[self._lvl])};" if self._lvl in LVL else
                                 f"color: {color('text')};")


class SkyPlot(QWidget):
    """Небосхил: центр — зеніт, коло — горизонт; північ угорі."""

    def __init__(self):
        super().__init__()
        self.sats = []
        self.colors = {}
        self.setMinimumSize(240, 240)

    def set_data(self, sats, colors):
        self.sats, self.colors = sats, colors
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        r = min(w, h) / 2 - 22
        c = QPointF(w / 2, h / 2)
        p.setPen(QPen(_grid(), 1))
        p.setBrush(_panel())
        p.drawEllipse(c, r, r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for el in (30, 60):
            rr = r * (90 - el) / 90
            p.drawEllipse(c, rr, rr)
        for az in range(0, 360, 45):
            a = math.radians(az)
            p.drawLine(c, QPointF(c.x() + r * math.sin(a), c.y() - r * math.cos(a)))
        p.setPen(_muted())
        f = p.font()
        f.setPointSizeF(8)
        p.setFont(f)
        for lab, az in ((_T("Пн"), 0), (_T("Сх"), 90), (_T("Пд"), 180), (_T("Зх"), 270)):
            a = math.radians(az)
            pt = QPointF(c.x() + (r + 12) * math.sin(a), c.y() - (r + 12) * math.cos(a))
            p.drawText(QRectF(pt.x() - 14, pt.y() - 8, 28, 16), Qt.AlignmentFlag.AlignCenter, lab)
        for s in self.sats:
            if s.get("elev") is None or s.get("az") is None or s["elev"] < 0:
                continue
            rr = r * (90 - s["elev"]) / 90
            a = math.radians(s["az"])
            pt = QPointF(c.x() + rr * math.sin(a), c.y() - rr * math.cos(a))
            col = QColor(self.colors.get(s["const"], "#94a3b8"))
            snr = s.get("snr") or 0
            rad = 6 + min(snr, 50) / 50 * 6
            if s.get("used"):
                p.setBrush(col)
                p.setPen(QPen(_fg(), 1.2))
            else:
                col.setAlpha(70 if snr else 40)
                p.setBrush(col)
                p.setPen(QPen(QColor(self.colors.get(s["const"], "#94a3b8")), 1))
            p.drawEllipse(pt, rad, rad)
            p.setPen(_fg())
            f.setPointSizeF(7)
            p.setFont(f)
            p.drawText(QRectF(pt.x() - 16, pt.y() - 7, 32, 14), Qt.AlignmentFlag.AlignCenter, str(s["prn"]))
        p.end()


class SnrBars(QWidget):
    def __init__(self):
        super().__init__()
        self.sats = []
        self.colors = {}
        self.setMinimumHeight(150)

    def set_data(self, sats, colors):
        self.sats = sorted(sats, key=lambda s: (s["const"], s["prn"] if isinstance(s["prn"], int) else 0))
        self.colors = colors
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        left, bottom, top = 28, 30, 18
        ph = h - bottom - top
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        for v in (0, 10, 20, 30, 40, 50):
            y = top + ph - ph * v / 50
            p.setPen(QPen(_grid(), 1))
            p.drawLine(QPointF(left, y), QPointF(w - 4, y))
            p.setPen(_muted())
            p.drawText(QRectF(0, y - 7, left - 4, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(v))
        p.drawText(QRectF(left, 0, w, top), Qt.AlignmentFlag.AlignLeft, _T("Сигнал/шум, дБ-Гц  (суцільні — використовуються у фіксі)"))
        n = max(1, len(self.sats))
        bw = min(26, (w - left - 8) / n)
        for i, s in enumerate(self.sats):
            x = left + 4 + i * bw
            snr = s.get("snr") or 0
            bh = ph * min(snr, 50) / 50
            col = QColor(self.colors.get(s["const"], "#94a3b8"))
            if not s.get("used"):
                col.setAlpha(90)
            p.fillRect(QRectF(x + 1, top + ph - bh, bw - 3, bh), col)
            p.setPen(_muted())
            p.save()
            p.translate(x + bw / 2, h - bottom + 4)
            p.drawText(QRectF(-bw / 2 - 4, 0, bw + 8, 12), Qt.AlignmentFlag.AlignCenter, str(s["prn"]))
            p.restore()
            if snr and bw > 16:
                p.setPen(_fg())
                p.drawText(QRectF(x, top + ph - bh - 13, bw, 12), Qt.AlignmentFlag.AlignCenter, str(snr))
        # легенда сузір'їв
        consts = sorted({s["const"] for s in self.sats})
        x = left
        for c in consts:
            p.fillRect(QRectF(x, h - 12, 9, 9), QColor(self.colors.get(c, "#94a3b8")))
            p.setPen(_muted())
            p.drawText(QRectF(x + 12, h - 15, 80, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, c)
            x += 16 + p.fontMetrics().horizontalAdvance(c) + 10
        if not self.sats:
            p.setPen(_muted())
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Даних про супутники ще немає (GSV / NAV-SAT)"))
        p.end()


class TrackView(QWidget):
    """Трек у локальних метрах навколо останньої точки з масштабною лінійкою."""

    def __init__(self):
        super().__init__()
        self.track = []
        self.setMinimumSize(240, 220)

    def set_data(self, track):
        self.track = list(track)[-5000:]
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), _panel())
        if not self.track:
            p.setPen(_muted())
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Трек з'явиться після фіксу"))
            p.end()
            return
        lat0, lon0 = self.track[-1][1], self.track[-1][2]
        k = math.cos(math.radians(lat0)) * 111320
        pts = [((lon - lon0) * k, (lat - lat0) * 110540) for _, lat, lon, *_ in self.track]
        ext = max(2.0, max(max(abs(x), abs(y)) for x, y in pts))
        scale = (min(w, h) / 2 - 20) / ext
        cx, cy = w / 2, h / 2
        # сітка й лінійка
        step = 10 ** math.floor(math.log10(ext))
        if ext / step < 2:
            step /= 2
        p.setPen(QPen(_grid(), 1))
        for i in range(-10, 11):
            d = i * step * scale
            if abs(d) < w / 2:
                p.drawLine(QPointF(cx + d, 0), QPointF(cx + d, h))
            if abs(d) < h / 2:
                p.drawLine(QPointF(0, cy + d), QPointF(w, cy + d))
        path = QPainterPath()
        for i, (x, y) in enumerate(pts):
            pt = QPointF(cx + x * scale, cy - y * scale)
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        p.setPen(QPen(QColor("#38bdf8"), 2))
        p.drawPath(path)
        x, y = pts[0]
        p.setBrush(QColor("#a3a3a3"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx + x * scale, cy - y * scale), 3, 3)
        p.setBrush(QColor("#f43f5e"))
        p.drawEllipse(QPointF(cx, cy), 5, 5)
        p.setPen(_muted())
        f = p.font()
        f.setPointSizeF(8)
        p.setFont(f)
        lab = _TF('{0:g} м', step) if step >= 1 else _TF('{0:g} см', step * 100)
        p.setPen(QPen(_fg(), 2))
        p.drawLine(QPointF(10, h - 12), QPointF(10 + step * scale, h - 12))
        p.setPen(_muted())
        p.drawText(QRectF(14 + step * scale, h - 20, 80, 16), Qt.AlignmentFlag.AlignLeft, lab)
        # розкид точок (для нерухомого приймача — фактична точність)
        if len(pts) > 5:
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            cep = sorted(math.hypot(a - mx, b - my) for a, b in pts)[len(pts) // 2]
            p.drawText(QRectF(8, 4, w - 16, 16), Qt.AlignmentFlag.AlignLeft,
                       _TF('точок: {0}   розкид (CEP50): {1:.1f} м   N ↑', len(pts), cep))
        p.end()


class ChannelBars(QWidget):
    def __init__(self, n=16, lo=988, hi=2012):
        super().__init__()
        self.values = []
        self.n, self.lo, self.hi = n, lo, hi
        self.names = {0: "Roll (A)", 1: "Pitch (E)", 2: "Throttle (T)", 3: "Yaw (R)"}
        self.setMinimumHeight(18 * n + 10)

    def set_range(self, lo, hi):
        self.lo, self.hi = lo, hi

    def set_values(self, values, n=None):
        self.values = values
        if n and n != self.n:
            self.n = n
            self.setMinimumHeight(18 * n + 10)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        f = p.font()
        f.setPointSizeF(8)
        p.setFont(f)
        lw, vw = 92, 48
        bw = w - lw - vw - 8
        span = self.hi - self.lo
        for i in range(self.n):
            y = 4 + i * 18
            v = self.values[i] if i < len(self.values) else None
            p.setPen(_muted())
            p.drawText(QRectF(0, y, lw - 6, 15), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"CH{i + 1} " + (self.names.get(i, "")))
            r = QRectF(lw, y + 2, bw, 11)
            p.fillRect(r, _panel())
            p.setPen(QPen(_grid(), 1))
            p.drawRect(r)
            mid = lw + bw / 2
            if v is not None:
                frac = max(0.0, min(1.0, (v - self.lo) / span))
                x = lw + bw * frac
                col = QColor("#38bdf8") if 0.02 < frac < 0.98 else QColor("#f59e0b")
                p.fillRect(QRectF(min(mid, x), y + 3, abs(x - mid), 9), col)
                p.setPen(_fg())
                p.drawText(QRectF(lw + bw + 6, y, vw, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, str(v))
            p.setPen(QPen(_muted(), 1))
            p.drawLine(QPointF(mid, y + 1), QPointF(mid, y + 14))
        p.end()


class Sticks(QWidget):
    """Два стіки (Mode 2): лівий — Yaw/Throttle, правий — Roll/Pitch."""

    def __init__(self):
        super().__init__()
        self.ch = []
        self.lo, self.hi = 988, 2012
        self.setMinimumSize(300, 150)

    def set_values(self, ch, lo=988, hi=2012):
        self.ch, self.lo, self.hi = ch, lo, hi
        self.update()

    def _n(self, i):
        if i >= len(self.ch) or self.ch[i] is None:
            return 0.0
        return max(-1.0, min(1.0, (self.ch[i] - (self.lo + self.hi) / 2) / ((self.hi - self.lo) / 2)))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        s = min(h - 24, w / 2 - 20)
        f = p.font()
        f.setPointSizeF(8)
        p.setFont(f)
        for k, (xi, yi, label) in enumerate(((3, 2, "Yaw / Throttle"), (0, 1, "Roll / Pitch"))):
            x0 = w / 4 + k * w / 2 - s / 2
            r = QRectF(x0, 4, s, s)
            p.setPen(QPen(_grid(), 1.5))
            p.setBrush(_panel())
            p.drawRoundedRect(r, 10, 10)
            p.drawLine(QPointF(r.center().x(), r.top()), QPointF(r.center().x(), r.bottom()))
            p.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
            if self.ch:
                pt = QPointF(r.center().x() + self._n(xi) * s / 2 * 0.92, r.center().y() - self._n(yi) * s / 2 * 0.92)
                p.setPen(QPen(QColor("#38bdf8"), 2))
                p.drawLine(r.center(), pt)
                p.setBrush(QColor("#38bdf8"))
                p.drawEllipse(pt, 8, 8)
            p.setPen(_muted())
            p.drawText(QRectF(x0, s + 6, s, 16), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class Horizon(QWidget):
    """Авіагоризонт: крен/тангаж + курс."""

    def __init__(self):
        super().__init__()
        self.roll = self.pitch = 0.0
        self.yaw = None
        self.valid = False
        self.setMinimumSize(200, 200)

    def set_att(self, roll_deg, pitch_deg, yaw_deg=None):
        self.roll, self.pitch, self.yaw, self.valid = roll_deg, pitch_deg, yaw_deg, True
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        r = min(w, h) / 2 - 6
        c = QPointF(w / 2, h / 2)
        clip = QPainterPath()
        clip.addEllipse(c, r, r)
        p.setClipPath(clip)
        p.translate(c)
        p.rotate(-self.roll)
        ppd = r / 45          # пікселів на градус тангажу
        off = self.pitch * ppd
        p.fillRect(QRectF(-2 * r, -2 * r + off, 4 * r, 2 * r), QColor("#3b82f6") if self.valid else QColor("#475569"))
        p.fillRect(QRectF(-2 * r, off, 4 * r, 2 * r), QColor("#a16207") if self.valid else QColor("#334155"))
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(-2 * r, off), QPointF(2 * r, off))
        f = p.font()
        f.setPointSizeF(7)
        p.setFont(f)
        for d in (-30, -20, -10, 10, 20, 30):
            y = off - d * ppd
            ln = r * (0.25 if d % 20 else 0.4)
            p.setPen(QPen(QColor("white"), 1))
            p.drawLine(QPointF(-ln / 2, y), QPointF(ln / 2, y))
            p.drawText(QRectF(ln / 2 + 3, y - 7, 24, 14), Qt.AlignmentFlag.AlignVCenter, str(d))
        p.resetTransform()
        p.setClipping(False)
        p.setPen(QPen(QColor("#fbbf24"), 3))
        p.drawLine(QPointF(c.x() - r * 0.45, c.y()), QPointF(c.x() - r * 0.12, c.y()))
        p.drawLine(QPointF(c.x() + r * 0.12, c.y()), QPointF(c.x() + r * 0.45, c.y()))
        p.drawEllipse(c, 3, 3)
        p.setPen(QPen(_grid(), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, r, r)
        # покажчик крену
        p.save()
        p.translate(c)
        p.rotate(-self.roll)
        p.setBrush(QColor("white"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(0, -r + 4), QPointF(-6, -r + 14), QPointF(6, -r + 14)]))
        p.restore()
        p.setPen(QColor("white") if self.valid else _muted())
        f.setPointSizeF(8.5)
        f.setBold(True)
        p.setFont(f)
        txt = _TF('крен {0:+.0f}°  тангаж {1:+.0f}°', self.roll, self.pitch) if self.valid else _T("немає даних орієнтації")
        p.drawText(QRectF(c.x() - r, c.y() + r * 0.5, 2 * r, 16), Qt.AlignmentFlag.AlignCenter, txt)
        if self.yaw is not None:
            p.drawText(QRectF(c.x() - r, c.y() - r * 0.72, 2 * r, 16), Qt.AlignmentFlag.AlignCenter,
                       _TF('курс {0:.0f}°', self.yaw % 360))
        p.end()


def age_text(ts):
    if not ts:
        return _T("немає")
    a = time.time() - ts
    return _T("щойно") if a < 1.5 else _TF('{0:.0f} с тому', a) if a < 120 else _TF('{0:.0f} хв тому', a / 60)
