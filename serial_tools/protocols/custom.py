"""Власні протоколи користувача: опис формату → декодер, кодувальник кадрів, перевірка опису, кодогенерація.

Бінарний кадр:  [обрамлення [sync…][…заголовок…][поле довжини][поле типу]…[дані]…[контрольна сума] обрамлення]
  • обрамлення — немає / COBS (кадри між 0x00) / SLIP / HDLC (0x7E з екрануванням) / роздільник (наприклад 0D 0A);
  • sync — 0…4 байти (наприклад AA 55);
  • довжина — фіксована, з поля (зсув, розмір, загальна = значення + поправка) або визначається обрамленням;
  • тип повідомлення (необов'язково) — поле з номером; кожне поле можна прив'язати до певного типу;
  • контрольна сума — будь-який CRC з каталогу або SUM/XOR, діапазон «від зсуву до CRC», порядок байтів;
  • поля: u8…u64, i8…i64, f16, f32, f64, bool, bits (група бітів: початковий біт + ширина), char[n], bytes[n];
    масиви («к-сть» > 1), перелік значень (0=OFF, 1=ON), масштаб/зсув, одиниці.
Текстові формати: регулярний вираз з іменованими групами, CSV (поля по порядку), key=value, JSON-рядки.
"""
from core.i18n import _T, _TF
import functools
import json
import math
import re
import struct
import uuid

from .. import crc as crcmod
from .base import Decoder, Msg

FIELD_TYPES = {"u8": "B", "i8": "b", "u16": "H", "i16": "h", "u24": None, "u32": "I", "i32": "i", "u64": "Q", "i64": "q",
               "f16": "e", "f32": "f", "f64": "d", "bool": "?", "char": None, "bytes": None, "bits": None}
TYPE_SIZE = {"u8": 1, "i8": 1, "u16": 2, "i16": 2, "u24": 3, "u32": 4, "i32": 4, "u64": 8, "i64": 8, "f16": 2, "f32": 4,
             "f64": 8, "bool": 1, "bits": 1}
C_TYPE = {"u8": "uint8_t", "i8": "int8_t", "u16": "uint16_t", "i16": "int16_t", "u24": "uint8_t", "u32": "uint32_t",
          "i32": "int32_t", "u64": "uint64_t", "i64": "int64_t", "f16": "uint16_t", "f32": "float", "f64": "double",
          "bool": "uint8_t", "bits": "uint8_t", "char": "char", "bytes": "uint8_t"}
KINDS = ["binary", "text", "csv", "kv", "json"]
FRAMINGS = ["none", "cobs", "slip", "hdlc", "delim"]

# «без CRC» — значення з файлу протоколу могло бути збережене будь-якою мовою інтерфейсу
NO_CRC = {"", "немає", "none", _T("немає")}


def checksum_names():
    return [_T("немає")] + [n for n, *_ in crcmod.CHECKSUMS] + [s.name for s in crcmod.CATALOG]


def checksum(name, data):
    """→ (значення, ширина в байтах) або (None, 0)."""
    for n, width, fn, _ in crcmod.CHECKSUMS:
        if n == name:
            return fn(data), width // 8
    spec = crcmod.BY_NAME.get(name)
    if spec:
        return crcmod.crc_compute(spec, data), spec.width // 8
    return None, 0


def crc_width(spec):
    name = spec.get("crc") or ""
    return 0 if name in NO_CRC else checksum(name, b"")[1]


def new_spec(name=_T("Мій протокол")):
    return {"id": uuid.uuid4().hex[:10], "name": name, "kind": "binary", "framing": "none", "delim": "0D 0A",
            "sync": "AA 55", "endian": "<",
            "len_mode": "field", "fixed_len": 16, "len_off": 2, "len_size": 1, "len_add": 5, "max_len": 512,
            "type_off": 3, "type_size": 1, "type_names": "1=TELEMETRY\n2=STATUS",
            "crc": "CRC-16/MODBUS", "crc_from": 0, "crc_endian": "<", "regex": "", "csv_sep": ",", "template": "",
            "baud": 115200, "notes": "",
            "fields": [{"name": "temp", "type": "i16", "off": 4, "scale": 0.1, "add": 0, "unit": "°C", "for": "1", "n": 0},
                       {"name": "volt", "type": "u16", "off": 6, "scale": 0.001, "add": 0, "unit": _T("В"), "for": "1", "n": 0}]}


def parse_type_names(text):
    return {k: v for k, v in parse_enum(text).items() if isinstance(k, int)}


@functools.lru_cache(maxsize=512)
def _parse_enum(text):
    out = {}
    for part in re.split(r"[\n,;]", text or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            try:
                out[int(k.strip(), 0)] = v.strip()
            except ValueError:
                pass
    return out


def parse_enum(text):
    """«0=OFF, 1=ON» або по рядку на значення → {0: "OFF", 1: "ON"} (кешовано; не змінювати результат)."""
    return _parse_enum(text or "")


def _e(endian):
    return "little" if endian == "<" else "big"


def field_size(f):
    """Розмір одного елемента поля в байтах."""
    t = f["type"]
    if t in ("char", "bytes"):
        return max(1, int(f.get("n") or 1))
    if t == "bits":
        top = int(f.get("n") or 0) + max(1, int(f.get("width") or 1))
        return 1 if top <= 8 else 2 if top <= 16 else 4
    return TYPE_SIZE[t]


def field_count(f):
    return max(1, int(f.get("count") or 1)) if f["type"] not in ("char", "bytes") else 1


def field_span(f):
    return field_size(f) * field_count(f)


def _read_one(b, f, e):
    t = f["type"]
    if t == "char":
        return b.split(b"\0")[0].decode("utf-8", "replace")
    if t == "bytes":
        return b.hex(" ").upper()
    if t == "bits":
        n = int(f.get("n") or 0)
        if n < 0:                       # -1 → увесь байт у двійковому вигляді (стара поведінка)
            return format(b[0], "08b")
        w = max(1, int(f.get("width") or 1))
        v = (int.from_bytes(b, _e(e)) >> n) & ((1 << w) - 1)
    elif t == "u24":
        v = int.from_bytes(b, _e(e))
    else:
        v = struct.unpack(e + FIELD_TYPES[t], b)[0]
    if t == "bool":
        return bool(v)
    names = parse_enum(f.get("enum"))
    if names and isinstance(v, int):
        return names.get(v, str(v))
    sc = float(f.get("scale") or 1)
    ad = float(f.get("add") or 0)
    if sc != 1 or ad:
        v = v * sc + ad
    return v


def read_field(fr, f, endian):
    """Значення поля (або список для масиву). ValueError, якщо поле не вміщається в кадр."""
    off = int(f.get("off", 0))
    if off < 0:
        off = len(fr) + off
    size, cnt = field_size(f), field_count(f)
    if off < 0 or off + size * cnt > len(fr):
        raise ValueError(_T("за межами кадру"))
    e = f.get("endian") or endian
    if cnt == 1:
        return _read_one(fr[off:off + size], f, e)
    return [_read_one(fr[off + k * size:off + (k + 1) * size], f, e) for k in range(cnt)]


def _write_one(fr, off, f, v, e):
    t = f["type"]
    size = field_size(f)
    if t == "char":
        b = str(v if v is not None else "").encode()[:size]
        fr[off:off + size] = b + bytes(size - len(b))
        return
    if t == "bytes":
        if isinstance(v, str):
            try:
                v = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", v))
            except ValueError:
                v = b""
        b = bytes(v or b"")[:size]
        fr[off:off + size] = b + bytes(size - len(b))
        return
    names = parse_enum(f.get("enum"))
    if isinstance(v, str) and names:
        rev = {n: k for k, n in names.items()}
        v = rev.get(v, v)
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            v = 0
    v = 0 if v is None else v
    if t == "bits":
        n, w = max(0, int(f.get("n") or 0)), max(1, int(f.get("width") or 1))
        cur = int.from_bytes(fr[off:off + size], _e(e))
        mask = ((1 << w) - 1) << n
        cur = (cur & ~mask) | ((int(v) << n) & mask)
        fr[off:off + size] = cur.to_bytes(size, _e(e))
        return
    if t == "bool":
        fr[off] = 1 if v else 0
        return
    if not (names and isinstance(v, int)):
        sc = float(f.get("scale") or 1)
        ad = float(f.get("add") or 0)
        v = (float(v) - ad) / sc if sc else float(v)
    if t == "u24":
        fr[off:off + 3] = (int(round(v)) & 0xFFFFFF).to_bytes(3, _e(e))
        return
    code = FIELD_TYPES[t]
    if code in "efd":
        fr[off:off + size] = struct.pack(e + code, float(v))
        return
    lo, hi = _lim(code)
    fr[off:off + size] = struct.pack(e + code, max(lo, min(hi, int(round(v)))))


def _lim(code):
    bits = struct.calcsize(code) * 8
    if code.isupper():
        return 0, (1 << bits) - 1
    return -(1 << (bits - 1)), (1 << (bits - 1)) - 1


def _int(x):
    try:
        return int(str(x).strip(), 0)
    except (TypeError, ValueError):
        return None


def fields_for(spec, mtype):
    """Поля, що належать типу повідомлення mtype (число, назва або None)."""
    names = parse_type_names(spec.get("type_names"))
    out = []
    for f in spec.get("fields", []):
        want = str(f.get("for") or "").strip()
        if not want or mtype is None:
            out.append(f)
            continue
        wi = _int(want)
        mi = _int(mtype) if not isinstance(mtype, int) else mtype
        if (wi is not None and wi == mi) or want == str(mtype) or want == names.get(mi):
            out.append(f)
    return out


# ================================ обрамлення ================================
def _framer(name):
    from ..devtools import coding
    return {"cobs": (coding.cobs_encode, coding.cobs_decode, b"\x00"),
            "slip": (coding.slip_encode, coding.slip_decode, b"\xc0"),
            "hdlc": (coding.hdlc_encode, coding.hdlc_decode, b"\x7e")}.get(name)


def _delim(spec):
    try:
        return bytes.fromhex(spec.get("delim") or "") or b"\n"
    except ValueError:
        return b"\n"


def wrap(spec, body):
    fr = spec.get("framing") or "none"
    if fr == "delim":
        return body + _delim(spec)
    f = _framer(fr)
    return f[0](body) if f else body


# ================================ кодування ================================
def frame_length(spec, mtype=None):
    """Загальна довжина бінарного кадру (без обрамлення) для заданого типу."""
    if spec.get("len_mode") == "fixed":
        return int(spec.get("fixed_len") or 1)
    sync = _hex(spec.get("sync"))
    need = len(sync)
    if spec.get("len_mode") == "field" and spec.get("len_size"):
        need = max(need, int(spec.get("len_off") or 0) + int(spec["len_size"]))
    if spec.get("type_size"):
        need = max(need, int(spec.get("type_off") or 0) + int(spec["type_size"]))
    tail = 0
    for f in fields_for(spec, mtype):
        off = int(f.get("off", 0))
        if off >= 0:
            need = max(need, off + field_span(f))
        else:
            tail = max(tail, -off)
    cw = crc_width(spec)
    return max(need + cw, need + tail) if tail else need + cw


def _hex(s):
    try:
        return bytes.fromhex(s or "")
    except ValueError:
        return b""


def encode_body(spec, mtype=None, values=None, bad_crc=False):
    """Бінарний кадр (без обрамлення): sync, довжина, тип, поля, CRC."""
    values = values or {}
    endian = spec.get("endian") or "<"
    names = parse_type_names(spec.get("type_names"))
    mt = _int(mtype) if mtype not in (None, "") else None
    if mt is None and mtype not in (None, ""):
        mt = next((k for k, v in names.items() if v == mtype), None)
    total = frame_length(spec, mt)
    fr = bytearray(total)
    sync = _hex(spec.get("sync"))
    fr[:len(sync)] = sync
    if spec.get("len_mode") == "field" and spec.get("len_size"):
        o, s = int(spec.get("len_off") or 0), int(spec["len_size"])
        v = total - int(spec.get("len_add") or 0)
        fr[o:o + s] = (max(0, v) & ((1 << (8 * s)) - 1)).to_bytes(s, _e(endian))
    if spec.get("type_size") and mt is not None:
        o, s = int(spec.get("type_off") or 0), int(spec["type_size"])
        fr[o:o + s] = (mt & ((1 << (8 * s)) - 1)).to_bytes(s, _e(endian))
    for f in fields_for(spec, mt):
        off = int(f.get("off", 0))
        if off < 0:
            off = total + off
        e = f.get("endian") or endian
        v = values.get(f["name"])
        size, cnt = field_size(f), field_count(f)
        if off < 0 or off + size * cnt > total:
            continue
        if cnt == 1:
            _write_one(fr, off, f, v[0] if isinstance(v, (list, tuple)) else v, e)
        else:
            seq = list(v) if isinstance(v, (list, tuple)) else [v] * cnt
            for k in range(cnt):
                _write_one(fr, off + k * size, f, seq[k] if k < len(seq) else 0, e)
    cw = crc_width(spec)
    if cw:
        start = int(spec.get("crc_from") or 0)
        val, _ = checksum(spec["crc"], bytes(fr[start:total - cw]))
        if bad_crc:
            val ^= 0x5A
        fr[total - cw:] = (val & ((1 << (8 * cw)) - 1)).to_bytes(cw, _e(spec.get("crc_endian") or "<"))
    return bytes(fr)


def encode_frame(spec, mtype=None, values=None, bad_crc=False):
    """Готові байти для порту: бінарний кадр з обрамленням або текстовий рядок."""
    if (spec.get("kind") or "binary") != "binary":
        return encode_text(spec, values or {})
    return wrap(spec, encode_body(spec, mtype, values, bad_crc))


def _num(v, decimals=None):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        if decimals is not None:
            return f"{v:.{decimals}f}"
        return f"{v:.6g}"
    return str(v)


class _Fmt(dict):
    def __missing__(self, k):
        return 0


def encode_text(spec, values):
    kind = spec.get("kind")
    eol = "\r\n"
    tpl = (spec.get("template") or "").strip()
    if tpl:
        try:
            return (tpl.format_map(_Fmt(values)) + eol).encode()
        except (ValueError, IndexError, KeyError):
            pass
    names = [f["name"] for f in spec.get("fields", [])] or list(values)
    if kind == "csv":
        sep = spec.get("csv_sep") or ","
        return (sep.join(_num(values.get(n, 0)) for n in names) + eol).encode()
    if kind == "kv":
        return (" ".join(f"{n}={_num(values.get(n, 0))}" for n in names) + eol).encode()
    if kind == "json":
        obj = {}
        for n in names:
            cur = obj
            parts = n.split(".")
            for p in parts[:-1]:
                cur = cur.setdefault(p, {})
            cur[parts[-1]] = values.get(n, 0)
        return (json.dumps(obj, ensure_ascii=False) + "\n").encode()
    rx = spec.get("regex") or ""
    s = re.sub(r"\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)", lambda m: _num(values.get(m.group(1), 0), 2), rx)
    s = s.strip("^$").replace("\\s+", " ").replace("\\s*", "").replace("\\", "")
    return (s + eol).encode()


# ================================ декодер ================================
class CustomDecoder(Decoder):
    view = "generic"

    def __init__(self, spec):
        self.spec = spec
        self.key = "custom:" + spec["id"]
        self.title = "🛠 " + spec["name"]
        self.hint = spec.get("notes") or _T("Власний протокол. Змінити формат: «🛠 Власні протоколи…».")
        self.port = {"baud": int(spec.get("baud") or 115200), "parity": "N", "stop": 1}
        self.kind = spec.get("kind") or "binary"
        self.text_based = self.kind != "binary"
        self.framing = "none" if self.text_based else (spec.get("framing") or "none")
        self._names = parse_type_names(spec.get("type_names"))
        self._sync = _hex(spec.get("sync"))
        self._rx = None
        if self.kind == "text" and spec.get("regex"):
            try:
                self._rx = re.compile(spec["regex"])
            except re.error:
                self._rx = None
        self._units = {x["name"]: x for x in spec.get("fields", [])}
        super().__init__()

    # ------------------------------ текст ------------------------------
    def _lines(self):
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > 65536:
                    self.skipped += len(self.buf)
                    self.buf.clear()
                return
            line = bytes(self.buf[:i]).decode("utf-8", "replace").strip("\r")
            del self.buf[:i + 1]
            if line.strip():
                yield line

    def _scale(self, k, val):
        fd = self._units.get(k)
        if fd and isinstance(val, (int, float)) and not isinstance(val, bool):
            sc, ad = float(fd.get("scale") or 1), float(fd.get("add") or 0)
            if sc != 1 or ad:
                val = val * sc + ad
            names = parse_enum(fd.get("enum"))
            if names and float(val).is_integer():
                val = names.get(int(val), val)
        return val

    def _parse_text(self, ts):
        out = []
        sep = self.spec.get("csv_sep") or ","
        sep = "\t" if sep in ("\\t", "TAB") else sep
        names = [f["name"] for f in self.spec.get("fields", [])]
        typ = self.spec.get("text_type") or {"csv": "CSV", "kv": "KV", "json": "JSON"}.get(self.kind, "LINE")
        for line in self._lines():
            f = {}
            if self.kind == "text":
                m = self._rx.search(line) if self._rx else None
                if not m:
                    self.skipped += len(line)
                    continue
                f = {k: _auto(v) for k, v in m.groupdict().items() if v is not None}
            elif self.kind == "csv":
                parts = [p.strip() for p in line.split(sep)]
                if len(parts) < 2 or not any(_isnum(p) for p in parts):
                    self.skipped += len(line)
                    continue
                for k, p in enumerate(parts):
                    f[names[k] if k < len(names) else f"col{k + 1}"] = _auto(p)
            elif self.kind == "kv":
                pairs = re.findall(r"([A-Za-z_][\w.\[\]/-]*)\s*[=:]\s*([^\s,;]+)", line)
                if not pairs:
                    self.skipped += len(line)
                    continue
                f = {k: _auto(v) for k, v in pairs}
            else:
                k = line.find("{")
                try:
                    obj = json.loads(line[k:]) if k >= 0 else None
                except ValueError:
                    self.bad += 1
                    continue
                if not isinstance(obj, dict):
                    self.skipped += len(line)
                    continue
                from .extra import flatten
                f = flatten(obj)
            f = {k: self._scale(k, v) for k, v in f.items()}
            for k, v in f.items():
                fd = self._units.get(k)
                self.put(k, v, fd.get("unit", "") if fd else "", ts)
            out.append(self.account(Msg(ts, typ, "  ".join(f"{k}={_fmt(v)}" for k, v in f.items()), f, line.encode())))
        return out

    # ------------------------------ бінарний ------------------------------
    def _parse(self, ts):
        if self.text_based:
            return self._parse_text(ts)
        if self.framing != "none":
            return self._parse_framed(ts)
        sp = self.spec
        out = []
        buf = self.buf
        sync = self._sync
        maxlen = int(sp.get("max_len") or 512)
        while True:
            if sync:
                i = buf.find(sync)
                if i < 0:
                    keep = len(sync) - 1
                    if len(buf) > keep:
                        self.skipped += len(buf) - keep
                        del buf[:len(buf) - keep]
                    break
                if i:
                    self.skipped += i
                    del buf[:i]
            total = self._total_len(buf)
            if total is None:
                break
            if total <= len(sync) or total > maxlen:
                self.skipped += 1
                del buf[:1]
                continue
            if len(buf) < total:
                break
            fr = bytes(buf[:total])
            ok = self._crc_ok(fr)
            if ok is False:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            out.append(self.account(self._decode(ts, fr)))
            if not sync and not buf:
                break
        return out

    def _parse_framed(self, ts):
        out = []
        buf = self.buf
        if self.framing == "delim":
            sep, dec = _delim(self.spec), None
        else:
            _enc, dec, sep = _framer(self.framing)
        maxlen = int(self.spec.get("max_len") or 512) * 2 + 8
        while True:
            i = buf.find(sep)
            if i < 0:
                if len(buf) > maxlen:
                    self.skipped += len(buf)
                    buf.clear()
                break
            chunk = bytes(buf[:i])
            del buf[:i + len(sep)]
            if not chunk:
                continue
            try:
                fr = dec(chunk + (sep if self.framing == "cobs" else b"")) if dec else chunk
            except (ValueError, IndexError):
                self.bad += 1
                continue
            m = self._check_frame(ts, fr, chunk)
            if m is not None:
                out.append(self.account(m))
        return out

    def _check_frame(self, ts, fr, raw):
        sync = self._sync
        if sync and not fr.startswith(sync):
            self.skipped += len(raw)
            return None
        if self.spec.get("len_mode") in ("field", "fixed"):
            total = self._total_len(fr)
            if total != len(fr):
                self.bad += 1
                return None
        if self._crc_ok(fr) is False:
            self.bad += 1
            return None
        return self._decode(ts, fr)

    def _total_len(self, buf):
        sp = self.spec
        if sp.get("len_mode") == "fixed":
            return int(sp.get("fixed_len") or 1)
        if sp.get("len_mode") == "framing":
            return len(buf)
        off, size = int(sp.get("len_off") or 0), int(sp.get("len_size") or 1)
        if len(buf) < off + size:
            return None
        v = int.from_bytes(buf[off:off + size], _e(sp.get("endian") or "<"))
        return v + int(sp.get("len_add") or 0)

    def _crc_ok(self, fr):
        name = self.spec.get("crc") or ""
        if name in NO_CRC:
            return None
        _, width = checksum(name, b"")
        if not width or len(fr) < width:
            return False
        start = int(self.spec.get("crc_from") or 0)
        val, _ = checksum(name, fr[start:len(fr) - width])
        got = int.from_bytes(fr[-width:], _e(self.spec.get("crc_endian") or "<"))
        return val == got

    def msg_type(self, fr):
        sp = self.spec
        o, s = int(sp.get("type_off") or 0), int(sp.get("type_size") or 0)
        if s and len(fr) >= o + s:
            return int.from_bytes(fr[o:o + s], _e(sp.get("endian") or "<"))
        return None

    def _decode(self, ts, fr):
        sp = self.spec
        endian = sp.get("endian") or "<"
        mtype = self.msg_type(fr)
        tname = self._names.get(mtype, f"TYPE {mtype}") if mtype is not None else (sp.get("text_type") or "FRAME")
        f = {}
        for fd in fields_for(sp, mtype):
            try:
                v = read_field(fr, fd, endian)
            except Exception:
                continue
            f[fd["name"]] = v
            key = f"{tname}.{fd['name']}" if mtype is not None else fd["name"]
            if isinstance(v, list):
                for k, x in enumerate(v[:64]):
                    self.put(f"{key}[{k}]", x, fd.get("unit", ""), ts)
            else:
                self.put(key, v, fd.get("unit", ""), ts)
        s = "  ".join(f"{k}={_fmt(v)}" for k, v in f.items()) or fr[:24].hex(" ").upper()
        return Msg(ts, tname, s, f, fr)


_NUM = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")


def _isnum(s):
    return bool(_NUM.fullmatch(s.strip()))


def _auto(v):
    if not isinstance(v, str):
        return v
    s = v.strip()
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    if _isnum(s):
        return float(s)
    if re.fullmatch(r"0[xX][0-9a-fA-F]+", s):
        return int(s, 16)
    return s


def _fmt(v):
    if isinstance(v, float):
        return f"{v:.4g}"
    if isinstance(v, list):
        return "[" + ", ".join(_fmt(x) for x in v[:8]) + (", …" if len(v) > 8 else "") + "]"
    return str(v)


# ================================ розмітка кадру ================================
def annotate(spec, fr):
    """Розмітка байтів кадру для редактора: [(початок, кінець, роль, назва, значення)]."""
    endian = spec.get("endian") or "<"
    out = []
    sync = _hex(spec.get("sync"))
    if sync and fr.startswith(sync):
        out.append((0, len(sync), "sync", "sync", sync.hex(" ").upper()))
    if spec.get("len_mode") == "field" and spec.get("len_size"):
        o, s = int(spec.get("len_off") or 0), int(spec["len_size"])
        if o + s <= len(fr):
            v = int.from_bytes(fr[o:o + s], _e(endian))
            out.append((o, o + s, "len", _T("довжина"), f"{v} (+{spec.get('len_add') or 0} = {v + int(spec.get('len_add') or 0)})"))
    mtype = None
    if spec.get("type_size"):
        o, s = int(spec.get("type_off") or 0), int(spec["type_size"])
        if o + s <= len(fr):
            mtype = int.from_bytes(fr[o:o + s], _e(endian))
            out.append((o, o + s, "type", _T("тип"), f"{mtype} {parse_type_names(spec.get('type_names')).get(mtype, '')}".strip()))
    for f in fields_for(spec, mtype):
        off = int(f.get("off", 0))
        if off < 0:
            off = len(fr) + off
        try:
            v = read_field(fr, f, endian)
        except Exception as e:
            out.append((max(0, off), max(0, off), "err", f["name"], str(e)))
            continue
        unit = f" {f['unit']}" if f.get("unit") else ""
        out.append((off, off + field_span(f), "field", f["name"], _fmt(v) + unit))
    cw = crc_width(spec)
    if cw and len(fr) >= cw:
        start = int(spec.get("crc_from") or 0)
        val, _ = checksum(spec["crc"], fr[start:len(fr) - cw])
        got = int.from_bytes(fr[-cw:], _e(spec.get("crc_endian") or "<"))
        ok = "✓" if val == got else _TF("✗ очікувалось {0:0{1}X}", val, cw * 2)
        out.append((len(fr) - cw, len(fr), "crc", spec["crc"], f"{got:0{cw * 2}X} {ok}"))
    return sorted(out, key=lambda x: (x[0], x[1]))


# ================================ перевірка опису ================================
def validate(spec):
    """→ [(рівень «err»/«warn», текст)] — помилки й попередження в описі."""
    out = []

    def err(t):
        out.append(("err", t))

    def warn(t):
        out.append(("warn", t))
    fields = spec.get("fields", [])
    names = [f.get("name", "") for f in fields]
    dup = sorted({n for n in names if names.count(n) > 1 and not str(fields[names.index(n)].get("for") or "")})
    if dup:
        warn(_TF("Однакові назви полів: {0}", ", ".join(dup)))
    for f in fields:
        if f.get("type") not in FIELD_TYPES:
            err(_TF("Поле «{0}»: невідомий тип {1}", f.get("name"), f.get("type")))
            continue
        if f["type"] == "bits":
            n, w = int(f.get("n") or 0), max(1, int(f.get("width") or 1))
            if n + w > 32:
                err(_TF("Поле «{0}»: біти {1}…{2} не вміщаються в 32 біти", f["name"], n, n + w - 1))
        if f.get("enum") and not parse_enum(f["enum"]):
            warn(_TF("Поле «{0}»: перелік не розпізнано (формат «0=OFF, 1=ON»)", f["name"]))
        if f.get("scale") in (0, "0", 0.0):
            err(_TF("Поле «{0}»: масштаб 0", f["name"]))
    kind = spec.get("kind") or "binary"
    if kind == "text":
        try:
            rx = re.compile(spec.get("regex") or "")
            if not rx.groupindex:
                err(_T("У регулярному виразі немає іменованих груп (?P<назва>…)"))
        except re.error as e:
            err(_TF("Регулярний вираз: {0}", e))
        return out
    if kind == "csv" and not fields:
        warn(_T("Поля не задано — колонки називатимуться col1, col2…"))
    if kind != "binary":
        return out
    sync = spec.get("sync") or ""
    try:
        sb = bytes.fromhex(sync)
    except ValueError:
        err(_TF("Sync «{0}» — не HEX", sync))
        sb = b""
    framing = spec.get("framing") or "none"
    lm = spec.get("len_mode") or "field"
    if lm == "framing" and framing == "none":
        err(_T("Довжина «з обрамлення» потребує обрамлення (COBS / SLIP / HDLC / роздільник)"))
    if framing == "none" and not sb:
        warn(_T("Без sync і обрамлення декодер не зможе знайти початок кадру після збою"))
    if framing == "none" and len(sb) == 1:
        warn(_T("Sync з одного байта часто трапляється в даних — CRC обов'язкова, бажано 2 байти sync"))
    cw = crc_width(spec)
    if not cw:
        warn(_T("Без контрольної суми зіпсовані кадри не відрізнити від правильних"))
    types = parse_type_names(spec.get("type_names"))
    regions = [(0, len(sb), "sync")] if sb else []
    if lm == "field":
        lo, ls = int(spec.get("len_off") or 0), int(spec.get("len_size") or 1)
        if lo < len(sb):
            err(_T("Поле довжини перекриває sync"))
        regions.append((lo, lo + ls, _T("довжина")))
    if spec.get("type_size"):
        to, ts_ = int(spec.get("type_off") or 0), int(spec["type_size"])
        regions.append((to, to + ts_, _T("тип")))
        if not types:
            warn(_T("Задано поле типу, але немає назв типів — повідомлення будуть «TYPE N»"))
    for f in fields:
        want = str(f.get("for") or "").strip()
        if want and spec.get("type_size") and _int(want) is None and want not in types.values():
            warn(_TF("Поле «{0}»: тип «{1}» не знайдено серед назв типів", f.get("name"), want))
        if want and not spec.get("type_size"):
            warn(_TF("Поле «{0}» прив'язане до типу, але поле типу не задано", f.get("name")))
    for mt in (list(types) or [None]):
        total = frame_length(spec, mt)
        regs = list(regions)
        if cw:
            regs.append((total - cw, total, "CRC"))
        for f in fields_for(spec, mt):
            if f.get("type") not in FIELD_TYPES:
                continue
            off = int(f.get("off", 0))
            off = total + off if off < 0 else off
            end = off + field_span(f)
            if off < 0 or end > total:
                err(_TF("Поле «{0}» ({1}…{2}) виходить за кадр довжиною {3}", f["name"], off, end - 1, total))
                continue
            for a, b, nm in regs:
                if off < b and a < end and f["type"] != "bits":
                    warn(_TF("Поле «{0}» ({1}…{2}) перекриває «{3}» ({4}…{5})", f["name"], off, end - 1, nm, a, b - 1))
            if f["type"] != "bits":
                regs.append((off, end, f["name"]))
        if cw and int(spec.get("crc_from") or 0) >= total - cw:
            err(_T("Діапазон CRC порожній: «рахувати з байта» ≥ початку CRC"))
        if lm == "fixed":
            break
    if lm == "field" and int(spec.get("max_len") or 512) < frame_length(spec, next(iter(types), None)):
        err(_T("«Максимум» менший за довжину кадру"))
    # прибираємо дублікати (однакові для різних типів)
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


# ================================ автопідбір формату ================================
def _printable_ratio(data):
    if not data:
        return 0
    ok = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13) or b >= 0xC0)
    return ok / len(data)


def _detect_text(data):
    text = data.decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()][:200]
    if len(lines) < 2:
        return []
    out = []
    js = [ln for ln in lines if ln.lstrip().startswith("{")]
    if len(js) >= 0.6 * len(lines):
        try:
            from .extra import flatten
            obj = flatten(json.loads(js[-1] if len(js) > 1 else js[0]))
            fields = [{"name": k, "type": "f32", "off": 0, "unit": ""} for k, v in obj.items() if isinstance(v, (int, float))]
            sp = dict(new_spec(_T("Автопідбір: JSON")), kind="json", fields=fields)
            out.append((0.95, sp, [_T("рядки — JSON-об'єкти"), _TF("числових полів: {0}", len(fields))]))
        except ValueError:
            pass
    kv = [re.findall(r"([A-Za-z_][\w.]*)\s*[=:]\s*([-+]?\d[\d.eE+-]*)", ln) for ln in lines]
    good = [p for p in kv if p]
    if len(good) >= 0.6 * len(lines):
        keys = []
        for p in good:
            for k, _ in p:
                if k not in keys:
                    keys.append(k)
        sp = dict(new_spec(_T("Автопідбір: key=value")), kind="kv",
                  fields=[{"name": k, "type": "f32", "off": 0, "unit": ""} for k in keys])
        out.append((0.9 * len(good) / len(lines), sp, [_TF("пари «ключ=значення»: {0}", ", ".join(keys[:12]))]))
    for sep in (",", ";", "\t", " "):
        counts = [ln.count(sep) for ln in lines]
        common = max(set(counts), key=counts.count)
        share = counts.count(common) / len(counts)
        if common >= 1 and share >= 0.7:
            rows = [ln.split(sep) for ln in lines if ln.count(sep) == common]
            numeric = sum(1 for r in rows if sum(_isnum(x) for x in r) >= len(r) * 0.6)
            if numeric >= 0.6 * len(rows):
                header = rows[0] if not any(_isnum(x) for x in rows[0]) else None
                names = [re.sub(r"\W+", "_", h.strip()) or f"col{i + 1}" for i, h in enumerate(header)] if header \
                    else [f"col{i + 1}" for i in range(common + 1)]
                sp = dict(new_spec(_T("Автопідбір: CSV")), kind="csv", csv_sep="\\t" if sep == "\t" else sep,
                          fields=[{"name": n, "type": "f32", "off": 0, "unit": ""} for n in names])
                out.append((0.85 * share, sp, [_TF("роздільник «{0}», колонок {1}", {"\t": "TAB", " ": _T("пробіл")}.get(sep, sep), common + 1)]))
                break
    if not out:
        # регулярний вираз за шаблоном найчастішого рядка: числа → групи
        shape = {}
        for ln in lines:
            sh = _NUM.sub("#", ln)
            shape[sh] = shape.get(sh, 0) + 1
        sh, n = max(shape.items(), key=lambda x: x[1])
        if "#" in sh and n >= 2:
            parts = sh.split("#")
            rx, names = "", []
            for i, p in enumerate(parts):
                rx += re.escape(p)
                if i < len(parts) - 1:
                    lab = re.findall(r"([A-Za-z_]\w*)\W*$", p)
                    nm = lab[0].lower() if lab and lab[0].lower() not in names else f"v{i + 1}"
                    names.append(nm)
                    rx += rf"(?P<{nm}>[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)"
            sp = dict(new_spec(_T("Автопідбір: текст")), kind="text", regex=rx,
                      fields=[{"name": k, "type": "f32", "off": 0, "unit": ""} for k in names])
            out.append((0.7 * n / len(lines), sp, [_TF("шаблон рядка: {0}", sh[:60])]))
    return out


def _split_framing(data):
    """Спробувати COBS/SLIP/HDLC → [(назва, кадри)]."""
    from ..devtools import coding
    res = []
    for name, sep, dec in (("cobs", b"\x00", coding.cobs_decode), ("slip", b"\xc0", coding.slip_decode),
                           ("hdlc", b"\x7e", coding.hdlc_decode)):
        parts = data.split(sep)[1:-1]
        parts = [p for p in parts if p]
        if len(parts) < 4:
            continue
        frames = []
        for p in parts:
            try:
                frames.append(dec(p + sep) if name == "cobs" else dec(p))
            except (ValueError, IndexError):
                pass
        if len(frames) >= 0.8 * len(parts) and all(3 <= len(f) <= 1024 for f in frames):
            lens = {len(f) for f in frames}
            if name != "cobs" or len(lens) <= max(3, len(frames) // 3):
                res.append((name, frames))
    return res


def _find_sync(data, per_len=3):
    """Кандидати sync: найчастіші n-грами (n = 4…1), крім 00…/FF…, що трапляються з кроком ≥ n+2.
    → [(байти, кількість, позиції)]; остаточний вибір робить detect() за тим, яку частку потоку вдалося розібрати."""
    out = []
    for n in (4, 3, 2, 1):
        counts = {}
        for i in range(len(data) - n):
            k = data[i:i + n]
            counts[k] = counts.get(k, 0) + 1
        taken = 0
        for k, c in sorted(counts.items(), key=lambda x: -x[1]):
            if c < 4 or taken >= per_len:
                break
            if k == bytes(n) or k == b"\xff" * n:
                continue
            pos = [m.start() for m in re.finditer(re.escape(k), data)]
            # sync, що трапляється і в даних, дає короткі «кадри» — такі позиції відкидаємо
            clean = [pos[0]]
            for p_ in pos[1:]:
                if p_ - clean[-1] >= n + 2:
                    clean.append(p_)
            if len(clean) >= 4:
                out.append((k, len(clean), clean))
                taken += 1
    # перший байт довшого кандидата — теж кандидат (CRSF: «C8 18» частий, але sync лише C8)
    have = {k for k, *_ in out}
    for k, *_ in list(out):
        h = k[:1]
        if len(k) > 1 and h not in have and h not in (b"\x00", b"\xff"):
            have.add(h)
            pos = [m.start() for m in re.finditer(re.escape(h), data)]
            clean = [pos[0]]
            for p_ in pos[1:]:
                if p_ - clean[-1] >= 3:
                    clean.append(p_)
            out.append((h, len(clean), clean))
    return out


def _crc_search(frames, max_from=6):
    """Підібрати контрольну суму: [(назва, з_байта, порядок, ширина)]."""
    cands = [(n, w // 8) for n, w, *_ in crcmod.CHECKSUMS] + [(s.name, s.width // 8) for s in crcmod.CATALOG]
    frames = [f for f in frames if len(f) >= 4][:24]
    if len(frames) < 3:
        return []
    # частина «кадрів» може бути розрізана sync-байтом у даних — допускаємо чверть невдач
    need_miss = len(frames) // 4
    found = []
    for name, w in cands:
        if w not in (1, 2, 3, 4):
            continue
        for start in range(0, max_from):
            for e in ("<", ">") if w > 1 else ("<",):
                ok = miss = 0
                for f in frames:
                    if len(f) - w > start:
                        val, _ = checksum(name, f[start:len(f) - w])
                        if val == int.from_bytes(f[-w:], _e(e)):
                            ok += 1
                            continue
                    miss += 1
                    if miss > need_miss:
                        break
                if miss <= need_miss and ok >= 3:
                    found.append((name, start, e, w))
        if found and w >= 2:
            break
    # однакові за результатом варіанти (SUM/XOR на 1-байтних кадрах) — перевага CRC, ширшим і з меншим зсувом
    found.sort(key=lambda x: (-x[3], 0 if x[0].startswith("CRC") else 1, x[1]))
    return found


def _len_field(frames, hdr_from, max_off=8):
    for off in range(hdr_from, max_off):
        for size in (1, 2):
            for e in ("<", ">") if size > 1 else ("<",):
                adds = {}
                for f in frames:
                    if len(f) >= off + size:
                        a = len(f) - int.from_bytes(f[off:off + size], _e(e))
                        adds[a] = adds.get(a, 0) + 1
                if not adds:
                    continue
                add, n = max(adds.items(), key=lambda x: x[1])
                good = [f for f in frames if len(f) >= off + size and len(f) - int.from_bytes(f[off:off + size], _e(e)) == add]
                if n >= 0.75 * len(frames) and len({len(f) for f in good}) > 1 and 0 <= add <= 16:
                    return off, size, e, add
    return None


def _type_field(frames, skip, hdr_end):
    best = None
    for off in range(hdr_end):
        if off in skip:
            continue
        vals = [f[off] for f in frames if len(f) > off]
        distinct = set(vals)
        if 2 <= len(distinct) <= 16 and len(distinct) < len(vals) / 2:
            by = {}
            for f in frames:
                by.setdefault(f[off], set()).add(len(f))
            consistent = sum(1 for s in by.values() if len(s) == 1) / len(by)
            score = consistent - len(distinct) / 40
            if best is None or score > best[1]:
                best = (off, score, sorted(distinct))
    return best


def _guess_fields(frames, start, end, prefix=""):
    """Запропонувати поля для байтів start…end (без CRC) за поведінкою значень у кількох кадрах."""
    fields = []
    off = start
    n = 1
    while off < end:
        col = [f[off:off + 4] for f in frames if len(f) >= off + 4 and off + 4 <= end]
        if len(col) >= 3 and off + 4 <= end:
            fl = [struct.unpack("<f", c)[0] for c in col]
            if all(math.isfinite(x) and (x == 0 or 1e-4 < abs(x) < 1e7) for x in fl) and len(set(fl)) > 1:
                fields.append({"name": f"{prefix}f{n}", "type": "f32", "off": off, "scale": 1, "add": 0, "unit": "", "n": 0})
                off += 4
                n += 1
                continue
        if off + 2 <= end:
            col = [struct.unpack_from("<H", f, off)[0] for f in frames if len(f) >= off + 2]
            hi = {v >> 8 for v in col}
            signed = any(v >= 0x8000 for v in col) and any(v < 0x8000 for v in col)
            if len(set(col)) > 1 and (len(hi) > 1 or signed):
                fields.append({"name": f"{prefix}v{n}", "type": "i16" if signed else "u16", "off": off, "scale": 1,
                               "add": 0, "unit": "", "n": 0})
                off += 2
                n += 1
                continue
        fields.append({"name": f"{prefix}b{n}", "type": "u8", "off": off, "scale": 1, "add": 0, "unit": "", "n": 0})
        off += 1
        n += 1
    return fields[:48]


def _detect_binary(frames, framing="none", sync=b""):
    why = []
    sp = new_spec(_T("Автопідбір"))
    sp.update(framing=framing, sync=sync.hex(" ").upper(), type_size=0, type_names="", fields=[], crc=_T("немає"))
    if framing != "none":
        why.append(_TF("обрамлення {0}: кадрів {1}", framing.upper(), len(frames)))
    if sync:
        why.append(_TF("sync {0}", sync.hex(" ").upper()))
    lens = [len(f) for f in frames]
    lf = _len_field(frames, len(sync)) if len(set(lens)) > 1 else None
    if lf:          # для CRC беремо лише кадри, довжина яких узгоджується з полем довжини
        off, size, e, add = lf
        frames = [f for f in frames if len(f) - int.from_bytes(f[off:off + size], _e(e)) == add] or frames
        lens = [len(f) for f in frames]
    crc = _crc_search(frames, max_from=len(sync) + 4)
    cw = 0
    if crc:
        name, start, e, cw = crc[0]
        sp.update(crc=name, crc_from=start, crc_endian=e)
        why.append(_TF("контрольна сума {0} з байта {1} ({2})", name, start, "LE" if e == "<" else "BE"))
    if len(set(lens)) == 1 and not lf:
        sp.update(len_mode="fixed" if framing == "none" else "framing", fixed_len=lens[0], len_size=0)
        why.append(_TF("усі кадри по {0} Б", lens[0]))
    elif lf:
        off, size, e, add = lf
        sp.update(len_mode="field", len_off=off, len_size=size, len_add=add, endian=e)
        why.append(_TF("поле довжини: зсув {0}, {1} Б, загальна = значення {2:+d}", off, size, add))
    elif framing != "none":
        sp.update(len_mode="framing", len_size=0)
        why.append(_T("довжина — з обрамлення"))
    else:
        return None
    sp["max_len"] = max(64, max(lens) * 2)
    skip = set(range(len(sync)))
    hdr = len(sync)
    if sp["len_mode"] == "field":
        skip |= set(range(sp["len_off"], sp["len_off"] + sp["len_size"]))
        hdr = max(hdr, sp["len_off"] + sp["len_size"])
    tf = _type_field(frames, skip, min(hdr + 3, min(lens) - cw)) if len(frames) >= 4 else None
    if tf and tf[1] > 0.5:
        off, _, vals = tf
        sp.update(type_off=off, type_size=1, type_names="\n".join(f"{v}=TYPE_{v}" for v in vals))
        why.append(_TF("поле типу: зсув {0}, значення {1}", off, ", ".join(map(str, vals))))
        hdr = max(hdr, off + 1)
        fields = []
        for v in vals:
            grp = [f for f in frames if f[off] == v]
            for fd in _guess_fields(grp, hdr, min(len(f) for f in grp) - cw, prefix=f"t{v}_"):
                fd["for"] = str(v)
                fields.append(fd)
        sp["fields"] = fields[:64]
    else:
        sp["fields"] = _guess_fields(frames, hdr, min(lens) - cw)
    return sp, why


def detect(data, limit=3):
    """Автопідбір опису за захопленими байтами → [{"spec", "score" 0…1, "why": [пояснення], "frames"}]."""
    data = bytes(data[-65536:])
    res = []
    if _printable_ratio(data) > 0.92:
        for score, sp, why in _detect_text(data):
            res.append((score, sp, why))
    else:
        for name, frames in _split_framing(data):
            pre = frames[0][:2]
            sync = pre if len(pre) == 2 and sum(f.startswith(pre) for f in frames) >= 0.9 * len(frames) else b""
            r = _detect_binary(frames, name, sync)
            if r:
                res.append((0, r[0], r[1]))
        for sync, _c, pos in _find_sync(data):
            frames = [data[a:b] for a, b in zip(pos, pos[1:])]
            lens = [len(f) for f in frames]
            common = max(set(lens), key=lens.count)
            # кадри, що «склеїлися» через sync у даних, відкидаємо для фіксованої довжини
            if lens.count(common) >= 0.6 * len(lens):
                eq = [f for f in frames if len(f) == common]
                r = _detect_binary(eq, "none", sync)
                if r:
                    res.append((0, r[0], r[1]))
            r = _detect_binary(frames, "none", sync)
            if r:
                res.append((0, r[0], r[1]))
    # оцінка: яку частку потоку розбирає декодер
    scored = []
    for score, sp, why in res:
        d = CustomDecoder(sp)
        try:
            msgs = d.feed(data, 0.0)
        except Exception:
            continue
        used = sum(len(m.raw) for m in msgs)
        cover = used / max(1, len(data))
        if sp.get("kind") == "binary":
            # CRC підтверджує межі кадрів
            score = cover * (1.0 if crc_width(sp) else 0.7)
        else:
            score = min(score, 0.4 + 0.6 * cover)
        if msgs:
            scored.append({"spec": sp, "score": round(score, 3), "why": why, "frames": len(msgs), "bad": d.bad})
    scored.sort(key=lambda x: -x["score"])
    uniq, seen = [], set()
    for c in scored:
        k = json.dumps({k: v for k, v in c["spec"].items() if k not in ("id", "name")}, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq[:limit]


# ================================ кодогенерація ================================
def _ident(s, default="proto"):
    s = re.sub(r"\W+", "_", s.strip().lower()).strip("_")
    s = re.sub(r"[^a-z0-9_]", "", s) or default
    return ("p_" + s) if s[0].isdigit() else s


def _crc_c(spec, name):
    cname = spec.get("crc") or ""
    if cname in NO_CRC:
        return ""
    cs = crcmod.BY_NAME.get(cname)
    if cs:
        w = cs.width
        ct = "uint8_t" if w <= 8 else "uint16_t" if w <= 16 else "uint32_t" if w <= 32 else "uint64_t"
        top = f"0x{1 << (w - 1):X}" if not cs.refin else ""
        mask = f"0x{(1 << w) - 1:X}"
        body = [f"/* {cname}: poly 0x{cs.poly:X}, init 0x{cs.init:X}, refin {int(cs.refin)}, refout {int(cs.refout)}, "
                f"xorout 0x{cs.xorout:X} */",
                f"static {ct} {name}_crc(const uint8_t *d, size_t n)", "{", f"    {ct} c = 0x{cs.init:X};"]
        if cs.refin:
            rpoly = int(format(cs.poly, f"0{w}b")[::-1], 2)
            body += ["    while (n--) {", "        c ^= *d++;", "        for (int i = 0; i < 8; i++)",
                     f"            c = (c & 1) ? (c >> 1) ^ 0x{rpoly:X} : c >> 1;", "    }"]
        else:
            body += ["    while (n--) {", f"        c ^= ({ct})(*d++) << {w - 8};", "        for (int i = 0; i < 8; i++)",
                     f"            c = (c & {top}) ? ((c << 1) ^ 0x{cs.poly:X}) & {mask} : (c << 1) & {mask};", "    }"]
        if cs.refin != cs.refout:
            body += [f"    /* refin != refout: потрібне віддзеркалення результату на {w} біт */"]
        body += [f"    return c ^ 0x{cs.xorout:X};", "}"]
        return "\n".join(body)
    w = checksum(cname, b"")[1]
    ct = {1: "uint8_t", 2: "uint16_t", 4: "uint32_t"}.get(w, "uint32_t")
    if "XOR" in cname.upper():
        op = "c ^= *d++;"
    elif "FLETCHER" in cname.upper() or "ADLER" in cname.upper() or "INTERNET" in cname.upper():
        return f"/* {cname}: реалізуйте за документацією; у Python-модулі нижче є еталон (serial_tools/crc.py) */\n" \
               f"{ct} {name}_crc(const uint8_t *d, size_t n);"
    else:
        op = "c += *d++;"
    neg = "    c = -c;\n" if "TWO" in cname.upper() or "ДОПОВН" in cname.upper() or "2'S" in cname.upper() else ""
    return f"/* {cname} */\nstatic {ct} {name}_crc(const uint8_t *d, size_t n)\n{{\n    {ct} c = 0;\n    while (n--) {op}\n{neg}    return c;\n}}"


def codegen_c(spec):
    """Заголовок C: структури кадрів (packed), константи, CRC, перевірка кадру."""
    name = _ident(spec.get("name", "proto"))
    up = name.upper()
    lines = [f"/* {spec.get('name')} — згенеровано Embedded Dev Toolkit. */", "#pragma once", "#include <stdint.h>",
             "#include <stddef.h>", "#include <string.h>", ""]
    kind = spec.get("kind") or "binary"
    if kind != "binary":
        names = [f["name"] for f in spec.get("fields", [])]
        lines.append(f"/* Текстовий формат ({kind}). Приклад розбору рядка: */")
        if kind == "csv":
            fmt = (spec.get("csv_sep") or ",").replace("\\t", "\\t").join(["%f"] * len(names))
            lines += ["typedef struct { " + " ".join(f"float {_ident(n, 'v')};" for n in names) + f" }} {name}_t;",
                      f"static int {name}_parse(const char *s, {name}_t *m)", "{",
                      f'    return sscanf(s, "{fmt}", ' + ", ".join(f"&m->{_ident(n, 'v')}" for n in names) + f") == {len(names)};",
                      "}"]
            lines.insert(4, "#include <stdio.h>")
        else:
            lines.append(f"/* поля: {', '.join(names)} */")
        return "\n".join(lines) + "\n"
    endian = spec.get("endian") or "<"
    sync = _hex(spec.get("sync"))
    cw = crc_width(spec)
    if endian == ">":
        lines += ["/* УВАГА: протокол big-endian — на little-endian MCU багатобайтові поля треба перевертати", " * (__builtin_bswap16/32) після memcpy у структуру. */", ""]
    if sync:
        lines.append(f"#define {up}_SYNC {{ " + ", ".join(f"0x{b:02X}" for b in sync) + " }")
        lines.append(f"#define {up}_SYNC_LEN {len(sync)}")
    types = parse_type_names(spec.get("type_names"))
    for k, v in types.items():
        lines.append(f"#define {up}_{_ident(v, 't').upper()} {k}")
    if spec.get("len_mode") == "fixed":
        lines.append(f"#define {up}_FRAME_LEN {int(spec.get('fixed_len') or 1)}")
    else:
        lines.append(f"#define {up}_MAX_LEN {int(spec.get('max_len') or 512)}")
    lines.append(f"#define {up}_CRC_LEN {cw}")
    lines.append("")
    for f in spec.get("fields", []):
        en = parse_enum(f.get("enum"))
        if en:
            lines.append(f"enum {name}_{_ident(f['name'], 'f')} {{ " + ", ".join(
                f"{up}_{_ident(f['name'], 'f').upper()}_{_ident(v, 'v').upper()} = {k}" for k, v in en.items()) + " };")
    for mt in (list(types) or [None]):
        tname = _ident(types[mt], "t") if mt is not None else "frame"
        total = frame_length(spec, mt)
        members, pos, pad = [], 0, 0
        items = []
        if sync:
            items.append((0, len(sync), f"uint8_t sync[{len(sync)}];"))
        if spec.get("len_mode") == "field" and spec.get("len_size"):
            lo, ls = int(spec.get("len_off") or 0), int(spec["len_size"])
            items.append((lo, ls, f"{ {1: 'uint8_t', 2: 'uint16_t', 4: 'uint32_t'}.get(ls, 'uint8_t')} len;"))
        if spec.get("type_size"):
            to, ts_ = int(spec.get("type_off") or 0), int(spec["type_size"])
            items.append((to, ts_, f"{ {1: 'uint8_t', 2: 'uint16_t', 4: 'uint32_t'}.get(ts_, 'uint8_t')} type;"))
        bitgroups = {}
        for f in fields_for(spec, mt):
            off = int(f.get("off", 0))
            off = total + off if off < 0 else off
            t, cnt = f["type"], field_count(f)
            nm = _ident(f["name"], "f")
            unit = f"  /* {f.get('unit')} */" if f.get("unit") else ""
            if t == "bits":
                bitgroups.setdefault(off, []).append(f)
                continue
            if t in ("char", "bytes", "u24"):
                decl = f"{C_TYPE[t]} {nm}[{field_size(f) * (cnt if t == 'u24' else 1)}];"
            else:
                decl = f"{C_TYPE[t]} {nm}" + (f"[{cnt}]" if cnt > 1 else "") + ";"
            sc = float(f.get("scale") or 1)
            if sc != 1 or float(f.get("add") or 0):
                unit += f"  /* фізичне = raw * {sc:g} + {float(f.get('add') or 0):g} */"
            items.append((off, field_span(f), decl + unit))
        for off, grp in bitgroups.items():
            size = max(field_size(f) for f in grp)
            ct = {1: "uint8_t", 2: "uint16_t", 4: "uint32_t"}[size]
            desc = ", ".join(f"{f['name']}: біти {int(f.get('n') or 0)}…{int(f.get('n') or 0) + max(1, int(f.get('width') or 1)) - 1}" for f in grp)
            items.append((off, size, f"{ct} flags_{off};  /* {desc} */"))
        if cw:
            items.append((total - cw, cw, f"{ {1: 'uint8_t', 2: 'uint16_t', 3: 'uint8_t', 4: 'uint32_t'}[cw]} crc" + ("[3]" if cw == 3 else "") + ";"))
        items.sort()
        for off, size, decl in items:
            if off < pos:
                members.append(f"    /* перекриття на зсуві {off}: {decl} */")
                continue
            if off > pos:
                members.append(f"    uint8_t _pad{pad}[{off - pos}];")
                pad += 1
            members.append(f"    {decl}")
            pos = off + size
        if pos < total:
            members.append(f"    uint8_t _pad{pad}[{total - pos}];")
        lines += ["#pragma pack(push, 1)", "typedef struct {"] + members + [f"}} {name}_{tname}_t;", "#pragma pack(pop)",
                  f"_Static_assert(sizeof({name}_{tname}_t) == {total}, \"{name}_{tname}_t size\");", ""]
    crc_fn = _crc_c(spec, name)
    if crc_fn:
        lines += [crc_fn, ""]
    lines += ["/* Перевірка кадру: 1 — sync, довжина і CRC збігаються. */",
              f"static int {name}_check(const uint8_t *f, size_t n)", "{"]
    if sync:
        lines.append(f"    static const uint8_t s[] = {up}_SYNC;")
        lines.append("    if (n < sizeof s || memcmp(f, s, sizeof s)) return 0;")
    if spec.get("len_mode") == "field" and spec.get("len_size"):
        lo, ls = int(spec.get("len_off") or 0), int(spec["len_size"])
        expr = " | ".join(f"((size_t)f[{lo + (k if endian == '<' else ls - 1 - k)}] << {8 * k})" for k in range(ls))
        lines.append(f"    if (n < {lo + ls} || ({expr}) + ({int(spec.get('len_add') or 0)}) != n) return 0;")
    elif spec.get("len_mode") == "fixed":
        lines.append(f"    if (n != {up}_FRAME_LEN) return 0;")
    if cw:
        ce = spec.get("crc_endian") or "<"
        expr = " | ".join(f"((uint32_t)f[n - {cw - k if ce == '<' else k + 1}] << {8 * k})" for k in range(cw))
        lines.append(f"    return {name}_crc(f + {int(spec.get('crc_from') or 0)}, n - {cw} - {int(spec.get('crc_from') or 0)}) == ({expr});")
    else:
        lines.append("    return 1;")
    lines += ["}", ""]
    fr = spec.get("framing") or "none"
    if fr != "none":
        lines.append(f"/* Обрамлення: {fr.upper()} — кадр треба розпакувати перед {name}_check() і запакувати після збирання. */")
    return "\n".join(lines) + "\n"


def codegen_py(spec):
    """Самодостатній модуль Python: parse(frame) / build(values) / Reader для потоку."""
    name = _ident(spec.get("name", "proto"))
    slim = {k: v for k, v in spec.items() if k not in ("sample", "id") and not k.startswith("_")}
    slim["fields"] = [dict(f) for f in spec.get("fields", [])]
    cname = spec.get("crc") or ""
    cs = crcmod.BY_NAME.get(cname)
    crc_code = "def crc(data):\n    return None\n"
    if cs:
        crc_code = f'''def crc(data, _w={cs.width}, _poly=0x{cs.poly:X}, _init=0x{cs.init:X}, _refin={cs.refin}, _refout={cs.refout}, _xor=0x{cs.xorout:X}):
    """{cname}"""
    def refl(v, n):
        return int(format(v, "0%db" % n)[::-1], 2)
    c, top, mask = _init, 1 << (_w - 1), (1 << _w) - 1
    for b in data:
        c ^= (refl(b, 8) if _refin else b) << (_w - 8) if _w >= 8 else 0
        for _ in range(8):
            c = ((c << 1) ^ _poly) & mask if c & top else (c << 1) & mask
    if _refout:
        c = refl(c, _w)
    return c ^ _xor
'''
    elif cname not in NO_CRC:
        crc_code = ("def crc(data):\n    # " + cname + "\n    " +
                    ("v = 0\n    for b in data:\n        v ^= b\n    return v\n" if "XOR" in cname.upper() else
                     "return sum(data) & " + hex((1 << (8 * checksum(cname, b'')[1])) - 1) + "\n"))
    return f'''"""{spec.get("name")} — згенеровано Embedded Dev Toolkit.

    from {name} import parse, build, Reader
    r = Reader()
    for msg in r.feed(serial.read(256)): print(msg)
"""
import json
import struct

SPEC = json.loads({json.dumps(json.dumps(slim, ensure_ascii=False), ensure_ascii=False)})
CODES = {{"u8": "B", "i8": "b", "u16": "H", "i16": "h", "u32": "I", "i32": "i", "u64": "Q", "i64": "q",
         "f16": "e", "f32": "f", "f64": "d", "bool": "?"}}
SIZES = {{k: struct.calcsize(v) for k, v in CODES.items()}}
SIZES.update(u24=3)


{crc_code}

def _crc_len():
    return {crc_width(spec)}


def _enum(f):
    out = {{}}
    for part in (f.get("enum") or "").replace("\\n", ",").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[int(k.strip(), 0)] = v.strip()
    return out


def _size(f):
    t = f["type"]
    if t in ("char", "bytes"):
        return max(1, int(f.get("n") or 1))
    if t == "bits":
        top = int(f.get("n") or 0) + max(1, int(f.get("width") or 1))
        return 1 if top <= 8 else 2 if top <= 16 else 4
    return SIZES[t]


def _read(fr, f, endian):
    off = int(f.get("off", 0))
    off = len(fr) + off if off < 0 else off
    t, e = f["type"], f.get("endian") or endian
    size, cnt = _size(f), max(1, int(f.get("count") or 1)) if f["type"] not in ("char", "bytes") else 1
    out = []
    for k in range(cnt):
        b = fr[off + k * size: off + (k + 1) * size]
        if len(b) < size:
            raise ValueError("field out of frame: " + f["name"])
        if t == "char":
            v = b.split(b"\\0")[0].decode("utf-8", "replace")
        elif t == "bytes":
            v = b.hex()
        elif t == "bits":
            v = (int.from_bytes(b, "little" if e == "<" else "big") >> int(f.get("n") or 0)) & ((1 << max(1, int(f.get("width") or 1))) - 1)
        elif t == "u24":
            v = int.from_bytes(b, "little" if e == "<" else "big")
        else:
            v = struct.unpack(e + CODES[t], b)[0]
        names = _enum(f)
        if names and isinstance(v, int) and t != "bool":
            v = names.get(v, v)
        elif isinstance(v, (int, float)) and t not in ("bool", "bits"):
            sc, ad = float(f.get("scale") or 1), float(f.get("add") or 0)
            if sc != 1 or ad:
                v = v * sc + ad
        out.append(v)
    return out[0] if cnt == 1 else out


def check(fr):
    """True, якщо кадр цілий (sync, довжина, CRC)."""
    sync = bytes.fromhex(SPEC.get("sync") or "")
    if sync and not fr.startswith(sync):
        return False
    e = "little" if SPEC.get("endian", "<") == "<" else "big"
    if SPEC.get("len_mode") == "field" and SPEC.get("len_size"):
        o, s = int(SPEC["len_off"]), int(SPEC["len_size"])
        if len(fr) < o + s or int.from_bytes(fr[o:o + s], e) + int(SPEC.get("len_add") or 0) != len(fr):
            return False
    elif SPEC.get("len_mode") == "fixed" and len(fr) != int(SPEC["fixed_len"]):
        return False
    w = _crc_len()
    if w:
        got = int.from_bytes(fr[-w:], "little" if SPEC.get("crc_endian", "<") == "<" else "big")
        return crc(fr[int(SPEC.get("crc_from") or 0):len(fr) - w]) == got
    return True


def parse(fr):
    """Кадр → (тип, {{поле: значення}})."""
    endian = SPEC.get("endian", "<")
    mtype = None
    if SPEC.get("type_size"):
        o, s = int(SPEC["type_off"]), int(SPEC["type_size"])
        mtype = int.from_bytes(fr[o:o + s], "little" if endian == "<" else "big")
    out = {{}}
    for f in SPEC["fields"]:
        want = str(f.get("for") or "").strip()
        if want and mtype is not None and want != str(mtype):
            try:
                if int(want, 0) != mtype:
                    continue
            except ValueError:
                continue
        out[f["name"]] = _read(fr, f, endian)
    return mtype, out


class Reader:
    """Пошук кадрів у потоці байтів (sync + довжина/фіксована)."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        sync = bytes.fromhex(SPEC.get("sync") or "")
        e = "little" if SPEC.get("endian", "<") == "<" else "big"
        while True:
            i = self.buf.find(sync) if sync else 0
            if i < 0:
                del self.buf[:max(0, len(self.buf) - len(sync) + 1)]
                return
            del self.buf[:i]
            if SPEC.get("len_mode") == "fixed":
                n = int(SPEC["fixed_len"])
            else:
                o, s = int(SPEC.get("len_off") or 0), int(SPEC.get("len_size") or 1)
                if len(self.buf) < o + s:
                    return
                n = int.from_bytes(self.buf[o:o + s], e) + int(SPEC.get("len_add") or 0)
            if n <= len(sync) or n > int(SPEC.get("max_len") or 512):
                del self.buf[:1]
                continue
            if len(self.buf) < n:
                return
            fr = bytes(self.buf[:n])
            if check(fr):
                del self.buf[:n]
                yield parse(fr)
            else:
                del self.buf[:1]
'''


def test_parse(spec, hexdata):
    """Для редактора: розібрати вставлені байти → (повідомлення, декодер)."""
    d = CustomDecoder(spec)
    data = sample_bytes(spec, hexdata)
    msgs = d.feed(data, 0.0)
    if d.text_based and d.buf:
        msgs += d.feed(b"\n", 0.0)
    return msgs, d


def sample_bytes(spec, text):
    """Текст прикладу → байти: для бінарних форматів — HEX (пробіли, 0x, коми ігноруються)."""
    if (spec.get("kind") or "binary") != "binary":
        t = text.replace("\r\n", "\n")
        return (t if t.endswith("\n") else t + "\n").encode()
    t = re.sub(r"0[xX]", "", text)
    t = re.sub(r"[^0-9a-fA-F]", "", t)
    if len(t) % 2:
        t = t[:-1]
    return bytes.fromhex(t)


def export_json(spec):
    return json.dumps(spec, ensure_ascii=False, indent=1)
