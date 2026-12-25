"""Спільні типи netctl: Runner, Result, моделі даних, валідатори та розбір «terse»-виводу nmcli.

Модуль без Qt. Усі валідатори кидають NetctlError з повідомленням, що НІКОЛИ не містить паролів."""
from __future__ import annotations

import ipaddress
import re
import secrets as _secrets
import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

from core.i18n import _T, _TF


class Runner(Protocol):
    """Виконавець команд (див. runner.SshRunner / LocalRunner; UI може загорнути CmdThread).

    __call__(cmd, sudo, stdin=None) -> (код виходу, об'єднаний stdout+stderr).
    КОНТРАКТ stdin: runner записує у stdin процесу ПО ПОРЯДКУ: (1) «пароль_sudo\\n» — лише якщо реально додає
    `sudo -S` і пароль відомий; (2) вміст `stdin` без змін; потім закриває запис (shutdown_write). Без pty.
    Скрипти самі знаходять свій блок за маркером `EDT-<nonce>` (рядки до нього ігноруються), тож NOPASSWD sudo
    чи закешований timestamp (sudo нічого не читає) не зсувають секрети. Помилковий пароль sudo + маркерні рядки
    можуть рахуватись як повторні спроби (pam_faillock) — перед роботою викликайте SshRunner.validate_sudo().
    runner без параметра stdin допустимий лише для команд без секретів (run_cmd передає 2 аргументи)."""

    def __call__(self, cmd: str, sudo: bool, stdin: str | None = None) -> tuple[int, str]: ...


MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
IFNAME_RE = re.compile(r"^[A-Za-z0-9_.@:-]{1,15}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")


class NetctlError(ValueError):
    """Некоректний вхід (MAC, ім'я інтерфейсу, адреса тощо). Текст — готовий для користувача."""


@dataclass(frozen=True)
class Result:
    """Підсумок операції: ok, зрозуміле повідомлення (для UI) і сирий вивід (без секретів)."""
    ok: bool
    message: str
    raw: str = ""


def q(value: str) -> str:
    """shlex.quote для значення користувача."""
    return shlex.quote(value)


def sh_c(script: str, keep_stdin: bool = False) -> str:
    """Загортає складений скрипт у `sh -c '…'`, щоб `sudo -S <cmd>` застосував sudo до всього.
    Якщо keep_stdin=False, скрипт починається з `exec </dev/null` (stdin далі нікому не потрібен)."""
    return "sh -c " + shlex.quote(script if keep_stdin else "exec </dev/null\n" + script)


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\r")


def strip_ansi(text: str) -> str:
    """Прибирає ANSI-послідовності та \\r (вивід через pty). Викликається на початку КОЖНОГО parse_*."""
    return _ANSI_RE.sub("", text)


def stdin_head(nonce: str) -> str:
    """Фрагмент sh: пропускає рядки stdin до маркера `EDT-<nonce>`; немає маркера → `EDT_ABORT stdin`."""
    return (f'f=0; while IFS= read -r l; do [ "$l" = "EDT-{nonce}" ] && {{ f=1; break; }}; done; l=\n'
            '[ "$f" = 1 ] || { echo "EDT_ABORT stdin"; exit 1; }\n')


def stdin_payload(nonce: str, values: Iterable[str]) -> str:
    return f"EDT-{nonce}\n" + "".join(v + "\n" for v in values)


def stdin_abort(out: str) -> bool:
    return "EDT_ABORT stdin" in out


@dataclass(frozen=True)
class Cmd:
    """Команда з секретами. body — shell-код, що посилається на "$S1", "$S2"… (значення секретів).
    cmd — готова команда для runner; секрети НЕ потрапляють у текст команди: скрипт знаходить у stdin маркер
    `EDT-<nonce>` і читає наступні рядки (по одному на секрет), після чого закриває stdin.
    Передавайте runner-у stdin (див. Runner). secrets використовуйте в parse_*(…, secrets) для вирізання."""
    body: str
    secrets: tuple[str, ...] = field(default=(), repr=False)
    nonce: str = field(default_factory=lambda: _secrets.token_hex(8), repr=False)

    @property
    def stdin(self) -> str | None:
        return stdin_payload(self.nonce, self.secrets) if self.secrets else None

    @property
    def cmd(self) -> str:
        if not self.secrets:
            return self.body
        reads = "".join(f"IFS= read -r S{i}\n" for i in range(1, len(self.secrets) + 1))
        return sh_c(f"{stdin_head(self.nonce)}{reads}exec </dev/null\n{self.body}", keep_stdin=True)


def run_cmd(run: Runner, c: Cmd | str, sudo: bool) -> tuple[int, str]:
    """Запускає str або Cmd через runner, передаючи stdin лише коли є секрети."""
    if isinstance(c, str):
        return run(c, sudo)
    return run(c.cmd, sudo, c.stdin) if c.stdin is not None else run(c.cmd, sudo)


def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """Замінює секрети у тексті на ***."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def last_line(text: str) -> str:
    text = strip_ansi(text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


# ---------------------------------------------------------------- валідатори

def check_mac(mac: str) -> str:
    """→ MAC у верхньому регістрі або NetctlError."""
    if not isinstance(mac, str) or not MAC_RE.match(mac):
        raise NetctlError(_T("Некоректна MAC-адреса"))
    return mac.upper()


def check_ifname(name: str) -> str:
    if not isinstance(name, str) or not IFNAME_RE.match(name):
        raise NetctlError(_T("Некоректне ім'я інтерфейсу"))
    return name


def check_uuid(uuid: str) -> str:
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        raise NetctlError(_T("Некоректний UUID підключення"))
    return uuid.lower()


def check_ssid(ssid: str) -> str:
    n = len(ssid.encode("utf-8")) if isinstance(ssid, str) else 0
    if not 1 <= n <= 32 or "\x00" in ssid or "\n" in ssid:
        raise NetctlError(_T("SSID має містити від 1 до 32 байт"))
    return ssid


def check_wifi_password(password: str | None) -> str | None:
    """WPA-PSK: 8..63 символи або 64 hex. Порожній пароль → None (відкрита мережа)."""
    if not password:
        return None
    if "\n" in password or "\x00" in password:
        raise NetctlError(_T("Пароль містить недопустимі символи"))
    if len(password) == 64 and re.fullmatch(r"[0-9A-Fa-f]{64}", password):
        return password
    if not 8 <= len(password.encode("utf-8")) <= 63:
        raise NetctlError(_T("Пароль Wi-Fi має містити від 8 до 63 символів"))
    return password


# ---------------------------------------------------------------- terse-розбір nmcli

def split_terse(line: str) -> list[str]:
    """Розбиває рядок `nmcli -t -e yes` по неекранованих «:»; знімає екранування `\\:` та `\\\\`."""
    out: list[str] = []
    cur: list[str] = []
    i = 0
    line = strip_ansi(line)
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def to_int(s: str, default: int | None = None) -> int | None:
    m = re.match(r"\s*(-?\d+)", s or "")
    return int(m.group(1)) if m else default


# ---------------------------------------------------------------- моделі

@dataclass(frozen=True)
class Route:
    """Типовий маршрут (`ip route show default`)."""
    dev: str
    gateway: str = ""
    metric: int | None = None


@dataclass
class Capabilities:
    """Що є на хості (результат detect.parse_probe)."""
    has_nmcli: bool = False
    nm_running: bool = False
    has_wpa_cli: bool = False
    wpa_usable: bool = False
    has_iw: bool = False
    has_iwctl: bool = False
    has_rfkill: bool = False
    has_bluetoothctl: bool = False
    bluetoothd_running: bool = False
    bt_adapter: bool = False
    has_ip: bool = False
    has_busctl: bool = False
    has_gdbus: bool = False
    has_systemd_run: bool = False
    has_sudo: bool = False
    uid: int | None = None                # uid користувача, що запустив probe (0 — root, sudo не потрібен)
    nm_version: tuple[int, ...] = ()
    wpa_iface: str = ""                   # інтерфейс wpa_supplicant (без p2p-dev-*)
    wpa_conf: str = ""                    # шлях до конфігу працюючого wpa_supplicant ("" — не знайдено)
    wpa_update_config: bool = False       # update_config=1 (інакше save_config не працює)
    wifi_devices: list[str] = field(default_factory=list)
    via_ssh: bool = False                 # чи є SSH_CONNECTION (локально — False)
    session_iface: str = ""               # інтерфейс поточної SSH-сесії ("" — невідомо)
    session_is_wifi: bool = False
    session_virtual: bool = False         # lo, tun*, wg0, br0, docker… (немає /sys/class/net/X/device)
    session_routed: bool = False          # клієнт SSH за шлюзом (`ip route get` містить «via»)
    session_server_ip: str = ""
    session_client_ip: str = ""
    default_routes: list[Route] = field(default_factory=list)
    active_conns: dict[str, str] = field(default_factory=dict)   # пристрій -> UUID активного підключення

    @property
    def backend(self) -> str:
        """'nm' | 'wpa' | '' — чим керувати Wi-Fi/Ethernet."""
        if self.has_nmcli and self.nm_running:
            return "nm"
        if self.has_wpa_cli and self.wpa_usable:
            return "wpa"
        return ""

    @property
    def is_root(self) -> bool:
        """True — runner не має загортати команди в sudo."""
        return self.uid == 0

    @property
    def checkpoint_ok(self) -> bool:
        """Чи можна покладатись на NetworkManager checkpoint (NM >= 1.12 і busctl/gdbus)."""
        return self.backend == "nm" and self.nm_version >= (1, 12) and (self.has_busctl or self.has_gdbus)

    @property
    def bluetooth_ok(self) -> bool:
        return self.has_bluetoothctl and self.bluetoothd_running and self.bt_adapter

    def missing(self) -> list[str]:
        """Людськи зрозумілий (перекладений) список того, чого не вистачає."""
        m: list[str] = []
        if not self.has_ip:
            m.append(_T("Немає утиліти ip (iproute2)"))
        if not self.has_nmcli and not self.has_wpa_cli:
            m.append(_T("Немає ні nmcli (NetworkManager), ні wpa_cli — керування мережею недоступне"))
        elif self.has_nmcli and not self.nm_running:
            m.append(_T("NetworkManager встановлений, але не запущений"))
        if self.backend == "wpa" and not self.wpa_update_config:
            m.append(_T("У wpa_supplicant.conf немає update_config=1 — зміни мереж не збережуться після перезапуску"))
        if not self.is_root and not self.has_sudo:
            m.append(_T("Немає sudo і ви не root — змінювати мережу не вдасться"))
        if not self.has_rfkill:
            m.append(_T("Немає rfkill — не вдасться розблокувати радіомодулі"))
        if not self.has_bluetoothctl:
            m.append(_T("Немає bluetoothctl (BlueZ) — Bluetooth недоступний"))
        elif not self.bluetoothd_running:
            m.append(_T("Сервіс bluetoothd не запущений"))
        elif not self.bt_adapter:
            m.append(_T("Bluetooth-адаптер не знайдено"))
        return m


@dataclass
class NmDevice:
    device: str
    type: str
    state: str
    connection: str = ""
    ip4: list[str] = field(default_factory=list)
    mac: str = ""
    speed_mbps: int | None = None
    gateway: str = ""
    dns: list[str] = field(default_factory=list)


@dataclass
class WifiAP:
    ssid: str
    bssid: str = ""
    signal: int = 0           # 0..100
    security: str = ""        # "" — відкрита
    channel: int | None = None
    freq_mhz: int | None = None
    in_use: bool = False
    hidden: bool = False      # SSID не транслюється

    @property
    def secured(self) -> bool:
        return self.security not in ("", "--")


@dataclass
class SavedConn:
    name: str
    uuid: str
    type: str
    device: str = ""
    autoconnect: bool = False
    priority: int = 0
    route_metric: int | None = None

    @property
    def kind(self) -> str:
        """'ethernet' | 'wifi' | інший тип як є (nmcli у різних версіях пише 802-3-ethernet або ethernet)."""
        t = self.type
        if t in ("802-3-ethernet", "ethernet"):
            return "ethernet"
        if t in ("802-11-wireless", "wifi"):
            return "wifi"
        return t


@dataclass
class Ipv4Config:
    """IPv4-налаштування збереженого підключення (nm.parse_conn_ipv4)."""
    method: str = "auto"
    addresses: list[str] = field(default_factory=list)
    gateway: str = ""
    dns: list[str] = field(default_factory=list)
    route_metric: int | None = None


@dataclass(frozen=True)
class RfkillState:
    soft: bool = False
    hard: bool = False

    @property
    def blocked(self) -> bool:
        return self.soft or self.hard


@dataclass
class WpaNetwork:
    id: int
    ssid: str
    bssid: str = ""
    current: bool = False
    disabled: bool = False


@dataclass
class BtAdapter:
    address: str = ""
    name: str = ""
    powered: bool = False
    discoverable: bool = False
    pairable: bool = False
    power_state: str = ""


@dataclass
class BtDevice:
    mac: str
    name: str = ""
    alias: str = ""
    icon: str = ""
    paired: bool = False
    bonded: bool = False
    trusted: bool = False
    connected: bool = False
    rssi: int | None = None
    battery: int | None = None


def check_ipv4_config(address: str, prefix: int, gateway: str, dns: Iterable[str]) -> tuple[str, str, list[str]]:
    """Валідує ручну IPv4-конфігурацію → («a.b.c.d/p», gateway|"", [dns…]) або NetctlError."""
    try:
        iface = ipaddress.IPv4Interface(f"{address}/{int(prefix)}")
    except (ValueError, TypeError):
        raise NetctlError(_T("Некоректна IPv4-адреса або префікс")) from None
    if not 1 <= iface.network.prefixlen <= 32 or iface.ip.is_unspecified or iface.ip.is_multicast:
        raise NetctlError(_T("Некоректна IPv4-адреса або префікс"))
    gw = ""
    if gateway:
        try:
            g = ipaddress.IPv4Address(gateway)
        except ValueError:
            raise NetctlError(_T("Некоректний шлюз")) from None
        if g not in iface.network or g == iface.ip:
            raise NetctlError(_TF("Шлюз {0} не належить підмережі {1}", gateway, str(iface.network)))
        gw = str(g)
    servers: list[str] = []
    for d in dns:
        try:
            servers.append(str(ipaddress.IPv4Address(d.strip())))
        except ValueError:
            raise NetctlError(_T("Некоректна адреса DNS-сервера")) from None
    return str(iface), gw, servers
