"""Обгортки над flashrom (програматор SPI-flash) і sigrok-cli (логічний аналізатор), розбір VCD."""
from core.i18n import _T
import re
import shutil

FLASHROM_PROGRAMMERS = [
    ("ch341a_spi", _T("CH341A (чорний/зелений програматор)")),
    ("ft2232_spi:type=232H", "FT232H"),
    ("ft2232_spi:type=2232H,port=A", _T("FT2232H, порт A")),
    ("buspirate_spi:dev={port},spispeed=1M", "Bus Pirate"),
    ("serprog:dev={port}:4000000", "serprog (Arduino / Pico / STM32)"),
    ("linux_spi:dev=/dev/spidev0.0,spispeed=8000", "Linux spidev (Raspberry Pi)"),
    ("dediprog", "Dediprog SF100/SF600"),
    ("usbblaster_spi", "Altera USB-Blaster"),
]


def flashrom():
    return shutil.which("flashrom")


def flashrom_args(programmer, port="", chip="", action="probe", path=""):
    p = programmer.replace("{port}", port or "/dev/ttyUSB0")
    a = ["-p", p]
    if chip:
        a += ["-c", chip]
    if action == "read":
        a += ["-r", path]
    elif action == "write":
        a += ["-w", path]
    elif action == "verify":
        a += ["-v", path]
    elif action == "erase":
        a += ["-E"]
    return a


def flashrom_found(output):
    """→ [(назва чипа, розмір КБ)]."""
    return [(m.group(1), int(m.group(2))) for m in
            re.finditer(r'Found .*? flash chip "([^"]+)" \((\d+) kB', output)]


def flashrom_explain(output):
    low = output.lower()
    if "multiple flash chip definitions match" in low:
        names = re.findall(r'"([^"]+)"', output.split("match the detected chip", 1)[-1])[:8]
        return _T("Знайдено кілька сумісних визначень — оберіть чип вручну: ") + ", ".join(names)
    if "no eeprom/flash device found" in low:
        return _T("Чип не знайдено: перевірте орієнтацію прищіпки (1-й пін — червоний дріт), живлення 3.3 В " \
               "(не 5 В для 3.3-вольтових чипів!), і що МК на платі не тримає шину")
    if "couldn't open device" in low or "permission" in low:
        return _T("Немає прав на програматор — udev-правило на сторінці «USB і доступ»")
    if "verify failed" in low:
        return _T("Верифікація не пройшла — дані відрізняються. Повторіть запис з повним стиранням")
    return ""


def flashrom_progress(line):
    m = re.search(r"(Reading|Erasing|Writing|Verifying)[^\d]*(\d+)%", line)
    return (m.group(1), int(m.group(2))) if m else None


# ------------------------------ sigrok ------------------------------
def sigrok():
    return shutil.which("sigrok-cli")


def sigrok_scan_parse(output):
    """'fx2lafw - Saleae Logic with 8 channels: D0 D1 …' → [(driver_conn, опис, канали)]."""
    out = []
    for ln in output.splitlines():
        m = re.match(r"^(\S+?)(?::conn=(\S+))?\s+-\s+(.+?)(?: with (\d+) channels?: (.*))?$", ln.strip())
        if m:
            drv = m.group(1) + (f":conn={m.group(2)}" if m.group(2) else "")
            chans = (m.group(5) or "").split()
            out.append((drv, m.group(3), chans))
    return out


DECODERS = {
    "uart": ("UART", "uart:rx={ch}:baudrate={baud}", "uart=rx-data"),
    "i2c": ("I2C", "i2c:scl={ch}:sda={ch2}", "i2c"),
    "spi": ("SPI", "spi:clk={ch}:mosi={ch2}:miso={ch3}:cs={ch4}", "spi"),
    "can": ("CAN", "can:can_rx={ch}:bitrate={baud}", "can"),
    "onewire": ("1-Wire", "onewire_link:owr={ch},onewire_network", "onewire_network"),
    "ws2812": ("WS2812 (NeoPixel)", "rgb_led_ws281x:din={ch}", "rgb_led_ws281x"),
    "ir_nec": (_T("ІЧ NEC"), "ir_nec:ir={ch}", "ir_nec"),
}


def sigrok_args(driver, samplerate, samples, channels, out_vcd):
    a = ["-d", driver, "--config", f"samplerate={samplerate}", "--samples", str(samples)]
    if channels:
        a += ["-C", ",".join(channels)]
    a += ["-O", "vcd", "-o", out_vcd]
    return a


def sigrok_decode_args(vcd, decoder, params):
    _name, pd, ann = DECODERS[decoder]
    return ["-i", vcd, "-I", "vcd", "-P", pd.format(**params), "-A", ann]


def parse_vcd(text):
    """→ (timescale_s, {канал: [(t, 0/1)]}, кінцевий час)."""
    scale = 1e-9
    ids = {}
    m = re.search(r"\$timescale\s+(\d+)\s*(s|ms|us|ns|ps)\s+\$end", text)
    if m:
        scale = int(m.group(1)) * {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12}[m.group(2)]
    for m in re.finditer(r"\$var\s+\w+\s+\d+\s+(\S+)\s+(\S+)\s+\$end", text):
        ids[m.group(1)] = m.group(2)
    data = {name: [] for name in ids.values()}
    body = text.split("$enddefinitions $end", 1)[-1]
    t = 0
    for tok in body.split():
        if tok.startswith("#"):
            t = int(tok[1:])
        elif tok[0] in "01xz" and tok[1:] in ids:
            data[ids[tok[1:]]].append((t, 1 if tok[0] == "1" else 0))
    return scale, data, t
