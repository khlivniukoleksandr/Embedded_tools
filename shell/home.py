"""Головне меню: привітання з підсумком стану, плитки розділів по групах + живий список підключених пристроїв
із швидкими діями."""
from core.i18n import _T, _TF
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QFont
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, CheckBox, PrimaryPushButton, PushButton, StrongBodyLabel, TitleLabel
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.icons import SECTIONS, badge_pixmap
from core.theme import FONT_PX, RADIUS, rgba, tok
from core.ui import Card, EmptyState, SectionTitle, StatusBadge, icon_pixmap, is_dark, kind_color, set_font_px, \
    set_secondary, theme_changed
from serial_tools.ports import FAMILY_LABEL, PortRegistry, PortWatcher

MODULES = [(k, k, t, d) for _g, items in SECTIONS for k, _i, t, d, _c in items if k != "home"]
# сітка плиток: мінімальна ширина плитки й максимум колонок (1366 px → 4, 1920 px → 5)
TILE_MIN_W = 250
TILE_MAX_COLS = 5
CONTENT_MAX_W = 1560
FAMILY_FLUENT = {"esp": FIF.WIFI, "stm32": FIF.EMBED, "arduino": FIF.DEVELOPER_TOOLS, "rp2040": FIF.TILES,
                 "generic": FIF.CONNECT}


def _resized(font, delta):
    """Шрифти qfluentwidgets задані в пікселях (pointSize() = -1) — змінюємо ту одиницю, в якій заданий шрифт."""
    if font.pointSize() > 0:
        font.setPointSize(max(7, font.pointSize() + delta))
    elif font.pixelSize() > 0:
        font.setPixelSize(max(9, font.pixelSize() + delta))
    return font


class ModuleTile(QFrame):
    """Плитка розділу: бейдж-іконка, назва, опис, рядок стану внизу."""
    clicked = pyqtSignal(str)

    def __init__(self, key, _icon, title, desc):
        super().__init__()
        self.key = key
        self.setObjectName("tile")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setMinimumHeight(164)
        self.setMinimumWidth(TILE_MIN_W - 20)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(6)
        top = QHBoxLayout()
        self.icon = QLabel()
        self.icon.setFixedSize(40, 40)
        top.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        top.addStretch(1)
        self.badge = QLabel("")
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top)
        lay.addSpacing(4)
        t = set_font_px(StrongBodyLabel(title), FONT_PX["body_strong"] + 1, QFont.Weight.DemiBold)
        lay.addWidget(t)
        d = set_secondary(CaptionLabel(desc))
        d.setWordWrap(True)
        lay.addWidget(d)
        lay.addStretch(1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setFont(_resized(self.status.font(), -1))
        lay.addWidget(self.status)
        self.restyle()

    def restyle(self):
        t = tok()
        self.setStyleSheet(
            f"QFrame#tile {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['xl']}px; }}"
            f"QFrame#tile:hover {{ background: {t['surface_alt'] if is_dark() else t['surface']};"
            f" border: 1px solid {rgba(t['accent'], 0.65)}; }}"
            f"QFrame#tile QLabel {{ background: transparent; border: none; }}")
        self.icon.setPixmap(badge_pixmap(self.key, 40, is_dark()))

    def set_status(self, text, kind="dim", badge=""):
        col = kind_color(kind) or tok()["text_secondary"]
        self.status.setText(f"<span style='color:{col}'>{text}</span>")
        self.badge.setText(f"<span style='color:{tok()['success']}; font-size:14px'>{badge}</span>" if badge else "")

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(e)


class TileGrid(QWidget):
    """Сітка плиток, що перекладає їх у потрібну кількість колонок при зміні ширини."""

    def __init__(self, tiles, parent=None):
        super().__init__(parent)
        self.tiles = tiles
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(12)
        self._cols = 0
        self._fillers = []
        self._reflow(min(4, len(tiles)))

    def _reflow(self, cols):
        if cols == self._cols:
            return
        for w in self.tiles + self._fillers:
            self.grid.removeWidget(w)
        for w in self._fillers:
            w.deleteLater()
        for i, t in enumerate(self.tiles):
            self.grid.addWidget(t, i // cols, i % cols)
        # порожні клітинки останнього ряду заповнюємо, щоб колонки всіх груп мали однакову ширину
        self._fillers = [QWidget() for _ in range(-len(self.tiles) % cols)]
        for i, w in enumerate(self._fillers, start=len(self.tiles)):
            self.grid.addWidget(w, i // cols, i % cols)
        for c in range(TILE_MAX_COLS):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)
        self._cols = cols

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cols = max(1, min(TILE_MAX_COLS, (e.size().width() + 12) // TILE_MIN_W))
        self._reflow(cols)


class HomePage(QWidget):
    open_module = pyqtSignal(str)
    open_serial = pyqtSignal(str)        # порт
    open_esp = pyqtSignal(str)
    open_stm32 = pyqtSignal(str)
    open_palette = pyqtSignal()          # пошук по всій програмі (Ctrl+K)

    def __init__(self, status_provider=None, parent=None):
        super().__init__(parent)
        self.status_provider = status_provider or (lambda: {})
        self.watcher = PortWatcher.instance()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("homescroll")
        body = QWidget()
        body.setObjectName("homebody")
        scroll.setWidget(body)
        outer.addWidget(scroll)
        center = QHBoxLayout(body)
        center.setContentsMargins(32, 28, 32, 28)
        column = QWidget()
        column.setMaximumWidth(CONTENT_MAX_W)
        center.addWidget(column, 1)
        lay = QVBoxLayout(column)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        lay.addWidget(self._build_hero())
        lay.addSpacing(8)

        self.tiles = {}
        for group, items in SECTIONS:
            items = [x for x in items if x[0] != "home"]
            if not items:
                continue
            lay.addWidget(SectionTitle(group))
            tiles = []
            for key, _ic, title, desc, _col in items:
                t = ModuleTile(key, key, title, desc)
                t.clicked.connect(self.open_module.emit)
                self.tiles[key] = t
                tiles.append(t)
            lay.addWidget(TileGrid(tiles))
            lay.addSpacing(8)

        lay.addWidget(SectionTitle(_T("Підключені пристрої")))
        self.dev_card = Card(None)
        hint = set_secondary(CaptionLabel(_T("Оновлюється автоматично. Тип плати визначається за USB VID:PID "
                                             "мосту — для точної моделі чипа натисніть ESP32 / STM32.")))
        hint.setWordWrap(True)
        self.dev_card.body.addWidget(hint)
        self.dev_box = QVBoxLayout()
        self.dev_box.setSpacing(6)
        self.dev_card.body.addLayout(self.dev_box)
        lay.addWidget(self.dev_card)
        lay.addStretch(1)

        # метод, а не lambda: PyQt від'єднає його, коли об'єкт знищать (PortWatcher — глобальний)
        self.watcher.changed.connect(self._on_ports_changed)
        self.watcher.usb_changed.connect(self._on_ports_changed)
        settings.changed.connect(self._restyle)
        self._restyle()
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh_status)
        self._timer.start()
        QTimer.singleShot(300, self.refresh_status)

    def _build_hero(self):
        """Привітання: назва, короткий опис, підсумок стану, пошук і вибір стартового розділу."""
        self.hero = QFrame()
        self.hero.setObjectName("hero")
        h = QHBoxLayout(self.hero)
        h.setContentsMargins(28, 24, 28, 24)
        h.setSpacing(24)
        col = QVBoxLayout()
        col.setSpacing(6)
        kicker = set_secondary(CaptionLabel(_T("Робочий стіл розробника вбудованих систем")))
        col.addWidget(kicker)
        col.addWidget(set_font_px(TitleLabel("Embedded Dev Toolkit"), FONT_PX["display"], QFont.Weight.Bold))
        sub = set_secondary(CaptionLabel(_T("Усе для роботи з мікроконтролерами в одному вікні: зв'язок, прошивка, "
                                            "налагодження, шини й інструменти. Ctrl+1…9 — швидкий перехід між "
                                            "розділами.")))
        sub.setWordWrap(True)
        set_font_px(sub, FONT_PX["body"])
        col.addWidget(sub)
        col.addSpacing(8)
        self.summary = QHBoxLayout()
        self.summary.setSpacing(8)
        col.addLayout(self.summary)
        h.addLayout(col, 1)
        actions = QVBoxLayout()
        actions.setSpacing(10)
        actions.addStretch(1)
        self.btn_search = PrimaryPushButton(FIF.SEARCH, _T("Пошук по програмі"))
        self.btn_search.setToolTip("Ctrl+K")
        self.btn_search.setMinimumWidth(220)
        self.btn_search.clicked.connect(self.open_palette.emit)
        actions.addWidget(self.btn_search)
        self.chk_remember = CheckBox(_T("Відкривати останній розділ при запуску"))
        self.chk_remember.setChecked(bool(settings.get("remember_last_page")))
        self.chk_remember.toggled.connect(lambda v: settings.put(remember_last_page=v))
        actions.addWidget(self.chk_remember)
        h.addLayout(actions)
        return self.hero

    def _restyle(self):
        if not theme_changed(self):          # лише справжня зміна теми/акценту, не будь-який ключ налаштувань
            return
        t = tok()
        self.hero.setStyleSheet(
            f"QFrame#hero {{ border: 1px solid {t['border']}; border-radius: {RADIUS['xl']}px;"
            f" background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t['accent_soft']},"
            f" stop:0.55 {t['surface']}, stop:1 {t['surface']}); }}"
            f"QFrame#hero QLabel {{ background: transparent; }}")
        for tile in self.tiles.values():
            tile.restyle()
        self._rebuild_devices()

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
            empty = EmptyState(FIF.CONNECT, _T("Пристроїв не знайдено"),
                               _T("Підключіть плату по USB — вона з'явиться тут автоматично."))
            empty.layout().setContentsMargins(12, 12, 12, 16)
            self.dev_box.addWidget(empty)
        reg = PortRegistry.instance()
        for p in ports:
            self.dev_box.addWidget(self._device_row(p, reg.owner_of(p.device), serial=True))
        for p in usb:
            self.dev_box.addWidget(self._device_row(p, None, serial=False))
        self.refresh_status()

    def _device_row(self, p, owner, serial=True):
        t = tok()
        row = QFrame()
        row.setObjectName("devrow")
        row.setStyleSheet(f"QFrame#devrow {{ border-radius: {RADIUS['lg']}px; background: {t['surface_alt']};"
                          f" border: 1px solid {t['border']}; }}"
                          f"QFrame#devrow QLabel {{ background: transparent; border: none; }}")
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 8, 12, 8)
        h.setSpacing(12)
        ic = QLabel()
        ic.setFixedSize(20, 20)
        ic.setPixmap(icon_pixmap(FAMILY_FLUENT.get(p.family, FIF.CONNECT), 20, t["accent_text"]))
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
        d = set_secondary(CaptionLabel(" · ".join(b for b in bits if b)))
        col.addWidget(d)
        h.addLayout(col, 1)
        if serial:
            b = PushButton(FIF.CONNECT, _T("Монітор"))
            b.clicked.connect(lambda _=False, dev=p.device: self.open_serial.emit(dev))
            h.addWidget(b)
            if p.family in ("esp", "generic"):
                b = PushButton(FIF.WIFI, "ESP32")
                b.setToolTip(_T("Відкрити прошивальник ESP32 з цим портом і визначити чип"))
                b.clicked.connect(lambda _=False, dev=p.device: self.open_esp.emit(dev))
                h.addWidget(b)
            if p.family in ("stm32", "generic"):
                b = PushButton(FIF.EMBED, "STM32")
                b.setToolTip(_T("Відкрити прошивальник STM32 (UART-загрузчик) з цим портом"))
                b.clicked.connect(lambda _=False, dev=p.device: self.open_stm32.emit(dev))
                h.addWidget(b)
        elif p.family == "stm32":
            b = PushButton(FIF.EMBED, "STM32")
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
        self.summary.addWidget(StatusBadge(_TF('Плат і адаптерів: {0}', n_ser + n_usb),
                                           "success" if n_ser + n_usb else "neutral"))
        ser = st.get("serial")
        self.summary.addWidget(StatusBadge(f"Serial: {ser}" if ser else _T("Serial: не підключено"),
                                           "success" if ser else "neutral"))
        ssh = st.get("ssh")
        if ssh and ssh.get("total"):
            self.summary.addWidget(StatusBadge(_TF('SSH онлайн: {0} з {1}', ssh['online'], ssh['total']),
                                               "success" if ssh["online"] else "warning"))
        for key, name in (("esp32", "ESP32"), ("stm32", "STM32")):
            if st.get(key + "_busy"):
                self.summary.addWidget(StatusBadge(_TF('{0}: триває операція', name), "warning"))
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
