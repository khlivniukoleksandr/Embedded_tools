"""GNSS: NMEA 0183 (GGA, RMC, GSA, GSV, VTG, GLL, ZDA, TXT) і u-blox UBX (NAV-PVT, NAV-SAT, NAV-POSLLH,
NAV-STATUS, NAV-VELNED, MON-VER, ACK) — в одному потоці, як їх і віддають модулі u-blox."""
from core.i18n import _T, _TF
import struct
import time
from collections import deque

from .base import Decoder, Msg

TALKER = {"GP": "GPS", "GL": "GLONASS", "GA": "Galileo", "GB": "BeiDou", "BD": "BeiDou", "GQ": "QZSS",
          "GI": "NavIC", "GN": "GNSS", "PQ": "QZSS"}
UBX_GNSS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 4: "IMES", 5: "QZSS", 6: "GLONASS", 7: "NavIC"}
CONST_COLOR = {"GPS": "#3b82f6", "GLONASS": "#ef4444", "Galileo": "#22c55e", "BeiDou": "#f59e0b",
               "QZSS": "#a855f7", "SBAS": "#94a3b8", "NavIC": "#14b8a6", "GNSS": "#64748b"}
FIX_QUALITY = {0: _T("немає"), 1: "GPS", 2: "DGPS", 3: "PPS", 4: "RTK fixed", 5: "RTK float", 6: _T("екстраполяція"),
               7: _T("ручний"), 8: _T("симуляція")}
UBX_FIX = {0: _T("немає"), 1: _T("екстраполяція"), 2: "2D", 3: "3D", 4: "GNSS+DR", 5: _T("лише час")}
UBX_NAMES = {(0x01, 0x07): "NAV-PVT", (0x01, 0x35): "NAV-SAT", (0x01, 0x02): "NAV-POSLLH",
             (0x01, 0x03): "NAV-STATUS", (0x01, 0x12): "NAV-VELNED", (0x01, 0x04): "NAV-DOP",
             (0x01, 0x21): "NAV-TIMEUTC", (0x01, 0x30): "NAV-SVINFO", (0x0A, 0x04): "MON-VER",
             (0x0A, 0x09): "MON-HW", (0x05, 0x01): "ACK-ACK", (0x05, 0x00): "ACK-NAK", (0x06, 0x00): "CFG-PRT",
             (0x06, 0x01): "CFG-MSG", (0x06, 0x08): "CFG-RATE", (0x06, 0x8A): "CFG-VALSET", (0x02, 0x15): "RXM-RAWX",
             (0x0D, 0x01): "TIM-TP", (0x01, 0x3C): "NAV-RELPOSNED"}
_PVT = struct.Struct("<IHBBBBBBIiBBBBiiiiIIiiiiiIIH")


def _ddmm(v, hemi):
    if not v:
        return None
    try:
        f = float(v)
    except ValueError:
        return None
    deg = int(f // 100)
    val = deg + (f - deg * 100) / 60
    return -val if hemi in ("S", "W") else val


def _f(v):
    try:
        return float(v) if v not in ("", None) else None
    except ValueError:
        return None


def _i(v):
    try:
        return int(v) if v not in ("", None) else None
    except ValueError:
        return None


def _hms(v):
    if not v or len(v) < 6:
        return None
    return f"{v[0:2]}:{v[2:4]}:{v[4:6]}"


def ubx_frame(cls, mid, payload=b""):
    body = bytes([cls, mid]) + struct.pack("<H", len(payload)) + payload
    a = b = 0
    for x in body:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return b"\xb5\x62" + body + bytes([a, b])


def nmea_checksum(body):
    c = 0
    for ch in body.encode("ascii", "replace"):
        c ^= ch
    return c


class GnssDecoder(Decoder):
    key = "gnss"
    title = "NMEA 0183 / GNSS (+ u-blox UBX)"
    hint = (_T("GPS/GNSS-модулі (u-blox NEO-6M/M8N/M10, Quectel, ATGM336H…). Зазвичай 9600 8N1, u-blox M8+ — "
            "часто 38400 або 115200. TX модуля → RX адаптера, спільна GND."))
    port = {"baud": 9600, "parity": "N", "stop": 1}
    view = "gnss"

    def reset(self):
        super().reset()
        self.state = {"lat": None, "lon": None, "alt": None, "geoid": None, "utc": None, "date": None,
                      "fix_q": None, "fix_type": None, "fix_text": "—", "used": 0, "in_view": 0, "hdop": None,
                      "pdop": None, "vdop": None, "speed_kmh": None, "course": None, "sats": {}, "used_ids": set(),
                      "track": deque(maxlen=20000), "h_acc": None, "v_acc": None, "sources": set(), "texts": deque(maxlen=50),
                      "ubx_ver": "", "status": None, "last_fix_ts": None, "ttff": None}
        self._gsv_tmp = {}
        self._started = time.time()

    def _parse(self, ts):
        out = []
        buf = self.buf
        while buf:
            i_n = buf.find(b"$")
            i_u = buf.find(b"\xb5\x62")
            cand = [i for i in (i_n, i_u, buf.find(b"!")) if i >= 0]
            if not cand:
                keep = 1 if buf[-1:] in (b"\xb5",) else 0
                self.skipped += len(buf) - keep
                del buf[:len(buf) - keep]
                break
            start = min(cand)
            if start:
                self.skipped += start
                del buf[:start]
            if buf[:2] == b"\xb5\x62":
                if len(buf) < 8:
                    break
                ln = buf[4] | (buf[5] << 8)
                if ln > 4096:
                    self.bad += 1
                    del buf[:2]
                    continue
                if len(buf) < ln + 8:
                    break
                frame = bytes(buf[:ln + 8])
                a = b = 0
                for x in frame[2:ln + 6]:
                    a = (a + x) & 0xFF
                    b = (b + a) & 0xFF
                if a != frame[-2] or b != frame[-1]:
                    self.bad += 1
                    del buf[:2]
                    continue
                del buf[:ln + 8]
                out.append(self.account(self._ubx(frame[2], frame[3], frame[6:-2], frame, ts)))
            else:
                nl = buf.find(b"\n")
                if nl < 0:
                    if len(buf) > 200:
                        self.bad += 1
                        del buf[:1]
                        continue
                    break
                line = bytes(buf[:nl]).decode("ascii", "replace").strip()
                del buf[:nl + 1]
                m = self._nmea(line, ts)
                if m:
                    out.append(self.account(m))
        return out

    # =============================== NMEA ===============================
    def _nmea(self, line, ts):
        if len(line) < 6:
            return None
        body, _, cs = line[1:].partition("*")
        ok = True
        if cs:
            try:
                ok = int(cs[:2], 16) == nmea_checksum(body)
            except ValueError:
                ok = False
        if not ok:
            self.bad += 1
            return Msg(ts, _T("NMEA (CRC помилка)"), line, {}, line.encode(), ok=False)
        p = body.split(",")
        tag = p[0]
        if tag.startswith("P"):
            return Msg(ts, _TF('{0} (пропрієтарне)', tag[:5]), line, {"raw": line}, line.encode())
        talker, kind = tag[:2], tag[2:]
        st = self.state
        st["sources"].add("NMEA")
        f = {"talker": TALKER.get(talker, talker)}
        summary = ""
        try:
            if kind == "GGA" and len(p) >= 10:
                q = _i(p[6]) or 0
                f.update(utc=_hms(p[1]), lat=_ddmm(p[2], p[3]), lon=_ddmm(p[4], p[5]), quality=FIX_QUALITY.get(q, q),
                         sats=_i(p[7]), hdop=_f(p[8]), alt=_f(p[9]), geoid=_f(p[11]) if len(p) > 11 else None)
                st["utc"] = f["utc"] or st["utc"]
                st["fix_q"] = q
                st["used"] = f["sats"] if f["sats"] is not None else st["used"]
                st["hdop"] = f["hdop"]
                if q:
                    self._pos(ts, f["lat"], f["lon"], f["alt"])
                    st["geoid"] = f["geoid"]
                summary = (_TF('{0}  {1}  alt {2} м  fix: {3}  супутн.: {4}  HDOP {5}', f['utc'], self._fmt_pos(f['lat'], f['lon']), f['alt'], f['quality'], f['sats'], f['hdop']))
            elif kind == "RMC" and len(p) >= 10:
                valid = p[2] == "A"
                spd = _f(p[7])
                f.update(utc=_hms(p[1]), valid=valid, lat=_ddmm(p[3], p[4]), lon=_ddmm(p[5], p[6]),
                         speed_kn=spd, speed_kmh=None if spd is None else round(spd * 1.852, 2), course=_f(p[8]),
                         date=f"{p[9][0:2]}.{p[9][2:4]}.20{p[9][4:6]}" if len(p[9]) == 6 else None)
                st["utc"] = f["utc"] or st["utc"]
                st["date"] = f["date"] or st["date"]
                if valid:
                    st["speed_kmh"] = f["speed_kmh"]
                    st["course"] = f["course"] if f["course"] is not None else st["course"]
                    self._pos(ts, f["lat"], f["lon"], None)
                elif st["fix_q"] is None:
                    st["fix_q"] = 0
                summary = (_TF('{0} {1}  {2}  {3}  {4} км/год  курс {5}°', f['date'], f['utc'], _T('дійсні') if valid else _T('НЕДІЙСНІ'), self._fmt_pos(f['lat'], f['lon']), f['speed_kmh'], f['course']))
            elif kind == "GSA" and len(p) >= 17:
                ft = _i(p[2])
                ids = [x for x in p[3:15] if x]
                f.update(mode=p[1], fix_type=ft, prns=ids, pdop=_f(p[15]), hdop=_f(p[16]), vdop=_f(p[17].split("*")[0]) if len(p) > 17 else None)
                st["fix_type"] = ft
                st["pdop"], st["hdop"], st["vdop"] = f["pdop"], f["hdop"] or st["hdop"], f["vdop"]
                sysid = _i(p[18]) if len(p) > 18 else None
                const = {1: "GPS", 2: "GLONASS", 3: "Galileo", 4: "BeiDou", 5: "QZSS", 6: "NavIC"}.get(sysid, TALKER.get(talker, "GNSS"))
                for prn in ids:
                    st["used_ids"].add((const, int(prn)) if prn.isdigit() else (const, prn))
                    st.setdefault("_used_ts", {})[(const, int(prn) if prn.isdigit() else prn)] = ts
                summary = _TF('fix {0}  PDOP {1}  HDOP {2}  VDOP {3}  використано: {4}', ['', _T('немає'), '2D', '3D'][ft] if ft in (1, 2, 3) else ft, f['pdop'], f['hdop'], f['vdop'], ', '.join(ids))
            elif kind == "GSV" and len(p) >= 4:
                const = TALKER.get(talker, talker)
                total, num, inview = _i(p[1]), _i(p[2]), _i(p[3])
                sats = []
                rest = p[4:]
                for k in range(0, len(rest) - 3, 4):
                    prn, el, az, snr = rest[k:k + 4]
                    if not prn:
                        continue
                    prn = _i(prn) if prn.isdigit() else prn
                    sats.append((prn, _i(el), _i(az), _i(snr)))
                    self.state["sats"][(const, prn)] = {"const": const, "prn": prn, "elev": _i(el), "az": _i(az),
                                                       "snr": _i(snr), "ts": ts}
                self._gsv_tmp[const] = inview
                st["in_view"] = sum(self._gsv_tmp.values())
                f.update(const=const, part=f"{num}/{total}", in_view=inview, sats=sats)
                summary = _TF('{0}: у полі зору {1}  ({2}/{3})  ', const, inview, num, total) + "  ".join(
                    f"#{s[0]}:{s[3] if s[3] is not None else '—'}dB" for s in sats)
            elif kind == "VTG" and len(p) >= 8:
                f.update(course=_f(p[1]), speed_kn=_f(p[5]), speed_kmh=_f(p[7]))
                if f["speed_kmh"] is not None:
                    st["speed_kmh"] = f["speed_kmh"]
                if f["course"] is not None:
                    st["course"] = f["course"]
                summary = _TF('курс {0}°  швидкість {1} км/год', f['course'], f['speed_kmh'])
            elif kind == "GLL" and len(p) >= 7:
                f.update(lat=_ddmm(p[1], p[2]), lon=_ddmm(p[3], p[4]), utc=_hms(p[5]), valid=p[6] == "A")
                if f["valid"]:
                    self._pos(ts, f["lat"], f["lon"], None)
                summary = f"{f['utc']}  {self._fmt_pos(f['lat'], f['lon'])}  {_T('дійсні') if f['valid'] else _T('недійсні')}"
            elif kind == "ZDA" and len(p) >= 5:
                f.update(utc=_hms(p[1]), date=f"{p[2]}.{p[3]}.{p[4]}")
                st["utc"], st["date"] = f["utc"] or st["utc"], f["date"]
                summary = f"{f['date']} {f['utc']} UTC"
            elif kind == "TXT" and len(p) >= 5:
                f.update(text=",".join(p[4:]))
                st["texts"].append((ts, f["text"]))
                summary = f["text"]
            else:
                f.update(fields=p[1:])
                summary = ",".join(p[1:])
        except (IndexError, ValueError) as e:
            summary = _TF('не вдалося розібрати: {0}', e)
        self._update_fix_text()
        return Msg(ts, f"{kind}" if kind else tag, summary, f, line.encode(), src=f.get("talker", ""))

    # =============================== UBX ===============================
    def _ubx(self, cls, mid, pl, frame, ts):
        name = UBX_NAMES.get((cls, mid), f"UBX {cls:02X}-{mid:02X}")
        st = self.state
        st["sources"].add("UBX")
        f, summary = {}, _TF('{0} байт', len(pl))
        if (cls, mid) == (0x01, 0x07) and len(pl) >= 78:
            (itow, year, mon, day, hh, mm, ss, valid, tacc, nano, fixt, flags, flags2, numsv, lon, lat, height,
             hmsl, hacc, vacc, veln, vele, veld, gspeed, headmot, sacc, headacc, pdop) = _PVT.unpack(pl[:78])
            ok_fix = bool(flags & 1)
            f = {"time": f"{year:04d}-{mon:02d}-{day:02d} {hh:02d}:{mm:02d}:{ss:02d}", "fixType": UBX_FIX.get(fixt, fixt),
                 "gnssFixOK": ok_fix, "numSV": numsv, "lat": lat * 1e-7, "lon": lon * 1e-7, "height_m": height / 1000,
                 "hMSL_m": hmsl / 1000, "hAcc_m": hacc / 1000, "vAcc_m": vacc / 1000, "velN": veln / 1000,
                 "velE": vele / 1000, "velD": veld / 1000, "gSpeed_kmh": round(gspeed * 0.0036, 2),
                 "headMot": headmot * 1e-5, "pDOP": pdop * 0.01}
            st["utc"] = f"{hh:02d}:{mm:02d}:{ss:02d}"
            st["date"] = f"{day:02d}.{mon:02d}.{year}"
            st["fix_type"] = {0: 1, 1: 1, 2: 2, 3: 3, 4: 3, 5: 1}.get(fixt, 1)
            st["fix_q"] = 1 if ok_fix and fixt in (2, 3, 4) else 0
            if flags & 0xC0:     # carrSoln
                st["fix_q"] = 5 if (flags >> 6) & 3 == 1 else 4
            st["used"] = numsv
            st["pdop"] = f["pDOP"]
            st["h_acc"], st["v_acc"] = f["hAcc_m"], f["vAcc_m"]
            st["speed_kmh"] = f["gSpeed_kmh"]
            st["course"] = round(f["headMot"], 1)
            if ok_fix:
                self._pos(ts, f["lat"], f["lon"], f["hMSL_m"])
            summary = (_TF('{0}  {1}{2}  SV {3}  {4}  {5:.1f} м  ±{6:.1f} м  {7} км/год', f['time'], UBX_FIX.get(fixt, fixt), '' if ok_fix else _T(' (не OK)'), numsv, self._fmt_pos(f['lat'], f['lon']), f['hMSL_m'], f['hAcc_m'], f['gSpeed_kmh']))
        elif (cls, mid) == (0x01, 0x35) and len(pl) >= 8:
            n = pl[5]
            sats = []
            used_now = set()
            for k in range(n):
                o = 8 + 12 * k
                if o + 12 > len(pl):
                    break
                gid, svid, cno, elev = pl[o], pl[o + 1], pl[o + 2], struct.unpack_from("<b", pl, o + 3)[0]
                azim = struct.unpack_from("<h", pl, o + 4)[0]
                flg = struct.unpack_from("<I", pl, o + 8)[0]
                const = UBX_GNSS.get(gid, str(gid))
                used = bool(flg & 0x08)
                st["sats"][(const, svid)] = {"const": const, "prn": svid, "elev": elev, "az": azim, "snr": cno or None, "ts": ts}
                if used:
                    used_now.add((const, svid))
                sats.append((const, svid, cno, elev, azim, used))
            st["used_ids"] = used_now
            st["_ubx_sat"] = ts
            st["in_view"] = n
            f = {"numSvs": n, "sats": sats}
            summary = _TF('супутників: {0}, використано: {1}', n, len(used_now))
        elif (cls, mid) == (0x01, 0x02) and len(pl) >= 28:
            itow, lon, lat, h, hmsl, hacc, vacc = struct.unpack_from("<IiiiiII", pl)
            f = {"lat": lat * 1e-7, "lon": lon * 1e-7, "height_m": h / 1000, "hMSL_m": hmsl / 1000,
                 "hAcc_m": hacc / 1000, "vAcc_m": vacc / 1000}
            st["h_acc"], st["v_acc"] = f["hAcc_m"], f["vAcc_m"]
            summary = _TF('{0}  {1:.1f} м  ±{2:.1f} м', self._fmt_pos(f['lat'], f['lon']), f['hMSL_m'], f['hAcc_m'])
        elif (cls, mid) == (0x01, 0x03) and len(pl) >= 16:
            itow, gpsfix, flags, fixstat, flags2, ttff, msss = struct.unpack_from("<IBBBBII", pl)
            f = {"gpsFix": UBX_FIX.get(gpsfix, gpsfix), "gpsFixOk": bool(flags & 1), "ttff_s": ttff / 1000,
                 "uptime_s": msss / 1000}
            st["ttff"] = f["ttff_s"] if ttff else st["ttff"]
            summary = _TF('fix {0}  TTFF {1:.1f} с  від старту {2:.0f} с', f['gpsFix'], f['ttff_s'], f['uptime_s'])
        elif (cls, mid) == (0x01, 0x12) and len(pl) >= 36:
            itow, vn, ve, vd, spd, gspd, head, sacc, cacc = struct.unpack_from("<IiiiIIiII", pl)
            f = {"velN": vn / 100, "velE": ve / 100, "velD": vd / 100, "gSpeed_kmh": gspd * 0.036, "heading": head * 1e-5}
            summary = _TF('{0:.1f} км/год  курс {1:.1f}°', f['gSpeed_kmh'], f['heading'])
        elif (cls, mid) == (0x01, 0x04) and len(pl) >= 18:
            itow, g, p, t, v, h, n, e = struct.unpack_from("<IHHHHHHH", pl)
            f = {"gDOP": g / 100, "pDOP": p / 100, "tDOP": t / 100, "vDOP": v / 100, "hDOP": h / 100}
            st["pdop"], st["vdop"], st["hdop"] = f["pDOP"], f["vDOP"], f["hDOP"]
            summary = "  ".join(f"{k} {v:.2f}" for k, v in f.items())
        elif (cls, mid) == (0x0A, 0x04) and len(pl) >= 40:
            sw = pl[:30].split(b"\0")[0].decode("ascii", "replace")
            hw = pl[30:40].split(b"\0")[0].decode("ascii", "replace")
            ext = [pl[o:o + 30].split(b"\0")[0].decode("ascii", "replace") for o in range(40, len(pl), 30)]
            f = {"sw": sw, "hw": hw, "ext": ext}
            st["ubx_ver"] = f"{sw} / HW {hw}" + (f" / {'; '.join(x for x in ext if x)}" if ext else "")
            summary = st["ubx_ver"]
        elif cls == 0x05 and len(pl) >= 2:
            f = {"cls": pl[0], "id": pl[1], "msg": UBX_NAMES.get((pl[0], pl[1]), f"{pl[0]:02X}-{pl[1]:02X}")}
            summary = f"{_T('підтверджено') if mid == 1 else _T('ВІДХИЛЕНО')}: {f['msg']}"
        self._update_fix_text()
        return Msg(ts, name, summary, f, frame, src="UBX")

    # =============================== стан ===============================
    def _pos(self, ts, lat, lon, alt):
        st = self.state
        if lat is None or lon is None:
            return
        st["lat"], st["lon"] = lat, lon
        if alt is not None:
            st["alt"] = alt
        if st["last_fix_ts"] is None and st["ttff"] is None:
            st["ttff"] = ts - self._started
        st["last_fix_ts"] = ts
        tr = st["track"]
        if not tr or abs(tr[-1][1] - lat) > 1e-7 or abs(tr[-1][2] - lon) > 1e-7 or ts - tr[-1][0] > 5:
            tr.append((ts, lat, lon, st["alt"]))

    def _update_fix_text(self):
        st = self.state
        q, t = st["fix_q"], st["fix_type"]
        if q is None and t is None:
            st["fix_text"] = "—"
        elif not q and (t in (None, 1)):
            st["fix_text"] = _T("Немає фіксу")
        else:
            dim = {2: "2D", 3: "3D"}.get(t, "")
            qual = FIX_QUALITY.get(q, "") if q and q != 1 else ""
            st["fix_text"] = " ".join(x for x in (dim or _T("Фікс"), qual) if x)

    @staticmethod
    def _fmt_pos(lat, lon):
        if lat is None or lon is None:
            return "—"
        return f"{lat:.6f}, {lon:.6f}"

    def visible_sats(self, now=None):
        now = now or time.time()
        st = self.state
        out = []
        for key, s in list(st["sats"].items()):
            if now - s["ts"] > 12:
                del st["sats"][key]
                continue
            used = key in st["used_ids"]
            if not used and isinstance(key[1], int):
                # GSA у старих модулях дає «GN» або «GP» для всіх: шукаємо PRN серед усіх використаних
                used = any(u[1] == key[1] for u in st["used_ids"]) and s["const"] in ("GPS", "GNSS")
            out.append(dict(s, used=used))
        # «використані» зі старих GSA забуваємо, якщо давно не підтверджувались
        ut = st.get("_used_ts", {})
        for k, t in list(ut.items()):
            if now - t > 10:
                st["used_ids"].discard(k)
                del ut[k]
        return out

    # =============================== команди ===============================
    @staticmethod
    def commands():
        """(назва, байти, підказка) — команди для u-blox."""
        def cfg_msg(c, i, rate=1):
            return ubx_frame(0x06, 0x01, bytes([c, i, rate]))
        return [
            (_T("Запитати версію (MON-VER)"), ubx_frame(0x0A, 0x04), _T("u-blox відповість версією прошивки й модулем")),
            (_T("Увімкнути NAV-PVT + NAV-SAT"), cfg_msg(0x01, 0x07) + cfg_msg(0x01, 0x35),
             _T("CFG-MSG: позиція/швидкість/точність і детальні супутники (u-blox M8 і новіші)")),
            (_T("Частота 5 Гц (CFG-RATE)"), ubx_frame(0x06, 0x08, struct.pack("<HHH", 200, 1, 1)),
             _T("Оновлення 5 разів за секунду (не всі модулі підтримують)")),
            (_T("Частота 1 Гц (CFG-RATE)"), ubx_frame(0x06, 0x08, struct.pack("<HHH", 1000, 1, 1)), ""),
            (_T("Гарячий рестарт (CFG-RST)"), ubx_frame(0x06, 0x04, struct.pack("<HBB", 0x0000, 0x02, 0)),
             _T("Перезапуск приймача зі збереженням альманаху/ефемерид")),
            (_T("Холодний старт (CFG-RST)"), ubx_frame(0x06, 0x04, struct.pack("<HBB", 0xFFFF, 0x02, 0)),
             _T("Стерти всі навігаційні дані — пошук з нуля (перевірка TTFF)")),
        ]
