"""Підсторінка «Безпека» вкладки «Система»: аудит безпеки плати лише для читання.

Один скрипт-зонд (POSIX sh, сумісний з BusyBox) виконується за натисканням «Запустити аудит» і друкує рядки
`EDT_AUDIT ключ=значення`; відсутні утиліти просто пропускаються. «Глибша перевірка (sudo)» запускає той самий
зонд від root (sshd -T, /etc/shadow, sudoers, правила файрвола). Хеші паролів ніколи не покидають плату: зонд
друкує лише стан (є / порожній / заблокований) та алгоритм.

Оцінювання (evaluate, score, grade, report_*) — без Qt і без мережі, тестується на готових виводах зонда.
Аудит НІЧОГО не змінює на платі: виправлення — команди, які користувач копіює й запускає сам."""

from __future__ import annotations

import html
import ipaddress
import re
import shlex
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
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
    StatusBadge,
    copy_text,
    mono_font,
    set_font_px,
    set_secondary,
    theme_changed,
)

from .netctl.models import NetctlError
from .netctl.runner import SshRunner
from .network_ui import start_task, wait_tasks

CONTENT_MAX_W = 1000
MARK = "EDT_AUDIT "
#: ключі, які друкує PROBE_SCRIPT (інші рядки з маркером ігноруються)
PROBE_KEYS = frozenset(
    {
        "v",
        "uid",
        "user",
        "via_sudo",
        "groups",
        "host",
        "now",
        "kernel",
        "os",
        "os_id",
        "uptime",
        "reboot_required",
        "aslr",
        "systemd",
        "has_sudo",
        "has_docker",
        "pw",
        "shadow_read",
        "sh",
        "sudo_nopw",
        "sudoers_read",
        "nopasswd",
        "sshd",
        "sshT",
        "sshc",
        "ak",
        "proc",
        "args_dropbear",
        "args_dockerd",
        "svc",
        "fw_svc",
        "ss",
        "ns",
        "pn",
        "fw_checked",
        "fw_ufw",
        "fw_nft",
        "fw_ipt_policy",
        "fw_ipt_rules",
        "pm",
        "apt_upg",
        "apt_sec",
        "apt_stamp",
        "uu",
        "uu_on",
        "ww",
        "suid",
        "docker_sock",
        "docker_host",
        "done",
    }
)
#: керуючі символи (C0 без \t і \n, DEL, C1) — прибираються з даних плати
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

# ---------------------------------------------------------------- зонд (виконується на платі)

#: /etc/passwd → користувач:uid:стан_поля_пароля:оболонка (стан: x | empty | locked | hash — сам хеш не друкується)
AWK_PASSWD = (
    '{s="x"; if($2=="") s="empty"; else if($2 ~ /^[!*]/) s="locked"; else if($2!="x") s="hash";'
    ' print "EDT_AUDIT pw=" $1 ":" $3 ":" s ":" $7}'
)
#: /etc/shadow → користувач:стан:алгоритм (set | empty | locked; алгоритм: 1, 5, 6, y, 2b… або des) — без хеша
AWK_SHADOW = (
    '{s="set"; a=""; if($2=="") s="empty"; else if($2 ~ /^[!*]/) s="locked";'
    ' else { n=split($2,p,"$"); if(n>=3) a=p[2]; else a="des" }'
    ' print "EDT_AUDIT sh=" $1 ":" s ":" a}'
)
#: nft list ruleset → кількість правил у ланцюгах з hook input і їхня політика
AWK_NFT = (
    "/hook input/{inp=1; if (match($0,/policy [a-z]+/)) pol=substr($0,RSTART+7,RLENGTH-7); next}"
    ' /^[[:space:]]*}/{inp=0} inp && NF {n++} END{print "EDT_AUDIT fw_nft=" n+0 ":" pol}'
)

_SSH_KEYS = (
    "port|permitrootlogin|passwordauthentication|permitemptypasswords|pubkeyauthentication|"
    "kbdinteractiveauthentication|challengeresponseauthentication|usepam|x11forwarding|protocol|ciphers|"
    "kexalgorithms|macs|maxauthtries|listenaddress"
)

_INTERESTING_PROCS = (
    "telnetd|inetd|xinetd|utelnetd|ftpd|vsftpd|proftpd|tftpd|in.tftpd|avahi-daemon|cupsd|bluetoothd|rpcbind|"
    "smbd|nmbd|mosquitto|x11vnc|vncserver|Xvnc|wayvnc|adbd|dropbear|sshd|dockerd|redis-server|snmpd|"
    "ModemManager|node-red|lighttpd|nginx|apache2|httpd"
)

_UNNEEDED_UNITS = (
    "telnet.socket inetd xinetd vsftpd avahi-daemon cups cups-browsed bluetooth rpcbind smbd nmbd "
    "ModemManager mosquitto vncserver-x11-serviced x11vnc snmpd triggerhappy"
)

PROBE_SCRIPT = (
    r"""P() { printf 'EDT_AUDIT %s=%s\n' "$1" "$2"; }
has() { command -v "$1" >/dev/null 2>&1; }
# недовірені рядки (імена файлів, конфіги, вивід ss): без керуючих символів, крім табуляції й переводу рядка
SAN() { tr -d '\000-\010\013-\037\177'; }
TO=""
if has timeout; then
  if timeout 5 true 2>/dev/null; then TO="timeout 15"
  elif timeout -t 5 true 2>/dev/null; then TO="timeout -t 15"; fi
fi
P v 1
ME=$(id -u 2>/dev/null)
P uid "$ME"
U="${SUDO_USER:-$(id -un 2>/dev/null)}"
P user "$U"
[ "$ME" = 0 ] && [ -n "${SUDO_USER:-}" ] && P via_sudo 1
P groups "$(id -Gn "$U" 2>/dev/null)"
P host "$(hostname 2>/dev/null || cat /etc/hostname 2>/dev/null)"
P now "$(date +%s 2>/dev/null)"
P kernel "$(uname -r 2>/dev/null)"
if [ -r /etc/os-release ]; then
  P os "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release | tr -d '"')"
  P os_id "$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"')"
fi
[ -r /proc/uptime ] && P uptime "$(cut -d. -f1 /proc/uptime)"
[ -f /var/run/reboot-required ] && P reboot_required 1
[ -r /proc/sys/kernel/randomize_va_space ] && P aslr "$(cat /proc/sys/kernel/randomize_va_space)"
has systemctl && P systemd 1
has sudo && P has_sudo 1
has docker && P has_docker 1
# --- облікові записи (хеші паролів не друкуються)
H=$(awk -F: -v u="$U" '$1==u{print $6; exit}' /etc/passwd 2>/dev/null)
[ -n "$H" ] || H="$HOME"
awk -F: '"""
    + AWK_PASSWD
    + r"""' /etc/passwd 2>/dev/null
if [ -r /etc/shadow ]; then
  P shadow_read 1
  awk -F: '"""
    + AWK_SHADOW
    + r"""' /etc/shadow 2>/dev/null
fi
if [ "$ME" != 0 ] && has sudo; then
  if sudo -n true >/dev/null 2>&1; then P sudo_nopw 1; else P sudo_nopw 0; fi
fi
if [ -r /etc/sudoers ]; then
  P sudoers_read 1
  grep -HE '^[^#]*NOPASSWD' /etc/sudoers /etc/sudoers.d/* 2>/dev/null | SAN | while IFS= read -r l; do P nopasswd "$l"; done
fi
# --- SSH
SSHD=""
for c in sshd /usr/sbin/sshd /usr/local/sbin/sshd; do
  if command -v "$c" >/dev/null 2>&1; then SSHD="$c"; break; fi
done
if [ -n "$SSHD" ]; then
  P sshd 1
  $TO "$SSHD" -T 2>/dev/null | grep -iE '^("""
    + _SSH_KEYS
    + r""") ' | SAN | while IFS= read -r l; do P sshT "$l"; done
fi
if [ -r /etc/ssh/sshd_config ]; then
  grep -iE '^[[:space:]]*(include|match|"""
    + _SSH_KEYS
    + r""")[[:space:]=]' /etc/ssh/sshd_config 2>/dev/null | SAN | while IFS= read -r l; do P sshc "main:$l"; done
  for f in /etc/ssh/sshd_config.d/*.conf; do
    [ -r "$f" ] || continue
    grep -iE '^[[:space:]]*(match|"""
    + _SSH_KEYS
    + r""")[[:space:]=]' "$f" 2>/dev/null | SAN | while IFS= read -r l; do P sshc "d:$l"; done
  done
fi
AK=0
for f in "$H/.ssh/authorized_keys" "$H/.ssh/authorized_keys2"; do
  [ -r "$f" ] || continue
  n=$(grep -cE '^[^#[:space:]]' "$f" 2>/dev/null)
  AK=$((AK + ${n:-0}))
done
P ak "$AK"
# --- процеси (без fork на кожен процес: read — вбудована команда)
for p in /proc/[0-9]*; do
  { read -r c < "$p/comm"; } 2>/dev/null || continue
  case "$c" in
    """
    + _INTERESTING_PROCS
    + r""") P proc "$c";;
  esac
  case "$c" in
    dropbear|dockerd) P "args_$c" "$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null | SAN)";;
  esac
done
if has systemctl; then
  for s in """
    + _UNNEEDED_UNITS
    + r"""; do
    st=$(systemctl is-enabled "$s" 2>/dev/null)
    case "$st" in enabled|enabled-runtime|indirect) P svc "$s";; esac
  done
  for s in ufw nftables firewalld netfilter-persistent iptables; do
    [ "$(systemctl is-active "$s" 2>/dev/null)" = active ] && P fw_svc "$s"
  done
fi
# --- відкриті порти
out=""
if has ss; then out=$(ss -tulnp 2>/dev/null); [ -n "$out" ] && K=ss; fi
if [ -z "$out" ] && has netstat; then
  out=$(netstat -tulnp 2>/dev/null); [ -n "$out" ] || out=$(netstat -tuln 2>/dev/null)
  [ -n "$out" ] && K=ns
fi
if [ -n "$out" ]; then
  printf '%s\n' "$out" | SAN | while IFS= read -r l; do P "$K" "$l"; done
else
  for f in tcp tcp6 udp udp6; do
    [ -r "/proc/net/$f" ] || continue
    awk -v f="$f" 'NR>1 && ((f ~ /tcp/ && $4=="0A") || (f ~ /udp/ && $4=="07")) {print "EDT_AUDIT pn=" f " " $2}' "/proc/net/$f"
  done
fi
# --- файрвол (правила видно лише root)
if [ "$ME" = 0 ]; then
  P fw_checked 1
  has ufw && P fw_ufw "$(ufw status 2>/dev/null | head -n 1)"
  has nft && nft list ruleset 2>/dev/null | awk '"""
    + AWK_NFT
    + r"""'
  if has iptables; then
    P fw_ipt_policy "$(iptables -S INPUT 2>/dev/null | sed -n 's/^-P INPUT //p')"
    P fw_ipt_rules "$(iptables -S INPUT 2>/dev/null | grep -c '^-A')"
  fi
fi
# --- оновлення
if has apt-get; then
  P pm apt
  out=$(LC_ALL=C apt list --upgradable 2>/dev/null | grep -v '^Listing')
  P apt_upg "$(printf '%s\n' "$out" | grep -c '/')"
  P apt_sec "$(printf '%s\n' "$out" | grep -ci 'security')"
  for f in /var/lib/apt/periodic/update-success-stamp /var/lib/apt/lists/partial /var/lib/apt/lists; do
    if [ -e "$f" ]; then P apt_stamp "$(date -r "$f" +%s 2>/dev/null || stat -c %Y "$f" 2>/dev/null)"; break; fi
  done
  if dpkg -s unattended-upgrades 2>/dev/null | grep -q '^Status:.* installed'; then P uu 1; else P uu 0; fi
  grep -qsE 'Unattended-Upgrade[[:space:]]+"1"' /etc/apt/apt.conf.d/*auto-upgrades* && P uu_on 1
elif has opkg; then P pm opkg
elif has apk; then P pm apk
elif has dnf; then P pm dnf
elif has yum; then P pm yum
else P pm none
fi
# --- файли
$TO find /etc -xdev -maxdepth 4 -type f -perm -0002 2>/dev/null | SAN | head -n 20 | while IFS= read -r f; do P ww "$f"; done
$TO find /bin /sbin /usr/bin /usr/sbin /usr/lib /usr/libexec /home /tmp /var/tmp /dev/shm /opt /usr/local /srv \
  -xdev -maxdepth 4 -type f -perm -4000 2>/dev/null | SAN | head -n 80 | while IFS= read -r f; do P suid "$f"; done
# --- Docker
S=/var/run/docker.sock
[ -S "$S" ] && P docker_sock "$(stat -c '%a:%U:%G' "$S" 2>/dev/null || ls -l "$S" 2>/dev/null | awk '{print $1}')"
[ -r /etc/docker/daemon.json ] && grep -oE '"tcp://[^"]*"' /etc/docker/daemon.json 2>/dev/null | SAN | while IFS= read -r l; do P docker_host "$l"; done
P done 1
"""
)

# ---------------------------------------------------------------- модель

SEVERITIES = ("critical", "high", "medium", "low", "info", "ok")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
#: штраф до оцінки 0–100 за кожну знахідку
PENALTY = {"critical": 30, "high": 15, "medium": 6, "low": 2, "info": 0, "ok": 0}
#: максимальна оцінка, якщо є хоч одна критична знахідка (плата фактично відкрита)
CRITICAL_CAP = 39
GRADES = ((90, "A"), (75, "B"), (60, "C"), (40, "D"), (0, "F"))
CATEGORIES = (
    "ssh",
    "accounts",
    "network",
    "updates",
    "services",
    "files",
    "docker",
    "meta",
)

DEFAULT_USERS = (
    "pi",
    "ubuntu",
    "orangepi",
    "debian",
    "admin",
    "odroid",
    "rock",
    "radxa",
    "linaro",
    "alarm",
    "khadas",
    "pico",
    "luckfox",
    "user",
    "nvidia",
)
#: загальновідомі паролі образів плат — порівнюються ЛИШЕ локально з паролем профілю, нічого не надсилається
DEFAULT_PASSWORDS = frozenset(
    {
        "raspberry",
        "ubuntu",
        "orangepi",
        "luckfox",
        "root",
        "admin",
        "1234",
        "12345",
        "123456",
        "password",
        "toor",
        "pi",
        "debian",
        "temppwd",
        "odroid",
        "rock",
        "radxa",
        "linaro",
        "alarm",
        "khadas",
        "fa",
        "nvidia",
        "user",
        "pico",
        "default",
        "changeme",
        "",
    }
)
NOLOGIN_SHELLS = ("nologin", "false", "sync", "halt", "shutdown")
STALE_APT_DAYS = 14
LONG_UPTIME_DAYS = 180


@dataclass
class Finding:
    """Результат однієї перевірки. fix — точні команди (по рядку); fix_local — команди для комп'ютера
    користувача, а не для плати (тоді кнопка «Вставити в термінал» прихована)."""

    id: str
    category: str
    severity: str
    title: str
    explanation: str = ""
    evidence: str = ""
    fix: str = ""
    fix_note: str = ""
    fix_local: bool = False

    def __post_init__(self) -> None:
        # дані з плати не мають нести ESC/C0 у термінал чи звіт (ESC[201~ завершив би bracketed paste)
        for name in ("title", "explanation", "evidence", "fix", "fix_note"):
            setattr(self, name, strip_controls(getattr(self, name)))


@dataclass
class AuditContext:
    """Що відомо про поточне підключення (для локального порівняння пароля профілю з типовими)."""

    deep: bool = False
    auth_type: str = ""
    password: str | None = field(default=None, repr=False)
    session_user: str = ""


@dataclass
class AuditResult:
    findings: list[Finding]
    facts: dict[str, list[str]]
    deep: bool
    score: int
    grade: str
    finished_at: str = ""
    skipped: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(SEVERITIES, 0)
        for f in self.findings:
            out[f.severity] += 1
        return out

    @property
    def host(self) -> str:
        return first(self.facts, "host")

    @property
    def user(self) -> str:
        return first(self.facts, "user")


@dataclass
class Listener:
    proto: str
    addr: str
    port: int
    process: str = ""

    @property
    def exposed(self) -> bool:
        """Слухає не лише на loopback (усі інтерфейси або конкретна зовнішня адреса)."""
        a = self.addr.strip("[]").split("%", 1)[0]
        if a in ("*", "", "0.0.0.0", "::"):
            return True
        try:
            return not ipaddress.ip_address(a).is_loopback
        except ValueError:
            return True

    def text(self) -> str:
        proc = f" ({self.process})" if self.process else ""
        return f"{self.proto} {self.addr}:{self.port}{proc}"


def category_title(cat: str) -> str:
    return {
        "ssh": _T("SSH-доступ"),
        "accounts": _T("Облікові записи і паролі"),
        "network": _T("Мережа і відкриті порти"),
        "updates": _T("Оновлення і ядро"),
        "services": _T("Служби"),
        "files": _T("Файли і права"),
        "docker": "Docker",
        "meta": _T("Повнота перевірки"),
    }.get(cat, cat)


def severity_label(sev: str) -> str:
    return {
        "critical": _T("Критично"),
        "high": _T("Високий"),
        "medium": _T("Середній"),
        "low": _T("Низький"),
        "info": _T("Інфо"),
        "ok": _T("Пройдено"),
    }.get(sev, sev)


# ---------------------------------------------------------------- розбір виводу зонда


def strip_controls(text: str) -> str:
    """Прибирає керуючі символи (C0, DEL, ESC, C1), крім переводу рядка й табуляції."""
    return _CONTROLS.sub("", text)


def parse_probe(out: str) -> dict[str, list[str]]:
    """Рядки `EDT_AUDIT ключ=значення` → {ключ: [значення, …]} (ключ може повторюватись).

    Приймаються лише рядки, що починаються з маркера з першої позиції, і лише відомі ключі; розбиття — тільки
    за \\n (splitlines() розбив би й за \\x1c/\\x85…, і ім'я файла з таким символом підробило б рядок)."""
    facts: dict[str, list[str]] = {}
    for line in out.split("\n"):
        if not line.startswith(MARK):
            continue
        key, sep, value = line[len(MARK) :].partition("=")
        if not sep or key not in PROBE_KEYS:
            continue
        value = strip_controls(value.rstrip("\r")).replace("\t", " ")
        if key in ("args_dropbear", "args_dockerd"):
            value = _reduce_cmdline(key, value)
        facts.setdefault(key, []).append(value)
    return facts


def _reduce_cmdline(key: str, cmdline: str) -> str:
    """Командний рядок процесу → лише те, що оцінюється: прапорці dropbear без значень (-p 22, -r ключ — без
    значень), для dockerd — адреси tcp:// і назви --tls* без значень. Решта (шляхи, можливі секрети) не
    потрапляє ні у факти, ні у звіт."""
    tokens = cmdline.split()[1:]
    if key == "args_dropbear":
        return " ".join(t for t in tokens if re.fullmatch(r"-[A-Za-z]+", t))
    kept = []
    for tok in tokens:
        for m in re.finditer(r"tcp://[\w.\-\[\]:]+", tok):
            kept.append("-H " + m.group(0))
        if tok.startswith("--tls"):
            kept.append(tok.split("=", 1)[0])
    return " ".join(kept)


def first(facts: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = facts.get(key)
    return vals[0].strip() if vals else default


def session_is_root(facts: dict[str, list[str]]) -> bool:
    """Сесія відкрита від root (а не підвищена через sudo для глибшої перевірки)."""
    return first(facts, "uid") == "0" and not first(facts, "via_sudo")


def as_root(facts: dict[str, list[str]], cmd: str) -> str:
    """Команда для виконання від root: з sudo, якщо сесія не від root."""
    return cmd if session_is_root(facts) else "sudo " + cmd


def as_int(value: str, default: int | None = None) -> int | None:
    try:
        return int(value.strip())
    except (ValueError, AttributeError):
        return default


def _split_hostport(local: str) -> tuple[str, int] | None:
    addr, sep, port = local.rpartition(":")
    if not sep or not port.isdigit():
        return None
    return addr, int(port)


def _proc_name(text: str) -> str:
    m = re.search(r'users:\(\("([^"]+)"', text)
    if m:
        return m.group(1)
    m = re.search(r"\d+/(\S+)", text)
    return m.group(1) if m else ""


def _decode_proc_addr(hexaddr: str) -> str:
    """Адреса з /proc/net/tcp* (hex, little-endian по 4 байти) → текст."""
    raw = bytes.fromhex(hexaddr)
    swapped = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    return str(ipaddress.ip_address(swapped))


def parse_listeners(facts: dict[str, list[str]]) -> list[Listener]:
    """Відкриті порти з ss (ключ ss), netstat (ns) або /proc/net (pn) — без дублів."""
    out: list[Listener] = []
    seen: set[tuple[str, str, int]] = set()

    def add(proto: str, addr: str, port: int, proc: str) -> None:
        proto = "udp" if proto.startswith("udp") else "tcp"
        key = (proto, addr, port)
        if key not in seen:
            seen.add(key)
            out.append(Listener(proto, addr, port, proc))

    for line in facts.get("ss", []):
        parts = line.split()
        if len(parts) < 5 or parts[0] not in ("tcp", "udp", "tcp6", "udp6"):
            continue
        if parts[1] not in ("LISTEN", "UNCONN"):
            continue
        hp = _split_hostport(parts[4])
        if hp:
            add(parts[0], hp[0], hp[1], _proc_name(line))
    for line in facts.get("ns", []):
        parts = line.split()
        if len(parts) < 4 or not parts[0].startswith(("tcp", "udp")):
            continue
        if parts[0].startswith("tcp") and "LISTEN" not in parts:
            continue
        hp = _split_hostport(parts[3])
        if hp:
            add(parts[0], hp[0], hp[1], _proc_name(" ".join(parts[5:])))
    for line in facts.get("pn", []):
        proto, _sp, addr = line.partition(" ")
        host_hex, _c, port_hex = addr.strip().partition(":")
        try:
            add(proto, _decode_proc_addr(host_hex), int(port_hex, 16), "")
        except ValueError:
            continue
    return out


def parse_passwd(facts: dict[str, list[str]]) -> list[tuple[str, int, str, str]]:
    """pw-рядки → [(користувач, uid, стан_поля, оболонка)]."""
    users = []
    for line in facts.get("pw", []):
        parts = line.split(":")
        if len(parts) < 4:
            continue
        uid = as_int(parts[1])
        if uid is None:
            continue
        users.append((parts[0], uid, parts[2], ":".join(parts[3:])))
    return users


def parse_shadow(facts: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
    """sh-рядки → {користувач: (set | empty | locked, алгоритм)}."""
    out = {}
    for line in facts.get("sh", []):
        parts = line.split(":")
        if len(parts) >= 2:
            out[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "")
    return out


def can_login(shell: str) -> bool:
    base = shell.rsplit("/", 1)[-1]
    return bool(shell) and not any(base.startswith(n) for n in NOLOGIN_SHELLS)


# ---------------------------------------------------------------- SSH-конфігурація


@dataclass
class SshConf:
    """Ефективні значення sshd (ключі в нижньому регістрі) і їхнє джерело: effective (sshd -T) | files | dropbear."""

    source: str
    values: dict[str, str]
    include_dropins: bool = False
    dropbear_args: str = ""


SSHD_DEFAULTS = {
    "port": "22",
    "permitrootlogin": "prohibit-password",
    "passwordauthentication": "yes",
    "permitemptypasswords": "no",
    "kbdinteractiveauthentication": "yes",
    "usepam": "no",
    "x11forwarding": "no",
    "pubkeyauthentication": "yes",
}


def _conf_pair(line: str) -> tuple[str, str]:
    m = re.match(r"\s*([A-Za-z0-9]+)\s*[=\s]\s*(.*?)\s*$", line)
    if not m:
        return "", ""
    return m.group(1).lower(), m.group(2)


def ssh_config(facts: dict[str, list[str]]) -> SshConf | None:
    """sshd -T (якщо доступний) → інакше файли з урахуванням Include та «першого значення» → інакше dropbear."""
    effective = facts.get("sshT", [])
    if effective:
        vals: dict[str, str] = {}
        for line in effective:
            k, v = _conf_pair(line)
            if k == "port" and k in vals:
                vals[k] += " " + v
            elif k and k not in vals:
                vals[k] = v
        # куди дописувати виправлення, видно лише з файлів: чи підключено drop-in на початку sshd_config
        include = any(
            "sshd_config.d" in ln and _conf_pair(ln[5:])[0] == "include"
            for ln in facts.get("sshc", [])
            if ln.startswith("main:")
        )
        return SshConf("effective", vals, include_dropins=include)
    lines = facts.get("sshc", [])
    if lines or first(facts, "sshd"):
        main = [ln[5:] for ln in lines if ln.startswith("main:")]
        drop = [ln[2:] for ln in lines if ln.startswith("d:")]
        ordered: list[str] = []
        included = False
        for ln in main:
            k, v = _conf_pair(ln)
            if k == "include" and "sshd_config.d" in v:
                ordered.extend(drop)
                included = True
            elif k == "include":
                continue
            else:
                ordered.append(ln)
        vals = {}
        for ln in ordered:
            k, v = _conf_pair(ln)
            if k == "match":
                break  # далі — умовні блоки, вони не визначають загальних значень
            if k and k not in vals:
                vals[k] = v
        for k, v in SSHD_DEFAULTS.items():
            vals.setdefault(k, v)
        return SshConf("files", vals, include_dropins=included)
    args = [a for a in facts.get("args_dropbear", []) if a.strip()]
    if args or "dropbear" in facts.get("proc", []):
        return SshConf("dropbear", {}, dropbear_args=args[0] if args else "")
    return None


def _dropbear_flags(args: str) -> set[str]:
    """Прапорці dropbear з уже скороченого рядка (_reduce_cmdline: лише «-abc»-токени)."""
    flags: set[str] = set()
    for tok in args.split():
        if tok.startswith("-") and not tok.startswith("--"):
            flags.update(tok[1:])
    return flags


def _sshd_set_cmd(conf: SshConf, line: str) -> str:
    """Команди, що задають параметр sshd так, щоб він переміг (перше значення діє): drop-in, якщо його підключено
    на початку sshd_config, інакше — рядок на початок основного файла. Потім перевірка й перезавантаження."""
    if conf.include_dropins:
        put = f"echo '{line}' | sudo tee -a /etc/ssh/sshd_config.d/00-hardening.conf"
    else:
        put = f"sudo sed -i '1i {line}' /etc/ssh/sshd_config"
    return (
        put
        + "\nsudo sshd -t && (sudo systemctl reload ssh 2>/dev/null || sudo systemctl reload sshd)"
    )


def _dropbear_fix(facts: dict[str, list[str]], flags: str) -> str:
    if first(facts, "systemd"):
        return (
            f"sudo sed -i 's/^DROPBEAR_EXTRA_ARGS=.*/DROPBEAR_EXTRA_ARGS=\"{flags}\"/' /etc/default/dropbear\n"
            "sudo systemctl restart dropbear"
        )
    return (
        f"echo 'DROPBEAR_ARGS=\"{flags}\"' >> /etc/default/dropbear\n"
        "/etc/init.d/S50dropbear restart"
    )


# ---------------------------------------------------------------- перевірки


def _ssh_checks(
    facts: dict[str, list[str]], users: list[tuple[str, int, str, str]]
) -> list[Finding]:
    out: list[Finding] = []
    conf = ssh_config(facts)
    if conf is None:
        return out
    keys = as_int(first(facts, "ak"), 0) or 0
    user = first(facts, "user")
    src_note = (
        ""
        if conf.source != "files"
        else _T("(за файлами конфігурації; точніше — у глибшій перевірці)")
    )
    lockout = _T(
        "Спершу перевірте вхід за ключем в ОКРЕМОМУ вікні — інакше можна втратити доступ до плати."
    )
    other_admins = [
        u for u, uid, _s, sh in users if uid >= 1000 and uid < 60000 and can_login(sh)
    ]

    if conf.source == "dropbear":
        flags = _dropbear_flags(conf.dropbear_args)
        ev = _TF("Dropbear запущено з аргументами: {0}", conf.dropbear_args or "—")
        if "B" in flags:
            out.append(
                Finding(
                    "ssh.empty_passwords",
                    "ssh",
                    "critical",
                    _T("Dropbear дозволяє вхід з порожнім паролем"),
                    _T(
                        "Прапорець -B дозволяє заходити в облікові записи без пароля. Будь-хто в мережі отримає shell."
                    ),
                    ev,
                    _dropbear_fix(facts, "-s"),
                    _T("Приберіть -B з аргументів dropbear."),
                )
            )
        if "s" not in flags:
            out.append(
                Finding(
                    "ssh.password_auth",
                    "ssh",
                    "medium",
                    _T("Вхід по SSH за паролем дозволено"),
                    _T(
                        "Плати в мережі постійно перебирають боти. Вхід лише за ключем робить підбір пароля марним."
                    ),
                    ev,
                    _dropbear_fix(facts, "-s"),
                    lockout,
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.password_auth",
                    "ssh",
                    "ok",
                    _T("Вхід за паролем вимкнено"),
                    evidence=ev,
                )
            )
        if "w" not in flags and "g" not in flags and "s" not in flags:
            out.append(
                Finding(
                    "ssh.root_login",
                    "ssh",
                    "high" if other_admins else "medium",
                    _T("Root може входити по SSH за паролем"),
                    _T(
                        "Зловмиснику достатньо вгадати лише пароль root — ім'я користувача вже відоме. На Buildroot "
                        "і Luckfox root часто єдиний користувач, тож залиште root, але лише з ключем (-g)."
                    ),
                    ev,
                    _dropbear_fix(facts, "-g"),
                    lockout,
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.root_login",
                    "ssh",
                    "ok",
                    _T("Вхід root за паролем заборонено"),
                    evidence=ev,
                )
            )
    else:
        v = conf.values
        ev_src = _TF(
            "Джерело: {0}",
            "sshd -T" if conf.source == "effective" else "/etc/ssh/sshd_config",
        ) + (" " + src_note if src_note else "")
        pa = v.get("passwordauthentication", "yes").lower()
        kbd = v.get(
            "kbdinteractiveauthentication",
            v.get("challengeresponseauthentication", "yes"),
        ).lower()
        pam = v.get("usepam", "no").lower()
        pw_login = pa == "yes" or (kbd == "yes" and pam == "yes")
        ev = f"PasswordAuthentication {pa}\nKbdInteractiveAuthentication {kbd}\nUsePAM {pam}\n{ev_src}"
        if pw_login:
            fix = _sshd_set_cmd(conf, "PasswordAuthentication no")
            if kbd == "yes" and pam == "yes":
                fix = (
                    _sshd_set_cmd(conf, "PasswordAuthentication no").split("\n")[0]
                    + "\n"
                    + _sshd_set_cmd(conf, "KbdInteractiveAuthentication no")
                )
            out.append(
                Finding(
                    "ssh.password_auth",
                    "ssh",
                    "medium",
                    _T("Вхід по SSH за паролем дозволено"),
                    _T(
                        "Плати в мережі постійно перебирають боти. Вхід лише за ключем робить підбір пароля марним."
                    ),
                    ev,
                    fix,
                    lockout
                    if keys
                    else _T("Спершу додайте свій ключ SSH, потім вимикайте паролі.")
                    + " "
                    + lockout,
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.password_auth",
                    "ssh",
                    "ok",
                    _T("Вхід за паролем вимкнено"),
                    evidence=ev,
                )
            )

        prl = v.get("permitrootlogin", "prohibit-password").lower()
        ev = f"PermitRootLogin {prl}\n{ev_src}"
        if prl == "yes":
            out.append(
                Finding(
                    "ssh.root_login",
                    "ssh",
                    "high" if other_admins else "medium",
                    _T("Root може входити по SSH за паролем"),
                    _T(
                        "Зловмиснику достатньо вгадати лише пароль root — ім'я користувача вже відоме. Заходьте "
                        "звичайним користувачем і підвищуйте права через sudo."
                    ),
                    ev,
                    _sshd_set_cmd(conf, "PermitRootLogin prohibit-password"),
                    lockout,
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.root_login",
                    "ssh",
                    "ok",
                    _T("Вхід root за паролем заборонено"),
                    evidence=ev,
                )
            )

        pep = v.get("permitemptypasswords", "no").lower()
        if pep == "yes":
            out.append(
                Finding(
                    "ssh.empty_passwords",
                    "ssh",
                    "critical",
                    _T("SSH дозволяє вхід з порожнім паролем"),
                    _T(
                        "Обліковий запис без пароля стає відкритими дверима для будь-кого в мережі."
                    ),
                    f"PermitEmptyPasswords yes\n{ev_src}",
                    _sshd_set_cmd(conf, "PermitEmptyPasswords no"),
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.empty_passwords",
                    "ssh",
                    "ok",
                    _T("Порожні паролі в SSH заборонено"),
                    evidence=f"PermitEmptyPasswords {pep}",
                )
            )

        if v.get("protocol", "").strip() in ("1", "1,2", "2,1"):
            out.append(
                Finding(
                    "ssh.protocol1",
                    "ssh",
                    "critical",
                    _T("Увімкнено застарілий протокол SSH 1"),
                    _T(
                        "SSH 1 зламано десятиліття тому: трафік і паролі можна перехопити."
                    ),
                    f"Protocol {v['protocol']}",
                    _sshd_set_cmd(conf, "Protocol 2"),
                )
            )

        weak = _weak_crypto(v)
        if weak:
            strong = any(
                re.search(r"cbc|arcfour|3des|group1-|hmac-md5", w) for w in weak
            )
            out.append(
                Finding(
                    "ssh.weak_crypto",
                    "ssh",
                    "medium" if strong else "low",
                    _T("sshd приймає слабкі алгоритми шифрування"),
                    _T(
                        "Старі шифри й обмін ключами дозволяють атаки на перехоплений трафік. Сучасні клієнти "
                        "працюють без них."
                    ),
                    "\n".join(weak),
                    _sshd_set_cmd(
                        conf,
                        "Ciphers chacha20-poly1305@openssh.com,aes256-gcm@openssh.com,"
                        "aes128-gcm@openssh.com,aes256-ctr,aes128-ctr",
                    ),
                )
            )
        elif conf.source == "effective":
            out.append(
                Finding(
                    "ssh.weak_crypto",
                    "ssh",
                    "ok",
                    _T("Слабких алгоритмів SSH не знайдено"),
                )
            )

        port = v.get("port", "22")
        if port.split()[0] == "22":
            out.append(
                Finding(
                    "ssh.port",
                    "ssh",
                    "info",
                    _T("SSH на стандартному порту 22"),
                    _T(
                        "Інший порт лише зменшує шум від ботів у журналах — це не захист. Важливіше вимкнути паролі."
                    ),
                    f"Port {port}",
                )
            )
        else:
            out.append(
                Finding(
                    "ssh.port",
                    "ssh",
                    "ok",
                    _TF("SSH на нестандартному порту {0}", port),
                )
            )

        x11 = v.get("x11forwarding", "no").lower()
        if x11 == "yes":
            out.append(
                Finding(
                    "ssh.x11",
                    "ssh",
                    "low",
                    _T("Увімкнено X11Forwarding"),
                    _T(
                        "Пересилання графіки зайве на більшості плат і розширює поверхню атаки на клієнта."
                    ),
                    "X11Forwarding yes",
                    _sshd_set_cmd(conf, "X11Forwarding no"),
                )
            )
        else:
            out.append(Finding("ssh.x11", "ssh", "ok", _T("X11Forwarding вимкнено")))

    if keys:
        out.append(
            Finding(
                "ssh.keys",
                "ssh",
                "ok",
                _TF("Ключі SSH налаштовано ({0})", keys),
                evidence=_TF("authorized_keys користувача {0}", user),
            )
        )
    else:
        host = first(facts, "host") or "board"
        out.append(
            Finding(
                "ssh.keys",
                "ssh",
                "low",
                _T("Немає ключів SSH для входу"),
                _T(
                    "Без ключа доводиться входити за паролем, а значить і тримати вхід за паролем увімкненим. "
                    "Ключ надійніший і зручніший."
                ),
                _TF(
                    "~/.ssh/authorized_keys користувача {0} порожній або відсутній",
                    user,
                ),
                "ssh-keygen -t ed25519\nssh-copy-id " + shlex.quote(f"{user}@{host}"),
                _T("Ці команди виконуються на ВАШОМУ комп'ютері, не на платі."),
                fix_local=True,
            )
        )
    return out


def _weak_crypto(v: dict[str, str]) -> list[str]:
    patterns = {
        "ciphers": r"(^|,)([^,]*(cbc|arcfour|3des)[^,]*)",
        "kexalgorithms": r"(^|,)([^,]*(group1-sha1|group14-sha1|group-exchange-sha1)[^,]*)",
        "macs": r"(^|,)([^,]*(hmac-md5|-96)[^,]*)",
    }
    weak = []
    for key, pat in patterns.items():
        found = [m.group(2) for m in re.finditer(pat, v.get(key, ""))]
        if found:
            weak.append(f"{key}: {', '.join(found)}")
    return weak


def _account_checks(
    facts: dict[str, list[str]],
    users: list[tuple[str, int, str, str]],
    ctx: AuditContext,
    ssh_pw: bool,
) -> list[Finding]:
    out: list[Finding] = []
    shadow = parse_shadow(facts)
    sess_user = ctx.session_user or first(facts, "user")

    # пароль поточної сесії — лише локальне порівняння зі списком типових
    if ctx.auth_type == "password" and ctx.password is not None:
        pw = ctx.password
        if (
            pw in DEFAULT_PASSWORDS
            or pw == sess_user
            or pw.lower() == sess_user.lower()
        ):
            out.append(
                Finding(
                    "cred.session_default",
                    "accounts",
                    "critical",
                    _T("Сесію відкрито з типовим паролем"),
                    _T(
                        "Пароль цього підключення є в загальновідомих списках типових паролів плат. Такі пари "
                        "логін/пароль боти пробують першими — плату захоплять за лічені хвилини після виходу в "
                        "мережу. Перевірку зроблено локально: пароль нікуди не надсилався."
                    ),
                    _TF(
                        "Користувач {0}: пароль профілю збігається з типовим", sess_user
                    ),
                    "passwd",
                    _T("Після зміни оновіть пароль у профілі підключення."),
                )
            )
        else:
            out.append(
                Finding(
                    "cred.session_default",
                    "accounts",
                    "ok",
                    _T("Пароль сесії не з переліку типових"),
                )
            )

    names = {u for u, _uid, _s, _sh in users}
    present = [u for u, _uid, _s, sh in users if u in DEFAULT_USERS and can_login(sh)]
    risky = [u for u in present if shadow.get(u, ("set", ""))[0] != "locked"]
    if risky:
        state = ", ".join(
            f"{u} ({ {'set': _T('пароль задано'), 'empty': _T('без пароля')}.get(shadow[u][0], '?') })"
            if u in shadow
            else u
            for u in risky
        )
        out.append(
            Finding(
                "cred.default_users",
                "accounts",
                "medium" if ssh_pw else "low",
                _T("Є облікові записи з типовими іменами"),
                _T(
                    "Типові імена (pi, ubuntu, orangepi…) боти перебирають першими: їм лишається вгадати тільки "
                    "пароль. Переконайтесь, що пароль не типовий, або вимкніть вхід за паролем."
                ),
                state,
                "\n".join("sudo passwd " + shlex.quote(u) for u in risky),
            )
        )
    elif names:
        out.append(
            Finding(
                "cred.default_users",
                "accounts",
                "ok",
                _T("Типових облікових записів не знайдено"),
            )
        )

    uid0 = [u for u, uid, _s, _sh in users if uid == 0 and u != "root"]
    if uid0:
        out.append(
            Finding(
                "acct.uid0",
                "accounts",
                "critical",
                _T("Інші облікові записи з правами root (UID 0)"),
                _T(
                    "Будь-який обліковий запис з UID 0 — це повноцінний root. Зазвичай так маскують бекдор."
                ),
                ", ".join(uid0),
                "\n".join("sudo usermod -L " + shlex.quote(u) for u in uid0),
                _T("Заблокуйте запис і з'ясуйте, звідки він взявся."),
            )
        )
    elif users:
        out.append(Finding("acct.uid0", "accounts", "ok", _T("UID 0 лише в root")))

    empty_pw = [u for u, _uid, st, sh in users if st == "empty" and can_login(sh)]
    empty_pw += [
        u
        for u, (st, _a) in shadow.items()
        if st == "empty"
        and u not in empty_pw
        and any(n == u and can_login(sh) for n, _i, _s, sh in users)
    ]
    if empty_pw:
        out.append(
            Finding(
                "acct.empty_pw",
                "accounts",
                "critical",
                _T("Облікові записи без пароля"),
                _T(
                    "Типово так постачаються образи Buildroot: root без пароля. Через консоль, telnet чи SSH "
                    "(якщо дозволено) будь-хто заходить без перевірки."
                ),
                ", ".join(empty_pw),
                "\n".join(as_root(facts, "passwd " + shlex.quote(u)) for u in empty_pw),
            )
        )
    elif shadow or (users and all(st != "hash" for _u, _i, st, _sh in users)):
        # без /etc/shadow порожній пароль видно лише в /etc/passwd (поле порожнє, а не «x»)
        out.append(
            Finding(
                "acct.empty_pw", "accounts", "ok", _T("Порожніх паролів не знайдено")
            )
        )

    in_passwd = [u for u, _uid, st, _sh in users if st == "hash"]
    if in_passwd:
        out.append(
            Finding(
                "acct.passwd_hashes",
                "accounts",
                "high",
                _T("Хеші паролів лежать у /etc/passwd"),
                _T(
                    "/etc/passwd читають усі користувачі, тож хеш можна забрати й підібрати офлайн. Хеші мають "
                    "бути в /etc/shadow, доступному лише root."
                ),
                ", ".join(in_passwd),
                as_root(facts, "pwconv"),
                _T(
                    "Якщо pwconv немає (BusyBox), увімкніть shadow-паролі в конфігурації образу "
                    "й перезберіть його."
                ),
            )
        )

    weak_users = [
        u for u, (st, a) in shadow.items() if st == "set" and a in ("des", "1")
    ]
    weak_hash = [
        f"{u} ({'DES' if shadow[u][1] == 'des' else 'MD5'})" for u in weak_users
    ]
    if weak_hash:
        out.append(
            Finding(
                "acct.weak_hash",
                "accounts",
                "medium",
                _T("Паролі збережено застарілим хешем"),
                _T(
                    "MD5 і DES-crypt підбираються на відеокарті за хвилини. Після зміни пароля він збережеться "
                    "сучасним алгоритмом (SHA-512 / yescrypt)."
                ),
                ", ".join(weak_hash),
                "\n".join("sudo passwd " + shlex.quote(u) for u in weak_users),
            )
        )

    nopw_rules = [r.strip() for r in facts.get("nopasswd", []) if r.strip()]
    if nopw_rules or first(facts, "sudo_nopw") == "1":
        ev = (
            "\n".join(nopw_rules)
            if nopw_rules
            else _TF("sudo -n true для {0} виконується без пароля", sess_user)
        )
        out.append(
            Finding(
                "acct.sudo_nopasswd",
                "accounts",
                "medium",
                _T("sudo без пароля (NOPASSWD)"),
                _T(
                    "Хто отримав доступ до сесії — через вкрадений ключ чи вразливий сервіс — одразу стає root, "
                    "не знаючи пароля. На Raspberry Pi OS це типове правило для pi."
                ),
                ev,
                _sudoers_fix(nopw_rules),
                _T(
                    "Приберіть NOPASSWD у знайденому правилі. Редагуйте лише через visudo — він перевіряє синтаксис."
                ),
            )
        )
    elif first(facts, "sudoers_read") or first(facts, "sudo_nopw") == "0":
        out.append(
            Finding("acct.sudo_nopasswd", "accounts", "ok", _T("sudo вимагає пароль"))
        )

    groups = first(facts, "groups").split()
    priv = [g for g in ("disk", "lxd", "shadow") if g in groups]
    if priv:
        out.append(
            Finding(
                "acct.priv_groups",
                "accounts",
                "high",
                _T("Користувач у групах, рівних root"),
                _T(
                    "Група disk дає прямий доступ до дисків, lxd — запуск привілейованих контейнерів, shadow — "
                    "читання хешів паролів. Будь-яка з них еквівалентна root."
                ),
                _TF("{0}: {1}", sess_user, ", ".join(priv)),
                "\n".join(
                    f"sudo gpasswd -d {shlex.quote(sess_user)} {g}" for g in priv
                ),
            )
        )
    return out


def _sudoers_fix(rules: list[str]) -> str:
    """visudo для кожного файла з правилом NOPASSWD (рядки зонда «файл:правило»); без файлів — пошук."""
    files = sorted(
        {r.partition(":")[0] for r in rules if r.startswith("/") and ":" in r}
    )
    if not files:
        return "sudo grep -rn NOPASSWD /etc/sudoers /etc/sudoers.d/"
    return "\n".join("sudo visudo -f " + shlex.quote(f) for f in files)


def _risky_ports() -> dict[tuple[str, int], tuple[str, str, str, str]]:
    """(протокол, порт) → (назва, важливість, чому небезпечно, як виправити)."""
    off = _T("Вимкніть службу або обмежте її адресою 127.0.0.1 / файрволом.")
    return {
        ("tcp", 23): (
            "Telnet",
            "critical",
            _T(
                "Telnet передає логін і пароль відкритим текстом. На образах Buildroot telnetd часто "
                "дає root без пароля."
            ),
            off,
        ),
        ("tcp", 5555): (
            "ADB",
            "critical",
            _T(
                "ADB через мережу дає root-shell без жодної автентифікації. Типово для плат Luckfox "
                "і Rockchip."
            ),
            _T("Залиште ADB лише через USB або вимкніть adbd."),
        ),
        ("tcp", 2375): (
            "Docker API",
            "critical",
            _T("Відкритий Docker API без TLS = root на плату для будь-кого в мережі."),
            off,
        ),
        ("tcp", 21): (
            "FTP",
            "high",
            _T("FTP передає паролі відкритим текстом. Використовуйте SFTP."),
            off,
        ),
        ("udp", 69): (
            "TFTP",
            "high",
            _T("TFTP не має автентифікації: будь-хто може читати й писати файли."),
            off,
        ),
        ("tcp", 5900): (
            "VNC",
            "high",
            _T(
                "VNC часто має слабкий пароль і без шифрування. Відкривайте його через SSH-тунель."
            ),
            off,
        ),
        ("tcp", 5901): (
            "VNC",
            "high",
            _T(
                "VNC часто має слабкий пароль і без шифрування. Відкривайте його через SSH-тунель."
            ),
            off,
        ),
        ("tcp", 6379): (
            "Redis",
            "high",
            _T("Redis типово без пароля: дані й навіть запис файлів доступні всім."),
            off,
        ),
        ("tcp", 502): (
            "Modbus TCP",
            "high",
            _T(
                "Modbus не має автентифікації: будь-хто в мережі може писати регістри обладнання."
            ),
            off,
        ),
        ("tcp", 1883): (
            "MQTT",
            "medium",
            _T(
                "MQTT без TLS; якщо не налаштовано паролі, будь-хто читає й публікує повідомлення "
                "(у т.ч. команди пристроям). Перевірте allow_anonymous false."
            ),
            off,
        ),
        ("tcp", 3306): (
            "MySQL/MariaDB",
            "medium",
            _T("База даних доступна з мережі."),
            off,
        ),
        ("tcp", 5432): (
            "PostgreSQL",
            "medium",
            _T("База даних доступна з мережі."),
            off,
        ),
        ("tcp", 445): (
            "SMB",
            "medium",
            _T("Спільні папки Samba доступні з мережі."),
            off,
        ),
        ("tcp", 139): (
            "NetBIOS",
            "medium",
            _T("Спільні папки Samba доступні з мережі."),
            off,
        ),
        ("udp", 161): (
            "SNMP",
            "medium",
            _T("SNMP v1/v2 з community «public» видає багато даних про систему."),
            off,
        ),
        ("tcp", 1880): (
            "Node-RED",
            "medium",
            _T(
                "Редактор Node-RED без пароля дозволяє виконувати довільний код на платі."
            ),
            off,
        ),
        ("tcp", 111): (
            "rpcbind",
            "low",
            _T("rpcbind потрібен лише для NFS; інакше це зайвий відкритий порт."),
            off,
        ),
    }


def _network_checks(
    facts: dict[str, list[str]], listeners: list[Listener], deep: bool
) -> list[Finding]:
    out: list[Finding] = []
    table = _risky_ports()
    exposed = [ln for ln in listeners if ln.exposed]
    flagged: set[tuple[str, int]] = set()
    for ln in exposed:
        key = (ln.proto, ln.port)
        if key not in table or key in flagged:
            continue
        flagged.add(key)
        name, sev, why, fix_note = table[key]
        same = [x.text() for x in exposed if (x.proto, x.port) == key]
        out.append(
            Finding(
                f"net.port.{ln.proto}{ln.port}",
                "network",
                sev,
                _TF("{0} відкрито для мережі (порт {1})", name, ln.port),
                why,
                "\n".join(same),
                _service_fix(ln),
                fix_note,
            )
        )
    if listeners:
        if not flagged:
            out.append(
                Finding(
                    "net.risky",
                    "network",
                    "ok",
                    _T("Ризикових відкритих служб не знайдено"),
                )
            )
        lines = sorted({ln.text() for ln in exposed})
        out.append(
            Finding(
                "net.listeners",
                "network",
                "info",
                _TF("Порти, доступні з мережі: {0}", len(lines)),
                _T(
                    "Кожен відкритий порт — потенційний вхід. Залиште лише ті служби, якими справді користуєтесь."
                ),
                "\n".join(lines) or _T("Немає — лише loopback"),
            )
        )

    if first(facts, "fw_checked") or facts.get("fw_svc"):
        fw = _firewall_state(facts)
        if fw:
            out.append(
                Finding(
                    "net.firewall", "network", "ok", _TF("Файрвол активний: {0}", fw)
                )
            )
        elif first(facts, "fw_checked"):
            nonssh = [
                ln for ln in exposed if ln.port not in (22,) and ln.proto == "tcp"
            ]
            out.append(
                Finding(
                    "net.firewall",
                    "network",
                    "medium" if nonssh else "low",
                    _T("Файрвол не налаштовано"),
                    _T(
                        "Без файрвола кожна служба, що випадково слухає на 0.0.0.0, одразу доступна з мережі. "
                        "Простий набір правил «дозволити SSH, решту заборонити» закриває такі помилки."
                    ),
                    _firewall_evidence(facts),
                    "sudo apt install ufw\nsudo ufw allow OpenSSH\nsudo ufw enable"
                    if first(facts, "pm") == "apt"
                    else "",
                    _T(
                        "Спершу дозвольте SSH, інакше після ввімкнення файрвола зв'язок обірветься."
                    ),
                )
            )
    elif not deep:
        pass
    return out


def _service_fix(ln: Listener) -> str:
    unit = {
        23: "telnet.socket inetd",
        21: "vsftpd",
        5900: "vncserver-x11-serviced",
        5901: "vncserver-x11-serviced",
        6379: "redis-server",
        1883: "mosquitto",
        3306: "mariadb",
        5432: "postgresql",
        445: "smbd",
        139: "nmbd",
        161: "snmpd",
        111: "rpcbind.socket rpcbind",
        1880: "nodered",
        2375: "docker",
        5555: "adbd",
    }.get(ln.port)
    if ln.port in (2375,):
        return (
            "sudo grep -rn 'tcp://' /etc/docker/daemon.json /etc/systemd/system/docker.service.d/ "
            "/lib/systemd/system/docker.service"
        )
    if unit:
        return f"sudo systemctl disable --now {unit}"
    return f"sudo ss -tulnp | grep ':{ln.port} '"


def _firewall_state(facts: dict[str, list[str]]) -> str:
    ufw = first(facts, "fw_ufw").lower()
    if "status: active" in ufw:
        return "ufw"
    nft = first(facts, "fw_nft")
    if nft:
        n, _c, pol = nft.partition(":")
        if (as_int(n, 0) or 0) > 0 or pol.strip() == "drop":
            return "nftables"
    ipt_pol = first(facts, "fw_ipt_policy").upper()
    ipt_rules = as_int(first(facts, "fw_ipt_rules"), 0) or 0
    if ipt_pol in ("DROP", "REJECT") or ipt_rules > 0:
        return "iptables"
    svc = [s for s in facts.get("fw_svc", []) if s in ("ufw", "firewalld", "nftables")]
    if svc and not first(facts, "fw_checked"):
        return svc[0]
    return ""


def _firewall_evidence(facts: dict[str, list[str]]) -> str:
    rows = []
    if "fw_ufw" in facts:
        rows.append(f"ufw: {first(facts, 'fw_ufw') or '—'}")
    if "fw_nft" in facts:
        n, _c, pol = first(facts, "fw_nft").partition(":")
        rows.append(f"nftables: input rules {n or 0}, policy {pol or '—'}")
    if "fw_ipt_policy" in facts:
        rows.append(
            f"iptables: INPUT policy {first(facts, 'fw_ipt_policy') or '—'}, "
            f"rules {first(facts, 'fw_ipt_rules') or 0}"
        )
    return "\n".join(rows) or _T("Не знайдено ufw, nftables чи iptables")


def _update_checks(facts: dict[str, list[str]]) -> list[Finding]:
    out: list[Finding] = []
    pm = first(facts, "pm")
    now = as_int(first(facts, "now")) or int(time.time())
    if pm == "apt":
        sec = as_int(first(facts, "apt_sec"), 0) or 0
        upg = as_int(first(facts, "apt_upg"), 0) or 0
        stamp = as_int(first(facts, "apt_stamp"))
        age_days = (now - stamp) // 86400 if stamp else None
        age = (
            _TF("Список пакетів оновлено {0} дн. тому", age_days)
            if age_days is not None
            else ""
        )
        if sec:
            out.append(
                Finding(
                    "upd.security",
                    "updates",
                    "high",
                    _TF("Доступні оновлення безпеки: {0}", sec),
                    _T(
                        "Це виправлення вже відомих вразливостей — інструкції з їх використання публічні."
                    ),
                    "\n".join(
                        p for p in (_TF("Усього доступно оновлень: {0}", upg), age) if p
                    ),
                    "sudo apt update && sudo apt upgrade",
                )
            )
        elif upg:
            out.append(
                Finding(
                    "upd.pending",
                    "updates",
                    "low",
                    _TF("Доступні оновлення пакетів: {0}", upg),
                    _T(
                        "Оновлень безпеки серед них немає, але старі версії накопичують відомі помилки."
                    ),
                    age,
                    "sudo apt update && sudo apt upgrade",
                )
            )
        else:
            out.append(
                Finding(
                    "upd.security",
                    "updates",
                    "ok",
                    _T("Система оновлена"),
                    evidence=age,
                )
            )
        if age_days is not None and age_days > STALE_APT_DAYS:
            out.append(
                Finding(
                    "upd.stale",
                    "updates",
                    "low",
                    _TF("Список пакетів не оновлювався {0} дн.", age_days),
                    _T(
                        "Кількість доступних оновлень рахується за застарілим списком — справжня може бути більшою."
                    ),
                    age,
                    "sudo apt update",
                )
            )
        if first(facts, "uu") != "1" or not first(facts, "uu_on"):
            out.append(
                Finding(
                    "upd.unattended",
                    "updates",
                    "low",
                    _T("Автоматичні оновлення безпеки вимкнено"),
                    _T(
                        "Плата, що працює місяцями без нагляду, лишається з відомими вразливостями. "
                        "unattended-upgrades ставить лише оновлення безпеки."
                    ),
                    _T("unattended-upgrades не встановлено")
                    if first(facts, "uu") != "1"
                    else _T("unattended-upgrades встановлено, але не ввімкнено"),
                    "sudo apt install unattended-upgrades\nsudo dpkg-reconfigure -plow unattended-upgrades",
                    _T(
                        "На платах з обмеженим ресурсом SD-карти це теж прийнятно: оновлень безпеки небагато."
                    ),
                )
            )
        else:
            out.append(
                Finding(
                    "upd.unattended",
                    "updates",
                    "ok",
                    _T("Автоматичні оновлення безпеки ввімкнено"),
                )
            )
    elif pm == "none":
        out.append(
            Finding(
                "upd.no_pm",
                "updates",
                "info",
                _T("Немає менеджера пакетів"),
                _T(
                    "Схоже на Buildroot / Yocto: оновлення безпеки приходять лише разом з новим образом прошивки. "
                    "Стежте за версією SDK і перезбирайте образ."
                ),
                first(facts, "os"),
            )
        )
    elif pm:
        out.append(
            Finding(
                "upd.other_pm",
                "updates",
                "info",
                _TF("Менеджер пакетів {0}", pm),
                _T(
                    "Кількість оновлень для цього менеджера не перевіряється — оновіть систему вручну."
                ),
                "",
                {
                    "opkg": "opkg update && opkg list-upgradable",
                    "apk": "apk update && apk upgrade",
                    "dnf": "sudo dnf upgrade --security",
                    "yum": "sudo yum update --security",
                }.get(pm, ""),
            )
        )

    if first(facts, "reboot_required"):
        out.append(
            Finding(
                "upd.reboot",
                "updates",
                "medium",
                _T("Потрібне перезавантаження"),
                _T(
                    "Оновлення ядра чи бібліотек встановлено, але вони не діють, доки плата не перезавантажиться."
                ),
                "/var/run/reboot-required",
                "sudo reboot",
            )
        )
    uptime = as_int(first(facts, "uptime"))
    kernel = first(facts, "kernel")
    if kernel:
        days = uptime // 86400 if uptime is not None else None
        ev = _TF("Ядро {0}", kernel) + (
            ("\n" + _TF("Працює без перезавантаження: {0} дн.", days))
            if days is not None
            else ""
        )
        if days is not None and days > LONG_UPTIME_DAYS:
            out.append(
                Finding(
                    "sys.uptime",
                    "updates",
                    "low",
                    _TF("Плата не перезавантажувалась {0} дн.", days),
                    _T(
                        "За цей час ядро майже напевно отримало виправлення безпеки, які ще не діють."
                    ),
                    ev,
                    "sudo reboot",
                )
            )
        else:
            out.append(
                Finding(
                    "sys.kernel",
                    "updates",
                    "info",
                    _TF("Ядро {0}", kernel),
                    evidence=ev,
                )
            )
    aslr = first(facts, "aslr")
    if aslr and aslr != "2":
        out.append(
            Finding(
                "sys.aslr",
                "updates",
                "low",
                _T("Рандомізацію адрес (ASLR) послаблено"),
                _T(
                    "ASLR ускладнює експлуатацію помилок у програмах. На деяких образах його вимикають для "
                    "налагодження й забувають увімкнути."
                ),
                f"kernel.randomize_va_space = {aslr}",
                "echo 'kernel.randomize_va_space = 2' | sudo tee /etc/sysctl.d/90-aslr.conf\nsudo sysctl --system",
            )
        )
    return out


def _service_checks(
    facts: dict[str, list[str]], listeners: list[Listener]
) -> list[Finding]:
    out: list[Finding] = []
    procs = set(facts.get("proc", []))
    open_ports = {ln.port for ln in listeners if ln.exposed}
    if procs & {"telnetd", "utelnetd", "inetd", "xinetd"} and 23 not in open_ports:
        names = ", ".join(sorted(procs & {"telnetd", "utelnetd", "inetd", "xinetd"}))
        out.append(
            Finding(
                "svc.telnetd",
                "services",
                "high",
                _T("Запущено telnetd / inetd"),
                _T(
                    "Telnet передає паролі відкритим текстом, а на образах Buildroot часто пускає root без пароля."
                ),
                names,
                "sudo systemctl disable --now inetd telnet.socket"
                if first(facts, "systemd")
                else "ls /etc/init.d/ | grep -i -E 'telnet|inetd'",
                _T(
                    "На Buildroot приберіть init-скрипт telnetd (або вимкніть telnetd у конфігурації BusyBox) "
                    "і перезберіть образ."
                ),
            )
        )
    if "adbd" in procs and 5555 not in open_ports:
        out.append(
            Finding(
                "svc.adbd",
                "services",
                "info",
                _T("Запущено adbd (ADB через USB)"),
                _T(
                    "Через USB-кабель ADB дає root-shell без пароля. Для плати, що стоїть у доступному місці, "
                    "вимкніть adbd у робочому образі."
                ),
                "adbd",
            )
        )
    units = facts.get("svc", [])
    unneeded = [u for u in units if u not in ("telnet.socket", "inetd", "xinetd")]
    if unneeded:
        out.append(
            Finding(
                "svc.unneeded",
                "services",
                "info",
                _T("Увімкнено служби, які часто не потрібні на платі"),
                _T(
                    "Кожна служба — це відкритий порт або зайвий код у пам'яті. Вимкніть ті, якими не "
                    "користуєтесь (принтер, Bluetooth, mDNS, модем…)."
                ),
                ", ".join(unneeded),
                "\n".join(
                    "sudo systemctl disable --now " + shlex.quote(u) for u in unneeded
                ),
                _T(
                    "Вимикайте лише те, що точно не потрібно: avahi відповідає за <hostname>.local."
                ),
            )
        )
    return out


STD_SUID_DIRS = (
    "/bin/",
    "/sbin/",
    "/usr/bin/",
    "/usr/sbin/",
    "/usr/lib/",
    "/usr/libexec/",
)


def _file_checks(facts: dict[str, list[str]]) -> list[Finding]:
    out: list[Finding] = []
    ww = [p for p in facts.get("ww", []) if p.strip()]
    if ww:
        out.append(
            Finding(
                "file.ww_etc",
                "files",
                "high",
                _T("Файли в /etc доступні на запис усім"),
                _T(
                    "Будь-який процес чи користувач може змінити ці файли конфігурації — а через них і поведінку "
                    "служб, що працюють від root."
                ),
                "\n".join(ww),
                "\n".join("sudo chmod o-w " + shlex.quote(p) for p in ww[:20]),
            )
        )
    elif "done" in facts:
        out.append(
            Finding(
                "file.ww_etc",
                "files",
                "ok",
                _T("У /etc немає файлів із записом для всіх"),
            )
        )
    suid = [p for p in facts.get("suid", []) if p.strip()]
    odd = [p for p in suid if not p.startswith(STD_SUID_DIRS)]
    bb = [p for p in suid if p.rsplit("/", 1)[-1] == "busybox"]
    if odd:
        out.append(
            Finding(
                "file.suid_odd",
                "files",
                "medium",
                _T("SUID-програми в незвичних місцях"),
                _T(
                    "SUID-файл виконується з правами власника (зазвичай root). У /home, /tmp чи /opt такі файли "
                    "часто лишаються після експериментів або є слідом зламу."
                ),
                "\n".join(odd),
                "\n".join("sudo chmod u-s " + shlex.quote(p) for p in odd[:20]),
                _T("Перевірте кожен файл перед зміною прав."),
            )
        )
    if bb:
        out.append(
            Finding(
                "file.suid_busybox",
                "files",
                "medium",
                _T("BusyBox має біт SUID"),
                _T(
                    "Якщо BusyBox зібрано без FEATURE_SUID_CONFIG, SUID на ньому дає root усім його аплетам "
                    "(sh, vi, cp…)."
                ),
                "\n".join(bb),
                "\n".join(as_root(facts, "chmod u-s " + shlex.quote(p)) for p in bb),
            )
        )
    if suid and not odd and not bb:
        out.append(
            Finding(
                "file.suid_odd",
                "files",
                "ok",
                _T("SUID-програми лише в системних каталогах"),
                evidence=_TF("Усього SUID-програм: {0}", len(suid)),
            )
        )
    return out


def _docker_checks(
    facts: dict[str, list[str]], listeners: list[Listener]
) -> list[Finding]:
    out: list[Finding] = []
    groups = first(facts, "groups").split()
    sock = first(facts, "docker_sock")
    has_docker = bool(
        first(facts, "has_docker") or sock or "dockerd" in facts.get("proc", [])
    )
    if not has_docker:
        return out
    user = first(facts, "user")
    if "docker" in groups and user != "root":
        out.append(
            Finding(
                "docker.group",
                "docker",
                "medium",
                _T("Користувач у групі docker"),
                _T(
                    "Група docker рівнозначна root: `docker run -v /:/host` дає повний доступ до файлів плати без "
                    "пароля sudo. Прийнятно для плати розробника, але не для пристрою в полі."
                ),
                _TF("{0}: docker", user),
                f"sudo gpasswd -d {shlex.quote(user)} docker",
            )
        )
    mode = sock.split(":", 1)[0]
    if mode and (mode[-1:] in "2367" if mode.isdigit() else mode[7:9] == "rw"):
        out.append(
            Finding(
                "docker.sock",
                "docker",
                "critical",
                _T("Сокет Docker доступний на запис усім"),
                _T("Будь-який процес на платі може керувати Docker і отримати root."),
                f"/var/run/docker.sock {sock}",
                "sudo chmod 660 /var/run/docker.sock",
            )
        )
    tcp = [h for h in facts.get("docker_host", [])]
    tcp += [a for a in facts.get("args_dockerd", []) if "tcp://" in a]
    if tcp and not any(ln.port == 2375 and ln.exposed for ln in listeners):
        tls = any("2376" in h or "tls" in h for h in tcp)
        out.append(
            Finding(
                "docker.tcp",
                "docker",
                "info" if tls else "high",
                _T("Docker API слухає TCP"),
                _T(
                    "Docker API через мережу без TLS дає root будь-кому, хто дістанеться порту."
                ),
                "\n".join(tcp),
                "sudo grep -rn 'tcp://' /etc/docker/daemon.json /etc/systemd/system/docker.service.d/",
            )
        )
    if not out:
        out.append(
            Finding(
                "docker.ok",
                "docker",
                "ok",
                _T("Docker налаштовано без очевидних ризиків"),
            )
        )
    return out


def skipped_checks(facts: dict[str, list[str]]) -> list[str]:
    """Перевірки, які без root не виконались (показуються як підказка до «Глибшої перевірки»)."""
    if first(facts, "uid") == "0":
        return []
    out = []
    if first(facts, "sshd") and not facts.get("sshT"):
        out.append(_T("фактичні налаштування sshd (sshd -T)"))
    if not first(facts, "shadow_read"):
        out.append(_T("порожні та слабкі паролі (/etc/shadow)"))
    if not first(facts, "sudoers_read") and first(facts, "has_sudo"):
        out.append(_T("правила sudo без пароля (sudoers)"))
    if not first(facts, "fw_checked"):
        out.append(_T("правила файрвола"))
    return out


def evaluate(
    facts: dict[str, list[str]], ctx: AuditContext | None = None
) -> list[Finding]:
    """Факти зонда → знахідки, відсортовані за категорією і важливістю."""
    ctx = ctx or AuditContext()
    users = parse_passwd(facts)
    listeners = parse_listeners(facts)
    findings = _ssh_checks(facts, users)
    ssh_pw = any(f.id == "ssh.password_auth" and f.severity != "ok" for f in findings)
    findings += _account_checks(facts, users, ctx, ssh_pw)
    findings += _network_checks(facts, listeners, ctx.deep)
    findings += _update_checks(facts)
    findings += _service_checks(facts, listeners)
    findings += _file_checks(facts)
    findings += _docker_checks(facts, listeners)
    skipped = skipped_checks(facts)
    if skipped:
        findings.append(
            Finding(
                "meta.partial",
                "meta",
                "info",
                _T("Частину перевірок виконано без sudo"),
                _T(
                    "Без прав root деякі файли й налаштування не видно. «Глибша перевірка (sudo)» нічого не змінює — "
                    "лише читає їх."
                ),
                "\n".join("• " + s for s in skipped),
            )
        )
    findings.sort(
        key=lambda f: (
            CATEGORIES.index(f.category) if f.category in CATEGORIES else 99,
            SEV_RANK.get(f.severity, 9),
        )
    )
    return findings


def score(findings: Iterable[Finding]) -> int:
    """100 − Σ штрафів (critical 30, high 15, medium 6, low 2), не менше 0; з критичною знахідкою — не вище 39."""
    items = list(findings)
    total = max(0, 100 - sum(PENALTY.get(f.severity, 0) for f in items))
    if any(f.severity == "critical" for f in items):
        total = min(total, CRITICAL_CAP)
    return total


def grade(value: int) -> str:
    for threshold, letter in GRADES:
        if value >= threshold:
            return letter
    return "F"


def run_audit(run: Callable[..., tuple[int, str]], ctx: AuditContext) -> AuditResult:
    """Виконує зонд одним викликом (з sudo, якщо ctx.deep) і оцінює результат. Обрив/порожній вивід → NetctlError."""
    code, out = run(PROBE_SCRIPT, ctx.deep)
    facts = parse_probe(out)
    if code == -1 or "v" not in facts:
        last = next((ln for ln in reversed(out.strip().splitlines()) if ln.strip()), "")
        raise NetctlError(last or _T("Плата не відповідає"))
    findings = evaluate(facts, ctx)
    s = score(findings)
    return AuditResult(
        findings,
        facts,
        ctx.deep or session_is_root(facts),
        s,
        grade(s),
        time.strftime("%Y-%m-%d %H:%M"),
        skipped_checks(facts),
    )


def paste_line(fix: str) -> str | None:
    """Команди виправлення → один рядок для вставки в термінал без виконання (None — лише копіювати).

    Кожен рядок наших виправлень — самостійна команда, і наступну має сенс виконувати лише після успіху
    попередньої, тому з'єднуємо через « && ». Heredoc, продовження рядка «\\» і коментарі так не з'єднати —
    для них None."""
    lines = [ln.strip() for ln in strip_controls(fix).split("\n") if ln.strip()]
    if not lines:
        return None
    if any("<<" in ln or ln.endswith("\\") or ln.startswith("#") for ln in lines):
        return None
    return " && ".join(lines)


# ---------------------------------------------------------------- звіти


def _meta_rows(res: AuditResult) -> list[tuple[str, str]]:
    f = res.facts
    return [
        (k, v)
        for k, v in (
            (_T("Пристрій"), res.host),
            (_T("Користувач"), res.user),
            (_T("Система"), first(f, "os")),
            (_T("Ядро"), first(f, "kernel")),
            (_T("Час перевірки"), res.finished_at),
            (_T("Режим"), _T("глибока (sudo)") if res.deep else _T("звичайна")),
        )
        if v
    ]


def report_markdown(res: AuditResult) -> str:
    lines = [f"# {_T('Аудит безпеки')} — {res.host or '?'}", ""]
    lines += [f"- **{k}:** {v}" for k, v in _meta_rows(res)]
    lines += [
        f"- **{_T('Оцінка')}:** {res.score}/100 ({res.grade})",
        "",
        f"> {_T('Аудит лише читав налаштування й нічого не змінював на пристрої.')}",
        "",
    ]
    for cat in CATEGORIES:
        items = [x for x in res.findings if x.category == cat]
        if not items:
            continue
        lines += [f"## {category_title(cat)}", ""]
        for x in items:
            lines += [f"### [{severity_label(x.severity)}] {x.title}", ""]
            if x.explanation:
                lines += [x.explanation, ""]
            if x.evidence:
                lines += [f"**{_T('Що знайдено')}:**", "", "```", x.evidence, "```", ""]
            if x.fix or x.fix_note:
                lines += [f"**{_T('Як виправити')}:**", ""]
                if x.fix_note:
                    lines += [x.fix_note, ""]
                if x.fix:
                    lines += ["```sh", x.fix, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def report_html(res: AuditResult) -> str:
    """Самодостатній HTML (без CDN) у світлій темі з дизайн-токенів."""
    t = theme.tok(False)
    sev_col = {
        "critical": t["danger"],
        "high": t["danger"],
        "medium": t["warning"],
        "low": t["neutral"],
        "info": t["info"],
        "ok": t["success"],
    }
    e = html.escape
    counts = res.counts()
    chips = "".join(
        f'<span class="chip" style="color:{sev_col[s]};border-color:{sev_col[s]}">'
        f"{e(severity_label(s))}: {counts[s]}</span>"
        for s in SEVERITIES
        if counts[s]
    )
    meta = "".join(
        f"<div><span>{e(k)}</span><b>{e(v)}</b></div>" for k, v in _meta_rows(res)
    )
    ring_col = (
        t["success"]
        if res.score >= 90
        else t["warning"]
        if res.score >= 60
        else t["danger"]
    )
    body = []
    for cat in CATEGORIES:
        items = [x for x in res.findings if x.category == cat]
        if not items:
            continue
        body.append(f"<h2>{e(category_title(cat))}</h2>")
        for x in items:
            col = sev_col.get(x.severity, t["neutral"])
            parts = [
                f'<div class="f" style="border-left-color:{col}">',
                (
                    f'<div class="h"><span class="sev" style="color:{col}">{e(severity_label(x.severity))}</span>'
                    f"<b>{e(x.title)}</b></div>"
                ),
            ]
            if x.explanation:
                parts.append(f"<p>{e(x.explanation)}</p>")
            if x.evidence:
                parts.append(
                    f"<div class='lbl'>{e(_T('Що знайдено'))}</div><pre>{e(x.evidence)}</pre>"
                )
            if x.fix_note:
                parts.append(
                    f"<div class='lbl'>{e(_T('Як виправити'))}</div><p>{e(x.fix_note)}</p>"
                )
            if x.fix:
                if not x.fix_note:
                    parts.append(f"<div class='lbl'>{e(_T('Як виправити'))}</div>")
                parts.append(f"<pre class='fix'>{e(x.fix)}</pre>")
            parts.append("</div>")
            body.append("".join(parts))
    css = (
        f"body{{font-family:Inter,'Segoe UI',system-ui,sans-serif;background:{t['bg_window']};color:{t['text']};"
        f"margin:0;padding:32px;font-size:14px;line-height:1.5}}"
        f".wrap{{max-width:920px;margin:0 auto}}"
        f".top{{display:flex;gap:24px;align-items:center;background:{t['surface']};border:1px solid {t['border']};"
        f"border-radius:{RADIUS['lg']}px;padding:20px}}"
        f".score{{font-size:40px;font-weight:700;color:{ring_col};min-width:110px;text-align:center}}"
        f".score small{{display:block;font-size:13px;color:{t['text_secondary']};font-weight:600}}"
        f".meta{{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:4px 16px}}"
        f".meta span{{color:{t['text_secondary']};font-size:12px;display:block}}"
        f".chip{{display:inline-block;border:1px solid;border-radius:11px;padding:1px 10px;margin:8px 6px 0 0;"
        f"font-size:12px;font-weight:600}}"
        f".note{{color:{t['text_secondary']};font-size:13px;margin:12px 2px}}"
        f"h1{{font-size:24px;margin:0 0 16px}}h2{{font-size:16px;margin:28px 0 8px}}"
        f".f{{background:{t['surface']};border:1px solid {t['border']};border-left:4px solid;"
        f"border-radius:{RADIUS['md']}px;padding:12px 16px;margin:8px 0}}"
        f".h{{display:flex;gap:12px;align-items:baseline}}.sev{{font-size:12px;font-weight:700;min-width:80px}}"
        f".lbl{{font-size:12px;color:{t['text_secondary']};margin-top:8px;font-weight:600}}"
        f"p{{margin:4px 0}}pre{{background:{t['surface_alt']};border-radius:{RADIUS['md']}px;padding:8px 12px;"
        f"white-space:pre-wrap;font-family:'JetBrains Mono',Consolas,monospace;font-size:12.5px;margin:4px 0}}"
        f"pre.fix{{border:1px solid {t['border']}}}"
    )
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{e(_T('Аудит безпеки'))} — {e(res.host)}</title>"
        f"<style>{css}</style></head><body><div class='wrap'><h1>{e(_T('Аудит безпеки'))}</h1>"
        f"<div class='top'><div class='score'>{res.score}<small>{e(_T('Оцінка'))} {e(res.grade)}</small></div>"
        f"<div><div class='meta'>{meta}</div>{chips}</div></div>"
        f"<div class='note'>{e(_T('Аудит лише читав налаштування й нічого не змінював на пристрої.'))}</div>"
        f"{''.join(body)}</div></body></html>"
    )


# ---------------------------------------------------------------- віджети


def _on_color(bg: str) -> str:
    return (
        "#ffffff"
        if theme.contrast("#ffffff", bg) >= theme.contrast("#000000", bg)
        else "#000000"
    )


def severity_colors(sev: str) -> tuple[str, str, str]:
    """(текст, тло, рамка) пігулки важливості з токенів поточної теми."""
    t = theme.tok()
    if sev == "critical":
        return _on_color(t["danger"]), t["danger"], t["danger"]
    name = {
        "high": "danger",
        "medium": "warning",
        "low": "neutral",
        "info": "info",
        "ok": "success",
    }.get(sev, "neutral")
    return t[name], t[f"{name}_soft"], t[f"{name}_border"]


class SeverityPill(QLabel):
    """Пігулка важливості фіксованої ширини (вирівнює заголовки в стовпчик)."""

    def __init__(self, sev: str, parent: QWidget | None = None):
        super().__init__(severity_label(sev), parent)
        self.sev = sev
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedWidth(84)
        self.restyle()

    def restyle(self) -> None:
        fg, bg, border = severity_colors(self.sev)
        self.setStyleSheet(
            f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {border}; border-radius: 10px;"
            f" padding: 2px 6px; font-size: {FONT_PX['caption']}px; font-weight: 600; }}"
        )


class ScoreRing(QWidget):
    """Кільце оцінки 0–100 з числом і літерою; None — ще не перевірено («—»)."""

    def __init__(self, size: int = 72, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.value: int | None = None
        self.letter = ""

    def set_score(self, value: int | None, letter: str = "") -> None:
        self.value, self.letter = value, letter
        self.update()

    def ring_color(self) -> QColor:
        if self.value is None:
            return theme.qcolor("border_strong")
        name = (
            "success"
            if self.value >= 90
            else "warning"
            if self.value >= 60
            else "danger"
        )
        return theme.qcolor(name)

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        stroke = max(5.0, w * 0.085)
        rect = QRectF(stroke / 2, stroke / 2, w - stroke, w - stroke)
        t = theme.tok()
        # доріжка помітна в обох темах: колір тексту, ледь підмішаний до тла картки
        pen = QPen(QColor(theme.mix(t["surface"], t["text"], 0.12)), stroke)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawEllipse(rect)
        if self.value is not None:
            pen.setColor(self.ring_color())
            p.setPen(pen)
            p.drawArc(rect, 90 * 16, -int(360 * 16 * max(0.01, self.value / 100)))
        p.setPen(theme.qcolor("text"))
        f = QFont(self.font())
        f.setPixelSize(int(w * 0.30))
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        num_rect = QRectF(0, w * 0.18, w, w * 0.42)
        p.drawText(
            num_rect,
            Qt.AlignmentFlag.AlignCenter,
            "—" if self.value is None else str(self.value),
        )
        if self.letter:
            f.setPixelSize(int(w * 0.17))
            f.setWeight(QFont.Weight.Bold)
            p.setFont(f)
            p.setPen(self.ring_color())
            p.drawText(
                QRectF(0, w * 0.58, w, w * 0.2),
                Qt.AlignmentFlag.AlignCenter,
                self.letter,
            )
        p.end()


class CodeBlock(QFrame):
    """Моноширинний блок (докази / команди) з можливістю виділення."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("codeblock")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        self.label = QLabel(text)
        self.label.setFont(mono_font(9.5))
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.label)
        t = theme.tok()
        self.setStyleSheet(
            f"QFrame#codeblock {{ background: {t['surface_alt']}; border: 1px solid {t['divider']};"
            f" border-radius: {RADIUS['md']}px; }} QFrame#codeblock QLabel {{ color: {t['text']};"
            f" background: transparent; }}"
        )


class Banner(QFrame):
    """Тонований рядок-повідомлення (kind: success | info | warning): іконка, заголовок, текст, необов'язкова дія."""

    def __init__(
        self,
        kind: str,
        icon: FIF,
        title: str,
        text: str,
        action: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.kind, self.icon = kind, icon
        self.setObjectName("auditbanner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 12, 10)
        lay.setSpacing(12)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(20, 20)
        lay.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = StrongBodyLabel(title)
        texts.addWidget(self.title)
        self.text = set_secondary(CaptionLabel(text))
        self.text.setWordWrap(True)
        self.text.setVisible(bool(text))
        texts.addWidget(self.text)
        lay.addLayout(texts, 1)
        self.button = TransparentPushButton(action)
        self.button.setVisible(bool(action))
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.restyle()

    def set_text(self, text: str) -> None:
        self.text.setText(text)
        self.text.setVisible(bool(text))

    def restyle(self) -> None:
        t = theme.tok()
        self.setStyleSheet(
            f"QFrame#auditbanner {{ background: {t[self.kind + '_soft']}; border: 1px solid"
            f" {t[self.kind + '_border']}; border-radius: {RADIUS['lg']}px; }}"
        )
        dpr = 2
        pm = QPixmap(QSize(20 * dpr, 20 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.icon.icon(color=QColor(t[self.kind])).paint(p, 0, 0, 20, 20)
        p.end()
        self.icon_label.setPixmap(pm)


class FindingRow(QFrame):
    """Рядок знахідки: пігулка, назва, короткий доказ, шеврон. Клік розгортає пояснення, докази й виправлення."""

    def __init__(
        self,
        finding: Finding,
        panel: AuditPanel,
        expanded: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.finding = finding
        self.panel = panel
        self.setObjectName("findingrow")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 12, 10)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.pill = SeverityPill(finding.severity)
        head.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.title = BodyLabel(finding.title)
        self.title.setWordWrap(True)
        texts.addWidget(self.title)
        summary = next(
            (
                ln
                for ln in (finding.evidence or "").split("\n")
                if ln.strip() and ln.strip() != finding.title
            ),
            "",
        )
        self.summary = set_secondary(CaptionLabel(summary))
        self.summary.setVisible(bool(summary))
        texts.addWidget(self.summary)
        head.addLayout(texts, 1)
        self.expandable = bool(
            finding.explanation or finding.fix or "\n" in finding.evidence
        )
        self.chevron = TransparentToolButton(FIF.CHEVRON_RIGHT_MED)
        self.chevron.setFixedSize(28, 28)
        self.chevron.setIconSize(QSize(12, 12))
        self.chevron.setToolTip(_T("Подробиці"))
        self.chevron.clicked.connect(self.toggle)
        self.chevron.setVisible(self.expandable)
        head.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)
        self.details: QWidget | None = None
        if self.expandable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restyle()
        if expanded and self.expandable:
            self.toggle()

    def _build_details(self) -> QWidget:
        f = self.finding
        box = QWidget()
        box.setCursor(Qt.CursorShape.ArrowCursor)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(96, 0, 16, 6)
        lay.setSpacing(6)
        if f.explanation:
            ex = BodyLabel(f.explanation)
            ex.setWordWrap(True)
            lay.addWidget(ex)
        if f.evidence:
            lay.addSpacing(4)
            lay.addWidget(self._caption(_T("Що знайдено")))
            lay.addWidget(CodeBlock(f.evidence))
        if f.fix or f.fix_note:
            lay.addSpacing(4)
            lay.addWidget(self._caption(_T("Як виправити")))
            if f.fix_note:
                note = set_secondary(CaptionLabel(f.fix_note))
                note.setWordWrap(True)
                lay.addWidget(note)
            if f.fix:
                lay.addWidget(CodeBlock(f.fix))
                row = QHBoxLayout()
                row.setSpacing(8)
                copy = PushButton(FIF.COPY, _T("Копіювати"))
                copy.clicked.connect(lambda: self.panel.copy_fix(f))
                row.addWidget(copy)
                if not f.fix_local and self.panel.can_paste():
                    paste = TransparentPushButton(
                        FIF.COMMAND_PROMPT, _T("Вставити в термінал")
                    )
                    paste.setToolTip(
                        _T(
                            "Команду буде вставлено без запуску — перегляньте її й натисніть Enter"
                        )
                    )
                    paste.clicked.connect(lambda: self.panel.paste_fix(f))
                    row.addWidget(paste)
                row.addStretch(1)
                lay.addLayout(row)
        return box

    @staticmethod
    def _caption(text: str) -> QLabel:
        lbl = set_secondary(CaptionLabel(text))
        set_font_px(lbl, FONT_PX["caption"], QFont.Weight.DemiBold)
        return lbl

    def is_expanded(self) -> bool:
        return self.details is not None and not self.details.isHidden()

    def toggle(self) -> None:
        if not self.expandable:
            return
        if self.details is None:
            self.details = self._build_details()
            self.layout().addWidget(self.details)  # type: ignore[union-attr]
            self.details.setVisible(False)
        show = self.details.isHidden()
        self.details.setVisible(show)
        self.chevron.setIcon(FIF.CHEVRON_DOWN_MED if show else FIF.CHEVRON_RIGHT_MED)
        self.summary.setVisible(not show and bool(self.summary.text()))
        self.panel.remember_expanded(self.finding.id, show)

    def mouseReleaseEvent(self, e: Any) -> None:
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() < 56:
            self.toggle()
        super().mouseReleaseEvent(e)

    def restyle(self) -> None:
        t = theme.tok()
        self.setStyleSheet(
            f"QFrame#findingrow {{ background: transparent; border: none;"
            f" border-radius: {RADIUS['lg'] - 1}px; }}"
            f"QFrame#findingrow:hover {{ background: {t['hover']}; }}"
        )


# ---------------------------------------------------------------- панель


class AuditPanel(QWidget):
    """Підсторінка «Безпека»: аудит лише для читання. host — SSHFileManager (ssh_client, connection_credentials,
    connected_user, log, _get_sudo_password, _sudo_pw_cache, terminal_insert). Хуки: on_connected /
    on_reconnected / on_disconnected / shutdown. inline=True — задача виконується синхронно (тести, офскрін);
    runner_factory(pw, is_root) підміняє виконавця."""

    #: ключі фільтра важливості в порядку пунктів ComboBox (тексти — у _build_toolbar)
    FILTERS = ("all", "critical", "high", "medium", "low")

    def __init__(self, host: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.inline = False
        self.runner_factory: Callable[
            [str | None, bool], Callable[..., tuple[int, str]]
        ] = self._ssh_runner
        self.result: AuditResult | None = None
        self.running = False
        self._expanded: set[str] = set()
        self._rows: list[FindingRow] = []
        self.state = ""
        # з останньої звичайної перевірки: сесія від root / sudo без пароля (після sudo-запуску uid уже 0)
        self._session_root = False
        self._nopasswd = False
        # покоління запуску: результати старих запусків (до перепідключення) не застосовуються
        self._gen = 0
        self._build()
        theme_changed(self)
        settings.changed.connect(self._on_settings)
        self._show_state("disconnected" if not self._connected() else "idle")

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
        col.addWidget(self._build_toolbar())
        self._style_header()

        self.empty = EmptyState(
            FIF.CERTIFICATE,
            _T("Підключіться до пристрою"),
            _T("Відкрийте SSH-сесію з платою, щоб перевірити її безпеку."),
        )
        self.idle = EmptyState(
            FIF.CERTIFICATE,
            _T("Перевірте безпеку плати"),
            _T(
                "Аудит перевіряє SSH, облікові записи, відкриті порти, оновлення, служби й права файлів. "
                "Він лише читає налаштування — на платі нічого не змінюється."
            ),
        )
        self.loading = QWidget()
        ll = QVBoxLayout(self.loading)
        ll.addStretch(1)
        ring = IndeterminateProgressRing()
        ring.setFixedSize(40, 40)
        ll.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
        self.loading_label = set_secondary(
            BodyLabel(_T("Перевіряю налаштування безпеки…"))
        )
        ll.addWidget(self.loading_label, 0, Qt.AlignmentFlag.AlignHCenter)
        ll.addStretch(1)
        self.error = EmptyState(
            FIF.INFO, _T("Не вдалося виконати перевірку"), "", _T("Повторити")
        )
        self.error.action_clicked.connect(lambda: self.start(False))
        self.all_good = Banner(
            "success",
            FIF.ACCEPT,
            _T("Проблем не знайдено"),
            _T("Усі перевірки пройдено. Повторюйте аудит після змін на платі."),
            _T("Показати пройдені"),
        )
        self.all_good.button.clicked.connect(lambda: self.hide_passed.setChecked(False))
        self.partial = Banner(
            "info", FIF.INFO, _T("Частину перевірок виконано без sudo"), ""
        )
        for w in (self.empty, self.idle, self.loading, self.error):
            w.setMinimumHeight(300)
        self.list_box = QWidget()
        self.list_lay = QVBoxLayout(self.list_box)
        self.list_lay.setContentsMargins(0, 0, 0, 0)
        self.list_lay.setSpacing(6)
        for w in (
            self.empty,
            self.idle,
            self.loading,
            self.error,
            self.partial,
            self.all_good,
            self.list_box,
        ):
            col.addWidget(w)

    def _build_header(self) -> QWidget:
        """Шапка-сітка: кільце | назва й підпис | кнопки; бейджі лічильників — другим рядком під текстом і
        кнопками (так шапка вміщається у вузьку вкладку SSH, ~800 px)."""
        box = QFrame()
        box.setObjectName("auditheader")
        self.header = box
        grid = QGridLayout(box)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        self.ring = ScoreRing(72)
        grid.addWidget(self.ring, 0, 0, 3, 1, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(
            set_font_px(
                SubtitleLabel(_T("Аудит безпеки")),
                FONT_PX["subtitle"] + 2,
                QFont.Weight.DemiBold,
            ),
            0,
            1,
        )
        # підпис і бейджі — на всю ширину під назвою й кнопками: у вузькій вкладці підпис переноситься, а не
        # обрізається висотою рядка з кнопками
        self.header_sub = set_secondary(CaptionLabel(_T("Немає підключення")))
        self.header_sub.setWordWrap(True)
        grid.addWidget(self.header_sub, 1, 1, 1, 2)
        self.badges_row = QHBoxLayout()
        self.badges_row.setSpacing(6)
        self.badges_row.setContentsMargins(0, 6, 0, 0)
        self.badges: dict[str, StatusBadge] = {}
        for sev, kind in (
            ("critical", "danger"),
            ("high", "danger"),
            ("medium", "warning"),
            ("low", "neutral"),
            ("ok", "success"),
        ):
            b = StatusBadge("", kind)
            b.hide()
            self.badges[sev] = b
            self.badges_row.addWidget(b)
        self.badges_row.addStretch(1)
        grid.addLayout(self.badges_row, 2, 1, 1, 2)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.busy_ring = IndeterminateProgressRing(start=False)
        self.busy_ring.setFixedSize(20, 20)
        self.busy_ring.setStrokeWidth(2)
        self.busy_ring.hide()
        self.btn_deep = PushButton(FIF.FINGERPRINT, _T("Глибша перевірка (sudo)"))
        self.btn_deep.setToolTip(
            _T(
                "Той самий аудит від root: sshd -T, /etc/shadow, sudoers, правила файрвола. Лише читання."
            )
        )
        self.btn_deep.clicked.connect(lambda: self.start(True))
        self.btn_run = PrimaryPushButton(FIF.PLAY, _T("Запустити аудит"))
        self.btn_run.clicked.connect(lambda: self.start(False))
        self.btn_export = TransparentToolButton(FIF.SAVE)
        self.btn_export.setToolTip(_T("Експортувати звіт (HTML / Markdown)"))
        self.btn_export.clicked.connect(self.export_dialog)
        for w in (self.busy_ring, self.btn_deep, self.btn_run, self.btn_export):
            btns.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(btns, 0, 2, Qt.AlignmentFlag.AlignRight)
        grid.setColumnStretch(1, 1)
        return box

    def _build_toolbar(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(12)
        self.filter = ComboBox()
        for text in (
            _T("Усі рівні"),
            _T("Лише критичні"),
            _T("Високі й вище"),
            _T("Середні й вище"),
            _T("Низькі й вище"),
        ):
            self.filter.addItem(text)
        self.filter.setMinimumWidth(170)
        self.filter.currentIndexChanged.connect(lambda _i: self.render())
        lay.addWidget(self.filter)
        self.hide_passed = CheckBox(_T("Сховати пройдені"))
        self.hide_passed.setChecked(True)
        self.hide_passed.stateChanged.connect(lambda _s: self.render())
        lay.addWidget(self.hide_passed)
        lay.addStretch(1)
        self.ro_icon = QLabel()
        self.ro_icon.setFixedSize(16, 16)
        lay.addWidget(self.ro_icon)
        self.ro_note = set_secondary(
            CaptionLabel(_T("Лише читання: аудит нічого не змінює на платі"))
        )
        self.ro_note.setToolTip(
            _T("Виправлення — це команди, які ви переглядаєте й запускаєте самі.")
        )
        lay.addWidget(self.ro_note)
        self.toolbar = w
        return w

    def _style_header(self) -> None:
        t = theme.tok()
        self.header.setStyleSheet(
            f"QFrame#auditheader {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        dpr = 2
        pm = QPixmap(QSize(16 * dpr, 16 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        FIF.VPN.icon(color=QColor(t["text_secondary"])).paint(p, 0, 0, 16, 16)
        p.end()
        self.ro_icon.setPixmap(pm)

    # ------------------------------------------------------------ стани / рендер
    def _show_state(self, state: str) -> None:
        """disconnected | idle | loading | error | content."""
        self.state = state
        self.empty.setVisible(state == "disconnected")
        self.idle.setVisible(state == "idle")
        self.loading.setVisible(state == "loading")
        self.error.setVisible(state == "error")
        content = state == "content"
        self.list_box.setVisible(content)
        if not content:
            self.all_good.setVisible(False)
            self.partial.setVisible(False)
        self.toolbar.setVisible(content)
        connected = state != "disconnected"
        self.btn_run.setEnabled(connected and not self.running)
        self.btn_export.setEnabled(content and self.result is not None)
        self.btn_deep.setEnabled(connected and not self.running)
        self.btn_deep.setVisible(not self._session_root)
        if state in ("disconnected", "idle", "error") and self.result is None:
            self.ring.set_score(None)
            for b in self.badges.values():
                b.hide()

    def _render_header(self) -> None:
        res = self.result
        if res is None:
            self.ring.set_score(None)
            return
        self.ring.set_score(res.score, res.grade)
        f = res.facts
        if session_is_root(res.facts):
            mode = _T("сесія від root")
        elif res.deep:
            mode = _T("глибока перевірка (sudo)")
        else:
            mode = _T("звичайна перевірка")
        parts = [
            res.host,
            res.user,
            first(f, "os"),
            _TF("перевірено {0}", res.finished_at[-5:]),
            mode,
        ]
        self.header_sub.setText(" · ".join(p for p in parts if p))
        counts = res.counts()
        labels = {
            "critical": _TF("Критичні: {0}", counts["critical"]),
            "high": _TF("Високі: {0}", counts["high"]),
            "medium": _TF("Середні: {0}", counts["medium"]),
            "low": _TF("Низькі: {0}", counts["low"]),
            "ok": _TF("Пройдено: {0}", counts["ok"]),
        }
        problems = sum(counts[s] for s in ("critical", "high", "medium", "low"))
        for sev, badge in self.badges.items():
            badge.set(
                labels[sev] if sev != "ok" or problems else _T("Проблем не знайдено"),
                badge.kind(),
            )
            badge.setVisible(counts[sev] > 0 or (sev == "ok" and not problems))

    def visible_findings(self) -> list[Finding]:
        if self.result is None:
            return []
        key = self.FILTERS[max(0, self.filter.currentIndex())]
        limit = SEV_RANK.get(key, len(SEVERITIES))
        hide_ok = self.hide_passed.isChecked()
        out = []
        for f in self.result.findings:
            if f.severity == "ok":
                if hide_ok or key != "all":
                    continue
            elif f.severity == "info":
                if key != "all":
                    continue
            elif SEV_RANK[f.severity] > limit:
                continue
            out.append(f)
        return out

    def render(self) -> None:
        """Перебудувати список знахідок (фільтр, тема, новий результат)."""
        if self.result is None:
            return
        self._render_header()
        while self.list_lay.count():
            item = self.list_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        self._rows = []
        items = self.visible_findings()
        problems = [
            f
            for f in self.result.findings
            if f.severity in ("critical", "high", "medium", "low")
        ]
        content = self.state == "content"
        self.all_good.setVisible(content and not problems)
        self.all_good.button.setVisible(self.hide_passed.isChecked())
        skipped = self.result.skipped
        self.partial.set_text(
            _TF(
                "Без root не перевірено: {0}. Натисніть «Глибша перевірка (sudo)» — вона теж лише читає.",
                ", ".join(skipped),
            )
        )
        self.partial.setVisible(content and bool(skipped))
        t = theme.tok()
        for cat in CATEGORIES:
            if cat == "meta":
                continue  # показано банером над списком
            group = [f for f in items if f.category == cat]
            if not group:
                continue
            all_cat = [f for f in self.result.findings if f.category == cat]
            n_bad = sum(
                1
                for f in all_cat
                if f.severity in ("critical", "high", "medium", "low")
            )
            n_ok = sum(1 for f in all_cat if f.severity == "ok")
            note = " · ".join(
                p
                for p in (
                    _TF("проблем: {0}", n_bad) if n_bad else "",
                    _TF("пройдено: {0}", n_ok) if n_ok else "",
                )
                if p
            )
            self.list_lay.addWidget(SectionTitle(category_title(cat), note))
            card = QFrame()
            card.setObjectName("auditcard")
            card.setStyleSheet(
                f"QFrame#auditcard {{ background: {t['surface']}; border: 1px solid {t['border']};"
                f" border-radius: {RADIUS['lg']}px; }}"
                f"QFrame#auditdivider {{ background: {t['divider']}; border: none; margin: 0 16px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(1, 1, 1, 1)
            cl.setSpacing(0)
            for i, f in enumerate(group):
                if i:
                    line = QFrame()
                    line.setObjectName("auditdivider")
                    line.setFixedHeight(1)
                    cl.addWidget(line)
                row = FindingRow(f, self, f.id in self._expanded)
                self._rows.append(row)
                cl.addWidget(row)
            self.list_lay.addWidget(card)
        if not items and problems:
            lbl = set_secondary(BodyLabel(_T("Немає знахідок для вибраного фільтра")))
            self.list_lay.addWidget(lbl, 0, Qt.AlignmentFlag.AlignHCenter)

    def rows(self) -> list[FindingRow]:
        return list(self._rows)

    def remember_expanded(self, fid: str, on: bool) -> None:
        if on:
            self._expanded.add(fid)
        else:
            self._expanded.discard(fid)

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._style_header()
            self.all_good.restyle()
            self.partial.restyle()
            self.ring.update()
            self.render()

    # ------------------------------------------------------------ підключення / хуки
    def _connected(self) -> bool:
        return bool(getattr(self.host, "ssh_client", None)) and not getattr(
            self.host, "_connection_loss_handled", False
        )

    def on_connected(self) -> None:
        self._gen += 1  # результат незавершеного запуску для попереднього підключення — відкидаємо
        self.running = False
        self._set_busy(False)
        self.result = None
        self._session_root = self._nopasswd = False
        self._expanded.clear()
        self.header_sub.setText(_T("Ще не перевірено"))
        self._show_state("idle")

    def on_reconnected(self) -> None:
        # результат лишається чинним (та сама плата); якщо його ще немає — показати запрошення
        if self.result is None:
            self.on_connected()
        else:
            self._show_state("content")

    def on_disconnected(self) -> None:
        self._gen += 1
        self.result = None
        self.running = False
        self._set_busy(False)
        self.header_sub.setText(_T("Немає підключення"))
        self._show_state("disconnected")

    def shutdown(self) -> None:
        wait_tasks(self)

    # ------------------------------------------------------------ запуск
    def _ssh_runner(
        self, sudo_password: str | None, is_root: bool
    ) -> Callable[..., tuple[int, str]]:
        return SshRunner(self.host.ssh_client, sudo_password, is_root, timeout=90.0)

    def _context(self, deep: bool) -> AuditContext:
        creds = dict(getattr(self.host, "connection_credentials", None) or {})
        return AuditContext(
            deep=deep,
            auth_type=str(creds.get("auth_type") or ""),
            password=creds.get("password")
            if creds.get("auth_type") == "password"
            else None,
            session_user=str(
                creds.get("user") or getattr(self.host, "connected_user", "") or ""
            ),
        )

    def _set_busy(self, on: bool) -> None:
        self.busy_ring.setVisible(on)
        if on:
            self.busy_ring.start()
        else:
            self.busy_ring.stop()

    def start(self, deep: bool = False) -> None:
        """Запустити аудит у фоні; deep — від root через sudo (пароль з профілю / кешу / діалогу)."""
        if self.running or not self._connected():
            return
        is_root = self._session_root
        pw: str | None = None
        if deep and not is_root and not self._nopasswd:
            pw = self.host._get_sudo_password()
            if pw is None:
                return
        run = self.runner_factory(pw, is_root)
        ctx = self._context(deep and not is_root)
        self._gen += 1
        gen = self._gen
        self.running = True
        self._set_busy(True)
        self.loading_label.setText(
            _T("Глибша перевірка від root…")
            if deep
            else _T("Перевіряю налаштування безпеки…")
        )
        if self.result is None:
            self._show_state("loading")
        else:
            self.btn_run.setEnabled(False)
            self.btn_deep.setEnabled(False)

        def job() -> object:
            if ctx.deep:
                check = getattr(run, "validate_sudo", None)
                if callable(check) and not check():
                    raise NetctlError(_T("Пароль sudo не прийнято"))
            return run_audit(run, ctx)

        start_task(
            self,
            job,
            lambda res: self._on_done(res, gen),
            lambda msg: self._on_failed(msg, deep, gen),
            self.inline,
        )

    def _on_done(self, res: object, gen: int) -> None:
        if gen != self._gen:
            return  # застарілий запуск: не чіпаємо ні результат, ні running новішого
        assert isinstance(res, AuditResult)
        self.running = False
        self._set_busy(False)
        self.result = res
        if not first(res.facts, "via_sudo"):
            self._session_root = session_is_root(res.facts)
            self._nopasswd = first(res.facts, "sudo_nopw") == "1"
        self._show_state("content")
        self.render()
        c = res.counts()
        self._log(
            _TF(
                "[АУДИТ] Оцінка {0}/100 ({1}): критичних {2}, високих {3}, середніх {4}",
                res.score,
                res.grade,
                c["critical"],
                c["high"],
                c["medium"],
            )
        )

    def _on_failed(self, message: str, deep: bool, gen: int) -> None:
        if gen != self._gen:
            return
        self.running = False
        self._set_busy(False)
        if deep and message == _T("Пароль sudo не прийнято"):
            self.host._sudo_pw_cache = None
        if self.result is None:
            self.error.hint_label.setText(message)
            self.error.hint_label.show()
            self._show_state("error")
        else:
            self._show_state("content")
            self._toast(False, _T("Не вдалося виконати перевірку"), message)

    # ------------------------------------------------------------ дії зі знахідками
    def can_paste(self) -> bool:
        return callable(getattr(self.host, "terminal_insert", None))

    def copy_fix(self, f: Finding) -> None:
        copy_text(f.fix)
        self._toast(True, _T("Скопійовано"), _T("Команди виправлення в буфері обміну"))

    def paste_fix(self, f: Finding) -> None:
        """Вставити виправлення в термінал ОДНИМ рядком без Enter. Багаторядкові команди не вставляються
        bracketed paste-ом (BusyBox ash/dropbear його не знають — рядки виконались би одразу): їх або з'єднано
        через &&, або (heredoc, продовження рядка) — лише копіюємо."""
        line = paste_line(f.fix)
        if line is None:
            copy_text(f.fix)
            self._toast(
                True,
                _T("Скопійовано"),
                _T(
                    "Багаторядкову команду скопійовано — вставте й перевірте її в терміналі вручну"
                ),
            )
            return
        insert = getattr(self.host, "terminal_insert", None)
        if callable(insert) and insert(line, run=False):
            return
        copy_text(f.fix)
        self._toast(
            False, _T("Термінал недоступний"), _T("Команди скопійовано в буфер обміну")
        )

    def export(self, path: str) -> None:
        """Зберегти звіт: .md → Markdown, інакше HTML."""
        if self.result is None:
            return
        text = (
            report_markdown(self.result)
            if path.lower().endswith((".md", ".markdown"))
            else report_html(self.result)
        )
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def export_dialog(self) -> None:
        if self.result is None:
            return
        host = re.sub(r"[^\w.-]", "_", self.result.host) or "board"
        name = f"security-audit-{host}-{time.strftime('%Y%m%d-%H%M')}"
        path, flt = QFileDialog.getSaveFileName(
            self,
            _T("Експортувати звіт"),
            name + ".html",
            _T("HTML (*.html);;Markdown (*.md)"),
        )
        if not path:
            return
        if "." not in path.rsplit("/", 1)[-1]:
            path += ".md" if "*.md" in flt else ".html"
        try:
            self.export(path)
        except OSError as e:
            self._toast(False, _T("Не вдалося зберегти звіт"), type(e).__name__)
            return
        self._toast(True, _T("Звіт збережено"), path)

    # ------------------------------------------------------------ дрібниці
    def _toast(self, ok: bool, title: str, text: str) -> None:
        fn = InfoBar.success if ok else InfoBar.error
        fn(
            title,
            text,
            duration=3000 if ok else 6000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self,
        )

    def _log(self, text: str) -> None:
        log = getattr(self.host, "log", None)
        if callable(log):
            log(text)
