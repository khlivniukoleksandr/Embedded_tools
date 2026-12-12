"""Запис і відтворення Serial-сесій (.serrec): усі прийняті й надіслані байти з точними мітками часу.

Формат: рядок «SERREC1\\n», рядок JSON з метаданими, далі записи: <d (час від початку, с) B (0=RX, 1=TX) I (довжина)> + байти.
Відтворення подає дані в монітор як «віртуальний порт» — працюють протоколи, графік, розшифровка падінь."""
from core.i18n import _T, _TF
import datetime
import json
import os
import re
import struct
import time

from PyQt6.QtCore import QThread, pyqtSignal

MAGIC = b"SERREC1\n"
_HDR = struct.Struct("<dBI")


class SessionRecorder:
    """Заголовок (з абсолютним часом першого байта t0) пишеться разом з першими даними —
    так при відтворенні відомо, коли саме прийнято кожен шматок."""

    def __init__(self, path, meta):
        self.f = open(path, "wb")
        self.meta = {**meta, "started": time.time()}
        self.t0 = None
        self.path = path
        self.bytes = 0

    def _header(self, t0):
        self.t0 = t0
        self.f.write(MAGIC)
        self.f.write(json.dumps({**self.meta, "t0": t0}, ensure_ascii=False).encode() + b"\n")

    def add(self, direction, data, ts):
        if not self.f or not data:
            return
        if self.t0 is None:
            self._header(ts)
        self.f.write(_HDR.pack(ts - self.t0, 1 if direction == "tx" else 0, len(data)))
        self.f.write(data)
        self.bytes += len(data)

    def close(self):
        if self.f:
            if self.t0 is None:
                self._header(time.time())
            self.f.close()
            self.f = None


class TextLogger:
    """Текстовий журнал: кожен рядок з повною датою й часом прийому (і напрямком для TX)."""

    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", newline="\n")
        self.path = path
        self.bytes = 0

    def line(self, ts, text, tx=False):
        if not self.f:
            return
        from .timefmt import full
        s = f"[{full(ts)}] {'TX: ' if tx else ''}{text}\n"
        self.f.write(s)
        self.bytes += len(s)

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


class BinLogger:
    def __init__(self, path):
        self.f = open(path, "ab")
        self.path = path
        self.bytes = 0

    def write(self, data):
        if self.f:
            self.f.write(data)
            self.bytes += len(data)

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


_LOG_TS = re.compile(rb"^\[(?:(\d{4})-(\d\d)-(\d\d)[ T])?(\d\d):(\d\d):(\d\d)(?:\.(\d{1,6}))?\] (TX: )?")


def _parse_text_log(raw, mtime):
    """Журнал з мітками «[дата час] …» → записи з тими самими паузами. None — міток немає."""
    lines = raw.split(b"\n")
    recs, base, day, last = [], None, None, None
    for i, ln in enumerate(lines):
        if i < len(lines) - 1:
            ln += b"\n"
        if not ln:
            continue
        m = _LOG_TS.match(ln)
        if not m:
            if not recs:
                return None
            recs.append((recs[-1][0], recs[-1][1], ln))
            continue
        y, mo, d, hh, mi, ss, frac, tx = m.groups()
        if y:
            day = datetime.date(int(y), int(mo), int(d))
        elif day is None:
            day = datetime.date.fromtimestamp(mtime)
        t = datetime.datetime.combine(day, datetime.time(int(hh), int(mi), int(ss))).timestamp()
        t += int(frac) / 10 ** len(frac) if frac else 0
        if last is not None and t < last - 3600 and not y:      # перехід через північ
            day += datetime.timedelta(days=1)
            t += 86400
        last = t
        if base is None:
            base = t
        recs.append((t - base, 1 if tx else 0, ln[m.end():]))
    return (base, recs) if recs else None


def read_session(path):
    """→ (meta, [(t, dir, bytes)]). Підтримує й сирі .bin / текстові .log (тоді рівномірний час)."""
    with open(path, "rb") as f:
        head = f.read(len(MAGIC))
        if head != MAGIC:
            f.seek(0)
            raw = f.read()
            parsed = _parse_text_log(raw, os.path.getmtime(path))
            if parsed:
                return {"t0": parsed[0], "note": _T("текстовий журнал: час і паузи — з міток рядків")}, parsed[1]
            recs = []
            # текстовий лог з часом «[hh:mm:ss.mmm] …» або сирі байти: по рядку кожні 20 мс
            lines = raw.split(b"\n")
            for i, ln in enumerate(lines):
                if i < len(lines) - 1:
                    ln += b"\n"
                if ln:
                    recs.append((i * 0.02, 0, ln))
            return {"note": _T("файл без міток часу — рівномірно 50 рядків/с")}, recs
        meta = json.loads(f.readline().decode("utf-8") or "{}")
        recs = []
        while True:
            h = f.read(_HDR.size)
            if len(h) < _HDR.size:
                break
            t, d, n = _HDR.unpack(h)
            data = f.read(n)
            recs.append((t, d, data))
        return meta, recs


class ReplayWorker(QThread):
    """Відтворення запису як порту. Інтерфейс — як у SerialWorker."""
    data = pyqtSignal(bytes, float)
    error = pyqtSignal(str)
    opened = pyqtSignal()
    closed = pyqtSignal(str)
    lines_changed = pyqtSignal(dict)
    note = pyqtSignal(str)
    progress = pyqtSignal(float, float)     # поточний час, тривалість
    timebase = pyqtSignal(float, float)     # (час ПК порції, справжній час її прийому) — перед кожною порцією даних

    def __init__(self, path, speed=1.0, loop=False, include_tx=False):
        super().__init__()
        self.path = path
        self.port = f"replay://{path}"
        self.speed = speed
        self.loop = loop
        self.include_tx = include_tx
        self.params = {"baud": 0, "bytesize": 8, "parity": "N", "stopbits": 1, "flow": "none"}
        self.ser = None
        self._stop = False
        self.paused = False
        self._seek = None
        self.mode = "replay"
        self.meta = {}
        self.duration = 0.0

    def describe(self):
        import os
        return f"▶ {os.path.basename(self.path)} ×{self.speed:g}"

    def seek(self, frac):
        self._seek = max(0.0, min(1.0, frac))

    def run(self):
        try:
            self.meta, recs = read_session(self.path)
        except (OSError, ValueError) as e:
            self.error.emit(_TF('Не вдалося прочитати запис: {0}', e))
            self.closed.emit("error")
            return
        if not self.include_tx:
            recs = [r for r in recs if r[1] == 0]
        if not recs:
            self.error.emit(_T("У записі немає прийнятих даних"))
            self.closed.emit("error")
            return
        self.duration = recs[-1][0]
        if self.meta.get("baud"):
            self.params["baud"] = self.meta["baud"]
        self.ser = True
        self.opened.emit()
        if self.meta.get("port"):
            self.note.emit(_TF('Запис з {0} @ {1}, {2}, {3:.1f} с', self.meta.get('port'), self.meta.get('baud', '?'), time.strftime('%Y-%m-%d %H:%M', time.localtime(self.meta.get('started', 0))), self.duration))
        t0 = self.meta.get("t0", self.meta.get("started"))
        abs0 = float(t0) if isinstance(t0, (int, float)) and t0 > 0 else None
        i = 0
        start = time.time()
        base = 0.0
        last_prog = 0
        burst = 0
        last_wall = 0.0
        while not self._stop:
            if self._seek is not None:
                target = self._seek * self.duration
                i = next((k for k, r in enumerate(recs) if r[0] >= target), len(recs) - 1)
                base = recs[i][0]
                start = time.time()
                self._seek = None
            if self.paused:
                time.sleep(0.05)
                base = recs[i][0] if i < len(recs) else base
                start = time.time()
                continue
            if i >= len(recs):
                if self.loop:
                    i, base, start = 0, 0.0, time.time()
                    self.note.emit(_T("↺ Запис з початку"))
                    continue
                break
            t, d, data = recs[i]
            due = start + (t - base) / self.speed if self.speed > 0 else time.time()
            wait = due - time.time()
            if wait > 0:
                time.sleep(min(wait, 0.05))
                continue
            # зібрати записи, що вже «настали», в одну порцію — але не ширшу за 5 мс часу запису,
            # щоб кожен рядок отримав свій справжній час прийому
            chunk = bytearray()
            first = recs[i][0]
            while (i < len(recs) and recs[i][0] - first <= 0.005 and len(chunk) < 65536
                   and (self.speed <= 0 or start + (recs[i][0] - base) / self.speed <= time.time())):
                chunk += recs[i][2]
                i += 1
            if chunk:
                # строго зростаючі мітки порцій: на Windows time.time() має крок ~15 мс, і однакові мітки
                # змішали б справжній час різних порцій
                now = max(time.time(), last_wall + 1e-6)
                last_wall = now
                if abs0 is not None:
                    self.timebase.emit(now, abs0 + first)
                self.data.emit(bytes(chunk), now)
            if time.time() - last_prog > 0.2:
                last_prog = time.time()
                self.progress.emit(recs[min(i, len(recs) - 1)][0], self.duration)
            if self.speed <= 0:
                burst += 1
                if burst >= 40:             # «максимально»: дати інтерфейсу подихати, але не після кожної дрібної порції
                    burst = 0
                    time.sleep(0.002)
        self.progress.emit(self.duration, self.duration)
        self.ser = None
        self.closed.emit("" if self._stop else "end")

    def write(self, data):
        pass

    def stop(self):
        self._stop = True

    def set_dtr(self, v):
        pass

    def set_rts(self, v):
        pass

    def pulse_reset(self, style):
        self.seek(0)

    def send_break(self):
        pass
