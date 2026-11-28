"""Протоколи радіокерування: CRSF (TBS Crossfire / ExpressLRS), SBUS (Futaba/FrSky), iBUS (FlySky)."""
from core.i18n import _T, _TF
import struct
import time

from .base import Decoder, Msg, crc8_dvb_s2, to_us, unpack11

CRSF_ADDR = {0x00: "broadcast", 0x10: "USB", 0x80: "TBS Core PNP", 0xC0: "Current sensor", 0xC2: "GPS",
             0xC4: "TBS Blackbox", 0xC8: _T("Політний контролер"), 0xCA: "Reserved", 0xCC: "Race tag",
             0xEA: _T("Пульт (handset)"), 0xEC: _T("Приймач (RX)"), 0xEE: _T("Передавач (TX-модуль)")}
CRSF_TYPES = {0x02: "GPS", 0x07: "VARIO", 0x08: "BATTERY", 0x09: "BARO_ALT", 0x0B: "HEARTBEAT", 0x10: "OPENTX_SYNC",
              0x14: "LINK_STATISTICS", 0x16: "RC_CHANNELS", 0x17: "RC_SUBSET", 0x1C: "LINK_RX_ID", 0x1D: "LINK_TX_ID",
              0x1E: "ATTITUDE", 0x21: "FLIGHT_MODE", 0x28: "PING_DEVICES", 0x29: "DEVICE_INFO",
              0x2B: "PARAM_ENTRY", 0x2C: "PARAM_READ", 0x2D: "PARAM_WRITE", 0x32: "COMMAND", 0x3A: "RADIO_ID",
              0x7A: "MSP_REQ", 0x7B: "MSP_RESP", 0x7F: "ARDUPILOT_RESP", 0x80: "CUSTOM_TELEM"}
CRSF_SYNC = (0xC8, 0xEA, 0xEC, 0xEE)
TX_POWER = [0, 10, 25, 100, 500, 1000, 2000, 250, 50]
RF_MODE_CRSF = {0: _T("4 Гц"), 1: _T("50 Гц"), 2: _T("150 Гц")}


def crsf_frame(ftype, payload, addr=0xC8):
    body = bytes([ftype]) + payload
    return bytes([addr, len(body) + 1]) + body + bytes([crc8_dvb_s2(body)])


class _RcBase(Decoder):
    view = "rc"
    n_channels = 16

    def reset(self):
        super().reset()
        self.state = {"channels": [], "ch_ts": None, "link": None, "battery": None, "gps": None, "attitude": None,
                      "mode": None, "vario": None, "baro": None, "flags": {}, "devices": {}, "rc_frames": [],
                      "lost_frames": 0, "failsafe": False, "proto": self.title}

    def _rc(self, ts, chans):
        st = self.state
        st["channels"] = chans
        st["ch_ts"] = ts
        rf = st["rc_frames"]
        rf.append(ts)
        if len(rf) > 100:
            del rf[:50]

    def rc_rate(self):
        rf = [t for t in self.state["rc_frames"] if time.time() - t < 2]
        if len(rf) < 2:
            return 0.0
        return (len(rf) - 1) / max(rf[-1] - rf[0], 1e-3)


class CrsfDecoder(_RcBase):
    key = "crsf"
    title = "CRSF (Crossfire / ExpressLRS)"
    hint = (_T("Між приймачем ELRS/Crossfire і польотником: 420000 8N1 (у деяких ELRS — до 5.25 Мбод, див. «Serial "
            "baud» у налаштуваннях приймача). Підключіть TX приймача → RX адаптера. Між пультом і TX-модулем — 400000 "
            "(напівдуплекс, інвертований)."))
    port = {"baud": 420000, "parity": "N", "stop": 1}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while len(buf) >= 4:
            if buf[0] not in CRSF_SYNC:
                # шукаємо найближчий синхробайт
                idx = min([i for i in (buf.find(bytes([s]), 1) for s in CRSF_SYNC) if i > 0] or [len(buf)])
                self.skipped += idx
                del buf[:idx]
                continue
            ln = buf[1]
            if ln < 2 or ln > 62:
                self.skipped += 1
                del buf[:1]
                continue
            if len(buf) < ln + 2:
                break
            frame = bytes(buf[:ln + 2])
            if crc8_dvb_s2(frame[2:-1]) != frame[-1]:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:ln + 2]
            out.append(self.account(self._decode(frame, ts)))
        return out

    def _decode(self, frame, ts):
        addr, ftype, pl = frame[0], frame[2], frame[3:-1]
        name = CRSF_TYPES.get(ftype, f"0x{ftype:02X}")
        st = self.state
        f, s = {"addr": CRSF_ADDR.get(addr, hex(addr))}, ""
        ext = ftype >= 0x28 and len(pl) >= 2
        if ext:
            f["dest"], f["origin"] = CRSF_ADDR.get(pl[0], hex(pl[0])), CRSF_ADDR.get(pl[1], hex(pl[1]))
            pl = pl[2:]
        if ftype == 0x16 and len(pl) >= 22:
            raw = unpack11(pl)
            us = [to_us(v) for v in raw]
            self._rc(ts, us)
            f.update({f"ch{i + 1}": v for i, v in enumerate(us)})
            s = " ".join(str(v) for v in us[:8]) + " …"
        elif ftype == 0x14 and len(pl) >= 10:
            r1, r2, lq, snr, ant, mode, pwr, drssi, dlq, dsnr = struct.unpack("<BBBbBBBBBb", pl[:10])
            link = {"rssi1": -r1, "rssi2": -r2, "lq": lq, "snr": snr, "antenna": ant + 1, "rf_mode": mode,
                    "tx_power": TX_POWER[pwr] if pwr < len(TX_POWER) else pwr, "d_rssi": -drssi, "d_lq": dlq,
                    "d_snr": dsnr, "ts": ts}
            st["link"] = link
            f.update(link)
            s = (_TF('RSSI {0}/{1} dBm  LQ {2}%  SNR {3} дБ  ант. {4}  режим {5}  {6} мВт  ↓RSSI {7}  ↓LQ {8}%', link['rssi1'], link['rssi2'], lq, snr, ant + 1, mode, link['tx_power'], link['d_rssi'], dlq))
        elif ftype == 0x08 and len(pl) >= 8:
            v, a = struct.unpack(">HH", pl[:4])
            cap = int.from_bytes(pl[4:7], "big")
            bat = {"voltage": v / 10, "current": a / 10, "mah": cap, "remaining": pl[7], "ts": ts}
            st["battery"] = bat
            f.update(bat)
            s = _TF('{0:.1f} В  {1:.1f} А  {2} мА·год  {3}%', bat['voltage'], bat['current'], cap, pl[7])
        elif ftype == 0x02 and len(pl) >= 15:
            lat, lon, gs, hd, alt, sats = struct.unpack(">iiHHHB", pl[:15])
            gps = {"lat": lat / 1e7, "lon": lon / 1e7, "speed_kmh": gs / 10, "heading": hd / 100, "alt": alt - 1000,
                   "sats": sats, "ts": ts}
            st["gps"] = gps
            f.update(gps)
            s = _TF('{0:.6f}, {1:.6f}  {2} м  {3} км/год  {4} супутн.', gps['lat'], gps['lon'], gps['alt'], gps['speed_kmh'], sats)
        elif ftype == 0x1E and len(pl) >= 6:
            p, r, y = struct.unpack(">hhh", pl[:6])
            import math
            att = {"pitch": math.degrees(p / 10000), "roll": math.degrees(r / 10000), "yaw": math.degrees(y / 10000), "ts": ts}
            st["attitude"] = att
            f.update({k: round(v, 1) if k != "ts" else v for k, v in att.items()})
            s = _TF('крен {0:.1f}°  тангаж {1:.1f}°  рискання {2:.1f}°', att['roll'], att['pitch'], att['yaw'])
        elif ftype == 0x21:
            mode = pl.split(b"\0")[0].decode("ascii", "replace")
            st["mode"] = mode
            f["mode"] = mode
            s = mode
        elif ftype == 0x07 and len(pl) >= 2:
            vs = struct.unpack(">h", pl[:2])[0] / 100
            st["vario"] = vs
            f["vspeed"] = vs
            s = _TF('{0:+.2f} м/с', vs)
        elif ftype == 0x09 and len(pl) >= 2:
            v = struct.unpack(">H", pl[:2])[0]
            alt = (v & 0x7FFF) if v & 0x8000 else (v - 10000) / 10
            st["baro"] = alt
            f["alt"] = alt
            s = _TF('висота {0:.1f} м', alt)
        elif ftype == 0x29 and pl:
            name_b, _, rest = pl.partition(b"\0")
            dev = {"name": name_b.decode("ascii", "replace")}
            if len(rest) >= 14:
                dev["serial"] = rest[0:4].hex()
                dev["hw"] = rest[4:8].hex()
                sw = rest[8:12]
                dev["sw"] = f"{sw[1]}.{sw[2]}.{sw[3]}"
                dev["params"] = rest[12]
            st["devices"][f.get("origin", "?")] = dev
            f.update(dev)
            s = f"{f.get('origin')}: {dev['name']}" + (_TF('  ПЗ {0}', dev.get('sw')) if dev.get("sw") else "")
        elif ftype == 0x0B and len(pl) >= 2:
            s = f"origin {CRSF_ADDR.get(pl[1], hex(pl[1]))}"
        else:
            s = pl.hex(" ")
            f["payload"] = s
        return Msg(ts, name, s, f, frame, src=f["addr"])

    @staticmethod
    def commands():
        ping = crsf_frame(0x28, bytes([0x00, 0xEA]), addr=0xC8)
        return [(_T("Пінг пристроїв (DEVICE_PING)"), ping,
                 _T("Пристрої CRSF на шині відповідають DEVICE_INFO (ім'я, версія ПЗ). Потрібен двобічний зв'язок."))]


class SbusDecoder(_RcBase):
    key = "sbus"
    title = "SBUS (Futaba / FrSky)"
    hint = (_T("100000 бод, 8E2, ІНВЕРТОВАНИЙ сигнал. Звичайні USB-UART (CH340, CP2102) інверсію не вміють: потрібен "
            "інвертор на транзисторі / 74HC14 або FTDI з увімкненою інверсією RXD (FT_Prog). Деякі приймачі мають "
            "«uninverted SBUS» пад."))
    port = {"baud": 100000, "parity": "E", "stop": 2}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while len(buf) >= 25:
            if buf[0] != 0x0F:
                i = buf.find(b"\x0f", 1)
                i = len(buf) if i < 0 else i
                self.skipped += i
                del buf[:i]
                continue
            end = buf[24]
            if end not in (0x00, 0x04, 0x14, 0x24, 0x34):
                self.bad += 1
                del buf[:1]
                continue
            frame = bytes(buf[:25])
            del buf[:25]
            raw = unpack11(frame[1:23])
            flags = frame[23]
            us = [to_us(v) for v in raw] + [2000 if flags & 1 else 1000, 2000 if flags & 2 else 1000]
            self._rc(ts, us)
            lost, fs = bool(flags & 4), bool(flags & 8)
            st = self.state
            st["flags"] = {"ch17": bool(flags & 1), "ch18": bool(flags & 2), "frame_lost": lost, "failsafe": fs}
            st["failsafe"] = fs
            if lost:
                st["lost_frames"] += 1
            f = {f"ch{i + 1}": v for i, v in enumerate(us)}
            f.update(st["flags"])
            s = " ".join(str(v) for v in us[:8]) + " …" + ("  FAILSAFE" if fs else "") + (_T("  кадр втрачено") if lost else "")
            out.append(self.account(Msg(ts, "SBUS", s, f, frame)))
        return out


class IbusDecoder(_RcBase):
    key = "ibus"
    title = "iBUS (FlySky)"
    hint = _T("FlySky iBUS (FS-iA6B, FS-iA10B…): 115200 8N1, неінвертований. Порт «SERVO/iBUS» приймача → RX адаптера.")
    port = {"baud": 115200, "parity": "N", "stop": 1}
    n_channels = 14

    def _parse(self, ts):
        out = []
        buf = self.buf
        while len(buf) >= 32:
            if buf[0] != 0x20 or buf[1] != 0x40:
                i = buf.find(b"\x20\x40", 1)
                i = len(buf) - 1 if i < 0 else i
                self.skipped += i
                del buf[:i]
                continue
            frame = bytes(buf[:32])
            chk = struct.unpack_from("<H", frame, 30)[0]
            if (0xFFFF - sum(frame[:30])) & 0xFFFF != chk:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:32]
            vals = list(struct.unpack_from("<14H", frame, 2))
            chans = [v & 0x0FFF for v in vals]
            self._rc(ts, chans)
            f = {f"ch{i + 1}": v for i, v in enumerate(chans)}
            out.append(self.account(Msg(ts, "iBUS", " ".join(str(v) for v in chans[:8]) + " …", f, frame)))
        return out
