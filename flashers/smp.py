"""MCUmgr / SMP через UART (Zephyr, nRF Connect SDK, MCUboot): список образів, завантаження, test/confirm, reset.

Кадрування SMP over serial: рядок починається з 0x06 0x09 (перший фрагмент) або 0x04 0x14 (продовження),
далі base64 від [довжина u16 BE][пакет][CRC16-CCITT BE], рядок до 127 символів, у кінці '\\n'.
Пакет: 8-байтовий заголовок (op, flags, len, group, seq, id) + CBOR."""
from core.i18n import _T, _TF
import base64
import hashlib
import struct
import time

OP_READ, OP_READ_RSP, OP_WRITE, OP_WRITE_RSP = 0, 1, 2, 3
GRP_OS, GRP_IMAGE = 0, 1
ID_ECHO, ID_RESET = 0, 5
ID_STATE, ID_UPLOAD = 0, 1
MAX_LINE = 127
ERRORS = {0: "OK", 1: _T("невідома помилка"), 2: _T("немає пам'яті"), 3: _T("неправильне значення"), 4: _T("тайм-аут"),
          5: _T("не знайдено"), 6: _T("зайнято"), 7: _T("не підтримується"), 8: _T("пошкоджено"), 9: _T("зайнято (busy)")}


def crc16(data, crc=0):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def encode_frame(packet):
    body = struct.pack(">H", len(packet) + 2) + packet + struct.pack(">H", crc16(packet))
    b64 = base64.b64encode(body)
    out = bytearray()
    first = True
    while b64:
        room = MAX_LINE - 2 - 1
        part, b64 = b64[:room], b64[room:]
        out += (b"\x06\x09" if first else b"\x04\x14") + part + b"\n"
        first = False
    return bytes(out)


class FrameDecoder:
    """Подавати байти з порту → повертає готові SMP-пакети; решту (логи прошивки) — у self.other."""

    def __init__(self):
        self.buf = b""
        self.acc = b""
        self.expect = None
        self.other = []

    def feed(self, data):
        self.buf += data
        out = []
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if line[:2] == b"\x06\x09":
                self.acc = b""
                self.expect = None
                line = line[2:]
            elif line[:2] == b"\x04\x14" and self.expect is not None:
                line = line[2:]
            else:
                if line:
                    self.other.append(line.decode("utf-8", "replace"))
                continue
            try:
                self.acc += base64.b64decode(line)
            except ValueError:
                self.acc = b""
                continue
            if self.expect is None and len(self.acc) >= 2:
                self.expect = struct.unpack(">H", self.acc[:2])[0]
            if self.expect is not None and len(self.acc) - 2 >= self.expect:
                body = self.acc[2:2 + self.expect]
                pkt, crc = body[:-2], struct.unpack(">H", body[-2:])[0]
                if crc16(pkt) == crc:
                    out.append(pkt)
                self.acc, self.expect = b"", None
        return out


def header(op, group, cmd, length, seq):
    return struct.pack(">BBHHBB", op, 0, length, group, seq, cmd)


class SmpError(Exception):
    pass


class SmpClient:
    """client = SmpClient(serial.Serial(port, 115200, timeout=0.1)); client.image_state() …"""

    def __init__(self, ser, mtu=256, log=None):
        self.ser = ser
        self.mtu = mtu
        self.seq = 0
        self.dec = FrameDecoder()
        self.log = log or (lambda *_: None)

    def request(self, op, group, cmd, payload=None, timeout=5.0):
        import cbor2
        body = cbor2.dumps(payload or {})
        self.seq = (self.seq + 1) & 0xFF
        self.ser.write(encode_frame(header(op, group, cmd, len(body), self.seq) + body))
        self.ser.flush()
        end = time.time() + timeout
        while time.time() < end:
            data = self.ser.read(512)
            if not data:
                continue
            pkts = self.dec.feed(data)
            for line in self.dec.other:
                self.log(line)
            self.dec.other.clear()
            for pkt in pkts:
                rop, _f, ln, grp, seq, rid = struct.unpack(">BBHHBB", pkt[:8])
                if seq != self.seq or grp != group or rid != cmd:
                    continue
                rsp = cbor2.loads(pkt[8:8 + ln]) if ln else {}
                rc = rsp.get("rc", 0) if isinstance(rsp, dict) else 0
                err = rsp.get("err") if isinstance(rsp, dict) else None
                if isinstance(err, dict) and err.get("rc"):
                    rc = err["rc"]
                if rc:
                    raise SmpError(_TF('Пристрій відповів помилкою {0}: {1}', rc, ERRORS.get(rc, '?')))
                return rsp
        raise SmpError(_T("Немає відповіді SMP — у прошивці увімкнено MCUmgr (CONFIG_MCUMGR_TRANSPORT_UART) "
                       "і обрано правильну швидкість?"))

    def echo(self, text="hello"):
        return self.request(OP_WRITE, GRP_OS, ID_ECHO, {"d": text}).get("r")

    def image_state(self):
        return self.request(OP_READ, GRP_IMAGE, ID_STATE).get("images", [])

    def set_state(self, hash_bytes, confirm):
        return self.request(OP_WRITE, GRP_IMAGE, ID_STATE, {"hash": hash_bytes, "confirm": confirm})

    def reset(self):
        try:
            self.request(OP_WRITE, GRP_OS, ID_RESET, {}, timeout=2)
        except SmpError:
            pass        # частина прошивок перезавантажується, не встигнувши відповісти

    def upload(self, data, image=0, progress=None, cancelled=lambda: False):
        sha = hashlib.sha256(data).digest()
        off = 0
        # корисне навантаження CBOR: заголовок 8 + ключі ~ 40 байт; base64 роздуває ×4/3
        chunk = max(32, int(self.mtu * 3 / 4) - 64)
        while off < len(data):
            if cancelled():
                raise SmpError(_T("Скасовано"))
            req = {"off": off, "data": data[off:off + chunk]}
            if off == 0:
                req.update({"len": len(data), "sha": sha[:32], "image": image})
            rsp = self.request(OP_WRITE, GRP_IMAGE, ID_UPLOAD, req, timeout=10 if off == 0 else 5)
            new_off = rsp.get("off", off + len(req["data"]))
            if new_off <= off and off != 0:
                raise SmpError(_T("Пристрій не просунув зсув — завантаження зупинилось"))
            off = new_off
            if progress:
                progress(off, len(data))
        return sha


def image_header_info(data):
    """MCUboot-заголовок образу: магія 0x96f3b83d, версія."""
    if len(data) < 32:
        return None
    magic, _addr, hsize, _prot, isize, flags = struct.unpack_from("<IIHHII", data, 0)
    if magic != 0x96F3B83D:
        return None
    major, minor, rev, build = struct.unpack_from("<BBHI", data, 20)
    return {"version": f"{major}.{minor}.{rev}+{build}", "header": hsize, "image_size": isize, "flags": flags}
