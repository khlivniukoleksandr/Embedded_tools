"""Логи польотів без зовнішніх бібліотек: ArduPilot DataFlash (.bin), PX4 ULog (.ulg), MAVLink-телеметрія (.tlog),
Betaflight/INAV blackbox (.bbl/.bfl — через blackbox_decode, якщо встановлено) і довільний CSV.

Результат — FlightLog: ряди (тип повідомлення → час + поля), текстові повідомлення, зміни режимів, трек GPS,
параметри. Час — секунди від початку логу."""
from core.i18n import _T, _TF
import csv
import math
import os
import shutil
import struct
import subprocess
import tempfile


class FlightLog:
    def __init__(self, path, kind):
        self.path = path
        self.kind = kind
        self.series = {}          # "GPS" → {"t": [...], "fields": {"Lat": [...], ...}}
        self.messages = []        # (t, рівень 0..7, текст)
        self.modes = []           # (t, назва)
        self.track = []           # (t, lat, lon, alt)
        self.params = {}
        self.info = {}
        self.events = []          # (t, текст) — arm/disarm, failsafe…
        self.t0 = None

    def add(self, name, t, values):
        s = self.series.get(name)
        if s is None:
            s = self.series[name] = {"t": [], "fields": {k: [] for k in values}}
        n = len(s["t"])
        s["t"].append(t)
        f = s["fields"]
        for k, v in values.items():
            col = f.get(k)
            if col is None:
                col = f[k] = [None] * n
            col.append(v)
        for k, col in f.items():           # поле, якого цього разу не було
            if len(col) <= n:
                col.append(None)

    @property
    def duration(self):
        # ряди з однією точкою (напр. ULog «mission») можуть мати мітку часу не від старту логу — не враховуємо
        ends = [s["t"][-1] for s in self.series.values() if len(s["t"]) > 1] or \
               [s["t"][-1] for s in self.series.values() if s["t"]]
        return max(ends) if ends else 0.0

    def numeric_fields(self):
        """[(ряд, поле)] з числовими значеннями — для вибору на графік."""
        out = []
        for name, s in sorted(self.series.items()):
            for k, col in s["fields"].items():
                if any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in col[:50]):
                    out.append((name, k))
        return out

    def stats(self):
        return {name: (len(s["t"]), len(s["t"]) / max(1e-6, (s["t"][-1] - s["t"][0])) if len(s["t"]) > 1 else 0.0)
                for name, s in self.series.items()}

    def to_csv(self, name, fp):
        s = self.series[name]
        cols = list(s["fields"])
        w = csv.writer(fp)
        w.writerow(["time_s"] + cols)
        for i, t in enumerate(s["t"]):
            w.writerow([f"{t:.6f}"] + ["" if s["fields"][c][i] is None else s["fields"][c][i] for c in cols])

    def summary(self):
        """Короткий підсумок польоту: тривалість, макс. висота/швидкість/струм, мін. напруга, відстань."""
        out = {"duration": self.duration, "messages": len(self.messages), "series": len(self.series)}
        if self.track:
            alts = [p[3] for p in self.track if isinstance(p[3], (int, float))]
            # висота відносно точки старту: у різних форматах це то AMSL, то відносно дому
            out["max_alt"] = max(alts) - alts[0] if alts else None
            d = 0.0
            for a, b in zip(self.track, self.track[1:]):
                d += _dist_m(a[1:3], b[1:3])
            out["distance"] = d
            out["start"] = self.track[0][1:3]
        for name, keys in (("BAT", ("Volt", "Curr")), ("CURR", ("Volt", "Curr")), ("battery_status", ("voltage_v", "current_a")),
                           ("SYS_STATUS", ("voltage_battery", "current_battery"))):
            s = self.series.get(name)
            if s:
                v = [x for x in s["fields"].get(keys[0], []) if isinstance(x, (int, float)) and x > 0]
                c = [x for x in s["fields"].get(keys[1], []) if isinstance(x, (int, float)) and x >= 0]  # −1 = невідомо
                if name == "SYS_STATUS":
                    v = [x / 1000 for x in v]
                    c = [x / 100 for x in c]
                if v:
                    out["min_volt"] = min(v)
                if c:
                    out["max_curr"] = max(c)
                break
        errs = [m for m in self.messages if m[1] <= 3]
        out["errors"] = len(errs)
        return out


def _dist_m(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(h)))


def detect(path):
    with open(path, "rb") as f:
        head = f.read(16)
    ext = os.path.splitext(path)[1].lower()
    if head.startswith(b"ULog\x01\x12\x35"):
        return "ulog"
    if head[:2] == b"\xa3\x95":
        return "dataflash"
    if ext in (".bbl", ".bfl", ".txt") and (head.startswith(b"H Product") or b"Blackbox" in head):
        return "blackbox"
    if ext == ".tlog":
        return "tlog"
    if ext == ".csv":
        return "csv"
    if len(head) >= 9 and head[8] in (0xFD, 0xFE):
        return "tlog"
    raise ValueError(_T("Невідомий формат логу (підтримуються .bin, .ulg, .tlog, .bbl/.bfl, .csv)"))


def load(path, progress=None):
    kind = detect(path)
    fn = {"dataflash": load_dataflash, "ulog": load_ulog, "tlog": load_tlog, "blackbox": load_blackbox,
          "csv": load_csv}[kind]
    return fn(path, progress)


# ====================================== ArduPilot DataFlash ======================================
DF_FMT = {"b": ("b", None), "B": ("B", None), "h": ("h", None), "H": ("H", None), "i": ("i", None), "I": ("I", None),
          "f": ("f", None), "d": ("d", None), "n": ("4s", "s"), "N": ("16s", "s"), "Z": ("64s", "s"),
          "c": ("h", 0.01), "C": ("H", 0.01), "e": ("i", 0.01), "E": ("I", 0.01), "L": ("i", 1e-7), "M": ("B", None),
          "q": ("q", None), "Q": ("Q", None), "a": ("32h", "a")}
SEV_AP = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7}


def load_dataflash(path, progress=None):
    log = FlightLog(path, "dataflash")
    with open(path, "rb") as f:
        data = f.read()
    # FMT сам себе описує: заголовок (3 байти) + Type, Length, Name[4], Format[16], Columns[64]
    fmts = {128: {"name": "FMT", "st": struct.Struct("<BB4s16s64s"), "cols": ["Type", "Length", "Name", "Format", "Columns"],
                  "conv": [None, None, "s", "s", "s"], "len": 89}}
    n = len(data)
    i = 0
    mode_names = {}
    tracks = {}
    t_first = None
    last_report = 0
    bad = 0
    while i + 3 <= n:
        if data[i] != 0xA3 or data[i + 1] != 0x95:
            j = data.find(b"\xa3\x95", i + 1)
            if j < 0:
                break
            bad += j - i
            i = j
            continue
        typ = data[i + 2]
        fm = fmts.get(typ)
        if fm is None or i + fm["len"] > n:
            i += 1
            bad += 1
            continue
        try:
            vals = fm["st"].unpack_from(data, i + 3)
        except struct.error:
            break
        i += fm["len"]
        if typ == 128:
            t_, ln, name, fmt, cols = vals
            name = name.rstrip(b"\0").decode("ascii", "replace")
            fmt = fmt.rstrip(b"\0").decode("ascii", "replace")
            cols = cols.rstrip(b"\0").decode("ascii", "replace").split(",")
            spec, conv = "<", []
            ok = True
            for ch in fmt:
                d = DF_FMT.get(ch)
                if d is None:
                    ok = False
                    break
                spec += d[0]
                conv.append(d[1])
            if ok:
                st = struct.Struct(spec)
                if st.size + 3 == ln:
                    fmts[t_] = {"name": name, "st": st, "cols": cols, "conv": conv, "len": ln, "fmt": fmt}
            continue
        name, cols, conv = fm["name"], fm["cols"], fm["conv"]
        rec = {}
        k = 0
        for c, cv in zip(cols, conv):
            if cv == "a":
                rec[c] = list(vals[k:k + 32])
                k += 32
                continue
            v = vals[k]
            k += 1
            if cv == "s":
                v = v.split(b"\0")[0].decode("utf-8", "replace")
            elif cv is not None:
                v = v * cv
            rec[c] = v
        tus = rec.get("TimeUS")
        if tus is None and "TimeMS" in rec:
            tus = rec["TimeMS"] * 1000
        if tus is None:
            if name == "PARM":
                log.params[rec.get("Name", "")] = rec.get("Value")
            elif name in ("VER", "MSG"):
                pass
            else:
                continue
        if tus is not None:
            if t_first is None and tus > 0:
                t_first = tus
            t = (tus - (t_first or 0)) / 1e6
        else:
            t = 0.0
        if name == "PARM":
            log.params[rec.get("Name", "")] = rec.get("Value")
            continue
        if name == "MSG":
            txt = rec.get("Message", "")
            low = txt.lower()
            # PreArm/Arm: — перевірки перед озброєнням (попередження), а не збій у польоті
            lvl = 4 if low.startswith(("prearm", "arm:")) else \
                3 if any(w in low for w in ("error", "fail", "crash", "bad ")) else \
                4 if any(w in low for w in ("warn", "low", "failsafe")) else 6
            log.messages.append((t, lvl, txt))
            continue
        if name == "MODE":
            m = rec.get("Mode")
            log.modes.append((t, mode_names.get(m) or str(rec.get("ModeNum", m))))
        elif name == "ERR":
            log.messages.append((t, 3, _TF("ERR підсистема {0}, код {1}", rec.get("Subsys"), rec.get("ECode"))))
        elif name == "EV":
            log.events.append((t, _TF("подія {0}", rec.get("Id"))))
        elif name in ("GPS", "POS"):
            lat, lon = rec.get("Lat"), rec.get("Lng")
            if lat and lon and (name == "POS" or rec.get("Status", 3) >= 3) and (name == "POS" or rec.get("I", 0) == 0):
                tracks.setdefault(name, []).append((t, lat, lon, rec.get("RelHomeAlt", rec.get("Alt"))))
        elif name == "VER":
            log.info.update({k: v for k, v in rec.items() if k != "TimeUS"})
        rec.pop("TimeUS", None)
        log.add(name, t, rec)
        if progress and i - last_report > 1_000_000:
            last_report = i
            progress(i / n)
    # оцінка позиції (POS) точніша й частіша за сирий GPS
    log.track = tracks.get("POS") or tracks.get("GPS") or []
    _ap_mode_names(log)
    log.info["skipped_bytes"] = bad
    log.info["format"] = "ArduPilot DataFlash"
    return log


def _ap_mode_names(log):
    """MODE.Mode — номер; назва залежить від типу апарата (з повідомлення VER / MSG «ArduCopter V4…»)."""
    from serial_tools.protocols.mavlink import defs
    veh = ""
    for _t, _l, txt in log.messages[:30]:
        for k in ("ArduCopter", "ArduPlane", "ArduRover", "ArduSub", "Rover", "Copter", "Plane"):
            if k in txt:
                veh = k
                break
        if veh:
            break
    enum = {"ArduCopter": "COPTER_MODE", "Copter": "COPTER_MODE", "ArduPlane": "PLANE_MODE", "Plane": "PLANE_MODE",
            "ArduRover": "ROVER_MODE", "Rover": "ROVER_MODE", "ArduSub": "SUB_MODE"}.get(veh)
    names = defs()["enums"].get(enum) or {}
    if names:
        log.modes = [(t, names.get(int(m), m) if str(m).isdigit() else m) for t, m in log.modes]
    log.info["vehicle"] = veh


# ====================================== PX4 ULog ======================================
UL_TYPES = {"int8_t": ("b", 1), "uint8_t": ("B", 1), "int16_t": ("h", 2), "uint16_t": ("H", 2), "int32_t": ("i", 4),
            "uint32_t": ("I", 4), "int64_t": ("q", 8), "uint64_t": ("Q", 8), "float": ("f", 4), "double": ("d", 8),
            "bool": ("?", 1), "char": ("c", 1)}
PX4_NAV_STATE = {0: "MANUAL", 1: "ALTCTL", 2: "POSCTL", 3: "AUTO.MISSION", 4: "AUTO.LOITER", 5: "AUTO.RTL",
                 10: "ACRO", 12: "DESCEND", 13: "TERMINATION", 14: "OFFBOARD", 15: "STAB", 17: "AUTO.TAKEOFF",
                 18: "AUTO.LAND", 19: "AUTO.FOLLOW", 20: "AUTO.PRECLAND", 21: "ORBIT", 22: "AUTO.VTOL_TAKEOFF"}


def _ul_parse_format(fmt_str):
    name, _, body = fmt_str.partition(":")
    fields = []
    for item in body.split(";"):
        item = item.strip()
        if not item:
            continue
        typ, _, fname = item.rpartition(" ")
        arr = 0
        if "[" in typ:
            typ, n = typ[:-1].split("[")
            arr = int(n)
        fields.append((typ, fname, arr))
    return name, fields


def _ul_compile(name, formats, cache):
    """Формат → (struct, список (ім'я_поля, кількість_елементів, вкладений?))."""
    if name in cache:
        return cache[name]
    spec = "<"
    layout = []
    for typ, fname, arr in formats[name]:
        n = max(1, arr)
        if typ in UL_TYPES:
            code = UL_TYPES[typ][0]
            if typ == "char" and arr:
                spec += f"{arr}s"
                layout.append((fname, 1, "str"))
            else:
                spec += f"{n}{code}" if n > 1 else code
                layout.append((fname, n, None))
        else:
            sub_st, sub_lay = _ul_compile(typ, formats, cache)
            for k in range(n):
                spec += sub_st.format[1:]
                pref = f"{fname}[{k}]" if arr else fname
                layout.append((pref, sub_lay, "nested"))
    st = struct.Struct(spec)
    cache[name] = (st, layout)
    return cache[name]


def _ul_flatten(vals, layout, out, prefix=""):
    i = 0
    for fname, n, kind in layout:
        if fname.startswith("_padding"):
            if kind == "nested":
                i += _ul_count(n)
            else:
                i += n
            continue
        key = prefix + fname
        if kind == "nested":
            c = _ul_count(n)
            _ul_flatten(vals[i:i + c], n, out, key + ".")
            i += c
        elif kind == "str":
            out[key] = vals[i].split(b"\0")[0].decode("utf-8", "replace")
            i += 1
        elif n > 1:
            for k in range(n):
                out[f"{key}[{k}]"] = vals[i + k]
            i += n
        else:
            out[key] = vals[i]
            i += 1
    return out


def _ul_count(layout):
    c = 0
    for _f, n, kind in layout:
        c += _ul_count(n) if kind == "nested" else n if kind is None else 1
    return c


def load_ulog(path, progress=None):
    log = FlightLog(path, "ulog")
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"ULog\x01\x12\x35"):
        raise ValueError(_T("Це не ULog"))
    t_start = struct.unpack_from("<Q", data, 8)[0]
    i = 16
    n = len(data)
    formats, subs, cache = {}, {}, {}
    last_report = 0
    while i + 3 <= n:
        size, mtype = struct.unpack_from("<HB", data, i)
        body = data[i + 3:i + 3 + size]
        i += 3 + size
        if len(body) < size:
            break
        c = chr(mtype)
        if c == "F":
            name, fields = _ul_parse_format(body.decode("ascii", "replace"))
            formats[name] = fields
        elif c == "A":
            multi, mid = struct.unpack_from("<BH", body, 0)
            mname = body[3:].decode("ascii", "replace")
            subs[mid] = (mname, multi)
        elif c == "D":
            mid = struct.unpack_from("<H", body, 0)[0]
            sub = subs.get(mid)
            if sub is None:
                continue
            mname, multi = sub
            try:
                st, layout = _ul_compile(mname, formats, cache)
                payload = body[2:]
                if len(payload) < st.size:
                    # логер PX4 не записує вирівнювання (_padding) у кінці повідомлення
                    payload = payload + bytes(st.size - len(payload))
                vals = st.unpack_from(payload, 0)
            except (KeyError, struct.error):
                continue
            rec = _ul_flatten(vals, layout, {})
            ts = rec.pop("timestamp", None)
            if ts is None:
                continue
            t = (ts - t_start) / 1e6
            key = mname if multi == 0 else f"{mname}[{multi}]"
            log.add(key, t, rec)
            if mname == "vehicle_status" and "nav_state" in rec:
                ns = rec["nav_state"]
                if not log.modes or log.modes[-1][1] != PX4_NAV_STATE.get(ns, str(ns)):
                    log.modes.append((t, PX4_NAV_STATE.get(ns, str(ns))))
            elif mname == "vehicle_global_position" and multi == 0:
                log.track.append((t, rec.get("lat"), rec.get("lon"), rec.get("alt")))
            elif mname == "vehicle_gps_position" and multi == 0 and not any(True for _ in log.series.get("vehicle_global_position", {}).get("t", [])):
                lat, lon = rec.get("lat", rec.get("latitude_deg")), rec.get("lon", rec.get("longitude_deg"))
                alt = rec.get("alt", rec.get("altitude_msl_m"))
                if isinstance(lat, int) and abs(lat) > 1000:            # старий формат: 1e-7 град, висота в мм
                    lat, lon = lat / 1e7, lon / 1e7
                    alt = alt / 1000 if isinstance(alt, int) else alt
                if lat and lon:
                    log.track.append((t, lat, lon, alt))
        elif c in ("L", "C"):
            if c == "L":
                lvl, ts = struct.unpack_from("<BQ", body, 0)
                txt = body[9:]
            else:
                lvl, _tag, ts = struct.unpack_from("<BHQ", body, 0)
                txt = body[11:]
            lv = lvl - 0x30 if lvl >= 0x30 else lvl
            log.messages.append(((ts - t_start) / 1e6, lv, txt.decode("utf-8", "replace")))
        elif c == "I":
            kl = body[0]
            key = body[1:1 + kl].decode("ascii", "replace")
            typ, _, k = key.rpartition(" ")
            raw = body[1 + kl:]
            if typ.startswith("char"):
                log.info[k] = raw.decode("utf-8", "replace")
            elif typ in UL_TYPES:
                try:
                    log.info[k] = struct.unpack_from("<" + UL_TYPES[typ][0], raw)[0]
                except struct.error:
                    pass
        elif c == "P":
            kl = body[0]
            key = body[1:1 + kl].decode("ascii", "replace")
            typ, _, k = key.rpartition(" ")
            raw = body[1 + kl:]
            try:
                log.params[k] = struct.unpack_from("<" + ("f" if typ == "float" else "i"), raw)[0]
            except struct.error:
                pass
        elif c == "O":
            log.events.append((None, _T("пропуск даних у лозі (dropout)")))
        if progress and i - last_report > 1_000_000:
            last_report = i
            progress(i / n)
    log.track = [p for p in log.track if p[1] and p[2]]
    log.info["format"] = "PX4 ULog"
    return log


# ====================================== MAVLink tlog ======================================
def load_tlog(path, progress=None):
    from serial_tools.protocols.mavlink import MavlinkDecoder
    log = FlightLog(path, "tlog")
    with open(path, "rb") as f:
        data = f.read()
    dec = MavlinkDecoder()
    i, n = 0, len(data)
    t_first = None
    last_report = 0
    while i + 9 < n:
        ts_us = struct.unpack_from(">Q", data, i)[0]
        m = data[i + 8]
        if m == 0xFD and i + 9 < n:
            total = 12 + data[i + 9] + (13 if i + 10 < n and data[i + 10] & 1 else 0)
        elif m == 0xFE:
            total = 8 + data[i + 9]
        else:
            i += 1
            continue
        frame = data[i + 8:i + 8 + total]
        i += 8 + total
        if t_first is None:
            t_first = ts_us
        t = (ts_us - t_first) / 1e6
        for msg in dec.feed(frame, t):
            f = msg.fields
            nm = msg.type
            vals = {k: v for k, v in f.items() if isinstance(v, (int, float, str))}
            log.add(nm, t, vals)
            if nm == "STATUSTEXT":
                log.messages.append((t, int(f.get("severity", 6)), f.get("text", "")))
            elif nm == "HEARTBEAT" and f.get("type") not in (6,):
                v = dec.state["vehicles"].get(tuple(int(x) for x in msg.src.split(":")))
                md = v.get("mode") if v else None
                if md and (not log.modes or log.modes[-1][1] != md):
                    log.modes.append((t, md))
            elif nm == "GLOBAL_POSITION_INT" and f.get("lat"):
                log.track.append((t, f["lat"] / 1e7, f["lon"] / 1e7, f["relative_alt"] / 1000))
            elif nm == "PARAM_VALUE":
                log.params[f.get("param_id", "")] = f.get("param_value")
        if progress and i - last_report > 1_000_000:
            last_report = i
            progress(i / n)
    log.info["format"] = _T("MAVLink-телеметрія (tlog)")
    return log


# ====================================== Blackbox / CSV ======================================
def blackbox_tool():
    return shutil.which("blackbox_decode") or shutil.which("blackbox_decode.exe")


def load_blackbox(path, progress=None):
    tool = blackbox_tool()
    if not tool:
        raise RuntimeError(_T("Для .bbl/.bfl потрібна утиліта blackbox_decode (blackbox-tools від Betaflight). "
                              "Встановіть її й додайте в PATH, або відкрийте CSV, експортований з Blackbox Explorer."))
    out = tempfile.mkdtemp(prefix="bbl_")
    shutil.copy(path, out)
    local = os.path.join(out, os.path.basename(path))
    r = subprocess.run([tool, "--merge-gps", local], capture_output=True, text=True, timeout=600)
    csvs = sorted(f for f in os.listdir(out) if f.endswith(".csv") and not f.endswith(".gps.csv") and ".event" not in f)
    if not csvs:
        raise RuntimeError(_TF("blackbox_decode не створив CSV: {0}", (r.stderr or r.stdout)[-400:]))
    log = load_csv(os.path.join(out, csvs[0]), progress, time_col="time (us)", time_scale=1e-6)
    log.kind, log.path = "blackbox", path
    log.info["format"] = "Betaflight / INAV blackbox"
    log.info["sessions"] = len(csvs)
    shutil.rmtree(out, ignore_errors=True)
    return log


def load_csv(path, progress=None, time_col=None, time_scale=None):
    log = FlightLog(path, "csv")
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rd = csv.reader(f)
        header = [h.strip() for h in next(rd)]
        tcol = None
        cands = [time_col] if time_col else []
        cands += ["time (us)", "time_us", "TimeUS", "timestamp", "time_s", "time", "t", "Time"]
        for c in cands:
            if c in header:
                tcol = header.index(c)
                break
        scale = time_scale
        if scale is None and tcol is not None:
            h = header[tcol].lower()
            scale = 1e-6 if "us" in h or h == "timestamp" else 1e-3 if "ms" in h else 1.0
        t0 = None
        for k, row in enumerate(rd):
            if not row:
                continue
            vals = {}
            for h, v in zip(header, row):
                v = v.strip()
                try:
                    vals[h] = float(v) if v else None
                except ValueError:
                    vals[h] = v
            if tcol is not None and isinstance(vals.get(header[tcol]), float):
                tv = vals.pop(header[tcol]) * scale
                t0 = tv if t0 is None else t0
                t = tv - t0
            else:
                t = float(k)
            log.add("CSV", t, vals)
    s = log.series.get("CSV", {"fields": {}})
    lat = next((k for k in s["fields"] if k.lower() in ("lat", "latitude", "gps_coord[0]")), None)
    lon = next((k for k in s["fields"] if k.lower() in ("lon", "lng", "longitude", "gps_coord[1]")), None)
    if lat and lon:
        for t, la, lo in zip(s["t"], s["fields"][lat], s["fields"][lon]):
            if isinstance(la, float) and isinstance(lo, float) and la and lo:
                if abs(la) > 1000:
                    la, lo = la / 1e7, lo / 1e7
                log.track.append((t, la, lo, None))
    log.info["format"] = "CSV"
    return log


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()

