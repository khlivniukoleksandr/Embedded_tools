"""Розділ «Дрони»: MAVLink-сесія, MSP/CLI, CRSF-параметри, DroneCAN, логи польотів, калькулятори, SITL, сторінка."""
import io
import math
import struct
import time

import pytest

from conftest import pump


def wait(qapp, cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _sim(gen, session):
    from drones.link import DroneLink
    link = DroneLink()
    link.data.connect(lambda b, ts: session.feed(b, ts))
    session.send.connect(link.write)
    link.open_sim(gen)
    return link


# ====================================== MAVLink ======================================
def test_mavlink_session_params_mission_commands(qapp):
    from drones.mav import MavSession, mode_list
    ses = MavSession()
    ev = {"acks": []}
    ses.params_done.connect(lambda n: ev.__setitem__("params", n))
    ses.mission_loaded.connect(lambda m: ev.__setitem__("mission", m))
    ses.param_changed.connect(lambda n, v: ev.__setitem__("changed", (n, v)))
    ses.ack.connect(lambda c, r: ev["acks"].append((c, r)))
    link = _sim("mavlink", ses)
    link.opened.connect(ses.start)
    try:
        assert wait(qapp, lambda: ses.vehicle())
        s = ses.summary()
        assert s["autopilot"] == "ArduPilot" and s["type"] == "QUADROTOR" and s["armed"] is True
        assert wait(qapp, lambda: ses.summary().get("cells"))
        assert len(ses.summary()["cells"]) == 4
        ses.download_params()
        assert wait(qapp, lambda: "params" in ev)
        assert ev["params"] == len(ses.params) and ses.param_total == len(ses.params) >= 10
        ses.download_mission()
        assert wait(qapp, lambda: "mission" in ev)
        assert ev["mission"][0].get("home")                   # ArduPilot: елемент 0 — дім
        cmds = [m["cmd"] for m in ev["mission"][1:]]
        assert cmds[0] == "NAV_TAKEOFF" and cmds[-1] == "NAV_RETURN_TO_LAUNCH" and cmds.count("NAV_WAYPOINT") == 4
        ses.set_param("RTL_ALT", 2500)
        assert wait(qapp, lambda: ev.get("changed") == ("RTL_ALT", 2500.0))
        modes = dict(mode_list(ses.vehicle()))
        assert "LOITER" in modes and "GUIDED" in modes
        ses.set_mode(modes["GUIDED"])
        ses.arm(False)
        assert wait(qapp, lambda: ses.summary()["mode"] == "GUIDED" and ses.summary()["armed"] is False)
        assert ("DO_SET_MODE", "ACCEPTED") in ev["acks"] and ("COMPONENT_ARM_DISARM", "ACCEPTED") in ev["acks"]
    finally:
        ses.stop()
        link.close()


def test_mav_param_missing_index_is_rerequested(qapp):
    """Якщо частина PARAM_VALUE загубилась — сесія дозапитує пропущені індекси."""
    from drones.mav import MavSession
    from serial_tools.sim.generators import BY_KEY
    gen = BY_KEY["mavlink"]()
    ses = MavSession()
    sent = []
    ses.send.connect(sent.append)
    ses.feed(gen.tick(0.1))                       # перший такт — HEARTBEAT
    ses.active = True
    ses.download_params()
    reply = b"".join(gen.on_rx(b, 0.3) for b in sent)
    for k in range(60):                           # симулятор віддає параметри порціями з черги
        reply += gen.tick(0.4 + k / 100)
    sent.clear()
    # викинути відповіді з індексами 2 і 5
    from serial_tools.protocols.mavlink import MavlinkDecoder
    from serial_tools.sim import generators
    keep = b""
    dec = MavlinkDecoder()
    i = 0
    while i < len(reply):
        n = (reply[i + 1] + 12) if reply[i] == 0xFD else (reply[i + 1] + 8)
        frame = reply[i:i + n]
        i += n
        m = dec.feed(frame)
        if m and m[0].type == "PARAM_VALUE" and m[0].fields["param_index"] in (2, 5):
            continue
        keep += frame
    ses.feed(keep)
    assert len(ses.param_index) == ses.param_total - 2
    ses._param_last = 0
    ses._tick()
    req = MavlinkDecoder().feed(b"".join(sent))
    asked = sorted(m.fields["param_index"] for m in req if m.type == "PARAM_REQUEST_READ")
    assert asked == [2, 5]
    back = b"".join(gen.on_rx(b, 0.9) for b in sent)
    for k in range(10):
        back += gen.tick(1.0 + k / 100)
    ses.feed(back)
    assert len(ses.param_index) == ses.param_total
    _ = generators


def test_param_files_parse_format_diff():
    from drones.mav import diff_params, format_param_file, parse_param_file
    mp = "# Mission Planner\nRTL_ALT,1500\nATC_RAT_RLL_P,0.135\n"
    qgc = "1\t1\tRTL_ALT\t2000\t4\n1\t1\tATC_RAT_RLL_P\t0.135\t9\n1\t1\tNEW_ONE\t1\t2\n"
    a, b = parse_param_file(mp), parse_param_file(qgc)
    assert a == {"RTL_ALT": 1500.0, "ATC_RAT_RLL_P": 0.135}
    assert b["RTL_ALT"] == 2000.0 and b["NEW_ONE"] == 1.0
    assert diff_params(a, b) == [("NEW_ONE", None, 1.0), ("RTL_ALT", 1500.0, 2000.0)]
    assert parse_param_file(format_param_file(b)) == b
    assert "RTL_ALT,2000\n" in format_param_file(b)


# ====================================== MSP / CLI ======================================
def test_msp_poll_cli_diff_and_motor_test(qapp):
    from drones.msp import MspSession, diff_configs
    ses = MspSession()
    out = []
    ses.cli_done.connect(lambda c, t: out.append((c, t)))
    link = _sim("msp", ses)
    link.opened.connect(ses.start)
    try:
        assert wait(qapp, lambda: ses.summary().get("version"))
        s = ses.summary()
        assert s["variant"] == "BTFL" and s["board"] == "STM32F405" and s["armed"] is False
        ses.set_motors([1150, 1000, 1000, 1000])
        assert wait(qapp, lambda: ses.summary()["motors"][:2] == [1150, 1000])
        ses.set_motors(None)
        assert wait(qapp, lambda: ses.summary()["motors"][0] == 1000)
        for c in ("diff all", "set p_roll = 52", "diff all"):
            ses.cli(c)
        assert wait(qapp, lambda: len(out) == 3)
        assert out[1] == ("set p_roll = 52", "p_roll set to 52")
        d = diff_configs(out[0][1], out[2][1])
        assert len(d) == 1 and d[0][1] == "set p_roll = 45" and d[0][2] == "set p_roll = 52"
        ses.exit_cli()
        assert wait(qapp, lambda: not ses.in_cli, 4)
        r0 = ses.summary()["roll"]
        assert wait(qapp, lambda: ses.summary()["roll"] != r0)
    finally:
        ses.stop()
        link.close()


def test_diff_parser_keys_by_section():
    from drones.msp import diff_configs, parse_diff
    a = "# master\nset gyro_lpf1_static_hz = 250\nprofile 0\nset p_pitch = 47\naux 0 0 0 1700 2100 0 0\nfeature GPS\n"
    b = "# master\nset gyro_lpf1_static_hz = 250\nprofile 0\nset p_pitch = 50\naux 0 0 0 1800 2100 0 0\n"
    keys = parse_diff(a)
    assert "profile 0|set p_pitch" in keys
    rows = {k: (x, y) for k, x, y in diff_configs(a, b)}
    assert rows["profile 0|set p_pitch"] == ("set p_pitch = 47", "set p_pitch = 50")
    assert rows["profile 0|aux 0"][1] == "aux 0 0 0 1800 2100 0 0"
    assert rows["profile 0|feature GPS"] == ("feature GPS", None)


# ====================================== CRSF / ELRS ======================================
def test_crsf_parameter_menu_write_and_confirm_command(qapp):
    from drones.crsf import CMD_CONFIRM, CMD_CONFIRM_NEEDED, CrsfConfig, display_value
    cf = CrsfConfig()
    done, states = [], []
    cf.load_done.connect(done.append)
    cf.command_state.connect(lambda a, f: states.append(f["status"]))
    link = _sim("crsf", cf)
    try:
        assert wait(qapp, lambda: link.is_open())
        cf.ping()
        assert wait(qapp, lambda: {0xEE, 0xEC} <= set(cf.devices))
        assert cf.devices[0xEE]["param_count"] == 13 and cf.devices[0xEE]["sw"] == "3.4.3"
        cf.load_fields(0xEE)
        assert wait(qapp, lambda: done, 10)
        tree = cf.tree(0xEE)
        names = [(d, f["name"]) for d, f in tree]
        assert (1, "Max Power") in names and (0, "Bind") in names
        rate = cf.devices[0xEE]["fields"][1]
        assert display_value(rate) == "250Hz(-108dBm)"
        cf.write(0xEE, rate, 5)
        assert wait(qapp, lambda: cf.devices[0xEE]["fields"][1]["value"] == 5)
        reset = next(f for _d, f in tree if f["name"] == "Reset to defaults")
        cf.command(0xEE, reset)
        assert wait(qapp, lambda: CMD_CONFIRM_NEEDED in states)
        cf.command(0xEE, reset, CMD_CONFIRM)
        assert wait(qapp, lambda: states and states[-1] == 0, 6)
        assert wait(qapp, lambda: cf.link() is not None)
    finally:
        link.close()


def test_crsf_entry_parsing_types():
    from drones.crsf import encode_value, parse_entry
    f = parse_entry(3, bytes([0, 0x02]) + b"Gain\0" + (300).to_bytes(2, "big") + (0).to_bytes(2, "big")
                    + (1000).to_bytes(2, "big") + (100).to_bytes(2, "big") + b"ms\0")
    assert (f["value"], f["min"], f["max"], f["default"], f["unit"]) == (300, 0, 1000, 100, "ms")
    assert encode_value(f, 512) == b"\x02\x00"
    fl = parse_entry(4, bytes([2, 0x08]) + b"Rate\0" + struct.pack(">iiii", 1550, 0, 5000, 1000) + bytes([2])
                     + struct.pack(">i", 5) + b"x\0")
    assert fl["value"] == 15.5 and fl["step"] == 0.05 and encode_value(fl, 12.34) == struct.pack(">i", 1234)
    hidden = parse_entry(5, bytes([0, 0x80 | 9]) + b"Secret\0a;b\0" + bytes([1, 0, 1, 0]) + b"\0")
    assert hidden["hidden"] and hidden["options"] == ["a", "b"] and hidden["value"] == 1


# ====================================== DroneCAN ======================================
def test_dronecan_bit_serialization_roundtrip():
    from drones.dronecan import BitReader, BitWriter, dec_esc_status, enc_esc_status
    for n, v in ((18, -1234), (37, -17_999_999_999), (27, 99999), (14, -8000), (7, -60), (5, -9)):
        r = BitReader(BitWriter().u(3, 5).i(n, v).u(5, 17).bytes())
        assert (r.u(3), r.i(n), r.u(5)) == (5, v, 17)
    st = dec_esc_status(BitReader(enc_esc_status(2, 16.0, 4.5, 40.0, -12000, 55)))
    assert st["esc_index"] == 2 and st["rpm"] == -12000 and st["power_pct"] == 55
    assert abs(st["voltage"] - 16.0) < 0.01 and abs(st["temperature_c"] - 40.0) < 0.2
    # NodeStatus із специфікації: uptime=1, health=WARNING(1), mode=MAINTENANCE(2) → байт 4 = 01 010 000
    from drones.dronecan import enc_node_status
    assert enc_node_status(1, 1, 2, 0, 0x1234) == bytes([1, 0, 0, 0, 0b01010000, 0x34, 0x12])


def test_dronecan_ids_and_multiframe():
    from drones.dronecan import parse_id, split_transfer, srv_id, msg_id, transfer_crc, crc16
    assert crc16(b"123456789") == 0x29B1              # CRC-16/CCITT-FALSE, контрольне значення
    i = parse_id(msg_id(341, 42, 16))
    assert (i["type_id"], i["src"], i["service"], i["priority"]) == (341, 42, False, 16)
    s = parse_id(srv_id(11, True, 20, 125))
    assert (s["type_id"], s["request"], s["dst"], s["src"], s["service"]) == (11, True, 20, 125, True)
    frames = split_transfer(bytes(range(20)), 7, 0x1234)
    assert len(frames) == 4 and frames[0][-1] == 0x80 | 7 and frames[-1][-1] & 0x40
    assert [(f[-1] >> 5) & 1 for f in frames] == [0, 1, 0, 1]
    body = b"".join(f[:-1] for f in frames)
    assert struct.unpack("<H", body[:2])[0] == transfer_crc(0x1234, bytes(range(20))) and body[2:] == bytes(range(20))


def test_dronecan_bus_nodes_allocation_params(qapp):
    from drones.dronecan import DroneCanBus
    bus = DroneCanBus()
    bus.listen_only = False
    bus.allocator = True
    params, notes = [], []
    bus.param_received.connect(lambda n, i, f: params.append((n, i, f)))
    bus.note.connect(notes.append)
    link = _sim("dronecan", bus)
    link.opened.connect(bus.start)
    try:
        assert wait(qapp, lambda: len([n for n in bus.nodes.values() if n.get("name")]) >= 4, 10)
        assert bus.nodes[10]["name"] == "org.ardupilot.sim_gps"
        assert wait(qapp, lambda: "gnss.Fix2" in bus.nodes[10].get("data", {}) and "esc.Status" in bus.nodes[20].get("data", {}))
        fix = bus.nodes[10]["data"]["gnss.Fix2"]
        assert abs(fix["lat"] - 50.4501) < 1e-3 and fix["status"] == "3D_FIX" and fix["sats"] == 12
        assert wait(qapp, lambda: bus.alloc_table, 6)
        nid = list(bus.alloc_table.values())[0]
        assert wait(qapp, lambda: nid in bus.nodes, 4)
        bus.param_get(20, 2)
        assert wait(qapp, lambda: params)
        assert params[0][2]["name"] == "GAIN" and params[0][2]["value"] == 1.5 and params[0][2]["max"] == 10.0
        params.clear()
        bus.param_set(20, "RATE_HZ", 50)                    # int64 → багатокадровий запит з CRC
        assert wait(qapp, lambda: params)
        assert params[0][2]["value"] == 50
    finally:
        bus.stop()
        link.close()


# ====================================== логи ======================================
def _dataflash():
    """Мінімальний DataFlash: FMT (самоопис), FMT для PARM/GPS/MODE/MSG і кілька записів."""
    def fmt(t, name, f, cols, ln):
        return b"\xa3\x95\x80" + struct.pack("<BB4s16s64s", t, ln, name.encode(), f.encode(), cols.encode())
    out = fmt(128, "FMT", "BBnNZ", "Type,Length,Name,Format,Columns", 89)
    out += fmt(129, "PARM", "QNf", "TimeUS,Name,Value", 3 + 8 + 16 + 4)
    out += fmt(130, "GPS", "QBIHBcLLefffB", "TimeUS,Status,GMS,GWk,NSats,HDop,Lat,Lng,Alt,Spd,GCrs,VZ,U", 46)
    out += fmt(131, "MODE", "QMBB", "TimeUS,Mode,ModeNum,Rsn", 3 + 8 + 3)
    out += fmt(132, "MSG", "QZ", "TimeUS,Message", 3 + 8 + 64)
    out += b"\xa3\x95\x84" + struct.pack("<Q64s", 1_000_000, b"ArduCopter V4.5.7")
    out += b"\xa3\x95\x81" + struct.pack("<Q16sf", 1_000_000, b"RTL_ALT", 1500.0)
    for k in range(10):
        out += b"\xa3\x95\x82" + struct.pack("<QBIHBhiiifffB", 1_000_000 + k * 200_000, 3, 0, 0, 12, 80,
                                             int((50.45 + k * 1e-5) * 1e7), int(30.52 * 1e7), 18000 + k * 100, 1.0, 0.0, 0.0, 1)
    out += b"\xa3\x95\x83" + struct.pack("<QBBB", 1_500_000, 5, 5, 0)
    out += b"garbage!" + b"\xa3\x95\x84" + struct.pack("<Q64s", 2_900_000, b"PreArm: Bad compass")
    return out


def test_dataflash_loader(tmp_path):
    from drones import logs
    p = tmp_path / "flight.bin"
    p.write_bytes(_dataflash())
    log = logs.load(str(p))
    assert log.kind == "dataflash" and log.params == {"RTL_ALT": 1500.0}
    g = log.series["GPS"]
    assert len(g["t"]) == 10 and g["fields"]["HDop"][0] == pytest.approx(0.8) and g["fields"]["Alt"][1] == pytest.approx(181.0)
    assert log.modes == [(0.5, "LOITER")]                      # назва режиму — з повідомлення «ArduCopter …»
    assert [m[2] for m in log.messages] == ["ArduCopter V4.5.7", "PreArm: Bad compass"] and log.messages[1][1] == 4
    assert len(log.track) == 10 and log.info["skipped_bytes"] == 8
    s = log.summary()
    assert s["max_alt"] == pytest.approx(9.0) and s["distance"] == pytest.approx(10.0, rel=0.05)
    buf = io.StringIO()
    log.to_csv("GPS", buf)
    assert buf.getvalue().splitlines()[0].startswith("time_s,Status,GMS")


def _ulog():
    def msg(t, body):
        return struct.pack("<HB", len(body), ord(t)) + body
    out = b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 1_000_000)
    out += msg("B", bytes(40))
    out += msg("I", bytes([len("char[3] sys_name")]) + b"char[3] sys_namePX4")
    out += msg("F", b"vehicle_status:uint64_t timestamp;uint8_t nav_state;uint8_t arming_state;uint8_t[6] _padding0;")
    out += msg("F", b"vec:float x;float y;")
    out += msg("F", b"pose:uint64_t timestamp;vec[2] v;int16_t[3] acc;")
    out += msg("P", bytes([len("float MPC_XY_VEL_MAX")]) + b"float MPC_XY_VEL_MAX" + struct.pack("<f", 12.0))
    out += msg("A", struct.pack("<BH", 0, 1) + b"vehicle_status")
    out += msg("A", struct.pack("<BH", 1, 2) + b"pose")
    out += msg("D", struct.pack("<HQBB", 1, 2_000_000, 2, 2))            # без хвостового _padding — як у PX4
    out += msg("D", struct.pack("<HQBB", 1, 3_000_000, 5, 1) + bytes(6))
    out += msg("D", struct.pack("<HQffffhhh", 2, 2_500_000, 1.0, 2.0, 3.0, 4.0, -1, 0, 1))
    out += msg("L", struct.pack("<BQ", ord("3"), 2_200_000) + b"[commander] Takeoff denied")
    return out


def test_ulog_loader_nested_padding_and_multi(tmp_path):
    from drones import logs
    p = tmp_path / "log.ulg"
    p.write_bytes(_ulog())
    log = logs.load(str(p))
    assert log.kind == "ulog" and log.info["sys_name"] == "PX4" and log.params["MPC_XY_VEL_MAX"] == 12.0
    vs = log.series["vehicle_status"]
    assert vs["t"] == [1.0, 2.0] and vs["fields"]["nav_state"] == [2, 5]
    pose = log.series["pose[1]"]["fields"]
    assert pose["v[0].x"] == [1.0] and pose["v[1].y"] == [4.0] and pose["acc[0]"] == [-1]
    assert log.modes == [(1.0, "POSCTL"), (2.0, "AUTO.RTL")]
    assert log.messages == [(1.2, 3, "[commander] Takeoff denied")]


def test_tlog_and_csv_loaders(tmp_path):
    from drones import logs
    from serial_tools.protocols.mavlink import defs, mav_pack
    by = defs()["by_name"]
    data = b""
    for k in range(5):
        ts = 1_700_000_000_000_000 + k * 500_000
        data += struct.pack(">Q", ts) + mav_pack(by["GLOBAL_POSITION_INT"], {"lat": int(50.45e7) + k * 100, "lon": int(30.52e7),
                                                                              "relative_alt": 10_000 + k * 1000}, k, 1, 1)
        data += struct.pack(">Q", ts) + mav_pack(by["HEARTBEAT"], {"type": 2, "autopilot": 3, "base_mode": 0x81,
                                                                    "custom_mode": 5 if k < 3 else 6}, k, 1, 1)
    data += struct.pack(">Q", 1_700_000_002_600_000) + mav_pack(by["STATUSTEXT"], {"severity": 2, "text": "Crash: Disarming"}, 9, 1, 1)
    p = tmp_path / "x.tlog"
    p.write_bytes(data)
    log = logs.load(str(p))
    assert log.kind == "tlog" and len(log.series["GLOBAL_POSITION_INT"]["t"]) == 5
    assert [m for _t, m in log.modes] == ["LOITER", "RTL"] and log.track[-1][3] == pytest.approx(14.0)
    assert log.messages[-1][1:] == (2, "Crash: Disarming") and log.summary()["errors"] == 1
    c = tmp_path / "bb.csv"
    c.write_text("time (us),vbatLatest (V),GPS_coord[0],GPS_coord[1]\n1000000,16.4,504500000,305200000\n"
                 "1100000,16.3,504500100,305200000\n", encoding="utf-8")
    cl = logs.load(str(c))
    assert cl.series["CSV"]["t"] == pytest.approx([0.0, 0.1]) and cl.track[0][1] == pytest.approx(50.45)


def test_unknown_log_format_rejected(tmp_path):
    from drones import logs
    p = tmp_path / "x.dat"
    p.write_bytes(b"hello world, not a log")
    with pytest.raises(ValueError):
        logs.load(str(p))


# ====================================== калькулятори й SITL ======================================
def test_calculators():
    from drones import calc
    p = calc.pack(6, 1, 1300, "LiPo", 120)
    assert p["v_nominal"] == pytest.approx(22.2) and p["energy_wh"] == pytest.approx(28.86) and p["max_current_a"] == 156
    assert calc.flight_time(1500, 18, 0.8) == pytest.approx(4.0)
    h = calc.hover(650, 4, 1100, 6, efficiency_g_per_w=6)
    assert h["twr"] == pytest.approx(6.77, abs=0.01) and h["verdict"] == "freestyle"
    assert h["hover_throttle_pct"] == pytest.approx(math.sqrt(650 / 4400) * 100)
    pr = calc.prop(1950, 6, 5.1, 4.3)
    assert pr["rpm_no_load"] == pytest.approx(49140) and 0.7 < pr["mach"] < 0.85
    assert calc.c_check(1500, 100, 120) == (150.0, pytest.approx(25.0)) and calc.required_c(1500, 120) == 80
    assert calc.range_km(20, 60) == pytest.approx(8.0)
    # 100 мВт, −105 dBm, 2.4 ГГц, без запасу → ~ 23 км у вільному просторі
    assert 15 < calc.link_budget(20, -105, 2440, 0, 0) < 40


def test_sitl_commands(tmp_path):
    from drones.sitl import ardupilot_cmd, missing_tool, px4_cmd
    (tmp_path / "build" / "sitl").mkdir(parents=True)
    args, cwd = ardupilot_cmd(str(tmp_path), "ArduPlane", "plane", "CMAC", 2, "--console", dds=True)
    assert args[0].endswith("sim_vehicle.py") and args[1:5] == ["-v", "ArduPlane", "-f", "plane"]
    assert "--out=udp:127.0.0.1:14550" in args and "--no-rebuild" in args and "--enable-dds" in args
    assert "--console" in args and "-35.363261,149.16523,584,353" in args and cwd == str(tmp_path)
    args, cwd, env = px4_cmd(str(tmp_path), "gz_x500", "Kyiv", 3)
    assert args == ["make", "px4_sitl", "gz_x500"] and env["PX4_HOME_LAT"] == "50.4501" and env["PX4_SIM_SPEED_FACTOR"] == "3"
    assert "sim_vehicle.py" in missing_tool([str(tmp_path / "Tools/autotest/sim_vehicle.py")], None)
    assert missing_tool(["definitely-not-a-real-tool-xyz"], None)


# ====================================== сторінка ======================================
def test_drones_page_autodetect_and_tabs(qapp):
    from drones.page import DronesPage
    pg = DronesPage()
    pg.resize(1300, 850)
    pg.show()
    try:
        pg.kind.setCurrentIndex(pg.kind.findData("sim"))
        pg.protocol.setCurrentIndex(pg.protocol.findData("auto"))
        for gen, proto in (("mavlink", "mavlink"), ("crsf", "crsf")):
            pg.simgen.setCurrentIndex(pg.simgen.findData(gen))
            pg.toggle_connection()
            assert wait(qapp, lambda: pg.proto == proto and pg.summary().get("connected"))
            for i in range(pg.tabs.count()):
                pg.tabs.setCurrentIndex(i)
                pump(0.05)
            assert pg.t_insp.types
            pg.toggle_connection()
            assert wait(qapp, lambda: not pg.link.is_open(), 3)
        # «справжнє» автовизначення: протокол невідомий заздалегідь
        pg._detect = __import__("drones.page", fromlist=["_ProtoDetect"])._ProtoDetect()
        from serial_tools.sim.generators import BY_KEY
        g = BY_KEY["mavlink"]()
        pg.proto = None
        pg._on_data(b"".join(g.tick(k / 10) for k in range(1, 30)), time.time())
        assert pg.proto == "mavlink"
        pg.proto = None
        pg._detect = __import__("drones.page", fromlist=["_ProtoDetect"])._ProtoDetect()
        g = BY_KEY["dronecan"]()
        pg._on_data(b"".join(g.tick(k / 100) for k in range(1, 40)), time.time())
        assert pg.proto == "dronecan"
        assert not pg.busy()
    finally:
        pg.shutdown()
        pg.close()


def test_pages_are_built_lazily(qapp, monkeypatch):
    """При старті створюється лише головна; решта (і SSH, і Serial) — при першому відкритті чи зверненні."""
    from core.app_settings import settings
    from shell.window import PAGE_ATTR, ShellWindow
    monkeypatch.setitem(settings.data, "monitor_enabled", False)
    monkeypatch.setitem(settings.data, "remember_last_page", False)
    w = ShellWindow()
    try:
        assert w.pages.built_keys() == ["home"]
        st = w._status()
        assert st["ssh"] is None and st["serial"] == "" and w.pages.built_keys() == ["home"]
        w._update_rail()
        assert w.pages.built_keys() == ["home"]
        w.go("serial")
        assert w.pages.is_built("serial") and not w.pages.is_built("ssh")
        assert w.ssh.summary()["total"] >= 0 and w.pages.is_built("ssh")
        assert "drones" in w.pages and "drones" in list(w.pages)
        assert not w.pages.is_built("drones")
        w.go("drones")
        assert w.pages.is_built("drones") and w.stack.currentWidget() is w._holders["drones"]
        assert w.drones.tabs.count() == 11
        assert w.ros2 is w.pages["ros2"] and w.pages.is_built("ros2")       # доступ через атрибут теж будує
        assert set(PAGE_ATTR) - set(w.pages.built_keys()), "усе одно мали лишитися незбудовані сторінки"
        from drones.page import DronesPage
        assert isinstance(w.drones, DronesPage)
    finally:
        w.close()
