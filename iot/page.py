"""Сторінка «IoT і мережа»: MQTT (клієнт + вбудований брокер + графіки), BLE (сканер, GATT), mDNS-пошук пристроїв."""
from core.i18n import _T, _TF
import json
import shutil
import subprocess
import time
import webbrowser
from collections import deque

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QListWidget, QMessageBox,
                             QPlainTextEdit, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QTreeWidget,
                             QTreeWidgetItem, QSizePolicy, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PasswordLineEdit, PrimaryPushButton, PushButton, SpinBox, ToolButton)

from core.app_settings import settings
from core.charts import LineChart
from core.ui import Card, LogView, PageHeader, StatusBadge, copy_text, kind_color, mono_font, set_secondary
from .mqtt_broker import MqttBroker, local_ips
from .workers import BleWorker, MdnsBrowser, MqttClientWorker, decode_payload, json_numbers

MAX_ROWS = 5000
MAX_POINTS = 3000


def _tbl(cols, stretch):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    h = t.horizontalHeader()
    for i in range(len(cols)):
        h.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i == stretch
                               else QHeaderView.ResizeMode.ResizeToContents)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(26)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return t


def _it(text, color=None, data=None):
    it = QTableWidgetItem(str(text))
    if color:
        it.setForeground(QColor(color))
    if data is not None:
        it.setData(Qt.ItemDataRole.UserRole, data)
    return it


class IotPage(QWidget):
    open_ssh_host = pyqtSignal(str, str)      # адреса, назва — створити профіль і підключитись

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        lay.addWidget(PageHeader("📡", _T("IoT і мережа"),
                                 _T("MQTT-клієнт і брокер, BLE і GATT, mDNS; пошук пристроїв у мережі з виробником "
                                    "за MAC, сканер портів, ping із графіком, трасування, Wake-on-LAN")))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_mqtt(), "MQTT")
        self.tabs.addTab(self._build_ble(), "BLE")
        self.tabs.addTab(self._build_mdns(), _T("Мережа (mDNS)"))
        from .net_page import NetTools
        self.net = NetTools(self)
        self.tabs.addTab(self.net.build_scan(), _T("Пристрої в мережі"))
        self.tabs.addTab(self.net.build_ports(), _T("Порти"))
        self.tabs.addTab(self.net.build_ping(), _T("Ping і трасування"))
        self.tabs.addTab(self.net.build_wol(), "Wake-on-LAN")
        # вкладки — у QSplitter: він не передає сторінці «висоту для ширини» переносних підписів, тож бажана висота
        # вкладок не роздуває сторінку (інакше на 1366×768 з'являється прокрутка); лишається лише мінімум
        body = QSplitter(Qt.Orientation.Vertical)
        body.setChildrenCollapsible(False)
        body.addWidget(self.tabs)
        body.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        body.setMinimumHeight(420)
        lay.addWidget(body, 1)

    # ============================== MQTT ==============================
    def _build_mqtt(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(10)
        self.mq = MqttClientWorker()
        self.mq.state.connect(self._mq_state)
        self.mq.message.connect(self._mq_message)
        self.broker = None
        self.series = {}
        self.mq_paused = False
        self._mq_count = 0

        top = QHBoxLayout()
        c = Card(_T("Підключення до брокера"))
        r = QHBoxLayout()
        self.mq_host = EditableComboBox()
        self.mq_host.addItems(settings.get("mqtt_hosts") or ["localhost", "test.mosquitto.org"])
        self.mq_host.setText((settings.get("mqtt_hosts") or ["localhost"])[0])
        self.mq_host.setMinimumWidth(200)
        r.addWidget(self.mq_host, 2)
        self.mq_port = SpinBox()
        self.mq_port.setRange(1, 65535)
        self.mq_port.setValue(int(settings.get("mqtt_port") or 1883))
        r.addWidget(self.mq_port)
        self.mq_tls = CheckBox("TLS")
        self.mq_tls.toggled.connect(lambda v: self.mq_port.setValue(8883 if v else 1883))
        r.addWidget(self.mq_tls)
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.mq_user = LineEdit()
        self.mq_user.setPlaceholderText(_T("Логін (необов'язково)"))
        r.addWidget(self.mq_user)
        self.mq_pass = PasswordLineEdit()
        self.mq_pass.setPlaceholderText(_T("Пароль"))
        r.addWidget(self.mq_pass)
        self.mq_cid = LineEdit()
        self.mq_cid.setPlaceholderText(_T("Client ID (авто)"))
        r.addWidget(self.mq_cid)
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.mq_btn = PrimaryPushButton(_T("Підключитися"))
        self.mq_btn.clicked.connect(self._mq_toggle)
        r.addWidget(self.mq_btn)
        self.mq_chip = StatusBadge(_T("Не підключено"), "dim")
        r.addWidget(self.mq_chip)
        r.addStretch(1)
        c.body.addLayout(r)
        top.addWidget(c, 3)

        c = Card(_T("Локальний брокер"), _T("Для ESP/STM32 у вашій мережі — без встановлення mosquitto"))
        r = QHBoxLayout()
        self.br_port = SpinBox()
        self.br_port.setRange(1, 65535)
        self.br_port.setValue(int(settings.get("broker_port") or 1883))
        r.addWidget(BodyLabel(_T("Порт:")))
        r.addWidget(self.br_port)
        self.br_btn = PushButton(FIF.PLAY, _T("Запустити"))
        self.br_btn.clicked.connect(self._br_toggle)
        r.addWidget(self.br_btn)
        self.br_chip = StatusBadge(_T("Вимкнено"), "dim")
        r.addWidget(self.br_chip)
        r.addStretch(1)
        c.body.addLayout(r)
        self.br_info = set_secondary(CaptionLabel(""))
        self.br_info.setWordWrap(True)
        self.br_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.body.addWidget(self.br_info)
        top.addWidget(c, 2)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = Card(_T("Підписки"))
        r = QHBoxLayout()
        self.sub_edit = LineEdit()
        self.sub_edit.setPlaceholderText(_T("топік, напр. home/+/temp або #"))
        self.sub_edit.returnPressed.connect(self._sub_add)
        r.addWidget(self.sub_edit, 1)
        self.sub_qos = ComboBox()
        self.sub_qos.addItems(["QoS 0", "QoS 1", "QoS 2"])
        r.addWidget(self.sub_qos)
        b = ToolButton(FIF.ADD)
        b.setToolTip(_T("Підписатися"))
        b.clicked.connect(self._sub_add)
        r.addWidget(b)
        left.body.addLayout(r)
        self.sub_list = QListWidget()
        self.sub_list.setMaximumHeight(110)
        for flt in settings.get("mqtt_subs") or ["#"]:
            self.sub_list.addItem(flt)
        left.body.addWidget(self.sub_list)
        r = QHBoxLayout()
        b = PushButton(FIF.REMOVE, _T("Прибрати"))
        b.clicked.connect(self._sub_remove)
        r.addWidget(b)
        r.addStretch(1)
        self.msg_filter = LineEdit()
        self.msg_filter.setPlaceholderText(_T("Фільтр повідомлень"))
        self.msg_filter.textChanged.connect(self._apply_filter)
        r.addWidget(self.msg_filter, 2)
        self.mq_pause = PushButton(FIF.PAUSE, _T("Пауза"))
        self.mq_pause.setCheckable(True)
        self.mq_pause.toggled.connect(lambda v: setattr(self, "mq_paused", v))
        r.addWidget(self.mq_pause)
        b = ToolButton(FIF.BROOM)
        b.setToolTip(_T("Очистити"))
        b.clicked.connect(self._mq_clear)
        r.addWidget(b)
        left.body.addLayout(r)
        self.msg_tbl = _tbl([_T("Час"), _T("Топік"), _T("Повідомлення"), "QoS"], 2)
        self.msg_tbl.setFont(mono_font(10))
        self.msg_tbl.itemSelectionChanged.connect(self._msg_selected)
        left.body.addWidget(self.msg_tbl, 1)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(10)
        c = Card(_T("Повідомлення"))
        self.msg_view = QPlainTextEdit()
        self.msg_view.setReadOnly(True)
        self.msg_view.setFont(mono_font(10))
        self.msg_view.setMaximumHeight(140)
        self.msg_view.setPlaceholderText(_T("Виберіть повідомлення в таблиці, щоб побачити його повністю."))
        c.body.addWidget(self.msg_view)
        rl.addWidget(c)
        c = Card(_T("Графік"))
        r = QHBoxLayout()
        self.series_combo = ComboBox()
        self.series_combo.setMinimumWidth(260)
        self.series_combo.currentIndexChanged.connect(lambda *_: self._redraw())
        r.addWidget(self.series_combo, 1)
        self.series_window = ComboBox()
        for t, s in ((_T("1 хв"), 60), (_T("5 хв"), 300), (_T("15 хв"), 900), (_T("1 год"), 3600)):
            self.series_window.addItem(t, userData=s)
        self.series_window.setCurrentIndex(1)
        self.series_window.currentIndexChanged.connect(lambda *_: self._redraw())
        r.addWidget(self.series_window)
        c.body.addLayout(r)
        self.chart = LineChart(_T("Значення"), "", "#38bdf8")
        self.chart.setMinimumHeight(200)
        c.body.addWidget(self.chart, 1)
        rl.addWidget(c, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)

        c = Card(_T("Публікація"))
        r = QHBoxLayout()
        self.pub_topic = EditableComboBox()
        self.pub_topic.setPlaceholderText(_T("топік"))
        self.pub_topic.addItems(settings.get("mqtt_pub_topics") or [])
        self.pub_topic.setMinimumWidth(220)
        r.addWidget(self.pub_topic, 2)
        self.pub_payload = LineEdit()
        self.pub_payload.setPlaceholderText(_T('повідомлення, напр. {"led": 1}  або  ON'))
        self.pub_payload.returnPressed.connect(self._publish)
        r.addWidget(self.pub_payload, 3)
        self.pub_fmt = ComboBox()
        self.pub_fmt.addItems([_T("Текст"), "HEX"])
        r.addWidget(self.pub_fmt)
        self.pub_qos = ComboBox()
        self.pub_qos.addItems(["QoS 0", "QoS 1", "QoS 2"])
        r.addWidget(self.pub_qos)
        self.pub_retain = CheckBox("Retain")
        r.addWidget(self.pub_retain)
        b = PrimaryPushButton(_T("Надіслати"))
        b.clicked.connect(self._publish)
        r.addWidget(b)
        c.body.addLayout(r)
        lay.addWidget(c)

        self._redraw_timer = QTimer(self)
        self._redraw_timer.setInterval(1000)
        self._redraw_timer.timeout.connect(self._redraw)
        self._redraw_timer.start()
        return w

    def _mq_toggle(self):
        if self.mq.client:
            self.mq.disconnect()
            self._mq_state(False, _T("Відключено"))
            return
        host = self.mq_host.text().strip()
        if not host:
            return
        hosts = [host] + [h for h in (settings.get("mqtt_hosts") or []) if h != host]
        settings.put(mqtt_hosts=hosts[:10], mqtt_port=self.mq_port.value())
        for i in range(self.sub_list.count()):
            self.mq.subscribe(self.sub_list.item(i).text(), 0)
        self.mq.connect_to(host, self.mq_port.value(), self.mq_cid.text().strip(), self.mq_user.text().strip(),
                           self.mq_pass.text(), self.mq_tls.isChecked())
        self.mq_btn.setText(_T("Відключитися"))

    def _mq_state(self, ok, text):
        self.mq_chip.set(text, "ok" if ok else "warn" if self.mq.client else "dim")
        self.mq_btn.setText(_T("Відключитися") if self.mq.client else _T("Підключитися"))

    def _sub_add(self):
        flt = self.sub_edit.text().strip()
        if not flt or self.sub_list.findItems(flt, Qt.MatchFlag.MatchExactly):
            return
        self.sub_list.addItem(flt)
        self.mq.subscribe(flt, self.sub_qos.currentIndex())
        self.sub_edit.clear()
        self._save_subs()

    def _sub_remove(self):
        it = self.sub_list.currentItem()
        if it:
            self.mq.unsubscribe(it.text())
            self.sub_list.takeItem(self.sub_list.row(it))
            self._save_subs()

    def _save_subs(self):
        settings.put(mqtt_subs=[self.sub_list.item(i).text() for i in range(self.sub_list.count())])

    def _mq_message(self, ts, topic, payload, qos, retain):
        text, kind, num = decode_payload(payload)
        if num is not None:
            self._add_point(topic, ts, num)
        elif kind == "json":
            try:
                for k, v in json_numbers(json.loads(text)).items():
                    self._add_point(f"{topic} → {k}", ts, v)
            except ValueError:
                pass
        if self.mq_paused:
            return
        r = self.msg_tbl.rowCount()
        if r >= MAX_ROWS:
            self.msg_tbl.removeRow(0)
            r -= 1
        self.msg_tbl.insertRow(r)
        col = kind_color("info") if kind == "json" else kind_color("dim") if kind == "hex" else None
        self.msg_tbl.setItem(r, 0, _it(time.strftime("%H:%M:%S", time.localtime(ts)), kind_color("dim")))
        self.msg_tbl.setItem(r, 1, _it(topic + ("  ⟲" if retain else ""), None, (topic, payload, retain)))
        self.msg_tbl.setItem(r, 2, _it(text[:300], col))
        self.msg_tbl.setItem(r, 3, _it(qos))
        q = self.msg_filter.text().strip().lower()
        if q and q not in topic.lower() and q not in text.lower():
            self.msg_tbl.setRowHidden(r, True)
        elif not self.msg_tbl.selectedItems():
            self.msg_tbl.scrollToBottom()

    def _add_point(self, key, ts, v):
        if key not in self.series:
            self.series[key] = deque(maxlen=MAX_POINTS)
            self.series_combo.addItem(key)
            if self.series_combo.count() == 1:
                self.series_combo.setCurrentIndex(0)
        self.series[key].append((ts, v))

    def _redraw(self):
        key = self.series_combo.currentText()
        pts = list(self.series.get(key, []))
        now = time.time()
        span = self.series_window.currentData() or 300
        pts = [p for p in pts if p[0] >= now - span]
        self.chart.title = key or _T("Значення")
        self.chart.set_data(pts, now - span, now)

    def _apply_filter(self, *_):
        q = self.msg_filter.text().strip().lower()
        for r in range(self.msg_tbl.rowCount()):
            t = self.msg_tbl.item(r, 1).text().lower()
            m = self.msg_tbl.item(r, 2).text().lower()
            self.msg_tbl.setRowHidden(r, bool(q) and q not in t and q not in m)

    def _msg_selected(self):
        rows = self.msg_tbl.selectionModel().selectedRows()
        if not rows:
            return
        topic, payload, retain = self.msg_tbl.item(rows[0].row(), 1).data(Qt.ItemDataRole.UserRole)
        text, kind, _ = decode_payload(payload)
        if kind == "json":
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            except ValueError:
                pass
        self.msg_view.setPlainText(_TF('{0}{1} · {2} Б\n\n{3}', topic, '  (retained)' if retain else '', len(payload), text))
        self.pub_topic.setText(topic)

    def _mq_clear(self):
        self.msg_tbl.setRowCount(0)
        self.series.clear()
        self.series_combo.clear()
        self.msg_view.clear()

    def _publish(self):
        topic = self.pub_topic.text().strip()
        if not topic:
            return
        raw = self.pub_payload.text()
        try:
            data = bytes.fromhex(raw.replace(" ", "")) if self.pub_fmt.currentIndex() == 1 else raw.encode("utf-8")
        except ValueError:
            QMessageBox.warning(self, "MQTT", _T("Некоректний HEX."))
            return
        if not self.mq.publish(topic, data, self.pub_qos.currentIndex(), self.pub_retain.isChecked()):
            QMessageBox.information(self, "MQTT", _T("Спершу підключіться до брокера."))
            return
        hist = [topic] + [t for t in (settings.get("mqtt_pub_topics") or []) if t != topic]
        settings.put(mqtt_pub_topics=hist[:20])
        if self.pub_topic.findText(topic) < 0:
            self.pub_topic.insertItem(0, topic)

    def _br_toggle(self):
        if self.broker:
            self.broker.stop()
            self.broker = None
            self.br_chip.set(_T("Вимкнено"), "dim")
            self.br_btn.setText(_T("Запустити"))
            self.br_btn.setIcon(FIF.PLAY)
            self.br_info.setText("")
            return
        port = self.br_port.value()
        self.broker = MqttBroker(port, on_event=lambda *_: QTimer.singleShot(0, self._br_update))
        try:
            self.broker.start()
        except OSError as e:
            self.broker = None
            msg = _T("порт зайнятий (вже працює mosquitto?)") if e.errno == 98 else \
                _T("для портів < 1024 потрібні права root") if e.errno == 13 else str(e)
            QMessageBox.warning(self, _T("Брокер"), _TF('Не вдалося запустити на порту {0}: {1}', port, msg))
            return
        settings.put(broker_port=port)
        self.br_btn.setText(_T("Зупинити"))
        self.br_btn.setIcon(FIF.CLOSE)
        self._br_update()

    def _br_update(self):
        if not self.broker:
            return
        port = self.broker.port
        clients = self.broker.client_list()
        self.br_chip.set(_TF('Працює · клієнтів {0} · повідомлень {1}', len(clients), self.broker.n_messages), "ok")
        ips = local_ips()
        addr = ", ".join(f"<code>{ip}:{port}</code>" for ip in ips) or f"<code>localhost:{port}</code>"
        cl = "<br>".join(f"• {cid} ({a}) → {', '.join(s) or _T('без підписок')}" for cid, a, s in clients)
        self.br_info.setText(_TF('Адреса для прошивки: {0}<br>{1}', addr, cl))

    # ============================== BLE ==============================
    def _build_ble(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(10)
        self.ble = BleWorker()
        self.ble.found.connect(self._ble_found)
        self.ble.scan_state.connect(self._ble_scan_state)
        self.ble.conn_state.connect(self._ble_conn_state)
        self.ble.services.connect(self._ble_services)
        self.ble.value.connect(self._ble_value)
        self.ble.error.connect(lambda e: (self.ble_log.log(e, "err"), self._ble_scan_state(False, "")))
        self.ble_rows = {}

        r = QHBoxLayout()
        self.ble_scan_btn = PrimaryPushButton(FIF.SEARCH, _T("Сканувати"))
        self.ble_scan_btn.clicked.connect(self._ble_toggle_scan)
        r.addWidget(self.ble_scan_btn)
        b = PushButton(FIF.SEND, _T("Увімкнути Bluetooth"))
        b.setToolTip("bluetoothctl power on")
        b.clicked.connect(self._bt_power_on)
        b.setVisible(bool(shutil.which("bluetoothctl")))
        r.addWidget(b)
        self.ble_chip = StatusBadge(_T("Не сканую"), "dim")
        r.addWidget(self.ble_chip)
        self.ble_filter = LineEdit()
        self.ble_filter.setPlaceholderText(_T("Фільтр: назва, адреса, виробник"))
        self.ble_filter.textChanged.connect(self._ble_apply_filter)
        r.addWidget(self.ble_filter, 1)
        self.ble_named = CheckBox(_T("Лише з назвою"))
        self.ble_named.toggled.connect(self._ble_apply_filter)
        r.addWidget(self.ble_named)
        lay.addLayout(r)

        split = QSplitter(Qt.Orientation.Horizontal)
        c = Card(_T("Пристрої поруч"))
        self.ble_tbl = _tbl([_T("Назва"), _T("Адреса"), "RSSI", _T("Виробник"), _T("Сервіси")], 4)
        self.ble_tbl.setSortingEnabled(False)
        self.ble_tbl.cellDoubleClicked.connect(lambda r, _c: self._ble_connect())
        c.body.addWidget(self.ble_tbl, 1)
        r = QHBoxLayout()
        self.ble_conn_btn = PushButton(FIF.LINK, _T("Підключитися"))
        self.ble_conn_btn.clicked.connect(self._ble_connect)
        r.addWidget(self.ble_conn_btn)
        b = PushButton(FIF.CLOSE, _T("Відключитися"))
        b.clicked.connect(self.ble.disconnect_device)
        r.addWidget(b)
        r.addStretch(1)
        c.body.addLayout(r)
        split.addWidget(c)

        c = Card("GATT")
        self.gatt_chip = StatusBadge(_T("Не підключено"), "dim")
        c.body.addWidget(self.gatt_chip)
        self.gatt = QTreeWidget()
        self.gatt.setHeaderLabels([_T("Сервіс / характеристика"), _T("Властивості")])
        self.gatt.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.gatt.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        c.body.addWidget(self.gatt, 1)
        r = QHBoxLayout()
        for t, fn in ((_T("📖 Читати"), self._g_read), ("🔔 Notify", lambda: self._g_notify(True)),
                      (_T("🔕 Стоп"), lambda: self._g_notify(False))):
            b = PushButton(t)
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.g_data = LineEdit()
        self.g_data.setPlaceholderText(_T("дані для запису"))
        self.g_data.returnPressed.connect(self._g_write)
        r.addWidget(self.g_data, 1)
        self.g_fmt = ComboBox()
        self.g_fmt.addItems([_T("Текст"), "HEX"])
        r.addWidget(self.g_fmt)
        b = PushButton(FIF.EDIT, _T("Записати"))
        b.clicked.connect(self._g_write)
        r.addWidget(b)
        c.body.addLayout(r)
        self.ble_log = LogView(3000)
        self.ble_log.setMaximumHeight(170)
        self.ble_log.setPlaceholderText(_T("Журнал BLE: сканування, підключення, читання характеристик…"))
        c.body.addWidget(self.ble_log)
        split.addWidget(c)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)
        return w

    def _bt_power_on(self):
        """rfkill unblock (якщо адаптер «soft blocked» — типово після режиму «в літаку») + bluetoothctl power on."""
        try:
            if shutil.which("rfkill"):
                rk = subprocess.run(["rfkill", "unblock", "bluetooth"], capture_output=True, text=True, timeout=10)
                if rk.returncode != 0:
                    self.ble_log.log(f"rfkill: {(rk.stderr or rk.stdout).strip()}", "warn")
                time.sleep(0.5)
            out = subprocess.run(["bluetoothctl", "power", "on"], capture_output=True, text=True, timeout=10)
            txt = (out.stdout + out.stderr).strip().splitlines()
            ok = out.returncode == 0 and not any("Failed" in t for t in txt)
            self.ble_log.log(_T("Bluetooth увімкнено") if ok else (txt[-1] if txt else _T("Не вдалося")), "ok" if ok else "err")
        except (OSError, subprocess.TimeoutExpired) as e:
            self.ble_log.log(str(e), "err")

    def _ble_toggle_scan(self):
        if self.ble.scanner:
            self.ble.stop_scan()
        else:
            self.ble_chip.set(_T("Запуск…"), "info")
            self.ble.start_scan()

    def _ble_scan_state(self, on, text):
        self.ble_scan_btn.setText(_T("Зупинити") if on else _T("Сканувати"))
        self.ble_scan_btn.setIcon(FIF.CLOSE if on else FIF.SEARCH)
        self.ble_chip.set(text or (_T("Сканування…") if on else _T("Не сканую")), "ok" if on else "dim")

    def _ble_found(self, d):
        addr = d["address"]
        r = self.ble_rows.get(addr)
        if r is None:
            r = self.ble_tbl.rowCount()
            self.ble_tbl.insertRow(r)
            self.ble_rows[addr] = r
        rssi = d["rssi"] or -127
        bars = "▂▄▆█"[: max(1, min(4, (rssi + 100) // 12))]
        col = kind_color("ok") if rssi > -65 else kind_color("warn") if rssi > -85 else kind_color("err")
        old_name = self.ble_tbl.item(r, 0).text() if self.ble_tbl.item(r, 0) else ""
        self.ble_tbl.setItem(r, 0, _it(d["name"] or old_name or "—", None, addr))
        self.ble_tbl.setItem(r, 1, _it(addr))
        self.ble_tbl.setItem(r, 2, _it(f"{bars} {rssi} dBm", col))
        self.ble_tbl.setItem(r, 3, _it(d["company"]))
        from .workers import SERVICES
        self.ble_tbl.setItem(r, 4, _it(", ".join(SERVICES.get(s, s) for s in d["services"])))
        self._ble_row_filter(r)
        self.ble_chip.set(_TF('Сканування… знайдено {0}', len(self.ble_rows)), "ok")

    def _ble_row_filter(self, r):
        q = self.ble_filter.text().strip().lower()
        name = self.ble_tbl.item(r, 0).text()
        txt = " ".join(self.ble_tbl.item(r, c).text().lower() for c in range(5) if self.ble_tbl.item(r, c))
        hide = (bool(q) and q not in txt) or (self.ble_named.isChecked() and name in ("", "—"))
        self.ble_tbl.setRowHidden(r, hide)

    def _ble_apply_filter(self, *_):
        for r in range(self.ble_tbl.rowCount()):
            self._ble_row_filter(r)

    def _ble_connect(self):
        r = self.ble_tbl.currentRow()
        if r < 0:
            return
        addr = self.ble_tbl.item(r, 1).text()
        self.gatt.clear()
        self.ble.connect_device(addr)

    def _ble_conn_state(self, addr, ok, text):
        self.gatt_chip.set(f"{addr}: {text}", "ok" if ok else "info" if "…" in text else "dim")
        self.ble_log.log(f"{addr}: {text}", "ok" if ok else "dim")

    def _ble_services(self, addr, services):
        self.gatt.clear()
        for s in services:
            top = QTreeWidgetItem([f"{s['name'] or _T('Сервіс')}  ·  {s['uuid']}", ""])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for ch in s["chars"]:
                it = QTreeWidgetItem([f"{ch['name'] or _T('Характеристика')}  ·  {ch['uuid']}", ", ".join(ch["props"])])
                it.setData(0, Qt.ItemDataRole.UserRole, ch["uuid"])
                top.addChild(it)
            self.gatt.addTopLevelItem(top)
            top.setExpanded(True)

    def _cur_char(self):
        it = self.gatt.currentItem()
        uuid = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not uuid:
            self.ble_log.log(_T("Оберіть характеристику в дереві"), "warn")
        return uuid

    def _g_read(self):
        u = self._cur_char()
        if u:
            self.ble.read(u)

    def _g_notify(self, on):
        u = self._cur_char()
        if u:
            self.ble.notify(u, on)
            self.ble_log.log(f"Notify {_T('увімкнено') if on else _T('вимкнено')}: {u}", "info")

    def _g_write(self):
        u = self._cur_char()
        if not u:
            return
        raw = self.g_data.text()
        try:
            data = bytes.fromhex(raw.replace(" ", "")) if self.g_fmt.currentIndex() == 1 else raw.encode("utf-8")
        except ValueError:
            self.ble_log.log(_T("Некоректний HEX"), "err")
            return
        self.ble.write(u, data)

    def _ble_value(self, uuid, data, src):
        txt = data.decode("utf-8", "replace") if all(32 <= b < 127 or b in (9, 10, 13) for b in data) else ""
        num = int.from_bytes(data, "little") if 0 < len(data) <= 4 else None
        extra = (f"  «{txt}»" if txt else "") + (f"  = {num}" if num is not None else "")
        self.ble_log.log(f"{src} {uuid[:8]}: {data.hex(' ')}{extra}",
                         {"read": "rx", "notify": "info", "write": "tx"}.get(src, "rx"))

    # ============================== mDNS ==============================
    def _build_mdns(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        self.mdns = MdnsBrowser()
        self.mdns.added.connect(self._md_added)
        self.mdns.removed.connect(self._md_removed)
        self.mdns.state.connect(lambda ok, t: self.md_chip.set(t, "ok" if ok else "dim"))
        self.md_rows = {}
        r = QHBoxLayout()
        self.md_btn = PrimaryPushButton(FIF.SEARCH, _T("Шукати пристрої"))
        self.md_btn.clicked.connect(self._md_toggle)
        r.addWidget(self.md_btn)
        self.md_chip = StatusBadge(_T("Зупинено"), "dim")
        r.addWidget(self.md_chip)
        r.addStretch(1)
        for ic, t, fn in ((FIF.GLOBE, _T("Відкрити в браузері"), self._md_open), (FIF.COPY, _T("Копіювати IP"), self._md_copy),
                          (FIF.MAIL, _T("Як MQTT-брокер"), self._md_mqtt)):
            b = PushButton(ic, t)
            b.clicked.connect(fn)
            r.addWidget(b)
        lay.addLayout(r)
        hint = CaptionLabel(_T("Знаходить ESP32/ESP8266 з ArduinoOTA або ESPHome, веб-інтерфейси пристроїв, MQTT-брокери, "
                      "Raspberry Pi (SSH), принтери — усе, що оголошує себе через mDNS/Bonjour."))
        set_secondary(hint)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.md_tbl = _tbl([_T("Назва"), _T("Тип"), _T("Хост"), _T("Адреса"), "TXT"], 4)
        self.md_tbl.cellDoubleClicked.connect(lambda *_: self._md_open())
        lay.addWidget(self.md_tbl, 1)
        return w

    def _md_toggle(self):
        if self.mdns.zc:
            self.mdns.stop()
            self.md_btn.setText(_T("Шукати пристрої"))
            self.md_btn.setIcon(FIF.SEARCH)
        else:
            self.md_tbl.setRowCount(0)
            self.md_rows.clear()
            self.mdns.start()
            self.md_btn.setText(_T("Зупинити"))
            self.md_btn.setIcon(FIF.CLOSE)

    def _md_added(self, d):
        r = self.md_rows.get(d["key"])
        if r is None:
            r = self.md_tbl.rowCount()
            self.md_tbl.insertRow(r)
            self.md_rows[d["key"]] = r
        v4 = [a for a in d["addresses"] if ":" not in a]
        addr = f"{(v4 or d['addresses'] or ['?'])[0]}:{d['port']}"
        typ = d["hint"] or d["type"].replace(".local.", "")
        self.md_tbl.setItem(r, 0, _it(d["name"], None, d))
        self.md_tbl.setItem(r, 1, _it(typ, kind_color("info") if d["hint"] else None))
        self.md_tbl.setItem(r, 2, _it(d["host"]))
        self.md_tbl.setItem(r, 3, _it(addr))
        self.md_tbl.setItem(r, 4, _it(" ".join(f"{k}={v}" for k, v in d["txt"].items())[:200]))
        self.md_chip.set(_TF('Знайдено сервісів: {0}', len(self.md_rows)), "ok")

    def _md_removed(self, key):
        r = self.md_rows.get(key)
        if r is not None and self.md_tbl.item(r, 0):
            for c in range(5):
                it = self.md_tbl.item(r, c)
                if it:
                    it.setForeground(QColor(kind_color("dim")))

    def _md_cur(self):
        r = self.md_tbl.currentRow()
        return self.md_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 and self.md_tbl.item(r, 0) else None

    def _md_addr(self, d):
        v4 = [a for a in d["addresses"] if ":" not in a]
        return (v4 or d["addresses"] or [d["host"]])[0]

    def _md_open(self):
        d = self._md_cur()
        if d:
            scheme = "https" if d["port"] == 443 else "http"
            webbrowser.open(f"{scheme}://{self._md_addr(d)}:{d['port']}{d['txt'].get('path', '/')}")

    def _md_copy(self):
        d = self._md_cur()
        if d:
            copy_text(self._md_addr(d))

    def _md_mqtt(self):
        d = self._md_cur()
        if d:
            self.mq_host.setText(self._md_addr(d))
            self.mq_port.setValue(d["port"] or 1883)
            self.tabs.setCurrentIndex(0)

    # ============================== завершення ==============================
    def request_ssh(self, host, name=""):
        self.open_ssh_host.emit(host, name)

    def shutdown(self):
        self.net.shutdown()
        self.mq.disconnect()
        if self.broker:
            self.broker.stop()
        self.mdns.stop()
        self.ble.shutdown()
