"""Головне меню: плитки розділів зі статусом + живий список підключених пристроїв із швидкими діями."""
from core.i18n import _T, _TF
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, CheckBox, PushButton, StrongBodyLabel, SubtitleLabel, TitleLabel

from core.app_settings import settings
from core.icons import SECTIONS, badge_pixmap
from core.ui import Card, Chip, card_qss, is_dark, kind_color
from serial_tools.ports import FAMILY_ICON, FAMILY_LABEL, PortRegistry, PortWatcher

MODULES = [(k, k, t, d) for _g, items in SECTIONS for k, _i, t, d, _c in items if k != "home"]


def _resized(font, delta):
    """Шрифти qfluentwidgets задані в пікселях (pointSize() = -1) — змінюємо ту одиницю, в якій заданий шрифт."""
    if font.pointSize() > 0:
        font.setPointSize(max(7, font.pointSize() + delta))
    elif font.pixelSize() > 0:
        font.setPixelSize(max(9, font.pixelSize() + delta))
    return font


class ModuleTile(QFrame):
    """Плитка розділу: бейдж-іконка, назва, опис у два рядки, рядок стану."""
    clicked = pyqtSignal(str)

    def __init__(self, key, _icon, title, desc):
        super().__init__()
        self.key = key
        self.setObjectName("tile")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setMinimumHeight(112)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 14, 12)
        lay.setSpacing(14)
        self.icon = QLabel()
        self.icon.setFixedSize(40, 40)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        top = QHBoxLayout()
        t = StrongBodyLabel(title)
        t.setFont(_resized(t.font(), +1))
        top.addWidget(t)
        top.addStretch(1)
        self.badge = QLabel("")
        top.addWidget(self.badge)
        col.addLayout(top)
        d = CaptionLabel(desc)
        d.setWordWrap(True)
        d.setStyleSheet("color: gray;")
        col.addWidget(d)
        col.addStretch(1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setFont(_resized(self.status.font(), -1))
        col.addWidget(self.status)
        lay.addLayout(col, 1)
        self.restyle()

    def restyle(self):
        acc = settings.get("accent")
        if is_dark():
            base = "background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.09);"
            hover = "background: rgba(255,255,255,0.08);"
        else:
            base = "background: #ffffff; border: 1px solid rgba(0,0,0,0.10);"
            hover = "background: #f7f9fc;"
        self.setStyleSheet(f"QFrame#tile {{ {base} border-radius: 12px; }}"
                           f"QFrame#tile:hover {{ {hover} border: 1px solid {acc}; }}")
        self.icon.setPixmap(badge_pixmap(self.key, 40, is_dark()))

    def set_status(self, text, kind="dim", badge=""):
        col = kind_color(kind) or "gray"
        self.status.setText(f"<span style='color:{col}'>{text}</span>")
        self.badge.setText(f"<span style='color:{kind_color('ok')}'>{badge}</span>" if badge else "")

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(e)


class HomePage(QWidget):
    open_module = pyqtSignal(str)
    open_serial = pyqtSignal(str)        # порт
    open_esp = pyqtSignal(str)
    open_stm32 = pyqtSignal(str)

    def __init__(self, status_provider=None, parent=None):
        super().__init__(parent)
        self.status_provider = status_provider or (lambda: {})
        self.watcher = PortWatcher.instance()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(16)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(TitleLabel("Embedded Dev Toolkit"))
        sub = CaptionLabel(_T("Усе для роботи з мікроконтролерами в одному вікні: зв'язок, прошивка, налагодження, "
                           "шини й інструменти. Ctrl+1…9 — швидкий перехід між розділами."))
        sub.setStyleSheet("color: gray;")
        sub.setWordWrap(True)
        col.addWidget(sub)
        head.addLayout(col, 1)
        self.chk_remember = CheckBox(_T("Відкривати останній розділ при запуску"))
        self.chk_remember.setChecked(bool(settings.get("remember_last_page")))
        self.chk_remember.toggled.connect(lambda v: settings.put(remember_last_page=v))
        head.addWidget(self.chk_remember, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(head)
        self.summary = QHBoxLayout()
        self.summary.setSpacing(8)
        lay.addLayout(self.summary)

        self.tiles = {}
        for group, items in SECTIONS:
            items = [x for x in items if x[0] != "home"]
            if not items:
                continue
            cap = QLabel(group.upper())
            cap.setStyleSheet("color: gray; font-size: 11px; font-weight: 700; letter-spacing: 1px; "
                              "padding-top: 6px;")
            lay.addWidget(cap)
            grid = QGridLayout()
            grid.setSpacing(12)
            cols = min(4, len(items))          # повні ряди: група з 3 — три колонки, з 4 — чотири
            for i, (key, _ic, title, desc, _col) in enumerate(items):
                t = ModuleTile(key, key, title, desc)
                t.clicked.connect(self.open_module.emit)
                self.tiles[key] = t
                grid.addWidget(t, i // cols, i % cols)
            for c in range(cols):
                grid.setColumnStretch(c, 1)
            lay.addLayout(grid)

        self.dev_card = Card(_T("Підключені пристрої"), _T("Оновлюється автоматично. Тип плати визначається за USB VID:PID "
                                                     "мосту — для точної моделі чипа натисніть ESP32 / STM32."))
        self.dev_box = QVBoxLayout()
        self.dev_box.setSpacing(6)
        self.dev_card.body.addLayout(self.dev_box)
        lay.addWidget(self.dev_card)
        lay.addStretch(1)

        # метод, а не lambda: PyQt від'єднає його, коли об'єкт знищать (PortWatcher — глобальний)
        self.watcher.changed.connect(self._on_ports_changed)
        self.watcher.usb_changed.connect(self._on_ports_changed)
        settings.changed.connect(self._restyle)
        self._rebuild_devices()
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh_status)
        self._timer.start()
        QTimer.singleShot(300, self.refresh_status)

    def _restyle(self):
        for t in self.tiles.values():
            t.restyle()

    def _on_ports_changed(self, *_):
        self._rebuild_devices()

    def _rebuild_devices(self):
        while self.dev_box.count():
            it = self.dev_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        ports = self.watcher.ports
        usb = self.watcher.usb
        if not ports and not usb:
            lbl = QLabel(_T("Пристроїв не знайдено. Підключіть плату по USB."))
            lbl.setStyleSheet("color: gray; padding: 6px;")
            self.dev_box.addWidget(lbl)
        reg = PortRegistry.instance()
        for p in ports:
            self.dev_box.addWidget(self._device_row(p, reg.owner_of(p.device), serial=True))
        for p in usb:
            self.dev_box.addWidget(self._device_row(p, None, serial=False))
        self.refresh_status()

    def _device_row(self, p, owner, serial=True):
        row = QFrame()
        row.setObjectName("devrow")
        row.setStyleSheet("QFrame#devrow { border-radius: 8px; background: rgba(128,128,128,0.08); }")
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 6, 10, 6)
        ic = QLabel(FAMILY_ICON.get(p.family, "🔌"))
        f = ic.font()
        f.setPointSize(16)
        ic.setFont(f)
        h.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(0)
        title = StrongBodyLabel(f"{p.device if serial else 'USB'} — {p.chip or p.product or p.description or 'Serial'}")
        col.addWidget(title)
        bits = [FAMILY_LABEL.get(p.family, "")]
        if p.vidpid:
            bits.append(p.vidpid)
        if p.manufacturer:
            bits.append(p.manufacturer)
        if p.serial_number:
            bits.append(f"S/N {p.serial_number}")
        if p.hint:
            bits.append(p.hint)
        if owner:
            bits.append(_TF('відкрито: {0}', owner))
        d = CaptionLabel(" · ".join(b for b in bits if b))
        d.setStyleSheet("color: gray;")
        col.addWidget(d)
        h.addLayout(col, 1)
        if serial:
            b = PushButton(_T("📟 Монітор"))
            b.clicked.connect(lambda _=False, dev=p.device: self.open_serial.emit(dev))
            h.addWidget(b)
            if p.family in ("esp", "generic"):
                b = PushButton("⚡ ESP32")
                b.setToolTip(_T("Відкрити прошивальник ESP32 з цим портом і визначити чип"))
                b.clicked.connect(lambda _=False, dev=p.device: self.open_esp.emit(dev))
                h.addWidget(b)
            if p.family in ("stm32", "generic"):
                b = PushButton("🔷 STM32")
                b.setToolTip(_T("Відкрити прошивальник STM32 (UART-загрузчик) з цим портом"))
                b.clicked.connect(lambda _=False, dev=p.device: self.open_stm32.emit(dev))
                h.addWidget(b)
        elif p.family == "stm32":
            b = PushButton("🔷 STM32")
            b.clicked.connect(lambda _=False, dev=p.device: self.open_stm32.emit(dev))
            h.addWidget(b)
        return row

    def _summary(self, st):
        while self.summary.count():
            it = self.summary.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
        n_ser = len(self.watcher.ports)
        n_usb = len(self.watcher.usb)
        self.summary.addWidget(Chip(_TF('Плат і адаптерів: {0}', n_ser + n_usb), "ok" if n_ser + n_usb else "dim"))
        ser = st.get("serial")
        self.summary.addWidget(Chip(f"Serial: {ser}" if ser else _T("Serial: не підключено"), "ok" if ser else "dim"))
        ssh = st.get("ssh")
        if ssh and ssh.get("total"):
            self.summary.addWidget(Chip(_TF('SSH онлайн: {0} з {1}', ssh['online'], ssh['total']),
                                        "ok" if ssh["online"] else "warn"))
        for key, name in (("esp32", "ESP32"), ("stm32", "STM32")):
            if st.get(key + "_busy"):
                self.summary.addWidget(Chip(_TF('{0}: триває операція', name), "warn"))
        self.summary.addStretch(1)

    def refresh_status(self):
        if not self.isVisible():
            return
        st = self.status_provider() or {}
        self._summary(st)
        ssh = st.get("ssh")
        if ssh:
            txt = _TF('Профілів: {0} · онлайн {1} · офлайн {2}', ssh['total'], ssh['online'], ssh['offline'])
            if ssh.get("sessions"):
                txt += _TF(' · відкритих сесій: {0}', ssh['sessions'])
            txt += _T(" · моніторинг ") + (_T("увімкнено") if ssh.get("monitor") else _T("вимкнено"))
            self.tiles["ssh"].set_status(txt, "ok" if ssh.get("monitor") else "dim")
        ser = st.get("serial")
        if ser is not None:
            self.tiles["serial"].set_status(ser or _T("Не підключено"), "ok" if ser else "dim")
        esp_n = sum(1 for p in self.watcher.ports if p.family == "esp")
        stm_n = sum(1 for p in self.watcher.ports + self.watcher.usb if p.family == "stm32")
        self.tiles["esp32"].set_status(_TF('Схожих пристроїв: {0}', esp_n) if esp_n else _T("Пристроїв не видно"),
                                       "ok" if esp_n else "dim", "●" if esp_n else "")
        self.tiles["stm32"].set_status(_TF('Схожих пристроїв: {0}', stm_n) if stm_n else _T("ST-Link / DFU / VCP не видно"),
                                       "ok" if stm_n else "dim", "●" if stm_n else "")
        self.tiles["tools"].set_status(_T("Працює без підключення"), "dim")
        for key, text in (("debug", "pyOCD / OpenOCD"), ("buses", "FT232H · Bus Pirate · CH341A"),
                          ("mcu", "UF2 · avrdude · MCUmgr · OTA"), ("build", "PIO · IDF · CMake · Make"),
                          ("iot", "MQTT · BLE · mDNS"), ("usb", _T("Права, драйвери, udev"))):
            if key in self.tiles:
                self.tiles[key].set_status(text, "dim")
        if "cameras" in self.tiles:
            n = len(settings.get("cameras") or [])
            self.tiles["cameras"].set_status(_TF('Камер: {0}', n) if n else _T("ESP32-CAM · Raspberry Pi · USB · RTSP"),
                                             "ok" if n else "dim")
        if "linux" in self.tiles:
            from linux_boards.hostnet import scan_rockchip
            devs = scan_rockchip()
            if any(d.mode == "flash" for d in devs):
                self.tiles["linux"].set_status(_T("Rockchip у режимі прошивки"), "warn", "●")
            elif devs:
                self.tiles["linux"].set_status(_T("Luckfox підключено по USB"), "ok", "●")
            else:
                self.tiles["linux"].set_status("Luckfox Pico · RV1103 / RV1106", "dim")
        if "reference" in self.tiles:
            self.tiles["reference"].set_status(_T("Статті, команди, нотатки"), "dim")
        if "sim" in self.tiles:
            n = len(settings.get("serial_sim_scenarios") or [])
            self.tiles["sim"].set_status(_TF('Сценаріїв: {0}', n) if n else _T("Створіть сценарій"), "ok" if n else "dim")
        try:
            import glob
            from board_designer.page import projects_dir
            n = len(glob.glob(projects_dir() + "/*.board.json"))
            self.tiles["boards"].set_status(_TF('Проєктів: {0}', n) if n else _T("Створіть перший проєкт"), "ok" if n else "dim")
        except Exception:
            pass
        for key in ("esp32", "stm32"):
            if st.get(key + "_busy"):
                self.tiles[key].set_status(_T("⏳ Виконується операція…"), "warn")

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh_status()
