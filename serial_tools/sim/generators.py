"""Генератори потоків для симулятора пристроїв. Кожен генератор:
  • PARAMS — опис параметрів (ключ, назва, тип, типове значення[, варіанти]) — з нього будується форма;
  • tick(t) → bytes — дані, які «пристрій» надсилає кожен такт (частота — rate, Гц);
  • on_rx(data, t) → bytes — відповідь на запит (MSP, Modbus, SLCAN, MAVLink-параметри);
  • decoder — ключ декодера Serial-монітора, який варто ввімкнути (автоматично).

Числові параметри можна задавати виразами від часу: «22 + 3*sin(t/10)», «rand(10, 20)», «ramp(0, 100, 30)»."""
from core.i18n import _T
import math
import random
import re
import struct
import time

from ..protocols.base import crc8_dvb_s2, crc16_modbus
from ..protocols.gnss import nmea_checksum
from ..protocols.rc import crsf_frame

# ------------------------------ вирази ------------------------------
_ENV = {k: getattr(math, k) for k in dir(math) if not k.startswith("_")}
_ENV.update({"abs": abs, "min": min, "max": max, "round": round, "int": int, "float": float})
_CACHE = {}


def _env(t, i=0):
    env = dict(_ENV)
    env.update({"t": t, "i": i, "rand": lambda a=0, b=1: random.uniform(a, b),
                "noise": lambda a=1: random.gauss(0, a),
                "ramp": lambda a, b, period: a + (b - a) * ((t % period) / period),
                "square": lambda a, b, period: a if (t % period) < period / 2 else b,
                "tri": lambda a, b, period: a + (b - a) * (1 - abs(2 * ((t % period) / period) - 1)),
                "step": lambda *pairs: next((v for tt, v in reversed(list(zip(pairs[::2], pairs[1::2]))) if t >= tt), 0)})
    return env


def ev(expr, t, i=0, default=0.0):
    """Обчислити вираз (рядок або число)."""
    if isinstance(expr, (int, float)):
        return expr
    s = str(expr).strip()
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        pass
    code = _CACHE.get(s)
    if code is None:
        try:
            code = compile(s, "<expr>", "eval")
        except SyntaxError:
            return default
        _CACHE[s] = code
    try:
        return eval(code, {"__builtins__": {}}, _env(t, i))
    except Exception:
        return default


def P(key, name, typ, default, choices=None, hint=""):
    d = {"key": key, "name": name, "type": typ, "default": default, "hint": hint}
    if choices:
        d["choices"] = choices
    return d


class Gen:
    key = ""
    name = ""
    descr = ""
    decoder = None
    baud = 115200
    rate = 10.0
    PARAMS = []

    def __init__(self, params=None):
        self.p = {pr["key"]: pr["default"] for pr in self.PARAMS}
        self.p.update(params or {})
        self.i = 0

    def v(self, key, t, default=0.0):
        return ev(self.p.get(key, default), t, self.i, default)

    def tick(self, t):
        return b""

    def on_rx(self, data, t):
        return b""


# ------------------------------ текст / key=value ------------------------------
class KvGen(Gen):
    key = "kv"
    name = _T("📈 Текст key=value (для графіка)")
    descr = _T("Рядки «temp=23.4 hum=41» — як друкує типова прошивка з Serial.printf. Кожен рядок нижче — одна величина.")
    rate = 5.0
    PARAMS = [P("lines", _T("Величини (ім'я = вираз)"), "text",
                "temp = 22 + 3*sin(t/8) + noise(0.1)\nhum = 45 + 10*sin(t/20)\nvbat = 4.2 - (t % 600)/600*0.9\nrssi = int(-60 + noise(3))"),
              P("fmt", _T("Формат рядка"), "choice", "kv", [("kv", _T("key=value через пробіл")), ("csv", _T("CSV (числа через кому)")),
                                                     ("json", "JSON"), ("arduino", "Arduino Serial Plotter (key:value)")]),
              P("prefix", _T("Префікс рядка"), "str", ""),
              P("decimals", _T("Знаків після коми"), "int", 2)]

    def tick(self, t):
        vals = []
        for ln in str(self.p["lines"]).splitlines():
            if "=" not in ln or ln.strip().startswith("#"):
                continue
            k, e = ln.split("=", 1)
            v = ev(e, t, self.i)
            vals.append((k.strip(), v))
        self.i += 1
        d = int(self.p.get("decimals") or 2)

        def f(v):
            return str(v) if isinstance(v, int) else f"{v:.{d}f}"
        fmt = self.p["fmt"]
        if fmt == "csv":
            s = ",".join(f(v) for _, v in vals)
        elif fmt == "json":
            s = "{" + ",".join(f'"{k}":{f(v)}' for k, v in vals) + "}"
        elif fmt == "arduino":
            s = ",".join(f"{k}:{f(v)}" for k, v in vals)
        else:
            s = " ".join(f"{k}={f(v)}" for k, v in vals)
        return (self.p.get("prefix", "") + s + "\r\n").encode()


class LogGen(Gen):
    key = "log"
    name = _T("📜 Лог прошивки ESP-IDF / Arduino (+ падіння)")
    descr = _T("Лог завантаження, періодичні повідомлення, WARN/ERROR і, за бажанням, падіння Guru Meditation з backtrace — для перевірки вкладки «Збої».")
    rate = 2.0
    PARAMS = [P("chip", _T("Чип"), "choice", "esp32", [("esp32", "ESP32"), ("stm32", "STM32 (HardFault)")]),
              P("crash_every", _T("Падіння кожні, с (0 — ні)"), "int", 30),
              P("warn_pct", _T("Ймовірність WARN/ERROR, %"), "int", 10),
              P("lines", _T("Повідомлення"), "text", "I ({ms}) app: loop {i}, heap {heap}\nI ({ms}) wifi: rssi {rssi} dBm")]

    BOOT = ["ets Jul 29 2019 12:21:46", "", "rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)",
            "configsip: 0, SPIWP:0xee", "mode:DIO, clock div:2", "load:0x3fff0030,len:1184", "entry 0x400805e4",
            "I (29) boot: ESP-IDF v5.1.4 2nd stage bootloader", "I (31) boot: chip revision: v3.1",
            "I (45) boot: Partition Table:", "I (290) cpu_start: Pro cpu up.", "I (320) app_start: Project name:     sim_app",
            "I (360) heap_init: Initializing. RAM available for dynamic allocation:", "I (420) main_task: Calling app_main()"]

    def __init__(self, params=None):
        super().__init__(params)
        self.booted = False
        self.t0 = None
        self.last_crash = 0

    def _crash(self):
        if self.p["chip"] == "stm32":
            return ("\r\n[HardFault]\r\nR0 = 0x00000000\r\nR1 = 0x20000400\r\nR2 = 0x00000001\r\nR3 = 0x00000000\r\n"
                    "R12 = 0x00000000\r\nLR = 0x08000F2B\r\nPC = 0x08001234\r\nPSR = 0x21000000\r\n"
                    "CFSR = 0x00008200\r\nBFAR = 0x00000000\r\n").encode()
        return ("Guru Meditation Error: Core  1 panic'ed (StoreProhibited). Exception was unhandled.\r\n\r\n"
                "Core  1 register dump:\r\nPC      : 0x400d1a2c  PS      : 0x00060a30  A0      : 0x800d2b44  A1      : 0x3ffb1f60\r\n"
                "A2      : 0x00000000  A3      : 0x3ffc1234  A4      : 0x00000001  A5      : 0x00000000\r\n"
                "EXCVADDR: 0x00000000  LBEG    : 0x400014fd  LEND    : 0x4000150d  LCOUNT  : 0xffffffff\r\n\r\n"
                "Backtrace: 0x400d1a29:0x3ffb1f60 0x400d2b41:0x3ffb1f80 0x400e1c55:0x3ffb1fb0 0x40088f61:0x3ffb1fd0\r\n\r\n"
                "ELF file SHA256: 0000000000000000\r\n\r\nRebooting...\r\n").encode()

    def tick(self, t):
        if not self.booted:
            self.booted = True
            self.t0 = t
            self.last_crash = t
            return ("\r\n".join(self.BOOT) + "\r\n").encode() if self.p["chip"] == "esp32" else b"\r\nSTM32 boot, SystemCoreClock=72000000\r\n"
        ce = int(self.p.get("crash_every") or 0)
        if ce and t - self.last_crash >= ce:
            self.last_crash = t
            self.booted = False
            return self._crash()
        self.i += 1
        ms = int((t - self.t0) * 1000)
        lines = [ln for ln in str(self.p["lines"]).splitlines() if ln.strip()] or ["I ({ms}) app: tick {i}"]
        ln = lines[self.i % len(lines)]
        out = ln.format(ms=ms, i=self.i, heap=200000 - (self.i * 13) % 5000, rssi=random.randint(-75, -45),
                        t=f"{t - self.t0:.1f}")
        if random.random() * 100 < float(self.p.get("warn_pct") or 0):
            out += f"\r\n{random.choice(['W', 'E'])} ({ms}) sensor: read timeout (I2C 0x76)"
        return (out + "\r\n").encode()


# ------------------------------ GNSS ------------------------------
class NmeaGen(Gen):
    key = "nmea"
    name = _T("🛰 GNSS NMEA (GPS-модуль)")
    descr = _T("GGA, RMC, VTG, GSA, GSV — рух по колу навколо точки. Як u-blox NEO-6M/M8N.")
    decoder = "gnss"
    baud = 9600
    rate = 1.0
    PARAMS = [P("lat", _T("Широта центру"), "float", 50.4501), P("lon", _T("Довгота центру"), "float", 30.5234),
              P("radius", _T("Радіус кола, м"), "float", 150.0), P("speed", _T("Швидкість, км/год"), "str", "18"),
              P("alt", _T("Висота, м"), "str", "180 + 5*sin(t/30)"), P("sats", _T("Супутників"), "str", "int(9 + 3*sin(t/60))"),
              P("fix", _T("Фікс"), "choice", "1", [("1", "GPS"), ("2", "DGPS"), ("4", "RTK fixed"), ("0", _T("немає фіксу"))]),
              P("talker", "Talker", "choice", "GN", [("GN", _T("GN (мульти-GNSS)")), ("GP", _T("GP (лише GPS)"))])]

    def _pos(self, t):
        r = float(self.p["radius"])
        v = self.v("speed", t) / 3.6
        ang = (v * t / r) if r else 0
        dlat = r * math.cos(ang) / 111320
        dlon = r * math.sin(ang) / (111320 * math.cos(math.radians(float(self.p["lat"]))))
        heading = (math.degrees(ang) + 90) % 360
        return float(self.p["lat"]) + dlat, float(self.p["lon"]) + dlon, heading, v

    @staticmethod
    def _dm(v, lat):
        d = int(abs(v))
        m = (abs(v) - d) * 60
        return (f"{d:02d}{m:07.4f}", "N" if v >= 0 else "S") if lat else (f"{d:03d}{m:07.4f}", "E" if v >= 0 else "W")

    def tick(self, t):
        lat, lon, hdg, v = self._pos(t)
        tk = self.p["talker"]
        fix = int(self.p["fix"])
        sats = max(0, int(self.v("sats", t)))
        alt = self.v("alt", t)
        now = time.gmtime()
        hms = time.strftime("%H%M%S", now) + ".00"
        dmy = time.strftime("%d%m%y", now)
        la, ns = self._dm(lat, True)
        lo, ew = self._dm(lon, False)
        kn = v * 1.943844
        out = []

        def s(body):
            out.append(f"${body}*{nmea_checksum(body):02X}\r\n")
        if fix:
            s(f"{tk}RMC,{hms},A,{la},{ns},{lo},{ew},{kn:.3f},{hdg:.2f},{dmy},,,A")
            s(f"{tk}VTG,{hdg:.2f},T,,M,{kn:.3f},N,{v * 3.6:.3f},K,A")
            s(f"{tk}GGA,{hms},{la},{ns},{lo},{ew},{fix},{sats:02d},0.9,{alt:.1f},M,27.3,M,,")
        else:
            s(f"{tk}RMC,{hms},V,,,,,,,{dmy},,,N")
            s(f"{tk}GGA,{hms},,,,,0,00,99.99,,,,,,")
        prns = list(range(1, 33))
        random.Random(int(t // 60)).shuffle(prns)
        used = prns[:sats]
        s(f"{tk}GSA,A,{3 if fix else 1}," + ",".join(str(p) for p in (used + [""] * 12)[:12]) + ",1.6,0.9,1.3")
        vis = prns[:max(sats + 3, 4)]
        n = (len(vis) + 3) // 4
        for k in range(n):
            grp = vis[k * 4:(k + 1) * 4]
            body = f"GPGSV,{n},{k + 1},{len(vis):02d}"
            for prn in grp:
                rr = random.Random(prn)
                body += f",{prn:02d},{rr.randint(10, 85):02d},{rr.randint(0, 359):03d},{rr.randint(18, 45) if prn in used else ''}"
            s(body)
        return "".join(out).encode()


# ------------------------------ RC ------------------------------
def _sticks(t, mode):
    if mode == "center":
        return [1500] * 16
    if mode == "idle":
        return [1500, 1500, 1000, 1500] + [1000] * 12
    ch = [1500 + 400 * math.sin(t * 0.7), 1500 + 400 * math.sin(t * 0.5 + 1), 1000 + 500 * (1 + math.sin(t * 0.3)) / 2 * 2,
          1500 + 300 * math.sin(t * 0.9 + 2), 2000 if (t % 20) < 10 else 1000, 1500, 1000, 1000]
    return [int(max(988, min(2012, c))) for c in ch] + [1500] * 8


def _pack11(us):
    v = 0
    for i, u in enumerate(us[:16]):
        raw = int(round((u - 1500) * 8 / 5 + 992))
        v |= (max(0, min(2047, raw)) & 0x7FF) << (11 * i)
    return v.to_bytes(22, "little")


class CrsfGen(Gen):
    key = "crsf"
    name = _T("🎮 CRSF / ELRS (приймач + телеметрія)")
    descr = _T("Канали RC (16×11 біт) + LINK_STATISTICS, BATTERY, GPS, ATTITUDE, FLIGHT_MODE — як ELRS-приймач або польотник.")
    decoder = "crsf"
    baud = 420000
    rate = 50.0
    PARAMS = [P("sticks", _T("Стіки"), "choice", "move", [("move", _T("рухаються (синус)")), ("center", _T("по центру")), ("idle", _T("газ 0"))]),
              P("telemetry", _T("Телеметрія"), "bool", True),
              P("vbat", _T("Напруга батареї, В"), "str", "16.4 - (t % 300)/300*2.4"), P("curr", _T("Струм, А"), "str", "8 + 6*sin(t/5)"),
              P("rssi", "RSSI, dBm", "str", "int(-60 + 10*sin(t/7))"), P("lq", "LQ, %", "str", "int(min(100, 95 + noise(4)))"),
              P("mode", _T("Режим польоту"), "str", "ANGL")]

    def tick(self, t):
        self.i += 1
        out = crsf_frame(0x16, _pack11(_sticks(t, self.p["sticks"])))
        if self.p.get("telemetry", True) in (True, "true", "1", 1):
            k = self.i % 10
            if k == 0:
                r = int(-self.v("rssi", t))
                out += crsf_frame(0x14, struct.pack("<BBBbBBBBBb", r, r + 3, int(self.v("lq", t)), 9, 0, 2, 3, r + 5, 100, 8))
            elif k == 2:
                mah = int(t * 2.5)
                out += crsf_frame(0x08, struct.pack(">HH", int(self.v("vbat", t) * 10), int(self.v("curr", t) * 10))
                                  + mah.to_bytes(3, "big") + bytes([max(0, 100 - mah // 15)]))
            elif k == 4:
                lat, lon = 50.4501 + 0.001 * math.sin(t / 30), 30.5234 + 0.001 * math.cos(t / 30)
                out += crsf_frame(0x02, struct.pack(">iiHHHB", int(lat * 1e7), int(lon * 1e7), 350, int((t * 10) % 360 * 100),
                                                    1000 + 120, 12))
            elif k == 6:
                out += crsf_frame(0x1E, struct.pack(">hhh", int(math.radians(10 * math.sin(t)) * 10000),
                                                    int(math.radians(20 * math.sin(t * 0.7)) * 10000),
                                                    int(math.radians((t * 20) % 360 - 180) * 10000)))
            elif k == 8:
                out += crsf_frame(0x21, str(self.p.get("mode") or "ACRO").encode()[:15] + b"\0")
        return out


class SbusGen(Gen):
    key = "sbus"
    name = "🎮 SBUS (Futaba / FrSky)"
    descr = _T("25-байтові кадри SBUS кожні 7–14 мс. Для реального порту потрібні 100000 бод 8E2 та інверсія.")
    decoder = "sbus"
    baud = 100000
    rate = 70.0
    PARAMS = [P("sticks", _T("Стіки"), "choice", "move", [("move", _T("рухаються")), ("center", _T("по центру")), ("idle", _T("газ 0"))]),
              P("failsafe_every", _T("Failsafe кожні, с (0 — ні)"), "int", 0)]

    def tick(self, t):
        fe = int(self.p.get("failsafe_every") or 0)
        fs = fe and (t % fe) > fe - 2
        flags = 0x0C if fs else 0
        return b"\x0f" + _pack11(_sticks(t, self.p["sticks"])) + bytes([flags, 0x00])


class IbusGen(Gen):
    key = "ibus"
    name = "🎮 iBUS (FlySky)"
    descr = _T("32-байтові кадри iBUS (14 каналів) кожні 7 мс.")
    decoder = "ibus"
    rate = 140.0
    PARAMS = [P("sticks", _T("Стіки"), "choice", "move", [("move", _T("рухаються")), ("center", _T("по центру")), ("idle", _T("газ 0"))])]

    def tick(self, t):
        ch = _sticks(t, self.p["sticks"])[:14]
        fr = b"\x20\x40" + struct.pack("<14H", *ch)
        return fr + struct.pack("<H", (0xFFFF - sum(fr)) & 0xFFFF)


# ------------------------------ MAVLink ------------------------------
class MavlinkGen(Gen):
    key = "mavlink"
    name = _T("✈ MAVLink (ArduPilot / PX4 дрон)")
    descr = (_T("HEARTBEAT, SYS_STATUS, ATTITUDE, GLOBAL_POSITION_INT, GPS_RAW_INT, VFR_HUD, STATUSTEXT. Відповідає на "
             "запит параметрів і PARAM_SET — можна перевірити вкладку «⚙ Параметри»."))
    decoder = "mavlink"
    baud = 57600
    rate = 10.0
    PARAMS = [P("vehicle", _T("Тип"), "choice", "copter", [("copter", _T("Коптер (ArduCopter)")), ("plane", _T("Літак (ArduPlane)")),
                                                     ("rover", _T("Ровер"))]),
              P("lat", _T("Широта"), "float", 50.4501), P("lon", _T("Довгота"), "float", 30.5234),
              P("alt", _T("Висота, м"), "str", "30 + 10*sin(t/20)"), P("vbat", _T("Батарея, В"), "str", "16.6 - (t % 900)/900*2.6"),
              P("armed", "ARMED", "bool", True), P("v2", "MAVLink 2", "bool", True)]
    PARAMS_LIST = [("SYSID_THISMAV", 1.0, 9), ("ARMING_CHECK", 1.0, 9), ("BATT_CAPACITY", 5200.0, 9),
                   ("BATT_MONITOR", 4.0, 2), ("FS_THR_ENABLE", 1.0, 2), ("WPNAV_SPEED", 1000.0, 9),
                   ("RTL_ALT", 1500.0, 9), ("ATC_RAT_RLL_P", 0.135, 9), ("ATC_RAT_PIT_P", 0.135, 9),
                   ("SERIAL1_BAUD", 57.0, 6), ("SERIAL1_PROTOCOL", 2.0, 2), ("FLTMODE1", 0.0, 2), ("FLTMODE6", 6.0, 2),
                   ("INS_GYRO_FILTER", 20.0, 2), ("MOT_SPIN_ARM", 0.1, 9), ("MOT_SPIN_MIN", 0.15, 9)]

    def __init__(self, params=None):
        super().__init__(params)
        self.seq = 0
        self.params = {n: [v, ty] for n, v, ty in self.PARAMS_LIST}
        self.queue = []
        self.rx = bytearray()

    def _pk(self, name, vals):
        from ..protocols.mavlink import defs, mav_pack
        mid = defs()["by_name"][name]
        self.seq = (self.seq + 1) & 0xFF
        v2 = self.p.get("v2", True) in (True, "true", 1, "1")
        return mav_pack(mid, vals, self.seq, 1, 1, v2)

    def _param(self, idx):
        name, (v, ty) = list(self.params.items())[idx]
        return self._pk("PARAM_VALUE", {"param_id": name, "param_value": float(v), "param_type": ty,
                                        "param_count": len(self.params), "param_index": idx})

    def tick(self, t):
        self.i += 1
        out = b""
        if self.queue:
            for _ in range(min(5, len(self.queue))):
                out += self._param(self.queue.pop(0))
        veh = self.p["vehicle"]
        mtype = {"copter": 2, "plane": 1, "rover": 10}[veh]
        armed = self.p.get("armed", True) in (True, "true", 1, "1")
        if self.i % 10 == 1:
            out += self._pk("HEARTBEAT", {"type": mtype, "autopilot": 3, "base_mode": 0x81 | (0x80 if armed else 0) | 0x10,
                                          "custom_mode": 5 if veh == "copter" else 10, "system_status": 4 if armed else 3,
                                          "mavlink_version": 3})
            vb = self.v("vbat", t)
            out += self._pk("SYS_STATUS", {"voltage_battery": int(vb * 1000), "current_battery": int(1200 + 300 * math.sin(t)),
                                           "battery_remaining": int(max(0, min(100, (vb - 14) / 2.6 * 100))),
                                           "onboard_control_sensors_present": 0x3FFF, "onboard_control_sensors_enabled": 0x3FFF,
                                           "onboard_control_sensors_health": 0x3FFF, "load": 350})
        if self.i == 3:
            out += self._pk("STATUSTEXT", {"severity": 6, "text": _T("Симулятор: ArduCopter V4.5.7 (sim)")})
        if self.i % 50 == 25 and self.i % 200 == 25:
            out += self._pk("STATUSTEXT", {"severity": 4, "text": _T("PreArm: Battery low (симуляція)")})
        out += self._pk("ATTITUDE", {"time_boot_ms": int(t * 1000) & 0xFFFFFFFF, "roll": math.radians(8 * math.sin(t)),
                                     "pitch": math.radians(5 * math.sin(t * 0.7)), "yaw": math.radians((t * 10) % 360 - 180),
                                     "rollspeed": 0.1, "pitchspeed": 0.05, "yawspeed": 0.17})
        if self.i % 2 == 0:
            r = 80
            lat = float(self.p["lat"]) + r * math.cos(t / 20) / 111320
            lon = float(self.p["lon"]) + r * math.sin(t / 20) / (111320 * math.cos(math.radians(float(self.p["lat"]))))
            alt = self.v("alt", t)
            out += self._pk("GLOBAL_POSITION_INT", {"time_boot_ms": int(t * 1000) & 0xFFFFFFFF, "lat": int(lat * 1e7),
                                                    "lon": int(lon * 1e7), "alt": int((alt + 180) * 1000),
                                                    "relative_alt": int(alt * 1000), "vx": 300, "vy": 200, "vz": 0,
                                                    "hdg": int((t * 10) % 360 * 100)})
            out += self._pk("GPS_RAW_INT", {"time_usec": int(t * 1e6), "fix_type": 3, "lat": int(lat * 1e7), "lon": int(lon * 1e7),
                                            "alt": int((alt + 180) * 1000), "eph": 90, "epv": 120, "vel": 400,
                                            "cog": int((t * 10) % 360 * 100), "satellites_visible": 14})
            out += self._pk("VFR_HUD", {"airspeed": 4.0, "groundspeed": 4.0, "heading": int((t * 10) % 360), "throttle": 45,
                                        "alt": alt, "climb": 0.5 * math.cos(t / 20)})
        return out

    def on_rx(self, data, t):
        from ..protocols.mavlink import defs, decode_payload
        self.rx += data
        out = b""
        names = defs()["msgs"]
        while True:
            i = min([x for x in (self.rx.find(b"\xfd"), self.rx.find(b"\xfe")) if x >= 0], default=-1)
            if i < 0:
                self.rx.clear()
                break
            del self.rx[:i]
            if len(self.rx) < 3:
                break
            v2 = self.rx[0] == 0xFD
            plen = self.rx[1]
            total = (12 if v2 else 8) + plen + (13 if v2 and self.rx[2] & 1 else 0)
            if len(self.rx) < total:
                break
            fr = bytes(self.rx[:total])
            del self.rx[:total]
            mid = (fr[7] | fr[8] << 8 | fr[9] << 16) if v2 else fr[5]
            pl = fr[10:10 + plen] if v2 else fr[6:6 + plen]
            if mid not in names:
                continue
            nm = names[mid]["n"]
            try:
                f = decode_payload(mid, pl)
            except Exception:
                continue
            if nm == "PARAM_REQUEST_LIST":
                self.queue = list(range(len(self.params)))
            elif nm == "PARAM_REQUEST_READ":
                pid = str(f.get("param_id", "")).strip("\0")
                if pid in self.params:
                    out += self._param(list(self.params).index(pid))
            elif nm == "PARAM_SET":
                pid = str(f.get("param_id", "")).strip("\0")
                if pid in self.params:
                    self.params[pid][0] = float(f.get("param_value", 0))
                    out += self._param(list(self.params).index(pid))
            elif nm == "COMMAND_LONG":
                out += self._pk("COMMAND_ACK", {"command": int(f.get("command", 0)), "result": 0})
        return out


# ------------------------------ MSP ------------------------------
def msp_resp(cmd, payload):
    body = bytes([len(payload), cmd]) + payload
    c = 0
    for b in body:
        c ^= b
    return b"$M>" + body + bytes([c])


class MspGen(Gen):
    key = "msp"
    name = _T("🛸 MSP (Betaflight / iNav польотник)")
    descr = _T("Відповідає на запити MSP (ідентифікація, статус, положення, батарея, GPS, RC). Увімкніть «🔁 Опитування» в моніторі.")
    decoder = "msp"
    rate = 1.0
    PARAMS = [P("variant", _T("Прошивка"), "choice", "BTFL", [("BTFL", "Betaflight"), ("INAV", "iNav")]),
              P("name", _T("Ім'я дрона"), "str", "SIM-QUAD"), P("vbat", _T("Батарея, В"), "str", "16.4 - (t % 300)/300*2"),
              P("armed", _T("Озброєний"), "bool", False)]

    def __init__(self, params=None):
        super().__init__(params)
        self.rx = bytearray()

    def _answer(self, cmd, t):
        armed = self.p.get("armed") in (True, "true", 1, "1")
        vb = self.v("vbat", t)
        if cmd == 1:
            return bytes([0, 1, 46])
        if cmd == 2:
            return str(self.p["variant"]).encode()[:4]
        if cmd == 3:
            return bytes([4, 5, 1])
        if cmd == 4:
            tgt = b"STM32F405"
            return b"S405" + b"\0\0\0\0" + bytes([len(tgt)]) + tgt
        if cmd == 10:
            return str(self.p["name"]).encode()
        if cmd == 116:
            return b"ARM;ANGLE;HORIZON;BEEPER;FAILSAFE;"
        if cmd in (101, 150):
            return struct.pack("<HHHIB", 125, 0, 0x23, (1 if armed else 0) | 2, 0)
        if cmd == 105:
            return struct.pack("<16H", *_sticks(t, "move"))
        if cmd == 108:
            return struct.pack("<hhh", int(150 * math.sin(t)), int(100 * math.sin(t * 0.7)), int((t * 10) % 360))
        if cmd == 109:
            return struct.pack("<ih", int((30 + 5 * math.sin(t / 10)) * 100), int(50 * math.cos(t / 10)))
        if cmd == 110:
            return struct.pack("<BHHhH", int(vb * 10), int(t * 3), 900, int(820 + 300 * math.sin(t)), int(vb * 100))
        if cmd == 106:
            return struct.pack("<BBiiHHH", 2, 12, int((50.4501 + 0.0005 * math.sin(t / 20)) * 1e7),
                               int((30.5234 + 0.0005 * math.cos(t / 20)) * 1e7), 180, 450, int((t * 10) % 3600))
        if cmd == 130:
            return struct.pack("<BHBHHBH", 4, 1500, int(vb * 10), int(t * 3), int(820 + 300 * math.sin(t)), 0, int(vb * 100))
        if cmd == 102:
            return struct.pack("<9h", 0, 0, 512, 1, -2, 0, 100, 20, -300)
        return None

    def on_rx(self, data, t):
        self.rx += data
        out = b""
        while True:
            i = self.rx.find(b"$M<")
            if i < 0:
                del self.rx[:max(0, len(self.rx) - 2)]
                break
            del self.rx[:i]
            if len(self.rx) < 6:
                break
            n = self.rx[3]
            if len(self.rx) < 6 + n:
                break
            cmd = self.rx[4]
            del self.rx[:6 + n]
            p = self._answer(cmd, t)
            out += msp_resp(cmd, p) if p is not None else b"$M!" + bytes([0, cmd, cmd])
        return out


# ------------------------------ SmartPort ------------------------------
class SportGen(Gen):
    key = "sport"
    name = _T("📡 FrSky SmartPort датчики")
    descr = _T("Кадри телеметрії S.Port: VFAS, струм, висота, варіо, GPS, RSSI.")
    decoder = "sport"
    baud = 57600
    rate = 20.0
    PARAMS = [P("vfas", _T("VFAS, В"), "str", "16.2 - (t % 300)/300*2"), P("curr", _T("Струм, А"), "str", "10 + 4*sin(t/4)"),
              P("alt", _T("Висота, м"), "str", "50 + 20*sin(t/15)")]

    def tick(self, t):
        from ..protocols.fc import sport_frame
        self.i += 1
        k = self.i % 6
        if k == 0:
            return sport_frame(0x1B, 0x0210, int(self.v("vfas", t) * 100))
        if k == 1:
            return sport_frame(0x1B, 0x0200, int(self.v("curr", t) * 10))
        if k == 2:
            return sport_frame(0x1B, 0x0100, int(self.v("alt", t) * 100))
        if k == 3:
            return sport_frame(0x1B, 0x0110, int(20 * math.cos(t / 15) * 100) & 0xFFFFFFFF)
        if k == 4:
            return sport_frame(0x98, 0xF101, int(80 + 10 * math.sin(t)))
        return sport_frame(0x1B, 0x0400, int(35 + 3 * math.sin(t / 30)))


# ------------------------------ Modbus RTU ------------------------------
class ModbusGen(Gen):
    key = "modbus"
    name = _T("🏭 Modbus RTU slave (датчик / лічильник)")
    descr = _T("Відповідає на функції 1–6, 15, 16. Регістри — вирази від часу; запис через 6/16 запам'ятовується.")
    decoder = "modbus"
    baud = 9600
    rate = 1.0
    PARAMS = [P("slave", _T("Адреса slave"), "int", 1),
              P("regs", _T("Регістри (адреса = вираз)"), "text",
                _T("0 = int(235 + 10*sin(t/10))    # температура ×10\n1 = int(450 + 50*sin(t/30))   # вологість ×10\n"
                "2 = int(2300 + noise(5))       # напруга ×10\n10 = 1")),
              P("delay_ms", _T("Затримка відповіді, мс"), "int", 5)]

    def __init__(self, params=None):
        super().__init__(params)
        self.rx = bytearray()
        self.written = {}
        self.coils = {}
        self.last_rx = 0

    def _reg(self, a, t):
        if a in self.written:
            return self.written[a]
        for ln in str(self.p["regs"]).splitlines():
            ln = ln.split("#")[0]
            if "=" in ln:
                k, e = ln.split("=", 1)
                try:
                    if int(k.strip(), 0) == a:
                        return int(ev(e, t)) & 0xFFFF
                except ValueError:
                    pass
        return 0

    def on_rx(self, data, t):
        self.rx += data
        out = b""
        sl = int(self.p.get("slave") or 1)
        while len(self.rx) >= 8:
            # шукаємо кадр з правильною CRC
            found = False
            for n in (8,) + tuple(range(9, min(len(self.rx), 256) + 1)):
                if len(self.rx) < n:
                    break
                fr = bytes(self.rx[:n])
                if crc16_modbus(fr[:-2]) == struct.unpack("<H", fr[-2:])[0]:
                    found = True
                    del self.rx[:n]
                    out += self._handle(fr, sl, t)
                    break
            if not found:
                if len(self.rx) > 300:
                    self.rx.clear()
                else:
                    del self.rx[:1]
                if len(self.rx) < 8:
                    break
        return out

    def _handle(self, fr, sl, t):
        if fr[0] != sl:
            return b""
        fc = fr[1]

        def ans(pdu):
            f = bytes([sl]) + pdu
            return f + struct.pack("<H", crc16_modbus(f))
        if fc in (3, 4):
            a, n = struct.unpack(">HH", fr[2:6])
            if n < 1 or n > 125:
                return ans(bytes([fc | 0x80, 3]))
            regs = [self._reg(a + k, t) for k in range(n)]
            return ans(bytes([fc, n * 2]) + struct.pack(f">{n}H", *regs))
        if fc in (1, 2):
            a, n = struct.unpack(">HH", fr[2:6])
            bits = [self.coils.get(a + k, (a + k) % 3 == 0) for k in range(n)]
            by = bytearray((n + 7) // 8)
            for k, b in enumerate(bits):
                if b:
                    by[k // 8] |= 1 << (k % 8)
            return ans(bytes([fc, len(by)]) + bytes(by))
        if fc == 6:
            a, v = struct.unpack(">HH", fr[2:6])
            self.written[a] = v
            return ans(fr[1:6])
        if fc == 5:
            a, v = struct.unpack(">HH", fr[2:6])
            self.coils[a] = v == 0xFF00
            return ans(fr[1:6])
        if fc == 16:
            a, n = struct.unpack(">HH", fr[2:6])
            vals = struct.unpack(f">{n}H", fr[7:7 + 2 * n])
            for k, v in enumerate(vals):
                self.written[a + k] = v
            return ans(fr[1:6])
        if fc == 15:
            a, n = struct.unpack(">HH", fr[2:6])
            return ans(fr[1:6])
        return ans(bytes([fc | 0x80, 1]))


# ------------------------------ SLCAN ------------------------------
class SlcanGen(Gen):
    key = "slcan"
    name = _T("🚗 CAN-адаптер SLCAN (Lawicel)")
    descr = _T("Відповідає на V/N/O/C/S; після «O» шле кадри кількох ID зі змінними даними (як CAN-шина авто/дрона).")
    decoder = "slcan"
    rate = 50.0
    PARAMS = [P("ids", _T("Кадри (ID = байти-вирази через кому)"), "text",
                "0x100 = int(t*100) & 0xFF, int(t*100) >> 8 & 0xFF, 0, 0\n0x200 = int(50+20*sin(t)), 0x12, 0x34\n"
                "0x18FEF100 = 1, 2, 3, 4, 5, 6, 7, int(t) & 0xFF"),
              P("auto_open", _T("Слати без команди «O»"), "bool", True), P("timestamps", _T("Мітки часу (Z1)"), "bool", False)]

    def __init__(self, params=None):
        super().__init__(params)
        self.open = self.p.get("auto_open") in (True, "true", 1, "1")
        self.rx = bytearray()
        self.ts_on = self.p.get("timestamps") in (True, "true", 1, "1")

    def _frames(self):
        out = []
        for ln in str(self.p["ids"]).splitlines():
            if "=" not in ln:
                continue
            k, e = ln.split("=", 1)
            try:
                cid = int(k.strip(), 0)
            except ValueError:
                continue
            out.append((cid, [x for x in e.split(",") if x.strip()]))
        return out

    def tick(self, t):
        if not self.open:
            return b""
        fr = self._frames()
        if not fr:
            return b""
        self.i += 1
        cid, exprs = fr[self.i % len(fr)]
        data = bytes(int(ev(x, t)) & 0xFF for x in exprs[:8])
        ext = cid > 0x7FF
        s = (f"T{cid:08X}" if ext else f"t{cid:03X}") + str(len(data)) + data.hex().upper()
        if self.ts_on:
            s += f"{int(t * 1000) % 60000:04X}"
        return (s + "\r").encode()

    def on_rx(self, data, t):
        self.rx += data
        out = b""
        while b"\r" in self.rx:
            ln, _, rest = bytes(self.rx).partition(b"\r")
            self.rx = bytearray(rest)
            c = ln.decode("ascii", "replace").strip()
            if not c:
                continue
            if c == "V":
                out += b"V1013\r"
            elif c == "N":
                out += b"NSIM1\r"
            elif c in ("O", "L"):
                self.open = True
                out += b"\r"
            elif c == "C":
                self.open = False
                out += b"\r"
            elif c in ("Z1", "Z0"):
                self.ts_on = c == "Z1"
                out += b"\r"
            elif c == "F":
                out += b"F00\r"
            elif c[0] in "SstTrR":
                out += b"z\r" if c[0] in "tT" else b"\r"
            else:
                out += b"\x07"
        return out


# ------------------------------ сирі дані ------------------------------
class RawGen(Gen):
    key = "raw"
    name = _T("📦 Сирі байти / файл")
    descr = _T("Періодично надсилає заданий HEX або текст, або відтворює файл шматками.")
    rate = 2.0
    PARAMS = [P("mode", _T("Що слати"), "choice", "hex", [("hex", _T("HEX-байти")), ("text", _T("Текст (\\r\\n \\xNN)")), ("file", _T("Файл"))]),
              P("data", _T("Дані"), "text", "AA 55 01 02 03 04"), P("file", _T("Файл"), "file", ""),
              P("chunk", _T("Розмір шматка файлу, байт"), "int", 64), P("loop", _T("По колу"), "bool", True)]

    def __init__(self, params=None):
        super().__init__(params)
        self.off = 0
        self.blob = None

    def tick(self, t):
        m = self.p["mode"]
        if m == "file":
            if self.blob is None:
                try:
                    with open(self.p.get("file") or "", "rb") as f:
                        self.blob = f.read()
                except OSError:
                    self.blob = b""
            if not self.blob:
                return b""
            if self.off >= len(self.blob):
                if self.p.get("loop") in (True, "true", 1, "1"):
                    self.off = 0
                else:
                    return b""
            n = int(self.p.get("chunk") or 64)
            d = self.blob[self.off:self.off + n]
            self.off += n
            return d
        s = str(self.p.get("data") or "")
        if m == "hex":
            try:
                return bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", s))
            except ValueError:
                return b""
        from core.ui import escape_text_to_bytes
        return escape_text_to_bytes(s)


# ------------------------------ власний протокол ------------------------------
class CustomGen(Gen):
    """Кадри за описом «Власного протоколу»: sync, довжина, тип, поля (значення — вирази), CRC."""
    key = "custom"
    name = _T("🛠 Власний протокол")
    descr = _T("Формат береться з «🛠 Власні протоколи» Serial-монітора. Для кожного поля задайте вираз (ім'я = вираз).")
    rate = 5.0
    PARAMS = [P("proto", _T("Протокол"), "custom_proto", ""),
              P("values", _T("Значення полів (ім'я = вираз)"), "text", "temp = 22 + 3*sin(t/10)\nvolt = 3.7 + 0.2*sin(t/30)"),
              P("types", _T("Типи повідомлень по черзі (номери через кому)"), "str", ""),
              P("bad_crc_pct", _T("Зіпсована CRC, %"), "int", 0)]

    def __init__(self, params=None):
        super().__init__(params)
        self.spec = None

    def _spec(self):
        if self.spec is None:
            from core.app_settings import settings
            protos = settings.get("serial_custom_protocols") or []
            self.spec = next((s for s in protos if s.get("id") == self.p.get("proto")), protos[0] if protos else None)
        return self.spec

    @property
    def decoder(self):
        sp = self._spec()
        return f"custom:{sp['id']}" if sp else None

    def _values(self, t):
        out = {}
        for ln in str(self.p["values"]).splitlines():
            ln = ln.split("#")[0]
            if "=" in ln:
                k, e = ln.split("=", 1)
                out[k.strip()] = e.strip()
        return out

    def tick(self, t):
        from ..protocols.custom import FIELD_TYPES, NO_CRC, TYPE_SIZE, checksum, parse_type_names
        sp = self._spec()
        if not sp:
            return b""
        self.i += 1
        vals = self._values(t)
        if sp.get("kind") == "text":
            names = re.findall(r"\(\?P<(\w+)>", sp.get("regex") or "")
            # рядок з regex: замінюємо групи значеннями (найпростіший випадок — літерали між групами)
            rx = sp.get("regex") or ""
            s = re.sub(r"\(\?P<(\w+)>[^)]*\)", lambda m: f"{ev(vals.get(m.group(1), '0'), t):.2f}", rx)
            s = s.strip("^$").replace("\\s+", " ").replace("\\s*", "").replace("\\", "")
            _ = names
            return (s + "\r\n").encode()
        endian = sp.get("endian") or "<"
        types = [x.strip() for x in str(self.p.get("types") or "").split(",") if x.strip()]
        if not types:
            types = [str(k) for k in parse_type_names(sp.get("type_names"))] or [""]
        mtype = types[self.i % len(types)]
        fields = [f for f in sp.get("fields", []) if not str(f.get("for") or "").strip() or not mtype or
                  str(f.get("for")).strip() == mtype or _int(f.get("for")) == _int(mtype)]
        sync = bytes.fromhex(sp.get("sync") or "")
        crc_name = sp.get("crc") or ""
        _, cw = checksum(crc_name, b"") if crc_name not in NO_CRC else (None, 0)
        # довжина кадру
        need = len(sync)
        for o, s_ in ((sp.get("len_off"), sp.get("len_size")), (sp.get("type_off"), sp.get("type_size"))):
            if s_:
                need = max(need, int(o or 0) + int(s_))
        for f in fields:
            off = int(f.get("off", 0))
            size = TYPE_SIZE.get(f["type"]) or int(f.get("n") or 1)
            if off >= 0:
                need = max(need, off + size)
        total = int(sp.get("fixed_len") or need + cw) if sp.get("len_mode") == "fixed" else need + cw
        fr = bytearray(total)
        fr[:len(sync)] = sync
        if sp.get("len_mode") != "fixed" and sp.get("len_size"):
            v = total - int(sp.get("len_add") or 0)
            o, s_ = int(sp.get("len_off") or 0), int(sp["len_size"])
            fr[o:o + s_] = max(0, v).to_bytes(s_, "little" if endian == "<" else "big")
        if sp.get("type_size") and mtype:
            o, s_ = int(sp.get("type_off") or 0), int(sp["type_size"])
            fr[o:o + s_] = (_int(mtype) or 0).to_bytes(s_, "little" if endian == "<" else "big")
        for f in fields:
            off = int(f.get("off", 0))
            if off < 0:
                off = total + off
            t_ = f["type"]
            raw = ev(vals.get(f["name"], "0"), t, self.i)
            e = f.get("endian") or endian
            if t_ in ("char", "bytes"):
                n = int(f.get("n") or 1)
                b = str(vals.get(f["name"], "")).encode()[:n] if t_ == "char" else bytes(n)
                fr[off:off + len(b)] = b
                continue
            sc = float(f.get("scale") or 1)
            ad = float(f.get("add") or 0)
            v = (raw - ad) / sc if sc else raw
            if t_ == "bits":
                bit = int(f.get("n") or 0)
                if raw:
                    fr[off] |= 1 << bit
                continue
            if t_ == "u24":
                fr[off:off + 3] = (int(v) & 0xFFFFFF).to_bytes(3, "little" if e == "<" else "big")
                continue
            code = FIELD_TYPES[t_]
            try:
                fr[off:off + TYPE_SIZE[t_]] = struct.pack(e + code, v if code in "fd" else bool(v) if code == "?" else
                                                          max(_lim(code)[0], min(_lim(code)[1], int(round(v)))))
            except struct.error:
                pass
        if cw:
            start = int(sp.get("crc_from") or 0)
            val, _ = checksum(crc_name, bytes(fr[start:total - cw]))
            if random.random() * 100 < float(self.p.get("bad_crc_pct") or 0):
                val ^= 0x5A
            fr[total - cw:] = (val & ((1 << (8 * cw)) - 1)).to_bytes(cw, "little" if (sp.get("crc_endian") or "<") == "<" else "big")
        return bytes(fr)


def _int(x):
    try:
        return int(str(x).strip(), 0)
    except (TypeError, ValueError):
        return None


def _lim(code):
    return {"B": (0, 255), "b": (-128, 127), "H": (0, 65535), "h": (-32768, 32767), "I": (0, 2 ** 32 - 1),
            "i": (-2 ** 31, 2 ** 31 - 1), "Q": (0, 2 ** 64 - 1), "q": (-2 ** 63, 2 ** 63 - 1)}.get(code, (-2 ** 63, 2 ** 64))


GENERATORS = [KvGen, LogGen, NmeaGen, CrsfGen, MavlinkGen, MspGen, SbusGen, IbusGen, SportGen, ModbusGen, SlcanGen,
              CustomGen, RawGen]
from .extra_gens import EXTRA_GENS  # noqa: E402  (після Gen/P/ev — extra_gens їх імпортує)
GENERATORS[-2:-2] = EXTRA_GENS
BY_KEY = {g.key: g for g in GENERATORS}
_ = crc8_dvb_s2
