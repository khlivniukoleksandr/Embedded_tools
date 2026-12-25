"""Підрозділ «Процеси» вкладки «Система»: живий список процесів плати (як htop), підсумок навантаження й дії
(SIGTERM / SIGKILL / зміна пріоритету).

Дані — ОДНА команда на оновлення (PROCS_CMD): /proc (stat кожного процесу, meminfo, loadavg, uptime, stat) і `ps`
лише для користувача та повного рядка команди — працює і з procps, і з BusyBox. CPU % рахується як у htop: різниця
тактів процесу між двома знімками / час між ними (100 % = одне ядро); для першого знімка — середнє за час життя.
Розбір — чисті функції без Qt (тестуються на зразках виводу). PID і nice перевіряються до побудови команд."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QFont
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
    IndeterminateProgressRing,
    ProgressBar,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SegmentedWidget,
    Slider,
    TransparentTogglePushButton,
    TransparentToggleToolButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS
from core.ui import (
    EmptyState,
    copy_text,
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

REFRESH_MS = 2000
#: Бюджет часу на зупинку фонових задач, якщо контейнер не передав deadline, мс
SHUTDOWN_BUDGET_MS = 2000
NICE_MIN, NICE_MAX = -20, 19
#: Типові значення, якщо на платі немає getconf (BusyBox): USER_HZ і розмір сторінки Linux
DEFAULT_CLK_TCK = 100
DEFAULT_PAGE_SIZE = 4096
KTHREADD_PID = 2
CPU_WARN_PCT, CPU_DANGER_PCT = 50.0, 90.0
#: Ширина панелі, від якої плитки підсумку стоять в один рядок, px
KPI_ONE_ROW_MIN_W = 860
#: Процеси, завершення яких зачіпає всю плату або доступ до неї
CRITICAL_COMMS = {
    "systemd",
    "init",
    "sshd",
    "dropbear",
    "systemd-journal",
    "systemd-logind",
    "dbus-daemon",
}
STATE_TEXT = {
    "R": _T("виконується"),
    "S": _T("очікує"),
    "D": _T("очікує введення-виведення (не переривається)"),
    "Z": _T("зомбі"),
    "T": _T("зупинено"),
    "t": _T("зупинено налагоджувачем"),
    "I": _T("простоює (потік ядра)"),
    "X": _T("завершується"),
}
COLUMNS = (
    "PID",
    _T("Користувач"),
    "CPU %",
    _T("Пам. %"),
    "RSS",
    "NI",
    "S",
    _T("Запущено"),
    _T("Команда"),
)
COL_PID, COL_USER, COL_CPU, COL_MEM, COL_RSS, COL_NI, COL_STATE, COL_START, COL_CMD = (
    range(len(COLUMNS))
)

#: Одна команда на оновлення. $$ — PID цієї оболонки: її та її дочірні процеси (cat, ps) не показуємо, а ланцюжок
#: предків — це процеси поточної SSH-сесії (для попереджень).
PROCS_CMD = r"""LC_ALL=C; export LC_ALL
echo "@@meta"
echo "self=$$"
echo "me=$(id -un 2>/dev/null || id -u)"
echo "ncpu=$(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo)"
echo "tck=$(getconf CLK_TCK 2>/dev/null || echo 100)"
echo "pgsz=$(getconf PAGESIZE 2>/dev/null || echo 4096)"
echo "now=$(date +%s) $(date +%z)"
echo "loadavg=$(cat /proc/loadavg)"
echo "uptime=$(cat /proc/uptime)"
grep -E '^(cpu |btime )' /proc/stat
echo "@@mem"
cat /proc/meminfo
echo "@@stat"
cat /proc/[0-9]*/stat 2>/dev/null
echo
echo "@@ps"
ps -eo pid=,user:32=,args= 2>/dev/null || ps -o pid,user,args 2>/dev/null || ps 2>/dev/null
"""

_STAT_RE = re.compile(r"^(\d+) \((.*)\) (\S.*)$")
_STAT_HEAD_RE = re.compile(r"^\d+ \(")
#: Скільки рядків /proc/PID/stat склеювати, якщо comm містить перенесення рядка
STAT_MAX_JOIN = 3
_TZ_RE = re.compile(r"^([+-])(\d\d)(\d\d)$")
_PERM_MARKERS = ("operation not permitted", "permission denied")


# ---------------------------------------------------------------- дані та чисті функції


@dataclass
class Proc:
    """Процес зі знімка. ticks — utime+stime (такти), start_ticks — від завантаження, rss_kb — резидентна пам'ять."""

    pid: int
    ppid: int
    comm: str
    state: str
    nice: int
    ticks: int
    start_ticks: int
    rss_kb: int
    user: str = "?"
    command: str = ""
    cpu: float = 0.0
    mem: float = 0.0
    start_epoch: float = 0.0

    @property
    def kernel_thread(self) -> bool:
        return self.pid == KTHREADD_PID or self.ppid == KTHREADD_PID


@dataclass
class SysInfo:
    """Загальний стан плати: навантаження, пам'ять (кБ), час роботи (с), лічильники CPU (такти)."""

    load: tuple[float, float, float] = (0.0, 0.0, 0.0)
    running: int = 0
    uptime_s: float = 0.0
    ncpu: int = 1
    clk_tck: int = DEFAULT_CLK_TCK
    page_size: int = DEFAULT_PAGE_SIZE
    now: int = 0
    tz_offset_s: int = 0
    btime: int = 0
    me: str = ""
    self_pid: int = 0
    cpu_busy: int = 0
    cpu_total: int = 0
    cpu_pct: float = 0.0
    mem_total_kb: int = 0
    mem_avail_kb: int = 0
    swap_total_kb: int = 0
    swap_free_kb: int = 0


@dataclass
class Sample:
    """Знімок: загальний стан, процеси {pid: Proc} (без процесів самої команди) і PID поточної SSH-сесії."""

    info: SysInfo
    procs: dict[int, Proc] = field(default_factory=dict)
    session_pids: set[int] = field(default_factory=set)


def _int(text: str, default: int = 0) -> int:
    text = text.strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else default


def _float(text: str, default: float = 0.0) -> float:
    try:
        return float(text)
    except ValueError:
        return default


def parse_stat_line(line: str) -> Proc | None:
    """Рядок /proc/<pid>/stat → Proc (None — зіпсований рядок). comm може містити пробіли й дужки, тож поля
    після нього беремо від ОСТАННЬОЇ «)»."""
    m = _STAT_RE.match(line.strip())
    if not m:
        return None
    rest = m.group(3).split()
    # після comm: 0 state, 1 ppid, 11 utime, 12 stime, 16 nice, 19 starttime, 21 rss (сторінки)
    if len(rest) < 22 or not all(
        re.fullmatch(r"-?\d+", rest[i]) for i in (1, 11, 12, 16, 19, 21)
    ):
        return None
    return Proc(
        pid=int(m.group(1)),
        ppid=int(rest[1]),
        comm=m.group(2),
        state=rest[0][:1],
        nice=int(rest[16]),
        ticks=int(rest[11]) + int(rest[12]),
        start_ticks=int(rest[19]),
        rss_kb=max(
            int(rest[21]), 0
        ),  # поки в сторінках — у кБ перераховує parse_sample (потрібен pgsz)
    )


def parse_stat_lines(lines: Iterable[str]) -> list[Proc]:
    """Рядки /proc/*/stat → процеси. comm може містити перенесення рядка (prctl PR_SET_NAME) — тоді запис
    розірвано на кілька рядків: склеюємо їх (до STAT_MAX_JOIN), а перенесення в comm замінюємо на «?»."""
    procs: list[Proc] = []
    pending: list[str] = []
    for ln in lines:
        if pending and _STAT_HEAD_RE.match(ln) and parse_stat_line(ln) is not None:
            pending = []  # повний новий запис — попередній розірваний відкидаємо
        if pending:
            joined = parse_stat_line("?".join([*pending, ln]))
            if joined is not None:
                procs.append(joined)
                pending = []
                continue
            if len(pending) + 1 < STAT_MAX_JOIN and not _STAT_HEAD_RE.match(ln):
                pending.append(ln)
                continue
            pending = []
        p = parse_stat_line(ln)
        if p is not None:
            procs.append(p)
        elif _STAT_HEAD_RE.match(ln):
            pending = [ln]
    return procs


def parse_ps(lines: Iterable[str]) -> dict[int, tuple[str, str]]:
    """Вивід ps → {pid: (користувач, команда)}. procps без заголовка (pid user args) або BusyBox із заголовком
    (PID USER … COMMAND) — колонка команди шукається за заголовком."""
    out: dict[int, tuple[str, str]] = {}
    rows = [ln for ln in lines if ln.strip()]
    if not rows:
        return out
    head = rows[0].split()
    cmd_idx, user_idx = 2, 1
    if head and head[0] == "PID":
        rows = rows[1:]
        cmd_names = [i for i, h in enumerate(head) if h in ("COMMAND", "ARGS", "CMD")]
        cmd_idx = cmd_names[0] if cmd_names else len(head) - 1
        user_idx = head.index("USER") if "USER" in head else -1
    for row in rows:
        parts = row.split(None, cmd_idx)
        if len(parts) <= cmd_idx or not parts[0].isdigit():
            continue
        user = parts[user_idx] if user_idx >= 0 else "?"
        out[int(parts[0])] = (user, parts[cmd_idx].strip())
    return out


def _parse_meta(lines: Iterable[str], info: SysInfo) -> None:
    for ln in lines:
        key, _, value = ln.partition("=")
        if key == "self":
            info.self_pid = _int(value)
        elif key == "me":
            info.me = value.strip()
        elif key == "ncpu":
            info.ncpu = max(_int(value, 1), 1)
        elif key == "tck":
            info.clk_tck = max(_int(value, DEFAULT_CLK_TCK), 1)
        elif key == "pgsz":
            info.page_size = max(_int(value, DEFAULT_PAGE_SIZE), 1)
        elif key == "now":
            stamp, _, tz = value.partition(" ")
            info.now = _int(stamp)
            m = _TZ_RE.match(tz.strip())
            if m:
                sign = -1 if m.group(1) == "-" else 1
                info.tz_offset_s = sign * (
                    int(m.group(2)) * 3600 + int(m.group(3)) * 60
                )
        elif key == "loadavg":
            parts = value.split()
            if len(parts) >= 4:
                info.load = (_float(parts[0]), _float(parts[1]), _float(parts[2]))
                info.running = _int(parts[3].partition("/")[0])
        elif key == "uptime":
            info.uptime_s = _float(value.split()[0]) if value.split() else 0.0
        elif ln.startswith("cpu "):
            ticks = [_int(x) for x in ln.split()[1:]]
            idle = sum(ticks[3:5])  # idle + iowait
            info.cpu_total = sum(ticks[:8])
            info.cpu_busy = info.cpu_total - idle
        elif ln.startswith("btime "):
            info.btime = _int(ln.split()[1])


def _parse_meminfo(lines: Iterable[str], info: SysInfo) -> None:
    mem: dict[str, int] = {}
    for ln in lines:
        key, _, value = ln.partition(":")
        parts = value.split()
        if parts:
            mem[key.strip()] = _int(parts[0])
    info.mem_total_kb = mem.get("MemTotal", 0)
    avail = mem.get("MemAvailable")
    if avail is None:  # ядра до 3.14
        avail = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
    info.mem_avail_kb = avail
    info.swap_total_kb = mem.get("SwapTotal", 0)
    info.swap_free_kb = mem.get("SwapFree", 0)


def split_sections(out: str) -> dict[str, list[str]]:
    """Вивід PROCS_CMD → {назва секції: рядки} за маркерами «@@назва»."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for ln in out.splitlines():
        if ln.startswith("@@") and ln[2:].isalpha():
            current = sections.setdefault(ln[2:], [])
        elif current is not None:
            current.append(ln)
    return sections


def session_chain(ppids: dict[int, int], self_pid: int) -> set[int]:
    """PID предків оболонки команди: sshd-процеси поточної SSH-сесії. Без init і без процесу-слухача сервера
    (дочірнього до init): його завершення не розриває вже відкриті сесії."""
    chain: set[int] = set()
    pid = ppids.get(self_pid, 0)
    while pid > 1 and ppids.get(pid, 0) > 1 and pid not in chain:
        chain.add(pid)
        pid = ppids.get(pid, 0)
    return chain


def parse_sample(out: str) -> Sample:
    """Вивід PROCS_CMD → Sample. NetctlError — вивід не схожий на очікуваний (немає /proc або обрив)."""
    sec = split_sections(out)
    if "meta" not in sec or "stat" not in sec:
        raise NetctlError(last_line(out) or _T("Плата не повернула список процесів"))
    info = SysInfo()
    _parse_meta(sec["meta"], info)
    _parse_meminfo(sec.get("mem", []), info)
    raw = parse_stat_lines(sec["stat"])
    if not raw:
        raise NetctlError(_T("Плата не повернула список процесів"))
    ps = parse_ps(sec.get("ps", []))
    ppids = {p.pid: p.ppid for p in raw}
    sample = Sample(info, session_pids=session_chain(ppids, info.self_pid))
    page_kb = info.page_size // 1024 or 1
    for p in raw:
        if p.pid == info.self_pid or p.ppid == info.self_pid:
            continue
        p.rss_kb *= page_kb
        user, command = ps.get(p.pid, ("?", ""))
        p.user = user
        p.command = command or f"[{p.comm}]"
        sample.procs[p.pid] = p
    return sample


def compute_usage(cur: Sample, prev: Sample | None) -> None:
    """Заповнює cpu / mem / start_epoch процесів і загальне CPU % (htop-подібно: за інтервал між знімками)."""
    info = cur.info
    tck = info.clk_tck
    dt = info.uptime_s - prev.info.uptime_s if prev is not None else 0.0
    for p in cur.procs.values():
        p.start_epoch = info.btime + p.start_ticks / tck
        p.mem = p.rss_kb * 100.0 / info.mem_total_kb if info.mem_total_kb else 0.0
        old = prev.procs.get(p.pid) if prev is not None else None
        if old is not None and old.start_ticks == p.start_ticks and dt > 0:
            p.cpu = max(p.ticks - old.ticks, 0) / tck / dt * 100.0
        else:
            alive_s = info.uptime_s - p.start_ticks / tck
            p.cpu = p.ticks / tck / alive_s * 100.0 if alive_s > 0 else 0.0
    if prev is not None and info.cpu_total > prev.info.cpu_total:
        busy = info.cpu_busy - prev.info.cpu_busy
        info.cpu_pct = max(busy, 0) * 100.0 / (info.cpu_total - prev.info.cpu_total)
    elif info.cpu_total:
        info.cpu_pct = info.cpu_busy * 100.0 / info.cpu_total


def check_pid(pid: object) -> int:
    """PID для команди: лише додатне ціле (bool не приймається). NetctlError — інакше."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise NetctlError(_TF("Неприпустимий PID: {0}", pid))
    return pid


def check_start(start_ticks: object) -> int:
    if (
        isinstance(start_ticks, bool)
        or not isinstance(start_ticks, int)
        or start_ticks < 0
    ):
        raise NetctlError(_TF("Неприпустимий час запуску процесу: {0}", start_ticks))
    return start_ticks


def guard_cmd(pid: int, start_ticks: int, cmd: str) -> str:
    """Виконати cmd, лише якщо PID досі належить ТОМУ САМОМУ процесу: starttime (22-ге поле /proc/PID/stat, після
    ОСТАННЬОЇ «) » — comm може містити дужки й пробіли) збігається зі знімком. Інакше PID уже перевикористано —
    «No such process» і код 1 (action_message → «Процес уже завершився»)."""
    pid, start_ticks = check_pid(pid), check_start(start_ticks)
    gone = "{ echo 'No such process'; exit 1; }"
    return (
        f"s=$(cat /proc/{pid}/stat 2>/dev/null) || {gone}; s=${{s##*) }}; set -- $s; "
        f'[ "${{20}}" = {start_ticks} ] || {gone}; {cmd}'
    )


def build_signal_cmd(pid: int, signal: str, start_ticks: int) -> str:
    """kill -TERM|-KILL <pid> із перевіркою, що це той самий процес (guard_cmd)."""
    if signal not in ("TERM", "KILL"):
        raise NetctlError(_TF("Неприпустимий сигнал: {0}", signal))
    return guard_cmd(pid, start_ticks, f"kill -{signal} {check_pid(pid)}")


def build_renice_cmd(pid: int, nice: int, start_ticks: int) -> str:
    """renice -n <nice> -p <pid> (nice — ціле від −20 до 19) із перевіркою, що це той самий процес."""
    if (
        isinstance(nice, bool)
        or not isinstance(nice, int)
        or not NICE_MIN <= nice <= NICE_MAX
    ):
        raise NetctlError(_TF("Пріоритет має бути від {0} до {1}", NICE_MIN, NICE_MAX))
    return guard_cmd(pid, start_ticks, f"renice -n {nice} -p {check_pid(pid)}")


def is_permission_error(code: int, out: str) -> bool:
    low = out.lower()
    return code != 0 and any(m in low for m in _PERM_MARKERS)


def action_message(code: int, out: str) -> str:
    """Зрозуміле повідомлення про невдалу дію над процесом."""
    if "no such process" in out.lower():
        return _T("Процес уже завершився")
    if is_permission_error(code, out):
        return _T("Недостатньо прав")
    return last_line(out) or _TF("Код завершення {0}", code)


def kill_risk(proc: Proc, sample: Sample) -> str:
    """Попередження для завершення процесу ("" — звичайний процес)."""
    if proc.pid == 1:
        return _T(
            "Це init (PID 1). Його завершення зупинить або перезавантажить плату."
        )
    if proc.pid in sample.session_pids:
        return _T("Через цей процес працює ваша SSH-сесія — з'єднання буде розірвано.")
    if proc.comm in ("sshd", "dropbear"):
        return _T(
            "Це SSH-сервер. Після його завершення нові підключення до плати можуть стати неможливими."
        )
    if proc.comm in CRITICAL_COMMS or proc.comm.startswith("systemd"):
        return _T("Це системний процес. Його завершення може порушити роботу плати.")
    if proc.kernel_thread:
        return _T("Це потік ядра — сигнали йому зазвичай ігноруються.")
    return ""


def visible_pids(
    sample: Sample, text: str, mine_only: bool, kernel: bool, tree: bool
) -> set[int]:
    """PID, що проходять фільтр (рядок у команді/користувачі/PID, «лише мої», потоки ядра). У режимі дерева
    додаються предки знайдених процесів, щоб гілка лишалась цілою."""
    needle = text.strip().lower()
    procs = sample.procs
    hit: set[int] = set()
    for p in procs.values():
        if not kernel and p.kernel_thread:
            continue
        if mine_only and p.user != sample.info.me:
            continue
        if (
            needle
            and needle not in p.command.lower()
            and needle not in p.user.lower()
            and needle != str(p.pid)
        ):
            continue
        hit.add(p.pid)
    if tree and needle:
        for pid in list(hit):
            parent = procs[pid].ppid
            while parent in procs and parent not in hit:
                hit.add(parent)
                parent = procs[parent].ppid
    return hit


def format_uptime(seconds: float) -> str:
    s = int(seconds)
    days, hours, minutes = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if days:
        return _TF("{0} д {1} год", days, hours)
    if hours:
        return _TF("{0} год {1} хв", hours, minutes)
    return _TF("{0} хв", minutes)


def format_start(epoch: float, info: SysInfo) -> str:
    """Час запуску в часовому поясі плати: «ГГ:ХХ» — сьогодні, «ДД.ММ» — раніше."""
    if epoch <= 0:
        return "—"
    local = time.gmtime(epoch + info.tz_offset_s)
    today = time.gmtime(info.now + info.tz_offset_s)
    if local[:3] == today[:3]:
        return time.strftime("%H:%M", local)
    return time.strftime("%d.%m", local)


def human_kb(kb: int) -> str:
    return human_size(kb * 1024)


# ---------------------------------------------------------------- віджети


class _ProcItem(QTreeWidgetItem):
    """Рядок процесу: сортування за числовими ключами (keys), а не за текстом."""

    def __init__(self, pid: int):
        super().__init__()
        self.pid = pid
        self.keys: list[object] = [0] * len(COLUMNS)

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        a, b = self.keys[col], getattr(other, "keys", [None] * len(COLUMNS))[col]
        if type(a) is type(b):
            return a < b  # type: ignore[operator]  # ключі однієї колонки мають однаковий тип (int/float/str)
        return str(a) < str(b)


class KpiTile(QFrame):
    """Компактна плитка підсумку: підпис, значення, примітка і (необов'язково) тонка смужка заповнення."""

    def __init__(self, title: str, bar: bool = False):
        super().__init__()
        self.setObjectName("kpitile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(1)
        self.title = set_secondary(CaptionLabel(title))
        lay.addWidget(self.title)
        self.value = set_font_px(
            BodyLabel("—"), FONT_PX["body_strong"] + 1, QFont.Weight.DemiBold
        )
        lay.addWidget(self.value)
        self.note = set_secondary(CaptionLabel(""))
        lay.addWidget(self.note)
        self.bar = ProgressBar() if bar else None
        if self.bar is not None:
            self.bar.setFixedHeight(3)
            lay.addSpacing(3)
            lay.addWidget(self.bar)

    def set(self, value: str, note: str = "", pct: float | None = None) -> None:
        self.value.setText(value)
        self.note.setText(note)
        if self.bar is not None and pct is not None:
            self.bar.setValue(round(min(max(pct, 0.0), 100.0)))
            warn = pct >= CPU_DANGER_PCT
            self.bar.setCustomBarColor(
                QColor(theme.tok(False)["danger" if warn else "accent"]),
                QColor(theme.tok(True)["danger" if warn else "accent"]),
            )


class ReniceDialog(ConfirmDialog):
    """Зміна пріоритету (nice) процесу: повзунок −20…19."""

    def __init__(self, parent: QWidget, proc: Proc):
        super().__init__(
            parent,
            _TF("Пріоритет «{0}» (PID {1})", proc.comm, proc.pid),
            _T(
                "Менше значення — вищий пріоритет. Підвищення пріоритету (значення, менше за поточне) потребує sudo."
            ),
            yes=_T("Застосувати"),
        )
        row = QHBoxLayout()
        row.setSpacing(12)
        self.slider = Slider(Qt.Orientation.Horizontal)
        self.slider.setRange(NICE_MIN, NICE_MAX)
        self.slider.setValue(proc.nice)
        self.value = set_font_px(
            BodyLabel(""), FONT_PX["body_strong"], QFont.Weight.DemiBold
        )
        self.value.setMinimumWidth(150)
        row.addWidget(self.slider, 1)
        row.addWidget(self.value)
        box = QWidget()
        box.setLayout(row)
        self.add_widget(box)
        self.current = proc.nice
        self.slider.valueChanged.connect(self._sync)
        self._sync(proc.nice)

    def _sync(self, v: int) -> None:
        word = _T("високий") if v < 0 else _T("звичайний") if v == 0 else _T("низький")
        self.value.setText(f"{v:+d} · {word}" if v else f"0 · {word}")
        self.yesButton.setEnabled(v != self.current)

    def nice(self) -> int:
        return int(self.slider.value())


# ---------------------------------------------------------------- панель


class ProcessesPanel(QWidget):
    """Підрозділ «Процеси». host — SSHFileManager. Хуки: on_connected / on_reconnected / on_disconnected / shutdown.
    Оновлюється кожні REFRESH_MS, лише поки підрозділ видно і не натиснуто «Пауза».
    inline=True — задачі синхронно (тести); runner_factory(pw, is_root) → Runner можна підмінити."""

    def __init__(self, host: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.inline = False
        self.runner_factory: Callable[[str | None, bool], Runner] = ssh_runner_factory(
            host
        )
        self.gate = SudoGate(self, host, lambda pw, root: self.runner_factory(pw, root))
        self.sample: Sample | None = None
        self.items: dict[int, _ProcItem] = {}
        self._structure: tuple[tuple[int, int], ...] = ()
        self._loading = False
        self._acting = False
        self._loaded_at = ""
        self._gen = (
            0  # покоління підключення: росте при підключенні/відключенні/закритті
        )
        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh)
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
            FIF.APPLICATION,
            _T("Підключіться до пристрою"),
            _T("Відкрийте SSH-сесію з платою, щоб бачити процеси й керувати ними."),
        )
        self.loading = QWidget()
        ll = QVBoxLayout(self.loading)
        ll.addStretch(1)
        ring = IndeterminateProgressRing()
        ring.setFixedSize(36, 36)
        ll.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
        ll.addWidget(
            set_secondary(BodyLabel(_T("Отримую список процесів…"))),
            0,
            Qt.AlignmentFlag.AlignHCenter,
        )
        ll.addStretch(1)
        self.error = EmptyState(
            FIF.INFO, _T("Не вдалося отримати список процесів"), "", _T("Повторити")
        )
        self.error.action_clicked.connect(self.refresh)
        self.content = QWidget()
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        body.addLayout(self._build_kpis())
        body.addLayout(self._build_toolbar())
        self.tree = self._build_tree()
        body.addWidget(self.tree, 1)
        body.addWidget(self._build_footer())
        for w in (self.empty, self.loading, self.error):
            w.setMinimumHeight(300)
        for w in (self.empty, self.loading, self.error, self.content):
            lay.addWidget(w, 1)

    def _build_kpis(self) -> QGridLayout:
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self.kpi_cpu = KpiTile(_T("CPU"), bar=True)
        self.kpi_load = KpiTile(_T("Навантаження"))
        self.kpi_mem = KpiTile(_T("Пам'ять"), bar=True)
        self.kpi_swap = KpiTile(_T("Swap"), bar=True)
        self.kpi_uptime = KpiTile(_T("Час роботи"))
        self.kpi_procs = KpiTile(_T("Процеси"))
        self.kpis = [
            self.kpi_cpu,
            self.kpi_load,
            self.kpi_mem,
            self.kpi_swap,
            self.kpi_uptime,
            self.kpi_procs,
        ]
        self.kpi_grid = grid
        self.kpi_cols = 0
        self._layout_kpis(len(self.kpis))
        self._style_tiles()
        return grid

    def _layout_kpis(self, cols: int) -> None:
        """Плитки підсумку в cols колонок (6 — один рядок, 3 — два рядки на вузькій панелі)."""
        if cols == self.kpi_cols:
            return
        self.kpi_cols = cols
        for tile in self.kpis:
            self.kpi_grid.removeWidget(tile)
        for i in range(len(self.kpis)):
            self.kpi_grid.setColumnStretch(i, 1 if i < cols else 0)
        for i, tile in enumerate(self.kpis):
            self.kpi_grid.addWidget(tile, i // cols, i % cols)

    def _style_tiles(self) -> None:
        t = theme.tok()
        qss = (
            f"QFrame#kpitile {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        for tile in self.kpis:
            tile.setStyleSheet(qss)

    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.filter = SearchLineEdit()
        self.filter.setPlaceholderText(_T("Команда, користувач, PID"))
        self.filter.setClearButtonEnabled(True)
        self.filter.setMinimumWidth(180)
        self.filter.setMaximumWidth(320)
        self.filter.textChanged.connect(lambda _t: self.render())
        bar.addWidget(self.filter, 1)
        self.scope = SegmentedWidget()
        self.scope.addItem("all", _T("Усі"), lambda: self.render())
        self.scope.addItem("mine", _T("Лише мої"), lambda: self.render())
        self.scope.setCurrentItem("all")
        bar.addWidget(self.scope)
        self.btn_tree = TransparentTogglePushButton(FIF.ALIGNMENT, _T("Дерево"))
        self.btn_tree.setToolTip(_T("Дерево процесів (батьківські й дочірні)"))
        self.btn_tree.toggled.connect(lambda _on: self.render(rebuild=True))
        bar.addWidget(self.btn_tree)
        self.btn_view = TransparentToolButton(FIF.MORE)
        self.btn_view.setToolTip(_T("Вигляд"))
        self.act_kernel = QAction(_T("Показувати потоки ядра"), self)
        self.act_kernel.setCheckable(True)
        self.act_kernel.toggled.connect(lambda _on: self.render())
        self.btn_view.clicked.connect(self._view_menu)
        bar.addWidget(self.btn_view)
        self.status = set_secondary(CaptionLabel(""))
        # підпис стискається замість того, щоб розширювати рядок інструментів
        self.status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        bar.addWidget(self.status, 1, Qt.AlignmentFlag.AlignVCenter)
        self.btn_pause = TransparentToggleToolButton(FIF.PAUSE)
        self.btn_pause.setToolTip(_T("Призупинити оновлення"))
        self.btn_pause.toggled.connect(self._on_pause)
        bar.addWidget(self.btn_pause)
        return bar

    def _build_tree(self) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setColumnCount(len(COLUMNS))
        tree.setHeaderLabels(list(COLUMNS))
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(False)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        tree.setSortingEnabled(True)
        tree.sortByColumn(COL_CPU, Qt.SortOrder.DescendingOrder)
        tree.setMinimumHeight(220)
        tree.setIndentation(14)
        header = tree.header()
        assert header is not None
        header.setStretchLastSection(True)
        header.setSectionsMovable(False)
        widths = (64, 96, 62, 66, 76, 44, 34, 84)
        for i, w in enumerate(widths):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
            tree.setColumnWidth(i, w)
        for col in (COL_PID, COL_CPU, COL_MEM, COL_RSS, COL_NI):
            item = tree.headerItem()
            if item is not None:
                item.setTextAlignment(
                    col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
        tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(self._context_menu)
        tree.itemSelectionChanged.connect(self._sync_footer)
        return tree

    def _build_footer(self) -> QWidget:
        box = QFrame()
        box.setObjectName("procfooter")
        self.footer = box
        lay = QHBoxLayout(box)
        lay.setContentsMargins(14, 8, 10, 8)
        lay.setSpacing(8)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self.sel_title = set_font_px(
            BodyLabel(_T("Виберіть процес")), FONT_PX["body"], QFont.Weight.DemiBold
        )
        self.sel_cmd = QLabel("")
        self.sel_cmd.setFont(mono_font(9))
        self.sel_cmd.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.sel_cmd.setMinimumWidth(80)
        texts.addWidget(self.sel_title)
        texts.addWidget(self.sel_cmd)
        lay.addLayout(texts, 1)
        self.btn_nice = PushButton(FIF.SPEED_MEDIUM, _T("Пріоритет…"))
        self.btn_nice.clicked.connect(self.renice_selected)
        self.btn_term = PushButton(FIF.CLOSE, _T("Завершити"))
        self.btn_term.setToolTip(
            _T("Надіслати SIGTERM — процес може коректно завершити роботу")
        )
        self.btn_term.clicked.connect(lambda: self.signal_selected("TERM"))
        self.btn_kill = PushButton(FIF.DELETE, _T("Примусово"))
        self.btn_kill.setToolTip(
            _T("Надіслати SIGKILL — негайне завершення без збереження даних")
        )
        self.btn_kill.clicked.connect(lambda: self.signal_selected("KILL"))
        for b in (self.btn_nice, self.btn_term, self.btn_kill):
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self._style_footer()
        self._sync_footer()
        return box

    def _style_footer(self) -> None:
        t = theme.tok()
        self.footer.setStyleSheet(
            f"QFrame#procfooter {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        self.sel_cmd.setStyleSheet(
            f"color: {t['text_secondary']}; background: transparent;"
        )

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._style_tiles()
            self._style_footer()
            if self.sample is not None:
                self.render()

    # ------------------------------------------------------------ стани
    def _show_state(self, state: str) -> None:
        """disconnected | loading | error | content."""
        self.state = state
        self.empty.setVisible(state == "disconnected")
        self.loading.setVisible(state == "loading")
        self.error.setVisible(state == "error")
        self.content.setVisible(state == "content")

    def _set_status(self) -> None:
        parts = []
        if self.btn_pause.isChecked():
            parts.append(_T("Пауза"))
        elif self._loaded_at:
            parts.append(_TF("Оновлено о {0}", self._loaded_at))
        self.status.setText(" · ".join(parts))

    def _on_pause(self, paused: bool) -> None:
        self.btn_pause.setIcon(FIF.PLAY if paused else FIF.PAUSE)
        self.btn_pause.setToolTip(
            _T("Продовжити оновлення") if paused else _T("Призупинити оновлення")
        )
        self._sync_timer()
        self._set_status()
        if not paused:
            self.refresh()

    def _sync_timer(self) -> None:
        run = (
            self.isVisible()
            and host_connected(self.host)
            and not self.btn_pause.isChecked()
        )
        if run and not self.timer.isActive():
            self.timer.start()
        elif not run:
            self.timer.stop()

    def _view_menu(self) -> None:
        menu = RoundMenu(parent=self)
        menu.addAction(self.act_kernel)
        menu.exec(self.btn_view.mapToGlobal(self.btn_view.rect().bottomLeft()))

    # ------------------------------------------------------------ хуки
    def on_connected(self) -> None:
        self._gen += 1
        self._loading = False
        self.sample = None
        self.gate.reset()
        self._clear_tree()
        if self.isVisible():
            self._show_state("loading")
            self.refresh()
        self._sync_timer()

    def on_reconnected(self) -> None:
        self.on_connected()

    def on_disconnected(self) -> None:
        self._gen += 1
        self.timer.stop()
        self.sample = None
        self.gate.reset()
        self._loading = False
        self._clear_tree()
        self._show_state("disconnected")

    def shutdown(self, deadline: float | None = None) -> None:
        """Закриття вкладки: зупинити оновлення і дочекатися фонових задач до deadline (time.monotonic())."""
        self._gen += 1
        self.timer.stop()
        left_ms = (
            SHUTDOWN_BUDGET_MS
            if deadline is None
            else int((deadline - time.monotonic()) * 1000)
        )
        if left_ms > 0:
            wait_tasks(self, left_ms)

    def showEvent(self, e: Any) -> None:
        super().showEvent(e)
        if host_connected(self.host):
            if self.sample is None:
                self._show_state("loading")
            self.refresh()
        self._sync_timer()

    def hideEvent(self, e: Any) -> None:
        super().hideEvent(e)
        self.timer.stop()

    # ------------------------------------------------------------ завантаження
    def refresh(self) -> None:
        if not host_connected(self.host) or self._loading:
            return
        self._loading = True
        run = self.runner_factory(None, False)

        def job() -> object:
            code, out = run(PROCS_CMD, False)
            if code == -1:
                raise NetctlError(last_line(out) or _T("Плата не відповідає"))
            return parse_sample(out)

        gen = self._gen
        start_task(
            self,
            job,
            lambda res: self._on_loaded(res, gen),
            lambda msg: self._on_failed(msg, gen),
            self.inline,
        )

    def _on_loaded(self, res: object, gen: int | None = None) -> None:
        """Новий знімок. gen — покоління підключення на момент запиту: знімок зі старого з'єднання
        відкидається і не стає «попереднім» для розрахунку CPU %."""
        if gen is not None and gen != self._gen:
            return
        self._loading = False
        assert isinstance(res, Sample)
        if not host_connected(self.host):
            return
        compute_usage(res, self.sample)
        self.sample = res
        self._loaded_at = time.strftime("%H:%M:%S")
        self._show_state("content")
        self.render()

    def _on_failed(self, message: str, gen: int | None = None) -> None:
        if gen is not None and gen != self._gen:
            return
        self._loading = False
        if self.sample is None:
            self.error.hint_label.setText(message)
            self.error.hint_label.show()
            self._show_state("error")
            self.timer.stop()
        else:
            self.status.setText(_TF("Помилка оновлення: {0}", message))

    # ------------------------------------------------------------ рендер
    def render(self, rebuild: bool = False) -> None:
        sample = self.sample
        if sample is None:
            return
        self._render_kpis(sample)
        tree_mode = self.btn_tree.isChecked()
        pids = visible_pids(
            sample,
            self.filter.text(),
            self.scope.currentRouteKey() == "mine",
            self.act_kernel.isChecked(),
            tree_mode,
        )
        procs = [sample.procs[p] for p in sorted(pids)]
        structure = tuple((p.pid, p.ppid if tree_mode else 0) for p in procs)
        tree = self.tree
        selected = self.selected_pid()
        scroll = tree.verticalScrollBar()
        scroll_pos = scroll.value() if scroll is not None else 0
        tree.setUpdatesEnabled(False)
        tree.setSortingEnabled(False)
        if rebuild or structure != self._structure:
            self._rebuild(procs, tree_mode)
            self._structure = structure
        for p in procs:
            self._fill(self.items[p.pid], p, sample)
        tree.setSortingEnabled(True)
        if selected is not None and selected in self.items:
            tree.setCurrentItem(self.items[selected])
        if scroll is not None:
            scroll.setValue(scroll_pos)
        tree.setUpdatesEnabled(True)
        self._set_status()
        self._sync_footer()

    def _rebuild(self, procs: list[Proc], tree_mode: bool) -> None:
        tree = self.tree
        tree.clear()
        self.items = {p.pid: _ProcItem(p.pid) for p in procs}
        tree.setRootIsDecorated(tree_mode)
        for p in procs:
            item = self.items[p.pid]
            parent = self.items.get(p.ppid) if tree_mode else None
            if parent is not None:
                parent.addChild(item)
            else:
                tree.addTopLevelItem(item)
        if tree_mode:
            tree.expandAll()

    def _clear_tree(self) -> None:
        self.tree.clear()
        self.items = {}
        self._structure = ()
        self._sync_footer()

    def _fill(self, item: _ProcItem, p: Proc, sample: Sample) -> None:
        t = theme.tok()
        texts = (
            str(p.pid),
            p.user,
            f"{p.cpu:.1f}",
            f"{p.mem:.1f}",
            human_kb(p.rss_kb) if p.rss_kb else "—",
            str(p.nice),
            p.state,
            format_start(p.start_epoch, sample.info),
            p.command,
        )
        item.keys = [
            p.pid,
            p.user,
            p.cpu,
            p.mem,
            p.rss_kb,
            p.nice,
            p.state,
            p.start_ticks,
            p.command.lower(),
        ]
        for col, text in enumerate(texts):
            if item.text(col) != text:
                item.setText(col, text)
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for col in (COL_PID, COL_CPU, COL_MEM, COL_RSS, COL_NI):
            item.setTextAlignment(col, right)
        item.setTextAlignment(COL_STATE, Qt.AlignmentFlag.AlignCenter)
        item.setToolTip(COL_CMD, p.command)
        item.setToolTip(COL_STATE, STATE_TEXT.get(p.state, p.state))
        cpu_col = (
            t["danger"]
            if p.cpu >= CPU_DANGER_PCT
            else t["warning"]
            if p.cpu >= CPU_WARN_PCT
            else t["text"]
        )
        item.setForeground(COL_CPU, QColor(cpu_col))
        state_col = {
            "R": t["success"],
            "D": t["warning"],
            "Z": t["danger"],
            "T": t["info"],
        }.get(p.state, t["text_secondary"])
        item.setForeground(COL_STATE, QColor(state_col))
        dim = QColor(t["text_secondary"])
        for col in (COL_PID, COL_NI, COL_START):
            item.setForeground(col, dim)
        if p.kernel_thread:
            item.setForeground(COL_CMD, dim)

    def _render_kpis(self, sample: Sample) -> None:
        info = sample.info
        self.kpi_cpu.set(
            f"{info.cpu_pct:.0f} %", _TF("ядер: {0}", info.ncpu), info.cpu_pct
        )
        la = info.load
        per_core = la[0] / info.ncpu if info.ncpu else 0.0
        self.kpi_load.set(
            f"{la[0]:.2f}  {la[1]:.2f}  {la[2]:.2f}",
            _TF("{0:.0f} % на ядро", per_core * 100),
        )
        used = max(info.mem_total_kb - info.mem_avail_kb, 0)
        mem_pct = used * 100.0 / info.mem_total_kb if info.mem_total_kb else 0.0
        self.kpi_mem.set(
            human_kb(used), _TF("з {0}", human_kb(info.mem_total_kb)), mem_pct
        )
        if info.swap_total_kb:
            swap_used = max(info.swap_total_kb - info.swap_free_kb, 0)
            self.kpi_swap.set(
                human_kb(swap_used),
                _TF("з {0}", human_kb(info.swap_total_kb)),
                swap_used * 100.0 / info.swap_total_kb,
            )
        else:
            self.kpi_swap.set(_T("Немає"), _T("swap вимкнено"), 0.0)
        self.kpi_uptime.set(
            format_uptime(info.uptime_s), info.me and _TF("ви: {0}", info.me)
        )
        self.kpi_procs.set(
            str(len(sample.procs)), _TF("виконуються: {0}", info.running)
        )

    # ------------------------------------------------------------ вибір і дії
    def selected_pid(self) -> int | None:
        item = self.tree.currentItem()
        if not isinstance(item, _ProcItem) or not item.isSelected():
            return None
        return item.pid

    def selected(self) -> Proc | None:
        pid = self.selected_pid()
        if pid is None or self.sample is None:
            return None
        return self.sample.procs.get(pid)

    def select_pid(self, pid: int) -> None:
        item = self.items.get(pid)
        if item is not None:
            self.tree.setCurrentItem(item)

    def _sync_footer(self) -> None:
        proc = self.selected()
        for b in (self.btn_nice, self.btn_term, self.btn_kill):
            b.setEnabled(proc is not None and not self._acting)
        if proc is None:
            self.sel_title.setText(_T("Виберіть процес"))
            self.sel_cmd.setText(
                _T("Дії: завершити, завершити примусово, змінити пріоритет")
            )
            self.sel_cmd.setToolTip("")
            return
        self.sel_title.setText(f"{proc.comm} · PID {proc.pid} · {proc.user}")
        metrics = self.sel_cmd.fontMetrics()
        width = max(self.sel_cmd.width(), 200)
        self.sel_cmd.setText(
            metrics.elidedText(proc.command, Qt.TextElideMode.ElideMiddle, width)
        )
        self.sel_cmd.setToolTip(proc.command)

    def resizeEvent(self, e: Any) -> None:
        super().resizeEvent(e)
        # поріг більший за мінімальну ширину рядка з 6 плиток — інакше панель не змогла б звузитись
        self._layout_kpis(
            len(self.kpis) if self.width() >= KPI_ONE_ROW_MIN_W else len(self.kpis) // 2
        )
        self._sync_footer()

    def _context_menu(self, pos: Any) -> None:
        proc = self.selected()
        if proc is None:
            return
        menu = RoundMenu(parent=self)
        menu.addAction(
            QAction(
                FIF.CLOSE.icon(),
                _T("Завершити (SIGTERM)"),
                self,
                triggered=lambda: self.signal_selected("TERM"),
            )
        )
        menu.addAction(
            QAction(
                FIF.DELETE.icon(),
                _T("Примусово (SIGKILL)"),
                self,
                triggered=lambda: self.signal_selected("KILL"),
            )
        )
        menu.addAction(
            QAction(
                FIF.SPEED_MEDIUM.icon(),
                _T("Пріоритет…"),
                self,
                triggered=self.renice_selected,
            )
        )
        menu.addSeparator()
        menu.addAction(
            QAction(
                FIF.COPY.icon(),
                _T("Копіювати PID"),
                self,
                triggered=lambda: copy_text(str(proc.pid)),
            )
        )
        menu.addAction(
            QAction(
                FIF.COPY.icon(),
                _T("Копіювати команду"),
                self,
                triggered=lambda: copy_text(proc.command),
            )
        )
        viewport = self.tree.viewport()
        menu.exec(
            viewport.mapToGlobal(pos) if viewport is not None else self.mapToGlobal(pos)
        )

    def confirm_signal(self, proc: Proc, signal: str) -> bool:
        """Діалог підтвердження завершення (з сильним попередженням для критичних процесів)."""
        assert self.sample is not None
        risk = kill_risk(proc, self.sample)
        title = (
            _TF("Завершити «{0}» (PID {1})?", proc.comm, proc.pid)
            if signal == "TERM"
            else _TF("Примусово завершити «{0}» (PID {1})?", proc.comm, proc.pid)
        )
        text = (
            _T("Процес отримає SIGTERM і зможе коректно завершити роботу.")
            if signal == "TERM"
            else _T(
                "Процес отримає SIGKILL і буде зупинений негайно — незбережені дані буде втрачено."
            )
        )
        dlg = ConfirmDialog(
            self.window(),
            title,
            text,
            yes=_T("Завершити"),
            danger=risk,
            ack=_T("Я розумію наслідки") if risk else "",
        )
        cmd = QLabel(proc.command)
        cmd.setFont(mono_font(9))
        cmd.setWordWrap(True)
        cmd.setStyleSheet(f"color: {theme.color('text_secondary')};")
        dlg.add_widget(cmd)
        ok = bool(dlg.exec())
        dlg.deleteLater()
        return ok

    def signal_selected(self, signal: str) -> None:
        proc = self.selected()
        if proc is None or self._acting:
            return
        if not self.confirm_signal(proc, signal):
            return
        title = _TF("Завершення «{0}» (PID {1})", proc.comm, proc.pid)
        self.run_action(title, build_signal_cmd(proc.pid, signal, proc.start_ticks))

    def renice_selected(self) -> None:
        proc = self.selected()
        if proc is None or self._acting:
            return
        dlg = ReniceDialog(self.window(), proc)
        ok = bool(dlg.exec())
        nice = dlg.nice()
        dlg.deleteLater()
        if not ok:
            return
        title = _TF("Пріоритет «{0}» (PID {1}) → {2}", proc.comm, proc.pid, nice)
        self.run_action(title, build_renice_cmd(proc.pid, nice, proc.start_ticks))

    def run_action(self, title: str, cmd: str) -> None:
        """Спершу без sudo; при «Operation not permitted» — повтор із sudo (SudoGate)."""
        self._acting = True
        self._sync_footer()
        host_log(self.host, _TF("[СИСТЕМА] {0}", title))
        run = self.runner_factory(None, False)
        start_task(
            self,
            lambda: run(cmd, False),
            lambda res: self._after_plain(title, cmd, res),
            lambda msg: self._action_done(title, False, msg),
            self.inline,
        )

    def _after_plain(self, title: str, cmd: str, res: object) -> None:
        code, out = res  # type: ignore[misc]  # результат Runner — (код, вивід)
        if code == 0:
            self._action_done(title, True, "")
            return
        if not is_permission_error(code, out):
            self._action_done(title, False, action_message(code, out))
            return

        def with_sudo(run: Runner) -> None:
            start_task(
                self,
                lambda: run(cmd, True),
                lambda r: self._action_done(
                    title, r[0] == 0, "" if r[0] == 0 else action_message(*r)
                ),  # type: ignore[index]
                lambda msg: self._action_done(title, False, msg),
                self.inline,
            )

        self.gate.acquire(with_sudo, lambda msg: self._action_done(title, False, msg))

    def _action_done(self, title: str, ok: bool, message: str) -> None:
        self._acting = False
        self._sync_footer()
        if not ok and not message:  # скасовано введення пароля sudo
            return
        if ok:
            host_log(self.host, _TF("[УСПІХ] {0}", title))
            toast(self, True, title, _T("Готово"))
        else:
            host_log(self.host, _TF("[ПОМИЛКА] {0}: {1}", title, message))
            notify(self, title, message, "error")
        self.refresh()
