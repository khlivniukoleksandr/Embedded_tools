"""ESP32: таблиця розділів (bin ↔ CSV, перевірка), розбір NVS, eFuse (espefuse) і розбір core dump без gdb.
Без Qt — тестується окремо. Операції з платою отримують job (FirmwareJob) і порт."""
from core.i18n import _T, _TF
import base64
import hashlib
import json
import os
import re
import struct
import tempfile
import zlib
from dataclasses import dataclass, field

PT_OFFSET = 0x8000
PT_MAX = 0xC00
PT_MAGIC = b"\xAA\x50"
PT_MD5_MAGIC = b"\xEB\xEB"

TYPES = {"app": 0x00, "data": 0x01, "bootloader": 0x02, "partition_table": 0x03}
SUBTYPES = {
    0x00: {"factory": 0x00, "test": 0x20, **{f"ota_{i}": 0x10 + i for i in range(16)}},
    0x01: {"ota": 0x00, "phy": 0x01, "nvs": 0x02, "coredump": 0x03, "nvs_keys": 0x04, "efuse": 0x05,
           "undefined": 0x06, "esphttpd": 0x80, "fat": 0x81, "spiffs": 0x82, "littlefs": 0x83},
    0x02: {"primary": 0x00, "ota": 0x01},
    0x03: {"primary": 0x00, "ota": 0x01},
}
FLAGS = {"encrypted": 0x1, "readonly": 0x2}
ALIGN = {0x00: 0x10000, 0x01: 0x1000, 0x02: 0x1000, 0x03: 0x1000}
COLORS = {"app": "#3b82f6", "nvs": "#22c55e", "ota": "#a855f7", "phy": "#f59e0b", "coredump": "#ef4444",
          "spiffs": "#14b8a6", "littlefs": "#14b8a6", "fat": "#14b8a6", "nvs_keys": "#84cc16", "data": "#64748b"}


def type_name(t):
    return next((k for k, v in TYPES.items() if v == t), f"0x{t:02x}")


def subtype_name(t, st):
    return next((k for k, v in SUBTYPES.get(t, {}).items() if v == st), f"0x{st:02x}")


def parse_num(s):
    """'0x9000', '24K', '1M', '4096' → int; '' → None."""
    s = str(s).strip()
    if not s:
        return None
    m = re.fullmatch(r"(0x[0-9a-fA-F]+|\d+)\s*([kKmM]?)", s)
    if not m:
        raise ValueError(_TF('не число: {0!r}', s))
    v = int(m.group(1), 0)
    return v * {"": 1, "k": 1024, "m": 1024 * 1024}[m.group(2).lower()]


def fmt_size(n):
    if n % (1024 * 1024) == 0:
        return f"{n // (1024 * 1024)}M"
    if n % 1024 == 0:
        return f"{n // 1024}K"
    return f"0x{n:x}"


@dataclass
class Partition:
    name: str
    type: int
    subtype: int
    offset: int
    size: int
    flags: int = 0

    @property
    def end(self):
        return self.offset + self.size

    @property
    def type_text(self):
        return type_name(self.type)

    @property
    def subtype_text(self):
        return subtype_name(self.type, self.subtype)

    @property
    def flags_text(self):
        return ":".join(k for k, v in FLAGS.items() if self.flags & v)

    @property
    def color(self):
        if self.type == 0x00:
            return COLORS["app"]
        return COLORS.get(self.subtype_text, COLORS["data"])


# ------------------------------ таблиця розділів ------------------------------
def parse_pt_bin(data):
    """→ (partitions, md5_ok | None). Кидає ValueError, якщо це не таблиця розділів."""
    parts = []
    md5_ok = None
    for i in range(0, min(len(data), PT_MAX), 32):
        e = data[i:i + 32]
        if len(e) < 32 or e == b"\xFF" * 32:
            break
        if e[:2] == PT_MD5_MAGIC:
            md5_ok = hashlib.md5(data[:i]).digest() == e[16:32]
            continue
        if e[:2] != PT_MAGIC:
            if not parts:
                raise ValueError(_T("Це не таблиця розділів ESP (немає підпису 0xAA50 на початку)"))
            break
        t, st, off, size, name, flags = struct.unpack("<BBLL16sL", e[2:])
        parts.append(Partition(name.split(b"\x00")[0].decode("utf-8", "replace"), t, st, off, size, flags))
    if not parts:
        raise ValueError(_T("Таблиця розділів порожня"))
    return parts, md5_ok


def build_pt_bin(parts, with_md5=True):
    out = bytearray()
    for p in parts:
        name = p.name.encode("utf-8")[:16]
        out += PT_MAGIC + struct.pack("<BBLL16sL", p.type, p.subtype, p.offset, p.size, name.ljust(16, b"\x00"),
                                      p.flags)
    if with_md5:
        out += PT_MD5_MAGIC + b"\xFF" * 14 + hashlib.md5(bytes(out)).digest()
    if len(out) > PT_MAX - 32:
        raise ValueError(_T("Забагато розділів для таблиці 0xC00 байт"))
    return bytes(out + b"\xFF" * (PT_MAX - len(out)))


def parse_pt_csv(text, pt_offset=PT_OFFSET):
    """CSV у форматі ESP-IDF: Name, Type, SubType, Offset, Size, Flags. Порожній offset — автоматично."""
    parts = []
    cur = pt_offset + 0x1000
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split(",")]
        cols += [""] * (6 - len(cols))
        name, ts, sts, offs, sizes, flags = cols[:6]
        try:
            t = TYPES[ts] if ts in TYPES else parse_num(ts)
            if t is None:
                raise ValueError(_T("не вказано тип"))
            st = SUBTYPES.get(t, {}).get(sts)
            if st is None:
                st = parse_num(sts) if sts else 0
            off = parse_num(offs)
            if off is None:
                a = ALIGN.get(t, 0x1000)
                off = (cur + a - 1) // a * a
            size = parse_num(sizes)
            if not size:
                raise ValueError(_T("не вказано розмір"))
            fl = 0
            for f in filter(None, (x.strip() for x in flags.split(":"))):
                if f not in FLAGS:
                    raise ValueError(_TF('невідомий прапорець {0}', f))
                fl |= FLAGS[f]
        except (ValueError, KeyError) as e:
            raise ValueError(_TF('Рядок {0}: {1}', ln, e)) from None
        parts.append(Partition(name, t, st, off, size, fl))
        cur = off + size
    return parts


def to_csv(parts):
    lines = ["# Name,   Type, SubType, Offset,  Size, Flags"]
    for p in parts:
        lines.append(f"{p.name},{p.type_text},{p.subtype_text},0x{p.offset:x},{fmt_size(p.size)},{p.flags_text}")
    return "\n".join(lines) + "\n"


def validate(parts, flash_size=None, pt_offset=PT_OFFSET):
    """→ список (рівень, текст)."""
    out = []
    names = set()
    for p in parts:
        if p.name in names:
            out.append(("err", _TF('Назва «{0}» повторюється', p.name)))
        names.add(p.name)
        if len(p.name.encode()) > 16:
            out.append(("err", _TF('«{0}»: назва довша за 16 байт', p.name)))
        a = ALIGN.get(p.type, 0x1000)
        if p.offset % a:
            out.append(("err", _TF('«{0}»: зсув 0x{1:x} не вирівняний на 0x{2:x}', p.name, p.offset, a)))
        if p.type == 0x00 and p.size % 0x1000:
            out.append(("warn", _TF('«{0}»: розмір app бажано кратний 4K', p.name)))
        if p.offset < pt_offset + 0x1000 and p.type not in (0x02, 0x03):
            out.append(("err", _TF('«{0}» перекриває бутлоадер / таблицю розділів (до 0x{1:x})', p.name, pt_offset + 0x1000)))
        if flash_size and p.end > flash_size:
            out.append(("err", _TF('«{0}» виходить за межі flash ({1})', p.name, fmt_size(flash_size))))
    srt = sorted(parts, key=lambda p: p.offset)
    for a, b in zip(srt, srt[1:]):
        if b.offset < a.end:
            out.append(("err", _TF('«{0}» і «{1}» перекриваються', a.name, b.name)))
    apps = [p for p in parts if p.type == 0x00]
    if not apps:
        out.append(("err", _T("Немає жодного app-розділу")))
    otas = [p for p in apps if 0x10 <= p.subtype <= 0x1F]
    if otas and not any(p.type == 0x01 and p.subtype == 0x00 for p in parts):
        out.append(("err", _T("Є OTA-розділи, але немає розділу otadata (data, ota)")))
    if not any(p.type == 0x01 and p.subtype == 0x02 for p in parts):
        out.append(("warn", _T("Немає розділу nvs — Wi-Fi/BLE і Preferences не працюватимуть")))
    if not out:
        out.append(("ok", _T("Таблиця коректна")))
    return out


def find(parts, type_, subtype=None, name=None):
    for p in parts:
        if p.type == type_ and (subtype is None or p.subtype == subtype) and (name is None or p.name == name):
            return p
    return None


# ------------------------------ NVS ------------------------------
NVS_PAGE = 4096
NVS_ENTRIES = 126
NVS_TYPES = {0x01: ("u8", "<B"), 0x11: ("i8", "<b"), 0x02: ("u16", "<H"), 0x12: ("i16", "<h"),
             0x04: ("u32", "<I"), 0x14: ("i32", "<i"), 0x08: ("u64", "<Q"), 0x18: ("i64", "<q"),
             0x21: ("string", None), 0x41: ("blob", None), 0x42: ("blob_data", None), 0x48: ("blob_index", None)}
PAGE_STATES = {0xFFFFFFFF: "empty", 0xFFFFFFFE: "active", 0xFFFFFFFC: "full", 0xFFFFFFF8: "freeing",
               0xFFFFFFF0: "corrupt"}


@dataclass
class NvsEntry:
    namespace: str
    key: str
    type: str
    value: object
    page: int
    index: int
    crc_ok: bool = True

    @property
    def value_text(self):
        v = self.value
        if isinstance(v, (bytes, bytearray)):
            txt = v.hex(" ")
            return (txt[:180] + _TF(' … ({0} Б)', len(v))) if len(v) > 60 else txt
        return str(v)


def _crc(data):
    return zlib.crc32(bytes(data), 0xFFFFFFFF) & 0xFFFFFFFF


def parse_nvs(data):
    """→ (entries, pages_info). Ураховує тільки записані (не стерті) записи, новіші сторінки перекривають старші."""
    pages = []
    for pi in range(len(data) // NVS_PAGE):
        page = data[pi * NVS_PAGE:(pi + 1) * NVS_PAGE]
        state, seq, ver = struct.unpack_from("<IIB", page, 0)
        pages.append((pi, state, seq, ver, page))
    info = [{"index": pi, "state": PAGE_STATES.get(st, f"0x{st:08x}"), "seq": seq, "version": 2 if ver == 0xFE else 1}
            for pi, st, seq, ver, _ in pages]
    live = sorted((p for p in pages if p[1] in (0xFFFFFFFE, 0xFFFFFFFC)), key=lambda p: p[2])
    ns_names = {0: ""}
    raw = []         # (ns, key, type, value, page, idx, crc_ok, chunk_index)
    for pi, _st, _seq, _ver, page in live:
        bitmap = page[32:64]
        i = 0
        while i < NVS_ENTRIES:
            bits = (bitmap[i // 4] >> ((i % 4) * 2)) & 0b11
            off = 64 + i * 32
            e = page[off:off + 32]
            if bits != 0b10:
                i += 1
                continue
            ns, typ, span, chunk = e[0], e[1], e[2], e[3]
            crc = struct.unpack_from("<I", e, 4)[0]
            crc_ok = _crc(e[0:4] + e[8:32]) == crc
            key = e[8:24].split(b"\x00")[0].decode("utf-8", "replace")
            d = e[24:32]
            span = max(1, span)
            tname, fmt = NVS_TYPES.get(typ, (f"0x{typ:02x}", None))
            value = None
            if fmt:
                value = struct.unpack_from(fmt, d, 0)[0]
            elif typ in (0x21, 0x41, 0x42):
                size = struct.unpack_from("<H", d, 0)[0]
                dcrc = struct.unpack_from("<I", d, 4)[0]
                payload = page[off + 32:off + 32 + (span - 1) * 32][:size]
                if _crc(payload) != dcrc:
                    crc_ok = False
                value = payload.split(b"\x00")[0].decode("utf-8", "replace") if typ == 0x21 else payload
            elif typ == 0x48:
                size, count, start = struct.unpack_from("<IBB", d, 0)
                value = {"size": size, "chunks": count, "start": start}
            if ns == 0 and typ == 0x01:
                ns_names[value] = key
            else:
                raw.append((ns, key, typ, tname, value, pi, i, crc_ok, chunk))
            i += span
    latest = {}
    blobs = {}
    for ns, key, typ, tname, value, pi, idx, ok, chunk in raw:
        if typ == 0x42:
            blobs.setdefault((ns, key), {})[chunk] = value
            continue
        latest[(ns, key)] = (typ, tname, value, pi, idx, ok)
    out = []
    for (ns, key), (typ, tname, value, pi, idx, ok) in latest.items():
        if typ == 0x48:
            chunks = blobs.get((ns, key), {})
            start, count = value["start"], value["chunks"]
            payload = b"".join(chunks.get(start + c, b"") for c in range(count))
            ok = ok and len(payload) == value["size"]
            tname, value = "blob", payload
        out.append(NvsEntry(ns_names.get(ns, f"#{ns}"), key, tname, value, pi, idx, ok))
    out.sort(key=lambda e: (e.namespace, e.key))
    return out, info


def nvs_to_csv(entries):
    """Експорт у CSV формату nvs_partition_gen (key,type,encoding,value)."""
    enc = {"u8": "u8", "i8": "i8", "u16": "u16", "i16": "i16", "u32": "u32", "i32": "i32", "u64": "u64",
           "i64": "i64", "string": "string", "blob": "hex2bin"}
    lines = ["key,type,encoding,value"]
    cur = None
    for e in entries:
        if e.namespace != cur:
            lines.append(f"{e.namespace},namespace,,")
            cur = e.namespace
        if e.type not in enc:
            continue
        v = e.value.hex() if isinstance(e.value, (bytes, bytearray)) else str(e.value)
        if e.type == "string" and ("," in v or '"' in v):
            v = '"' + v.replace('"', '""') + '"'
        lines.append(f"{e.key},data,{enc[e.type]},{v}")
    return "\n".join(lines) + "\n"


def generate_nvs(csv_text, size):
    """CSV (key,type,encoding,value) → bin через офіційний esp-idf-nvs-partition-gen."""
    from esp_idf_nvs_partition_gen import nvs_partition_gen as gen
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "in.csv")
        dst = os.path.join(d, "out.bin")
        with open(src, "w", encoding="utf-8") as f:
            f.write(csv_text)
        args = SimpleNamespace(input=src, output=dst, size=hex(size), version=2, outdir=d, keygen=False,
                               inputkey=None, keyfile=None, key_protect_hmac=False, kp_hmac_keygen=False,
                               kp_hmac_keyfile=None, kp_hmac_inputkey=None)
        gen.generate(args, is_encr_enabled=False, encr_key=None)
        with open(dst, "rb") as f:
            return f.read()


# ------------------------------ eFuse ------------------------------
def parse_efuse_json(text):
    """Вивід `espefuse summary --format json` → список груп [(категорія, [(name, value, rw, description)])]."""
    data = json.loads(text)
    groups = {}
    for name, v in data.items():
        if not isinstance(v, dict):
            continue
        cat = v.get("category", "other")
        rw = ("R" if v.get("readable", True) else "-") + ("/W" if v.get("writeable", True) else "/-")
        val = v.get("value")
        if isinstance(val, bool):
            val = "True" if val else "False"
        groups.setdefault(cat, []).append((name, str(val), rw, v.get("description", ""), v.get("block", "")))
    order = ["identity", "calibration", "config", "flash", "security", "usb", "jtag", "wdt", "mac", "other"]
    return sorted(groups.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 99, kv[0]))


EFUSE_IMPORTANT = ("FLASH_CRYPT_CNT", "SPI_BOOT_CRYPT_CNT", "SECURE_BOOT_EN", "ABS_DONE_0", "ABS_DONE_1",
                   "JTAG_DISABLE", "DIS_PAD_JTAG", "DIS_USB_JTAG", "SOFT_DIS_JTAG", "DIS_DOWNLOAD_MODE",
                   "ENABLE_SECURITY_DOWNLOAD", "SECURE_VERSION", "WAFER_VERSION_MAJOR", "WAFER_VERSION_MINOR",
                   "CHIP_PACKAGE", "MAC", "FLASH_TYPE", "VDD_SPI_FORCE", "VDD_SPI_TIEH")


def efuse_warnings(groups):
    """Короткі висновки: шифрування flash, secure boot, JTAG."""
    flat = {n: v for _, items in groups for n, v, *_ in items}
    out = []
    for k in ("FLASH_CRYPT_CNT", "SPI_BOOT_CRYPT_CNT"):
        if k in flat:
            v = str(flat[k]).strip()
            if v.lower().startswith("enable"):        # ESP32-C3/S3 показують текст Enable/Disable
                on = True
            elif v.lower().startswith("disable"):
                on = False
            else:
                try:
                    on = bin(int(v.split()[0], 0)).count("1") % 2 == 1
                except ValueError:
                    continue
            out.append(("warn" if on else "ok", _T("Шифрування flash УВІМКНЕНО") if on else _T("Шифрування flash вимкнено")))
    for k in ("SECURE_BOOT_EN", "ABS_DONE_0", "ABS_DONE_1"):
        if flat.get(k) == "True":
            out.append(("warn", _TF('Secure Boot увімкнено ({0})', k)))
    for k in ("JTAG_DISABLE", "DIS_PAD_JTAG"):
        if flat.get(k) == "True":
            out.append(("info", _TF('JTAG вимкнено назавжди ({0})', k)))
    if flat.get("DIS_DOWNLOAD_MODE") == "True":
        out.append(("err", _T("Режим завантаження (UART-загрузчик) вимкнено назавжди")))
    return out


# ------------------------------ core dump ------------------------------
CORE_START = "CORE DUMP START"
CORE_END = "CORE DUMP END"
XTENSA_CAUSES = {0: "IllegalInstruction", 2: "InstructionFetchError", 3: "LoadStoreError", 6: "IntegerDivideByZero",
                 9: "LoadStoreAlignment", 20: "InstFetchProhibited", 28: "LoadProhibited", 29: "StoreProhibited"}
RISCV_CAUSES = {0: "Instruction address misaligned", 1: "Instruction access fault", 2: "Illegal instruction",
                3: "Breakpoint", 4: "Load address misaligned", 5: "Load access fault",
                6: "Store address misaligned", 7: "Store access fault", 8: "ECALL from U", 11: "ECALL from M"}


def extract_b64_from_log(text):
    """Блок між «CORE DUMP START» і «CORE DUMP END» з логу UART → bytes або None."""
    i = text.find(CORE_START)
    j = text.find(CORE_END, i + 1)
    if i < 0 or j < 0:
        return None
    body = text[i:j].split("\n", 1)[1] if "\n" in text[i:j] else ""
    b64 = "".join(ln.strip() for ln in body.splitlines() if ln.strip() and "=====" not in ln)
    b64 = re.sub(r"^[^A-Za-z0-9+/=]*", "", b64)
    try:
        return base64.b64decode(b64)
    except ValueError:
        return None


@dataclass
class CoreTask:
    tcb: int
    name: str
    pc: int
    ret: int
    sp: int
    crashed: bool = False
    status: str = ""


@dataclass
class CoreInfo:
    version: str = ""
    arch: str = ""
    tasks: list = field(default_factory=list)
    cause: str = ""
    excvaddr: int | None = None
    panic: str = ""
    app_sha: str = ""
    core_elf: str = ""
    sha_mismatch: str = ""


def _machine_of(elf_path):
    with open(elf_path, "rb") as f:
        head = f.read(20)
    if head[:4] != b"\x7fELF":
        raise ValueError(_T("Файл програми не ELF"))
    return struct.unpack_from("<H", head, 18)[0]


def is_empty_flash(raw):
    return not raw or raw[:64] == b"\xFF" * min(64, len(raw))


def decode_coredump(raw, app_elf=None, machine=None):
    """raw — вміст розділу coredump або декодований base64. → CoreInfo (без gdb: задачі, PC, причина).

    app_elf потрібен для перевірки, що дамп від цієї прошивки; machine (94 — Xtensa, 243 — RISC-V) можна задати
    без ELF."""
    from esp_coredump.corefile.elf import ESPCoreDumpElfFile, EspTaskStatus
    from esp_coredump.corefile.loader import ESPCoreDumpFileLoader
    if is_empty_flash(raw):
        raise ValueError(_T("Розділ coredump порожній — після останнього прошивання падінь із дампом не було"))
    em = machine or (_machine_of(app_elf) if app_elf else None)
    with tempfile.NamedTemporaryFile("wb", suffix=".bin", delete=False) as f:
        f.write(raw)
        src = f.name
    mismatch = ""
    try:
        loader = ESPCoreDumpFileLoader(src, is_b64=False)
        if em is None:
            em = 94 if loader.chip_ver in loader.XTENSA_CHIPS else 243
        try:
            loader.create_corefile(exe_name=app_elf, e_machine=em)
        except Exception as e:      # ESPCoreDumpLoaderError: SHA прошивки не збігається
            if "SHA256" not in str(e):
                raise
            mismatch = str(e)
            loader.create_corefile(exe_name=None, e_machine=em)
        core = ESPCoreDumpElfFile(loader.core_elf_file)
    finally:
        os.remove(src)
    info = CoreInfo(version=f"{loader.major}.{loader.minor}", arch="xtensa" if em == 94 else "riscv" if em == 243
                    else str(em), core_elf=loader.core_elf_file, sha_mismatch=mismatch)
    names, statuses, crashed = {}, {}, None
    regs_by_tcb = {}
    extra = []
    for seg in core.note_segments:
        for n in seg.note_secs:
            if n.type == ESPCoreDumpElfFile.PT_ESP_TASK_INFO:
                ti = EspTaskStatus.parse(n.desc)
                names[ti.task_tcb_addr] = ti.task_name.split(b"\x00")[0].decode("utf-8", "replace")
                statuses[ti.task_tcb_addr] = {0: "", 1: _T("TCB пошкоджено"), 2: _T("стек пошкоджено")}.get(ti.task_flags, "")
            elif n.type == ESPCoreDumpElfFile.PT_ESP_EXTRA_INFO:
                words = struct.unpack(f"<{len(n.desc) // 4}I", n.desc[:len(n.desc) // 4 * 4])
                crashed = words[0] if words else None
                extra = list(zip(words[1::2], words[2::2]))
            elif n.type == ESPCoreDumpElfFile.PT_ESP_PANIC_DETAILS:
                info.panic = n.desc.split(b"\x00")[0].decode("utf-8", "replace")
            elif n.type == ESPCoreDumpElfFile.PT_ESP_INFO:
                info.app_sha = n.desc[4:68].split(b"\x00")[0].decode("ascii", "replace")
            elif n.name == b"CORE" and n.type == 1:     # NT_PRSTATUS: заголовок 72 байти + регістри
                pid = struct.unpack_from("<I", n.desc, 24)[0]
                regs = struct.unpack(f"<{(len(n.desc) - 72) // 4}I", n.desc[72:72 + (len(n.desc) - 72) // 4 * 4])
                regs_by_tcb[pid] = regs
    for tcb, regs in regs_by_tcb.items():
        if info.arch == "xtensa":
            pc = regs[0]
            a0 = regs[64] if len(regs) > 64 else 0
            sp = regs[65] if len(regs) > 65 else 0
            ret = ((a0 & 0x3FFFFFFF) | (pc & 0xC0000000)) - 3 if a0 else 0
        else:
            pc = regs[0]
            ret = (regs[1] - 4) if len(regs) > 1 and regs[1] else 0
            sp = regs[2] if len(regs) > 2 else 0
        info.tasks.append(CoreTask(tcb, names.get(tcb, ""), pc, ret, sp, tcb == crashed, statuses.get(tcb, "")))
    info.tasks.sort(key=lambda t: (not t.crashed, t.name))
    ext = dict(extra)
    if info.arch == "xtensa" and 0 in ext:
        info.cause = XTENSA_CAUSES.get(ext[0], f"EXCCAUSE {ext[0]}")
        info.excvaddr = ext.get(1)
    elif info.arch == "riscv" and extra:
        mcause = ext.get(0x342)
        if mcause is not None:
            info.cause = RISCV_CAUSES.get(mcause & 0x7FFFFFFF, f"MCAUSE 0x{mcause:x}")
        info.excvaddr = ext.get(0x343)
    return info
