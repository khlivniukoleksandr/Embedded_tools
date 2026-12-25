"""Підрозділ «Пакети» вкладки «Система»: apt/dpkg на платі — встановлені пакети, оновлення, пошук і деталі;
встановлення / видалення / оновлення з попередньою симуляцією (`apt-get -s`) і живим виводом.

Безпека: імена пакетів перевіряються регулярним виразом Debian до побудови команд і додатково екрануються
shlex.quote; пароль sudo передається лише через stdin (як у SshRunner) і вирізається з виводу. Зміни виконуються
`DEBIAN_FRONTEND=noninteractive apt-get -y` зі `-o APT::Status-Fd=1` — рядки dlstatus/pmstatus дають прогрес.
apt-get працює на платі відокремлено від SSH-каналу (вивід — у файл журналу в /tmp/edt-apt.*), застосунок лише читає
журнал: закриття вкладки чи обрив зв'язку не перериває dpkg, а після перепідключення операцію знайдено знову.
Скасування (SIGTERM apt-get) можливе лише на етапі завантаження: переривати dpkg небезпечно (кнопку вимкнено, щойно
в журналі з'явився pmstatus).
Розбір виводу — чисті функції без Qt (тестуються на зразках)."""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    IndeterminateProgressBar,
    IndeterminateProgressRing,
    MessageBoxBase,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS
from core.ui import (
    EmptyState,
    LogView,
    StatusBadge,
    human_size,
    mono_font,
    set_font_px,
    set_secondary,
    theme_changed,
)

from .netctl.models import NetctlError, Runner, last_line
from .network_ui import start_task, wait_tasks
from .system_panel import (
    ConfirmDialog,
    SudoGate,
    host_connected,
    host_log,
    notify,
    ssh_runner_factory,
    toast,
)

#: Ім'я пакета Debian (Policy 5.6.1): малі літери, цифри, «+ - .», від двох символів; необов'язково «:архітектура»
PKG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+(:[a-z0-9-]+)?$")
SEARCH_MAX_LEN = 64
SEARCH_MIN_LEN = 2
SEARCH_LIMIT = 200
SEARCH_DEBOUNCE_MS = 400
#: Менше цього вільного місця (кБ) на / або в кеші apt — попередження в діалозі підтвердження
LOW_DISK_KB = 200 * 1024
#: Як часто читати журнал операції apt на платі, мс
POLL_MS = 700
#: Скільки разів поспіль може не вдатися читання журналу, перш ніж картку буде переведено в «зв'язок втрачено»
POLL_MAX_FAILS = 5
#: Загальний бюджет часу на зупинку фонових задач при закритті вкладки, мс
SHUTDOWN_BUDGET_MS = 2000
JOB_DIR_PREFIX = "/tmp/edt-apt."
JOB_DIR_RE = re.compile(r"^/tmp/edt-apt\.[A-Za-z0-9]{6,}$")
#: Пакети, без яких зникне SSH-доступ до плати
SSH_PACKAGES = (
    "openssh-server",
    "openssh-sftp-server",
    "dropbear",
    "dropbear-bin",
    "ssh",
)

DETECT_CMD = (
    "for t in dpkg-query apt-get apt-cache opkg apk; do command -v $t >/dev/null 2>&1 && echo has:$t; done; "
    "echo now=$(date +%s); echo lists=$(stat -c %Y /var/lib/apt/lists 2>/dev/null)"
)
INSTALLED_CMD = (
    "dpkg-query -W -f='${db:Status-Abbrev}\\t${Package}\\t${Version}\\t${Architecture}\\t${Installed-Size}"
    "\\t${binary:Summary}\\n' 2>/dev/null"
)
UPGRADABLE_CMD = "LC_ALL=C apt list --upgradable 2>/dev/null"
DF_CMD = "df -Pk /var/cache/apt/archives / 2>/dev/null"
APT_OPTS = (
    "-o APT::Status-Fd=1 -o Dpkg::Use-Pty=0 -o Dpkg::Progress-Fancy=0 "
    "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
)
#: Операції apt-get: ключ → (аргументи apt-get, чи потрібні імена пакетів)
OPS = {
    "install": ("install", True),
    "remove": ("remove", True),
    "upgrade": ("install --only-upgrade", True),
    "upgrade_all": ("upgrade", False),
    "update": ("update", False),
}

_UPG_RE = re.compile(r"^(\S+?)/(\S+)\s+(\S+)\s+(\S+)\s+\[upgradable from: ([^\]]+)\]")
_INST_RE = re.compile(r"^Inst (\S+)(?: \[([^\]]+)\])?(?: \((\S+))?")
_REMV_RE = re.compile(r"^(?:Remv|Purg) (\S+)(?: \[([^\]]+)\])?")
_SUMMARY_RE = re.compile(
    r"(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded"
)
_LOCK_RE = re.compile(r"held by process (\d+) \(([^)]*)\)")


# ---------------------------------------------------------------- дані та чисті функції


class PackageError(NetctlError):
    """Неприпустиме ім'я пакета / пошуковий запит (текст — для користувача)."""


@dataclass
class Package:
    """Встановлений пакет (size_kb — Installed-Size) або результат пошуку."""

    name: str
    version: str = ""
    arch: str = ""
    size_kb: int = 0
    summary: str = ""


@dataclass
class Upgrade:
    name: str
    suite: str
    new: str
    arch: str
    old: str


@dataclass
class Plan:
    """Результат `apt-get -s`: що буде встановлено / оновлено / видалено, помилки та вільне місце (кБ, -1 — невідомо)."""

    install: list[tuple[str, str]] = field(default_factory=list)
    upgrade: list[tuple[str, str, str]] = field(default_factory=list)
    remove: list[tuple[str, str]] = field(default_factory=list)
    not_upgraded: int = 0
    errors: list[str] = field(default_factory=list)
    free_kb: int = -1

    @property
    def empty(self) -> bool:
        return not (self.install or self.upgrade or self.remove)


@dataclass
class PkgSnapshot:
    """Стан пакетів плати: знайдені менеджери, встановлені, оновлення, вік списків apt (с, -1 — невідомо)."""

    tools: set[str]
    installed: list[Package] = field(default_factory=list)
    upgrades: list[Upgrade] = field(default_factory=list)
    lists_age_s: int = -1
    jobs: list[Job] = field(default_factory=list)

    @property
    def has_apt(self) -> bool:
        return {"dpkg-query", "apt-get", "apt-cache"} <= self.tools


@dataclass
class StatusEvent:
    """Рядок APT::Status-Fd: kind = dlstatus | pmstatus | pmerror | pmconffile, pct 0…100."""

    kind: str
    package: str
    pct: float
    text: str


def check_package(name: str) -> str:
    """Ім'я пакета для команди; PackageError — якщо не відповідає правилам Debian."""
    if not isinstance(name, str) or not PKG_NAME_RE.fullmatch(name):
        raise PackageError(_TF("Неприпустиме ім'я пакета: {0}", str(name)[:40]))
    return name


def check_search(term: str) -> str:
    """Пошуковий запит: без керівних символів, до SEARCH_MAX_LEN символів."""
    term = term.strip()
    if len(term) < SEARCH_MIN_LEN:
        raise PackageError(_TF("Введіть щонайменше {0} символи", SEARCH_MIN_LEN))
    if len(term) > SEARCH_MAX_LEN or any(ord(ch) < 32 for ch in term):
        raise PackageError(_T("Неприпустимий пошуковий запит"))
    return term


def parse_detect(out: str) -> tuple[set[str], int]:
    """Вивід DETECT_CMD → (менеджери, вік списків apt у секундах або -1)."""
    tools = {ln[4:].strip() for ln in out.splitlines() if ln.startswith("has:")}
    values = dict(
        ln.split("=", 1)
        for ln in out.splitlines()
        if "=" in ln and not ln.startswith("has:")
    )
    now, lists = values.get("now", "").strip(), values.get("lists", "").strip()
    age = int(now) - int(lists) if now.isdigit() and lists.isdigit() else -1
    return tools, max(age, -1)


def parse_installed(out: str) -> list[Package]:
    """Вивід INSTALLED_CMD → встановлені пакети (стан «ii»/«hi»…), за іменем."""
    pkgs = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) < 6 or len(parts[0]) < 2 or parts[0][1] != "i":
            continue
        size = parts[4].strip()
        pkgs.append(
            Package(
                parts[1],
                parts[2],
                parts[3],
                int(size) if size.isdigit() else 0,
                parts[5].strip(),
            )
        )
    return sorted(pkgs, key=lambda p: p.name)


def parse_upgradable(out: str) -> list[Upgrade]:
    """`apt list --upgradable` → оновлення (рядок «Listing...» і попередження пропускаються)."""
    ups = []
    for ln in out.splitlines():
        m = _UPG_RE.match(ln.strip())
        if m:
            ups.append(
                Upgrade(m.group(1), m.group(2), m.group(3), m.group(4), m.group(5))
            )
    return ups


def build_search_cmd(term: str) -> str:
    return f"apt-cache search -- {shlex.quote(check_search(term))} 2>/dev/null | head -n {SEARCH_LIMIT}"


def parse_search(out: str) -> list[Package]:
    """`apt-cache search` («ім'я - опис») → пакети; рядки з неприпустимими іменами пропускаються."""
    res = []
    for ln in out.splitlines():
        name, sep, summary = ln.partition(" - ")
        if sep and PKG_NAME_RE.fullmatch(name.strip()):
            res.append(Package(name.strip(), summary=summary.strip()))
    return res


def build_show_cmd(name: str) -> str:
    q = shlex.quote(check_package(name))
    return (
        f"LC_ALL=C apt-cache show --no-all-versions -- {q} 2>/dev/null; echo @@policy; "
        f"LC_ALL=C apt-cache policy -- {q} 2>/dev/null"
    )


def parse_show(out: str) -> dict[str, str]:
    """Вивід build_show_cmd → поля першого запису apt-cache show (+ Installed / Candidate з policy).
    Багаторядкове Description збирається разом (« .» — порожній рядок)."""
    show, _, policy = out.partition("@@policy")
    fields: dict[str, str] = {}
    key = ""
    for ln in show.splitlines():
        if not ln.strip():
            if fields:
                break
            continue
        if ln[:1] in (" ", "\t") and key:
            fields[key] += "\n" + ("" if ln.strip() == "." else ln.strip())
            continue
        key, _, value = ln.partition(":")
        key = key.strip()
        fields[key] = value.strip()
    for ln in policy.splitlines():
        k, _, v = ln.strip().partition(":")
        if k in ("Installed", "Candidate") and v.strip():
            fields[k] = v.strip()
    return fields


def build_apt_cmd(op: str, names: Iterable[str] = (), simulate: bool = False) -> str:
    """Команда apt-get для операції OPS. simulate=True — `apt-get -s` (без sudo, нічого не змінює);
    інакше — `apt-get -y` з рядками прогресу Status-Fd (запускається через build_start_cmd)."""
    if op not in OPS:
        raise PackageError(op)
    args, needs_names = OPS[op]
    pkgs = [check_package(n) for n in names]
    if needs_names and not pkgs:
        raise PackageError(_T("Не вибрано жодного пакета"))
    tail = (" -- " + " ".join(shlex.quote(p) for p in pkgs)) if needs_names else ""
    if simulate:
        return f"LC_ALL=C apt-get -s {args}{tail}"
    return f"apt-get -y {APT_OPTS} {args}{tail}"


def check_job_dir(path: str) -> str:
    """Тека операції на платі (mktemp -d /tmp/edt-apt.XXXXXX); PackageError — інакше."""
    if not isinstance(path, str) or not JOB_DIR_RE.fullmatch(path):
        raise PackageError(_TF("Неприпустима тека операції: {0}", str(path)[:60]))
    return path


def build_start_cmd(op: str, names: list[str]) -> str:
    """Запуск apt-get ВІДОКРЕМЛЕНО від SSH-каналу (виконується з sudo, повертається одразу і друкує «@@dir ТЕКА»).

    Пароль sudo споживає сам sudo (stdin цієї оболонки — /dev/null, див. SshRunner), фонове завдання stdin не читає.
    Завдання (setsid → nohup → просто «&») пише вивід у ТЕКА/log, PID apt-get — у ТЕКА/apid, код завершення —
    у ТЕКА/rc. Закриття каналу, вкладки чи обрив зв'язку apt/dpkg не зачіпають: їхній вивід іде у файл, а не в канал.
    Тека належить користувачу sudo ($SUDO_USER), щоб застосунок міг прибрати її без sudo."""
    apt = build_apt_cmd(op, names)
    job = (
        f'{apt} </dev/null >>"$D/log" 2>&1 & echo $! >"$D/apid"; wait $!; '
        'echo $? >"$D/rc.tmp"; mv "$D/rc.tmp" "$D/rc"'
    )
    opline = " ".join([op, *names])
    return "\n".join(
        [
            "export DEBIAN_FRONTEND=noninteractive LC_ALL=C",
            f"D=$(mktemp -d {JOB_DIR_PREFIX}XXXXXX) || exit 1",
            "export D",
            ': >"$D/log"',
            f"printf '%s\\n' {shlex.quote(opline)} >\"$D/op\"",
            'chmod 755 "$D"; chmod 644 "$D/log" "$D/op"',
            '[ -n "$SUDO_USER" ] && chown "$SUDO_USER" "$D" 2>/dev/null',
            f"J={shlex.quote(job)}",
            'if command -v setsid >/dev/null 2>&1; then setsid sh -c "$J" </dev/null >/dev/null 2>&1 &',
            'elif command -v nohup >/dev/null 2>&1; then nohup sh -c "$J" </dev/null >/dev/null 2>&1 &',
            'else sh -c "$J" </dev/null >/dev/null 2>&1 & fi',
            'echo "@@dir $D"',
        ]
    )


def parse_start(out: str) -> str:
    """Вивід build_start_cmd → тека операції; PackageError — завдання не запустилось."""
    for ln in out.splitlines():
        if ln.startswith("@@dir "):
            return check_job_dir(ln[6:].strip())
    raise PackageError(last_line(out) or _T("Не вдалося запустити apt-get"))


def build_poll_cmd(job_dir: str, offset: int) -> str:
    """Нова частина журналу операції від байта offset: «@@rc КОД» (порожньо — ще працює), «@@size N», «@@data»,
    далі сирі дані. Код читається ДО розміру: якщо rc уже є, журнал до N байтів — повний."""
    d = check_job_dir(job_dir)
    off = int(offset)
    if off < 0:
        raise PackageError(_T("Неприпустимий зсув журналу"))
    return (
        f'cd {d} 2>/dev/null || {{ echo "@@gone"; exit 0; }}; '
        'echo "@@rc $(cat rc 2>/dev/null)"; n=$(wc -c < log); echo "@@size $n"; echo "@@data"; '
        f"tail -c +{off + 1} log | head -c $((n - {off}))"
    )


@dataclass
class Poll:
    """Відповідь build_poll_cmd: код завершення (None — ще працює), розмір журналу, нові дані, тека зникла."""

    rc: int | None
    size: int
    data: str
    gone: bool = False


def parse_poll(out: str) -> Poll:
    head, sep, data = out.partition("@@data\n")
    if "@@gone" in head:
        return Poll(None, 0, "", gone=True)
    if not sep:
        raise PackageError(last_line(out) or _T("Плата не відповідає"))
    rc: int | None = None
    size = 0
    for ln in head.splitlines():
        if ln.startswith("@@rc "):
            value = ln[5:].strip()
            rc = int(value) if value.isdigit() else None
        elif ln.startswith("@@size "):
            value = ln[7:].strip()
            size = int(value) if value.isdigit() else 0
    return Poll(rc, size, data)


def build_cancel_cmd(job_dir: str) -> str:
    """SIGTERM процесу apt-get операції (PID з ТЕКА/apid, лише ціле). Код 3 — PID ще невідомий."""
    d = check_job_dir(job_dir)
    return (
        f'p=$(cat {d}/apid 2>/dev/null); case "$p" in ""|*[!0-9]*) echo "@@nopid"; exit 3;; esac; '
        'kill -TERM "$p"'
    )


def build_cleanup_cmd(job_dir: str) -> str:
    return f"rm -rf {check_job_dir(job_dir)}"


#: Знайти операції застосунку на платі (у т. ч. ті, що працюють після обриву зв'язку): «@@job ТЕКА\tКОД\tоп імена»
JOBS_CMD = (
    f'for d in {JOB_DIR_PREFIX}*; do [ -f "$d/op" ] || continue; '
    'printf \'@@job %s\\t%s\\t%s\\n\' "$d" "$(cat "$d/rc" 2>/dev/null)" "$(head -n 1 "$d/op")"; done'
)


@dataclass
class Job:
    """Операція, знайдена на платі: тека, код (None — ще працює), ключ OPS і пакети."""

    path: str
    rc: int | None
    op: str
    names: list[str]


def parse_jobs(out: str) -> list[Job]:
    """Вивід JOBS_CMD → операції; рядки з неприпустимою текою/операцією/іменами пропускаються."""
    jobs = []
    for ln in out.splitlines():
        if not ln.startswith("@@job "):
            continue
        parts = ln[6:].split("\t")
        if len(parts) != 3 or not JOB_DIR_RE.fullmatch(parts[0]):
            continue
        words = parts[2].split()
        if (
            not words
            or words[0] not in OPS
            or not all(PKG_NAME_RE.fullmatch(n) for n in words[1:])
        ):
            continue
        rc = int(parts[1]) if parts[1].strip().isdigit() else None
        jobs.append(Job(parts[0], rc, words[0], words[1:]))
    return jobs


def op_title(op: str, names: list[str]) -> str:
    """Назва операції для картки й журналу."""
    name = ", ".join(names)
    return {
        "install": _TF("Встановлення «{0}»", name),
        "remove": _TF("Видалення «{0}»", name),
        "upgrade": _TF("Оновлення «{0}»", name),
        "upgrade_all": _T("Оновлення всіх пакетів"),
        "update": _T("Оновлення списків пакетів"),
    }.get(op, op)


def finish_message(rc: int, cancelled: bool, dpkg_started: bool) -> str:
    """Підсумок операції: rc 0 — успіх; скасування до dpkg — систему не змінено; інакше — що перевірити."""
    if rc == 0:
        return _T("Операцію виконано успішно")
    if cancelled and not dpkg_started:
        return _T("Завантаження перервано, систему не змінено")
    if cancelled:
        return _T(
            "Операцію перервано під час роботи dpkg — перевірте стан пакетів: sudo dpkg --configure -a"
        )
    return ""


def parse_simulation(out: str) -> Plan:
    """Вивід `apt-get -s` → Plan (Inst з [стара версія] — оновлення, без — нове; Remv/Purg — видалення)."""
    plan = Plan()
    for ln in out.splitlines():
        s = ln.strip()
        m = _INST_RE.match(s)
        if m:
            if m.group(2):
                plan.upgrade.append((m.group(1), m.group(2), m.group(3) or ""))
            else:
                plan.install.append((m.group(1), m.group(3) or ""))
            continue
        m = _REMV_RE.match(s)
        if m:
            plan.remove.append((m.group(1), m.group(2) or ""))
            continue
        m = _SUMMARY_RE.search(s)
        if m:
            plan.not_upgraded = int(m.group(4))
        elif s.startswith("E: "):
            plan.errors.append(s[3:])
    return plan


def parse_df(out: str) -> int:
    """Вивід `df -Pk …` → найменше вільне місце серед рядків (кБ) або -1."""
    free = [
        int(p[3])
        for p in (ln.split() for ln in out.splitlines()[1:])
        if len(p) >= 4 and p[3].isdigit()
    ]
    return min(free) if free else -1


def parse_status_line(line: str) -> StatusEvent | None:
    """Рядок APT::Status-Fd («pmstatus:nginx:42.5:Unpacking nginx») → StatusEvent. Ім'я пакета може містити «:»
    (libc6:arm64), тож відсоток — перше поле, що є числом."""
    kind, sep, rest = line.strip().partition(":")
    if not sep or kind not in ("dlstatus", "pmstatus", "pmerror", "pmconffile"):
        return None
    parts = rest.split(":")
    # перше поле — номер файлу (dlstatus) або ім'я пакета (pm*), тож відсоток шукаємо з другого
    for i, part in enumerate(parts):
        if i == 0:
            continue
        try:
            pct = float(part)
        except ValueError:
            continue
        return StatusEvent(
            kind,
            ":".join(parts[:i]),
            min(max(pct, 0.0), 100.0),
            ":".join(parts[i + 1 :]).strip(),
        )
    return None


def is_lock_error(out: str) -> bool:
    return (
        "Could not get lock" in out
        or "Unable to acquire the dpkg frontend lock" in out
        or ("Unable to lock" in out and "/var/lib/" in out)
    )


def friendly_error(out: str) -> str:
    """Зрозуміле пояснення типових помилок apt/dpkg ("" — нічого впізнаваного)."""
    if is_lock_error(out):
        m = _LOCK_RE.search(out)
        if m:
            return _TF(
                "Менеджер пакетів зараз зайнятий іншим процесом ({0}, PID {1}). Зачекайте, доки він завершиться, "
                "і повторіть.",
                m.group(2),
                m.group(1),
            )
        return _T(
            "Менеджер пакетів зараз зайнятий іншим процесом. Зачекайте, доки він завершиться, і повторіть."
        )
    if "dpkg was interrupted" in out:
        return _T(
            "Попередню роботу dpkg було перервано. Виконайте в терміналі: sudo dpkg --configure -a"
        )
    if "enough free space" in out or "No space left on device" in out:
        return _T(
            "Недостатньо місця на диску плати. Звільніть місце (наприклад, sudo apt-get clean) і повторіть."
        )
    if "Temporary failure resolving" in out or "Could not resolve" in out:
        return _T("Плата не може зв'язатися з репозиторіями: перевірте мережу й DNS.")
    m = re.search(r"Unable to locate package (\S+)", out)
    if m:
        return _TF(
            "Пакет «{0}» не знайдено. Оновіть списки пакетів і повторіть.", m.group(1)
        )
    return ""


def ssh_risk_packages(plan: Plan) -> list[str]:
    """Пакети SSH-сервера, які буде видалено (втрата доступу до плати)."""
    return [n for n, _v in plan.remove if n.split(":")[0] in SSH_PACKAGES]


def format_age(seconds: int) -> str:
    if seconds < 0:
        return _T("невідомо")
    if seconds < 3600:
        return _TF("{0} хв тому", max(seconds // 60, 1))
    if seconds < 86400:
        return _TF("{0} год тому", seconds // 3600)
    return _TF("{0} дн. тому", seconds // 86400)


def load_snapshot(run: Runner) -> PkgSnapshot:
    """Читає стан пакетів без sudo (робочий потік). NetctlError — плата не відповідає."""
    code, out = run(DETECT_CMD, False)
    if code == -1:
        raise NetctlError(last_line(out) or _T("Плата не відповідає"))
    tools, age = parse_detect(out)
    snap = PkgSnapshot(tools, lists_age_s=age)
    if not snap.has_apt:
        return snap
    snap.installed = parse_installed(run(INSTALLED_CMD, False)[1])
    snap.upgrades = parse_upgradable(run(UPGRADABLE_CMD, False)[1])
    snap.jobs = parse_jobs(run(JOBS_CMD, False)[1])
    return snap


def simulate(run: Runner, op: str, names: list[str]) -> Plan:
    """`apt-get -s` + вільне місце (робочий потік, без sudo)."""
    code, out = run(build_apt_cmd(op, names, simulate=True), False)
    if code == -1:
        raise NetctlError(last_line(out) or _T("Плата не відповідає"))
    plan = parse_simulation(out)
    if code != 0 and not plan.errors:
        plan.errors.append(last_line(out) or _TF("Код завершення {0}", code))
    plan.free_kb = parse_df(run(DF_CMD, False)[1])
    return plan


# ---------------------------------------------------------------- віджети


class _Item(QTreeWidgetItem):
    """Рядок таблиці з ключами сортування (keys) і даними (payload)."""

    def __init__(self, texts: list[str], keys: list[object], payload: object):
        super().__init__(texts)
        self.keys = keys
        self.payload = payload

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        b = getattr(other, "keys", None)
        if b is None:
            return super().__lt__(other)
        x, y = self.keys[col], b[col]
        if type(x) is type(y):
            return x < y  # type: ignore[operator]  # ключі однієї колонки мають однаковий тип (int/str)
        return str(x) < str(y)


def _table(headers: list[str], widths: list[int]) -> QTreeWidget:
    t = QTreeWidget()
    t.setColumnCount(len(headers))
    t.setHeaderLabels(headers)
    t.setRootIsDecorated(False)
    t.setUniformRowHeights(True)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setTextElideMode(Qt.TextElideMode.ElideRight)
    t.setSortingEnabled(True)
    t.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    t.setMinimumHeight(200)
    header = t.header()
    assert header is not None
    header.setStretchLastSection(True)
    for i, w in enumerate(widths):
        header.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        t.setColumnWidth(i, w)
    return t


def _note() -> CaptionLabel:
    """Другорядний підпис у рядку інструментів, що може стискатися (не задає мінімальну ширину рядка)."""
    lbl = set_secondary(CaptionLabel(""))
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lbl


def _selected_payload(tree: QTreeWidget) -> Any:
    item = tree.currentItem()
    if isinstance(item, _Item) and item.isSelected():
        return item.payload
    return None


class PlanWidget(QWidget):
    """Зведення симуляції для діалогу підтвердження: лічильники-бейджі і списки пакетів за групами."""

    def __init__(self, plan: Plan):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        badges = QHBoxLayout()
        badges.setSpacing(6)
        badges.addWidget(
            StatusBadge(
                _TF("нових: {0}", len(plan.install)),
                "info" if plan.install else "neutral",
                dot=False,
            )
        )
        badges.addWidget(
            StatusBadge(
                _TF("оновлень: {0}", len(plan.upgrade)),
                "success" if plan.upgrade else "neutral",
                dot=False,
            )
        )
        badges.addWidget(
            StatusBadge(
                _TF("видалень: {0}", len(plan.remove)),
                "danger" if plan.remove else "neutral",
                dot=False,
            )
        )
        badges.addStretch(1)
        lay.addLayout(badges)
        groups = (
            (_T("Буде видалено"), [n for n, _v in plan.remove], "danger"),
            (_T("Буде встановлено"), [f"{n} {v}".strip() for n, v in plan.install], ""),
            (
                _T("Буде оновлено"),
                [f"{n} {old} → {new}" for n, old, new in plan.upgrade],
                "",
            ),
        )
        for title, names, kind in groups:
            if not names:
                continue
            lay.addWidget(
                set_font_px(
                    StrongBodyLabel(title), FONT_PX["body"], QFont.Weight.DemiBold
                )
            )
            shown = names[:12]
            more = len(names) - len(shown)
            text = "\n".join(shown) + (
                ("\n" + _TF("…і ще {0}", more)) if more > 0 else ""
            )
            lbl = QLabel(text)
            lbl.setFont(mono_font(9))
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setStyleSheet(
                f"color: {theme.color('danger' if kind else 'text_secondary')};"
            )
            lay.addWidget(lbl)
        if plan.free_kb >= 0:
            free = set_secondary(
                CaptionLabel(
                    _TF("Вільно на диску плати: {0}", human_size(plan.free_kb * 1024))
                )
            )
            lay.addWidget(free)


class DetailsDialog(MessageBoxBase):
    """Деталі пакета з apt-cache show / policy."""

    FIELDS = (
        ("Installed", _T("Встановлено")),
        ("Candidate", _T("Доступна версія")),
        ("Section", _T("Розділ")),
        ("Installed-Size", _T("Розмір")),
        ("Maintainer", _T("Супровідник")),
        ("Homepage", _T("Домашня сторінка")),
        ("Depends", _T("Залежності")),
    )

    def __init__(self, parent: QWidget, name: str, fields: dict[str, str]):
        super().__init__(parent)
        self.viewLayout.setSpacing(8)
        self.viewLayout.addWidget(
            set_font_px(SubtitleLabel(name), FONT_PX["subtitle"], QFont.Weight.DemiBold)
        )
        desc = fields.get("Description", "") or fields.get("Description-en", "")
        summary, _, long_text = desc.partition("\n")
        if summary:
            self.viewLayout.addWidget(set_secondary(BodyLabel(summary)))
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        row = 0
        for key, title in self.FIELDS:
            value = fields.get(key, "")
            if not value or value == "(none)":
                continue
            if key == "Installed-Size" and value.isdigit():
                value = human_size(int(value) * 1024)
            grid.addWidget(
                set_secondary(CaptionLabel(title)),
                row,
                0,
                Qt.AlignmentFlag.AlignTop,
            )
            val = BodyLabel(value)
            val.setWordWrap(True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(val, row, 1)
            row += 1
        grid.setColumnStretch(1, 1)
        self.viewLayout.addLayout(grid)
        if long_text.strip():
            body = BodyLabel(long_text.strip())
            body.setWordWrap(True)
            self.viewLayout.addWidget(body)
        self.yesButton.setText(_T("Закрити"))
        self.cancelButton.hide()
        self.widget.setMinimumWidth(520)
        self.widget.setMaximumWidth(680)


# ---------------------------------------------------------------- панель


@dataclass
class Operation:
    """Зміна пакетів: назва, ключ OPS, пакети; тека завдання на платі, зсув прочитаного журналу і стан."""

    title: str
    op: str
    names: list[str]
    job_dir: str = ""
    offset: int = 0
    partial: str = ""
    dpkg_started: bool = False
    cancelled: bool = False
    finished: bool = False
    poll_fails: int = 0
    output: list[str] = field(default_factory=list)


class PackagesPanel(QWidget):
    """Підрозділ «Пакети». host — SSHFileManager. Хуки: on_connected / on_reconnected / on_disconnected / shutdown.
    inline=True — задачі синхронно (тести); runner_factory(pw, is_root) → Runner можна підмінити.
    apt-get працює на платі відокремлено (build_start_cmd), панель лише читає його журнал (build_poll_cmd) —
    тож закриття вкладки чи обрив зв'язку не перериває dpkg; після перепідключення операцію буде знайдено знову."""

    def __init__(self, host: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.inline = False
        self.runner_factory: Callable[[str | None, bool], Runner] = ssh_runner_factory(
            host
        )
        self.gate = SudoGate(self, host, lambda pw, root: self.runner_factory(pw, root))
        self.snap: PkgSnapshot | None = None
        self.op: Operation | None = None
        self.op_runner: Runner | None = None
        self._gen = 0
        self.poll_timer = QTimer(self)
        self.poll_timer.setSingleShot(True)
        self.poll_timer.setInterval(POLL_MS)
        self.poll_timer.timeout.connect(self._poll)
        self._loading = False
        self._dirty = True
        self._search_seq = 0
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self.search_timer.timeout.connect(self.run_search)
        self._build()
        theme_changed(self)
        settings.changed.connect(self._on_settings)
        self._show_state("disconnected")

    # ------------------------------------------------------------ каркас
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(10)
        self.empty = EmptyState(
            FIF.LIBRARY,
            _T("Підключіться до пристрою"),
            _T("Відкрийте SSH-сесію з платою, щоб керувати пакетами apt."),
        )
        self.loading = QWidget()
        ll = QVBoxLayout(self.loading)
        ll.addStretch(1)
        ring = IndeterminateProgressRing()
        ring.setFixedSize(36, 36)
        ll.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
        ll.addWidget(
            set_secondary(BodyLabel(_T("Отримую список пакетів…"))),
            0,
            Qt.AlignmentFlag.AlignHCenter,
        )
        ll.addStretch(1)
        self.error = EmptyState(
            FIF.INFO, _T("Не вдалося отримати список пакетів"), "", _T("Повторити")
        )
        self.error.action_clicked.connect(self.refresh)
        self.no_apt = EmptyState(FIF.LIBRARY, _T("apt на платі не знайдено"), "")
        self.content = QWidget()
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        self.op_card = self._build_op_card()
        body.addWidget(self.op_card)
        nav = QHBoxLayout()
        self.pivot = SegmentedWidget()
        for key, title in (
            ("installed", _T("Встановлені")),
            ("upgrades", _T("Оновлення")),
            ("search", _T("Пошук")),
        ):
            self.pivot.addItem(key, title, lambda k=key: self.show_tab(k))
        nav.addWidget(self.pivot)
        self.status = _note()
        self.status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        nav.addWidget(self.status, 1, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(nav)
        self.tabs: dict[str, QWidget] = {
            "installed": self._build_installed(),
            "upgrades": self._build_upgrades(),
            "search": self._build_search(),
        }
        for w in self.tabs.values():
            body.addWidget(w, 1)
        self.pivot.setCurrentItem("installed")
        self.show_tab("installed")
        for w in (self.empty, self.loading, self.error, self.no_apt):
            w.setMinimumHeight(300)
        for w in (self.empty, self.loading, self.error, self.no_apt, self.content):
            lay.addWidget(w, 1)

    @staticmethod
    def _tab() -> tuple[QWidget, QVBoxLayout, QHBoxLayout]:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        lay.addLayout(bar)
        return w, lay, bar

    def _build_installed(self) -> QWidget:
        w, lay, bar = self._tab()
        self.inst_filter = SearchLineEdit()
        self.inst_filter.setPlaceholderText(_T("Фільтр за назвою або описом"))
        self.inst_filter.setMaximumWidth(320)
        self.inst_filter.textChanged.connect(self._filter_installed)
        bar.addWidget(self.inst_filter, 1)
        self.inst_note = _note()
        bar.addWidget(self.inst_note, 1)
        self.inst_details = PushButton(FIF.INFO, _T("Деталі"))
        self.inst_remove = PushButton(FIF.DELETE, _T("Видалити"))
        bar.addWidget(self.inst_details)
        bar.addWidget(self.inst_remove)
        self.inst_table = _table(
            [_T("Назва"), _T("Версія"), _T("Арх."), _T("Розмір"), _T("Опис")],
            [190, 150, 60, 76],
        )
        lay.addWidget(self.inst_table, 1)
        self.inst_table.itemSelectionChanged.connect(self._sync_buttons)
        self.inst_table.itemDoubleClicked.connect(
            lambda *_a: self.show_details_selected()
        )
        self.inst_details.clicked.connect(self.show_details_selected)
        self.inst_remove.clicked.connect(self.remove_selected)
        return w

    def _build_upgrades(self) -> QWidget:
        w, lay, bar = self._tab()
        self.btn_check = PushButton(FIF.SYNC, _T("Перевірити оновлення"))
        self.btn_check.setToolTip(
            _T("apt-get update — оновити списки пакетів з репозиторіїв (потрібен sudo)")
        )
        self.btn_check.clicked.connect(self.update_lists)
        bar.addWidget(self.btn_check)
        self.upg_note = _note()
        bar.addWidget(self.upg_note, 1)
        self.upg_details = PushButton(FIF.INFO, _T("Деталі"))
        self.upg_one = PushButton(FIF.UP, _T("Оновити"))
        self.upg_one.setToolTip(_T("Оновити вибраний пакет"))
        self.btn_upgrade_all = PrimaryPushButton(FIF.UPDATE, _T("Оновити все"))
        for b in (self.upg_details, self.upg_one, self.btn_upgrade_all):
            bar.addWidget(b)
        self.upg_table = _table(
            [_T("Назва"), _T("Встановлена"), _T("Нова"), _T("Джерело")], [200, 170, 170]
        )
        self.upg_empty = EmptyState(
            FIF.ACCEPT,
            _T("Усі пакети оновлені"),
            _T("Натисніть «Перевірити оновлення», щоб оновити списки пакетів."),
        )
        lay.addWidget(self.upg_table, 1)
        lay.addWidget(self.upg_empty, 1)
        self.upg_table.itemSelectionChanged.connect(self._sync_buttons)
        self.upg_table.itemDoubleClicked.connect(
            lambda *_a: self.show_details_selected()
        )
        self.upg_details.clicked.connect(self.show_details_selected)
        self.upg_one.clicked.connect(self.upgrade_selected)
        self.btn_upgrade_all.clicked.connect(self.upgrade_all)
        return w

    def _build_search(self) -> QWidget:
        w, lay, bar = self._tab()
        self.search_edit = SearchLineEdit()
        self.search_edit.setPlaceholderText(
            _T("Пошук у репозиторіях: назва або ключове слово")
        )
        self.search_edit.setMaximumWidth(380)
        self.search_edit.textChanged.connect(lambda _t: self.search_timer.start())
        self.search_edit.searchSignal.connect(lambda _t: self.run_search())
        bar.addWidget(self.search_edit, 1)
        self.search_note = _note()
        bar.addWidget(self.search_note, 1)
        self.srch_details = PushButton(FIF.INFO, _T("Деталі"))
        self.srch_install = PrimaryPushButton(FIF.DOWNLOAD, _T("Встановити"))
        bar.addWidget(self.srch_details)
        bar.addWidget(self.srch_install)
        self.srch_table = _table([_T("Назва"), _T("Стан"), _T("Опис")], [220, 110])
        self.srch_empty = EmptyState(
            FIF.SEARCH,
            _T("Знайдіть пакет"),
            _T("Введіть назву або ключове слово — наприклад, «mosquitto» чи «i2c»."),
        )
        lay.addWidget(self.srch_table, 1)
        lay.addWidget(self.srch_empty, 1)
        self.srch_table.hide()
        self.srch_table.itemSelectionChanged.connect(self._sync_buttons)
        self.srch_table.itemDoubleClicked.connect(
            lambda *_a: self.show_details_selected()
        )
        self.srch_details.clicked.connect(self.show_details_selected)
        self.srch_install.clicked.connect(self.install_selected)
        return w

    def _build_op_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("aptop")
        self.op_card = card
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.op_ring = IndeterminateProgressRing(start=False)
        self.op_ring.setFixedSize(18, 18)
        self.op_ring.setStrokeWidth(2)
        head.addWidget(self.op_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        self.op_icon = QLabel()
        self.op_icon.setFixedSize(18, 18)
        head.addWidget(self.op_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self.op_title = set_font_px(
            StrongBodyLabel(""), FONT_PX["body_strong"], QFont.Weight.DemiBold
        )
        self.op_phase = set_secondary(CaptionLabel(""))
        self.op_phase.setWordWrap(True)
        texts.addWidget(self.op_title)
        texts.addWidget(self.op_phase)
        head.addLayout(texts, 1)
        self.op_log_toggle = TransparentPushButton(FIF.DOCUMENT, _T("Журнал"))
        self.op_log_toggle.clicked.connect(
            lambda: self.op_log.setVisible(not self.op_log.isVisible())
        )
        self.op_cancel = PushButton(_T("Скасувати"))
        self.op_cancel.clicked.connect(self.cancel_operation)
        self.op_retry = PushButton(FIF.SYNC, _T("Повторити"))
        self.op_retry.clicked.connect(self.retry_operation)
        self.op_close = PushButton(_T("Закрити"))
        self.op_close.clicked.connect(self._close_op_card)
        for b in (self.op_log_toggle, self.op_cancel, self.op_retry, self.op_close):
            head.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)
        self.op_bar = ProgressBar()
        self.op_busy = IndeterminateProgressBar(start=False)
        lay.addWidget(self.op_bar)
        lay.addWidget(self.op_busy)
        self.op_log = LogView(max_lines=4000)
        self.op_log.setFont(mono_font(9))
        self.op_log.setMinimumHeight(110)
        self.op_log.setMaximumHeight(150)
        lay.addWidget(self.op_log)
        card.hide()
        self.op_kind = "info"
        self._style_op_card()
        return card

    def _style_op_card(self) -> None:
        t = theme.tok()
        edge = {"success": t["success"], "danger": t["danger"]}.get(
            self.op_kind, t["accent"]
        )
        self.op_card.setStyleSheet(
            f"QFrame#aptop {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-left: 3px solid {edge}; border-radius: {RADIUS['lg']}px; }}"
        )
        icon = {"success": FIF.ACCEPT, "danger": FIF.CANCEL}.get(self.op_kind)
        if icon is not None:
            self.op_icon.setPixmap(icon.icon(color=QColor(edge)).pixmap(18, 18))

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._style_op_card()

    # ------------------------------------------------------------ стани
    def _show_state(self, state: str) -> None:
        """disconnected | loading | error | no_apt | content."""
        self.state = state
        self.empty.setVisible(state == "disconnected")
        self.loading.setVisible(state == "loading")
        self.error.setVisible(state == "error")
        self.no_apt.setVisible(state == "no_apt")
        self.content.setVisible(state == "content")

    def show_tab(self, key: str) -> None:
        self.pivot.setCurrentItem(key)
        for k, w in self.tabs.items():
            w.setVisible(k == key)
        self._sync_buttons()

    def current_tab(self) -> str:
        return self.pivot.currentRouteKey() or "installed"

    def _sync_buttons(self) -> None:
        busy = self.op is not None and not self.op.finished
        inst = _selected_payload(self.inst_table)
        upg = _selected_payload(self.upg_table)
        srch = _selected_payload(self.srch_table)
        self.inst_details.setEnabled(inst is not None)
        self.inst_remove.setEnabled(inst is not None and not busy)
        self.upg_details.setEnabled(upg is not None)
        self.upg_one.setEnabled(upg is not None and not busy)
        has_upgrades = bool(self.snap and self.snap.upgrades)
        self.btn_upgrade_all.setEnabled(has_upgrades and not busy)
        self.btn_check.setEnabled(not busy)
        self.srch_details.setEnabled(srch is not None)
        self.srch_install.setEnabled(srch is not None and not busy)

    # ------------------------------------------------------------ хуки
    def on_connected(self) -> None:
        self._gen += 1
        self.snap = None
        self._dirty = True
        self.gate.reset()
        self._detach_op()
        if self.isVisible():
            self.refresh()

    def on_reconnected(self) -> None:
        self.on_connected()

    def on_disconnected(self) -> None:
        self._gen += 1
        self.snap = None
        self._dirty = True
        self._loading = False
        self.gate.reset()
        self._detach_op()
        self._show_state("disconnected")

    def shutdown(self, deadline: float | None = None) -> None:
        """Закриття вкладки: перестаємо читати журнал (apt/dpkg на платі працює далі) і чекаємо фонові задачі
        до deadline (time.monotonic()) або SHUTDOWN_BUDGET_MS."""
        self.search_timer.stop()
        self._gen += 1
        self._detach_op()
        left_ms = (
            SHUTDOWN_BUDGET_MS
            if deadline is None
            else int((deadline - time.monotonic()) * 1000)
        )
        if left_ms > 0:
            wait_tasks(self, left_ms)

    def _detach_op(self) -> None:
        """Перестати стежити за операцією (відключення / закриття): незавершена лишається працювати на платі."""
        self.poll_timer.stop()
        op = self.op
        if op is None or op.finished:
            return
        if op.job_dir:
            msg = _TF(
                "[ПАКЕТИ] {0}: операція продовжується на платі — результат буде показано після повторного підключення",
                op.title,
            )
            host_log(self.host, msg)
            notify(self, op.title, _T("Операція продовжується на платі"), "info")
        self.op = None
        self.op_runner = None
        self.op_card.hide()

    def showEvent(self, e: Any) -> None:
        super().showEvent(e)
        if self._dirty and host_connected(self.host):
            self.refresh()

    # ------------------------------------------------------------ завантаження
    def refresh(self) -> None:
        if not host_connected(self.host) or self._loading:
            return
        self._loading = True
        self._dirty = False
        if self.snap is None:
            self._show_state("loading")
        self.status.setText(_T("Оновлюю списки…"))
        run = self.runner_factory(None, False)
        gen = self._gen
        start_task(
            self,
            lambda: load_snapshot(run),
            lambda res: self._on_loaded(res) if gen == self._gen else None,
            lambda msg: self._on_failed(msg) if gen == self._gen else None,
            self.inline,
        )

    def _on_loaded(self, res: object) -> None:
        self._loading = False
        assert isinstance(res, PkgSnapshot)
        if not host_connected(self.host):
            return
        self.snap = res
        if not res.has_apt:
            other = sorted(res.tools & {"opkg", "apk"})
            hint = (
                _TF(
                    "На платі знайдено «{0}» — керування цим менеджером пакетів поки не підтримується.",
                    other[0],
                )
                if other
                else _T(
                    "На платі немає dpkg/apt. Розділ працює з Debian, Ubuntu, Raspberry Pi OS та похідними."
                )
            )
            self.no_apt.hint_label.setText(hint)
            self.no_apt.hint_label.show()
            self._show_state("no_apt")
            return
        self._show_state("content")
        self.render()
        self._reattach(res.jobs)

    def _reattach(self, jobs: list[Job]) -> None:
        """Операція застосунку, знайдена на платі (запущена до обриву зв'язку чи закриття вкладки): показати її
        стан і дочитати журнал; завершена — показати підсумок і прибрати теку."""
        if self.op is not None or not jobs:
            return
        job = next((j for j in jobs if j.rc is None), jobs[0])
        op = Operation(op_title(job.op, job.names), job.op, job.names, job_dir=job.path)
        self.op = op
        self._open_op_card(op)
        self.op_phase.setText(
            _T("Операція ще виконується на платі")
            if job.rc is None
            else _T("Операцію завершено, поки зв'язку не було")
        )
        self.op_cancel.setEnabled(
            False
        )  # PID у теці може бути від попереднього сеансу — скасування лише зі свіжого
        self._poll()

    def _on_failed(self, message: str) -> None:
        self._loading = False
        self.status.setText("")
        if self.snap is None:
            self.error.hint_label.setText(message)
            self.error.hint_label.show()
            self._show_state("error")
        else:
            toast(self, False, _T("Не вдалося оновити список пакетів"), message)

    def render(self) -> None:
        snap = self.snap
        if snap is None:
            return
        self._fill_installed(snap.installed)
        self._fill_upgrades(snap.upgrades)
        self.pivot.items["upgrades"].setText(
            _TF("Оновлення ({0})", len(snap.upgrades))
            if snap.upgrades
            else _T("Оновлення")
        )
        self.pivot.items["installed"].setText(
            _TF("Встановлені ({0})", len(snap.installed))
        )
        self.upg_note.setText(_TF("списки: {0}", format_age(snap.lists_age_s)))
        self.status.setText(_TF("Оновлено о {0}", time.strftime("%H:%M")))
        if self.srch_table.topLevelItemCount():
            self._mark_installed()
        self._sync_buttons()

    def _fill_installed(self, pkgs: list[Package]) -> None:
        t = self.inst_table
        selected = getattr(_selected_payload(t), "name", None)
        t.setSortingEnabled(False)
        t.clear()
        dim = QColor(theme.color("text_secondary"))
        for p in pkgs:
            size = human_size(p.size_kb * 1024) if p.size_kb else "—"
            item = _Item(
                [p.name, p.version, p.arch, size, p.summary],
                [p.name, p.version, p.arch, p.size_kb, p.summary],
                p,
            )
            item.setTextAlignment(
                3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            item.setToolTip(4, p.summary)
            item.setToolTip(1, p.version)
            for col in (2, 3):
                item.setForeground(col, dim)
            t.addTopLevelItem(item)
            if p.name == selected:
                t.setCurrentItem(item)
        t.setSortingEnabled(True)
        self._filter_installed()

    def _filter_installed(self) -> None:
        needle = self.inst_filter.text().strip().lower()
        shown = 0
        t = self.inst_table
        for i in range(t.topLevelItemCount()):
            item = t.topLevelItem(i)
            if item is None:
                continue
            hide = (
                bool(needle)
                and needle not in item.text(0).lower()
                and needle not in item.text(4).lower()
            )
            item.setHidden(hide)
            shown += not hide
        total = t.topLevelItemCount()
        self.inst_note.setText(
            _TF("показано {0} з {1}", shown, total)
            if needle
            else _TF("пакетів: {0}", total)
        )

    def _fill_upgrades(self, ups: list[Upgrade]) -> None:
        t = self.upg_table
        t.setSortingEnabled(False)
        t.clear()
        accent = QColor(theme.color("accent_text"))
        dim = QColor(theme.color("text_secondary"))
        for u in ups:
            item = _Item(
                [u.name, u.old, u.new, u.suite], [u.name, u.old, u.new, u.suite], u
            )
            item.setForeground(2, accent)
            item.setForeground(3, dim)
            for col, text in ((1, u.old), (2, u.new)):
                item.setToolTip(col, text)
            t.addTopLevelItem(item)
        t.setSortingEnabled(True)
        t.setVisible(bool(ups))
        self.upg_empty.setVisible(not ups)

    # ------------------------------------------------------------ пошук
    def run_search(self) -> None:
        self.search_timer.stop()
        text = self.search_edit.text().strip()
        if not text:
            self.srch_table.clear()
            self.srch_table.hide()
            self.srch_empty.show()
            self.search_note.setText("")
            return
        try:
            cmd = build_search_cmd(text)
        except PackageError as e:
            self.search_note.setText(str(e))
            return
        if not host_connected(self.host):
            return
        self._search_seq += 1
        seq = self._search_seq
        self.search_note.setText(_T("Шукаю…"))
        run = self.runner_factory(None, False)
        start_task(
            self,
            lambda: parse_search(run(cmd, False)[1]),
            lambda res: self._on_search(seq, res),
            lambda msg: self.search_note.setText(msg),
            self.inline,
        )

    def _on_search(self, seq: int, res: object) -> None:
        if (
            seq != self._search_seq
        ):  # застаріла відповідь — користувач уже ввів інший запит
            return
        assert isinstance(res, list)
        t = self.srch_table
        t.setSortingEnabled(False)
        t.clear()
        for p in res:
            item = _Item([p.name, "", p.summary], [p.name, "", p.summary], p)
            item.setToolTip(2, p.summary)
            t.addTopLevelItem(item)
        t.setSortingEnabled(True)
        self._mark_installed()
        t.setVisible(bool(res))
        self.srch_empty.setVisible(not res)
        if not res:
            self.srch_empty.title_label.setText(_T("Нічого не знайдено"))
            self.srch_empty.hint_label.setText(
                _T(
                    "Спробуйте інше слово або оновіть списки пакетів на вкладці «Оновлення»."
                )
            )
        limit = _TF(" (перші {0})", SEARCH_LIMIT) if len(res) >= SEARCH_LIMIT else ""
        self.search_note.setText(_TF("знайдено: {0}", len(res)) + limit)
        self._sync_buttons()

    def _mark_installed(self) -> None:
        installed = (
            {p.name: p.version for p in self.snap.installed} if self.snap else {}
        )
        ok = QColor(theme.color("success"))
        t = self.srch_table
        for i in range(t.topLevelItemCount()):
            item = t.topLevelItem(i)
            if not isinstance(item, _Item):
                continue
            here = item.text(0) in installed
            item.setText(1, _T("встановлено") if here else "")
            item.keys[1] = "0" if here else "1"
            item.setForeground(1, ok)

    # ------------------------------------------------------------ деталі
    def _selected_name(self) -> str:
        table = {
            "installed": self.inst_table,
            "upgrades": self.upg_table,
            "search": self.srch_table,
        }[self.current_tab()]
        payload = _selected_payload(table)
        return getattr(payload, "name", "") if payload is not None else ""

    def show_details_selected(self) -> None:
        name = self._selected_name()
        if not name or not host_connected(self.host):
            return
        cmd = build_show_cmd(name)
        run = self.runner_factory(None, False)
        start_task(
            self,
            lambda: parse_show(run(cmd, False)[1]),
            lambda res: self._show_details(name, res),
            lambda msg: toast(
                self, False, _T("Не вдалося отримати деталі пакета"), msg
            ),
            self.inline,
        )

    def _show_details(self, name: str, fields: object) -> None:
        assert isinstance(fields, dict)
        if not fields:
            toast(self, False, name, _T("apt-cache не повернув відомостей про пакет"))
            return
        dlg = DetailsDialog(self.window(), name, fields)
        self.details_dialog = dlg
        if not self.inline:
            dlg.exec()
            dlg.deleteLater()

    # ------------------------------------------------------------ зміни
    def install_selected(self) -> None:
        name = self._selected_name()
        if name:
            self.start_change("install", [name], _TF("Встановлення «{0}»", name))

    def remove_selected(self) -> None:
        name = self._selected_name()
        if name:
            self.start_change("remove", [name], _TF("Видалення «{0}»", name))

    def upgrade_selected(self) -> None:
        name = self._selected_name()
        if name:
            self.start_change("upgrade", [name], _TF("Оновлення «{0}»", name))

    def upgrade_all(self) -> None:
        self.start_change("upgrade_all", [], _T("Оновлення всіх пакетів"))

    def update_lists(self) -> None:
        """apt-get update (без симуляції) → після завершення перечитати оновлення."""
        if self._op_running():
            return
        self._acquire_and_run(Operation(_T("Оновлення списків пакетів"), "update", []))

    def _op_running(self) -> bool:
        if self.op is not None and not self.op.finished:
            toast(
                self,
                False,
                _T("Зачекайте"),
                _T("Попередня операція з пакетами ще виконується"),
            )
            return True
        return False

    def start_change(self, op: str, names: list[str], title: str) -> None:
        """Симуляція (`apt-get -s`, без sudo) → підтвердження → sudo → виконання з живим виводом."""
        if self._op_running() or not host_connected(self.host):
            return
        try:
            build_apt_cmd(op, names)
        except PackageError as e:
            toast(self, False, title, str(e))
            return
        self.status.setText(_T("Перевіряю, що зміниться…"))
        run = self.runner_factory(None, False)
        start_task(
            self,
            lambda: simulate(run, op, names),
            lambda plan: self._after_simulation(Operation(title, op, names), plan),
            lambda msg: self._sim_failed(title, msg),
            self.inline,
        )

    def _sim_failed(self, title: str, message: str) -> None:
        self.status.setText("")
        toast(self, False, title, message)

    def _after_simulation(self, op: Operation, plan: object) -> None:
        assert isinstance(plan, Plan)
        self.status.setText("")
        if plan.errors:
            text = "\n".join(plan.errors)
            toast(self, False, op.title, friendly_error(text) or text)
            return
        if plan.empty:
            toast(self, True, op.title, _T("Змін не потрібно — усе вже актуально"))
            return
        if not self.confirm_plan(op, plan):
            return
        self._acquire_and_run(op)

    def confirm_plan(self, op: Operation, plan: Plan) -> bool:
        """Діалог підтвердження зі зведенням симуляції; при видаленнях — обов'язковий прапорець."""
        danger = ""
        ssh_pkgs = ssh_risk_packages(plan)
        if ssh_pkgs:
            danger = _TF(
                "Буде видалено SSH-сервер ({0}) — після цього підключитися до плати по SSH буде неможливо.",
                ", ".join(ssh_pkgs),
            )
        elif plan.remove:
            danger = _TF(
                "Буде видалено пакетів: {0}. Перевірте список — разом із ними можуть зникнути потрібні програми.",
                len(plan.remove),
            )
        if 0 <= plan.free_kb < LOW_DISK_KB:
            low = _TF(
                "На диску плати лишилось лише {0}.", human_size(plan.free_kb * 1024)
            )
            danger = f"{danger}\n{low}".strip()
        yes = {
            "install": _T("Встановити"),
            "remove": _T("Видалити"),
            "upgrade": _T("Оновити"),
            "upgrade_all": _T("Оновити все"),
        }.get(op.op, _T("Продовжити"))
        dlg = ConfirmDialog(
            self.window(),
            op.title,
            _T(
                "Перед виконанням apt-get змоделював зміни. Під час роботи dpkg операцію не можна безпечно перервати."
            ),
            yes=yes,
            danger=danger,
            ack=_T("Я переглянув список і погоджуюсь із видаленням")
            if plan.remove
            else "",
        )
        dlg.add_widget(PlanWidget(plan))
        self.confirm_dialog = dlg
        ok = bool(dlg.exec())
        dlg.deleteLater()
        return ok

    def _acquire_and_run(self, op: Operation) -> None:
        self.op = op
        self._open_op_card(op)
        self.gate.acquire(
            lambda run: self._run_op(op, run),
            lambda msg: self._op_finished(op, -1, msg, aborted=not msg),
        )

    def _run_op(self, op: Operation, run: Runner) -> None:
        """Запустити apt-get на платі відокремлено (sudo) і почати читати його журнал."""
        if self.op is not op:
            return
        self.op_runner = run
        cmd = build_start_cmd(op.op, op.names)
        host_log(self.host, _TF("[ПАКЕТИ] {0}", op.title))
        self.op_phase.setText(_T("Запуск apt-get…"))
        start_task(
            self,
            lambda: parse_start(run(cmd, True)[1]),
            lambda path: self._started(op, path),
            lambda msg: self._op_finished(op, -1, msg),
            self.inline,
        )

    def _started(self, op: Operation, path: object) -> None:
        if self.op is not op:
            return
        op.job_dir = str(path)
        self._sync_buttons()
        self._poll()

    def _poll(self) -> None:
        """Прочитати нову частину журналу операції (у фоні); у тестах — синхронно до завершення."""
        op = self.op
        if op is None or op.finished or not op.job_dir or not host_connected(self.host):
            return
        run = self.runner_factory(None, False)
        cmd = build_poll_cmd(op.job_dir, op.offset)
        gen = self._gen
        start_task(
            self,
            lambda: parse_poll(run(cmd, False)[1]),
            lambda res: self._on_poll(op, gen, res),
            lambda msg: self._on_poll_failed(op, gen, msg),
            self.inline,
        )

    def _on_poll(self, op: Operation, gen: int, res: object) -> None:
        if self.op is not op or gen != self._gen or op.finished:
            return
        assert isinstance(res, Poll)
        op.poll_fails = 0
        if res.gone:
            self._op_finished(op, -1, _T("Журнал операції на платі зник"))
            return
        if res.size >= op.offset:
            op.offset = res.size
            *lines, op.partial = (op.partial + res.data).split("\n")
            for line in lines:
                self._on_line(line)
        if res.rc is not None:
            if op.partial:
                self._on_line(op.partial)
                op.partial = ""
            self._op_finished(op, res.rc, "")
            return
        if self.inline:
            self._poll()
        else:
            self.poll_timer.start()

    def _on_poll_failed(self, op: Operation, gen: int, message: str) -> None:
        if self.op is not op or gen != self._gen or op.finished:
            return
        op.poll_fails += 1
        if op.poll_fails >= POLL_MAX_FAILS:
            self.op_phase.setText(
                _TF("Не вдається прочитати журнал операції: {0}", message)
            )
            return
        if not self.inline:
            self.poll_timer.start()

    def _on_line(self, line: str) -> None:
        op = self.op
        if op is None:
            return
        ev = parse_status_line(line)
        if ev is None:
            if line.strip():
                op.output.append(line)
                self.op_log.log(
                    line,
                    "err" if line.startswith(("E:", "dpkg: error")) else "rx",
                    stamp=False,
                )
            return
        if ev.kind == "dlstatus":
            self._set_progress(ev.pct, _TF("Завантаження: {0}", ev.text))
        elif ev.kind == "pmstatus":
            if not op.dpkg_started:
                op.dpkg_started = True
                self.op_cancel.setEnabled(False)
                self.op_cancel.setToolTip(
                    _T("dpkg уже змінює систему — переривати його небезпечно")
                )
            self._set_progress(ev.pct, ev.text)
        elif ev.kind == "pmerror":
            op.output.append(f"E: {ev.package}: {ev.text}")
            self.op_log.log(f"{ev.package}: {ev.text}", "err", stamp=False)

    def _set_progress(self, pct: float, text: str) -> None:
        self.op_busy.stop()
        self.op_busy.hide()
        self.op_bar.show()
        self.op_bar.setValue(round(pct))
        self.op_phase.setText(f"{round(pct)}% · {text}")

    def _open_op_card(self, op: Operation) -> None:
        self.op_kind = "info"
        self._style_op_card()
        self.op_title.setText(op.title + "…")
        self.op_phase.setText(_T("Очікую прав sudo…"))
        self.op_icon.hide()
        self.op_ring.show()
        self.op_ring.start()
        self.op_log.clear()
        self.op_log.setVisible(True)
        self.op_bar.hide()
        self.op_bar.setValue(0)
        self.op_busy.show()
        self.op_busy.start()
        self.op_cancel.show()
        self.op_cancel.setEnabled(True)
        self.op_cancel.setToolTip(_T("Перервати завантаження пакетів"))
        self.op_retry.hide()
        self.op_close.hide()
        self.op_card.show()
        self._sync_buttons()

    def _op_finished(
        self, op: Operation, code: int, message: str, aborted: bool = False
    ) -> None:
        """Підсумок операції. aborted=True — не введено пароль sudo (нічого не запускалось)."""
        if self.op is not op:
            return
        op.finished = True
        self.poll_timer.stop()
        self.op_ring.stop()
        self.op_ring.hide()
        self.op_busy.stop()
        self.op_busy.hide()
        self.op_cancel.hide()
        self.op_close.show()
        if aborted:
            self._close_op_card()
            return
        if op.job_dir:
            run = self.runner_factory(None, False)
            cleanup = build_cleanup_cmd(op.job_dir)
            start_task(
                self,
                lambda: run(cleanup, False),
                lambda _r: None,
                lambda _m: None,
                self.inline,
            )
        ok = code == 0
        text = "\n".join(op.output)
        summary = finish_message(code, op.cancelled, op.dpkg_started)
        reason = (
            message
            or summary
            or friendly_error(text)
            or last_line(text)
            or _TF("Код завершення {0}", code)
        )
        if op.cancelled and not ok:
            self.op_kind = "danger" if op.dpkg_started else "info"
            state = _T("скасовано")
        else:
            self.op_kind = "success" if ok else "danger"
            state = _T("готово") if ok else _T("помилка")
        self._style_op_card()
        self.op_icon.setVisible(self.op_kind != "info")
        self.op_title.setText(f"{op.title} — {state}")
        self.op_phase.setText(reason)
        if ok:
            self.op_bar.show()
            self.op_bar.setValue(100)
            self.op_log.setVisible(False)
        self.op_retry.setVisible(not ok and not op.cancelled and is_lock_error(text))
        if ok:
            host_log(self.host, _TF("[УСПІХ] {0}", op.title))
            notify(self, op.title, _T("Готово"), "success")
        else:
            host_log(self.host, _TF("[ПОМИЛКА] {0}: {1}", op.title, reason))
            notify(
                self,
                op.title,
                reason,
                "info" if op.cancelled and not op.dpkg_started else "error",
            )
        self._sync_buttons()
        self._dirty = True
        self.refresh()

    def _close_op_card(self) -> None:
        self.op = None
        self.op_runner = None
        self.op_card.hide()
        self._sync_buttons()

    def retry_operation(self) -> None:
        op = self.op
        if op is None:
            return
        self._close_op_card()
        if op.op == "update":
            self.update_lists()
        else:
            self.start_change(op.op, op.names, op.title)

    def cancel_operation(self) -> None:
        """Скасування лише до початку роботи dpkg: SIGTERM процесу apt-get (через sudo-виконавця операції).
        Позначка «скасовано» ставиться лише після успішного kill; підсумок — за кодом завершення."""
        op, run = self.op, self.op_runner
        if op is None or op.finished or op.dpkg_started:
            return
        if run is None or not op.job_dir:
            toast(
                self, False, op.title, _T("Скасувати не можна: apt-get ще не запущено")
            )
            return
        self.op_cancel.setEnabled(False)
        self.op_phase.setText(_T("Скасовую…"))
        cmd = build_cancel_cmd(op.job_dir)
        start_task(
            self,
            lambda: run(cmd, True),
            lambda res: self._after_cancel(op, res),
            lambda msg: self._cancel_failed(op, msg),
            self.inline,
        )

    def _after_cancel(self, op: Operation, res: object) -> None:
        code, out = res  # type: ignore[misc]  # результат Runner — (код, вивід)
        if code == 0:
            op.cancelled = True
            return
        self._cancel_failed(
            op,
            _T("процес apt-get ще не запущено") if "@@nopid" in out else last_line(out),
        )

    def _cancel_failed(self, op: Operation, message: str) -> None:
        if op.finished:
            return
        self.op_cancel.setEnabled(not op.dpkg_started)
        toast(
            self,
            False,
            op.title,
            _TF("Не вдалося скасувати: {0}", message or _T("невідома помилка")),
        )
