"""Мережеві утиліти без Qt: пошук пристроїв у LAN, виробник за MAC, сканер портів, ping, трасування, Wake-on-LAN."""
import ipaddress
import os
import platform
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.app_paths import data_file

IS_WIN = sys.platform == "win32"
_NO_WINDOW = 0x08000000 if IS_WIN else 0          # CREATE_NO_WINDOW: не блимати консоллю на Windows

# порти, за якими впізнаємо «живий» вузол і тип пристрою
COMMON_PORTS = {
    21: "FTP", 22: "SSH", 23: "Telnet", 53: "DNS", 80: "HTTP", 81: "HTTP (ESP32-CAM)", 139: "NetBIOS", 443: "HTTPS",
    445: "SMB", 502: "Modbus TCP", 554: "RTSP", 1883: "MQTT", 3000: "HTTP (dev)", 3389: "RDP", 5000: "HTTP (Flask)",
    5555: "ADB", 5900: "VNC", 6053: "ESPHome API", 8080: "HTTP alt", 8081: "HTTP alt", 8123: "Home Assistant",
    8266: "ESP8266 OTA", 8443: "HTTPS alt", 8883: "MQTTS", 9000: "HTTP alt", 9100: "Printer",
}
DISCOVERY_PORTS = (22, 80, 443, 445, 554, 1883, 8080, 5555, 6053, 139, 23)
OUI_URL = "https://raw.githubusercontent.com/nmap/nmap/master/nmap-mac-prefixes"
OUI_CACHE = "oui-nmap.txt"
SYSTEM_OUI = ("/usr/share/nmap/nmap-mac-prefixes", "/usr/share/ieee-data/oui.txt",
              "/usr/share/wireshark/manuf", "/usr/share/misc/oui.txt")


def _run(cmd, timeout=10):
    env = dict(os.environ, LC_ALL="C", LANG="C")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                          creationflags=_NO_WINDOW, errors="replace")


# ------------------------------------------------------------------ мережі ПК
def local_networks():
    """[(інтерфейс, ip, network)] — приватні IPv4-мережі цього ПК (без loopback/docker)."""
    out = []
    try:
        import psutil                                    # якщо є — найнадійніше на всіх ОС
        for name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family == socket.AF_INET and a.netmask:
                    out.append((name, a.address, f"{a.address}/{a.netmask}"))
    except Exception:
        if not IS_WIN:
            try:
                txt = _run(["ip", "-o", "-4", "addr", "show"], 4).stdout
                for m in re.finditer(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", txt, re.M):
                    out.append((m.group(1), m.group(2), f"{m.group(2)}/{m.group(3)}"))
            except (OSError, subprocess.SubprocessError):
                pass
        if not out:
            from .mqtt_broker import local_ips
            out = [("", ip, f"{ip}/24") for ip in local_ips()]
    res = []
    for name, ip, cidr in out:
        try:
            net = ipaddress.ip_interface(cidr).network
        except ValueError:
            continue
        if ip.startswith("127.") or name.startswith(("docker", "br-", "veth", "virbr")):
            continue
        res.append((name, ip, net))
    return res


def scan_targets(net, limit=1024):
    """Адреси для сканування; великі мережі обрізаються до /22 навколо ПК."""
    net = ipaddress.ip_network(net, strict=False)
    if net.num_addresses > limit + 2:
        raise ValueError(f"{net} has {net.num_addresses} addresses — narrow it to /22 or smaller")
    return [str(h) for h in net.hosts()]


def parse_targets(text):
    """'192.168.1.0/24', '192.168.1.10-50', '10.0.0.5' → список адрес."""
    text = text.strip()
    m = re.match(r"^(\d+\.\d+\.\d+\.)(\d+)\s*-\s*(\d+)$", text)
    if m:
        a, b = int(m.group(2)), int(m.group(3))
        if not (0 <= a <= b <= 255):
            raise ValueError(text)
        return [f"{m.group(1)}{i}" for i in range(a, b + 1)]
    if "/" in text:
        return scan_targets(text)
    ipaddress.ip_address(text)
    return [text]


# ------------------------------------------------------------------ ARP і виробник
def arp_table():
    """{ip: mac} із кешу сусідів ОС (заповнюється після ping/connect)."""
    table = {}
    if os.path.exists("/proc/net/arp"):
        with open("/proc/net/arp") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if len(p) >= 4 and p[3] != "00:00:00:00:00:00" and p[2] != "0x0":
                    table[p[0]] = p[3].lower()
        return table
    try:
        txt = _run(["arp", "-a"] if IS_WIN else ["arp", "-an"], 6).stdout
    except (OSError, subprocess.SubprocessError):
        return table
    for m in re.finditer(r"(\d+\.\d+\.\d+\.\d+)\)?\s+(?:at\s+)?([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})", txt):
        mac = ":".join(x.zfill(2) for x in re.split("[:-]", m.group(2))).lower()
        if mac not in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            table[m.group(1)] = mac
    return table


def norm_mac(mac):
    h = re.sub(r"[^0-9a-fA-F]", "", mac or "")
    if len(h) != 12:
        raise ValueError(mac)
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)).lower()


def is_random_mac(mac):
    """Локально адміністрована (випадкова) адреса — телефони з «приватною адресою Wi-Fi»."""
    try:
        return bool(int(norm_mac(mac)[:2], 16) & 0x02)
    except ValueError:
        return False


class OuiDb:
    """Виробник за першими 3 байтами MAC. Джерела: завантажена база → системна (nmap/IEEE/wireshark) → вбудована."""

    def __init__(self, paths=None):
        self.map = {}
        self.source = "builtin"
        from .oui_builtin import EMBEDDED_OUI
        for vendor, prefixes in EMBEDDED_OUI.items():
            for p in prefixes:
                self.map[p] = vendor
        for path in paths if paths is not None else self.candidates():
            if path and os.path.exists(path):
                n = self.load_file(path)
                if n > 1000:
                    self.source = path
                    break

    @staticmethod
    def candidates():
        return [data_file(OUI_CACHE)] + list(SYSTEM_OUI)

    def load_file(self, path):
        n = 0
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = (re.match(r"^([0-9A-Fa-f]{6})\s+(.+)$", line)                         # nmap
                         or re.match(r"^([0-9A-Fa-f]{2}-[0-9A-Fa-f]{2}-[0-9A-Fa-f]{2})\s+\(hex\)\s+(.+)$", line)  # IEEE
                         or re.match(r"^([0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2})\s+\S+\s+(.+)$", line))  # wireshark
                    if m:
                        key = re.sub(r"[^0-9A-Fa-f]", "", m.group(1)).upper()
                        self.map.setdefault(key, m.group(2).strip())
                        n += 1
        except OSError:
            return 0
        return n

    def vendor(self, mac):
        try:
            mac = norm_mac(mac)
        except ValueError:
            return ""
        v = self.map.get(mac.replace(":", "")[:6].upper(), "")
        if not v and is_random_mac(mac):
            return "random (private) MAC"
        return v

    def __len__(self):
        return len(self.map)


def download_oui(progress=None):
    import urllib.request
    req = urllib.request.Request(OUI_URL, headers={"User-Agent": "dev-toolkit"})
    path = data_file(OUI_CACHE)
    with urllib.request.urlopen(req, timeout=30) as r:
        total = int(r.headers.get("Content-Length") or 0)
        chunks, got = [], 0
        while True:
            b = r.read(65536)
            if not b:
                break
            chunks.append(b)
            got += len(b)
            if progress and total:
                progress(int(got * 100 / total))
    data = b"".join(chunks)
    if data.count(b"\n") < 10000:
        raise RuntimeError("unexpected OUI file")
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return path


# ------------------------------------------------------------------ ping
_TIME_WORD = r"(?:time|час|время|zeit|temps|tiempo|czas)"       # Windows локалізує вивід ping
PING_TIME = re.compile(_TIME_WORD + r"\s*[=<]\s*([\d.,]+)\s*(?:ms|мс)", re.I)


def ping_cmd(host, timeout=1.0):
    t = max(1, int(round(timeout)))
    if IS_WIN:
        return ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
    if sys.platform == "darwin":
        return ["ping", "-c", "1", "-W", str(int(timeout * 1000)), host]
    return ["ping", "-c", "1", "-W", str(t), "-n", host]


def parse_ping(out):
    if re.search(_TIME_WORD + r"\s*<\s*1\s*(?:ms|мс)", out, re.I):
        return 0.5
    m = PING_TIME.search(out)
    return float(m.group(1).replace(",", ".")) if m else None


def ping(host, timeout=1.0):
    """Час відповіді, мс, або None. Через системний ping (ICMP без прав root)."""
    try:
        r = _run(ping_cmd(host, timeout), timeout + 3)
    except (OSError, subprocess.SubprocessError):
        return tcp_ping(host, timeout)
    return parse_ping(r.stdout) if r.returncode == 0 else None


def tcp_ping(host, timeout=1.0, ports=(80, 443, 22)):
    """Запасний «ping» через TCP: відмова в з'єднанні теж означає, що вузол живий."""
    for p in ports:
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, p), timeout=timeout):
                pass
            return (time.perf_counter() - t0) * 1000
        except ConnectionRefusedError:
            return (time.perf_counter() - t0) * 1000
        except OSError:
            continue
    return None


class PingStats:
    def __init__(self):
        self.sent = 0
        self.rtts = []

    def add(self, rtt):
        self.sent += 1
        if rtt is not None:
            self.rtts.append(rtt)

    @property
    def lost(self):
        return self.sent - len(self.rtts)

    def summary(self):
        if not self.sent:
            return {}
        r = self.rtts
        jitter = sum(abs(a - b) for a, b in zip(r, r[1:])) / (len(r) - 1) if len(r) > 1 else 0.0
        return {"sent": self.sent, "lost": self.lost, "loss": 100.0 * self.lost / self.sent,
                "min": min(r) if r else None, "avg": sum(r) / len(r) if r else None,
                "max": max(r) if r else None, "jitter": jitter}


# ------------------------------------------------------------------ трасування
def traceroute_cmd(host, max_hops=30):
    if IS_WIN:
        return ["tracert", "-d", "-h", str(max_hops), "-w", "1000", host]
    from shutil import which
    # у пайп ці утиліти пишуть блоками — без stdbuf рядки прийшли б лише в кінці
    pre = ["stdbuf", "-oL"] if which("stdbuf") else []
    if which("traceroute"):
        return pre + ["traceroute", "-n", "-q", "1", "-w", "1", "-m", str(max_hops), host]
    if which("tracepath"):
        return pre + ["tracepath", "-n", "-m", str(max_hops), host]
    return None


def parse_hop(line):
    """Рядок traceroute/tracert/tracepath → (номер, ip|None, мс|None) або None."""
    line = line.strip()
    m = re.match(r"^(\d+)[:?]?\s+(.*)$", line)
    if not m:
        return None
    n, rest = int(m.group(1)), m.group(2)
    if "no reply" in rest or re.fullmatch(r"(\*\s*)+(Request timed out\.)?", rest.strip()) or \
            rest.strip().startswith("Request timed out"):
        return (n, None, None)
    ipm = re.search(r"(\d+\.\d+\.\d+\.\d+)", rest)
    times = [float(t) for t in re.findall(r"([\d.]+)\s*ms", rest)]
    if "<1 ms" in rest or "<1ms" in rest:
        times.append(0.5)
    if not ipm:
        return None
    return (n, ipm.group(1), min(times) if times else None)


# ------------------------------------------------------------------ порти
def parse_ports(text):
    """'22,80,8000-8010' → [22, 80, 8000…8010]; 'common' → типові."""
    text = (text or "").strip().lower()
    if text in ("", "common", "типові"):
        return sorted(COMMON_PORTS)
    ports = set()
    for part in re.split(r"[,\s]+", text):
        if not part:
            continue
        if "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
            if not (1 <= a <= b <= 65535) or b - a > 20000:
                raise ValueError(part)
            ports.update(range(a, b + 1))
        else:
            p = int(part)
            if not 1 <= p <= 65535:
                raise ValueError(part)
            ports.add(p)
    return sorted(ports)


def probe_port(host, port, timeout=0.5, banner=True):
    """(відкритий?, банер). Банер — перший рядок, який сервіс надсилає сам (SSH, FTP, SMTP…) або на HTTP HEAD."""
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return False, ""
    text = ""
    if banner:
        try:
            s.settimeout(0.8)
            try:
                data = s.recv(256)
            except socket.timeout:
                s.sendall(b"HEAD / HTTP/1.0\r\n\r\n")
                data = s.recv(512)
            text = data.decode("utf-8", "replace")
            server = re.search(r"^Server:\s*(.+)$", text, re.M | re.I)
            first = text.strip().splitlines()[0] if text.strip() else ""
            text = (first + (f" · {server.group(1).strip()}" if server else ""))[:120]
        except OSError:
            pass
    s.close()
    return True, text


def scan_ports(host, ports, timeout=0.5, workers=128, on_result=None, stop=None, banner=True):
    """[(port, service, banner)] відкритих портів; on_result(done, total, item|None) для прогресу."""
    found = []
    done = 0
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(ports)))) as ex:
        futs = {ex.submit(probe_port, host, p, timeout, banner): p for p in ports}
        for f in as_completed(futs):
            if stop and stop():
                for x in futs:
                    x.cancel()
                break
            done += 1
            p = futs[f]
            ok, banner = f.result()
            item = (p, COMMON_PORTS.get(p, _service_name(p)), banner) if ok else None
            if item:
                found.append(item)
            if on_result:
                on_result(done, len(ports), item)
    return sorted(found)


def _service_name(port):
    try:
        return socket.getservbyport(port, "tcp")
    except OSError:
        return ""


# ------------------------------------------------------------------ пошук пристроїв
def reverse_name(ip, timeout=1.0):
    old = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        name = socket.gethostbyaddr(ip)[0]
        return "" if name == ip else name
    except (OSError, UnicodeError):
        return ""
    finally:
        socket.setdefaulttimeout(old)


def probe_host(ip, timeout=0.8):
    """(rtt_ms|None, [відкриті типові порти]) — ping, а якщо ICMP заблоковано, то TCP."""
    rtt = ping(ip, timeout)
    ports = []
    if rtt is None:
        for p in DISCOVERY_PORTS[:6]:
            t0 = time.perf_counter()
            try:
                with socket.create_connection((ip, p), timeout=min(timeout, 0.4)):
                    ports.append(p)
                rtt = rtt or (time.perf_counter() - t0) * 1000
            except ConnectionRefusedError:
                rtt = rtt or (time.perf_counter() - t0) * 1000
                break
            except OSError:
                pass
    return rtt, ports


def guess_kind(vendor, ports, name=""):
    v, n = (vendor or "").lower(), (name or "").lower()
    if "espressif" in v:
        return "ESP32 / ESP8266" + (" (camera)" if 81 in ports else "")
    if "raspberry" in v:
        return "Raspberry Pi"
    if "tuya" in v or "shelly" in n or "tasmota" in n:
        return "smart home"
    if 5555 in ports and 22 not in ports:
        return "Android / ADB"
    if 554 in ports:
        return "IP camera"
    if 8123 in ports:
        return "Home Assistant"
    if 6053 in ports:
        return "ESPHome"
    if 1883 in ports:
        return "MQTT broker"
    if 9100 in ports:
        return "printer"
    if 53 in ports or n.startswith(("router", "gateway", "_gateway")):
        return "router"
    if 445 in ports or 139 in ports:
        return "PC / NAS"
    if 22 in ports:
        return "Linux / SSH"
    return ""


def discover(targets, timeout=0.8, workers=96, on_host=None, on_progress=None, stop=None, oui=None):
    """Знайти живі вузли. on_host(dict) викликається для кожного знайденого (з будь-якого потоку)."""
    oui = oui or OuiDb()
    found = []
    done = 0

    def one(ip):
        rtt, ports = probe_host(ip, timeout)
        return ip, rtt, ports

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, ip) for ip in targets]
        for f in as_completed(futs):
            if stop and stop():
                for x in futs:
                    x.cancel()
                break
            done += 1
            ip, rtt, ports = f.result()
            if on_progress:
                on_progress(done, len(targets))
            if rtt is None:
                continue
            found.append({"ip": ip, "rtt": rtt, "ports": ports})
    # MAC з'являються в ARP-кеші після обміну пакетами; імена — зворотний DNS / mDNS роутера
    arp = arp_table()
    own = {ip for _n, ip, _net in local_networks()}

    def enrich(h):
        h["mac"] = arp.get(h["ip"], "")
        h["vendor"] = oui.vendor(h["mac"]) if h["mac"] else ""
        h["name"] = reverse_name(h["ip"])
        h["self"] = h["ip"] in own
        if h["self"]:
            h["vendor"] = h["vendor"] or "this PC"
        h["kind"] = guess_kind(h["vendor"], h["ports"], h["name"])
        return h

    with ThreadPoolExecutor(max_workers=32) as ex:
        out = list(ex.map(enrich, found))
    out.sort(key=lambda h: tuple(int(x) for x in h["ip"].split(".")))
    if on_host:
        for h in out:
            on_host(h)
    return out


# ------------------------------------------------------------------ Wake-on-LAN
def magic_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(norm_mac(mac).replace(":", "")) * 16


def broadcast_addresses():
    out = ["255.255.255.255"]
    for _n, _ip, net in local_networks():
        if net.prefixlen < 31:
            out.append(str(net.broadcast_address))
    return list(dict.fromkeys(out))


def wake(mac, targets=None, port=9):
    """Надіслати magic packet на всі широкомовні адреси (і, за бажання, на конкретну IP)."""
    pkt = magic_packet(mac)
    sent = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in targets or broadcast_addresses():
            for p in {port, 7, 9}:
                try:
                    s.sendto(pkt, (addr, p))
                    sent.append(f"{addr}:{p}")
                except OSError:
                    pass
    return sent


def os_name():
    return platform.system()
