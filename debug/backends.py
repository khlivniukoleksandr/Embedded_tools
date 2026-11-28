"""Доступ до МК через SWD/JTAG: спільний інтерфейс для pyOCD (бібліотека, без системних утиліт) і OpenOCD (TCL-порт).
Також SimTarget — пам'ять у RAM для тестів."""
from core.i18n import _T, _TF
import re
import shutil
import socket
import subprocess
import threading
import time


class DebugError(Exception):
    pass


class Target:
    name = ""

    def connect(self):
        raise NotImplementedError

    def disconnect(self):
        pass

    def read(self, addr, size):
        raise NotImplementedError

    def write(self, addr, data):
        raise NotImplementedError

    def read32(self, addr):
        return int.from_bytes(self.read(addr, 4), "little")

    def write32(self, addr, value):
        self.write(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))

    def halt(self):
        pass

    def resume(self):
        pass

    def reset(self, halt=False):
        pass

    def state(self):
        return "?"

    def core_regs(self):
        return {}


# ------------------------------ pyOCD ------------------------------
def pyocd_probes():
    """→ [(unique_id, опис)]."""
    try:
        from pyocd.core.helpers import ConnectHelper
        return [(p.unique_id, f"{p.vendor_name} {p.product_name} ({p.unique_id})")
                for p in ConnectHelper.get_all_connected_probes(blocking=False, print_wait_message=False)]
    except Exception as e:     # libusb відсутній, немає прав тощо
        raise DebugError(_TF('pyOCD не може перелічити програматори: {0}', e)) from None


def pyocd_targets():
    try:
        from pyocd.target import TARGET
        return sorted(TARGET)
    except Exception:
        return []


class PyOcdTarget(Target):
    def __init__(self, unique_id, target="cortex_m", frequency=4_000_000, connect_mode="attach"):
        self.uid, self.target_name, self.freq, self.mode = unique_id, target, frequency, connect_mode
        self.session = None
        self.t = None
        self.lock = threading.RLock()
        self.name = f"pyOCD {target}"

    def connect(self):
        from pyocd.core.helpers import ConnectHelper
        try:
            self.session = ConnectHelper.session_with_chosen_probe(
                unique_id=self.uid or None, blocking=False, target_override=self.target_name or "cortex_m",
                options={"frequency": self.freq, "connect_mode": self.mode, "resume_on_disconnect": True,
                         "auto_unlock": False})
            if self.session is None:
                raise DebugError(_T("Програматор не знайдено"))
            self.session.open()
        except DebugError:
            raise
        except Exception as e:
            raise DebugError(_explain(str(e))) from None
        self.t = self.session.board.target

    def disconnect(self):
        with self.lock:
            if self.session:
                try:
                    self.session.close()
                except Exception:
                    pass
            self.session = self.t = None

    def read(self, addr, size):
        with self.lock:
            return bytes(self.t.read_memory_block8(addr, size))

    def write(self, addr, data):
        with self.lock:
            self.t.write_memory_block8(addr, list(data))

    def halt(self):
        with self.lock:
            self.t.halt()

    def resume(self):
        with self.lock:
            self.t.resume()

    def reset(self, halt=False):
        with self.lock:
            if halt:
                self.t.reset_and_halt()
            else:
                self.t.reset()

    def state(self):
        with self.lock:
            return self.t.get_state().name.lower()

    def core_regs(self):
        with self.lock:
            out = {}
            for r in ("pc", "sp", "lr", "xpsr"):
                try:
                    out[r] = self.t.read_core_register(r)
                except Exception:
                    pass
            return out


def _explain(msg):
    low = msg.lower()
    if "no available debug probes" in low or "no connected debug probes" in low:
        return _T("Програматор не знайдено. Підключіть ST-Link / CMSIS-DAP / J-Link і перевірте udev-правило " \
               "(сторінка «USB і доступ»)")
    if "access denied" in low or "permission" in low or "libusb_error_access" in low:
        return _T("Немає прав на USB-програматор — згенеруйте udev-правило на сторінці «USB і доступ»")
    if "no ack" in low or "fault ack" in low or "transfererror" in low:
        return _T("Немає відповіді від МК: перевірте SWDIO/SWCLK/GND, живлення плати, спробуйте режим under-reset " \
               "і нижчу частоту")
    return msg


# ------------------------------ OpenOCD ------------------------------
def openocd():
    return shutil.which("openocd")


class OpenOcdTarget(Target):
    """Підключення до OpenOCD через TCL-порт (6666). Якщо OpenOCD не запущено — запускає його з конфігами."""

    def __init__(self, host="127.0.0.1", port=6666, interface_cfg="", target_cfg="", extra=""):
        self.host, self.port = host, port
        self.interface_cfg, self.target_cfg, self.extra = interface_cfg, target_cfg, extra
        self.sock = None
        self.proc = None
        self.lock = threading.RLock()
        self.name = "OpenOCD"

    def _spawn(self):
        exe = openocd()
        if not exe:
            raise DebugError(_T("OpenOCD не встановлено: sudo apt install openocd"))
        if not (self.interface_cfg and self.target_cfg):
            raise DebugError(_T("OpenOCD не запущено — вкажіть interface і target конфіги, щоб запустити його"))
        cmd = [exe, "-f", self.interface_cfg, "-f", self.target_cfg, "-c", f"tcl_port {self.port}"]
        if self.extra:
            cmd += ["-c", self.extra]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(50):
            time.sleep(0.1)
            if self.proc.poll() is not None:
                raise DebugError(_T("OpenOCD завершився: ") + (self.proc.stdout.read() or "")[-600:])
            try:
                socket.create_connection((self.host, self.port), timeout=0.2).close()
                return
            except OSError:
                continue
        raise DebugError(_T("OpenOCD не відкрив TCL-порт"))

    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=2)
        except OSError:
            self._spawn()
            self.sock = socket.create_connection((self.host, self.port), timeout=2)
        self.sock.settimeout(10)
        self.cmd("version")

    def disconnect(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        if self.proc:
            self.proc.terminate()
            self.proc = None

    def cmd(self, line):
        with self.lock:
            self.sock.sendall(line.encode() + b"\x1a")
            buf = b""
            while not buf.endswith(b"\x1a"):
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise DebugError(_T("OpenOCD закрив з'єднання"))
                buf += chunk
            return buf[:-1].decode(errors="replace").strip()

    def read(self, addr, size):
        out = self.cmd(f"read_memory 0x{addr:x} 8 {size}")
        vals = re.findall(r"0x[0-9a-fA-F]+", out)
        if len(vals) != size:
            raise DebugError(f"OpenOCD: {out[:200]}")
        return bytes(int(v, 16) for v in vals)

    def write(self, addr, data):
        out = self.cmd(f"write_memory 0x{addr:x} 8 {{{' '.join(hex(b) for b in data)}}}")
        if out:
            raise DebugError(f"OpenOCD: {out[:200]}")

    def halt(self):
        self.cmd("halt")

    def resume(self):
        self.cmd("resume")

    def reset(self, halt=False):
        self.cmd("reset halt" if halt else "reset run")

    def state(self):
        out = self.cmd("[target current] curstate")
        return out or "?"

    def core_regs(self):
        out = {}
        for r in ("pc", "sp", "lr", "xPSR"):
            m = re.search(r"0x[0-9a-fA-F]+", self.cmd(f"reg {r}"))
            if m:
                out[r.lower()] = int(m.group(0), 16)
        return out


# ------------------------------ симулятор ------------------------------
class SimTarget(Target):
    """Пам'ять у RAM: регіони {base: bytearray}. Для тестів RTT/змінних без заліза."""

    def __init__(self, regions):
        self.regions = regions
        self.name = "sim"
        self.lock = threading.Lock()

    def connect(self):
        pass

    def _find(self, addr, size):
        for base, mem in self.regions.items():
            if base <= addr and addr + size <= base + len(mem):
                return mem, addr - base
        raise DebugError(_TF("Адреса 0x{0:08X} поза пам'яттю", addr))

    def read(self, addr, size):
        with self.lock:
            mem, off = self._find(addr, size)
            return bytes(mem[off:off + size])

    def write(self, addr, data):
        with self.lock:
            mem, off = self._find(addr, len(data))
            mem[off:off + len(data)] = data

    def state(self):
        return "running"
