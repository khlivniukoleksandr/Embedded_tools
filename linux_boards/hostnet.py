"""Бік ПК: Rockchip-плати на USB (робочий режим RNDIS+ADB чи режим прошивки), USB-мережа до плати.

Luckfox у робочому режимі — USB-мережева карта RNDIS; плата має статичну 172.32.0.93 (Buildroot), а ПК потрібна
адреса в тій самій підмережі. NetworkManager за замовчуванням чекає DHCP, якого плата не дає, — тому з'єднання
«висить», доки не задати адресу вручну. Тут: виявлення, перевірка і налаштування (nmcli або ip через pkexec)."""
from core.i18n import _T, _TF
import ipaddress
import os
import platform
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, field

from .luckfox import ADB_PID, HOST_IP, ROCKCHIP_VID, USB_IP, USB_IP_UBUNTU

SYSFS = "/sys/bus/usb/devices"
NM_PROFILE = "Luckfox USB"


@dataclass
class RkDevice:
    path: str                  # sysfs-ім'я, напр. 6-1
    pid: int
    product: str = ""
    serial: str = ""
    bus: int = 0
    dev: int = 0
    ifaces: list = field(default_factory=list)   # [(class, subclass, protocol, driver)]
    net: list = field(default_factory=list)      # імена мережевих інтерфейсів на ПК
    bcd: int = 0

    @property
    def mode(self):
        """run — працює ОС (RNDIS/ADB); flash — Maskrom/Loader."""
        if self.net or self.pid == ADB_PID or any(c in (0x02, 0x0A, 0xE0) for c, *_ in self.ifaces):
            return "run"
        return "flash"

    @property
    def devnode(self):
        return f"/dev/bus/usb/{self.bus:03d}/{self.dev:03d}" if self.bus else ""

    @property
    def title(self):
        if self.mode == "flash":
            return _TF('Rockchip {0:04x}:{1:04x} — режим прошивки (Maskrom/Loader)', ROCKCHIP_VID, self.pid)
        return _TF('Rockchip {0:04x}:{1:04x} — працює (USB-мережа{2})', ROCKCHIP_VID, self.pid,
                   (": " + ", ".join(self.net)) if self.net else "")


def _read(p, default=""):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def scan_rockchip(base=SYSFS):
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        d = os.path.join(base, n)
        if ":" in n or _read(os.path.join(d, "idVendor")).lower() != f"{ROCKCHIP_VID:04x}":
            continue
        try:
            pid = int(_read(os.path.join(d, "idProduct"), "0"), 16)
            bcd = int(_read(os.path.join(d, "bcdDevice"), "0"), 16)
        except ValueError:
            continue
        dev = RkDevice(n, pid, _read(os.path.join(d, "product")), _read(os.path.join(d, "serial")), bcd=bcd)
        try:
            dev.bus, dev.dev = int(_read(os.path.join(d, "busnum"), "0")), int(_read(os.path.join(d, "devnum"), "0"))
        except ValueError:
            pass
        for i in sorted(os.listdir(d)):
            if not i.startswith(n + ":"):
                continue
            idir = os.path.join(d, i)
            try:
                cls = int(_read(os.path.join(idir, "bInterfaceClass"), "0"), 16)
                sub = int(_read(os.path.join(idir, "bInterfaceSubClass"), "0"), 16)
                proto = int(_read(os.path.join(idir, "bInterfaceProtocol"), "0"), 16)
            except ValueError:
                continue
            drv = os.path.basename(os.path.realpath(os.path.join(idir, "driver"))) \
                if os.path.exists(os.path.join(idir, "driver")) else ""
            dev.ifaces.append((cls, sub, proto, drv))
            netdir = os.path.join(idir, "net")
            if os.path.isdir(netdir):
                dev.net += sorted(os.listdir(netdir))
        out.append(dev)
    return out


# ------------------------------------------------------------------ адреси ПК
def iface_addresses(name):
    """IPv4-адреси інтерфейсу ПК: ['172.32.0.100/24']."""
    try:
        out = subprocess.run(["ip", "-o", "-4", "addr", "show", "dev", name], capture_output=True, text=True,
                             timeout=4).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return re.findall(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", out)


def same_subnet(addrs, board_ip=USB_IP):
    ip = ipaddress.ip_address(board_ip)
    for a in addrs:
        try:
            if ip in ipaddress.ip_interface(a).network:
                return True
        except ValueError:
            pass
    return False


def port_open(host, port, timeout=0.6):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_board(hosts=(USB_IP, USB_IP_UBUNTU)):
    """→ (ip, {'adb': bool, 'ssh': bool}) першої плати, що відповідає, або (None, {})."""
    for h in hosts:
        adb, ssh = port_open(h, 5555), port_open(h, 22)
        if adb or ssh:
            return h, {"adb": adb, "ssh": ssh}
    return None, {}


# ------------------------------------------------------------------ налаштування мережі ПК
def has_nmcli():
    return bool(shutil.which("nmcli"))


def nm_profile_exists():
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "NAME", "connection", "show"], capture_output=True, text=True,
                             timeout=6).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return NM_PROFILE in out.splitlines()


def nm_commands(iface, host_ip=HOST_IP, prefix=24):
    """Профіль NetworkManager лише для USB-мережі плати: статична адреса, без маршруту за замовчуванням
    (інтернет іде як раніше), без автопідключення — програма вмикає його на конкретному інтерфейсі.
    Так не зачіпаємо USB-модеми телефонів, які теж RNDIS."""
    cfg = ["ipv4.method", "manual", "ipv4.addresses", f"{host_ip}/{prefix}", "ipv4.never-default", "yes",
           "ipv6.method", "disabled", "connection.autoconnect", "no"]
    cmds = []
    if nm_profile_exists():
        cmds.append(["nmcli", "connection", "modify", NM_PROFILE, "match.driver", ""] + cfg)
    else:
        cmds.append(["nmcli", "connection", "add", "type", "ethernet", "con-name", NM_PROFILE] + cfg)
    cmds.append(["nmcli", "connection", "up", NM_PROFILE, "ifname", iface])
    return cmds


def setup_host_network(iface, host_ip=HOST_IP):
    """→ (ok, повідомлення). Linux: nmcli, інакше pkexec ip addr add (до перепідключення)."""
    sysname = platform.system()
    if sysname == "Linux":
        if has_nmcli():
            log = []
            for cmd in nm_commands(iface, host_ip):
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                log.append((r.stdout + r.stderr).strip())
                if r.returncode:
                    return False, "\n".join(log)
            return True, "\n".join(x for x in log if x)
        if shutil.which("pkexec"):
            r = subprocess.run(["pkexec", "sh", "-c", f"ip addr add {host_ip}/24 dev {iface}; ip link set {iface} up"],
                               capture_output=True, text=True, timeout=120)
            return r.returncode == 0, (r.stdout + r.stderr).strip() or _T("Адресу додано до перепідключення плати")
        return False, manual_hint(iface, host_ip)
    return False, manual_hint(iface, host_ip)


def activate_profile(iface):
    """Увімкнути вже створений профіль на інтерфейсі (без питань). → bool."""
    if not (platform.system() == "Linux" and has_nmcli() and nm_profile_exists()):
        return False
    r = subprocess.run(["nmcli", "connection", "up", NM_PROFILE, "ifname", iface], capture_output=True, text=True,
                       timeout=30)
    return r.returncode == 0


def manual_hint(iface="", host_ip=HOST_IP):
    sysname = platform.system()
    if sysname == "Windows":
        return _TF('Windows: «Мережеві підключення» → адаптер «Remote NDIS…» → IPv4 → адреса {0}, маска 255.255.255.0, '
                   'шлюз порожній. Або в PowerShell від адміністратора:\n'
                   'New-NetIPAddress -InterfaceAlias "<назва адаптера>" -IPAddress {0} -PrefixLength 24\n'
                   'Якщо адаптер не з\'являється — встановіть RK Driver Assistant.', host_ip)
    if sysname == "Darwin":
        return _T("macOS не має драйвера RNDIS: користуйтесь ADB по USB, послідовним портом або Ethernet платою.")
    dev = iface or "<інтерфейс>"
    return _TF('sudo ip addr add {0}/24 dev {1} && sudo ip link set {1} up', host_ip, dev)
