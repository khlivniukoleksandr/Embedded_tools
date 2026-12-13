"""Пересилання MAVLink на зовнішню наземну станцію (QGroundControl, Mission Planner, MAVProxy) по UDP.

Апарат → цілі кадри MAVLink (по одному чи кілька в датаграмі, без розрізання кадру) → host:port.
GCS → усе, що приходить на наш сокет від GCS, пишеться в канал апарата. Так QGC працює з апаратом
паралельно з нами, через одне USB-підключення."""
from core.i18n import _T, _TF

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtNetwork import QHostAddress, QUdpSocket

MAX_DGRAM = 1400


class MavFramer:
    """Нарізає потік байтів на цілі кадри MAVLink v1/v2 (сміття між кадрами відкидає)."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        b = self.buf
        while True:
            i = next((k for k, x in enumerate(b) if x in (0xFE, 0xFD)), -1)
            if i < 0:
                b.clear()
                break
            if i:
                del b[:i]
            if len(b) < 3:
                break
            if b[0] == 0xFD:
                if len(b) < 10:
                    break
                n = b[1] + 12 + (13 if b[2] & 1 else 0)
            else:
                n = b[1] + 8
            if len(b) < n:
                break
            out.append(bytes(b[:n]))
            del b[:n]
        if len(b) > 4096:
            b.clear()
        return out


class MavForwarder(QObject):
    to_vehicle = pyqtSignal(bytes)       # що GCS надсилає апарату
    state = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sock = None
        self.target = None
        self.framer = MavFramer()
        self.tx = self.rx = 0

    def active(self):
        return self.sock is not None

    def start(self, host="127.0.0.1", port=14550):
        self.stop()
        addr = QHostAddress(host)
        if addr.isNull():
            raise ValueError(_TF("некоректна адреса: {0}", host))
        if not 0 < int(port) < 65536:
            raise ValueError(_TF("некоректний порт: {0}", port))
        sock = QUdpSocket(self)
        if not sock.bind(QHostAddress(QHostAddress.SpecialAddress.AnyIPv4), 0):
            raise OSError(sock.errorString())
        sock.readyRead.connect(self._read)
        self.sock = sock
        self.target = (addr, int(port))
        self.tx = self.rx = 0
        self.framer = MavFramer()
        self.state.emit(_TF("пересилання → {0}:{1} (локальний порт {2})", host, port, sock.localPort()))

    def stop(self):
        if self.sock is not None:
            self.sock.close()
            self.sock.deleteLater()
            self.sock = None
            self.state.emit(_T("пересилання вимкнено"))

    def local_port(self):
        return self.sock.localPort() if self.sock else 0

    def feed(self, data):
        """Байти від апарата."""
        if self.sock is None:
            return
        pack = b""
        for fr in self.framer.feed(data):
            if len(pack) + len(fr) > MAX_DGRAM and pack:
                self._send(pack)
                pack = b""
            pack += fr
        if pack:
            self._send(pack)

    def _send(self, b):
        if self.sock.writeDatagram(b, *self.target) > 0:
            self.tx += len(b)

    def _read(self):
        s = self.sock
        while s is not None and s.hasPendingDatagrams():
            d = s.receiveDatagram()
            data = bytes(d.data())
            if data:
                self.rx += len(data)
                self.to_vehicle.emit(data)

