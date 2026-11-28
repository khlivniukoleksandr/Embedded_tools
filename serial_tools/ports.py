"""Послідовні порти: перелік, розпізнавання плат за VID:PID, відстеження підключення (hot-plug)
та «реєстр» зайнятих портів — щоб прошивальник міг попросити монітор тимчасово звільнити порт."""
from core.i18n import _T
import glob
import os
import sys
from dataclasses import dataclass, field

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

try:
    from serial.tools import list_ports
except Exception:  # pragma: no cover - pyserial не встановлено
    list_ports = None


# family: esp | stm32 | arduino | rp2040 | generic
# (vid, pid або None для будь-якого pid) → (опис, family, підказка)
KNOWN_USB = {
    (0x303A, 0x1001): ("Espressif USB-JTAG/Serial (ESP32-S3/C3/C6/H2)", "esp", _T("Вбудований USB чипа ESP32")),
    (0x303A, 0x0002): ("ESP32-S2 USB CDC", "esp", _T("Вбудований USB ESP32-S2")),
    (0x303A, 0x4001): ("Espressif DevKit (TinyUSB)", "esp", ""),
    (0x303A, None): ("Espressif USB", "esp", ""),
    (0x10C4, 0xEA60): ("Silicon Labs CP210x", "esp", _T("Часто стоїть на ESP32 DevKit / NodeMCU")),
    (0x10C4, 0xEA70): ("Silicon Labs CP2105 (dual)", "esp", ""),
    (0x1A86, 0x7523): ("WCH CH340", "esp", _T("Дешеві ESP32/ESP8266/Arduino-клони")),
    (0x1A86, 0x5523): ("WCH CH341", "generic", ""),
    (0x1A86, 0x55D4): ("WCH CH9102", "esp", "ESP32 DevKitC v4 / ESP32-C3 DevKit"),
    (0x1A86, 0x55D3): ("WCH CH343", "esp", ""),
    (0x1A86, 0x55D2): ("WCH CH342 (dual)", "generic", ""),
    (0x0403, 0x6001): ("FTDI FT232R", "generic", _T("USB-UART адаптер (підходить для STM32 bootloader)")),
    (0x0403, 0x6010): ("FTDI FT2232 (dual)", "esp", "ESP-WROVER-KIT / JTAG"),
    (0x0403, 0x6014): ("FTDI FT232H", "generic", ""),
    (0x0403, 0x6015): ("FTDI FT231X", "generic", ""),
    (0x067B, 0x2303): ("Prolific PL2303", "generic", _T("USB-UART адаптер")),
    (0x0483, 0x5740): ("STM32 Virtual COM Port (CDC)", "stm32", _T("Прошивка STM32 з USB CDC")),
    (0x0483, 0x374B): ("ST-LINK/V2-1 (Nucleo / Discovery)", "stm32", _T("VCP вбудованого ST-LINK")),
    (0x0483, 0x374E): ("STLINK-V3", "stm32", "VCP STLINK-V3"),
    (0x0483, 0x374F): ("STLINK-V3", "stm32", ""),
    (0x0483, 0x3752): ("ST-LINK/V2-1", "stm32", ""),
    (0x0483, 0x3753): ("STLINK-V3 (2VCP)", "stm32", ""),
    (0x0483, 0x3754): ("STLINK-V3", "stm32", ""),
    (0x0483, None): ("STMicroelectronics", "stm32", ""),
    (0x2341, None): ("Arduino", "arduino", ""),
    (0x2A03, None): ("Arduino (.org)", "arduino", ""),
    (0x1B4F, None): ("SparkFun", "arduino", ""),
    (0x239A, None): ("Adafruit", "arduino", ""),
    (0x2E8A, None): ("Raspberry Pi RP2040/RP2350", "rp2040", ""),
    (0x16C0, 0x0483): ("Teensy", "arduino", ""),
    (0x1366, None): ("SEGGER J-Link VCOM", "generic", ""),
    (0x0D28, 0x0204): ("ARM DAPLink / CMSIS-DAP", "generic", ""),
}

# USB-пристрої без COM-порту (видно лише в USB): ST-LINK, DFU-загрузчики
KNOWN_USB_NOSERIAL = {
    (0x0483, 0x3748): ("ST-LINK/V2", "stm32"),
    (0x0483, 0x374B): ("ST-LINK/V2-1", "stm32"),
    (0x0483, 0x374E): ("STLINK-V3", "stm32"),
    (0x0483, 0x374F): ("STLINK-V3", "stm32"),
    (0x0483, 0x3753): ("STLINK-V3", "stm32"),
    (0x0483, 0x3754): ("STLINK-V3MINIE", "stm32"),
    (0x0483, 0xDF11): (_T("STM32 у режимі DFU (USB bootloader)"), "stm32"),
    (0x303A, 0x0002): (_T("ESP32-S2 у режимі DFU/ROM"), "esp"),
    (0x1209, 0xDB42): ("Black Magic Probe", "stm32"),
    (0x2E8A, 0x0003): ("RP2040 BOOTSEL (UF2)", "rp2040"),
    (0x2E8A, 0x000F): ("RP2350 BOOTSEL (UF2)", "rp2040"),
}

FAMILY_LABEL = {"esp": "ESP32 / ESP8266", "stm32": "STM32", "arduino": "Arduino", "rp2040": "RP2040", "generic": "UART"}
FAMILY_ICON = {"esp": "⚡", "stm32": "🔷", "arduino": "♾️", "rp2040": "🍓", "generic": "🔌"}


@dataclass
class PortInfo:
    device: str
    description: str = ""
    vid: int | None = None
    pid: int | None = None
    serial_number: str = ""
    manufacturer: str = ""
    product: str = ""
    location: str = ""
    chip: str = ""          # опис мосту / плати з таблиці
    family: str = "generic"
    hint: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self):
        return (self.device, self.vid, self.pid, self.serial_number)

    @property
    def vidpid(self):
        if self.vid is None:
            return ""
        return f"{self.vid:04X}:{self.pid or 0:04X}"

    @property
    def is_usb(self):
        return self.vid is not None

    def title(self):
        name = self.chip or self.product or self.description or "Serial"
        return f"{self.device} — {name}"

    def short(self):
        return f"{FAMILY_ICON.get(self.family, '🔌')} {self.title()}"


def identify(vid, pid):
    if vid is None:
        return "", "generic", ""
    hit = KNOWN_USB.get((vid, pid)) or KNOWN_USB.get((vid, None))
    if hit:
        return hit
    return "", "generic", ""


def _is_noise(dev, vid):
    """Відсіяти сотні /dev/ttyS* без реального обладнання (Linux)."""
    if vid is not None:
        return False
    if sys.platform.startswith("linux") and os.path.basename(dev).startswith("ttyS"):
        return True
    return False


def list_serial_ports(include_virtual=True):
    """Список PortInfo (USB-пристрої першими). include_virtual додає /dev/pts і /dev/tnt (емулятори)."""
    result = []
    if list_ports is not None:
        try:
            for p in list_ports.comports():
                if _is_noise(p.device, p.vid):
                    continue
                chip, fam, hint = identify(p.vid, p.pid)
                result.append(PortInfo(
                    device=p.device, description=p.description if p.description != "n/a" else "",
                    vid=p.vid, pid=p.pid, serial_number=p.serial_number or "",
                    manufacturer=p.manufacturer or "", product=p.product or "",
                    location=p.location or "", chip=chip, family=fam, hint=hint))
        except Exception:
            pass
    if include_virtual and sys.platform.startswith("linux"):
        # віртуальні пари socat / tty0tty — зручно для тестів без заліза
        for dev in sorted(glob.glob("/dev/tnt*")):
            if not any(r.device == dev for r in result):
                result.append(PortInfo(device=dev, description=_T("Віртуальний порт (tty0tty)")))
    result.sort(key=lambda r: (not r.is_usb, r.device))
    return result


def list_usb_noserial():
    """USB-пристрої без COM-порту (ST-LINK, DFU). Працює на Linux через sysfs; на інших ОС — порожньо."""
    out = []
    base = "/sys/bus/usb/devices"
    if not os.path.isdir(base):
        return out
    for d in glob.glob(os.path.join(base, "*")):
        try:
            with open(os.path.join(d, "idVendor")) as f:
                vid = int(f.read().strip(), 16)
            with open(os.path.join(d, "idProduct")) as f:
                pid = int(f.read().strip(), 16)
        except Exception:
            continue
        hit = KNOWN_USB_NOSERIAL.get((vid, pid))
        if not hit:
            continue
        serial = ""
        try:
            with open(os.path.join(d, "serial")) as f:
                serial = f.read().strip()
        except Exception:
            pass
        out.append(PortInfo(device=f"usb:{os.path.basename(d)}", description=hit[0], vid=vid, pid=pid,
                            serial_number=serial, chip=hit[0], family=hit[1]))
    out.sort(key=lambda r: r.device)
    return out


class PortWatcher(QObject):
    """Опитує список портів (раз на ~1.5 с) і повідомляє про зміни. Один екземпляр на програму."""
    changed = pyqtSignal(list)          # list[PortInfo] — поточні serial-порти
    usb_changed = pyqtSignal(list)      # list[PortInfo] — USB без COM-порту
    added = pyqtSignal(object)          # PortInfo
    removed = pyqtSignal(object)        # PortInfo

    _instance = None

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = PortWatcher()
        return cls._instance

    def __init__(self):
        super().__init__()
        self.ports = []
        self.usb = []
        self._first = True
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.poll)
        self._timer.start()
        QTimer.singleShot(0, self.poll)

    def poll(self):
        ports = list_serial_ports()
        usb = list_usb_noserial()
        old = {p.key: p for p in self.ports}
        new = {p.key: p for p in ports}
        if old.keys() != new.keys() or self._first:
            if not self._first:
                for k in new.keys() - old.keys():
                    self.added.emit(new[k])
                for k in old.keys() - new.keys():
                    self.removed.emit(old[k])
            self.ports = ports
            self.changed.emit(ports)
        old_u = {p.key: p for p in self.usb}
        new_u = {p.key: p for p in usb}
        if old_u.keys() != new_u.keys() or self._first:
            if not self._first:
                for k in new_u.keys() - old_u.keys():
                    self.added.emit(new_u[k])
                for k in old_u.keys() - new_u.keys():
                    self.removed.emit(old_u[k])
            self.usb = usb
            self.usb_changed.emit(usb)
        self._first = False

    def find(self, device):
        for p in self.ports:
            if p.device == device:
                return p
        return None


class PortRegistry(QObject):
    """Хто зараз тримає порт відкритим. Прошивальник викликає request_release(port) —
    власник (наприклад Serial-монітор) закриває порт і повертає True."""
    release_requested = pyqtSignal(str)
    reclaim_allowed = pyqtSignal(str)

    _instance = None

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = PortRegistry()
        return cls._instance

    def __init__(self):
        super().__init__()
        self.owners = {}   # device -> назва власника

    def claim(self, device, owner):
        self.owners[device] = owner

    def release(self, device, owner=None):
        if owner is None or self.owners.get(device) == owner:
            self.owners.pop(device, None)

    def owner_of(self, device):
        return self.owners.get(device)

    def request_release(self, device):
        """Повертає назву власника, який звільнив порт (щоб потім повернути), або None."""
        owner = self.owners.get(device)
        if owner is None:
            return None
        self.release_requested.emit(device)
        return owner

    def done_with(self, device):
        """Прошивка завершена — колишній власник може знову відкрити порт."""
        self.reclaim_allowed.emit(device)
