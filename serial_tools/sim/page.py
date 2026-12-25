"""Сторінка «Симулятор пристроїв»: сценарії (GPS, CRSF, MAVLink, MSP, Modbus, CAN, власний протокол…),
запуск у Serial-моніторі або як TCP/UDP/віртуальний COM-порт для інших програм."""
from core.i18n import _T, _TF
import copy
import json
import os
import uuid

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QFileDialog, QFormLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu,
                             QFrame, QMessageBox, QPlainTextEdit, QScrollArea, QSplitter, QVBoxLayout, QWidget)
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, ToolButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, PageHeader, StatusBadge, human_size, mono_font, set_kind_color, set_secondary

from core.app_settings import settings
from .engine import OUT_MODES, SimServer, new_scenario
from .generators import BY_KEY, GENERATORS

DEFAULTS = [("kv", _T("Метеостанція (key=value)")), ("nmea", "GPS NEO-6M"), ("crsf", _T("ELRS-приймач")),
            ("mavlink", _T("Коптер ArduPilot")), ("log", _T("ESP32 з падінням"))]


def _scenarios():
    return settings.get("serial_sim_scenarios") or []


def _save(lst):
    settings.put(serial_sim_scenarios=lst)


class SimulatorPage(QWidget):
    run_in_monitor = pyqtSignal(str)     # id сценарію

    def __init__(self, parent=None):
        super().__init__(parent)
        self.servers = {}
        self.cur = None
        self._filling = False
        if not _scenarios():
            _save([new_scenario(k, n) for k, n in DEFAULTS])
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        hdr = PageHeader("🧪", _T("Симулятор пристроїв"),
                         _T("Віртуальні GPS, приймачі RC, польотники, Modbus-датчики, CAN-адаптери і ваш власний протокол — "
                         "без заліза. Дані йдуть у Serial-монітор або назовні: TCP, UDP, віртуальний COM-порт."))
        self.chip = StatusBadge("", "neutral")
        self.chip.setVisible(False)          # порожній бейдж не показуємо — лише коли щось запущено
        hdr.right.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)
        sp = QSplitter(Qt.Orientation.Horizontal)
        # ---- список ----
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        b = PrimaryPushButton(FIF.ADD, _T("Новий сценарій"))
        m = QMenu(self)
        for g in GENERATORS:
            m.addAction(g.name, lambda k=g.key: self._new(k))
        b.setMenu(m)
        ll.addWidget(b)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        self.list.itemDoubleClicked.connect(lambda _: self._to_monitor())
        ll.addWidget(self.list, 1)
        r = QHBoxLayout()
        for t, fn, tip in ((FIF.COPY, self._dup, _T("Дублювати")), (FIF.DELETE, self._delete, _T("Видалити")),
                           (FIF.DOWNLOAD, self._import, _T("Імпорт сценаріїв (JSON)")),
                           (FIF.SHARE, self._export, _T("Експорт сценарію (JSON)"))):
            bb = TransparentToolButton(t)
            bb.setToolTip(tip)
            bb.clicked.connect(fn)
            r.addWidget(bb)
        r.addStretch(1)
        ll.addLayout(r)
        sp.addWidget(left)
        # ---- редактор ----
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        card = Card(_T("Сценарій"))
        f = QFormLayout()
        self.name = LineEdit()
        self.name.editingFinished.connect(self._store)
        f.addRow(_T("Назва:"), self.name)
        self.gen_lbl = CaptionLabel("")
        self.gen_lbl.setWordWrap(True)
        set_secondary(self.gen_lbl)
        f.addRow(_T("Пристрій:"), self.gen_lbl)
        self.rate = LineEdit()
        self.rate.setToolTip(_T("Скільки разів на секунду пристрій надсилає дані (такт генератора)"))
        self.rate.editingFinished.connect(self._store)
        f.addRow(_T("Частота, Гц:"), self.rate)
        card.body.addLayout(f)
        rl.addWidget(card)
        pcard = Card(_T("Параметри пристрою"),
                     _T("Числові поля приймають вирази від часу t (с): 22 + 3*sin(t/10), rand(10, 20), noise(0.5), "
                     "ramp(0, 100, 30), square(0, 1, 10), step(0, 0, 30, 1)."))
        self.params_box = QWidget()
        self.params_form = QFormLayout(self.params_box)
        self.params_form.setContentsMargins(0, 0, 0, 0)
        pcard.body.addWidget(self.params_box)
        rl.addWidget(pcard)
        ncard = Card(_T("Перешкоди і вихід"))
        f = QFormLayout()
        r = QHBoxLayout()
        self.corrupt = LineEdit()
        self.corrupt.setPlaceholderText("0")
        self.corrupt.setToolTip(_T("Ймовірність зіпсувати кожен байт (бітова помилка), %"))
        self.corrupt.editingFinished.connect(self._store)
        r.addWidget(QLabel(_T("Биті байти, %:")))
        r.addWidget(self.corrupt)
        self.drop = LineEdit()
        self.drop.setPlaceholderText("0")
        self.drop.setToolTip(_T("Ймовірність втратити цілий такт (пакет), %"))
        self.drop.editingFinished.connect(self._store)
        r.addWidget(QLabel(_T("Втрачені пакети, %:")))
        r.addWidget(self.drop)
        f.addRow(_T("Перешкоди:"), r)
        self.out = ComboBox()
        for k, v in OUT_MODES.items():
            self.out.addItem(v, userData=k)
        self.out.currentIndexChanged.connect(self._out_changed)
        f.addRow(_T("Куди слати:"), self.out)
        r = QHBoxLayout()
        self.host = LineEdit()
        self.host.setPlaceholderText("127.0.0.1")
        self.host.editingFinished.connect(self._store)
        self.port = SpinBox()
        self.port.setRange(1, 65535)
        self.port.valueChanged.connect(self._store)
        self.local = SpinBox()
        self.local.setRange(0, 65535)
        self.local.valueChanged.connect(self._store)
        self.lbl_host, self.lbl_port, self.lbl_local = QLabel(_T("Адреса:")), QLabel(_T("Порт:")), QLabel(_T("Слухати:"))
        for w in (self.lbl_host, self.host, self.lbl_port, self.port, self.lbl_local, self.local):
            r.addWidget(w)
        f.addRow("", r)
        ncard.body.addLayout(f)
        rl.addWidget(ncard)
        r = QHBoxLayout()
        self.btn_mon = PrimaryPushButton(FIF.CONNECT, _T("Запустити в Serial-моніторі"))
        self.btn_mon.clicked.connect(self._to_monitor)
        r.addWidget(self.btn_mon)
        self.btn_srv = PushButton(FIF.PLAY, _T("Запустити як сервер / порт"))
        self.btn_srv.clicked.connect(self._toggle_server)
        r.addWidget(self.btn_srv)
        r.addStretch(1)
        self.stat = QLabel("")
        r.addWidget(self.stat)
        rl.addLayout(r)
        self.status = CaptionLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.status)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(mono_font(9))
        self.preview.setMaximumBlockCount(200)
        self.preview.setPlaceholderText(_T("Тут видно, що пристрій надсилає (коли запущено як сервер / порт)"))
        rl.addWidget(self.preview, 1)
        # редактор у прокрутці: довгі форми параметрів не роблять сторінку вищою за вікно 768 px
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setWidget(right)
        sp.addWidget(right_scroll)
        sp.setSizes([280, 900])
        root.addWidget(sp, 1)
        self._preview_buf = []
        self._ptimer = QTimer(self)
        self._ptimer.setInterval(300)
        self._ptimer.timeout.connect(self._flush_preview)
        self._ptimer.start()
        self._reload()

    # ------------------------------ список ------------------------------
    def heightForWidth(self, width):
        # оболонка кладе сторінку в QScrollArea, а та бере висоту з heightForWidth («бажана» висота з
        # перенесенням рядків) — сторінка ставала вищою за вікно; беремо мінімальну висоту
        return self.minimumSizeHint().height()

    def _reload(self, select=None):
        sel = select or (self.cur or {}).get("id")
        self.list.blockSignals(True)
        self.list.clear()
        for sc in _scenarios():
            g = BY_KEY.get(sc["gen"])
            run = "🟢 " if sc["id"] in self.servers else ""
            it = QListWidgetItem(f"{run}{sc['name']}\n    {g.name if g else sc['gen']}")
            it.setData(Qt.ItemDataRole.UserRole, sc["id"])
            self.list.addItem(it)
        self.list.blockSignals(False)
        ids = [s["id"] for s in _scenarios()]
        self.list.setCurrentRow(ids.index(sel) if sel in ids else 0 if ids else -1)
        self.chip.set(_TF('запущено: {0}', len(self.servers)) if self.servers else "", "ok" if self.servers else "neutral")
        self.chip.setVisible(bool(self.servers))

    def _new(self, key):
        sc = new_scenario(key)
        lst = _scenarios() + [sc]
        _save(lst)
        self._reload(sc["id"])

    def _dup(self):
        if not self.cur:
            return
        sc = copy.deepcopy(self.cur)
        sc["id"] = uuid.uuid4().hex[:10]
        sc["name"] += _T(" (копія)")
        _save(_scenarios() + [sc])
        self._reload(sc["id"])

    def _delete(self):
        if not self.cur:
            return
        if QMessageBox.question(self, _T("Видалити"), _TF('Видалити сценарій «{0}»?', self.cur['name'])) != QMessageBox.StandardButton.Yes:
            return
        self._stop_server(self.cur["id"])
        _save([s for s in _scenarios() if s["id"] != self.cur["id"]])
        self.cur = None
        self._reload()

    def _import(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("Імпорт сценаріїв"), "", "JSON (*.json)")
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            items = data if isinstance(data, list) else [data]
            lst = _scenarios()
            for sc in items:
                if sc.get("gen") in BY_KEY:
                    sc["id"] = uuid.uuid4().hex[:10]
                    lst.append(sc)
            _save(lst)
            self._reload()
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, _T("Імпорт"), str(e))

    def _export(self):
        if not self.cur:
            return
        p, _ = QFileDialog.getSaveFileName(self, _T("Експорт сценарію"), f"{self.cur['name']}.json", "JSON (*.json)")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(self.cur, f, ensure_ascii=False, indent=2)

    # ------------------------------ редактор ------------------------------
    def _select(self, row):
        lst = _scenarios()
        if row < 0 or row >= len(lst):
            self.cur = None
            return
        self.cur = lst[row]
        sc = self.cur
        g = BY_KEY[sc["gen"]]
        self._filling = True
        self.name.setText(sc["name"])
        self.gen_lbl.setText(f"<b>{g.name}</b><br>{g.descr}" + (_TF('<br>Типова швидкість реального порту: {0} бод', g.baud)
                                                                 if g.baud else ""))
        self.rate.setText(f"{sc.get('rate', g.rate):g}")
        self.corrupt.setText(f"{sc.get('corrupt_pct', 0):g}")
        self.drop.setText(f"{sc.get('drop_pct', 0):g}")
        self.out.setCurrentIndex(max(0, self.out.findData(sc.get("out", "monitor"))))
        self.host.setText(sc.get("host", "127.0.0.1"))
        self.port.setValue(int(sc.get("port") or 7000))
        self.local.setValue(int(sc.get("local") or 0))
        self._build_params(g, sc)
        self._filling = False
        self._out_changed()
        self._update_buttons()

    def _build_params(self, g, sc):
        while self.params_form.rowCount():
            self.params_form.removeRow(0)
        self.pw = {}
        vals = sc.setdefault("params", {})
        for pr in g.PARAMS:
            k, t = pr["key"], pr["type"]
            v = vals.get(k, pr["default"])
            if t == "text":
                w = QPlainTextEdit()
                w.setFont(mono_font(9.5))
                w.setPlainText(str(v))
                w.setMinimumHeight(90)
                w.setMaximumHeight(160)
                w.textChanged.connect(self._store)
            elif t == "choice":
                w = ComboBox()
                for val, lbl in pr["choices"]:
                    w.addItem(lbl, userData=val)
                w.setCurrentIndex(max(0, w.findData(v)))
                w.currentIndexChanged.connect(self._store)
            elif t == "custom_proto":
                w = ComboBox()
                protos = settings.get("serial_custom_protocols") or []
                for spc in protos:
                    w.addItem(spc["name"], userData=spc["id"])
                if not protos:
                    w.addItem(_T("(немає — створіть у Serial-моніторі → Протоколи → 🛠 Власні…)"), userData="")
                w.setCurrentIndex(max(0, w.findData(v)))
                w.currentIndexChanged.connect(self._store)
            elif t == "bool":
                w = CheckBox("")
                w.setChecked(v in (True, "true", 1, "1"))
                w.toggled.connect(self._store)
            elif t == "file":
                box = QWidget()
                hl = QHBoxLayout(box)
                hl.setContentsMargins(0, 0, 0, 0)
                w = LineEdit()
                w.setText(str(v))
                w.editingFinished.connect(self._store)
                hl.addWidget(w, 1)
                bb = ToolButton(FIF.FOLDER)
                bb.setToolTip(_T("Обрати файл…"))
                bb.clicked.connect(lambda _=False, ed=w: self._pick_file(ed))
                hl.addWidget(bb)
                self.params_form.addRow(pr["name"] + ":", box)
                self.pw[k] = (w, t)
                continue
            else:
                w = LineEdit()
                w.setText(str(v))
                w.editingFinished.connect(self._store)
            self.params_form.addRow(pr["name"] + ":", w)
            self.pw[k] = (w, t)

    def _pick_file(self, ed):
        p, _ = QFileDialog.getOpenFileName(self, _T("Файл"), os.path.dirname(ed.text()))
        if p:
            ed.setText(p)
            self._store()

    def _store(self, *_):
        if self._filling or not self.cur:
            return
        sc = self.cur
        sc["name"] = self.name.text().strip() or sc["name"]

        def fnum(s, d=0.0):
            try:
                return float(str(s).replace(",", "."))
            except ValueError:
                return d
        sc["rate"] = max(0.1, fnum(self.rate.text(), BY_KEY[sc["gen"]].rate))
        sc["corrupt_pct"] = fnum(self.corrupt.text())
        sc["drop_pct"] = fnum(self.drop.text())
        sc["out"] = self.out.currentData()
        sc["host"] = self.host.text().strip() or "127.0.0.1"
        sc["port"] = self.port.value()
        sc["local"] = self.local.value()
        for k, (w, t) in self.pw.items():
            if t == "text":
                sc["params"][k] = w.toPlainText()
            elif t in ("choice", "custom_proto"):
                sc["params"][k] = w.currentData()
            elif t == "bool":
                sc["params"][k] = w.isChecked()
            elif t == "int":
                sc["params"][k] = int(fnum(w.text()))
            elif t == "float":
                sc["params"][k] = fnum(w.text())
            else:
                sc["params"][k] = w.text()
        lst = _scenarios()
        for i, s in enumerate(lst):
            if s["id"] == sc["id"]:
                lst[i] = sc
        _save(lst)
        it = self.list.currentItem()
        if it:
            g = BY_KEY[sc["gen"]]
            it.setText(f"{'🟢 ' if sc['id'] in self.servers else ''}{sc['name']}\n    {g.name}")

    def _out_changed(self, *_):
        m = self.out.currentData()
        self.host.setVisible(m == "udp")
        self.lbl_host.setVisible(m == "udp")
        self.port.setVisible(m in ("udp", "tcpserver"))
        self.lbl_port.setVisible(m in ("udp", "tcpserver"))
        self.local.setVisible(m == "udp")
        self.lbl_local.setVisible(m == "udp")
        self.lbl_port.setText(_T("Порт призначення:") if m == "udp" else _T("Слухати порт:"))
        self._store()
        self._update_buttons()

    def _update_buttons(self):
        if not self.cur:
            return
        running = self.cur["id"] in self.servers
        self.btn_srv.setEnabled(self.cur.get("out") != "monitor" or running)
        self.btn_srv.setText(_T("Зупинити") if running else _T("Запустити як сервер / порт"))
        self.btn_srv.setIcon(FIF.CLOSE if running else FIF.PLAY)
        for w in (self.out, self.port, self.host, self.local):
            w.setEnabled(not running)

    # ------------------------------ запуск ------------------------------
    def _to_monitor(self):
        if self.cur:
            self._store()
            self.run_in_monitor.emit(self.cur["id"])

    def _toggle_server(self):
        if not self.cur:
            return
        sid = self.cur["id"]
        if sid in self.servers:
            self._stop_server(sid)
        else:
            self._store()
            srv = SimServer(self.cur)
            srv.status.connect(lambda t, k, s=sid: self._on_status(s, t, k))
            srv.stats.connect(lambda tx, rx, n, s=sid: self._on_stats(s, tx, rx, n))
            srv.sample.connect(lambda d, s=sid: self._on_sample(s, d))
            srv.finished.connect(lambda s=sid: self._on_finished(s))
            self.servers[sid] = srv
            self.preview.clear()
            srv.start()
        self._reload(sid)
        self._update_buttons()

    def _stop_server(self, sid):
        srv = self.servers.get(sid)
        if srv:
            srv.stop()
            srv.wait(2000)

    def _on_finished(self, sid):
        self.servers.pop(sid, None)
        self._reload()
        self._update_buttons()

    def _on_status(self, sid, text, kind):
        if self.cur and self.cur["id"] == sid:
            self.status.setText(text)
            set_kind_color(self.status, kind)

    def _on_stats(self, sid, tx, rx, n):
        if self.cur and self.cur["id"] == sid:
            self.stat.setText(f"↑ {human_size(tx)}  ↓ {human_size(rx)}" + (_TF('  клієнтів: {0}', n) if self.cur.get("out") == "tcpserver" else ""))

    def _on_sample(self, sid, data):
        if self.cur and self.cur["id"] == sid and len(self._preview_buf) < 200:
            self._preview_buf.append(data)

    def _flush_preview(self):
        if not self._preview_buf:
            return
        data = b"".join(self._preview_buf)[-4000:]
        self._preview_buf.clear()
        txt = all(32 <= b < 127 or b in (9, 10, 13) for b in data[:400])
        self.preview.appendPlainText(data.decode("ascii", "replace").rstrip() if txt else data[:256].hex(" ").upper())

    def shutdown(self):
        for sid in list(self.servers):
            self._stop_server(sid)
