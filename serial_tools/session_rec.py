"""Запис і відтворення Serial-сесій (.serrec): усі прийняті й надіслані байти з точними мітками часу.

Формат: рядок «SERREC1\\n», рядок JSON з метаданими, далі записи: <d (час від початку, с) B (0=RX, 1=TX) I (довжина)> + байти.
Відтворення подає дані в монітор як «віртуальний порт» — працюють протоколи, графік, розшифровка падінь."""
from core.i18n import _T, _TF
import json
import struct
import time

from PyQt6.QtCore import QThread, pyqtSignal

MAGIC = b"SERREC1\n"
_HDR = struct.Struct("<dBI")


class SessionRecorder:
    def __init__(self, path, meta):
        self.f = open(path, "wb")
        self.f.write(MAGIC)
        self.f.write(json.dumps({**meta, "started": time.time()}, ensure_ascii=False).encode() + b"\n")
        self.t0 = None
        self.path = path
        self.bytes = 0

    def add(self, direction, data, ts):
        if not self.f or not data:
            return
        if self.t0 is None:
            self.t0 = ts
        self.f.write(_HDR.pack(ts - self.t0, 1 if direction == "tx" else 0, len(data)))
        self.f.write(data)
        self.bytes += len(data)

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


def read_session(path):
    """→ (meta, [(t, dir, bytes)]). Підтримує й сирі .bin / текстові .log (тоді рівномірний час)."""
    with open(path, "rb") as f:
        head = f.read(len(MAGIC))
        if head != MAGIC:
            f.seek(0)
            raw = f.read()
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
        i = 0
        start = time.time()
        base = 0.0
        last_prog = 0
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
            # зібрати всі записи, що вже «настали», в один пакет
            chunk = bytearray()
            while i < len(recs) and (self.speed <= 0 or start + (recs[i][0] - base) / self.speed <= time.time()) and len(chunk) < 65536:
                chunk += recs[i][2]
                i += 1
            if chunk:
                self.data.emit(bytes(chunk), time.time())
            if time.time() - last_prog > 0.2:
                last_prog = time.time()
                self.progress.emit(recs[min(i, len(recs) - 1)][0], self.duration)
            if self.speed <= 0:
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
