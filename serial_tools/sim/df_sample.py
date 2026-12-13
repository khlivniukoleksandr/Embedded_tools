"""Справжній за форматом лог ArduPilot DataFlash (.bin) для симулятора: його можна завантажити з «апарата»
по MAVLink (LOG_REQUEST_LIST / LOG_REQUEST_DATA) і відкрити в переглядачі логів.

Політ: зліт, коло радіусом ~60 м, повернення, посадка; батарея просідає, IMU 400 Гц з вібрацією 85 Гц
(і гармонікою) — щоб було що показати в спектрі (FFT)."""
import math
import random
import struct

HEAD = b"\xa3\x95"

# тип, назва, формат, колонки
FORMATS = [
    (128, "FMT", "BBnNZ", "Type,Length,Name,Format,Columns"),
    (129, "PARM", "QNf", "TimeUS,Name,Value"),
    (130, "GPS", "QBIHBcLLefffB", "TimeUS,Status,GMS,GWk,NSats,HDop,Lat,Lng,Alt,Spd,GCrs,VZ,U"),
    (131, "MODE", "QMBB", "TimeUS,Mode,ModeNum,Rsn"),
    (132, "MSG", "QZ", "TimeUS,Message"),
    (133, "ATT", "Qffffff", "TimeUS,DesRoll,Roll,DesPitch,Pitch,DesYaw,Yaw"),
    (134, "BAT", "Qfff", "TimeUS,Volt,Curr,CurrTot"),
    (135, "VIBE", "QfffI", "TimeUS,VibeX,VibeY,VibeZ,Clip"),
    (136, "RCOU", "QHHHH", "TimeUS,C1,C2,C3,C4"),
    (137, "POS", "QLLff", "TimeUS,Lat,Lng,Alt,RelHomeAlt"),
    (138, "IMU", "Qffffff", "TimeUS,GyrX,GyrY,GyrZ,AccX,AccY,AccZ"),
]
PY = {"B": "B", "b": "b", "H": "H", "h": "h", "I": "I", "i": "i", "f": "f", "Q": "Q", "q": "q", "n": "4s", "N": "16s",
      "Z": "64s", "c": "h", "C": "H", "e": "i", "E": "I", "L": "i", "M": "B"}
_STRUCT = {t: struct.Struct("<" + "".join(PY[c] for c in f)) for t, _n, f, _c in FORMATS}


def _rec(t, *vals):
    return HEAD + bytes([t]) + _STRUCT[t].pack(*vals)


def build(lat0=50.4501, lon0=30.5234, seconds=60, imu_seconds=8, seed=7, short=False):
    rnd = random.Random(seed)
    out = bytearray()
    for t, name, f, cols in FORMATS:
        out += _rec(128, t, 3 + _STRUCT[t].size, name.encode(), f.encode(), cols.encode())
    us = 1_000_000
    out += _rec(132, us, b"ArduCopter V4.5.7 (sim)")
    out += _rec(132, us, b"Frame: QUAD/X")
    for name, val in (("RTL_ALT", 1500.0), ("BATT_CAPACITY", 5200.0), ("ATC_RAT_RLL_P", 0.135), ("INS_HNTCH_ENABLE", 0.0),
                      ("INS_GYRO_FILTER", 20.0), ("MOT_SPIN_MIN", 0.15)):
        out += _rec(129, us, name.encode(), val)
    if short:
        seconds, imu_seconds = 12, 2
    k_lon = 111320 * math.cos(math.radians(lat0))
    modes = [(0.0, 0, "STABILIZE"), (seconds * 0.15, 5, "LOITER"), (seconds * 0.7, 6, "RTL"), (seconds * 0.9, 9, "LAND")]
    mi = 0
    used = 0.0
    for k in range(int(seconds * 10)):                 # 10 Гц
        t = k / 10
        tu = us + int(t * 1e6)
        while mi < len(modes) and t >= modes[mi][0]:
            out += _rec(131, tu, modes[mi][1], modes[mi][1], 1)
            mi += 1
        frac = t / seconds
        alt = 25 * min(1.0, frac / 0.1) * (1 - max(0.0, (frac - 0.88) / 0.12))
        ang = 2 * math.pi * max(0.0, (frac - 0.15) / 0.55) if frac < 0.7 else 2 * math.pi
        r = 60 * min(1.0, max(0.0, (frac - 0.15) / 0.05)) * (1 - max(0.0, (frac - 0.7) / 0.2))
        lat = lat0 + r * math.sin(ang) / 111320
        lon = lon0 + r * (1 - math.cos(ang)) / k_lon
        curr = 4 + 14 * (alt > 1) + rnd.uniform(-0.5, 0.5)
        used += curr * 0.1 / 3.6
        volt = 16.6 - 0.0009 * used - 0.012 * curr
        roll = 6 * math.sin(t / 3) + rnd.uniform(-0.4, 0.4)
        pitch = -4 * math.cos(t / 4) + rnd.uniform(-0.4, 0.4)
        yaw = (math.degrees(ang) + 90) % 360
        if k % 2 == 0:
            out += _rec(130, tu, 3 if t > 2 else 1, int(t * 1000) % 604800000, 2340, 14, 72,
                        int(lat * 1e7), int(lon * 1e7), int((180 + alt) * 100), 4.0, yaw, 0.0, 1)
        out += _rec(137, tu, int(lat * 1e7), int(lon * 1e7), 180 + alt, alt)
        out += _rec(133, tu, roll + 0.3, roll, pitch - 0.2, pitch, yaw, yaw)
        out += _rec(134, tu, volt, curr, used)
        out += _rec(135, tu, 12 + 4 * rnd.random(), 13 + 4 * rnd.random(), 18 + 6 * rnd.random(), 0)
        base = 1100 + int(600 * (alt > 1)) + int(20 * math.sin(t))
        out += _rec(136, tu, base + rnd.randint(-15, 15), base + rnd.randint(-15, 15), base + rnd.randint(-15, 15),
                    base + rnd.randint(-15, 15))
        if k == int(seconds * 10 * 0.5):
            out += _rec(132, tu, b"EKF3 IMU0 is using GPS")
    # IMU 400 Гц у середині польоту: вібрація 85 Гц + гармоніка 170 Гц + шум
    t_start = seconds * 0.3
    for n in range(int(imu_seconds * 400)):
        t = t_start + n / 400
        tu = us + int(t * 1e6)
        vib = 0.9 * math.sin(2 * math.pi * 85 * t) + 0.35 * math.sin(2 * math.pi * 170 * t + 0.7)
        out += _rec(138, tu, 0.05 * vib + rnd.gauss(0, 0.01), 0.04 * vib + rnd.gauss(0, 0.01), 0.01 * rnd.gauss(0, 1),
                    1.5 * vib + rnd.gauss(0, 0.2), 1.2 * vib + rnd.gauss(0, 0.2), -9.81 + 2.5 * vib + rnd.gauss(0, 0.3))
    out += _rec(132, us + int(seconds * 1e6), b"Disarming motors")
    return bytes(out)
