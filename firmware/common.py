"""Спільне для прошивальників: фоновий потік з логом/прогресом, вибір порту, Intel HEX, пошук утиліт."""
from core.i18n import _T, _TF
import os
import shutil
import subprocess
import sys
import threading

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import EditableComboBox, ToolButton, FluentIcon as FIF

from serial_tools.ports import FAMILY_ICON, PortRegistry, PortWatcher


class Cancelled(Exception):
    pass


class FirmwareJob(QThread):
    """Запуск довгої операції у фоні. fn(job) може викликати job.log(), job.progress(), job.check_cancel()."""
    line = pyqtSignal(str, str)          # текст, kind
    progress_changed = pyqtSignal(int, str)   # 0..100 (-1 = невизначено), підпис
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn, title=""):
        super().__init__()
        self.fn = fn
        self.title = title
        self._cancel = threading.Event()

    def log(self, text, kind="rx"):
        self.line.emit(str(text), kind)

    def progress(self, pct, label=""):
        self.progress_changed.emit(int(pct), label)

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    def run(self):
        try:
            res = self.fn(self)
            self.finished_ok.emit(res)
        except Cancelled:
            self.failed.emit(_T("Скасовано"))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}" if not str(e) else str(e))


class PortPicker(QWidget):
    """Комбо з портами + кнопка оновлення; підсвічує порти потрібної родини (esp / stm32) першими."""

    def __init__(self, family=None, parent=None):
        super().__init__(parent)
        self.family = family
        self.watcher = PortWatcher.instance()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.combo = EditableComboBox()
        self.combo.setPlaceholderText(_T("/dev/ttyUSB0 або COM3"))
        self.combo.setMinimumWidth(300)
        lay.addWidget(self.combo, 1)
        b = ToolButton(FIF.SYNC)
        b.setToolTip(_T("Оновити список портів"))
        b.clicked.connect(self.watcher.poll)
        lay.addWidget(b)
        self.watcher.changed.connect(self._fill)
        self._fill(self.watcher.ports)

    def _fill(self, ports):
        cur = self.port()
        ports = sorted(ports, key=lambda p: (p.family != self.family, not p.is_usb, p.device))
        self.combo.blockSignals(True)
        self.combo.clear()
        for p in ports:
            self.combo.addItem(p.short() + (f"  [{p.vidpid}]" if p.vidpid else ""), userData=p.device)
        idx = next((i for i, p in enumerate(ports) if p.device == cur), -1)
        if idx >= 0:
            self.combo.setCurrentIndex(idx)
        elif cur:
            self.combo.setText(cur)
        elif ports:
            self.combo.setCurrentIndex(0)
        self.combo.blockSignals(False)

    def port(self):
        idx = self.combo.currentIndex()
        text = self.combo.text().strip()
        if 0 <= idx < self.combo.count():
            data = self.combo.itemData(idx)
            if data and (not text or text == self.combo.itemText(idx) or text.startswith(str(data))):
                return data
        token = text.split(" — ")[0].strip()
        for ic in FAMILY_ICON.values():
            token = token.replace(ic, "").strip()
        return token

    def set_port(self, device):
        idx = next((i for i in range(self.combo.count()) if self.combo.itemData(i) == device), -1)
        if idx >= 0:
            self.combo.setCurrentIndex(idx)
        else:
            self.combo.setText(device)

    def info(self):
        return self.watcher.find(self.port())


class PortLease:
    """with PortLease(port): … — попросити Serial-монітор звільнити порт на час операції й повернути після."""

    def __init__(self, port):
        self.port = port
        self.reg = PortRegistry.instance()
        self.owner = None

    def __enter__(self):
        self.owner = self.reg.request_release(self.port)
        return self

    def __exit__(self, *exc):
        if self.owner:
            self.reg.done_with(self.port)
        return False


# ------------------------------ Intel HEX ------------------------------
def parse_intel_hex(text):
    """→ list[(address, bytes)] — суцільні сегменти. Перевіряє контрольні суми."""
    base = 0
    chunks = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise ValueError(_TF("Рядок {0}: немає ':'", lineno))
        rec = bytes.fromhex(line[1:])
        if len(rec) < 5 or len(rec) != rec[0] + 5:
            raise ValueError(_TF('Рядок {0}: неправильна довжина', lineno))
        if sum(rec) & 0xFF:
            raise ValueError(_TF('Рядок {0}: помилка контрольної суми', lineno))
        n, addr, typ, data = rec[0], (rec[1] << 8) | rec[2], rec[3], rec[4:4 + rec[0]]
        if typ == 0x00:
            chunks[base + addr] = data
        elif typ == 0x01:
            break
        elif typ == 0x02:
            base = int.from_bytes(data, "big") << 4
        elif typ == 0x04:
            base = int.from_bytes(data, "big") << 16
        elif typ in (0x03, 0x05):
            pass
    segs = []
    for a in sorted(chunks):
        d = chunks[a]
        if segs and segs[-1][0] + len(segs[-1][1]) == a:
            segs[-1][1].extend(d)
        else:
            segs.append([a, bytearray(d)])
    return [(a, bytes(d)) for a, d in segs]


def load_image(path, default_addr):
    """.hex → сегменти з файлу; інакше → [(default_addr, вміст)]."""
    with open(path, "rb") as f:
        raw = f.read()
    if path.lower().endswith((".hex", ".ihex", ".ihx")) or raw[:1] == b":":
        try:
            return parse_intel_hex(raw.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            if path.lower().endswith((".hex", ".ihex", ".ihx")):
                raise
    if raw[:4] == b"\x7fELF":
        raise ValueError(_T("Це ELF-файл. Оберіть .bin або .hex (arm-none-eabi-objcopy -O binary firmware.elf firmware.bin)"))
    return [(default_addr, raw)]


# ------------------------------ зовнішні утиліти ------------------------------
EXTRA_PATHS_WIN = [r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin",
                   r"C:\Program Files (x86)\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin"]
EXTRA_PATHS_MAC = ["/Applications/STMicroelectronics/STM32CubeProgrammer.app/Contents/MacOs/bin", "/opt/homebrew/bin",
                   "/usr/local/bin"]
EXTRA_PATHS_LINUX = [os.path.expanduser("~/STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin"),
                     "/opt/st/stm32cubeprogrammer/bin", "/usr/local/STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin"]


def find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    extra = EXTRA_PATHS_WIN if sys.platform.startswith("win") else EXTRA_PATHS_MAC if sys.platform == "darwin" else EXTRA_PATHS_LINUX
    for d in extra:
        for cand in (name, name + ".exe"):
            full = os.path.join(d, cand)
            if os.path.isfile(full) and os.access(full, os.X_OK):
                return full
    return None


def run_tool(job, argv, progress_parser=None, cwd=None):
    """Запустити утиліту, транслюючи її вивід у лог. Повертає (код, повний_вивід)."""
    job.log("$ " + " ".join(f'"{a}"' if " " in a else a for a in argv), "dim")
    flags = 0
    if sys.platform.startswith("win"):
        flags = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd,
                            creationflags=flags, bufsize=0)
    out = []
    buf = b""
    while True:
        if job.cancelled:
            proc.kill()
            raise Cancelled()
        ch = proc.stdout.read(1)
        if not ch:
            break
        if ch in (b"\n", b"\r"):
            if buf:
                text = buf.decode("utf-8", "replace")
                out.append(text)
                handled = progress_parser(job, text) if progress_parser else False
                if not handled:
                    job.log(text, "err" if "error" in text.lower() else "rx")
            buf = b""
        else:
            buf += ch
    if buf:
        text = buf.decode("utf-8", "replace")
        out.append(text)
        job.log(text)
    code = proc.wait()
    return code, "\n".join(out)
