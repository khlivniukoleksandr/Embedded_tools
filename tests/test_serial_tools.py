import random
import zlib

import pytest

from serial_tools import crash, crc
from serial_tools.devtools import coding
from serial_tools.protocols import BY_KEY as DECODERS
from serial_tools.session_rec import SessionRecorder, read_session
from serial_tools.sim.generators import GENERATORS


# ------------------------------ CRC ------------------------------
def test_crc_catalog_check_values():
    assert crc.self_test() == []


@pytest.mark.parametrize("fn, expect", [
    (crc.adler32, zlib.adler32(b"123456789")),
    (crc.fletcher16, 0x1EDE),
    (crc.xor8, 0x31),
])
def test_checksums(fn, expect):
    assert fn(b"123456789") == expect


def test_nmea_checksum():
    assert crc.nmea_checksum("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47") == "47"


def test_custom_spec_matches_catalog():
    ref = crc.BY_NAME["CRC-32 (ISO-HDLC, zlib)"]
    spec = crc.custom_spec(32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0xFFFFFFFF)
    assert crc.crc_compute(spec, b"hello") == crc.crc_compute(ref, b"hello") == zlib.crc32(b"hello")


# ------------------------------ кодування кадрів ------------------------------
@pytest.mark.parametrize("enc, dec", [
    (coding.cobs_encode, coding.cobs_decode),
    (coding.slip_encode, coding.slip_decode),
    (coding.hdlc_encode, coding.hdlc_decode),
])
def test_framing_roundtrip(enc, dec):
    rnd = random.Random(1)
    for n in (0, 1, 253, 254, 255, 600):
        data = bytes(rnd.choice([0, 0xC0, 0xDB, 0x7E, 0x7D, rnd.randrange(256)]) for _ in range(n))
        assert dec(enc(data)) == data


def test_cobs_has_no_zero_bytes():
    assert 0 not in coding.cobs_encode(bytes(range(256)) * 2)[:-1]


def test_struct_layout_alignment():
    fields = coding.parse_struct("struct { uint8_t a; uint32_t b; /* c */ int16_t c[2]; char name[3]; }")
    assert [f[0] for f in fields] == ["a", "b", "c", "name"]
    _rows, packed_size, _ = coding.layout(fields, packed=True)
    _rows, aligned_size, _ = coding.layout(fields, packed=False)
    assert packed_size == 1 + 4 + 4 + 3
    assert aligned_size == 16


def test_gen_table_sine():
    t = coding.gen_table("sine", 64, 0, 255, {})
    assert len(t) == 64 and min(t) >= 0 and max(t) <= 255
    assert t[16] == pytest.approx(255, abs=1)


# ------------------------------ симулятор → декодер ------------------------------
STREAMING = [g for g in GENERATORS if isinstance(g.decoder, str) and g.key not in ("msp", "modbus")]


@pytest.mark.parametrize("gen", STREAMING, ids=lambda g: g.key)
def test_simulator_stream_decodes_cleanly(gen):
    g = gen()
    dec = DECODERS[g.decoder]()
    msgs = []
    for i in range(60):
        g.i = i
        msgs += dec.feed(g.tick(i * 0.05), ts=i * 0.05)
    assert msgs, f"{gen.key}: декодер нічого не розпізнав"
    assert dec.bad == 0, f"{gen.key}: {dec.bad} пошкоджених кадрів"
    assert all(m.ok for m in msgs)


def _msp_request(cmd):
    return b"$M<" + bytes([0, cmd, 0 ^ cmd])


def _modbus_request(slave, addr, count):
    import struct
    pdu = struct.pack(">BBHH", slave, 3, addr, count)
    c = crc.crc_compute(crc.BY_NAME[next(n for n in crc.BY_NAME if "MODBUS" in n.upper())], pdu)
    return pdu + struct.pack("<H", c)


@pytest.mark.parametrize("key, request_", [("msp", _msp_request(101)), ("modbus", _modbus_request(1, 0, 4))])
def test_simulator_request_response(key, request_):
    """MSP і Modbus відповідають лише на запит: запит + відповідь мають розібратися без помилок."""
    from serial_tools.sim.generators import BY_KEY
    g = BY_KEY[key]()
    dec = DECODERS[g.decoder]()
    reply = g.on_rx(request_, 0.1) or b""
    for t in range(1, 20):
        reply += g.tick(0.1 + t * 0.01) or b""
    assert reply, f"{key}: симулятор не відповів на запит"
    msgs = dec.feed(request_ + reply, ts=0.2)
    msgs += dec.idle(5.0) or []
    assert msgs and dec.bad == 0 and all(m.ok for m in msgs)


# ------------------------------ розшифровка падінь ------------------------------
ESP32_PANIC = """I (312) main: start
Guru Meditation Error: Core  0 panic'ed (LoadProhibited). Exception was unhandled.

Core  0 register dump:
PC      : 0x400d1234  PS      : 0x00060030  A0      : 0x800d5678  A1      : 0x3ffb1f20
EXCVADDR: 0x00000000

Backtrace: 0x400d1234:0x3ffb1f20 0x400d5678:0x3ffb1f40 0x40087abc:0x3ffb1f60

ELF file SHA256: 1234567890abcdef

Rebooting...
"""


def test_crash_detector_esp32_guru():
    det = crash.CrashDetector()
    reports = [r for i, line in enumerate(ESP32_PANIC.splitlines()) if (r := det.feed(i * 0.01, line))]
    reports += [r for r in [det.idle(100.0)] if r]
    assert len(reports) == 1
    rep = reports[0]
    assert "LoadProhibited" in rep.reason or "Guru" in rep.reason
    addrs = [a for a, _kind in crash.extract_addresses(rep, machine="xtensa")]
    for a in (0x400d1234, 0x400d5678, 0x40087abc):
        assert a in addrs


def test_crash_detector_ignores_normal_log():
    det = crash.CrashDetector()
    assert all(det.feed(i, f"I ({i}) app: tick {i}") is None for i in range(200))
    assert det.idle(1000) is None


# ------------------------------ запис сесії ------------------------------
def test_session_record_replay(tmp_path):
    p = tmp_path / "s.serrec"
    rec = SessionRecorder(str(p), {"port": "/dev/ttyUSB0", "baud": 115200})
    rec.add("rx", b"hello\n", 10.0)
    rec.add("tx", b"AT\r\n", 10.5)
    rec.add("rx", b"\x00\xff", 11.25)
    rec.close()
    meta, recs = read_session(str(p))
    assert meta["baud"] == 115200
    assert recs == [(0.0, 0, b"hello\n"), (0.5, 1, b"AT\r\n"), (1.25, 0, b"\x00\xff")]


def test_session_plain_log(tmp_path):
    p = tmp_path / "old.log"
    p.write_bytes(b"a\nb\nc")
    _meta, recs = read_session(str(p))
    assert [r[2] for r in recs] == [b"a\n", b"b\n", b"c"]
