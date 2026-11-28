"""MAVLink v1/v2 без зовнішніх залежностей. Описи всіх повідомлень common + ardupilotmega (301 шт.)
згенеровано з pymavlink у mavlink_defs.json: CRC_EXTRA, порядок полів на дроті, масиви, одиниці, переліки."""
from core.i18n import _T, _TF
import json
import math
import os
import struct
import time
from collections import deque

from .base import Decoder, Msg, crc_x25

_DEFS = None
PX4_MAIN = {1: "MANUAL", 2: "ALTCTL", 3: "POSCTL", 4: "AUTO", 5: "ACRO", 6: "OFFBOARD", 7: "STABILIZED", 8: "RATTITUDE"}
PX4_AUTO = {1: "READY", 2: "TAKEOFF", 3: "LOITER", 4: "MISSION", 5: "RTL", 6: "LAND", 8: "FOLLOW", 9: "PRECLAND"}
SEVERITY_KIND = {0: "err", 1: "err", 2: "err", 3: "err", 4: "warn", 5: "info", 6: "info", 7: "dim"}
# MAV_TYPE → перелік режимів ArduPilot
APM_MODE_ENUM = {1: "PLANE_MODE", 2: "COPTER_MODE", 3: "COPTER_MODE", 4: "COPTER_MODE", 13: "COPTER_MODE",
                 14: "COPTER_MODE", 15: "COPTER_MODE", 10: "ROVER_MODE", 11: "ROVER_MODE", 12: "SUB_MODE",
                 19: "PLANE_MODE", 20: "PLANE_MODE", 21: "PLANE_MODE", 22: "PLANE_MODE", 23: "PLANE_MODE",
                 24: "PLANE_MODE", 25: "PLANE_MODE", 29: "COPTER_MODE", 35: "COPTER_MODE"}


def defs():
    global _DEFS
    if _DEFS is None:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "mavlink_defs.json"), encoding="utf-8") as f:
            raw = json.load(f)
        msgs = {}
        for k, d in raw["msgs"].items():
            st = struct.Struct("<" + d["f"])
            msgs[int(k)] = dict(d, s=st, size=st.size)
        _DEFS = {"msgs": msgs, "enums": {e: {int(k): v for k, v in items.items()} for e, items in raw["enums"].items()},
                 "by_name": {d["n"]: int(k) for k, d in raw["msgs"].items()}}
    return _DEFS


def enum_name(enum, value):
    e = defs()["enums"].get(enum)
    if e is None:
        return None
    if value in e:
        return e[value]
    return None


def decode_payload(mid, payload):
    d = defs()["msgs"].get(mid)
    if d is None:
        return None
    pl = bytes(payload)
    if len(pl) < d["size"]:
        pl = pl + bytes(d["size"] - len(pl))          # MAVLink 2 обрізає нулі в кінці
    vals = d["s"].unpack(pl[:d["size"]])
    out = {}
    i = 0
    for name, n in zip(d["o"], d["a"]):
        v = vals[i]
        if isinstance(v, bytes):
            v = v.split(b"\0")[0].decode("utf-8", "replace")
            i += 1
        elif n:
            v = list(vals[i:i + n])
            i += n
        else:
            i += 1
        out[name] = v
    return {k: out[k] for k in d["d"] if k in out}


def mav_pack(mid, values, seq=0, sysid=255, compid=190, v2=True):
    """Зібрати кадр MAVLink (для команд від «GCS»)."""
    import re
    d = defs()["msgs"][mid]
    toks = re.findall(r"(\d*)([a-zA-Z?])", d["f"])
    flat = []
    for (name, n), (_cnt, ch) in zip(zip(d["o"], d["a"]), toks):
        v = values.get(name, 0)
        if ch == "s":
            flat.append(v.encode() if isinstance(v, str) else bytes(v or b""))
        elif n:
            v = list(v) if isinstance(v, (list, tuple)) else [v]
            flat.extend((v + [0] * n)[:n])
        else:
            flat.append(v)
    payload = d["s"].pack(*flat)
    if v2:
        payload = payload.rstrip(b"\0") or b"\0"
        hdr = struct.pack("<BBBBBBBHB", 0xFD, len(payload), 0, 0, seq & 0xFF, sysid, compid, mid & 0xFFFF, mid >> 16)
    else:
        hdr = struct.pack("<BBBBBB", 0xFE, len(payload), seq & 0xFF, sysid, compid, mid)
    crc = crc_x25(bytes([d["c"]]), crc_x25(hdr[1:] + payload))
    return hdr + payload + struct.pack("<H", crc)


class MavlinkDecoder(Decoder):
    key = "mavlink"
    title = "MAVLink v1 / v2 (ArduPilot, PX4)"
    hint = (_T("Телеметрія польотника: USB польотника — будь-яка швидкість; TELEM-порт — зазвичай 57600 (радіомодеми "
            "SiK 3DR) або 115200/921600. ArduPilot по USB починає слати дані після HEARTBEAT від GCS — кнопка "
            "«GCS heartbeat» нижче."))
    port = {"baud": 57600, "parity": "N", "stop": 1}
    view = "mavlink"

    def reset(self):
        super().reset()
        self.state = {"vehicles": {}, "texts": deque(maxlen=300), "params": {}, "param_meta": {}, "param_count": 0,
                      "param_ts": None, "lost": 0, "acks": deque(maxlen=50)}
        self._seq = {}

    def _parse(self, ts):
        out = []
        buf = self.buf
        D = defs()["msgs"]
        while len(buf) >= 8:
            m = buf[0]
            if m not in (0xFD, 0xFE):
                i1, i2 = buf.find(b"\xfd", 1), buf.find(b"\xfe", 1)
                i = min([x for x in (i1, i2) if x > 0] or [len(buf)])
                self.skipped += i
                del buf[:i]
                continue
            ln = buf[1]
            if m == 0xFD:
                if len(buf) < 12:
                    break
                incompat = buf[2]
                total = 10 + ln + 2 + (13 if incompat & 1 else 0)
                if len(buf) < total:
                    break
                seq, sysid, compid = buf[4], buf[5], buf[6]
                mid = buf[7] | (buf[8] << 8) | (buf[9] << 16)
                payload = bytes(buf[10:10 + ln])
                crc_region = bytes(buf[1:10 + ln])
                crc_at = 10 + ln
                ver = 2
            else:
                total = 6 + ln + 2
                if len(buf) < total:
                    break
                seq, sysid, compid, mid = buf[2], buf[3], buf[4], buf[5]
                payload = bytes(buf[6:6 + ln])
                crc_region = bytes(buf[1:6 + ln])
                crc_at = 6 + ln
                ver = 1
            d = D.get(mid)
            if d is None:
                # невідомий id: CRC перевірити неможливо — довіряємо, лише якщо одразу за ним починається інший кадр
                nxt = buf[total] if len(buf) > total else None
                if nxt in (0xFD, 0xFE):
                    frame = bytes(buf[:total])
                    del buf[:total]
                    out.append(self.account(Msg(ts, f"MSG #{mid}", _TF('невідоме повідомлення, {0} байт', ln), {"id": mid},
                                                frame, ok=True, src=f"{sysid}:{compid}")))
                    continue
                if nxt is None:
                    break
                self.bad += 1
                del buf[:1]
                continue
            crc = buf[crc_at] | (buf[crc_at + 1] << 8)
            if crc_x25(bytes([d["c"]]), crc_x25(crc_region)) != crc:
                self.bad += 1
                del buf[:1]
                continue
            frame = bytes(buf[:total])
            del buf[:total]
            out.append(self.account(self._decode(ts, ver, seq, sysid, compid, mid, payload, frame)))
        return out

    def _decode(self, ts, ver, seq, sysid, compid, mid, payload, frame):
        d = defs()["msgs"][mid]
        f = decode_payload(mid, payload) or {}
        key = (sysid, compid)
        last = self._seq.get(key)
        if last is not None:
            gap = (seq - last - 1) & 0xFF
            if gap and gap < 128:
                self.state["lost"] += gap
        self._seq[key] = seq
        v = self.state["vehicles"].setdefault(key, {"sys": sysid, "comp": compid, "ver": ver, "msgs": {}, "first": ts})
        v["ver"] = ver
        v["last"] = ts
        name = d["n"]
        v["msgs"][name] = f
        s = self._summary(name, f, v, ts)
        return Msg(ts, name, s, f, frame, src=f"{sysid}:{compid}")

    def _summary(self, name, f, v, ts):
        if name == "HEARTBEAT":
            v["type"] = f.get("type")
            v["autopilot"] = f.get("autopilot")
            v["armed"] = bool(f.get("base_mode", 0) & 128)
            v["mode"] = self.mode_name(v, f)
            v["status"] = enum_name("MAV_STATE", f.get("system_status")) or f.get("system_status")
            v["hb_ts"] = ts
            return (_TF('{0} / {1}  режим {2}  {3}  {4}', enum_name('MAV_TYPE', f.get('type')), enum_name('MAV_AUTOPILOT', f.get('autopilot')), v['mode'], 'ARMED' if v['armed'] else 'disarmed', v['status']))
        if name == "ATTITUDE":
            return (_TF('крен {0:.1f}°  тангаж {1:.1f}°  рискання {2:.1f}°', math.degrees(f['roll']), math.degrees(f['pitch']), math.degrees(f['yaw'])))
        if name == "STATUSTEXT":
            self.state["texts"].append((ts, f"{v['sys']}:{v['comp']}", f.get("severity", 6), f.get("text", "")))
            return f"[{enum_name('MAV_SEVERITY', f.get('severity')) or f.get('severity')}] {f.get('text', '')}"
        if name == "GPS_RAW_INT":
            return (_TF('{0}  {1} супутн.  {2:.6f}, {3:.6f}  {4:.1f} м', enum_name('GPS_FIX_TYPE', f.get('fix_type')), f.get('satellites_visible'), f['lat'] / 1e7, f['lon'] / 1e7, f['alt'] / 1000))
        if name == "GLOBAL_POSITION_INT":
            return _TF('{0:.6f}, {1:.6f}  відн. висота {2:.1f} м  курс {3:.0f}°', f['lat'] / 1e7, f['lon'] / 1e7, f['relative_alt'] / 1000, f['hdg'] / 100)
        if name == "SYS_STATUS":
            return (_TF('батарея {0:.2f} В  {1:.1f} А  {2}%  CPU {3:.0f}%', f['voltage_battery'] / 1000, f['current_battery'] / 100, f['battery_remaining'], f['load'] / 10))
        if name == "VFR_HUD":
            return (_TF('повітр. {0:.1f} м/с  земна {1:.1f} м/с  висота {2:.1f} м  верт. {3:+.1f} м/с  курс {4}°  газ {5}%', f['airspeed'], f['groundspeed'], f['alt'], f['climb'], f['heading'], f['throttle']))
        if name == "PARAM_VALUE":
            pid = f.get("param_id")
            self.state["params"][pid] = f.get("param_value")
            self.state["param_meta"][pid] = {"type": f.get("param_type"), "index": f.get("param_index"),
                                             "src": (v["sys"], v["comp"]), "ts": ts}
            self.state["param_count"] = max(self.state["param_count"], f.get("param_count") or 0)
            self.state["param_ts"] = ts
            return f"{f.get('param_id')} = {f.get('param_value'):g}  ({f.get('param_index')}/{f.get('param_count')})"
        if name == "COMMAND_ACK":
            r = enum_name("MAV_RESULT", f.get("result")) or f.get("result")
            c = enum_name("MAV_CMD", f.get("command")) or f.get("command")
            self.state["acks"].append((ts, c, r))
            return f"{c}: {r}"
        if name in ("RC_CHANNELS", "RC_CHANNELS_RAW"):
            ch = [f.get(f"chan{i}_raw") for i in range(1, 19) if f.get(f"chan{i}_raw") is not None]
            return " ".join(str(c) for c in ch[:8]) + f" …  RSSI {f.get('rssi')}"
        parts = []
        for k, val in list(f.items())[:7]:
            if isinstance(val, float):
                val = f"{val:.3g}"
            elif isinstance(val, list):
                val = "[" + ",".join(str(x) for x in val[:4]) + ("…]" if len(val) > 4 else "]")
            parts.append(f"{k}={val}")
        return "  ".join(parts)

    @staticmethod
    def mode_name(v, hb):
        ap, cm, vt = hb.get("autopilot"), hb.get("custom_mode", 0), hb.get("type")
        if ap == 3:      # ArduPilot
            e = APM_MODE_ENUM.get(vt)
            n = enum_name(e, cm) if e else None
            return n or f"custom {cm}"
        if ap == 12:     # PX4
            main, sub = (cm >> 16) & 0xFF, (cm >> 24) & 0xFF
            n = PX4_MAIN.get(main, str(main))
            if main == 4 and sub:
                n += "." + PX4_AUTO.get(sub, str(sub))
            return n
        bm = hb.get("base_mode", 0)
        return "GUIDED" if bm & 8 else "AUTO" if bm & 4 else "STABILIZE" if bm & 16 else "MANUAL" if bm & 64 else f"{bm}"

    # ------------------------------ надсилання ------------------------------
    def _init_send(self):
        if not hasattr(self, "_txseq"):
            self._txseq = 0

    def gcs_heartbeat(self):
        self._init_send()
        self._txseq += 1
        return mav_pack(0, {"type": 6, "autopilot": 8, "base_mode": 0, "custom_mode": 0, "system_status": 4,
                            "mavlink_version": 3}, self._txseq)

    def request_streams(self, rate=4):
        """REQUEST_DATA_STREAM (ArduPilot) + SET_MESSAGE_INTERVAL не потрібні PX4 — він шле сам."""
        self._init_send()
        out = b""
        targets = list(self.state["vehicles"]) or [(1, 1)]
        for sysid, comp in targets:
            self._txseq += 1
            out += mav_pack(66, {"req_message_rate": rate, "target_system": sysid, "target_component": comp,
                                 "req_stream_id": 0, "start_stop": 1}, self._txseq)
        return out

    def set_param(self, name, value):
        """PARAM_SET — польотник відповість PARAM_VALUE з новим значенням."""
        self._init_send()
        self._txseq += 1
        meta = self.state["param_meta"].get(name, {})
        sysid, comp = meta.get("src") or (list(self.state["vehicles"]) or [(1, 1)])[0]
        ptype = meta.get("type") or 9          # MAV_PARAM_TYPE_REAL32
        return mav_pack(23, {"target_system": sysid, "target_component": comp, "param_id": name[:16],
                             "param_value": float(value), "param_type": ptype}, self._txseq)

    def read_param(self, name):
        self._init_send()
        self._txseq += 1
        meta = self.state["param_meta"].get(name, {})
        sysid, comp = meta.get("src") or (list(self.state["vehicles"]) or [(1, 1)])[0]
        return mav_pack(20, {"target_system": sysid, "target_component": comp, "param_id": name[:16],
                             "param_index": -1}, self._txseq)

    def request_params(self):
        self._init_send()
        out = b""
        for sysid, comp in (list(self.state["vehicles"]) or [(1, 1)]):
            self._txseq += 1
            out += mav_pack(21, {"target_system": sysid, "target_component": comp}, self._txseq)
        return out
