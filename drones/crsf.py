"""CRSF / ExpressLRS: налаштування пристроїв через протокол параметрів CRSF (те саме, що робить Lua-скрипт
ELRS на пульті): PING_DEVICES → DEVICE_INFO, PARAMETER_READ → PARAMETER_SETTINGS_ENTRY (шматками),
PARAMETER_WRITE, команди (Bind, Enable WiFi…) з кроками START → CONFIRMATION_NEEDED → CONFIRM → POLL.
Телеметрія (LINK_STATISTICS, батарея, GPS, положення) — з CrsfDecoder."""
from core.i18n import _T, _TF  # noqa: F401
import struct
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from serial_tools.protocols.rc import CrsfDecoder, crsf_frame

ADDR_BROADCAST, ADDR_HANDSET, ADDR_FC, ADDR_RX, ADDR_TX = 0x00, 0xEA, 0xC8, 0xEC, 0xEE
T_UINT8, T_INT8, T_UINT16, T_INT16, T_UINT32, T_INT32 = 0, 1, 2, 3, 4, 5
T_FLOAT, T_SELECT, T_STRING, T_FOLDER, T_INFO, T_COMMAND = 8, 9, 10, 11, 12, 13
TYPE_NAMES = {0: "uint8", 1: "int8", 2: "uint16", 3: "int16", 4: "uint32", 5: "int32", 8: "float", 9: "select",
              10: "string", 11: "folder", 12: "info", 13: "command"}
INT_SIZE = {0: (1, False), 1: (1, True), 2: (2, False), 3: (2, True), 4: (4, False), 5: (4, True)}
CMD_READY, CMD_START, CMD_PROGRESS, CMD_CONFIRM_NEEDED, CMD_CONFIRM, CMD_CANCEL, CMD_POLL = range(7)
CMD_STATUS = {0: "READY", 1: "START", 2: "PROGRESS", 3: "CONFIRMATION_NEEDED", 4: "CONFIRM", 5: "CANCEL", 6: "POLL"}


def _cstr(b, off):
    end = b.find(b"\0", off)
    if end < 0:
        end = len(b)
    return b[off:end].decode("utf-8", "replace"), end + 1


def parse_device_info(pl):
    """Корисне навантаження DEVICE_INFO (після dest/origin)."""
    name, off = _cstr(pl, 0)
    out = {"name": name}
    if len(pl) >= off + 14:
        out["serial"] = pl[off:off + 4].decode("ascii", "replace") if pl[off:off + 4].isascii() else pl[off:off + 4].hex()
        out["hw"] = int.from_bytes(pl[off + 4:off + 8], "big")
        sw = pl[off + 8:off + 12]
        out["sw"] = f"{sw[1]}.{sw[2]}.{sw[3]}"
        out["param_count"] = pl[off + 12]
        out["param_version"] = pl[off + 13]
    return out


def parse_entry(index, data):
    """Зібрані шматки PARAMETER_SETTINGS_ENTRY → опис поля."""
    if len(data) < 3:
        raise ValueError("short entry")
    parent, typ = data[0], data[1]
    f = {"index": index, "parent": parent, "type": typ & 0x7F, "hidden": bool(typ & 0x80)}
    f["name"], off = _cstr(data, 2)
    t = f["type"]
    if t in INT_SIZE:
        n, signed = INT_SIZE[t]
        vals = []
        for k in range(4):
            chunk = data[off + k * n:off + (k + 1) * n]
            vals.append(int.from_bytes(chunk, "big", signed=signed) if len(chunk) == n else None)
        f["value"], f["min"], f["max"], f["default"] = vals
        f["unit"], _ = _cstr(data, off + 4 * n) if off + 4 * n < len(data) else ("", 0)
    elif t == T_FLOAT:
        vals = [struct.unpack(">i", data[off + 4 * k:off + 4 * k + 4])[0] if off + 4 * k + 4 <= len(data) else None
                for k in range(4)]
        prec = data[off + 16] if len(data) > off + 16 else 0
        step = struct.unpack(">i", data[off + 17:off + 21])[0] if len(data) >= off + 21 else 1
        sc = 10 ** prec
        f.update(raw=vals[0], value=(vals[0] or 0) / sc, min=(vals[1] or 0) / sc, max=(vals[2] or 0) / sc,
                 default=(vals[3] or 0) / sc, prec=prec, step=step / sc)
        f["unit"], _ = _cstr(data, off + 21) if off + 21 < len(data) else ("", 0)
    elif t == T_SELECT:
        opts, off = _cstr(data, off)
        f["options"] = opts.split(";")
        f["value"], f["min"], f["max"], f["default"] = [data[off + k] if off + k < len(data) else 0 for k in range(4)]
        f["unit"], _ = _cstr(data, off + 4) if off + 4 < len(data) else ("", 0)
    elif t in (T_STRING, T_INFO):
        f["value"], off = _cstr(data, off)
    elif t == T_FOLDER:
        kids = []
        while off < len(data) and data[off] != 0xFF:
            kids.append(data[off])
            off += 1
        f["children"] = kids
    elif t == T_COMMAND:
        f["status"] = data[off] if off < len(data) else 0
        f["timeout"] = data[off + 1] if off + 1 < len(data) else 0
        f["info"], _ = _cstr(data, off + 2) if off + 2 < len(data) else ("", 0)
    return f


def encode_value(field, value):
    t = field["type"]
    if t in INT_SIZE:
        n, signed = INT_SIZE[t]
        return int(value).to_bytes(n, "big", signed=signed)
    if t == T_FLOAT:
        return struct.pack(">i", round(float(value) * 10 ** field.get("prec", 0)))
    if t == T_SELECT:
        return bytes([int(value) & 0xFF])
    if t == T_STRING:
        return str(value).encode() + b"\0"
    if t == T_COMMAND:
        return bytes([int(value)])
    raise ValueError(_TF("поле типу {0} не записується", TYPE_NAMES.get(t, t)))


def display_value(f):
    t = f["type"]
    if t == T_SELECT:
        opts = f.get("options") or []
        v = f.get("value", 0)
        return (opts[v] if 0 <= v < len(opts) else str(v)) + (f" {f['unit']}" if f.get("unit") else "")
    if t in INT_SIZE or t == T_FLOAT:
        v = f.get("value")
        txt = f"{v:.{f.get('prec', 0)}f}" if t == T_FLOAT else str(v)
        return txt + (f" {f['unit']}" if f.get("unit") else "")
    if t in (T_STRING, T_INFO):
        return f.get("value", "")
    if t == T_COMMAND:
        return f.get("info") or CMD_STATUS.get(f.get("status"), "")
    return ""


class CrsfConfig(QObject):
    send = pyqtSignal(bytes)
    devices_changed = pyqtSignal()
    field_loaded = pyqtSignal(int, int, object)    # адреса, індекс, поле
    load_done = pyqtSignal(int)                    # адреса
    command_state = pyqtSignal(int, object)        # адреса, поле команди
    telemetry = pyqtSignal()
    message = pyqtSignal(object)
    note = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.dec = CrsfDecoder()
        self.sync = ADDR_FC                 # синхробайт наших кадрів (FC/RX приймають 0xC8; TX-модуль — 0xEE)
        self.origin = ADDR_HANDSET
        self.devices = {}                   # адреса → info + fields{index: field}
        self._load = None                   # {"addr", "queue", "cur", "chunk", "buf", "t", "tries"}
        self._cmd = None                    # (addr, index) активна команда
        self._t = QTimer(self, interval=200, timeout=self._tick)
        self._t.start()

    def reset(self):
        self.dec.reset()
        self.devices.clear()
        self._load = None
        self._cmd = None

    def _tx(self, ftype, dest, payload=b""):
        self.send.emit(crsf_frame(ftype, bytes([dest, self.origin]) + payload, addr=self.sync))

    # ------------------------------ запити ------------------------------
    def ping(self):
        self._tx(0x28, ADDR_BROADCAST)

    def load_fields(self, addr):
        dev = self.devices.get(addr)
        if not dev:
            return
        dev["fields"] = {}
        n = dev.get("param_count", 0)
        self._load = {"addr": addr, "queue": list(range(1, n + 1)), "cur": None, "chunk": 0, "buf": bytearray(),
                      "t": 0, "tries": 0}
        self._next_field()

    def reload_field(self, addr, index):
        if self._load is None:
            self._load = {"addr": addr, "queue": [index], "cur": None, "chunk": 0, "buf": bytearray(), "t": 0,
                          "tries": 0, "single": True}
            self._next_field()
        else:
            self._load["queue"].insert(0, index)

    def _next_field(self):
        ld = self._load
        if ld is None:
            return
        if ld["cur"] is None:
            if not ld["queue"]:
                addr = ld["addr"]
                self._load = None
                if not ld.get("single"):
                    self.load_done.emit(addr)
                return
            ld["cur"] = ld["queue"].pop(0)
            ld["chunk"] = 0
            ld["buf"] = bytearray()
            ld["tries"] = 0
        ld["t"] = time.time()
        self._tx(0x2C, ld["addr"], bytes([ld["cur"], ld["chunk"]]))

    def write(self, addr, field, value):
        self._tx(0x2D, addr, bytes([field["index"]]) + encode_value(field, value))
        if field["type"] == T_COMMAND:
            self._cmd = (addr, field["index"])
        # після запису перечитати поле (і всі, якщо змінилося щось, що впливає на інші, — як робить Lua ELRS)
        QTimer.singleShot(150, lambda: self.reload_field(addr, field["index"]))

    def command(self, addr, field, step=CMD_START):
        self.write(addr, field, step)

    def _tick(self):
        ld = self._load
        if ld and ld["cur"] is not None and time.time() - ld["t"] > 0.6:
            ld["tries"] += 1
            if ld["tries"] > 4:
                self.note.emit(_TF("Поле {0}: немає відповіді — пропущено", ld["cur"]))
                ld["cur"] = None
            self._next_field()
        if self._cmd and not self._load:
            addr, idx = self._cmd
            f = self.devices.get(addr, {}).get("fields", {}).get(idx)
            if f and f.get("status") == CMD_PROGRESS:
                self._tx(0x2D, addr, bytes([idx, CMD_POLL]))
                QTimer.singleShot(100, lambda: self.reload_field(addr, idx))

    # ------------------------------ прийом ------------------------------
    def feed(self, data, ts=None):
        msgs = self.dec.feed(data, ts)
        tele = False
        for m in msgs:
            self.message.emit(m)
            raw = m.raw
            if len(raw) < 6:
                continue
            ftype = raw[2]
            if ftype == 0x29:
                origin = raw[4]
                info = parse_device_info(raw[5:-1])
                d = self.devices.setdefault(origin, {"fields": {}})
                d.update(info, addr=origin, seen=time.time())
                self.devices_changed.emit()
            elif ftype == 0x2B:
                self._entry(raw[4], raw[5:-1])
            elif ftype in (0x14, 0x08, 0x02, 0x1E, 0x21, 0x16, 0x07, 0x09):
                tele = True
        if tele:
            self.telemetry.emit()
        return msgs

    def _entry(self, origin, pl):
        ld = self._load
        if len(pl) < 2:
            return
        index, remaining = pl[0], pl[1]
        if ld is None or ld["addr"] != origin or ld["cur"] != index:
            return
        ld["buf"] += pl[2:]
        if remaining > 0:
            ld["chunk"] += 1
            ld["tries"] = 0
            self._next_field()
            return
        try:
            f = parse_entry(index, bytes(ld["buf"]))
        except (ValueError, IndexError, struct.error) as e:
            self.note.emit(_TF("Поле {0}: не вдалося розібрати ({1})", index, e))
            f = None
        ld["cur"] = None
        if f:
            dev = self.devices.setdefault(origin, {"fields": {}})
            dev["fields"][index] = f
            self.field_loaded.emit(origin, index, f)
            if f["type"] == T_COMMAND and self._cmd == (origin, index):
                self.command_state.emit(origin, f)
                if f.get("status") in (CMD_READY,):
                    self._cmd = None
        self._next_field()

    def link(self):
        return self.dec.state.get("link")

    def state(self):
        return self.dec.state

    def tree(self, addr):
        """[(глибина, поле)] у порядку меню ELRS (за батьківськими теками)."""
        fields = self.devices.get(addr, {}).get("fields", {})
        out = []

        def walk(parent, depth):
            for idx in sorted(fields):
                f = fields[idx]
                if f["parent"] == parent and not f["hidden"]:
                    out.append((depth, f))
                    if f["type"] == T_FOLDER:
                        walk(idx, depth + 1)
        walk(0, 0)
        seen = {f["index"] for _d, f in out}
        out += [(0, f) for i, f in sorted(fields.items()) if i not in seen and not f["hidden"]]
        return out
