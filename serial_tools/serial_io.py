"""Робота з послідовним портом у фоновому потоці: читання шматками, безпечний запис, керування DTR/RTS."""
from core.i18n import _T, _TF
import errno
import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal

try:
    import serial
except Exception:  # pragma: no cover
    serial = None

BAUD_RATES = [300, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 74880, 115200, 128000, 230400,
              250000, 256000, 460800, 500000, 576000, 921600, 1000000, 1500000, 2000000, 3000000, 4000000]
PARITIES = {"N": "None", "E": "Even", "O": "Odd", "M": "Mark", "S": "Space"}
LINE_ENDINGS = {_T("Нічого"): b"", "LF (\\n)": b"\n", "CR (\\r)": b"\r", "CRLF (\\r\\n)": b"\r\n"}
COALESCE_GAP = 0.0015      # с: пауза, після якої шматок вважається завершеним
COALESCE_SPAN = 0.012      # с: максимальна тривалість одного шматка (затримка відображення)
COALESCE_MAX = 65536       # байт
LINE_ENDING_KEYS = {"none": _T("Нічого"), "LF": "LF (\\n)", "CR": "CR (\\r)", "CRLF": "CRLF (\\r\\n)"}


def open_error_hint(exc):
    text = str(exc)
    low = text.lower()
    if isinstance(exc, PermissionError) or "permission denied" in low or getattr(exc, "errno", None) == errno.EACCES:
        return (text + _T("\n\nНемає прав на порт. Linux: sudo usermod -aG dialout $USER (потім перелогінитись) "
                "або перевірте, чи порт не зайнятий іншою програмою."))
    if "busy" in low or "resource" in low or "access is denied" in low:
        return text + _T("\n\nПорт зайнятий іншою програмою (Arduino IDE, PlatformIO monitor, screen, minicom…).")
    if "no such file" in low or "could not open port" in low or "filenotfound" in low:
        return text + _T("\n\nПорт не знайдено — пристрій відключено або змінилась назва порту.")
    return text


def make_serial(port, baud, bytesize=8, parity="N", stopbits=1, flow="none", timeout=0.05, dtr=None, rts=None):
    """Відкрити порт, не смикаючи DTR/RTS (інакше ESP32/Arduino перезавантажуються при кожному відкритті)."""
    if "://" in port:      # rfc2217://host:port (ser2net, ESP-Link), socket://host:port
        s = serial.serial_for_url(port, do_not_open=True)
    else:
        s = serial.Serial()
        s.port = port
    s.baudrate = int(baud)
    s.bytesize = int(bytesize)
    s.parity = parity
    s.stopbits = {1: serial.STOPBITS_ONE, 1.5: serial.STOPBITS_ONE_POINT_FIVE, 2: serial.STOPBITS_TWO}[stopbits]
    s.timeout = timeout
    s.write_timeout = 2
    s.rtscts = flow == "rtscts"
    s.xonxoff = flow == "xonxoff"
    s.dsrdtr = flow == "dsrdtr"
    if dtr is not None:
        s.dtr = dtr
    if rts is not None:
        s.rts = rts
    s.open()
    return s


class SerialWorker(QThread):
    """Читає порт і віддає шматки байтів. Запис — через write() з будь-якого потоку (під локом)."""
    data = pyqtSignal(bytes, float)       # байти, час отримання
    error = pyqtSignal(str)
    opened = pyqtSignal()
    closed = pyqtSignal(str)              # причина ('' — звичайне закриття)
    lines_changed = pyqtSignal(dict)      # CTS / DSR / RI / CD

    def __init__(self, port, baud, bytesize=8, parity="N", stopbits=1, flow="none", dtr=False, rts=False):
        super().__init__()
        self.params = dict(port=port, baud=baud, bytesize=bytesize, parity=parity, stopbits=stopbits, flow=flow)
        self.init_dtr = dtr
        self.init_rts = rts
        self.ser = None
        self._stop = False
        self._lock = threading.Lock()
        self.tx_bytes = 0
        self.rx_bytes = 0
        self._last_lines = None

    @property
    def port(self):
        return self.params["port"]

    def describe(self):
        p = self.params
        return f"{p['port']} @ {p['baud']}"

    def run(self):
        try:
            self.ser = make_serial(self.params["port"], self.params["baud"], self.params["bytesize"],
                                   self.params["parity"], self.params["stopbits"], self.params["flow"],
                                   dtr=self.init_dtr, rts=self.init_rts)
        except Exception as e:
            self.error.emit(open_error_hint(e))
            self.closed.emit("error")
            return
        self.opened.emit()
        reason = ""
        last_poll = 0.0
        while not self._stop:
            try:
                n = self.ser.in_waiting
                chunk = self.ser.read(n if n else 1)
                if chunk:
                    ts = time.time()
                    buf = self._coalesce(chunk, ts)
                    self.rx_bytes += len(buf)
                    self.data.emit(bytes(buf), ts)
                now = time.time()
                if now - last_poll > 0.25:
                    last_poll = now
                    self._poll_lines()
            except Exception as e:
                if not self._stop:
                    reason = "lost"
                    self.error.emit(_TF("Зв'язок з портом втрачено: {0}", e))
                break
        try:
            with self._lock:
                self.ser.close()
        except Exception:
            pass
        self.closed.emit(reason)

    def _coalesce(self, chunk, ts):
        """Дочитати безперервний «сплеск» одним шматком: на 115200+ байти йдуть по одному, і раніше кожен байт був
        окремим сигналом у GUI-потік (тисячі на секунду → затримки). Пауза в потоці > COALESCE_GAP завершує шматок,
        тож межі пакетів за паузою (вкладка «Пакети») не губляться."""
        buf = bytearray(chunk)
        last = ts
        while len(buf) < COALESCE_MAX and not self._stop:
            n = self.ser.in_waiting
            now = time.time()
            if n:
                buf += self.ser.read(n)
                last = now
            elif now - last > COALESCE_GAP or now - ts > COALESCE_SPAN:
                break
            else:
                time.sleep(0.0003)
        return buf

    def _poll_lines(self):
        try:
            st = {"CTS": self.ser.cts, "DSR": self.ser.dsr, "RI": self.ser.ri, "CD": self.ser.cd}
        except Exception:
            return
        if st != self._last_lines:
            self._last_lines = st
            self.lines_changed.emit(st)

    def write(self, payload: bytes):
        if not self.ser or not self.ser.is_open:
            raise IOError(_T("Порт не відкрито"))
        with self._lock:
            n = self.ser.write(payload)
            self.ser.flush()
        self.tx_bytes += n or 0
        return n

    def set_dtr(self, v):
        if self.ser and self.ser.is_open:
            self.ser.dtr = bool(v)

    def set_rts(self, v):
        if self.ser and self.ser.is_open:
            self.ser.rts = bool(v)

    def send_break(self, duration=0.25):
        if self.ser and self.ser.is_open:
            with self._lock:
                self.ser.send_break(duration)

    def pulse_reset(self, style="esp"):
        """Перезавантажити плату через лінії керування.
        esp: EN ← RTS (класична схема DevKit) — RTS=1 тримає в reset, DTR=0 → звичайний старт.
        arduino: короткий імпульс DTR."""
        if not self.ser or not self.ser.is_open:
            return
        if style == "arduino":
            self.ser.dtr = False
            time.sleep(0.05)
            self.ser.dtr = True
            time.sleep(0.05)
            self.ser.dtr = False
            return
        self.ser.dtr = False
        self.ser.rts = True
        time.sleep(0.12)
        self.ser.rts = False

    def stop(self):
        self._stop = True
