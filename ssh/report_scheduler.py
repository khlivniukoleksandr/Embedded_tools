"""Звіти за розкладом: щодня / щотижня / щомісяця у заданий час програма сама формує звіт (PDF / Excel / HTML)
у папку. Перевірка — раз на хвилину, поки програма запущена; пропущений запуск (комп'ютер був вимкнений)
виконується при наступній перевірці, але не частіше одного разу за інтервал."""
from core.i18n import _T, _TF
import os
import time

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal

from core.app_settings import settings

KEY = "report_schedule"
FREQS = [("daily", _T("Щодня")), ("weekly", _T("Щотижня")), ("monthly", _T("Щомісяця"))]
WEEKDAYS = [_T("понеділок"), _T("вівторок"), _T("середа"), _T("четвер"), _T("п'ятниця"), _T("субота"), _T("неділя")]
PERIODS = [(86400, _T("за останню добу")), (7 * 86400, _T("за останні 7 днів")), (30 * 86400, _T("за останні 30 днів"))]
DEFAULT = {"enabled": False, "freq": "weekly", "weekday": 0, "day": 1, "time": "08:00", "period": 7 * 86400,
           "devices": [], "formats": ["pdf"], "folder": "", "opts": {}, "last_run": 0}


def config():
    cfg = dict(DEFAULT)
    cfg.update(settings.get(KEY) or {})
    return cfg


def save(cfg):
    settings.put(**{KEY: cfg})


def _hm(cfg):
    try:
        h, m = (int(x) for x in str(cfg.get("time") or "08:00").split(":")[:2])
        return max(0, min(23, h)), max(0, min(59, m))
    except ValueError:
        return 8, 0


def last_slot(cfg, now=None):
    """Останній запланований момент ≤ now (місцевий час)."""
    now = time.time() if now is None else now
    h, m = _hm(cfg)
    lt = time.localtime(now)
    freq = cfg.get("freq", "weekly")
    if freq == "monthly":
        day = max(1, min(28, int(cfg.get("day") or 1)))
        y, mo = lt.tm_year, lt.tm_mon
        for _ in range(3):
            t = time.mktime((y, mo, day, h, m, 0, 0, 0, -1))
            if t <= now:
                return t
            mo -= 1
            if mo == 0:
                y, mo = y - 1, 12
        return t
    for back in range(0, 8):
        d = time.localtime(now - back * 86400)
        t = time.mktime((d.tm_year, d.tm_mon, d.tm_mday, h, m, 0, 0, 0, -1))
        if t > now:
            continue
        if freq == "weekly" and d.tm_wday != int(cfg.get("weekday") or 0):
            continue
        return t
    return now - 8 * 86400


def next_run(cfg, now=None):
    now = time.time() if now is None else now
    t = now + 60
    for _ in range(40):                     # крок у добу: щонайбільше ~31 доба до наступного запуску
        s = last_slot(cfg, t)
        if s > now:
            return s
        t += 86400
    return None


def due(cfg, now=None):
    if not cfg.get("enabled"):
        return False
    now = time.time() if now is None else now
    slot = last_slot(cfg, now)
    return slot <= now and float(cfg.get("last_run") or 0) < slot


def describe(cfg):
    h, m = _hm(cfg)
    when = {"daily": _TF("щодня о {0:02d}:{1:02d}", h, m),
            "weekly": _TF("щотижня, {0}, о {1:02d}:{2:02d}", WEEKDAYS[int(cfg.get("weekday") or 0) % 7], h, m),
            "monthly": _TF("щомісяця, {0}-го, о {1:02d}:{2:02d}", int(cfg.get("day") or 1), h, m)}[cfg.get("freq", "weekly")]
    per = dict(PERIODS).get(int(cfg.get("period") or 0), "")
    return f"{when}, {per}"


class _Run(QThread):
    finished_ok = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, store, sessions_file, cfg):
        super().__init__()
        self.store, self.sessions_file, self.cfg = store, sessions_file, cfg

    def run(self):
        from . import metrics_report as mr
        try:
            cfg = self.cfg
            now = time.time()
            t0 = now - int(cfg.get("period") or 7 * 86400)
            meta = mr.read_profiles_meta(self.sessions_file)
            devs = [d for d in (cfg.get("devices") or []) if d] or \
                [d for d in self.store.devices() if (self.store.span(d)[1] or 0) >= t0]
            if not devs:
                self.finished_ok.emit([])
                return
            items = [mr.ReportItem(d, t0, now) for d in devs]
            data = mr.collect(self.store, items, meta)
            folder = cfg.get("folder") or os.path.expanduser("~")
            os.makedirs(folder, exist_ok=True)
            base = os.path.join(folder, time.strftime("metrics_report_%Y%m%d_%H%M"))
            made = []
            for f in cfg.get("formats") or ["pdf"]:
                fn = {"pdf": mr.export_pdf, "xlsx": mr.export_xlsx, "html": mr.export_html}.get(f)
                if fn:
                    made.append(fn(data, f"{base}.{f}", cfg.get("opts") or {}))
            self.finished_ok.emit(made)
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class ReportScheduler(QObject):
    """Таймер у робочому просторі: раз на хвилину перевіряє розклад і запускає звіт у фоні."""
    message = pyqtSignal(str, str, str)       # заголовок, текст, вид — для сповіщень

    def __init__(self, store, sessions_file, parent=None):
        super().__init__(parent)
        self.store, self.sessions_file = store, sessions_file
        self._thread = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(60_000)
        self._first = QTimer(self)                 # перша перевірка невдовзі після запуску; живе разом з об'єктом
        self._first.setSingleShot(True)
        self._first.timeout.connect(self.check)
        self._first.start(15_000)

    def check(self, now=None):
        cfg = config()
        if not due(cfg, now) or (self._thread and self._thread.isRunning()):
            return False
        cfg["last_run"] = time.time()
        save(cfg)
        self._thread = _Run(self.store, self.sessions_file, cfg)
        self._thread.finished_ok.connect(self._ok)
        self._thread.failed.connect(lambda e: self.message.emit(_T("Звіт за розкладом"), e, "alert"))
        self._thread.start()
        return True

    def _ok(self, paths):
        if paths:
            self.message.emit(_T("Звіт за розкладом готовий"), "\n".join(os.path.basename(p) for p in paths), "info")

    def stop(self):
        self.timer.stop()
        self._first.stop()
        if self._thread and self._thread.isRunning():
            self._thread.wait(30000)
