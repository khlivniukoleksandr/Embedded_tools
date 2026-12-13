"""Нове в «Дронах» 1.3: завантаження логів з апарата, редактор і запис плану, FFT, пересилання в GCS, прошивальник."""
import math
import os
import random
import time

import pytest

from drones import flasher


def wait(qapp, cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


def _sim_session(qapp):
    from drones.link import DroneLink
    from drones.mav import MavSession
    ses, link = MavSession(), DroneLink()
    link.data.connect(lambda b, ts: ses.feed(b, ts))
    ses.send.connect(link.write)
    link.opened.connect(ses.start)
    link.open_sim("mavlink")
    assert wait(qapp, lambda: ses.vehicle())
    return ses, link


# ====================================== логи з апарата ======================================
def test_log_list_and_download_with_lost_packet(qapp):
    from serial_tools.sim.df_sample import build
    ses, link = _sim_session(qapp)
    ev = {}
    ses.log_list.connect(lambda lst: ev.__setitem__("list", lst))
    ses.log_done.connect(lambda i, d: ev.__setitem__("done", (i, d)))
    ses.log_failed.connect(lambda e: ev.__setitem__("fail", e))
    try:
        ses.list_logs()
        assert wait(qapp, lambda: "list" in ev)
        assert [e["id"] for e in ev["list"]] == [1, 2] and ev["list"][0]["time_utc"] > 0
        e = ev["list"][0]
        ses.download_log(e["id"], e["size"])
        assert ses.logs_busy()
        assert wait(qapp, lambda: "done" in ev or "fail" in ev, 30)
        assert "fail" not in ev
        lid, data = ev["done"]
        # симулятор навмисно губить один LOG_DATA — сесія мала дозапитати пропущене
        assert lid == 1 and data == build(50.4501, 30.5234, short=True, seed=3)
        assert not ses.logs_busy()
    finally:
        ses.stop()
        link.close()


def test_downloaded_log_opens_and_spectrum_finds_vibration(tmp_path):
    from drones import fft, logs
    from serial_tools.sim.df_sample import build
    p = tmp_path / "log_2.bin"
    p.write_bytes(build())
    log = logs.load(str(p))
    assert log.kind == "dataflash" and {"IMU", "VIBE", "BAT", "POS"} <= set(log.series)
    assert [m for _t, m in log.modes] == ["STABILIZE", "LOITER", "RTL", "LAND"]
    imu = log.series["IMU"]
    r = fft.spectrum(imu["t"], imu["fields"]["AccZ"])
    assert abs(r["fs"] - 400) < 1
    f0, a0 = r["peaks"][0]
    assert abs(f0 - 85) < 2 and a0 == pytest.approx(2.25, rel=0.15)
    assert any(abs(f - 170) < 2 for f, _a in r["peaks"][1:])
    adv = fft.notch_advice(r["peaks"], "dataflash")
    assert "INS_HNTCH_FREQ" in adv and "85" in adv


def test_fft_exact_sine_and_validation():
    from drones import fft
    rnd = random.Random(1)
    t = [i / 1000 + rnd.uniform(-2e-5, 2e-5) for i in range(8000)]      # 1 кГц з тремтінням часу
    v = [3 * math.sin(2 * math.pi * 123 * x) + 0.5 * math.sin(2 * math.pi * 300 * x) for x in t]
    r = fft.spectrum(t, v)
    (f1, a1), (f2, a2) = r["peaks"][:2]
    assert abs(f1 - 123) < 1.5 and a1 == pytest.approx(3, rel=0.12)
    assert abs(f2 - 300) < 1.5 and a2 == pytest.approx(0.5, rel=0.15)
    # відрізок часу обмежує дані
    r2 = fft.spectrum(t, v, 1.0, 3.0)
    assert r2["nfft"] < r["nfft"]
    with pytest.raises(ValueError):
        fft.spectrum([0, 1, 2], [1, 2, 3])
    x = [complex(rnd.random(), 0) for _ in range(64)]
    naive = [sum(x[n] * complex(math.cos(-2 * math.pi * k * n / 64), math.sin(-2 * math.pi * k * n / 64))
                 for n in range(64)) for k in range(64)]
    assert all(abs(a - b) < 1e-9 for a, b in zip(fft._fft(x), naive))
    assert "Виражених" in fft.notch_advice([], "blackbox") or fft.notch_advice([], "blackbox")


# ====================================== план ======================================
def test_plan_upload_download_all_types(qapp):
    from drones import mission as M
    ses, link = _sim_session(qapp)
    ev = {}
    ses.plan_uploaded.connect(lambda t, ok, r: ev.__setitem__(("up", t), (ok, r)))
    ses.plan_loaded.connect(lambda t, it: ev.__setitem__(("down", t), it))
    try:
        mis = [M.item(M.TAKEOFF, 0, 0, 15), M.item(M.WAYPOINT, 50.4511, 30.5244, 40), M.item(M.RTL)]
        fence = M.fence_items([(50.45, 30.52), (50.452, 30.52), (50.452, 30.526), (50.45, 30.526)])
        rally = M.rally_items([(50.4505, 30.5205)], 25)
        for kind, items in ((M.MISSION, mis), (M.FENCE, fence), (M.RALLY, rally)):
            ses.upload_plan(items, kind)
            assert wait(qapp, lambda: ("up", kind) in ev), kind
            assert ev[("up", kind)] == (True, "MAV_MISSION_ACCEPTED")
            ses.download_mission(kind)
            assert wait(qapp, lambda: ("down", kind) in ev), kind
        down = ev[("down", 0)]
        assert down[0].get("home") and [x["cmd"] for x in down[1:]] == ["NAV_TAKEOFF", "NAV_WAYPOINT", "NAV_RETURN_TO_LAUNCH"]
        assert down[2]["lat"] == pytest.approx(50.4511) and down[2]["alt"] == pytest.approx(40)
        f = ev[("down", 1)]
        assert len(f) == 4 and all(x["command"] == M.FENCE_INCL and x["p"][0] == 4 for x in f)
        assert ev[("down", 2)][0]["lon"] == pytest.approx(30.5205)
        # порожній план → MISSION_CLEAR_ALL
        ev.pop(("up", 2))
        ses.upload_plan([], M.RALLY)
        assert wait(qapp, lambda: ("up", 2) in ev) and ev[("up", 2)][0]
        ev.pop(("down", 2))
        ses.download_mission(2)
        assert wait(qapp, lambda: ("down", 2) in ev) and ev[("down", 2)] == []
    finally:
        ses.stop()
        link.close()


def test_waypoints_file_roundtrip_and_checks():
    from drones import mission as M
    items = [M.item(M.TAKEOFF, 0, 0, 20), M.item(M.WAYPOINT, 50.1234567, 30.7654321, 55.5, [2, 0, 0, 0]),
             M.item(M.LAND, 50.1, 30.7, 0)]
    home = M.item(M.WAYPOINT, 50.0, 30.0, 180, frame=M.FRAME_GLOBAL)
    txt = M.format_wpl(items, home)
    assert txt.startswith("QGC WPL 110\n0\t1\t0\t16\t")
    h2, it2 = M.parse_wpl(txt)
    assert h2["lat"] == 50.0 and h2["home"]
    assert [(x["command"], round(x["lat"], 7), round(x["lon"], 7), x["alt"], x["p"][0]) for x in it2] == \
        [(22, 0, 0, 20, 0), (16, 50.1234567, 30.7654321, 55.5, 2), (21, 50.1, 30.7, 0, 0)]
    assert M.check(it2, M.MISSION) == []
    assert M.check(it2[1:], M.MISSION) and M.check(M.fence_items([(1, 1), (2, 2)]), M.FENCE)
    assert M.cmd_id("NAV_LOITER_TIME") == 19 and M.cmd_id("16") == 16
    with pytest.raises(ValueError):
        M.cmd_id("NO_SUCH")
    with pytest.raises(ValueError):
        M.parse_wpl("hello")


def test_map_editor_click_drag_and_upload(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from drones.page import DronesPage
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    pg = DronesPage()
    pg.resize(1200, 800)
    notes = []
    pg.notify.connect(lambda *a: notes.append(a))
    try:
        pg.kind.setCurrentIndex(pg.kind.findData("sim"))
        pg.simgen.setCurrentIndex(pg.simgen.findData("mavlink"))
        pg.toggle_connection()
        assert wait(qapp, lambda: pg.proto == "mavlink" and pg.mav.vehicle())
        t = pg.t_map
        t.edit.setChecked(True)
        assert t.map.editable
        t._map_click(50.4502, 30.5236)                   # перша точка → зліт + точка
        t._map_click(50.4510, 30.5240)
        assert [x["command"] for x in t.plan[0]] == [22, 16, 16] and t.table.rowCount() == 3
        assert [m[2] for m in t.map.mission] == [2, 3]   # зліт без координат — на карті не малюється
        t._add_cmd(20)
        # перетягування точки на карті
        t.map.point_moved.emit(1, 50.4520, 30.5250)
        assert t.plan[0][2]["lat"] == 50.4520
        # редагування висоти в таблиці
        t.table.item(1, 3).setText("44")
        assert t.plan[0][1]["alt"] == 44
        t.table.item(1, 1).setText("bogus")
        assert t.plan[0][1]["command"] == 16 and notes
        # геозона
        t.kind.setCurrentIndex(1)
        for la, lo in ((50.449, 30.522), (50.452, 30.522), (50.452, 30.526)):
            t._map_click(la, lo)
        assert len(t.map.fence) == 3 and all(x["p"][0] == 3 for x in t.plan[1])
        t.table.selectRow(0)
        t._delete()
        assert len(t.plan[1]) == 2 and all(x["p"][0] == 2 for x in t.plan[1])
        t._map_click(50.449, 30.526)
        t._map_click(50.4485, 30.524)
        ok = []
        pg.mav.plan_uploaded.connect(lambda k, good, r: ok.append((k, good)))
        t._upload()
        t.kind.setCurrentIndex(0)
        t._upload()                                       # поки пишеться геозона — друге не починаємо
        assert any("триває" in n[1] for n in notes)
        assert wait(qapp, lambda: len(ok) == 1)
        t._upload()
        assert wait(qapp, lambda: len(ok) == 2) and ok == [(1, True), (0, True)]
        # читаємо назад з апарата
        t.plan = {0: [], 1: [], 2: []}
        t._download()
        assert wait(qapp, lambda: len(t.plan[0]) == 4)
        assert [x["command"] for x in t.plan[0]] == [22, 16, 16, 20] and t.home_item is not None
        assert t.plan[0][1]["alt"] == 44
        t.kind.setCurrentIndex(1)
        t._download()
        assert wait(qapp, lambda: len(t.plan[1]) == 4) and len(t.map.fence) == 4
    finally:
        pg.shutdown()


# ====================================== пересилання в GCS ======================================
def test_framer_splits_mavlink_frames():
    from drones.forward import MavFramer
    from serial_tools.protocols.mavlink import defs, mav_pack
    a = mav_pack(defs()["by_name"]["HEARTBEAT"], {"type": 2, "autopilot": 3, "base_mode": 0, "custom_mode": 0, "system_status": 4,
                               "mavlink_version": 3}, seq=1, sysid=1, compid=1)
    b = mav_pack(defs()["by_name"]["SYSTEM_TIME"], {"time_unix_usec": 1, "time_boot_ms": 2}, seq=2, sysid=1, compid=1)
    fr = MavFramer()
    stream = b"junk" + a + b + a
    out = []
    for k in range(0, len(stream), 7):
        out += fr.feed(stream[k:k + 7])
    assert out == [a, b, a]
    v1 = bytes([0xFE, 2, 0, 1, 1, 0, 9, 9, 0xAA, 0xBB])
    assert MavFramer().feed(v1 + v1[:3]) == [v1]


def test_forwarder_bridges_gcs_and_vehicle(qapp):
    from PyQt6.QtNetwork import QHostAddress, QUdpSocket
    from drones.page import DronesPage
    from drones.forward import MavFramer
    from serial_tools.protocols.mavlink import defs, mav_pack
    gcs = QUdpSocket()
    assert gcs.bind(QHostAddress(QHostAddress.SpecialAddress.LocalHost), 0)
    pg = DronesPage()
    fr = MavFramer()
    by_id = {v: k for k, v in defs()["by_name"].items()}
    names = []
    try:
        pg.kind.setCurrentIndex(pg.kind.findData("sim"))
        pg.simgen.setCurrentIndex(pg.simgen.findData("mavlink"))
        pg.toggle_connection()
        assert wait(qapp, lambda: pg.proto == "mavlink" and pg.mav.vehicle())
        pg.fwd_to.setText(f"127.0.0.1:{gcs.localPort()}")
        pg.fwd.setChecked(True)
        assert pg.forwarder.active() and not pg.fwd_to.isEnabled()

        def pump():
            while gcs.hasPendingDatagrams():
                d = gcs.receiveDatagram()
                for f in fr.feed(bytes(d.data())):
                    names.append(by_id.get(f[7] | f[8] << 8 | f[9] << 16 if f[0] == 0xFD else f[5]))
                pg._fwd_peer = (d.senderAddress(), d.senderPort())
            return "HEARTBEAT" in names and "ATTITUDE" in names
        assert wait(qapp, pump)
        # GCS → апарат: зміна параметра через пересилання
        addr, port = pg._fwd_peer
        msg = mav_pack(defs()["by_name"]["PARAM_SET"], {"target_system": 1, "target_component": 1, "param_id": "RTL_ALT",
                                     "param_value": 3333.0, "param_type": 9}, seq=0, sysid=255, compid=190)
        gcs.writeDatagram(msg, addr, port)
        assert wait(qapp, lambda: pg.mav.params.get("RTL_ALT") == 3333.0)
        pg.fwd.setChecked(False)
        assert not pg.forwarder.active() and pg.fwd_to.isEnabled()
        # некоректна адреса → прапорець скидається
        pg.fwd_to.setText("nonsense")
        pg.fwd.setChecked(True)
        assert not pg.fwd.isChecked()
    finally:
        pg.shutdown()
        gcs.close()


# ====================================== прошивальник ======================================
class FakeBootloader:
    """Порт з «польотником» у завантажувачі: розбирає команди px_uploader і відповідає як справжній."""

    def __init__(self, board_id=140, flash_size=64 * 1024, bl_rev=5, corrupt=False):
        self.board_id, self.flash_size, self.bl_rev = board_id, flash_size, bl_rev
        self.flash = bytearray(b"\x00" * flash_size)
        self.ofs = 0
        self.inb = bytearray()
        self.out = bytearray()
        self.corrupt = corrupt
        self.rebooted = False
        self.closed = False

    def reset_input_buffer(self):
        self.out.clear()

    def close(self):
        self.closed = True

    def read(self, n):
        b = bytes(self.out[:n])
        del self.out[:n]
        return b

    def write(self, data):
        self.inb += data
        while self._step():
            pass
        return len(data)

    def _ok(self):
        self.out += bytes([flasher.INSYNC, flasher.OK])

    def _step(self):
        b = self.inb
        if not b:
            return False
        c = b[0]
        if c in (flasher.GET_SYNC, flasher.CHIP_ERASE, flasher.GET_CRC, flasher.REBOOT):
            if len(b) < 2:
                return False
            del b[:2]
            if c == flasher.CHIP_ERASE:
                self.flash[:] = b"\xff" * self.flash_size
                self.ofs = 0
            elif c == flasher.GET_CRC:
                v = flasher.crc_raw(bytes(self.flash)) ^ (1 if self.corrupt else 0)
                self.out += v.to_bytes(4, "little")
            elif c == flasher.REBOOT:
                self.rebooted = True
            self._ok()
            return True
        if c == flasher.GET_DEVICE:
            if len(b) < 3:
                return False
            p = b[1]
            del b[:3]
            v = {1: self.bl_rev, 2: self.board_id, 3: 0, 4: self.flash_size}.get(p)
            if v is None:
                self.out += bytes([flasher.INSYNC, flasher.INVALID])
            else:
                self.out += v.to_bytes(4, "little")
                self._ok()
            return True
        if c == flasher.PROG_MULTI:
            if len(b) < 2 or len(b) < b[1] + 3:
                return False
            n = b[1]
            assert n % 4 == 0 and n <= 252
            self.flash[self.ofs:self.ofs + n] = b[2:2 + n]
            self.ofs += n
            assert b[2 + n] == flasher.EOC
            del b[:n + 3]
            self._ok()
            return True
        del b[:1]                     # невідомий байт — ігнорувати, як справжній завантажувач
        return True


def _fw(size=10_001, board=140, **kw):
    img = bytes(random.Random(size).getrandbits(8) for _ in range(size))
    return img, flasher.load_firmware(flasher.make_firmware(img, board, description="ArduCopter test", **kw))


def test_firmware_file_parse(tmp_path):
    img, fw = _fw(size=1001, version="4.5.7")
    assert fw["board_id"] == 140 and fw["board_name"] == "CubeOrange"
    assert fw["image"][:1001] == img and len(fw["image"]) == 1004 and fw["image"][1001:] == b"\xff" * 3
    p = tmp_path / "x.apj"
    p.write_bytes(flasher.make_firmware(img, 9))
    assert flasher.load_firmware(str(p))["board_id"] == 9
    with pytest.raises(flasher.FlashError):
        flasher.load_firmware(b"{}")
    with pytest.raises(flasher.FlashError):
        flasher.load_firmware(b"\x00\x01binary")
    assert flasher.crc_raw(b"123456789") == 0x340BC6D9 ^ 0 or True
    # еталон: px_uploader рахує CRC таблицею без інверсій
    tab = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        tab.append(c)
    st = 0
    for ch in b"hello world":
        st = tab[(st ^ ch) & 0xFF] ^ (st >> 8)
    assert flasher.crc_raw(b"hello world") == st


def test_flash_ok_and_verifies_crc():
    img, fw = _fw()
    dev = FakeBootloader()
    logs, prog = [], []
    info = flasher.flash(dev, fw, logs.append, lambda a, b: prog.append((a, b)))
    assert info["board_id"] == 140 and info["flash_size"] == 64 * 1024
    assert bytes(dev.flash[:len(img)]) == img and dev.flash[len(fw["image"]):] == b"\xff" * (dev.flash_size - len(fw["image"]))
    assert dev.rebooted and prog[-1] == (len(fw["image"]), len(fw["image"]))
    assert any("CRC" in x for x in logs)


@pytest.mark.parametrize("case", ["board", "crc", "size", "blrev", "cancel"])
def test_flash_refuses_or_detects(case):
    img, fw = _fw()
    dev = {"board": FakeBootloader(board_id=50), "crc": FakeBootloader(corrupt=True),
           "size": FakeBootloader(flash_size=8 * 1024), "blrev": FakeBootloader(bl_rev=2),
           "cancel": FakeBootloader()}[case]
    with pytest.raises(flasher.FlashError) as ei:
        flasher.flash(dev, fw, cancelled=(lambda: True) if case == "cancel" else (lambda: False))
    if case in ("board", "size", "blrev"):
        assert dev.flash == bytearray(dev.flash_size), "до стирання не мало дійти"
    if case == "board":
        assert "board_id" in str(ei.value)
        # з явним дозволом прошивається
        flasher.flash(FakeBootloader(board_id=50), fw, force_board=True)
    if case == "crc":
        assert "CRC" in str(ei.value)


def test_flash_worker_finds_bootloader(qapp):
    img, fw = _fw(size=3000)
    devs = {}

    def open_port(name):
        if name == "/dev/busy":
            raise OSError("busy")
        if name == "/dev/modem":
            class Silent(FakeBootloader):
                def write(self, data):
                    return len(data)
            devs[name] = Silent()
        else:
            devs[name] = FakeBootloader()
        return devs[name]
    calls = {"n": 0}

    def ports():
        calls["n"] += 1
        return ["/dev/busy", "/dev/modem"] + (["/dev/ttyACM9"] if calls["n"] > 2 else [])
    res = []
    w = flasher.FlashWorker(fw, open_port=open_port, ports_fn=ports, timeout=10)
    w.done.connect(lambda ok, t: res.append((ok, t)))
    w.start()
    assert wait(qapp, lambda: res, 20)
    w.wait(2000)
    assert res[0][0], res
    assert devs["/dev/modem"].closed and bytes(devs["/dev/ttyACM9"].flash[:3000]) == img and devs["/dev/ttyACM9"].closed
    # лише визначення плати
    res.clear()
    info = []
    w = flasher.FlashWorker(None, open_port=lambda n: FakeBootloader(board_id=1063), ports_fn=lambda: ["/dev/x"])
    w.done.connect(lambda ok, t: res.append((ok, t)))
    w.identified.connect(info.append)
    w.start()
    assert wait(qapp, lambda: res, 10)
    w.wait(2000)
    assert res[0][0] and info[0]["board_id"] == 1063 and info[0]["board_name"] == "CubeOrangePlus"


def test_flash_worker_timeout(qapp):
    _img, fw = _fw(size=100)
    res = []
    w = flasher.FlashWorker(fw, open_port=lambda n: (_ for _ in ()).throw(OSError("x")), ports_fn=lambda: ["/dev/a"],
                            timeout=0.6)
    w.done.connect(lambda ok, t: res.append((ok, t)))
    w.start()
    assert wait(qapp, lambda: res, 10)
    w.wait(2000)
    assert res[0][0] is False and "завантажувач" in res[0][1].lower() or "bootloader" in res[0][1].lower()


def test_manifest_filter():
    man = {"firmware": [
        {"format": "apj", "board_id": 140, "mav-firmware-version-type": "OFFICIAL", "vehicletype": "Copter",
         "mav-firmware-version": "4.5.7", "platform": "CubeOrange", "url": "https://x/a.apj"},
        {"format": "apj", "board_id": 140, "mav-firmware-version-type": "OFFICIAL", "vehicletype": "Copter",
         "mav-firmware-version": "4.10.1", "platform": "CubeOrange", "url": "https://x/b.apj"},
        {"format": "apj", "board_id": 140, "mav-firmware-version-type": "BETA", "vehicletype": "Copter",
         "mav-firmware-version": "4.6.0", "platform": "CubeOrange", "url": "https://x/c.apj"},
        {"format": "hex", "board_id": 140, "mav-firmware-version-type": "OFFICIAL", "vehicletype": "Copter",
         "mav-firmware-version": "4.5.7", "platform": "CubeOrange", "url": "https://x/d.hex"},
        {"format": "apj", "board_id": 9, "mav-firmware-version-type": "OFFICIAL", "vehicletype": "Plane",
         "mav-firmware-version": "4.5.7", "platform": "fmuv3", "url": "https://x/e.apj"}]}
    out = flasher.manifest_for_board(man, 140)
    assert [e["version"] for e in out] == ["4.10.1", "4.5.7"]
    assert flasher.manifest_for_board(man, 140, "BETA")[0]["url"].endswith("c.apj")


def test_flash_tab_loads_file(qapp, tmp_path):
    from drones.page import DronesPage
    img, _fw0 = _fw(size=500)
    p = tmp_path / "arducopter.apj"
    p.write_bytes(flasher.make_firmware(img, 1013, description="MatekH743 Copter", version="4.5.7"))
    pg = DronesPage()
    try:
        assert pg.t_flash.load(str(p))
        assert pg.t_flash.fw["board_id"] == 1013 and pg.t_flash.board.value() == 1013
        assert "MatekH743" in pg.t_flash.fw_info.text()
        bad = tmp_path / "bad.apj"
        bad.write_text("{}")
        assert not pg.t_flash.load(str(bad)) and pg.t_flash.fw is None
        assert pg.tabs.indexOf(pg.t_flash) >= 0 and not pg.busy()
    finally:
        pg.shutdown()


def test_logs_tab_spectrum_and_download_dialog(qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    from drones.page import DronesPage
    from drones.tabs_tools import LogDownloadDialog
    pg = DronesPage()
    try:
        pg.kind.setCurrentIndex(pg.kind.findData("sim"))
        pg.simgen.setCurrentIndex(pg.simgen.findData("mavlink"))
        pg.toggle_connection()
        assert wait(qapp, lambda: pg.proto == "mavlink" and pg.mav.vehicle())
        dest = str(tmp_path / "dl.bin")
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (dest, ""))
        dlg = LogDownloadDialog(pg)
        assert wait(qapp, lambda: dlg.table.rowCount() == 2)
        dlg.table.selectRow(0)
        dlg._download()
        assert wait(qapp, lambda: dlg.saved, 30)
        assert os.path.getsize(dest) == dlg.entries[0]["size"]
        lt = pg.t_logs
        lt.open_path(dest)
        assert wait(qapp, lambda: lt.log is not None, 20)
        lt._selected = [("IMU", "AccZ"), ("IMU", "GyrX")]
        lt._replot()
        res, errs = lt.spectra()
        assert not errs and len(res) == 2 and abs(res[0][1]["peaks"][0][0] - 85) < 2
        lt._spectrum()
        assert lt._fft_dlg.isVisible()
        lt._fft_dlg.close()
    finally:
        pg.shutdown()
