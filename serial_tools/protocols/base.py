"""Базовий клас декодера потоку байтів у повідомлення протоколу + контрольні суми."""
import time
from collections import deque


class Msg:
    """Одне розпізнане повідомлення."""
    __slots__ = ("ts", "type", "summary", "fields", "raw", "ok", "src")

    def __init__(self, ts, type_, summary="", fields=None, raw=b"", ok=True, src=""):
        self.ts = ts
        self.type = type_
        self.summary = summary
        self.fields = fields or {}
        self.raw = bytes(raw)
        self.ok = ok
        self.src = src


class TypeStat:
    __slots__ = ("count", "last", "times")

    def __init__(self):
        self.count = 0
        self.last = None
        self.times = deque(maxlen=64)

    def rate(self, now=None):
        now = now or time.time()
        recent = [t for t in self.times if now - t <= 3.0]
        if len(recent) < 2:
            return 0.0 if not recent or now - recent[-1] > 3 else 1 / 3
        span = max(recent[-1] - recent[0], 1e-3)
        return (len(recent) - 1) / span if now - recent[-1] < 2 else 0.0


class Decoder:
    key = ""
    title = ""
    hint = ""                     # підказка про підключення
    port = None                   # рекомендовані налаштування порту: dict(baud, parity, stop, bits)
    view = ""                     # яка панель візуалізації: gnss | rc | mavlink | modbus
    text_based = False

    def __init__(self):
        self.reset()

    def reset(self):
        self.buf = bytearray()
        self.ok = 0
        self.bad = 0
        self.skipped = 0
        self.stats = {}
        self.state = {}
        self.last_rx = 0.0
        self.frame_times = deque(maxlen=200)

    # --- для нащадків ---
    def _parse(self, ts):
        """Розбирає self.buf, повертає список Msg; спожиті байти видаляє з self.buf."""
        raise NotImplementedError

    def idle(self, now):
        """Викликається періодично; дозволяє скинути «зависле» незавершене повідомлення."""
        return []

    # --- спільне ---
    def feed(self, data, ts=None):
        ts = ts or time.time()
        self.last_rx = ts
        self.buf += data
        out = self._parse(ts)
        if len(self.buf) > 65536:          # захист від нескінченного росту на сміттєвих даних
            self.skipped += len(self.buf) - 4096
            del self.buf[:-4096]
        return out

    def account(self, msg):
        st = self.stats.get(msg.type)
        if st is None:
            st = self.stats[msg.type] = TypeStat()
        st.count += 1
        st.last = msg
        st.times.append(msg.ts)
        if msg.ok:
            self.ok += 1
            self.frame_times.append(msg.ts)
        return msg

    def put(self, key, v, unit="", ts=None, fmt="{:g}"):
        """Значення для універсальної панелі (таблиця «поле — значення — мін — макс»)."""
        vals = self.state.setdefault("values", {})
        d = vals.get(key)
        num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if d is None:
            d = vals[key] = {"v": v, "unit": unit, "min": v if num else None, "max": v if num else None, "n": 0,
                             "ts": ts, "fmt": fmt}
        d["v"] = v
        d["ts"] = ts or time.time()
        d["n"] += 1
        if num:
            d["min"] = v if d["min"] is None else min(d["min"], v)
            d["max"] = v if d["max"] is None else max(d["max"], v)

    def rate(self):
        now = time.time()
        recent = [t for t in self.frame_times if now - t <= 2.0]
        if len(recent) < 2 or now - recent[-1] > 1.5:
            return 0.0
        return (len(recent) - 1) / max(recent[-1] - recent[0], 1e-3)


# ------------------------------ контрольні суми ------------------------------
def crc8_dvb_s2(data, crc=0):
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0xD5) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


_X25 = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0x8408 if _c & 1 else _c >> 1
    _X25.append(_c)


def crc_x25(data, crc=0xFFFF):
    """MCRF4XX / X.25 як у MAVLink (без фінального XOR)."""
    for b in data:
        crc = (crc >> 8) ^ _X25[(crc ^ b) & 0xFF]
    return crc


_MB = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xA001 if _c & 1 else _c >> 1
    _MB.append(_c)


def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ _MB[(crc ^ b) & 0xFF]
    return crc


def unpack11(data, n=16):
    """16 каналів по 11 біт (little-endian бітовий потік) — CRSF і SBUS."""
    v = int.from_bytes(bytes(data[:22]), "little")
    return [(v >> (11 * i)) & 0x7FF for i in range(n)]


def to_us(v):
    """CRSF/SBUS 172…1811 → 988…2012 мкс."""
    return round((v - 992) * 5 / 8 + 1500)
