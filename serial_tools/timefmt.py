"""Мітки часу Serial-монітора: формати відображення і «справжній» час при відтворенні запису.

Уся обробка (протоколи, таймаути кадрів, статистика) працює на годиннику ПК. Коли програється запис,
ReplayWorker для кожної порції даних повідомляє пару (час ПК, час у записі) — REPLAY перетворює будь-яку
мітку назад у момент, коли байти були прийняті насправді. Поза відтворенням перетворення тотожне."""
from bisect import bisect_right
import time

from core.i18n import _T

# ключ → (назва в меню, приклад)
TS_MODES = [
    ("off", "—"),
    ("time", "15:04:05.123"),
    ("us", "15:04:05.123456"),
    ("datetime", "2026-12-12 15:04:05.123"),
    ("rel", "+12.345 s"),
    ("delta", "Δ+0.020 s"),
]


def ts_mode_title(key):
    return {"off": _T("без часу"), "time": _T("час прийому"), "us": _T("час, мкс"),
            "datetime": _T("дата й час"), "rel": _T("від підключення"), "delta": _T("між рядками")}.get(key, key)


class TimeMap:
    """Відрізки [час ПК → час у записі]. Порожні (None) відрізки — живі дані без перетворення."""

    LIMIT = 200_000

    def __init__(self):
        self.walls = []
        self.origs = []

    def add(self, wall, orig):
        if self.walls and wall < self.walls[-1]:
            wall = self.walls[-1]
        self.walls.append(wall)
        self.origs.append(orig)
        if len(self.walls) > self.LIMIT:
            del self.walls[:self.LIMIT // 2]
            del self.origs[:self.LIMIT // 2]

    def end(self, wall=None):
        """Кінець відтворення: далі мітки знову «живі»."""
        if self.origs and self.origs[-1] is not None:
            self.add(time.time() if wall is None else wall, None)

    def clear(self):
        self.walls.clear()
        self.origs.clear()

    @property
    def active(self):
        return bool(self.origs) and self.origs[-1] is not None

    def __call__(self, ts):
        if not self.walls or ts < self.walls[0]:
            return ts
        i = bisect_right(self.walls, ts) - 1
        o = self.origs[i]
        return ts if o is None else o


REPLAY = TimeMap()


def real(ts):
    """Справжній момент прийому (з урахуванням відтворення запису)."""
    return REPLAY(ts)


def hms(ts, ms=True):
    t = real(ts)
    s = time.strftime("%H:%M:%S", time.localtime(t))
    return s + f".{int(t * 1000) % 1000:03d}" if ms else s


def full(ts, ms=True):
    t = real(ts)
    s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    return s + f".{int(t * 1000) % 1000:03d}" if ms else s


def smart(ts):
    """Час, а для не сьогоднішніх подій — ще й дата."""
    t = real(ts)
    if time.localtime(t)[:3] == time.localtime()[:3]:
        return hms(ts)
    return full(ts)


def fmt(ts, mode, prev=None, t0=None):
    """Текст мітки для рядка термінала. prev — мітка попереднього рядка, t0 — початок сесії."""
    if mode == "off" or not ts:
        return ""
    if mode == "time":
        return hms(ts)
    if mode == "us":
        t = real(ts)
        return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t * 1_000_000) % 1_000_000:06d}"
    if mode == "datetime":
        return full(ts)
    if mode == "rel":
        base = real(t0) if t0 else real(ts)
        return f"+{real(ts) - base:.3f}".rjust(10)
    if mode == "delta":
        d = 0.0 if prev is None else real(ts) - real(prev)
        return f"Δ{d:+.3f}".rjust(9)
    return hms(ts)
