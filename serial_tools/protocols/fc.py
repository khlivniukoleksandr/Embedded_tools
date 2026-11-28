"""Протоколи польотних контролерів: MSP v1/v2 (Betaflight, INAV, Cleanflight) і FrSky SmartPort (S.Port)."""
from core.i18n import _T, _TF
import struct
import time

from .base import Decoder, Msg, crc8_dvb_s2
from .rc import _RcBase

MSP_NAMES = {1: "API_VERSION", 2: "FC_VARIANT", 3: "FC_VERSION", 4: "BOARD_INFO", 5: "BUILD_INFO", 10: "NAME",
             32: "FEATURE_CONFIG", 44: "BATTERY_CONFIG", 68: "SET_REBOOT", 90: "UID", 101: "STATUS", 102: "RAW_IMU",
             103: "SERVO", 104: "MOTOR", 105: "RC", 106: "RAW_GPS", 107: "COMP_GPS", 108: "ATTITUDE", 109: "ALTITUDE",
             110: "ANALOG", 111: "RC_TUNING", 112: "PID", 116: "BOXNAMES", 119: "BOXIDS", 130: "BATTERY_STATE",
             150: "STATUS_EX", 160: "UID", 200: "SET_RAW_RC", 205: "ACC_CALIBRATION", 206: "MAG_CALIBRATION",
             250: "EEPROM_WRITE", 253: "DEBUGMSG", 254: "DEBUG"}
IDENT = [1, 2, 3, 4, 10, 116]
TELEM = [101, 105, 108, 109, 110, 106, 130]


def msp_v1(cmd, payload=b""):
    body = bytes([len(payload), cmd]) + payload
    c = 0
    for b in body:
        c ^= b
    return b"$M<" + body + bytes([c])


def msp_v2(cmd, payload=b""):
    body = struct.pack("<BHH", 0, cmd, len(payload)) + payload
    return b"$X<" + body + bytes([crc8_dvb_s2(body)])


class MspDecoder(_RcBase):
    key = "msp"
    title = "MSP (Betaflight / INAV)"
    hint = (_T("Протокол конфігуратора Betaflight/INAV: USB польотника (будь-яка швидкість) або UART з функцією «MSP» "
            "(115200). Польотник відповідає лише на запити — увімкніть «Опитування». Якщо слухати лінію між "
            "конфігуратором і FC — видно і запити (→), і відповіді."))
    port = {"baud": 115200, "parity": "N", "stop": 1}
    poll_interval = 100

    def reset(self):
        super().reset()
        self.state.update({"fc": {}, "armed": None, "boxes": [], "flags": 0, "imu": None, "motors": [], "analog": None,
                           "status": None, "sensors": 0, "cycle": None, "rssi_pct": None})
        self._poll_n = 0

    def _parse(self, ts):
        out = []
        buf = self.buf
        while len(buf) >= 6:
            i = buf.find(b"$")
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 6:
                break
            ver, d = buf[1], buf[2]
            if ver not in (0x4D, 0x58) or d not in (0x3C, 0x3E, 0x21):        # M/X, < > !
                self.skipped += 1
                del buf[:1]
                continue
            if ver == 0x4D:
                n, cmd = buf[3], buf[4]
                total = 6 + n
                if len(buf) < total:
                    break
                payload = bytes(buf[5:5 + n])
                c = 0
                for b in buf[3:5 + n]:
                    c ^= b
                ok = c == buf[5 + n]
            else:
                if len(buf) < 9:
                    break
                _flag, cmd, n = struct.unpack_from("<BHH", buf, 3)
                total = 9 + n
                if n > 4096:
                    self.skipped += 1
                    del buf[:1]
                    continue
                if len(buf) < total:
                    break
                payload = bytes(buf[8:8 + n])
                ok = crc8_dvb_s2(buf[3:8 + n]) == buf[8 + n]
            frame = bytes(buf[:total])
            if not ok:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            out.append(self.account(self._decode(ts, cmd, d, payload, frame, ver == 0x58)))
        return out

    def _decode(self, ts, cmd, d, p, frame, v2):
        name = MSP_NAMES.get(cmd, f"MSP_{cmd}")
        if d == 0x3C:
            return Msg(ts, "→ " + name, _TF('запит ({0} Б)', len(p)), {"cmd": cmd, "payload": p.hex()}, frame, src="GCS")
        if d == 0x21:
            return Msg(ts, name, _T("❌ польотник не підтримує команду"), {"cmd": cmd}, frame, ok=True, src="FC")
        st = self.state
        f = {}
        s = ""
        try:
            if cmd == 1 and len(p) >= 3:
                f = {"msp_protocol": p[0], "api": f"{p[1]}.{p[2]}"}
                st["fc"]["api"] = f["api"]
                s = f"API {f['api']}"
            elif cmd == 2:
                f = {"variant": p[:4].decode("ascii", "replace")}
                st["fc"]["variant"] = f["variant"]
                s = f["variant"]
            elif cmd == 3 and len(p) >= 3:
                f = {"version": f"{p[0]}.{p[1]}.{p[2]}"}
                st["fc"]["version"] = f["version"]
                s = f["version"]
            elif cmd == 4 and len(p) >= 4:
                f = {"board": p[:4].decode("ascii", "replace")}
                if len(p) >= 9 and p[8] and len(p) >= 9 + p[8]:
                    f["target"] = p[9:9 + p[8]].decode("ascii", "replace")
                st["fc"]["board"] = f.get("target") or f["board"]
                s = st["fc"]["board"]
            elif cmd == 10:
                f = {"name": p.decode("utf-8", "replace")}
                st["fc"]["name"] = f["name"]
                s = f["name"] or _T("(без імені)")
            elif cmd == 116:
                boxes = [b for b in p.decode("ascii", "replace").split(";") if b]
                st["boxes"] = boxes
                f = {"boxes": boxes}
                s = _TF('{0} режимів', len(boxes))
            elif cmd in (101, 150) and len(p) >= 11:
                cycle, i2c_err, sensors, flags = struct.unpack_from("<HHHI", p, 0)
                f = {"cycle_us": cycle, "i2c_errors": i2c_err, "sensors": sensors, "mode_flags": flags,
                     "profile": p[10]}
                st["cycle"], st["sensors"], st["flags"] = cycle, sensors, flags
                st["armed"] = bool(flags & 1)
                active = [b for i, b in enumerate(st["boxes"]) if flags & (1 << i)]
                st["mode"] = ", ".join(active) if active else ("ARMED" if flags & 1 else "disarmed")
                s = _TF('цикл {0} мкс · I2C помилок {1} · {2}', cycle, i2c_err, st['mode'])
            elif cmd == 102 and len(p) >= 18:
                v = struct.unpack_from("<9h", p, 0) if len(p) >= 18 else ()
                f = {"acc": list(v[0:3]), "gyro": list(v[3:6]), "mag": list(v[6:9])}
                st["imu"] = f
                s = f"acc {v[0:3]} gyro {v[3:6]}"
            elif cmd == 104:
                m = list(struct.unpack_from(f"<{len(p) // 2}H", p))
                st["motors"] = m
                f = {"motors": m}
                s = " ".join(str(x) for x in m[:8])
            elif cmd == 105:
                ch = list(struct.unpack_from(f"<{len(p) // 2}H", p))
                self._rc(time.time() if ts is None else ts, ch)
                f = {"channels": ch}
                s = " ".join(str(c) for c in ch[:8]) + (" …" if len(ch) > 8 else "")
            elif cmd == 106 and len(p) >= 16:
                fix, sats, lat, lon, alt, spd, crs = struct.unpack_from("<BBiiHHH", p, 0)
                g = {"fix": fix, "sats": sats, "lat": lat / 1e7, "lon": lon / 1e7, "alt": alt, "speed_kmh": spd * 0.036,
                     "course": crs / 10}
                st["gps"] = g
                f = g
                s = _TF('фікс {0} · {1} супутн. · {2:.6f}, {3:.6f}', fix, sats, g['lat'], g['lon'])
            elif cmd == 108 and len(p) >= 6:
                r, pt, y = struct.unpack_from("<hhh", p, 0)
                st["attitude"] = {"roll": r / 10, "pitch": pt / 10, "yaw": float(y)}
                f = dict(st["attitude"])
                s = _TF('крен {0:.1f}° тангаж {1:.1f}° курс {2}°', r / 10, pt / 10, y)
            elif cmd == 109 and len(p) >= 6:
                alt, vario = struct.unpack_from("<ih", p, 0)
                st["baro"], st["vario"] = alt / 100, vario / 100
                f = {"alt_m": alt / 100, "vario_ms": vario / 100}
                s = _TF('висота {0:.2f} м · варіо {1:+.2f} м/с', alt / 100, vario / 100)
            elif cmd == 110 and len(p) >= 7:
                vb, mah, rssi, amp = struct.unpack_from("<BHHh", p, 0)
                volt = struct.unpack_from("<H", p, 7)[0] / 100 if len(p) >= 9 else vb / 10
                st["rssi_pct"] = round(rssi / 1023 * 100)
                b = st.get("battery") or {}
                b.update({"voltage": volt, "current": amp / 100, "mah": mah, "remaining": b.get("remaining", 0)})
                st["battery"] = b
                f = {"vbat": volt, "mah_drawn": mah, "rssi": rssi, "amps": amp / 100}
                s = _TF('{0:.2f} В · {1:.1f} А · {2} мА·год · RSSI {3}%', volt, amp / 100, mah, st['rssi_pct'])
            elif cmd == 130 and len(p) >= 9:
                cells, cap, v1, mah, amp, bstate = struct.unpack_from("<BHBHHB", p, 0)
                volt = struct.unpack_from("<H", p, 9)[0] / 100 if len(p) >= 11 else v1 / 10
                rem = max(0, min(100, round(100 - mah * 100 / cap))) if cap else 0
                st["battery"] = {"voltage": volt, "current": amp / 100, "mah": mah, "remaining": rem, "cells": cells}
                f = {"cells": cells, "capacity": cap, "voltage": volt, "mah_drawn": mah, "amps": amp / 100, "state": bstate}
                s = _TF('{0}S · {1:.2f} В ({2:.2f} В/банку)', cells, volt, volt / cells) if cells else _TF('{0:.2f} В', volt)
            else:
                f = {"len": len(p), "payload": p[:64].hex(" ")}
                s = p[:24].hex(" ")
        except struct.error as e:
            f = {"error": str(e), "payload": p.hex(" ")}
            s = _T("⚠ неочікувана довжина")
        if st["fc"]:
            st["devices"] = {"fc": {"name": " ".join(str(st["fc"].get(k, "")) for k in ("variant", "version")).strip(),
                                    "sw": st["fc"].get("board", "")}}
        return Msg(ts, name, s, f, frame, src="FC")

    def poll(self):
        """Запити для опитування: телеметрія кожен раз, ідентифікація — раз на 3 с."""
        self._poll_n += 1
        cmds = list(TELEM)
        if self._poll_n % 30 == 1 or not self.state["fc"]:
            cmds = IDENT + cmds
        return b"".join(msp_v1(c) for c in cmds)

    @staticmethod
    def commands():
        return [(_T("Ідентифікація (FC/версія/плата)"), b"".join(msp_v1(c) for c in IDENT), "API_VERSION, FC_VARIANT, ..."),
                (_T("Калібрування акселерометра"), msp_v1(205), _T("Польотник має стояти рівно й нерухомо")),
                (_T("Перезавантажити польотник"), msp_v1(68), "MSP_SET_REBOOT")]


# ================================ SmartPort ================================
SPORT_SENSORS = {
    0x0100: ("ALT", _T("м"), 0.01), 0x0110: ("VSpd", _T("м/с"), 0.01), 0x0200: ("Curr", _T("А"), 0.1), 0x0210: ("VFAS", _T("В"), 0.01),
    0x0400: ("Tmp1", "°C", 1), 0x0410: ("Tmp2", "°C", 1), 0x0500: ("RPM", _T("об/хв"), 1), 0x0600: ("Fuel", "%", 1),
    0x0700: ("AccX", "g", 0.01), 0x0710: ("AccY", "g", 0.01), 0x0720: ("AccZ", "g", 0.01),
    0x0820: ("GAlt", _T("м"), 0.01), 0x0830: ("GSpd", _T("вузл"), 0.001), 0x0840: ("Hdg", "°", 0.01),
    0x0900: ("A3", _T("В"), 0.01), 0x0910: ("A4", _T("В"), 0.01), 0x0A00: ("ASpd", _T("вузл"), 0.1),
    0x0B00: ("RBS", "", 1), 0x0D00: ("ESC_V", _T("В"), 0.01), 0x0E50: ("ESC_T", "°C", 1), 0x5100: ("FUEL_QTY", "", 1),
    0xF101: ("RSSI", "dB", 1), 0xF102: ("A1", _T("В"), 0.01), 0xF103: ("A2", _T("В"), 0.01), 0xF104: ("RxBt", _T("В"), 0.01),
    0xF105: ("SWR", "", 1), 0xF010: ("ARM", "", 1),
}


class SmartPortDecoder(Decoder):
    key = "sport"
    title = _T("FrSky SmartPort (S.Port телеметрія)")
    hint = (_T("Однопровідна лінія S.Port: 57600 8N1, інвертована (як SBUS) і напівдуплексна. Потрібен інвертор або "
            "FTDI з інверсією RX; TX адаптера не підключайте. Приймач опитує датчики (0x7E + ID), датчики відповідають "
            "кадрами 0x10."))
    port = {"baud": 57600, "parity": "N", "stop": 1}
    view = "generic"

    def reset(self):
        super().reset()
        self.state = {"values": {}, "phys": {}, "polls": 0}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(b"\x7e")
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                break
            if i:
                self.skipped += i
                del buf[:i]
            j = buf.find(b"\x7e", 1)
            if j < 0:
                # останній кадр: якщо вже є повні 10 байт (з байт-стафінгом може бути більше) — розбираємо
                body = _unstuff(buf[1:])
                if len(body) >= 9:
                    j = len(buf)
                else:
                    break
            body = _unstuff(buf[1:j])
            raw = bytes(buf[:j])
            del buf[:j]
            if not body:
                continue
            phys = body[0] & 0x1F
            if len(body) == 1:
                self.state["polls"] += 1
                self.state["phys"].setdefault(phys, {"polls": 0, "answers": 0})["polls"] += 1
                continue
            if len(body) < 9:
                self.skipped += len(raw)
                continue
            data = body[1:9]
            if data[0] != 0x10:
                out.append(self.account(Msg(ts, f"FRAME 0x{data[0]:02X}", data.hex(" "), {"phys": phys}, raw, src=f"ID{phys}")))
                continue
            s = sum(data[:7])
            while s > 0xFF:
                s = (s & 0xFF) + (s >> 8)
            if (0xFF - s) != data[7]:
                self.bad += 1
                continue
            app = data[1] | (data[2] << 8)
            val = struct.unpack_from("<I", bytes(data), 3)[0]
            self.state["phys"].setdefault(phys, {"polls": 0, "answers": 0})["answers"] += 1
            out.append(self.account(self._sensor(ts, phys, app, val, raw)))
        return out

    def _sensor(self, ts, phys, app, val, raw):
        base = app & 0xFFF0 if app < 0xF000 else app
        name, unit, k = SPORT_SENSORS.get(base, (f"0x{app:04X}", "", 1))
        if app & 0x000F and app < 0xF000:
            name += f"[{app & 0xF}]"
        fields = {}
        if base == 0x0800:
            # широта/довгота: біт 31 — довгота, біт 30 — від'ємне
            deg = (val & 0x3FFFFFFF) / 600000.0
            if val & 0x40000000:
                deg = -deg
            nm = "Lon" if val & 0x80000000 else "Lat"
            self.put(f"GPS.{nm}", deg, "°", ts, "{:.6f}")
            fields = {nm: deg}
            return Msg(ts, f"GPS {nm}", f"{deg:.6f}°", fields, raw, src=f"ID{phys}")
        if base == 0x0300:
            # Cells: start cell id(4b), total (4b), 2 значення по 12 біт ×0.002 В
            first = val & 0xF
            total = (val >> 4) & 0xF
            c1 = ((val >> 8) & 0xFFF) * 0.002
            c2 = ((val >> 20) & 0xFFF) * 0.002
            self.put(f"Cell{first + 1}", c1, _T("В"), ts, "{:.3f}")
            if first + 2 <= total:
                self.put(f"Cell{first + 2}", c2, _T("В"), ts, "{:.3f}")
            fields = {"total": total, f"cell{first + 1}": round(c1, 3), f"cell{first + 2}": round(c2, 3)}
            return Msg(ts, "Cells", _TF('{0}S · банка {1}: {2:.3f} В, {3}: {4:.3f} В', total, first + 1, c1, first + 2, c2), fields, raw, src=f"ID{phys}")
        sv = struct.unpack("<i", struct.pack("<I", val))[0] if base in (0x0100, 0x0110, 0x0200, 0x0400, 0x0410, 0x0700,
                                                                         0x0710, 0x0720, 0x0820) else val
        if base == 0xF101:
            sv = val & 0xFF
        v = sv * k
        self.put(name, v, unit, ts)
        fields = {"app_id": f"0x{app:04X}", "raw": val, "value": v, "unit": unit}
        return Msg(ts, name, f"{v:g} {unit}".strip(), fields, raw, src=f"ID{phys}")


def _unstuff(b):
    out = bytearray()
    it = iter(b)
    for x in it:
        if x == 0x7D:
            nx = next(it, None)
            if nx is None:
                break
            out.append(nx ^ 0x20)
        else:
            out.append(x)
    return out


def sport_frame(phys, app, value):
    data = bytes([0x10, app & 0xFF, app >> 8]) + struct.pack("<I", value & 0xFFFFFFFF)
    s = sum(data)
    while s > 0xFF:
        s = (s & 0xFF) + (s >> 8)
    data += bytes([0xFF - s])
    out = bytearray([0x7E, phys])
    for b in data:
        if b in (0x7E, 0x7D):
            out += bytes([0x7D, b ^ 0x20])
        else:
            out.append(b)
    return bytes(out)
