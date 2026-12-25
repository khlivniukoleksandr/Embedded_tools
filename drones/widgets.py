"""Віджети розділу «Дрони»: авіагоризонт із курсом, гео-карта (трек, місія, дім; підкладка OSM за бажанням),
графік рядів логу з курсором часу, смужка «приладу» (батарея, GPS…)."""
from core.i18n import _T, _TF
import math
import os

from PyQt6.QtCore import QPointF, QRectF, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QWidget

PLOT_COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#2dd4bf", "#fb7185", "#818cf8"]


def _fg(w):
    return w.palette().windowText().color()


# ====================================== авіагоризонт ======================================
class AttitudeIndicator(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(220, 220)
        self.roll = self.pitch = 0.0
        self.heading = None
        self.valid = False

    def set_attitude(self, roll, pitch, heading=None):
        self.roll, self.pitch, self.heading = roll or 0.0, pitch or 0.0, heading
        self.valid = roll is not None
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height()) - 8
        cx, cy = self.width() / 2, self.height() / 2
        r = side / 2
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), r, r)
        p.setClipPath(clip)
        p.translate(cx, cy)
        p.rotate(-self.roll)
        ppd = r / 45                                   # пікселів на градус тангажу
        off = self.pitch * ppd
        sky, ground = (QColor("#2563eb"), QColor("#92400e")) if self.valid else (QColor("#475569"), QColor("#334155"))
        p.fillRect(QRectF(-2 * r, -2 * r + off, 4 * r, 2 * r), sky)
        p.fillRect(QRectF(-2 * r, off, 4 * r, 2 * r), ground)
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(-2 * r, off), QPointF(2 * r, off))
        f = QFont(self.font())
        f.setPointSize(max(7, int(r / 14)))
        p.setFont(f)
        for deg in range(-40, 41, 10):
            if deg == 0:
                continue
            y = off - deg * ppd
            ln = r * (0.28 if deg % 20 == 0 else 0.16)
            p.setPen(QPen(QColor(255, 255, 255, 220), 1.4))
            p.drawLine(QPointF(-ln, y), QPointF(ln, y))
            if deg % 20 == 0:
                p.drawText(QPointF(ln + 4, y + 4), str(abs(deg)))
        p.resetTransform()
        p.setClipping(False)
        # шкала крену
        p.translate(cx, cy)
        p.setPen(QPen(QColor("white"), 1.5))
        for a in (-60, -45, -30, -20, -10, 0, 10, 20, 30, 45, 60):
            p.save()
            p.rotate(a)
            p.drawLine(QPointF(0, -r), QPointF(0, -r + (12 if a % 30 == 0 else 7)))
            p.restore()
        p.save()
        p.rotate(-self.roll)
        p.setBrush(QColor("#fbbf24"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(0, -r + 13), QPointF(-7, -r + 25), QPointF(7, -r + 25)]))
        p.restore()
        # силует апарата
        p.setPen(QPen(QColor("#fbbf24"), 4, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(-r * 0.55, 0), QPointF(-r * 0.18, 0))
        p.drawLine(QPointF(r * 0.18, 0), QPointF(r * 0.55, 0))
        p.drawLine(QPointF(-r * 0.18, 0), QPointF(0, r * 0.1))
        p.drawLine(QPointF(r * 0.18, 0), QPointF(0, r * 0.1))
        p.setBrush(QColor("#fbbf24"))
        p.drawEllipse(QPointF(0, 0), 3, 3)
        p.resetTransform()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 120), 3))
        p.drawEllipse(QPointF(cx, cy), r, r)
        # курс
        p.setPen(QPen(QColor("white"), 1))
        f.setBold(True)
        p.setFont(f)
        txt = (f"{self.heading:03.0f}°" if self.heading is not None else "---°") + \
              (_TF("  крен {0:+.0f}°  тангаж {1:+.0f}°", self.roll, self.pitch) if self.valid else "")
        tw = p.fontMetrics().horizontalAdvance(txt)
        box = QRectF(cx - tw / 2 - 8, cy + r * 0.62, tw + 16, p.fontMetrics().height() + 6)
        p.setBrush(QColor(0, 0, 0, 150))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, txt)
        if not self.valid:
            p.drawText(QRectF(cx - r, cy - r * 0.42, 2 * r, 24), Qt.AlignmentFlag.AlignCenter, _T("немає даних положення"))


# ====================================== гео-карта ======================================
def _merc(lat, lon, z):
    """→ пікселі Web Mercator на рівні z (тайли 256×256)."""
    n = 256 * (2 ** z)
    x = (lon + 180) / 360 * n
    lat = max(-85.05, min(85.05, lat))
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def _unmerc(x, y, z):
    n = 256 * (2 ** z)
    lon = x / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


class GeoMap(QWidget):
    """Карта WGS-84 у проєкції Web Mercator: трек, апарат зі стрілкою курсу, дім, точки місії, маркер курсора.
    Колесо — масштаб, ліва кнопка — зсув, подвійний клік — центр на апараті."""
    hovered = pyqtSignal(float, float)
    clicked = pyqtSignal(float, float)           # клік без перетягування (lat, lon)
    point_moved = pyqtSignal(int, float, float)  # перетягнуто точку плану (індекс у self.mission, lat, lon)
    point_picked = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 260)
        self.setMouseTracking(True)
        self.zoom = 17.0
        self.center = None              # (lat, lon)
        self.vehicle = None             # (lat, lon, heading)
        self.track = []                 # [(lat, lon)]
        self.home = None
        self.mission = []               # [(lat, lon, label)]
        self.marker = None              # (lat, lon) — синхронно з курсором графіка
        self.fence = []                 # [(lat, lon)] — полігон геозони
        self.rally = []                 # [(lat, lon)] — точки збору
        self.editable = False           # точки місії можна перетягувати
        self.selected = None
        self._press = None
        self._grab = None
        self.follow = True
        self.tiles_on = False
        self._tiles = {}
        self._pending = set()
        self._nam = None
        self._drag = None
        self._hover_ll = None

    # ------------------------------ дані ------------------------------
    def set_vehicle(self, lat, lon, heading=None):
        if lat is None or lon is None or (lat == 0 and lon == 0):
            return
        self.vehicle = (lat, lon, heading)
        if not self.track or abs(self.track[-1][0] - lat) + abs(self.track[-1][1] - lon) > 2e-6:
            self.track.append((lat, lon))
            del self.track[:-5000]
        if self.follow or self.center is None:
            self.center = (lat, lon)
        self.update()

    def set_track(self, pts, fit=True):
        self.track = [(a, b) for a, b in pts if a and b]
        if fit:
            self.fit()
        self.update()

    def set_mission(self, items):
        self.mission = items
        self.update()

    def set_marker(self, ll):
        self.marker = ll
        self.update()

    def clear(self):
        self.vehicle = self.home = self.marker = None
        self.track, self.mission, self.fence, self.rally = [], [], [], []
        self.update()

    def fit(self):
        pts = list(self.track) + [(a, b) for a, b, *_ in self.mission if a and b] + list(self.fence) + list(self.rally)
        if self.home:
            pts.append(self.home[:2])
        if not pts:
            return
        la = [p[0] for p in pts]
        lo = [p[1] for p in pts]
        self.center = ((min(la) + max(la)) / 2, (min(lo) + max(lo)) / 2)
        for z in range(19, 2, -1):
            x0, y0 = _merc(max(la), min(lo), z)
            x1, y1 = _merc(min(la), max(lo), z)
            if x1 - x0 < self.width() * 0.85 and y1 - y0 < self.height() * 0.85:
                self.zoom = float(z)
                break
        self.follow = False
        self.update()

    # ------------------------------ підкладка ------------------------------
    def set_tiles(self, on):
        self.tiles_on = on
        self.update()

    def _tile_dir(self):
        from core.app_paths import data_dir
        d = os.path.join(data_dir(), "map_tiles")
        os.makedirs(d, exist_ok=True)
        return d

    def _tile(self, z, x, y):
        key = (z, x, y)
        pm = self._tiles.get(key)
        if pm is not None:
            return pm
        path = os.path.join(self._tile_dir(), f"{z}_{x}_{y}.png")
        if os.path.exists(path):
            pm = QPixmap(path)
            if not pm.isNull():
                self._tiles[key] = pm
                return pm
        if key in self._pending or len(self._pending) > 12:
            return None
        from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
        if self._nam is None:
            self._nam = QNetworkAccessManager(self)
        from core.version import VERSION
        req = QNetworkRequest(QUrl(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"))
        req.setRawHeader(b"User-Agent", f"EmbeddedDevToolkit/{VERSION} (desktop; map preview)".encode())
        self._pending.add(key)
        rep = self._nam.get(req)
        rep.finished.connect(lambda r=rep, k=key, pth=path: self._tile_done(r, k, pth))
        return None

    def _tile_done(self, rep, key, path):
        self._pending.discard(key)
        data = bytes(rep.readAll())
        rep.deleteLater()
        pm = QPixmap()
        if data and pm.loadFromData(data):
            self._tiles[key] = pm
            try:
                with open(path, "wb") as f:
                    f.write(data)
            except OSError:
                pass
            self.update()

    # ------------------------------ малювання ------------------------------
    def _xy(self, lat, lon):
        z = int(self.zoom)
        sc = 2 ** (self.zoom - z)
        cx, cy = _merc(*self.center, z)
        x, y = _merc(lat, lon, z)
        return QPointF(self.width() / 2 + (x - cx) * sc, self.height() / 2 + (y - cy) * sc)

    def _ll(self, pt):
        z = int(self.zoom)
        sc = 2 ** (self.zoom - z)
        cx, cy = _merc(*self.center, z)
        return _unmerc(cx + (pt.x() - self.width() / 2) / sc, cy + (pt.y() - self.height() / 2) / sc, z)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = self.palette().window().color().lightness() < 128
        p.fillRect(self.rect(), QColor("#1f2937" if dark else "#e5e7eb"))
        if self.center is None:
            p.setPen(_fg(self))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Немає координат: чекаємо GPS або відкрийте лог"))
            return
        z = int(self.zoom)
        sc = 2 ** (self.zoom - z)
        if self.tiles_on and z <= 19:
            cx, cy = _merc(*self.center, z)
            x0 = cx - self.width() / 2 / sc
            y0 = cy - self.height() / 2 / sc
            for tx in range(int(x0 // 256), int((x0 + self.width() / sc) // 256) + 1):
                for ty in range(int(y0 // 256), int((y0 + self.height() / sc) // 256) + 1):
                    if ty < 0 or ty >= 2 ** z:
                        continue
                    pm = self._tile(z, tx % (2 ** z), ty)
                    if pm:
                        p.drawPixmap(QRectF((tx * 256 - x0) * sc, (ty * 256 - y0) * sc, 256 * sc, 256 * sc), pm,
                                     QRectF(pm.rect()))
        else:
            self._grid(p, dark)
        # геозона й точки збору
        if len(self.fence) > 1:
            poly = QPolygonF([self._xy(a, b) for a, b in self.fence])
            p.setPen(QPen(QColor("#ef4444"), 2))
            p.setBrush(QColor(239, 68, 68, 40))
            p.drawPolygon(poly)
        for a, b in self.fence:
            p.setPen(QPen(QColor("white"), 1))
            p.setBrush(QColor("#ef4444"))
            p.drawRect(QRectF(self._xy(a, b) - QPointF(4, 4), self._xy(a, b) + QPointF(4, 4)))
        for k, (a, b) in enumerate(self.rally):
            pt = self._xy(a, b)
            p.setPen(QPen(QColor("white"), 1.5))
            p.setBrush(QColor("#a855f7"))
            p.drawPolygon(QPolygonF([pt + QPointF(0, -10), pt + QPointF(9, 6), pt + QPointF(-9, 6)]))
            p.setPen(QColor("white"))
            p.drawText(QRectF(pt.x() - 8, pt.y() - 6, 16, 14), Qt.AlignmentFlag.AlignCenter, "R")
        # місія
        if self.mission:
            pts = [self._xy(a, b) for a, b, *_ in self.mission if a and b]
            p.setPen(QPen(QColor("#fbbf24"), 2, Qt.PenStyle.DashLine))
            for a, b in zip(pts, pts[1:]):
                p.drawLine(a, b)
            f = QFont(self.font())
            f.setBold(True)
            p.setFont(f)
            for k, (it, pt) in enumerate(zip([m for m in self.mission if m[0] and m[1]], pts)):
                p.setBrush(QColor("#fbbf24"))
                sel = self.selected is not None and len(it) > 2 and it[2] == self.selected
                p.setPen(QPen(QColor("#2563eb") if sel else QColor("#78350f"), 3 if sel else 1))
                p.drawEllipse(pt, 9, 9)
                p.setPen(QColor("#111827"))
                lbl = str(it[2]) if len(it) > 2 else str(k + 1)
                p.drawText(QRectF(pt.x() - 9, pt.y() - 9, 18, 18), Qt.AlignmentFlag.AlignCenter, lbl)
        # трек
        if len(self.track) > 1:
            path = QPainterPath(self._xy(*self.track[0]))
            step = max(1, len(self.track) // 3000)
            for ll in self.track[::step]:
                path.lineTo(self._xy(*ll))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 90), 5))
            p.drawPath(path)
            p.setPen(QPen(QColor("#f472b6"), 2.5))
            p.drawPath(path)
        if self.home:
            h = self._xy(*self.home[:2])
            p.setBrush(QColor("#22c55e"))
            p.setPen(QPen(QColor("white"), 2))
            p.drawEllipse(h, 8, 8)
            p.setPen(QColor("white"))
            p.drawText(QRectF(h.x() - 8, h.y() - 8, 16, 16), Qt.AlignmentFlag.AlignCenter, "H")
        if self.marker:
            m = self._xy(*self.marker)
            p.setBrush(QColor(56, 189, 248, 160))
            p.setPen(QPen(QColor("white"), 2))
            p.drawEllipse(m, 7, 7)
        if self.vehicle:
            v = self._xy(self.vehicle[0], self.vehicle[1])
            p.save()
            p.translate(v)
            p.rotate(self.vehicle[2] or 0)
            p.setBrush(QColor("#ef4444"))
            p.setPen(QPen(QColor("white"), 2))
            p.drawPolygon(QPolygonF([QPointF(0, -15), QPointF(10, 11), QPointF(0, 5), QPointF(-10, 11)]))
            p.restore()
        self._scale_bar(p)
        if self.tiles_on:
            p.setPen(QColor(0, 0, 0, 160))
            p.drawText(QRectF(0, self.height() - 18, self.width() - 6, 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "© OpenStreetMap contributors")
        if self._hover_ll:
            txt = f"{self._hover_ll[0]:.6f}, {self._hover_ll[1]:.6f}"
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 140))
            tw = p.fontMetrics().horizontalAdvance(txt)
            p.drawRoundedRect(QRectF(8, 8, tw + 14, 22), 5, 5)
            p.setPen(QColor("white"))
            p.drawText(QRectF(8, 8, tw + 14, 22), Qt.AlignmentFlag.AlignCenter, txt)

    def _m_per_px(self):
        return 156543.03392 * math.cos(math.radians(self.center[0])) / (2 ** self.zoom)

    def _grid(self, p, dark):
        mpp = self._m_per_px()
        step = 10.0
        while step / mpp < 60:
            step *= 2 if str(step)[0] in "15" else 2.5
        lat0, lon0 = self._ll(QPointF(0, self.height()))
        lat1, lon1 = self._ll(QPointF(self.width(), 0))
        dlat = step / 111320
        dlon = step / (111320 * max(0.01, math.cos(math.radians(self.center[0]))))
        p.setPen(QPen(QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 25), 1))
        la = math.floor(lat0 / dlat) * dlat
        while la <= lat1:
            y = self._xy(la, lon0).y()
            p.drawLine(QPointF(0, y), QPointF(self.width(), y))
            la += dlat
        lo = math.floor(lon0 / dlon) * dlon
        while lo <= lon1:
            x = self._xy(lat0, lo).x()
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            lo += dlon

    def _scale_bar(self, p):
        mpp = self._m_per_px()
        nice = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000]
        m = next((n for n in nice if n / mpp > 70), nice[-1])
        px = m / mpp
        x, y = 12, self.height() - 16
        p.setPen(QPen(QColor(0, 0, 0, 160), 4))
        p.drawLine(QPointF(x, y), QPointF(x + px, y))
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(x, y), QPointF(x + px, y))
        label = f"{m} m" if m < 1000 else f"{m / 1000:g} km"
        path = QPainterPath()
        path.addText(QPointF(x, y - 6), self.font(), label)
        p.setPen(QPen(QColor(0, 0, 0, 170), 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(QColor("white"))
        p.drawText(QPointF(x, y - 6), label)

    # ------------------------------ миша ------------------------------
    def wheelEvent(self, e):
        if self.center is None:
            return
        before = self._ll(e.position())
        self.zoom = max(3.0, min(20.0, self.zoom + (0.5 if e.angleDelta().y() > 0 else -0.5)))
        after = self._ll(e.position())
        self.center = (self.center[0] + before[0] - after[0], self.center[1] + before[1] - after[1])
        self.update()

    def _hit(self, pos):
        """Індекс точки місії під курсором (або None)."""
        best, bd = None, 12.0
        for k, m in enumerate(self.mission):
            if not (m[0] and m[1]):
                continue
            q = self._xy(m[0], m[1])
            d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
            if d <= bd:
                best, bd = k, d
        return best

    def mousePressEvent(self, e):
        self._drag = e.position()
        self._press = e.position()
        self._grab = self._hit(e.position()) if self.editable and self.center is not None else None
        if self._grab is not None:
            self.point_picked.emit(self._grab)

    def mouseMoveEvent(self, e):
        if self.center is None:
            return
        if self._grab is not None and e.buttons():
            ll = self._ll(e.position())
            m = self.mission[self._grab]
            self.mission[self._grab] = (ll[0], ll[1], *m[2:])
            self._hover_ll = ll
            self.update()
            return
        if self._drag is not None and e.buttons():
            d = e.position() - self._drag
            self._drag = e.position()
            c = self._xy(*self.center)
            self.center = self._ll(QPointF(c.x() - d.x(), c.y() - d.y()))
            self.follow = False
        self._hover_ll = self._ll(e.position())
        self.hovered.emit(*self._hover_ll)
        self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None
        moved = self._press is not None and math.hypot(e.position().x() - self._press.x(),
                                                       e.position().y() - self._press.y()) > 4
        if self._grab is not None:
            if moved:
                m = self.mission[self._grab]
                self.point_moved.emit(self._grab, m[0], m[1])
        elif not moved and self.center is not None and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(*self._ll(e.position()))
        self._grab = self._press = None

    def mouseDoubleClickEvent(self, _e):
        if self.vehicle:
            self.center = self.vehicle[:2]
            self.follow = True
        else:
            self.fit()
        self.update()

    def leaveEvent(self, _e):
        self._hover_ll = None
        self.update()


# ====================================== графік рядів ======================================
class SeriesPlot(QWidget):
    """Кілька рядів, кожен зі своєю віссю часу (як у логах). Курсор — вертикальна лінія; сигнал cursor(t).
    Колесо — масштаб по часу, перетягування — зсув, подвійний клік — показати все."""
    cursor = pyqtSignal(float)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(240)
        self.setMouseTracking(True)
        self.series = []                # [(назва, [t], [v])]
        self.events = []                # [(t, текст)] — режими, повідомлення
        self.t0 = self.t1 = 0.0
        self.full = (0.0, 1.0)
        self.cur = None
        self._drag = None

    def set_series(self, series, events=()):
        self.series = [(n, t, v) for n, t, v in series if t]
        self.events = list(events)
        ts = [x for _n, t, _v in self.series for x in (t[0], t[-1])]
        self.full = (min(ts), max(ts)) if ts else (0.0, 1.0)
        if self.full[1] <= self.full[0]:
            self.full = (self.full[0], self.full[0] + 1)
        self.t0, self.t1 = self.full
        self.update()

    def _rect(self):
        return QRectF(60, 10, max(10, self.width() - 72), max(10, self.height() - 34 - 16 * ((len(self.series) + 2) // 3)))

    def _x(self, t, r):
        return r.left() + (t - self.t0) / max(1e-9, self.t1 - self.t0) * r.width()

    def _t(self, x, r):
        return self.t0 + (x - r.left()) / max(1, r.width()) * (self.t1 - self.t0)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = _fg(self)
        r = self._rect()
        if not self.series:
            p.setPen(fg)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Оберіть поля зліва, щоб побудувати графік"))
            return
        vals = []
        vis = []
        for name, t, v in self.series:
            pts = [(a, b) for a, b in zip(t, v) if self.t0 <= a <= self.t1 and isinstance(b, (int, float))
                   and not isinstance(b, bool) and math.isfinite(b)]
            step = max(1, len(pts) // 2000)
            pts = pts[::step]
            vis.append((name, pts))
            vals += [b for _a, b in pts]
        lo, hi = (min(vals), max(vals)) if vals else (0, 1)
        if hi - lo < 1e-9:
            lo, hi = lo - 1, hi + 1
        pad = (hi - lo) * 0.05
        lo, hi = lo - pad, hi + pad

        def Y(v):
            return r.bottom() - (v - lo) / (hi - lo) * r.height()
        grid = QColor(fg)
        grid.setAlpha(35)
        txt = QColor(fg)
        txt.setAlpha(170)
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        for i in range(5):
            v = lo + (hi - lo) * i / 4
            y = Y(v)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(txt)
            p.drawText(QRectF(0, y - 8, r.left() - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{v:.4g}")
        for i in range(6):
            t = self.t0 + (self.t1 - self.t0) * i / 5
            x = self._x(t, r)
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.setPen(txt)
            lab = f"{t:.1f} s" if self.t1 - self.t0 < 600 else f"{int(t // 60)}:{int(t % 60):02d}"
            p.drawText(QRectF(x - 40, r.bottom() + 2, 80, 16), Qt.AlignmentFlag.AlignCenter, lab)
        # події (режими)
        for t, label in self.events:
            if t is None or not self.t0 <= t <= self.t1:
                continue
            x = self._x(t, r)
            p.setPen(QPen(QColor(251, 191, 36, 150), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.save()
            p.translate(x + 3, r.top() + 4)
            p.rotate(90)
            p.setPen(QColor("#f59e0b"))
            p.drawText(QPointF(0, 0), str(label)[:20])
            p.restore()
        for k, (name, pts) in enumerate(vis):
            if len(pts) < 2:
                continue
            col = QColor(PLOT_COLORS[k % len(PLOT_COLORS)])
            path = QPainterPath(QPointF(self._x(pts[0][0], r), Y(pts[0][1])))
            for a, b in pts[1:]:
                path.lineTo(QPointF(self._x(a, r), Y(b)))
            p.setPen(QPen(col, 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        # легенда
        ly = r.bottom() + 20
        lx = r.left()
        for k, (name, _t, _v) in enumerate(self.series):
            col = QColor(PLOT_COLORS[k % len(PLOT_COLORS)])
            val = ""
            if self.cur is not None:
                val = self._value_at(k, self.cur)
            label = f"{name}{('  ' + val) if val else ''}"
            w = p.fontMetrics().horizontalAdvance(label) + 26
            if lx + w > r.right() and lx > r.left():
                lx, ly = r.left(), ly + 16
            p.fillRect(QRectF(lx, ly + 4, 12, 4), col)
            p.setPen(txt)
            p.drawText(QPointF(lx + 16, ly + 10), label)
            lx += w
        if self.cur is not None and self.t0 <= self.cur <= self.t1:
            x = self._x(self.cur, r)
            p.setPen(QPen(fg, 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.drawText(QPointF(x + 4, r.top() + 12), f"{self.cur:.2f} s")

    def _value_at(self, k, t):
        _n, ts, vs = self.series[k]
        import bisect
        i = bisect.bisect_left(ts, t)
        i = min(max(0, i), len(ts) - 1)
        v = vs[i]
        return f"{v:.4g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else ""

    def wheelEvent(self, e):
        r = self._rect()
        t = self._t(e.position().x(), r)
        k = 0.8 if e.angleDelta().y() > 0 else 1.25
        self.t0 = max(self.full[0], t - (t - self.t0) * k)
        self.t1 = min(self.full[1], t + (self.t1 - t) * k)
        if self.t1 - self.t0 < 1e-3:
            self.t1 = self.t0 + 1e-3
        self.update()

    def mousePressEvent(self, e):
        self._drag = e.position().x()

    def mouseReleaseEvent(self, _e):
        self._drag = None

    def mouseMoveEvent(self, e):
        r = self._rect()
        if self._drag is not None and e.buttons():
            dt = (self._drag - e.position().x()) / max(1, r.width()) * (self.t1 - self.t0)
            span = self.t1 - self.t0
            self.t0 = min(max(self.full[0], self.t0 + dt), self.full[1] - span)
            self.t1 = self.t0 + span
            self._drag = e.position().x()
        self.cur = self._t(e.position().x(), r)
        self.cursor.emit(self.cur)
        self.update()

    def mouseDoubleClickEvent(self, _e):
        self.t0, self.t1 = self.full
        self.update()


class Gauge(QWidget):
    """Компактний «прилад»: назва, велике значення, підпис, смуга заповнення з кольором стану."""

    def __init__(self, title, unit=""):
        super().__init__()
        self.title, self.unit = title, unit
        self.value_txt, self.sub, self.frac, self.kind = "—", "", None, "dim"
        self.setMinimumSize(130, 74)

    def set(self, value_txt, sub="", frac=None, kind="ok"):
        self.value_txt, self.sub, self.frac, self.kind = value_txt, sub, frac, kind
        self.update()

    def paintEvent(self, _e):
        from core.ui import kind_color
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        from core.theme import RADIUS, color
        fg = QColor(color("text"))
        # плитка як картка дизайн-системи: тло surface, рамка border, підписи — другорядний текст
        p.setBrush(QColor(color("surface")))
        p.setPen(QPen(QColor(color("border")), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), RADIUS["lg"], RADIUS["lg"])
        col = QColor(kind_color(self.kind) or fg.name())
        sub = QColor(color("text_secondary"))
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        p.setPen(sub)
        p.drawText(QRectF(10, 6, self.width() - 20, 16), Qt.AlignmentFlag.AlignLeft, self.title.upper())
        f2 = QFont(self.font())
        f2.setPointSize(f.pointSize() + 7)
        f2.setBold(True)
        p.setFont(f2)
        p.setPen(col if self.kind not in ("dim", "ok") else fg)
        p.drawText(QRectF(10, 20, self.width() - 20, 30), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"{self.value_txt}{(' ' + self.unit) if self.unit and self.value_txt != '—' else ''}")
        p.setFont(f)
        p.setPen(sub)
        p.drawText(QRectF(10, 50, self.width() - 20, 16), Qt.AlignmentFlag.AlignLeft, self.sub)
        if self.frac is not None:
            w = self.width() - 20
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(128, 128, 128, 50))
            p.drawRoundedRect(QRectF(10, self.height() - 7, w, 3), 1.5, 1.5)
            p.setBrush(QBrush(col))
            p.drawRoundedRect(QRectF(10, self.height() - 7, w * max(0.0, min(1.0, self.frac)), 3), 1.5, 1.5)


# ====================================== спектр (FFT) ======================================
class SpectrumPlot(QWidget):
    """Амплітудний спектр одного чи кількох рядів: вісь X — Гц, Y — амплітуда; піки підписані."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(420, 240)
        self.setMouseTracking(True)
        self.curves = []          # [(назва, freqs, amp, peaks)]
        self.hover = None

    def set_curves(self, curves):
        self.curves = list(curves)
        self.update()

    def _rect(self):
        return QRectF(56, 10, max(10, self.width() - 70), max(10, self.height() - 52))

    def _fmax(self):
        return max((c[1][-1] for c in self.curves if c[1]), default=1.0) or 1.0

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = _fg(self)
        r = self._rect()
        if not self.curves:
            p.setPen(fg)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Немає даних для спектра"))
            return
        fmax = self._fmax()
        amax = max((max(c[2][1:] or [0]) for c in self.curves), default=1.0) or 1.0
        amax *= 1.08

        def X(f):
            return r.left() + f / fmax * r.width()

        def Y(a):
            return r.bottom() - a / amax * r.height()
        grid = QColor(fg)
        grid.setAlpha(35)
        txt = QColor(fg)
        txt.setAlpha(170)
        f = QFont(self.font())
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        for i in range(5):
            a = amax * i / 4
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), Y(a)), QPointF(r.right(), Y(a)))
            p.setPen(txt)
            p.drawText(QRectF(0, Y(a) - 8, r.left() - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{a:.3g}")
        step = next(s for s in (10, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000) if fmax / s <= 10) if fmax <= 50000 else fmax / 10
        k = 0.0
        while k <= fmax + 1e-9:
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(X(k), r.top()), QPointF(X(k), r.bottom()))
            p.setPen(txt)
            p.drawText(QRectF(X(k) - 30, r.bottom() + 2, 60, 16), Qt.AlignmentFlag.AlignCenter, f"{k:g}")
            k += step
        p.drawText(QRectF(r.right() - 60, r.bottom() + 16, 60, 16), Qt.AlignmentFlag.AlignRight, _T("Гц"))
        for n, (name, fr, am, peaks) in enumerate(self.curves):
            col = QColor(PLOT_COLORS[n % len(PLOT_COLORS)])
            if len(fr) < 2:
                continue
            path = QPainterPath(QPointF(X(fr[0]), Y(am[0])))
            for a, b in zip(fr[1:], am[1:]):
                path.lineTo(QPointF(X(a), Y(min(b, amax))))
            p.setPen(QPen(col, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            for pf, pa in peaks:
                p.setPen(QPen(col, 1))
                p.setBrush(col)
                p.drawEllipse(QPointF(X(pf), Y(pa)), 3.5, 3.5)
                p.setPen(fg)
                p.drawText(QPointF(X(pf) + 6, Y(pa) + 4), _TF("{0:.0f} Гц", pf))
        lx, ly = r.left(), r.bottom() + 30
        for n, (name, *_rest) in enumerate(self.curves):
            col = QColor(PLOT_COLORS[n % len(PLOT_COLORS)])
            p.fillRect(QRectF(lx, ly + 4, 12, 4), col)
            p.setPen(txt)
            p.drawText(QPointF(lx + 16, ly + 10), name)
            lx += p.fontMetrics().horizontalAdvance(name) + 30
        if self.hover is not None and r.left() <= self.hover <= r.right():
            fq = (self.hover - r.left()) / r.width() * fmax
            p.setPen(QPen(fg, 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(self.hover, r.top()), QPointF(self.hover, r.bottom()))
            p.drawText(QPointF(self.hover + 4, r.top() + 12), _TF("{0:.1f} Гц", fq))

    def mouseMoveEvent(self, e):
        self.hover = e.position().x()
        self.update()

    def leaveEvent(self, _e):
        self.hover = None
        self.update()
