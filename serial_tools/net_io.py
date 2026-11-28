"""Мережеві «порти» для Serial-монітора: TCP-клієнт, TCP-сервер, UDP.

Інтерфейс збігається з SerialWorker (сигнали data/error/opened/closed, write(), port, params, ser),
тож термінал, графік, пакети й протоколи працюють однаково для USB і для мережі.
Типові випадки: ESP-Link / ser2net / WiFi-UART міст (TCP 23, 2323, 8880), MAVLink з SITL або телеметрії
по Wi-Fi (UDP 14550), NMEA по мережі (UDP/TCP 10110), власні пристрої на сокетах.
"""
from core.i18n import _T, _TF
import select
import socket
import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal

NET_MODES = {
    "tcp": _T("TCP-клієнт"),
    "tcpserver": _T("TCP-сервер"),
    "udp": "UDP",
}


class NetWorker(QThread):
    data = pyqtSignal(bytes, float)
    error = pyqtSignal(str)
    opened = pyqtSignal()
    closed = pyqtSignal(str)
    lines_changed = pyqtSignal(dict)     # для сумісності; у мережі ліній керування немає
    note = pyqtSignal(str)               # службові повідомлення (клієнт підключився тощо)

    def __init__(self, mode, host, port, local_port=0):
        super().__init__()
        self.mode = mode
        self.host = (host or "").strip()
        self.rport = int(port or 0)
        self.local_port = int(local_port or 0)
        self.params = {"port": self.url(), "baud": "", "bytesize": 8, "parity": "N", "stopbits": 1, "flow": "none",
                       "net": mode, "host": self.host, "rport": self.rport, "local": self.local_port}
        self.ser = None            # «відкрито» — монітор перевіряє worker.ser
        self.sock = None
        self.client = None         # для TCP-сервера: поточний клієнт
        self.peer = None           # для UDP: куди відповідати
        self._stop = False
        self._lock = threading.Lock()
        self.rx_bytes = self.tx_bytes = 0

    # ------------------------------ опис ------------------------------
    def url(self):
        if self.mode == "tcp":
            return f"tcp://{self.host}:{self.rport}"
        if self.mode == "tcpserver":
            return f"tcp-server://0.0.0.0:{self.local_port}"
        tgt = f"{self.host}:{self.rport}" if self.host and self.rport else _T("останній відправник")
        return f"udp://:{self.local_port} → {tgt}"

    @property
    def port(self):
        return self.params["port"]

    def describe(self):
        if self.mode == "tcp":
            return f"TCP {self.host}:{self.rport}"
        if self.mode == "tcpserver":
            peer = f" ← {self.client.getpeername()[0]}" if self.client else ""
            return _TF('TCP-сервер :{0}{1}', self.local_port, peer)
        return f"UDP :{self.local_port}" + (f" → {self.host}:{self.rport}" if self.host and self.rport else "")

    # ------------------------------ потік ------------------------------
    def run(self):
        try:
            self._open()
        except Exception as e:
            self.error.emit(self._hint(e))
            self.closed.emit("error")
            return
        self.ser = True
        self.opened.emit()
        reason = ""
        try:
            while not self._stop:
                if self.mode == "udp":
                    self._read_udp()
                elif self.mode == "tcp":
                    if not self._read_stream(self.sock):
                        reason = "lost"
                        self.error.emit(_T("З'єднання закрито віддаленою стороною"))
                        break
                else:
                    self._serve()
        except Exception as e:
            if not self._stop:
                reason = "lost"
                self.error.emit(_TF("Мережеве з'єднання втрачено: {0}", e))
        self._close_all()
        self.ser = None
        self.closed.emit(reason)

    def _open(self):
        if self.mode == "tcp":
            if not self.host or not self.rport:
                raise ValueError(_T("Вкажіть адресу і порт"))
            s = socket.create_connection((self.host, self.rport), timeout=5)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            s.settimeout(None)
            self.sock = s
        elif self.mode == "tcpserver":
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", self.local_port))
            s.listen(1)
            self.sock = s
        else:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind(("0.0.0.0", self.local_port))
            if not self.local_port:
                self.local_port = s.getsockname()[1]
                self.params["local"] = self.local_port
                self.params["port"] = self.url()
            self.sock = s
            if self.host and self.rport:
                self.peer = (socket.gethostbyname(self.host), self.rport)

    def _read_stream(self, s):
        r, _, _ = select.select([s], [], [], 0.1)
        if not r:
            return True
        chunk = s.recv(65536)
        if not chunk:
            return False
        self.rx_bytes += len(chunk)
        self.data.emit(chunk, time.time())
        return True

    def _read_udp(self):
        r, _, _ = select.select([self.sock], [], [], 0.1)
        if not r:
            return
        chunk, addr = self.sock.recvfrom(65536)
        if not self.host or not self.rport:
            if addr != self.peer:
                self.note.emit(_TF('UDP: дані від {0}:{1} — відповіді йтимуть туди', addr[0], addr[1]))
            self.peer = addr
        self.rx_bytes += len(chunk)
        self.data.emit(chunk, time.time())

    def _serve(self):
        if self.client is None:
            r, _, _ = select.select([self.sock], [], [], 0.2)
            if not r:
                return
            c, addr = self.sock.accept()
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                self.client = c
            self.note.emit(_TF('Клієнт підключився: {0}:{1}', addr[0], addr[1]))
            return
        ok = True
        try:
            ok = self._read_stream(self.client)
        except OSError:
            ok = False
        if not ok:
            self.note.emit(_T("Клієнт відключився — чекаю на наступного"))
            with self._lock:
                try:
                    self.client.close()
                except Exception:
                    pass
                self.client = None

    def _close_all(self):
        with self._lock:
            for s in (self.client, self.sock):
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
            self.client = self.sock = None

    @staticmethod
    def _hint(e):
        t = str(e)
        if isinstance(e, ConnectionRefusedError):
            return t + _T("\n\nПорт закритий: на пристрої не запущено сервер або вказано не той порт.")
        if isinstance(e, (socket.timeout, TimeoutError)):
            return t + _T("\n\nПристрій не відповідає: перевірте IP, що ви в одній мережі, і брандмауер.")
        if isinstance(e, socket.gaierror):
            return t + _T("\n\nНе вдалося знайти адресу (DNS/mDNS). Спробуйте IP замість імені.")
        if "address already in use" in t.lower():
            return t + _T("\n\nЛокальний порт зайнятий іншою програмою (наприклад, Mission Planner / QGC на 14550).")
        return t

    # ------------------------------ запис ------------------------------
    def write(self, payload: bytes):
        with self._lock:
            if self.mode == "tcp":
                if not self.sock:
                    raise IOError(_T("З'єднання не встановлено"))
                self.sock.sendall(payload)
            elif self.mode == "tcpserver":
                if not self.client:
                    raise IOError(_T("Немає підключеного клієнта"))
                self.client.sendall(payload)
            else:
                if not self.peer:
                    raise IOError(_T("Невідомо, куди надсилати: вкажіть адресу або дочекайтесь даних від пристрою"))
                self.sock.sendto(payload, self.peer)
        self.tx_bytes += len(payload)
        return len(payload)

    # лінії керування — немає
    def set_dtr(self, v):
        pass

    def set_rts(self, v):
        pass

    def send_break(self, duration=0.25):
        pass

    def pulse_reset(self, style="esp"):
        pass

    def stop(self):
        self._stop = True
