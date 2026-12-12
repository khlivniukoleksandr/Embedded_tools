"""Розділ ROS 2: скрипт запуску, розбір подій, вкладки без ROS; повний сценарій з turtlesim — якщо ROS 2 встановлено."""
import base64
import glob
import os
import shutil
import subprocess
import time

import pytest

from ros_tools import client as rc
from ros_tools import page as rp


def test_launch_script_is_valid_bash_and_sanitizes_env():
    s = rc.launch_script(distro="jazzy", workspace="~/ros2_ws", domain=42, rmw="rmw_cyclonedds_cpp", localhost_only=True)
    if os.name != "nt" and shutil.which("bash"):          # на Windows «bash» — заглушка WSL без дистрибутива
        r = subprocess.run(["bash", "-n"], input=s, text=True, capture_output=True)
        assert r.returncode == 0, r.stderr
    assert "export ROS_DOMAIN_ID=42" in s and "RMW_IMPLEMENTATION=rmw_cyclonedds_cpp" in s
    assert "unset PYTHONPATH" in s and "/usr/bin/python3" in s and '"$HOME"/ros2_ws' in s
    auto = rc.launch_script()
    assert "for c in jazzy" in auto and "ROS_DOMAIN_ID" not in auto


def test_agent_source_compiles():
    compile(rc.agent_source(), "agent.py", "exec")


def test_helpers():
    assert rp.flatten({"a": {"b": [1, {"c": 2}]}, "d": "x"}) == [("a.b[0]", 1), ("a.b[1].c", 2), ("d", "x")]
    assert rp.parse_doc('{"data": 1}') == {"data": 1}
    assert rp.parse_doc("linear: {x: 0.5}\nangular: {z: 1}") == {"linear": {"x": 0.5}, "angular": {"z": 1}}
    with pytest.raises(ValueError):
        rp.parse_doc("{bad")
    assert rp.fmt_rate(0) == "—" and rp.fmt_rate(12.34) == "12.3 Hz" and rp.fmt_bw(2048) == "2.0 KB/s"


def test_link_dispatch_without_agent(qapp):
    link = rc.RosLink()
    got, evs, conn = [], [], []
    link.event.connect(evs.append)
    link.connected.connect(conn.append)
    link._alive = True
    link.pending[5] = lambda ok, r: got.append((ok, r))
    link._on_line('{"ev":"ready","distro":"jazzy","host":"bot"}\n')
    link._on_line('{"id":5,"ok":false,"error":"boom"}')
    link._on_line('{"ev":"msg","sid":"e:/x","topic":"/x","data":{"v":1}}')
    link._on_line("not json")
    assert conn and conn[0]["distro"] == "jazzy" and got == [(False, "boom")] and evs[0]["topic"] == "/x"
    # запит без підключення одразу повертає помилку
    link2 = rc.RosLink()
    res = []
    link2.request("graph", lambda ok, r: res.append(ok))
    assert res == [False]


def test_page_offline_tabs(qapp):
    pg = rp.Ros2Page()
    g = {"nodes": ["/a", "/b"], "topics": [{"name": "/cam/image", "types": ["sensor_msgs/msg/Image"], "pubs": 1, "subs": 0},
                                           {"name": "/rosout", "types": ["rcl_interfaces/msg/Log"], "pubs": 2, "subs": 0},
                                           {"name": "/scan", "types": ["sensor_msgs/msg/LaserScan"], "pubs": 1, "subs": 1}],
         "services": [{"name": "/a/get_parameters", "types": ["rcl_interfaces/srv/GetParameters"]},
                      {"name": "/reset", "types": ["std_srvs/srv/Empty"]}],
         "edges": [["/a", "/scan", "pub"], ["/b", "/scan", "sub"], ["/a", "/cam/image", "pub"]]}
    for t in pg.all_tabs:
        t.on_graph(g)
    assert pg.t_graph.topics.rowCount() == 2                     # /rosout прихована
    assert pg.t_srv.table.rowCount() == 1                        # службові сервіси приховані
    assert [pg.t_img.topic.itemText(i) for i in range(pg.t_img.topic.count())] == ["/cam/image"]
    assert pg.t_echo.topic.itemText(pg.t_echo.topic.count() - 1) == "/rosout"
    pg.t_graph.gview.resize(600, 300)
    pg.t_graph.gview.grab()                                      # малювання схеми без винятків
    # TF: дерево з двома коренями → попередження
    pg.t_tf.on_tf([{"child": "base_link", "parent": "odom", "static": False, "xyz": [1, 0, 0], "q": [0, 0, 0, 1],
                    "rpy": [0, 0, 0], "hz": 50, "age": 0.01, "stamp": 0},
                   {"child": "laser", "parent": "base_link", "static": True, "xyz": [0, 0, 0.1], "q": [0, 0, 0, 1],
                    "rpy": [0, 0, 90], "hz": 0, "age": None, "stamp": 0},
                   {"child": "cam", "parent": "camera_mount", "static": True, "xyz": [0, 0, 0], "q": [0, 0, 0, 1],
                    "rpy": [0, 0, 0], "hz": 0, "age": None, "stamp": 0}])
    assert pg.t_tf.items["laser"].parent() is pg.t_tf.items["base_link"] and "⚠" in pg.t_tf.info.text()
    # /rosout: фільтр за рівнем
    for lvl, msg in ((20, "hello"), (30, "careful"), (40, "broken")):
        pg.t_log.on_msg({"data": {"stamp": {"sec": 1, "nanosec": 0}, "level": lvl, "name": "n", "msg": msg}})
    pg.t_log._flush()
    assert pg.t_log.table.rowCount() == 3
    pg.t_log.level.setCurrentIndex(2)
    assert pg.t_log.table.rowCount() == 2
    # зображення: rgb8 2×1
    pg.t_img.on_image({"kind": "raw", "fmt": "rgb8", "w": 2, "h": 1, "data": base64.b64encode(bytes([255, 0, 0, 0, 0, 255])).decode(),
                       "src_w": 2, "src_h": 1, "encoding": "rgb8"})
    assert pg.t_img.pix is not None and pg.t_img.pix.width() == 2
    pg.deleteLater()


def _ros_setup():
    c = sorted(glob.glob("/opt/ros/*/setup.bash"))
    return c[-1] if c else None


def _has_turtlesim(setup):
    return os.path.isdir(os.path.join(os.path.dirname(setup), "share", "turtlesim"))


@pytest.mark.skipif(not (_ros_setup() and _has_turtlesim(_ros_setup()) and os.path.exists("/usr/bin/python3")),
                    reason="ROS 2 з turtlesim не встановлено")
def test_ros2_integration_turtlesim(qapp):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    domain = 100 + os.getpid() % 100
    env = dict(os.environ, ROS_DOMAIN_ID=str(domain))
    env["PATH"] = ":".join(x for x in env.get("PATH", "").split(":") if ".venv" not in x)
    for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(k, None)
    bg = subprocess.Popen(["bash", "-c", f". {_ros_setup()}; exec ros2 run turtlesim turtlesim_node"], env=env,
                          start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def pump(sec, until):
        t = time.time() + sec
        while time.time() < t:
            app.processEvents()
            time.sleep(0.02)
            if until():
                return True
        return False
    link = rc.RosLink()
    events = []
    link.event.connect(events.append)
    try:
        link.start("local", domain=domain)
        assert pump(25, link.is_connected), "агент не стартував"
        res = {}

        def cb(key):
            return lambda ok, r: res.__setitem__(key, (ok, r))
        found, deadline = False, time.time() + 15
        while not found and time.time() < deadline:        # вузли з'являються після discovery
            res.pop("g", None)
            link.request("graph", cb("g"))
            pump(1.0, lambda: "g" in res)
            found = "g" in res and res["g"][0] and "/turtlesim" in res["g"][1].get("nodes", [])
        assert found, res.get("g")
        link.request("sub", cb("sub"), topic="/turtle1/pose", sid="p", max_hz=20)
        assert pump(10, lambda: any(e.get("ev") == "msg" and e.get("sid") == "p" for e in events))
        x0 = [e for e in events if e.get("ev") == "msg"][-1]["data"]["x"]
        link.request("pub", cb("pub"), pid="t", topic="/turtle1/cmd_vel", type="geometry_msgs/msg/Twist",
                     data={"linear": {"x": 2.0}}, rate=20)
        pump(2.0, lambda: False)
        link.request("unpub", cb("unpub"), pid="t")
        pump(1.0, lambda: "unpub" in res)
        x1 = [e for e in events if e.get("ev") == "msg"][-1]["data"]["x"]
        assert x1 > x0 + 0.5, (x0, x1)
        link.request("call", cb("call"), service="/spawn", request={"x": 2.0, "y": 2.0, "name": "pytest_turtle"})
        assert pump(10, lambda: "call" in res) and res["call"][0] and res["call"][1]["response"]["name"] == "pytest_turtle"
        link.request("set_param", cb("set"), node="/turtlesim", name="background_g", type="int", value=10)
        assert pump(10, lambda: "set" in res) and res["set"][0], res.get("set")
        link.request("params", cb("params"), node="/turtlesim")
        assert pump(10, lambda: "params" in res) and res["params"][0]
        vals = {p["name"]: p["value"] for p in res["params"][1]["params"]}
        assert vals["background_g"] == 10
        link.request("interface", cb("iface"), type="geometry_msgs/msg/Twist")
        assert pump(5, lambda: "iface" in res) and res["iface"][1]["template"]["linear"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    finally:
        link.stop()
        try:
            os.killpg(bg.pid, 15)
            bg.wait(5)
        except Exception:
            pass
