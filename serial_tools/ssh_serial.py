"""Serial-порт віддаленої машини через SSH: USB-UART, підключений до Raspberry Pi / іншої Linux-плати, працює в
Serial-моніторі так само, як локальний (термінал, графіки, пакети, протоколи, розшифровка збоїв, запис сесії).

На плату нічого не встановлюється: через SSH запускається `python3 -c <агент>` (remote_agent.py, лише stdlib),
який відкриває порт через termios і обмінюється з програмою кадрами по stdin/stdout каналу.

SshSerialWorker має той самий інтерфейс, що SerialWorker / NetWorker (сигнали data/error/opened/closed/lines_changed,
write(), set_dtr/rts, pulse_reset, send_break, port, params, ser)."""
from core.i18n import _T, _TF
import base64
import json
import os
import select
import shlex
import struct
import subprocess
import sys
import threading
import time
import zlib

from PyQt6.QtCore import QThread, pyqtSignal


def agent_source():
    base = getattr(sys, "_MEIPASS", None)
    path = os.path.join(base, "serial_tools", "remote_agent.py") if base else \
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "remote_agent.py")
    with open(path, encoding="utf-8") as f:
        return f.read()


def agent_command(*args, python="python3"):
    """Однорядкова команда для віддаленої оболонки: агент стиснутий і закодований, аргументи екрановано."""
    blob = base64.b64encode(zlib.compress(agent_source().encode(), 9)).decode()
    boot = f"import zlib,base64;exec(zlib.decompress(base64.b64decode('{blob}')))"
    return " ".join([python, "-c", shlex.quote(boot)] + [shlex.quote(str(a)) for a in args])


def ssh_url(profile, device):
    return f"ssh://{profile}{device if device.startswith('/') else '/' + device}"


def parse_ssh_url(url):
    """ssh://профіль/dev/ttyUSB0 → (профіль, /dev/ttyUSB0)."""
    rest = url[len("ssh://"):]
    i = rest.find("/")
    return (rest, "") if i < 0 else (rest[:i], rest[i:])


# ------------------------------------------------------------------ транспорт
class SshExec:
    """Команда на віддаленому хості (paramiko exec-канал)."""

    def __init__(self, profile_name):
        self.profile_name = profile_name
        self.client = None
        self.chan = None
        self.host = ""

    def start(self, command):
        from ssh import profiles_io
        from ssh.ssh_connect import connect
        profs = profiles_io.load_profiles()
        p = profs.get(self.profile_name)
        if not p:
            raise ConnectionError(_TF('SSH-профіль «{0}» не знайдено', self.profile_name))
        self.host = p.get("host", "")
        self.client = connect(p, profiles_io.resolve_jump(p, profs), timeout=10)
        tr = self.client.get_transport()
        tr.set_keepalive(10)
        self.chan = tr.open_session(timeout=10)
        self.chan.exec_command(command)

    def read(self, timeout):
        """bytes; b'' — канал закрито; None — нічого за timeout."""
        if self.chan.recv_ready():
            return self.chan.recv(65536)
        r, _, _ = select.select([self.chan], [], [], timeout)
        if r or self.chan.recv_ready() or self.chan.exit_status_ready():
            d = self.chan.recv(65536)
            return d
        return None

    def send(self, data):
        self.chan.sendall(data)

    def stderr(self):
        out = b""
        try:
            while self.chan.recv_stderr_ready():
                out += self.chan.recv_stderr(65536)
        except Exception:
            pass
        return out.decode(errors="replace")

    def exit_status(self):
        try:
            if self.chan.exit_status_ready():
                return self.chan.recv_exit_status()
        except Exception:
            pass
        return None

    def close(self):
        for o in (self.chan, self.client):
            try:
                if o is not None:
                    o.close()
            except Exception:
                pass


class LocalExec:
    """Та сама команда локально (тести й «SSH» на localhost без sshd)."""

    def __init__(self, _profile=""):
        self.proc = None
        self.host = "localhost"

    def start(self, command):
        self.proc = subprocess.Popen(["/bin/sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)

    def read(self, timeout):
        fd = self.proc.stdout.fileno()
        r, _, _ = select.select([fd], [], [], timeout)
        return os.read(fd, 65536) if r else None

    def send(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def stderr(self):
        fd = self.proc.stderr.fileno()
        out = b""
        while select.select([fd], [], [], 0)[0]:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            out += chunk
        return out.decode(errors="replace")

    def exit_status(self):
        return self.proc.poll()

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(2)
            except Exception:
                self.proc.kill()


TRANSPORTS = {"ssh": SshExec, "local": LocalExec}


# ------------------------------------------------------------------ підказки
def error_hint(code, msg, device="", host="", user="", users=None):
    users = ", ".join(users or [])
    base = f"{msg}" if msg else ""
    if code == "perm":
        return _TF('Немає доступу до {0} на {1}.\n\nДодайте користувача в групу dialout і перепідключіться по SSH:\n'
                   '    sudo usermod -aG dialout {2}', device, host, user or "$USER")
    if code == "busy":
        tip = _TF('Порт {0} на {1} зайнятий', device, host) + (f": {users}" if users else "") + "."
        if any(x in device for x in ("ttyAMA", "ttyS0", "serial0")):
            tip += _T("\n\nНа Raspberry Pi цей UART часто зайнятий консоллю входу: sudo raspi-config → Interface "
                      "Options → Serial Port → «login shell» — No, «hardware» — Yes; або sudo systemctl stop "
                      "serial-getty@ttyAMA0 (ttyS0).")
        else:
            tip += _T("\n\nЗакрийте на платі minicom / screen / picocom або сервіс, що читає порт.")
        return tip
    if code == "nofile":
        return _TF('Порт {0} не знайдено на {1} — пристрій відключено або змінилась назва. Оновіть список портів.',
                   device, host)
    if code == "config":
        return _TF('Не вдалося налаштувати порт {0}: {1}', device, base)
    if code == "python":
        return _TF('На {0} немає python3 — він потрібен, щоб відкрити порт через SSH.\n\n'
                   'Встановіть: sudo apt install python3 (OpenWrt: opkg install python3-light).', host)
    return base


def remote_failure(t, host):
    """Агент завершився без кадру E: python не знайдено, помилка оболонки тощо."""
    st = t.exit_status()
    err = t.stderr().strip()
    if st == 127 or "not found" in err.lower():
        return error_hint("python", "", host=host)
    return err or _TF('Віддалена команда завершилась (код {0})', st)


def connect_hint(e):
    t = str(e) or type(e).__name__
    low = t.lower()
    if "authentication" in low:
        return t + _T("\n\nПомилка авторизації SSH: перевірте пароль / ключ у профілі (розділ SSH & SFTP).")
    if isinstance(e, (TimeoutError, OSError)) and ("timed out" in low or "unreachable" in low or "refused" in low):
        return t + _T("\n\nПлата недоступна по SSH: перевірте IP, що вона увімкнена і в мережі.")
    return t


# ------------------------------------------------------------------ кадри
class FrameReader:
    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= 3:
            n = struct.unpack(">H", self.buf[1:3])[0]
            if len(self.buf) < 3 + n:
                break
            out.append((self.buf[:1], self.buf[3:3 + n]))
            self.buf = self.buf[3 + n:]
        return out


def frame(kind, payload=b""):
    if isinstance(payload, str):
        payload = payload.encode()
    return b"".join(kind + struct.pack(">H", len(payload[i:i + 65535])) + payload[i:i + 65535]
                    for i in range(0, max(1, len(payload)), 65535))


# ------------------------------------------------------------------ потоки
class SshSerialWorker(QThread):
    data = pyqtSignal(bytes, float)
    error = pyqtSignal(str)
    opened = pyqtSignal()
    closed = pyqtSignal(str)
    lines_changed = pyqtSignal(dict)
    note = pyqtSignal(str)

    def __init__(self, profile, device, baud, bytesize=8, parity="N", stopbits=1, flow="none", dtr=False,
                 rts=False, transport="ssh"):
        super().__init__()
        self.profile = profile
        self.device = device
        self.params = dict(port=ssh_url(profile, device), baud=baud, bytesize=bytesize, parity=parity,
                           stopbits=stopbits, flow=flow, ssh=profile, device=device)
        self.init_dtr, self.init_rts = dtr, rts
        self.transport = transport
        self.t = None
        self.ser = None
        self.host = ""
        self._stop = False
        self._lock = threading.Lock()
        self.rx_bytes = self.tx_bytes = 0

    @property
    def port(self):
        return self.params["port"]

    def describe(self):
        return f"{self.profile}:{self.device} @ {self.params['baud']}"

    def run(self):
        p = self.params
        try:
            self.t = TRANSPORTS[self.transport](self.profile)
            self.t.start(agent_command("open", self.device, p["baud"], p["bytesize"], p["parity"], p["stopbits"],
                                       p["flow"], int(self.init_dtr), int(self.init_rts)))
            self.host = self.t.host
        except Exception as e:
            self.error.emit(connect_hint(e))
            self._finish("error")
            return
        reader = FrameReader()
        reason = ""
        deadline = time.time() + 20
        try:
            while not self._stop:
                chunk = self.t.read(0.1)
                if chunk is None:
                    if self.ser is None and time.time() > deadline:
                        self.error.emit(_TF('{0}: агент не відповів за 20 с', self.host))
                        reason = "error"
                        break
                    continue
                if chunk == b"":
                    if self.ser is None:
                        self.error.emit(remote_failure(self.t, self.host))
                        reason = "error"
                    else:
                        reason = "lost"
                        self.error.emit(_TF("SSH-з'єднання з {0} закрито", self.host))
                    break
                stop = None
                for kind, body in reader.feed(chunk):
                    if kind == b"D":
                        self.rx_bytes += len(body)
                        self.data.emit(body, time.time())
                    elif kind == b"L":
                        self.lines_changed.emit(json.loads(body))
                    elif kind == b"O":
                        self.ser = True
                        self.opened.emit()
                    elif kind == b"E":
                        info = json.loads(body)
                        code = info.get("code", "other")
                        if code == "lost":
                            stop = "lost"
                            self.error.emit(_TF("Зв'язок з портом {0} на {1} втрачено: {2}",
                                                self.device, self.host, info.get("msg")))
                        else:
                            stop = "error"
                            self.error.emit(error_hint(code, info.get("msg"), self.device, self.host,
                                                       self._user(), info.get("users")))
                if stop:
                    reason = stop
                    break
        except Exception as e:
            if not self._stop:
                reason = "lost" if self.ser else "error"
                self.error.emit(_TF("SSH-з'єднання втрачено: {0}", e))
        self._finish(reason)

    def _user(self):
        try:
            from ssh import profiles_io
            return (profiles_io.get_profile(self.profile) or {}).get("username", "")
        except Exception:
            return ""

    def _finish(self, reason):
        if self.t is not None:
            try:
                if self.ser:
                    with self._lock:
                        self.t.send(frame(b"Q"))
            except Exception:
                pass
            self.t.close()
        self.ser = None
        self.closed.emit(reason)

    # ------------------------------ запис / керування
    def _send(self, data):
        if not self.ser or self.t is None:
            raise IOError(_T("Порт не відкрито"))
        with self._lock:
            self.t.send(data)

    def write(self, payload: bytes):
        self._send(frame(b"D", payload))
        self.tx_bytes += len(payload)
        return len(payload)

    def _control(self, **cmd):
        try:
            self._send(frame(b"C", json.dumps(cmd)))
        except Exception:
            pass

    def set_dtr(self, v):
        self._control(dtr=bool(v))

    def set_rts(self, v):
        self._control(rts=bool(v))

    def send_break(self, duration=0.25):
        self._control(**{"break": duration})

    def pulse_reset(self, style="esp"):
        self._control(reset="arduino" if style == "arduino" else "esp")

    def stop(self):
        self._stop = True


class RemotePortLister(QThread):
    """Перелік послідовних портів на віддаленій машині."""
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, profile, transport="ssh"):
        super().__init__()
        self.profile = profile
        self.transport = transport

    def run(self):
        t = None
        try:
            t = TRANSPORTS[self.transport](self.profile)
            t.start(agent_command("list"))
            buf = b""
            end = time.time() + 20
            while time.time() < end:
                chunk = t.read(0.2)
                if chunk == b"":
                    break
                if chunk:
                    buf += chunk
            text = buf.decode(errors="replace").strip()
            if not text:
                self.failed.emit(remote_failure(t, t.host))
                return
            info = json.loads(text.splitlines()[-1])
            info["ssh_host"] = t.host
            self.done.emit(info)
        except Exception as e:
            self.failed.emit(connect_hint(e))
        finally:
            if t is not None:
                t.close()


def describe_port(p):
    """Підпис порту для списку: /dev/ttyUSB0 — CP210x [10C4:EA60] · by-id."""
    from .ports import FAMILY_ICON, identify
    chip, fam, _hint = identify(p.get("vid"), p.get("pid"))
    name = chip or p.get("product") or p.get("driver") or "UART"
    label = f"{FAMILY_ICON.get(fam, '🔌')} {p['device']} — {name}"
    if p.get("vid") is not None:
        label += f"  [{p['vid']:04X}:{(p.get('pid') or 0):04X}]"
    if not p.get("access", True):
        label += _T("  🔒 немає прав")
    if p.get("users"):
        label += _TF('  ⛔ зайнято: {0}', ", ".join(p["users"]))
    return label
