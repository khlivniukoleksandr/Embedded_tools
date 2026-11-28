"""Modbus RTU — пасивний аналізатор шини (RS-485): запити, відповіді, винятки, карта регістрів.

Межі кадрів визначаються за довжиною з коду функції + перевіркою CRC16, тож працює навіть коли запит і
відповідь прийшли одним шматком (паузи 3.5 символу USB-адаптери часто «з'їдають»)."""
from core.i18n import _T, _TF
import struct
import time
from collections import deque

from .base import Decoder, Msg, crc16_modbus

FUNCS = {1: "Read Coils", 2: "Read Discrete Inputs", 3: "Read Holding Registers", 4: "Read Input Registers",
         5: "Write Single Coil", 6: "Write Single Register", 15: "Write Multiple Coils",
         16: "Write Multiple Registers", 7: "Read Exception Status", 8: "Diagnostics", 17: "Report Server ID",
         22: "Mask Write Register", 23: "Read/Write Multiple Registers", 43: "Encapsulated Interface (Device ID)"}
EXC = {1: "ILLEGAL FUNCTION", 2: "ILLEGAL DATA ADDRESS", 3: "ILLEGAL DATA VALUE", 4: "SERVER DEVICE FAILURE",
       5: "ACKNOWLEDGE", 6: "SERVER DEVICE BUSY", 8: "MEMORY PARITY ERROR", 10: "GATEWAY PATH UNAVAILABLE",
       11: "GATEWAY TARGET FAILED TO RESPOND"}
REG_SPACE = {1: "coil", 2: "di", 3: "hr", 4: "ir", 5: "coil", 6: "hr", 15: "coil", 16: "hr"}


def _cands(buf):
    """Можливі довжини кадру (request/response) за кодом функції."""
    if len(buf) < 2:
        return []
    fc = buf[1]
    if fc & 0x80:
        return [5]
    c = []
    if fc in (1, 2, 3, 4):
        c.append(8)
        if len(buf) >= 3:
            c.append(5 + buf[2])
    elif fc in (5, 6, 8):
        c.append(8)
    elif fc in (15, 16):
        c.append(8)
        if len(buf) >= 7:
            c.append(9 + buf[6])
    elif fc == 22:
        c.append(10)
    elif fc == 23:
        if len(buf) >= 11:
            c.append(13 + buf[10])
        if len(buf) >= 3:
            c.append(5 + buf[2])
    elif fc in (7,):
        c += [4, 5]
    elif fc in (17, 43):
        if len(buf) >= 3:
            c.append(5 + buf[2])
        c.append(4)
    return sorted(set(x for x in c if 4 <= x <= 256))


def modbus_request(slave, fc, addr, count_or_value):
    pdu = struct.pack(">BBHH", slave, fc, addr, count_or_value)
    return pdu + struct.pack("<H", crc16_modbus(pdu))


class ModbusRtuDecoder(Decoder):
    key = "modbus"
    title = "Modbus RTU (RS-485)"
    hint = (_T("Аналізатор шини: адаптер USB-RS485 підключається паралельно (A→A, B→B), працює лише на прийом. "
            "Типово 9600 або 19200, 8N1 / 8E1 — як у пристроїв на шині."))
    port = {"baud": 9600, "parity": "N", "stop": 1}
    view = "modbus"

    def reset(self):
        super().reset()
        self.state = {"regs": {}, "pending": {}, "transactions": deque(maxlen=2000), "slaves": {}, "exceptions": 0,
                      "timeouts": 0}
        self._last_data = 0.0

    def _parse(self, ts):
        self._last_data = ts
        return self._scan(ts, final=False)

    def idle(self, now):
        if self.buf and now - self._last_data > 0.15:
            return self._scan(now, final=True)
        return []

    def _scan(self, ts, final):
        out = []
        buf = self.buf
        while len(buf) >= 4:
            if buf[0] == 0 or buf[0] > 247:
                self.skipped += 1
                del buf[:1]
                continue
            cands = _cands(buf)
            matched = None
            waiting = False
            for n in cands:
                if len(buf) < n:
                    waiting = True
                    continue
                if crc16_modbus(bytes(buf[:n - 2])) == (buf[n - 2] | (buf[n - 1] << 8)):
                    matched = n
                    break
            if matched:
                frame = bytes(buf[:matched])
                del buf[:matched]
                out.append(self.account(self._decode(frame, ts)))
                continue
            if waiting and not final and len(buf) < 260:
                break
            self.bad += 1 if cands else 0
            self.skipped += 1
            del buf[:1]
        if final and buf and len(buf) < 4:
            self.skipped += len(buf)
            buf.clear()
        return out

    def _decode(self, frame, ts):
        st = self.state
        slave, fc = frame[0], frame[1]
        pdu = frame[2:-2]
        sl = st["slaves"].setdefault(slave, {"req": 0, "resp": 0, "exc": 0, "last": ts})
        sl["last"] = ts
        f = {"slave": slave, "fc": fc & 0x7F, "func": FUNCS.get(fc & 0x7F, f"0x{fc & 0x7F:02X}")}
        if fc & 0x80:
            code = pdu[0] if pdu else 0
            f["exception"] = EXC.get(code, code)
            sl["exc"] += 1
            st["exceptions"] += 1
            st["pending"].pop((slave, fc & 0x7F), None)
            st["transactions"].append((ts, slave, f["func"], "", "", f"❌ {f['exception']}"))
            return Msg(ts, _T("ВИНЯТОК"), f"slave {slave}  {f['func']}  → {f['exception']}", f, frame, src=str(slave))
        kind, s = "?", ""
        pend = st["pending"].get((slave, fc))
        if fc in (1, 2, 3, 4):
            # 8 байт = запит; для fc 1/2 так само виглядає відповідь на 17–24 біти (bytecount 3)
            is_req = len(pdu) == 4 and not (fc in (1, 2) and pdu[0] == 3 and pend is not None)
            if is_req:
                addr, cnt = struct.unpack(">HH", pdu)
                st["pending"][(slave, fc)] = (addr, cnt, ts)
                sl["req"] += 1
                kind = _T("запит")
                f.update(addr=addr, count=cnt)
                s = _TF('slave {0} ← {1}  адреса {2} (0x{3:04X})  кількість {4}', slave, f['func'], addr, addr, cnt)
            else:
                sl["resp"] += 1
                kind = _T("відповідь")
                data = pdu[1:]
                addr0 = pend[0] if pend else None
                lat = (ts - pend[2]) * 1000 if pend else None
                st["pending"].pop((slave, fc), None)
                if fc in (3, 4):
                    regs = list(struct.unpack(f">{len(data) // 2}H", data[:len(data) // 2 * 2]))
                    f["values"] = regs
                    if addr0 is not None:
                        for i, v in enumerate(regs):
                            self._set_reg(slave, REG_SPACE[fc], addr0 + i, v, ts)
                    s = (_TF('slave {0} → {1} регістрів', slave, len(regs)) + (_TF(' з {0}', addr0) if addr0 is not None else "") +
                         ": " + " ".join(str(v) for v in regs[:12]) + (" …" if len(regs) > 12 else ""))
                else:
                    bits = []
                    for byte in data:
                        bits += [(byte >> b) & 1 for b in range(8)]
                    if pend:
                        bits = bits[:pend[1]]
                        for i, v in enumerate(bits):
                            self._set_reg(slave, REG_SPACE[fc], addr0 + i, v, ts)
                    f["values"] = bits
                    s = _TF('slave {0} → біти: ', slave) + "".join(str(b) for b in bits[:64])
                if lat is not None:
                    f["latency_ms"] = round(lat, 1)
                    s += _TF('   ({0:.0f} мс)', lat)
                st["transactions"].append((ts, slave, f["func"], addr0 if addr0 is not None else "",
                                           len(f["values"]), s.split(": ", 1)[-1][:80]))
        elif fc in (5, 6):
            addr, val = struct.unpack(">HH", pdu[:4])
            # запит і відповідь однакові: перший — запит, повтор — підтвердження
            if pend and pend[0] == addr and pend[1] == val:
                kind = _T("підтвердження")
                sl["resp"] += 1
                st["pending"].pop((slave, fc), None)
                lat = (ts - pend[2]) * 1000
                s = _TF('slave {0} → OK  адреса {1} = {2}   ({3:.0f} мс)', slave, addr, val, lat)
            else:
                kind = _T("запис")
                sl["req"] += 1
                st["pending"][(slave, fc)] = (addr, val, ts)
                v = (1 if val == 0xFF00 else 0) if fc == 5 else val
                self._set_reg(slave, REG_SPACE[fc], addr, v, ts)
                s = _TF('slave {0} ← {1}  адреса {2} (0x{3:04X}) = {4}', slave, f['func'], addr, addr, v)
                st["transactions"].append((ts, slave, f["func"], addr, 1, f"= {v}"))
            f.update(addr=addr, value=val)
        elif fc in (15, 16):
            addr, cnt = struct.unpack(">HH", pdu[:4])
            if len(pdu) > 4:
                kind = _T("запис")
                sl["req"] += 1
                data = pdu[5:]
                if fc == 16:
                    vals = list(struct.unpack(f">{len(data) // 2}H", data[:len(data) // 2 * 2]))
                else:
                    vals = []
                    for byte in data:
                        vals += [(byte >> b) & 1 for b in range(8)]
                    vals = vals[:cnt]
                for i, v in enumerate(vals):
                    self._set_reg(slave, REG_SPACE[fc], addr + i, v, ts)
                st["pending"][(slave, fc)] = (addr, cnt, ts)
                f.update(addr=addr, count=cnt, values=vals)
                s = _TF('slave {0} ← {1}  з {2}: ', slave, f['func'], addr) + " ".join(str(v) for v in vals[:12])
                st["transactions"].append((ts, slave, f["func"], addr, cnt, " ".join(str(v) for v in vals[:12])))
            else:
                kind = _T("підтвердження")
                sl["resp"] += 1
                st["pending"].pop((slave, fc), None)
                f.update(addr=addr, count=cnt)
                s = _TF('slave {0} → OK  записано {1} з адреси {2}', slave, cnt, addr)
        else:
            s = f"slave {slave}  {f['func']}  {pdu.hex(' ')}"
        f["kind"] = kind
        return Msg(ts, f"{f['func']} ({kind})" if kind != "?" else f["func"], s, f, frame, src=str(slave))

    def _set_reg(self, slave, space, addr, value, ts):
        key = (slave, space, addr)
        old = self.state["regs"].get(key)
        changes = (old["changes"] + (1 if old["value"] != value else 0)) if old else 0
        self.state["regs"][key] = {"value": value, "ts": ts, "changes": changes, "prev": old["value"] if old else None}
