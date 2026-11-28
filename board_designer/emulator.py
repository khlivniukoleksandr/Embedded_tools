"""Запуск прошивки в емуляторі без плати.

  • ESP32 / ESP32-S3 — QEMU від Espressif (qemu-system-xtensa), ESP32-C3 — qemu-system-riscv32;
  • STM32 (F1 Blue Pill, F4 Black Pill / F405) — Renode (Antmicro).

UART-и емулятора виводяться на локальні TCP-порти (термінал панелі або Serial-монітор), а через монітор
емулятора періодично читаються регістри виходів GPIO — стан пінів показується на схемі.
Емулятори можна завантажити кнопкою (релізи GitHub) або вказати шлях до вже встановлених."""
from core.i18n import _T, _TF
import glob
import os
import platform
import re
import shutil
import socket
import struct
import sys
import tarfile
import tempfile
import time
import zipfile

from PyQt6.QtCore import QObject, QProcess, QThread, QTimer, pyqtSignal

from core.app_paths import data_file
from core.app_settings import settings

# ------------------------------ які емулятори для яких плат ------------------------------
TOOLS = {
    "qemu-xtensa": {"title": _T("QEMU (Espressif) для ESP32 / ESP32-S3"), "exe": "qemu-system-xtensa",
                    "repo": "espressif/qemu", "asset": "qemu-xtensa-softmmu"},
    "qemu-riscv32": {"title": _T("QEMU (Espressif) для ESP32-C3"), "exe": "qemu-system-riscv32",
                     "repo": "espressif/qemu", "asset": "qemu-riscv32-softmmu"},
    "renode": {"title": _T("Renode для STM32"), "exe": "renode", "repo": "renode/renode", "asset": "renode"},
}
# сімейство → (інструмент, машина/платформа, адреси GPIO OUT)
TARGETS = {
    "esp32": ("qemu-xtensa", "esp32"),
    "esp32s3": ("qemu-xtensa", "esp32s3"),
    "esp32c3": ("qemu-riscv32", "esp32c3"),
    "stm32": ("renode", None),
}
ESP_GPIO_OUT = {"esp32": [(0x3FF44004, 0), (0x3FF44010, 32)], "esp32s3": [(0x60004004, 0), (0x60004010, 32)],
                "esp32c3": [(0x60004004, 0)]}
STM_GPIO = {  # платформа → (repl, база порту A, крок, зсув ODR, зсув IDR)
    "f1": ("platforms/cpus/stm32f103.repl", 0x40010800, 0x400, 0x0C, 0x08),
    "f4": ("platforms/cpus/stm32f4.repl", 0x40020000, 0x400, 0x14, 0x10),
}


def stm_series(part):
    s = (part.get("id", "") + " " + part.get("name", "")).lower()
    return "f1" if ("f103" in s or "bluepill" in s or "blue pill" in s or "f10" in s) else "f4"


def target_for(part):
    fam = (part or {}).get("family", "")
    return TARGETS.get(fam)


def unsupported_reason(part):
    fam = (part or {}).get("family", "")
    if fam in TARGETS:
        return ""
    return {"esp8266": _T("ESP8266 — емулятора з підтримкою Arduino/SDK немає."),
            "avr": _T("AVR (Arduino Uno/Nano) — підтримка через simavr не реалізована."),
            "rp2040": _T("RP2040 — Renode підтримує частково; поки не реалізовано.")}.get(
        fam, _T("Додайте в проєкт плату ESP32 / ESP32-S3 / ESP32-C3 або STM32 (Blue Pill, Black Pill)."))


# ------------------------------ пошук емуляторів ------------------------------
def emu_dir():
    d = data_file("emulators")
    os.makedirs(d, exist_ok=True)
    return d


def find_tool(name):
    """→ шлях до виконуваного файлу або ''."""
    custom = (settings.get("emu_paths") or {}).get(name)
    if custom and os.path.isfile(custom):
        return custom
    exe = TOOLS[name]["exe"] + (".exe" if os.name == "nt" else "")
    pats = [os.path.join(emu_dir(), name, "**", exe)]
    home = os.path.expanduser("~")
    if name.startswith("qemu"):
        pats += [os.path.join(home, ".espressif", "tools", name, "*", "qemu", "bin", exe)]
    else:
        pats += ["/opt/renode*/renode", os.path.join(home, "renode*", "renode"),
                 r"C:\Program Files\Renode\bin\Renode.exe", r"C:\Program Files\Renode\Renode.exe"]
    for p in pats:
        hits = sorted(glob.glob(p, recursive=True))
        if hits:
            return hits[-1]
    w = shutil.which(TOOLS[name]["exe"])
    return w or ""


def _asset_match(name, tool):
    n = name.lower()
    sysname = platform.system()
    arm = platform.machine().lower() in ("aarch64", "arm64")
    if tool.startswith("qemu"):
        if not n.startswith(TOOLS[tool]["asset"]):
            return False
        if sysname == "Windows":
            return "w64-mingw32" in n
        if sysname == "Darwin":
            return "apple-darwin" in n and (("aarch64" in n) == arm)
        return "linux-gnu" in n and (("aarch64" in n) == arm)
    if sysname == "Windows":
        return n.endswith("windows-portable.zip")
    if sysname == "Darwin":
        return False
    return n.endswith("linux-arm64-portable.tar.gz") if arm else n.endswith("linux-portable.tar.gz") and "arm64" not in n


class Installer(QThread):
    """Завантаження і розпакування емулятора з релізів GitHub."""
    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(str, str)       # шлях до exe, помилка

    def __init__(self, tool):
        super().__init__()
        self.tool = tool
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        import json
        import urllib.request
        t = TOOLS[self.tool]
        try:
            self.progress.emit(0, 0, _T("Пошук останнього релізу…"))
            req = urllib.request.Request(f"https://api.github.com/repos/{t['repo']}/releases/latest",
                                         headers={"User-Agent": "dev-toolkit", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                rel = json.load(r)
            asset = next((a for a in rel.get("assets", []) if _asset_match(a["name"], self.tool)), None)
            if not asset:
                self.done.emit("", _TF('Для цієї системи ({0} {1}) готового архіву немає — встановіть вручну і вкажіть шлях.', platform.system(), platform.machine()))
                return
            dest_dir = os.path.join(emu_dir(), self.tool)
            os.makedirs(dest_dir, exist_ok=True)
            arch = os.path.join(dest_dir, asset["name"])
            with urllib.request.urlopen(urllib.request.Request(asset["browser_download_url"],
                                                               headers={"User-Agent": "dev-toolkit"}), timeout=60) as r, \
                    open(arch + ".part", "wb") as f:
                total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
                got = 0
                while True:
                    if self._stop:
                        raise RuntimeError(_T("скасовано"))
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    self.progress.emit(got, total, _TF('Завантаження {0} ({1})…', asset['name'], rel.get('tag_name', '')))
            os.replace(arch + ".part", arch)
            self.progress.emit(0, 0, _T("Розпакування…"))
            if arch.endswith(".zip"):
                with zipfile.ZipFile(arch) as z:
                    z.extractall(dest_dir)
            else:
                with tarfile.open(arch) as tf:
                    try:
                        tf.extractall(dest_dir, filter="data")
                    except TypeError:
                        tf.extractall(dest_dir)
            os.remove(arch)
            exe = find_tool(self.tool)
            if exe and os.name != "nt":
                os.chmod(exe, os.stat(exe).st_mode | 0o111)
            self.done.emit(exe, "" if exe else _T("Архів розпаковано, але виконуваний файл не знайдено"))
        except Exception as e:
            self.done.emit("", f"{type(e).__name__}: {e}")


# ------------------------------ підготовка прошивки ------------------------------
FLASH_SIZES = {0x00: 1, 0x10: 2, 0x20: 4, 0x30: 8, 0x40: 16}


def esp_image(path, chip, log):
    """Файл / папка збірки → повний образ flash (bootloader + partitions + app). → шлях до образу."""
    from firmware.esp32 import import_build_dir
    rows = []
    if os.path.isdir(path):
        rows, _fs, _c = import_build_dir(path, chip)
    elif path.lower().endswith(".elf"):
        d = os.path.dirname(path)
        rows, _fs, _c = import_build_dir(d, chip)
    else:
        with open(path, "rb") as f:
            head = f.read(0x8020)
        if len(head) > 0x8010 and head[0x8000:0x8002] == b"\xaa\x50":
            log(_TF('Схоже на повний образ flash (є таблиця розділів @0x8000): {0}', os.path.basename(path)))
            rows = [(0, path)]
        else:
            rows, _fs, _c = import_build_dir(os.path.dirname(path), chip)
            if not any(os.path.abspath(p) == os.path.abspath(path) for _, p in rows):
                rows = [r for r in rows if r[0] < 0x10000] + [(0x10000, path)]
    if not rows:
        raise RuntimeError(_T("Не знайдено файлів прошивки (bootloader.bin, partitions.bin, firmware.bin). Вкажіть папку "
                           "збірки: .pio/build/<env>, build/ (ESP-IDF) або папку експорту Arduino."))
    boot_off = 0x0 if chip in ("esp32c3", "esp32s3") else 0x1000
    names = {off: os.path.basename(p) for off, p in rows}
    if not any(off == boot_off or off == 0 for off, _ in rows):
        raise RuntimeError(_TF('Немає bootloader.bin (@0x{0:X}). Знайдено: ', boot_off) +
                           ", ".join(f"0x{o:X} {n}" for o, n in sorted(names.items())))
    size_mb = 4
    for off, p in rows:
        if off in (boot_off, 0):
            with open(p, "rb") as f:
                h = f.read(4)
            if len(h) == 4 and h[0] == 0xE9:
                size_mb = FLASH_SIZES.get(h[3] & 0xF0, 4)
    size_mb = max(2, min(16, size_mb))
    img = bytearray(b"\xff" * (size_mb * 1024 * 1024))
    for off, p in sorted(rows):
        with open(p, "rb") as f:
            d = f.read()
        if off + len(d) > len(img):
            raise RuntimeError(_TF('{0} @0x{1:X} не вміщується у {2} МБ flash', os.path.basename(p), off, size_mb))
        img[off:off + len(d)] = d
        log(_TF('  0x{0:06X}  {1}  ({2} Б)', off, os.path.basename(p), len(d)))
    out = os.path.join(tempfile.gettempdir(), f"devtoolkit_{chip}_flash.bin")
    with open(out, "wb") as f:
        f.write(img)
    log(_TF('Образ flash {0} МБ: {1}', size_mb, out))
    return out


def stm_load_cmd(path):
    p = path.replace("\\", "/")
    low = path.lower()
    if os.path.isdir(path):
        elfs = sorted(glob.glob(os.path.join(path, "*.elf")) + glob.glob(os.path.join(path, "**", "*.elf"), recursive=True),
                      key=os.path.getmtime)
        if not elfs:
            raise RuntimeError(_T("У папці немає .elf"))
        return stm_load_cmd(elfs[-1])
    if low.endswith((".elf", ".axf", ".out")):
        return [f"sysbus LoadELF @{p}"]
    if low.endswith(".hex"):
        return [f"sysbus LoadHEX @{p}"]
    with open(path, "rb") as f:
        sp, rv = struct.unpack("<II", f.read(8))
    return [f"sysbus LoadBinary @{p} 0x08000000", "cpu VectorTableOffset 0x08000000",
            f"cpu SP 0x{sp:08X}", f"cpu PC 0x{rv & ~1:08X}"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ------------------------------ сесія емуляції ------------------------------
class _UartReader(QThread):
    data = pyqtSignal(int, bytes)

    def __init__(self, idx, port):
        super().__init__()
        self.idx = idx
        self.port = port
        self.sock = None
        self._stop = False

    def run(self):
        for _ in range(100):
            if self._stop:
                return
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        if not self.sock:
            return
        self.sock.settimeout(0.3)
        while not self._stop:
            try:
                d = self.sock.recv(4096)
                if not d:
                    break
                d = _strip_telnet(d)
                if d:
                    self.data.emit(self.idx, d)
            except socket.timeout:
                continue
            except OSError:
                break
        try:
            self.sock.close()
        except OSError:
            pass
        self.sock = None

    def write(self, data):
        if self.sock:
            try:
                self.sock.sendall(data)
            except OSError:
                pass

    def stop(self):
        self._stop = True


def _strip_telnet(d):
    if b"\xff" not in d:
        return d
    out = bytearray()
    i = 0
    while i < len(d):
        if d[i] == 0xFF and i + 1 < len(d):
            if d[i + 1] in (0xFB, 0xFC, 0xFD, 0xFE):
                i += 3
                continue
            if d[i + 1] == 0xFF:
                out.append(0xFF)
                i += 2
                continue
            i += 2
            continue
        out.append(d[i])
        i += 1
    return bytes(out)


class _Monitor(QThread):
    """Опитування GPIO через монітор емулятора (HMP у QEMU, telnet-монітор Renode)."""
    levels = pyqtSignal(dict)        # {"PA5": 1, 2: 0, …}
    note = pyqtSignal(str)

    def __init__(self, kind, port, cfg):
        super().__init__()
        self.kind = kind
        self.port = port
        self.cfg = cfg
        self._stop = False
        self.cmds = []
        self.sock = None

    def stop(self):
        self._stop = True

    def send(self, cmd):
        self.cmds.append(cmd)

    def _ask(self, cmd, prompt):
        self.sock.sendall(cmd.encode() + b"\n")
        buf = b""
        end = time.time() + 2
        while time.time() < end:
            try:
                d = self.sock.recv(4096)
            except socket.timeout:
                continue
            if not d:
                raise OSError(_T("монітор закрився"))
            buf += _strip_telnet(d)
            if prompt in buf[-40:]:
                break
        return re.sub(rb"\x1b\[[0-9;]*[A-Za-z]", b"", buf).decode("utf-8", "replace")

    def run(self):
        prompt = b"(qemu)" if self.kind == "qemu" else b")"
        for _ in range(150):
            if self._stop:
                return
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        if not self.sock:
            self.note.emit(_T("Монітор емулятора недоступний — стан GPIO не відображається"))
            return
        self.sock.settimeout(0.3)
        time.sleep(0.5)
        try:
            self.sock.recv(65536)
        except OSError:
            pass
        while not self._stop:
            try:
                while self.cmds:
                    self._ask(self.cmds.pop(0), prompt)
                lv = {}
                if self.kind == "qemu":
                    for addr, base in self.cfg["out"]:
                        txt = self._ask(f"xp /1wx 0x{addr:08x}", prompt)
                        m = re.search(r"[0-9a-fA-F]{8,16}:\s*0x([0-9a-fA-F]+)", txt)
                        if m:
                            v = int(m.group(1), 16)
                            for b in range(32):
                                lv[base + b] = (v >> b) & 1
                else:
                    base, step, odr = self.cfg["base"], self.cfg["step"], self.cfg["odr"]
                    for k, port in enumerate("ABCDE"):
                        txt = self._ask(f"sysbus ReadDoubleWord 0x{base + k * step + odr:08X}", prompt)
                        hx = re.findall(r"0x([0-9A-Fa-f]+)", txt.split("ReadDoubleWord", 1)[-1])
                        if hx:
                            v = int(hx[-1], 16)
                            for b in range(16):
                                lv[f"P{port}{b}"] = (v >> b) & 1
                if lv:
                    self.levels.emit(lv)
            except OSError:
                break
            time.sleep(0.15)
        try:
            self.sock.close()
        except OSError:
            pass


class EmuSession(QObject):
    """Один запуск: процес емулятора + читачі UART + опитування GPIO."""
    uart = pyqtSignal(int, bytes)
    log = pyqtSignal(str, str)
    levels = pyqtSignal(dict)
    state = pyqtSignal(str)          # starting / running / stopped / error

    def __init__(self, part, firmware, parent=None):
        super().__init__(parent)
        self.part = part
        self.firmware = firmware
        self.proc = None
        self.readers = []
        self.mon = None
        self.uart_ports = []
        self.kind = ""
        self.workdir = tempfile.mkdtemp(prefix="devtoolkit_emu_")

    def _l(self, t, k="dim"):
        self.log.emit(t, k)

    def start(self):
        tgt = target_for(self.part)
        if not tgt:
            raise RuntimeError(unsupported_reason(self.part))
        tool, machine = tgt
        exe = find_tool(tool)
        if not exe:
            raise RuntimeError(_TF('Не знайдено {0}. Натисніть «⬇ Встановити емулятор» або вкажіть шлях.', TOOLS[tool]['title']))
        if not self.firmware or not os.path.exists(self.firmware):
            raise RuntimeError(_T("Вкажіть файл або папку прошивки."))
        self.uart_ports = [free_port() for _ in range(3)]
        mport = free_port()
        fam = self.part.get("family")
        if tool.startswith("qemu"):
            self.kind = "qemu"
            img = esp_image(self.firmware, fam, lambda t: self._l(t))
            args = ["-nographic", "-machine", machine, "-drive", f"file={img},if=mtd,format=raw"]
            if fam == "esp32c3":
                args = ["-icount", "3"] + args
            for p in self.uart_ports:
                args += ["-serial", f"tcp:127.0.0.1:{p},server=on,wait=off"]
            args += ["-monitor", f"tcp:127.0.0.1:{mport},server=on,wait=off", "-nic", "user,model=open_eth"]
            if fam == "esp32":
                args += ["-global", "driver=timer.esp32.timg,property=wdt_disable,value=true"]
            cfg = {"out": ESP_GPIO_OUT.get(fam, [])}
        else:
            self.kind = "renode"
            ser = stm_series(self.part)
            repl, base, step, odr, _idr = STM_GPIO[ser]
            lines = ['mach create "board"', f"machine LoadPlatformDescription @{repl}"]
            for k, p in enumerate(self.uart_ports):
                lines += [f'emulation CreateServerSocketTerminal {p} "uart{k + 1}" false',
                          f"connector Connect sysbus.usart{k + 1} uart{k + 1}"]
            lines += stm_load_cmd(self.firmware)
            lines += ["start"]
            script = os.path.join(self.workdir, "board.resc")
            with open(script, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self._l(_T("Скрипт Renode:\n  ") + "\n  ".join(lines))
            args = ["--disable-gui", "-P", str(mport), script]
            cfg = {"base": base, "step": step, "odr": odr, "series": ser}
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.setWorkingDirectory(os.path.dirname(exe) if self.kind == "renode" else self.workdir)
        self.proc.readyReadStandardOutput.connect(self._out)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(lambda e: self._l(_TF('Помилка процесу: {0}', e), "err"))
        self._l(f"▶ {os.path.basename(exe)} " + " ".join(args), "info")
        self.state.emit("starting")
        self.proc.start(exe, args)
        if not self.proc.waitForStarted(5000):
            raise RuntimeError(_TF('Емулятор не запустився: {0}', self.proc.errorString()))
        self.state.emit("running")
        for k, p in enumerate(self.uart_ports):
            r = _UartReader(k, p)
            r.data.connect(self.uart)
            r.start()
            self.readers.append(r)
        self.mon = _Monitor(self.kind, mport, cfg)
        self.mon.levels.connect(self.levels)
        self.mon.note.connect(lambda t: self._l(t, "warn"))
        QTimer.singleShot(1500 if self.kind == "qemu" else 4000, self.mon.start)

    def _out(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for ln in txt.splitlines():
            if not ln.strip():
                continue
            kind = "err" if re.search(r"error|cannot|failed|не вдалося", ln, re.I) else "dim"
            if "error while loading shared libraries" in ln:
                ln += (_T("\n   → встановіть бібліотеки: sudo apt install libgcrypt20 libglib2.0-0 libpixman-1-0 "
                       "libsdl2-2.0-0 libslirp0"))
            self._l(ln, kind)

    def _finished(self, code, _status):
        self._l(_TF('Емулятор завершився (код {0})', code), "warn" if code else "dim")
        self._stop_threads()
        self.state.emit("stopped")

    def write_uart(self, idx, data):
        if 0 <= idx < len(self.readers):
            self.readers[idx].write(data)

    def detach_uart(self, idx):
        """Звільнити TCP-порт UART (щоб підключився Serial-монітор)."""
        if 0 <= idx < len(self.readers):
            r = self.readers[idx]
            r.stop()
            r.wait(1000)

    def set_input(self, pin, level):
        """Подати рівень на вхід (лише Renode: gpioPortX OnGPIO n true/false)."""
        if self.kind == "renode" and self.mon and isinstance(pin, str) and re.match(r"^P[A-K]\d+$", pin):
            self.mon.send(f"sysbus.gpioPort{pin[1]} OnGPIO {int(pin[2:])} {'true' if level else 'false'}")
            return True
        return False

    def _stop_threads(self):
        for r in self.readers:
            r.stop()
        if self.mon:
            self.mon.stop()
        for r in self.readers:
            r.wait(1000)
        if self.mon:
            self.mon.wait(1500)
        self.readers = []
        self.mon = None

    def stop(self):
        self._stop_threads()
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            if self.kind == "renode":
                self.proc.terminate()
                if not self.proc.waitForFinished(2500):
                    self.proc.kill()
            else:
                self.proc.kill()
            self.proc.waitForFinished(2000)


_ = sys
