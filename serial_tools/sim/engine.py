"""Запуск симуляції: сценарій → генератор → потік байтів.

SimWorker — «віртуальний порт» для Serial-монітора (той самий інтерфейс, що SerialWorker/NetWorker).
SimServer — віддає потік назовні: TCP-сервер, UDP або псевдотермінал (Linux/macOS: /dev/pts/N), щоб
підключити будь-яку іншу програму (Mission Planner, QGroundControl, свій скрипт, Betaflight Configurator…).
"""
from core.i18n import _T, _TF
import os
import queue
import random
import select
import socket
import threading
import time
import uuid

from PyQt6.QtCore import QThread, pyqtSignal

from .generators import BY_KEY

OUT_MODES = {"monitor": _T("Лише в Serial-монітор"), "tcpserver": _T("TCP-сервер (інші програми підключаються)"),
             "udp": _T("UDP (надсилати на адресу)"), "pty": _T("Віртуальний COM-порт (pty, Linux/macOS)")}


def new_scenario(gen_key="kv", name=None):
    g = BY_KEY[gen_key]
    return {"id": uuid.uuid4().hex[:10], "name": name or g.name.split(" ", 1)[1], "gen": gen_key, "rate": g.rate,
            "params": {p["key"]: p["default"] for p in g.PARAMS}, "corrupt_pct": 0.0, "drop_pct": 0.0,
            "out": "monitor", "port": 5760 if gen_key == "mavlink" else 7000, "host": "127.0.0.1", "local": 0}


def make_gen(sc):
    return BY_KEY[sc["gen"]](sc.get("params") or {})


def _impair(data, sc):
    """Шум: зіпсовані байти й втрачені пакети."""
    if not data:
        return data
    if sc.get("drop_pct") and random.random() * 100 < float(sc["drop_pct"]):
        return b""
    cp = float(sc.get("corrupt_pct") or 0)
    if cp:
        b = bytearray(data)
        for i in range(len(b)):
            if random.random() * 100 < cp:
                b[i] ^= 1 << random.randrange(8)
        return bytes(b)
    return data


class _Loop:
    """Спільна логіка такту: генератор, вхідна черга, шум, статистика."""

    def __init__(self, sc):
        self.sc = sc
        self.gen = make_gen(sc)
        self.inq = queue.Queue()
        self.t0 = time.time()
        self.tx = 0
        self.rx = 0
        self.next = 0.0

    def step(self):
        """→ bytes для відправки (або b'') і час до наступного такту."""
        now = time.time()
        t = now - self.t0
        out = b""
        while True:
            try:
                d = self.inq.get_nowait()
            except queue.Empty:
                break
            self.rx += len(d)
            try:
                out += self.gen.on_rx(d, t)
            except Exception:
                pass
        rate = max(0.1, float(self.sc.get("rate") or 10))
        if now >= self.next:
            self.next = (self.next or now) + 1.0 / rate
            if self.next < now - 1:
                self.next = now + 1.0 / rate
            try:
                out += self.gen.tick(t)
            except Exception as e:
                out += _TF('[симулятор: помилка генератора: {0}]\r\n', e).encode()
        out = _impair(out, self.sc)
        self.tx += len(out)
        return out, max(0.001, min(0.05, self.next - time.time()))


class SimWorker(QThread):
    """Віртуальний пристрій усередині монітора."""
    data = pyqtSignal(bytes, float)
    error = pyqtSignal(str)
    opened = pyqtSignal()
    closed = pyqtSignal(str)
    lines_changed = pyqtSignal(dict)
    note = pyqtSignal(str)

    def __init__(self, scenario):
        super().__init__()
        self.sc = scenario
        self.port = f"sim://{scenario['name']}"
        self.params = {"baud": BY_KEY[scenario["gen"]].baud, "bytesize": 8, "parity": "N", "stopbits": 1, "flow": "none"}
        self.ser = None
        self._stop = False
        self.loop = None
        self.mode = "sim"

    def describe(self):
        return f"🧪 {self.sc['name']}"

    @property
    def decoder(self):
        return self.loop.gen.decoder if self.loop else make_gen(self.sc).decoder

    def run(self):
        try:
            self.loop = _Loop(self.sc)
        except Exception as e:
            self.error.emit(_TF('Сценарій не запустився: {0}', e))
            self.closed.emit("error")
            return
        self.ser = True
        self.opened.emit()
        while not self._stop:
            out, wait = self.loop.step()
            if out:
                self.data.emit(out, time.time())
            time.sleep(wait)
        self.ser = None
        self.closed.emit("")

    def write(self, data):
        if self.loop:
            self.loop.inq.put(bytes(data))

    def stop(self):
        self._stop = True

    def set_dtr(self, v):
        pass

    def set_rts(self, v):
        pass

    def pulse_reset(self, style):
        if self.loop:
            self.loop.gen = make_gen(self.sc)
            self.loop.t0 = time.time()

    def send_break(self):
        pass


class SimServer(QThread):
    """Сценарій як мережевий/віртуальний пристрій для зовнішніх програм."""
    status = pyqtSignal(str, str)      # текст, рівень
    stats = pyqtSignal(int, int, int)   # tx, rx, клієнтів
    sample = pyqtSignal(bytes)          # останні відправлені байти (для попереднього перегляду)

    def __init__(self, scenario):
        super().__init__()
        self.sc = dict(scenario)
        self._stop = False
        self.endpoint = ""

    def stop(self):
        self._stop = True

    def run(self):
        try:
            loop = _Loop(self.sc)
        except Exception as e:
            self.status.emit(_TF('Помилка генератора: {0}', e), "err")
            return
        mode = self.sc.get("out")
        try:
            if mode == "tcpserver":
                self._tcp(loop)
            elif mode == "udp":
                self._udp(loop)
            elif mode == "pty":
                self._pty(loop)
            else:
                self.status.emit(_T("Цей сценарій запускається з Serial-монітора (режим «🧪 Симулятор»)"), "warn")
        except OSError as e:
            self.status.emit(_TF('Помилка: {0}', e), "err")
        self.status.emit(_T("Зупинено"), "dim")

    def _emit(self, loop, clients, last):
        now = time.time()
        if now - last[0] > 0.5:
            last[0] = now
            self.stats.emit(loop.tx, loop.rx, clients)

    def _tcp(self, loop):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", int(self.sc.get("port") or 7000)))
        srv.listen(8)
        srv.setblocking(False)
        self.endpoint = f"tcp://127.0.0.1:{self.sc['port']}"
        self.status.emit(_TF('TCP-сервер слухає порт {0} — підключайтесь до {1}:{2}', self.sc['port'], self._ips(), self.sc['port']), "ok")
        clients = []
        last = [0]
        while not self._stop:
            try:
                c, addr = srv.accept()
                c.setblocking(False)
                clients.append(c)
                self.status.emit(_TF('Підключився {0}:{1} (клієнтів: {2})', addr[0], addr[1], len(clients)), "ok")
            except BlockingIOError:
                pass
            for c in list(clients):
                try:
                    d = c.recv(4096)
                    if d:
                        loop.inq.put(d)
                    else:
                        clients.remove(c)
                        c.close()
                except BlockingIOError:
                    pass
                except OSError:
                    clients.remove(c)
            out, wait = loop.step()
            if out:
                self.sample.emit(out)
                for c in list(clients):
                    try:
                        c.sendall(out)
                    except OSError:
                        clients.remove(c)
            self._emit(loop, len(clients), last)
            time.sleep(wait)
        for c in clients:
            c.close()
        srv.close()

    def _udp(self, loop):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("0.0.0.0", int(self.sc.get("local") or 0)))
        s.setblocking(False)
        dest = (self.sc.get("host") or "127.0.0.1", int(self.sc.get("port") or 14550))
        self.endpoint = f"udp://{dest[0]}:{dest[1]}"
        self.status.emit(_TF('UDP → {0}:{1} (відповіді приймаю на порт {2})', dest[0], dest[1], s.getsockname()[1]), "ok")
        last = [0]
        while not self._stop:
            try:
                while True:
                    d, addr = s.recvfrom(65535)
                    loop.inq.put(d)
            except (BlockingIOError, ConnectionResetError):
                pass
            out, wait = loop.step()
            if out:
                self.sample.emit(out)
                try:
                    for i in range(0, len(out), 1400):
                        s.sendto(out[i:i + 1400], dest)
                except OSError:
                    pass
            self._emit(loop, 1, last)
            time.sleep(wait)
        s.close()

    def _pty(self, loop):
        if os.name == "nt":
            self.status.emit(_T("На Windows віртуальні COM-порти створює com0com (пара COMx↔COMy). Оберіть TCP-сервер "
                             "або встановіть com0com і використайте «hub4com»."), "err")
            return
        import tty
        master, slave = os.openpty()
        tty.setraw(slave)
        name = os.ttyname(slave)
        link = ""
        try:
            link = os.path.expanduser(f"~/.cache/sim_{self.sc['id']}")
            if os.path.islink(link):
                os.unlink(link)
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(name, link)
        except OSError:
            link = ""
        self.endpoint = name
        self.status.emit(_TF('Віртуальний порт: {0}', name) + (_TF(' (постійне посилання {0})', link) if link else "") +
                         _T(" — відкрийте його в будь-якій програмі"), "ok")
        last = [0]
        while not self._stop:
            r, _, _ = select.select([master], [], [], 0)
            if r:
                try:
                    d = os.read(master, 4096)
                    if d:
                        loop.inq.put(d)
                except OSError:
                    pass
            out, wait = loop.step()
            if out:
                self.sample.emit(out)
                try:
                    os.write(master, out)
                except OSError:
                    pass       # ніхто не відкрив порт — буфер повний
            self._emit(loop, 1, last)
            time.sleep(wait)
        os.close(master)
        os.close(slave)
        if link and os.path.islink(link):
            os.unlink(link)

    @staticmethod
    def _ips():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except OSError:
            return "127.0.0.1"


_ = threading
