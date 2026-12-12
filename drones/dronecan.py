"""DroneCAN (UAVCAN v0) поверх CAN-адаптера SLCAN: розбір 29-бітних ідентифікаторів, складання багатокадрових
передач за хвостовим байтом, декодування стандартних повідомлень, список вузлів, запити GetNodeInfo /
param.GetSet / RestartNode і простий сервер динамічних адрес (dynamic node ID allocation).

Серіалізація — як у специфікації v0: поля пишуться бітовим потоком MSB-first; багатобайтові значення —
little-endian, неповний байт іде останнім (див. le_bits / be_bits)."""
from core.i18n import _T, _TF
import struct
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from serial_tools.protocols.can import SlcanDecoder

HEALTH = ["OK", "WARNING", "ERROR", "CRITICAL"]
MODE = {0: "OPERATIONAL", 1: "INITIALIZATION", 2: "MAINTENANCE", 3: "SOFTWARE_UPDATE", 7: "OFFLINE"}
LOG_LEVEL = ["DEBUG", "INFO", "WARNING", "ERROR"]
GNSS_STATUS = ["NO_FIX", "TIME_ONLY", "2D_FIX", "3D_FIX"]

MSG_NAMES = {1: "dynamic_node_id.Allocation", 4: "GlobalTimeSync", 341: "NodeStatus", 16383: "debug.LogMessage",
             1000: "ahrs.Solution", 1001: "ahrs.MagneticFieldStrength", 1002: "ahrs.MagneticFieldStrength2",
             1003: "ahrs.RawIMU", 1010: "actuator.ArrayCommand", 1011: "actuator.Status", 1027: "air_data.RawAirData",
             1028: "air_data.StaticPressure", 1029: "air_data.StaticTemperature", 1030: "esc.RawCommand",
             1031: "esc.RPMCommand", 1034: "esc.Status", 1060: "gnss.Fix", 1061: "gnss.Auxiliary", 1063: "gnss.Fix2",
             1080: "indication.BeepCommand", 1081: "indication.LightsCommand", 1091: "power.CircuitStatus",
             1092: "power.BatteryInfo", 1100: "safety.ArmingStatus", 20000: "ardupilot.indication.SafetyState",
             20001: "ardupilot.indication.Button", 20002: "ardupilot.gnss.Heading", 20003: "ardupilot.gnss.Status",
             20007: "ardupilot.indication.NotifyState"}
SRV_NAMES = {1: "GetNodeInfo", 2: "GetDataTypeInfo", 4: "GetTransportStats", 5: "RestartNode", 10: "param.ExecuteOpcode",
             11: "param.GetSet", 40: "file.BeginFirmwareUpdate", 48: "file.Read"}
# Сигнатури типів даних — потрібні лише для CRC багатокадрових передач, які надсилаємо ми.
SIGNATURE = {"Allocation": 0x0B2A812620A11D40, "GetSet": 0xA7B622F939D1A4D5, "GetNodeInfo": 0xEE468A8121C46A9E,
             "RestartNode": 0x569E05394A3017F0, "ExecuteOpcode": 0x3B131AC5EB69D2CD, "NodeStatus": 0x0F0868D0C1A7C6F1,
             "esc.Status": 0xA9AF28AEA2FBB254, "Fix2": 0xCA41E7000F37435F, "BatteryInfo": 0x249C26548A711966,
             "LogMessage": 0xD654A48E0C049D75}


# ====================================== бітова серіалізація ======================================
def crc16(data, crc=0xFFFF):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def transfer_crc(signature, payload):
    return crc16(payload, crc16(struct.pack("<Q", signature)))


class BitReader:
    def __init__(self, data):
        self.bits = "".join(format(c, "08b") for c in data)
        self.pos = 0

    def left(self):
        return len(self.bits) - self.pos

    def u(self, n):
        s = self.bits[self.pos:self.pos + n]
        if len(s) < n:
            raise ValueError("short")
        self.pos += n
        chunks = [s[i:i + 8] for i in range(0, n, 8)]
        return int("".join(chunks[::-1]), 2)

    def i(self, n):
        v = self.u(n)
        return v - (1 << n) if v & (1 << (n - 1)) else v

    def f16(self):
        return struct.unpack("<e", struct.pack("<H", self.u(16)))[0]

    def f32(self):
        return struct.unpack("<f", struct.pack("<I", self.u(32)))[0]

    def f64(self):
        return struct.unpack("<d", struct.pack("<Q", self.u(64)))[0]

    def skip(self, n):
        self.pos += n

    def tail_bytes(self):
        out = bytearray()
        while self.left() >= 8:
            out.append(self.u(8))
        return bytes(out)

    def arr(self, len_bits, item):
        return [item() for _ in range(self.u(len_bits))]


class BitWriter:
    def __init__(self):
        self.bits = []

    def u(self, n, v):
        s = format(int(v) & ((1 << n) - 1), f"0{n}b")
        self.bits.append("".join(s[max(0, i - 8):i] for i in range(n, 0, -8)))
        return self

    def i(self, n, v):
        return self.u(n, int(v) & ((1 << n) - 1))

    def f16(self, v):
        return self.u(16, struct.unpack("<H", struct.pack("<e", float(v)))[0])

    def f32(self, v):
        return self.u(32, struct.unpack("<I", struct.pack("<f", float(v)))[0])

    def raw(self, data):
        for b in data:
            self.u(8, b)
        return self

    def bytes(self):
        s = "".join(self.bits)
        s += "0" * (-len(s) % 8)
        return bytes(int(s[i:i + 8], 2) for i in range(0, len(s), 8))


# ====================================== CAN ID ======================================
def parse_id(cid):
    """29-бітний ID → словник: priority, service, type_id, src, dst, request, anonymous."""
    prio = (cid >> 24) & 0x1F
    src = cid & 0x7F
    if cid & 0x80:
        return {"priority": prio, "service": True, "type_id": (cid >> 16) & 0xFF, "request": bool(cid & 0x8000),
                "dst": (cid >> 8) & 0x7F, "src": src, "anonymous": False}
    if src == 0:
        return {"priority": prio, "service": False, "type_id": (cid >> 8) & 0x3, "src": 0, "anonymous": True,
                "discriminator": (cid >> 10) & 0x3FFF}
    return {"priority": prio, "service": False, "type_id": (cid >> 8) & 0xFFFF, "src": src, "anonymous": False}


def msg_id(type_id, src, prio=16):
    return (prio << 24) | (type_id << 8) | src


def srv_id(type_id, request, dst, src, prio=16):
    return (prio << 24) | (type_id << 16) | (0x8000 if request else 0) | (dst << 8) | 0x80 | src


def split_transfer(payload, transfer_id, signature=None):
    """Корисне навантаження → список даних CAN-кадрів (з хвостовими байтами)."""
    tid = transfer_id & 0x1F
    if len(payload) <= 7:
        return [bytes(payload) + bytes([0xC0 | tid])]
    if signature is None:
        raise ValueError(_T("для багатокадрової передачі потрібна сигнатура типу"))
    body = struct.pack("<H", transfer_crc(signature, payload)) + bytes(payload)
    out = []
    toggle = 0
    for k in range(0, len(body), 7):
        chunk = body[k:k + 7]
        tail = tid | (toggle << 5) | (0x80 if k == 0 else 0) | (0x40 if k + 7 >= len(body) else 0)
        out.append(chunk + bytes([tail]))
        toggle ^= 1
    return out


# ====================================== декодери ======================================
def _str(b):
    return bytes(b).decode("utf-8", "replace")


def dec_node_status(r):
    up = r.u(32)
    h, m, sm = r.u(2), r.u(3), r.u(3)
    return {"uptime": up, "health": HEALTH[h], "mode": MODE.get(m, str(m)), "sub_mode": sm, "vendor": r.u(16)}


def dec_node_info(r):
    out = dec_node_status(r)
    out["sw"] = f"{r.u(8)}.{r.u(8)}"
    flags = r.u(8)
    vcs, crc = r.u(32), r.u(64)
    if flags & 1:
        out["vcs"] = f"{vcs:08x}"
    if flags & 2:
        out["image_crc"] = f"{crc:016x}"
    out["hw"] = f"{r.u(8)}.{r.u(8)}"
    out["uid"] = bytes(r.u(8) for _ in range(16)).hex()
    r.arr(8, lambda: r.u(8))                     # сертифікат автентичності
    out["name"] = _str(r.tail_bytes())
    return out


def dec_log(r):
    lvl = r.u(3)
    src = _str(r.arr(5, lambda: r.u(8)))
    return {"level": LOG_LEVEL[lvl] if lvl < 4 else str(lvl), "source": src, "text": _str(r.tail_bytes())}


def dec_esc_status(r):
    return {"errors": r.u(32), "voltage": r.f16(), "current": r.f16(), "temperature_c": r.f16() - 273.15,
            "rpm": r.i(18), "power_pct": r.u(7), "esc_index": r.u(5)}


def dec_fix2(r):
    r.skip(56 + 56)
    r.u(3)
    r.skip(13)
    r.u(8)
    lon, lat = r.i(37) / 1e8, r.i(37) / 1e8
    h_ell, h_msl = r.i(27) / 1000, r.i(27) / 1000
    vel = [r.f32() for _ in range(3)]
    sats, st = r.u(6), r.u(2)
    return {"lat": lat, "lon": lon, "alt_msl": h_msl, "alt_ellipsoid": h_ell, "vel_ned": vel, "sats": sats,
            "status": GNSS_STATUS[st]}


def dec_fix(r):
    r.skip(56 + 56)
    r.u(3)
    r.skip(5)
    r.u(8)
    lon, lat = r.i(37) / 1e8, r.i(37) / 1e8
    h_ell, h_msl = r.i(27) / 1000, r.i(27) / 1000
    vel = [r.f16() for _ in range(3)]
    sats, st = r.u(6), r.u(2)
    return {"lat": lat, "lon": lon, "alt_msl": h_msl, "alt_ellipsoid": h_ell, "vel_ned": vel, "sats": sats,
            "status": GNSS_STATUS[st]}


def dec_battery(r):
    out = {"temperature_c": r.f16() - 273.15, "voltage": r.f16(), "current": r.f16(), "avg_power": r.f16(),
           "remaining_wh": r.f16(), "full_wh": r.f16(), "hours_to_full": r.f16(), "flags": r.u(11),
           "soh_pct": r.u(7), "soc_pct": r.u(7)}
    r.u(7)
    out["battery_id"] = r.u(8)
    out["model_id"] = r.u(32)
    out["model"] = _str(r.arr(5, lambda: r.u(8)))
    return out


def dec_mag2(r):
    return {"sensor_id": r.u(8), "field_ga": [r.f16() for _ in range(3)]}


def dec_mag(r):
    return {"field_ga": [r.f16() for _ in range(3)]}


def dec_pressure(r):
    return {"pressure_pa": r.f32(), "variance": r.f16()}


def dec_temperature(r):
    return {"temperature_c": r.f16() - 273.15, "variance": r.f16()}


def dec_circuit(r):
    return {"circuit_id": r.u(16), "voltage": r.f16(), "current": r.f16(), "error_flags": r.u(8)}


def dec_raw_command(r):
    out = []
    while r.left() >= 14:
        out.append(r.i(14))
    return {"cmd": out}


def dec_arming(r):
    return {"status": {0: "DISARMED", 255: "FULLY_ARMED"}.get(r.u(8), "?")}


def dec_safety(r):
    return {"status": {0: "SAFETY_OFF", 255: "SAFETY_ON"}.get(r.u(8), "?")}


def dec_allocation(r):
    nid = r.u(7)
    first = r.u(1)
    return {"node_id": nid, "first_part": bool(first), "unique_id": r.tail_bytes().hex()}


def dec_value(r):
    tag = r.u(3)
    if tag == 0:
        return None
    if tag == 1:
        return r.i(64)
    if tag == 2:
        return r.f32()
    if tag == 3:
        return bool(r.u(8))
    if tag == 4:
        return _str(r.arr(8, lambda: r.u(8)))
    raise ValueError("bad Value tag")


def dec_numeric(r):
    tag = r.u(2)
    return None if tag == 0 else r.i(64) if tag == 1 else r.f32() if tag == 2 else None


def dec_getset_resp(r):
    r.skip(5)
    v = dec_value(r)
    r.skip(5)
    d = dec_value(r)
    r.skip(6)
    mx = dec_numeric(r)
    r.skip(6)
    mn = dec_numeric(r)
    return {"value": v, "default": d, "max": mx, "min": mn, "name": _str(r.tail_bytes())}


MSG_DEC = {341: dec_node_status, 16383: dec_log, 1034: dec_esc_status, 1063: dec_fix2, 1060: dec_fix,
           1092: dec_battery, 1002: dec_mag2, 1001: dec_mag, 1028: dec_pressure, 1029: dec_temperature,
           1091: dec_circuit, 1030: dec_raw_command, 1100: dec_arming, 20000: dec_safety}
SRV_RESP_DEC = {1: dec_node_info, 11: dec_getset_resp}


def decode(info, payload):
    if info.get("anonymous"):
        return dec_allocation(BitReader(payload)) if info["type_id"] == 1 else {}
    if info["service"]:
        fn = SRV_RESP_DEC.get(info["type_id"]) if not info["request"] else None
    else:
        fn = MSG_DEC.get(info["type_id"])
        if info["type_id"] == 1:
            fn = dec_allocation
    if fn is None:
        return {}
    return fn(BitReader(payload))


def type_name(info):
    if info.get("service"):
        return SRV_NAMES.get(info["type_id"], f"service {info['type_id']}") + (" ⇢" if info["request"] else " ⇠")
    return MSG_NAMES.get(info["type_id"], f"message {info['type_id']}")


# ====================================== кодери (запити та симулятор) ======================================
def enc_node_status(uptime, health=0, mode=0, sub_mode=0, vendor=0):
    return BitWriter().u(32, uptime).u(2, health).u(3, mode).u(3, sub_mode).u(16, vendor).bytes()


def enc_node_info(uptime, name, sw=(1, 0), hw=(1, 0), uid=b"", vcs=0, health=0, mode=0):
    w = BitWriter().u(32, uptime).u(2, health).u(3, mode).u(3, 0).u(16, 0)
    w.u(8, sw[0]).u(8, sw[1]).u(8, 1 if vcs else 0).u(32, vcs).u(64, 0)
    w.u(8, hw[0]).u(8, hw[1]).raw((bytes(uid) + bytes(16))[:16]).u(8, 0)
    return w.raw(name.encode()[:80]).bytes()


def _enc_value(w, v):
    if v is None:
        return w.u(3, 0)
    if isinstance(v, bool):
        return w.u(3, 3).u(8, 1 if v else 0)
    if isinstance(v, int):
        return w.u(3, 1).i(64, v)
    if isinstance(v, float):
        return w.u(3, 2).f32(v)
    b = str(v).encode()[:128]
    return w.u(3, 4).u(8, len(b)).raw(b)


def _enc_numeric(w, v):
    if v is None:
        return w.u(2, 0)
    if isinstance(v, int) and not isinstance(v, bool):
        return w.u(2, 1).i(64, v)
    return w.u(2, 2).f32(v)


def enc_getset_req(index=0, value=None, name=""):
    w = BitWriter().u(13, index)
    _enc_value(w, value)
    return w.raw(name.encode()[:92]).bytes()


def enc_getset_resp(value, default=None, mx=None, mn=None, name=""):
    w = BitWriter().u(5, 0)
    _enc_value(w, value)
    w.u(5, 0)
    _enc_value(w, default)
    w.u(6, 0)
    _enc_numeric(w, mx)
    w.u(6, 0)
    _enc_numeric(w, mn)
    return w.raw(name.encode()[:92]).bytes()


def dec_getset_req(payload):
    r = BitReader(payload)
    idx = r.u(13)
    return {"index": idx, "value": dec_value(r), "name": _str(r.tail_bytes())}


def enc_allocation(node_id, unique_id, first=False):
    return BitWriter().u(7, node_id).u(1, 1 if first else 0).raw(unique_id).bytes()


def enc_esc_status(index, voltage, current, temp_c, rpm, power_pct, errors=0):
    return (BitWriter().u(32, errors).f16(voltage).f16(current).f16(temp_c + 273.15).i(18, rpm).u(7, power_pct)
            .u(5, index).bytes())


def enc_fix2(lat, lon, alt_msl, sats=12, status=3, vel=(0.0, 0.0, 0.0)):
    w = BitWriter().u(56, int(time.time() * 1e6)).u(56, 0).u(3, 0).u(13, 0).u(8, 0)
    w.i(37, round(lon * 1e8)).i(37, round(lat * 1e8)).i(27, round((alt_msl + 30) * 1000)).i(27, round(alt_msl * 1000))
    for v in vel:
        w.f32(v)
    return w.u(6, sats).u(2, status).u(4, 0).u(6, 0).u(6, 0).f16(1.2).bytes()


def enc_battery(voltage, current, soc, temp_c=25.0, model="SIM 4S"):
    w = BitWriter().f16(temp_c + 273.15).f16(voltage).f16(current).f16(voltage * current).f16(50).f16(80).f16(0)
    w.u(11, 0).u(7, 100).u(7, soc).u(7, 0).u(8, 0).u(32, 0)
    b = model.encode()[:31]
    return w.u(5, len(b)).raw(b).bytes()


def enc_log(level, source, text):
    s = source.encode()[:31]
    return BitWriter().u(3, level).u(5, len(s)).raw(s).raw(text.encode()[:90]).bytes()


# ====================================== шина ======================================
class _Rx:
    """Складання багатокадрової передачі одного джерела."""
    __slots__ = ("buf", "toggle", "tid", "ts")

    def __init__(self, tid, ts):
        self.buf = bytearray()
        self.toggle = 0
        self.tid = tid
        self.ts = ts


class DroneCanBus(QObject):
    send = pyqtSignal(bytes)               # SLCAN-команди для адаптера
    transfer = pyqtSignal(object)          # dict: ts, info, name, fields, payload
    nodes_changed = pyqtSignal()
    param_received = pyqtSignal(int, int, object)   # вузол, індекс, dict (порожній name — кінець списку)
    note = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.slcan = SlcanDecoder()
        self.local_id = 125
        self.listen_only = True
        self.allocator = False
        self.nodes = {}                    # id → {status…, info…, last, msgs: {name: count}}
        self.alloc_table = {}              # unique_id hex → node id
        self._rx = {}
        self._tid = {}
        self._alloc = None                 # (час, накопичений unique_id)
        self._param_req = {}               # вузол → індекс, що чекає на відповідь
        self.log = []
        self.log_seq = 0                   # скільки записів журналу було всього (журнал обрізається)
        self.uptime0 = time.time()
        self._t = QTimer(self, interval=1000, timeout=self._tick)
        self.counts = {}

    # ------------------------------ адаптер ------------------------------
    def open_cmd(self, bitrate_code="S8"):
        """Команди SLCAN: закрити, швидкість (S8 = 1 Мбіт/с — стандарт DroneCAN), відкрити."""
        return f"C\r{bitrate_code}\r{'L' if self.listen_only else 'O'}\r".encode()

    def start(self, bitrate_code="S8"):
        self.send.emit(self.open_cmd(bitrate_code))
        self._t.start()

    def stop(self):
        self._t.stop()
        self.send.emit(b"C\r")

    def reset(self):
        self.slcan.reset()
        self.nodes.clear()
        self._rx.clear()
        self.counts.clear()
        self.log.clear()

    # ------------------------------ прийом ------------------------------
    def feed(self, data, ts=None):
        ts = ts or time.time()
        out = []
        for m in self.slcan.feed(data, ts):
            f = m.fields
            if not f.get("ext") or f.get("remote") or "data" not in f:
                continue
            raw = bytes.fromhex(f["data"].replace(" ", "")) if f["data"] else b""
            if not raw:
                continue
            t = self._frame(ts, int(f["id"], 16), raw)
            if t:
                out.append(t)
        return out

    def _frame(self, ts, cid, data):
        tail = data[-1]
        start, end, toggle, tid = bool(tail & 0x80), bool(tail & 0x40), (tail >> 5) & 1, tail & 0x1F
        info = parse_id(cid)
        key = (cid, )
        body = data[:-1]
        if start and end:
            return self._complete(ts, info, body)
        if start:
            if toggle != 0:
                return None
            r = self._rx[key] = _Rx(tid, ts)
            r.buf += body
            r.toggle = 1
            return None
        r = self._rx.get(key)
        if r is None or r.tid != tid or r.toggle != toggle or ts - r.ts > 2.0:
            self._rx.pop(key, None)
            return None
        r.buf += body
        r.toggle ^= 1
        if end:
            del self._rx[key]
            return self._complete(ts, info, bytes(r.buf[2:]))   # перші 2 байти — CRC передачі
        return None

    def _complete(self, ts, info, payload):
        name = type_name(info)
        try:
            fields = decode(info, payload)
        except (ValueError, IndexError, struct.error) as e:
            fields = {"error": str(e)}
        self.counts[name] = self.counts.get(name, 0) + 1
        t = {"ts": ts, "info": info, "name": name, "fields": fields, "payload": payload}
        self._handle(t)
        self.transfer.emit(t)
        return t

    def _node(self, nid):
        n = self.nodes.get(nid)
        if n is None:
            n = self.nodes[nid] = {"id": nid, "first": time.time(), "msgs": {}, "info_requested": 0}
        return n

    def _handle(self, t):
        info, f = t["info"], t["fields"]
        if info.get("anonymous"):
            if info["type_id"] == 1 and self.allocator and not self.listen_only:
                self._allocation(f)
            return
        src = info["src"]
        if info["service"]:
            if info["dst"] != self.local_id or info["request"]:
                if src:
                    self._node(src)["last"] = t["ts"]
                return
            n = self._node(src)
            n["last"] = t["ts"]
            if info["type_id"] == 1 and "name" in f:
                n.update(info=f, name=f["name"])
                self.nodes_changed.emit()
            elif info["type_id"] == 11 and "name" in f:
                idx = self._param_req.pop(src, -1)
                self.param_received.emit(src, idx, f)
            elif info["type_id"] == 5:
                self.note.emit(_TF("Вузол {0}: перезапуск підтверджено", src))
            return
        n = self._node(src)
        n["last"] = t["ts"]
        n["msgs"][t["name"]] = n["msgs"].get(t["name"], 0) + 1
        if info["type_id"] == 341 and "health" in f:
            new = "status" not in n
            n["status"] = f
            if new:
                self.nodes_changed.emit()
            if not self.listen_only and "info" not in n and time.time() - n["info_requested"] > 3:
                n["info_requested"] = time.time()
                self.get_node_info(src)
        elif info["type_id"] == 16383:
            self.log.append((t["ts"], src, f.get("level"), f.get("source"), f.get("text")))
            self.log_seq += 1
            del self.log[:-500]
        elif info["type_id"] == 1 and self.allocator:
            pass
        else:
            n.setdefault("data", {})[t["name"]] = f

    # ------------------------------ передача ------------------------------
    def _next_tid(self, key):
        v = self._tid.get(key, 0)
        self._tid[key] = (v + 1) & 0x1F
        return v

    def _send_frames(self, cid, frames):
        cmd = b"".join(SlcanDecoder.frame_cmd(cid, fr, ext=True) for fr in frames)
        self.send.emit(cmd)

    def send_message(self, type_id, payload, signature=None, prio=16):
        if self.listen_only:
            return False
        tid = self._next_tid(("m", type_id))
        self._send_frames(msg_id(type_id, self.local_id, prio), split_transfer(payload, tid, signature))
        return True

    def request(self, node, type_id, payload=b"", signature=None, prio=16):
        if self.listen_only:
            self.note.emit(_T("Адаптер у режимі «лише слухати» — запити вимкнено"))
            return False
        tid = self._next_tid(("s", type_id, node))
        self._send_frames(srv_id(type_id, True, node, self.local_id, prio), split_transfer(payload, tid, signature))
        return True

    def get_node_info(self, node):
        return self.request(node, 1)

    def restart_node(self, node):
        return self.request(node, 5, BitWriter().u(40, 0xACCE551B1E).bytes())

    def param_get(self, node, index):
        self._param_req[node] = index
        return self.request(node, 11, enc_getset_req(index), SIGNATURE["GetSet"])

    def param_set(self, node, name, value):
        self._param_req[node] = -1
        return self.request(node, 11, enc_getset_req(0, value, name), SIGNATURE["GetSet"])

    def param_save(self, node):
        """ExecuteOpcode SAVE (0) — записати параметри вузла в енергонезалежну пам'ять."""
        return self.request(node, 10, BitWriter().u(8, 0).i(48, 0).bytes(), SIGNATURE["ExecuteOpcode"])

    def _tick(self):
        if self.listen_only:
            return
        up = int(time.time() - self.uptime0)
        self.send_message(341, enc_node_status(up), SIGNATURE["NodeStatus"])
        if self._alloc and time.time() - self._alloc[0] > 1.0:
            self._alloc = None

    # ------------------------------ сервер динамічних адрес ------------------------------
    def _allocation(self, f):
        uid = bytes.fromhex(f.get("unique_id", ""))
        now = time.time()
        if f.get("first_part"):
            self._alloc = (now, uid)
        elif self._alloc and now - self._alloc[0] < 1.0:
            self._alloc = (now, self._alloc[1] + uid)
        else:
            return
        acc = self._alloc[1][:16]
        if len(acc) < 16:
            self.send_message(1, enc_allocation(0, acc), SIGNATURE["Allocation"])
            return
        key = acc.hex()
        nid = self.alloc_table.get(key)
        if nid is None:
            want = f.get("node_id") or 0
            used = set(self.nodes) | set(self.alloc_table.values()) | {self.local_id}
            cands = ([want] if 0 < want < 126 and want not in used else []) + [i for i in range(125, 0, -1) if i not in used]
            if not cands:
                return
            nid = self.alloc_table[key] = cands[0]
        self._alloc = None
        self.send_message(1, enc_allocation(nid, acc), SIGNATURE["Allocation"])
        self.note.emit(_TF("Виділено адресу {0} для вузла {1}…", nid, key[:12]))

    # ------------------------------ стан ------------------------------
    def node_rows(self):
        now = time.time()
        out = []
        for nid in sorted(self.nodes):
            n = self.nodes[nid]
            st = n.get("status") or {}
            out.append({"id": nid, "name": n.get("name", ""), "health": st.get("health", "?"), "mode": st.get("mode", "?"),
                        "uptime": st.get("uptime"), "vendor": st.get("vendor"), "age": now - n.get("last", now),
                        "sw": (n.get("info") or {}).get("sw"), "hw": (n.get("info") or {}).get("hw"),
                        "uid": (n.get("info") or {}).get("uid"), "msgs": dict(n["msgs"]), "data": n.get("data", {})})
        return out
