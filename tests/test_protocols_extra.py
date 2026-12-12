"""Додаткові протоколи Serial-монітора: еталонні кадри, значення полів, відповіді симуляторів."""
import struct

import pytest

from serial_tools.protocols import BY_KEY as DECODERS
from serial_tools.protocols import extra as px
from serial_tools.sim.generators import BY_KEY as GENS


def _vals(dec):
    return {k: d["v"] for k, d in (dec.state.get("values") or {}).items()}


def test_dynamixel_reference_ping_packet():
    # приклад з e-Manual ROBOTIS: Ping ID1 → FF FF FD 00 01 03 00 01 19 4E
    assert px.dxl_packet(1, 0x01) == bytes.fromhex("FFFFFD0001030001194E")
    # статус-відповідь на Ping з e-Manual (модель 1030, прошивка 0x26): … 55 00 06 04 26 65 5D
    assert px.dxl_packet(1, 0x55, struct.pack("<HB", 1030, 0x26), err=0) == bytes.fromhex("FFFFFD000107005500060426655D")


def test_dynamixel_read_status_values_and_stuffing():
    d = DECODERS["dxl2"]()
    req = px.dxl_packet(3, 0x02, struct.pack("<HH", 132, 4))
    pos = int(270 / 0.088)
    st = px.dxl_packet(3, 0x55, struct.pack("<i", pos), err=0)
    msgs = d.feed(req + st, 1.0)
    assert [m.type for m in msgs] == ["READ", "STATUS"] and d.bad == 0
    assert _vals(d)["ID3.present_position"] == pytest.approx(270, abs=0.1)
    # байтстафінг: параметри з FF FF FD
    pk = px.dxl_packet(1, 0x03, bytes([116, 0]) + b"\xff\xff\xfd\x00")
    assert b"\xff\xff\xfd\xfd" in pk
    m = d.feed(pk, 2.0)
    assert m and m[0].fields["goal_position"] == pytest.approx(int.from_bytes(b"\xff\xff\xfd\x00", "little", signed=True) * 0.088, abs=0.01)


def test_dynamixel_sim_answers_ping_and_read():
    g = GENS["dxl2"]({"ids": "1, 5"})
    d = DECODERS["dxl2"]()
    rep = g.on_rx(px.dxl_packet(0xFE, 0x01), 0.0)
    msgs = d.feed(rep, 0.0)
    assert sorted(m.fields["id"] for m in msgs) == [1, 5] and all(m.fields.get("model") == 1060 for m in msgs)
    rep = g.on_rx(px.dxl_packet(5, 0x02, struct.pack("<HH", 144, 3)), 0.0)
    d.feed(px.dxl_packet(5, 0x02, struct.pack("<HH", 144, 3)) + rep, 0.0)
    v = _vals(d)
    assert v["ID5.present_voltage"] == pytest.approx(12.0) and 25 <= v["ID5.present_temperature"] <= 45


def test_rosserial_topics_log_and_values():
    d = DECODERS["rosserial"]()
    data = (px.rosserial_frame(0, px.topic_info(100, "range", "std_msgs/Float32"))
            + px.rosserial_frame(100, struct.pack("<f", 1.25))
            + px.rosserial_frame(7, bytes([2]) + px.ros_string("battery low"))
            + px.rosserial_frame(0, b""))
    msgs = d.feed(data, 1.0)
    assert [m.type for m in msgs] == ["TOPIC_INFO", "range", "LOG", "REQUEST_TOPICS"]
    assert _vals(d)["range.data"] == pytest.approx(1.25) and "[WARN] battery low" in _vals(d)["log.last"]
    # еталонний кадр «запит тем» з rosserial_python: FF FE 00 00 FF 00 00 FF
    assert px.rosserial_frame(0, b"") == bytes.fromhex("FFFE0000FF0000FF")
    # симулятор відповідає на запит тем
    rep = GENS["rosserial"]().on_rx(px.rosserial_frame(0, b""), 0)
    assert sum(1 for m in DECODERS["rosserial"]().feed(rep, 0) if m.type == "TOPIC_INFO") == 4


def test_modbus_ascii_lrc_and_registers():
    d = DECODERS["modbus_ascii"]()
    # еталон з Modbus over Serial Line: «:F7031389000A60» — читання 10 регістрів з 0x1389, LRC 0x60
    assert px.modbus_ascii_frame(bytes.fromhex("F7031389000A")) == b":F7031389000A60\r\n"
    msgs = d.feed(b":F7031389000A60\r\n" + px.modbus_ascii_frame(bytes([1, 3, 4, 0, 7, 1, 0])) + b":0103000A\r\n", 0)
    assert [m.type for m in msgs] == ["REQUEST", "RESPONSE"] and d.bad == 1
    assert _vals(d)["#1.reg0"] == 7 and _vals(d)["#1.reg1"] == 256


def test_jsonl_flatten():
    d = DECODERS["jsonl"]()
    msgs = d.feed(b'I (1) noise\n{"type":"imu","acc":{"x":0.5},"g":[1,2]}\n{bad json}\n', 0)
    assert len(msgs) == 1 and msgs[0].type == "imu" and d.bad == 1
    v = _vals(d)
    assert v["imu.acc.x"] == 0.5 and v["imu.g[1]"] == 2


def test_midi_running_status_and_clock():
    d = DECODERS["midi"]()
    data = bytes([0x90, 60, 100, 64, 90, 0xB0, 7, 99]) + bytes([0xF8]) * 30
    msgs = d.feed(data, 0)
    assert [m.type for m in msgs] == ["NOTE_ON", "NOTE_ON", "CONTROL"]
    assert msgs[0].summary.startswith("ch1 C4") and msgs[1].fields["note"] == 64
    d2 = DECODERS["midi"]()
    for k in range(48):                      # 120 BPM → 48 тактів за секунду
        d2.feed(bytes([0xF8]), k / 48.0)
    assert _vals(d2)["bpm"] == pytest.approx(120, abs=1)


def test_tfmini_and_pms_reference_frames():
    d = DECODERS["tfmini"]()
    # 59 59 dist=0x0123 str=0x0400 temp=0x0900 → контрольна сума — молодший байт суми
    fr = bytes([0x59, 0x59, 0x23, 0x01, 0x00, 0x04, 0x00, 0x09])
    fr += bytes([sum(fr) & 0xFF])
    m = d.feed(b"\x00\x59" + fr, 0)
    assert m and m[0].fields["distance"] == 0x123 and m[0].fields["temp"] == pytest.approx(0x900 / 8 - 256)
    p = DECODERS["pms"]()
    m = p.feed(px.pms_frame([5, 12, 20, 5, 12, 20, 900, 300, 50, 6, 2, 1]), 0)
    assert m and m[0].fields["pm25"] == 12 and _vals(p)["air"] == "добре"


def test_rtcm_station_position_roundtrip():
    g = GENS["rtcm3"]({"lat": 49.8397, "lon": 24.0297, "h": 296.0})
    d = DECODERS["rtcm3"]()
    msgs = d.feed(g.tick(0), 0)
    assert d.bad == 0 and [m.type for m in msgs] == ["1005", "1074", "1084", "1094"]
    v = _vals(d)
    assert v["base.lat"] == pytest.approx(49.8397, abs=1e-6) and v["base.lon"] == pytest.approx(24.0297, abs=1e-6)
    assert v["base.height"] == pytest.approx(296.0, abs=0.01) and v["GPS MSM4.sats"] == 9


def test_at_modem_dialog():
    g = GENS["at"]({"rssi": "20"})
    d = DECODERS["at"]()
    d.feed(b"AT+CSQ\r\n", 1.0)
    msgs = d.feed(g.on_rx(b"AT+CSQ\r\n", 1.0)[len(b"AT+CSQ\r\n"):], 1.25)
    v = _vals(d)
    assert v["signal_dbm"] == -73 and v["response_ms"] == pytest.approx(250)
    msgs = d.feed(g.on_rx(b"AT+FOO\r\n", 2.0), 2.0)
    assert msgs[-1].type == "ERROR" and not msgs[-1].ok
    d.feed(g.on_rx(b"AT+COPS?\r\n", 3.0), 3.0)
    assert _vals(d)["operator"] == "Kyivstar"


def test_generic_view_command_buttons(qapp):
    from PyQt6.QtWidgets import QPushButton
    from serial_tools.protocols.views import GenericView
    v = GenericView()
    sent = []
    v.send.connect(lambda data, title: sent.append((data, title)))
    v.set_decoder(DECODERS["rosserial"]())
    btns = [v.cmd_row.itemAt(i).widget() for i in range(v.cmd_row.count())]
    assert len(btns) == 2 and all(isinstance(b, QPushButton) for b in btns)
    for b in btns:
        b.click()
    assert sent[0][0] == px.rosserial_frame(0, b"") and sent[1][0][4:7] != b"" and len(sent[1][0]) == 16
