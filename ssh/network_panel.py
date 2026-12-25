"""Вкладка «Мережа і Bluetooth» SSH-сесії: Wi-Fi, Ethernet і пріоритет підключень, Bluetooth, точка доступу.

Бекенд — ssh/netctl (без Qt). Модель потоків: усі команди виконуються у фонових QThread (network_ui.start_task);
GUI-потік лише збирає дії (Action) і показує результат. Зміни, що можуть розірвати SSH-сесію (safe.risk), йдуть
захищеним шляхом із автоматичним відкатом (network_guard.GuardFlow); решта — напряму з sudo.
Паролі (Wi-Fi, sudo) не потрапляють у журнал host.log і в тексти помилок."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, cast

from PyQt6 import sip
from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import Action as MenuAction
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    IndeterminateProgressBar,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    TransparentPushButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS
from core.ui import (
    EmptyState,
    SectionTitle,
    SettingRow,
    SettingsCard,
    StatusBadge,
    ToggleRow,
    set_font_px,
    set_secondary,
    theme_changed,
)

from .netctl import bt, detect, nm, safe, wpa
from .netctl.models import (
    BtAdapter,
    BtDevice,
    Capabilities,
    Cmd,
    Ipv4Config,
    NetctlError,
    NmDevice,
    Result,
    RfkillState,
    Runner,
    SavedConn,
    WifiAP,
    WpaNetwork,
    check_ifname,
    last_line,
    run_cmd,
)
from .netctl.runner import SshRunner
from .network_guard import GuardFlow
from .network_ui import (
    IpConfigDialog,
    PriorityDelegate,
    WifiConnectDialog,
    band_text,
    bt_icon,
    caption_row,
    signal_icon,
    start_task,
    wait_tasks,
)

CONTENT_MAX_W = 1000
BT_SCAN_S = 10
NEW_SESSION_TIMEOUT_S = 8
#: Тайм-аут команд перевірки/підтвердження в новому з'єднанні (короткі скрипти), с
NEW_SESSION_CMD_TIMEOUT_S = 15
#: Позначка «пароль sudo не прийнято» (результат задачі execute, без порівняння перекладених текстів)
_SUDO_DENIED = object()
PAGES = (
    ("wifi", "Wi-Fi", FIF.WIFI),
    ("ethernet", "Ethernet і пріоритет", FIF.CONNECT),
    ("bluetooth", "Bluetooth", FIF.BLUETOOTH),
    ("hotspot", "Точка доступу", FIF.SHARE),
)
NO_METRIC = (
    100_000  # для сортування: підключення без метрики — після тих, що з метрикою
)


# ---------------------------------------------------------------- дані та чисті функції


@dataclass
class Snapshot:
    """Стан мережі плати (результат load_snapshot)."""

    caps: Capabilities
    hostname: str = ""
    rfkill: dict[str, RfkillState] = field(default_factory=dict)
    radio_on: bool = False
    devices: list[NmDevice] = field(default_factory=list)
    saved: list[SavedConn] = field(default_factory=list)
    aps: list[WifiAP] = field(default_factory=list)
    scan_ok: bool = True
    wpa_status: dict[str, str] = field(default_factory=dict)
    wpa_networks: list[WpaNetwork] = field(default_factory=list)
    bt_adapter: BtAdapter | None = None
    bt_devices: list[BtDevice] = field(default_factory=list)
    nopasswd: bool = False


@dataclass
class Action:
    """Зміна на платі: кроки (str або Cmd із секретами), операція для safe.risk (None — без класифікації),
    чи потрібен sudo і чим розбирати результат (nm | wpa | bt)."""

    title: str
    steps: list[str | Cmd]
    op: safe.Op | None = None
    sudo: bool = True
    parser: str = "nm"


def load_snapshot(run: Runner, nopasswd: Callable[[], bool] | None = None) -> Snapshot:
    """Читає стан плати без sudo: probe, rfkill, пристрої/збережені/скан (nm) або статус/мережі (wpa), Bluetooth.
    nopasswd() — перевірка `sudo -n` (чи можна sudo без пароля). Обрив зв'язку → NetctlError."""
    code, out = run(detect.PROBE_CMD, False)
    if code == -1 or "uid=" not in out:
        raise NetctlError(last_line(out) or _T("Плата не відповідає"))
    caps = detect.parse_probe(out)
    snap = Snapshot(
        caps=caps,
        hostname=last_line(run("cat /etc/hostname 2>/dev/null || hostname", False)[1]),
    )
    if caps.has_rfkill:
        snap.rfkill = detect.parse_rfkill(run(detect.build_rfkill(), False)[1])
    if caps.backend == "nm":
        snap.radio_on = nm.parse_radio(run(nm.build_radio_get(), False)[1])
        snap.devices = nm.list_devices(run)
        snap.saved = nm.list_saved(run)
        if snap.radio_on and caps.wifi_devices:
            code, out = run(nm.build_wifi_scan(), False)
            snap.scan_ok = code == 0
            snap.aps = nm.parse_wifi_scan(out) if code == 0 else []
    elif caps.backend == "wpa":
        iface = caps.wpa_iface
        snap.radio_on = not snap.rfkill.get("wlan", RfkillState()).blocked
        snap.wpa_status = wpa.parse_status(run(wpa.build_status(iface), False)[1])
        snap.wpa_networks = wpa.parse_list_networks(
            run(wpa.build_list_networks(iface), False)[1]
        )
        snap.aps = wpa.parse_scan_results(run(wpa.build_scan(iface), False)[1])
    if caps.bluetooth_ok:
        snap.bt_adapter = bt.parse_show(run(bt.build_show(), False)[1])
        snap.bt_devices = bt.parse_info_blocks(
            run(bt.build_devices_detailed(), False)[1]
        )
    if not caps.is_root and caps.has_sudo and nopasswd is not None:
        snap.nopasswd = nopasswd()
    return snap


def classify(run: Runner, action: Action) -> tuple[Capabilities, safe.Risk]:
    """Свіжий probe (без sudo) і safe.risk для дії. Неповний probe НЕ можна трактувати як «безпечно»: без
    SSH_CONNECTION risk() вважає сесію локальною, а без бекенду зміни пішли б напряму — тому NetctlError."""
    assert action.op is not None
    code, out = run(detect.PROBE_CMD, False)
    if code != 0 or "uid=" not in out:
        raise NetctlError(_T("Плата не відповідає"))
    caps = detect.parse_probe(out)
    if not caps.via_ssh:
        raise NetctlError(
            _T("Не вдалося визначити SSH-сесію на платі — зміну не виконано")
        )
    if action.parser in ("nm", "wpa") and caps.backend != action.parser:
        raise NetctlError(_T("Менеджер мережі не відповідає — спробуйте пізніше"))
    return caps, safe.risk(action.op, caps)


def parse_step(
    parser: str, code: int, out: str, secrets: tuple[str, ...] = ()
) -> Result:
    """Результат одного кроку відповідним розбірником netctl."""
    if parser == "bt":
        return bt.parse_result(code, out)
    if parser == "wpa":
        return wpa.parse_result(code, out, secrets)
    return nm.parse_nm_result(code, out, secrets)


def run_steps(run: Runner, action: Action) -> Result:
    """Виконує кроки по черзі (без захисту), зупиняється на першій помилці → Result останнього кроку."""
    res = Result(True, _T("Готово"))
    for step in action.steps:
        code, out = run_cmd(run, step, action.sudo)
        res = parse_step(
            action.parser, code, out, step.secrets if isinstance(step, Cmd) else ()
        )
        if not res.ok:
            return res
    return res


def saved_wifi_uuid(saved: list[SavedConn], ssid: str) -> str:
    """UUID збереженого Wi-Fi-підключення з такою назвою ("" — немає)."""
    for c in saved:
        if c.kind == "wifi" and c.name == ssid and c.name != nm.HOTSPOT_CON_NAME:
            return c.uuid
    return ""


def plan_wifi_connect(
    snap: Snapshot,
    ssid: str,
    password: str | None,
    hidden: bool = False,
    ifname: str = "",
) -> Action:
    """Підключення до Wi-Fi: збережене підключення без нового пароля → `con up`, інакше `dev wifi connect`."""
    caps = snap.caps
    title = _TF("Підключення до «{0}»", ssid)
    if caps.backend == "wpa":
        iface = caps.wpa_iface
        return Action(
            title,
            [wpa.build_connect(ssid, iface, password, hidden)],
            safe.Op("wifi_connect", device=iface),
            parser="wpa",
        )
    uuid = saved_wifi_uuid(snap.saved, ssid)
    if uuid and not password:
        # `con up` збереженого профілю може піднятись на будь-якому адаптері — ризик рахуємо без пристрою
        return Action(title, [nm.build_connection_up(uuid)], safe.Op("wifi_connect"))
    step = nm.build_wifi_connect(ssid, password, ifname or None, hidden)
    return Action(title, [step], safe.Op("wifi_connect", device=ifname))


def plan_ipv4(
    uuid: str,
    name: str,
    device: str,
    manual: bool,
    address: str = "",
    prefix: int = 24,
    gateway: str = "",
    dns: list[str] | None = None,
) -> Action:
    """Зміна IPv4 підключення (DHCP або вручну) + reapply, якщо підключення активне на пристрої device."""
    step = (
        nm.build_ipv4_manual(uuid, address, prefix, gateway, dns or [])
        if manual
        else nm.build_ipv4_dhcp(uuid)
    )
    steps: list[str | Cmd] = [step]
    if device:
        steps.append(nm.build_reapply(device, uuid))
    return Action(
        _TF("Параметри IP: {0}", name), steps, safe.Op("ip_change", uuid=uuid)
    )


def plan_priority(order: list[str], active: dict[str, str]) -> Action:
    """Новий порядок підключень (UUID від найпріоритетнішого); active — {uuid: пристрій}."""
    return Action(
        _T("Зміна пріоритету підключень"),
        list(nm.build_priority(order, active)),
        safe.Op("priority", uuids=tuple(order)),
    )


def priority_conns(saved: list[SavedConn]) -> list[SavedConn]:
    """Підключення для списку пріоритетів у поточному порядку: менша метрика → вища позиція,
    без метрики — за autoconnect-priority (більше → вище)."""
    use = [
        c
        for c in saved
        if c.kind in ("ethernet", "wifi", "gsm", "cdma", "bluetooth")
        and c.name != nm.HOTSPOT_CON_NAME
    ]
    return sorted(
        use,
        key=lambda c: (
            c.route_metric if c.route_metric is not None else NO_METRIC,
            -c.priority,
        ),
    )


def active_by_uuid(caps: Capabilities) -> dict[str, str]:
    return {uuid: dev for dev, uuid in caps.active_conns.items()}


def hotspot_device(snap: Snapshot) -> tuple[str, str]:
    """(пристрій, UUID) активної точки доступу EDT-Hotspot або ("", "")."""
    for d in snap.devices:
        if d.connection == nm.HOTSPOT_CON_NAME:
            return d.device, snap.caps.active_conns.get(d.device, "")
    return "", ""


def wifi_iface(snap: Snapshot) -> str:
    caps = snap.caps
    if caps.backend == "wpa":
        return caps.wpa_iface
    return caps.wifi_devices[0] if caps.wifi_devices else ""


def _clear(layout: QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget() if item is not None else None
        if w is not None:
            w.hide()
            w.deleteLater()


# ---------------------------------------------------------------- панель


class NetHost(Protocol):
    """Що панель бере від SSHFileManager."""

    ssh_client: object
    _sudo_pw_cache: str | None

    def log(self, text: str) -> None: ...

    def _get_sudo_password(self) -> str | None: ...


class NetworkPanel(QWidget):
    """Вкладка «Мережа і Bluetooth». host — SSHFileManager (ssh_client, connection_credentials, log,
    _get_sudo_password, _sudo_pw_cache). Хуки: on_connected / on_reconnected / on_disconnected / shutdown.
    inline=True — задачі виконуються синхронно (тести, офскрін-рендер); runner_factory(pw, is_root) і
    session_factory(pw, is_root) → opener() дозволяють підмінити виконавців."""

    def __init__(self, host: NetHost, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.inline = False
        self.runner_factory: Callable[[str | None, bool], Runner] = self._ssh_runner
        self.session_factory: Callable[[str | None, bool], Callable[[], Runner]] = (
            self._ssh_session_opener
        )
        self.snap: Snapshot | None = None
        self.flow: GuardFlow | None = None
        self._loading = False
        self._acting = ""
        self._dirty = True
        self._sudo_ok = (
            False  # пароль sudo вже перевірено validate_sudo() у цьому підключенні
        )
        self._bt_scanning = False
        self._order_orig: list[str] = []
        self._loaded_at = ""
        self._cur_uuid = ""
        self._build()
        theme_changed(self)
        settings.changed.connect(self._on_settings)
        self._show_state("disconnected")

    # ------------------------------------------------------------ каркас
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 16)
        outer.setSpacing(0)
        wrap = QHBoxLayout()
        wrap.addStretch(1)
        self.column = QWidget()
        self.column.setMaximumWidth(CONTENT_MAX_W)
        self.column.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        wrap.addWidget(self.column, 100)
        wrap.addStretch(1)
        outer.addLayout(wrap)
        outer.addStretch(1)
        col = QVBoxLayout(self.column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        col.addWidget(self._build_header())
        self.state = ""
        self.empty = EmptyState(
            FIF.WIFI,
            _T("Підключіться до пристрою"),
            _T(
                "Відкрийте SSH-сесію з платою, щоб керувати Wi-Fi, Ethernet і Bluetooth."
            ),
        )
        self.empty.setMinimumHeight(320)
        self.loading = self._build_loading()
        self.error = EmptyState(
            FIF.INFO, _T("Не вдалося отримати стан мережі"), "", _T("Повторити")
        )
        self.error.action_clicked.connect(self.refresh)
        self.error.setMinimumHeight(320)
        self.content = self._build_content()
        for w in (self.empty, self.loading, self.error, self.content):
            col.addWidget(w)

    def _build_header(self) -> QWidget:
        box = QFrame()
        box.setObjectName("netheader")
        self.header = box
        lay = QHBoxLayout(box)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        self.header_icon = QLabel()
        self.header_icon.setFixedSize(40, 40)
        lay.addWidget(self.header_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(
            set_font_px(
                SubtitleLabel(_T("Мережа і Bluetooth")),
                FONT_PX["subtitle"] + 2,
                QFont.Weight.DemiBold,
            )
        )
        self.header_sub = set_secondary(CaptionLabel(_T("Немає підключення")))
        texts.addWidget(self.header_sub)
        lay.addLayout(texts, 1)
        self.badge_backend = StatusBadge("", "neutral", dot=False)
        self.badge_session = StatusBadge("", "info")
        self.busy_ring = IndeterminateProgressRing(start=False)
        self.busy_ring.setFixedSize(20, 20)
        self.busy_ring.setStrokeWidth(2)
        self.busy_ring.hide()
        self.btn_refresh = PushButton(FIF.SYNC, _T("Оновити"))
        self.btn_refresh.clicked.connect(self.refresh)
        for w in (
            self.badge_backend,
            self.badge_session,
            self.busy_ring,
            self.btn_refresh,
        ):
            lay.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        self._style_header()
        return box

    def _style_header(self) -> None:
        t = theme.tok()
        self.header.setStyleSheet(
            f"QFrame#netheader {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        size = 40

        pm = QPixmap(QSize(size * 2, size * 2))
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor("accent_soft"))
        p.drawRoundedRect(QRectF(0, 0, size, size), RADIUS["lg"], RADIUS["lg"])
        FIF.GLOBE.icon(color=QColor(t["accent_text"])).paint(p, 10, 10, 20, 20)
        p.end()
        self.header_icon.setPixmap(pm)

    def _build_loading(self) -> QWidget:
        w = QWidget()
        w.setMinimumHeight(320)
        lay = QVBoxLayout(w)
        lay.addStretch(1)
        ring = IndeterminateProgressRing()
        ring.setFixedSize(40, 40)
        lay.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
        lbl = set_secondary(BodyLabel(_T("Отримую стан мережі плати…")))
        lay.addWidget(lbl, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)
        return w

    def _build_content(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.warn_card = SettingsCard()
        self.warn_row = self.warn_card.add_row(
            SettingRow(FIF.INFO, _T("Деякі функції недоступні"), "")
        )
        lay.addWidget(self.warn_card)
        nav = QHBoxLayout()
        self.nav = SegmentedWidget()
        for key, text, icon in PAGES:
            self.nav.addItem(key, _T(text), lambda k=key: self.show_page(k), icon)
        nav.addWidget(self.nav)
        nav.addStretch(1)
        self.status_label = set_secondary(CaptionLabel(""))
        nav.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(nav)
        self.page_by_key: dict[str, QWidget] = {}
        for key, build in (
            ("wifi", self._build_wifi),
            ("ethernet", self._build_ethernet),
            ("bluetooth", self._build_bluetooth),
            ("hotspot", self._build_hotspot),
        ):
            page = build()
            self.page_by_key[key] = page
            lay.addWidget(page)
        self.nav.setCurrentItem("wifi")
        self.show_page("wifi")
        return w

    def show_page(self, key: str) -> None:
        """Перемкнути підрозділ (сторінки в одному стовпці: прихована не займає місця, тож немає «хвоста»)."""
        for k, page in self.page_by_key.items():
            page.setVisible(k == key)
        self.nav.setCurrentItem(key)

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(10)
        return w, lay

    @staticmethod
    def _holder() -> tuple[QWidget, QVBoxLayout]:
        """Місце під картку зі списком, яку перебудовують при кожному оновленні."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        return w, lay

    @staticmethod
    def _fresh_card(holder: QVBoxLayout) -> SettingsCard:
        _clear(holder)
        card = SettingsCard()
        holder.addWidget(card)
        return card

    # ------------------------------------------------------------ Wi-Fi
    def _build_wifi(self) -> QWidget:
        page, lay = self._page()
        self.wifi_missing = EmptyState(FIF.WIFI, _T("Керування Wi-Fi недоступне"), "")
        lay.addWidget(self.wifi_missing)
        self.wifi_body = QWidget()
        body = QVBoxLayout(self.wifi_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        master = SettingsCard()
        self.wifi_toggle = master.add_row(ToggleRow(FIF.WIFI, "Wi-Fi", ""))
        self.wifi_toggle.toggled.connect(self.set_wifi_radio)
        body.addWidget(master)
        self.current_card = self._build_current_card()
        body.addWidget(self.current_card)
        self.scan_title = SectionTitle(_T("Доступні мережі"), "", _T("Сканувати"))
        self.scan_title.action.setIcon(FIF.SYNC)
        self.scan_title.action_clicked.connect(self.scan_wifi)
        body.addWidget(self.scan_title)
        self.scan_bar = IndeterminateProgressBar(start=False)
        self.scan_bar.hide()
        body.addWidget(self.scan_bar)
        self.ap_wrap, self.ap_rows = self._holder()
        body.addWidget(self.ap_wrap)
        body.addWidget(SectionTitle(_T("Збережені мережі")))
        self.saved_wrap, self.saved_rows = self._holder()
        body.addWidget(self.saved_wrap)
        lay.addWidget(self.wifi_body)
        return page

    def _build_current_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("netcurrent")
        grid = QGridLayout(card)
        grid.setContentsMargins(20, 16, 20, 16)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        self.cur_icon = QLabel()
        self.cur_icon.setFixedSize(40, 40)
        grid.addWidget(self.cur_icon, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.cur_ssid = set_font_px(
            StrongBodyLabel(""), FONT_PX["subtitle"], QFont.Weight.DemiBold
        )
        head.addWidget(self.cur_ssid)
        head.addWidget(StatusBadge(_T("Підключено"), "success"))
        head.addStretch(1)
        self.cur_ip_btn = PushButton(FIF.EDIT, _T("Параметри IP"))
        self.cur_off_btn = PushButton(FIF.CLOSE, _T("Відключитись"))
        head.addWidget(self.cur_ip_btn)
        head.addWidget(self.cur_off_btn)
        grid.addLayout(head, 0, 1)
        self.cur_sub = set_secondary(CaptionLabel(""))
        grid.addWidget(self.cur_sub, 1, 1)
        self.cur_facts = QGridLayout()
        self.cur_facts.setHorizontalSpacing(32)
        self.cur_facts.setVerticalSpacing(2)
        grid.addLayout(self.cur_facts, 2, 1)
        grid.setColumnStretch(1, 1)
        self.cur_ip_btn.clicked.connect(
            lambda: self._open_ip_dialog(self._cur_uuid, self.cur_ssid.text())
        )
        self.cur_off_btn.clicked.connect(self.disconnect_wifi)
        self._cur_uuid = ""
        return card

    def _style_current_card(self) -> None:
        t = theme.tok()
        self.current_card.setStyleSheet(
            f"QFrame#netcurrent {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-left: 3px solid {t['success']}; border-radius: {RADIUS['lg']}px; }}"
        )

    def _set_facts(self, facts: list[tuple[str, str]]) -> None:
        while self.cur_facts.count():
            item = self.cur_facts.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for i, (k, v) in enumerate(facts):
            self.cur_facts.addWidget(set_secondary(CaptionLabel(k)), 0, i)
            val = BodyLabel(v or "—")
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.cur_facts.addWidget(val, 1, i)
        self.cur_facts.setColumnStretch(len(facts), 1)

    def _render_wifi(self, snap: Snapshot) -> None:
        caps = snap.caps
        ok = bool(caps.backend) and bool(caps.wifi_devices or caps.wpa_iface)
        self.wifi_missing.setVisible(not ok)
        self.wifi_body.setVisible(ok)
        if not ok:
            hint = _T("На платі немає Wi-Fi-адаптера.") if caps.backend else ""
            network_only = [m for m in caps.missing() if "luetooth" not in m]
            self.wifi_missing.hint_label.setText(hint or "\n".join(network_only))
            self.wifi_missing.hint_label.show()
            return
        iface = wifi_iface(snap)
        blocked = snap.rfkill.get("wlan", RfkillState()).hard
        self.wifi_toggle.setChecked(snap.radio_on, silent=True)
        self.wifi_toggle.switch.setEnabled(caps.backend == "nm" and not blocked)
        desc = _TF("Адаптер {0}", iface)
        if blocked:
            desc += " · " + _T("заблоковано апаратним перемикачем")
        elif caps.backend == "wpa":
            desc += " · " + _T(
                "керування живленням радіо доступне лише з NetworkManager"
            )
        self.wifi_toggle.set_description(desc)
        self._render_current(snap)
        self._render_aps(snap)
        self._render_saved(snap)

    def _current_wifi(
        self, snap: Snapshot
    ) -> tuple[str, list[tuple[str, str]], str, WifiAP | None]:
        """(SSID, [(назва, значення)…], UUID, точка) поточного Wi-Fi-підключення; SSID "" — не підключено."""
        caps = snap.caps
        ap = next((a for a in snap.aps if a.in_use), None)
        if caps.backend == "wpa":
            st = snap.wpa_status
            if st.get("wpa_state") != "COMPLETED":
                return "", [], "", None
            ssid = st.get("ssid", "")
            ap = next((a for a in snap.aps if a.ssid == ssid), None)
            return (
                ssid,
                [
                    (_T("IP-адреса"), st.get("ip_address", "")),
                    ("BSSID", st.get("bssid", "")),
                    (_T("Безпека"), st.get("key_mgmt", "")),
                ],
                "",
                ap,
            )
        dev = next(
            (
                d
                for d in snap.devices
                if d.type == "wifi"
                and d.state.startswith("connected")
                and d.connection != nm.HOTSPOT_CON_NAME
            ),
            None,
        )
        if dev is None:
            return "", [], "", None
        facts = [
            (_T("IP-адреса"), ", ".join(dev.ip4)),
            (_T("Шлюз"), dev.gateway),
            ("DNS", ", ".join(dev.dns)),
            (_T("Інтерфейс"), dev.device),
        ]
        return dev.connection, facts, caps.active_conns.get(dev.device, ""), ap

    def _render_current(self, snap: Snapshot) -> None:
        ssid, facts, uuid, ap = self._current_wifi(snap)
        self.current_card.setVisible(bool(ssid))
        if not ssid:
            return
        self._cur_uuid = uuid
        self.cur_ssid.setText(ssid)
        self.cur_icon.setPixmap(
            signal_icon(ap.signal if ap else 100, bool(ap and ap.secured)).pixmap(
                32, 32
            )
        )
        parts = []
        if ap:
            parts += [
                ap.security or _T("Відкрита"),
                band_text(ap.freq_mhz),
                _TF("сигнал {0}%", ap.signal),
            ]
        if snap.caps.session_is_wifi and snap.caps.via_ssh:
            parts.append(_T("через цю мережу йде SSH-сесія"))
        self.cur_sub.setText(" · ".join(p for p in parts if p))
        self._set_facts(facts)
        self.cur_ip_btn.setVisible(bool(uuid))
        self._style_current_card()

    def _render_aps(self, snap: Snapshot) -> None:
        self.ap_card = self._fresh_card(self.ap_rows)
        current, _f, _u, _a = self._current_wifi(snap)
        aps = [a for a in snap.aps if not a.hidden and a.ssid != current]
        saved_names = {c.name for c in snap.saved if c.kind == "wifi"} | {
            n.ssid for n in snap.wpa_networks
        }
        self.scan_title.set_note(_TF("знайдено: {0}", len(aps)) if aps else "")
        if not snap.radio_on:
            self.ap_card.add_row(
                SettingRow(
                    FIF.WIFI,
                    _T("Wi-Fi вимкнено"),
                    _T("Увімкніть Wi-Fi, щоб побачити мережі"),
                )
            )
        elif not aps:
            hint = (
                _T("Натисніть «Сканувати», щоб шукати мережі")
                if not snap.scan_ok
                else _T("Поруч не знайдено жодної мережі")
            )
            self.ap_card.add_row(SettingRow(FIF.SEARCH, _T("Мереж не знайдено"), hint))
        for ap in aps:
            self.ap_card.add_row(self._ap_row(ap, ap.ssid in saved_names))
        hidden = SettingRow(
            FIF.ADD,
            _T("Прихована мережа"),
            _T("Підключитися до мережі, яка не транслює назву"),
        )
        btn = PushButton(_T("Додати…"))
        btn.clicked.connect(self._connect_hidden_dialog)
        hidden.add_control(btn)
        hidden.setEnabled(snap.radio_on)
        self.ap_card.add_row(hidden)

    def _ap_row(self, ap: WifiAP, saved: bool) -> SettingRow:
        parts = [ap.security or _T("Відкрита мережа"), band_text(ap.freq_mhz)]
        if ap.channel:
            parts.append(_TF("канал {0}", ap.channel))
        parts.append(f"{ap.signal}%")
        row = SettingRow(
            signal_icon(ap.signal, ap.secured),
            ap.ssid,
            " · ".join(p for p in parts if p),
        )
        if saved:
            row.add_control(StatusBadge(_T("Збережено"), "neutral", dot=False))
        btn = PushButton(_T("Підключитись"))
        btn.clicked.connect(lambda _=False, a=ap: self._on_ap_connect(a))
        row.add_control(btn)
        return row

    def _render_saved(self, snap: Snapshot) -> None:
        self.saved_card = self._fresh_card(self.saved_rows)
        rows = 0
        if snap.caps.backend == "nm":
            for c in snap.saved:
                if c.kind == "wifi" and c.name != nm.HOTSPOT_CON_NAME:
                    self.saved_card.add_row(
                        self._saved_row(c.name, c.autoconnect, c.uuid, None)
                    )
                    rows += 1
        else:
            for n in snap.wpa_networks:
                self.saved_card.add_row(self._saved_row(n.ssid, not n.disabled, "", n))
                rows += 1
        if not rows:
            self.saved_card.add_row(
                SettingRow(
                    FIF.SAVE,
                    _T("Немає збережених мереж"),
                    _T("Мережі з'являться тут після першого підключення"),
                )
            )

    def _saved_row(
        self, name: str, auto: bool, uuid: str, wpa_net: WpaNetwork | None
    ) -> SettingRow:
        desc = (
            _T("Підключатися автоматично") if auto else _T("Автопідключення вимкнено")
        )
        row = SettingRow(FIF.WIFI, name, desc)
        sw = SwitchButton()
        sw.setOnText(_T("Авто"))
        sw.setOffText(_T("Авто"))
        sw.setChecked(auto)
        sw.setToolTip(_T("Підключатися автоматично"))
        sw.checkedChanged.connect(
            lambda on, u=uuid, n=wpa_net, nm_=name: self.set_autoconnect(u, nm_, on, n)
        )
        row.add_control(sw)
        if uuid:
            ip = PushButton(FIF.EDIT, _T("IP"))
            ip.setToolTip(_T("Параметри IP"))
            ip.clicked.connect(
                lambda _=False, u=uuid, n=name: self._open_ip_dialog(u, n)
            )
            row.add_control(ip)
        forget = PushButton(_T("Забути"))
        forget.clicked.connect(
            lambda _=False, u=uuid, n=name, w=wpa_net: self.forget(u, n, w)
        )
        row.add_control(forget)
        return row

    # ------------------------------------------------------------ Ethernet і пріоритет
    def _build_ethernet(self) -> QWidget:
        page, lay = self._page()
        self.eth_missing = EmptyState(
            FIF.CONNECT,
            _T("Потрібен NetworkManager"),
            _T(
                "Ethernet-налаштування і пріоритети підключень доступні лише з "
                "NetworkManager (nmcli)."
            ),
        )
        lay.addWidget(self.eth_missing)
        self.eth_body = QWidget()
        body = QVBoxLayout(self.eth_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        body.addWidget(SectionTitle(_T("Дротові інтерфейси")))
        self.eth_wrap, self.eth_rows = self._holder()
        body.addWidget(self.eth_wrap)
        self.route_card = SettingsCard()
        self.route_row = self.route_card.add_row(
            SettingRow(FIF.GLOBE, _T("Маршрут в Інтернет"), "")
        )
        body.addWidget(self.route_card)
        body.addWidget(
            SectionTitle(
                _T("Пріоритет підключень"),
                _T("перетягніть рядки: вгорі — найвищий пріоритет"),
            )
        )
        body.addWidget(self._build_priority_card())
        lay.addWidget(self.eth_body)
        return page

    def _build_priority_card(self) -> QWidget:
        card = SettingsCard()
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(10)
        self.prio_list = QListWidget()
        self.prio_list.setItemDelegate(PriorityDelegate(self.prio_list))
        self.prio_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.prio_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.prio_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.prio_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.prio_list.setFrameShape(QFrame.Shape.NoFrame)
        self.prio_list.setMouseTracking(True)
        self.prio_list.setStyleSheet(
            "QListWidget { background: transparent; border: none; outline: none; }"
        )
        model = self.prio_list.model()
        assert model is not None
        model.rowsMoved.connect(self._on_order_changed)
        v.addWidget(self.prio_list)
        v.addWidget(
            caption_row(
                _T(
                    "Чим вище підключення, тим менша метрика маршруту: коли активні кілька "
                    "інтерфейсів, трафік іде через верхній. Порядок також визначає, до чого плата "
                    "підключиться першою після перезавантаження."
                )
            )
        )
        btns = QHBoxLayout()
        self.btn_eth_first = PushButton(FIF.CONNECT, _T("Ethernet в пріоритеті"))
        self.btn_eth_first.clicked.connect(self.preset_ethernet_first)
        self.btn_order_reset = TransparentPushButton(FIF.RETURN, _T("Скасувати зміни"))
        self.btn_order_reset.clicked.connect(
            lambda: self._fill_priority(self.snap) if self.snap else None
        )
        self.btn_order_apply = PrimaryPushButton(FIF.ACCEPT, _T("Застосувати"))
        self.btn_order_apply.clicked.connect(self.apply_priority)
        btns.addWidget(self.btn_eth_first)
        btns.addStretch(1)
        btns.addWidget(self.btn_order_reset)
        btns.addWidget(self.btn_order_apply)
        v.addLayout(btns)
        card.add_row(inner)
        return card

    def _render_ethernet(self, snap: Snapshot) -> None:
        caps = snap.caps
        ok = caps.backend == "nm"
        self.eth_missing.setVisible(not ok)
        self.eth_body.setVisible(ok)
        if not ok:
            return
        self.eth_card = self._fresh_card(self.eth_rows)
        eths = [d for d in snap.devices if d.type == "ethernet"]
        for d in eths:
            self.eth_card.add_row(self._eth_row(d, caps))
        if not eths:
            self.eth_card.add_row(
                SettingRow(FIF.CONNECT, _T("Дротових інтерфейсів немає"), "")
            )
        if caps.default_routes:
            best = min(
                caps.default_routes,
                key=lambda r: r.metric if r.metric is not None else 0,
            )
            text = _TF("Зараз трафік іде через {0}", best.dev)
            if best.gateway:
                text += " · " + _TF("шлюз {0}", best.gateway)
            if best.metric is not None:
                text += " · " + _TF("метрика {0}", best.metric)
        else:
            text = _T(
                "Маршруту за замовчуванням немає — плата не має виходу в Інтернет"
            )
        self.route_row.set_description(text)
        self._fill_priority(snap)

    def _eth_row(self, d: NmDevice, caps: Capabilities) -> SettingRow:
        connected = d.state.startswith("connected")
        parts = [d.connection or _T("немає профілю")]
        parts += d.ip4[:1]
        if d.speed_mbps:
            parts.append(_TF("{0} Мбіт/с", d.speed_mbps))
        if d.mac:
            parts.append(d.mac)
        row = SettingRow(FIF.CONNECT, d.device, " · ".join(parts))
        if caps.via_ssh and caps.session_iface == d.device:
            row.add_control(StatusBadge(_T("SSH-сесія"), "info", dot=False))
        kind = (
            "success"
            if connected
            else "warning"
            if "connecting" in d.state
            else "neutral"
        )
        state = (
            _T("Підключено")
            if connected
            else _T("Кабель не під'єднано")
            if d.state == "unavailable"
            else _T("Відключено")
        )
        row.add_control(StatusBadge(state, kind))
        uuid = caps.active_conns.get(d.device, "")
        if uuid:
            ip = PushButton(FIF.EDIT, _T("IP"))
            ip.setToolTip(_T("Параметри IP"))
            ip.clicked.connect(
                lambda _=False, u=uuid, n=d.connection: self._open_ip_dialog(u, n)
            )
            row.add_control(ip)
        return row

    def _fill_priority(self, snap: Snapshot) -> None:
        self.prio_list.clear()
        active = active_by_uuid(snap.caps)
        conns = priority_conns(snap.saved)
        for c in conns:
            item = QListWidgetItem(c.name)
            item.setData(Qt.ItemDataRole.UserRole, c)
            item.setData(Qt.ItemDataRole.UserRole + 1, active.get(c.uuid, ""))
            self.prio_list.addItem(item)
        self._order_orig = [c.uuid for c in conns]
        self.prio_list.setFixedHeight(max(1, len(conns)) * 56 + 4)
        self._on_order_changed()

    def _prio_items(self) -> list[QListWidgetItem]:
        items = (self.prio_list.item(i) for i in range(self.prio_list.count()))
        return [it for it in items if it is not None]

    def priority_order(self) -> list[str]:
        """UUID підключень у поточному (можливо, перетягнутому) порядку."""
        return [it.data(Qt.ItemDataRole.UserRole).uuid for it in self._prio_items()]

    def _on_order_changed(self, *_args: object) -> None:
        changed = self.priority_order() != self._order_orig
        self.btn_order_apply.setEnabled(changed)
        self.btn_order_reset.setEnabled(changed)
        viewport = self.prio_list.viewport()
        if viewport is not None:
            viewport.update()

    def preset_ethernet_first(self) -> None:
        """Пресет «Ethernet в пріоритеті»: Ethernet → Wi-Fi → решта (стабільно щодо поточного порядку)."""
        items = self._prio_items()
        order = nm.ethernet_first([it.data(Qt.ItemDataRole.UserRole) for it in items])
        by_uuid = {it.data(Qt.ItemDataRole.UserRole).uuid: it.clone() for it in items}
        self.prio_list.clear()
        for uuid in order:
            self.prio_list.addItem(by_uuid[uuid])
        self._on_order_changed()

    def apply_priority(self) -> None:
        if self.snap is None:
            return
        self.execute(
            plan_priority(self.priority_order(), active_by_uuid(self.snap.caps))
        )

    # ------------------------------------------------------------ Bluetooth
    def _build_bluetooth(self) -> QWidget:
        page, lay = self._page()
        self.bt_missing = EmptyState(FIF.BLUETOOTH, _T("Bluetooth недоступний"), "")
        lay.addWidget(self.bt_missing)
        self.bt_body = QWidget()
        body = QVBoxLayout(self.bt_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        card = SettingsCard()
        self.bt_power = card.add_row(ToggleRow(FIF.BLUETOOTH, "Bluetooth", ""))
        self.bt_power.toggled.connect(self.set_bt_power)
        self.bt_visible = card.add_row(
            ToggleRow(
                FIF.VIEW,
                _T("Видимість для інших пристроїв"),
                _T("Телефони й комп'ютери поруч зможуть знайти плату"),
            )
        )
        self.bt_visible.toggled.connect(self.set_bt_discoverable)
        body.addWidget(card)
        self.bt_title = SectionTitle(_T("Пристрої"), "", _T("Шукати пристрої"))
        self.bt_title.action.setIcon(FIF.SEARCH)
        self.bt_title.action_clicked.connect(self.scan_bluetooth)
        body.addWidget(self.bt_title)
        self.bt_scan_bar = IndeterminateProgressBar(start=False)
        self.bt_scan_bar.hide()
        body.addWidget(self.bt_scan_bar)
        self.bt_paired_wrap, self.bt_paired_rows = self._holder()
        body.addWidget(self.bt_paired_wrap)
        body.addWidget(SectionTitle(_T("Знайдені поруч")))
        self.bt_found_wrap, self.bt_found_rows = self._holder()
        body.addWidget(self.bt_found_wrap)
        body.addWidget(
            caption_row(
                _T(
                    "Пару створюється без PIN-коду (режим NoInputNoOutput): навушники, колонки, "
                    "геймпади. Клавіатури й пристрої з кодом підтвердження спаруйте в терміналі "
                    "командою bluetoothctl."
                )
            )
        )
        lay.addWidget(self.bt_body)
        return page

    def _render_bluetooth(self, snap: Snapshot) -> None:
        caps = snap.caps
        ok = caps.bluetooth_ok and snap.bt_adapter is not None
        self.bt_missing.setVisible(not ok)
        self.bt_body.setVisible(ok)
        if not ok:
            lines = [m for m in caps.missing() if "luetooth" in m] or [
                _T("Bluetooth-адаптер не знайдено")
            ]
            self.bt_missing.hint_label.setText("\n".join(lines))
            self.bt_missing.hint_label.show()
            return
        a = snap.bt_adapter
        assert a is not None
        self.bt_power.setChecked(a.powered, silent=True)
        self.bt_power.set_description(" · ".join(p for p in (a.name, a.address) if p))
        self.bt_visible.setChecked(a.discoverable, silent=True)
        self.bt_visible.setEnabled(a.powered)
        self.bt_title.action.setEnabled(a.powered and not self._bt_scanning)
        self.bt_paired_card = self._fresh_card(self.bt_paired_rows)
        self.bt_found_card = self._fresh_card(self.bt_found_rows)
        paired = sorted(
            (d for d in snap.bt_devices if d.paired),
            key=lambda d: (not d.connected, self._bt_name(d)),
        )
        found = sorted(
            (d for d in snap.bt_devices if not d.paired),
            key=lambda d: -(d.rssi if d.rssi is not None else -999),
        )
        for d in paired:
            self.bt_paired_card.add_row(self._bt_row(d, a.powered))
        if not paired:
            self.bt_paired_card.add_row(
                SettingRow(
                    FIF.BLUETOOTH,
                    _T("Немає спарених пристроїв"),
                    _T("Увімкніть пристрій у режим пари і натисніть «Шукати пристрої»"),
                )
            )
        for d in found:
            self.bt_found_card.add_row(self._bt_row(d, a.powered))
        if not found:
            self.bt_found_card.add_row(
                SettingRow(
                    FIF.SEARCH,
                    _T("Поки нічого не знайдено"),
                    _T("Пошук триває {0} с").replace("{0}", str(BT_SCAN_S)),
                )
            )

    @staticmethod
    def _bt_name(d: BtDevice) -> str:
        return d.alias or d.name or d.mac

    def _bt_row(self, d: BtDevice, powered: bool) -> SettingRow:
        parts = [d.mac]
        if d.rssi is not None:
            parts.append(_TF("сигнал {0} дБм", d.rssi))
        name = self._bt_name(d)
        row = SettingRow(bt_icon(d.icon), name, " · ".join(parts))
        if d.battery is not None:
            kind = "warning" if d.battery <= 20 else "neutral"
            row.add_control(
                StatusBadge(_TF("Батарея {0}%", d.battery), kind, dot=False)
            )
        if d.connected:
            row.add_control(StatusBadge(_T("Підключено"), "success"))
        elif d.paired:
            row.add_control(StatusBadge(_T("Спарено"), "neutral"))
        if not d.paired:
            main = PushButton(FIF.ADD, _T("Створити пару"))
            main.clicked.connect(lambda _=False, m=d.mac, n=name: self.bt_pair(m, n))
        elif d.connected:
            main = PushButton(_T("Відключити"))
            main.clicked.connect(
                lambda _=False, m=d.mac, n=name: self.bt_disconnect(m, n)
            )
        else:
            main = PushButton(_T("Підключити"))
            main.clicked.connect(lambda _=False, m=d.mac, n=name: self.bt_connect(m, n))
        main.setEnabled(powered)
        row.add_control(main)
        more = TransparentToolButton(FIF.MORE)
        more.setToolTip(_T("Інші дії"))
        more.clicked.connect(lambda _=False, dev=d, b=more: self._bt_menu(dev, b))
        more.setVisible(d.paired)
        row.add_control(more)
        return row

    def _bt_menu(self, d: BtDevice, anchor: QWidget) -> None:
        menu = RoundMenu(parent=self)
        name = self._bt_name(d)
        trust = MenuAction(
            FIF.ACCEPT,
            _T("Не довіряти") if d.trusted else _T("Довіряти (автопідключення)"),
        )
        trust.triggered.connect(lambda: self.bt_trust(d.mac, name, not d.trusted))
        remove = MenuAction(FIF.DELETE, _T("Видалити пристрій"))
        remove.triggered.connect(lambda: self.bt_remove(d.mac, name))
        menu.addAction(trust)
        menu.addAction(remove)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    # ------------------------------------------------------------ точка доступу
    def _build_hotspot(self) -> QWidget:
        page, lay = self._page()
        self.hs_missing = EmptyState(
            FIF.SHARE,
            _T("Точка доступу недоступна"),
            _T("Потрібні NetworkManager і Wi-Fi-адаптер."),
        )
        lay.addWidget(self.hs_missing)
        self.hs_body = QWidget()
        body = QVBoxLayout(self.hs_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        card = SettingsCard()
        self.hs_state = card.add_row(
            SettingRow(FIF.SHARE, _T("Точка доступу Wi-Fi"), "")
        )
        self.hs_badge = self.hs_state.add_control(
            StatusBadge(_T("Вимкнено"), "neutral")
        )
        self.hs_btn = self.hs_state.add_control(PrimaryPushButton(_T("Запустити")))
        self.hs_btn.clicked.connect(self.toggle_hotspot)
        self.hs_ssid = LineEdit()
        self.hs_ssid.setFixedWidth(260)
        self.hs_ssid.setPlaceholderText(_T("Назва мережі"))
        card.add_row(
            SettingRow(
                FIF.WIFI,
                _T("Назва мережі (SSID)"),
                _T("Як мережу побачать інші пристрої"),
                self.hs_ssid,
            )
        )
        self.hs_pass = PasswordLineEdit()
        self.hs_pass.setFixedWidth(260)
        self.hs_pass.setPlaceholderText(_T("8–63 символи"))
        card.add_row(
            SettingRow(
                FIF.FINGERPRINT,
                _T("Пароль"),
                _T("WPA2, щонайменше 8 символів"),
                self.hs_pass,
            )
        )
        self.hs_iface = ComboBox()
        self.hs_iface.setFixedWidth(260)
        card.add_row(
            SettingRow(
                FIF.IOT,
                _T("Адаптер"),
                _T("Через який Wi-Fi-адаптер роздавати"),
                self.hs_iface,
            )
        )
        body.addWidget(card)
        self.hs_note = caption_row("")
        body.addWidget(self.hs_note)
        self.hs_warn = caption_row("")
        self.hs_warn.setTextColor(
            QColor(theme.tok(False)["warning"]), QColor(theme.tok(True)["warning"])
        )
        body.addWidget(self.hs_warn)
        lay.addWidget(self.hs_body)
        return page

    def _render_hotspot(self, snap: Snapshot) -> None:
        caps = snap.caps
        ok = caps.backend == "nm" and bool(caps.wifi_devices)
        self.hs_missing.setVisible(not ok)
        self.hs_body.setVisible(ok)
        if not ok:
            return
        dev, _uuid = hotspot_device(snap)
        current = self.hs_iface.currentText()
        self.hs_iface.clear()
        self.hs_iface.addItems(caps.wifi_devices)
        if current in caps.wifi_devices:
            self.hs_iface.setCurrentText(current)
        if not self.hs_ssid.text():
            self.hs_ssid.setText(f"{snap.hostname or 'EDT'}-hotspot"[:32])
        self.hs_badge.set(
            _TF("Працює на {0}", dev) if dev else _T("Вимкнено"),
            "success" if dev else "neutral",
        )
        self.hs_btn.setText(_T("Зупинити") if dev else _T("Запустити"))
        for w in (self.hs_ssid, self.hs_pass, self.hs_iface):
            w.setEnabled(not dev)
        note = _T(
            "Поки точка доступу працює, адаптер не підключається до інших Wi-Fi-мереж."
        )
        self.hs_note.setText(note)
        risky = caps.via_ssh and caps.session_is_wifi
        self.hs_warn.setVisible(risky)
        self.hs_warn.setText(
            _TF(
                "Увага: SSH-сесія йде через {0} — запуск розірве її; зміни буде застосовано "
                "із захистом і автоматичним відкатом.",
                caps.session_iface,
            )
            if risky
            else ""
        )

    # ------------------------------------------------------------ стани / рендер
    def _show_state(self, state: str) -> None:
        """disconnected | loading | error | content."""
        self.state = state
        self.empty.setVisible(state == "disconnected")
        self.loading.setVisible(state == "loading")
        self.error.setVisible(state == "error")
        self.content.setVisible(state == "content")
        connected = state != "disconnected"
        self.btn_refresh.setEnabled(connected)
        for b in (self.badge_backend, self.badge_session):
            b.setVisible(connected and self.snap is not None)

    def render_snapshot(self) -> None:
        """Перемалювати все з self.snap (після завантаження або зміни теми)."""
        snap = self.snap
        if snap is None:
            return
        caps = snap.caps
        user = getattr(self.host, "connected_user", "") or ""
        self.header_sub.setText(
            " · ".join(p for p in (snap.hostname, user, self._loaded_at) if p)
        )
        backend = {"nm": "NetworkManager", "wpa": "wpa_supplicant"}.get(
            caps.backend, _T("Немає менеджера мережі")
        )
        if caps.backend == "nm" and caps.nm_version:
            backend += " " + ".".join(str(x) for x in caps.nm_version[:2])
        self.badge_backend.set(backend, "neutral" if caps.backend else "warning")
        if caps.via_ssh:
            self.badge_session.set(
                _TF("SSH через {0}", caps.session_iface)
                if caps.session_iface
                else _T("SSH: інтерфейс невідомий"),
                "info" if caps.session_iface else "warning",
            )
        else:
            self.badge_session.set(_T("Локальний сеанс"), "neutral")
        missing = caps.missing()
        self.warn_card.setVisible(bool(missing) and bool(caps.backend))
        self.warn_row.set_description("\n".join(missing))
        self._render_wifi(snap)
        self._render_ethernet(snap)
        self._render_bluetooth(snap)
        self._render_hotspot(snap)
        self._show_state("content")
        self.show_page(self.nav.currentRouteKey() or "wifi")

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._style_header()
            self.render_snapshot()

    # ------------------------------------------------------------ підключення / хуки
    def _connected(self) -> bool:
        return bool(getattr(self.host, "ssh_client", None)) and not getattr(
            self.host, "_connection_loss_handled", False
        )

    def on_connected(self) -> None:
        self._dirty = True
        self._sudo_ok = False
        if self.isVisible():
            self.refresh()

    def on_reconnected(self) -> None:
        self.on_connected()

    def on_disconnected(self) -> None:
        self.snap = None
        self._dirty = True
        self._sudo_ok = False
        self._set_busy("")
        self._show_state("disconnected")
        self.header_sub.setText(_T("Немає підключення"))

    def shutdown(self) -> None:
        """Закриття вкладки: незавершений захищений процес живе далі (діалог і власні з'єднання), але вже без
        зворотних викликів у панель; якщо рішення не буде — плата відкотить зміни сама."""
        flow, self.flow = self.flow, None
        if flow is not None and not sip.isdeleted(flow):
            flow.finished.disconnect()
            if not flow.result:
                self._log(
                    _T(
                        "[МЕРЕЖА] Зміни мережі ще не підтверджено — якщо їх не залишити, плата відкотить "
                        "їх автоматично"
                    )
                )
        wait_tasks(self)

    def showEvent(self, e: object) -> None:
        super().showEvent(e)  # type: ignore[arg-type]
        if self._dirty and self._connected():
            self.refresh()

    # ------------------------------------------------------------ виконавці
    def _ssh_runner(self, sudo_password: str | None, is_root: bool) -> Runner:
        return SshRunner(self.host.ssh_client, sudo_password, is_root)

    def _ssh_session_opener(
        self, sudo_password: str | None, is_root: bool
    ) -> Callable[[], Runner]:
        """Готує відкриття НОВОГО SSH-з'єднання з тими ж обліковими даними (викликається у робочому потоці)."""
        from . import ssh_connect

        creds = dict(getattr(self.host, "connection_credentials", None) or {})

        def opener() -> Runner:
            if not creds:
                raise NetctlError(_T("Немає даних для повторного підключення"))
            client = ssh_connect.connect(
                creds, creds.get("jump"), timeout=NEW_SESSION_TIMEOUT_S
            )
            return SshRunner(
                client, sudo_password, is_root, timeout=NEW_SESSION_CMD_TIMEOUT_S
            )

        return opener

    @staticmethod
    def _close_runner(r: Runner) -> None:
        client = getattr(r, "client", None)
        if client is not None:
            client.close()

    def _sudo(self) -> tuple[bool, str | None]:
        """(можна продовжувати, пароль sudo). root або NOPASSWD → пароль не потрібен."""
        snap = self.snap
        if snap is not None and (snap.caps.is_root or snap.nopasswd):
            return True, None
        pw = self.host._get_sudo_password()
        return pw is not None, pw

    def _is_root(self) -> bool:
        return bool(self.snap and self.snap.caps.is_root)

    def _set_busy(self, text: str) -> None:
        self._acting = text
        busy = bool(text) or self._loading
        self.busy_ring.setVisible(busy)
        if busy:
            self.busy_ring.start()
        else:
            self.busy_ring.stop()
        self.status_label.setText(
            text or (_TF("Оновлено о {0}", self._loaded_at) if self._loaded_at else "")
        )

    # ------------------------------------------------------------ завантаження
    def refresh(self) -> None:
        """Перечитати стан мережі плати у фоні."""
        if not self._connected() or self._loading:
            return
        self._loading = True
        self._dirty = False
        if self.snap is None:
            self._show_state("loading")
        self._set_busy(self._acting)
        run = self.runner_factory(None, self._is_root())
        nopw = getattr(run, "validate_sudo", None)
        start_task(
            self,
            lambda: load_snapshot(run, nopw),
            self._on_loaded,
            self._on_load_failed,
            self.inline,
        )

    def _on_loaded(self, snap: object) -> None:
        self._loading = False
        assert isinstance(snap, Snapshot)
        self.snap = snap
        self._loaded_at = time.strftime("%H:%M")
        self.render_snapshot()
        self._set_busy(self._acting)

    def _on_load_failed(self, message: str) -> None:
        self._loading = False
        self._set_busy(self._acting)
        if self.snap is None:
            self.error.hint_label.setText(message)
            self.error.hint_label.show()
            self._show_state("error")
        else:
            self._toast(False, _T("Не вдалося оновити стан мережі"), message)

    # ------------------------------------------------------------ виконання дій
    def execute(self, action: Action) -> None:
        """Виконати дію: (sudo) → probe + safe.risk → попередження/захищене застосування або пряме виконання."""
        if self.snap is None or not self._connected():
            return
        if self._acting or self.flow is not None and not self.flow.result:
            self._toast(False, _T("Зачекайте"), _T("Попередня операція ще виконується"))
            self._resync_controls()
            return
        pw: str | None = None
        if action.sudo:
            go, pw = self._sudo()
            if not go:
                self._resync_controls()
                return
        self._set_busy(action.title + "…")
        self._log(_TF("[МЕРЕЖА] {0}", action.title))
        run = self.runner_factory(pw, self._is_root())
        check = action.sudo and pw is not None and not self._sudo_ok

        def job() -> object:
            if check and not run.validate_sudo():  # type: ignore[attr-defined]
                return _SUDO_DENIED
            if action.op is None:
                return None
            return classify(run, action)

        start_task(
            self,
            job,
            lambda res: self._after_risk(action, run, pw, check, res),
            self._on_action_failed,
            self.inline,
        )

    def _after_risk(
        self, action: Action, run: Runner, pw: str | None, checked: bool, res: object
    ) -> None:
        if res is _SUDO_DENIED:
            self.host._sudo_pw_cache = None
            self._sudo_ok = False
            self._on_action_failed(_T("Невірний пароль sudo"))
            return
        if checked:
            self._sudo_ok = True
        if res is None:
            self._run_direct(action, run)
            return
        caps, risk = cast(tuple[Capabilities, safe.Risk], res)
        if risk.reboot and not self._confirm(
            _T("Після перезавантаження плата може стати недоступною"),
            _T(
                "Без цього профілю (або без автопідключення) плата після перезавантаження може не підключитися до "
                "мережі, і доступ по SSH буде втрачено. Продовжити?"
            ),
        ):
            self._cancel_action()
            return
        if not risk.session:
            self._run_direct(action, run)
            return
        if action.parser == "bt":
            if self._confirm(
                _T("Зміна може розірвати SSH-сесію"),
                _T(
                    "SSH-сесія йде через цей інтерфейс, а автоматичного відкату для цієї дії немає. "
                    "Продовжити?"
                ),
            ):
                self._run_direct(action, run)
            else:
                self._cancel_action()
            return
        self._run_guarded(action, caps, run, pw)

    def _cancel_action(self) -> None:
        self._set_busy("")
        self._resync_controls()

    def _resync_controls(self) -> None:
        """Повернути перемикачі до фактичного стану після відмови/скасування (інакше перемикач лишився б зміненим)."""
        if self.snap is not None:
            self.render_snapshot()

    def _run_direct(self, action: Action, run: Runner) -> None:
        start_task(
            self,
            lambda: run_steps(run, action),
            lambda r: self._on_direct_done(action, r),
            self._on_action_failed,
            self.inline,
        )

    def _on_direct_done(self, action: Action, res: object) -> None:
        assert isinstance(res, Result)
        self._set_busy("")
        self._log(
            _TF("[УСПІХ] {0}: {1}", action.title, res.message)
            if res.ok
            else _TF("[ПОМИЛКА] {0}: {1}", action.title, res.message)
        )
        self._toast(res.ok, action.title, res.message if not res.ok else _T("Готово"))
        self.refresh()

    def _on_action_failed(self, message: str) -> None:
        self._set_busy("")
        self._log(_TF("[ПОМИЛКА] {0}", message))
        self._toast(False, _T("Операцію не виконано"), message)
        self._resync_controls()

    def _run_guarded(
        self, action: Action, caps: Capabilities, run: Runner, pw: str | None
    ) -> None:
        try:
            g = safe.build_guarded(
                action.steps,
                backend=caps.backend,
                ifname=caps.wpa_iface if caps.backend == "wpa" else None,
                checkpoint=caps.checkpoint_ok,
            )
        except NetctlError as e:
            self._on_action_failed(str(e))
            return
        self._log(
            _TF(
                "[МЕРЕЖА] {0}: захищене застосування з автоматичним відкатом",
                action.title,
            )
        )
        flow = GuardFlow(
            self.window(),
            g,
            action.title,
            run,
            self.session_factory(pw, caps.is_root),
            self._close_runner,
            inline=self.inline,
        )
        flow.finished.connect(
            lambda result, msg: self._on_guard_finished(action, result, msg)
        )
        self.flow = flow
        flow.start()

    def _on_guard_finished(self, action: Action, result: str, message: str) -> None:
        if sip.isdeleted(self):
            return
        self.flow = None
        self._set_busy("")
        ok = result == "confirmed"
        title = {
            "confirmed": _T("Зміни застосовано"),
            "reverted": _T("Відкат виконано"),
        }.get(result, _T("Зміни не застосовано"))
        self._log(
            _TF("[УСПІХ] {0}: {1}", action.title, message)
            if ok
            else _TF("[МЕРЕЖА] {0}: {1}", action.title, message)
        )
        self._notify(
            title, f"{action.title}. {message}", "success" if ok else "warning"
        )
        self.refresh()

    # ------------------------------------------------------------ Wi-Fi дії
    def set_wifi_radio(self, on: bool) -> None:
        if on:
            self.execute(
                Action(
                    _T("Увімкнення Wi-Fi"),
                    [nm.build_radio_set(True)],
                    safe.Op("wifi_radio_on"),
                )
            )
        else:
            self.execute(
                Action(
                    _T("Вимкнення Wi-Fi"),
                    [nm.build_radio_set(False)],
                    safe.Op("wifi_radio_off"),
                )
            )

    def scan_wifi(self, sudo: bool = False) -> None:
        """Сканування Wi-Fi: спершу без sudo (зазвичай дозволено), якщо відмовлено — повтор із sudo."""
        snap = self.snap
        if snap is None or not snap.radio_on:
            return
        pw: str | None = None
        if sudo:
            go, pw = self._sudo()
            if not go:
                return
        run = self.runner_factory(pw, self._is_root())
        caps = snap.caps
        self.scan_bar.show()
        self.scan_bar.start()
        self.scan_title.action.setEnabled(False)

        def job() -> object:
            if caps.backend == "wpa":
                return 0, wpa.parse_scan_results(
                    run(wpa.build_scan(caps.wpa_iface), False)[1]
                )
            code, out = run(nm.build_wifi_scan(), sudo)
            return code, nm.parse_wifi_scan(out) if code == 0 else []

        start_task(
            self,
            job,
            lambda res: self._on_scanned(res, sudo),
            self._on_scan_failed,
            self.inline,
        )

    def _on_scanned(self, res: object, sudo: bool) -> None:
        code, aps = cast(tuple[int, list[WifiAP]], res)
        self._stop_scan_ui()
        if code != 0 and not sudo:
            self.scan_wifi(sudo=True)
            return
        if self.snap is not None:
            self.snap.aps = aps
            self.snap.scan_ok = code == 0
            self._render_aps(self.snap)
            self._render_current(self.snap)

    def _on_scan_failed(self, message: str) -> None:
        self._stop_scan_ui()
        self._toast(False, _T("Сканування не вдалося"), message)

    def _stop_scan_ui(self) -> None:
        self.scan_bar.stop()
        self.scan_bar.hide()
        self.scan_title.action.setEnabled(True)

    def _on_ap_connect(self, ap: WifiAP) -> None:
        snap = self.snap
        if snap is None:
            return
        known = saved_wifi_uuid(snap.saved, ap.ssid) or any(
            n.ssid == ap.ssid for n in snap.wpa_networks
        )
        if known and snap.caps.backend == "nm" or not ap.secured:
            self.connect_wifi(ap.ssid, None)
            return
        dlg = WifiConnectDialog(self.window(), ap.ssid, ap.secured)
        accepted, password = bool(dlg.exec()), dlg.password()
        dlg.deleteLater()
        if accepted:
            self.connect_wifi(ap.ssid, password or None)

    def _connect_hidden_dialog(self) -> None:
        dlg = WifiConnectDialog(self.window(), "", True, hidden=True)
        accepted, ssid, password = bool(dlg.exec()), dlg.ssid(), dlg.password()
        dlg.deleteLater()
        if accepted:
            self.connect_wifi(ssid, password or None, hidden=True)

    def connect_wifi(
        self, ssid: str, password: str | None, hidden: bool = False
    ) -> None:
        """Підключитись до мережі (пароль іде через stdin, у журнал не потрапляє)."""
        if self.snap is None:
            return
        try:
            iface = wifi_iface(self.snap)
            action = plan_wifi_connect(
                self.snap, ssid, password, hidden, check_ifname(iface) if iface else ""
            )
        except NetctlError as e:
            self._toast(False, _T("Некоректні дані"), str(e))
            return
        self.execute(action)

    def disconnect_wifi(self) -> None:
        snap = self.snap
        if snap is None:
            return
        caps = snap.caps
        if caps.backend == "wpa":
            iface = caps.wpa_iface
            action = Action(
                _T("Відключення від Wi-Fi"),
                [wpa.build_disconnect(iface)],
                safe.Op("disconnect", device=iface),
                parser="wpa",
            )
        else:
            dev = next(
                (
                    d.device
                    for d in snap.devices
                    if d.type == "wifi" and d.state.startswith("connected")
                ),
                "",
            )
            if not dev:
                return
            action = Action(
                _T("Відключення від Wi-Fi"),
                [nm.build_disconnect(dev)],
                safe.Op("disconnect", device=dev),
            )
        self.execute(action)

    def forget(self, uuid: str, name: str, wpa_net: WpaNetwork | None = None) -> None:
        if not self._confirm(
            _TF("Забути мережу «{0}»?", name),
            _T("Збережений пароль і налаштування буде видалено."),
        ):
            return
        if wpa_net is not None and self.snap is not None:
            iface = self.snap.caps.wpa_iface
            action = Action(
                _TF("Забути «{0}»", name),
                [wpa.build_remove(wpa_net.id, iface)],
                safe.Op("forget"),
                parser="wpa",
            )
        else:
            action = Action(
                _TF("Забути «{0}»", name),
                [nm.build_forget(uuid)],
                safe.Op("forget", uuid=uuid),
            )
        self.execute(action)

    def set_autoconnect(
        self, uuid: str, name: str, on: bool, wpa_net: WpaNetwork | None = None
    ) -> None:
        title = _TF(
            "Автопідключення «{0}»: {1}", name, _T("увімк.") if on else _T("вимк.")
        )
        if wpa_net is not None and self.snap is not None:
            iface = self.snap.caps.wpa_iface
            # disable_network для поточної мережі одразу розриває з'єднання — тому це «disconnect», а не autoconnect
            op = (
                safe.Op("disconnect", device=iface)
                if wpa_net.current and not on
                else safe.Op("autoconnect", enable=on)
            )
            action = Action(
                title, [wpa.build_enable(wpa_net.id, on, iface)], op, parser="wpa"
            )
        else:
            action = Action(
                title,
                [nm.build_autoconnect(uuid, on)],
                safe.Op("autoconnect", uuid=uuid, enable=on),
            )
        self.execute(action)

    def _open_ip_dialog(self, uuid: str, name: str) -> None:
        if not uuid or self.snap is None:
            return
        run = self.runner_factory(None, self._is_root())
        self._set_busy(_T("Читаю параметри IP…"))
        start_task(
            self,
            lambda: nm.parse_conn_ipv4(run(nm.build_conn_ipv4(uuid), False)[1]),
            lambda cfg: self._show_ip_dialog(uuid, name, cfg),
            self._on_action_failed,
            self.inline,
        )

    def _show_ip_dialog(self, uuid: str, name: str, cfg: object) -> None:
        self._set_busy("")
        if self.snap is None:
            return
        dlg = IpConfigDialog(self.window(), name, cast(Ipv4Config, cfg))
        accepted, manual = bool(dlg.exec()), dlg.is_manual()
        address, prefix, gateway, dns = dlg.values()
        dlg.deleteLater()
        if not accepted:
            return
        device = active_by_uuid(self.snap.caps).get(uuid, "")
        self.execute(
            plan_ipv4(uuid, name, device, manual, address, prefix, gateway, dns)
        )

    # ------------------------------------------------------------ точка доступу
    def toggle_hotspot(self) -> None:
        snap = self.snap
        if snap is None:
            return
        dev, uuid = hotspot_device(snap)
        if dev:
            self.execute(
                Action(
                    _T("Зупинка точки доступу"),
                    [nm.build_hotspot_stop(uuid or None)],
                    safe.Op("disconnect", device=dev),
                )
            )
            return
        iface = self.hs_iface.currentText()
        try:
            step = nm.build_hotspot_start(
                self.hs_ssid.text(), self.hs_pass.text(), iface or None
            )
        except NetctlError as e:
            self._toast(False, _T("Некоректні дані"), str(e))
            return
        self.execute(
            Action(
                _TF("Запуск точки доступу «{0}»", self.hs_ssid.text()),
                [step],
                safe.Op("hotspot_start", device=iface),
            )
        )

    # ------------------------------------------------------------ Bluetooth дії
    def set_bt_power(self, on: bool) -> None:
        self.execute(
            Action(
                _T("Увімкнення Bluetooth") if on else _T("Вимкнення Bluetooth"),
                [bt.build_power(on)],
                None if on else safe.Op("bluetooth"),
                sudo=on,
                parser="bt",
            )
        )

    def set_bt_discoverable(self, on: bool) -> None:
        self.execute(
            Action(
                _T("Видимість Bluetooth: увімк.")
                if on
                else _T("Видимість Bluetooth: вимк."),
                [bt.build_discoverable(on)],
                sudo=False,
                parser="bt",
            )
        )

    def bt_pair(self, mac: str, name: str) -> None:
        """Створити пару → довіряти → підключити (як «Додати пристрій» у Windows)."""
        self.execute(
            Action(
                _TF("Створення пари з «{0}»", name),
                [bt.build_pair(mac), bt.build_trust(mac, True), bt.build_connect(mac)],
                sudo=False,
                parser="bt",
            )
        )

    def bt_connect(self, mac: str, name: str) -> None:
        self.execute(
            Action(
                _TF("Підключення «{0}»", name),
                [bt.build_connect(mac)],
                sudo=False,
                parser="bt",
            )
        )

    def bt_disconnect(self, mac: str, name: str) -> None:
        self.execute(
            Action(
                _TF("Відключення «{0}»", name),
                [bt.build_disconnect(mac)],
                safe.Op("bluetooth"),
                sudo=False,
                parser="bt",
            )
        )

    def bt_trust(self, mac: str, name: str, on: bool) -> None:
        self.execute(
            Action(
                _TF("Довіра до «{0}»: {1}", name, _T("увімк.") if on else _T("вимк.")),
                [bt.build_trust(mac, on)],
                sudo=False,
                parser="bt",
            )
        )

    def bt_remove(self, mac: str, name: str) -> None:
        if self._confirm(
            _TF("Видалити «{0}»?", name),
            _T("Щоб підключити пристрій знову, доведеться створити пару."),
        ):
            self.execute(
                Action(
                    _TF("Видалення «{0}»", name),
                    [bt.build_remove(mac)],
                    safe.Op("bluetooth"),
                    sudo=False,
                    parser="bt",
                )
            )

    def scan_bluetooth(self) -> None:
        """Пошук пристроїв BT_SCAN_S секунд, потім повний список із прапорцями (без sudo)."""
        if self.snap is None or self._bt_scanning:
            return
        run = self.runner_factory(None, self._is_root())
        self._bt_scanning = True
        self.bt_title.action.setEnabled(False)
        self.bt_title.set_note(_TF("пошук… до {0} с", BT_SCAN_S))
        self.bt_scan_bar.show()
        self.bt_scan_bar.start()

        def job() -> object:
            run(bt.build_scan(BT_SCAN_S), False)
            return bt.parse_info_blocks(run(bt.build_devices_detailed(), False)[1])

        start_task(self, job, self._on_bt_scanned, self._on_bt_scan_failed, self.inline)

    def _on_bt_scanned(self, devices: object) -> None:
        self._stop_bt_scan_ui()
        if self.snap is not None:
            self.snap.bt_devices = list(devices)  # type: ignore[call-overload]
            self._render_bluetooth(self.snap)

    def _on_bt_scan_failed(self, message: str) -> None:
        self._stop_bt_scan_ui()
        self._toast(False, _T("Пошук Bluetooth не вдався"), message)

    def _stop_bt_scan_ui(self) -> None:
        self._bt_scanning = False
        self.bt_scan_bar.stop()
        self.bt_scan_bar.hide()
        self.bt_title.set_note("")
        self.bt_title.action.setEnabled(True)

    # ------------------------------------------------------------ дрібниці
    def _confirm(self, title: str, text: str) -> bool:
        box = MessageBox(title, text, self.window())
        box.yesButton.setText(_T("Продовжити"))
        box.cancelButton.setText(_T("Скасувати"))
        accepted = bool(box.exec())
        box.deleteLater()
        return accepted

    def _toast(self, ok: bool, title: str, text: str) -> None:
        fn = InfoBar.success if ok else InfoBar.error
        fn(
            title,
            text,
            duration=4000 if ok else 8000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self,
        )

    def _log(self, text: str) -> None:
        log = getattr(self.host, "log", None)
        if callable(log):
            log(text)

    def _notify(self, title: str, text: str, kind: str) -> None:
        """Центр сповіщень застосунку (Notifier найближчого предка) + спливаюче повідомлення в панелі."""
        self._toast(kind == "success", title, text)
        w = self.parent()
        while w is not None:
            notifier = getattr(w, "notifier", None)
            if notifier is not None and hasattr(notifier, "show_message"):
                notifier.show_message(title, text, kind)
                return
            w = w.parent()
