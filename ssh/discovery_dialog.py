"""Пошук пристроїв у локальній мережі для SSH-менеджера: ping/TCP-обхід підмережі (iot.netutils), mDNS (zeroconf),
виробник за MAC, перевірка SSH-портів — і додавання знайденої плати чи комп'ютера як SSH-профілю одним кліком.

Точка входу для інших частин застосунку (бічна панель профілів, палітра команд): open_discovery(parent)."""

import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    EditableComboBox,
    LineEdit,
    PrimaryPushButton,
    ProgressRing,
    PushButton,
    SearchLineEdit,
    StrongBodyLabel,
    SwitchButton,
    ToolTipFilter,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS, SPACE, tok
from core.ui import (
    EmptyState,
    SectionTitle,
    StatusBadge,
    copy_text,
    set_font_px,
    set_secondary,
    theme_changed,
)
from iot import netutils as nu
from iot.net_page import StreamJob
from iot.workers import MdnsBrowser

from . import profiles_io
from .profile_editor import ProfileEditorDialog

SSH_SERVICES = ("_ssh._tcp.local.", "_sftp-ssh._tcp.local.")
# ознаки (виробник, mDNS-ім'я, банер SSH), за якими вгадуємо типового користувача
PI_HINTS = ("raspberry", "raspbian", "raspberrypi")
ROOT_HINTS = (
    "rockchip",
    "luckfox",
    "allwinner",
    "amlogic",
    "sipeed",
    "buildroot",
    "openwrt",
    "dropbear",
)
UBUNTU_HINTS = ("ubuntu", "jetson", "nvidia")
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".localdomain", ".home.arpa")
SSH_CHECK_WORKERS = 32  # одночасних TCP-з'єднань під час перевірки SSH
SSH_CHECK_TIMEOUT_S = 0.6
MDNS_LINGER_MS = 2500  # скільки ще слухати mDNS після обходу (пізні відповіді)
MAX_EXTRA_PORTS = 4
DEFAULT_SSH_PORTS = "22"
FAST_RTT_MS = 20
SLOW_RTT_MS = 100
EMPTY_HINT_W = 560
ACTION_MIN_W = 184       # однакова ширина кнопок дій — значки копіювання стоять в один стовпчик
# zeroconf ще до ~3 с резолвить служби у фонових потоках (MdnsBrowser._resolve, timeout=3000) і шле added —
# зупинений браузер тримаємо живим трохи довше, щоб потік не звертався до знищеного QObject
MDNS_RELEASE_MS = 5000

# фонові потоки й зупинені mDNS-браузери живуть тут, доки не завершаться: вікно можуть закрити посеред пошуку
_JOBS: set = set()
_PARKED_MDNS: set = set()


# ================================================================ логіка без Qt (покрита тестами)
def merge_host(hosts: dict[str, dict], ip: str, fields: dict) -> dict:
    """Додати відомості про вузол до вже відомих (ключ — IP). Списки ports/services об'єднуються, а порожні
    значення не затирають наявні — так результати ping-обходу, ARP і mDNS зливаються в один запис."""
    h = hosts.setdefault(ip, {"ip": ip, "ports": [], "services": []})
    for key, value in fields.items():
        if key in ("ports", "services"):
            h[key] = sorted(set(h.get(key) or []) | set(value or []))
        elif value not in (None, "", [], {}):
            h[key] = value
        else:
            h.setdefault(key, value)
    return h


def mdns_fields(record: dict, targets: set[str] | frozenset[str] | None = None) -> list[tuple[str, dict]]:
    """Запис MdnsBrowser.added → [(ipv4, поля для merge_host)]. IPv6-адреси пропускаємо (SSH-профілі — за IPv4).
    Для адрес поза targets (їх не скануємо й SSH не перевіряємо) порт SSH зі служби mDNS лише підказка: ssh_hint_port
    замість ssh_port і позначка outside."""
    host = (record.get("host") or "").rstrip(".")
    stype = record.get("type") or ""
    fields: dict = {"mdns": host, "services": [stype] if stype else []}
    if stype in SSH_SERVICES and record.get("port"):
        fields["ssh_port"] = int(record["port"])
    out = []
    for address in record.get("addresses") or []:
        if address.count(".") != 3:
            continue
        item = dict(fields)
        if targets is not None and address not in targets:
            item["outside"] = True
            if "ssh_port" in item:
                item["ssh_hint_port"] = item.pop("ssh_port")
        out.append((address, item))
    return out


def short_host(name: str) -> str:
    """'raspberrypi.local' → 'raspberrypi'; звичайні DNS-імена лишаються як є."""
    name = (name or "").strip().rstrip(".")
    for suffix in LOCAL_SUFFIXES:
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return name


def device_kind(h: dict) -> str:
    """Тип пристрою: Raspberry Pi, ESP32, Linux / SSH… — за виробником, портами, mDNS-службами й банером SSH."""
    hay = " ".join(
        (
            h.get("vendor") or "",
            h.get("mdns") or "",
            h.get("name") or "",
            h.get("ssh_banner") or "",
        )
    )
    low = hay.lower()
    if any(k in low for k in PI_HINTS):
        return "Raspberry Pi"
    if "luckfox" in low:
        return "Luckfox"
    ports = list(h.get("ports") or []) + ([22] if h.get("ssh_port") else [])
    kind = nu.guess_kind(
        h.get("vendor", ""), ports, h.get("mdns") or h.get("name") or ""
    )
    if kind:
        return kind
    services = h.get("services") or []
    if "_workstation._tcp.local." in services:
        return "PC"
    if any(s in services for s in ("_ipp._tcp.local.", "_printer._tcp.local.")):
        return "printer"
    return ""


def guess_user(h: dict) -> str:
    """Типовий користувач плати: pi — Raspberry Pi, root — Luckfox/Rockchip/Buildroot, ubuntu — Jetson/Ubuntu,
    інакше порожньо (користувач впише сам)."""
    low = " ".join(
        (
            h.get("vendor") or "",
            h.get("mdns") or "",
            h.get("name") or "",
            h.get("ssh_banner") or "",
        )
    ).lower()
    if any(k in low for k in PI_HINTS):
        return "pi"
    if any(k in low for k in ROOT_HINTS):
        return "root"
    if any(k in low for k in UBUNTU_HINTS):
        return "ubuntu"
    return ""


def display_name(h: dict) -> str:
    """Людська назва вузла: mDNS-ім'я → зворотний DNS → тип пристрою → IP."""
    for candidate in (h.get("mdns"), h.get("name")):
        if candidate and short_host(candidate):
            return short_host(candidate)
    return device_kind(h) or h["ip"]


def find_profile(h: dict, profiles: dict[str, dict]) -> str:
    """Назва профілю, що вже веде на цей вузол (за IP, mDNS- чи DNS-іменем), або ''."""
    keys = {h["ip"].lower()}
    for candidate in (h.get("mdns"), h.get("name")):
        if candidate:
            keys.add(candidate.lower().rstrip("."))
            keys.add(short_host(candidate).lower())
    keys.discard("")
    for name, p in profiles.items():
        if (p.get("host") or "").strip().lower().rstrip(".") in keys:
            return name
    return ""


def suggest_name(h: dict, existing: Iterable[str]) -> str:
    """Унікальна назва нового профілю: 'raspberrypi', а якщо зайнята — 'raspberrypi (192.168.1.42)', далі з номером."""
    taken = set(existing)
    base = display_name(h)
    if base not in taken:
        return base
    with_ip = base if base == h["ip"] else f"{base} ({h['ip']})"
    if with_ip not in taken:
        return with_ip
    n = 2
    while f"{with_ip} {n}" in taken:
        n += 1
    return f"{with_ip} {n}"


def profile_preset(h: dict) -> dict:
    """Поля нового SSH-профілю для редактора: IP, порт SSH, вгаданий користувач і нотатка, звідки пристрій."""
    facts = [
        f
        for f in (h.get("mdns"), h.get("mac"), h.get("vendor"), h.get("ssh_banner"))
        if f
    ]
    notes = _T("Знайдено пошуком у мережі") + (
        ": " + " · ".join(facts) if facts else ""
    )
    return {
        "host": h["ip"],
        "port": int(h.get("ssh_port") or h.get("ssh_hint_port") or 22),
        "username": guess_user(h),
        "notes": notes,
    }


def rtt_kind(rtt_ms: float | None) -> str:
    """Вид бейджа затримки: швидкий відгук — нейтральний, повільний — попередження, дуже повільний — червоний."""
    if rtt_ms is None or rtt_ms < FAST_RTT_MS:
        return "neutral"
    return "warning" if rtt_ms < SLOW_RTT_MS else "danger"


def host_badges(h: dict, profile: str) -> list[tuple[str, str]]:
    """[(текст, вид StatusBadge)] для картки вузла. Колір — лише для важливого: SSH (зелений), уже в профілях
    (акцент), повільний відгук; тип пристрою й решта — нейтральні (тип і так видно з іконки)."""
    out = []
    port = h.get("ssh_port")
    if port:
        out.append(
            (_T("SSH відкритий") if port == 22 else _TF("SSH :{0}", port), "success")
        )
    elif h.get("ssh_checked"):
        out.append((_T("Без SSH"), "neutral"))
    elif h.get("outside"):
        out.append((_T("Поза діапазоном · SSH не перевірено"), "neutral"))
    kind = device_kind(h)
    if kind:
        out.append((kind, "neutral"))
    if profile:
        out.append((_T("Вже в профілях"), "accent"))
    if h.get("self"):
        out.append((_T("Цей ПК"), "neutral"))
    if h.get("rtt") is not None:
        out.append((_TF("{0:.0f} мс", h["rtt"]), rtt_kind(h["rtt"])))
    return out


def device_icon(h: dict) -> FIF:
    """Fluent-іконка за типом пристрою."""
    kind = device_kind(h).lower()
    if h.get("self"):
        return FIF.HOME
    table = (
        ("raspberry", FIF.LEAF),
        ("luckfox", FIF.LEAF),
        ("esp", FIF.IOT),
        ("camera", FIF.CAMERA),
        ("printer", FIF.PRINT),
        ("router", FIF.GLOBE),
        ("android", FIF.PHONE),
        ("smart home", FIF.HOME_FILL),
        ("home assistant", FIF.HOME_FILL),
        ("mqtt", FIF.MESSAGE),
        ("pc", FIF.APPLICATION),
        ("linux", FIF.COMMAND_PROMPT),
    )
    for key, icon in table:
        if key in kind:
            return icon
    return FIF.COMMAND_PROMPT if h.get("ssh_port") else FIF.WIFI


def sort_key(h: dict) -> tuple:
    """Спершу вузли з SSH, далі за IP (числово)."""
    try:
        ip = tuple(int(x) for x in h["ip"].split("."))
    except ValueError:
        ip = (999,)
    return (not h.get("ssh_port"), bool(h.get("self")), ip)


def parse_ssh_ports(text: str) -> list[int]:
    """'22, 2222' → [22, 2222]; порт 22 перевіряємо завжди. ValueError — для неправильних значень."""
    ports = nu.parse_ports(text) if (text or "").strip() else []
    ports = [22] + [p for p in ports if p != 22]
    if len(ports) > MAX_EXTRA_PORTS + 1:
        raise ValueError(_TF("не більше {0} додаткових портів", MAX_EXTRA_PORTS))
    return ports


def check_ssh(
    ips: list[str],
    ports: list[int],
    probe: Callable = nu.probe_port,
    on_result: Callable | None = None,
    on_progress: Callable | None = None,
    stop: Callable | None = None,
    workers: int = SSH_CHECK_WORKERS,
) -> dict[str, tuple[int | None, str]]:
    """Перевірити SSH-порти кожного вузла (перший відкритий порт зі списку). → {ip: (порт|None, банер)}.
    probe(host, port, timeout) → (відкритий?, банер) — як iot.netutils.probe_port."""

    def one(ip: str) -> tuple[str, int | None, str]:
        for port in ports:
            if stop and stop():
                break
            is_open, banner = probe(ip, port, SSH_CHECK_TIMEOUT_S)
            # на 22 банер може запізнитись — вважаємо SSH; інший порт — лише з банером «SSH-» (а не HTTP тощо)
            if is_open and (port == 22 or banner.startswith("SSH-")):
                return ip, port, banner if banner.startswith("SSH-") else ""
        return ip, None, ""

    out: dict[str, tuple[int | None, str]] = {}
    if not ips:
        return out
    with ThreadPoolExecutor(max_workers=min(workers, len(ips))) as ex:
        futures = [ex.submit(one, ip) for ip in ips]
        for done, fut in enumerate(as_completed(futures), 1):
            ip, port, banner = fut.result()
            out[ip] = (port, banner)
            if on_result:
                on_result(ip, port, banner)
            if on_progress:
                on_progress(done, len(ips))
            if stop and stop():
                for f in futures:
                    f.cancel()
                break
    return out


def run_scan(
    targets: list[str],
    ssh_ports: list[int],
    emit: Callable,
    progress: Callable,
    stopped: Callable,
    oui: nu.OuiDb | None = None,
    extra_ips: Callable[[], list[str]] = list,
    discover: Callable = nu.discover,
    probe: Callable = nu.probe_port,
) -> list[str]:
    """Робота фонового потоку: обхід підмережі (discover), потім перевірка SSH на знайдених вузлах і на вузлах,
    які встиг повідомити mDNS (extra_ips). Результати — через emit(("host", dict)) / emit(("ssh", ip, порт, банер))
    / emit(("phase", "ssh", кількість)). → список IP знайдених вузлів."""
    hosts = discover(
        targets,
        on_host=lambda h: emit(("host", h)),
        on_progress=progress,
        stop=stopped,
        oui=oui,
    )
    if stopped():
        return [h["ip"] for h in hosts]
    allowed = set(targets)
    ips = list(
        dict.fromkeys(
            [h["ip"] for h in hosts if not h.get("self")]
            + [ip for ip in extra_ips() if ip in allowed]
        )
    )
    emit(("phase", "ssh", len(ips)))
    check_ssh(
        ips,
        ssh_ports,
        probe=probe,
        on_result=lambda ip, port, banner: emit(("ssh", ip, port, banner)),
        on_progress=progress,
        stop=stopped,
    )
    return [h["ip"] for h in hosts]


# ================================================================ віджети
def _icon_tile(icon: FIF, size: int, fg: str, bg: str) -> QPixmap:
    """Квадратна плитка із заокругленням і тонованою Fluent-іконкою (як бейджі розділів)."""
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_qcolor(bg))
    p.drawRoundedRect(0, 0, size, size, RADIUS["lg"], RADIUS["lg"])
    pad = size // 4
    icon.icon(color=QColor(fg)).paint(p, pad, pad, size - 2 * pad, size - 2 * pad)
    p.end()
    return pm


def _qcolor(value: str) -> QColor:
    if not value.startswith("rgba("):
        return QColor(value)
    r, g, b, a = (part.strip() for part in value[5:-1].split(","))
    c = QColor(int(r), int(g), int(b))
    c.setAlphaF(float(a))
    return c


def _narrow_hint(state: EmptyState) -> None:
    """Підказка порожнього стану — вузьким центрованим абзацом, а не рядком на всю ширину вікна."""
    state.hint_label.setFixedWidth(EMPTY_HINT_W)
    # перенесений QLabel з вирівнюванням у layout недооцінює висоту — задаємо її явно
    state.hint_label.setMinimumHeight(state.hint_label.heightForWidth(EMPTY_HINT_W))
    state.layout().setAlignment(state.hint_label, Qt.AlignmentFlag.AlignHCenter)


class DeviceRow(QFrame):
    """Картка знайденого вузла: іконка типу, назва, IP · MAC · виробник, бейджі й дії праворуч."""

    add_clicked = pyqtSignal(str)
    connect_clicked = pyqtSignal(str)

    def __init__(self, ip: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.ip = ip
        self.host: dict = {"ip": ip}
        self.profile = ""
        self.setObjectName("devrow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(SPACE["lg"], SPACE["md"], SPACE["md"], SPACE["md"])
        lay.setSpacing(SPACE["md"] + 2)
        self.icon = QLabel()
        self.icon.setFixedSize(40, 40)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        self.title = set_font_px(
            StrongBodyLabel(""), FONT_PX["body_strong"], QFont.Weight.DemiBold
        )
        col.addWidget(self.title)
        self.meta = set_secondary(CaptionLabel(""))
        self.meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # довгий рядок (MAC · виробник · банер) переноситься, а не розпирає картку вшир
        self.meta.setWordWrap(True)
        self.meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.meta)
        self.badges = QHBoxLayout()
        self.badges.setSpacing(SPACE["xs"] + 2)
        self.badges.setContentsMargins(0, 3, 0, 0)
        col.addLayout(self.badges)
        lay.addLayout(col, 1)
        self.btn_copy = TransparentToolButton(FIF.COPY)
        self.btn_copy.setToolTip(_T("Копіювати IP"))
        self.btn_copy.installEventFilter(ToolTipFilter(self.btn_copy))
        self.btn_copy.clicked.connect(lambda: copy_text(self.ip))
        self.btn_connect = PushButton(FIF.CONNECT, _T("Підключитись"))
        self.btn_connect.clicked.connect(lambda: self.connect_clicked.emit(self.ip))
        self.btn_add = PrimaryPushButton(FIF.ADD, _T("Додати як профіль"))
        self.btn_add.setToolTip(_T("Додати як SSH-профіль"))
        self.btn_add.installEventFilter(ToolTipFilter(self.btn_add))
        self.btn_add.clicked.connect(lambda: self.add_clicked.emit(self.ip))
        # для вузла без SSH — та сама дія, але другорядною кнопкою: увага на пристроях, куди можна зайти
        self.btn_add_plain = PushButton(FIF.ADD, _T("Додати як профіль"))
        self.btn_add_plain.setToolTip(_T("SSH-порт не відповів — профіль можна додати й перевірити пізніше"))
        self.btn_add_plain.installEventFilter(ToolTipFilter(self.btn_add_plain))
        self.btn_add_plain.clicked.connect(lambda: self.add_clicked.emit(self.ip))
        self._badge_spec: list[tuple[str, str]] | None = None
        lay.addWidget(self.btn_copy, 0, Qt.AlignmentFlag.AlignVCenter)
        for b in (self.btn_connect, self.btn_add, self.btn_add_plain):
            b.setMinimumWidth(ACTION_MIN_W)
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        theme_changed(self)
        settings.changed.connect(self._restyle)
        self._restyle(force=True)

    def update_host(self, h: dict, profile: str) -> None:
        """Оновити вміст картки з об'єднаного запису вузла."""
        self.host, self.profile = h, profile
        self.title.setText(display_name(h))
        parts = [h["ip"]]
        if h.get("mdns") and short_host(h["mdns"]) != display_name(h):
            parts.append(h["mdns"])
        if h.get("mac"):
            parts.append(h["mac"].upper())
        if h.get("vendor"):
            parts.append(h["vendor"])
        if h.get("ssh_banner"):
            parts.append(h["ssh_banner"].removeprefix("SSH-2.0-").replace("_", " ", 1))
        self.meta.setText("  ·  ".join(parts))
        self.meta.setToolTip(
            "\n".join(
                parts
                + sorted(s.removesuffix(".local.") for s in h.get("services") or [])
            )
        )
        spec = host_badges(h, profile)
        if spec != self._badge_spec:
            self._badge_spec = spec
            while self.badges.count():
                widget = self.badges.takeAt(0).widget()
                if widget is not None:
                    widget.hide()          # до deleteLater старий бейдж інакше лишається видимим
                    widget.deleteLater()
            for text, kind in spec:
                self.badges.addWidget(StatusBadge(text, kind, dot=False))
            self.badges.addStretch(1)
        has_ssh = bool(h.get("ssh_port"))
        can_add = not profile and not h.get("self")
        self.btn_connect.setVisible(bool(profile))
        self.btn_add.setVisible(can_add and has_ssh)
        self.btn_add_plain.setVisible(can_add and not has_ssh)
        self._restyle(force=True)

    def _restyle(self, force: bool = False) -> None:
        if not theme_changed(self) and not force:
            return
        t = tok()
        kind = device_kind(self.host).lower()
        if self.host.get("ssh_port") and not self.host.get("self"):
            fg, bg = t["accent_text"], t["accent_soft"]
        elif "esp" in kind or "camera" in kind:
            fg, bg = t["info"], t["info_soft"]
        else:
            fg, bg = t["text_secondary"], t["surface_alt"]
        self.icon.setPixmap(_icon_tile(device_icon(self.host), 40, fg, bg))
        self.setStyleSheet(
            f"QFrame#devrow {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QFrame#devrow:hover {{ border: 1px solid {t['border_strong']}; }}"
            f"QFrame#devrow QLabel {{ background: transparent; border: none; }}"
        )


class DiscoveryDialog(QDialog):
    """Вікно «Пошук пристроїв у мережі». Сигнали: profile_added(назва) — профіль збережено;
    connect_requested(назва) — відкрити SSH-вкладку з цим профілем."""

    profile_added = pyqtSignal(str)
    connect_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("discovery")
        self.setWindowTitle(_T("Пошук пристроїв у мережі"))
        self.setMinimumSize(880, 540)
        self.resize(1060, 680)
        self.hosts: dict[str, dict] = {}
        self.rows: dict[str, DeviceRow] = {}
        self.profiles = profiles_io.load_profiles()
        self.job: StreamJob | None = None
        self.mdns: MdnsBrowser | None = None
        self._mdns_ips: list[str] = []
        self._mdns_lock = threading.Lock()
        self._oui: nu.OuiDb | None = None
        self._scanned = False
        self._phase = "sweep"
        self._started = 0.0
        self._running = False
        self._generation = 0            # номер сканування: запізнілі події попереднього ігноруються
        self._targets: frozenset[str] = frozenset()

        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["xl"], SPACE["xl"], SPACE["xl"], SPACE["lg"])
        root.setSpacing(SPACE["lg"])
        root.addLayout(self._build_header())
        root.addWidget(self._build_controls())
        root.addLayout(self._build_list_header())
        self.stack = QStackedWidget()
        self.empty = EmptyState(
            FIF.WIFI,
            _T("Знайдіть плати й комп'ютери поруч"),
            _T(
                "Натисніть «Сканувати» — перевіримо вибрану підмережу, mDNS і відкриті SSH-порти. "
                "Знайдений пристрій можна одразу додати як SSH-профіль."
            ),
            _T("Сканувати"),
        )
        self.empty.action_clicked.connect(self.toggle_scan)
        _narrow_hint(self.empty)
        self.nothing = EmptyState(
            FIF.SEARCH_MIRROR,
            _T("Нічого не знайдено"),
            _T(
                "Переконайтесь, що пристрій увімкнений і в тій самій підмережі, що й цей ПК. "
                "Брандмауер може блокувати ping — тоді допоможе SSH-порт або mDNS. "
                "Плату по USB-кабелю шукайте в її USB-мережі (напр. 172.32.0.0/24)."
            ),
            _T("Сканувати знову"),
        )
        self.nothing.action_clicked.connect(self.toggle_scan)
        _narrow_hint(self.nothing)
        self.list_host = QWidget()
        self.list_lay = QVBoxLayout(self.list_host)
        self.list_lay.setContentsMargins(0, 0, SPACE["xs"], 0)
        self.list_lay.setSpacing(SPACE["xs"] + 2)
        self.list_lay.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.list_host)
        for w in (self.empty, self.nothing, self.scroll):
            self.stack.addWidget(w)
        root.addWidget(self.stack, 1)
        root.addLayout(self._build_footer())

        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(150)
        self._relayout_timer.timeout.connect(self._relayout)
        self._fill_networks()
        self._set_running(False, _T("Готово до пошуку"))
        theme_changed(self)
        settings.changed.connect(self._restyle)
        self._restyle(force=True)

    # ------------------------------------------------------------ побудова
    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(SPACE["lg"] - 2)
        self.badge = QLabel()
        self.badge.setFixedSize(44, 44)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(
            set_font_px(
                StrongBodyLabel(_T("Пошук пристроїв у мережі")),
                FONT_PX["subtitle"] + 4,
                QFont.Weight.DemiBold,
            )
        )
        sub = set_secondary(
            CaptionLabel(
                _T(
                    "Raspberry Pi, Luckfox, Jetson, ПК з SSH — знайдіть у локальній мережі "
                    "та додайте як SSH-профіль одним кліком"
                )
            )
        )
        sub.setWordWrap(True)
        col.addWidget(sub)
        row.addLayout(col, 1)
        return row

    def _build_controls(self) -> QFrame:
        card = QFrame()
        card.setObjectName("dcard")
        self.controls_card = card
        lay = QVBoxLayout(card)
        lay.setContentsMargins(
            SPACE["lg"], SPACE["md"] + 2, SPACE["lg"], SPACE["md"] + 2
        )
        lay.setSpacing(SPACE["md"])
        row = QHBoxLayout()
        row.setSpacing(SPACE["sm"])
        row.addWidget(BodyLabel(_T("Мережа")))
        self.net_in = EditableComboBox()
        self.net_in.setMinimumWidth(210)
        self.net_in.setToolTip(
            _T("Підмережа (192.168.1.0/24), діапазон (192.168.1.10-60) або одна адреса")
        )
        row.addWidget(self.net_in)
        self.btn_refresh = TransparentToolButton(FIF.SYNC)
        self.btn_refresh.setToolTip(_T("Оновити список мереж ПК"))
        self.btn_refresh.installEventFilter(ToolTipFilter(self.btn_refresh))
        self.btn_refresh.clicked.connect(self._fill_networks)
        row.addWidget(self.btn_refresh)
        row.addSpacing(SPACE["md"])
        row.addWidget(BodyLabel(_T("SSH-порти")))
        self.ports_in = LineEdit()
        self.ports_in.setFixedWidth(120)
        self.ports_in.setText(settings.get("discovery_ssh_ports") or DEFAULT_SSH_PORTS)
        self.ports_in.setToolTip(
            _T("Порт 22 перевіряється завжди; через кому — додаткові, напр. 22, 2222")
        )
        row.addWidget(self.ports_in)
        row.addSpacing(SPACE["md"])
        row.addWidget(BodyLabel("mDNS"))
        self.mdns_sw = SwitchButton()
        self.mdns_sw.setOnText("")
        self.mdns_sw.setOffText("")
        mdns_on = settings.get("discovery_mdns")
        self.mdns_sw.setChecked(True if mdns_on is None else bool(mdns_on))
        self.mdns_sw.setToolTip(
            _T("Імена на кшталт raspberrypi.local і служби _ssh._tcp (zeroconf)")
        )
        row.addWidget(self.mdns_sw)
        row.addStretch(1)
        self.btn_scan = PrimaryPushButton(FIF.SEARCH, _T("Сканувати"))
        self.btn_scan.setMinimumWidth(140)
        self.btn_scan.clicked.connect(self.toggle_scan)
        row.addWidget(self.btn_scan)
        lay.addLayout(row)
        status = QHBoxLayout()
        status.setSpacing(SPACE["sm"] + 2)
        self.ring = ProgressRing()
        self.ring.setFixedSize(18, 18)
        self.ring.setStrokeWidth(3)
        self.ring.setTextVisible(False)
        status.addWidget(self.ring)
        self.status = set_secondary(CaptionLabel(""))
        status.addWidget(self.status, 1)
        self.mdns_lbl = set_secondary(CaptionLabel(""))
        status.addWidget(self.mdns_lbl)
        lay.addLayout(status)
        return card

    def _build_list_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(SPACE["sm"])
        self.section = SectionTitle(_T("Пристрої"))
        row.addWidget(self.section, 1)
        self.filter_in = SearchLineEdit()
        self.filter_in.setPlaceholderText(_T("Фільтр: ім'я, IP, MAC"))
        self.filter_in.setFixedWidth(250)
        self.filter_in.textChanged.connect(lambda *_: self._relayout_timer.start())
        row.addWidget(self.filter_in, 0, Qt.AlignmentFlag.AlignBottom)
        row.addSpacing(SPACE["sm"])
        lbl = BodyLabel(_T("Лише з SSH"))
        row.addWidget(lbl, 0, Qt.AlignmentFlag.AlignBottom)
        self.only_ssh = SwitchButton()
        self.only_ssh.setOnText("")
        self.only_ssh.setOffText("")
        self.only_ssh.checkedChanged.connect(lambda *_: self._relayout_timer.start())
        row.addWidget(self.only_ssh, 0, Qt.AlignmentFlag.AlignBottom)
        return row

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.oui_lbl = set_secondary(CaptionLabel(""))
        row.addWidget(self.oui_lbl, 1)
        close = PushButton(_T("Закрити"))
        close.setMinimumWidth(110)
        close.clicked.connect(self.close)
        row.addWidget(close)
        return row

    def _restyle(self, force: bool = False) -> None:
        if not theme_changed(self) and not force:
            return
        t = tok()
        self.badge.setPixmap(
            _icon_tile(FIF.WIFI, 44, t["accent_text"], t["accent_soft"])
        )
        self.setStyleSheet(
            f"QDialog#discovery {{ background: {t['bg_window']}; }}"
            f"QFrame#dcard {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QFrame#dcard QLabel {{ background: transparent; }}"
            f"QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}"
        )

    # ------------------------------------------------------------ мережі й OUI
    def _fill_networks(self) -> None:
        current = self.net_in.currentText().strip()
        self.net_in.clear()
        nets = nu.local_networks()
        # спершу звичайні LAN, потім USB-мережі плат і VPN (як у розділі «IoT і мережа»)
        nets.sort(
            key=lambda n: (
                n[2].prefixlen < 22,
                str(n[2]).startswith(("172.32.", "100.64.")),
                n[0],
            )
        )
        labels = []
        for _name, ip, net in nets:
            label = (
                str(net)
                if net.prefixlen >= 22
                else str(nu.ipaddress.ip_network(f"{ip}/24", strict=False))
            )
            if label not in labels:
                labels.append(label)
        self.net_in.addItems(labels)
        text = current or settings.get("net_scan_last") or (labels[0] if labels else "")
        if text:
            self.net_in.setText(text)

    def oui(self) -> nu.OuiDb:
        if self._oui is None:
            self._oui = nu.OuiDb()
            src = (
                _T("вбудована")
                if self._oui.source == "builtin"
                else ("nmap" if "nmap" in self._oui.source else self._oui.source)
            )
            self.oui_lbl.setText(
                _TF(
                    "База виробників за MAC: {0} записів ({1})",
                    f"{len(self._oui):,}".replace(",", " "),
                    src,
                )
            )
        return self._oui

    # ------------------------------------------------------------ сканування
    def toggle_scan(self) -> None:
        """Почати сканування або зупинити поточне."""
        if self._running:
            if self.job is not None:
                self.job.stop()
            self._set_running(True, _T("Зупиняю…"))
            return
        text = self.net_in.currentText().strip()
        try:
            targets = nu.parse_targets(text)
            ssh_ports = parse_ssh_ports(self.ports_in.text())
        except ValueError as e:
            self._set_running(False, _TF("Перевірте поля: {0}", e), error=True)
            return
        settings.put(
            net_scan_last=text,
            discovery_ssh_ports=self.ports_in.text().strip(),
            discovery_mdns=self.mdns_sw.isChecked(),
        )
        self._clear()
        self._targets = frozenset(targets)
        self._scanned = True
        self._phase = "sweep"
        self._started = time.monotonic()
        self.ring.setRange(0, max(1, len(targets)))
        self.ring.setValue(0)
        self._set_running(True, _TF("Перевіряю {0} адрес…", len(targets)))
        if self.mdns_sw.isChecked():
            self._start_mdns()
        oui = self.oui()
        self.job = StreamJob(
            lambda emit, prog, stopped: run_scan(
                targets,
                ssh_ports,
                emit,
                prog,
                stopped,
                oui=oui,
                extra_ips=self._mdns_snapshot,
            )
        )
        self.job.scan_generation = self._generation
        self.job.item.connect(self._on_item)
        self.job.progress.connect(self._on_progress)
        self.job.done.connect(self._on_done)
        self.job.fail.connect(self._on_fail)
        # потік живе в модульному наборі, доки не завершиться: вікно можуть закрити посеред сканування
        _JOBS.add(self.job)
        self.job.finished.connect(lambda job=self.job: _JOBS.discard(job))
        self.job.start()
        self.stack.setCurrentWidget(self.scroll)

    def _start_mdns(self) -> None:
        self._stop_mdns()
        browser = MdnsBrowser()
        browser.scan_generation = self._generation
        browser.added.connect(self._on_mdns_signal)
        browser.state.connect(self._on_mdns_state)
        self.mdns = browser
        try:
            browser.start()
        except ImportError:
            self._stop_mdns()
            self.mdns_lbl.setText(_T("mDNS недоступний: немає модуля zeroconf"))

    def _stop_mdns(self) -> None:
        browser, self.mdns = self.mdns, None
        if browser is None:
            return
        for signal, slot in ((browser.added, self._on_mdns_signal), (browser.state, self._on_mdns_state)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass                # уже від'єднано
        browser.stop()
        _PARKED_MDNS.add(browser)
        QTimer.singleShot(MDNS_RELEASE_MS, lambda b=browser: _PARKED_MDNS.discard(b))
        self.mdns_lbl.setText("")

    def _on_mdns_state(self, active: bool, text: str) -> None:
        self.mdns_lbl.setText(f"mDNS: {text}" if text else "")

    def _mdns_snapshot(self) -> list[str]:
        with self._mdns_lock:
            return list(self._mdns_ips)

    def _on_mdns_signal(self, record: dict) -> None:
        """Слот MdnsBrowser.added: події від браузера попереднього сканування (у черзі після _clear) ігноруємо."""
        source = self.sender()
        if source is None or getattr(source, "scan_generation", None) != self._generation:
            return
        self._on_mdns(record)

    def _on_mdns(self, record: dict) -> None:
        for ip, fields in mdns_fields(record, self._targets or None):
            with self._mdns_lock:
                if ip not in self._mdns_ips:
                    self._mdns_ips.append(ip)
            self._update(ip, fields)

    def _stale(self) -> bool:
        """Подію надіслав потік попереднього сканування (прямий виклик без sender — не застарілий)."""
        source = self.sender()
        return source is not None and getattr(source, "scan_generation", self._generation) != self._generation

    def _on_item(self, item: tuple) -> None:
        if self._stale():
            return
        kind = item[0]
        if kind == "host":
            h = dict(item[1])
            ip = h.pop("ip")
            self._update(ip, h)
        elif kind == "ssh":
            _kind, ip, port, banner = item
            self._update(ip, {"ssh_port": port, "ssh_banner": banner, "ssh_checked": True})
        elif kind == "phase":
            self._phase = "ssh"
            self.ring.setRange(0, max(1, item[2]))
            self.ring.setValue(0)
            self.status.setText(_TF("Перевіряю SSH на {0} вузлах…", item[2]))

    def _on_progress(self, done: int, total: int) -> None:
        if self._stale():
            return
        self.ring.setValue(done)
        if self._phase == "sweep":
            self.status.setText(
                _TF(
                    "Перевірено {0} з {1} адрес · знайдено {2}",
                    done,
                    total,
                    len(self.hosts),
                )
            )

    def _on_done(self, _ips: object) -> None:
        if self._stale():
            return
        stopped = self.job is not None and self.job.stopped()
        elapsed_s = time.monotonic() - self._started
        self._finish(_T("Сканування зупинено") if stopped else _TF("Сканування завершено за {0:.1f} с", elapsed_s))
        QTimer.singleShot(MDNS_LINGER_MS, self._linger_done)

    def _linger_done(self) -> None:
        if sip.isdeleted(self) or self._running:
            return
        self._stop_mdns()

    def _finish(self, text: str, error: bool = False) -> None:
        self.ring.setValue(self.ring.maximum())
        self._set_running(False, text, error)
        self._relayout()

    def _set_running(self, running: bool, text: str, error: bool = False) -> None:
        self._running = running
        self.btn_scan.setText(_T("Зупинити") if running else _T("Сканувати"))
        self.btn_scan.setIcon(FIF.CLOSE if running else FIF.SEARCH)
        self.net_in.setEnabled(not running)
        self.ports_in.setEnabled(not running)
        self.mdns_sw.setEnabled(not running)
        self.ring.setVisible(running)
        self.status.setText(text)
        self.status.setTextColor(
            *(
                (QColor(tok(False)["danger"]), QColor(tok(True)["danger"]))
                if error
                else (
                    QColor(tok(False)["text_secondary"]),
                    QColor(tok(True)["text_secondary"]),
                )
            )
        )

    def _summary(self) -> str:
        total = len(self.hosts)
        ssh = sum(1 for h in self.hosts.values() if h.get("ssh_port"))
        known = sum(1 for h in self.hosts.values() if find_profile(h, self.profiles))
        return _TF("знайдено {0} · з SSH {1} · у профілях {2}", total, ssh, known)

    # ------------------------------------------------------------ результати
    def _clear(self) -> None:
        self._generation += 1
        self.hosts.clear()
        with self._mdns_lock:
            self._mdns_ips.clear()
        for row in self.rows.values():
            row.deleteLater()
        self.rows.clear()

    def _update(self, ip: str, fields: dict | None = None) -> None:
        h = merge_host(self.hosts, ip, fields or {})
        row = self.rows.get(ip)
        if row is None:
            row = DeviceRow(ip)
            row.add_clicked.connect(self.add_profile)
            row.connect_clicked.connect(self._connect)
            self.rows[ip] = row
        row.update_host(h, find_profile(h, self.profiles))
        self._relayout_timer.start()

    def _visible(self, h: dict) -> bool:
        if self.only_ssh.isChecked() and not h.get("ssh_port"):
            return False
        q = self.filter_in.text().strip().lower()
        if not q:
            return True
        hay = " ".join(
            str(h.get(k) or "")
            for k in ("ip", "mdns", "name", "mac", "vendor", "ssh_banner")
        )
        return q in (hay + " " + device_kind(h)).lower()

    def _relayout(self) -> None:
        """Впорядкувати картки (SSH — вгорі) і застосувати фільтр."""
        while self.list_lay.count():
            self.list_lay.takeAt(0)
        shown = 0
        for h in sorted(self.hosts.values(), key=sort_key):
            row = self.rows[h["ip"]]
            visible = self._visible(h)
            row.setVisible(visible)
            self.list_lay.addWidget(row)
            shown += visible
        self.list_lay.addStretch(1)
        self.section.set_note(self._summary() if self.hosts else "")
        if not self.hosts and not self._running:
            self.stack.setCurrentWidget(self.nothing if self._scanned else self.empty)
        else:
            self.stack.setCurrentWidget(self.scroll)

    # ------------------------------------------------------------ дії
    def add_profile(self, ip: str) -> str:
        """Відкрити редактор профілю, заповнений даними вузла; після «Зберегти» записати профіль.
        → назва збереженого профілю або ''."""
        h = self.hosts.get(ip)
        if not h:
            return ""
        self.profiles = profiles_io.load_profiles()
        name = suggest_name(h, self.profiles)
        groups = sorted(
            set(profiles_io.all_groups(self.profiles))
            | set(settings.get("extra_groups") or []),
            key=str.lower,
        )
        dlg = ProfileEditorDialog(
            self,
            "",
            profile_preset(h),
            groups,
            list(self.profiles),
            title=_TF("Новий SSH-профіль — {0}", display_name(h)),
        )
        dlg.name_in.setText(name)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return ""
        saved = dlg.result_name()
        profiles_io.upsert(saved, dlg.result_profile())
        self.profiles = profiles_io.load_profiles()
        self._update(ip)
        self.profile_added.emit(saved)
        return saved

    def _connect(self, ip: str) -> None:
        h = self.hosts.get(ip)
        name = find_profile(h, self.profiles) if h else ""
        if name:
            self.connect_requested.emit(name)

    def _on_fail(self, error: str) -> None:
        if self._stale():
            return
        self._finish(_TF("Помилка сканування: {0}", error), error=True)

    def _shutdown(self) -> None:
        if self.job is not None:
            self.job.stop()
        self._stop_mdns()

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, e) -> None:
        self._shutdown()
        super().closeEvent(e)


def open_discovery(
    parent: QWidget | None = None,
    on_added: Callable[[str], None] | None = None,
    on_connect: Callable[[str], None] | None = None,
) -> DiscoveryDialog:
    """Відкрити (немодально) вікно пошуку пристроїв. on_added(назва) — після збереження нового профілю,
    on_connect(назва) — коли користувач натиснув «Підключитись». → створене вікно."""
    dlg = DiscoveryDialog(parent)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    if on_added:
        dlg.profile_added.connect(on_added)
    if on_connect:
        dlg.connect_requested.connect(on_connect)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg
