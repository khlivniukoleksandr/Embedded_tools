"""Розділ ROS 2 — додаткові вкладки: огляд робота, карта (як 2D-вигляд RViz), lifecycle і launch, actions,
перегляд rosbag без відтворення, micro-ROS агент, міст Serial ↔ ROS 2."""
from core.i18n import _T, _TF
import base64
import math
import re
import time
import zlib

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QDoubleSpinBox, QFileDialog, QGridLayout,
                             QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem,
                             QPlainTextEdit, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (
    CaptionLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton, StrongBodyLabel, ToolButton,
)
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, Chip, LogView, copy_text, kind_color, mono_font, set_font_px, set_secondary, theme_changed
from core.theme import FONT_PX, RADIUS, color

from core.app_settings import settings


def _ro(text):
    it = QTableWidgetItem(str(text))
    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return it


def _table(headers, stretch=0):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    hh = t.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    hh.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    return t


def flat(d, prefix="", out=None):
    out = [] if out is None else out
    if isinstance(d, dict):
        for k, v in d.items():
            flat(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(d, list):
        for i, v in enumerate(d):
            flat(v, f"{prefix}[{i}]", out)
    else:
        out.append((prefix, d))
    return out


def yaw_of(q):
    x, y, z, w = (q.get(k, 0.0) for k in ("x", "y", "z", "w"))
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def quat_from_yaw(yaw):
    return {"x": 0.0, "y": 0.0, "z": math.sin(yaw / 2), "w": math.cos(yaw / 2)}


class _Tab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page

    @property
    def link(self):
        return self.page.link

    def on_graph(self, g):
        pass

    def on_connected(self, ok):
        pass

    def error(self, text):
        self.page.status(text, "err")

    def topics_of(self, g, *types):
        return sorted(t["name"] for t in g.get("topics", []) if any(x in types for x in t.get("types", [])))


# =============================== огляд робота ===============================
DIAG_LEVEL = {0: ("OK", "ok"), 1: ("WARN", "warn"), 2: ("ERROR", "err"), 3: ("STALE", "dim")}
NAV2_NODES = ("bt_navigator", "controller_server", "planner_server", "behavior_server", "amcl", "map_server",
              "slam_toolbox", "velocity_smoother", "smoother_server", "waypoint_follower")


class RobotTab(_Tab):
    """Батарея, рух (одометрія), діагностика, стан Nav2 і «здоров'я» ключових тем — одним екраном."""

    def __init__(self, page):
        super().__init__(page)
        self.active = False
        self.odom_last = None
        self.dist = 0.0
        self.health = list(settings.get("ros2_health") or [])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.btn = PrimaryPushButton(FIF.PLAY, _T("Стежити"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        bar.addWidget(self.btn)
        bar.addWidget(QLabel(_T("Батарея:")))
        self.bat_topic = EditableComboBox()
        self.bat_topic.setText(settings.get("ros2_battery_topic") or "/battery_state")
        self.bat_topic.setMinimumWidth(160)
        bar.addWidget(self.bat_topic)
        bar.addWidget(QLabel(_T("Одометрія:")))
        self.odom_topic = EditableComboBox()
        self.odom_topic.setText(settings.get("ros2_odom_topic") or "/odom")
        self.odom_topic.setMinimumWidth(140)
        bar.addWidget(self.odom_topic)
        bar.addStretch(1)
        lay.addLayout(bar)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.c_bat = Card(_T("Батарея"))
        self.l_bat = set_font_px(QLabel("—"), FONT_PX["title"], QFont.Weight.Bold)
        self.l_bat2 = CaptionLabel("")
        set_secondary(self.l_bat2)
        self.c_bat.body.addWidget(self.l_bat)
        self.c_bat.body.addWidget(self.l_bat2)
        self.c_mov = Card(_T("Рух"))
        self.l_mov = set_font_px(QLabel("—"), FONT_PX["title"], QFont.Weight.Bold)
        self.l_mov2 = CaptionLabel("")
        set_secondary(self.l_mov2)
        self.l_mov2.setFont(mono_font(9.5))
        self.c_mov.body.addWidget(self.l_mov)
        self.c_mov.body.addWidget(self.l_mov2)
        self.c_nav = Card(_T("Nav2"))
        self.l_nav = QLabel(_T("вузлів Nav2 не видно"))
        self.l_nav.setWordWrap(True)
        self.c_nav.body.addWidget(self.l_nav)
        self.c_diag = Card(_T("/diagnostics"))
        self.l_diag = StrongBodyLabel("—")
        self.diag_list = QListWidget()
        self.diag_list.setMaximumHeight(150)
        self.c_diag.body.addWidget(self.l_diag)
        self.c_diag.body.addWidget(self.diag_list)
        grid.addWidget(self.c_bat, 0, 0)
        grid.addWidget(self.c_mov, 0, 1)
        grid.addWidget(self.c_nav, 0, 2)
        grid.addWidget(self.c_diag, 1, 0, 1, 2)
        hc = Card(_T("Частоти тем"), _T("Мінімальна частота для кожної важливої теми — нижче неї тема червона"))
        self.htable = _table([_T("Тема"), _T("Мін. Гц"), _T("Зараз"), ""], 0)
        self.htable.setMaximumHeight(200)
        hc.body.addWidget(self.htable)
        hr = QHBoxLayout()
        self.h_topic = EditableComboBox()
        self.h_topic.setPlaceholderText("/scan")
        hr.addWidget(self.h_topic, 1)
        self.h_min = QDoubleSpinBox()
        self.h_min.setRange(0.1, 10000)
        self.h_min.setValue(5)
        self.h_min.setSuffix(" Hz")
        hr.addWidget(self.h_min)
        b = ToolButton(FIF.ADD)
        b.setToolTip(_T("Додати"))
        b.clicked.connect(self._add_health)
        hr.addWidget(b)
        b = ToolButton(FIF.DELETE)
        b.setToolTip(_T("Видалити"))
        b.clicked.connect(self._del_health)
        hr.addWidget(b)
        hc.body.addLayout(hr)
        grid.addWidget(hc, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)
        lay.addStretch(1)
        self.rates = {}
        self._fill_health()
        self._nav_timer = QTimer(self, interval=5000, timeout=self._poll_nav)

    def on_graph(self, g):
        names = [t["name"] for t in g.get("topics", [])]
        for cb, types in ((self.bat_topic, ("sensor_msgs/msg/BatteryState",)),
                          (self.odom_topic, ("nav_msgs/msg/Odometry",))):
            cur = cb.text()
            opts = self.topics_of(g, *types)
            if [cb.itemText(i) for i in range(cb.count())] != opts:
                cb.clear()
                cb.addItems(opts)
                cb.setText(cur if cur else (opts[0] if opts else ""))
        cur = self.h_topic.text()
        if self.h_topic.count() != len(names):
            self.h_topic.clear()
            self.h_topic.addItems(names)
            self.h_topic.setText(cur)
        if not self.health and names:
            for t, hz in (("/scan", 5), ("/odom", 10), ("/tf", 10), ("/imu", 50), ("/imu/data", 50), ("/camera/image_raw", 5)):
                if t in names:
                    self.health.append({"topic": t, "min": hz})
            if self.health:
                self._fill_health()
        nodes = {n.rsplit("/", 1)[-1] for n in g.get("nodes", [])}
        found = [n for n in NAV2_NODES if n in nodes]
        self._nav_nodes = [n for n in g.get("nodes", []) if n.rsplit("/", 1)[-1] in NAV2_NODES]
        if not found:
            self.l_nav.setText(_T("вузлів Nav2 не видно"))
        elif not getattr(self, "_nav_states", None):
            self.l_nav.setText(_TF("вузли: {0}", ", ".join(found)))

    def on_connected(self, ok):
        if not ok:
            self.btn.setChecked(False)

    def _toggle(self, on):
        self.active = on
        self.btn.setText(_T("Зупинити") if on else _T("Стежити"))
        self.btn.setIcon(FIF.PAUSE if on else FIF.PLAY)
        settings.put(ros2_battery_topic=self.bat_topic.text().strip(), ros2_odom_topic=self.odom_topic.text().strip())
        sids = ["robot:bat", "robot:odom", "robot:diag"] + [f"robot:hz:{h['topic']}" for h in self.health]
        if not on:
            for sid in sids:
                self.link.request("unsub", lambda *_: None, sid=sid)
            self._nav_timer.stop()
            return
        topics = {t["name"] for t in self.page.graph.get("topics", [])}

        def sub(sid, topic, **kw):
            if topic in topics:
                self.link.request("sub", lambda ok, r, t=topic: None if ok else self.error(f"{t}: {r}"), sid=sid,
                                  topic=topic, **kw)
        sub("robot:bat", self.bat_topic.text().strip(), max_hz=2)
        sub("robot:odom", self.odom_topic.text().strip(), max_hz=5)
        sub("robot:diag", "/diagnostics", max_hz=2, trunc=200)
        for h in self.health:
            sub(f"robot:hz:{h['topic']}", h["topic"], mode="stats")
        self.odom_last = None
        self._nav_timer.start()
        self._poll_nav()

    def on_msg(self, ev):
        sid, d = ev.get("sid", ""), ev.get("data") or {}
        if sid == "robot:bat":
            pct = d.get("percentage")
            pct = pct * 100 if isinstance(pct, (int, float)) and pct <= 1.0 else pct
            v, cur = d.get("voltage"), d.get("current")
            txt = f"{pct:.0f} %" if isinstance(pct, (int, float)) and not math.isnan(pct) else "—"
            col = kind_color("err" if isinstance(pct, (int, float)) and pct < 20 else "ok")
            self.l_bat.setText(f"<span style='color:{col}'>{txt}</span>")
            parts = []
            if isinstance(v, (int, float)):
                parts.append(f"{v:.2f} V")
            if isinstance(cur, (int, float)) and not math.isnan(cur):
                parts.append(f"{cur:+.2f} A")
            st = {0: _T("невідомо"), 1: _T("заряджається"), 2: _T("розряджається"), 3: _T("не заряджається"),
                  4: _T("повна")}.get(d.get("power_supply_status"), "")
            if st:
                parts.append(st)
            self.l_bat2.setText(" · ".join(parts))
        elif sid == "robot:odom":
            tw = (d.get("twist") or {}).get("twist") or {}
            lin, ang = tw.get("linear") or {}, tw.get("angular") or {}
            pose = (d.get("pose") or {}).get("pose") or {}
            p, q = pose.get("position") or {}, pose.get("orientation") or {}
            vx = lin.get("x", 0.0)
            self.l_mov.setText(f"{vx:+.2f} " + _T("м/с") + f"  ·  {ang.get('z', 0.0):+.2f} " + _T("рад/с"))
            x, y = p.get("x", 0.0), p.get("y", 0.0)
            if self.odom_last is not None:
                self.dist += math.hypot(x - self.odom_last[0], y - self.odom_last[1])
            self.odom_last = (x, y)
            self.l_mov2.setText(f"x={x:.2f}  y={y:.2f}  yaw={math.degrees(yaw_of(q)):.0f}°   " + _TF("пройдено {0:.1f} м", self.dist))
        elif sid == "robot:diag":
            items = d.get("status") or []
            cnt = {}
            self.diag_list.clear()
            for it in items:
                lvl = it.get("level", 0)
                lvl = lvl if isinstance(lvl, int) else (ord(lvl) if isinstance(lvl, str) and lvl else 0)
                name, kind = DIAG_LEVEL.get(lvl, ("?", "dim"))
                cnt[name] = cnt.get(name, 0) + 1
                if lvl:
                    li = QListWidgetItem(f"{name}  {it.get('name', '')}: {it.get('message', '')}")
                    li.setForeground(QColor(kind_color(kind) or "gray"))
                    self.diag_list.addItem(li)
            self.l_diag.setText("   ".join(f"{k}: {v}" for k, v in sorted(cnt.items())) or _T("порожньо"))

    def on_stats(self, sid, st):
        if sid.startswith("robot:hz:"):
            self.rates[sid[len("robot:hz:"):]] = st.get("hz", 0.0)
            self._fill_health(update_only=True)

    def _poll_nav(self):
        if not getattr(self, "_nav_nodes", None):
            return

        def done(ok, r):
            if not ok:
                return
            nav = {e["node"]: e["state"] for e in r if e["node"] in self._nav_nodes}
            self._nav_states = nav
            if nav:
                act = sum(1 for s in nav.values() if s == "active")
                col = kind_color("ok" if act == len(nav) else "warn")
                self.l_nav.setText(f"<span style='color:{col}'><b>{act}/{len(nav)} active</b></span><br>"
                                   + "<br>".join(f"{n.rsplit('/', 1)[-1]}: {s}" for n, s in sorted(nav.items())))
        self.link.request("lifecycle", done, timeout=1)

    def _fill_health(self, update_only=False):
        if not update_only:
            self.htable.setRowCount(len(self.health))
        for i, h in enumerate(self.health):
            hz = self.rates.get(h["topic"])
            ok = hz is not None and hz >= float(h["min"])
            vals = (h["topic"], f"{float(h['min']):g}", "—" if hz is None else f"{hz:.1f}", "●")
            for c, v in enumerate(vals):
                it = self.htable.item(i, c)
                if it is None:
                    it = _ro(v)
                    self.htable.setItem(i, c, it)
                else:
                    it.setText(v)
            self.htable.item(i, 3).setForeground(QColor(kind_color("ok" if ok else ("dim" if hz is None else "err")) or "gray"))

    def _add_health(self):
        t = self.h_topic.text().strip()
        if t and not any(h["topic"] == t for h in self.health):
            self.health.append({"topic": t, "min": self.h_min.value()})
            settings.put(ros2_health=self.health)
            self._fill_health()
            if self.active:
                self.link.request("sub", lambda *_: None, sid=f"robot:hz:{t}", topic=t, mode="stats")

    def _del_health(self):
        r = self.htable.currentRow()
        if 0 <= r < len(self.health):
            h = self.health.pop(r)
            settings.put(ros2_health=self.health)
            self.link.request("unsub", lambda *_: None, sid=f"robot:hz:{h['topic']}")
            self._fill_health()


# =============================== карта ===============================
class MapView(QWidget):
    """2D-вигляд: OccupancyGrid, робот, лідар, маршрут. Колесо — масштаб, права/середня кнопка — зсув,
    ліва — поставити ціль / початкову позу (потягніть, щоб задати напрям)."""
    pose_picked = pyqtSignal(str, float, float, float)     # режим (goal|init), x, y, yaw

    def __init__(self):
        super().__init__()
        self.setMinimumSize(400, 300)
        self.setMouseTracking(True)
        self.img = None
        self.meta = None
        self.pose = None
        self.scan = []
        self.plan = []
        self.goal = None
        self.center = (0.0, 0.0)
        self.scale = 40.0          # пікселів на метр
        self.mode = None
        self._drag = None
        self._press = None
        self.follow = False
        self.trail = []
        self._hover = None

    def set_map(self, ev):
        raw = zlib.decompress(base64.b64decode(ev["data"]))
        w, h = ev["w"], ev["h"]
        img = QImage(raw, w, h, w, QImage.Format.Format_Grayscale8).copy().mirrored(False, True)
        first = self.img is None
        self.img = img
        self.meta = ev
        if first:
            self.fit()
        self.update()

    def fit(self):
        if not self.meta:
            return
        res, (ox, oy, _yaw) = self.meta["res"], self.meta["origin"]
        wm, hm = self.meta["w"] * res, self.meta["h"] * res
        self.center = (ox + wm / 2, oy + hm / 2)
        self.scale = max(2.0, min(self.width() / max(wm, 0.1), self.height() / max(hm, 0.1)) * 0.95)
        self.update()

    def set_state(self, ev):
        self.pose = ev.get("pose")
        self.scan = ev.get("scan") or []
        self.plan = ev.get("plan") or []
        if self.pose:
            if not self.trail or math.hypot(self.pose[0] - self.trail[-1][0], self.pose[1] - self.trail[-1][1]) > 0.05:
                self.trail.append((self.pose[0], self.pose[1]))
                self.trail = self.trail[-2000:]
            if self.follow:
                self.center = (self.pose[0], self.pose[1])
        self.update()

    def to_screen(self, x, y):
        return QPointF(self.width() / 2 + (x - self.center[0]) * self.scale,
                       self.height() / 2 - (y - self.center[1]) * self.scale)

    def to_world(self, p):
        return (self.center[0] + (p.x() - self.width() / 2) / self.scale,
                self.center[1] - (p.y() - self.height() / 2) / self.scale)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#4b5563"))
        if self.img is not None and self.meta:
            res, (ox, oy, _yaw) = self.meta["res"], self.meta["origin"]
            tl = self.to_screen(ox, oy + self.meta["h"] * res)
            br = self.to_screen(ox + self.meta["w"] * res, oy)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.scale * res < 2)
            p.drawImage(QRectF(tl, br), self.img)
        # сітка 1 м
        p.setPen(QPen(QColor(255, 255, 255, 25), 1))
        step = 1.0 if self.scale > 15 else 5.0 if self.scale > 3 else 20.0
        x0, y1 = self.to_world(QPointF(0, 0))
        x1, y0 = self.to_world(QPointF(self.width(), self.height()))
        gx = math.floor(x0 / step) * step
        while gx <= x1:
            s = self.to_screen(gx, 0)
            p.drawLine(int(s.x()), 0, int(s.x()), self.height())
            gx += step
        gy = math.floor(y0 / step) * step
        while gy <= y1:
            s = self.to_screen(0, gy)
            p.drawLine(0, int(s.y()), self.width(), int(s.y()))
            gy += step
        # осі в (0,0)
        o = self.to_screen(0, 0)
        p.setPen(QPen(QColor("#ef4444"), 2))
        p.drawLine(o, self.to_screen(1, 0))
        p.setPen(QPen(QColor("#22c55e"), 2))
        p.drawLine(o, self.to_screen(0, 1))
        if self.trail:
            p.setPen(QPen(QColor(250, 204, 21, 140), 1.5))
            path = QPainterPath(self.to_screen(*self.trail[0]))
            for x, y in self.trail[1:]:
                path.lineTo(self.to_screen(x, y))
            p.drawPath(path)
        if self.plan:
            p.setPen(QPen(QColor("#22c55e"), 2.5))
            path = QPainterPath(self.to_screen(*self.plan[0]))
            for x, y in self.plan[1:]:
                path.lineTo(self.to_screen(x, y))
            p.drawPath(path)
        if self.scan:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#f43f5e"))
            r = max(1.5, min(3.0, self.scale * 0.03))
            for x, y in self.scan:
                p.drawEllipse(self.to_screen(x, y), r, r)
        for g, col in ((self.goal, "#a855f7"),):
            if g:
                self._arrow(p, g[0], g[1], g[2], QColor(col), 0.5)
        if self.pose:
            self._robot(p, *self.pose)
        if self._press and self.mode:
            a = self._press
            b = self._hover or a
            p.setPen(QPen(QColor("#a855f7" if self.mode == "goal" else "#38bdf8"), 2))
            p.drawLine(self.to_screen(*a), self.to_screen(*b))
        p.setPen(QColor("white"))
        info = []
        if self._hover:
            info.append(f"x={self._hover[0]:.2f}  y={self._hover[1]:.2f}")
        info.append(f"{100 / self.scale:.2f} " + _T("м / 100 пікс."))
        p.drawText(8, self.height() - 8, "   ".join(info))
        if self.img is None:
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       _T("Карти ще немає — потрібна тема nav_msgs/OccupancyGrid (/map від map_server або SLAM)"))

    def _robot(self, p, x, y, yaw):
        c = self.to_screen(x, y)
        r = max(7.0, 0.25 * self.scale)
        p.setPen(QPen(QColor("white"), 1.5))
        p.setBrush(QColor("#2563eb"))
        p.drawEllipse(c, r, r)
        tip = QPointF(c.x() + math.cos(yaw) * r * 1.6, c.y() - math.sin(yaw) * r * 1.6)
        p.setPen(QPen(QColor("white"), 2.5))
        p.drawLine(c, tip)

    def _arrow(self, p, x, y, yaw, col, length):
        a = self.to_screen(x, y)
        b = self.to_screen(x + math.cos(yaw) * length, y + math.sin(yaw) * length)
        p.setPen(QPen(col, 3))
        p.drawLine(a, b)
        p.setBrush(col)
        ang = math.atan2(a.y() - b.y(), a.x() - b.x())
        poly = QPolygonF([b, QPointF(b.x() + 10 * math.cos(ang + 0.45), b.y() + 10 * math.sin(ang + 0.45)),
                          QPointF(b.x() + 10 * math.cos(ang - 0.45), b.y() + 10 * math.sin(ang - 0.45))])
        p.drawPolygon(poly)
        p.drawEllipse(a, 4, 4)

    def wheelEvent(self, e):
        before = self.to_world(e.position())
        k = 1.2 if e.angleDelta().y() > 0 else 1 / 1.2
        self.scale = max(0.5, min(2000.0, self.scale * k))
        after = self.to_world(e.position())
        self.center = (self.center[0] + before[0] - after[0], self.center[1] + before[1] - after[1])
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.mode:
            self._press = self.to_world(e.position())
        else:
            self._drag = (e.position(), self.center)

    def mouseMoveEvent(self, e):
        self._hover = self.to_world(e.position())
        if self._drag:
            d = e.position() - self._drag[0]
            c = self._drag[1]
            self.center = (c[0] - d.x() / self.scale, c[1] + d.y() / self.scale)
            self.follow = False
        self.update()

    def mouseReleaseEvent(self, e):
        if self._press and self.mode:
            a, b = self._press, self.to_world(e.position())
            yaw = math.atan2(b[1] - a[1], b[0] - a[0]) if math.hypot(b[0] - a[0], b[1] - a[1]) > 0.05 else 0.0
            self.pose_picked.emit(self.mode, a[0], a[1], yaw)
            if self.mode == "goal":
                self.goal = (a[0], a[1], yaw)
        self._press = None
        self._drag = None
        self.update()


class MapTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.btn = PrimaryPushButton(FIF.PLAY, _T("Показати"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        bar.addWidget(self.btn)
        self.fields = {}
        for key, label, default, w in (("map_topic", _T("карта"), "/map", 110), ("scan_topic", _T("лідар"), "/scan", 110),
                                       ("plan_topic", _T("маршрут"), "/plan", 110), ("fixed", _T("кадр"), "map", 80),
                                       ("base", _T("робот"), "base_link", 100)):
            bar.addWidget(QLabel(label))
            e = EditableComboBox()
            e.setText(settings.get(f"ros2_map_{key}") or default)
            e.setMinimumWidth(w)
            self.fields[key] = e
            bar.addWidget(e)
        bar.addStretch(1)
        lay.addLayout(bar)
        bar2 = QHBoxLayout()
        self.b_goal = PushButton(FIF.FLAG, _T("Ціль Nav2"))
        self.b_goal.setCheckable(True)
        self.b_goal.setToolTip(_T("Клацніть на карті (і потягніть — напрям): публікується /goal_pose, як «2D Goal Pose» у RViz"))
        self.b_init = PushButton(FIF.PIN, _T("Початкова поза"))
        self.b_init.setCheckable(True)
        self.b_init.setToolTip(_T("Де робот зараз (для AMCL): публікується /initialpose, як «2D Pose Estimate» у RViz"))
        for b, m in ((self.b_goal, "goal"), (self.b_init, "init")):
            b.toggled.connect(lambda on, m=m: self._mode(m, on))
            bar2.addWidget(b)
        self.chk_follow = QCheckBox(_T("стежити за роботом"))
        self.chk_follow.toggled.connect(lambda v: setattr(self.view, "follow", v))
        bar2.addWidget(self.chk_follow)
        b = PushButton(FIF.FIT_PAGE, _T("Уся карта"))
        b.clicked.connect(lambda: self.view.fit())
        bar2.addWidget(b)
        b = PushButton(FIF.BROOM, _T("Слід"))
        b.clicked.connect(lambda: (self.view.trail.clear(), self.view.update()))
        bar2.addWidget(b)
        bar2.addStretch(1)
        self.info = CaptionLabel("")
        set_secondary(self.info)
        bar2.addWidget(self.info)
        lay.addLayout(bar2)
        self.view = MapView()
        self.view.pose_picked.connect(self._picked)
        lay.addWidget(self.view, 1)

    def on_graph(self, g):
        for key, types in (("map_topic", ("nav_msgs/msg/OccupancyGrid",)), ("scan_topic", ("sensor_msgs/msg/LaserScan",)),
                           ("plan_topic", ("nav_msgs/msg/Path",))):
            cb = self.fields[key]
            opts = self.topics_of(g, *types)
            if [cb.itemText(i) for i in range(cb.count())] != opts:
                cur = cb.text()
                cb.clear()
                cb.addItems(opts)
                cb.setText(cur)

    def on_connected(self, ok):
        if not ok:
            self.btn.setChecked(False)

    def _toggle(self, on):
        self.btn.setText(_T("Зупинити") if on else _T("Показати"))
        self.btn.setIcon(FIF.PAUSE if on else FIF.PLAY)
        args = {k: e.text().strip() for k, e in self.fields.items()}
        settings.put(**{f"ros2_map_{k}": v for k, v in args.items()})
        self.link.request("mapview", lambda ok, r: None if ok else self.error(str(r)), on=on, **args)

    def _mode(self, m, on):
        other = self.b_init if m == "goal" else self.b_goal
        if on:
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
            self.view.mode = m
            self.view.setCursor(Qt.CursorShape.CrossCursor)
        elif self.view.mode == m:
            self.view.mode = None
            self.view.unsetCursor()

    def _picked(self, mode, x, y, yaw):
        frame = self.fields["fixed"].text().strip() or "map"
        pose = {"position": {"x": x, "y": y, "z": 0.0}, "orientation": quat_from_yaw(yaw)}
        if mode == "goal":
            self.link.request("pub", self._done, pid="map_goal", topic="/goal_pose", type="geometry_msgs/msg/PoseStamped",
                              data={"header": {"frame_id": frame}, "pose": pose}, auto_header=True)
            self.page.status(_TF("🎯 /goal_pose → x={0:.2f} y={1:.2f} yaw={2:.0f}°", x, y, math.degrees(yaw)), "ok")
        else:
            cov = [0.0] * 36
            cov[0], cov[7], cov[35] = 0.25, 0.25, 0.0685
            self.link.request("pub", self._done, pid="map_init", topic="/initialpose",
                              type="geometry_msgs/msg/PoseWithCovarianceStamped",
                              data={"header": {"frame_id": frame}, "pose": {"pose": pose, "covariance": cov}}, auto_header=True)
            self.page.status(_TF("📍 /initialpose → x={0:.2f} y={1:.2f} yaw={2:.0f}°", x, y, math.degrees(yaw)), "ok")

    def _done(self, ok, r):
        if not ok:
            self.error(str(r))
        elif isinstance(r, dict) and r.get("subscribers") == 0:
            self.page.status(_T("⚠ опубліковано, але підписників немає — Nav2 / AMCL запущено?"), "warn")

    def on_map(self, ev):
        self.view.set_map(ev)
        self.info.setText(_TF("карта {0}×{1}, {2:.3f} м/клітинку", ev["w"], ev["h"], ev["res"]))

    def on_state(self, ev):
        self.view.set_state(ev)
        if ev.get("pose") is None and self.view.img is not None:
            self.info.setText(_TF("⚠ немає TF {0} → {1}", self.fields["fixed"].text(), self.fields["base"].text()))


# =============================== lifecycle і launch ===============================
class LifecycleTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        self.runs = {}
        self._n = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        # поруч, а не одна над одною: вкладка вміщається у висоту 768 px
        split = QSplitter(Qt.Orientation.Horizontal)
        top = Card(_T("Керовані вузли (lifecycle)"),
                   _T("unconfigured → configure → inactive → activate → active. Nav2, ros2_control і драйвери часто такі."))
        r = QHBoxLayout()
        b = PushButton(FIF.SYNC, _T("Оновити"))
        b.clicked.connect(self.refresh)
        r.addWidget(b)
        self.lc_info = CaptionLabel("")
        set_secondary(self.lc_info)
        r.addWidget(self.lc_info, 1)
        top.body.addLayout(r)
        self.table = _table([_T("Вузол"), _T("Стан"), _T("Переходи")], 2)
        top.body.addWidget(self.table, 1)
        split.addWidget(top)
        bot = Card(_T("Launch"), _T("Launch-файли робочого простору; запуск — на машині з ROS (локально або на роботі)"))
        r = QHBoxLayout()
        self.filter = LineEdit()
        self.filter.setPlaceholderText(_T("фільтр…"))
        self.filter.textChanged.connect(self._fill_launch)
        r.addWidget(self.filter, 1)
        b = PushButton(FIF.SEARCH, _T("Знайти launch-файли"))
        b.clicked.connect(self.find_launch)
        r.addWidget(b)
        bot.body.addLayout(r)
        lr = QHBoxLayout()
        self.lfiles = QListWidget()
        lr.addWidget(self.lfiles, 2)
        rc = QVBoxLayout()
        self.l_pkg = LineEdit()
        self.l_pkg.setPlaceholderText(_T("пакет"))
        self.l_file = LineEdit()
        self.l_file.setPlaceholderText(_T("файл .launch.py"))
        self.l_args = LineEdit()
        self.l_args.setPlaceholderText(_T("аргументи, напр. use_sim_time:=true"))
        for w in (self.l_pkg, self.l_file, self.l_args):
            rc.addWidget(w)
        rr = QHBoxLayout()
        b = PrimaryPushButton(FIF.PLAY, _T("ros2 launch"))
        b.clicked.connect(self.launch)
        rr.addWidget(b)
        self.b_stop = PushButton(FIF.CLOSE, _T("Зупинити"))
        self.b_stop.clicked.connect(self.stop_selected)
        rr.addWidget(self.b_stop)
        rc.addLayout(rr)
        self.running = QListWidget()
        self.running.setMaximumHeight(90)
        rc.addWidget(QLabel(_T("Запущені:")))
        rc.addWidget(self.running)
        lr.addLayout(rc, 2)
        bot.body.addLayout(lr)
        self.out = LogView(5000)
        self.out.setMinimumHeight(80)
        bot.body.addWidget(self.out, 1)
        split.addWidget(bot)
        split.setSizes([420, 640])
        lay.addWidget(split, 1)
        self.files = []
        self.lfiles.currentRowChanged.connect(self._pick)

    def on_connected(self, ok):
        if ok:
            QTimer.singleShot(1500, self.refresh)

    def refresh(self):
        self.lc_info.setText(_T("⏳ опитування…"))
        self.link.request("lifecycle", self._fill_lc)

    def _fill_lc(self, ok, r):
        if not ok:
            self.lc_info.setText("✗ " + str(r))
            return
        self.lc_info.setText(_TF("керованих вузлів: {0}", len(r)) if r else _T("керованих вузлів немає"))
        self.table.setRowCount(len(r))
        for i, e in enumerate(r):
            self.table.setItem(i, 0, _ro(e["node"]))
            st = _ro(e.get("state", "?"))
            st.setForeground(QColor(kind_color({"active": "ok", "inactive": "warn", "unconfigured": "dim",
                                                "finalized": "err"}.get(e.get("state"), "dim")) or "gray"))
            self.table.setItem(i, 1, st)
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(2, 0, 2, 0)
            for t in e.get("transitions", []):
                b = PushButton(t["label"])
                b.clicked.connect(lambda _=False, n=e["node"], t=t: self.change(n, t))
                h.addWidget(b)
            h.addStretch(1)
            self.table.setCellWidget(i, 2, w)
        self.table.resizeRowsToContents()

    def change(self, node, t):
        self.lc_info.setText(_TF("⏳ {0}: {1}…", node, t["label"]))
        self.link.request("lc_change", lambda ok, r: (self.lc_info.setText(("✓ " if ok else "✗ ") + (t["label"] if ok else str(r))),
                                                      self.refresh()), node=node, id=t["id"], label=t["label"])

    def find_launch(self):
        ws = settings.get("ros2_workspace") or "~/ros2_ws"
        ws = ws.rsplit("/install", 1)[0]
        self.out.log(_TF("пошук у {0}…", ws), "dim")
        self.link.request("launch_files", self._got_files, roots=[ws])

    def _got_files(self, ok, r):
        if not ok:
            self.error(str(r))
            return
        self.files = r
        self._fill_launch()
        if not r:
            self.page.status(_T("launch-файлів у робочому просторі не знайдено — вкажіть робочий простір угорі"), "warn")

    def _fill_launch(self, *_):
        f = self.filter.text().strip().lower()
        self.lfiles.clear()
        self._shown = [x for x in self.files if not f or f in x["pkg"].lower() or f in x["file"].lower()]
        for x in self._shown:
            self.lfiles.addItem(f"{x['pkg']}  ·  {x['file']}")

    def _pick(self, row):
        if 0 <= row < len(getattr(self, "_shown", [])):
            self.l_pkg.setText(self._shown[row]["pkg"])
            self.l_file.setText(self._shown[row]["file"])

    def launch(self):
        pkg, f = self.l_pkg.text().strip(), self.l_file.text().strip()
        if not f:
            return
        import shlex
        cmd = ["ros2", "launch"] + ([pkg] if pkg else []) + [f] + shlex.split(self.l_args.text())
        self._n += 1
        rid = f"launch{self._n}"
        self.runs[rid] = " ".join(cmd[2:])
        self.running.addItem(f"{rid}: {self.runs[rid]}")
        self.link.request("run", lambda ok, r: None if ok else self.error(str(r)), rid=rid, cmd=cmd)

    def stop_selected(self):
        it = self.running.currentItem() or (self.running.item(self.running.count() - 1) if self.running.count() else None)
        if it:
            rid = it.text().split(":", 1)[0]
            self.link.request("stop", lambda *_: None, rid=rid)

    def on_proc(self, ev):
        rid = ev.get("rid", "")
        if "line" in ev:
            ln = ev["line"]
            kind = "err" if "[ERROR]" in ln or "error" in ln.lower()[:40] else "warn" if "[WARN" in ln else "rx"
            self.out.log(f"[{rid}] {ln}", kind, stamp=False)
        elif "exit" in ev:
            self.out.log(_TF("[{0}] завершено, код {1}", rid, ev["exit"]), "ok" if ev["exit"] == 0 else "warn")
            for i in range(self.running.count()):
                if self.running.item(i).text().startswith(rid + ":"):
                    self.running.takeItem(i)
                    break
            self.runs.pop(rid, None)


# =============================== actions ===============================
class ActionsTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        self._n = 0
        self.cur_gid = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 6, 0)
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("<b>Action-сервери</b>")))
        b = ToolButton(FIF.SYNC)
        b.setToolTip(_T("Оновити"))
        b.clicked.connect(self.refresh)
        r.addWidget(b)
        ll.addLayout(r)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        ll.addWidget(self.list, 1)
        split.addWidget(left)
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(6, 0, 6, 0)
        self.title = StrongBodyLabel(_T("Оберіть action ліворуч"))
        ml.addWidget(self.title)
        ml.addWidget(QLabel(_T("Ціль (goal) — JSON або YAML:")))
        self.goal = QPlainTextEdit()
        self.goal.setFont(mono_font(10))
        ml.addWidget(self.goal, 1)
        r = QHBoxLayout()
        self.b_send = PrimaryPushButton(FIF.FLAG, _T("Надіслати ціль"))
        self.b_send.clicked.connect(self.send)
        r.addWidget(self.b_send)
        self.b_cancel = PushButton(FIF.CLOSE, _T("Скасувати"))
        self.b_cancel.clicked.connect(self.cancel)
        self.b_cancel.setEnabled(False)
        r.addWidget(self.b_cancel)
        r.addStretch(1)
        ml.addLayout(r)
        self.state = Chip(_T("немає цілі"), "dim")
        ml.addWidget(self.state)
        split.addWidget(mid)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        rl.addWidget(QLabel(_T("<b>Зворотний зв'язок і результат</b>")))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(mono_font(9.5))
        rl.addWidget(self.log, 1)
        split.addWidget(right)
        split.setSizes([220, 420, 420])
        lay.addWidget(split)
        self.actions = []

    def on_connected(self, ok):
        if ok:
            QTimer.singleShot(1500, self.refresh)

    def on_graph(self, g):
        names = g.get("actions") or []
        if names and names != [a["name"] for a in self.actions] and not self.list.count():
            self.refresh()

    def refresh(self):
        self.link.request("actions", self._fill)

    def _fill(self, ok, r):
        if not ok:
            return
        cur = self.list.currentItem().text() if self.list.currentItem() else None
        self.actions = r
        self.list.blockSignals(True)
        self.list.clear()
        for a in r:
            self.list.addItem(a["name"])
        self.list.blockSignals(False)
        for i in range(self.list.count()):
            if self.list.item(i).text() == cur:
                self.list.setCurrentRow(i)

    def _select(self, row):
        if not (0 <= row < len(self.actions)):
            return
        a = self.actions[row]
        t = (a.get("types") or [""])[0]
        self.title.setText(f"{a['name']}  [{t}]")

        def got(ok, r):
            if ok:
                from .page import dump_doc
                self.goal.setPlainText(dump_doc(r["goal"]))
                self.log.appendPlainText(_TF("результат: {0}\nfeedback: {1}\n", r["result"], r["feedback"]))
        self.link.request("action_iface", got, type=t)

    def send(self):
        row = self.list.currentRow()
        if not (0 <= row < len(self.actions)):
            return
        from .page import parse_doc
        try:
            goal = parse_doc(self.goal.toPlainText() or "{}")
        except ValueError as e:
            self.error(str(e))
            return
        a = self.actions[row]
        self._n += 1
        gid = f"g{self._n}"
        self.cur_gid = gid
        self.state.set(_T("надсилаю…"), "warn")
        self.log.appendPlainText(f"── {time.strftime('%H:%M:%S')} {a['name']} ← {goal}")

        def done(ok, r):
            if not ok:
                self.state.set("✗ " + str(r)[:80], "err")
            elif not r.get("accepted"):
                self.state.set(_T("ціль відхилено"), "err")
        self.link.request("action_goal", done, gid=gid, action=a["name"], type=(a.get("types") or [None])[0], goal=goal)
        self.b_cancel.setEnabled(True)

    def cancel(self):
        if self.cur_gid:
            self.link.request("action_cancel", lambda *_: None, gid=self.cur_gid)

    def on_action(self, ev):
        st = ev.get("stage")
        if st == "accepted":
            self.state.set(_T("виконується…"), "warn")
        elif st == "feedback":
            self.log.appendPlainText(f"  {ev.get('t', 0):6.2f} s  feedback: {ev.get('data')}")
        elif st == "result":
            status = ev.get("status")
            self.state.set(f"{status} · {ev.get('t', 0):.2f} s", {"succeeded": "ok", "canceled": "warn"}.get(status, "err"))
            self.log.appendPlainText(_TF("  результат ({0}): {1}", status, ev.get("data")))
            if ev.get("gid") == self.cur_gid:
                self.b_cancel.setEnabled(False)
        elif st == "rejected":
            self.state.set(_T("ціль відхилено"), "err")


# =============================== перегляд bag ===============================
class TimePlot(QWidget):
    """Кілька рядів за часом: вісь X — секунди від початку запису."""
    COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#2dd4bf", "#fb7185", "#818cf8"]

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.t = []
        self.series = {}
        self.hx = None

    def set_data(self, t, series):
        self.t, self.series = t, series
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = self.palette().windowText().color()
        w, h = self.width(), self.height()
        L, R, T, B = 56, 10, 10, 22
        if not self.t or not self.series:
            p.setPen(fg)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Оберіть тему й поля, щоб побудувати графік"))
            return
        vals = [v for s in self.series.values() for v in s if isinstance(v, (int, float))]
        if not vals:
            return
        lo, hi = min(vals), max(vals)
        if hi == lo:
            hi, lo = hi + 1, lo - 1
        t0, t1 = self.t[0], max(self.t[-1], self.t[0] + 1e-6)

        def X(t):
            return L + (t - t0) / (t1 - t0) * (w - L - R)

        def Y(v):
            return T + (hi - v) / (hi - lo) * (h - T - B)
        p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 40)))
        for i in range(5):
            y = T + i * (h - T - B) / 4
            p.drawLine(L, int(y), w - R, int(y))
            p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 160)))
            p.drawText(2, int(y) + 4, f"{hi - i * (hi - lo) / 4:.4g}")
            p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 40)))
        p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 160)))
        for i in range(6):
            t = t0 + i * (t1 - t0) / 5
            p.drawText(int(X(t)) - 12, h - 5, f"{t:.1f}s")
        for k, (name, s) in enumerate(self.series.items()):
            col = QColor(self.COLORS[k % len(self.COLORS)])
            p.setPen(QPen(col, 1.6))
            path = None
            for t, v in zip(self.t, s):
                if not isinstance(v, (int, float)):
                    path = None
                    continue
                pt = QPointF(X(t), Y(v))
                if path is None:
                    path = QPainterPath(pt)
                else:
                    path.lineTo(pt)
                if path is not None and path.elementCount() > 1:
                    pass
            if path is not None:
                p.drawPath(path)
            p.drawText(L + 6, T + 14 + k * 14, name)
        if self.hx is not None:
            t = t0 + (self.hx - L) / max(1, w - L - R) * (t1 - t0)
            import bisect
            i = min(len(self.t) - 1, bisect.bisect_left(self.t, t))
            p.setPen(QPen(fg, 1, Qt.PenStyle.DashLine))
            p.drawLine(int(X(self.t[i])), T, int(X(self.t[i])), h - B)
            txt = f"t={self.t[i]:.3f}s  " + "  ".join(f"{n}={s[i]:.5g}" for n, s in self.series.items()
                                                       if isinstance(s[i], (int, float)))
            p.drawText(QRectF(L, h - B - 18, w - L - R, 16), Qt.AlignmentFlag.AlignRight, txt)

    def mouseMoveEvent(self, e):
        self.hx = e.position().x()
        self.update()

    def leaveEvent(self, _e):
        self.hx = None
        self.update()


class BagViewTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        self.info = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.path = EditableComboBox()
        self.path.setPlaceholderText(_T("каталог bag на машині з ROS, напр. ~/bags/run1"))
        self.path.addItems(settings.get("ros2_bag_recent") or [])
        self.path.setText((settings.get("ros2_bag_recent") or [""])[0])
        r.addWidget(self.path, 1)
        b = PrimaryPushButton(FIF.FOLDER, _T("Відкрити"))
        b.clicked.connect(self.open)
        r.addWidget(b)
        lay.addLayout(r)
        self.summary = CaptionLabel(_T("Перегляд записаного bag без відтворення: теми, частоти, графік будь-якого поля, експорт у CSV."))
        set_secondary(self.summary)
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.topics = _table([_T("Тема"), _T("Тип"), _T("Повід."), _T("Гц")], 0)
        self.topics.currentCellChanged.connect(lambda r, *_: self._topic(r))
        split.addWidget(self.topics)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        fr = QHBoxLayout()
        self.fields = QListWidget()
        self.fields.setMaximumHeight(160)
        self.fields.itemChanged.connect(lambda _i: self._plot_timer.start())
        fr.addWidget(self.fields, 1)
        fc = QVBoxLayout()
        self.b_csv = PushButton(FIF.SAVE, _T("CSV теми"))
        self.b_csv.clicked.connect(self.export_csv)
        fc.addWidget(self.b_csv)
        self.b_copy = PushButton(FIF.COPY, _T("Команда play"))
        self.b_copy.clicked.connect(lambda: copy_text(f"ros2 bag play {self.path.text().strip()}"))
        fc.addWidget(self.b_copy)
        fc.addStretch(1)
        fr.addLayout(fc)
        rl.addLayout(fr)
        self.plot = TimePlot()
        rl.addWidget(self.plot, 1)
        split.addWidget(right)
        split.setSizes([420, 640])
        lay.addWidget(split, 1)
        self._plot_timer = QTimer(self, singleShot=True, interval=300, timeout=self._load_series)
        self.cur_topic = None

    def open(self):
        path = self.path.text().strip()
        if not path:
            return
        rec = [path] + [p for p in (settings.get("ros2_bag_recent") or []) if p != path]
        settings.put(ros2_bag_recent=rec[:10])
        self.summary.setText(_T("⏳ читання метаданих…"))
        self.link.request("bag_info", self._got_info, path=path)

    def _got_info(self, ok, r):
        if not ok:
            self.summary.setText("✗ " + str(r))
            return
        self.info = r
        dur = max(r["duration"], 1e-9)
        self.summary.setText(_TF("{0} · {1} · {2:.1f} с · {3} повідомлень · {4}", r["path"],
                                 time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["start"])), r["duration"], r["count"],
                                 r["storage"]))
        self.topics.setRowCount(len(r["topics"]))
        for i, t in enumerate(r["topics"]):
            for c, v in enumerate((t["name"], t["type"], t["count"], f"{t['count'] / dur:.1f}")):
                self.topics.setItem(i, c, _ro(v))

    def _topic(self, row):
        if not self.info or not (0 <= row < len(self.info["topics"])):
            return
        t = self.info["topics"][row]["name"]
        self.cur_topic = t
        self.fields.clear()
        self.plot.set_data([], {})

        def got(ok, r):
            if not ok:
                self.error(str(r))
                return
            self.fields.blockSignals(True)
            for f in r.get("fields") or []:
                it = QListWidgetItem(f)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Unchecked)
                self.fields.addItem(it)
            self.fields.blockSignals(False)
        self.link.request("bag_series", got, path=self.info["path"], topic=t)

    def _load_series(self):
        want = [self.fields.item(i).text() for i in range(self.fields.count())
                if self.fields.item(i).checkState() == Qt.CheckState.Checked]
        if not want or not self.cur_topic:
            self.plot.set_data([], {})
            return

        def got(ok, r):
            if ok:
                self.plot.set_data(r["t"], r["series"])
            else:
                self.error(str(r))
        self.link.request("bag_series", got, path=self.info["path"], topic=self.cur_topic, fields=want,
                          t0=self.info["start"])

    def export_csv(self):
        if not self.info or not self.cur_topic:
            return
        name = self.cur_topic.strip("/").replace("/", "_") or "topic"
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти CSV"), f"{name}.csv", "CSV (*.csv)")
        if not path:
            return

        def got(ok, r):
            if not ok:
                self.error(str(r))
                return
            with open(path, "wb") as f:
                f.write(zlib.decompress(base64.b64decode(r["csv"])))
            self.page.status(_TF("✓ {0} рядків → {1}", r["rows"], path), "ok")
        self.link.request("bag_csv", got, path=self.info["path"], topic=self.cur_topic)


# =============================== micro-ROS ===============================
class MicroRosTab(_Tab):
    """Запуск micro-ROS агента — моста між мікроконтролером (XRCE-DDS) і графом ROS 2."""
    open_article = pyqtSignal(str)

    def __init__(self, page):
        super().__init__(page)
        self.rid = None
        self.nodes_before = None
        self.has_pkg = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("micro-ROS агент / XRCE-DDS"),
                 _T("Плата з micro-ROS (ESP32, STM32, RP2040, Teensy…) або польотник PX4 / ArduPilot говорить з агентом "
                    "по UART / USB-CDC, UDP або TCP; агент публікує його вузли й теми в звичайний ROS 2."))
        pr = QHBoxLayout()
        pr.addWidget(QLabel(_T("Профіль")))
        self.profile = ComboBox()
        for k, t in PROFILES:
            self.profile.addItem(t, userData=k)
        self.profile.setMinimumWidth(300)
        pr.addWidget(self.profile)
        pr.addStretch(1)
        c.body.addLayout(pr)
        self.prof_hint = QLabel("")
        self.prof_hint.setWordWrap(True)
        self.prof_hint.setTextFormat(Qt.TextFormat.RichText)
        self.prof_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._restyle_hint()
        settings.changed.connect(self._restyle_hint)
        c.body.addWidget(self.prof_hint)
        g = QGridLayout()
        g.addWidget(QLabel(_T("Транспорт")), 0, 0)
        self.transport = ComboBox()
        for k, t in (("serial", _T("Serial / USB-CDC")), ("udp4", "UDP (Wi-Fi / Ethernet)"), ("tcp4", "TCP")):
            self.transport.addItem(t, userData=k)
        self.transport.currentIndexChanged.connect(self._sync)
        g.addWidget(self.transport, 0, 1)
        g.addWidget(QLabel(_T("Пристрій")), 0, 2)
        self.dev = EditableComboBox()
        self.dev.setText(settings.get("uros_dev") or "/dev/ttyUSB0")
        self.dev.addItems(["/dev/ttyUSB0", "/dev/ttyACM0", "/dev/ttyUSB1", "/dev/ttyACM1"])
        g.addWidget(self.dev, 0, 3)
        g.addWidget(QLabel(_T("Швидкість")), 0, 4)
        self.baud = EditableComboBox()
        self.baud.addItems(["115200", "230400", "460800", "921600", "2000000"])
        self.baud.setText(str(settings.get("uros_baud") or 115200))
        g.addWidget(self.baud, 0, 5)
        g.addWidget(QLabel(_T("Порт UDP/TCP")), 1, 0)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(settings.get("uros_port") or 8888))
        g.addWidget(self.port, 1, 1)
        g.addWidget(QLabel(_T("Докладність")), 1, 2)
        self.verb = ComboBox()
        for v in range(0, 7):
            self.verb.addItem(f"-v{v}", userData=v)
        self.verb.setCurrentIndex(4)
        self.verb.setToolTip(_T("-v4 — підключення сесій; -v6 — кожен пакет (для налагодження)"))
        g.addWidget(self.verb, 1, 3)
        g.addWidget(QLabel(_T("Як запускати")), 1, 4)
        self.how = ComboBox()
        self.how.addItem(_T("ros2 run (встановлений пакет)"), userData="run")
        self.how.addItem(_T("Docker microros/micro-ros-agent"), userData="docker")
        self.how.addItem(_T("MicroXRCEAgent (eProsima, окремо від ROS)"), userData="xrce")
        g.addWidget(self.how, 1, 5)
        c.body.addLayout(g)
        r = QHBoxLayout()
        self.btn = PrimaryPushButton(FIF.PLAY, _T("Запустити агента"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        r.addWidget(self.btn)
        self.chip = Chip(_T("зупинено"), "dim")
        r.addWidget(self.chip)
        self.pkg_info = CaptionLabel("")
        set_secondary(self.pkg_info)
        self.pkg_info.setWordWrap(True)
        r.addWidget(self.pkg_info, 1)
        self.art_btns = []
        for aid, title in (("40-micro-ros", _T("📖 Як працює")), ("41-micro-ros-esp32", _T("📖 ESP32")),
                           ("42-micro-ros-integration", _T("📖 Поєднання з ROS 2")), ("53-px4-ros2", _T("📖 PX4 + ROS 2"))):
            ab = PushButton(title)
            ab.clicked.connect(lambda _=False, a=aid: self.open_article.emit(a))
            r.addWidget(ab)
            self.art_btns.append((aid, ab))
        b = PushButton(FIF.COPY, _T("Команда"))
        b.setToolTip(_T("Скопіювати команду запуску агента для терміналу"))
        b.clicked.connect(lambda: copy_text(" ".join(self.command())))
        r.addWidget(b)
        c.body.addLayout(r)
        lay.addWidget(c)
        self.new_nodes = QLabel("")
        self.new_nodes.setWordWrap(True)
        lay.addWidget(self.new_nodes)
        self.out = LogView(5000)
        lay.addWidget(self.out, 1)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        i = self.profile.findData(settings.get("uros_profile") or "uros")
        self.profile.setCurrentIndex(max(0, i))
        self._profile_changed(apply_defaults=False)
        self._sync()

    def set_profile(self, key):
        """Вибрати профіль ззовні (кнопка «PX4 → ROS 2» у розділі «Дрони»)."""
        i = self.profile.findData(key)
        if i >= 0:
            self.profile.setCurrentIndex(i)

    def _profile_changed(self, *_a, apply_defaults=True):
        k = self.profile.currentData()
        self.prof_hint.setText(PROFILE_HINTS[k]())
        for aid, ab in self.art_btns:
            ab.setVisible(aid != "53-px4-ros2" or k != "uros")
        if apply_defaults and k in PROFILE_PORT:
            self.transport.setCurrentIndex(max(0, self.transport.findData("udp4")))
            self.port.setValue(PROFILE_PORT[k])
            self.baud.setText("921600" if k == "px4" else "115200")
        settings.put(uros_profile=k)

    def _sync(self):
        ser = self.transport.currentData() == "serial"
        self.dev.setEnabled(ser)
        self.baud.setEnabled(ser)
        self.port.setEnabled(not ser)

    def _restyle_hint(self):
        """Інфо-блок профілю — кольори з теми (info), перефарбовується при зміні теми."""
        if not theme_changed(self):
            return
        self.prof_hint.setStyleSheet(f"QLabel {{ color: {color('text')}; background: {color('info_soft')};"
                                     f" border: 1px solid {color('info_border')}; border-radius: {RADIUS['md'] + 2}px;"
                                     f" padding: 8px 10px; }}")

    def on_connected(self, ok):
        if ok:
            self.link.request("pkg_prefix", self._pkg, pkg="micro_ros_agent")
        else:
            self.btn.setChecked(False)

    def _pkg(self, ok, r):
        self.has_pkg = bool(ok and r)
        if self.has_pkg:
            self.pkg_info.setText(_TF("✓ micro_ros_agent встановлено ({0})", r))
        else:
            self.pkg_info.setText(_T("Пакета micro_ros_agent немає — оберіть Docker, або встановіть: "
                                     "sudo snap install micro-ros-agent, або зберіть micro_ros_setup (див. довідник)."))
            self.how.setCurrentIndex(1)

    def command(self):
        tr = self.transport.currentData()
        args = [tr]
        if tr == "serial":
            args += ["--dev", self.dev.text().strip(), "-b", self.baud.text().strip()]
        else:
            args += ["--port", str(self.port.value())]
        args += [f"-v{self.verb.currentData()}"]
        if self.how.currentData() == "xrce":
            return ["MicroXRCEAgent"] + args
        if self.how.currentData() == "docker":
            distro = (self.page.link.info or {}).get("distro") or "jazzy"
            dev = ["-v", "/dev:/dev", "--privileged"] if tr == "serial" else []
            return ["docker", "run", "--rm", "--net=host"] + dev + [f"microros/micro-ros-agent:{distro}"] + args
        return ["ros2", "run", "micro_ros_agent", "micro_ros_agent"] + args

    def _toggle(self, on):
        if not on:
            self.btn.setText(_T("Запустити агента"))
            self.btn.setIcon(FIF.PLAY)
            if self.rid:
                self.link.request("stop", lambda *_: None, rid=self.rid)
            return
        settings.put(uros_dev=self.dev.text().strip(), uros_baud=int(self.baud.text() or 115200), uros_port=self.port.value())
        cmd = self.command()
        self.rid = f"uros{int(time.time()) % 100000}"
        self.nodes_before = set(self.page.graph.get("nodes", []))
        self.btn.setText(_T("Зупинити агента"))
        self.btn.setIcon(FIF.CLOSE)
        self.chip.set(_T("чекаю на плату…"), "warn")
        self.out.log("$ " + " ".join(cmd), "dim")
        if self.transport.currentData() == "serial" and (self.page.link.info or {}).get("target", "local") == "local":
            self._release_serial(self.dev.text().strip())
        self.topics_before = {t["name"] for t in self.page.graph.get("topics", [])}
        self.link.request("run", lambda ok, r: None if ok else (self.out.log("✗ " + str(r), "err"),
                                                              self.btn.setChecked(False)),
                          rid=self.rid, cmd=cmd, any=cmd[0] in ("docker", "MicroXRCEAgent"))

    def _release_serial(self, dev):
        try:
            from serial_tools.ports import PortRegistry
            owner = PortRegistry.instance().owner_of(dev)
        except Exception:
            owner = None
        if owner:
            self.out.log(_TF("⚠ {0} уже відкрито в програмі ({1}) — закрийте його там, інакше агент не зможе відкрити порт",
                             dev, owner), "warn")

    def on_proc(self, ev):
        if "line" in ev:
            ln = ev["line"]
            self.out.log(ln, "rx", stamp=False)
            low = ln.lower()
            if "session established" in low or "create_client" in low:
                self.chip.set(_T("плата підключена ✓"), "ok")
            elif "running..." in low or "logger setup" in low:
                self.chip.set(_T("агент працює, чекаю на плату…"), "warn")
            elif "delete_client" in low or "session closed" in low:
                self.chip.set(_T("плата відключилась"), "warn")
            elif "error" in low and ("open" in low or "device" in low or "permission" in low):
                self.chip.set(_T("помилка порту"), "err")
        elif "exit" in ev:
            self.out.log(_TF("агент завершився, код {0}", ev["exit"]), "warn")
            self.chip.set(_T("зупинено"), "dim")
            self.btn.blockSignals(True)
            self.btn.setChecked(False)
            self.btn.setText(_T("Запустити агента"))
            self.btn.setIcon(FIF.PLAY)
            self.btn.blockSignals(False)
            self.rid = None

    def on_graph(self, g):
        if self.rid and self.nodes_before is not None:
            new = sorted(set(g.get("nodes", [])) - self.nodes_before)
            topics = sorted({t["name"] for t in g.get("topics", [])} - getattr(self, "topics_before", set()))
            fc = [t for t in topics if t.startswith(("/fmu/", "/ap/"))]
            parts = []
            if new:
                parts.append(_TF("🆕 Нові вузли від плати: {0}", ", ".join(new)))
            if fc:
                self.chip.set(_TF("польотник підключено ✓ ({0} тем)", len(fc)), "ok")
                parts.append(_TF("🛩 Теми польотника ({0}): {1}", len(fc), ", ".join(fc[:12]) + (" …" if len(fc) > 12 else "")))
            self.new_nodes.setText("\n".join(parts))


PROFILES = [("uros", _T("micro-ROS (мікроконтролер)")), ("px4", _T("PX4 → ROS 2 (uXRCE-DDS)")),
            ("ardupilot", _T("ArduPilot → ROS 2 (AP_DDS)"))]
PROFILE_PORT = {"px4": 8888, "ardupilot": 2019}
PROFILE_HINTS = {
    "uros": lambda: _T("Плата з прошивкою micro-ROS. Транспорт і швидкість мають збігатися з налаштуваннями в прошивці "
                       "(rmw_uros_set_custom_transport / set_microros_wifi_transports)."),
    "px4": lambda: _T("<b>PX4 v1.14+</b> має вбудований клієнт uXRCE-DDS. <b>SITL</b>: <code>make px4_sitl gz_x500</code> — клієнт сам "
                      "підключається до агента на localhost:8888 (UDP). <b>Залізо</b>: параметри <code>UXRCE_DDS_CFG</code> "
                      "(порт TELEM2 або Ethernet), <code>SER_TL2_BAUD</code> = 921600, <code>UXRCE_DDS_AG_IP</code> / "
                      "<code>UXRCE_DDS_PRT</code> для мережі. Теми: <code>/fmu/out/…</code> (стан, одометрія), "
                      "<code>/fmu/in/…</code> (offboard-команди); QoS — best effort, тож у "
                      "<code>ros2 topic echo</code> додайте <code>--qos-reliability best_effort</code>. Щоб бачити типи — "
                      "зберіть пакет <code>px4_msgs</code> тієї ж версії, що й прошивка, у свій workspace."),
    "ardupilot": lambda: _T("<b>ArduPilot 4.5+</b> (AP_DDS). <b>SITL</b>: <code>sim_vehicle.py -v ArduCopter --enable-dds</code> — "
                            "клієнт іде на UDP 2019. <b>Залізо</b>: <code>DDS_ENABLE</code> = 1, <code>SERIALn_PROTOCOL</code> = 45, "
                            "<code>SERIALn_BAUD</code> = 115 (115200). Теми: <code>/ap/navsat</code>, <code>/ap/battery</code>, "
                            "<code>/ap/geopose/filtered</code>, <code>/ap/tf_static</code>; сервіси <code>/ap/arm_motors</code>, "
                            "<code>/ap/mode_switch</code>. Типи — з пакета <code>ardupilot_msgs</code>."),
}


# =============================== міст Serial ↔ ROS 2 ===============================
class BridgeTab(_Tab):
    """Дані з Serial-монітора → теми ROS 2, і повідомлення теми → команди в Serial-порт.
    Для власних плат без micro-ROS: друкуєте «temp=21.5 rpm=1200» — отримуєте /serial/temp, /serial/rpm."""

    def __init__(self, page):
        super().__init__(page)
        self.serial = None
        self.sent = 0
        self.recv = 0
        self._last = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        c1 = Card(_T("Serial → ROS 2"))
        g = QGridLayout()
        self.out_on = QCheckBox(_T("публікувати"))
        g.addWidget(self.out_on, 0, 0)
        g.addWidget(QLabel(_T("Джерело")), 0, 1)
        self.src = ComboBox()
        self.src.addItem(_T("числа з рядків (key=value, CSV)"), userData="pairs")
        self.src.addItem(_T("поля повідомлень протоколу"), userData="proto")
        self.src.addItem(_T("рядок цілком (std_msgs/String)"), userData="line")
        g.addWidget(self.src, 0, 2)
        g.addWidget(QLabel(_T("Куди")), 0, 3)
        self.how = ComboBox()
        self.how.addItem(_T("кожне поле — окрема тема Float64"), userData="each")
        self.how.addItem(_T("усі поля — одна тема Float64MultiArray"), userData="array")
        g.addWidget(self.how, 0, 4)
        g.addWidget(QLabel(_T("Префікс / тема")), 1, 1)
        self.prefix = LineEdit()
        self.prefix.setText(settings.get("ros2_bridge_prefix") or "/serial")
        g.addWidget(self.prefix, 1, 2)
        g.addWidget(QLabel(_T("Не частіше, Гц")), 1, 3)
        self.max_hz = QDoubleSpinBox()
        self.max_hz.setRange(0.1, 1000)
        self.max_hz.setValue(float(settings.get("ros2_bridge_hz") or 20))
        g.addWidget(self.max_hz, 1, 4)
        c1.body.addLayout(g)
        self.out_info = CaptionLabel("")
        set_secondary(self.out_info)
        c1.body.addWidget(self.out_info)
        lay.addWidget(c1)
        c2 = Card(_T("ROS 2 → Serial"))
        g2 = QGridLayout()
        self.in_on = QCheckBox(_T("надсилати в порт"))
        self.in_on.toggled.connect(self._toggle_in)
        g2.addWidget(self.in_on, 0, 0)
        g2.addWidget(QLabel(_T("Тема")), 0, 1)
        self.in_topic = EditableComboBox()
        self.in_topic.setText(settings.get("ros2_bridge_in") or "/cmd_vel")
        self.in_topic.setMinimumWidth(180)
        g2.addWidget(self.in_topic, 0, 2)
        g2.addWidget(QLabel(_T("Шаблон")), 0, 3)
        self.tpl = LineEdit()
        self.tpl.setText(settings.get("ros2_bridge_tpl") or "V {linear.x:.3f} {angular.z:.3f}\\n")
        self.tpl.setToolTip(_T("Поля повідомлення у фігурних дужках, з форматом Python: {data}, {linear.x:.2f}, "
                               "{position[0]}. \\n, \\r, \\xNN — як у полі відправки."))
        g2.addWidget(self.tpl, 0, 4)
        g2.addWidget(QLabel(_T("Не частіше, Гц")), 1, 3)
        self.in_hz = QDoubleSpinBox()
        self.in_hz.setRange(0.1, 1000)
        self.in_hz.setValue(float(settings.get("ros2_bridge_in_hz") or 20))
        g2.addWidget(self.in_hz, 1, 4)
        c2.body.addLayout(g2)
        self.in_info = CaptionLabel("")
        set_secondary(self.in_info)
        c2.body.addWidget(self.in_info)
        lay.addWidget(c2)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.log = QListWidget()
        self.log.setFont(mono_font(9.5))
        lay.addWidget(self.log, 1)
        for w in (self.prefix,):
            w.editingFinished.connect(self._save)
        self._upd = QTimer(self, interval=1000, timeout=self._update_status)
        self._upd.start()

    def _save(self):
        settings.put(ros2_bridge_prefix=self.prefix.text().strip(), ros2_bridge_hz=self.max_hz.value(),
                     ros2_bridge_in=self.in_topic.text().strip(), ros2_bridge_tpl=self.tpl.text(),
                     ros2_bridge_in_hz=self.in_hz.value())

    def attach_serial(self, serial_page):
        """Serial-монітор: рядки (line_listeners) і повідомлення протоколів (proto.listeners)."""
        self.serial = serial_page
        serial_page.line_listeners.append(self.on_serial_line)
        serial_page.proto.listeners.append(self.on_proto_msgs)

    def on_graph(self, g):
        names = [t["name"] for t in g.get("topics", [])]
        if self.in_topic.count() != len(names):
            cur = self.in_topic.text()
            self.in_topic.clear()
            self.in_topic.addItems(names)
            self.in_topic.setText(cur)

    def on_connected(self, ok):
        if not ok:
            self.in_on.setChecked(False)
        elif ok:
            self.link.request("bpub_clear", lambda *_: None)

    def _update_status(self):
        ser = bool(self.serial and self.serial.worker)
        ros = self.page.is_connected()
        parts = [("✓ " if ser else "✗ ") + _T("Serial-порт відкрито") if ser else "✗ " + _T("Serial-порт не відкрито"),
                 ("✓ " if ros else "✗ ") + _T("ROS 2 підключено") if ros else "✗ " + _T("ROS 2 не підключено")]
        self.status.setText("   ·   ".join(parts))
        self.out_info.setText(_TF("опубліковано: {0}", self.sent))
        self.in_info.setText(_TF("надіслано в порт: {0}", self.recv))

    def _allow(self, key, hz):
        now = time.monotonic()
        if now - self._last.get(key, 0) < 1.0 / max(hz, 0.01):
            return False
        self._last[key] = now
        return True

    @staticmethod
    def topic_name(prefix, field):
        name = re.sub(r"[^A-Za-z0-9_/]", "_", field).strip("_") or "value"
        if name[0].isdigit():
            name = "v" + name
        return prefix.rstrip("/") + "/" + name

    def publish_fields(self, pairs):
        if not (self.out_on.isChecked() and self.page.is_connected() and pairs):
            return
        prefix = self.prefix.text().strip() or "/serial"
        hz = self.max_hz.value()
        if self.how.currentData() == "array":
            if self._allow(prefix, hz):
                self.link.request("bpub", self._pub_done, topic=prefix, type="std_msgs/msg/Float64MultiArray",
                                  data={"data": [float(v) for _k, v in pairs]})
                self.sent += 1
            return
        for k, v in pairs:
            t = self.topic_name(prefix, k)
            if self._allow(t, hz):
                self.link.request("bpub", self._pub_done, topic=t, type="std_msgs/msg/Float64", data={"data": float(v)})
                self.sent += 1

    def _pub_done(self, ok, r):
        if not ok:
            self.log.insertItem(0, "✗ " + str(r)[:200])

    def on_serial_line(self, ts, text):
        if not self.out_on.isChecked():
            return
        src = self.src.currentData()
        if src == "line":
            t = self.prefix.text().strip() or "/serial"
            t = t if t.endswith("line") else t.rstrip("/") + "/line"
            if self.page.is_connected():
                self.link.request("bpub", self._pub_done, topic=t, type="std_msgs/msg/String", data={"data": text})
                self.sent += 1
        elif src == "pairs":
            from serial_tools.plotter import parse_line
            self.publish_fields([(k, v) for k, v in parse_line(text) if isinstance(v, (int, float))])

    def on_proto_msgs(self, msgs):
        if not self.out_on.isChecked() or self.src.currentData() != "proto":
            return
        for m in msgs:
            pairs = [(f"{m.type}/{k}", v) for k, v in (m.fields or {}).items()
                     if isinstance(v, (int, float)) and not isinstance(v, bool)]
            self.publish_fields(pairs)

    # ---------------- ROS → Serial ----------------
    def _toggle_in(self, on):
        self._save()
        if not on:
            self.link.request("unsub", lambda *_: None, sid="bridge:in")
            return
        topic = self.in_topic.text().strip()
        self.link.request("sub", lambda ok, r: None if ok else (self.error(str(r)), self.in_on.setChecked(False)),
                          sid="bridge:in", topic=topic, max_hz=self.in_hz.value())

    def format_template(self, data):
        from core.ui import escape_text_to_bytes
        d = {}
        for k, v in flat(data):
            d[k] = v
        tpl = self.tpl.text()

        def rep(m):
            key, fmt = m.group(1), m.group(2) or ""
            v = d.get(key, d.get("data") if key == "data" else None)
            if v is None:
                raise KeyError(key)
            return format(v, fmt[1:]) if fmt else str(v)
        text = re.sub(r"\{([A-Za-z0-9_.\[\]]+)(:[^}]*)?\}", rep, tpl)
        return escape_text_to_bytes(text)

    def on_msg(self, ev):
        if ev.get("sid") != "bridge:in" or not self.in_on.isChecked():
            return
        try:
            data = self.format_template(ev.get("data") or {})
        except (KeyError, ValueError) as e:
            self.log.insertItem(0, _TF("✗ шаблон: немає поля {0}", e))
            return
        if self.serial and self.serial.worker and self.serial._send_bytes(data, f"🐢 {data.decode('utf-8', 'replace').strip()}"):
            self.recv += 1
        while self.log.count() > 300:
            self.log.takeItem(self.log.count() - 1)

