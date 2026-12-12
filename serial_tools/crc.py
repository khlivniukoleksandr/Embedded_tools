"""CRC і контрольні суми без залежностей.

Параметри — за каталогом reveng (width, poly, init, refin, refout, xorout, check).
`check` — результат для ASCII-рядка "123456789"; використовується в самоперевірці."""
from core.i18n import _T
import hashlib
import struct
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class CrcSpec:
    name: str
    width: int
    poly: int
    init: int
    refin: bool
    refout: bool
    xorout: int
    check: int
    note: str = ""


CATALOG = [
    CrcSpec("CRC-8", 8, 0x07, 0x00, False, False, 0x00, 0xF4, "SMBus, ATM HEC"),
    CrcSpec("CRC-8/MAXIM (Dallas 1-Wire)", 8, 0x31, 0x00, True, True, 0x00, 0xA1, "DS18B20, iButton"),
    CrcSpec("CRC-8/SAE-J1850", 8, 0x1D, 0xFF, False, False, 0xFF, 0x4B, _T("Автомобільні шини")),
    CrcSpec("CRC-8/AUTOSAR", 8, 0x2F, 0xFF, False, False, 0xFF, 0xDF, ""),
    CrcSpec("CRC-8/NRSC-5 (Sensirion)", 8, 0x31, 0xFF, False, False, 0x00, 0xF7, "SHT3x, SCD4x, SGP"),
    CrcSpec("CRC-8/DVB-S2", 8, 0xD5, 0x00, False, False, 0x00, 0xBC, "CRSF/ELRS (ExpressLRS, Crossfire)"),
    CrcSpec("CRC-8/BLUETOOTH", 8, 0xA7, 0x00, True, True, 0x00, 0x26, ""),
    CrcSpec("CRC-16/MODBUS", 16, 0x8005, 0xFFFF, True, True, 0x0000, 0x4B37, "Modbus RTU"),
    CrcSpec("CRC-16/ARC (IBM)", 16, 0x8005, 0x0000, True, True, 0x0000, 0xBB3D, ""),
    CrcSpec("CRC-16/CCITT-FALSE (IBM-3740)", 16, 0x1021, 0xFFFF, False, False, 0x0000, 0x29B1, _T("Найпоширеніший 'CCITT'")),
    CrcSpec("CRC-16/XMODEM", 16, 0x1021, 0x0000, False, False, 0x0000, 0x31C3, "XMODEM, ZMODEM, ACORN"),
    CrcSpec("CRC-16/KERMIT (CCITT-TRUE)", 16, 0x1021, 0x0000, True, True, 0x0000, 0x2189, ""),
    CrcSpec("CRC-16/X-25 (IBM-SDLC)", 16, 0x1021, 0xFFFF, True, True, 0xFFFF, 0x906E, "HDLC, IrDA"),
    CrcSpec("CRC-16/MCRF4XX", 16, 0x1021, 0xFFFF, True, True, 0x0000, 0x6F91, _T("MAVLink (X.25 без xorout)")),
    CrcSpec("CRC-16/USB", 16, 0x8005, 0xFFFF, True, True, 0xFFFF, 0xB4C8, ""),
    CrcSpec("CRC-16/DNP", 16, 0x3D65, 0x0000, True, True, 0xFFFF, 0xEA82, ""),
    CrcSpec("CRC-16/AUG-CCITT (SPI-FUJITSU)", 16, 0x1021, 0x1D0F, False, False, 0x0000, 0xE5CC, ""),
    CrcSpec("CRC-16/BUYPASS (UMTS)", 16, 0x8005, 0x0000, False, False, 0x0000, 0xFEE8, ""),
    CrcSpec("CRC-24/OPENPGP", 24, 0x864CFB, 0xB704CE, False, False, 0x000000, 0x21CF02, ""),
    CrcSpec("CRC-24/BLE", 24, 0x00065B, 0x555555, True, True, 0x000000, 0xC25A56, ""),
    CrcSpec("CRC-24/LTE-A (CRC-24Q)", 24, 0x864CFB, 0x000000, False, False, 0x000000, 0xCDE703, "RTCM3, Qualcomm"),
    CrcSpec("CRC-32 (ISO-HDLC, zlib)", 32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0xFFFFFFFF, 0xCBF43926, "Ethernet, ZIP, PNG"),
    CrcSpec("CRC-32/MPEG-2 (STM32 HW CRC)", 32, 0x04C11DB7, 0xFFFFFFFF, False, False, 0x00000000, 0x0376E6E7,
            _T("Апаратний CRC-блок STM32 за замовчуванням (по байтах)")),
    CrcSpec("CRC-32/BZIP2", 32, 0x04C11DB7, 0xFFFFFFFF, False, False, 0xFFFFFFFF, 0xFC891918, ""),
    CrcSpec("CRC-32C (Castagnoli)", 32, 0x1EDC6F41, 0xFFFFFFFF, True, True, 0xFFFFFFFF, 0xE3069283, "iSCSI, ext4, Btrfs"),
    CrcSpec("CRC-32/JAMCRC", 32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0x00000000, 0x340BC6D9, ""),
    CrcSpec("CRC-32/POSIX (cksum)", 32, 0x04C11DB7, 0x00000000, False, False, 0xFFFFFFFF, 0x765E7680, ""),
    CrcSpec("CRC-32Q (AIXM)", 32, 0x814141AB, 0x00000000, False, False, 0x00000000, 0x3010BF7F, ""),
    CrcSpec("CRC-64/ECMA-182", 64, 0x42F0E1EBA9EA3693, 0x0, False, False, 0x0, 0x6C40DF5F0B497347, ""),
    CrcSpec("CRC-64/XZ", 64, 0x42F0E1EBA9EA3693, 0xFFFFFFFFFFFFFFFF, True, True, 0xFFFFFFFFFFFFFFFF,
            0x995DC9BBDF1939FA, "xz, 7-Zip"),
]

BY_NAME = {s.name: s for s in CATALOG}


def _reflect(v, width):
    r = 0
    for _ in range(width):
        r = (r << 1) | (v & 1)
        v >>= 1
    return r


_TABLES = {}


def _table(spec):
    key = (spec.width, spec.poly, spec.refin)
    t = _TABLES.get(key)
    if t is not None:
        return t
    w, mask = spec.width, (1 << spec.width) - 1
    t = []
    if spec.refin:
        rpoly = _reflect(spec.poly, w)
        for i in range(256):
            c = i
            for _ in range(8):
                c = (c >> 1) ^ rpoly if c & 1 else c >> 1
            t.append(c & mask)
    else:
        top = 1 << (w - 1)
        for i in range(256):
            if w >= 8:
                c = i << (w - 8)
                for _ in range(8):
                    c = ((c << 1) ^ spec.poly) if c & top else (c << 1)
                t.append(c & mask)
            else:
                t.append(None)
    _TABLES[key] = t
    return t


def crc_compute(spec, data: bytes) -> int:
    w, mask = spec.width, (1 << spec.width) - 1
    t = _table(spec)
    if spec.refin:
        crc = _reflect(spec.init, w)
        for b in data:
            crc = (crc >> 8) ^ t[(crc ^ b) & 0xFF]
        if not spec.refout:
            crc = _reflect(crc, w)
    else:
        crc = spec.init
        shift = w - 8
        for b in data:
            crc = ((crc << 8) & mask) ^ t[((crc >> shift) ^ b) & 0xFF]
        if spec.refout:
            crc = _reflect(crc, w)
    return (crc ^ spec.xorout) & mask


def custom_spec(width, poly, init, refin, refout, xorout):
    s = CrcSpec(_T("Власний"), int(width), int(poly), int(init), bool(refin), bool(refout), int(xorout), 0)
    probe = crc_compute(s, b"123456789")
    return CrcSpec(_T("Власний"), s.width, s.poly, s.init, s.refin, s.refout, s.xorout, probe)


def stm32_hw_crc32(data: bytes) -> int:
    """Як рахує апаратний CRC-блок STM32 (F1/F4 тощо): слова по 32 біти little-endian,
    без віддзеркалення, init 0xFFFFFFFF. Дані доповнюються нулями до кратності 4."""
    if len(data) % 4:
        data = data + b"\x00" * (4 - len(data) % 4)
    spec = BY_NAME["CRC-32/MPEG-2 (STM32 HW CRC)"]
    words = b"".join(struct.pack(">I", w) for (w,) in struct.iter_unpack("<I", data))
    return crc_compute(spec, words)


# ---------------------------- прості контрольні суми ----------------------------

def sum8(d):
    return sum(d) & 0xFF


def sum8_twos(d):
    """Доповнення до двох (Intel HEX, NMEA-подібні протоколи): sum(data)+chk == 0 (mod 256)."""
    return (-sum(d)) & 0xFF


def xor8(d):
    x = 0
    for b in d:
        x ^= b
    return x


def sum16(d):
    return sum(d) & 0xFFFF


def fletcher16(d):
    a = b = 0
    for x in d:
        a = (a + x) % 255
        b = (b + a) % 255
    return (b << 8) | a


def fletcher32(d):
    if len(d) % 2:
        d = d + b"\x00"
    a = b = 0
    for i in range(0, len(d), 2):
        a = (a + (d[i] | (d[i + 1] << 8))) % 65535
        b = (b + a) % 65535
    return (b << 16) | a


def adler32(d):
    return zlib.adler32(d) & 0xFFFFFFFF


def internet_checksum(d):
    """RFC 1071 (IP/UDP/TCP/ICMP)."""
    if len(d) % 2:
        d = d + b"\x00"
    s = 0
    for i in range(0, len(d), 2):
        s += (d[i] << 8) | d[i + 1]
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


CHECKSUMS = [
    ("SUM-8", 8, sum8, _T("Сума байтів mod 256")),
    ("SUM-8 (доповнення до 2)", 8, sum8_twos, _T("Intel HEX, багато UART-протоколів")),
    ("XOR-8 (LRC)", 8, xor8, _T("NMEA 0183 ($...*XX), Modbus ASCII-подібні")),
    ("SUM-16", 16, sum16, ""),
    ("Fletcher-16", 16, fletcher16, ""),
    ("Fletcher-32", 32, fletcher32, ""),
    ("Adler-32", 32, adler32, "zlib"),
    ("Internet (RFC 1071)", 16, internet_checksum, "IP/UDP/TCP"),
    ("STM32 HW CRC-32 (слова LE)", 32, stm32_hw_crc32, _T("Збігається з HAL_CRC_Calculate на 32-бітних словах")),
]

HASHES = ["md5", "sha1", "sha256", "sha512"]


def hash_hex(name, data):
    return hashlib.new(name, data).hexdigest()


def all_results(data: bytes):
    """[(назва, ширина_біт, значення, примітка)] — усі CRC і контрольні суми одразу."""
    out = [(s.name, s.width, crc_compute(s, data), s.note) for s in CATALOG]
    out += [(n, w, f(data), note) for n, w, f, note in CHECKSUMS]
    return out


def fmt_value(value, width):
    digits = max(2, (width + 3) // 4)
    return f"0x{value:0{digits}X}"


def value_bytes(value, width, little=True):
    n = max(1, (width + 7) // 8)
    return value.to_bytes(n, "little" if little else "big")


def nmea_checksum(sentence: str) -> str:
    """'$GPGGA,...' або 'GPGGA,...' → 'XX' (XOR між $ і *)."""
    s = sentence.strip()
    if s.startswith("$") or s.startswith("!"):
        s = s[1:]
    if "*" in s:
        s = s.split("*", 1)[0]
    return f"{xor8(s.encode('ascii', 'ignore')):02X}"


def self_test():
    bad = []
    for s in CATALOG:
        v = crc_compute(s, b"123456789")
        if v != s.check:
            bad.append((s.name, hex(v), hex(s.check)))
    if crc_compute(BY_NAME["CRC-32 (ISO-HDLC, zlib)"], b"hello") != zlib.crc32(b"hello"):
        bad.append(("zlib-compare", "", ""))
    return bad
