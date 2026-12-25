"""Розділ ROS 2: граф (вузли, теми, частоти), перегляд тем з графіками, публікація й телекерування, сервіси,
параметри, /rosout, дерево TF, камера, rosbag, діагностика. Локально або на роботі через SSH-профіль."""
from core.i18n import _T, _TF
import base64
import json
import time

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QGridLayout,
                             QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                             QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStackedWidget, QTableWidget,
                             QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import BodyLabel, CaptionLabel, ComboBox, LineEdit, PrimaryPushButton, PushButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import (
    Card, Chip, EmptyState, LogView, PageHeader, StatusBadge, copy_text, kind_color, mono_font,
    set_secondary, theme_icon,
)

from core.app_settings import settings
from .client import DISTROS, RMWS, RosLink

HIDDEN_TOPICS = ("/parameter_events", "/rosout")
LOG_LEVELS = {10: ("DEBUG", "dim"), 20: ("INFO", "rx"), 30: ("WARN", "warn"), 40: ("ERROR", "err"), 50: ("FATAL", "err"),
              1: ("DEBUG", "dim"), 2: ("INFO", "rx"), 4: ("WARN", "warn"), 8: ("ERROR", "err"), 16: ("FATAL", "err")}


def fmt_rate(hz):
    if not hz:
        return "—"
    return f"{hz:.1f} Hz" if hz < 1000 else f"{hz / 1000:.2f} kHz"


def fmt_bw(b):
    if not b:
        return "—"
    for unit in ("B/s", "KB/s", "MB/s"):
        if b < 1024:
            return f"{b:.0f} {unit}" if unit == "B/s" else f"{b:.1f} {unit}"
        b /= 1024.0
    return f"{b:.1f} GB/s"


def flatten(d, prefix="", out=None):
    out = [] if out is None else out
    if isinstance(d, dict):
        for k, v in d.items():
            flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(d, list):
        for i, v in enumerate(d[:64]):
            flatten(v, f"{prefix}[{i}]", out)
    else:
        out.append((prefix, d))
    return out


def parse_doc(text):
    """JSON або YAML (як у `ros2 topic pub`) → dict."""
    t = text.strip()
    if not t:
        return {}
    try:
        return json.loads(t)
    except ValueError:
        pass
    try:
        import yaml
        v = yaml.safe_load(t)
        if isinstance(v, (dict, list)):
            return v
    except Exception:
        pass
    raise ValueError(_T("не JSON і не YAML"))


def dump_doc(d):
    try:
        import yaml
        return yaml.safe_dump(d, sort_keys=False, allow_unicode=True, default_flow_style=None)
    except Exception:
        return json.dumps(d, indent=2, ensure_ascii=False)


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


# ================================ граф ================================
class GraphView(QWidget):
    """Схема «вузли-видавці → теми → вузли-підписники» (як rqt_graph)."""
    topic_clicked = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.edges = []
        self.hide_sys = True
        self.boxes = []
        self.setMinimumHeight(200)
        self.setMouseTracking(True)
        self._hover = None

    def set_edges(self, edges):
        self.edges = edges
        self._layout()
        self.update()

    def _layout(self):
        e = [x for x in self.edges if not (self.hide_sys and (x[1] in HIDDEN_TOPICS or "/_action/" in x[1]))]
        pubs = sorted({n for n, t, k in e if k == "pub"})
        topics = sorted({t for n, t, k in e})
        subs = sorted({n for n, t, k in e if k == "sub"})
        self._e = e
        self._cols = (pubs, topics, subs)
        rows = max(1, len(pubs), len(topics), len(subs))
        self.setMinimumHeight(max(200, rows * 30 + 40))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = self.palette().windowText().color()
        w, h = self.width(), self.height()
        if not getattr(self, "_e", None):
            p.setPen(QColor(kind_color("dim")))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Зв'язків вузол ↔ тема ще немає (оновіть граф)"))
            return
        xs = [w * 0.17, w * 0.5, w * 0.83]
        bw = [w * 0.28, w * 0.3, w * 0.28]
        pos = {}
        self.boxes = []
        for c, items in enumerate(self._cols):
            n = len(items)
            for i, name in enumerate(items):
                y = (i + 0.5) * (h - 20) / max(1, n) + 10
                pos[(c, name)] = (xs[c], y)
                self.boxes.append((QRectF(xs[c] - bw[c] / 2, y - 11, bw[c], 22), c, name))
        for node, topic, kind in self._e:
            if kind == "pub":
                a, b = pos.get((0, node)), pos.get((1, topic))
                x1, x2 = a[0] + bw[0] / 2, b[0] - bw[1] / 2
            else:
                a, b = pos.get((1, topic)), pos.get((2, node))
                x1, x2 = a[0] + bw[1] / 2, b[0] - bw[2] / 2
            hl = self._hover in (node, topic)
            col = QColor(kind_color("info") or "#3b82f6")
            col.setAlpha(230 if hl else 90)
            p.setPen(QPen(col, 2.2 if hl else 1.2))
            from PyQt6.QtGui import QPainterPath
            path = QPainterPath()
            path.moveTo(x1, a[1])
            mx = (x1 + x2) / 2
            path.cubicTo(mx, a[1], mx, b[1], x2, b[1])
            p.drawPath(path)
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() - 0.5))
        p.setFont(f)
        for r, c, name in self.boxes:
            topic = c == 1
            base = QColor("#0ea5e9" if topic else "#22c55e")
            base.setAlpha(60 if self._hover != name else 120)
            p.setPen(QPen(QColor("#0ea5e9" if topic else "#22c55e"), 1))
            p.setBrush(base)
            p.drawRoundedRect(r, 4 if topic else 10, 4 if topic else 10)
            p.setPen(fg)
            p.drawText(r.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter,
                       p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, int(r.width() - 12)))
        p.setPen(QColor(kind_color("dim")))
        for c, t in enumerate((_T("видавці"), _T("теми"), _T("підписники"))):
            p.drawText(QRectF(xs[c] - 60, -2, 120, 14), Qt.AlignmentFlag.AlignCenter, t)

    def _hit(self, pos):
        for r, c, name in self.boxes:
            if r.contains(pos.toPointF() if hasattr(pos, "toPointF") else pos):
                return c, name
        return None

    def mouseMoveEvent(self, e):
        h = self._hit(e.position())
        name = h[1] if h else None
        if name != self._hover:
            self._hover = name
            self.update()

    def mousePressEvent(self, e):
        h = self._hit(e.position())
        if h and h[0] == 1:
            self.topic_clicked.emit(h[1])


class GraphTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.filter = LineEdit()
        self.filter.setPlaceholderText(_T("фільтр тем, типів і вузлів…"))
        self.filter.textChanged.connect(self._fill)
        bar.addWidget(self.filter, 1)
        self.chk_sys = QCheckBox(_T("службові теми"))
        self.chk_sys.toggled.connect(self._sys_toggled)
        bar.addWidget(self.chk_sys)
        b = PushButton(FIF.MARKET, _T("Виміряти частоти"))
        b.setToolTip(_T("Підписатися на всі теми на 2 с і виміряти частоту й потік даних"))
        b.clicked.connect(self._measure)
        self.btn_hz = b
        bar.addWidget(b)
        b = PushButton(FIF.SYNC, _T("Оновити"))
        b.clicked.connect(lambda: self.page.refresh_graph(full=True))
        bar.addWidget(b)
        lay.addLayout(bar)
        self.hz = {}
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.topics = _table([_T("Тема"), _T("Тип"), _T("Вид."), _T("Підп."), _T("Частота"), _T("Потік")])
        self.topics.cellDoubleClicked.connect(lambda r, _c: self.page.echo_topic(self.topics.item(r, 0).text()))
        self.topics.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.topics.customContextMenuRequested.connect(self._topic_menu)
        self.topics.itemSelectionChanged.connect(self._topic_selected)
        ll.addWidget(self.topics, 3)
        self.gview = GraphView()
        self.gview.topic_clicked.connect(self._select_topic)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(self.gview)
        ll.addWidget(sc, 2)
        split.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel(_T("<b>Вузли</b>")))
        self.nodes = QListWidget()
        self.nodes.currentTextChanged.connect(self._node_selected)
        rl.addWidget(self.nodes, 1)
        self.ninfo = QTreeWidget()
        self.ninfo.setHeaderLabels([_T("Інтерфейс"), _T("Тип")])
        self.ninfo.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.ninfo.itemDoubleClicked.connect(self._ninfo_dbl)
        rl.addWidget(self.ninfo, 2)
        split.addWidget(right)
        split.setSizes([760, 360])
        lay.addWidget(split, 1)
        self.g = {}

    def _sys_toggled(self, on):
        self.gview.hide_sys = not on
        self.gview.set_edges(self.gview.edges)
        self._fill()

    def on_graph(self, g):
        self.g = g
        if "edges" in g:
            self.gview.set_edges(g["edges"])
        self._fill()
        cur = self.nodes.currentItem().text() if self.nodes.currentItem() else None
        names = g.get("nodes", [])
        if [self.nodes.item(i).text() for i in range(self.nodes.count())] != names:
            self.nodes.blockSignals(True)
            self.nodes.clear()
            self.nodes.addItems(names)
            if cur in names:
                self.nodes.setCurrentRow(names.index(cur))
            self.nodes.blockSignals(False)

    def _fill(self):
        flt = self.filter.text().strip().lower()
        rows = []
        for t in self.g.get("topics", []):
            if not self.chk_sys.isChecked() and (t["name"] in HIDDEN_TOPICS or "/_action/" in t["name"]):
                continue
            typ = ", ".join(t["types"])
            if flt and flt not in t["name"].lower() and flt not in typ.lower():
                continue
            rows.append((t, typ))
        sel = self.topics.currentItem().text() if self.topics.currentItem() and self.topics.currentColumn() == 0 else None
        self.topics.setRowCount(len(rows))
        for r, (t, typ) in enumerate(rows):
            hz = self.hz.get(t["name"], {})
            vals = [t["name"], typ, t["pubs"], t["subs"], fmt_rate(hz.get("hz")), fmt_bw(hz.get("bw"))]
            for c, v in enumerate(vals):
                it = self.topics.item(r, c)
                if it is None:
                    self.topics.setItem(r, c, _ro(v))
                elif it.text() != str(v):
                    it.setText(str(v))
            warn = t["pubs"] == 0 or (t["subs"] == 0 and t["name"] not in HIDDEN_TOPICS)
            self.topics.item(r, 2 if t["pubs"] == 0 else 3).setForeground(QColor(kind_color("warn")) if warn else
                                                                           self.topics.palette().text().color())
        if sel:
            for r in range(self.topics.rowCount()):
                if self.topics.item(r, 0).text() == sel:
                    self.topics.selectRow(r)
                    break

    def _measure(self):
        self.btn_hz.setEnabled(False)
        self.btn_hz.setText(_T("вимірювання…"))

        def done(ok, res):
            self.btn_hz.setEnabled(True)
            self.btn_hz.setText(_T("Виміряти частоти"))
            self.btn_hz.setIcon(FIF.MARKET)
            if ok:
                self.hz = res
                self._fill()
            else:
                self.error(res)
        self.link.request("hz_all", done, duration=2.0)

    def _select_topic(self, name):
        for r in range(self.topics.rowCount()):
            if self.topics.item(r, 0).text() == name:
                self.topics.selectRow(r)
                self.topics.scrollToItem(self.topics.item(r, 0))
                return

    def _topic_selected(self):
        r = self.topics.currentRow()
        if r >= 0 and self.topics.item(r, 0):
            self.gview._hover = self.topics.item(r, 0).text()
            self.gview.update()

    def _topic_menu(self, pos):
        it = self.topics.itemAt(pos)
        if not it:
            return
        r = it.row()
        name, typ = self.topics.item(r, 0).text(), self.topics.item(r, 1).text().split(",")[0]
        m = QMenu(self)
        m.addAction(_T("👁 Переглянути / графік"), lambda: self.page.echo_topic(name))
        m.addAction(_T("📤 Публікувати в цю тему"), lambda: self.page.publish_to(name, typ))
        m.addAction(_T("ℹ Видавці, підписники, QoS"), lambda: self._topic_info(name))
        if "Image" in typ:
            m.addAction(_T("🖼 Показати зображення"), lambda: self.page.show_image(name))
        m.addAction(_T("⏺ Записати в bag"), lambda: self.page.record_topics([name]))
        m.addSeparator()
        m.addAction(_T("📋 Копіювати назву"), lambda: copy_text(name))
        m.addAction(_T("📋 Команда ros2 topic echo"), lambda: copy_text(f"ros2 topic echo {name}"))
        m.exec(self.topics.viewport().mapToGlobal(pos))

    def _topic_info(self, name):
        def done(ok, res):
            if not ok:
                return self.error(res)
            lines = [f"<b>{name}</b>"]
            for k, title in (("publishers", _T("Видавці")), ("subscribers", _T("Підписники"))):
                lines.append(f"<br><b>{title}:</b>")
                for i in res.get(k, []):
                    lines.append(f"• {i['node']} — {i['type']}<br>&nbsp;&nbsp;QoS: {i['reliability']}, {i['durability']}, "
                                 f"{i['history']} {i['depth']}")
            pubs = res.get("publishers", [])
            subs = res.get("subscribers", [])
            if any(p["reliability"] == "best_effort" for p in pubs) and any(s["reliability"] == "reliable" for s in subs
                                                                            if s["node"] != "/edt_ros_agent"):
                lines.append(f"<br><span style='color:{kind_color('warn')}'>⚠ " + _T(
                    "Видавець best_effort, а підписник reliable — QoS несумісні, повідомлення не доходять.") + "</span>")
            QMessageBox.information(self, _T("Тема"), "<br>".join(lines))
        self.link.request("topic_info", done, topic=name)

    def _node_selected(self, name):
        self.ninfo.clear()
        if not name:
            return

        def done(ok, res):
            if not ok:
                return self.error(res)
            self.ninfo.clear()
            for key, title in (("publishers", _T("📤 Публікує")), ("subscribers", _T("📥 Підписаний")),
                               ("services", _T("🔧 Сервіси")), ("clients", _T("📞 Клієнти сервісів"))):
                top = QTreeWidgetItem([f"{title} ({len(res.get(key, []))})", ""])
                self.ninfo.addTopLevelItem(top)
                for i in res.get(key, []):
                    if not self.chk_sys.isChecked() and (i["name"] in HIDDEN_TOPICS or "/_action/" in i["name"]
                                                         or i["name"].endswith(("_parameters", "parameter_types"))):
                        continue
                    top.addChild(QTreeWidgetItem([i["name"], ", ".join(i["types"])]))
                top.setExpanded(True)
        self.link.request("node_info", done, node=name)

    def _ninfo_dbl(self, item, _c):
        if item.parent() and item.parent().text(0).startswith(("📤", "📥")):
            self.page.echo_topic(item.text(0))


# ================================ теми (echo + графік) ================================
class EchoTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.topic = ComboBox()
        self.topic.setMinimumWidth(220)
        bar.addWidget(QLabel(_T("Тема:")))
        bar.addWidget(self.topic, 1)
        b = PushButton(FIF.ADD, _T("Підписатися"))
        b.clicked.connect(lambda: self.add(self.topic.currentText()))
        bar.addWidget(b)
        bar.addWidget(QLabel(_T("показувати до")))
        self.max_hz = QSpinBox()
        self.max_hz.setRange(1, 100)
        self.max_hz.setValue(10)
        self.max_hz.setSuffix(" Hz")
        self.max_hz.setToolTip(_T("Частота оновлення перегляду (частота й потік рахуються за всіма повідомленнями)"))
        self.max_hz.valueChanged.connect(self._set_rate)
        bar.addWidget(self.max_hz)
        self.btn_pause = PushButton(FIF.PAUSE, _T("Пауза"))
        self.btn_pause.setCheckable(True)
        bar.addWidget(self.btn_pause)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.subs_list = QListWidget()
        self.subs_list.setMaximumWidth(330)
        self.subs_list.currentTextChanged.connect(self._show)
        ll.addWidget(QLabel(_T("<b>Підписки</b>")))
        ll.addWidget(self.subs_list, 1)
        b = PushButton(FIF.CLOSE, _T("Відписатися"))
        b.clicked.connect(self._remove)
        ll.addWidget(b)
        split.addWidget(left)
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        self.stats = QLabel("")
        self.stats.setWordWrap(True)
        ml.addWidget(self.stats)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([_T("Поле"), _T("Значення")])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setFont(mono_font(9.5))
        self.tree.itemChanged.connect(self._plot_toggled)
        ml.addWidget(self.tree, 1)
        hb = QHBoxLayout()
        for t, fn in ((_T("📋 JSON"), lambda: self._copy("json")), (_T("📋 YAML"), lambda: self._copy("yaml")),
                      (_T("⊞ Розгорнути"), lambda: self.tree.expandAll()), (_T("⊟ Згорнути"), lambda: self.tree.collapseAll())):
            b = PushButton(t)
            b.clicked.connect(fn)
            hb.addWidget(b)
        hb.addStretch(1)
        ml.addLayout(hb)
        split.addWidget(mid)
        from serial_tools.plotter import LivePlot
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel(_T("<b>Графік</b> — поставте галочку біля числового поля")))
        self.plot = LivePlot(max_points=600)
        rl.addWidget(self.plot, 1)
        pb = QHBoxLayout()
        b = PushButton(FIF.BROOM, _T("Очистити"))
        b.clicked.connect(self.plot.clear)
        pb.addWidget(b)
        b = PushButton(FIF.SAVE, _T("CSV"))
        b.clicked.connect(self._save_csv)
        pb.addWidget(b)
        pb.addStretch(1)
        rl.addLayout(pb)
        split.addWidget(right)
        split.setSizes([240, 480, 460])
        lay.addWidget(split, 1)
        self.subs = {}        # topic → {sid, data, stats, delay}
        self.items = {}       # (topic, path) → item
        self.plot_keys = set()
        self._shown = None
        self._dirty = False
        self._timer = QTimer(self, interval=150, timeout=self._render)
        self._timer.start()

    def on_graph(self, g):
        cur = self.topic.currentText()
        names = [t["name"] for t in g.get("topics", [])]
        # спершу «робочі» теми, службові (/parameter_events, /rosout, внутрішні action) — у кінці
        names.sort(key=lambda n: (n in HIDDEN_TOPICS or "/_action/" in n, n))
        if [self.topic.itemText(i) for i in range(self.topic.count())] != names:
            self.topic.blockSignals(True)
            self.topic.clear()
            self.topic.addItems(names)
            if cur in names:
                self.topic.setCurrentText(cur)
            self.topic.blockSignals(False)

    def on_connected(self, ok):
        if ok:
            for topic in list(self.subs):
                self._subscribe(topic)
        else:
            self.stats.setText("")

    def add(self, topic):
        topic = (topic or "").strip()
        if not topic:
            return
        if topic not in self.subs:
            self.subs[topic] = {"sid": "e:" + topic, "data": None, "stats": {}, "delay": None, "type": ""}
            self.subs_list.addItem(topic)
            self._subscribe(topic)
        items = self.subs_list.findItems(topic, Qt.MatchFlag.MatchExactly)
        if items:
            self.subs_list.setCurrentItem(items[0])

    def _subscribe(self, topic):
        def done(ok, res, topic=topic):
            if not ok:
                self.error(f"{topic}: {res}")
            elif topic in self.subs:
                self.subs[topic]["type"] = res.get("type", "")
                self.subs[topic]["qos"] = f"{res.get('reliability')}, {res.get('durability')}"
        self.link.request("sub", done, topic=topic, sid="e:" + topic, max_hz=self.max_hz.value())

    def _set_rate(self, v):
        for topic in self.subs:
            self.link.request("sub_set", None, sid="e:" + topic, max_hz=v)

    def _remove(self):
        it = self.subs_list.currentItem()
        if not it:
            return
        topic = it.text()
        self.link.request("unsub", None, sid="e:" + topic)
        self.subs.pop(topic, None)
        self.subs_list.takeItem(self.subs_list.row(it))
        for k in [k for k in self.plot_keys if k[0] == topic]:
            self.plot_keys.discard(k)
        self._show(self.subs_list.currentItem().text() if self.subs_list.currentItem() else None)

    def on_msg(self, ev):
        topic = ev.get("topic")
        s = self.subs.get(topic)
        if s is None:
            return False
        if not self.btn_pause.isChecked():
            s["data"], s["stats"], s["delay"], s["t"] = ev.get("data"), ev.get("stats") or {}, ev.get("delay"), ev.get("t")
            if topic == self._shown:
                self._dirty = True
        if self.plot_keys:
            pairs = []
            for path, v in flatten(ev.get("data") or {}):
                if (topic, path) in self.plot_keys and isinstance(v, (int, float)) and not isinstance(v, bool):
                    pairs.append((f"{topic} {path}", float(v)))
            if pairs:
                self.plot.add_samples(pairs)
                self.plot.update()
        return True

    def on_stats(self, sid, st):
        if sid.startswith("e:"):
            s = self.subs.get(sid[2:])
            if s is not None:
                s["stats"] = st
                if sid[2:] == self._shown:
                    self._dirty = True

    def _show(self, topic):
        self._shown = topic
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items = {}
        self.tree.blockSignals(False)
        self._dirty = True

    def _render(self):
        if not self._dirty or not self.isVisible():
            return
        self._dirty = False
        s = self.subs.get(self._shown)
        if not s:
            self.stats.setText(_T("Оберіть тему вгорі й натисніть «Підписатися» (або двічі клацніть тему на вкладці «Граф»)."))
            return
        st = s.get("stats") or {}
        parts = [f"<b>{self._shown}</b> [{s.get('type', '')}]", fmt_rate(st.get("hz")), fmt_bw(st.get("bw")),
                 _TF("{0} Б/повід.", st.get("size", 0)), _TF("отримано {0}", st.get("count", 0))]
        if st.get("max_gap"):
            parts.append(_TF("макс. пауза {0:.0f} мс", st["max_gap"] * 1000))
        if s.get("delay") is not None:
            parts.append(_TF("затримка header.stamp {0:.1f} мс", s["delay"] * 1000))
        if st.get("age") and st["age"] > 2:
            parts.append(f"<span style='color:{kind_color('warn')}'>" + _TF("тиша {0:.0f} с", st["age"]) + "</span>")
        if s.get("qos"):
            parts.append("QoS: " + s["qos"])
        self.stats.setText("  ·  ".join(parts))
        if s.get("data") is None:
            return
        self.tree.blockSignals(True)
        self._fill_tree(None, s["data"], "")
        self.tree.blockSignals(False)

    def _fill_tree(self, parent, d, prefix):
        topic = self._shown
        if isinstance(d, dict):
            entries = list(d.items())
        elif isinstance(d, list):
            entries = [(f"[{i}]", v) for i, v in enumerate(d[:64])]
        else:
            return
        for k, v in entries:
            path = (f"{prefix}{k}" if str(k).startswith("[") else f"{prefix}.{k}" if prefix else str(k))
            it = self.items.get((topic, path))
            leaf = not isinstance(v, (dict, list))
            if it is None:
                it = QTreeWidgetItem([str(k), ""])
                if leaf and isinstance(v, (int, float)) and not isinstance(v, bool):
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(0, Qt.CheckState.Checked if (topic, path) in self.plot_keys else Qt.CheckState.Unchecked)
                it.setData(0, Qt.ItemDataRole.UserRole, path)
                (parent.addChild(it) if parent else self.tree.addTopLevelItem(it))
                self.items[(topic, path)] = it
                if not leaf and (parent is None or len(self.items) < 40):
                    it.setExpanded(True)
            if leaf:
                txt = f"{v:.6g}" if isinstance(v, float) else str(v)
                if it.text(1) != txt:
                    it.setText(1, txt)
            else:
                if isinstance(v, list):
                    it.setText(1, f"[{len(v)}]")
                self._fill_tree(it, v, path)

    def _plot_toggled(self, item, col):
        if col != 0 or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        key = (self._shown, item.data(0, Qt.ItemDataRole.UserRole))
        if item.checkState(0) == Qt.CheckState.Checked:
            self.plot_keys.add(key)
        else:
            self.plot_keys.discard(key)
            self.plot.set_visible(f"{key[0]} {key[1]}", False)

    def _copy(self, fmt):
        s = self.subs.get(self._shown)
        if s and s.get("data") is not None:
            copy_text(dump_doc(s["data"]) if fmt == "yaml" else json.dumps(s["data"], indent=2, ensure_ascii=False))

    def _save_csv(self):
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти графік"), "ros_plot.csv", "CSV (*.csv)")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.plot.to_csv())


# ================================ публікація + телекерування ================================
class Teleop(QWidget):
    """Кнопки / клавіші W A S D (стрілки) → Twist у /cmd_vel з частотою 10 Гц, поки натиснуто."""

    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        lay = QVBoxLayout(self)
        # поля в сітці «підпис — значення»: картка лишається вузькою, і вкладка вміщається в 1366 px
        form = QGridLayout()
        form.setHorizontalSpacing(8)
        self.topic = LineEdit()
        self.topic.setText(settings.get("ros2_teleop_topic") or "/cmd_vel")
        form.addWidget(QLabel(_T("Тема:")), 0, 0)
        form.addWidget(self.topic, 0, 1)
        self.stamped = QCheckBox("TwistStamped")
        self.stamped.setToolTip(_T("Новіші драйвери (ros2_control, Nav2 у Jazzy) очікують geometry_msgs/TwistStamped"))
        self.lin = QDoubleSpinBox()
        self.lin.setRange(0.01, 10)
        self.lin.setValue(float(settings.get("ros2_teleop_lin") or 0.3))
        self.lin.setSuffix(" m/s")
        self.ang = QDoubleSpinBox()
        self.ang.setRange(0.01, 10)
        self.ang.setValue(float(settings.get("ros2_teleop_ang") or 1.0))
        self.ang.setSuffix(" rad/s")
        form.addWidget(QLabel(_T("лінійна")), 1, 0)
        form.addWidget(self.lin, 1, 1)
        form.addWidget(QLabel(_T("кутова")), 2, 0)
        form.addWidget(self.ang, 2, 1)
        form.addWidget(self.stamped, 3, 1)
        lay.addLayout(form)
        grid = QGridLayout()
        self.moves = {}
        spec = [("↖", 0, 0, 1, 1), ("↑", 0, 1, 1, 0), ("↗", 0, 2, 1, -1), ("←", 1, 0, 0, 1), ("■", 1, 1, 0, 0),
                ("→", 1, 2, 0, -1), ("↙", 2, 0, -1, -1), ("↓", 2, 1, -1, 0), ("↘", 2, 2, -1, 1)]
        for txt, r, c, lx, az in spec:
            b = QPushButton(txt)
            b.setFixedSize(56, 44)
            f = b.font()
            f.setPointSize(f.pointSize() + 4)
            b.setFont(f)
            if txt == "■":
                b.clicked.connect(self.stop)
            else:
                b.pressed.connect(lambda lx=lx, az=az: self.drive(lx, az))
                b.released.connect(self.release)
            grid.addWidget(b, r, c)
        g = QWidget()
        g.setLayout(grid)
        lay.addWidget(g, 0, Qt.AlignmentFlag.AlignHCenter)
        self.lbl = CaptionLabel(_T("Клацніть сюди й керуйте клавішами W/A/S/D або стрілками; пробіл — стоп."))
        set_secondary(self.lbl)
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.active = False
        self.keys = set()
        self._stop_timer = QTimer(self, singleShot=True, interval=400, timeout=self._unpub)

    def _data(self, lx, az):
        tw = {"linear": {"x": lx * self.lin.value(), "y": 0.0, "z": 0.0},
              "angular": {"x": 0.0, "y": 0.0, "z": az * self.ang.value()}}
        if self.stamped.isChecked():
            return "geometry_msgs/msg/TwistStamped", {"header": {"frame_id": "base_link"}, "twist": tw}
        return "geometry_msgs/msg/Twist", tw

    def drive(self, lx, az):
        self._stop_timer.stop()
        typ, data = self._data(lx, az)
        settings.put(ros2_teleop_topic=self.topic.text().strip(), ros2_teleop_lin=self.lin.value(),
                     ros2_teleop_ang=self.ang.value())
        if self.active:
            self.tab.link.request("pub_update", None, pid="teleop", data=data)
        else:
            self.active = True
            self.tab.link.request("pub", self._started, pid="teleop", topic=self.topic.text().strip() or "/cmd_vel",
                                  type=typ, data=data, rate=10, auto_header=self.stamped.isChecked())
        self.lbl.setText(_TF("▶ {0}: лінійна {1:+.2f} м/с, кутова {2:+.2f} рад/с", self.topic.text(),
                             lx * self.lin.value(), az * self.ang.value()))

    def _started(self, ok, res):
        if not ok:
            self.active = False
            self.tab.error(res)
        elif not res.get("subscribers"):
            self.lbl.setText(self.lbl.text() + "  ·  ⚠ " + _T("на цю тему ніхто не підписаний"))

    def release(self):
        if not self.active:
            return
        _typ, data = self._data(0, 0)
        self.tab.link.request("pub_update", None, pid="teleop", data=data)
        self._stop_timer.start()

    def _unpub(self):
        if self.active and not self.keys:
            self.active = False
            self.tab.link.request("unpub", None, pid="teleop")
            self.lbl.setText(_T("■ зупинено"))

    def stop(self):
        self.keys.clear()
        if self.active:
            _typ, data = self._data(0, 0)
            self.tab.link.request("pub_update", None, pid="teleop", data=data)
            self._stop_timer.start(150)

    KEYMAP = {Qt.Key.Key_W: (1, 0), Qt.Key.Key_Up: (1, 0), Qt.Key.Key_S: (-1, 0), Qt.Key.Key_Down: (-1, 0),
              Qt.Key.Key_A: (0, 1), Qt.Key.Key_Left: (0, 1), Qt.Key.Key_D: (0, -1), Qt.Key.Key_Right: (0, -1)}

    def _from_keys(self):
        lx = sum(self.KEYMAP[k][0] for k in self.keys)
        az = sum(self.KEYMAP[k][1] for k in self.keys)
        if lx < 0:
            az = -az          # як у teleop_twist_keyboard: назад з поворотом — дзеркально
        return max(-1, min(1, lx)), max(-1, min(1, az))

    def keyPressEvent(self, e):
        if e.isAutoRepeat():
            return
        if e.key() == Qt.Key.Key_Space:
            self.stop()
            return
        if e.key() in self.KEYMAP:
            self.keys.add(e.key())
            self.drive(*self._from_keys())
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.isAutoRepeat():
            return
        if e.key() in self.keys:
            self.keys.discard(e.key())
            if self.keys:
                self.drive(*self._from_keys())
            else:
                self.release()
            return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        if self.keys:
            self.keys.clear()
            self.release()
        super().focusOutEvent(e)


class PublishTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QHBoxLayout(self)
        left = Card(_T("Публікація"), _T("JSON або YAML, як у «ros2 topic pub»; «Шаблон» підставляє всі поля типу"))
        f = QGridLayout()
        self.topic = ComboBox()
        self.topic.setMinimumWidth(200)
        f.addWidget(QLabel(_T("Тема:")), 0, 0)
        f.addWidget(self.topic, 0, 1)
        self.topic_edit = LineEdit()
        self.topic_edit.setPlaceholderText(_T("або нова тема, напр. /my_topic"))
        f.addWidget(self.topic_edit, 0, 2)
        self.type = ComboBox()
        self.type.setMinimumWidth(200)
        f.addWidget(QLabel(_T("Тип:")), 1, 0)
        f.addWidget(self.type, 1, 1)
        self.type_edit = LineEdit()
        self.type_edit.setPlaceholderText("std_msgs/msg/String")
        f.addWidget(self.type_edit, 1, 2)
        left.body.addLayout(f)
        self.topic.currentTextChanged.connect(self._topic_changed)
        self.editor = QPlainTextEdit()
        self.editor.setFont(mono_font(10))
        self.editor.setPlaceholderText('{"data": "hello"}\n\nабо YAML:\nlinear: {x: 0.5}\nangular: {z: 0.3}')
        left.body.addWidget(self.editor, 1)
        row = QHBoxLayout()
        b = PushButton(FIF.APPLICATION, _T("Шаблон"))
        b.clicked.connect(self._template)
        row.addWidget(b)
        row.addWidget(QLabel(_T("частота")))
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0, 1000)
        self.rate.setValue(1)
        self.rate.setSuffix(" Hz")
        self.rate.setSpecialValueText(_T("один раз"))
        row.addWidget(self.rate)
        self.latched = QCheckBox("transient_local")
        self.latched.setToolTip(_T("«Латч»: пізні підписники отримають останнє повідомлення (як /map, /robot_description)"))
        row.addWidget(self.latched)
        self.auto_hdr = QCheckBox(_T("header = зараз"))
        self.auto_hdr.setToolTip(_T("Заповнювати header.stamp поточним часом при кожній публікації"))
        row.addWidget(self.auto_hdr)
        row.addStretch(1)
        b = PrimaryPushButton(FIF.PLAY, _T("Публікувати"))
        b.clicked.connect(self._publish)
        row.addWidget(b)
        left.body.addLayout(row)
        self.active = _table([_T("Тема"), _T("Тип"), _T("Частота"), _T("Надіслано"), _T("Підписників")])
        self.active.setMaximumHeight(150)
        left.body.addWidget(QLabel(_T("<b>Активні видавці</b>")))
        left.body.addWidget(self.active)
        b = PushButton(FIF.CLOSE, _T("Зупинити вибраного"))
        b.clicked.connect(self._stop_sel)
        left.body.addWidget(b)
        lay.addWidget(left, 3)
        right = Card(_T("Телекерування"), _T("Twist для мобільного робота: кнопки або клавіатура"))
        self.teleop = Teleop(self)
        right.body.addWidget(self.teleop)
        right.body.addStretch(1)
        lay.addWidget(right, 2)
        self.pubs = {}
        self._n = 0
        self._types = {}
        self._poll = QTimer(self, interval=1000, timeout=self._refresh_active)

    def on_graph(self, g):
        self._types = {t["name"]: t["types"] for t in g.get("topics", [])}
        names = sorted(self._types)
        cur = self.topic.currentText()
        if [self.topic.itemText(i) for i in range(self.topic.count())] != names:
            self.topic.blockSignals(True)
            self.topic.clear()
            self.topic.addItems(names)
            if cur in names:
                self.topic.setCurrentText(cur)
            self.topic.blockSignals(False)
        types = sorted({x for ts in self._types.values() for x in ts} | {
            "std_msgs/msg/String", "std_msgs/msg/Float64", "std_msgs/msg/Int32", "std_msgs/msg/Bool",
            "geometry_msgs/msg/Twist", "geometry_msgs/msg/PoseStamped", "geometry_msgs/msg/PoseWithCovarianceStamped",
            "sensor_msgs/msg/JointState", "std_srvs/srv/Empty".replace("srv/Empty", "msg/Empty")})
        cur = self.type.currentText()
        if [self.type.itemText(i) for i in range(self.type.count())] != types:
            self.type.blockSignals(True)
            self.type.clear()
            self.type.addItems(types)
            if cur in types:
                self.type.setCurrentText(cur)
            self.type.blockSignals(False)

    def on_connected(self, ok):
        if ok:
            self._poll.start()
        else:
            self._poll.stop()
            self.pubs.clear()
            self.active.setRowCount(0)
            self.teleop.active = False

    def set_target(self, topic, typ):
        self.topic_edit.setText(topic)
        if typ:
            self.type_edit.setText(typ)
        self._template()

    def _topic_changed(self, name):
        ts = self._types.get(name)
        if ts:
            self.type.setCurrentText(ts[0])
            self.type_edit.clear()
        self.topic_edit.clear()

    def _cur(self):
        return (self.topic_edit.text().strip() or self.topic.currentText().strip(),
                self.type_edit.text().strip() or self.type.currentText().strip())

    def _template(self):
        _topic, typ = self._cur()
        if not typ:
            return

        def done(ok, res):
            if not ok:
                return self.error(res)
            self.editor.setPlainText(dump_doc(res.get("template") or {}))
        self.link.request("interface", done, type=typ)

    def _publish(self):
        topic, typ = self._cur()
        if not topic or not typ:
            return self.error(_T("вкажіть тему і тип"))
        try:
            data = parse_doc(self.editor.toPlainText())
        except ValueError as e:
            return self.error(str(e))
        self._n += 1
        pid = f"u{self._n}"
        rate = self.rate.value()

        def done(ok, res):
            if not ok:
                return self.error(res)
            if rate > 0:
                self.pubs[pid] = {"topic": topic, "type": typ, "rate": rate}
                self._refresh_active()
            self.page.status(_TF("опубліковано в {0} · підписників {1}", topic, res.get("subscribers", 0)), "ok")
        self.link.request("pub", done, pid=pid, topic=topic, type=typ, data=data, rate=rate,
                          latched=self.latched.isChecked(), auto_header=self.auto_hdr.isChecked())

    def _refresh_active(self):
        if not self.pubs:
            self.active.setRowCount(0)
            return

        def done(ok, res):
            if not ok:
                return
            rows = [(pid, self.pubs[pid], res.get(pid, {})) for pid in list(self.pubs) if pid in res]
            self.active.setRowCount(len(rows))
            for r, (pid, p, st) in enumerate(rows):
                for c, v in enumerate([p["topic"], p["type"], fmt_rate(p["rate"]), st.get("count", 0), st.get("subscribers", 0)]):
                    it = _ro(v)
                    it.setData(Qt.ItemDataRole.UserRole, pid)
                    self.active.setItem(r, c, it)
        self.link.request("pubs", done)

    def _stop_sel(self):
        r = self.active.currentRow()
        if r < 0:
            return
        pid = self.active.item(r, 0).data(Qt.ItemDataRole.UserRole)
        self.pubs.pop(pid, None)
        self.link.request("unpub", lambda *_: self._refresh_active(), pid=pid)


# ================================ сервіси ================================
class ServicesTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QHBoxLayout(self)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.filter = LineEdit()
        self.filter.setPlaceholderText(_T("фільтр сервісів…"))
        self.filter.textChanged.connect(self._fill)
        ll.addWidget(self.filter)
        self.chk_sys = QCheckBox(_T("службові (параметри, життєвий цикл)"))
        self.chk_sys.toggled.connect(self._fill)
        ll.addWidget(self.chk_sys)
        self.table = _table([_T("Сервіс"), _T("Тип")])
        self.table.itemSelectionChanged.connect(self._selected)
        ll.addWidget(self.table, 1)
        lay.addWidget(left, 1)
        right = Card(_T("Виклик сервісу"), _T("Запит — JSON або YAML; поля підставляються автоматично"))
        self.name = QLabel("—")
        self.name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.body.addWidget(self.name)
        self.req = QPlainTextEdit()
        self.req.setFont(mono_font(10))
        right.body.addWidget(self.req, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel(_T("тайм-аут")))
        self.timeout = QDoubleSpinBox()
        self.timeout.setRange(0.5, 120)
        self.timeout.setValue(5)
        self.timeout.setSuffix(" s")
        row.addWidget(self.timeout)
        row.addStretch(1)
        b = PushButton(FIF.PHONE, _T("Викликати"))
        b.clicked.connect(self._call)
        row.addWidget(b)
        right.body.addLayout(row)
        right.body.addWidget(QLabel(_T("<b>Відповідь</b>")))
        self.resp = QPlainTextEdit()
        self.resp.setReadOnly(True)
        self.resp.setFont(mono_font(10))
        right.body.addWidget(self.resp, 1)
        lay.addWidget(right, 1)
        self.services = []

    def on_graph(self, g):
        if g.get("services") != self.services:
            self.services = g.get("services", [])
            self._fill()

    def _fill(self):
        flt = self.filter.text().strip().lower()
        sysw = ("/describe_parameters", "/get_parameters", "/get_parameter_types", "/list_parameters", "/set_parameters",
                "/set_parameters_atomically", "/get_type_description", "/_action/")
        rows = [s for s in self.services if (self.chk_sys.isChecked() or not any(w in s["name"] for w in sysw))
                and (not flt or flt in s["name"].lower() or flt in ", ".join(s["types"]).lower())]
        cur = self.table.item(self.table.currentRow(), 0).text() if self.table.currentRow() >= 0 and self.table.item(self.table.currentRow(), 0) else None
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, s in enumerate(rows):
            self.table.setItem(r, 0, _ro(s["name"]))
            self.table.setItem(r, 1, _ro(", ".join(s["types"])))
            if s["name"] == cur:
                self.table.selectRow(r)
        self.table.blockSignals(False)

    def _selected(self):
        r = self.table.currentRow()
        if r < 0:
            return
        name, typ = self.table.item(r, 0).text(), self.table.item(r, 1).text().split(",")[0]
        self.name.setText(f"<b>{name}</b>  [{typ}]")
        self._sel = (name, typ)

        def done(ok, res):
            if ok:
                self.req.setPlainText(dump_doc(res.get("request") or {}))
                self.resp.setPlainText(_T("Поля відповіді: ") + ", ".join(f"{k}: {v}" for k, v in (res.get("response_fields") or {}).items()))
            else:
                self.error(res)
        self.link.request("interface", done, type=typ, kind="srv")

    def _call(self):
        sel = getattr(self, "_sel", None)
        if not sel:
            return
        try:
            req = parse_doc(self.req.toPlainText())
        except ValueError as e:
            return self.error(str(e))
        self.resp.setPlainText(_T("⏳ виклик…"))

        def done(ok, res):
            if ok:
                self.resp.setPlainText(_TF("✓ {0} мс\n\n", res.get("ms")) + dump_doc(res.get("response")))
            else:
                self.resp.setPlainText("✗ " + str(res))
        self.link.request("call", done, service=sel[0], type=sel[1], request=req, timeout=self.timeout.value())


# ================================ параметри ================================
class ParamsTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel(_T("Вузол:")))
        self.node = ComboBox()
        self.node.setMinimumWidth(220)
        bar.addWidget(self.node)
        b = PushButton(FIF.DOWNLOAD, _T("Завантажити"))
        b.clicked.connect(self.load)
        bar.addWidget(b)
        self.filter = LineEdit()
        self.filter.setPlaceholderText(_T("фільтр…"))
        self.filter.textChanged.connect(self._apply_filter)
        bar.addWidget(self.filter, 1)
        b = PushButton(FIF.SAVE, _T("YAML…"))
        b.setToolTip(_T("Зберегти параметри у форматі ros2 param dump (для --params-file)"))
        b.clicked.connect(self._dump)
        bar.addWidget(b)
        lay.addLayout(bar)
        self.table = _table([_T("Параметр"), _T("Тип"), _T("Значення"), _T("Опис")], stretch=3)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.table.itemChanged.connect(self._edited)
        lay.addWidget(self.table, 1)
        self.hint = CaptionLabel(_T("Двічі клацніть значення, щоб змінити — нове значення одразу надсилається вузлу (set_parameters)."))
        set_secondary(self.hint)
        lay.addWidget(self.hint)
        self.params = []

    def on_graph(self, g):
        names = g.get("nodes", [])
        cur = self.node.currentText()
        if [self.node.itemText(i) for i in range(self.node.count())] != names:
            self.node.blockSignals(True)
            self.node.clear()
            self.node.addItems(names)
            if cur in names:
                self.node.setCurrentText(cur)
            self.node.blockSignals(False)

    def select(self, node):
        self.node.setCurrentText(node)
        self.load()

    def load(self):
        node = self.node.currentText()
        if not node:
            return
        self.hint.setText(_T("⏳ читання…"))

        def done(ok, res):
            if not ok:
                self.hint.setText("✗ " + str(res))
                return
            self.params = res.get("params", [])
            self._fill()
            self.hint.setText(_TF("{0}: {1} параметрів. Двічі клацніть значення, щоб змінити.", node, len(self.params)))
        self.link.request("params", done, node=node)

    def _fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.params))
        for r, p in enumerate(self.params):
            self.table.setItem(r, 0, _ro(p["name"]))
            self.table.setItem(r, 1, _ro(p["type"]))
            v = p["value"]
            it = QTableWidgetItem(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, bool)) else str(v))
            if p.get("read_only"):
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it.setForeground(QColor(kind_color("dim")))
            self.table.setItem(r, 2, it)
            d = p.get("description") or ""
            if p.get("range"):
                lo, hi, st = p["range"]
                d += f"  [{lo:g} … {hi:g}" + (f", {_T('крок')} {st:g}" if st else "") + "]"
            self.table.setItem(r, 3, _ro(d))
        self.table.blockSignals(False)
        self._apply_filter()

    def _apply_filter(self):
        f = self.filter.text().strip().lower()
        for r in range(self.table.rowCount()):
            self.table.setRowHidden(r, bool(f) and f not in self.table.item(r, 0).text().lower())

    def _edited(self, item):
        if item.column() != 2:
            return
        r = item.row()
        p = self.params[r]
        node = self.node.currentText()
        old = p["value"]

        def done(ok, res):
            self.table.blockSignals(True)
            if ok:
                p["value"] = item.text()
                item.setBackground(QColor(34, 197, 94, 70))
                self.hint.setText(_TF("✓ {0} = {1}", p["name"], item.text()))
            else:
                item.setText(json.dumps(old, ensure_ascii=False) if isinstance(old, (list, bool)) else str(old))
                self.hint.setText("✗ " + str(res))
            self.table.blockSignals(False)
        self.link.request("set_param", done, node=node, name=p["name"], type=p["type"], value=item.text())

    def _dump(self):
        if not self.params:
            return
        node = self.node.currentText()
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти параметри"), node.strip("/").replace("/", "_") + ".yaml",
                                           "YAML (*.yaml)")
        if not p:
            return
        vals = {x["name"]: x["value"] for x in self.params}
        nested = {}
        for k, v in vals.items():
            cur = nested
            parts = k.split(".")
            for part in parts[:-1]:
                cur = cur.setdefault(part, {})
            cur[parts[-1]] = v
        doc = {node: {"ros__parameters": nested}}
        with open(p, "w", encoding="utf-8") as f:
            f.write(dump_doc(doc))


# ================================ /rosout ================================
class LogTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn = PushButton(FIF.PLAY, _T("Слухати /rosout"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        bar.addWidget(self.btn)
        bar.addWidget(QLabel(_T("рівень ≥")))
        self.level = QComboBox()
        for v, n in ((10, "DEBUG"), (20, "INFO"), (30, "WARN"), (40, "ERROR")):
            self.level.addItem(n, v)
        self.level.setCurrentIndex(1)
        self.level.currentIndexChanged.connect(self._refilter)
        bar.addWidget(self.level)
        self.node = LineEdit()
        self.node.setPlaceholderText(_T("вузол…"))
        self.node.textChanged.connect(self._refilter)
        bar.addWidget(self.node)
        self.text = LineEdit()
        self.text.setPlaceholderText(_T("пошук у тексті…"))
        self.text.textChanged.connect(self._refilter)
        bar.addWidget(self.text, 1)
        self.counts = Chip("", "dim")
        bar.addWidget(self.counts)
        for t, fn in ((_T("🧹"), self._clear), (_T("💾"), self._save)):
            b = PushButton(t)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.table = _table([_T("Час"), _T("Рівень"), _T("Вузол"), _T("Повідомлення"), _T("Місце в коді")], stretch=3)
        self.table.setFont(mono_font(9))
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table, 1)
        self.rows = []
        self.n_by_level = {}
        self._pending = []
        self._timer = QTimer(self, interval=200, timeout=self._flush)
        self._timer.start()

    def on_connected(self, ok):
        if ok and self.btn.isChecked():
            self._toggle(True)

    def _toggle(self, on):
        self.btn.setText(_T("Зупинити") if on else _T("Слухати /rosout"))
        self.btn.setIcon(FIF.PAUSE if on else FIF.PLAY)
        if on:
            self.link.request("sub", lambda ok, r: ok or self.error(r), topic="/rosout", type="rcl_interfaces/msg/Log",
                              sid="rosout", max_hz=10000, depth=1000, trunc=4096)
        else:
            self.link.request("unsub", None, sid="rosout")

    def on_msg(self, ev):
        d = ev.get("data") or {}
        st = d.get("stamp") or {}
        t = st.get("sec", 0) + st.get("nanosec", 0) * 1e-9
        lvl = int(d.get("level") or 20)
        row = (t, lvl, d.get("name", ""), d.get("msg", ""), f"{d.get('file', '')}:{d.get('line', '')} {d.get('function', '')}")
        self.rows.append(row)
        if len(self.rows) > 20000:
            del self.rows[:5000]
        self.n_by_level[lvl] = self.n_by_level.get(lvl, 0) + 1
        if self._ok(row):
            self._pending.append(row)

    def _ok(self, row):
        lvl = row[1] if row[1] >= 10 else {1: 10, 2: 20, 4: 30, 8: 40, 16: 50}.get(row[1], 20)
        if lvl < self.level.currentData():
            return False
        n, txt = self.node.text().strip().lower(), self.text.text().strip().lower()
        return (not n or n in row[2].lower()) and (not txt or txt in row[3].lower())

    def _flush(self):
        if not self._pending:
            return
        rows, self._pending = self._pending, []
        self._append(rows)
        w = sum(v for k, v in self.n_by_level.items() if k in (30, 4))
        e = sum(v for k, v in self.n_by_level.items() if k in (40, 50, 8, 16))
        self.counts.set(_TF("⚠ {0}  ⛔ {1}", w, e), "err" if e else "warn" if w else "dim")

    def _append(self, rows):
        at_end = self.table.verticalScrollBar().value() >= self.table.verticalScrollBar().maximum() - 2
        n0 = self.table.rowCount()
        self.table.setRowCount(n0 + len(rows))
        for i, (t, lvl, node, msg, where) in enumerate(rows):
            name, kind = LOG_LEVELS.get(lvl, (str(lvl), "rx"))
            vals = [time.strftime("%H:%M:%S", time.localtime(t)) + f".{int((t % 1) * 1000):03d}", name, node, msg, where]
            for c, v in enumerate(vals):
                it = _ro(v)
                if c in (1, 3) and kind_color(kind):
                    it.setForeground(QColor(kind_color(kind)))
                self.table.setItem(n0 + i, c, it)
        if self.table.rowCount() > 5000:
            for _ in range(self.table.rowCount() - 5000):
                self.table.removeRow(0)
        if at_end:
            self.table.scrollToBottom()

    def _refilter(self):
        self.table.setRowCount(0)
        self._append([r for r in self.rows[-5000:] if self._ok(r)])

    def _clear(self):
        self.rows.clear()
        self.n_by_level.clear()
        self.table.setRowCount(0)
        self.counts.set("", "dim")

    def _save(self):
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти журнал"), "rosout.log", _T("Текст (*.log *.txt)"))
        if p:
            with open(p, "w", encoding="utf-8") as f:
                for t, lvl, node, msg, where in self.rows:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))} [{LOG_LEVELS.get(lvl, (lvl,))[0]}] "
                            f"[{node}] {msg}  ({where})\n")


# ================================ TF ================================
class TfTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn = PushButton(FIF.PLAY, _T("Слухати /tf і /tf_static"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        bar.addWidget(self.btn)
        self.info = QLabel("")
        bar.addWidget(self.info, 1)
        lay.addLayout(bar)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([_T("Кадр"), "x, y, z (m)", "roll, pitch, yaw (°)", _T("Частота"), _T("Давність"), ""])
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setFont(mono_font(9.5))
        lay.addWidget(self.tree, 1)
        self.items = {}

    def on_connected(self, ok):
        if ok and self.btn.isChecked():
            self._toggle(True)

    def _toggle(self, on):
        self.btn.setText(_T("Зупинити") if on else _T("Слухати /tf і /tf_static"))
        self.btn.setIcon(FIF.PAUSE if on else FIF.PLAY)
        self.link.request("tf", lambda ok, r: ok or self.error(r), on=on, reset=on)
        if on:
            self.tree.clear()
            self.items = {}

    def on_tf(self, frames):
        by = {f["child"]: f for f in frames}
        roots = sorted({f["parent"] for f in frames if f["parent"] not in by})
        children = {}
        for f in frames:
            children.setdefault(f["parent"], []).append(f["child"])
        wanted = set()

        def ensure(name, parent_item):
            it = self.items.get(name)
            if it is None or (it.parent() is not parent_item and not (parent_item is None and it.parent() is None)):
                if it is not None:
                    (it.parent().removeChild(it) if it.parent() else self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it)))
                it = QTreeWidgetItem([name])
                (parent_item.addChild(it) if parent_item else self.tree.addTopLevelItem(it))
                it.setExpanded(True)
                self.items[name] = it
            wanted.add(name)
            f = by.get(name)
            if f:
                it.setText(1, "{:+.3f}, {:+.3f}, {:+.3f}".format(*f["xyz"]))
                it.setText(2, "{:+.1f}, {:+.1f}, {:+.1f}".format(*f["rpy"]))
                it.setText(3, _T("статичний") if f["static"] else fmt_rate(f["hz"]))
                age = f.get("age")
                stale = not f["static"] and age is not None and age > 1.0
                it.setText(4, "—" if f["static"] or age is None else f"{age:.2f} s")
                it.setForeground(4, QColor(kind_color("warn")) if stale else self.tree.palette().text().color())
                it.setText(5, "⚠ " + _T("застарів") if stale else "")
            for ch in sorted(children.get(name, [])):
                ensure(ch, it)
        for r in roots:
            ensure(r, None)
        for name in [n for n in self.items if n not in wanted]:
            it = self.items.pop(name)
            try:
                (it.parent().removeChild(it) if it.parent() else self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it)))
            except RuntimeError:
                pass
        multi = len(roots) > 1
        self.info.setText(_TF("кадрів {0} · коренів {1}", len(frames), len(roots)) +
                          ("  ·  ⚠ " + _T("дерево розірване — кілька коренів: ") + ", ".join(roots) if multi else ""))


# ================================ зображення ================================
class ImageTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel(_T("Тема:")))
        self.topic = ComboBox()
        self.topic.setMinimumWidth(220)
        bar.addWidget(self.topic, 1)
        bar.addWidget(QLabel(_T("до")))
        self.fps = QSpinBox()
        self.fps.setRange(1, 30)
        self.fps.setValue(10)
        self.fps.setSuffix(" fps")
        bar.addWidget(self.fps)
        self.width_box = QComboBox()
        for w in (320, 640, 960, 1280):
            self.width_box.addItem(f"{w}px", w)
        self.width_box.setCurrentIndex(1)
        bar.addWidget(self.width_box)
        self.btn = PushButton(FIF.PLAY, _T("Показати"))
        self.btn.setCheckable(True)
        self.btn.toggled.connect(self._toggle)
        bar.addWidget(self.btn)
        b = PushButton(FIF.CAMERA, _T("Зберегти кадр"))
        b.clicked.connect(self._snapshot)
        bar.addWidget(b)
        lay.addLayout(bar)
        self.view = QLabel(_T("Оберіть тему sensor_msgs/Image або CompressedImage"))
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumHeight(240)
        self.view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.view.setStyleSheet("background: #111; color: #888; border-radius: 6px;")
        lay.addWidget(self.view, 1)
        self.info = QLabel("")
        lay.addWidget(self.info)
        self.pix = None

    def on_graph(self, g):
        names = [t["name"] for t in g.get("topics", []) if any("Image" in x for x in t["types"])]
        cur = self.topic.currentText()
        if [self.topic.itemText(i) for i in range(self.topic.count())] != names:
            self.topic.blockSignals(True)
            self.topic.clear()
            self.topic.addItems(names)
            if cur in names:
                self.topic.setCurrentText(cur)
            self.topic.blockSignals(False)

    def on_connected(self, ok):
        if not ok and self.btn.isChecked():
            self.btn.setChecked(False)

    def show_topic(self, topic):
        self.topic.setCurrentText(topic)
        if self.btn.isChecked():
            self._toggle(True)
        else:
            self.btn.setChecked(True)

    def _toggle(self, on):
        self.btn.setText(_T("Зупинити") if on else _T("Показати"))
        self.btn.setIcon(FIF.CLOSE if on else FIF.PLAY)
        if on:
            self.link.request("sub", lambda ok, r: ok or self.error(r), topic=self.topic.currentText(), sid="img",
                              mode="image", max_hz=self.fps.value(), img_w=self.width_box.currentData(), depth=2)
        else:
            self.link.request("unsub", None, sid="img")

    def on_image(self, ev):
        if ev.get("error"):
            self.info.setText("⚠ " + ev["error"])
            return
        if ev.get("kind") == "compressed":
            img = QImage.fromData(base64.b64decode(ev["data"]))
        else:
            raw = base64.b64decode(ev["data"])
            w, h = ev["w"], ev["h"]
            fmt = QImage.Format.Format_RGB888 if ev["fmt"] == "rgb8" else QImage.Format.Format_Grayscale8
            bpl = w * (3 if ev["fmt"] == "rgb8" else 1)
            img = QImage(raw, w, h, bpl, fmt).copy()
        if img.isNull():
            return
        self.pix = QPixmap.fromImage(img)
        self.view.setPixmap(self.pix.scaled(self.view.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        st = ev.get("stats") or {}
        src = f"{ev.get('src_w')}×{ev.get('src_h')} {ev.get('encoding')}" if ev.get("kind") == "raw" else ev.get("format", "")
        self.info.setText(f"{src}  ·  {fmt_rate(st.get('hz'))}  ·  {fmt_bw(st.get('bw'))}")

    def _snapshot(self):
        if not self.pix:
            return
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти кадр"), time.strftime("ros_image_%H%M%S.png"), "PNG (*.png)")
        if p:
            self.pix.save(p)


# ================================ rosbag ================================
class BagTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QHBoxLayout(self)
        rec = Card(_T("Запис"), _T("ros2 bag record на машині, де працює ROS (локально або на роботі)"))
        self.all = QCheckBox(_T("усі теми (-a)"))
        self.all.setChecked(True)
        rec.body.addWidget(self.all)
        self.topics = QListWidget()
        self.topics.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.all.toggled.connect(lambda on: self.topics.setEnabled(not on))
        self.topics.setEnabled(False)
        rec.body.addWidget(self.topics, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel(_T("Каталог:")))
        self.out = LineEdit()
        self.out.setText(settings.get("ros2_bag_dir") or "~/bags")
        row.addWidget(self.out, 1)
        self.storage = QComboBox()
        for s, t in (("", _T("формат за замовч.")), ("mcap", "MCAP"), ("sqlite3", "SQLite3")):
            self.storage.addItem(t, s)
        row.addWidget(self.storage)
        rec.body.addLayout(row)
        self.btn_rec = PushButton(FIF.VIDEO, _T("Почати запис"))
        self.btn_rec.setCheckable(True)
        self.btn_rec.toggled.connect(self._record)
        rec.body.addWidget(self.btn_rec)
        lay.addWidget(rec, 1)
        play = Card(_T("Відтворення та інформація"), _T("Шлях до каталогу bag на машині з ROS"))
        row = QHBoxLayout()
        self.path = LineEdit()
        self.path.setPlaceholderText("~/bags/rec_…")
        row.addWidget(self.path, 1)
        b = PushButton(FIF.FOLDER, _T("Обрати…"))
        b.clicked.connect(self._browse)
        row.addWidget(b)
        play.body.addLayout(row)
        row = QHBoxLayout()
        b = PushButton(_T("ℹ Інформація"))
        b.clicked.connect(self._info)
        row.addWidget(b)
        row.addWidget(QLabel(_T("швидкість")))
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0.05, 20)
        self.rate.setValue(1.0)
        self.rate.setSuffix("×")
        row.addWidget(self.rate)
        self.loop = QCheckBox(_T("по колу"))
        row.addWidget(self.loop)
        self.btn_play = PushButton(FIF.PLAY, _T("Відтворити"))
        self.btn_play.setCheckable(True)
        self.btn_play.toggled.connect(self._play)
        row.addWidget(self.btn_play)
        play.body.addLayout(row)
        self.log = LogView(max_lines=4000)
        play.body.addWidget(self.log, 1)
        lay.addWidget(play, 2)
        self.rec_rid = self.play_rid = None

    def on_graph(self, g):
        names = [t["name"] for t in g.get("topics", [])]
        have = [self.topics.item(i).text() for i in range(self.topics.count())]
        if have != names:
            sel = {i.text() for i in self.topics.selectedItems()}
            self.topics.clear()
            for n in names:
                it = QListWidgetItem(n)
                self.topics.addItem(it)
                it.setSelected(n in sel)

    def on_connected(self, ok):
        if not ok:
            for b in (self.btn_rec, self.btn_play):
                b.blockSignals(True)
                b.setChecked(False)
                b.blockSignals(False)
            self.btn_rec.setText(_T("Почати запис"))
            self.btn_rec.setIcon(FIF.VIDEO)
            self.btn_play.setText(_T("Відтворити"))
            self.btn_play.setIcon(FIF.PLAY)

    def preselect(self, topics):
        self.all.setChecked(False)
        for i in range(self.topics.count()):
            self.topics.item(i).setSelected(self.topics.item(i).text() in topics)

    def _run(self, cmd, kind):
        def done(ok, res):
            if not ok:
                self.log.log(str(res), "err")
                if kind == "rec":
                    self.btn_rec.setChecked(False)
                elif kind == "play":
                    self.btn_play.setChecked(False)
                return
            if kind == "rec":
                self.rec_rid = res["rid"]
            elif kind == "play":
                self.play_rid = res["rid"]
        self.log.log("$ " + " ".join(cmd), "info")
        self.link.request("run", done, cmd=cmd, rid=f"{kind}{int(time.time() * 1000) % 100000}")

    def _record(self, on):
        if on:
            base = self.out.text().strip() or "~/bags"
            settings.put(ros2_bag_dir=base)
            path = base.rstrip("/") + "/" + time.strftime("rec_%Y%m%d_%H%M%S")
            cmd = ["ros2", "bag", "record", "-o", path]
            if self.storage.currentData():
                cmd += ["-s", self.storage.currentData()]
            if self.all.isChecked():
                cmd.append("-a")
            else:
                sel = [i.text() for i in self.topics.selectedItems()]
                if not sel:
                    self.log.log(_T("Оберіть теми або «усі теми»"), "warn")
                    self.btn_rec.setChecked(False)
                    return
                cmd += sel
            # каталог bag створює сам ros2 bag; батьківський — створюємо
            self.link.request("run", None, cmd=["mkdir", "-p", base], any=True, rid="mk")
            self.path.setText(path)
            self.btn_rec.setText(_T("Зупинити запис"))
            self.btn_rec.setIcon(FIF.CLOSE)
            self._run(cmd, "rec")
        else:
            self.btn_rec.setText(_T("Почати запис"))
            self.btn_rec.setIcon(FIF.VIDEO)
            if self.rec_rid:
                self.link.request("stop", lambda ok, r: self.log.log(_T("запис зупинено"), "ok"), rid=self.rec_rid)
                self.rec_rid = None

    def _play(self, on):
        if on:
            path = self.path.text().strip()
            if not path:
                self.btn_play.setChecked(False)
                return
            cmd = ["ros2", "bag", "play", path, "-r", f"{self.rate.value():g}"] + (["-l"] if self.loop.isChecked() else [])
            self.btn_play.setText(_T("Зупинити"))
            self.btn_play.setIcon(FIF.CLOSE)
            self._run(cmd, "play")
        else:
            self.btn_play.setText(_T("Відтворити"))
            self.btn_play.setIcon(FIF.PLAY)
            if self.play_rid:
                self.link.request("stop", None, rid=self.play_rid)
                self.play_rid = None

    def _info(self):
        if self.path.text().strip():
            self._run(["ros2", "bag", "info", self.path.text().strip()], "info")

    def _browse(self):
        base = self.out.text().strip() or "~"

        def done(ok, res):
            if not ok:
                return self.error(res)
            bags = [i["name"] for i in res["items"] if i["bag"]]
            if not bags:
                self.log.log(_TF("У {0} немає bag-каталогів", res["path"]), "warn")
                return
            from PyQt6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getItem(self, _T("Bag"), res["path"], sorted(bags, reverse=True), 0, False)
            if ok:
                self.path.setText(res["path"].rstrip("/") + "/" + name)
        self.link.request("ls", done, path=base)

    def on_proc(self, ev):
        rid = ev.get("rid", "")
        if rid == "mk":
            return
        if "line" in ev:
            line = ev["line"]
            kind = "err" if "[ERROR]" in line or "error" in line.lower() else "warn" if "[WARN]" in line else "rx"
            self.log.log(line, kind, stamp=False)
        elif "exit" in ev:
            self.log.log(_TF("завершено, код {0}", ev["exit"]), "ok" if ev["exit"] in (0, -2, 130) else "err")
            if rid == self.rec_rid:
                self.rec_rid = None
                self.btn_rec.blockSignals(True)
                self.btn_rec.setChecked(False)
                self.btn_rec.blockSignals(False)
                self.btn_rec.setText(_T("Почати запис"))
                self.btn_rec.setIcon(FIF.VIDEO)
            if rid == self.play_rid:
                self.play_rid = None
                self.btn_play.blockSignals(True)
                self.btn_play.setChecked(False)
                self.btn_play.blockSignals(False)
                self.btn_play.setText(_T("Відтворити"))
                self.btn_play.setIcon(FIF.PLAY)


# ================================ діагностика ================================
class DoctorTab(_Tab):
    def __init__(self, page):
        super().__init__(page)
        lay = QVBoxLayout(self)
        self.summary = QLabel(_T("Підключіться, щоб перевірити середовище ROS 2."))
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        for t, cmd in ((_T("🩺 ros2 doctor --report"), ["ros2", "doctor", "--report"]),
                       (_T("📦 Пакети (ros2 pkg list)"), ["ros2", "pkg", "list"]),
                       (_T("🔁 Демон (ros2 daemon status)"), ["ros2", "daemon", "status"]),
                       (_T("🧹 Перезапустити демон"), ["sh", "-c", "ros2 daemon stop; ros2 daemon start"])):
            b = PushButton(t)
            b.clicked.connect(lambda _=False, c=cmd: self._run(c))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.log = LogView(max_lines=20000)
        lay.addWidget(self.log, 1)

    def _run(self, cmd):
        self.log.clear()
        self.log.log("$ " + " ".join(cmd), "info")
        self.link.request("run", lambda ok, r: ok or self.log.log(str(r), "err"), cmd=cmd, rid=f"doc{int(time.time())}",
                          any=cmd[0] != "ros2")

    def on_proc(self, ev):
        if "line" in ev:
            self.log.log(ev["line"], "rx", stamp=False)
        elif "exit" in ev:
            self.log.log(_TF("завершено, код {0}", ev["exit"]), "ok" if ev["exit"] == 0 else "err")

    def update_summary(self, info, g):
        if not info:
            self.summary.setText(_T("Не підключено."))
            return
        n_nodes = len(g.get("nodes", [])) if g else 0
        rows = [("ROS_DISTRO", info.get("distro")), ("RMW", info.get("rmw")), ("ROS_DOMAIN_ID", info.get("domain")),
                (_T("Хост"), info.get("host")), ("Python", info.get("python")),
                ("ROS_LOCALHOST_ONLY / DISCOVERY", f"{info.get('localhost_only') or '—'} / {info.get('automatic_discovery') or '—'}"),
                (_T("Вузлів у графі"), n_nodes)]
        html_rows = "".join(f"<tr><td><b>{k}</b></td><td>&nbsp;{v}</td></tr>" for k, v in rows)
        tips = []
        if n_nodes == 0:
            tips.append(_T("Вузлів не видно: перевірте, що ROS_DOMAIN_ID однаковий з роботом; що мультикаст дозволено "
                           "(брандмауер, Wi-Fi з ізоляцією клієнтів); що RMW однаковий на обох машинах."))
        if (info.get("localhost_only") == "1" or info.get("automatic_discovery") == "LOCALHOST") and info.get("target") == "local":
            tips.append(_T("Увімкнено «лише localhost» — вузли інших машин не видно."))
        warn = "".join(f"<p style='color:{kind_color('warn')}'>⚠ {t}</p>" for t in tips)
        self.summary.setText(f"<table>{html_rows}</table>{warn}")


# ================================ сторінка ================================
class Ros2Page(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.link = RosLink(self)
        self.graph = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        header = PageHeader("🐢", "ROS 2", _T("Робот і карта, граф, теми й графіки, публікація, сервіси, actions, lifecycle, "
                                              "launch, TF, камера, rosbag, micro-ROS, міст із Serial — локально або на роботі через SSH"))
        self.chip = StatusBadge(_T("не підключено"), "neutral")
        header.right.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(header)
        conn = Card()
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.target = ComboBox()
        self.target.setMinimumWidth(170)
        self._fill_targets()
        bar.addWidget(BodyLabel(_T("Де:")))
        bar.addWidget(self.target)
        self.distro = QComboBox()
        self.distro.addItems(DISTROS)
        self.distro.setCurrentText(settings.get("ros2_distro") or "auto")
        self.distro.setToolTip(_T("Дистрибутив ROS 2 (/opt/ros/<назва>); auto — знайти самостійно"))
        bar.addWidget(self.distro)
        self.ws = LineEdit()
        self.ws.setPlaceholderText(_T("робочий простір, напр. ~/ros2_ws"))
        self.ws.setText(settings.get("ros2_workspace") or "")
        self.ws.setToolTip(_T("Каталог workspace або його install/setup.bash — щоб бачити власні типи повідомлень"))
        bar.addWidget(self.ws, 1)
        bar.addWidget(BodyLabel("DOMAIN"))
        self.domain = QSpinBox()
        self.domain.setRange(-1, 232)
        self.domain.setSpecialValueText(_T("як є"))
        self.domain.setValue(int(settings.get("ros2_domain") if settings.get("ros2_domain") is not None else -1))
        self.domain.setToolTip(_T("ROS_DOMAIN_ID; «як є» — не змінювати (значення з оточення або 0)"))
        bar.addWidget(self.domain)
        self.rmw = QComboBox()
        for r in RMWS:
            self.rmw.addItem(r or _T("RMW за замовч."), r)
        self.rmw.setCurrentIndex(max(0, self.rmw.findData(settings.get("ros2_rmw") or "")))
        bar.addWidget(self.rmw)
        self.local_only = QCheckBox(_T("лише localhost"))
        self.local_only.setChecked(bool(settings.get("ros2_localhost")))
        bar.addWidget(self.local_only)
        self.btn = PrimaryPushButton(FIF.CONNECT, _T("Підключитися"))
        self.btn.setMinimumWidth(150)
        self.btn.clicked.connect(self._toggle)
        bar.addWidget(self.btn)
        conn.body.addLayout(bar)
        self.msg = CaptionLabel("")
        self.msg.setWordWrap(True)
        set_secondary(self.msg)
        self.msg.setVisible(False)
        conn.body.addWidget(self.msg)
        lay.addWidget(conn)

        self.tabs = QTabWidget()
        self.t_graph = GraphTab(self)
        self.t_echo = EchoTab(self)
        self.t_pub = PublishTab(self)
        self.t_srv = ServicesTab(self)
        self.t_par = ParamsTab(self)
        self.t_log = LogTab(self)
        self.t_tf = TfTab(self)
        self.t_img = ImageTab(self)
        self.t_bag = BagTab(self)
        self.t_doc = DoctorTab(self)
        from .tabs_extra import ActionsTab, BagViewTab, BridgeTab, LifecycleTab, MapTab, MicroRosTab, RobotTab
        self.t_robot = RobotTab(self)
        self.t_map = MapTab(self)
        self.t_lc = LifecycleTab(self)
        self.t_act = ActionsTab(self)
        self.t_bagv = BagViewTab(self)
        self.t_uros = MicroRosTab(self)
        self.t_bridge = BridgeTab(self)
        self.all_tabs = [self.t_robot, self.t_graph, self.t_map, self.t_echo, self.t_pub, self.t_srv, self.t_act,
                         self.t_par, self.t_lc, self.t_log, self.t_tf, self.t_img, self.t_bag, self.t_bagv, self.t_uros,
                         self.t_bridge, self.t_doc]
        titles = ((FIF.ROBOT, _T("Робот")), (FIF.IOT, _T("Граф")), (FIF.GLOBE, _T("Карта")),
                  (FIF.VIEW, _T("Теми й графіки")), (FIF.SEND, _T("Публікація")), (FIF.DEVELOPER_TOOLS, _T("Сервіси")),
                  (FIF.FLAG, "Actions"), (FIF.SETTING, _T("Параметри")), (FIF.SYNC, _T("Lifecycle і launch")),
                  (FIF.DOCUMENT, "/rosout"), (FIF.LAYOUT, "TF"), (FIF.CAMERA, _T("Камера")), (FIF.MOVIE, "rosbag"),
                  (FIF.PIE_SINGLE, _T("Перегляд bag")), (FIF.CONNECT, "micro-ROS"), (FIF.SCROLL, _T("Міст Serial")),
                  (FIF.HEART, _T("Діагностика")))
        for w, (ic, t) in zip(self.all_tabs, titles):
            self.tabs.addTab(w, theme_icon(ic), t)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setEnabled(False)
        # поки агент не запущено — порожній стан замість сірих вимкнених вкладок
        self.offline = EmptyState(FIF.ROBOT, _T("Не підключено до ROS 2"),
                                  _T("Оберіть, де працює ROS 2 — цей комп'ютер або робот із розділу SSH — і натисніть "
                                     "«Підключитися». На роботі нічого не встановлюється: агент запускається через "
                                     "source /opt/ros/…/setup.bash."), _T("Підключитися"))
        self.offline.action_clicked.connect(self._toggle)
        self.body = QStackedWidget()
        self.body.addWidget(self.offline)
        self.body.addWidget(self.tabs)
        lay.addWidget(self.body, 1)

        self.link.connected.connect(self._on_connected)
        self.link.disconnected.connect(self._on_disconnected)
        self.link.event.connect(self._on_event)
        self.link.stderr_line.connect(self._on_stderr)
        self._graph_timer = QTimer(self, interval=2500, timeout=self.refresh_graph)
        self._graph_busy = False
        self._full_every = 0

    def heightForWidth(self, width):
        # оболонка кладе сторінку в QScrollArea, а та бере висоту з heightForWidth («бажана» висота з
        # перенесенням рядків) — сторінка ставала вищою за вікно; беремо мінімальну висоту
        return self.minimumSizeHint().height()

    def _fill_targets(self):
        cur = self.target.currentData() if self.target.count() else settings.get("ros2_target") or "local"
        self.target.clear()
        self.target.addItem(_T("Цей комп'ютер"), FIF.HOME, userData="local")
        try:
            from ssh import profiles_io
            for name in sorted(profiles_io.load_profiles()):
                self.target.addItem(name, FIF.COMMAND_PROMPT, userData=name)
        except Exception:
            pass
        i = self.target.findData(cur)
        self.target.setCurrentIndex(max(0, i))

    def showEvent(self, e):
        if not self.link.is_connected():
            self._fill_targets()
        super().showEvent(e)

    # ------------------------------ підключення ------------------------------
    def _toggle(self):
        if self.link.is_connected() or self.link._alive:
            self.link.stop()
            return
        target = self.target.currentData() or "local"
        dom = self.domain.value()
        settings.put(ros2_target=target, ros2_distro=self.distro.currentText(), ros2_workspace=self.ws.text().strip(),
                     ros2_domain=dom if dom >= 0 else None, ros2_rmw=self.rmw.currentData(),
                     ros2_localhost=self.local_only.isChecked())
        self.chip.set(_T("підключення…"), "warn")
        self._set_conn_button(_T("Скасувати"), FIF.CLOSE)
        self.msg.setVisible(True)
        self.msg.setText(_T("Запуск агента: source /opt/ros/…/setup.bash → python3 (на роботі нічого не встановлюється)…"))
        self.link.start(target, distro=self.distro.currentText(), workspace=self.ws.text().strip(),
                        domain=dom if dom >= 0 else None, rmw=self.rmw.currentData(),
                        localhost_only=self.local_only.isChecked())

    def _set_conn_button(self, text, icon):
        """Кнопка підключення в панелі й у порожньому стані показують одну й ту саму дію."""
        for b in (self.btn, self.offline.button):
            b.setText(text)
            b.setIcon(icon)

    def _on_connected(self, info):
        self.chip.set(f"ROS 2 {info.get('distro')} · {info.get('host')}", "ok")
        self._set_conn_button(_T("Відключитися"), FIF.POWER_BUTTON)
        self.msg.setText(_TF("RMW {0} · ROS_DOMAIN_ID={1} · Python {2}", info.get("rmw"), info.get("domain"), info.get("python")))
        self.tabs.setEnabled(True)
        self.body.setCurrentWidget(self.tabs)
        for t in self.all_tabs:
            t.on_connected(True)
        self.refresh_graph(full=True)
        QTimer.singleShot(1200, lambda: self.refresh_graph(full=True))       # вузли з'являються після discovery
        self._graph_timer.start()
        self.t_doc.update_summary(info, self.graph)

    def _on_disconnected(self, why):
        self._graph_timer.stop()
        self._graph_busy = False
        self.chip.set(_T("не підключено"), "err" if why else "neutral")
        self._set_conn_button(_T("Підключитися"), FIF.CONNECT)
        self.msg.setVisible(bool(why))
        if why:
            self.msg.setText("✗ " + why + self._hint(why))
        self.tabs.setEnabled(False)
        self.body.setCurrentWidget(self.offline)
        for t in self.all_tabs:
            t.on_connected(False)
        self.t_doc.update_summary({}, {})

    @staticmethod
    def _hint(why):
        w = why.lower()
        if "rclpy" in w or "ros 2 python" in w or "not found" in w or "не знайдено" in w:
            return "\n" + _T("💡 Перевірте, що ROS 2 встановлено (/opt/ros/<distro>), або вкажіть дистрибутив і "
                             "робочий простір. Потрібен системний python3 тієї ж версії, з якою зібрано ROS.")
        if "authentication" in w:
            return "\n" + _T("💡 Помилка входу по SSH — перевірте профіль у розділі SSH.")
        return ""

    def _on_stderr(self, line):
        if "workspace not found" in line:
            self.msg.setText("⚠ " + line)

    def status(self, text, kind="dim"):
        col = kind_color(kind) or "gray"
        self.msg.setText(f"<span style='color:{col}'>{text}</span>")

    def refresh_graph(self, full=None):
        if not self.link.is_connected() or self._graph_busy:
            return
        if full is None:
            self._full_every = (self._full_every + 1) % 4
            full = self._full_every == 0 and self.tabs.currentWidget() is self.t_graph
        self._graph_busy = True

        def done(ok, g):
            self._graph_busy = False
            if not ok:
                return
            if "edges" not in g and "edges" in self.graph:
                g["edges"] = self.graph["edges"]
            self.graph = g
            for t in self.all_tabs:
                t.on_graph(g)
            self.t_doc.update_summary(self.link.info, g)
        self.link.request("graph", done, full=bool(full))

    def _on_event(self, ev):
        k = ev.get("ev")
        if k == "msg":
            sid = ev.get("sid", "")
            if sid == "rosout":
                self.t_log.on_msg(ev)
            elif sid.startswith("robot:"):
                self.t_robot.on_msg(ev)
            elif sid.startswith("bridge:"):
                self.t_bridge.on_msg(ev)
            else:
                self.t_echo.on_msg(ev)
        elif k == "stats":
            for sid, st in (ev.get("subs") or {}).items():
                if sid.startswith("robot:"):
                    self.t_robot.on_stats(sid, st)
                elif not sid.startswith("bridge:"):
                    self.t_echo.on_stats(sid, st)
        elif k == "map":
            self.t_map.on_map(ev)
        elif k == "mapstate":
            self.t_map.on_state(ev)
        elif k == "action":
            self.t_act.on_action(ev)
        elif k == "tf":
            self.t_tf.on_tf(ev.get("frames") or [])
        elif k == "image":
            self.t_img.on_image(ev)
        elif k == "proc":
            rid = ev.get("rid", "")
            tab = (self.t_doc if rid.startswith("doc") else self.t_lc if rid.startswith("launch")
                   else self.t_uros if rid.startswith("uros") else self.t_bag)
            tab.on_proc(ev)
        elif k == "warn":
            self.status("⚠ " + str(ev.get("text", ""))[:300], "warn")

    # ------------------------------ переходи між вкладками ------------------------------
    def echo_topic(self, topic):
        self.tabs.setCurrentWidget(self.t_echo)
        self.t_echo.add(topic)

    def publish_to(self, topic, typ):
        self.tabs.setCurrentWidget(self.t_pub)
        self.t_pub.set_target(topic, typ)

    def show_image(self, topic):
        self.tabs.setCurrentWidget(self.t_img)
        self.t_img.show_topic(topic)

    def record_topics(self, topics):
        self.tabs.setCurrentWidget(self.t_bag)
        self.t_bag.preselect(topics)

    def is_connected(self):
        return self.link.is_connected()

    def shutdown(self):
        self.link.stop()

