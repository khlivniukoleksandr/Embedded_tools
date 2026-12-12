"""Власні протоколи: кодування ↔ декодування, обрамлення, масиви/переліки/біти, перевірка опису, автопідбір,
кодогенерація (C компілюється й перевіряє кадр; Python-модуль розбирає потік)."""
import importlib.util
import shutil
import struct
import subprocess

import pytest

from serial_tools.protocols import custom as cu


def _spec(**kw):
    sp = cu.new_spec("Test")
    sp.update(kw)
    return sp


RICH_FIELDS = [
    {"name": "temp", "type": "i16", "off": 4, "scale": 0.1, "unit": "°C", "for": "1"},
    {"name": "mode", "type": "u8", "off": 6, "enum": "0=IDLE, 1=RUN, 2=FAULT", "for": "1"},
    {"name": "armed", "type": "bits", "off": 7, "n": 0, "width": 1, "for": "1"},
    {"name": "gear", "type": "bits", "off": 7, "n": 1, "width": 3, "for": "1"},
    {"name": "adc", "type": "u16", "off": 8, "count": 4, "for": "1"},
    {"name": "label", "type": "char", "off": 4, "n": 6, "for": "2"},
    {"name": "volt", "type": "f32", "off": 10, "for": "2", "unit": "V"},
]


@pytest.mark.parametrize("framing", ["none", "cobs", "slip", "hdlc", "delim"])
def test_roundtrip_all_framings(framing):
    sp = _spec(framing=framing, delim="0D 0A", fields=RICH_FIELDS, type_names="1=TELE\n2=INFO")
    v1 = {"temp": -12.3, "mode": "FAULT", "armed": 1, "gear": 5, "adc": [1, 2, 3, 65535]}
    v2 = {"label": "node-7", "volt": 3.25}
    data = b"junk\x00" * (framing != "delim") + cu.encode_frame(sp, 1, v1) + cu.encode_frame(sp, "INFO", v2)
    data += cu.encode_frame(sp, 1, v1, bad_crc=True) + cu.encode_frame(sp, 1, v1)
    d = cu.CustomDecoder(sp)
    msgs = d.feed(data, 0.0)
    assert [m.type for m in msgs] == ["TELE", "INFO", "TELE"] and d.bad >= 1
    f = msgs[0].fields
    assert f["temp"] == pytest.approx(-12.3) and f["mode"] == "FAULT" and f["armed"] == 1 and f["gear"] == 5
    assert f["adc"] == [1, 2, 3, 65535]
    assert msgs[1].fields["label"] == "node-7" and msgs[1].fields["volt"] == pytest.approx(3.25)
    v = {k: x["v"] for k, x in d.state["values"].items()}
    assert v["TELE.adc[3]"] == 65535 and v["INFO.volt"] == pytest.approx(3.25)


def test_framing_only_length_and_annotate():
    sp = _spec(framing="cobs", sync="", len_mode="framing", type_size=0, type_names="", crc="CRC-8",
               fields=[{"name": "a", "type": "u8", "off": 0}, {"name": "b", "type": "u16", "off": 1, "endian": ">"}])
    fr = cu.encode_frame(sp, None, {"a": 0, "b": 0x0100})
    assert fr.endswith(b"\x00") and fr.count(b"\x00") == 1        # нулі всередині — закодовані COBS
    m = cu.CustomDecoder(sp).feed(fr, 0)
    assert m and m[0].fields == {"a": 0, "b": 256}
    ann = cu.annotate(sp, m[0].raw)
    assert [a[2] for a in ann] == ["field", "field", "crc"] and "✓" in ann[-1][4]


def test_text_kinds_roundtrip():
    for kind, extra in (("csv", {"csv_sep": ";"}), ("kv", {}), ("json", {}),
                        ("text", {"regex": r"T=(?P<temp>[-\d.]+);H=(?P<hum>[\d.]+)"})):
        sp = _spec(kind=kind, fields=[{"name": "temp", "type": "f32", "off": 0, "unit": "°C"},
                                      {"name": "hum", "type": "f32", "off": 0, "scale": 2}], **extra)
        line = cu.encode_frame(sp, None, {"temp": 21.5, "hum": 40})
        msgs = cu.CustomDecoder(sp).feed(b"noise\n" + line, 0)
        assert len(msgs) == 1, kind
        assert msgs[0].fields["temp"] == pytest.approx(21.5) and msgs[0].fields["hum"] == pytest.approx(80), kind
    sp = _spec(kind="csv", template="$D,{temp:.1f},{hum}", fields=[{"name": "temp", "type": "f32", "off": 0}])
    assert cu.encode_frame(sp, None, {"temp": 1.234, "hum": 5}) == b"$D,1.2,5\r\n"


def test_validate_finds_problems():
    good = _spec(fields=RICH_FIELDS[:5], type_names="1=TELE")
    assert not [m for lvl, m in cu.validate(good) if lvl == "err"]
    bad = _spec(len_mode="fixed", fixed_len=8, sync="ZZ", type_size=0,
                fields=[{"name": "x", "type": "u32", "off": 6}, {"name": "y", "type": "bits", "off": 2, "n": 30, "width": 4},
                        {"name": "r", "type": "u8", "off": 1}])
    msgs = " | ".join(m for _l, m in cu.validate(bad))
    assert "не HEX" in msgs and "виходить за кадр" in msgs and "32 біти" in msgs
    assert any("регулярному" in m for _l, m in cu.validate(_spec(kind="text", regex="abc")))
    assert any(lvl == "err" for lvl, _m in cu.validate(_spec(len_mode="framing", framing="none")))


def _stream(sp, n=40):
    out = b""
    for i in range(n):
        mt = 1 if i % 3 else 2
        out += cu.encode_frame(sp, mt, {"temp": 20 + i * 0.37, "adc": [i, 1000 + 7 * i, 3, 4], "mode": i % 3,
                                        "label": f"n{i}", "volt": 3.0 + i / 100})
    return out


def test_detect_binary_length_field_crc_and_type():
    sp = _spec(fields=RICH_FIELDS, type_names="1=TELE\n2=INFO", sync="AA 55", crc="CRC-16/CCITT-FALSE (IBM-3740)",
               crc_endian=">")
    data = b"\x13\x37" + _stream(sp)
    cands = cu.detect(data)
    assert cands, "нічого не знайдено"
    best = cands[0]["spec"]
    assert best["sync"] == "AA 55" and best["len_mode"] == "field" and best["len_off"] == 2 and best["len_size"] == 1
    assert best["crc"].startswith("CRC-16") and best["crc_endian"] == ">" and best["type_off"] == 3
    assert cands[0]["score"] > 0.9
    d = cu.CustomDecoder(best)
    assert len(d.feed(data, 0)) == 40 and d.bad == 0


def test_detect_fixed_and_cobs_and_text():
    fixed = _spec(len_mode="fixed", fixed_len=12, sync="7E", type_size=0, type_names="", crc="XOR8" if any(
        n == "XOR8" for n, *_ in cu.crcmod.CHECKSUMS) else cu.crcmod.CHECKSUMS[0][0],
        fields=[{"name": "a", "type": "i16", "off": 1}, {"name": "b", "type": "u32", "off": 3}])
    data = b"".join(cu.encode_frame(fixed, None, {"a": 100 * i - 900, "b": i * 12345}) for i in range(30))
    c = cu.detect(data)
    assert c and c[0]["spec"]["len_mode"] == "fixed" and c[0]["spec"]["fixed_len"] == 12 and c[0]["frames"] >= 29
    cobs = _spec(framing="cobs", sync="", len_mode="framing", type_size=0, crc="CRC-16/MODBUS",
                 fields=[{"name": "x", "type": "f32", "off": 0}, {"name": "y", "type": "u8", "off": 4}])
    data = b"".join(cu.encode_frame(cobs, None, {"x": i / 3, "y": i % 4}) for i in range(1, 30))
    c = cu.detect(data)
    assert c and c[0]["spec"]["framing"] == "cobs" and c[0]["spec"]["crc"] == "CRC-16/MODBUS"
    text = b"".join(f"T={20 + i / 10:.1f};H={40 + i % 5}\r\n".encode() for i in range(20))
    c = cu.detect(text)
    assert c and c[0]["spec"]["kind"] in ("kv", "text")
    assert c[0]["frames"] == 20
    csv = b"time,temp,hum\n" + b"".join(f"{i},{20 + i / 7:.2f},{40 + i}\n".encode() for i in range(20))
    c = cu.detect(csv)
    assert c[0]["spec"]["kind"] == "csv" and [f["name"] for f in c[0]["spec"]["fields"]] == ["time", "temp", "hum"]


def test_codegen_python_module_parses_stream(tmp_path):
    sp = _spec(fields=RICH_FIELDS, type_names="1=TELE\n2=INFO", crc="CRC-16/XMODEM", crc_endian=">")
    p = tmp_path / "gen_proto.py"
    p.write_text(cu.codegen_py(sp), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("gen_proto", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = list(mod.Reader().feed(_stream(sp, 9)))
    assert len(out) == 9 and out[0][0] == 2 and out[1][0] == 1
    assert out[1][1]["mode"] == "RUN" and out[1][1]["adc"][1] == 1007 and out[1][1]["temp"] == pytest.approx(20.4)


@pytest.mark.skipif(not shutil.which("cc"), reason="немає C-компілятора")
def test_codegen_c_compiles_and_checks(tmp_path):
    for crc, end in (("CRC-16/MODBUS", "<"), ("CRC-32 (ISO-HDLC, zlib)", "<"), ("CRC-8/MAXIM (Dallas 1-Wire)", "<"),
                     ("CRC-16/CCITT-FALSE (IBM-3740)", ">")):
        sp = _spec(fields=RICH_FIELDS[:5], type_names="1=TELE", crc=crc, crc_endian=end)
        fr = cu.encode_frame(sp, 1, {"temp": 25.5, "mode": 1, "adc": [9, 8, 7, 6]})
        (tmp_path / "p.h").write_text(cu.codegen_c(sp), encoding="utf-8")
        arr = ", ".join(f"0x{b:02X}" for b in fr)
        (tmp_path / "m.c").write_text(f'''#include <stdio.h>
#include "p.h"
int main(void) {{
    uint8_t f[] = {{ {arr} }};
    int ok = test_check(f, sizeof f);
    f[5] ^= 1;
    int bad = test_check(f, sizeof f);
    test_tele_t m; memcpy(&m, f, sizeof m);
    printf("%d %d %d %u\\n", ok, bad, (int)sizeof m, m.adc[0]);
    return 0;
}}''', encoding="utf-8")
        r = subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-Wno-unused-function", "-o", str(tmp_path / "m"),
                            str(tmp_path / "m.c")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        out = subprocess.run([str(tmp_path / "m")], capture_output=True, text=True).stdout.split()
        assert out == ["1", "0", str(len(fr)), "9"], (crc, out)


def test_simulator_custom_gen_uses_encoder(monkeypatch):
    from core.app_settings import settings
    from serial_tools.sim.generators import CustomGen
    sp = _spec(framing="slip", fields=RICH_FIELDS, type_names="1=TELE\n2=INFO")
    monkeypatch.setattr(settings, "get", lambda k, d=None: [sp] if k == "serial_custom_protocols" else d)
    g = CustomGen({"proto": sp["id"], "values": "temp = 20 + sin(t)\nadc = [1, 2*t, 3, int(t)]\nmode = 'RUN'\nlabel = 'abc'",
                   "types": "1, 2", "bad_crc_pct": 0})
    d = cu.CustomDecoder(sp)
    msgs = []
    for k in range(10):
        msgs += d.feed(g.tick(k), k)
    assert len(msgs) == 10 and d.bad == 0
    tele = [m for m in msgs if m.type == "TELE"]
    assert tele and tele[0].fields["mode"] == "RUN" and tele[-1].fields["adc"][2] == 3
    assert any(m.fields.get("label") == "abc" for m in msgs if m.type == "INFO")


@pytest.mark.parametrize("gen, expect", [
    ("crsf", {"sync": "C8", "len_mode": "field", "len_off": 1, "len_add": 2, "crc": "CRC-8/DVB-S2", "crc_from": 2}),
    ("dxl2", {"sync": "FF FF FD 00", "len_mode": "field", "len_off": 5, "crc": "CRC-16/BUYPASS (UMTS)"}),
    ("rtcm3", {"crc": "CRC-24/LTE-A (CRC-24Q)", "len_mode": "field"}),
    ("tfmini", {"sync": "59 59", "len_mode": "fixed", "fixed_len": 9, "crc": "SUM-8"}),
])
def test_detect_real_protocol_streams(gen, expect):
    from serial_tools.sim.generators import BY_KEY
    g = BY_KEY[gen]()
    data = b"".join(g.tick(i * 0.05) for i in range(150))[:20000]
    best = cu.detect(data)[0]
    assert best["score"] > 0.97 and best["bad"] == 0
    assert {k: best["spec"][k] for k in expect} == expect


def test_editor_dialog_test_builder_code(qapp):
    from core.app_settings import settings
    from serial_tools.protocols.custom_editor import CustomProtocolsDialog
    sp = _spec(fields=RICH_FIELDS, type_names="1=TELE\n2=INFO", framing="slip")
    sp["sample"] = (cu.encode_frame(sp, 1, {"temp": 1.5, "mode": "RUN", "adc": [1, 2, 3, 4]}) +
                    cu.encode_frame(sp, 2, {"label": "x"})).hex(" ")
    settings.put(serial_custom_protocols=[sp])
    sent = []
    dlg = CustomProtocolsDialog(None, current=sp["id"], send=sent.append, capture=lambda: b"")
    def norm(f):
        return (f["name"], f["type"], f["off"], int(f.get("count") or 1), int(f.get("width") or 1), f.get("enum") or "",
                f.get("for") or "")
    assert [norm(f) for f in dlg._collect(dlg.specs[0])["fields"]] == [norm(f) for f in RICH_FIELDS]
    assert not any(k.startswith("_") for f in RICH_FIELDS for k in f)        # декодер не змінює опис
    dlg._test()
    html_out = dlg.test_out.toHtml()
    assert "кадрів 2" in html_out and "FAULT" not in html_out and "RUN" in html_out and "sync" in html_out
    dlg.tabs.setCurrentIndex(1)
    assert dlg.b_type.count() == 2 and dlg.b_table.rowCount() == 5
    dlg.b_table.item(0, 1).setText("-3.5")
    dlg.b_table.item(1, 1).setText("FAULT")
    dlg.b_table.item(4, 1).setText("10, 20, 30, 40")
    m = cu.CustomDecoder(dlg._spec_now()).feed(dlg._built, 0)
    assert m and m[0].fields["temp"] == pytest.approx(-3.5) and m[0].fields["mode"] == "FAULT" and m[0].fields["adc"][3] == 40
    dlg.b_send.click()
    assert sent == [dlg._built]
    dlg.tabs.setCurrentIndex(2)
    assert "#pragma pack(push, 1)" in dlg.code.toPlainText()
    dlg._validate()
    assert "✔" in dlg.valid_lbl.text()
    dlg._accept()
    assert settings.get("serial_custom_protocols")[0]["framing"] == "slip"
    dlg.deleteLater()
