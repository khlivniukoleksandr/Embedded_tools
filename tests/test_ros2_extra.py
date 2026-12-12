"""ROS 2: огляд робота, карта, lifecycle/launch, actions, перегляд bag, micro-ROS, міст Serial ↔ ROS 2."""
import base64
import glob
import os
import signal
import subprocess
import tempfile
import time
import zlib

import pytest

from ros_tools import client as rc
from ros_tools import page as rp
from ros_tools import tabs_extra as tx


def _graph():
    return {"nodes": ["/bt_navigator", "/amcl", "/x"],
            "topics": [{"name": "/map", "types": ["nav_msgs/msg/OccupancyGrid"], "pubs": 1, "subs": 0},
                       {"name": "/scan", "types": ["sensor_msgs/msg/LaserScan"], "pubs": 1, "subs": 0},
                       {"name": "/odom", "types": ["nav_msgs/msg/Odometry"], "pubs": 1, "subs": 0},
                       {"name": "/battery_state", "types": ["sensor_msgs/msg/BatteryState"], "pubs": 1, "subs": 0},
                       {"name": "/plan", "types": ["nav_msgs/msg/Path"], "pubs": 1, "subs": 0}],
            "services": [], "actions": ["/navigate_to_pose"]}


def test_extra_tabs_offline(qapp):
    pg = rp.Ros2Page()
    g = _graph()
    pg.graph = g
    for t in pg.all_tabs:
        t.on_graph(g)
    # огляд робота: батарея, одометрія, діагностика, частоти
    r = pg.t_robot
    assert {h["topic"] for h in r.health} >= {"/scan", "/odom"}
    pg._on_event({"ev": "msg", "sid": "robot:bat", "data": {"percentage": 0.15, "voltage": 11.1, "current": -1.2,
                                                           "power_supply_status": 2}})
    assert "15 %" in r.l_bat.text() and "11.10 V" in r.l_bat2.text()
    for x in (0.0, 3.0):
        pg._on_event({"ev": "msg", "sid": "robot:odom", "data": {
            "pose": {"pose": {"position": {"x": x, "y": 4.0 if x else 0.0}, "orientation": {"z": 0.0, "w": 1.0}}},
            "twist": {"twist": {"linear": {"x": 0.5}, "angular": {"z": -0.1}}}}})
    assert abs(r.dist - 5.0) < 1e-9 and "+0.50" in r.l_mov.text()
    pg._on_event({"ev": "msg", "sid": "robot:diag", "data": {"status": [
        {"level": 0, "name": "motor", "message": "ok"}, {"level": 2, "name": "lidar", "message": "timeout"}]}})
    assert r.diag_list.count() == 1 and "ERROR: 1" in r.l_diag.text()
    pg._on_event({"ev": "stats", "subs": {"robot:hz:/scan": {"hz": 1.0}, "robot:hz:/odom": {"hz": 30.0}}})
    rows = {r.htable.item(i, 0).text(): r.htable.item(i, 2).text() for i in range(r.htable.rowCount())}
    assert rows["/scan"] == "1.0" and rows["/odom"] == "30.0"
    # карта: OccupancyGrid 4×2 → зображення, поза, лідар, вибір цілі
    grid = bytes([0, 100, 255, 50, 0, 0, 100, 100])          # 255 = -1 (невідомо)
    lut = bytes(205 if v > 100 else int(round(254 - v * 2.54)) for v in range(256))
    ev = {"ev": "map", "w": 4, "h": 2, "res": 0.5, "origin": [-1.0, -0.5, 0.0], "frame": "map", "step": 1,
          "data": base64.b64encode(zlib.compress(grid.translate(lut))).decode()}
    pg._on_event(ev)
    v = pg.t_map.view
    assert v.img is not None and v.img.width() == 4 and "4×2" in pg.t_map.info.text()
    # рядок 0 карти — низ зображення
    assert v.img.pixelColor(1, 1).red() == 0 and v.img.pixelColor(2, 1).red() == 205
    pg._on_event({"ev": "mapstate", "pose": [0.5, 0.0, 1.57], "scan": [[1.0, 0.0]], "plan": [[0, 0], [1, 1]]})
    assert v.pose == [0.5, 0.0, 1.57] and v.trail
    v.resize(400, 300)
    v.fit()
    v.grab()
    w = v.to_world(v.to_screen(1.25, -0.75))
    assert abs(w[0] - 1.25) < 1e-9 and abs(w[1] + 0.75) < 1e-9
    got = []
    v.pose_picked.connect(lambda *a: got.append(a))
    pg.tabs.setEnabled(True)                              # як після підключення
    pg.t_map.b_goal.setChecked(True)
    assert v.mode == "goal"
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    a, b = v.to_screen(0, 0), v.to_screen(0, 1)
    QTest.mousePress(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(a.x()), int(a.y())))
    QTest.mouseMove(v, QPoint(int(b.x()), int(b.y())))
    QTest.mouseRelease(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(b.x()), int(b.y())))
    assert got and got[0][0] == "goal" and abs(got[0][3] - 1.5708) < 0.05
    q = tx.quat_from_yaw(1.0)
    assert abs(tx.yaw_of(q) - 1.0) < 1e-9
    # lifecycle
    pg.t_lc._fill_lc(True, [{"node": "/lc", "state": "inactive", "transitions": [{"id": 3, "label": "activate"}]}])
    assert pg.t_lc.table.rowCount() == 1 and pg.t_lc.table.item(0, 1).text() == "inactive"
    pg.t_lc._got_files(True, [{"pkg": "demo", "file": "a.launch.py", "path": "/x/a.launch.py"},
                              {"pkg": "nav", "file": "b_launch.py", "path": "/y"}])
    pg.t_lc.filter.setText("nav")
    assert pg.t_lc.lfiles.count() == 1
    pg.t_lc.lfiles.setCurrentRow(0)
    assert pg.t_lc.l_pkg.text() == "nav" and pg.t_lc.l_file.text() == "b_launch.py"
    pg._on_event({"ev": "proc", "rid": "launch1", "line": "[ERROR] boom"})
    assert "boom" in pg.t_lc.out.toPlainText()
    # actions
    pg.t_act._fill(True, [{"name": "/fib", "types": ["x/action/Fib"]}])
    pg.t_act.cur_gid = "g1"
    pg._on_event({"ev": "action", "gid": "g1", "stage": "feedback", "t": 0.5, "data": {"seq": [0, 1]}})
    pg._on_event({"ev": "action", "gid": "g1", "stage": "result", "status": "succeeded", "t": 1.0, "data": {"seq": [0, 1, 1]}})
    assert "succeeded" in pg.t_act.state.text() and "feedback" in pg.t_act.log.toPlainText()
    # перегляд bag
    pg.t_bagv._got_info(True, {"path": "/b", "start": 1.7e9, "duration": 2.0, "count": 20, "storage": "mcap",
                               "topics": [{"name": "/scan", "type": "sensor_msgs/msg/LaserScan", "count": 20}]})
    assert pg.t_bagv.topics.item(0, 3).text() == "10.0"
    pg.t_bagv.plot.set_data([0, 1, 2], {"a": [1, 2, 3], "b": [3, None, 1]})
    pg.t_bagv.plot.resize(400, 200)
    pg.t_bagv.plot.grab()
    # micro-ROS: команда запуску
    u = pg.t_uros
    u.dev.setText("/dev/ttyACM0")
    u.baud.setText("921600")
    assert u.command() == ["ros2", "run", "micro_ros_agent", "micro_ros_agent", "serial", "--dev", "/dev/ttyACM0",
                           "-b", "921600", "-v4"]
    u.transport.setCurrentIndex(1)
    u.how.setCurrentIndex(1)
    cmd = u.command()
    assert cmd[:4] == ["docker", "run", "--rm", "--net=host"] and cmd[-4:] == ["udp4", "--port", "8888", "-v4"]
    pg._on_event({"ev": "proc", "rid": "uros1", "line": "[1700000000.1] info | Root.cpp | create_client | session established"})
    assert "✓" in u.chip.text()
    opened = []
    u.open_article.connect(opened.append)
    from qfluentwidgets import PushButton
    next(b for b in u.findChildren(PushButton) if "ESP32" in b.text()).click()
    assert opened == ["41-micro-ros-esp32"]
    from reference import library as lib
    assert {"40-micro-ros", "41-micro-ros-esp32", "42-micro-ros-integration"} <= {a.id for a in lib.load_articles("uk")}

    pg.deleteLater()


def test_bridge_serial_to_ros_and_back(qapp):
    pg = rp.Ros2Page()
    br = pg.t_bridge
    assert br.topic_name("/serial", "temp") == "/serial/temp"
    assert br.topic_name("/serial/", "1x-y") == "/serial/v1x_y"
    br.tpl.setText("V {linear.x:.2f} {angular.z:.1f}\\n")
    assert br.format_template({"linear": {"x": 0.5}, "angular": {"z": -1}}) == b"V 0.50 -1.0\n"
    br.tpl.setText("{data}\\r\\n")
    assert br.format_template({"data": "hi"}) == b"hi\r\n"
    br.tpl.setText("{nope}")
    with pytest.raises(KeyError):
        br.format_template({"data": 1})
    # Serial → ROS: публікації через link.request("bpub")
    sent = []
    pg.link.request = lambda op, cb, **kw: sent.append((op, kw))
    pg.is_connected = lambda: True
    br.out_on.setChecked(True)
    br.on_serial_line(0, "temp=21.5 rpm=1200")
    assert [(k["topic"], k["data"]["data"]) for op, k in sent if op == "bpub"] == [("/serial/temp", 21.5), ("/serial/rpm", 1200.0)]
    sent.clear()
    br.on_serial_line(0, "temp=22")                      # обмеження частоти
    assert not sent
    br.how.setCurrentIndex(1)
    br._last.clear()
    br.on_serial_line(0, "a=1 b=2")
    assert sent[-1][1]["type"] == "std_msgs/msg/Float64MultiArray" and sent[-1][1]["data"]["data"] == [1.0, 2.0]
    # повідомлення протоколу
    from serial_tools.protocols.base import Msg
    br.src.setCurrentIndex(1)
    br.how.setCurrentIndex(0)
    br._last.clear()
    sent.clear()
    m = Msg.__new__(Msg)
    m.type, m.fields = "IMU", {"ax": 1, "ok": True, "name": "x"}
    br.on_proto_msgs([m])
    assert [k["topic"] for _op, k in sent] == ["/serial/IMU/ax"]
    # ROS → Serial
    from serial_tools.monitor import SerialMonitorPage
    sp = SerialMonitorPage()
    br.attach_serial(sp)
    assert br.on_serial_line in sp.line_listeners
    out = []
    sp.worker = object()
    sp._send_bytes = lambda data, shown=None: out.append(data) or True
    br.tpl.setText("L{data}\\n")
    br.in_on.blockSignals(True)
    br.in_on.setChecked(True)
    br.on_msg({"sid": "bridge:in", "data": {"data": 7}})
    assert out == [b"L7\n"] and br.recv == 1
    sp.worker = None
    sp.shutdown()
    sp.deleteLater()
    pg.deleteLater()


def _ros_setup():
    c = sorted(glob.glob("/opt/ros/*/setup.bash"))
    return c[-1] if c else None


def _has(setup, *pkgs):
    return setup and all(os.path.isdir(os.path.join(os.path.dirname(setup), "share", p)) for p in pkgs)


@pytest.mark.skipif(not (_has(_ros_setup(), "dummy_map_server", "lifecycle", "action_tutorials_py", "tf2_ros")
                         and os.path.exists("/usr/bin/python3")),
                    reason="ROS 2 з демо-пакетами не встановлено")
def test_ros2_extra_integration(qapp):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    domain = 150 + os.getpid() % 70
    env = dict(os.environ, ROS_DOMAIN_ID=str(domain))
    env["PATH"] = ":".join(x for x in env.get("PATH", "").split(":") if ".venv" not in x)
    for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(k, None)
    procs = []

    def bg(cmd):
        p = subprocess.Popen(["bash", "-c", f". {_ros_setup()}; exec {cmd}"], env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        return p
    bg("ros2 run dummy_map_server dummy_map_server")
    bg("ros2 run tf2_ros static_transform_publisher --x 1 --y 2 --yaw 0.5 --frame-id map --child-frame-id base_link")
    bg("ros2 run lifecycle lifecycle_talker")
    bg("ros2 run action_tutorials_py fibonacci_action_server")
    bg("ros2 topic pub -r 20 /val std_msgs/msg/Float64 '{data: 2.5}'")
    bagdir = tempfile.mkdtemp()

    def pump(sec, until=lambda: False):
        t = time.time() + sec
        while time.time() < t:
            app.processEvents()
            time.sleep(0.02)
            if until():
                return True
        return False
    link = rc.RosLink()
    evs = []
    link.event.connect(evs.append)
    res = {}

    def req(op, key=None, wait=15, **kw):
        key = key or op
        res.pop(key, None)
        link.request(op, lambda ok, r: res.__setitem__(key, (ok, r)), **kw)
        assert pump(wait, lambda: key in res), f"{op}: немає відповіді"
        return res[key]
    try:
        link.start("local", domain=domain)
        assert pump(25, link.is_connected), "агент не стартував"
        rec = bg(f"ros2 bag record -o {bagdir}/b /val")
        # карта й поза робота з TF
        assert req("mapview", on=True)[0]
        assert pump(15, lambda: any(e.get("ev") == "map" for e in evs)
                    and any(e.get("ev") == "mapstate" and e.get("pose") for e in evs))
        m = next(e for e in evs if e.get("ev") == "map")
        assert m["w"] > 0 and len(zlib.decompress(base64.b64decode(m["data"]))) == m["w"] * m["h"]
        pose = [e for e in evs if e.get("ev") == "mapstate" and e.get("pose")][-1]["pose"]
        assert abs(pose[0] - 1) < 1e-6 and abs(pose[1] - 2) < 1e-6 and abs(pose[2] - 0.5) < 1e-6
        req("mapview", key="moff", on=False)
        # lifecycle: знайти вузол і перевести unconfigured → inactive
        lc = None
        for _ in range(10):
            ok, lst = req("lifecycle")
            lc = next((x for x in lst if x["node"] == "/lc_talker"), None)
            if lc:
                break
            pump(1)
        assert lc and lc["state"] == "unconfigured", lc
        assert req("lc_change", node="/lc_talker", label="configure") == (True, True)
        assert [x["state"] for x in req("lifecycle", key="l2")[1] if x["node"] == "/lc_talker"] == ["inactive"]
        # action: ціль, feedback, результат
        ok, r = req("action_goal", gid="g1", action="/fibonacci", goal={"order": 3}, timeout=10)
        assert ok and r["accepted"], r
        assert pump(15, lambda: any(e.get("ev") == "action" and e.get("stage") == "result" for e in evs))
        result = next(e for e in evs if e.get("ev") == "action" and e.get("stage") == "result")
        assert result["status"] == "succeeded" and result["data"]["sequence"] == [0, 1, 1, 2]
        assert any(e.get("stage") == "feedback" for e in evs if e.get("ev") == "action")
        # публікація для моста
        assert req("bpub", topic="/edt_bridge_test", type="std_msgs/msg/Float64", data={"data": 1.0}) == (True, True)
        # bag: метадані, ряд, CSV
        pump(2.5)
        os.killpg(rec.pid, signal.SIGINT)
        rec.wait(15)
        ok, info = req("bag_info", path=f"{bagdir}/b")
        assert ok and info["topics"][0]["name"] == "/val" and info["count"] > 5, info
        ok, s = req("bag_series", path=f"{bagdir}/b", topic="/val", fields=["data"])
        assert ok and s["series"]["data"][0] == 2.5 and s["t"][0] == 0.0
        ok, c = req("bag_csv", path=f"{bagdir}/b", topic="/val")
        lines = zlib.decompress(base64.b64decode(c["csv"])).decode().splitlines()
        assert lines[0] == "time_s,data" and lines[1].endswith(",2.5") and len(lines) == c["rows"] + 1
    finally:
        link.stop()
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGINT)
            except Exception:
                pass
        time.sleep(0.5)
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except Exception:
                pass
        import shutil
        shutil.rmtree(bagdir, ignore_errors=True)
