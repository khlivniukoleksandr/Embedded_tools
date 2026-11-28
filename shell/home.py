"""Головне меню: плитки розділів зі статусом + живий список підключених пристроїв із швидкими діями."""
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, CheckBox, PushButton, StrongBodyLabel, SubtitleLabel, TitleLabel

from core.app_settings import settings
from core.ui import Card, card_qss, is_dark, kind_color
from serial_tools.ports import FAMILY_ICON, FAMILY_LABEL, PortRegistry, PortWatcher

MODULES = [
    ("ssh", "🖥", "SSH & SFTP", "Термінали, файли, сервіси systemd, GPIO, моніторинг груп пристроїв і метрики"),
    ("serial", "📟", "Serial-монітор", "UART: термінал Text/HEX, живі графіки, пакети з перевіркою CRC, макроси"),
    ("esp32", "⚡", "ESP32 / ESP8266", "Визначення чипа й flash, прошивка з build/, стирання, бекап, merge-bin"),
    ("stm32", "🔷", "STM32", "UART-загрузчик без утиліт, ST-Link (SWD), USB DFU, верифікація, зняття захисту"),
    ("mcu", "🧷", "Інші МК", "RP2040/RP2350 (UF2, picotool), AVR/Arduino (avrdude), Zephyr/nRF (MCUmgr), ESP OTA по Wi-Fi"),
    ("debug", "🐞", "Налагодження", "ST-Link / CMSIS-DAP / J-Link: RTT-консоль, регістри з SVD, живі змінні з ELF, SWO"),
    ("buses", "🧵", "Шини й адаптери", "I2C/SPI через FT232H, Bus Pirate, CH341A; SPI-flash (flashrom); логічний аналізатор"),
    ("boards", "🧩", "Конструктор плат", "Проєкти підключень: плата, датчики, дроти між пінами, перевірка помилок, pins.h"),
    ("sim", "🧪", "Симулятор пристроїв", "Віртуальні GPS, ELRS/CRSF, MAVLink, MSP, Modbus, CAN, свій протокол — без заліза"),
    ("tools", "🧮", "Інструменти", "CRC, калькулятори схем, C-структури, кодування кадрів, таблиці, розмір прошивки"),
    ("build", "🛠", "Збірка", "PlatformIO / ESP-IDF / CMake / Make: зібрати → прошити → монітор, помилки, розмір"),
    ("iot", "📡", "IoT і мережа", "MQTT-клієнт і локальний брокер, графіки значень, BLE-сканер і GATT, mDNS-пошук"),
    ("usb", "🔌", "USB і доступ", "Підключені USB-пристрої, драйвери, права на порти, хто тримає порт, udev-правила"),
]


class ModuleTile(QFrame):
    clicked = pyqtSignal(str)

    def __init__(self, key, icon, title, desc):
        super().__init__()
        self.key = key
        self.setObjectName("tile")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setMinimumHeight(150)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(6)
        top = QHBoxLayout()
        ic = QLabel(icon)
        f = ic.font()
        f.setPointSize(26)
        ic.setFont(f)
        top.addWidget(ic)
        top.addStretch(1)
        self.badge = QLabel("")
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top)
        lay.addWidget(SubtitleLabel(title))
        d = CaptionLabel(desc)
        d.setWordWrap(True)
        d.setStyleSheet("color: gray;")
        lay.addWidget(d)
        lay.addStretch(1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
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

    def set_status(self, text, kind="dim", badge=""):
        col = kind_color(kind) or "gray"
        self.status.setText(f"<span style='color:{col}'>{text}</span>")
        self.badge.setText(badge)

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
        sub = CaptionLabel("SSH-доступ до пристроїв, UART, прошивка ESP32 і STM32 — в одному вікні. "
                           "Оберіть, з чим працюємо (Ctrl+1…8 — швидке перемикання).")
        sub.setStyleSheet("color: gray;")
        sub.setWordWrap(True)
        col.addWidget(sub)
        head.addLayout(col, 1)
        self.chk_remember = CheckBox("Відкривати останній розділ при запуску")
        self.chk_remember.setChecked(bool(settings.get("remember_last_page")))
        self.chk_remember.toggled.connect(lambda v: settings.put(remember_last_page=v))
        head.addWidget(self.chk_remember, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setSpacing(14)
        self.tiles = {}
        for i, (key, icon, title, desc) in enumerate(MODULES):
            t = ModuleTile(key, icon, title, desc)
            t.clicked.connect(self.open_module.emit)
            self.tiles[key] = t
            grid.addWidget(t, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        lay.addLayout(grid)

        self.dev_card = Card("🔌 Підключені пристрої", "Оновлюється автоматично. Тип плати визначається за USB VID:PID "
                                                     "мосту — для точної моделі чипа натисніть ESP32 / STM32.")
        self.dev_box = QVBoxLayout()
        self.dev_box.setSpacing(6)
        self.dev_card.body.addLayout(self.dev_box)
        lay.addWidget(self.dev_card)
        lay.addStretch(1)

        self.watcher.changed.connect(lambda _: self._rebuild_devices())
        self.watcher.usb_changed.connect(lambda _: self._rebuild_devices())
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

    def _rebuild_devices(self):
        while self.dev_box.count():
            it = self.dev_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        ports = self.watcher.ports
        usb = self.watcher.usb
        if not ports and not usb:
            lbl = QLabel("Пристроїв не знайдено. Підключіть плату по USB.")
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
            bits.append(f"відкрито: {owner}")
        d = CaptionLabel(" · ".join(b for b in bits if b))
        d.setStyleSheet("color: gray;")
        col.addWidget(d)
        h.addLayout(col, 1)
        if serial:
            b = PushButton("📟 Монітор")
            b.clicked.connect(lambda _=False, dev=p.device: self.open_serial.emit(dev))
            h.addWidget(b)
            if p.family in ("esp", "generic"):
                b = PushButton("⚡ ESP32")
                b.setToolTip("Відкрити прошивальник ESP32 з цим портом і визначити чип")
                b.clicked.connect(lambda _=False, dev=p.device: self.open_esp.emit(dev))
                h.addWidget(b)
            if p.family in ("stm32", "generic"):
                b = PushButton("🔷 STM32")
                b.setToolTip("Відкрити прошивальник STM32 (UART-загрузчик) з цим портом")
                b.clicked.connect(lambda _=False, dev=p.device: self.open_stm32.emit(dev))
                h.addWidget(b)
        elif p.family == "stm32":
            b = PushButton("🔷 STM32")
            b.clicked.connect(lambda _=False, dev=p.device: self.open_stm32.emit(dev))
            h.addWidget(b)
        return row

    def refresh_status(self):
        if not self.isVisible():
            return
        st = self.status_provider() or {}
        ssh = st.get("ssh")
        if ssh:
            txt = f"Профілів: {ssh['total']} · 🟢 {ssh['online']} · 🔴 {ssh['offline']}"
            if ssh.get("sessions"):
                txt += f" · відкритих сесій: {ssh['sessions']}"
            txt += " · моніторинг " + ("увімкнено" if ssh.get("monitor") else "вимкнено")
            self.tiles["ssh"].set_status(txt, "ok" if ssh.get("monitor") else "dim")
        ser = st.get("serial")
        if ser is not None:
            self.tiles["serial"].set_status(ser or "Не підключено", "ok" if ser else "dim")
        esp_n = sum(1 for p in self.watcher.ports if p.family == "esp")
        stm_n = sum(1 for p in self.watcher.ports + self.watcher.usb if p.family == "stm32")
        self.tiles["esp32"].set_status(f"Схожих пристроїв: {esp_n}" if esp_n else "Пристроїв не видно",
                                       "ok" if esp_n else "dim", "●" if esp_n else "")
        self.tiles["stm32"].set_status(f"Схожих пристроїв: {stm_n}" if stm_n else "ST-Link / DFU / VCP не видно",
                                       "ok" if stm_n else "dim", "●" if stm_n else "")
        self.tiles["tools"].set_status("Працює без підключення", "dim")
        if "sim" in self.tiles:
            n = len(settings.get("serial_sim_scenarios") or [])
            self.tiles["sim"].set_status(f"Сценаріїв: {n}" if n else "Створіть сценарій", "ok" if n else "dim")
        try:
            import glob
            from board_designer.page import projects_dir
            n = len(glob.glob(projects_dir() + "/*.board.json"))
            self.tiles["boards"].set_status(f"Проєктів: {n}" if n else "Створіть перший проєкт", "ok" if n else "dim")
        except Exception:
            pass
        for key in ("esp32", "stm32"):
            if st.get(key + "_busy"):
                self.tiles[key].set_status("⏳ Виконується операція…", "warn")

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh_status()
