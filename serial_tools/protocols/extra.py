"""Ще протоколи для Serial-монітора (усі показуються в універсальній панелі «поле — значення»):

• rosserial — Arduino/STM32 ↔ ROS (теми, типи, журнал rosout, синхронізація часу);
• Dynamixel Protocol 2.0 — сервоприводи ROBOTIS (XL/XM/XH): інструкції, статуси, позиції, температура;
• Modbus ASCII — «:…LRC\\r\\n», адреса, функція, дані, перевірка LRC;
• JSON Lines — кожен рядок JSON-об'єкт → вкладені поля «a.b[0]»;
• MIDI — ноти, контролери, pitch bend, SysEx, темп за MIDI Clock;
• TFmini / TF-Luna / TF02 (Benewake) — лідари: відстань, сила сигналу, температура;
• PMS5003 / PMS7003 (Plantower) — пил PM1.0 / PM2.5 / PM10, кількість частинок;
• RTCM 3 — поправки RTK GNSS: типи повідомлень, позиція базової станції;
• AT-команди — модеми GSM/LTE/NB-IoT, ESP-AT: команди, відповіді, рівень сигналу, реєстрація в мережі."""
import json
import math
import re
import struct
import time

from core.i18n import _T, _TF

from .. import crc as crcmod
from .base import Decoder, Msg

_CRC16_DXL = crcmod.BY_NAME["CRC-16/BUYPASS (UMTS)"]
_CRC24Q = crcmod.BY_NAME["CRC-24/LTE-A (CRC-24Q)"]


def crc16_dxl(data):
    return crcmod.crc_compute(_CRC16_DXL, data)


def crc24q(data):
    return crcmod.crc_compute(_CRC24Q, data)


class _Generic(Decoder):
    view = "generic"
    commands = []                 # [(назва, байти)] — кнопки в панелі


# ================================ rosserial ================================
ROSSERIAL_SYS = {0: "PUBLISHER", 1: "SUBSCRIBER", 2: "SERVICE_SERVER", 4: "SERVICE_CLIENT", 6: "PARAMETER_REQUEST",
                 7: "LOG", 10: "TIME", 11: "TX_STOP"}
ROS_LOG = {0: "DEBUG", 1: "INFO", 2: "WARN", 3: "ERROR", 4: "FATAL"}
# прості типи повідомлень, які можна показати значеннями
ROS_SIMPLE = {"std_msgs/Float32": "<f", "std_msgs/Float64": "<d", "std_msgs/Int8": "<b", "std_msgs/UInt8": "<B",
              "std_msgs/Int16": "<h", "std_msgs/UInt16": "<H", "std_msgs/Int32": "<i", "std_msgs/UInt32": "<I",
              "std_msgs/Int64": "<q", "std_msgs/UInt64": "<Q", "std_msgs/Bool": "<?", "std_msgs/Char": "<B",
              "std_msgs/Byte": "<b"}
ROS_VECTOR = {"geometry_msgs/Vector3": ("x", "y", "z"), "geometry_msgs/Point": ("x", "y", "z"),
              "geometry_msgs/Quaternion": ("x", "y", "z", "w"),
              "geometry_msgs/Twist": ("linear.x", "linear.y", "linear.z", "angular.x", "angular.y", "angular.z")}


def rosserial_frame(topic_id, data, ver=0xFE):
    ln = len(data)
    lc = 255 - ((ln & 0xFF) + (ln >> 8)) % 256
    body = struct.pack("<H", topic_id) + data
    return bytes([0xFF, ver]) + struct.pack("<H", ln) + bytes([lc]) + body + bytes([255 - sum(body) % 256])


def rosserial_time(t=None):
    t = time.time() if t is None else t
    return rosserial_frame(10, struct.pack("<II", int(t), int((t % 1) * 1e9)))


def _ros_str(b, off):
    n = struct.unpack_from("<I", b, off)[0]
    return b[off + 4:off + 4 + n].decode("utf-8", "replace"), off + 4 + n


def ros_string(s):
    b = s.encode()
    return struct.pack("<I", len(b)) + b


def topic_info(topic_id, name, mtype, md5="*", buf=512):
    return struct.pack("<H", topic_id) + ros_string(name) + ros_string(mtype) + ros_string(md5) + struct.pack("<i", buf)


class RosserialDecoder(_Generic):
    key = "rosserial"
    title = "rosserial (ROS ↔ Arduino / STM32)"
    hint = _T("Плата з rosserial_arduino / rosserial_stm32: 57600 8N1 (типово). Монітор показує узгодження тем "
              "(TopicInfo), журнал loginfo/logwarn, синхронізацію часу і значення простих типів (std_msgs, Twist, "
              "Vector3). Кнопка «Запит тем» робить те саме, що rosserial_python на старті.")
    port = {"baud": 57600, "parity": "N", "stop": 1}
    commands = [(_T("📋 Запит тем"), rosserial_frame(0, b"")), (_T("⏱ Надіслати час"), lambda: rosserial_time())]

    def reset(self):
        super().reset()
        self.topics = {}            # id → (назва, тип)

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(b"\xff")
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 8:
                break
            ver = buf[1]
            if ver not in (0xFE, 0xFF, 0xFD):
                self.skipped += 1
                del buf[:1]
                continue
            ln = buf[2] | (buf[3] << 8)
            if (buf[2] + buf[3] + buf[4]) % 256 != 255 or ln > 4096:
                self.skipped += 1
                del buf[:1]
                continue
            total = 8 + ln
            if len(buf) < total:
                break
            fr = bytes(buf[:total])
            body = fr[5:-1]
            if (sum(body) + fr[-1]) % 256 != 255:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            out.append(self.account(self._decode(ts, fr, body[0] | (body[1] << 8), body[2:])))
        return out

    def _decode(self, ts, fr, tid, data):
        if tid in (0, 1, 2, 4) and data:
            try:
                t2 = struct.unpack_from("<H", data, 0)[0]
                name, off = _ros_str(data, 2)
                mtype, off = _ros_str(data, off)
                self.topics[t2] = (name, mtype)
                role = {0: _T("публікує"), 1: _T("підписана на")}.get(tid, ROSSERIAL_SYS[tid].lower())
                self.put(f"topic.{t2}", f"{name} [{mtype}]", ts=ts)
                return Msg(ts, "TOPIC_INFO", _TF("плата {0} {1} [{2}] (id {3})", role, name, mtype, t2),
                           {"id": t2, "name": name, "type": mtype}, fr)
            except (struct.error, IndexError):
                pass
        if tid == 0 and not data:
            return Msg(ts, "REQUEST_TOPICS", _T("запит списку тем"), {}, fr)
        if tid == 7 and data:
            try:
                lvl = ROS_LOG.get(data[0], str(data[0]))
                text, _ = _ros_str(data, 1)
                self.put("log.last", f"[{lvl}] {text}", ts=ts)
                self.put(f"log.{lvl}", self.state.get("values", {}).get(f"log.{lvl}", {}).get("v", 0) + 1, ts=ts)
                return Msg(ts, "LOG", f"[{lvl}] {text}", {"level": lvl, "msg": text}, fr, ok=lvl not in ("ERROR", "FATAL"))
            except (struct.error, IndexError):
                pass
        if tid == 10:
            if len(data) >= 8:
                sec, nsec = struct.unpack_from("<II", data, 0)
                self.put("time.sec", sec + nsec / 1e9, "s", ts)
                return Msg(ts, "TIME", f"{sec}.{nsec:09d}", {"sec": sec, "nsec": nsec}, fr)
            return Msg(ts, "TIME_REQUEST", _T("плата просить час"), {}, fr)
        if tid == 11:
            return Msg(ts, "TX_STOP", _T("хост зупинив обмін"), {}, fr)
        name, mtype = self.topics.get(tid, (f"#{tid}", ""))
        fields = self._values(name, mtype, data, ts)
        s = "  ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}" for k, v in fields.items())
        return Msg(ts, name, s or data[:24].hex(" ").upper(), fields, fr)

    def _values(self, name, mtype, data, ts):
        out = {}
        try:
            if mtype in ROS_SIMPLE:
                out["data"] = struct.unpack_from(ROS_SIMPLE[mtype], data, 0)[0]
            elif mtype == "std_msgs/String":
                out["data"], _ = _ros_str(data, 0)
            elif mtype in ROS_VECTOR:
                keys = ROS_VECTOR[mtype]
                for k, v in zip(keys, struct.unpack_from("<" + "d" * len(keys), data, 0)):
                    out[k] = v
        except (struct.error, IndexError):
            return {}
        for k, v in out.items():
            self.put(f"{name}.{k}", v, ts=ts)
        return out


# ================================ Dynamixel 2.0 ================================
DXL_INST = {0x01: "PING", 0x02: "READ", 0x03: "WRITE", 0x04: "REG_WRITE", 0x05: "ACTION", 0x06: "FACTORY_RESET",
            0x08: "REBOOT", 0x10: "CLEAR", 0x20: "BACKUP", 0x55: "STATUS", 0x82: "SYNC_READ", 0x83: "SYNC_WRITE",
            0x8A: "FAST_SYNC_READ", 0x92: "BULK_READ", 0x93: "BULK_WRITE", 0x9A: "FAST_BULK_READ"}
DXL_ERR = {1: "Result Fail", 2: "Instruction Error", 3: "CRC Error", 4: "Data Range Error", 5: "Data Length Error",
           6: "Data Limit Error", 7: "Access Error"}
# таблиця керування X-серії (XL430, XM430, XC330…): адреса → (назва, розмір, знак, масштаб, од.)
DXL_TABLE = {0: ("model", 2, False, 1, ""), 6: ("firmware", 1, False, 1, ""), 7: ("id", 1, False, 1, ""),
             8: ("baud", 1, False, 1, ""), 11: ("operating_mode", 1, False, 1, ""),
             64: ("torque_enable", 1, False, 1, ""), 65: ("led", 1, False, 1, ""),
             70: ("hw_error", 1, False, 1, ""), 102: ("goal_pwm", 2, True, 1, ""),
             104: ("goal_velocity", 4, True, 0.229, "rpm"), 116: ("goal_position", 4, True, 0.088, "°"),
             122: ("moving", 1, False, 1, ""), 124: ("present_pwm", 2, True, 1, ""),
             126: ("present_current", 2, True, 2.69, "mA"), 128: ("present_velocity", 4, True, 0.229, "rpm"),
             132: ("present_position", 4, True, 0.088, "°"), 144: ("present_voltage", 2, False, 0.1, "V"),
             146: ("present_temperature", 1, False, 1, "°C")}
DXL_HDR = b"\xff\xff\xfd\x00"


def dxl_stuff(body):
    return body.replace(b"\xff\xff\xfd", b"\xff\xff\xfd\xfd")


def dxl_unstuff(body):
    return body.replace(b"\xff\xff\xfd\xfd", b"\xff\xff\xfd")


def dxl_packet(dev_id, inst, params=b"", err=None):
    """Пакет Dynamixel 2.0 (з байтстафінгом і CRC). Для статусу передайте inst=0x55 і err."""
    payload = bytes([inst]) + (bytes([err]) if err is not None else b"") + dxl_stuff(params)
    body = DXL_HDR + bytes([dev_id]) + struct.pack("<H", len(payload) + 2) + payload
    return body + struct.pack("<H", crc16_dxl(body))


def dxl_values(addr, data):
    """Розібрати шматок таблиці керування з адреси addr → {назва: (значення, од.)}."""
    out = {}
    for a, (name, size, signed, scale, unit) in DXL_TABLE.items():
        o = a - addr
        if 0 <= o and o + size <= len(data):
            v = int.from_bytes(data[o:o + size], "little", signed=signed)
            out[name] = (round(v * scale, 3) if scale != 1 else v, unit)
    return out


class Dynamixel2Decoder(_Generic):
    key = "dxl2"
    title = "Dynamixel Protocol 2.0 (ROBOTIS)"
    hint = _T("Шина сервоприводів ROBOTIS (U2D2, OpenRB, OpenCR): напівдуплекс, типово 57600 (XL430) або "
              "1 Мбод. Видно інструкції контролера (READ/WRITE/SYNC) і статуси сервоприводів; значення з таблиці "
              "керування X-серії (позиція, швидкість, струм, напруга, температура) підписуються автоматично.")
    port = {"baud": 57600, "parity": "N", "stop": 1}
    commands = [(_T("📡 Ping усіх"), dxl_packet(0xFE, 0x01)),
                (_T("📍 Позиція ID1"), dxl_packet(1, 0x02, struct.pack("<HH", 132, 4))),
                (_T("🌡 Напруга+темп. ID1"), dxl_packet(1, 0x02, struct.pack("<HH", 144, 3)))]

    def reset(self):
        super().reset()
        self.pending_read = {}       # id → (адреса, довжина)

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(DXL_HDR)
            if i < 0:
                keep = 3
                if len(buf) > keep:
                    self.skipped += len(buf) - keep
                    del buf[:len(buf) - keep]
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 7:
                break
            ln = buf[5] | (buf[6] << 8)
            if ln < 3 or ln > 1024:
                self.skipped += 1
                del buf[:1]
                continue
            total = 7 + ln
            if len(buf) < total:
                break
            fr = bytes(buf[:total])
            if crc16_dxl(fr[:-2]) != struct.unpack("<H", fr[-2:])[0]:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            out.append(self.account(self._decode(ts, fr)))
        return out

    def _decode(self, ts, fr):
        dev, inst = fr[4], fr[7]
        name = DXL_INST.get(inst, f"0x{inst:02X}")
        who = _T("усі") if dev == 0xFE else f"ID{dev}"
        if inst == 0x55:
            err = fr[8]
            params = dxl_unstuff(fr[9:-2])
            f = {"id": dev, "error": err & 0x7F, "alert": bool(err & 0x80)}
            s = f"ID{dev}"
            if err & 0x7F:
                s += f" ⚠ {DXL_ERR.get(err & 0x7F, err)}"
            if err & 0x80:
                s += _T(" ⚠ апаратна тривога")
            rq = self.pending_read.pop(dev, None)
            if rq and params:
                vals = dxl_values(rq[0], params)
                for k, (v, unit) in vals.items():
                    f[k] = v
                    self.put(f"ID{dev}.{k}", v, unit, ts)
                s += "  " + "  ".join(f"{k}={v}" for k, (v, _u) in vals.items()) if vals else f"  @{rq[0]}: {params.hex(' ')}"
            elif len(params) == 3 and not rq:
                model, fw = struct.unpack("<HB", params)
                f.update(model=model, firmware=fw)
                s += _TF("  модель {0}, прошивка v{1}", model, fw)
                self.put(f"ID{dev}.model", model, ts=ts)
            self.put(f"ID{dev}.status", "OK" if not err else DXL_ERR.get(err & 0x7F, f"0x{err:02X}"), ts=ts)
            return Msg(ts, "STATUS", s, f, fr, ok=not (err & 0x7F))
        params = dxl_unstuff(fr[8:-2])
        f = {"id": dev}
        s = f"→ {who}"
        if inst == 0x02 and len(params) >= 4:
            addr, n = struct.unpack_from("<HH", params)
            self.pending_read[dev] = (addr, n)
            nm = DXL_TABLE.get(addr, (f"@{addr}",))[0]
            f.update(addr=addr, length=n)
            s += f"  {nm} ({n} B)"
        elif inst in (0x03, 0x04) and len(params) >= 2:
            addr = struct.unpack_from("<H", params)[0]
            vals = dxl_values(addr, params[2:])
            f.update(addr=addr, **{k: v for k, (v, _u) in vals.items()})
            s += "  " + ("  ".join(f"{k}={v}" for k, (v, _u) in vals.items()) or f"@{addr}: {params[2:].hex(' ')}")
        elif inst in (0x82, 0x8A) and len(params) >= 4:
            addr, n = struct.unpack_from("<HH", params)
            ids = list(params[4:])
            for d in ids:
                self.pending_read[d] = (addr, n)
            s += _TF("  {0} ({1} B) з {2}", DXL_TABLE.get(addr, (f"@{addr}",))[0], n, ", ".join(f"ID{d}" for d in ids))
        self.put("last_instruction", f"{name} {who}", ts=ts)
        return Msg(ts, name, s, f, fr)


# ================================ Modbus ASCII ================================
def modbus_ascii_frame(data):
    lrc = (-sum(data)) & 0xFF
    return b":" + (data + bytes([lrc])).hex().upper().encode() + b"\r\n"


class ModbusAsciiDecoder(_Generic):
    key = "modbus_ascii"
    title = "Modbus ASCII"
    hint = _T("Кадри «:АДРЕСА ФУНКЦІЯ ДАНІ LRC\\r\\n» у HEX-тексті. Типово 9600 7E1 або 8N1 (як налаштовано на "
              "пристрої). Перевіряється LRC, розшифровуються функції читання/запису й винятки.")
    port = {"baud": 9600, "parity": "E", "stop": 1, "bits": 7}
    text_based = True

    def _parse(self, ts):
        from .modbus import EXC, FUNCS
        out = []
        buf = self.buf
        while True:
            i = buf.find(b":")
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                break
            if i:
                self.skipped += i
                del buf[:i]
            j = buf.find(b"\n")
            if j < 0:
                if len(buf) > 600:
                    self.skipped += 1
                    del buf[:1]
                    continue
                break
            line = bytes(buf[1:j]).strip()
            raw = bytes(buf[:j + 1])
            del buf[:j + 1]
            try:
                data = bytes.fromhex(line.decode("ascii"))
            except (ValueError, UnicodeDecodeError):
                self.bad += 1
                continue
            if len(data) < 3 or sum(data) & 0xFF:
                self.bad += 1
                continue
            body = data[:-1]
            addr, fc = body[0], body[1]
            f = {"addr": addr, "func": fc & 0x7F}
            if fc & 0x80:
                ex = body[2] if len(body) > 2 else 0
                s = _TF("пристрій {0}: виняток {1} — {2}", addr, ex, EXC.get(ex, "?"))
                out.append(self.account(Msg(ts, "EXCEPTION", s, f, raw, ok=False)))
                continue
            name = FUNCS.get(fc, f"FC{fc}")
            s = f"#{addr} {name}"
            pdu = body[2:]
            if fc in (3, 4) and len(pdu) >= 1 and pdu[0] == len(pdu) - 1:
                regs = [struct.unpack_from(">H", pdu, 1 + 2 * k)[0] for k in range(pdu[0] // 2)]
                f["regs"] = regs
                s += "  " + " ".join(str(r) for r in regs[:16])
                for k, r in enumerate(regs[:32]):
                    self.put(f"#{addr}.reg{k}", r, ts=ts)
                typ = "RESPONSE"
            elif fc in (1, 2, 3, 4, 5, 6) and len(pdu) == 4:
                a, v = struct.unpack(">HH", pdu)
                f.update(start=a, value=v)
                s += f"  @{a} {'n=' if fc <= 4 else '= '}{v}"
                typ = "REQUEST" if fc <= 4 else "WRITE"
                if fc == 6:
                    self.put(f"#{addr}.hr{a}", v, ts=ts)
            else:
                typ = "FRAME"
                s += "  " + pdu.hex(" ").upper()
            out.append(self.account(Msg(ts, typ, s, f, raw)))
        return out


# ================================ JSON Lines ================================
def flatten(obj, prefix="", out=None, depth=0):
    out = {} if out is None else out
    if depth > 6:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten(v, f"{prefix}.{k}" if prefix else str(k), out, depth + 1)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:32]):
            flatten(v, f"{prefix}[{i}]", out, depth + 1)
    else:
        out[prefix or "value"] = obj
    return out


class JsonLinesDecoder(_Generic):
    key = "jsonl"
    title = "JSON Lines (NDJSON)"
    hint = _T("Кожен рядок — JSON-об'єкт: {\"temp\": 21.5, \"imu\": {\"ax\": 0.1}}. Вкладені поля стають «imu.ax», "
              "масиви — «v[0]». Тип повідомлення береться з поля type / msg / topic / event (якщо є). "
              "Числові поля можна вивести на графік.")
    text_based = True

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            j = buf.find(b"\n")
            if j < 0:
                if len(buf) > 65536:
                    self.skipped += len(buf)
                    buf.clear()
                break
            line = bytes(buf[:j]).strip()
            del buf[:j + 1]
            if not line:
                continue
            s = line.decode("utf-8", "replace")
            k = s.find("{")
            if k < 0:
                self.skipped += len(line)
                continue
            try:
                obj = json.loads(s[k:])
            except ValueError:
                self.bad += 1
                continue
            if not isinstance(obj, dict):
                self.skipped += len(line)
                continue
            typ = next((str(obj[x]) for x in ("type", "msg", "topic", "event", "t") if isinstance(obj.get(x), str)), "JSON")
            flat = flatten(obj)
            for key, v in flat.items():
                if isinstance(v, (int, float, str, bool)) or v is None:
                    self.put(key if typ == "JSON" else f"{typ}.{key}", v, ts=ts)
            summ = "  ".join(f"{a}={b:.4g}" if isinstance(b, float) else f"{a}={b}" for a, b in list(flat.items())[:10])
            out.append(self.account(Msg(ts, typ, summ, flat, line)))
        return out


# ================================ MIDI ================================
NOTE = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MIDI_RT = {0xF8: "CLOCK", 0xFA: "START", 0xFB: "CONTINUE", 0xFC: "STOP", 0xFE: "ACTIVE_SENSING", 0xFF: "RESET"}
MIDI_LEN = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}


def note_name(n):
    return f"{NOTE[n % 12]}{n // 12 - 1}"


class MidiDecoder(_Generic):
    key = "midi"
    title = "MIDI (DIN / UART 31250)"
    hint = _T("Класичний MIDI: 31250 бод 8N1 (оптопара на RX). Ноти з назвами, контролери (CC), pitch bend, "
              "program change, SysEx; темп обчислюється з MIDI Clock (24 імпульси на чверть).")
    port = {"baud": 31250, "parity": "N", "stop": 1}

    def reset(self):
        super().reset()
        self.running = None
        self.clock = []
        self.notes_on = set()

    def _parse(self, ts):
        out = []
        buf = self.buf
        while buf:
            b = buf[0]
            if b in MIDI_RT:
                del buf[:1]
                if b == 0xF8:
                    self.clock.append(ts)
                    self.clock = self.clock[-49:]
                    if len(self.clock) >= 25:
                        span = self.clock[-1] - self.clock[-25]
                        if span > 0:
                            self.put("bpm", round(60.0 / span, 1), "BPM", ts)
                    continue           # clock не засмічує журнал
                if b == 0xFE:
                    continue
                out.append(self.account(Msg(ts, MIDI_RT[b], "", {}, bytes([b]))))
                continue
            if b == 0xF0:
                j = buf.find(b"\xf7")
                if j < 0:
                    if len(buf) > 4096:
                        self.skipped += len(buf)
                        buf.clear()
                    break
                fr = bytes(buf[:j + 1])
                del buf[:j + 1]
                out.append(self.account(Msg(ts, "SYSEX", _TF("виробник 0x{0:02X}, {1} Б", fr[1] if len(fr) > 2 else 0,
                                                                 len(fr)), {"len": len(fr)}, fr)))
                continue
            if b & 0x80:
                status = b
                hdr = 1
                if b < 0xF0:
                    self.running = b
            else:
                if self.running is None:
                    self.skipped += 1
                    del buf[:1]
                    continue
                status, hdr = self.running, 0
            if status >= 0xF0:                         # системні загальні (MTC, SPP…) — пропускаємо
                n = {0xF1: 1, 0xF2: 2, 0xF3: 1}.get(status, 0)
                if len(buf) < 1 + n:
                    break
                del buf[:1 + n]
                continue
            n = MIDI_LEN[status & 0xF0]
            if len(buf) < hdr + n:
                break
            d = bytes(buf[hdr:hdr + n])
            if any(x & 0x80 for x in d):
                self.bad += 1
                del buf[:1]
                continue
            fr = bytes([status]) + d
            del buf[:hdr + n]
            out.append(self.account(self._msg(ts, status, d, fr)))
        return out

    def _msg(self, ts, status, d, fr):
        kind, ch = status & 0xF0, (status & 0x0F) + 1
        if kind == 0x90 and d[1] == 0:
            kind = 0x80
        if kind in (0x80, 0x90):
            on = kind == 0x90
            (self.notes_on.add if on else self.notes_on.discard)((ch, d[0]))
            self.put("note", note_name(d[0]), ts=ts)
            if on:
                self.put("velocity", d[1], ts=ts)
            self.put("notes_held", len(self.notes_on), ts=ts)
            return Msg(ts, "NOTE_ON" if on else "NOTE_OFF", f"ch{ch} {note_name(d[0])} ({d[0]}) vel {d[1]}",
                       {"ch": ch, "note": d[0], "velocity": d[1]}, fr)
        if kind == 0xB0:
            self.put(f"ch{ch}.cc{d[0]}", d[1], ts=ts)
            return Msg(ts, "CONTROL", f"ch{ch} CC{d[0]} = {d[1]}", {"ch": ch, "cc": d[0], "value": d[1]}, fr)
        if kind == 0xE0:
            v = (d[0] | (d[1] << 7)) - 8192
            self.put(f"ch{ch}.pitch", v, ts=ts)
            return Msg(ts, "PITCH_BEND", f"ch{ch} {v:+d}", {"ch": ch, "value": v}, fr)
        if kind == 0xC0:
            self.put(f"ch{ch}.program", d[0] + 1, ts=ts)
            return Msg(ts, "PROGRAM", f"ch{ch} → {d[0] + 1}", {"ch": ch, "program": d[0] + 1}, fr)
        if kind == 0xD0:
            return Msg(ts, "AFTERTOUCH", f"ch{ch} {d[0]}", {"ch": ch, "value": d[0]}, fr)
        return Msg(ts, "POLY_AT", f"ch{ch} {note_name(d[0])} {d[1]}", {"ch": ch, "note": d[0], "value": d[1]}, fr)


# ================================ TFmini / TF-Luna ================================
def tfmini_frame(dist_cm, strength, temp_c=None):
    t = int((temp_c + 256) * 8) if temp_c is not None else 0
    body = b"\x59\x59" + struct.pack("<HHH", dist_cm & 0xFFFF, strength & 0xFFFF, t & 0xFFFF)
    return body + bytes([sum(body) & 0xFF])


class TfminiDecoder(_Generic):
    key = "tfmini"
    title = "TFmini / TF-Luna / TF02 (лідар Benewake)"
    hint = _T("Лідари Benewake у режимі UART: 115200 8N1, кадр 9 байт «59 59 …». Відстань (см), сила сигналу "
              "(<100 — ненадійно) і температура (TF-Luna). Частота кадрів — у рядку стану.")
    port = {"baud": 115200, "parity": "N", "stop": 1}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(b"\x59\x59")
            if i < 0:
                if len(buf) > 1:
                    self.skipped += len(buf) - 1
                    del buf[:-1]
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 9:
                break
            fr = bytes(buf[:9])
            if sum(fr[:8]) & 0xFF != fr[8]:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:9]
            dist, strength, temp = struct.unpack_from("<HHH", fr, 2)
            t = temp / 8 - 256 if temp else None
            ok = 100 <= strength < 65535 and dist < 65000
            self.put("distance", dist, "cm", ts)
            self.put("strength", strength, "", ts)
            if t is not None:
                self.put("temperature", round(t, 1), "°C", ts)
            s = f"{dist} cm  {_T('сила')} {strength}" + (f"  {t:.1f} °C" if t is not None else "")
            if not ok:
                s += _T("  ⚠ слабкий сигнал / поза діапазоном")
            out.append(self.account(Msg(ts, "DISTANCE", s, {"distance": dist, "strength": strength, "temp": t}, fr)))
        return out


# ================================ PMS5003 ================================
PMS_FIELDS = ["pm1_cf1", "pm25_cf1", "pm10_cf1", "pm1", "pm25", "pm10", "n03", "n05", "n1", "n25", "n5", "n10"]


def pms_frame(vals):
    data = struct.pack(">" + "H" * 13, *(list(vals) + [0] * (13 - len(vals))))
    body = b"\x42\x4d" + struct.pack(">H", len(data) + 2) + data
    return body + struct.pack(">H", sum(body) & 0xFFFF)


def aqi_level(pm25):
    for lim, name in ((12, _T("добре")), (35.4, _T("помірно")), (55.4, _T("шкідливо для чутливих")),
                      (150.4, _T("шкідливо")), (250.4, _T("дуже шкідливо"))):
        if pm25 <= lim:
            return name
    return _T("небезпечно")


class PmsDecoder(_Generic):
    key = "pms"
    title = "PMS5003 / PMS7003 (Plantower, пил)"
    hint = _T("Датчики пилу Plantower: 9600 8N1, кадр «42 4D», 32 байти. PM1.0 / PM2.5 / PM10 (мкг/м³, атмосферні) і "
              "кількість частинок у 0.1 л повітря. Оцінка якості повітря — за PM2.5.")
    port = {"baud": 9600, "parity": "N", "stop": 1}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(b"\x42\x4d")
            if i < 0:
                if len(buf) > 1:
                    self.skipped += len(buf) - 1
                    del buf[:-1]
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 4:
                break
            ln = (buf[2] << 8) | buf[3]
            if ln < 6 or ln > 64:
                self.skipped += 1
                del buf[:1]
                continue
            total = 4 + ln
            if len(buf) < total:
                break
            fr = bytes(buf[:total])
            if sum(fr[:-2]) & 0xFFFF != struct.unpack(">H", fr[-2:])[0]:
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            n = (ln - 2) // 2
            vals = struct.unpack_from(">" + "H" * n, fr, 4)
            f = dict(zip(PMS_FIELDS, vals))
            units = {k: ("µg/m³" if k.startswith("pm") else "/0.1L") for k in f}
            for k, v in f.items():
                self.put(k, v, units[k], ts)
            lvl = aqi_level(f.get("pm25", 0))
            self.put("air", lvl, ts=ts)
            s = f"PM1 {f.get('pm1')}  PM2.5 {f.get('pm25')}  PM10 {f.get('pm10')} µg/m³ — {lvl}"
            out.append(self.account(Msg(ts, "PM", s, f, fr)))
        return out


# ================================ RTCM 3 ================================
RTCM_NAMES = {1001: "GPS L1", 1002: "GPS L1 ext", 1003: "GPS L1/L2", 1004: "GPS L1/L2 ext", 1005: "Station ARP",
              1006: "Station ARP + height", 1007: "Antenna", 1008: "Antenna + serial", 1009: "GLO L1", 1010: "GLO L1 ext",
              1011: "GLO L1/L2", 1012: "GLO L1/L2 ext", 1019: "GPS ephemeris", 1020: "GLO ephemeris", 1033: "Receiver & antenna",
              1042: "BDS ephemeris", 1044: "QZSS ephemeris", 1045: "GAL F/NAV eph", 1046: "GAL I/NAV eph", 1230: "GLO code-phase biases"}
for _k, _sys in ((1070, "GPS"), (1080, "GLO"), (1090, "GAL"), (1100, "SBAS"), (1110, "QZSS"), (1120, "BDS"), (1130, "NavIC")):
    for _m in range(1, 8):
        RTCM_NAMES[_k + _m] = f"{_sys} MSM{_m}"


def rtcm_frame(payload):
    body = b"\xd3" + struct.pack(">H", len(payload) & 0x3FF) + payload
    return body + crc24q(body).to_bytes(3, "big")


def ecef_to_lla(x, y, z):
    a, e2 = 6378137.0, 6.69437999014e-3
    b = a * math.sqrt(1 - e2)
    ep2 = (a * a - b * b) / (b * b)
    p = math.hypot(x, y)
    th = math.atan2(z * a, p * b)
    lon = math.atan2(y, x)
    lat = math.atan2(z + ep2 * b * math.sin(th) ** 3, p - e2 * a * math.cos(th) ** 3)
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    h = p / math.cos(lat) - n if abs(math.cos(lat)) > 1e-9 else abs(z) - b
    return math.degrees(lat), math.degrees(lon), h


def _bits(data, pos, n, signed=False):
    v = int.from_bytes(data, "big")
    total = len(data) * 8
    r = (v >> (total - pos - n)) & ((1 << n) - 1)
    if signed and r & (1 << (n - 1)):
        r -= 1 << n
    return r


class Rtcm3Decoder(_Generic):
    key = "rtcm3"
    title = "RTCM 3 (поправки RTK GNSS)"
    hint = _T("Потік поправок від базової станції / NTRIP (u-blox F9P, Unicore, Septentrio). Кадр «D3», CRC-24Q. "
              "Видно типи повідомлень і частоту, MSM-спостереження по системах, координати базової станції (1005/1006).")
    port = {"baud": 115200, "parity": "N", "stop": 1}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            i = buf.find(b"\xd3")
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                break
            if i:
                self.skipped += i
                del buf[:i]
            if len(buf) < 6:
                break
            if buf[1] & 0xFC:
                self.skipped += 1
                del buf[:1]
                continue
            ln = ((buf[1] & 0x03) << 8) | buf[2]
            total = 3 + ln + 3
            if len(buf) < total:
                break
            fr = bytes(buf[:total])
            if crc24q(fr[:-3]) != int.from_bytes(fr[-3:], "big"):
                self.bad += 1
                del buf[:1]
                continue
            del buf[:total]
            pl = fr[3:-3]
            mt = _bits(pl, 0, 12) if len(pl) >= 2 else 0
            name = RTCM_NAMES.get(mt, "")
            f = {"type": mt, "len": ln}
            s = f"{mt} {name}  {ln} B"
            if mt in (1005, 1006) and len(pl) >= 19:
                st = _bits(pl, 12, 12)
                x = _bits(pl, 34, 38, True) * 1e-4
                y = _bits(pl, 74, 38, True) * 1e-4
                z = _bits(pl, 114, 38, True) * 1e-4
                lat, lon, h = ecef_to_lla(x, y, z)
                f.update(station=st, lat=lat, lon=lon, height=h)
                self.put("base.lat", round(lat, 8), "°", ts)
                self.put("base.lon", round(lon, 8), "°", ts)
                self.put("base.height", round(h, 3), "m", ts)
                self.put("base.station", st, ts=ts)
                s += _TF("  база #{0}: {1:.7f}, {2:.7f}, {3:.2f} м", st, lat, lon, h)
            elif 1071 <= mt <= 1137 and len(pl) >= 22:
                st = _bits(pl, 12, 12)
                sat_mask = _bits(pl, 73, 64)
                nsat = bin(sat_mask).count("1")
                f.update(station=st, sats=nsat)
                self.put(f"{name}.sats", nsat, ts=ts)
                s += _TF("  супутників {0}", nsat)
            cnt = self.state.setdefault("counts", {})
            cnt[mt] = cnt.get(mt, 0) + 1
            self.put(f"msg.{mt}", cnt[mt], ts=ts)
            out.append(self.account(Msg(ts, str(mt), s, f, fr)))
        return out


# ================================ AT-команди ================================
CREG_STAT = {0: _T("не зареєстровано, не шукає"), 1: _T("зареєстровано (домашня мережа)"), 2: _T("пошук мережі…"),
             3: _T("реєстрацію відхилено"), 4: _T("невідомо"), 5: _T("зареєстровано (роумінг)")}


def csq_dbm(rssi):
    if rssi == 99:
        return None
    return -113 + 2 * rssi


class AtDecoder(_Generic):
    key = "at"
    title = _T("AT-команди (модеми GSM/LTE, ESP-AT)")
    hint = _T("SIM800/SIM7600, Quectel, u-blox SARA, ESP-AT: 115200 8N1 (часто автобод — надішліть «AT»). Видно "
              "команди й відповіді (OK / ERROR / +CME ERROR) з часом відповіді, рівень сигналу (+CSQ → дБм), "
              "реєстрацію в мережі, оператора, URC-повідомлення.")
    port = {"baud": 115200, "parity": "N", "stop": 1}
    text_based = True
    commands = [("AT", b"AT\r\n"), (_T("📶 Сигнал"), b"AT+CSQ\r\n"), (_T("🌐 Мережа"), b"AT+CREG?\r\n"),
                (_T("🏷 Модуль"), b"ATI\r\n"), (_T("📇 Оператор"), b"AT+COPS?\r\n")]

    def reset(self):
        super().reset()
        self.cmd = None
        self.cmd_ts = None

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            j = buf.find(b"\n")
            if j < 0:
                if len(buf) > 4096:
                    self.skipped += len(buf)
                    buf.clear()
                break
            line = bytes(buf[:j]).decode("utf-8", "replace").strip("\r\n\x00 ")
            del buf[:j + 1]
            if not line:
                continue
            m = self._line(ts, line)
            if m:
                out.append(self.account(m))
        return out

    def _line(self, ts, line):
        up = line.upper()
        raw = line.encode()
        if up.startswith("AT"):
            self.cmd, self.cmd_ts = line, ts
            self.put("last_command", line, ts=ts)
            return Msg(ts, "COMMAND", line, {"cmd": line}, raw)
        if up in ("OK", "ERROR") or up.startswith(("+CME ERROR", "+CMS ERROR")):
            dt = (ts - self.cmd_ts) * 1000 if self.cmd_ts is not None else None
            ok = up == "OK"
            if dt is not None:
                self.put("response_ms", round(dt, 1), "ms", ts)
            key = "ok_count" if ok else "error_count"
            self.put(key, (self.state.get("values", {}).get(key, {}).get("v") or 0) + 1, ts=ts)
            s = f"{line}" + (f"  ← {self.cmd}" if self.cmd else "") + (f"  ({dt:.0f} ms)" if dt is not None else "")
            self.cmd, self.cmd_ts = None, None
            return Msg(ts, "OK" if ok else "ERROR", s, {"result": line, "ms": dt}, raw, ok=ok)
        m = re.match(r"\+CSQ:\s*(\d+),\s*(\d+)", line)
        if m:
            rssi, ber = int(m.group(1)), int(m.group(2))
            dbm = csq_dbm(rssi)
            self.put("rssi", rssi, ts=ts)
            if dbm is not None:
                self.put("signal_dbm", dbm, "dBm", ts)
            q = _T("немає сигналу") if dbm is None else (_T("відмінний") if dbm >= -73 else _T("добрий") if dbm >= -83
                                                          else _T("задовільний") if dbm >= -93 else _T("слабкий"))
            return Msg(ts, "+CSQ", _TF("rssi {0} → {1} — {2}", rssi, f"{dbm} dBm" if dbm is not None else "—", q),
                       {"rssi": rssi, "ber": ber, "dbm": dbm}, raw)
        m = re.match(r"\+C(E|G)?REG:\s*(?:(\d+),)?\s*(\d+)", line)
        if m:
            stat = int(m.group(3))
            txt = CREG_STAT.get(stat, str(stat))
            self.put("registration", txt, ts=ts)
            return Msg(ts, "REGISTRATION", txt, {"stat": stat}, raw, ok=stat in (1, 5, 2))
        m = re.match(r'\+COPS:\s*\d+(?:,\s*\d+,\s*"([^"]*)")?', line)
        if m:
            if m.group(1):
                self.put("operator", m.group(1), ts=ts)
            return Msg(ts, "OPERATOR", m.group(1) or _T("не вибрано"), {"operator": m.group(1)}, raw)
        if line.startswith("+") and ":" in line:
            name = line.split(":", 1)[0]
            self.put(f"urc.{name}", line.split(":", 1)[1].strip(), ts=ts)
            return Msg(ts, name, line, {}, raw)
        if line in ("RDY", "READY", "Call Ready", "SMS Ready", "ready") or up.startswith("+CPIN"):
            self.put("state", line, ts=ts)
            return Msg(ts, "STATUS", line, {}, raw)
        if self.cmd:          # інформаційна відповідь (ATI, AT+GMR…)
            self.put(f"info.{self.cmd}", line, ts=ts)
            return Msg(ts, "INFO", line, {}, raw)
        return None


EXTRA = [RosserialDecoder, Dynamixel2Decoder, ModbusAsciiDecoder, JsonLinesDecoder, MidiDecoder, TfminiDecoder,
         PmsDecoder, Rtcm3Decoder, AtDecoder]
