"""Логіка без GUI: C-структури (розбір/пакування), кодування кадрів (COBS, SLIP, HDLC…), printf, генератор таблиць."""
from core.i18n import _T, _TF
import base64
import math
import re
import struct
import urllib.parse

# ============================== C-структури ==============================
CTYPES = {  # тип → (struct-код, розмір, вирівнювання)
    "uint8_t": ("B", 1), "int8_t": ("b", 1), "char": ("c", 1), "bool": ("?", 1), "_Bool": ("?", 1),
    "unsigned char": ("B", 1), "signed char": ("b", 1),
    "uint16_t": ("H", 2), "int16_t": ("h", 2), "short": ("h", 2), "unsigned short": ("H", 2),
    "uint32_t": ("I", 4), "int32_t": ("i", 4), "int": ("i", 4), "unsigned": ("I", 4), "unsigned int": ("I", 4),
    "long": ("i", 4), "unsigned long": ("I", 4), "float": ("f", 4),
    "uint64_t": ("Q", 8), "int64_t": ("q", 8), "long long": ("q", 8), "unsigned long long": ("Q", 8),
    "double": ("d", 8),
}


def parse_struct(text):
    """'struct { uint8_t a; float b[3]; char name[8]; }' → [(name, ctype, count)]. Коментарі ігноруються."""
    t = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    m = re.search(r"\{(.*)\}", t, re.S)
    body = m.group(1) if m else t
    fields = []
    for decl in body.split(";"):
        decl = " ".join(decl.split())
        if not decl:
            continue
        decl = re.sub(r"\b(const|volatile|static)\b", "", decl).strip()
        dm = re.match(r"^(.+?)\s+([A-Za-z_]\w*)\s*(?:\[\s*(\d+)\s*\])?\s*(?::\s*\d+)?$", decl)
        if not dm:
            raise ValueError(_TF('Не розібрано: «{0}»', decl))
        ctype, name, cnt = dm.group(1).strip(), dm.group(2), int(dm.group(3) or 1)
        ctype = " ".join(ctype.split())
        if ctype not in CTYPES:
            raise ValueError(_TF('Невідомий тип «{0}» (поле {1})', ctype, name))
        fields.append((name, ctype, cnt))
    if not fields:
        raise ValueError(_T("Поля не знайдено"))
    return fields


def layout(fields, packed=True, endian="<"):
    """→ (rows [(name, ctype, count, offset, size)], total_size, python struct-формат)"""
    off = 0
    rows = []
    fmt = endian
    maxal = 1
    for name, ctype, cnt in fields:
        code, sz = CTYPES[ctype]
        al = 1 if packed else sz
        maxal = max(maxal, al)
        pad = (-off) % al
        if pad:
            fmt += f"{pad}x"
            off += pad
        rows.append((name, ctype, cnt, off, sz * cnt))
        fmt += (f"{cnt}s" if code == "c" else f"{cnt}{code}" if cnt > 1 else code)
        off += sz * cnt
    tail = (-off) % maxal if not packed else 0
    if tail:
        fmt += f"{tail}x"
        off += tail
    return rows, off, fmt


def unpack(fields, data, packed=True, endian="<"):
    rows, total, _ = layout(fields, packed, endian)
    if len(data) < total:
        raise ValueError(_TF('Даних {0} Б, а структура займає {1} Б', len(data), total))
    out = []
    for name, ctype, cnt, off, size in rows:
        code, sz = CTYPES[ctype]
        chunk = data[off:off + size]
        if code == "c":
            v = chunk.split(b"\0")[0].decode("utf-8", "replace") if cnt > 1 else chunk.decode("latin-1")
        else:
            vals = struct.unpack(endian + code * cnt, chunk)
            v = list(vals) if cnt > 1 else vals[0]
        out.append((name, ctype, cnt, off, chunk.hex(" ").upper(), v))
    return out, total


def pack(fields, values, packed=True, endian="<"):
    """values: {name: текст} → bytes."""
    rows, total, _ = layout(fields, packed, endian)
    buf = bytearray(total)
    for name, ctype, cnt, off, size in rows:
        code, sz = CTYPES[ctype]
        txt = str(values.get(name, "0")).strip()
        if code == "c":
            b = txt.encode("utf-8")[:size]
            buf[off:off + len(b)] = b
            continue
        parts = [p for p in re.split(r"[,\s\[\]]+", txt) if p] or ["0"]
        parts = (parts + [parts[-1]] * cnt)[:cnt] if cnt > 1 else parts[:1]
        vals = []
        for p in parts:
            if code in "fd":
                vals.append(float(p))
            elif code == "?":
                vals.append(p.lower() in ("1", "true", _T("так"), "on"))
            else:
                vals.append(int(p, 0))
        buf[off:off + size] = struct.pack(endian + code * cnt, *vals)
    return bytes(buf)


# ============================== кодування кадрів ==============================
def cobs_encode(data):
    out = bytearray()
    block = bytearray()
    for b in data:
        if b == 0:
            out.append(len(block) + 1)
            out += block
            block = bytearray()
        else:
            block.append(b)
            if len(block) == 254:
                out.append(255)
                out += block
                block = bytearray()
    out.append(len(block) + 1)
    out += block
    return bytes(out) + b"\x00"


def cobs_decode(data):
    data = data.rstrip(b"\x00")
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        if code == 0:
            raise ValueError(_TF('Нуль усередині COBS-кадру (позиція {0})', i))
        i += 1
        out += data[i:i + code - 1]
        i += code - 1
        if code < 255 and i < len(data):
            out.append(0)
    return bytes(out)


SLIP_END, SLIP_ESC, SLIP_ESC_END, SLIP_ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def slip_encode(data):
    out = bytearray([SLIP_END])
    for b in data:
        if b == SLIP_END:
            out += bytes([SLIP_ESC, SLIP_ESC_END])
        elif b == SLIP_ESC:
            out += bytes([SLIP_ESC, SLIP_ESC_ESC])
        else:
            out.append(b)
    out.append(SLIP_END)
    return bytes(out)


def slip_decode(data):
    out = bytearray()
    esc = False
    for b in data:
        if esc:
            out.append({SLIP_ESC_END: SLIP_END, SLIP_ESC_ESC: SLIP_ESC}.get(b, b))
            esc = False
        elif b == SLIP_ESC:
            esc = True
        elif b != SLIP_END:
            out.append(b)
    return bytes(out)


def hdlc_encode(data):
    out = bytearray([0x7E])
    for b in data:
        if b in (0x7E, 0x7D):
            out += bytes([0x7D, b ^ 0x20])
        else:
            out.append(b)
    out.append(0x7E)
    return bytes(out)


def hdlc_decode(data):
    out = bytearray()
    esc = False
    for b in data:
        if esc:
            out.append(b ^ 0x20)
            esc = False
        elif b == 0x7D:
            esc = True
        elif b != 0x7E:
            out.append(b)
    return bytes(out)


def bitrev(data):
    return bytes(int(f"{b:08b}"[::-1], 2) for b in data)


def c_escape(data):
    out = []
    for b in data:
        ch = chr(b)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif 32 <= b < 127:
            out.append(ch)
        else:
            out.append(f"\\x{b:02X}")
    return '"' + "".join(out) + '"'


CODECS = [  # (ключ, назва, кодувати(bytes)→bytes|str, декодувати(bytes|str)→bytes, вхід декодування текстовий?)
    ("cobs", _T("COBS (нуль — роздільник кадрів)"), cobs_encode, cobs_decode, False),
    ("slip", "SLIP (RFC 1055, 0xC0)", slip_encode, slip_decode, False),
    ("hdlc", "HDLC / PPP byte-stuffing (0x7E, 0x7D^0x20)", hdlc_encode, hdlc_decode, False),
    ("b64", "Base64", lambda d: base64.b64encode(d).decode(), lambda s: base64.b64decode("".join(s.split())), True),
    ("b64url", "Base64 URL-safe", lambda d: base64.urlsafe_b64encode(d).decode(),
     lambda s: base64.urlsafe_b64decode("".join(s.split()) + "=" * (-len("".join(s.split())) % 4)), True),
    ("b32", "Base32", lambda d: base64.b32encode(d).decode(), lambda s: base64.b32decode("".join(s.split())), True),
    ("a85", "Ascii85", lambda d: base64.a85encode(d).decode(), lambda s: base64.a85decode(s.strip()), True),
    ("url", _T("URL-кодування (%XX)"), lambda d: urllib.parse.quote_from_bytes(d), lambda s: urllib.parse.unquote_to_bytes(s.strip()), True),
    ("cstr", _T("C-рядок з escape (\\x..)"), c_escape, None, True),
    ("bitrev", _T("Розвернути біти в кожному байті"), bitrev, bitrev, False),
    ("nibble", _T("Поміняти тетради (0xAB → 0xBA)"), lambda d: bytes(((b & 0xF) << 4) | (b >> 4) for b in d),
     lambda d: bytes(((b & 0xF) << 4) | (b >> 4) for b in d), False),
    ("swap16", _T("Поміняти байти в словах 16 біт"), lambda d: b"".join(d[i:i + 2][::-1] for i in range(0, len(d), 2)),
     lambda d: b"".join(d[i:i + 2][::-1] for i in range(0, len(d), 2)), False),
    ("swap32", _T("Поміняти порядок у словах 32 біт"), lambda d: b"".join(d[i:i + 4][::-1] for i in range(0, len(d), 4)),
     lambda d: b"".join(d[i:i + 4][::-1] for i in range(0, len(d), 4)), False),
    ("invert", _T("Інвертувати (NOT)"), lambda d: bytes(b ^ 0xFF for b in d), lambda d: bytes(b ^ 0xFF for b in d), False),
]


def xor_key(data, key):
    if not key:
        return data
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


# ============================== printf ==============================
PRINTF_RE = re.compile(r"%(?P<flags>[-+ #0]*)(?P<width>\*|\d+)?(?:\.(?P<prec>\*|\d+))?(?P<len>hh|h|ll|l|L|z|j|t)?(?P<conv>[diouxXeEfFgGaAcspn%])")
PRINTF_TYPES = {
    ("", "d"): "int", ("", "i"): "int", ("hh", "d"): "signed char", ("h", "d"): "short", ("l", "d"): "long",
    ("ll", "d"): "long long", ("", "u"): "unsigned int", ("l", "u"): "unsigned long", ("ll", "u"): "unsigned long long",
    ("h", "u"): "unsigned short", ("hh", "u"): "unsigned char", ("z", "u"): "size_t", ("z", "d"): "ssize_t",
    ("", "x"): "unsigned int", ("l", "x"): "unsigned long", ("ll", "x"): "unsigned long long", ("", "X"): "unsigned int",
    ("", "o"): "unsigned int", ("", "f"): _T("double (float підвищується)"), ("", "e"): "double", ("", "g"): "double",
    ("L", "f"): "long double", ("", "c"): _T("int (символ)"), ("", "s"): "char *", ("", "p"): "void *",
}
INTTYPES = {"PRIu32": _T("lu / u (залежить від платформи: ARM newlib — «lu», ESP-IDF — «lu»)"), "PRId32": "ld",
            "PRIu8": "u", "PRIu16": "u", "PRIu64": "llu", "PRIx32": "lx"}


def printf_specs(fmt):
    out = []
    for m in PRINTF_RE.finditer(fmt):
        if m.group("conv") == "%":
            continue
        key = (m.group("len") or "", m.group("conv").lower() if m.group("conv") in "XEFGA" else m.group("conv"))
        out.append((m.group(0), PRINTF_TYPES.get(key, PRINTF_TYPES.get(("", key[1]), "?"))))
    return out


def c_printf(fmt, args):
    """Емуляція printf через Python % (з прибиранням модифікаторів довжини)."""
    pyfmt = PRINTF_RE.sub(lambda m: "%%" if m.group("conv") == "%" else
                          "%" + (m.group("flags") or "") + (m.group("width") or "") +
                          (("." + m.group("prec")) if m.group("prec") else "") +
                          ({"i": "d", "u": "d", "p": "x"}.get(m.group("conv"), m.group("conv"))), fmt)
    pyfmt = pyfmt.encode().decode("unicode_escape") if "\\" in pyfmt else pyfmt
    vals = []
    specs = [m for m in PRINTF_RE.finditer(fmt) if m.group("conv") != "%"]
    for m, a in zip(specs, args):
        a = a.strip()
        c = m.group("conv")
        if c in "diouxXcp":
            if c == "c" and len(a) == 3 and a[0] == a[2] == "'":
                vals.append(ord(a[1]))
                continue
            v = int(float(a)) if re.match(r"^-?\d+\.\d*$", a) else int(a, 0)
            if c in "uxXo" and v < 0:
                bits = {"hh": 8, "h": 16, "ll": 64}.get(m.group("len") or "", 32)
                v &= (1 << bits) - 1
            vals.append(v)
        elif c in "eEfFgGaA":
            vals.append(float(a))
        else:
            vals.append(a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a)
    if len(vals) < len(specs):
        raise ValueError(_TF('Аргументів {0}, а специфікаторів {1}', len(vals), len(specs)))
    return pyfmt % tuple(vals)


# ============================== генератор таблиць ==============================
TABLES = [
    ("sine", _T("Синус (повний період)")), ("sine_q", _T("Синус (чверть періоду)")), ("triangle", _T("Трикутник")),
    ("saw", _T("Пила")), ("gamma", _T("Гамма-корекція (LED/ШІМ)")), ("ntc", _T("NTC: відлік АЦП → температура ×10")),
    ("log", _T("Логарифмічна (яскравість/гучність)")), ("expr", _T("Своя формула f(i, x)")),
]


def gen_table(kind, n, lo, hi, p):
    """→ список float. x = i/(n-1) ∈ [0..1]."""
    n = max(2, int(n))
    out = []
    for i in range(n):
        x = i / (n - 1)
        if kind == "sine":
            y = (math.sin(2 * math.pi * i / n) + 1) / 2
        elif kind == "sine_q":
            y = math.sin(math.pi / 2 * x)
        elif kind == "triangle":
            y = 2 * (i / n) if i < n / 2 else 2 - 2 * (i / n)
        elif kind == "saw":
            y = i / n
        elif kind == "gamma":
            y = x ** float(p.get("gamma", 2.2))
        elif kind == "log":
            y = (math.pow(10, x * 2) - 1) / 99
        elif kind == "ntc":
            r25, b, rf = float(p.get("r25", 10000)), float(p.get("b", 3950)), float(p.get("rf", 10000))
            bits = int(p.get("bits", 12))
            raw = (i + 0.5) / n * (2 ** bits)
            ratio = min(max(raw / (2 ** bits), 1e-6), 1 - 1e-6)
            rntc = rf * ratio / (1 - ratio)
            t = 1 / (1 / 298.15 + math.log(rntc / r25) / b) - 273.15
            out.append(round(t * 10))
            continue
        elif kind == "expr":
            env = {k: getattr(math, k) for k in dir(math) if not k.startswith("_")}
            env.update({"i": i, "x": x, "n": n, "abs": abs, "min": min, "max": max, "round": round})
            out.append(float(eval(p.get("expr", "x"), {"__builtins__": {}}, env)))
            continue
        else:
            y = x
        out.append(lo + (hi - lo) * y)
    return out


def c_table(values, name="table", ctype="auto", per_line=12, fmt_hex=False):
    ints = all(float(v).is_integer() for v in values) or ctype not in ("auto", "float")
    if ctype == "auto":
        lo, hi = min(values), max(values)
        if not ints:
            ctype = "float"
        elif lo >= 0:
            ctype = "uint8_t" if hi <= 255 else "uint16_t" if hi <= 65535 else "uint32_t"
        else:
            ctype = "int8_t" if lo >= -128 and hi <= 127 else "int16_t" if lo >= -32768 and hi <= 32767 else "int32_t"
    if ctype == "float":
        items = [f"{v:.6g}f" for v in values]
    else:
        vals = [int(round(v)) for v in values]
        width = {"uint8_t": 2, "int8_t": 2, "uint16_t": 4, "int16_t": 4}.get(ctype, 8)
        items = [f"0x{v & ((1 << (width * 4)) - 1):0{width}X}" if fmt_hex else str(v) for v in vals]
    lines = ["    " + ", ".join(items[i:i + per_line]) + "," for i in range(0, len(items), per_line)]
    return ctype, f"static const {ctype} {name}[{len(values)}] = {{\n" + "\n".join(lines) + "\n};\n"
