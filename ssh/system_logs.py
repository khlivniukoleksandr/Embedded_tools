"""Підсторінка «Журнали» вкладки «Система»: системний журнал і журнал ядра плати, фільтри, стеження наживо,
об'єднана стрічка з кількох підключених плат.

Джерела: journald (`journalctl -o json`), а на платах без systemd (BusyBox/Buildroot) — `logread`,
/var/log/messages і `dmesg -r`. Розбір виводу — чисті функції без Qt (тестуються окремо).

Модель потоків: разові команди (перевірка можливостей, завантаження, «Завантажити ще») — у фонових QThread
(network_ui.start_task) через SshRunner; стеження — окремий LogStream (QThread) на кожну плату, який розбирає рядки у
своєму потоці й складає записи в deque; GUI забирає їх таймером пачками раз на FLUSH_MS, тож балакучий журнал не
блокує інтерфейс. У пам'яті тримаємо не більше MAX_ENTRIES записів.
Пароль sudo передається лише через stdin (контракт SshRunner) і не потрапляє ні в argv, ні в журнал host.log."""

from __future__ import annotations

import heapq
import json
import re
import shlex
import time
from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from PyQt6 import sip
from PyQt6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import Action as MenuAction
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    DropDownPushButton,
    IndeterminateProgressBar,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PillPushButton,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SegmentedWidget,
    TogglePushButton,
    ToolTipFilter,
    TransparentPushButton,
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
    StatusBadge,
    mono_font,
    set_secondary,
    theme_changed,
)

from .netctl.models import scrub
from .netctl.runner import MIN_SCRUB_LEN, SshRunner, build_payload, sudo_wrap
from .network_ui import start_task, wait_tasks

# ---------------------------------------------------------------- константи

INITIAL_LINES = 2000
MAX_ENTRIES = 20_000
#: скільки записів GUI забирає зі стеження за один тік таймера
FLUSH_MS = 200
FLUSH_MAX = 5000
LOAD_TIMEOUT_S = 40.0
#: спільний бюджет на зупинку потоків при закритті вкладки, мс
SHUTDOWN_BUDGET_MS = 900
#: як часто перевіряти, які ще SSH-сесії підключені (лише коли сторінка видима), мс
BOARDS_POLL_MS = 2500
MAX_TEXT = 200
ROW_H = 26

#: (код, коротка мітка бейджа, назва syslog)
PRIORITIES = (
    (0, "EMERG", "emerg"),
    (1, "ALERT", "alert"),
    (2, "CRIT", "crit"),
    (3, "ERR", "err"),
    (4, "WARN", "warning"),
    (5, "NOTICE", "notice"),
    (6, "INFO", "info"),
    (7, "DEBUG", "debug"),
)
_LEVEL_BY_NAME = {name: code for code, _b, name in PRIORITIES} | {
    "error": 3,
    "warn": 4,
    "panic": 0,
}
#: категорійні кольори плат (світла / темна тема) — не перетинаються з кольорами рівнів
BOARD_COLORS_LIGHT = ("#0f766e", "#7c3aed", "#c2410c", "#be185d", "#0369a1", "#4d7c0f")
BOARD_COLORS_DARK = ("#2dd4bf", "#a78bfa", "#fb923c", "#f472b6", "#38bdf8", "#a3e635")

COL_BOARD, COL_TIME, COL_UNIT, COL_PRIO, COL_MSG = range(5)

#: поля journald, які запитуємо (--output-fields, systemd ≥ 236); __REALTIME_TIMESTAMP і __CURSOR є завжди
JOURNAL_FIELDS = (
    "MESSAGE,PRIORITY,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT,SYSLOG_IDENTIFIER,SYSLOG_FACILITY,_PID,_UID,_COMM,_EXE,"
    "_CMDLINE,_HOSTNAME,_TRANSPORT,_BOOT_ID,_KERNEL_DEVICE,_KERNEL_SUBSYSTEM,CODE_FILE,CODE_LINE,CODE_FUNC,"
    "ERRNO,UNIT"
)

_UNIT_RE = re.compile(r"^[A-Za-z0-9:_.@\\-]{1,200}$")
_BOOT_RE = re.compile(r"^(-?\d{1,4}|[0-9a-f]{32})$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")

# Ознаки обмеженого доступу (рядки stderr, не записи журналу)
_RESTRICTED = (
    "insufficient permissions",
    "not seeing messages from other users",
    "can see all messages",
    "operation not permitted",
    "permission denied",
)
_NO_GREP = ("compiled without pattern matching", "pattern matching support")
_NOTE_PREFIXES = (
    "journalctl:",
    "dmesg:",
    "logread:",
    "tail:",
    "sh:",
    "sudo:",
    "hint:",
    "users in groups",
    "pass -q",
    "-- ",
    "no journal files",
)

# ---------------------------------------------------------------- дані


@dataclass(slots=True)
class Entry:
    """Один запис журналу. ts — epoch-секунди (0 — невідомо); prio 0..7; unit — юніт/тег для колонки."""

    ts: float
    prio: int
    unit: str
    message: str
    host: str = ""
    pid: str = ""
    ident: str = ""
    board: str = ""
    board_idx: int = 0
    cursor: str = ""
    mono: float | None = None
    fields: dict[str, str] = field(default_factory=dict)


@dataclass
class Caps:
    """Що вміє плата щодо журналів (результат parse_probe)."""

    uid: int = -1
    groups: tuple[str, ...] = ()
    journal_ver: int = 0
    journal_ok: bool = False
    logread: bool = False
    messages: str = ""  # "" | "ok" | "noperm"
    dmesg: bool = False
    tz_offset: int = 0
    boot_epoch: float = 0.0
    grep_broken: bool = False

    @property
    def is_root(self) -> bool:
        return self.uid == 0

    @property
    def grep_ok(self) -> bool:
        return self.journal_ok and self.journal_ver >= 237 and not self.grep_broken

    def source(self, kind: str) -> str:
        """kind: system | kernel → journal | logread | messages | dmesg | "" (немає джерела)."""
        if self.journal_ok:
            return "journal"
        if kind == "kernel":
            return "dmesg" if self.dmesg else ""
        if self.logread:
            return "logread"
        if self.messages:
            return "messages"
        return ""


@dataclass(frozen=True)
class Filters:
    """Фільтри журналу. range: hour | day | boot | custom; boot — відносний номер (`0`, `-1`) або ID."""

    source: str = "system"
    unit: str = ""
    max_prio: int = 7
    errors_only: bool = False
    range: str = "boot"
    boot: str = ""
    since: str = ""
    until: str = ""
    text: str = ""

    @property
    def prio(self) -> int:
        return min(self.max_prio, 4 if self.errors_only else 7)


# ---------------------------------------------------------------- перевірка введення


def check_unit(unit: str) -> str:
    unit = unit.strip()
    if unit and not _UNIT_RE.match(unit):
        raise ValueError(_T("Недопустима назва юніта"))
    return unit


def check_boot(boot: str) -> str:
    boot = boot.strip()
    if boot and not _BOOT_RE.match(boot):
        raise ValueError(_T("Недопустимий ідентифікатор завантаження"))
    return boot


def check_date(text: str) -> str:
    """«РРРР-ММ-ДД[ ГГ:ХХ[:СС]]» → нормалізований рядок для journalctl ("" — не задано)."""
    text = text.strip().replace("T", " ")
    if not text:
        return ""
    if not _DATE_RE.match(text):
        raise ValueError(_TF("Неправильна дата: {0}", text[:40]))
    fmt = {10: "%Y-%m-%d", 16: "%Y-%m-%d %H:%M", 19: "%Y-%m-%d %H:%M:%S"}[len(text)]
    try:
        datetime.strptime(text, fmt)
    except ValueError:
        raise ValueError(_TF("Неправильна дата: {0}", text)) from None
    return text


def check_text(text: str) -> str:
    text = text.strip()
    if len(text) > MAX_TEXT or any(c in text for c in "\0\n\r"):
        raise ValueError(_T("Задовгий або некоректний текст пошуку"))
    return text


def validate(f: Filters) -> Filters:
    """Перевіряє все, що потрапить у команду; ValueError з повідомленням для користувача."""
    f = replace(
        f,
        unit=check_unit(f.unit),
        boot=check_boot(f.boot),
        since=check_date(f.since),
        until=check_date(f.until),
        text=check_text(f.text),
    )
    if f.source not in ("system", "kernel") or f.range not in (
        "hour",
        "day",
        "boot",
        "custom",
    ):
        raise ValueError(_T("Невідомий фільтр"))
    if not 0 <= f.max_prio <= 7:
        raise ValueError(_T("Невідомий фільтр"))
    return f


# ---------------------------------------------------------------- команди

PROBE_CMD = (
    "printf 'uid=%s\\n' \"$(id -u 2>/dev/null)\"; printf 'groups=%s\\n' \"$(id -nG 2>/dev/null)\"; "
    "command -v journalctl >/dev/null 2>&1 && printf 'journal=%s\\n' \"$(journalctl --version 2>/dev/null | head -n1)\"; "
    "{ [ -d /run/log/journal ] || [ -d /var/log/journal ]; } && echo jdir=1; "
    "[ -d /run/systemd/system ] && echo systemd=1; "
    "command -v logread >/dev/null 2>&1 && echo logread=1; "
    "if [ -r /var/log/messages ]; then echo messages=ok; elif [ -e /var/log/messages ]; then echo messages=noperm; fi; "
    "command -v dmesg >/dev/null 2>&1 && echo dmesg=1; "
    'printf \'tz=%s\\nnow=%s\\n\' "$(date +%z)" "$(date +%s)"; '
    "printf 'up=%s\\n' \"$(cut -d' ' -f1 /proc/uptime 2>/dev/null)\"; true"
)
UNITS_CMD = (
    "{ journalctl -F _SYSTEMD_UNIT --no-pager; "
    "systemctl list-units --type=service --all --no-legend --plain --no-pager; } 2>/dev/null | head -n 2000; true"
)
BOOTS_CMD = "journalctl --list-boots --no-pager 2>/dev/null | tail -n 30; true"
_DMESG_HDR = "echo \"@@EDT now=$(date +%s) up=$(cut -d' ' -f1 /proc/uptime)\"; "


def parse_probe(text: str) -> Caps:
    kv: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            kv[k.strip()] = v.strip()
    caps = Caps()
    try:
        caps.uid = int(kv.get("uid", "-1") or -1)
    except ValueError:
        caps.uid = -1
    caps.groups = tuple(kv.get("groups", "").split())
    m = re.search(r"systemd\s+(\d+)", kv.get("journal", ""))
    caps.journal_ver = int(m.group(1)) if m else (1 if "journal" in kv else 0)
    caps.journal_ok = bool(caps.journal_ver) and ("jdir" in kv or "systemd" in kv)
    caps.logread = kv.get("logread") == "1"
    caps.messages = (
        kv.get("messages", "") if kv.get("messages") in ("ok", "noperm") else ""
    )
    caps.dmesg = kv.get("dmesg") == "1"
    caps.tz_offset = parse_tz(kv.get("tz", ""))
    try:
        caps.boot_epoch = float(kv.get("now", "0")) - float(kv.get("up", "0"))
    except ValueError:
        caps.boot_epoch = 0.0
    return caps


def parse_tz(text: str) -> int:
    """«+0300» / «-05:30» → секунди."""
    m = re.match(r"^([+-])(\d{2}):?(\d{2})$", text.strip())
    if not m:
        return 0
    sec = int(m.group(2)) * 3600 + int(m.group(3)) * 60
    return -sec if m.group(1) == "-" else sec


def parse_units(text: str) -> list[str]:
    out: set[str] = set()
    for line in text.splitlines():
        tok = line.replace("●", " ").strip().split(" ", 1)[0]
        if tok and _UNIT_RE.match(tok) and "." in tok:
            out.add(tok)
    return sorted(out, key=str.lower)


def parse_boots(text: str) -> list[tuple[str, str, str]]:
    """`journalctl --list-boots` → [(відносний індекс, boot id, «початок — кінець»)], найновіше першим."""
    rows = []
    for line in text.splitlines():
        m = re.match(r"^\s*(-?\d+)\s+([0-9a-f]{32})\s+(.*)$", line)
        if not m:
            continue
        span = re.sub(r"\s+", " ", m.group(3).strip())
        rows.append((m.group(1), m.group(2), span))
    rows.sort(key=lambda r: int(r[0]), reverse=True)
    return rows


def journal_cmd(
    f: Filters,
    caps: Caps,
    *,
    n: int = INITIAL_LINES,
    before_ts: float | None = None,
    follow: bool = False,
    after_cursor: str = "",
) -> str:
    """Команда journalctl за фільтрами (усе з введення вже перевірено validate() і взято в лапки)."""
    p = ["journalctl", "--no-pager", "-q", "-o", "json"]
    if caps.journal_ver >= 236:
        p.append("--output-fields=" + JOURNAL_FIELDS)
    if f.source == "kernel":
        p.append("-k")
    elif f.unit:
        p += ["-u", shlex.quote(f.unit)]
    if f.prio < 7:
        p += ["-p", str(f.prio)]
    if f.range == "hour":
        p.append("--since=-1h")
    elif f.range == "day":
        p.append("--since=-24h")
    elif f.range == "boot":
        p.append("-b" + (" " + shlex.quote(f.boot) if f.boot else ""))
    else:
        if f.since:
            p.append("--since=" + shlex.quote(f.since))
        if f.until and before_ts is None:
            p.append("--until=" + shlex.quote(f.until))
    if f.text and caps.grep_ok:
        p.append("--grep=" + shlex.quote(re.escape(f.text)))
        if caps.journal_ver >= 246:
            p.append("--case-sensitive=false")
    if follow:
        p += ["-f"] + (
            ["--after-cursor=" + shlex.quote(after_cursor)]
            if after_cursor
            else ["-n", "0"]
        )
    else:
        p += ["-n", str(int(n))]
        if before_ts is not None:
            p.append(f"--until=@{before_ts:.6f}")
    return " ".join(p)


def fallback_cmd(
    kind: str, *, n: int = INITIAL_LINES, skip: int = 0, follow: bool = False
) -> str:
    """logread | messages | dmesg. skip — скільки найновіших рядків пропустити («Завантажити ще»)."""
    if kind == "logread":
        base, live = "logread", "logread -f"
    elif kind == "messages":
        base, live = "cat /var/log/messages", "tail -n 0 -F /var/log/messages"
    elif kind == "dmesg":
        base, live = "dmesg -r", "dmesg -r -w"
    else:
        raise ValueError(kind)
    if follow:
        return (_DMESG_HDR if kind == "dmesg" else "") + live
    tail = f" | tail -n {int(n) + int(skip)}" + (f" | head -n {int(n)}" if skip else "")
    return (_DMESG_HDR if kind == "dmesg" else "") + base + tail


def stream_script(cmd: str) -> str:
    """Обгортка для стеження без pty: команда живе, доки відкритий наш stdin (закрили канал або зупинили
    стеження → cat отримує EOF і вбиває команду), а коли команда завершується сама — завершується і канал."""
    return (
        "exec 3<&0\n"
        f"{cmd} <&- 3<&- &\n"
        "p=$!\n"
        "( cat <&3 >/dev/null 2>&1; kill $p 2>/dev/null ) >/dev/null 2>&1 &\n"
        "exec 3<&-\n"
        "wait $p\n"
    )


# ---------------------------------------------------------------- розбір


def _field_str(v: object) -> str:
    """Значення поля journald JSON: рядок, масив байтів (не-UTF-8 / двійкове), масив значень або null."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        if v and all(isinstance(x, int) for x in v):
            return bytes(x & 0xFF for x in v).decode("utf-8", "replace")
        return " | ".join(_field_str(x) for x in v)
    return str(v)


def _first(v: object) -> str:
    if isinstance(v, list) and v and not all(isinstance(x, int) for x in v):
        return _field_str(v[0])
    return _field_str(v)


def parse_journal_json(line: str) -> Entry | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    try:
        ts = int(_first(d.get("__REALTIME_TIMESTAMP")) or 0) / 1e6
    except ValueError:
        ts = 0.0
    try:
        prio = max(0, min(7, int(_first(d.get("PRIORITY")) or 6)))
    except ValueError:
        prio = 6
    ident = _first(d.get("SYSLOG_IDENTIFIER")) or _first(d.get("_COMM"))
    if _first(d.get("_TRANSPORT")) == "kernel":
        unit = "kernel"
    else:
        unit = (
            _first(d.get("_SYSTEMD_UNIT"))
            or _first(d.get("_SYSTEMD_USER_UNIT"))
            or ident
        )
    fields = {k: _field_str(v) for k, v in d.items() if k != "MESSAGE"}
    return Entry(
        ts=ts,
        prio=prio,
        unit=unit,
        message=_field_str(d.get("MESSAGE")).rstrip("\n"),
        host=_first(d.get("_HOSTNAME")),
        pid=_first(d.get("_PID")),
        ident=ident,
        cursor=_first(d.get("__CURSOR")),
        fields=fields,
    )


_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)([+-]\d{2}:?\d{2}|Z)?\s+(\S+)\s+([^\s\[:]+)(?:\[(\d+)\])?:\s?(.*)$"
)


def parse_short_iso(line: str) -> Entry | None:
    """`journalctl -o short-iso` / `short-iso-precise`: «2024-05-01T12:00:03+0300 host sshd[12]: текст»."""
    m = _ISO_RE.match(line)
    if not m:
        return None
    stamp, tz = m.group(1).replace(",", "."), m.group(2) or ""
    try:
        dt = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    off = 0 if tz in ("", "Z") else parse_tz(tz)
    ts = dt.replace(tzinfo=timezone(timedelta(seconds=off))).timestamp()
    msg = m.group(6)
    return Entry(
        ts=ts,
        prio=guess_priority(msg),
        unit=m.group(4),
        message=msg,
        host=m.group(3),
        pid=m.group(5) or "",
        ident=m.group(4),
    )


_MONTHS = {
    m: i
    for i, m in enumerate(
        (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ),
        1,
    )
}
_SYSLOG_RE = re.compile(
    r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})(?:\s+(\d{4}))?\s+(.*)$"
)
_FACLEVEL_RE = re.compile(r"^[a-z0-9]+\.([a-z]+)$")
_TAG_RE = re.compile(r"^([^\s\[:]+)(?:\[(\d+)\])?:$")


def _syslog_ts(
    mon: str,
    day: int,
    hms: tuple[int, int, int],
    year: int | None,
    tz_offset: int,
    now: float,
) -> float:
    tz = timezone(timedelta(seconds=tz_offset))
    y = year or datetime.fromtimestamp(now, tz).year
    try:
        ts = datetime(y, _MONTHS[mon], day, *hms, tzinfo=tz).timestamp()
    except (KeyError, ValueError):
        return 0.0
    if year is None and ts > now + 2 * 86400:  # грудневі записи, прочитані в січні
        ts = datetime(y - 1, _MONTHS[mon], day, *hms, tzinfo=tz).timestamp()
    return ts


def parse_syslog(
    line: str, tz_offset: int = 0, now: float | None = None
) -> Entry | None:
    """BusyBox logread / /var/log/messages: «[Wed ]Jan  1 00:00:05[ 2024][ host][ kern.info] tag[pid]: текст»."""
    m = _SYSLOG_RE.match(line)
    if not m:
        return None
    rest = m.group(7)
    host, prio = "", None
    toks = rest.split(" ", 2)
    i = 0
    for _ in range(2):  # «host kern.info tag:», «kern.info tag:», «host tag:», «tag:»
        if i >= len(toks):
            break
        lv = _FACLEVEL_RE.match(toks[i])
        if lv and lv.group(1) in _LEVEL_BY_NAME:
            prio = _LEVEL_BY_NAME[lv.group(1)]
            i += 1
            break
        if _TAG_RE.match(toks[i]) or i == 1:
            break
        host = toks[i]
        i += 1
    tail = " ".join(toks[i:])
    tag, _sep, msg = tail.partition(" ")
    tm = _TAG_RE.match(tag)
    if tm:
        ident, pid = tm.group(1), tm.group(2) or ""
    else:
        ident, pid, msg = "", "", tail
    ts = _syslog_ts(
        m.group(1),
        int(m.group(2)),
        (int(m.group(3)), int(m.group(4)), int(m.group(5))),
        int(m.group(6)) if m.group(6) else None,
        tz_offset,
        time.time() if now is None else now,
    )
    return Entry(
        ts=ts,
        prio=guess_priority(msg) if prio is None else prio,
        unit=ident,
        message=msg,
        host=host,
        pid=pid,
        ident=ident,
    )


_DMESG_RAW_RE = re.compile(r"^<(\d+)>(?:\[\s*(\d+\.\d+)\]\s?)?(.*)$")
_DMESG_T_RE = re.compile(
    r"^\[(?:\w{3}\s+)?([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(\d{4})\]\s?(.*)$"
)
_DMESG_PLAIN_RE = re.compile(r"^\[\s*(\d+\.\d+)\]\s?(.*)$")
_DMESG_X_RE = re.compile(r"^(\w+)\s*:\s*(\w+)\s*:\s?(.*)$")


def parse_dmesg(line: str, boot_epoch: float = 0.0, tz_offset: int = 0) -> Entry | None:
    """`dmesg -r` («<6>[    1.234] текст»), `dmesg -T` («[Mon May  1 12:00:03 2024] текст»), звичайний
    («[    1.234] текст») і `dmesg -x` («kern  :info  : [ 1.2] текст»)."""
    prio = None
    mx = _DMESG_X_RE.match(line)
    if mx and mx.group(2) in _LEVEL_BY_NAME and not line.startswith(("<", "[")):
        prio, line = _LEVEL_BY_NAME[mx.group(2)], mx.group(3)
    m = _DMESG_RAW_RE.match(line)
    if m:
        mono = float(m.group(2)) if m.group(2) else None
        return _kernel_entry(m.group(3), int(m.group(1)) & 7, mono, boot_epoch)
    m = _DMESG_T_RE.match(line)
    if m:
        ts = _syslog_ts(
            m.group(1),
            int(m.group(2)),
            (int(m.group(3)), int(m.group(4)), int(m.group(5))),
            int(m.group(6)),
            tz_offset,
            time.time(),
        )
        msg = m.group(7)
        return Entry(
            ts=ts,
            prio=guess_priority(msg) if prio is None else prio,
            unit="kernel",
            message=msg,
            ident="kernel",
        )
    m = _DMESG_PLAIN_RE.match(line)
    if m:
        return _kernel_entry(m.group(2), prio, float(m.group(1)), boot_epoch)
    return None


def _kernel_entry(
    msg: str, prio: int | None, mono: float | None, boot_epoch: float
) -> Entry:
    ts = boot_epoch + (mono or 0.0) if boot_epoch else 0.0
    return Entry(
        ts=ts,
        prio=guess_priority(msg) if prio is None else prio,
        unit="kernel",
        message=msg,
        ident="kernel",
        mono=mono,
    )


_ERR_WORDS = re.compile(
    r"\b(error|failed|failure|fatal|panic|segfault|oops|call trace)\b", re.IGNORECASE
)
_WARN_WORDS = re.compile(
    r"\b(warn|warning|deprecated|timed? ?out|retry)\b", re.IGNORECASE
)


def guess_priority(msg: str) -> int:
    """Рівень для форматів без рівня (short-iso, /var/log/messages, dmesg без -r) — за ключовими словами."""
    if _ERR_WORDS.search(msg):
        return 3
    if _WARN_WORDS.search(msg):
        return 4
    return 6


def is_note(line: str) -> bool:
    low = line.strip().lower()
    return bool(low) and low.startswith(_NOTE_PREFIXES)


class LineParser:
    """Розбір потоку рядків певного джерела зі станом (рядки-продовження, заголовок dmesg з часом запуску).
    feed(text) → нові записи; службові рядки (stderr: попередження, помилки) — у notes."""

    def __init__(self, kind: str, caps: Caps | None = None):
        self.kind = kind
        self.caps = caps or Caps()
        self.boot_epoch = self.caps.boot_epoch
        self.notes: list[str] = []
        self._last: Entry | None = None

    def feed(self, text: str) -> list[Entry]:
        out: list[Entry] = []
        for raw in text.splitlines():
            line = raw.rstrip("\r")
            if not line.strip():
                continue
            e = self._parse(line)
            if e is not None:
                out.append(e)
                self._last = e
                continue
            if line.startswith("@@EDT "):
                kv = dict(p.split("=", 1) for p in line[6:].split() if "=" in p)
                try:
                    self.boot_epoch = float(kv.get("now", "0")) - float(
                        kv.get("up", "0")
                    )
                except ValueError:
                    pass
                continue
            if is_note(line) or self._last is None:
                self.notes.append(line.strip())
            elif self.kind != "journal" or line[:1].isspace():
                self._last.message += (
                    "\n" + line.strip()
                )  # продовження багаторядкового запису
            else:
                self.notes.append(line.strip())
        return out

    def _parse(self, line: str) -> Entry | None:
        if self.kind == "journal":
            return parse_journal_json(line) or parse_short_iso(line)
        if self.kind == "dmesg":
            return parse_dmesg(line, self.boot_epoch, self.caps.tz_offset)
        return parse_syslog(line, self.caps.tz_offset)


def parse_output(
    kind: str, text: str, caps: Caps | None = None
) -> tuple[list[Entry], list[str]]:
    p = LineParser(kind, caps)
    entries = p.feed(text)
    return entries, p.notes


def restricted(notes: Iterable[str]) -> bool:
    return any(m in n.lower() for n in notes for m in _RESTRICTED)


def grep_unsupported(notes: Iterable[str]) -> bool:
    return any(m in n.lower() for n in notes for m in _NO_GREP)


def matches(
    e: Entry,
    f: Filters,
    *,
    client_text: bool,
    client_rest: bool,
    now: float | None = None,
) -> bool:
    """Фільтр на боці клієнта: текст — коли сервер не вміє --grep; решта — для logread/messages/dmesg."""
    if client_text and f.text and f.text.lower() not in e.message.lower():
        return False
    if not client_rest:
        return True
    if e.prio > f.prio:
        return False
    if (
        f.unit
        and f.source != "kernel"
        and f.unit not in (e.unit, e.ident)
        and f.unit.removesuffix(".service") not in (e.unit, e.ident)
    ):
        return False
    now = time.time() if now is None else now
    if f.range == "hour" and e.ts and e.ts < now - 3600:
        return False
    if f.range == "day" and e.ts and e.ts < now - 86400:
        return False
    if f.range == "custom" and e.ts:
        if f.since and e.ts < _local_ts(f.since):
            return False
        if f.until and e.ts > _local_ts(f.until, end=True):
            return False
    return True


def _local_ts(text: str, end: bool = False) -> float:
    fmt = {10: "%Y-%m-%d", 16: "%Y-%m-%d %H:%M", 19: "%Y-%m-%d %H:%M:%S"}[len(text)]
    dt = datetime.strptime(text, fmt)
    if end and len(text) == 10:
        dt += timedelta(days=1)
    return dt.timestamp()


def merge_sorted(lists: Iterable[list[Entry]]) -> list[Entry]:
    """Злиття відсортованих за часом стрічок кількох плат в одну хронологію (стабільно)."""
    return list(
        heapq.merge(
            *(sorted(lst, key=lambda e: e.ts) for lst in lists), key=lambda e: e.ts
        )
    )


def find_spans(text: str, needle: str) -> list[tuple[int, int]]:
    """Позиції збігів needle у text без урахування регістру: [(початок, довжина)]."""
    if not needle:
        return []
    low, nd = text.lower(), needle.lower()
    if len(low) != len(text):
        return []
    out, i = [], low.find(nd)
    while i >= 0 and len(out) < 50:
        out.append((i, len(nd)))
        i = low.find(nd, i + len(nd))
    return out


def fmt_time(ts: float) -> str:
    if not ts:
        return "—"
    lt = time.localtime(ts)
    return time.strftime("%m-%d %H:%M:%S", lt) + f".{int(ts * 1000) % 1000:03d}"


def fmt_iso(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="microseconds")


def unit_label(unit: str) -> str:
    return unit.removesuffix(".service")


def prio_name(prio: int) -> str:
    return PRIORITIES[max(0, min(7, prio))][2]


def format_line(e: Entry) -> str:
    """Запис як рядок текстового журналу (копіювання, експорт .log)."""
    who = e.ident or e.unit or "-"
    pid = f"[{e.pid}]" if e.pid else ""
    board = f"[{e.board}] " if e.board else ""
    host = f"{e.host} " if e.host else ""
    return f"{fmt_iso(e.ts) or '-'} {board}{host}{who}{pid} <{prio_name(e.prio)}>: {e.message}"


def to_json(e: Entry) -> dict[str, object]:
    d: dict[str, object] = {
        "time": fmt_iso(e.ts),
        "board": e.board,
        "host": e.host,
        "unit": e.unit,
        "identifier": e.ident,
        "pid": e.pid,
        "priority": e.prio,
        "priority_name": prio_name(e.prio),
        "message": e.message,
    }
    if e.fields:
        d["fields"] = dict(e.fields)
    return d


def export_text(entries: Iterable[Entry], fmt: str) -> str:
    if fmt == "json":
        return (
            json.dumps([to_json(e) for e in entries], ensure_ascii=False, indent=1)
            + "\n"
        )
    return "".join(format_line(e) + "\n" for e in entries)


# ---------------------------------------------------------------- стеження (потік)


def open_stream_channel(
    client: Any, cmd: str, use_sudo: bool, sudo_password: str | None
) -> Any:
    """Відкриває окремий SSH-канал без pty і запускає cmd під stream_script (stderr об'єднано зі stdout).
    Пароль sudo пишеться лише у stdin каналу (не в argv); stdin лишається відкритим — його закриття зупиняє
    команду. Повертає канал із тайм-аутом читання 0,3 с. Спільне для LogStream і service_manager.JournalThread."""
    tr = client.get_transport()
    if not tr or not tr.is_active():
        raise ConnectionError(_T("SSH-з'єднання неактивне"))
    ch = tr.open_session(timeout=10)
    try:
        ch.set_combine_stderr(True)
        script = stream_script(cmd)
        ch.exec_command(
            sudo_wrap(script) if use_sudo else "sh -c " + shlex.quote(script)
        )
        payload = build_payload(sudo_password, use_sudo, None)
        if payload:
            ch.sendall(payload.encode())
        ch.settimeout(0.3)
    except Exception:
        ch.close()
        raise
    return ch


def stream_secrets(sudo_password: str | None, use_sudo: bool) -> list[str]:
    """Що вирізати з виводу потоку: пароль sudo (якщо його передавали й він не надто короткий)."""
    if use_sudo and sudo_password and len(sudo_password) >= MIN_SCRUB_LEN:
        return [sudo_password]
    return []


class LogStream(QThread):
    """Стеження за журналом однієї плати. Окремий SSH-канал без pty; пароль sudo — лише у stdin. Рядки
    розбираються в цьому потоці; готові записи кладуться в sink (deque — потокобезпечний append/popleft)."""

    ended = pyqtSignal(str)

    def __init__(
        self,
        client: Any,
        cmd: str,
        use_sudo: bool,
        sudo_password: str | None,
        parser: LineParser,
        sink: deque[Entry],
        board: str,
        board_idx: int,
    ):
        super().__init__()
        self.client = client
        self.cmd = cmd
        self.use_sudo = use_sudo
        self.sudo_password = sudo_password
        self.parser = parser
        self.sink = sink
        self.board, self.board_idx = board, board_idx
        self.on_entry: Callable[[Entry], bool] | None = None
        self._stop = False
        self.channel: Any = None

    def stop(self) -> None:
        """Неблокуюча зупинка: EOF у stdin (віддалена команда завершується) і закриття каналу."""
        self._stop = True
        ch = self.channel
        if ch is None:
            return
        for fn in (ch.shutdown_write, ch.close):
            try:
                fn()
            except Exception:  # noqa: BLE001, S110 — канал уже закритий
                pass

    def run(self) -> None:
        reason = ""
        secrets = stream_secrets(self.sudo_password, self.use_sudo)
        try:
            self.channel = ch = open_stream_channel(
                self.client, self.cmd, self.use_sudo, self.sudo_password
            )
            buf = b""
            while not self._stop:
                try:
                    data = ch.recv(65536)
                except TimeoutError:
                    if ch.exit_status_ready() and not ch.recv_ready():
                        break
                    continue
                if not data:
                    break
                buf += data
                if b"\n" in buf:
                    done, buf = buf.rsplit(b"\n", 1)
                    self._push(scrub(done.decode("utf-8", "replace"), secrets))
            if buf and not self._stop:
                self._push(scrub(buf.decode("utf-8", "replace"), secrets))
            if not self._stop:
                notes = [n for n in self.parser.notes if not n.startswith("-- ")]
                reason = notes[-1] if notes else _T("Потік журналу завершився.")
        except Exception as e:  # noqa: BLE001 — показуємо лише тип (без адрес і шляхів)
            if not self._stop:
                reason = _TF("Потік журналу перервано: {0}", type(e).__name__)
        finally:
            try:
                if self.channel is not None:
                    self.channel.close()
            except Exception:  # noqa: BLE001, S110
                pass
        if not self._stop:
            self.ended.emit(reason)

    def _push(self, text: str) -> None:
        for e in self.parser.feed(text):
            e.board, e.board_idx = self.board, self.board_idx
            if self.on_entry is None or self.on_entry(e):
                self.sink.append(e)


#: потоки, що ще працюють після закриття вкладки: тримаємо посилання, щоб Python не знищив QThread завчасно
_ORPHANS: set[QThread] = set()


def _keep_until_finished(t: QThread) -> None:
    if t.isRunning():
        _ORPHANS.add(t)
        t.finished.connect(lambda: _ORPHANS.discard(t))


# ---------------------------------------------------------------- модель і відображення


class LogModel(QAbstractTableModel):
    """Видимі (відфільтровані) записи. Віртуалізоване відображення: QTableView питає лише видимі рядки."""

    HEADERS = ("Плата", "Час", "Юніт", "Рівень", "Повідомлення")

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.rows: list[Entry] = []
        self.wrap = False

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
            return _T(self.HEADERS[section])
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        e = self.rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.UserRole:
            return e
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_BOARD:
                return e.board
            if col == COL_TIME:
                return fmt_time(e.ts)
            if col == COL_UNIT:
                return unit_label(e.unit)
            if col == COL_PRIO:
                return PRIORITIES[e.prio][1]
            return self.display_message(e)
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_MSG and len(e.message) > 80:
                return e.message[:600]
            if col == COL_UNIT:
                return e.unit
        return None

    def display_message(self, e: Entry) -> str:
        if self.wrap:
            return e.message.replace("\n", "\u2028")
        return e.message.replace("\n", " ⏎ ")

    def set_rows(self, rows: list[Entry]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def append(self, rows: list[Entry]) -> None:
        if not rows:
            return
        n = len(self.rows)
        self.beginInsertRows(QModelIndex(), n, n + len(rows) - 1)
        self.rows.extend(rows)
        self.endInsertRows()

    def prepend(self, rows: list[Entry]) -> None:
        if not rows:
            return
        self.beginInsertRows(QModelIndex(), 0, len(rows) - 1)
        self.rows[0:0] = rows
        self.endInsertRows()

    def drop_head(self, k: int) -> None:
        k = min(k, len(self.rows))
        if k <= 0:
            return
        self.beginRemoveRows(QModelIndex(), 0, k - 1)
        del self.rows[:k]
        self.endRemoveRows()


def prio_colors(prio: int, t: dict[str, str]) -> tuple[str, str]:
    """(текст, тло) бейджа рівня з токенів теми. crit і важливіші — суцільна заливка."""
    if prio <= 2:
        return "#ffffff", t["danger"] if not theme.is_dark() else theme.mix(
            t["danger"], "#000000", 0.35
        )
    name = {3: "danger", 4: "warning", 5: "info", 6: "neutral"}.get(prio)
    if name is None:
        return t["text_disabled"], t["neutral_soft"]
    return t[name], t[f"{name}_soft"]


def board_color(idx: int) -> str:
    pal = BOARD_COLORS_DARK if theme.is_dark() else BOARD_COLORS_LIGHT
    return pal[idx % len(pal)]


def dot_icon(col: str, size: int = 12) -> QIcon:
    pm = QPixmap(QSize(size * 2, size * 2))
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(col))
    p.drawEllipse(QRectF(size * 0.2, size * 0.2, size * 0.6, size * 0.6))
    p.end()
    return QIcon(pm)


class LogDelegate(QStyledItemDelegate):
    """Малює клітинки: бейдж рівня, крапку плати, моноширинний час і повідомлення з підсвіченими збігами."""

    def __init__(self, model: LogModel, parent: QObject | None = None):
        super().__init__(parent)
        self.model = model
        self.needle = ""
        self.mono = mono_font(10)
        self.ui = QFont()
        self.refresh()

    def refresh(self) -> None:
        self.t = theme.tok()
        self.ui = QApplication.font()
        self.ui.setPixelSize(FONT_PX["body"])
        self.badge_font = QFont(self.ui)
        self.badge_font.setPixelSize(10)
        self.badge_font.setWeight(QFont.Weight.Bold)
        self.badge_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)

    def _background(
        self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        assert style is not None
        style.drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, p, opt.widget
        )
        p.setPen(QColor(self.t["divider"]))
        r = option.rect
        p.drawLine(r.bottomLeft(), r.bottomRight())

    def paint(
        self, p: QPainter | None, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        if p is None:
            return
        e = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(e, Entry):
            return
        p.save()
        self._background(p, option, index)
        r = option.rect.adjusted(8, 0, -8, 0)
        col = index.column()
        t = self.t
        if col == COL_PRIO:
            fg, bg = prio_colors(e.prio, t)
            p.setFont(self.badge_font)
            label = PRIORITIES[e.prio][1]
            w = QFontMetrics(self.badge_font).horizontalAdvance(label) + 14
            h = 18
            y = r.top() + (min(r.height(), ROW_H) - h) / 2
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(bg) if not bg.startswith("rgba") else _qcolor(bg))
            p.drawRoundedRect(QRectF(r.left(), y, w, h), h / 2, h / 2)
            p.setPen(QColor(fg))
            p.drawText(QRectF(r.left(), y, w, h), Qt.AlignmentFlag.AlignCenter, label)
        elif col == COL_BOARD:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(board_color(e.board_idx)))
            cy = r.top() + min(r.height(), ROW_H) / 2
            p.drawEllipse(QPointF(r.left() + 4, cy), 4, 4)
            p.setFont(self.ui)
            p.setPen(QColor(t["text"]))
            fm = QFontMetrics(self.ui)
            tr = QRectF(r.left() + 14, r.top(), r.width() - 14, min(r.height(), ROW_H))
            p.drawText(
                tr,
                Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(e.board, Qt.TextElideMode.ElideRight, int(tr.width())),
            )
        elif col in (COL_TIME, COL_UNIT):
            font = self.mono if col == COL_TIME else self.ui
            p.setFont(font)
            p.setPen(QColor(t["text_secondary"] if col == COL_TIME else t["text"]))
            text = str(index.data() or "")
            fm = QFontMetrics(font)
            tr = QRectF(r.left(), r.top(), r.width(), min(r.height(), ROW_H))
            p.drawText(
                tr,
                Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(text, Qt.TextElideMode.ElideRight, int(tr.width())),
            )
        else:
            self._paint_message(p, r, e)
        p.restore()

    def _paint_message(self, p: QPainter, r: Any, e: Entry) -> None:
        text = self.model.display_message(e)
        fm = QFontMetrics(self.mono)
        if not self.model.wrap:
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, r.width())
        layout = self._layout(text, r.width())
        col = self.t["danger"] if e.prio <= 3 else self.t["text"]
        p.setPen(QColor(col))
        top = r.top() + (ROW_H - fm.height()) / 2
        layout.draw(p, QPointF(r.left(), top))

    def _layout(self, text: str, width: int) -> QTextLayout:
        layout = QTextLayout(text, self.mono)
        opt = QTextOption()
        opt.setWrapMode(
            QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
            if self.model.wrap
            else QTextOption.WrapMode.NoWrap
        )
        layout.setTextOption(opt)
        spans = find_spans(text, self.needle)
        if spans:
            fmt = QTextCharFormat()
            fmt.setBackground(_qcolor(self.t["warning_border"]))
            ranges = []
            for start, ln in spans:
                fr = QTextLayout.FormatRange()
                fr.start, fr.length, fr.format = start, ln, fmt
                ranges.append(fr)
            layout.setFormats(ranges)
        layout.beginLayout()
        y = 0.0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, y))
            y += line.height()
        layout.endLayout()
        return layout

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if index.column() != COL_MSG or not self.model.wrap:
            return QSize(60, ROW_H)
        e = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(e, Entry):
            return QSize(60, ROW_H)
        view = option.widget
        width = view.columnWidth(COL_MSG) - 16 if isinstance(view, QTableView) else 600
        lay = self._layout(self.model.display_message(e), max(80, width))
        h = int(lay.boundingRect().height()) + ROW_H - QFontMetrics(self.mono).height()
        return QSize(60, max(ROW_H, h))


def _qcolor(value: str) -> QColor:
    if not value.startswith("rgba("):
        return QColor(value)
    r, g, b, a = (x.strip() for x in value[5:-1].split(","))
    c = QColor(int(r), int(g), int(b))
    c.setAlphaF(float(a))
    return c


# ---------------------------------------------------------------- плати


class LogsHost(Protocol):
    """Що сторінка бере від SSHFileManager."""

    ssh_client: object

    def log(self, text: str) -> None: ...

    def _get_sudo_password(self) -> str | None: ...


@dataclass(eq=False)
class Board:
    """Підключена плата у стрічці: власний host (SSHFileManager), можливості, стан sudo і стеження."""

    host: Any
    label: str
    idx: int = 0
    caps: Caps | None = None
    sudo: bool = False
    pw: str | None = None
    restricted: bool = False
    kind: str = ""
    cursor: str = ""
    last_mono: float = -1.0
    oldest_ts: float = 0.0
    skip: int = 0
    error: str = ""
    units: list[str] = field(default_factory=list)
    boots: list[tuple[str, str, str]] = field(default_factory=list)


def host_alive(host: Any) -> bool:
    client = getattr(host, "ssh_client", None)
    if client is None or getattr(host, "_connection_loss_handled", False):
        return False
    try:
        tr = client.get_transport()
        return bool(tr and tr.is_active())
    except Exception:  # noqa: BLE001 — підставні клієнти в тестах або закритий транспорт
        return False


def host_label(host: Any) -> str:
    title = str(getattr(host, "_tab_title", "") or "")
    if title and title != _T("Нове підключення"):
        return title
    creds = getattr(host, "connection_credentials", None) or {}
    return str(creds.get("host") or getattr(host, "connected_user", "") or "?")


def sibling_hosts(widget: QWidget, own: Any) -> list[Any]:
    """Інші підключені SSH-сесії робочого простору (лише читання): шукаємо предка з _pages() — SshWorkspace."""
    w: QObject | None = widget.parent()
    while w is not None:
        pages = getattr(w, "_pages", None)
        if callable(pages):
            try:
                found = list(pages())
            except Exception:  # noqa: BLE001
                return []
            return [h for h in found if h is not own and host_alive(h)]
        w = w.parent()
    return []


# ---------------------------------------------------------------- сторінка

RANGES = (
    ("hour", "Остання година"),
    ("day", "Останні 24 год"),
    ("boot", "Від завантаження"),
    ("custom", "Свій діапазон"),
)
PRIO_CHOICES = (7, 6, 5, 4, 3, 2)


class LogsPanel(QWidget):
    """Сторінка «Журнали». host — SSHFileManager. Хуки: on_connected / on_reconnected / on_disconnected /
    shutdown. Завантаження — ліниво, коли сторінка вперше стає видимою.

    Для тестів і офскрін-рендеру: inline=True (задачі синхронно), runner_factory(board) → Runner,
    stream_factory(board, cmd, parser) → об'єкт із start/stop/isRunning/wait і сигналом ended."""

    def __init__(self, host: LogsHost, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.inline = False
        self.runner_factory: Callable[[Board], Callable[..., tuple[int, str]]] = (
            self._ssh_runner
        )
        self.stream_factory: Callable[[Board, str, LineParser], Any] = self._ssh_stream
        self.extra_hosts: Callable[[], list[Any]] = lambda: sibling_hosts(
            self, self.host
        )
        self.state = ""
        self.filters = Filters()
        self.boards: list[Board] = []
        self._known: dict[int, Board] = {}
        self._selected: set[int] = set()  # id(host) інших плат, увімкнених у стрічку
        self._all: list[Entry] = []
        self._pending: deque[Entry] = deque(maxlen=MAX_ENTRIES)
        self._streams: list[Any] = []
        self._gen = 0
        self._loading = False
        self._dirty = True
        self._following = False
        self._paused = False
        self._was_following = False
        self._grep_client = False
        self._units_filled = False
        self._build()
        theme_changed(self)
        settings.changed.connect(self._on_settings)
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(FLUSH_MS)
        self._flush_timer.timeout.connect(self.flush_pending)
        self._boards_timer = QTimer(self)
        self._boards_timer.setInterval(BOARDS_POLL_MS)
        self._boards_timer.timeout.connect(self._poll_boards)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(450)
        self._search_timer.timeout.connect(self._apply_search)
        self._show_state("disconnected")

    # ------------------------------------------------------------ каркас
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self.empty = EmptyState(
            FIF.DOCUMENT,
            _T("Підключіться до пристрою"),
            _T(
                "Відкрийте SSH-сесію з платою, щоб переглядати системний журнал і журнал ядра."
            ),
        )
        self.loading = QWidget()
        ll = QVBoxLayout(self.loading)
        ll.addStretch(1)
        ring = IndeterminateProgressRing()
        ring.setFixedSize(40, 40)
        ll.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
        ll.addWidget(
            set_secondary(BodyLabel(_T("Визначаю джерела журналів плати…"))),
            0,
            Qt.AlignmentFlag.AlignHCenter,
        )
        ll.addStretch(1)
        self.unavailable = EmptyState(
            FIF.DOCUMENT,
            _T("Журнали недоступні"),
            _T("На платі не знайдено journalctl, logread, /var/log/messages чи dmesg."),
            _T("Перевірити знову"),
        )
        self.unavailable.action_clicked.connect(self.start)
        self.error = EmptyState(
            FIF.INFO, _T("Не вдалося прочитати журнал"), "", _T("Повторити")
        )
        self.error.action_clicked.connect(self.start)
        self.content = self._build_content()
        for w in (self.empty, self.loading, self.unavailable, self.error, self.content):
            self.stack.addWidget(w)
        self._restyle()

    def _build_content(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addLayout(self._build_filters_row())
        self.custom_row = self._build_custom_row()
        lay.addWidget(self.custom_row)
        lay.addLayout(self._build_actions_row())
        self.boards_row = self._build_boards_row()
        lay.addWidget(self.boards_row)
        self.banner = self._build_banner()
        lay.addWidget(self.banner)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setFixedHeight(3)
        lay.addWidget(self.progress)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(10)
        self.body = QStackedWidget()
        self.body.addWidget(self._build_table())
        self.no_rows = EmptyState(
            FIF.SEARCH,
            _T("Записів не знайдено"),
            _T("Спробуйте ширший часовий проміжок, інший юніт або рівень."),
            _T("Скинути фільтри"),
        )
        self.no_rows.action_clicked.connect(self.reset_filters)
        self.no_rows.setObjectName("lognorows")
        self.body.addWidget(self.no_rows)
        self.split.addWidget(self.body)
        self.details = self._build_details()
        self.split.addWidget(self.details)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.details.hide()
        lay.addWidget(self.split, 1)
        lay.addLayout(self._build_footer())
        return w

    def _build_filters_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.src_nav = SegmentedWidget()
        self.src_nav.addItem(
            "system", _T("Системний журнал"), lambda: self._set_source("system")
        )
        self.src_nav.addItem("kernel", _T("Ядро"), lambda: self._set_source("kernel"))
        self.src_nav.setCurrentItem("system")
        row.addWidget(self.src_nav)
        self.unit_combo = ComboBox()
        self.unit_combo.setFixedWidth(180)
        self.unit_combo.setMaxVisibleItems(14)
        self.unit_combo.addItem(_T("Усі юніти"), userData="")
        self.unit_combo.currentIndexChanged.connect(self._on_unit)
        row.addWidget(self.unit_combo)
        self.prio_combo = ComboBox()
        self.prio_combo.setFixedWidth(150)
        for p in PRIO_CHOICES:
            self.prio_combo.addItem(
                _T("Усі рівні") if p == 7 else _TF("{0} і вище", prio_name(p)),
                userData=p,
            )
        self.prio_combo.currentIndexChanged.connect(self._on_prio)
        row.addWidget(self.prio_combo)
        self.range_combo = ComboBox()
        self.range_combo.setFixedWidth(180)
        for key, text in RANGES:
            self.range_combo.addItem(_T(text), userData=key)
        self.range_combo.setCurrentIndex(2)
        self.range_combo.currentIndexChanged.connect(self._on_range)
        row.addWidget(self.range_combo)
        self.boot_combo = ComboBox()
        self.boot_combo.setFixedWidth(170)
        self.boot_combo.addItem(_T("Поточне"), userData="")
        self.boot_combo.currentIndexChanged.connect(self._on_boot)
        row.addWidget(self.boot_combo)
        row.addStretch(1)
        self.src_badge = StatusBadge("", "neutral", dot=False)
        row.addWidget(self.src_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _build_custom_row(self) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(set_secondary(CaptionLabel(_T("Від"))))
        self.since_edit = LineEdit()
        self.since_edit.setPlaceholderText("2026-12-24 08:00")
        self.since_edit.setFixedWidth(170)
        row.addWidget(self.since_edit)
        row.addWidget(set_secondary(CaptionLabel(_T("до"))))
        self.until_edit = LineEdit()
        self.until_edit.setPlaceholderText(_T("зараз"))
        self.until_edit.setFixedWidth(170)
        row.addWidget(self.until_edit)
        self.btn_apply_range = PushButton(_T("Застосувати"))
        self.btn_apply_range.clicked.connect(self._on_custom_apply)
        for e in (self.since_edit, self.until_edit):
            e.returnPressed.connect(self._on_custom_apply)
        row.addWidget(self.btn_apply_range)
        row.addWidget(set_secondary(CaptionLabel(_T("Формат: РРРР-ММ-ДД ГГ:ХХ"))))
        row.addStretch(1)
        w.hide()
        return w

    def _build_actions_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Пошук у повідомленнях"))
        self.search.setFixedWidth(280)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        self.search.searchSignal.connect(lambda _t: self._apply_search())
        self.search.clearSignal.connect(self._apply_search)
        row.addWidget(self.search)
        self.errors_pill = PillPushButton(FIF.FILTER, _T("Лише помилки і попередження"))
        self.errors_pill.setCheckable(True)
        self.errors_pill.toggled.connect(self._on_errors_only)
        row.addWidget(self.errors_pill)
        row.addStretch(1)
        self.follow_btn = TogglePushButton(FIF.PLAY, _T("Стежити"))
        self.follow_btn.setToolTip(_T("Показувати нові записи наживо"))
        self.follow_btn.toggled.connect(self.set_follow)
        row.addWidget(self.follow_btn)
        self.pause_btn = TransparentToggleToolButton(FIF.PAUSE)
        self.pause_btn.setToolTip(_T("Призупинити показ нових записів"))
        self.pause_btn.toggled.connect(self.set_paused)
        self.scroll_btn = TransparentToggleToolButton(FIF.DOWN)
        self.scroll_btn.setToolTip(_T("Автопрокручування до нових записів"))
        self.scroll_btn.setChecked(True)
        self.wrap_btn = TransparentToggleToolButton(FIF.ALIGNMENT)
        self.wrap_btn.setToolTip(_T("Переносити довгі рядки"))
        self.wrap_btn.toggled.connect(self.set_wrap)
        for b in (self.pause_btn, self.scroll_btn, self.wrap_btn):
            b.installEventFilter(ToolTipFilter(b))
            row.addWidget(b)
        sep = QFrame()
        sep.setObjectName("logsep")
        sep.setFixedSize(1, 22)
        self.sep = sep
        row.addWidget(sep)
        self.export_btn = DropDownPushButton(FIF.SAVE, _T("Експорт"))
        menu = RoundMenu(parent=self)
        menu.addAction(
            MenuAction(
                FIF.DOCUMENT,
                _T("Як текст (.log)"),
                triggered=lambda: self.export("log"),
            )
        )
        menu.addAction(
            MenuAction(
                FIF.CODE, _T("Як JSON (.json)"), triggered=lambda: self.export("json")
            )
        )
        self.export_btn.setMenu(menu)
        row.addWidget(self.export_btn)
        self.refresh_btn = TransparentToolButton(FIF.SYNC)
        self.refresh_btn.setToolTip(_T("Перечитати журнал"))
        self.refresh_btn.installEventFilter(ToolTipFilter(self.refresh_btn))
        self.refresh_btn.clicked.connect(self.reload)
        row.addWidget(self.refresh_btn)
        self.pause_btn.setEnabled(False)
        return row

    def _build_boards_row(self) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(set_secondary(CaptionLabel(_T("Плати у стрічці:"))))
        self.board_pills_lay = QHBoxLayout()
        self.board_pills_lay.setSpacing(6)
        row.addLayout(self.board_pills_lay)
        row.addStretch(1)
        self.skew_note = set_secondary(
            CaptionLabel(
                _T("Порядок — за годинником кожної плати; він може відрізнятися.")
            )
        )
        row.addWidget(self.skew_note)
        self.board_pills: list[PillPushButton] = []
        w.hide()
        return w

    def _build_banner(self) -> QFrame:
        box = QFrame()
        box.setObjectName("logbanner")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(12, 8, 8, 8)
        lay.setSpacing(10)
        self.banner_icon = QLabel()
        self.banner_icon.setFixedSize(18, 18)
        lay.addWidget(self.banner_icon)
        self.banner_text = BodyLabel(
            _T(
                "Ви бачите лише частину журналу: читати всі записи може root або група "
                "adm / systemd-journal."
            )
        )
        self.banner_text.setWordWrap(True)
        lay.addWidget(self.banner_text, 1)
        self.banner_btn = PushButton(_T("Показати всі журнали (sudo)"))
        self.banner_btn.clicked.connect(self.enable_sudo)
        lay.addWidget(self.banner_btn)
        box.hide()
        return box

    def _build_table(self) -> QTableView:
        self.model = LogModel(self)
        view = QTableView()
        self.view = view
        view.setModel(self.model)
        self.delegate = LogDelegate(self.model, view)
        view.setItemDelegate(self.delegate)
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        view.setShowGrid(False)
        view.setWordWrap(False)
        view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        vh = view.verticalHeader()
        assert vh is not None
        vh.hide()
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setDefaultSectionSize(ROW_H)
        hh = view.horizontalHeader()
        assert hh is not None
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        hh.setStretchLastSection(True)
        hh.setMinimumSectionSize(48)
        for col, wd in (
            (COL_BOARD, 130),
            (COL_TIME, 150),
            (COL_UNIT, 150),
            (COL_PRIO, 82),
        ):
            view.setColumnWidth(col, wd)
        hh.sectionResized.connect(lambda *_: self._wrap_visible())
        view.setColumnHidden(COL_BOARD, True)
        sel = view.selectionModel()
        assert sel is not None
        sel.currentRowChanged.connect(self._on_current)
        view.doubleClicked.connect(lambda _i: self.details.show())
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._context_menu)
        QShortcut(
            QKeySequence.StandardKey.Copy,
            view,
            activated=self.copy_selection,
            context=Qt.ShortcutContext.WidgetShortcut,
        )
        sb = view.verticalScrollBar()
        assert sb is not None
        sb.valueChanged.connect(lambda _v: self._wrap_visible())
        return view

    def _build_details(self) -> QFrame:
        """Панель подробиць: бейджі й дії вгорі, коротка довідка, повідомлення / усі поля (перемикач)."""
        box = QFrame()
        box.setObjectName("logdetails")
        box.setMinimumWidth(300)
        box.setMaximumWidth(460)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(14, 10, 8, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.d_prio = StatusBadge("", "neutral")
        self.d_board = StatusBadge("", "neutral", dot=False)
        head.addWidget(self.d_prio)
        head.addWidget(self.d_board)
        head.addStretch(1)
        for icon, tip, slot in (
            (FIF.COPY, _T("Копіювати запис"), self.copy_current),
            (FIF.FILTER, _T("Лише цей юніт"), self.filter_current_unit),
            (FIF.CLOSE, _T("Закрити"), box.hide),
        ):
            btn = TransparentToolButton(icon)
            btn.setFixedSize(30, 30)
            btn.setIconSize(QSize(14, 14) if icon is not FIF.CLOSE else QSize(11, 11))
            btn.setToolTip(tip)
            btn.installEventFilter(ToolTipFilter(btn))
            btn.clicked.connect(slot)
            head.addWidget(btn)
            if icon is FIF.FILTER:
                self.d_only_unit = btn
        lay.addLayout(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(3)
        self.d_vals: dict[str, QLabel] = {}
        for i, (key, title) in enumerate(
            (("time", "Час"), ("unit", "Юніт"), ("proc", "Процес"))
        ):
            grid.addWidget(
                set_secondary(CaptionLabel(_T(title))), i, 0, Qt.AlignmentFlag.AlignTop
            )
            val = BodyLabel("")
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            val.setWordWrap(True)
            if key == "time":
                val.setFont(mono_font(9.5))
            grid.addWidget(val, i, 1)
            self.d_vals[key] = val
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.d_tabs = SegmentedWidget()
        self.d_tabs.addItem(
            "msg", _T("Повідомлення"), lambda: self.d_stack.setCurrentIndex(0)
        )
        self.d_tabs.addItem(
            "fields", _T("Усі поля"), lambda: self.d_stack.setCurrentIndex(1)
        )
        self.d_tabs.setCurrentItem("msg")
        lay.addWidget(self.d_tabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.d_stack = QStackedWidget()
        self.d_msg = QPlainTextEdit()
        self.d_fields = QPlainTextEdit()
        self.d_fields.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        for te in (self.d_msg, self.d_fields):
            te.setObjectName("logdetailtext")
            te.setReadOnly(True)
            te.setFont(mono_font(9.5))
            te.setMinimumHeight(60)
            self.d_stack.addWidget(te)
        lay.addWidget(self.d_stack, 1)
        return box

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(8)
        self.live_badge = StatusBadge(_T("Наживо"), "success")
        self.live_badge.hide()
        row.addWidget(self.live_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status = set_secondary(CaptionLabel(""))
        row.addWidget(self.status, 1)
        self.more_btn = TransparentPushButton(FIF.HISTORY, _T("Завантажити ще"))
        self.more_btn.setToolTip(_TF("Попередні {0} записів", INITIAL_LINES))
        self.more_btn.clicked.connect(self.load_more)
        row.addWidget(self.more_btn)
        return row

    def _restyle(self) -> None:
        t = theme.tok()
        self.delegate.refresh()
        self.content.setStyleSheet(
            f"QFrame#logbanner {{ background: {t['warning_soft']}; border: 1px solid {t['warning_border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QFrame#logdetails {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QPlainTextEdit#logdetailtext {{ background: {t['surface_alt']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; border-radius: {RADIUS['md']}px; padding: 4px; }}"
            f"QFrame#logsep {{ background: {t['border']}; border: none; }}"
            f"QWidget#lognorows {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        self.no_rows.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.banner_icon.setPixmap(
            FIF.INFO.icon(color=QColor(t["warning"])).pixmap(18, 18)
        )
        for i in range(self.prio_combo.count()):
            p = self.prio_combo.itemData(i)
            self.prio_combo.setItemIcon(
                i, dot_icon(prio_colors(p, t)[0] if p < 6 else t["text_secondary"])
            )
        self._style_board_pills()
        self.view.viewport().update()  # type: ignore[union-attr]

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._restyle()
            if self.details.isVisible():
                self._show_details(self._current_entry())

    # ------------------------------------------------------------ стани
    def _show_state(self, state: str) -> None:
        """disconnected | loading | unavailable | error | content."""
        self.state = state
        self.stack.setCurrentWidget(
            {
                "disconnected": self.empty,
                "loading": self.loading,
                "unavailable": self.unavailable,
                "error": self.error,
            }.get(state, self.content)
        )

    def _set_loading(self, on: bool) -> None:
        self._loading = on
        if on:
            self.progress.start()
        else:
            self.progress.stop()
        self.refresh_btn.setEnabled(not on)
        self._update_status()

    # ------------------------------------------------------------ підключення / хуки
    def _connected(self) -> bool:
        return host_alive(self.host) or (
            bool(getattr(self.host, "ssh_client", None)) and self.inline
        )

    def on_connected(self) -> None:
        self._dirty = True
        self._known.clear()
        if self.isVisible():
            self.start()

    def on_reconnected(self) -> None:
        self._was_following = self._following or self._was_following
        self.on_connected()

    def on_disconnected(self) -> None:
        self._was_following = self._following
        self._stop_streams()
        self._gen += 1
        self._set_loading(False)
        self._dirty = True
        self._known.clear()
        self.boards = []
        self._all = []
        self.model.set_rows([])
        self.details.hide()
        self._show_state("disconnected")

    def shutdown(self) -> None:
        """Закриття вкладки: зупинити стеження й таймери; дочекатися потоків у межах спільного бюджету."""
        self._gen += 1
        for t in (self._flush_timer, self._boards_timer, self._search_timer):
            t.stop()
        deadline = time.monotonic() + SHUTDOWN_BUDGET_MS / 1000
        streams = self._stop_streams()
        for s in streams:
            left = int((deadline - time.monotonic()) * 1000)
            if left > 0 and hasattr(s, "wait"):
                s.wait(left)
        wait_tasks(self, max(0, int((deadline - time.monotonic()) * 1000)))
        for s in streams:
            if isinstance(s, QThread):
                _keep_until_finished(s)
        for t in list(self.__dict__.get("_tasks", ())):
            _keep_until_finished(t)

    def showEvent(self, e: Any) -> None:
        super().showEvent(e)
        if self._connected():
            self._boards_timer.start()
            if self._dirty:
                self.start()

    def hideEvent(self, e: Any) -> None:
        super().hideEvent(e)
        self._boards_timer.stop()

    # ------------------------------------------------------------ виконавці
    def _ssh_runner(self, board: Board) -> Callable[..., tuple[int, str]]:
        caps = board.caps
        return SshRunner(
            board.host.ssh_client,
            board.pw,
            bool(caps and caps.is_root),
            timeout=LOAD_TIMEOUT_S,
        )

    def _ssh_stream(self, board: Board, cmd: str, parser: LineParser) -> LogStream:
        caps = board.caps
        use_sudo = board.sudo and not (caps and caps.is_root)
        return LogStream(
            board.host.ssh_client,
            cmd,
            use_sudo,
            board.pw,
            parser,
            self._pending,
            board.label,
            board.idx,
        )

    def _log(self, text: str) -> None:
        log = getattr(self.host, "log", None)
        if callable(log):
            log(text)

    def _toast(self, ok: bool, title: str, text: str) -> None:
        (InfoBar.success if ok else InfoBar.error)(
            title,
            text,
            duration=4000 if ok else 7000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self,
        )

    # ------------------------------------------------------------ плати
    def _board_for(self, host: Any, idx: int) -> Board:
        b = self._known.get(id(host))
        if b is None:
            b = Board(host=host, label=host_label(host), idx=idx)
            self._known[id(host)] = b
        b.idx, b.label = idx, host_label(host)
        return b

    def _discover(self) -> list[Any]:
        try:
            return [h for h in self.extra_hosts() if h is not self.host]
        except Exception:  # noqa: BLE001
            return []

    def _poll_boards(self) -> None:
        others = self._discover()
        ids = [id(h) for h in others]
        self._prune_known(set(ids))
        if ids != getattr(self, "_others_ids", None):
            self._render_board_pills(others)
            gone = self._selected - set(ids)
            if gone:
                self._selected -= gone
                self.reload()

    def _prune_known(self, alive_ids: set[int]) -> None:
        """Забути плати закритих / від'єднаних вкладок: не тримати посилання на host і запам'ятований пароль sudo."""
        for key in [
            k for k in self._known if k != id(self.host) and k not in alive_ids
        ]:
            board = self._known.pop(key)
            board.pw = None
            board.sudo = False

    def _render_board_pills(self, others: list[Any]) -> None:
        self._others_ids = [id(h) for h in others]
        self._others = others
        for p in self.board_pills:
            p.hide()
            p.deleteLater()
        self.board_pills = []
        self.boards_row.setVisible(bool(others) and self.state == "content")
        if not others:
            return
        hosts = [self.host, *others]
        for i, h in enumerate(hosts):
            pill = PillPushButton(host_label(h))
            pill.setCheckable(True)
            pill.setChecked(i == 0 or id(h) in self._selected)
            pill.setProperty("board_idx", i)
            if i == 0:
                # поточна сесія завжди у стрічці: кнопка лишається «увімкненою» (вимкнена виглядала б невибраною)
                pill.setToolTip(_T("Поточна сесія — завжди у стрічці"))
                pill.toggled.connect(lambda _on, p=pill: p.setChecked(True))
            else:
                pill.toggled.connect(lambda on, host=h: self._toggle_board(host, on))
            self.board_pills_lay.addWidget(pill)
            self.board_pills.append(pill)
        self._style_board_pills()

    def _style_board_pills(self) -> None:
        for pill in getattr(self, "board_pills", []):
            pill.setIcon(
                dot_icon(board_color(int(pill.property("board_idx") or 0)), 14)
            )

    def _toggle_board(self, host: Any, on: bool) -> None:
        if on:
            self._selected.add(id(host))
        else:
            self._selected.discard(id(host))
        self.reload()

    def _active_boards(self) -> list[Board]:
        hosts = [self.host] + [
            h
            for h in getattr(self, "_others", [])
            if id(h) in self._selected and (self.inline or host_alive(h))
        ]
        multi = len(hosts) > 1
        boards = []
        for i, h in enumerate([self.host, *getattr(self, "_others", [])]):
            if h in hosts:
                b = self._board_for(h, i)
                if not multi:
                    b.label = ""
                boards.append(b)
        return boards

    # ------------------------------------------------------------ запуск / завантаження
    def start(self) -> None:
        """Перше завантаження після підключення: можливості плати (+ юніти й завантаження) → журнал."""
        if not self._connected():
            self._show_state("disconnected")
            return
        self._dirty = False
        self._render_board_pills(self._discover())
        self.boards = self._active_boards()
        need = [b for b in self.boards if b.caps is None]
        if not need:
            self.reload()
            return
        self._gen += 1
        gen = self._gen
        if not self._all:
            self._show_state("loading")
        self._set_loading(True)
        runners = [(b, self.runner_factory(b)) for b in need]

        def job() -> object:
            return _parallel([lambda b=b, r=r: _probe_board(b, r) for b, r in runners])

        start_task(
            self,
            job,
            lambda res: self._on_probed(gen, res),
            lambda m: self._on_failed(gen, m),
            self.inline,
        )

    def _on_probed(self, gen: int, res: object) -> None:
        if gen != self._gen:
            return
        self._set_loading(False)
        for item in res if isinstance(res, list) else []:
            if isinstance(item, Exception):
                continue
            b, caps, units, boots = item
            b.caps, b.units, b.boots = caps, units, boots
        own = self.boards[0] if self.boards else None
        if own is None or own.caps is None:
            self._on_failed(gen, _T("Не вдалося визначити можливості плати"))
            return
        if not own.caps.source("system") and not own.caps.source("kernel"):
            self._show_state("unavailable")
            return
        self._fill_units(own)
        self._fill_boots(own)
        self.reload()

    def _fill_units(self, own: Board) -> None:
        cur = self.unit_combo.currentData() or ""
        units = list(own.units)
        if own.caps and not own.caps.journal_ok:
            units = sorted(
                {e.ident for e in self._all if e.ident and e.board_idx == 0},
                key=str.lower,
            )
        self.unit_combo.blockSignals(True)
        self.unit_combo.clear()
        self.unit_combo.addItem(_T("Усі юніти"), userData="")
        for u in units:
            self.unit_combo.addItem(unit_label(u), userData=u)
        if cur and cur not in units:
            self.unit_combo.addItem(unit_label(cur), userData=cur)
        idx = max(0, self.unit_combo.findData(cur))
        self.unit_combo.setCurrentIndex(idx)
        self.unit_combo.blockSignals(False)
        self._units_filled = bool(units)

    def _fill_boots(self, own: Board) -> None:
        self.boot_combo.blockSignals(True)
        self.boot_combo.clear()
        self.boot_combo.addItem(_T("Поточне"), userData="")
        for rel, _bid, span in own.boots:
            if rel == "0":
                continue
            self.boot_combo.addItem(f"{rel} · {_short_span(span)}", userData=rel)
        idx = max(0, self.boot_combo.findData(self.filters.boot))
        self.boot_combo.setCurrentIndex(idx)
        self.boot_combo.blockSignals(False)
        self._sync_filter_widgets()

    def current_filters(self) -> Filters:
        return replace(self.filters, text=self.search.text().strip())

    def reload(self) -> None:
        """Перечитати журнал з усіх плат стрічки за поточними фільтрами (стеження перезапускається)."""
        if not self._connected():
            return
        try:
            f = validate(self.current_filters())
        except ValueError as e:
            self._toast(False, _T("Фільтр"), str(e))
            return
        self.filters = f
        follow = self._following or self._was_following
        self._was_following = False
        self._stop_streams()
        self.boards = self._active_boards()
        if any(b.caps is None for b in self.boards):
            self.start()
            return
        self._gen += 1
        gen = self._gen
        self._set_loading(True)
        self._pending.clear()
        jobs = []
        for b in self.boards:
            b.cursor, b.last_mono, b.skip, b.error = "", -1.0, 0, ""
            b.kind = b.caps.source(f.source) if b.caps else ""
            jobs.append(self._load_job(b, f))

        def job() -> object:
            return _parallel(jobs)

        start_task(
            self,
            job,
            lambda res: self._on_loaded(gen, res, follow),
            lambda m: self._on_failed(gen, m),
            self.inline,
        )

    def _load_job(
        self, b: Board, f: Filters, older: bool = False
    ) -> Callable[[], object]:
        caps = b.caps or Caps()
        run = self.runner_factory(b)
        kind = b.kind
        use_sudo = b.sudo
        if not kind:
            return lambda: (b, [], [], 0, "")
        if kind == "journal":
            cmd = journal_cmd(
                f, caps, before_ts=b.oldest_ts if older and b.oldest_ts else None
            )
        else:
            cmd = fallback_cmd(kind, skip=b.skip if older else 0)

        def load() -> object:
            code, out = run(cmd, use_sudo)
            if code == -1:
                raise ConnectionError(
                    out.strip().splitlines()[-1] if out.strip() else _T("Помилка SSH")
                )
            entries, notes = parse_output(kind, out, caps)
            return b, entries, notes, code, cmd

        return load

    def _on_loaded(self, gen: int, res: object, follow: bool) -> None:
        if gen != self._gen:
            return
        self._set_loading(False)
        f = self.filters
        lists: list[list[Entry]] = []
        retry = False
        errors = []
        for item in res if isinstance(res, list) else []:
            if isinstance(item, Exception):
                errors.append(
                    _TF("Помилка: {0}", type(item).__name__)
                    if not str(item)
                    else str(item)
                )
                continue
            b, entries, notes, code, _cmd = item
            if (
                f.text
                and b.kind == "journal"
                and b.caps
                and b.caps.grep_ok
                and grep_unsupported(notes)
            ):
                b.caps.grep_broken = True
                retry = True
            b.restricted = restricted(notes) and not b.sudo
            if b.kind == "dmesg" and entries and entries[-1].mono is not None:
                b.last_mono = max(e.mono or 0.0 for e in entries)
            self._tag(b, entries)
            b.cursor = next((e.cursor for e in reversed(entries) if e.cursor), "")
            b.oldest_ts = entries[0].ts if entries else 0.0
            b.skip = len(entries)
            if not entries and code not in (0, 1) and notes and not b.restricted:
                b.error = notes[-1]
            lists.append(self._client_filter(b, entries))
        if retry:
            self.reload()
            return
        if errors and not lists:
            self._on_failed(gen, errors[0])
            return
        self._all = merge_sorted(lists)[-MAX_ENTRIES:]
        self.model.set_rows(list(self._all))
        self.view.setColumnHidden(COL_BOARD, len(self.boards) < 2)
        own = self.boards[0] if self.boards else None
        if own and own.caps and not own.caps.journal_ok and not self._units_filled:
            self._fill_units(own)
        self._show_state("content")
        self.boards_row.setVisible(bool(getattr(self, "_others", [])))
        self._update_source_badge()
        self._update_banner()
        self.body.setCurrentIndex(0 if self.model.rows else 1)
        self._update_no_rows()
        self.view.scrollToBottom()
        QTimer.singleShot(
            0, self._scroll_end
        )  # після того, як розкладка (рядок плат, банер) встановить висоту
        self._wrap_visible()
        self._update_status()
        bad = [b for b in self.boards if b.error]
        if bad:
            self._toast(
                False,
                _T("Журнал"),
                f"{bad[0].label or host_label(bad[0].host)}: {bad[0].error}",
            )
        if follow:
            self.follow_btn.blockSignals(True)
            self.follow_btn.setChecked(True)
            self.follow_btn.blockSignals(False)
            self._start_streams()

    def _on_failed(self, gen: int, message: str) -> None:
        if gen != self._gen:
            return
        self._set_loading(False)
        if self._all:
            self._toast(False, _T("Не вдалося прочитати журнал"), message)
            return
        self.error.hint_label.setText(message)
        self.error.hint_label.show()
        self._show_state("error")

    def _tag(self, b: Board, entries: list[Entry]) -> None:
        for e in entries:
            e.board, e.board_idx = b.label, b.idx

    def _client_filter(self, b: Board, entries: list[Entry]) -> list[Entry]:
        f = self.filters
        server_grep = b.kind == "journal" and bool(b.caps and b.caps.grep_ok)
        client_rest = b.kind != "journal"
        if not (f.text and not server_grep) and not client_rest:
            return entries
        now = time.time()
        return [
            e
            for e in entries
            if matches(
                e, f, client_text=not server_grep, client_rest=client_rest, now=now
            )
        ]

    def load_more(self) -> None:
        """Старіші записи (ще INITIAL_LINES з кожної плати) — додаються зверху, позиція перегляду зберігається."""
        if self._loading or not self.boards or len(self._all) >= MAX_ENTRIES:
            return
        f = self.filters
        self._gen += 1
        gen = self._gen
        self._set_loading(True)
        jobs = [self._load_job(b, f, older=True) for b in self.boards if b.kind]
        start_task(
            self,
            lambda: _parallel(jobs),
            lambda res: self._on_more(gen, res),
            lambda m: self._on_failed(gen, m),
            self.inline,
        )

    def _on_more(self, gen: int, res: object) -> None:
        if gen != self._gen:
            return
        self._set_loading(False)
        lists = []
        for item in res if isinstance(res, list) else []:
            if isinstance(item, Exception):
                continue
            b, entries, _notes, _code, _cmd = item
            known = {(e.ts, e.message) for e in self._all[:500] if e.board_idx == b.idx}
            known_cur = {e.cursor for e in self._all[:500] if e.cursor}
            fresh = [
                e
                for e in entries
                if (e.cursor and e.cursor not in known_cur)
                or (not e.cursor and (e.ts, e.message) not in known)
            ]
            fresh = [
                e
                for e in fresh
                if not self._all or e.ts <= self._all[0].ts or b.kind != "journal"
            ]
            self._tag(b, fresh)
            if fresh:
                b.oldest_ts = fresh[0].ts
            b.skip += len(entries)
            lists.append(self._client_filter(b, fresh))
        older = merge_sorted(lists)[: max(0, MAX_ENTRIES - len(self._all))]
        if not older:
            self.more_btn.setEnabled(False)
            self._update_status(_T("Старіших записів немає"))
            return
        self._all[0:0] = older
        top = self.view.rowAt(0)
        self.model.prepend(older)
        self.view.scrollTo(
            self.model.index(max(0, top) + len(older), 0),
            QAbstractItemView.ScrollHint.PositionAtTop,
        )
        self.body.setCurrentIndex(0)
        self._update_status()

    # ------------------------------------------------------------ стеження
    def set_follow(self, on: bool) -> None:
        self._following = on
        self.pause_btn.setEnabled(on)
        self.follow_btn.setText(_T("Стежу") if on else _T("Стежити"))
        if on:
            self._start_streams()
        else:
            self._stop_streams()
            self.pause_btn.setChecked(False)
            self.flush_pending()
        self._update_status()

    def set_paused(self, on: bool) -> None:
        self._paused = on
        if not on:
            self.flush_pending()
        self._update_status()

    def _start_streams(self) -> None:
        self._stop_streams()
        self._following = True
        f = self.filters
        for b in self.boards:
            if not b.kind:
                continue
            if b.kind == "journal":
                cmd = journal_cmd(
                    f, b.caps or Caps(), follow=True, after_cursor=b.cursor
                )
            else:
                cmd = fallback_cmd(b.kind, follow=True)
            parser = LineParser(b.kind, b.caps)
            s = self.stream_factory(b, cmd, parser)
            s.on_entry = self._stream_filter(b)
            ended = getattr(s, "ended", None)
            if ended is not None:
                ended.connect(
                    lambda reason, s=s, b=b: self._on_stream_ended(s, b, reason)
                )
            self._streams.append(s)
            s.start()
        self._flush_timer.start()

    def _stream_filter(self, b: Board) -> Callable[[Entry], bool]:
        """Фільтр у потоці стеження (працює НЕ в GUI-потоці — лише чисті перевірки)."""
        f = self.filters
        server_grep = b.kind == "journal" and bool(b.caps and b.caps.grep_ok)
        client_rest = b.kind != "journal"
        last_mono = b.last_mono

        def keep(e: Entry) -> bool:
            if b.kind == "dmesg" and e.mono is not None and e.mono <= last_mono:
                return False  # dmesg -w спершу повторює весь буфер
            return matches(
                e,
                f,
                client_text=bool(f.text) and not server_grep,
                client_rest=client_rest,
            )

        return keep

    def _stop_streams(self) -> list[Any]:
        streams, self._streams = self._streams, []
        for s in streams:
            ended = getattr(s, "ended", None)
            if ended is not None:
                try:
                    ended.disconnect()
                except TypeError:
                    pass
            s.stop()
            if isinstance(s, QThread):
                _keep_until_finished(s)
        if not streams:
            self._flush_timer.stop()
        return streams

    def _on_stream_ended(self, s: Any, b: Board, reason: str) -> None:
        if s not in self._streams:
            return
        self._streams.remove(s)
        who = b.label or host_label(b.host)
        self._log(_TF("[ЖУРНАЛ] {0}: {1}", who, reason))
        if restricted([reason]) and not b.sudo:
            b.restricted = True
            self._update_banner()
        if not self._streams:
            self.follow_btn.blockSignals(True)
            self.follow_btn.setChecked(False)
            self.follow_btn.blockSignals(False)
            self._following = False
            self.pause_btn.setEnabled(False)
            self.flush_pending()
            self._flush_timer.stop()
            self.follow_btn.setText(_T("Стежити"))
        self._update_status(_TF("Стеження зупинено: {0}", reason))

    def flush_pending(self) -> None:
        """Забрати нові записи зі стеження (GUI-потік, раз на FLUSH_MS; не більше FLUSH_MAX за раз)."""
        if self._paused or not self._pending:
            if self._paused:
                self._update_status()
            return
        batch: list[Entry] = []
        while self._pending and len(batch) < FLUSH_MAX:
            batch.append(self._pending.popleft())
        multi = len({e.board_idx for e in batch}) > 1 or len(self.boards) > 1
        if multi:
            batch.sort(key=lambda e: e.ts)
        sb = self.view.verticalScrollBar()
        at_bottom = sb is None or sb.value() >= sb.maximum() - 4
        self._all.extend(batch)
        self.model.append(batch)
        over = len(self._all) - MAX_ENTRIES
        if over > 0:
            drop = over + min(1000, MAX_ENTRIES // 10)
            del self._all[:drop]
            self.model.drop_head(drop)
        if self.model.rows:
            self.body.setCurrentIndex(0)
        if self.scroll_btn.isChecked() and at_bottom:
            self.view.scrollToBottom()
        self._wrap_visible()
        self._update_status()

    # ------------------------------------------------------------ sudo
    def enable_sudo(self) -> None:
        """Повторити завантаження з sudo для плат з обмеженим доступом. Пароль — лише у stdin."""
        targets = [b for b in self.boards if b.restricted and not b.sudo]
        if not targets:
            return
        for b in targets:
            pw = b.host._get_sudo_password()
            if pw is None:
                return
            b.pw = pw
        gen = self._gen = self._gen + 1
        self._set_loading(True)
        checks = [(b, self.runner_factory(b)) for b in targets]

        def job() -> object:
            out = []
            for b, run in checks:
                v = getattr(run, "validate_sudo", None)
                out.append((b, bool(v()) if callable(v) else True))
            return out

        start_task(
            self,
            job,
            lambda res: self._on_sudo_checked(gen, res),
            lambda m: self._on_failed(gen, m),
            self.inline,
        )

    def _on_sudo_checked(self, gen: int, res: object) -> None:
        if gen != self._gen:
            return
        self._set_loading(False)
        denied = []
        for b, ok in res if isinstance(res, list) else []:
            if ok:
                b.sudo, b.restricted = True, False
            else:
                b.pw = None
                denied.append(b)
                cache_owner = b.host
                if hasattr(cache_owner, "_sudo_pw_cache"):
                    cache_owner._sudo_pw_cache = None
        if denied:
            self._toast(False, _T("sudo"), _T("Пароль sudo не прийнято"))
        self._log(_T("[ЖУРНАЛ] Перечитую журнал із sudo"))
        self.reload()

    def _update_banner(self) -> None:
        self.banner.setVisible(any(b.restricted and not b.sudo for b in self.boards))

    # ------------------------------------------------------------ фільтри (UI)
    def _sync_filter_widgets(self) -> None:
        f = self.filters
        own = self.boards[0] if self.boards else None
        journal = bool(own and own.caps and own.caps.journal_ok)
        self.unit_combo.setEnabled(f.source == "system")
        self.boot_combo.setVisible(
            f.range == "boot" and journal and self.boot_combo.count() > 1
        )
        self.custom_row.setVisible(f.range == "custom")

    def _set_source(self, src: str) -> None:
        if src != self.filters.source:
            self.filters = replace(self.filters, source=src)
            self._sync_filter_widgets()
            self.reload()

    def _on_unit(self, _i: int) -> None:
        self.filters = replace(
            self.filters, unit=str(self.unit_combo.currentData() or "")
        )
        self.reload()

    def _on_prio(self, _i: int) -> None:
        self.filters = replace(
            self.filters, max_prio=int(self.prio_combo.currentData() or 7)
        )
        self.reload()

    def _on_range(self, _i: int) -> None:
        rng = str(self.range_combo.currentData() or "boot")
        self.filters = replace(self.filters, range=rng)
        self._sync_filter_widgets()
        if rng != "custom":
            self.reload()
        else:
            self.since_edit.setFocus()

    def _on_boot(self, _i: int) -> None:
        self.filters = replace(
            self.filters, boot=str(self.boot_combo.currentData() or "")
        )
        self.reload()

    def _on_custom_apply(self) -> None:
        try:
            since, until = (
                check_date(self.since_edit.text()),
                check_date(self.until_edit.text()),
            )
        except ValueError as e:
            self._toast(False, _T("Фільтр"), str(e))
            return
        self.filters = replace(self.filters, since=since, until=until)
        self.reload()

    def _on_errors_only(self, on: bool) -> None:
        self.filters = replace(self.filters, errors_only=on)
        self.reload()

    def _apply_search(self) -> None:
        self._search_timer.stop()
        text = self.search.text().strip()
        if text == self.filters.text:
            return
        self.delegate.needle = text
        server = any(
            b.kind == "journal" and b.caps and b.caps.grep_ok for b in self.boards
        )
        if server or (self.filters.text and not text) or self._following:
            self.reload()
            return
        try:
            self.filters = validate(replace(self.filters, text=text))
        except ValueError as e:
            self._toast(False, _T("Фільтр"), str(e))
            return
        f = self.filters
        rows = [
            e for e in self._all if matches(e, f, client_text=True, client_rest=False)
        ]
        self.model.set_rows(rows)
        self.body.setCurrentIndex(0 if rows else 1)
        self._update_no_rows()
        self._wrap_visible()
        self._update_status()

    def reset_filters(self) -> None:
        for w in (self.unit_combo, self.prio_combo, self.boot_combo):
            w.blockSignals(True)
            w.setCurrentIndex(0)
            w.blockSignals(False)
        self.range_combo.blockSignals(True)
        self.range_combo.setCurrentIndex(2)
        self.range_combo.blockSignals(False)
        self.errors_pill.blockSignals(True)
        self.errors_pill.setChecked(False)
        self.errors_pill.blockSignals(False)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.delegate.needle = ""
        self.filters = Filters(source=self.filters.source)
        self._sync_filter_widgets()
        self.reload()

    def _update_no_rows(self) -> None:
        own = self.boards[0] if self.boards else None
        if own and not own.kind:
            self.no_rows.title_label.setText(_T("Джерело недоступне"))
            self.no_rows.hint_label.setText(
                _T("На цій платі немає журналу ядра (dmesg) чи системного журналу.")
            )
        else:
            self.no_rows.title_label.setText(_T("Записів не знайдено"))
            self.no_rows.hint_label.setText(
                _T("Спробуйте ширший часовий проміжок, інший юніт або рівень.")
            )

    # ------------------------------------------------------------ відображення
    def set_wrap(self, on: bool) -> None:
        self.model.wrap = on
        vh = self.view.verticalHeader()
        assert vh is not None
        if not on:
            vh.setDefaultSectionSize(ROW_H)
            for r in range(self.model.rowCount()):
                if self.view.rowHeight(r) != ROW_H:
                    self.view.setRowHeight(r, ROW_H)
        self.model.layoutChanged.emit()
        self._wrap_visible()

    def _wrap_visible(self) -> None:
        """У режимі переносу висоту рядків рахуємо лише для видимих (20k рядків разом — надто дорого)."""
        if not self.model.wrap or not self.model.rows:
            return
        vp = self.view.viewport()
        assert vp is not None
        first = max(0, self.view.rowAt(0))
        last = self.view.rowAt(vp.height())
        last = (
            self.model.rowCount() - 1
            if last < 0
            else min(self.model.rowCount() - 1, last + 3)
        )
        for r in range(first, last + 1):
            self.view.resizeRowToContents(r)

    def _update_source_badge(self) -> None:
        own = self.boards[0] if self.boards else None
        if not own or not own.caps:
            self.src_badge.hide()
            return
        names = {
            "journal": "journald",
            "logread": "logread",
            "messages": "/var/log/messages",
            "dmesg": "dmesg",
        }
        text = names.get(own.kind, _T("немає джерела"))
        if own.kind == "journal" and own.caps.journal_ver > 1:
            text += f" {own.caps.journal_ver}"
        if own.sudo:
            text += " · sudo"
        self.src_badge.set(text, "neutral" if own.kind else "warning")
        tips = [_T("Джерело журналу")]
        tips += [
            f"{b.label or host_label(b.host)}: {names.get(b.kind, '—')}"
            for b in self.boards
        ]
        self.src_badge.setToolTip("\n".join(tips))
        self.src_badge.show()
        self.more_btn.setEnabled(bool(own.kind) and 0 < len(self._all) < MAX_ENTRIES)

    def _update_status(self, extra: str = "") -> None:
        n, total = len(self.model.rows), len(self._all)
        parts = [_TF("Записів: {0}", f"{n:,}".replace(",", " "))]
        if total != n:
            parts[0] += " " + _TF("з {0}", f"{total:,}".replace(",", " "))
        if self.model.rows and self.model.rows[0].ts:
            parts.append(_TF("від {0}", fmt_time(self.model.rows[0].ts)))
        self.live_badge.setVisible(self._following)
        if self._following:
            self.live_badge.set(
                _TF("Призупинено · нових: {0}", len(self._pending))
                if self._paused
                else _T("Наживо"),
                "warning" if self._paused else "success",
            )
        if self._loading:
            parts.append(_T("завантаження…"))
        if extra:
            parts.append(extra)
        self.status.setText(" · ".join(parts))

    # ------------------------------------------------------------ подробиці / копіювання / експорт
    def _scroll_end(self) -> None:
        if not sip.isdeleted(self) and (
            not self._following or self.scroll_btn.isChecked()
        ):
            self.view.scrollToBottom()

    def _current_entry(self) -> Entry | None:
        idx = self.view.currentIndex()
        e = idx.data(Qt.ItemDataRole.UserRole) if idx.isValid() else None
        return e if isinstance(e, Entry) else None

    def _on_current(self, cur: QModelIndex, _prev: QModelIndex) -> None:
        e = cur.data(Qt.ItemDataRole.UserRole) if cur.isValid() else None
        if isinstance(e, Entry):
            self._show_details(e)
            self.details.show()

    def _show_details(self, e: Entry | None) -> None:
        if e is None:
            return
        kinds = {
            0: "danger",
            1: "danger",
            2: "danger",
            3: "danger",
            4: "warning",
            5: "info",
        }
        self.d_prio.set(
            f"{PRIORITIES[e.prio][1]} · {prio_name(e.prio)}",
            kinds.get(e.prio, "neutral"),
        )
        self.d_board.setVisible(bool(e.board))
        if e.board:
            self.d_board.set(e.board, "neutral")
        proc = (
            (e.ident or "—")
            + (f"[{e.pid}]" if e.pid else "")
            + (f" @ {e.host}" if e.host else "")
        )
        vals = {"time": fmt_iso(e.ts) or "—", "unit": e.unit or "—", "proc": proc}
        for k, v in vals.items():
            self.d_vals[k].setText(v)
        self.d_msg.setPlainText(e.message)
        extra = sorted((k, v) for k, v in e.fields.items() if not k.startswith("__"))
        self.d_fields.setPlainText("\n".join(f"{k}={v}" for k, v in extra))
        if not extra:
            self.d_tabs.setCurrentItem("msg")
            self.d_stack.setCurrentIndex(0)
        self.d_tabs.setVisible(bool(extra))
        self.d_only_unit.setEnabled(
            bool(e.unit) and e.unit != "kernel" and self.filters.source == "system"
        )

    def _selected_entries(self) -> list[Entry]:
        sel = self.view.selectionModel()
        rows = sorted({i.row() for i in sel.selectedRows()}) if sel is not None else []
        return [self.model.rows[r] for r in rows if r < len(self.model.rows)]

    def copy_selection(self) -> None:
        entries = self._selected_entries()
        if entries:
            QApplication.clipboard().setText("\n".join(format_line(e) for e in entries))  # type: ignore[union-attr]

    def copy_current(self) -> None:
        e = self._current_entry()
        if e is not None:
            QApplication.clipboard().setText(format_line(e))  # type: ignore[union-attr]

    def filter_current_unit(self) -> None:
        e = self._current_entry()
        if e is None or not e.unit or e.unit == "kernel":
            return
        idx = self.unit_combo.findData(e.unit)
        if idx < 0:
            self.unit_combo.addItem(unit_label(e.unit), userData=e.unit)
            idx = self.unit_combo.count() - 1
        self.unit_combo.setCurrentIndex(idx)

    def _context_menu(self, pos: Any) -> None:
        if not self.view.indexAt(pos).isValid():
            return
        menu = RoundMenu(parent=self)
        menu.addAction(
            MenuAction(FIF.COPY, _T("Копіювати рядки"), triggered=self.copy_selection)
        )
        menu.addAction(
            MenuAction(
                FIF.DOCUMENT, _T("Копіювати повідомлення"), triggered=self._copy_message
            )
        )
        menu.addSeparator()
        menu.addAction(
            MenuAction(
                FIF.FILTER, _T("Лише цей юніт"), triggered=self.filter_current_unit
            )
        )
        menu.addAction(
            MenuAction(FIF.INFO, _T("Подробиці"), triggered=self.details.show)
        )
        vp = self.view.viewport()
        assert vp is not None
        menu.exec(vp.mapToGlobal(pos))

    def _copy_message(self) -> None:
        entries = self._selected_entries()
        if entries:
            QApplication.clipboard().setText("\n".join(e.message for e in entries))  # type: ignore[union-attr]

    def export(self, fmt: str) -> None:
        """Зберегти видимі (відфільтровані) записи у .log або .json."""
        rows = list(self.model.rows)
        if not rows:
            self._toast(False, _T("Експорт"), _T("Немає записів для збереження"))
            return
        ext = "json" if fmt == "json" else "log"
        name = f"journal-{time.strftime('%Y%m%d-%H%M%S')}.{ext}"
        flt = _T("JSON (*.json)") if ext == "json" else _T("Журнал (*.log *.txt)")
        path, _sel = QFileDialog.getSaveFileName(self, _T("Експорт журналу"), name, flt)
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(export_text(rows, fmt))
        except OSError as e:
            self._toast(
                False,
                _T("Експорт"),
                _TF("Не вдалося зберегти: {0}", e.strerror or type(e).__name__),
            )
            return
        self._toast(True, _T("Експорт"), _TF("Збережено записів: {0}", len(rows)))


# ---------------------------------------------------------------- допоміжне


def _short_span(span: str) -> str:
    """«Mon 2024-05-01 10:00:00 EEST—Mon 2024-05-01 12:00:00 EEST» → «05-01 10:00 — 12:00»."""
    found = re.findall(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2})", span)
    if not found:
        return span[:40]
    a = found[0]
    out = f"{a[1]}-{a[2]} {a[3]}"
    if len(found) > 1:
        b = found[-1]
        out += " — " + (b[3] if b[:3] == a[:3] else f"{b[1]}-{b[2]} {b[3]}")
    return out


def _probe_board(
    b: Board, run: Callable[..., tuple[int, str]]
) -> tuple[Board, Caps, list[str], list]:
    code, out = run(PROBE_CMD, False)
    if code == -1:
        raise ConnectionError(out.strip().splitlines()[-1] if out.strip() else "SSH")
    caps = parse_probe(out)
    units: list[str] = []
    boots: list[tuple[str, str, str]] = []
    if caps.journal_ok:
        units = parse_units(run(UNITS_CMD, False)[1])
        boots = parse_boots(run(BOOTS_CMD, False)[1])
    return b, caps, units, boots


def _parallel(jobs: list[Callable[[], object]]) -> list[object]:
    """Виконати завдання для кількох плат паралельно; виняток окремої плати — як елемент результату."""

    def safe(fn: Callable[[], object]) -> object:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — помилку однієї плати показуємо, решту — далі
            return e

    if len(jobs) <= 1:
        return [safe(j) for j in jobs]
    with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        return list(pool.map(safe, jobs))
