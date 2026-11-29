"""Мінімальний клієнт ADB без утиліти adb: протокол поверх TCP (adbd на платі слухає 5555, зокрема на
USB-мережі RNDIS у Luckfox Pico). Команди оболонки, потоковий shell, передача файлів (sync SEND/RECV).

Автентифікацію RSA (AUTH) не реалізовано: adbd на Luckfox / Buildroot-образах її не вимагає. Якщо плата
попросить AUTH — повертаємо зрозумілу помилку."""
from core.i18n import _T, _TF
import socket
import struct
import threading
import time

VERSION = 0x01000000
MAXDATA = 256 * 1024
RC_MARK = "__EDT_RC="


def _cmd(name):
    return struct.unpack("<I", name)[0]


class AdbError(Exception):
    pass


class AdbClient:
    """Одне TCP-з'єднання з adbd; кілька послідовних потоків (shell, sync) поверх нього."""

    def __init__(self, host, port=5555, timeout=6.0):
        self.host, self.port, self.timeout = host, int(port), timeout
        self.sock = None
        self.banner = ""
        self.max_data = 4096
        self._local_id = 0
        self._lock = threading.Lock()

    # ------------------------------ транспорт
    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise AdbError(_TF('Немає з\'єднання з ADB {0}:{1} — {2}', self.host, self.port, e)) from e
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._send(b"CNXN", VERSION, MAXDATA, b"host::\0")
        cmd, a0, a1, data = self._recv()
        if cmd == b"AUTH":
            self.close()
            raise AdbError(_T("Плата вимагає ADB-авторизацію (RSA-ключ). Підключіться по SSH або вимкніть "
                              "авторизацію adbd."))
        if cmd != b"CNXN":
            self.close()
            raise AdbError(_TF('Неочікувана відповідь ADB: {0}', cmd))
        self.max_data = min(a1 or 4096, MAXDATA)
        self.banner = data.rstrip(b"\0").decode(errors="replace")
        return self

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def __enter__(self):
        return self.connect() if self.sock is None else self

    def __exit__(self, *a):
        self.close()

    def _send(self, cmd, a0, a1, data=b""):
        c = _cmd(cmd)
        hdr = struct.pack("<6I", c, a0, a1, len(data), sum(data) & 0xFFFFFFFF, c ^ 0xFFFFFFFF)
        self.sock.sendall(hdr + data)

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise AdbError(_T("ADB-з'єднання закрито платою"))
            buf += chunk
        return buf

    def _recv(self):
        cmd, a0, a1, n, _crc, _magic = struct.unpack("<6I", self._recv_exact(24))
        data = self._recv_exact(n) if n else b""
        return struct.pack("<I", cmd), a0, a1, data

    # ------------------------------ потоки
    def open(self, service):
        """→ AdbStream. service: 'shell:cmd', 'sync:', 'reboot:loader' …"""
        with self._lock:
            self._local_id += 1
            lid = self._local_id
        self._send(b"OPEN", lid, 0, service.encode() + b"\0")
        while True:
            cmd, a0, a1, data = self._recv()
            if cmd == b"OKAY" and a1 == lid:
                return AdbStream(self, lid, a0)
            if cmd == b"CLSE" and a1 == lid:
                raise AdbError(_TF('Плата відхилила запит ADB «{0}»', service.split(":")[0]))

    def shell(self, command, timeout=30.0):
        """Виконати команду; → (вивід str, код завершення). Код — через маркер у кінці (старі adbd без shell v2)."""
        # підоболонка: exit у команді не обірве маркер коду; перенос рядка — для коментаря в кінці команди
        s = self.open(f"shell:( {command}\n); echo {RC_MARK}$?")
        out = s.read_all(timeout).decode(errors="replace")
        code = None
        i = out.rfind(RC_MARK)
        if i >= 0:
            try:
                code = int(out[i + len(RC_MARK):].strip().split()[0])
            except (ValueError, IndexError):
                pass
            out = out[:i]
        return out.replace("\r\n", "\n"), code

    def run(self, command, timeout=30.0):
        """Як shell(), але ненульовий код — виняток з виводом."""
        out, code = self.shell(command, timeout)
        if code not in (0, None):
            raise AdbError(out.strip() or _TF('Команда завершилась з кодом {0}', code))
        return out

    # ------------------------------ файли (sync)
    def push(self, data, path, mode=0o644):
        s = self.open("sync:")
        spec = f"{path},{mode}".encode()
        payload = b"SEND" + struct.pack("<I", len(spec)) + spec
        for i in range(0, len(data), 64 * 1024):
            part = data[i:i + 64 * 1024]
            payload += b"DATA" + struct.pack("<I", len(part)) + part
        payload += b"DONE" + struct.pack("<I", int(time.time()))
        s.write(payload)
        resp = s.read_exact(8)
        if resp[:4] != b"OKAY":
            n = struct.unpack("<I", resp[4:8])[0]
            msg = s.read_exact(n).decode(errors="replace") if resp[:4] == b"FAIL" else resp.decode(errors="replace")
            s.close()
            raise AdbError(_TF('Не вдалося записати {0}: {1}', path, msg))
        s.write(b"QUIT" + struct.pack("<I", 0))
        s.close()

    def pull(self, path):
        s = self.open("sync:")
        p = path.encode()
        s.write(b"RECV" + struct.pack("<I", len(p)) + p)
        out = b""
        while True:
            hdr = s.read_exact(8)
            tag, n = hdr[:4], struct.unpack("<I", hdr[4:])[0]
            if tag == b"DATA":
                out += s.read_exact(n)
            elif tag == b"DONE":
                break
            else:
                msg = s.read_exact(n).decode(errors="replace") if tag == b"FAIL" else tag.decode(errors="replace")
                s.close()
                raise AdbError(_TF('Не вдалося прочитати {0}: {1}', path, msg))
        s.write(b"QUIT" + struct.pack("<I", 0))
        s.close()
        return out


class AdbStream:
    def __init__(self, client, local_id, remote_id):
        self.c = client
        self.lid, self.rid = local_id, remote_id
        self.buf = b""
        self.closed = False

    def write(self, data):
        mx = max(1024, self.c.max_data)
        for i in range(0, len(data), mx):
            self.c._send(b"WRTE", self.lid, self.rid, data[i:i + mx])
            self._wait_okay()

    def _wait_okay(self):
        while True:
            cmd, a0, a1, data = self.c._recv()
            if a1 != self.lid:
                continue
            if cmd == b"OKAY":
                return
            if cmd == b"WRTE":
                self.buf += data
                self.c._send(b"OKAY", self.lid, self.rid)
            elif cmd == b"CLSE":
                self._closed_by_remote()
                return

    def read_some(self, timeout=None):
        """Наступний шматок даних; b'' — потік закрито; None — тайм-аут."""
        if self.buf:
            d, self.buf = self.buf, b""
            return d
        return self._recv_socket(timeout)

    def _recv_socket(self, timeout):
        if self.closed:
            return b""
        self.c.sock.settimeout(timeout)
        try:
            while True:
                cmd, a0, a1, data = self.c._recv()
                if a1 != self.lid:
                    continue
                if cmd == b"WRTE":
                    self.c._send(b"OKAY", self.lid, self.rid)
                    return data
                if cmd == b"CLSE":
                    self._closed_by_remote()
                    return b""
        except socket.timeout:
            return None
        finally:
            if self.c.sock:
                self.c.sock.settimeout(self.c.timeout)

    def read_exact(self, n, timeout=15.0):
        end = time.time() + timeout
        while len(self.buf) < n:
            if self.closed or time.time() > end:
                raise AdbError(_T("ADB: потік закрито раніше, ніж очікувалось"))
            d = self._recv_socket(max(0.1, end - time.time()))
            if d:
                self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def read_all(self, timeout=30.0):
        out = b""
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                raise AdbError(_TF('Команда не завершилась за {0:.0f} с', timeout))
            d = self.read_some(left)
            if d == b"":
                return out
            if d:
                out += d

    def _closed_by_remote(self):
        """Плата закрила потік — підтверджуємо своїм CLSE, як вимагає протокол."""
        if not self.closed:
            self.closed = True
            try:
                self.c._send(b"CLSE", self.lid, self.rid)
            except OSError:
                pass

    def close(self):
        if not self.closed:
            try:
                self.c._send(b"CLSE", self.lid, self.rid)
            except OSError:
                pass
            self.closed = True


def quick(host, command, timeout=30.0, port=5555):
    """Одна команда в окремому з'єднанні → (вивід, код)."""
    with AdbClient(host, port) as c:
        return c.shell(command, timeout)
