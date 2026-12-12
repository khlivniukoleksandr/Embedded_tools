"""Генератори симулятора для додаткових протоколів (serial_tools/protocols/extra.py)."""
import json
import math
import random
import struct

from core.i18n import _T

from ..protocols import extra as px
from .generators import Gen, P, ev


class RosserialGen(Gen):
    key = "rosserial"
    name = _T("🤖 rosserial (плата з ROS)")
    descr = _T("Плата Arduino з rosserial: оголошує теми (TopicInfo), публікує значення, пише loginfo/logwarn, "
               "просить час. На «Запит тем» відповідає списком тем.")
    decoder = "rosserial"
    baud = 57600
    rate = 10.0
    PARAMS = [P("range", _T("/range (Float32), вираз"), "str", "0.8 + 0.3*sin(t/2)"),
              P("vel", _T("/cmd_vel_echo linear.x"), "str", "0.2*sin(t/5)"),
              P("log_every", _T("Повідомлення в журнал кожні, с"), "int", 5)]

    TOPICS = [(100, "range", "std_msgs/Float32"), (101, "battery", "std_msgs/UInt16"),
              (102, "cmd_vel_echo", "geometry_msgs/Twist"), (103, "status", "std_msgs/String")]

    def _infos(self):
        return b"".join(px.rosserial_frame(0, px.topic_info(i, n, tp)) for i, n, tp in self.TOPICS)

    def tick(self, t):
        self.i += 1
        out = b""
        if self.i % 50 == 1:
            out += self._infos() + px.rosserial_frame(10, b"")
        out += px.rosserial_frame(100, struct.pack("<f", self.v("range", t)))
        if self.i % 5 == 0:
            out += px.rosserial_frame(101, struct.pack("<H", int(3700 + 200 * math.sin(t / 30))))
            out += px.rosserial_frame(102, struct.pack("<6d", self.v("vel", t), 0, 0, 0, 0, 0.1 * math.cos(t / 4)))
        if self.i % 20 == 0:
            out += px.rosserial_frame(103, px.ros_string(f"loop {self.i}"))
        every = max(1, int(self.p.get("log_every") or 5))
        if self.i % int(every * self.rate) == 0:
            lvl = 2 if self.i % 3 == 0 else 1
            out += px.rosserial_frame(7, bytes([lvl]) + px.ros_string("battery low" if lvl == 2 else "sensor ok"))
        return out

    def on_rx(self, data, t):
        if px.rosserial_frame(0, b"") in data:
            return self._infos()
        return b""


class Dynamixel2Gen(Gen):
    key = "dxl2"
    name = _T("🦾 Dynamixel 2.0 (сервоприводи)")
    descr = _T("Шина сервоприводів: «контролер» по черзі читає позицію / напругу й температуру, сервоприводи "
               "відповідають статусами (як знімок аналізатора шини). На ваші PING / READ / WRITE теж відповідає.")
    decoder = "dxl2"
    baud = 57600
    rate = 20.0
    PARAMS = [P("ids", _T("ID сервоприводів через кому"), "str", "1, 2"),
              P("pos", _T("Позиція, °"), "str", "180 + 90*sin(t/3 + i)"),
              P("temp", _T("Температура, °C"), "str", "35 + 5*sin(t/60)")]

    def _ids(self):
        return [int(x) for x in str(self.p.get("ids") or "1").replace(";", ",").split(",") if x.strip().isdigit()] or [1]

    def _table(self, dev, t):
        pos = int(ev(self.p.get("pos"), t, dev) / 0.088)
        tbl = bytearray(150)
        tbl[0:2] = struct.pack("<H", 1060)
        tbl[6] = 46
        tbl[7] = dev
        tbl[64] = 1
        tbl[128:132] = struct.pack("<i", int(20 * math.sin(t)))
        tbl[132:136] = struct.pack("<i", pos)
        tbl[144:146] = struct.pack("<H", 120)
        tbl[146] = int(ev(self.p.get("temp"), t, dev))
        return tbl

    def tick(self, t):
        self.i += 1
        ids = self._ids()
        dev = ids[self.i % len(ids)]
        addr, n = (132, 4) if self.i % 4 else (144, 3)
        req = px.dxl_packet(dev, 0x02, struct.pack("<HH", addr, n))
        return req + px.dxl_packet(dev, 0x55, bytes(self._table(dev, t)[addr:addr + n]), err=0)

    def on_rx(self, data, t):
        out = b""
        dec = px.Dynamixel2Decoder()
        for m in dec.feed(data, t):
            dev, inst = m.raw[4], m.raw[7]
            targets = self._ids() if dev == 0xFE else [dev] if dev in self._ids() else []
            for d in targets:
                if inst == 0x01:
                    out += px.dxl_packet(d, 0x55, struct.pack("<HB", 1060, 46), err=0)
                elif inst == 0x02:
                    a, n = m.fields["addr"], m.fields["length"]
                    out += px.dxl_packet(d, 0x55, bytes(self._table(d, t)[a:a + n]), err=0)
                elif inst in (0x03, 0x08) and dev != 0xFE:
                    out += px.dxl_packet(d, 0x55, b"", err=0)
        return out


class ModbusAsciiGen(Gen):
    key = "modbus_ascii"
    name = _T("🏭 Modbus ASCII (запити й відповіді)")
    descr = _T("Майстер опитує регістри пристрою 1, пристрій відповідає — у форматі «:…LRC».")
    decoder = "modbus_ascii"
    baud = 9600
    rate = 2.0
    PARAMS = [P("r0", _T("Регістр 0"), "str", "int(250 + 20*sin(t/10))"),
              P("r1", _T("Регістр 1"), "str", "int(t) % 1000")]

    def tick(self, t):
        self.i += 1
        req = px.modbus_ascii_frame(struct.pack(">BBHH", 1, 3, 0, 2))
        regs = [int(self.v("r0", t)) & 0xFFFF, int(self.v("r1", t)) & 0xFFFF]
        resp = px.modbus_ascii_frame(bytes([1, 3, 4]) + struct.pack(">HH", *regs))
        return req + resp


class JsonLinesGen(Gen):
    key = "jsonl"
    name = _T("🧾 JSON Lines (телеметрія)")
    descr = _T("Рядки JSON з вкладеними об'єктами: {\"type\":\"imu\",\"acc\":{\"x\":…}} і {\"type\":\"env\",…}.")
    decoder = "jsonl"
    rate = 10.0
    PARAMS = [P("noise", _T("Шум"), "float", 0.02)]

    def tick(self, t):
        self.i += 1
        n = float(self.p.get("noise") or 0)
        if self.i % 5:
            o = {"type": "imu", "acc": {"x": round(math.sin(t) + random.gauss(0, n), 4),
                                         "y": round(math.cos(t) + random.gauss(0, n), 4), "z": 9.81},
                 "gyro": [round(0.1 * math.sin(t / 2), 4), 0.0, 0.01]}
        else:
            o = {"type": "env", "temp": round(22 + math.sin(t / 30), 2), "hum": 45, "ok": True}
        return (json.dumps(o) + "\n").encode()


class MidiGen(Gen):
    key = "midi"
    name = _T("🎹 MIDI (клавіатура)")
    descr = _T("Гама до мажор з різною силою натискання, колесо модуляції, pitch bend і MIDI Clock на 120 BPM.")
    decoder = "midi"
    baud = 31250
    rate = 48.0          # 24 ppqn × 2 удари/с = 120 BPM
    PARAMS = [P("bpm", "BPM", "int", 120)]
    SCALE = [60, 62, 64, 65, 67, 69, 71, 72]

    def tick(self, t):
        self.i += 1
        out = bytes([0xF8])
        if self.i % 12 == 0:
            k = (self.i // 12) % len(self.SCALE)
            prev = self.SCALE[(k - 1) % len(self.SCALE)]
            out += bytes([0x80, prev, 0x40, 0x90, self.SCALE[k], 60 + (k * 8) % 60])
        if self.i % 30 == 0:
            out += bytes([0xB0, 1, int(64 + 63 * math.sin(t))])
        if self.i % 45 == 0:
            v = int(8192 + 4000 * math.sin(t / 2))
            out += bytes([0xE0, v & 0x7F, (v >> 7) & 0x7F])
        return out


class TfminiGen(Gen):
    key = "tfmini"
    name = _T("📏 Лідар TFmini / TF-Luna")
    descr = _T("Кадри 59 59 з відстанню, силою сигналу й температурою, 100 Гц.")
    decoder = "tfmini"
    rate = 100.0
    PARAMS = [P("dist", _T("Відстань, см"), "str", "150 + 100*sin(t/3) + noise(1)"),
              P("strength", _T("Сила сигналу"), "str", "1500 + 300*sin(t/7)")]

    def tick(self, t):
        self.i += 1
        return px.tfmini_frame(max(0, int(self.v("dist", t))), max(0, int(self.v("strength", t))), 38.5)


class PmsGen(Gen):
    key = "pms"
    name = _T("🌫 Датчик пилу PMS5003")
    descr = _T("Кадри «42 4D» раз на секунду: PM1/PM2.5/PM10 і кількість частинок.")
    decoder = "pms"
    baud = 9600
    rate = 1.0
    PARAMS = [P("pm25", "PM2.5", "str", "18 + 10*sin(t/40) + noise(1)")]

    def tick(self, t):
        self.i += 1
        pm25 = max(0, int(self.v("pm25", t)))
        pm1, pm10 = int(pm25 * 0.7), int(pm25 * 1.4)
        return px.pms_frame([pm1, pm25, pm10, pm1, pm25, pm10, pm25 * 60, pm25 * 20, pm25 * 6, pm25, pm25 // 3, 1])


class Rtcm3Gen(Gen):
    key = "rtcm3"
    name = _T("🛰 RTCM 3 (база RTK)")
    descr = _T("Базова станція: 1005 (координати бази) раз на 5 с, MSM4 GPS/GLONASS/Galileo щосекунди.")
    decoder = "rtcm3"
    rate = 1.0
    PARAMS = [P("lat", _T("Широта бази"), "float", 50.4501), P("lon", _T("Довгота бази"), "float", 30.5234),
              P("h", _T("Висота, м"), "float", 180.0)]

    def _1005(self):
        lat, lon, h = math.radians(float(self.p["lat"])), math.radians(float(self.p["lon"])), float(self.p["h"])
        a, e2 = 6378137.0, 6.69437999014e-3
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        x = (n + h) * math.cos(lat) * math.cos(lon)
        y = (n + h) * math.cos(lat) * math.sin(lon)
        z = (n * (1 - e2) + h) * math.sin(lat)
        bits = [(1005, 12), (1, 12), (0, 6), (1, 1), (1, 1), (1, 1), (0, 1),
                (int(round(x / 1e-4)) & ((1 << 38) - 1), 38), (0, 1), (0, 1),
                (int(round(y / 1e-4)) & ((1 << 38) - 1), 38), (0, 2),
                (int(round(z / 1e-4)) & ((1 << 38) - 1), 38)]
        return _pack_bits(bits)

    def _msm(self, mt, nsat):
        mask = sum(1 << (63 - k) for k in range(nsat))
        bits = [(mt, 12), (1, 12), (int(self.i * 1000) & 0x3FFFFFFF, 30), (1, 1), (0, 3), (0, 7), (0, 2), (0, 2),
                (0, 1), (0, 3), (mask, 64), (1 << 31, 32)]
        return _pack_bits(bits) + bytes(nsat * 3)

    def tick(self, t):
        self.i += 1
        out = b""
        if self.i % 5 == 1:
            out += px.rtcm_frame(self._1005())
        out += px.rtcm_frame(self._msm(1074, 9)) + px.rtcm_frame(self._msm(1084, 7)) + px.rtcm_frame(self._msm(1094, 6))
        return out


def _pack_bits(fields):
    v, n = 0, 0
    for val, width in fields:
        v = (v << width) | (val & ((1 << width) - 1))
        n += width
    pad = (-n) % 8
    return (v << pad).to_bytes((n + pad) // 8, "big")


class AtGen(Gen):
    key = "at"
    name = _T("📶 GSM/LTE-модем (AT)")
    descr = _T("Модем SIM7600: відповідає на AT, ATI, AT+CSQ, AT+CREG?, AT+COPS?; сам надсилає +CSQ-звіти й "
               "повідомлення про реєстрацію.")
    decoder = "at"
    rate = 1.0
    PARAMS = [P("rssi", _T("RSSI (0…31)"), "str", "int(18 + 6*sin(t/20))"),
              P("op", _T("Оператор"), "str", "Kyivstar")]

    def tick(self, t):
        self.i += 1
        if self.i == 1:
            return b"\r\nRDY\r\n\r\n+CPIN: READY\r\n\r\n+CREG: 2\r\n"
        if self.i == 3:
            return b"\r\n+CREG: 1\r\n"
        return f"\r\n+CSQ: {max(0, min(31, int(self.v('rssi', t))))},99\r\n".encode()

    def on_rx(self, data, t):
        out = b""
        for line in data.decode("ascii", "replace").replace("\r", "\n").split("\n"):
            c = line.strip().upper()
            if not c.startswith("AT"):
                continue
            out += (line.strip() + "\r\n").encode()          # ехо
            if c == "AT":
                out += b"\r\nOK\r\n"
            elif c == "ATI":
                out += b"\r\nManufacturer: SIMCOM INCORPORATED\r\nModel: SIMCOM_SIM7600E\r\nRevision: LE20B04\r\n\r\nOK\r\n"
            elif c == "AT+CSQ":
                out += f"\r\n+CSQ: {max(0, min(31, int(self.v('rssi', t))))},99\r\n\r\nOK\r\n".encode()
            elif c == "AT+CREG?":
                out += b"\r\n+CREG: 0,1\r\n\r\nOK\r\n"
            elif c == "AT+COPS?":
                out += f'\r\n+COPS: 0,0,"{self.p.get("op", "")}",7\r\n\r\nOK\r\n'.encode()
            else:
                out += b"\r\n+CME ERROR: 4\r\n"
        return out


EXTRA_GENS = [RosserialGen, Dynamixel2Gen, ModbusAsciiGen, JsonLinesGen, MidiGen, TfminiGen, PmsGen, Rtcm3Gen, AtGen]
