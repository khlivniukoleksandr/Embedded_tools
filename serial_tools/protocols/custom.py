"""Власні протоколи користувача: опис формату кадру (бінарний або текстовий) → декодер.

Бінарний кадр:  [sync…][…заголовок…][поле довжини][поле типу]…[дані]…[контрольна сума]
  • sync — 0…4 байти (наприклад AA 55);
  • довжина — фіксована або з поля (зсув, розмір, порядок байтів), загальна довжина = значення + поправка;
  • тип повідомлення (необов'язково) — поле з номером; кожне поле можна прив'язати до певного типу;
  • контрольна сума — будь-який CRC з каталогу або SUM/XOR, діапазон «від зсуву до CRC», порядок байтів;
  • поля: u8…u64, i8…i64, f32, f64, bool, bits (біти байта), char[n], bytes[n], з масштабом/зсувом і одиницями.
Текстовий формат: регулярний вираз з іменованими групами, наприклад
  ^T=(?P<temp>[-\\d.]+);H=(?P<hum>[\\d.]+)$
"""
from core.i18n import _T
import json
import re
import struct
import uuid

from .. import crc as crcmod
from .base import Decoder, Msg

FIELD_TYPES = {"u8": "B", "i8": "b", "u16": "H", "i16": "h", "u24": None, "u32": "I", "i32": "i", "u64": "Q", "i64": "q",
               "f32": "f", "f64": "d", "bool": "?", "char": None, "bytes": None, "bits": None}
TYPE_SIZE = {"u8": 1, "i8": 1, "u16": 2, "i16": 2, "u24": 3, "u32": 4, "i32": 4, "u64": 8, "i64": 8, "f32": 4, "f64": 8,
             "bool": 1, "bits": 1}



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


def new_spec(name=_T("Мій протокол")):
    return {"id": uuid.uuid4().hex[:10], "name": name, "kind": "binary", "sync": "AA 55", "endian": "<",
            "len_mode": "field", "fixed_len": 16, "len_off": 2, "len_size": 1, "len_add": 5, "max_len": 512,
            "type_off": 3, "type_size": 1, "type_names": "1=TELEMETRY\n2=STATUS",
            "crc": "CRC-16/MODBUS", "crc_from": 0, "crc_endian": "<", "regex": "",
            "baud": 115200, "notes": "",
            "fields": [{"name": "temp", "type": "i16", "off": 4, "scale": 0.1, "add": 0, "unit": "°C", "for": "1", "n": 0},
                       {"name": "volt", "type": "u16", "off": 6, "scale": 0.001, "add": 0, "unit": _T("В"), "for": "1", "n": 0}]}


def parse_type_names(text):
    out = {}
    for ln in (text or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            try:
                out[int(k.strip(), 0)] = v.strip()
            except ValueError:
                pass
    return out


def read_field(fr, f, endian):
    t = f["type"]
    off = int(f.get("off", 0))
    if off < 0:
        off = len(fr) + off
    if t in ("char", "bytes"):
        n = int(f.get("n") or 1)
        b = fr[off:off + n]
        if len(b) < n:
            raise ValueError(_T("за межами кадру"))
        return b.split(b"\0")[0].decode("utf-8", "replace") if t == "char" else b.hex(" ").upper()
    size = TYPE_SIZE[t]
    b = fr[off:off + size]
    if len(b) < size:
        raise ValueError(_T("за межами кадру"))
    e = f.get("endian") or endian
    if t == "u24":
        v = int.from_bytes(b, "little" if e == "<" else "big")
    elif t == "bits":
        n = int(f.get("n") or 0)       # номер біта; -1 → увесь байт у двійковому вигляді
        return (b[0] >> n) & 1 if 0 <= n <= 7 else format(b[0], "08b")
    else:
        v = struct.unpack(e + FIELD_TYPES[t], b)[0]
    if t == "bool":
        return bool(v)
    sc = float(f.get("scale") or 1)
    ad = float(f.get("add") or 0)
    if sc != 1 or ad:
        v = v * sc + ad
    return v


class CustomDecoder(Decoder):
    view = "generic"

    def __init__(self, spec):
        self.spec = spec
        self.key = "custom:" + spec["id"]
        self.title = "🛠 " + spec["name"]
        self.hint = spec.get("notes") or _T("Власний протокол. Змінити формат: «🛠 Власні протоколи…».")
        self.port = {"baud": int(spec.get("baud") or 115200), "parity": "N", "stop": 1}
        self.text_based = spec.get("kind") == "text"
        self._names = parse_type_names(spec.get("type_names"))
        try:
            self._sync = bytes.fromhex(spec.get("sync") or "")
        except ValueError:
            self._sync = b""
        self._rx = None
        if self.text_based and spec.get("regex"):
            try:
                self._rx = re.compile(spec["regex"])
            except re.error:
                self._rx = None
        super().__init__()

    # ------------------------------ текст ------------------------------
    def _parse_text(self, ts):
        out = []
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > 4096:
                    self.skipped += len(self.buf)
                    self.buf.clear()
                break
            line = bytes(self.buf[:i]).decode("utf-8", "replace").strip("\r")
            del self.buf[:i + 1]
            if not line.strip():
                continue
            m = self._rx.search(line) if self._rx else None
            if not m:
                self.skipped += len(line)
                continue
            f = {}
            units = {x["name"]: x for x in self.spec.get("fields", [])}
            for k, v in m.groupdict().items():
                if v is None:
                    continue
                try:
                    val = float(v) if re.fullmatch(r"[-+]?\d*\.?\d+(e[-+]?\d+)?", v.strip(), re.I) else v
                except ValueError:
                    val = v
                fd = units.get(k)
                if fd and isinstance(val, float):
                    val = val * float(fd.get("scale") or 1) + float(fd.get("add") or 0)
                f[k] = val
                self.put(k, val, fd.get("unit", "") if fd else "", ts)
            typ = self.spec.get("text_type") or "LINE"
            out.append(self.account(Msg(ts, typ, "  ".join(f"{k}={_fmt(v)}" for k, v in f.items()), f, line.encode())))
        return out

    # ------------------------------ бінарний ------------------------------
    def _parse(self, ts):
        if self.text_based:
            return self._parse_text(ts)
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

    def _total_len(self, buf):
        sp = self.spec
        if sp.get("len_mode") == "fixed":
            return int(sp.get("fixed_len") or 1)
        off, size = int(sp.get("len_off") or 0), int(sp.get("len_size") or 1)
        if len(buf) < off + size:
            return None
        v = int.from_bytes(buf[off:off + size], "little" if (sp.get("endian") or "<") == "<" else "big")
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
        got = int.from_bytes(fr[-width:], "little" if (self.spec.get("crc_endian") or "<") == "<" else "big")
        return val == got

    def _decode(self, ts, fr):
        sp = self.spec
        endian = sp.get("endian") or "<"
        mtype = None
        if sp.get("type_size"):
            o, s = int(sp.get("type_off") or 0), int(sp.get("type_size") or 0)
            if s and len(fr) >= o + s:
                mtype = int.from_bytes(fr[o:o + s], "little" if endian == "<" else "big")
        tname = self._names.get(mtype, f"TYPE {mtype}") if mtype is not None else (sp.get("text_type") or "FRAME")
        f = {}
        for fd in sp.get("fields", []):
            want = str(fd.get("for") or "").strip()
            if want and mtype is not None:
                try:
                    if int(want, 0) != mtype:
                        continue
                except ValueError:
                    if want != tname:
                        continue
            try:
                v = read_field(fr, fd, endian)
            except Exception:
                continue
            f[fd["name"]] = v
            self.put(f"{tname}.{fd['name']}" if mtype is not None else fd["name"], v, fd.get("unit", ""), ts)
        s = "  ".join(f"{k}={_fmt(v)}" for k, v in f.items()) or fr[:24].hex(" ").upper()
        return Msg(ts, tname, s, f, fr)


def _fmt(v):
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def test_parse(spec, hexdata):
    """Для редактора: розібрати вставлені байти → (повідомлення, статистика)."""
    d = CustomDecoder(spec)
    data = hexdata.encode() if spec.get("kind") == "text" else bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", hexdata))
    msgs = d.feed(data + (b"\n" if spec.get("kind") == "text" else b""), 0.0)
    return msgs, d


def export_json(spec):
    return json.dumps(spec, ensure_ascii=False, indent=1)
