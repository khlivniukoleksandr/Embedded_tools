"""Розбір CMSIS-SVD: периферія → регістри → бітові поля (з enumeratedValues), derivedFrom, dim-масиви.
Джерела: файл користувача або вбудований архів pyOCD (svd_data.zip)."""
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field


@dataclass
class Field:
    name: str
    offset: int
    width: int
    access: str = ""
    description: str = ""
    enums: dict = field(default_factory=dict)

    @property
    def mask(self):
        return ((1 << self.width) - 1) << self.offset

    def extract(self, value):
        return (value >> self.offset) & ((1 << self.width) - 1)

    def insert(self, reg_value, field_value):
        return (reg_value & ~self.mask) | ((field_value << self.offset) & self.mask)


@dataclass
class Register:
    name: str
    address: int
    size: int = 32
    access: str = "read-write"
    reset: int = 0
    description: str = ""
    fields: list = field(default_factory=list)


@dataclass
class Peripheral:
    name: str
    base: int
    description: str = ""
    group: str = ""
    registers: list = field(default_factory=list)


def _int(text, default=0):
    if text is None:
        return default
    t = text.strip().lower().replace("_", "")
    if t.startswith("#"):
        return int(t[1:].replace("x", "0"), 2)
    if t.startswith("0b"):
        return int(t[2:], 2)
    if t.startswith("0x"):
        return int(t[2:], 16)
    return int(t, 10)            # SVD: десяткове може мати ведучі нулі («00000010»)


def _t(el, tag, default=""):
    x = el.find(tag)
    return re.sub(r"\s+", " ", x.text).strip() if x is not None and x.text else default


def _fields(reg_el):
    out = []
    for f in reg_el.findall("fields/field"):
        if f.find("bitOffset") is not None:
            off, w = _int(_t(f, "bitOffset")), _int(_t(f, "bitWidth", "1"))
        elif f.find("lsb") is not None:
            off = _int(_t(f, "lsb"))
            w = _int(_t(f, "msb")) - off + 1
        else:
            m = re.match(r"\[(\d+):(\d+)\]", _t(f, "bitRange", "[0:0]"))
            msb, lsb = int(m.group(1)), int(m.group(2))
            off, w = lsb, msb - lsb + 1
        enums = {}
        for ev in f.findall("enumeratedValues/enumeratedValue"):
            v = _t(ev, "value")
            if not v:                       # isDefault — без конкретного значення
                continue
            try:
                enums[_int(v)] = _t(ev, "name") + (f" — {_t(ev, 'description')}" if _t(ev, "description") else "")
            except ValueError:
                pass
        out.append(Field(_t(f, "name"), off, w, _t(f, "access"), _t(f, "description"), enums))
    out.sort(key=lambda x: -x.offset)
    return out


def _expand(el, name):
    """dim/dimIncrement/dimIndex → [(ім'я, зсув)]."""
    dim = el.find("dim")
    if dim is None:
        return [(name, 0)]
    n = _int(dim.text)
    inc = _int(_t(el, "dimIncrement", "4"))
    idx = _t(el, "dimIndex")
    if idx and "-" in idx and "," not in idx:
        a, b = idx.split("-")
        names = [str(i) for i in range(int(a), int(b) + 1)] if a.isdigit() else \
            [chr(c) for c in range(ord(a), ord(b) + 1)]
    elif idx:
        names = idx.split(",")
    else:
        names = [str(i) for i in range(n)]
    return [(name.replace("[%s]", s).replace("%s", s), i * inc) for i, s in enumerate(names[:n])]


def parse(xml_bytes):
    root = ET.fromstring(xml_bytes)
    for el in root.iter():            # прибрати простори імен
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    dev_size = _int(_t(root, "size", "32"))
    dev_access = _t(root, "access", "read-write")
    dev_reset = _int(_t(root, "resetValue", "0"))
    raw = {p.find("name").text.strip(): p for p in root.findall("peripherals/peripheral")}
    out = []
    for name, p in raw.items():
        src = raw.get(p.get("derivedFrom")) if p.get("derivedFrom") else None
        base = _int(_t(p, "baseAddress"))
        regs_el = p.find("registers")
        if (regs_el is None or not len(regs_el)) and src is not None:
            regs_el = src.find("registers")
        per = Peripheral(name, base, _t(p, "description") or (_t(src, "description") if src is not None else ""),
                         _t(p, "groupName") or (_t(src, "groupName") if src is not None else ""))
        if regs_el is not None:
            def walk(container, offset_base, prefix=""):
                for r in container:
                    if r.tag == "cluster":
                        coff = _int(_t(r, "addressOffset"))
                        for cname, extra in _expand(r, _t(r, "name")):
                            walk(r, offset_base + coff + extra, f"{prefix}{cname}_")
                    elif r.tag == "register":
                        try:
                            roff = _int(_t(r, "addressOffset"))
                            for rname, extra in _expand(r, _t(r, "name")):
                                per.registers.append(Register(
                                    prefix + rname, base + offset_base + roff + extra,
                                    _int(_t(r, "size", str(dev_size))), _t(r, "access", dev_access),
                                    _int(_t(r, "resetValue", hex(dev_reset))), _t(r, "description"), _fields(r)))
                        except (ValueError, AttributeError):
                            continue          # один кривий регістр у SVD не має ламати весь файл
            walk(regs_el, 0)
        per.registers.sort(key=lambda r: r.address)
        out.append(per)
    out.sort(key=lambda p: p.name)
    return {"name": _t(root, "name"), "cpu": _t(root.find("cpu"), "name") if root.find("cpu") is not None else "",
            "peripherals": out}


def builtin_list():
    """SVD-файли, вбудовані в pyOCD."""
    z = _builtin_zip()
    if not z:
        return []
    with zipfile.ZipFile(z) as zf:
        return sorted(n for n in zf.namelist() if n.lower().endswith(".svd"))


def _builtin_zip():
    try:
        import pyocd
        p = os.path.join(os.path.dirname(pyocd.__file__), "debug", "svd", "svd_data.zip")
        return p if os.path.isfile(p) else None
    except ImportError:
        return None


def load_builtin(name):
    with zipfile.ZipFile(_builtin_zip()) as zf:
        return parse(zf.read(name))


def load_file(path):
    with open(path, "rb") as f:
        return parse(f.read())


def guess_builtin(target_name):
    """'stm32f103rc' → 'STM32F103xx.svd'."""
    t = (target_name or "").lower()
    best, score = None, 0
    for n in builtin_list():
        base = n[:-4].lower().replace("x", "")
        s = 0
        for a, b in zip(base, t):
            if a != b:
                break
            s += 1
        if s > score and s >= 7:
            best, score = n, s
    return best
