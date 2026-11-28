"""USB-пристрої, права доступу, «хто тримає порт» і генерація udev-правил. Без Qt — щоб тестувати окремо.

Linux: дані беруться з sysfs (/sys/bus/usb/devices) і /proc; назви виробників — з usb.ids (пакет hwdata/usbutils).
На інших ОС scan_usb() повертає порожній список, а сторінка показує лише послідовні порти з pyserial."""
from core.i18n import _T, _TF
import glob
import os
import re
import signal
import stat
import sys
from dataclasses import dataclass, field

from serial_tools.ports import KNOWN_USB, KNOWN_USB_NOSERIAL

try:                     # лише POSIX; на Windows права/групи не перевіряються
    import grp
    import pwd
except ImportError:
    grp = pwd = None

SYSFS = "/sys/bus/usb/devices"
USB_IDS_PATHS = ("/usr/share/hwdata/usb.ids", "/usr/share/misc/usb.ids", "/var/lib/usbutils/usb.ids",
                 "/usr/share/usb.ids")

USB_CLASSES = {0x00: _T("за інтерфейсами"), 0x01: "Audio", 0x02: _T("CDC (зв'язок)"), 0x03: "HID", 0x05: "Physical",
               0x06: "Image", 0x07: "Printer", 0x08: "Mass Storage", 0x09: "Hub", 0x0A: "CDC Data",
               0x0B: "Smart Card", 0x0D: "Content Security", 0x0E: "Video", 0x0F: "Healthcare",
               0x10: "Audio/Video", 0x11: "Billboard", 0xDC: "Diagnostic", 0xE0: "Wireless (BT)",
               0xEF: "Miscellaneous", 0xFE: "Application (DFU)", 0xFF: "Vendor-specific"}
SPEEDS = {"1.5": _T("Low 1.5 Мбіт/с"), "12": _T("Full 12 Мбіт/с"), "480": _T("High 480 Мбіт/с"), "5000": _T("Super 5 Гбіт/с"),
          "10000": _T("Super+ 10 Гбіт/с"), "20000": _T("Super+ 20 Гбіт/с")}

# Готові правила для типового ембедед-заліза: (vid, pid або None, назва)
EMBEDDED_PRESETS = [
    (0x0483, None, "STMicroelectronics: ST-LINK, DFU, Virtual COM"),
    (0x303A, None, "Espressif: USB-JTAG/Serial, DFU"),
    (0x10C4, 0xEA60, "Silicon Labs CP210x"),
    (0x1A86, None, _T("QinHeng CH340/CH341/CH9102, CH341A програматор")),
    (0x0403, None, "FTDI FT232/FT2232/FT232H"),
    (0x2E8A, None, "Raspberry Pi RP2040/RP2350, Picoprobe"),
    (0x1366, None, "SEGGER J-Link"),
    (0x0D28, 0x0204, "ARM DAPLink / CMSIS-DAP"),
    (0x1D50, None, _T("OpenMoko: Black Magic Probe, GreatFET та ін.")),
    (0x1209, None, _T("pid.codes (open-source залізо)")),
    (0x2341, None, "Arduino"),
    (0x2A03, None, "Arduino (arduino.org)"),
    (0x1915, None, "Nordic Semiconductor (nRF, PPK2)"),
    (0x0925, 0x3881, _T("Логічний аналізатор FX2 (Saleae-клон)")),
    (0x1D50, 0x608C, "fx2lafw (sigrok)"),
    (0x16C0, 0x05DC, "USBasp (AVR)"),
    (0x03EB, None, "Atmel/Microchip: AVRISP, EDBG, DFU"),
    (0x1FC9, None, "NXP: LPC-Link, MCU-Link"),
    (0x239A, None, "Adafruit"),
    (0x28E9, None, "GigaDevice GD32 DFU"),
]

SERIAL_GROUPS = ("dialout", "uucp", "tty")
USB_GROUPS = ("plugdev",)


@dataclass
class UsbInterface:
    name: str               # 6-1:1.0
    cls: int | None = None
    driver: str = ""
    nodes: list = field(default_factory=list)   # /dev/ttyACM0, /dev/hidraw3 …


@dataclass
class UsbDevice:
    path: str               # 6-1
    vid: int
    pid: int
    manufacturer: str = ""
    product: str = ""
    serial: str = ""
    speed: str = ""
    cls: int | None = None
    busnum: int = 0
    devnum: int = 0
    usb_version: str = ""
    max_power: str = ""
    vendor_name: str = ""   # з usb.ids
    product_name: str = ""  # з usb.ids
    known: str = ""         # з таблиці плат програми
    family: str = ""
    hint: str = ""
    interfaces: list = field(default_factory=list)

    @property
    def vidpid(self):
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def devnode(self):
        return f"/dev/bus/usb/{self.busnum:03d}/{self.devnum:03d}" if self.busnum else ""

    @property
    def is_hub(self):
        return self.cls == 0x09

    @property
    def title(self):
        return self.known or self.product or self.product_name or _T("USB-пристрій")

    @property
    def vendor(self):
        return self.manufacturer or self.vendor_name or ""

    @property
    def nodes(self):
        out = []
        for i in self.interfaces:
            out += i.nodes
        return out

    @property
    def drivers(self):
        return sorted({i.driver for i in self.interfaces if i.driver})


# ------------------------------ usb.ids ------------------------------
_ids_cache = None


def _load_usb_ids():
    global _ids_cache
    if _ids_cache is not None:
        return _ids_cache
    vendors, products = {}, {}
    for p in USB_IDS_PATHS:
        if not os.path.isfile(p):
            continue
        try:
            cur = None
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("#") or not line.strip():
                        continue
                    if line.startswith("C "):   # далі йдуть класи — вони нам не потрібні
                        break
                    if line[0] != "\t":
                        m = re.match(r"^([0-9a-fA-F]{4})\s+(.+)$", line)
                        if m:
                            cur = int(m.group(1), 16)
                            vendors[cur] = m.group(2).strip()
                    elif cur is not None and not line.startswith("\t\t"):
                        m = re.match(r"^\t([0-9a-fA-F]{4})\s+(.+)$", line)
                        if m:
                            products[(cur, int(m.group(1), 16))] = m.group(2).strip()
            break
        except OSError:
            continue
    _ids_cache = (vendors, products)
    return _ids_cache


def vendor_name(vid):
    return _load_usb_ids()[0].get(vid, "")


def product_name(vid, pid):
    return _load_usb_ids()[1].get((vid, pid), "")


# ------------------------------ sysfs ------------------------------
def _read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def _hex(path):
    v = _read(path)
    try:
        return int(v, 16)
    except ValueError:
        return None


_NODE_RE = re.compile(r"^(tty(ACM|USB|AMA)\d+|hidraw\d+|ttyGS\d+)$")


def _interface_nodes(iface_dir):
    nodes = []
    for root, dirs, _files in os.walk(iface_dir):
        depth = root[len(iface_dir):].count(os.sep)
        if depth > 3:
            dirs[:] = []
            continue
        for d in list(dirs):
            if _NODE_RE.match(d):
                node = f"/dev/{d}"
                if node not in nodes:
                    nodes.append(node)
        # не заходимо в дочірні USB-пристрої (хаби)
        dirs[:] = [d for d in dirs if not re.match(r"^\d+-[\d.]+$", d)]
    return sorted(nodes)


def scan_usb(include_hubs=False, base=SYSFS):
    if not os.path.isdir(base):
        return []
    out = []
    for d in sorted(glob.glob(os.path.join(base, "*"))):
        name = os.path.basename(d)
        if ":" in name:
            continue
        vid, pid = _hex(os.path.join(d, "idVendor")), _hex(os.path.join(d, "idProduct"))
        if vid is None or pid is None:
            continue
        cls = _hex(os.path.join(d, "bDeviceClass"))
        if cls == 0x09 and not include_hubs:
            continue
        dev = UsbDevice(path=name, vid=vid, pid=pid, manufacturer=_read(os.path.join(d, "manufacturer")),
                        product=_read(os.path.join(d, "product")), serial=_read(os.path.join(d, "serial")),
                        speed=_read(os.path.join(d, "speed")), cls=cls,
                        busnum=int(_read(os.path.join(d, "busnum"), "0") or 0),
                        devnum=int(_read(os.path.join(d, "devnum"), "0") or 0),
                        usb_version=_read(os.path.join(d, "version")), max_power=_read(os.path.join(d, "bMaxPower")))
        dev.vendor_name = vendor_name(vid)
        dev.product_name = product_name(vid, pid)
        hit = KNOWN_USB.get((vid, pid)) or KNOWN_USB.get((vid, None)) or KNOWN_USB_NOSERIAL.get((vid, pid))
        if hit:
            dev.known, dev.family = hit[0], hit[1]
            dev.hint = hit[2] if len(hit) > 2 else ""
        for idir in sorted(glob.glob(os.path.join(d, f"{name}:*"))):
            drv = os.path.realpath(os.path.join(idir, "driver"))
            dev.interfaces.append(UsbInterface(
                name=os.path.basename(idir), cls=_hex(os.path.join(idir, "bInterfaceClass")),
                driver=os.path.basename(drv) if os.path.exists(os.path.join(idir, "driver")) else "",
                nodes=_interface_nodes(idir)))
        out.append(dev)
    out.sort(key=lambda x: (not x.known, x.busnum, x.path))
    return out


def speed_text(speed):
    return SPEEDS.get(speed, _TF('{0} Мбіт/с', speed) if speed else "")


def class_text(cls):
    if cls is None:
        return ""
    return USB_CLASSES.get(cls, f"0x{cls:02X}")


# ------------------------------ права ------------------------------
@dataclass
class NodeAccess:
    path: str
    exists: bool
    owner: str = ""
    group: str = ""
    mode: str = ""
    readable: bool = False
    writable: bool = False


def node_access(path):
    try:
        st = os.stat(path)
    except OSError:
        return NodeAccess(path, False)
    if pwd is None:
        return NodeAccess(path, True, "", "", stat.filemode(st.st_mode), os.access(path, os.R_OK),
                          os.access(path, os.W_OK))
    try:
        owner = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        owner = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    return NodeAccess(path, True, owner, group, stat.filemode(st.st_mode),
                      os.access(path, os.R_OK), os.access(path, os.W_OK))


def current_user():
    if pwd is None:
        return os.environ.get("USERNAME") or os.environ.get("USER", "")
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return os.environ.get("USER", "")


def group_status(names):
    """{група: 'active' | 'relogin' (додано, але сесія стара) | 'missing' | 'nogroup'}."""
    if grp is None:
        return {n: "nogroup" for n in names}
    user = current_user()
    active = set()
    for gid in os.getgroups():
        try:
            active.add(grp.getgrgid(gid).gr_name)
        except KeyError:
            pass
    try:
        primary = grp.getgrgid(pwd.getpwuid(os.getuid()).pw_gid).gr_name
    except KeyError:
        primary = ""
    out = {}
    for n in names:
        try:
            g = grp.getgrnam(n)
        except KeyError:
            out[n] = "nogroup"
            continue
        if n in active:
            out[n] = "active"
        elif user in g.gr_mem or n == primary:
            out[n] = "relogin"
        else:
            out[n] = "missing"
    return out


# ------------------------------ процеси ------------------------------
@dataclass
class Holder:
    pid: int
    name: str
    cmdline: str
    is_self: bool


def holders_of(path):
    """Процеси, у яких відкритий path (тільки ті, чиї /proc/<pid>/fd нам доступні — тобто свої)."""
    if not os.path.exists(path):
        return []
    real = os.path.realpath(path)
    out = []
    for pdir in glob.glob("/proc/[0-9]*"):
        pid = int(os.path.basename(pdir))
        try:
            fds = os.listdir(os.path.join(pdir, "fd"))
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(pdir, "fd", fd))
            except OSError:
                continue
            if link == real or link == path:
                out.append(Holder(pid, _read(os.path.join(pdir, "comm")),
                                  _read(os.path.join(pdir, "cmdline")).replace("\x00", " ").strip(),
                                  pid == os.getpid()))
                break
    return out


def terminate(pid):
    os.kill(pid, signal.SIGTERM)


def process_running(name):
    for pdir in glob.glob("/proc/[0-9]*"):
        if _read(os.path.join(pdir, "comm")) == name:
            return True
    return False


def conflicts():
    """Відомі сервіси, що перехоплюють USB-UART. Повертає список (назва, рівень, пояснення, команда-виправлення)."""
    out = []
    if not sys.platform.startswith("linux"):
        return out
    brltty = any(os.path.exists(p) for p in ("/usr/sbin/brltty", "/usr/bin/brltty", "/bin/brltty"))
    if brltty:
        running = process_running("brltty")
        out.append(("brltty", "err" if running else "warn",
                    _T("Сервіс для брайлівських дисплеїв. Захоплює адаптери CH340/CH341 і CP210x: порт ttyUSB "
                    "з'являється і за секунду зникає. Якщо брайлівський дисплей вам не потрібен — видаліть.")
                    + (_T(" Зараз запущений.") if running else _T(" Встановлений, зараз не запущений.")),
                    "sudo apt remove brltty"))
    mm = any(os.path.exists(p) for p in ("/usr/sbin/ModemManager", "/usr/bin/ModemManager"))
    if mm:
        running = process_running("ModemManager")
        out.append(("ModemManager", "warn" if running else "info",
                    _T("Перші секунди після підключення надсилає AT-команди в /dev/ttyACM* — це заважає прошивці "
                    "і може «зависити» плату. Можна вимкнути зовсім або додати udev-правило з "
                    "ID_MM_DEVICE_IGNORE (воно вже є в згенерованих правилах нижче).")
                    + (_T(" Зараз запущений.") if running else ""),
                    "sudo systemctl disable --now ModemManager"))
    return out


# ------------------------------ udev ------------------------------
def udev_rule(vid, pid=None, mode="uaccess", symlink="", name="", mm_ignore=True):
    """Рядки udev-правила для одного пристрою.

    mode: uaccess — доступ поточному користувачу на робочому місці (рекомендовано, systemd);
          plugdev — група plugdev, 0660; all — 0666 для всіх (просто, але менш безпечно)."""
    if mode == "uaccess":
        perm = 'MODE="0660", TAG+="uaccess"'
    elif mode == "plugdev":
        perm = 'MODE="0660", GROUP="plugdev"'
    else:
        perm = 'MODE="0666"'
    ids = f'ATTRS{{idVendor}}=="{vid:04x}"' + (f', ATTRS{{idProduct}}=="{pid:04x}"' if pid is not None else "")
    lines = [f"# {name}" if name else f"# {vid:04x}:{pid:04x}" if pid is not None else f"# {vid:04x}:*"]
    mm = ', ENV{ID_MM_DEVICE_IGNORE}="1"' if mm_ignore else ""
    lines.append(f'SUBSYSTEM=="usb", {ids}, {perm}{mm}')
    tty = f'SUBSYSTEM=="tty", {ids}, {perm}{mm}'
    if symlink:
        tty += f', SYMLINK+="{symlink}"'
    lines.append(tty)
    lines.append(f'SUBSYSTEM=="hidraw", {ids}, {perm}')
    return "\n".join(lines)


def udev_file(entries, mode="uaccess", mm_ignore=True):
    """entries: [(vid, pid|None, назва, symlink)]."""
    head = (_T("# Згенеровано Embedded Dev Toolkit.\n"
            "# Встановлення: sudo cp цей_файл /etc/udev/rules.d/ && sudo udevadm control --reload-rules "
            "&& sudo udevadm trigger\n"
            "# Після цього перепідключіть пристрій.\n"))
    body = "\n\n".join(udev_rule(v, p, mode, s, n, mm_ignore) for v, p, n, s in entries)
    return head + "\n" + body + "\n"


def install_command(src_path, dst_name):
    """Shell-команда для pkexec: скопіювати правила і перезавантажити udev."""
    dst = f"/etc/udev/rules.d/{dst_name}"
    q = lambda s: "'" + s.replace("'", "'\\''") + "'"   # noqa: E731
    return f"install -m 0644 {q(src_path)} {q(dst)} && udevadm control --reload-rules && udevadm trigger"


def safe_symlink(text):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", text.strip())[:40]
