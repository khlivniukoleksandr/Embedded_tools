"""Декодер логів Blackbox (Betaflight / INAV / Cleanflight: .bbl, .bfl, .txt) без зовнішніх утиліт.

Формат: текстові рядки заголовка «H назва:значення» описують поля кадрів (імена, знак, предиктор, кодування),
далі — двійкові кадри: I (повний), P (різниця з передбаченням від попередніх), S (повільні: режими, failsafe),
G (GPS), H (дім GPS), E (події). В одному файлі може бути кілька записів (сесій), кожен зі своїм заголовком.

Кодування й предиктори — як у blackbox-tools (src/parser.c, src/decoders.c) і blackbox.c прошивки.
Пошкоджені кадри відкидаються: після кожного кадру має йти байт-маркер наступного кадру, а номер ітерації й час
головних кадрів мають рости правдоподібно; після збою P-кадри ігноруються до наступного I-кадру."""
from core.i18n import _T, _TF
from array import array
import re
import struct

MARKER = b"H Product:Blackbox flight data recorder"
FRAME_TYPES = b"IPGHSE"

# кодування
SIGNED_VB, UNSIGNED_VB, NEG_14BIT, TAG8_8SVB, TAG2_3S32, TAG8_4S16, NULL, TAG2_3SVARIABLE = 0, 1, 3, 6, 7, 8, 9, 10
# предиктори
P_ZERO, P_PREV, P_LINE, P_AVG2, P_MINTHR, P_MOTOR0, P_INC, P_HOME, P_1500, P_VBATREF, P_LASTTIME, P_MINMOTOR = range(12)

MAX_ITER_JUMP = 500 * 10          # як у blackbox-tools
MAX_TIME_JUMP = 10 * 1000000      # 10 с у мікросекундах

AXES3 = ("roll", "pitch", "yaw")
AXES4 = ("roll", "pitch", "yaw", "throttle")
AXIS_NAMED = {"axisP": AXES3, "axisI": AXES3, "axisD": AXES3, "axisF": AXES3, "gyroADC": AXES3,
              "gyroUnfilt": AXES3, "accSmooth": ("x", "y", "z"), "magADC": ("x", "y", "z"),
              "setpoint": AXES4, "rcCommand": AXES4, "rcCommands": AXES4}

EVENT_NAMES = {0: "sync beep", 13: "in-flight adjustment", 14: "logging resume", 15: "disarm", 30: "flight mode",
               255: "log end"}


class BlackboxError(ValueError):
    pass


def sessions(data):
    """[(початок, кінець)] записів у файлі — кожен починається з рядка «H Product:…»."""
    starts = [m.start() for m in re.finditer(re.escape(MARKER), data)]
    return [(s, starts[i + 1] if i + 1 < len(starts) else len(data)) for i, s in enumerate(starts)]


def parse_header(data, pos, end):
    """Рядки «H name:value» → (словник, позиція першого кадру)."""
    hdr = {}
    while pos < end and data[pos:pos + 2] == b"H ":
        nl = data.find(b"\n", pos, end)
        if nl < 0:
            nl = end
        line = data[pos + 2:nl].decode("latin-1").rstrip("\r")
        name, _s, value = line.partition(":")
        hdr[name.strip()] = value.strip()
        pos = nl + 1
    return hdr, pos


def _ints(s, n=None):
    out = []
    for x in (s or "").split(","):
        x = x.strip()
        try:
            out.append(int(x, 0))
        except ValueError:
            out.append(0)
    if n is not None:
        out = (out + [0] * n)[:n]
    return out


class FrameDef:
    def __init__(self, names, signed, predictor, encoding):
        n = len(names)
        self.names = names
        self.signed = _ints(signed, n) if isinstance(signed, str) else list(signed)
        self.predictor = _ints(predictor, n) if isinstance(predictor, str) else list(predictor)
        self.encoding = _ints(encoding, n) if isinstance(encoding, str) else list(encoding)
        self.ops = self._plan()

    def _plan(self):
        """Групування полів за кодуваннями: [(кодування, [індекси полів])]."""
        ops, i, n = [], 0, len(self.names)
        enc = self.encoding
        while i < n:
            e = enc[i]
            if e == TAG8_8SVB:
                j = i + 1
                while j < n and j < i + 8 and enc[j] == TAG8_8SVB:
                    j += 1
                ops.append((e, list(range(i, j))))
                i = j
            elif e in (TAG2_3S32, TAG2_3SVARIABLE):
                ops.append((e, list(range(i, min(n, i + 3)))))
                i += 3
            elif e == TAG8_4S16:
                ops.append((e, list(range(i, min(n, i + 4)))))
                i += 4
            else:
                ops.append((e, [i]))
                i += 1
        return ops


def frame_defs(hdr):
    defs = {}
    for t in "IGHS":
        names = hdr.get(f"Field {t} name")
        if names:
            names = [x.strip() for x in names.split(",")]
            defs[t] = FrameDef(names, hdr.get(f"Field {t} signed", ""), hdr.get(f"Field {t} predictor", ""),
                               hdr.get(f"Field {t} encoding", ""))
    if "I" in defs and hdr.get("Field P predictor"):
        i = defs["I"]
        defs["P"] = FrameDef(i.names, i.signed, hdr.get("Field P predictor"), hdr.get("Field P encoding", ""))
    return defs


def _sx(v, bits):
    """Розширення знака bits-бітного числа."""
    m = 1 << (bits - 1)
    return (v & (m - 1)) - (v & m)


class _Stream:
    """Читання двійкових кадрів. Вихід за межі → EOFError (кадр відкидається)."""
    __slots__ = ("d", "p", "end")

    def __init__(self, data, pos, end):
        self.d, self.p, self.end = data, pos, end

    def byte(self):
        p = self.p
        if p >= self.end:
            raise EOFError
        self.p = p + 1
        return self.d[p]

    def uvb(self):
        d, p, end = self.d, self.p, self.end
        result = shift = 0
        for _k in range(5):
            if p >= end:
                raise EOFError
            b = d[p]
            p += 1
            result |= (b & 0x7F) << shift
            if b < 0x80:
                self.p = p
                return result
            shift += 7
        self.p = p
        raise ValueError("bad VB")

    def svb(self):
        u = self.uvb()
        return (u >> 1) ^ -(u & 1)

    def read(self, n):
        p = self.p
        if p + n > self.end:
            raise EOFError
        self.p = p + n
        return self.d[p:p + n]


def _read_values(s, fd, raw, data_version=2):
    """Сирі (до передбачення) значення полів кадру в raw[]."""
    for enc, idx in fd.ops:
        if enc == SIGNED_VB:
            raw[idx[0]] = s.svb()
        elif enc == UNSIGNED_VB:
            raw[idx[0]] = s.uvb()
        elif enc == NEG_14BIT:
            raw[idx[0]] = -_sx(s.uvb() & 0x3FFF, 14)
        elif enc == NULL:
            raw[idx[0]] = 0
        elif enc == TAG8_8SVB:
            if len(idx) == 1:
                raw[idx[0]] = s.svb()
            else:
                head = s.byte()
                for k, fi in enumerate(idx):
                    raw[fi] = s.svb() if head & (1 << k) else 0
        elif enc == TAG2_3S32:
            vals = _tag2_3s32(s)
            for k, fi in enumerate(idx):
                raw[fi] = vals[k]
        elif enc == TAG2_3SVARIABLE:
            vals = _tag2_3svariable(s)
            for k, fi in enumerate(idx):
                raw[fi] = vals[k]
        elif enc == TAG8_4S16:
            vals = _tag8_4s16(s) if data_version >= 2 else _tag8_4s16_v1(s)
            for k, fi in enumerate(idx):
                raw[fi] = vals[k]
        else:
            raise ValueError(f"encoding {enc}")


def _var3(s, lead):
    """Три значення змінної ширини (8/16/24/32 біти), ширини — по 2 біти в lead."""
    out = []
    for _k in range(3):
        w = lead & 3
        if w == 0:
            out.append(_sx(s.byte(), 8))
        elif w == 1:
            b = s.read(2)
            out.append(_sx(b[0] | b[1] << 8, 16))
        elif w == 2:
            b = s.read(3)
            out.append(_sx(b[0] | b[1] << 8 | b[2] << 16, 24))
        else:
            b = s.read(4)
            out.append(_sx(b[0] | b[1] << 8 | b[2] << 16 | b[3] << 24, 32))
        lead >>= 2
    return out


def _tag2_3s32(s):
    lead = s.byte()
    sel = lead >> 6
    if sel == 0:
        return [_sx((lead >> 4) & 3, 2), _sx((lead >> 2) & 3, 2), _sx(lead & 3, 2)]
    if sel == 1:
        b = s.byte()
        return [_sx(lead & 0x0F, 4), _sx(b >> 4, 4), _sx(b & 0x0F, 4)]
    if sel == 2:
        b1, b2 = s.byte(), s.byte()
        return [_sx(lead & 0x3F, 6), _sx(b1 & 0x3F, 6), _sx(b2 & 0x3F, 6)]
    return _var3(s, lead)


def _tag2_3svariable(s):
    lead = s.byte()
    sel = lead >> 6
    if sel == 0:
        return [_sx((lead >> 4) & 3, 2), _sx((lead >> 2) & 3, 2), _sx(lead & 3, 2)]
    if sel == 1:            # 5 + 5 + 4 біти
        b = s.byte()
        return [_sx((lead & 0x3E) >> 1, 5), _sx(((lead & 0x01) << 4) | (b >> 4), 5), _sx(b & 0x0F, 4)]
    if sel == 2:            # 8 + 7 + 7 біт
        b1, b2 = s.byte(), s.byte()
        return [_sx(((lead & 0x3F) << 2) | (b1 >> 6), 8), _sx(((b1 & 0x3F) << 1) | (b2 >> 7), 7), _sx(b2 & 0x7F, 7)]
    return _var3(s, lead)


def _tag8_4s16(s):
    sel = s.byte()
    out = []
    nib = 0
    buf = 0
    for _k in range(4):
        w = sel & 3
        if w == 0:
            out.append(0)
        elif w == 1:                       # 4 біти
            if nib == 0:
                buf = s.byte()
                out.append(_sx(buf >> 4, 4))
                nib = 1
            else:
                out.append(_sx(buf & 0x0F, 4))
                nib = 0
        elif w == 2:                       # 8 біт
            if nib == 0:
                out.append(_sx(s.byte(), 8))
            else:
                c = (buf << 4) & 0xFF
                buf = s.byte()
                out.append(_sx(c | (buf >> 4), 8))
        else:                              # 16 біт
            if nib == 0:
                c1, c2 = s.byte(), s.byte()
                out.append(_sx((c1 << 8) | c2, 16))
            else:
                c1, c2 = s.byte(), s.byte()
                out.append(_sx(((buf << 12) | (c1 << 4) | (c2 >> 4)) & 0xFFFF, 16))
                buf = c2
        sel >>= 2
    return out


def _tag8_4s16_v1(s):
    sel = s.byte()
    out = []
    for _k in range(4):
        w = sel & 3
        if w == 0:
            out.append(0)
        elif w == 1:
            out.append(_sx(s.byte() & 0x0F, 4))
        elif w == 2:
            out.append(_sx(s.byte(), 8))
        else:
            c1, c2 = s.byte(), s.byte()
            out.append(_sx(c1 | (c2 << 8), 16))
        sel >>= 2
    return out


def _predict(fd, raw, cur, prev, prev2, skipped, ctx, home=None, last_time=0):
    signed = fd.signed
    names = fd.names
    for i, p in enumerate(fd.predictor):
        v = raw[i]
        if p == P_ZERO:
            pass
        elif p == P_PREV:
            if prev is not None:
                v += prev[i]
        elif p == P_LINE:
            if prev is not None:
                v += 2 * prev[i] - prev2[i]
        elif p == P_AVG2:
            if prev is not None:
                a = prev[i] + prev2[i]
                v += int(a / 2) if signed[i] else a // 2
        elif p == P_MINTHR:
            v += ctx["minthrottle"]
        elif p == P_MOTOR0:
            m0 = ctx["motor0"]
            if m0 is not None and m0 < i:
                v += cur[m0]
        elif p == P_INC:
            v += skipped + 1
            if prev is not None:
                v += prev[i]
        elif p == P_HOME:
            if home is not None:
                v += home[1] if names[i].endswith("[1]") else home[0]
        elif p == P_1500:
            v += 1500
        elif p == P_VBATREF:
            v += ctx["vbatref"]
        elif p == P_LASTTIME:
            v += last_time
        elif p == P_MINMOTOR:
            v += ctx["minmotor"]
        # ширина 32 біти, як у прошивці
        v &= 0xFFFFFFFF
        if signed[i] and v & 0x80000000:
            v -= 0x100000000
        cur[i] = v
    return cur


class Session:
    """Один запис: заголовок і розібрані кадри."""

    def __init__(self, hdr):
        self.hdr = hdr
        self.main_names = []
        self.cols = []          # по масиву array('q') на поле головних кадрів (I/P) — компактно для мільйонів точок
        self.slow = []          # (час, [значення])
        self.gps = []           # (час, [значення])
        self.events = []        # (час, тип, дані)
        self.stats = {"I": 0, "P": 0, "S": 0, "G": 0, "H": 0, "E": 0, "corrupt": 0}
        self.slow_names = []
        self.gps_names = []

    @property
    def firmware(self):
        return self.hdr.get("Firmware revision", "") or self.hdr.get("Firmware type", "")

    def fw_major(self):
        """Основна версія Betaflight (3, 4, 2025…) або 0, якщо невідомо / інша прошивка."""
        m = re.search(r"Betaflight\s+(\d+)", self.firmware)
        return int(m.group(1)) if m else 0


def decode_session(data, start, end, progress=None):
    hdr, pos = parse_header(data, start, end)
    defs = frame_defs(hdr)
    if "I" not in defs:
        raise BlackboxError(_T("У заголовку Blackbox немає опису I-кадрів"))
    sess = Session(hdr)
    fi = defs["I"]
    fp = defs.get("P")
    sess.main_names = fi.names
    sess.cols = [array("q") for _k in fi.names]
    cols_append = [c.append for c in sess.cols]
    sess.slow_names = defs["S"].names if "S" in defs else []
    sess.gps_names = defs["G"].names if "G" in defs else []
    version = int(hdr.get("Data version", "2") or 2)
    i_interval = max(1, int(hdr.get("I interval", "1") or 1))
    pnum, pden = 1, 1
    pi = hdr.get("P interval", "")
    if "/" in pi:
        pnum, pden = (max(1, int(x)) for x in pi.split("/", 1))
    elif pi.strip().isdigit():
        pden = max(1, int(pi))
    mo = _ints(hdr.get("motorOutput", ""))
    ctx = {"minthrottle": int(hdr.get("minthrottle", "1150") or 1150),
           "vbatref": int(hdr.get("vbatref", "0") or 0),
           "minmotor": mo[0] if mo else 0,
           "motor0": fi.names.index("motor[0]") if "motor[0]" in fi.names else None}
    it_idx = fi.names.index("loopIteration") if "loopIteration" in fi.names else 0
    t_idx = fi.names.index("time") if "time" in fi.names else 1

    def should_have(i):
        return (i % i_interval + pnum - 1) % pden < pnum

    s = _Stream(data, pos, end)
    n = len(fi.names)
    raw = [0] * n
    prev = prev2 = None
    valid = False
    last_iter = -1
    last_time = None
    home = None
    gprev = None
    gdef, hdef, sdef = defs.get("G"), defs.get("H"), defs.get("S")
    span = max(1, end - pos)
    next_report = pos + span // 50
    while s.p < end:
        if progress and s.p >= next_report:
            progress((s.p - pos) / span)
            next_report = s.p + span // 50
        fstart = s.p
        kind = data[fstart]
        s.p += 1
        try:
            if kind == 0x49:            # I
                _read_values(s, fi, raw, version)
                cur = _predict(fi, raw, [0] * n, None, None, 0, ctx)
                ok = _next_ok(data, s.p, end)
                if ok:
                    it, tm = cur[it_idx], cur[t_idx]
                    if valid and last_time is not None and (it < last_iter or it > last_iter + MAX_ITER_JUMP
                                                           or tm < last_time or tm > last_time + MAX_TIME_JUMP):
                        # стрибок — але I-кадр самодостатній: починаємо потік заново
                        pass
                    for ap, v in zip(cols_append, cur):
                        ap(v)
                    sess.stats["I"] += 1
                    prev = prev2 = cur
                    valid = True
                    last_iter, last_time = it, tm
                else:
                    raise ValueError("I")
            elif kind == 0x50:          # P
                if fp is None:
                    raise ValueError("P")
                _read_values(s, fp, raw, version)
                if not _next_ok(data, s.p, end):
                    raise ValueError("P")
                if not valid:
                    continue
                skipped = 0
                if last_iter >= 0:
                    k = last_iter + 1
                    while not should_have(k) and skipped < MAX_ITER_JUMP:
                        skipped += 1
                        k += 1
                cur = _predict(fp, raw, [0] * n, prev, prev2, skipped, ctx)
                it, tm = cur[it_idx], cur[t_idx]
                if it < last_iter or it > last_iter + MAX_ITER_JUMP or tm < last_time or tm > last_time + MAX_TIME_JUMP:
                    valid = False
                    sess.stats["corrupt"] += 1
                    continue
                for ap, v in zip(cols_append, cur):
                    ap(v)
                sess.stats["P"] += 1
                prev2, prev = prev, cur
                last_iter, last_time = it, tm
            elif kind == 0x53 and sdef:   # S
                r = [0] * len(sdef.names)
                _read_values(s, sdef, r, version)
                if not _next_ok(data, s.p, end):
                    raise ValueError("S")
                sess.slow.append((last_time, _predict(sdef, r, [0] * len(r), None, None, 0, ctx)))
                sess.stats["S"] += 1
            elif kind == 0x48 and hdef:   # H — дім GPS
                r = [0] * len(hdef.names)
                _read_values(s, hdef, r, version)
                if not _next_ok(data, s.p, end):
                    raise ValueError("H")
                home = _predict(hdef, r, [0] * len(r), None, None, 0, ctx)
                sess.stats["H"] += 1
            elif kind == 0x47 and gdef:   # G
                r = [0] * len(gdef.names)
                _read_values(s, gdef, r, version)
                if not _next_ok(data, s.p, end):
                    raise ValueError("G")
                g = _predict(gdef, r, [0] * len(r), gprev, gprev, 0, ctx, home=home, last_time=last_time or 0)
                gprev = g
                gt = g[gdef.names.index("time")] if "time" in gdef.names else last_time
                sess.gps.append((gt, g))
                sess.stats["G"] += 1
            elif kind == 0x45:            # E
                ev = _event(s)
                if ev is None:
                    raise ValueError("E")
                etype, edata = ev
                if etype == 255:
                    sess.events.append((last_time, etype, edata))
                    sess.stats["E"] += 1
                    break
                if not _next_ok(data, s.p, end):
                    raise ValueError("E")
                if etype == 14:           # LOGGING_RESUME: потік продовжується з нового місця
                    last_iter, last_time = edata["iteration"], edata["time"]
                    valid = False
                sess.events.append((last_time, etype, edata))
                sess.stats["E"] += 1
            else:
                raise ValueError("marker")
        except (EOFError, ValueError, IndexError):
            # пошкоджений кадр: шукати наступний маркер після початку цього
            sess.stats["corrupt"] += 1
            if kind in (0x49, 0x50):
                valid = False
            s.p = fstart + 1
            while s.p < end and data[s.p] not in FRAME_TYPES:
                s.p += 1
    if progress:
        progress(1.0)
    return sess


def _next_ok(data, p, end):
    return p >= end or data[p] in FRAME_TYPES


def _event(s):
    t = s.byte()
    if t == 0:
        return t, {"time": s.uvb()}
    if t == 13:
        fn = s.byte()
        if fn & 0x80:
            return t, {"function": fn & 0x7F, "value": struct.unpack("<f", bytes(s.read(4)))[0]}
        return t, {"function": fn, "value": s.svb()}
    if t == 14:
        return t, {"iteration": s.uvb(), "time": s.uvb()}
    if t == 15:
        return t, {"reason": s.uvb()}
    if t == 30:
        return t, {"flags": s.uvb(), "last": s.uvb()}
    if t == 10:
        s.read(5)
        return t, {}
    if t == 11:
        s.read(4)
        return t, {}
    if t == 12:
        s.read(8)
        return t, {}
    if t == 20:
        s.byte()
        s.svb()
        s.read(2)
        return t, {}
    if t == 255:
        rest = bytes(s.read(min(11, s.end - s.p)))
        return (t, {}) if rest.startswith(b"End of log") else None
    return None


# ====================================== → FlightLog ======================================
def _split_name(name):
    m = re.match(r"^(.*)\[(\d+)\]$", name)
    if not m:
        return None, name
    base, k = m.group(1), int(m.group(2))
    labels = AXIS_NAMED.get(base)
    return base, (labels[k] if labels and k < len(labels) else str(k))


def _mode_name(flags, major):
    parts = []
    if flags & 1:
        parts.append("ANGLE")
    elif flags & 2:
        parts.append("HORIZON")
    else:
        parts.append("ACRO")
    if flags & (1 << 10):
        parts.append("FAILSAFE")
    if major >= 4 and flags & (1 << 11):
        parts.append("GPS RESCUE")
    return "+".join(parts)


def to_flightlog(sess, path, n_sessions=1, index=0):
    from .logs import FlightLog
    log = FlightLog(path, "blackbox")
    hdr = sess.hdr
    names = sess.main_names
    t_idx = names.index("time") if "time" in names else 1
    if not sess.cols or not sess.cols[t_idx]:
        raise BlackboxError(_T("У записі Blackbox немає жодного цілого кадру"))
    t0 = sess.cols[t_idx][0]
    log.t0 = t0
    ts = array("d", ((x - t0) / 1e6 for x in sess.cols[t_idx]))
    major = sess.fw_major()
    inav = "INAV" in sess.firmware.upper() or hdr.get("Firmware type", "").upper() == "INAV"
    # головні поля → ряди за базовою назвою (gyroADC[0..2] → «gyroADC»: roll, pitch, yaw)
    groups = {}
    for i, nm in enumerate(names):
        if nm == "time":
            continue
        base, label = _split_name(nm)
        groups.setdefault(base or "main", []).append((label, i))
    for base, cols in groups.items():
        log.series[base] = {"t": ts, "fields": {label: sess.cols[i] for label, i in cols}}
    # батарея в зрозумілих одиницях
    bat = {}
    if "vbatLatest" in names:
        k = names.index("vbatLatest")
        if major >= 4 or inav:
            scale = 0.01                  # сотні вольта
        else:
            vs = int(hdr.get("vbatscale", "110") or 110)
            scale = None
            ref = int(hdr.get("vbatref", "0") or 0)
            # старі прошивки: якщо vbatref схожий на десяті вольта (до 60 В) — це вже напруга, інакше сирий АЦП
            scale = 0.1 if 0 < ref < 600 else 3.3 * vs / 4095 / 10
        bat["Volt"] = array("d", (x * scale for x in sess.cols[k]))
    if "amperageLatest" in names and (major >= 4 or inav):
        k = names.index("amperageLatest")
        bat["Curr"] = array("d", (x / 100 for x in sess.cols[k]))
    if bat:
        log.series["BAT"] = {"t": ts, "fields": bat}
    # повільні кадри: режими, failsafe
    if sess.slow:
        st = [((t or t0) - t0) / 1e6 for t, _v in sess.slow]
        log.series["slow"] = {"t": st, "fields": {nm: [v[i] for _t, v in sess.slow]
                                                   for i, nm in enumerate(sess.slow_names)}}
        if "flightModeFlags" in sess.slow_names:
            k = sess.slow_names.index("flightModeFlags")
            last = None
            for t, v in zip(st, (v for _t, v in sess.slow)):
                name = _mode_name(v[k], major)
                if name != last:
                    log.modes.append((t, name))
                    last = name
    # GPS
    if sess.gps:
        gn = sess.gps_names
        gt = [((t or t0) - t0) / 1e6 for t, _v in sess.gps]
        fields = {}
        for i, nm in enumerate(gn):
            if nm == "time":
                continue
            base, label = _split_name(nm)
            fields[nm if base is None else f"{base}[{label}]"] = [v[i] for _t, v in sess.gps]
        log.series["GPS"] = {"t": gt, "fields": fields}
        if "GPS_coord[0]" in gn and "GPS_coord[1]" in gn:
            la, lo = gn.index("GPS_coord[0]"), gn.index("GPS_coord[1]")
            al = gn.index("GPS_altitude") if "GPS_altitude" in gn else None
            alt_scale = 0.01 if (major >= 4 or inav) else 1.0
            for t, (_tt, v) in zip(gt, sess.gps):
                if v[la] and v[lo]:
                    log.track.append((t, v[la] / 1e7, v[lo] / 1e7, v[al] * alt_scale if al is not None else None))
    # події
    for t, et, d in sess.events:
        tt = ((t or t0) - t0) / 1e6
        if et == 15:
            log.events.append((tt, _TF("disarm (причина {0})", d.get("reason"))))
            log.messages.append((tt, 5, _TF("Disarm, причина {0}", d.get("reason"))))
        elif et == 255:
            log.events.append((tt, _T("кінець логу")))
        elif et == 14:
            log.events.append((tt, _T("продовження запису")))
        elif et == 13:
            log.messages.append((tt, 6, _TF("Підлаштування в польоті: функція {0} = {1}", d.get("function"),
                                             d.get("value"))))
    if sess.stats["corrupt"]:
        log.messages.append((0.0, 4, _TF("Пропущено пошкоджених кадрів: {0}", sess.stats["corrupt"])))
    # параметри: числові рядки заголовка
    for k, v in hdr.items():
        if k.startswith("Field ") or k in ("Product", "Data version"):
            continue
        try:
            log.params[k] = float(v)
        except ValueError:
            pass
    log.info.update({"format": "Betaflight / INAV blackbox", "firmware": sess.firmware,
                     "craft": hdr.get("Craft name", ""), "board": hdr.get("Board information", ""),
                     "frames": f"I {sess.stats['I']} · P {sess.stats['P']} · S {sess.stats['S']} · G {sess.stats['G']}",
                     "sessions": n_sessions, "session": index + 1})
    return log


def load(path, progress=None, index=None):
    """Розібрати файл; index=None — найбільший запис (зазвичай це основний політ)."""
    with open(path, "rb") as f:
        data = f.read()
    ss = sessions(data)
    if not ss:
        raise BlackboxError(_T("Це не лог Blackbox: немає заголовка «H Product:Blackbox…»"))
    if index is None:
        index = max(range(len(ss)), key=lambda i: ss[i][1] - ss[i][0])
    a, b = ss[index]
    sess = decode_session(data, a, b, progress)
    return to_flightlog(sess, path, len(ss), index)
