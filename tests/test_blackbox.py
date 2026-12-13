"""Декодер Blackbox: незалежний кодувальник (як blackbox.c прошивки) → файл → розбір → ті самі значення."""
import random

import pytest

from drones import blackbox as bb


# ------------------------------------------------------------------ кодувальник
def uvb(v):
    v &= 0xFFFFFFFF
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def svb(v):
    return uvb(((v << 1) ^ (v >> 63)) & 0xFFFFFFFF)


def fits(v, bits):
    return -(1 << (bits - 1)) <= v < (1 << (bits - 1))


def var3(vals):
    lead, body = 0, b""
    for k, v in enumerate(vals):
        if fits(v, 8):
            w, b = 0, (v & 0xFF).to_bytes(1, "little")
        elif fits(v, 16):
            w, b = 1, (v & 0xFFFF).to_bytes(2, "little")
        elif fits(v, 24):
            w, b = 2, (v & 0xFFFFFF).to_bytes(3, "little")
        else:
            w, b = 3, (v & 0xFFFFFFFF).to_bytes(4, "little")
        lead |= w << (2 * k)
        body += b
    return bytes([0xC0 | lead]) + body


def tag2_3s32(v):
    if all(fits(x, 2) for x in v):
        return bytes([((v[0] & 3) << 4) | ((v[1] & 3) << 2) | (v[2] & 3)])
    if all(fits(x, 4) for x in v):
        return bytes([0x40 | (v[0] & 0xF), ((v[1] & 0xF) << 4) | (v[2] & 0xF)])
    if all(fits(x, 6) for x in v):
        return bytes([0x80 | (v[0] & 0x3F), v[1] & 0x3F, v[2] & 0x3F])
    return var3(v)


def tag2_3svariable(v):
    if all(fits(x, 2) for x in v):
        return bytes([((v[0] & 3) << 4) | ((v[1] & 3) << 2) | (v[2] & 3)])
    if fits(v[0], 5) and fits(v[1], 5) and fits(v[2], 4):
        return bytes([0x40 | ((v[0] & 0x1F) << 1) | ((v[1] & 0x1F) >> 4), ((v[1] & 0x0F) << 4) | (v[2] & 0x0F)])
    if fits(v[0], 8) and fits(v[1], 7) and fits(v[2], 7):
        return bytes([0x80 | ((v[0] & 0xFF) >> 2), ((v[0] & 3) << 6) | ((v[1] & 0x7F) >> 1),
                      ((v[1] & 1) << 7) | (v[2] & 0x7F)])
    return var3(v)


def tag8_4s16(v):
    sel = 0
    for k, x in enumerate(v):
        w = 0 if x == 0 else 1 if fits(x, 4) else 2 if fits(x, 8) else 3
        sel |= w << (2 * k)
    out = bytearray([sel])
    buf, nib = 0, 0
    for k, x in enumerate(v):
        w = (sel >> (2 * k)) & 3
        if w == 1:
            if nib == 0:
                buf, nib = (x & 0xF) << 4, 1
            else:
                out.append(buf | (x & 0xF))
                nib = 0
        elif w == 2:
            if nib == 0:
                out.append(x & 0xFF)
            else:
                out.append(buf | ((x >> 4) & 0xF))
                buf = (x & 0xF) << 4
        elif w == 3:
            if nib == 0:
                out += bytes([(x >> 8) & 0xFF, x & 0xFF])
            else:
                out += bytes([buf | ((x >> 12) & 0xF), (x >> 4) & 0xFF])
                buf = (x & 0xF) << 4
    if nib:
        out.append(buf)
    return bytes(out)


def encode(fd, raw):
    out = b""
    for enc, idx in fd.ops:
        vals = [raw[i] for i in idx]
        if enc == bb.SIGNED_VB:
            out += svb(vals[0])
        elif enc == bb.UNSIGNED_VB:
            out += uvb(vals[0])
        elif enc == bb.NEG_14BIT:
            out += uvb((-vals[0]) & 0x3FFF)
        elif enc == bb.NULL:
            pass
        elif enc == bb.TAG8_8SVB:
            if len(vals) == 1:
                out += svb(vals[0])
            else:
                head = sum(1 << k for k, x in enumerate(vals) if x)
                out += bytes([head]) + b"".join(svb(x) for x in vals if x)
        elif enc == bb.TAG2_3S32:
            out += tag2_3s32((vals + [0, 0])[:3])
        elif enc == bb.TAG2_3SVARIABLE:
            out += tag2_3svariable((vals + [0, 0])[:3])
        elif enc == bb.TAG8_4S16:
            out += tag8_4s16((vals + [0, 0, 0])[:4])
    return out


def predict(fd, i, cur, prev, prev2, skipped, ctx, home=(0, 0), last_time=0):
    """Незалежна від декодера реалізація предикторів (за описом формату)."""
    p = fd.predictor[i]
    if p == bb.P_PREV:
        return prev[i] if prev else 0
    if p == bb.P_LINE:
        return 2 * prev[i] - prev2[i] if prev else 0
    if p == bb.P_AVG2:
        return int((prev[i] + prev2[i]) / 2) if prev else 0
    if p == bb.P_MINTHR:
        return ctx["minthrottle"]
    if p == bb.P_MOTOR0:
        return cur[fd.names.index("motor[0]")]
    if p == bb.P_INC:
        return skipped + 1 + (prev[i] if prev else 0)
    if p == bb.P_HOME:
        return home[1] if fd.names[i].endswith("[1]") else home[0]
    if p == bb.P_1500:
        return 1500
    if p == bb.P_VBATREF:
        return ctx["vbatref"]
    if p == bb.P_LASTTIME:
        return last_time
    if p == bb.P_MINMOTOR:
        return ctx["minmotor"]
    return 0


def frame(fd, vals, prev=None, prev2=None, skipped=0, ctx=None, **kw):
    raw = [v - predict(fd, i, vals, prev, prev2, skipped, ctx, **kw) for i, v in enumerate(vals)]
    return encode(fd, raw)


MAIN = ["loopIteration", "time", "axisP[0]", "axisP[1]", "axisP[2]", "axisI[0]", "axisI[1]", "axisI[2]",
        "rcCommand[0]", "rcCommand[1]", "rcCommand[2]", "rcCommand[3]", "vbatLatest", "amperageLatest",
        "gyroADC[0]", "gyroADC[1]", "gyroADC[2]", "debug[0]", "motor[0]", "motor[1]", "motor[2]", "motor[3]"]
I_SIGNED = [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0]
I_PRED = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 9, 0, 0, 0, 0, 0, 11, 5, 5, 5]
I_ENC = [1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 3, 0, 0, 0, 0, 0, 1, 0, 0, 0]
P_PRED = [6, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 3, 3, 3, 2, 3, 3, 3, 3]
P_ENC = [9, 0, 10, 10, 10, 7, 7, 7, 8, 8, 8, 8, 6, 6, 0, 0, 0, 9, 8, 8, 8, 8]


def _header(i_interval=8, p="1/2"):
    lines = [
        "Product:Blackbox flight data recorder by Nicholas Sherlock", "Data version:2",
        f"I interval:{i_interval}", f"P interval:{p}",
        "Field I name:" + ",".join(MAIN), "Field I signed:" + ",".join(map(str, I_SIGNED)),
        "Field I predictor:" + ",".join(map(str, I_PRED)), "Field I encoding:" + ",".join(map(str, I_ENC)),
        "Field P predictor:" + ",".join(map(str, P_PRED)), "Field P encoding:" + ",".join(map(str, P_ENC)),
        "Field S name:flightModeFlags,stateFlags,failsafePhase", "Field S signed:0,0,0",
        "Field S predictor:0,0,0", "Field S encoding:1,1,1",
        "Field H name:GPS_home[0],GPS_home[1]", "Field H signed:1,1", "Field H predictor:0,0",
        "Field H encoding:0,0",
        "Field G name:time,GPS_numSat,GPS_coord[0],GPS_coord[1],GPS_altitude",
        "Field G signed:0,0,1,1,0", "Field G predictor:10,0,7,7,0", "Field G encoding:1,1,0,0,1",
        "Firmware revision:Betaflight 4.5.1 (77d01ba3b) STM32F7X2", "Craft name:TEST",
        "minthrottle:1070", "motorOutput:158,2047", "vbatref:1650"]
    return "".join(f"H {x}\n" for x in lines).encode()


def _make_log(seed=1, n_frames=600, corrupt_at=None):
    rnd = random.Random(seed)
    data = bytearray(_header())
    fds = bb.frame_defs(bb.parse_header(bytes(data), 0, len(data))[0])
    fi, fp, fs, fg, fh = fds["I"], fds["P"], fds["S"], fds["G"], fds["H"]
    ctx = {"minthrottle": 1070, "vbatref": 1650, "minmotor": 158}
    expected = []
    prev = prev2 = None
    last_it = -1
    home = (504501234, 305234567)
    data += b"H" + frame(fh, list(home), ctx=ctx)
    it, tm = 0, 1_000_000
    for k in range(n_frames):
        # кадр є лише для ітерацій, які «мають» кадр при P interval 1/2 (кожна друга), I — кожні 8
        while (it % 8 + 1 - 1) % 2 >= 1:
            it += 1
        tm_now = tm + it * 125 + rnd.randint(-3, 3)
        base = [it, tm_now] + [rnd.randint(-300, 300) for _ in range(3)] + [rnd.randint(-70000, 70000) for _ in range(3)] \
            + [rnd.randint(-500, 500) for _ in range(3)] + [rnd.randint(1000, 2000), 1650 - k // 50, rnd.randint(-100, 3000)] \
            + [rnd.choice([0, 1, -1, 7, -8, 100, -128, 2000, -30000]) for _ in range(3)] + [rnd.randint(-5, 5)]
        m0 = rnd.randint(158, 2047)
        vals = base + [m0] + [max(0, min(2047, m0 + rnd.randint(-300, 300))) for _ in range(3)]
        if it % 8 != 0:
            vals[17] = 2 * prev[17] - prev2[17]     # debug[0] у P-кадрі закодовано як NULL: дорівнює передбаченню
        if it % 8 == 0:
            data += b"I" + frame(fi, vals, ctx=ctx)
            prev = prev2 = vals
        else:
            skipped = 0
            j = last_it + 1
            while (j % 8) % 2:
                skipped += 1
                j += 1
            data += b"P" + frame(fp, vals, prev, prev2, skipped, ctx)
            prev2, prev = prev, vals
        expected.append(vals)
        last_it = it
        if k == corrupt_at:
            data += b"P\xff\xff\xff\xff\xff\xffZZ"       # сміття: кадр має бути відкинутий
        if k % 100 == 50:
            data += b"S" + frame(fs, [1 if k < 300 else 2, 0, 0], ctx=ctx)
            g = [tm_now, 12, home[0] + 100 * k, home[1] - 50 * k, 15000 + k]
            data += b"G" + frame(fg, g, prev=None, ctx=ctx, home=home, last_time=tm_now)
        if k == 400:
            data += b"E" + bytes([15]) + uvb(4)                       # disarm
            data += b"E" + bytes([30]) + uvb(2) + uvb(1)              # flight mode
        it += 1
    data += b"E\xffEnd of log\x00"
    return bytes(data), expected


def test_encodings_roundtrip():
    rnd = random.Random(5)
    for _ in range(3000):
        v3 = [rnd.choice([rnd.randint(-2, 1), rnd.randint(-16, 15), rnd.randint(-128, 127), rnd.randint(-40000, 40000),
                          rnd.randint(-(1 << 31), (1 << 31) - 1)]) for _ in range(3)]
        for enc_fn, dec_fn in ((tag2_3s32, bb._tag2_3s32), (tag2_3svariable, bb._tag2_3svariable)):
            b = enc_fn(v3)
            assert dec_fn(bb._Stream(b, 0, len(b))) == v3, (enc_fn.__name__, v3)
        v4 = [rnd.choice([0, rnd.randint(-8, 7), rnd.randint(-128, 127), rnd.randint(-32768, 32767)]) for _ in range(4)]
        b = tag8_4s16(v4)
        s = bb._Stream(b, 0, len(b))
        assert bb._tag8_4s16(s) == v4 and s.p == len(b), v4
        x = rnd.randint(-(1 << 31), (1 << 31) - 1)
        b = svb(x)
        assert bb._Stream(b, 0, len(b)).svb() == x
        y = rnd.randint(-8191, 8191)
        b = uvb((-y) & 0x3FFF)
        assert -bb._sx(bb._Stream(b, 0, len(b)).uvb() & 0x3FFF, 14) == y


@pytest.mark.parametrize("corrupt_at", [None, 333])
def test_synthetic_log_decodes_exactly(corrupt_at):
    data, expected = _make_log(corrupt_at=corrupt_at)
    sess = bb.decode_session(data, 0, len(data))
    got = [list(row) for row in zip(*sess.cols)]
    if corrupt_at is None:
        assert sess.stats["corrupt"] == 0
        assert got == expected
    else:
        # сміття відкинуто, потік відновлюється з наступного I-кадру; усе розібране — правильне
        assert sess.stats["corrupt"] >= 1
        assert all(row in expected for row in got)
        assert got[:corrupt_at + 1] == expected[:corrupt_at + 1] and got[-1] == expected[-1]
    assert sess.stats["G"] == 6 and sess.stats["S"] == 6 and sess.stats["H"] == 1
    assert sess.gps[1][1][2] == 504501234 + 100 * 150          # GPS_coord від дому
    assert [e[1] for e in sess.events] == [15, 30, 255]


def test_to_flightlog_and_load(tmp_path):
    from drones import logs
    data, expected = _make_log()
    p = tmp_path / "LOG00001.BFL"
    p.write_bytes(_header()[:200] + b"\n" + data)      # обрізаний перший запис + повний другий
    assert logs.detect(str(p)) == "blackbox"
    log = logs.load(str(p))
    assert log.info["sessions"] == 2 and log.info["firmware"].startswith("Betaflight 4.5")
    g = log.series["gyroADC"]
    assert list(g["fields"]) == ["roll", "pitch", "yaw"] and list(g["fields"]["yaw"]) == [r[16] for r in expected]
    assert list(log.series["motor"]["fields"]) == ["0", "1", "2", "3"]
    assert log.series["BAT"]["fields"]["Volt"][0] == pytest.approx(16.5)       # сотні вольта в BF 4
    assert abs(log.duration - (expected[-1][1] - expected[0][1]) / 1e6) < 1e-9
    assert [m for _t, m in log.modes] == ["ANGLE", "HORIZON"]
    assert len(log.track) == 6 and abs(log.track[0][1] - 50.4501234 - 100 * 50 / 1e7) < 1e-9
    assert any("disarm" in e for _t, e in log.events)
    assert log.params["minthrottle"] == 1070
    s = log.summary()
    assert s["min_volt"] < 16.5 and s["duration"] > 0


def test_not_blackbox(tmp_path):
    p = tmp_path / "x.bbl"
    p.write_bytes(b"garbage")
    with pytest.raises(bb.BlackboxError):
        bb.load(str(p))
